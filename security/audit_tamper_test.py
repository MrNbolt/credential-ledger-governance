"""Tamper tests for the independent audit tool (governance/audit_chain.py).

Copies a run that stored full blocks (dump_chain), alters one stored item per case,
re-runs the audit and records whether it was detected. T0 is the untouched control.

Usage: python security/audit_tamper_test.py RUN_DIR NODE SCRATCH_DIR > result.json
"""
import copy, json, os, shutil, subprocess, sys
R, node, outdir = sys.argv[1], sys.argv[2], sys.argv[3]
blocks = json.load(open(os.path.join(R, "nodes", node, "chain_blocks.json")))
cases = {}
b = copy.deepcopy(blocks); i = next(k for k, x in enumerate(b) if x["txs"]); b[i]["txs"][0]["doc_hash"] = "00" * 32
cases["T1_altered_credential_hash"] = b
b = copy.deepcopy(blocks); c = b[10]["cert"]["commits"]; [c.pop(k) for k in list(c)[:3]]
cases["T2_commit_certificate_below_quorum"] = b
b = copy.deepcopy(blocks)
g = [k for k, x in enumerate(b) if any(t["type"] == "GOV" and t["action"] == "DEACCREDIT" for t in x["txs"])][0]
for t in b[g]["txs"]:
    if t["type"] == "GOV":
        t["approvals"].pop("voter-employers-1"); t["approvals"].pop("voter-employers-2")
cases["T3_governance_approvals_stripped"] = b
b = copy.deepcopy(blocks); del b[5]; cases["T4_block_removed"] = b
out = {}
def run(d):
    p = subprocess.run([sys.executable, "-m", "governance.audit_chain", d, "--node", node],
                       capture_output=True, text=True)
    return p.returncode, json.loads(p.stdout)
for name, bl in cases.items():
    d = os.path.join(outdir, name); shutil.rmtree(d, ignore_errors=True); shutil.copytree(R, d)
    json.dump(bl, open(os.path.join(d, "nodes", node, "chain_blocks.json"), "w"))
    code, r = run(d); out[name] = {"exit": code, "ok": r["ok"], "rejected": r["rejected"]}
d = os.path.join(outdir, "T5_reported_state_hash_altered"); shutil.rmtree(d, ignore_errors=True); shutil.copytree(R, d)
fp = os.path.join(d, "nodes", node, "final_state.json"); fs = json.load(open(fp)); fs["state_hash_final"] = "ab" * 32
json.dump(fs, open(fp, "w"))
code, r = run(d); out["T5_reported_state_hash_altered"] = {"exit": code, "ok": r["ok"],
                                                          "state_hash_final_match": r.get("state_hash_final_match")}
code, r = run(R); out["T0_untouched_control"] = {"exit": code, "ok": r["ok"]}
print(json.dumps(out, indent=1))
