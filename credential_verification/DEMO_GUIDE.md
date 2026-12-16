# Live demonstration guide (D27)

A 5–7 minute demonstration of the credential verification platform running on the hybrid consensus network (Approach C). Everything shown is real: nodes are separate Docker containers, every action is a signed transaction finalised by the committee, and every verification answer comes from a node's own copy of the chain. Only the data is synthetic: the institution, the student and the certificate are invented, and the documents say so.

## 1. Before the demonstration (about 3 minutes)

In PowerShell, in `C:\Users\naufi\phd-consensus-research`, with Docker Desktop running:

```
python -m credential_verification.make_compose --nodes 7
```

It prints a run folder and the next commands. Run them in order:

```
docker compose -f "<run folder>\docker-compose.yml" -p eduplatform up -d
python -m credential_verification.demo_setup --run "<run folder>"
```

`demo_setup` does the following, all through the platform's normal API:
- registers *Synthetic University of Example* on the chain;
- creates a verifier token;
- adds the synthetic student Asha Example;
- writes two certificate PDFs into `<run folder>\demo_files`.

It then prints the tokens and the student id. Keep that window visible.

Open **http://127.0.0.1:8080/** in the browser and paste the **institution token** and the **student id** into panel 2.

Why 7 nodes: the committee is then 4 of the 7, so the difference between "accredited node" and "elected committee member" is visible. Committee size follows HYBRID_SPEC: K = 4, f = 1.

## 2. The demonstration

| Step | Do | Say |
|---|---|---|
| 1 | Point to the network panel | "Seven institution nodes, each a separate container. Four are elected to the committee that votes on blocks. Block 1 is the regulator registering this university on the chain." |
| 2 | Panel 2: fill in title, grade *First Class*, choose `certificate_Asha_Example.pdf`, click **Issue credential** | "The institution signs an ISSUE transaction. The committee votes, and the block is final in about a second. Only a salted hash goes on the chain: no name and no file." Point to the new block in the panel. |
| 3 | Click **Download proof file** | "This small proof file is what the student receives with the PDF." |
| 4 | Panel 3: choose the same PDF and the proof file, click **Verify** | Green: *Authentic*. "The gateway hashes the uploaded file, and a node compares the hash with its chain. The answer names the node and the block." |
| 5 | Open both PDFs side by side, then verify `certificate_Asha_Example_EDITED.pdf` with the same proof | Red: *Not authentic*. "One word changed, First Class to Distinction. The hash no longer matches what the institution recorded." |
| 6 | PowerShell: `docker stop eduplatform-node-04-1`, choosing a node marked *committee member* in the panel | The node turns red. "A committee member has crashed." |
| 7 | Issue a second credential, e.g. a transcript | It is still final. "The committee tolerates one failure, as in the crash experiments (E7). If the stopped node was due to propose, the first block waits for the 8-second view change." |
| 8 | `docker start eduplatform-node-04-1` | The node turns green and, within about 5 s, reaches the same final block as the others, even on an idle chain. "A restarted node fetches the blocks it missed from its peers, each with its commit certificate." (Behaviour after the post-evaluation correction D29, L-015; before it, the node waited for new traffic, L-014.) |
| 9 | Optional: Revoke (panel 2, reason *misconduct*), then verify the original PDF again | Red: *Revoked by the issuer*, with the reason code and block. |

When finished: `docker compose -f "<run folder>\docker-compose.yml" -p eduplatform down -v`. The `-v` also removes the gateway database volume of this run. The run folder, with the node logs and the issued files, stays on disk.

## 3. What is real and what is simulated

| Real | Simulated or simplified |
|---|---|
| Separate node containers, TCP messages, Ed25519 signatures, the hybrid committee vote, finality, crash tolerance and catch-up | All nodes on one laptop (no WAN) |
| On-chain institution registration (REGISTER_ISSUER with proof of key possession) | The regulator, institution and student are synthetic |
| Salted hash of the document and of the exact file bytes on the chain; tamper detection by the nodes | The gateway holds institution keys (lab key custody; a deployment would keep keys at each institution) |
| Revocation with reason codes; verification history | Tokens are pasted by hand, with no login system or TLS (local demonstration only) |

## 4. Questions to expect

- **"Is the PDF on the blockchain?"**
  - No. The chain holds the credential id, the issuer, the status, and SHA-256(salt ‖ record), where the record includes the file's SHA-256.
  - The file stays with the institution and the student. Deleting the off-chain copy leaves a hash that cannot be linked to the person.
- **"What stops someone editing both the PDF and the proof?"**
  - The hash on the chain was fixed when the institution issued the credential. Any change to the file, the grade, the name or the salt gives a different hash, and the node answers *not authentic*.
  - This is tested automatically (e2e steps F3–F5).
- **"Why did issuing take 0.2 s here, but you report about 1 s?"** The wait depends on when a credential arrives relative to the last block. The committee proposes a block once it has transactions and the 2 s batch interval since the previous block has passed.
  - On an idle network the block follows almost at once (0.2–0.3 s in the demonstration test, L-013).
  - Right after a block, the wait is close to the full interval: 2.1 s median for back-to-back issuances (L-012).
  - Under a steady stream it is about half the interval on average: the 1.05 s measured in the experiments (E2).
- **"What if two committee members stop?"**
  - With a committee of 4, finality pauses. This is the measured trade-off of a smaller committee (E12).
  - Restarting one of them should let finality resume after a view change (expected from the crash experiments, not part of the automated tests). Approach C's certified recovery (R2) replaces members that stay silent beyond 60 s. It needs signed approval from the regulator and the stakeholder bodies, which is not automated in this demonstration (E13).
- **"Could the gateway lie?"**
  - The gateway builds requests but does not decide the answer: the reply shown is the node's, including its name and chain height.
  - The independent audit tool replays the chain from genesis and checks every node's state (`python -m governance.audit_chain`).

## 5. Evidence

- **Automated end-to-end tests:** 37/37 steps pass (`python -m credential_verification.demo --e2e`). They cover the 27 earlier steps and the 10 added for file credentials and the network view. The chain audit matched (EXPERIMENT_LOG L-013).
- **Implementation:** the file upload and the network panel are recorded in RESEARCH_DECISIONS D27.
