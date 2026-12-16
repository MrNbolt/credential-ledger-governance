"""Hybrid consensus for educational institutions (D2, D9 / H1-H4). See documentation/HYBRID_SPEC.md.

Layers:
  PoA  eligibility : only institutions on the regulator's accreditation list may
                     ever sit on the committee; suspended ones may not.
  DPoS election    : representative bodies (student councils, employer
                     associations, the regulator) vote for candidates; each voter
                     GROUP has the same total weight (1/number of groups), which
                     caps any group's influence (H2). The top K eligible candidates
                     form the committee for the next epoch.
  PoS standing     : a non-transferable behaviour score (no tokens, H1). It rises
                     for signing and proposing, falls for missed votes, and is set
                     to 0 with suspension for provable double-signing (H3). It
                     weights the proposer lottery inside the committee (H4).
  BFT agreement    : the PBFT baseline's three-phase voting, run over the current
                     committee; a block with q = 2f+1 commit signatures is final.

Determinism: the committee for height h+1 and the previous committee are stored
in the ledger state after block h (state.mech_data), and standing is updated
from data inside signed block headers only (`last_commit` = the commit
signatures for the parent, `evidence` = double-sign proofs). Every node
therefore derives the same committee and standing. Recording the parent's commit
signatures in the next header follows Tendermint's "LastCommit".

Documented simplifications: accreditation is fixed at genesis (no on-chain
admission yet); the REINSTATE governance transaction is specified but not yet
implemented; a malicious proposer could omit honest signers from last_commit.
"""
import asyncio
import time
from collections import defaultdict
from fractions import Fraction
from math import ceil

from framework.canon import canonical
from framework.crypto import verify

from governance import rules as gov_rules

from .common import block_sig_ok, byzantine_mode, seeded_fraction, weighted_pick
from .pbft import Mechanism as PBFT

KIND_NAME = {"pp": "preprepare", "p": "prepare", "c": "commit"}


def default_committee_size(n_accredited: int) -> int:
    """K = max(4, largest 3f+1 <= ceil(2N/3)), never more than N."""
    target = ceil(2 * n_accredited / 3)
    k = 1
    while k + 3 <= target:
        k += 3
    return min(n_accredited, max(4, k))


