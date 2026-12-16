"""Derive a per-issuer credential status view from a stored chain (chain_blocks.json).
Every block in the stored chain is final (final_height == height), so every transaction in it
was accepted by the ledger. Output: JSON with issuances, revocations and governance events,
each with the block height at which it became final."""
import json
import sys

blocks = json.load(open(sys.argv[1]))
view = {"source": sys.argv[1], "issued": [], "revoked": [], "gov": []}
for blk in blocks:
    h = blk["header"]["height"]
    for tx in blk["txs"]:
        t = tx.get("type")
        if t == "ISSUE":
            view["issued"].append({"cred_id": tx["cred_id"], "issuer": tx["issuer"],
                                   "doc_hash": tx["doc_hash"], "height": h})
        elif t == "REVOKE":
            view["revoked"].append({"cred_id": tx["cred_id"], "by": tx["issuer"], "height": h,
                                    "reason": tx.get("reason")})
        elif t == "GOV":
            view["gov"].append({"action": tx["action"], "target": tx["target"],
                                "successor": tx.get("successor"), "signer": tx["issuer"],
                                "height": h})
json.dump(view, open(sys.argv[2], "w"), indent=1)
issuer_of = {x["cred_id"]: x["issuer"] for x in view["issued"]}
print("issued", len(view["issued"]), "revoked", len(view["revoked"]), "gov", view["gov"])
print("revocations not by the original issuer:",
      [r for r in view["revoked"] if issuer_of.get(r["cred_id"]) != r["by"]])
