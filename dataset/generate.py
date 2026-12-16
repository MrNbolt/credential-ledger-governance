"""Synthetic educational-credential dataset generator.

ALL DATA IS SYNTHETIC. Students are identified as STU-000123 with no real
names; institutions are INST-01 ... INST-20. No real personal data is used.

What is hashed, signed and stored:
- Off-chain document: a JSON credential record (student id, programme, award,
  grade, year, issuer). Its SHA-256 over canonical JSON = `doc_hash`.
- On-chain transaction: {type, cred_id, doc_hash, issuer, nonce, created};
  tx id = SHA-256(canonical(body)); signature = Ed25519(institution key, tx id).
- On-chain state: cred_id -> {doc_hash, issuer, status}. No personal data.

Institution keys are derived from the seed (laboratory only) and are NOT
saved: transactions are pre-signed here, so nodes and the client need only
the public registry.

Output (dataset/out/<name>/):
  registry.json      institution id -> Ed25519 public key (goes into genesis)
  documents.jsonl    off-chain credential documents
  workload.jsonl     submission sequence, one record per submission with the
                     expected outcome label
  queries.jsonl      verification requests (genuine / tampered / unknown)
  manifest.json      parameters, category counts, SHA-256 of every file

Usage: python -m dataset.generate --n 1000 --seed 1 --out dataset/out
"""
import argparse
import json
import os
import random

from framework.canon import canonical, hash_obj, sha256_hex
from framework.crypto import KeyPair
from framework.model import make_tx

GENERATOR_VERSION = "1.0"
PROGRAMMES = ["BSc Computer Science", "BTech Mechanical Engineering", "BA Economics",
              "MSc Physics", "MBA", "BCom", "MTech Data Science", "BSc Mathematics",
              "PhD Chemistry", "Diploma Civil Engineering"]
AWARDS = ["Degree", "Provisional Certificate", "Transcript", "Diploma"]
GRADES = ["First Class with Distinction", "First Class", "Second Class", "Pass"]

# Share of submissions per category. Valid ISSUE fills the remainder.
DEFAULT_MIX = {
    "valid_revoke": 0.08,
    "invalid_bad_signature": 0.02,     # transaction fields altered after signing
    "invalid_unknown_issuer": 0.02,    # issuer not in the registry
    "invalid_forged_issuer": 0.02,     # claims INST-x but signed with another key
    "invalid_duplicate_tx": 0.02,      # exact re-submission of a valid transaction
    "invalid_conflicting_issue": 0.02, # second ISSUE of an existing cred_id, new hash
    "invalid_revoke_unknown": 0.01,    # revoke of a credential that never existed
    "invalid_unauthorized_revoke": 0.01,  # revoke by an institution that did not issue it
}


def inst_key(seed, inst):
    return KeyPair.from_seed_text(f"dataset-{seed}/{inst}")


