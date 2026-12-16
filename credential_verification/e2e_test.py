"""End-to-end tests of the verification platform (P12 workflows 1–10 + negative cases).

Drives the gateway's HTTP API exactly as the web page does, and for attacks that
bypass the gateway, talks to a node directly. Every step records the request, the
expected outcome and the actual reply; the evidence is written to
RUN_DIR/e2e_results.json. Started by `python -m credential_verification.demo --e2e`.
"""
import argparse
import base64
import copy
import hashlib
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request

from framework.crypto import KeyPair
from governance.rules import pop_body
from governance.txbuild import gov_tx, issue_tx, lab_key, revoke_tx

STEPS = []


def http(url, method, path, body=None, token=None):
    req = urllib.request.Request(url + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def node(addr, msg):
    host, port = addr.rsplit(":", 1)
    with socket.create_connection((host, int(port)), timeout=10) as s:
        s.sendall((json.dumps(msg) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf)


def step(no, name, expected, ok, evidence):
    STEPS.append({"step": no, "name": name, "expected": expected, "passed": bool(ok),
                  "evidence": evidence})
    print(f"[{'PASS' if ok else 'FAIL'}] {no} {name}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--run_dir", required=True)
    ap.add_argument("--nodes", required=True)
    a = ap.parse_args()
    url = a.url
    addrs = [x.split("=")[1] for x in a.nodes.split(",")]
    genesis = json.load(open(os.path.join(a.run_dir, "config", "genesis.json")))
    chain_id = genesis["chain_id"]
    reg_tok = open(os.path.join(a.run_dir, "gateway", "regulator_token.txt")).read().strip()

    s, page = 0, None
    try:
        with urllib.request.urlopen(url + "/", timeout=10) as r:
            s, page = r.status, r.read().decode()
    except OSError as e:
        page = str(e)
    step("0", "web page served", "200 and the page title", s == 200 and "verification" in page,
         {"status": s})
    s, h = http(url, "GET", "/api/health")
    step("0b", "gateway reaches a node", "node status", s == 200 and "height" in h, h)

    # 1 institution registers (regulator approves on-chain)
    s, inst = http(url, "POST", "/api/institutions", {"name": "Synthetic Institute of Technology"},
                   reg_tok)
    step("1", "institution registered on the chain (REGISTER_ISSUER)", "200, final",
         s == 200 and inst.get("final"), {k: v for k, v in inst.items() if k != "token"})
    itok = inst.get("token")
    s2, inst2 = http(url, "POST", "/api/institutions", {"name": "Second Synthetic College"}, reg_tok)
    itok2 = inst2.get("token")
    s, r = http(url, "POST", "/api/institutions", {"name": "Fake University"}, itok)
    step("1n", "an institution cannot register institutions", "403", s == 403, r)
    s, r = http(url, "POST", "/api/institutions", {"name": "Fake University"})
    step("1n2", "registration without a token", "401", s == 401, r)

    # attacks on registration that bypass the gateway
    rogue = KeyPair.from_seed_text("rogue-institution-key")
    nonce = f"e2e-{time.time()}"
    tx = gov_tx("REGISTER_ISSUER", "INST-99", "voter-students-1",
                lab_key("run-seed-1", "voter-students-1"), chain_id, nonce,
                extra={"pubkey": rogue.pub_hex,
                       "pop": rogue.sign(pop_body(chain_id, "INST-99", rogue.pub_hex, nonce))})
    r = node(addrs[0], {"t": "submit", "tx": tx})
    step("1a", "student body registers an issuer directly at a node", "rejected gov_not_regulator",
         not r["ok"] and r["reason"] == "gov_not_regulator", r)
    nonce = f"e2e-{time.time()}"
    tx = gov_tx("REGISTER_ISSUER", "INST-98", "voter-regulator-1",
                lab_key("run-seed-1", "voter-regulator-1"), chain_id, nonce,
                extra={"pubkey": rogue.pub_hex, "pop": "00" * 64})
    r = node(addrs[0], {"t": "submit", "tx": tx})
    step("1b", "registration without proof of key possession", "rejected gov_bad_pop",
         not r["ok"] and r["reason"] == "gov_bad_pop", r)

    # student (off-chain, synthetic)
    s, stu = http(url, "POST", "/api/students", {"full_name": "Asha Example", "birth_date":
                                                 "2003-04-17", "programme": "BSc Computer Science"},
                  itok)
    step("S", "synthetic student registered off-chain", "200", s == 200, stu)

    # 2-5 issue, sign, submit, process, record
    s, cred = http(url, "POST", "/api/credentials", {"student_id": stu.get("student_id"),
                                                     "ctype": "degree", "title":
                                                     "Bachelor of Science (Computer Science)",
                                                     "award_date": "2026-07-01", "grade": "First"},
                   itok)
    step("2-5", "credential issued, signed, submitted, final on the chain", "200, final",
         s == 200 and cred.get("final"), {k: cred.get(k) for k in ("cred_id", "doc_hash",
                                                                    "issue_tx", "final", "height")})
    pkg = cred.get("package", {})
    on_chain = node(addrs[-1], {"t": "query", "cred_id": pkg.get("cred_id"),
                                "doc_hash": cred.get("doc_hash")})
    step("5b", "another node holds the record; no personal data in it", "valid, issuer, no name",
         on_chain.get("result") == "valid" and "Asha" not in json.dumps(on_chain), on_chain)

    # duplicate handling
    s, r = http(url, "POST", "/api/credentials", {"student_id": stu.get("student_id"),
                                                  "ctype": "degree", "title":
                                                  "Bachelor of Science (Computer Science)",
                                                  "award_date": "2026-07-01", "grade": "First"},
                itok)
    step("D1", "same award issued twice through the platform", "409 duplicate", s == 409, r)
    tx = issue_tx(pkg.get("cred_id"), "ab" * 32, inst.get("issuer_id"), rogue, "e2e-dup", "degree")
    r = node(addrs[1], {"t": "submit", "tx": tx})
    step("U1", "forged issuance in the institution's name (wrong key)", "rejected bad_signature",
         not r["ok"] and r["reason"] == "bad_signature", r)
    tx = issue_tx("CRED-X-1", "ab" * 32, "INST-97", rogue, "e2e-unreg", "degree")
    r = node(addrs[1], {"t": "submit", "tx": tx})
    step("U2", "issuance by an unregistered issuer", "rejected unknown_issuer",
         not r["ok"] and r["reason"] == "unknown_issuer", r)

    # 6-7 verification
    s, v = http(url, "POST", "/api/verify", pkg)
    step("6-7", "verifier checks the package", "valid", s == 200 and v.get("result") == "valid",
         {"result": v.get("result"), "node": v.get("node_reply", {}).get("node"),
          "issuer": v.get("node_reply", {}).get("issuer")})
    s, vt = http(url, "POST", "/api/verifiers", {"label": "employer-demo"}, reg_tok)
    s, v = http(url, "POST", "/api/verify", pkg, vt.get("token"))
    step("6b", "registered verifier checks the package", "valid",
         s == 200 and v.get("result") == "valid", {"result": v.get("result")})

    # 10 tampered or invalid
    bad = copy.deepcopy(pkg)
    bad["document"]["grade"] = "Distinction"
    s, v = http(url, "POST", "/api/verify", bad)
    step("10a", "altered document (grade changed)", "hash_mismatch",
         v.get("result") == "hash_mismatch", {"result": v.get("result")})
    bad = copy.deepcopy(pkg)
    bad["salt"] = "11" * 16
    s, v = http(url, "POST", "/api/verify", bad)
    step("10b", "wrong salt", "hash_mismatch", v.get("result") == "hash_mismatch",
         {"result": v.get("result")})
    bad = copy.deepcopy(pkg)
    bad["cred_id"] = "CRED-INST-00-000000000000"
    s, v = http(url, "POST", "/api/verify", bad)
    step("10c", "credential id that was never issued", "unknown", v.get("result") == "unknown",
         {"result": v.get("result")})
    s, v = http(url, "POST", "/api/verify", {"cred_id": "x"})
    step("10d", "malformed package", "400", s == 400, v)

    # 8 revocation permissions, then revocation
    s, r = http(url, "POST", f"/api/credentials/{pkg.get('cred_id')}/revoke", {"reason": "other"},
                itok2)
    step("8n", "another institution tries to revoke it via the platform", "404", s == 404, r)
    other_key = KeyPair.from_seed_text("not-the-issuer")
    tx = revoke_tx(pkg.get("cred_id"), inst2.get("issuer_id"), other_key, "e2e-rv", "other")
    r = node(addrs[2], {"t": "submit", "tx": tx})
    step("8n2", "revocation signed by a key that is not the registered issuer's",
         "rejected bad_signature", not r["ok"] and r["reason"] == "bad_signature", r)
    s, r = http(url, "POST", f"/api/credentials/{pkg.get('cred_id')}/revoke",
                {"reason": "error_corrected"}, itok)
    step("8", "issuer revokes with a reason code", "200, final", s == 200 and r.get("final"), r)

    # 9 verification after revocation
    s, v = http(url, "POST", "/api/verify", pkg)
    nr = v.get("node_reply", {})
    step("9", "verification after revocation", "revoked, reason error_corrected",
         v.get("result") == "revoked" and nr.get("revoke_reason") == "error_corrected",
         {"result": v.get("result"), "revoke_reason": nr.get("revoke_reason"),
          "revoked_by": nr.get("revoked_by")})
    s, r = http(url, "POST", f"/api/credentials/{pkg.get('cred_id')}/revoke", {"reason": "other"},
                itok)
    step("9n", "revoking twice", "422 already_revoked", s == 422 and "already_revoked" in
         r.get("error", ""), r)

    # verification history
    s, hist = http(url, "GET", f"/api/credentials/{pkg.get('cred_id')}/history", None, itok)
    results = [x["result"] for x in hist.get("verifications", [])]
    step("H", "issuer reads the verification history", "every verification logged, in order",
         s == 200 and results[:2] == ["valid", "valid"] and results[-1] == "revoked", results)
    s, r = http(url, "GET", f"/api/credentials/{pkg.get('cred_id')}/history", None, itok2)
    step("Hn", "another institution cannot read it", "404", s == 404, r)
    s, r = http(url, "GET", f"/api/credentials/{pkg.get('cred_id')}/history", None, vt.get("token"))
    step("Hn2", "a verifier cannot read it", "403", s == 403, r)

    # F: file credentials (D27): the issued file is bound to the chain by its SHA-256
    pdf = b"%PDF-1.4 synthetic certificate for Asha Example, First Class " + os.urandom(64)
    b64 = lambda d: base64.b64encode(d).decode()
    s, fc = http(url, "POST", "/api/credentials/file", {
        "student_id": stu.get("student_id"), "ctype": "certificate", "title": "Data Science Certificate",
        "award_date": "2026-07-02", "grade": "Pass", "file_name": "cert.pdf", "file_b64": b64(pdf)}, itok)
    step("F1", "credential issued for an uploaded file", "200, final, file hash recorded",
         s == 200 and fc.get("final") and fc.get("file", {}).get("sha256") == hashlib.sha256(pdf).hexdigest(),
         {k: fc.get(k) for k in ("cred_id", "final", "height", "file")})
    proof = fc.get("package", {})
    stored = os.path.join(a.run_dir, "gateway", "files", f"{proof.get('cred_id')}__cert.pdf")
    step("F1b", "issuer keeps the file off-chain; it is not in any node's data",
         "file in gateway folder; node reply has no file name",
         os.path.exists(stored) and "cert.pdf" not in json.dumps(
             node(addrs[-1], {"t": "query", "cred_id": proof.get("cred_id"), "doc_hash": fc.get("doc_hash")})),
         {"stored": os.path.exists(stored)})
    s, v = http(url, "POST", "/api/verify/file", {"proof": proof, "file_b64": b64(pdf)})
    step("F2", "verifier uploads the original file and the proof", "valid, same file",
         s == 200 and v.get("result") == "valid" and v.get("file_matches_proof") is True,
         {"result": v.get("result"), "node": v.get("node_reply", {}).get("node")})
    edited = pdf.replace(b"First Class", b"Distinction")
    s, v = http(url, "POST", "/api/verify/file", {"proof": proof, "file_b64": b64(edited)})
    step("F3", "edited file (grade changed) with the genuine proof", "hash_mismatch",
         v.get("result") == "hash_mismatch" and v.get("file_matches_proof") is False,
         {"result": v.get("result")})
    forged = copy.deepcopy(proof)
    forged["document"]["file"]["sha256"] = hashlib.sha256(edited).hexdigest()
    s, v = http(url, "POST", "/api/verify/file", {"proof": forged, "file_b64": b64(edited)})
    step("F4", "edited file with the proof edited to match it", "hash_mismatch",
         v.get("result") == "hash_mismatch", {"result": v.get("result")})
    forged = copy.deepcopy(proof)
    forged["document"]["holder"]["full_name"] = "Someone Else"
    s, v = http(url, "POST", "/api/verify/file", {"proof": forged, "file_b64": b64(pdf)})
    step("F5", "original file, proof with another holder name", "hash_mismatch",
         v.get("result") == "hash_mismatch", {"result": v.get("result")})
    s, v = http(url, "POST", "/api/verify/file", {"proof": pkg, "file_b64": b64(pdf)})
    step("F6", "file check with the proof of a record-only credential", "400", s == 400, v)
    s, v = http(url, "POST", "/api/verify/file", {"proof": proof, "file_b64": b64(b"x" * (8 * 2**20 + 1))})
    step("F7", "file larger than 8 MB", "400", s == 400, v)
    s, r = http(url, "POST", f"/api/credentials/{proof.get('cred_id')}/revoke", {"reason": "misconduct"}, itok)
    s, v = http(url, "POST", "/api/verify/file", {"proof": proof, "file_b64": b64(pdf)})
    step("F8", "original file after revocation", "revoked, reason misconduct",
         v.get("result") == "revoked" and v.get("node_reply", {}).get("revoke_reason") == "misconduct",
         {"result": v.get("result")})

    # N: the read-only network view used by the live panel (D27)
    s, net = http(url, "GET", "/api/network")
    kinds = {k for b in net.get("blocks", []) for k in b.get("kinds", {})}
    step("N1", "network view: every node online, committee and recent blocks reported",
         "all online, committee non-empty, blocks listed",
         s == 200 and net.get("nodes") and all(n["online"] for n in net["nodes"])
         and net.get("committee") and net.get("blocks"),
         {"online": sum(n["online"] for n in net.get("nodes", [])), "committee": net.get("committee"),
          "recent_kinds": sorted(kinds)})

    passed = sum(x["passed"] for x in STEPS)
    with open(os.path.join(a.run_dir, "e2e_results.json"), "w") as f:
        json.dump({"passed": passed, "total": len(STEPS), "steps": STEPS}, f, indent=1)
    print(f"{passed}/{len(STEPS)} steps passed")
    sys.exit(0 if passed == len(STEPS) else 1)


if __name__ == "__main__":
    main()
