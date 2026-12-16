"""Web-layer attacks on the verification platform gateway (SEC-7).

Start a platform first (python -m credential_verification.demo --port 8091), then:
    python -m security.gateway_attacks --url http://127.0.0.1:8091 --run_dir <run folder>
Results: <run folder>/gateway_attacks.json. Local, 127.0.0.1 only.
"""
import argparse
import json
import os
import secrets
import time
import urllib.error
import urllib.request

RESULTS = []


def http(url, method, path, body=None, token=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url + path, method=method, data=data,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def j(b):
    try:
        return json.loads(b)
    except ValueError:
        return {"raw": b[:120].decode(errors="replace")}


def record(test, expected, ok, evidence):
    RESULTS.append({"test": test, "expected": expected, "passed": bool(ok), "evidence": evidence})
    print(f"[{'PASS' if ok else 'FAIL'}] {test}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--run_dir", required=True)
    a = ap.parse_args()
    url = a.url
    reg = open(os.path.join(a.run_dir, "gateway", "regulator_token.txt")).read().strip()

    # W2 stored script in an institution name (rendered by the page later)
    s, b = http(url, "POST", "/api/institutions",
                {"name": "<img src=x onerror=alert(1)><script>alert(2)</script>"}, reg)
    inst = j(b)
    itok = inst.get("token")
    record("W2a script in institution name is stored as data", "200, name unchanged in JSON",
           s == 200 and "<script>" in inst.get("name", ""), {"status": s})

    # W1 SQL injection through every free-text field and the credential id
    inj = "Robert'); DROP TABLE students;--"
    s, b = http(url, "POST", "/api/students", {"full_name": inj, "birth_date": "2003-01-01",
                                               "programme": "' OR '1'='1"}, itok)
    sid = j(b).get("student_id")
    s2, b2 = http(url, "POST", "/api/students", {"full_name": "After Injection",
                                                 "birth_date": "2003-01-02", "programme": "x"}, itok)
    record("W1a SQL injection in student fields", "stored literally; table still works",
           s == 200 and s2 == 200, {"first": s, "second": s2})
    s, b = http(url, "POST", "/api/credentials", {"student_id": sid, "ctype": "degree",
                                                  "title": "x'); DELETE FROM credentials;--",
                                                  "award_date": "2026-07-01"}, itok)
    cred = j(b)
    pkg = cred.get("package", {})
    s, b = http(url, "POST", "/api/verify", {"cred_id": "' OR '1'='1", "document": pkg.get("document"),
                                             "salt": pkg.get("salt")})
    record("W1b SQL-style credential id in verification", "result unknown (no match)",
           j(b).get("result") == "unknown", j(b).get("result"))
    s, b = http(url, "GET", "/api/credentials", None, itok)
    record("W1c credentials table intact after injection attempts", "1 credential listed",
           s == 200 and len(j(b).get("credentials", [])) == 1, {"status": s})

    # W3 oversized and malformed bodies
    s, b = http(url, "POST", "/api/verify", raw=b"{" + b"a" * (300 * 1024) + b"}")
    record("W3a 300 KB body", "413", s == 413, {"status": s})
    s, b = http(url, "POST", "/api/verify", raw=b"{not json")
    record("W3b malformed JSON", "400", s == 400, {"status": s})
    s, b = http(url, "POST", "/api/verify", raw=b"[1,2,3]")
    record("W3c JSON that is not an object", "400", s == 400, {"status": s})

    # W4 path traversal and unknown paths
    for p in ("/../credential_verification/gateway.py", "/web/../gateway.py", "/%2e%2e/%2e%2e/etc/passwd",
              "/api/../../regulator_token.txt"):
        s, b = http(url, "GET", p)
        record(f"W4 path traversal {p}", "404, no file content", s == 404 and b"def " not in b
               and b"root:" not in b, {"status": s})

    # W5 token guessing
    t0, codes = time.time(), {}
    for _ in range(2000):
        s, _ = http(url, "GET", "/api/credentials", None, secrets.token_urlsafe(24))
        codes[s] = codes.get(s, 0) + 1
    record("W5 2,000 random token guesses", "all 401; note: no lockout or rate limit",
           codes == {401: 2000}, {"codes": codes, "seconds": round(time.time() - t0, 1),
                                  "guesses_per_s": round(2000 / (time.time() - t0))})

    # W6 role escalation
    s, b = http(url, "POST", "/api/verifiers", {"label": "x"}, itok)
    record("W6a institution calls a regulator endpoint", "403", s == 403, {"status": s})
    s, b = http(url, "POST", "/api/credentials", {"student_id": sid, "ctype": "degree",
                                                  "title": "y"}, reg)
    record("W6b regulator issues a credential", "403 (only institutions issue)", s == 403, {"status": s})
    s, b = http(url, "POST", "/api/credentials", {"student_id": sid, "ctype": "degree", "title": "y"},
                itok + "x")
    record("W6c altered token", "401", s == 401, {"status": s})

    # W2b: the page renders the stored script without running it
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            br = pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
            pg = br.new_page()
            dialogs = []
            pg.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
            pg.goto(url + "/")
            pg.fill("#regTok", reg)
            pg.fill("#instName", "<img src=x onerror=alert(3)>")
            pg.click("text=Register institution on the chain")
            pg.wait_for_function("document.querySelector('#regOut').textContent.length > 5",
                                 timeout=30000)
            pg.fill("#pkg", json.dumps({"cred_id": "<img src=x onerror=alert(4)>",
                                        "document": {"a": "<script>alert(5)</script>"},
                                        "salt": "00" * 16}))
            pg.click("button:text-is('Verify')")
            time.sleep(2)
            br.close()
        record("W2b script payloads shown in the page do not execute", "no dialog", not dialogs,
               {"dialogs": dialogs})
    except ImportError:
        record("W2b script payloads shown in the page do not execute", "browser check", False,
               "playwright not available: inconclusive")

    passed = sum(r["passed"] for r in RESULTS)
    with open(os.path.join(a.run_dir, "gateway_attacks.json"), "w") as f:
        json.dump({"passed": passed, "total": len(RESULTS), "tests": RESULTS}, f, indent=1)
    print(f"{passed}/{len(RESULTS)}")


if __name__ == "__main__":
    main()
