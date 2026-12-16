# W3C VC 2.0 / Open Badges 3.0 check of issuer succession (Journal paper 2, item 23)

Shows, with open-source verifiers, what happens to credential status when an issuer leaves the
ledger and the regulator names a successor (SUCCESSOR transaction, scenario G3).

- `ledger_view.py` reads a stored, final chain (`chain_blocks.json` of node-01 in run
  `results/20261204-113657_hybrid_10n_500tx_r4`, scenario G3) and lists issuances, revocations
  and governance events with their heights. In that chain the regulator named INST-02 as
  INST-01's successor at height 10, and INST-02 revoked CRED-1-000003 at height 14.
- `vc_check.mjs` issues four of INST-01's credentials as Open Badges 3.0 OpenBadgeCredentials
  (W3C VC Data Model 2.0, Data Integrity `eddsa-rdfc-2022`) with a `BitstringStatusListEntry`,
  builds the status list from the ledger view, and verifies each credential with
  `@digitalbazaar/vc` 7.3.0 and `@digitalbazaar/vc-bitstring-status-list` 2.0.1 under three
  verifier policies (strict = library default issuer match; permissive = no issuer check;
  ledger = accept the issuer or the successor that the ledger names) in four steps:
  S0 issuer's own list; S1 exited issuer's last list still served; S2 successor publishes the
  ledger-derived list; S3 a non-successor publishes a list revoking every sample.
  Runs offline (`node vc_check.mjs ledger_view.json out`).
- `vc_validator_samples.mjs` issues the same credential with a did:key issuer for the 1EdTech
  Open Badges 3.0 validator (variant A with status entry, B without). Reports in
  `out_validator/validator_reports.json`.

All data are synthetic; no personal data. Node.js 22, packages pinned in `package-lock.json`
(`npm ci` to reproduce).