class Mechanism(PBFT):
    name = "hybrid"
    regossip_blocks = False   # certified blocks are sent to non-members directly (below)

    def __init__(self, node, params):
        super().__init__(node, params)
        p = self.params
        g = node.genesis
        self.E = int(p.get("epoch_blocks", 10))
        self.min_standing = int(p.get("min_standing", 20))
        self.init_standing = int(p.get("initial_standing", 50))
        self.max_standing = int(p.get("max_standing", 100))
        self.reward_sign = int(p.get("reward_sign", 1))
        self.penalty_miss = int(p.get("penalty_miss", 2))
        self.reward_propose = int(p.get("reward_propose", 1))
        self.recovery = int(p.get("recovery_per_block", 1))
        self.accredited = sorted(g.get("accredited") or node.validators)
        self.groups = dict(g.get("voter_groups", {}))          # voter -> group
        self.K = int(p.get("committee_size") or default_committee_size(len(self.accredited)))
        self.seed = g.get("chain_id", "genesis")
        # Approach C (D16): R1 rotation share and R2 certified recovery. Defaults keep
        # Approach A behaviour, so the earlier A runs stay reproducible (ablation).
        self.rotation_share = int(p.get("rotation_share", 0))
        self.recovery_on = bool(p.get("recovery", False))
        self.regulator_group = p.get("regulator_group", "regulator")
        self.voter_keys = dict(g.get("voters", {}))
        self.pending_recovery = None              # accepted certificate waiting for its block
        self.recent_commits = defaultdict(dict)   # (h, bid) -> {signer: [v, sig]}
        self.seen_votes = {}                      # (sender, kind, v, h) -> (bid, sig)
        self.evidence = {}                        # offender -> evidence waiting for inclusion
        self.tip_committee = []
        self.committee = []
        self.standing = {}
        self.last_committee_logged = None

    # ------------------------------------------------------ RO3 governance
    def accredited_list(self, md):
        """Current accreditation list: the genesis list until the first ACCREDIT,
        DEACCREDIT or WITHDRAW transaction creates md["accredited"] (governance/rules.py)."""
        return md.get("accredited", self.accredited)

    def _known_institution(self, md, name):
        # accredited now, or serving out the epoch after de-accreditation / withdrawal
        return name in self.accredited_list(md) or name in md["committee"]

    def check_gov_tx(self, state, tx):
        return gov_rules.check(self, state, tx)

    def apply_gov_tx(self, state, tx, height):
        gov_rules.apply(self, state, tx, height)

    # ------------------------------------------------------------ election
    def voter_weights(self):
        members = defaultdict(list)
        for voter, grp in self.groups.items():
            members[grp].append(voter)
        if not members:
            return {}
        share = Fraction(1, len(members))
        return {v: share / len(vs) for vs in members.values() for v in vs}

    def rank(self, md):
        """Eligible candidates in election order (score, standing, seeded tie-break)."""
        standing, suspended = md["standing"], md["suspended"]
        cands = [i for i in self.accredited_list(md)
                 if i not in suspended and standing.get(i, 0) >= self.min_standing]
        weights = self.voter_weights()
        score = {c: Fraction(0) for c in cands}
        for voter, chosen in md.get("votes", {}).items():
            w = weights.get(voter, 0)
            for c in set(chosen):
                if c in score:
                    score[c] += w
        return sorted(cands, key=lambda c: (-score[c], -standing.get(c, 0),
                                            seeded_fraction(self.seed, "cand", c)))

    def elect(self, md):
        ranked = self.rank(md)
        suspended, standing = md["suspended"], md["standing"]
        if len(ranked) >= 4:
            md["fallback"] = False
            k = min(self.K, len(ranked))
            chosen = ranked[:k]
            previous = set(md.get("committee") or [])
            if self.rotation_share and previous:
                # R1: the last seat(s) go to the best-ranked eligible non-incumbents
                keep = ranked[:k - self.rotation_share]
                newcomers = [c for c in ranked if c not in previous and c not in keep]
                newcomers = newcomers[:self.rotation_share]
                if len(newcomers) == self.rotation_share:
                    chosen = keep + newcomers
            return sorted(chosen)
        # liveness fallback: fewer than 4 candidates -> best-standing eligible institutions
        md["fallback"] = True
        rest = sorted((i for i in self.accredited_list(md) if i not in suspended),
                      key=lambda c: (-standing.get(c, 0), seeded_fraction(self.seed, "cand", c)))
        return sorted(rest[:4])

    # ------------------------------------------------- R2 certified recovery
    def recovery_plan(self, md, remove):
        """Replacements are not chosen by the bodies: they are the next-ranked eligible
        institutions outside the committee, computed identically by every node."""
        exclude = set(md["committee"]) | set(remove)
        return [c for c in self.rank(md) if c not in exclude][:len(remove)]

    @staticmethod
    def recovery_body(cert):
        return canonical({k: cert[k] for k in
                          ("chain_id", "height", "last_final_id", "remove", "add", "view")})

    def _check_recovery(self, cert, md, h, parent_id):
        """Returns (ok, reason, new committee)."""
        if not self.recovery_on:
            return False, "recovery_disabled", None
        try:
            rem, add, sigs = list(cert["remove"]), list(cert["add"]), dict(cert["signatures"])
            if cert["chain_id"] != self.seed:
                return False, "recovery_wrong_chain", None
            if cert["height"] != h or cert["last_final_id"] != parent_id:
                return False, "recovery_wrong_height", None
            if not isinstance(cert["view"], int):
                return False, "recovery_bad_view", None
            body = self.recovery_body(cert)
        except (KeyError, TypeError, ValueError):
            return False, "recovery_malformed", None
        committee = list(md["committee"])
        if not rem or len(set(rem)) != len(rem) or not set(rem) <= set(committee):
            return False, "recovery_bad_remove", None
        if add != self.recovery_plan(md, rem):
            return False, "recovery_add_mismatch", None
        weights = self.voter_weights()
        signed = [v for v, sg in sigs.items()
                  if v in self.voter_keys and isinstance(sg, str) and verify(self.voter_keys[v], body, sg)]
        if not any(self.groups.get(v) == self.regulator_group for v in signed):
            return False, "recovery_no_regulator", None
        if sum((weights.get(v, 0) for v in signed), Fraction(0)) <= Fraction(1, 2):
            return False, "recovery_insufficient_weight", None
        new = sorted((set(committee) - set(rem)) | set(add))
        if len(new) < 4:
            return False, "recovery_committee_too_small", None
        return True, "ok", new

    def _committee_for(self, block, md, parent_id):
        """Committee that must certify `block`: the state's committee, or the one set by a
        recovery certificate carried in the block header."""
        rec = block["header"].get("mech", {}).get("recovery")
        if rec is None:
            return True, "ok", list(md["committee"])
        return self._check_recovery(rec, md, block["header"]["height"], parent_id)

    def init_genesis_state(self, state):
        md = state.mech_data
        md["voters"] = {v: self.groups[v] for v in sorted(self.groups)}   # VOTE tx eligibility
        # genesis ballots: every body approves every accredited institution, unless the
        # run specifies ballots (used by the takeover experiments)
        md["votes"] = {v: list((self.params.get("genesis_votes") or {}).get(v, self.accredited))
                       for v in sorted(self.groups)}
        md["standing"] = {i: self.init_standing for i in self.accredited}
        md["suspended"] = {}
        md["missed"] = {}
        md["committee"] = self.elect(md)
        md["last_committee"] = []
        self._set_members(md)
        state.gov_rules = self        # GOV transactions (RO3) are checked by this mechanism

    # ------------------------------------------------------ committee view
    def _set_members(self, md):
        self.committee = list(md["committee"])
        self.n = len(self.committee)
        self.f = (self.n - 1) // 3
        self.q = 2 * self.f + 1
        self.replicas = [m for m in self.committee if m not in md["suspended"]]
        self.standing = dict(md["standing"])
        self.tip_committee = list(md["last_committee"])

    def _refresh(self):
        chain = self.node.chain
        md = chain.state_at(chain.tip).mech_data
        pr = self.pending_recovery
        if pr is not None and pr["height"] == chain.tip_height() + 1:
            md = dict(md, committee=sorted((set(md["committee"]) - set(pr["remove"])) | set(pr["add"])))
        self._set_members(md)
        if self.committee != self.last_committee_logged:
            self.node.log("hybrid_committee", "", chain.tip_height() + 1,
                          ",".join(self.committee) + f";fallback={md.get('fallback')}")
            if self.last_committee_logged is not None:
                self.counts["committee_changes"] += 1
            self.last_committee_logged = list(self.committee)

    def proposer_for(self, standing, members, h, v):
        weights = {m: standing.get(m, 0) + 1 for m in members}
        return weighted_pick(weights, self.seed, "proposer", h, v)

    def primary(self, v):
        """Standing-weighted lottery for the next height (H4); a new view = a new draw."""
        return self.proposer_for(self.standing, self.replicas, self.node.chain.tip_height() + 1, v)

    async def _broadcast(self, msg):
        if self._withholding():
            return                     # withholding colluder: sends no votes or proposals
        await PBFT._broadcast(self, msg)

    async def _start_view_change(self, nv):
        if self.is_member() and not self._withholding():
            await PBFT._start_view_change(self, nv)

    def _sig_ok(self, sender, kind, v, h, bid, sig):
        allowed = self.replicas
        if kind == "commit" and h == self.node.chain.tip_height():
            allowed = self.tip_committee          # late commit for the block just committed
        pub = self.node.validators.get(sender)
        return (sender in allowed and bool(pub) and isinstance(sig, str)
                and verify(pub, self._content(kind, v, h, bid), sig))

    # ------------------------------------------------------- validation
    def _check_header(self, block, parent, chain):
        """Everything except the commit certificate (checked before voting)."""
        md = chain.state_at(parent["id"]).mech_data
        hdr = block["header"]
        mech = hdr.get("mech", {})
        h, v = hdr["height"], mech.get("view")
        if not isinstance(v, int):
            return False, "missing_view"
        ok, why, committee = self._committee_for(block, md, parent["id"])
        if not ok:
            return False, why
        pr = self.pending_recovery
        if pr is not None and pr["height"] == h and mech.get("recovery") is None:
            return False, "recovery_required"
        members = [m for m in committee if m not in md["suspended"]]
        if not self._known_institution(md, hdr["proposer"]):
            return False, "proposer_not_accredited"
        if hdr["proposer"] not in members:
            return False, "proposer_not_in_committee"
        if hdr["proposer"] != self.proposer_for(md["standing"], members, h, v):
            return False, "not_selected_proposer"
        if not block_sig_ok(block, self.node.validators):
            return False, "bad_block_signature"
        if h >= 2:
            prev = md["last_committee"]
            lc = mech.get("last_commit")
            if not isinstance(lc, dict):
                return False, "missing_last_commit"
            q_prev = 2 * ((len(prev) - 1) // 3) + 1
            good = 0
            for s, vs in lc.items():
                try:
                    lv, sig = vs
                    pub = self.node.validators[s]
                except (TypeError, ValueError, KeyError):
                    return False, "malformed_last_commit"
                if s not in prev or not verify(pub, self._content("commit", lv, h - 1, parent["id"]), sig):
                    return False, "bad_last_commit_signature"
                good += 1
            if good < q_prev:
                return False, "last_commit_below_quorum"
        evs = mech.get("evidence", [])
        if not isinstance(evs, list) or len(evs) > 5:
            return False, "bad_evidence_list"
        for ev in evs:
            ok, why = self._check_evidence(ev, md)
            if not ok:
                return False, "bad_evidence:" + why
        return True, "ok"

    def _check_evidence(self, ev, md):
        try:
            off, kind, v, h = ev["offender"], ev["kind"], ev["v"], ev["h"]
            (bid_a, sig_a), (bid_b, sig_b) = ev["a"], ev["b"]
            pub = self.node.validators[off]
            name = KIND_NAME[kind]
        except (KeyError, TypeError, ValueError):
            return False, "malformed"
        if not self._known_institution(md, off):
            return False, "not_accredited"
        if off in md["suspended"]:
            return False, "already_suspended"
        if bid_a == bid_b:
            return False, "not_conflicting"
        if not (verify(pub, self._content(name, v, h, bid_a), sig_a)
                and verify(pub, self._content(name, v, h, bid_b), sig_b)):
            return False, "bad_signature"
        return True, "ok"

    def verify_proof(self, block, parent, chain):
        ok, why = self._check_header(block, parent, chain)
        if not ok:
            return False, why
        md = chain.state_at(parent["id"]).mech_data
        _, _, committee = self._committee_for(block, md, parent["id"])
        members = [m for m in committee if m not in md["suspended"]]
        k = len(committee)
        q = 2 * ((k - 1) // 3) + 1
        cert = block.get("cert")
        if not isinstance(cert, dict):
            return False, "missing_commit_certificate"
        h, bid, v = block["header"]["height"], block["id"], cert.get("v")
        good = set()
        for s, sig in cert.get("commits", {}).items():
            pub = self.node.validators.get(s)
            if s in members and pub and verify(pub, self._content("commit", v, h, bid), sig):
                good.add(s)
        if len(good) < q:
            return False, "insufficient_commits"
        return True, "ok"

    # --------------------------------------------------- state transition
    def apply_block_to_state(self, state, block):
        md = state.mech_data
        hdr = block["header"]
        mech = hdr.get("mech", {})
        H = hdr["height"]
        st, susp = md["standing"], md["suspended"]
        rec = mech.get("recovery")
        if rec:   # R2: certificate already validated by check_block
            md["committee"] = sorted((set(md["committee"]) - set(rec["remove"])) | set(rec["add"]))
            removals = md.setdefault("recovery_removals", {})
            for m in rec["remove"]:
                st[m] = 0
                removals[m] = removals.get(m, 0) + 1
                if removals[m] >= 2:
                    susp[m] = {"height": H, "reason": "repeated_withholding"}
            md.setdefault("recoveries", []).append(
                {"height": H, "remove": list(rec["remove"]), "add": list(rec["add"])})
        current = md["committee"]
        signed = set((mech.get("last_commit") or {}).keys())
        for m in md["last_committee"]:
            if m in signed:
                st[m] = min(self.max_standing, st.get(m, 0) + self.reward_sign)
            else:
                st[m] = max(0, st.get(m, 0) - self.penalty_miss)
                md["missed"][m] = md["missed"].get(m, 0) + 1
        p = hdr["proposer"]
        st[p] = min(self.max_standing, st.get(p, 0) + self.reward_propose)
        removed_now = set(rec["remove"]) if rec else set()
        for i in self.accredited_list(md):
            if i not in current and i not in susp and i not in removed_now \
                    and st.get(i, 0) < self.init_standing:
                st[i] = min(self.init_standing, st.get(i, 0) + self.recovery)
        for ev in mech.get("evidence", []):
            susp[ev["offender"]] = {"height": H, "reason": f"double_sign:{ev['kind']}"}
            st[ev["offender"]] = 0
        md["last_committee"] = list(current)
        if H % self.E == 0:
            md["committee"] = self.elect(md)

    # ---------------------------------------------------------- messages
    def is_member(self):
        return self.node.name in self.replicas

    def _withholding(self):
        """Attack: once all colluders sit on the committee they stop voting and proposing."""
        if byzantine_mode(self) != "takeover":
            return False
        cfg = self.params.get("takeover") or {}
        allies = set(cfg.get("allies", [self.node.name]))
        active = bool(cfg.get("withhold")) and allies <= set(self.committee)
        if active and not getattr(self, "withhold_logged", False):
            self.withhold_logged = True
            self.node.log("byzantine_action", "", self.node.chain.tip_height(),
                          "withhold_start;allies_hold_seats=" + ",".join(sorted(allies)))
        return active

    async def on_message(self, msg, reply):
        t = msg.get("t")
        if t in ("hybrid_info", "hybrid_plan", "hybrid_recover"):
            await reply(self._governance_request(msg))
            return
        if msg.get("t") == "pbft" and self._withholding():
            return
        if msg.get("t") == "pbft":
            sender, kind = msg.get("from"), msg.get("k")
            v, h, bid, sig = msg.get("v"), msg.get("h"), msg.get("id"), msg.get("sig")
            tip_h = self.node.chain.tip_height()
            if not self.is_member():
                # observer: never votes; follows view changes and fetches blocks it lacks
                if not isinstance(h, int) or not isinstance(v, int):
                    return
                self.max_seen_h = max(self.max_seen_h, h)          # L-015
                if h == tip_h + 1:
                    self.catching_up = False
                if h > tip_h + 1:
                    await self._maybe_sync(sender)
                if kind == "vc" and self._sig_ok(sender, "viewchange", v, h, "-", sig):
                    await self._on_viewchange(v, msg, sender)
                return
            if kind == "pp" and h == tip_h + 1 and sender not in self.replicas:
                self.counts["unauthorized_proposals_rejected"] += 1
                self.node.log("hybrid_reject", str(bid), h, f"proposal_from_non_member:{sender}")
            if kind in KIND_NAME and isinstance(h, int) and isinstance(v, int) and h > tip_h - 1:
                self._watch_equivocation(sender, kind, v, h, bid, sig)
        await super().on_message(msg, reply)

    def _participation(self, h):
        """Members that signed a PREPARE for the latest proposal at height h that this
        node itself prepared. Only signature-checked prepares are stored, so a sender
        name cannot be spoofed. A crashed or silently withholding member is missing."""
        own = [(v, bid) for (v, hh, bid), sigs in self.prepares.items()
               if hh == h and self.node.name in sigs]
        if not own:
            return None, []
        v, bid = max(own)
        return v, sorted(self.prepares[(v, h, bid)])

    def _governance_request(self, msg):
        """Read-only status for the bodies' monitor, the deterministic replacement plan,
        and acceptance of a recovery certificate (R2)."""
        chain, node = self.node.chain, self.node
        tip, tip_h = chain.tip, chain.tip_height()
        md = chain.state_at(tip).mech_data
        now = time.time()
        t = msg.get("t")
        if t == "hybrid_info":
            vstar, participants = self._participation(tip_h + 1)
            return {"node": node.name, "final_height": tip_h, "tip": tip, "view": self.view,
                    "committee": self.committee, "round_view": vstar,
                    "participants": participants,
                    "mempool": len(node.mempool), "chain_id": self.seed,
                    "pending_recovery": self.pending_recovery is not None,
                    "accredited": list(self.accredited_list(md)),
                    "suspended": sorted(md["suspended"])}
        if t == "hybrid_plan":
            return {"add": self.recovery_plan(md, list(msg.get("remove") or []))}
        cert = msg.get("cert")
        if not isinstance(cert, dict):
            return {"ok": False, "reason": "recovery_malformed"}
        if isinstance(cert.get("height"), int) and tip_h >= cert["height"]:
            node.log("hybrid_recovery_rejected", "", tip_h, "already_final")
            return {"ok": False, "reason": "already_final", "final_height": tip_h}
        ok, why, new = self._check_recovery(cert, md, tip_h + 1, tip)
        if not ok:
            node.log("hybrid_recovery_rejected", "", tip_h + 1, why)
            return {"ok": False, "reason": why}
        if self.pending_recovery is None or self.pending_recovery.get("view", -1) < cert["view"]:
            self.pending_recovery = cert
            self._set_members(dict(md, committee=new))
            self.view, self.in_view_change, self.vc_target = cert["view"], False, cert["view"]
            self.last_progress = now
            self.reproposal.pop(tip_h + 1, None)
            self.counts["recoveries_applied"] += 1
            node.log("hybrid_recovery_applied", "", tip_h + 1,
                     f"remove={','.join(cert['remove'])};add={','.join(cert['add'])};view={cert['view']}")
        return {"ok": True, "reason": "applied", "committee": new}

    def _watch_equivocation(self, sender, kind, v, h, bid, sig):
        key = (sender, kind, v, h)
        first = self.seen_votes.get(key)
        if first is None:
            self.seen_votes[key] = (bid, sig)
            return
        if first[0] == bid or sender in self.evidence:
            return
        pub = self.node.validators.get(sender)
        name = KIND_NAME[kind]
        if pub and verify(pub, self._content(name, v, h, first[0]), first[1]) \
                and verify(pub, self._content(name, v, h, bid), sig):
            self.evidence[sender] = {"offender": sender, "kind": kind, "v": v, "h": h,
                                     "a": [first[0], first[1]], "b": [bid, sig]}
            self.counts["equivocations_detected"] += 1
            self.node.log("equivocation_detected", str(bid), h, f"{sender};kind={kind};v={v}")

    # ---------------------------------------------------------- proposal
    def header_mech(self, height):
        chain = self.node.chain
        mech = {"view": self.view}
        if self.pending_recovery is not None and self.pending_recovery["height"] == height:
            mech["recovery"] = self.pending_recovery
        tip = chain.tip
        md = chain.state_at(tip).mech_data
        if height >= 2:
            lc = {}
            cert = chain.blocks[tip].get("cert") or {}
            for s, sig in (cert.get("commits") or {}).items():
                lc[s] = [cert.get("v"), sig]
            for (vv, hh, bid), sigs in self.commits.items():
                if hh == height - 1 and bid == tip:
                    for s, sig in sigs.items():
                        lc.setdefault(s, [vv, sig])
            for s, vs in self.recent_commits.get((height - 1, tip), {}).items():
                lc.setdefault(s, vs)
            mech["last_commit"] = {s: vs for s, vs in sorted(lc.items())
                                   if s in md["last_committee"]}
        # evidence stays pending until the offender is suspended on-chain
        evs = [ev for ev in self.evidence.values() if self._check_evidence(ev, md)[0]][:5]
        if evs:
            mech["evidence"] = evs
        return mech

    async def _on_preprepare(self, v, block, sender):
        node = self.node
        if isinstance(block, dict) and v == self.view and not self.in_view_change \
                and sender == self.primary(v):
            prev = block.get("header", {}).get("prev")
            if prev in node.chain.blocks and block.get("header", {}).get("height") == \
                    node.chain.tip_height() + 1:
                try:
                    ok, why = self._check_header(block, node.chain.blocks[prev], node.chain)
                except (KeyError, TypeError):
                    ok, why = False, "malformed_header"
                if not ok:
                    node.log("pbft_reject", block.get("id", ""), block["header"].get("height"), why)
                    return
        await super()._on_preprepare(v, block, sender)

    async def _check_committed(self, v, h, bid):
        chain = self.node.chain
        before = chain.tip
        await super()._check_committed(v, h, bid)
        if chain.tip == before or chain.tip != bid:
            return
        # deliver the certified block to nodes that did not vote on it: the proposer
        # and the first other member (sorted) send it, so one crash does not stop delivery
        voters = list(chain.state_at(bid).mech_data["last_committee"])
        blk = chain.blocks[bid]
        proposer = blk["header"]["proposer"]
        senders = {proposer} | set([m for m in sorted(voters) if m != proposer][:1])
        if self.node.name in senders:
            msg = {"t": "block", "block": blk, "from": self.node.name}
            for peer in self.node.net.peers:
                if peer not in voters:
                    await self.node.net.send(peer, msg)

    def on_best_change(self, added):
        chain = self.node.chain
        tip, tip_h = chain.tip, chain.tip_height()
        for (vv, hh, bid), sigs in self.commits.items():   # keep commits for the new tip
            if hh == tip_h and bid == tip:
                for s, sig in sigs.items():
                    self.recent_commits[(hh, bid)].setdefault(s, [vv, sig])
        super().on_best_change(added)
        cert = chain.blocks[tip].get("cert") or {}
        if isinstance(cert.get("v"), int) and cert["v"] > self.view:
            self.view = cert["v"]          # catch up on the committee's view (observers, rejoiners)
            self.in_view_change = False
        if self.pending_recovery is not None and tip_h >= self.pending_recovery["height"]:
            self.pending_recovery = None
        for key in [k for k in self.recent_commits if k[0] < tip_h]:
            self.recent_commits.pop(key)
        for key in [k for k in self.seen_votes if k[3] < tip_h]:
            self.seen_votes.pop(key)
        self._refresh()

    async def run(self):
        if byzantine_mode(self) == "takeover":
            asyncio.get_event_loop().create_task(self._takeover_votes())
        await super().run()

    async def _takeover_votes(self):
        """Attack: a colluding institution controls the keys of captured voters (e.g. all
        student councils) and casts their ballots only for the colluding institutions."""
        from framework.crypto import KeyPair
        from framework.model import make_tx
        await asyncio.sleep(5)
        cfg = self.params.get("takeover") or {}
        allies = list(cfg.get("allies", [self.node.name]))
        for voter in cfg.get("captured_voters", []):
            keys = KeyPair.from_seed_text(f"{self.node.cfg['key_seed']}/{voter}")
            body = {"type": "VOTE", "candidates": allies, "issuer": voter,
                    "nonce": f"takeover-{voter}", "created": time.time()}
            tx = make_tx(body, keys)
            ok, reason = await self.node.receive_tx(tx, "byzantine")
            self.node.log("byzantine_action", tx["id"], self.node.chain.tip_height(),
                          f"takeover_vote;voter={voter};allies={','.join(allies)};accepted={ok}:{reason}")

    def stats(self):
        md = self.node.chain.state_at(self.node.chain.tip).mech_data
        return dict(super().stats(), committee=self.committee, committee_size=self.n,
                    standing=md["standing"], suspended=md["suspended"], missed=md["missed"],
                    recoveries=md.get("recoveries", []),
                    evidence_pending=len(self.evidence))
