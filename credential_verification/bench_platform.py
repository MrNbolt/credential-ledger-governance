"""Platform-level timing: how long the complete lifecycle takes through the
gateway, including signing, consensus and the wait for finality.

Start a platform (python -m credential_verification.demo --port 8093), then:
    python -m credential_verification.bench_platform --url http://127.0.0.1:8093 --run_dir <run>
Measures, sequentially (one user at a time, so the times are per-request latencies,
not capacity): institution registration (on-chain), 50 issuances, 200 verifications,
20 revocations, 20 verifications after revocation. Writes <run>/bench_platform.json.
Local processes on one machine: functional timing, not a Docker measurement.
"""
import argparse
import json
import os
import statistics as st
import time

from credential_verification.e2e_test import http


def timed(fn):
    t = time.perf_counter()
    r = fn()
    return r, time.perf_counter() - t


def summary(xs):
    xs = sorted(xs)
    return {"n": len(xs), "median_s": st.median(xs), "mean_s": st.mean(xs),
            "p95_s": xs[int(0.95 * (len(xs) - 1))], "max_s": xs[-1]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--run_dir", required=True)
    a = ap.parse_args()
    url = a.url
    reg = open(os.path.join(a.run_dir, "gateway", "regulator_token.txt")).read().strip()
    (s, inst), t_reg = timed(lambda: http(url, "POST", "/api/institutions",
                                          {"name": "Benchmark Institute"}, reg))
    tok = inst["token"]
    pkgs, t_issue, t_verify, t_revoke, t_after = [], [], [], [], []
    for i in range(50):
        _, stu = http(url, "POST", "/api/students", {"full_name": f"Student {i}", "birth_date":
                                                     "2004-01-01", "programme": "BSc"}, tok)
        (s, c), t = timed(lambda: http(url, "POST", "/api/credentials", {
            "student_id": stu["student_id"], "ctype": "degree", "title": f"BSc {i}",
            "award_date": "2026-07-01"}, tok))
        assert s == 200 and c["final"], c
        t_issue.append(t)
        pkgs.append(c["package"])
    for i in range(200):
        (s, v), t = timed(lambda: http(url, "POST", "/api/verify", pkgs[i % 50]))
        assert v["result"] == "valid", v
        t_verify.append(t)
    for p in pkgs[:20]:
        (s, r), t = timed(lambda: http(url, "POST", f"/api/credentials/{p['cred_id']}/revoke",
                                       {"reason": "other"}, tok))
        assert s == 200 and r["final"], r
        t_revoke.append(t)
    for p in pkgs[:20]:
        (s, v), t = timed(lambda: http(url, "POST", "/api/verify", p))
        assert v["result"] == "revoked", v
        t_after.append(t)
    out = {"register_institution_s": t_reg, "issue_until_final": summary(t_issue),
           "verify": summary(t_verify), "revoke_until_final": summary(t_revoke),
           "verify_after_revocation": summary(t_after),
           "db_bytes": os.path.getsize(os.path.join(a.run_dir, "gateway", "platform.sqlite3"))}
    with open(os.path.join(a.run_dir, "bench_platform.json"), "w") as f:
        json.dump(out, f, indent=1)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