def generate(n, seed, n_inst=20, mix=None, created=0.0):
    mix = dict(DEFAULT_MIX if mix is None else mix)
    rng = random.Random(seed)
    insts = [f"INST-{i:02d}" for i in range(1, n_inst + 1)]
    keys = {i: inst_key(seed, i) for i in insts}
    registry = {i: keys[i].pub_hex for i in insts}
    rogue = KeyPair.from_seed_text(f"dataset-{seed}/ROGUE")

    counts = {k: int(round(v * n)) for k, v in mix.items()}
    counts["valid_issue"] = n - sum(counts.values())
    # revocations / conflicts / duplicates need existing issues to refer to
    assert counts["valid_issue"] >= counts["valid_revoke"] + counts["invalid_conflicting_issue"]

    nonce = 0
    docs, issues = [], []

    def tx(body, signer):
        nonlocal nonce
        nonce += 1
        body = dict(body, nonce=nonce, created=created)
        return make_tx(body, signer)

    for k in range(counts["valid_issue"]):
        inst = rng.choice(insts)
        cred_id = f"CRED-{seed}-{k + 1:06d}"
        doc = {"cred_id": cred_id, "student_id": f"STU-{rng.randrange(1, 10**6):06d}",
               "programme": rng.choice(PROGRAMMES), "award": rng.choice(AWARDS),
               "grade": rng.choice(GRADES), "year": rng.randrange(2015, 2027),
               "issuer": inst}
        docs.append(doc)
        t = tx({"type": "ISSUE", "cred_id": cred_id, "doc_hash": hash_obj(doc), "issuer": inst},
               keys[inst])
        issues.append((t, doc))

    # Base order: all valid issues, then extra records inserted at random
    # positions AFTER the issue they refer to.
    records = [{"kind": "valid_issue", "expected": "accept", "tx": t, "ref": None}
               for t, _ in issues]
    def insert_after(ref_tx, rec):
        """Insert rec at a random position after the record of ref_tx."""
        lo = next(i for i, r in enumerate(records)
                  if r["kind"] == "valid_issue" and r["tx"]["id"] == ref_tx["id"]) + 1
        records.insert(rng.randrange(lo, len(records) + 1), rec)

    revoked = rng.sample(issues, counts["valid_revoke"])
    for t, doc in revoked:
        insert_after(t, {"kind": "valid_revoke", "expected": "accept", "ref": t["id"],
                         "tx": tx({"type": "REVOKE", "cred_id": doc["cred_id"],
                                   "issuer": doc["issuer"]}, keys[doc["issuer"]])})
    revoked_ids = {doc["cred_id"] for _, doc in revoked}
    for t, doc in rng.sample(issues, counts["invalid_conflicting_issue"]):
        fake = dict(doc, grade="First Class with Distinction (altered)")
        insert_after(t, {"kind": "invalid_conflicting_issue", "expected": "reject_or_one_of_pair",
                         "ref": t["id"],
                         "tx": tx({"type": "ISSUE", "cred_id": doc["cred_id"],
                                   "doc_hash": hash_obj(fake), "issuer": doc["issuer"]},
                                  keys[doc["issuer"]])})
    for t, _ in rng.sample(issues, counts["invalid_duplicate_tx"]):
        insert_after(t, {"kind": "invalid_duplicate_tx", "expected": "reject", "ref": t["id"],
                         "tx": dict(t)})
    for _ in range(counts["invalid_bad_signature"]):
        inst = rng.choice(insts)
        good = tx({"type": "ISSUE", "cred_id": f"CRED-{seed}-X{nonce:06d}",
                   "doc_hash": sha256_hex(os.urandom(8)), "issuer": inst}, keys[inst])
        tampered = dict(good, doc_hash=sha256_hex(b"tampered" + good["id"].encode()))
        records.insert(rng.randrange(0, len(records) + 1),
                       {"kind": "invalid_bad_signature", "expected": "reject", "ref": None,
                        "tx": tampered})
    for _ in range(counts["invalid_unknown_issuer"]):
        records.insert(rng.randrange(0, len(records) + 1),
                       {"kind": "invalid_unknown_issuer", "expected": "reject", "ref": None,
                        "tx": tx({"type": "ISSUE", "cred_id": f"CRED-{seed}-U{nonce:06d}",
                                  "doc_hash": sha256_hex(str(nonce).encode()),
                                  "issuer": "INST-99"}, rogue)})
    for _ in range(counts["invalid_forged_issuer"]):
        records.insert(rng.randrange(0, len(records) + 1),
                       {"kind": "invalid_forged_issuer", "expected": "reject", "ref": None,
                        "tx": tx({"type": "ISSUE", "cred_id": f"CRED-{seed}-F{nonce:06d}",
                                  "doc_hash": sha256_hex(str(nonce).encode()),
                                  "issuer": rng.choice(insts)}, rogue)})
    for _ in range(counts["invalid_revoke_unknown"]):
        inst = rng.choice(insts)
        records.insert(rng.randrange(0, len(records) + 1),
                       {"kind": "invalid_revoke_unknown", "expected": "reject_or_expire",
                        "ref": None,
                        "tx": tx({"type": "REVOKE", "cred_id": f"CRED-{seed}-NONE{nonce:06d}",
                                  "issuer": inst}, keys[inst])})
    for t, doc in rng.sample(issues, counts["invalid_unauthorized_revoke"]):
        other = rng.choice([i for i in insts if i != doc["issuer"]])
        insert_after(t, {"kind": "invalid_unauthorized_revoke", "expected": "reject",
                         "ref": t["id"],
                         "tx": tx({"type": "REVOKE", "cred_id": doc["cred_id"], "issuer": other},
                                  keys[other])})

    # Verification requests (read-only queries, not transactions)
    queries = []
    for _, doc in rng.sample(issues, min(len(issues), max(10, n // 10))):
        expect = "revoked" if doc["cred_id"] in revoked_ids else "valid"
        queries.append({"kind": "genuine", "cred_id": doc["cred_id"], "doc_hash": hash_obj(doc),
                        "expected": expect})
        tampered_doc = dict(doc, grade="First Class with Distinction",
                            programme="MBBS" if doc["programme"] != "MBBS" else "MBA")
        queries.append({"kind": "tampered_document", "cred_id": doc["cred_id"],
                        "doc_hash": hash_obj(tampered_doc), "expected": "hash_mismatch"})
    for j in range(max(2, n // 50)):
        queries.append({"kind": "unknown_credential", "cred_id": f"CRED-{seed}-FAKE{j:05d}",
                        "doc_hash": sha256_hex(str(j).encode()), "expected": "unknown"})
    rng.shuffle(queries)
    return registry, docs, records, queries, counts


def write_jsonl(path, rows):
    with open(path, "w") as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, required=True, help="number of submissions")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--institutions", type=int, default=20)
    ap.add_argument("--out", default="dataset/out")
    args = ap.parse_args()
    registry, docs, records, queries, counts = generate(args.n, args.seed, args.institutions)
    out = os.path.join(args.out, f"n{args.n}_seed{args.seed}")
    os.makedirs(out, exist_ok=True)
    files = {"registry.json": None, "documents.jsonl": docs, "workload.jsonl": records,
             "queries.jsonl": queries}
    with open(os.path.join(out, "registry.json"), "w") as f:
        json.dump(registry, f, indent=2, sort_keys=True)
    for name, rows in files.items():
        if rows is not None:
            write_jsonl(os.path.join(out, name), rows)
    manifest = {"generator_version": GENERATOR_VERSION, "n_submissions": len(records),
                "seed": args.seed, "institutions": args.institutions,
                "category_counts": counts, "n_queries": len(queries),
                "synthetic": True,
                "sha256": {name: sha256_hex(open(os.path.join(out, name), "rb").read())
                           for name in files}}
    with open(os.path.join(out, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=2)
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
