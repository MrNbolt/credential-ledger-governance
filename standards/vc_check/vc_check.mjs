// W3C Verifiable Credentials 2.0 / Open Badges 3.0 check of issuer succession
// (Journal paper 2, item 23; RO3, RO4).
//
// Sample degrees of issuer INST-01 are issued as Open Badges 3.0 OpenBadgeCredentials
// (W3C VC Data Model 2.0) signed with Data Integrity eddsa-rdfc-2022, each with a
// BitstringStatusListEntry. The status bits are derived from a stored, final chain of a
// governance run (scenario G3), via ledger_view.json. The chain records that the regulator
// named INST-02 as INST-01's successor at height 10 and that INST-02 revoked CRED-1-000003
// at height 14.
//
// Verification uses Digital Bazaar's open-source libraries (@digitalbazaar/vc,
// @digitalbazaar/vc-bitstring-status-list) in three verifier policies:
//   strict     - the library default check that the status list issuer equals the
//                credential issuer (verifyMatchingIssuers: true)
//   permissive - no issuer check on the status list (verifyMatchingIssuers: false)
//   ledger     - no library issuer check, but the verifier accepts a status list signed by
//                the credential's issuer or by the successor the ledger names for it
//
// Everything runs offline: contexts, keys and status lists are served by a local document
// loader. All data are synthetic; no personal data are used.
//
// Run: node vc_check.mjs ledger_view.json out/
import * as vc from '@digitalbazaar/vc';
import {DataIntegrityProof} from '@digitalbazaar/data-integrity';
import {cryptosuite as eddsaRdfc2022} from '@digitalbazaar/eddsa-rdfc-2022-cryptosuite';
import * as Ed25519Multikey from '@digitalbazaar/ed25519-multikey';
import {checkStatus, createCredential as createSlCredential, createList}
  from '@digitalbazaar/vc-bitstring-status-list';
import * as credCtx from '@digitalbazaar/credentials-context';
import * as diCtx from '@digitalbazaar/data-integrity-context';
import * as mkCtx from '@digitalbazaar/multikey-context';
import * as bslCtx from '@digitalbazaar/vc-bitstring-status-list-context';
import obCtx from '@digitalcredentials/open-badges-context';
import didCtx from 'did-context';
import {createHash} from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

const [viewPath, outDir] = process.argv.slice(2);
fs.mkdirSync(outDir, {recursive: true});
const view = JSON.parse(fs.readFileSync(viewPath, 'utf8'));

const VC2 = 'https://www.w3.org/ns/credentials/v2';
const OB3 = 'https://purl.imsglobal.org/spec/ob/v3p0/context-3.0.3.json';
const BASE = 'https://ledger.example';             // illustrative host; nothing is fetched

// ---------- document loader (offline) ----------
const docs = new Map();
for(const m of [credCtx.contexts, diCtx.contexts, mkCtx.contexts, bslCtx.contexts,
  didCtx.contexts]) {
  for(const [url, doc] of m) {
    docs.set(url, doc);
  }
}
for(const [url, doc] of obCtx.contexts) {
  docs.set(url, doc);
}
const documentLoader = async url => {
  const key = url.split('#')[0] === url ? url : url;
  if(docs.has(key)) {
    return {contextUrl: null, documentUrl: url, document: docs.get(key)};
  }
  // verification method lookups by fragment id
  const base = url.split('#')[0];
  if(docs.has(base)) {
    const d = docs.get(base);
    const vm = (d.verificationMethod || []).find(v => v.id === url);
    if(vm) {
      return {contextUrl: null, documentUrl: url,
        document: {'@context': mkCtx.CONTEXT_URL, ...vm}};
    }
    return {contextUrl: null, documentUrl: url, document: d};
  }
  throw new Error(`document not available offline: ${url}`);
};

// ---------- issuer keys and controller documents ----------
const sha = s => createHash('sha256').update(s).digest();
const keys = {};
async function makeIssuer(name) {
  const controller = `${BASE}/issuers/${name}`;
  const kp = await Ed25519Multikey.generate({controller, seed: sha(`vccheck/${name}`)});
  kp.id = `${controller}#key-1`;
  const pub = await kp.export({publicKey: true, includeContext: false});
  docs.set(controller, {
    '@context': [didCtx.CONTEXT_URL, mkCtx.CONTEXT_URL],
    id: controller,
    verificationMethod: [{...pub, id: kp.id, controller}],
    assertionMethod: [kp.id]
  });
  keys[name] = kp;
  return kp;
}
for(const n of ['INST-01', 'INST-02', 'INST-03']) {
  await makeIssuer(n);
}
const signSuite = name => new DataIntegrityProof({signer: keys[name].signer(),
  cryptosuite: eddsaRdfc2022});
const verifySuite = new DataIntegrityProof({cryptosuite: eddsaRdfc2022});

// ---------- ledger view ----------
const succ = view.gov.find(g => g.action === 'SUCCESSOR' && g.target === 'INST-01');
const inst01 = view.issued.filter(x => x.issuer === 'INST-01');   // index = issuance order
const indexOf = Object.fromEntries(inst01.map((x, i) => [x.cred_id, i]));
function statusBitsAt(height) {
  // revoked if a revocation of the credential is final at or below `height`
  const bits = inst01.map(() => false);
  for(const r of view.revoked) {
    if(r.cred_id in indexOf && r.height <= height) {
      bits[indexOf[r.cred_id]] = true;
    }
  }
  return bits;
}
function ledgerSuccessorOf(issuerName, height) {
  const g = view.gov.filter(x => x.action === 'SUCCESSOR' && x.target === issuerName &&
    x.height <= height);
  return g.length ? g[g.length - 1].successor : null;
}

// ---------- sample degrees ----------
const succRevoked = view.revoked.find(r => r.cred_id in indexOf && r.by !== 'INST-01');
const selfRevoked = view.revoked.filter(r => r.cred_id in indexOf && r.by === 'INST-01' &&
  r.height < succ.height);
const issuedBefore = inst01.filter(x => x.height < succ.height);
const sampleIds = [...new Set([
  succRevoked.cred_id,
  ...selfRevoked.slice(0, 1).map(r => r.cred_id),
  ...issuedBefore.filter(x => !view.revoked.some(r => r.cred_id === x.cred_id))
    .slice(0, 2).map(x => x.cred_id)
])];

const LIST_URL = `${BASE}/status/INST-01/revocation`;
function degree(credId) {
  const x = inst01[indexOf[credId]];
  return {
    '@context': [VC2, OB3],
    id: `${BASE}/credentials/${credId}`,
    type: ['VerifiableCredential', 'OpenBadgeCredential'],
    issuer: {id: `${BASE}/issuers/INST-01`, type: ['Profile'],
      name: 'INST-01 (synthetic test institution)'},
    validFrom: '2026-06-30T00:00:00Z',
    name: 'Bachelor of Technology (synthetic)',
    credentialSubject: {
      type: ['AchievementSubject'],
      // no personal data: a salted hash of a synthetic student identifier
      identifier: [{type: 'IdentityObject', identityHash: 'sha256$' +
        sha(`student-of-${credId}`).toString('hex'), identityType: 'identifier',
      hashed: true, salt: 'synthetic'}],
      achievement: {
        id: `${BASE}/achievements/btech`, type: ['Achievement'],
        name: 'Bachelor of Technology', description: 'Synthetic degree for testing.',
        criteria: {narrative: 'Completion of the programme (synthetic).'},
        achievementType: 'BachelorDegree'
      }
    },
    evidence: [{type: ['Evidence'], id: `${BASE}/ledger/credentials/${credId}`,
      description: `Ledger record ${credId}, document hash ${x.doc_hash.slice(0, 16)}...`}],
    credentialStatus: {
      id: `${LIST_URL}#${indexOf[credId]}`, type: 'BitstringStatusListEntry',
      statusPurpose: 'revocation', statusListIndex: String(indexOf[credId]),
      statusListCredential: LIST_URL
    }
  };
}

// ---------- status list credential ----------
async function publishList(signer, height, label) {
  const bits = statusBitsAt(height);
  const list = await createList({length: 131072});
  bits.forEach((b, i) => list.setStatus(i, b));
  const sl = await createSlCredential({id: LIST_URL, list, statusPurpose: 'revocation'});
  sl.issuer = `${BASE}/issuers/${signer}`;
  sl.validFrom = '2026-12-15T00:00:00Z';
  const signed = await vc.issue({credential: sl, suite: signSuite(signer), documentLoader});
  docs.set(LIST_URL, signed);
  fs.writeFileSync(path.join(outDir, `statuslist_${label}.json`), JSON.stringify(signed, null, 1));
  return signed;
}

// ---------- verification under three policies ----------
async function verify(cred, policy, height) {
  const opts = {verifyBitstringStatusListCredential: true,
    verifyMatchingIssuers: policy === 'strict'};
  let ledgerNote = null;
  const res = await vc.verifyCredential({
    credential: cred, suite: verifySuite, documentLoader,
    checkStatus: async ({credential, documentLoader: dl, suite}) => {
      if(policy === 'ledger') {
        const slIssuer = docs.get(LIST_URL).issuer;
        const credIssuer = credential.issuer.id;
        const issuerName = credIssuer.split('/').pop();
        const successor = ledgerSuccessorOf(issuerName, height);
        const allowed = slIssuer === credIssuer ||
          (successor && slIssuer === `${BASE}/issuers/${successor}`);
        ledgerNote = allowed ? 'status list signer authorised by ledger' :
          'status list signer not authorised by ledger';
        if(!allowed) {
          return {verified: false, error: new Error(ledgerNote)};
        }
      }
      return checkStatus({credential, documentLoader: dl, suite, ...opts});
    }
  });
  const st = res.statusResult;
  return {
    verified: res.verified,
    revoked: st && st.verified && st.results ? st.results.some(x => x.status === true) : null,
    error: res.verified ? null :
      (res.error?.errors?.[0]?.message || res.error?.message ||
        st?.error?.message || JSON.stringify(res).slice(0, 200)),
    ledgerNote
  };
}

const results = [];
const policies = ['strict', 'permissive', 'ledger'];
async function step(name, description, height) {
  for(const id of sampleIds) {
    const cred = JSON.parse(fs.readFileSync(path.join(outDir, `cred_${id}.json`), 'utf8'));
    const ledgerRevoked = statusBitsAt(height)[indexOf[id]];
    for(const p of policies) {
      const r = await verify(cred, p, height);
      results.push({step: name, description, ledger_height: height, cred_id: id,
        ledger_says_revoked: ledgerRevoked, policy: p, ...r,
        correct: r.verified ? r.revoked === ledgerRevoked : null});
    }
  }
}

// S0: INST-01 issues the degrees and publishes its status list (state before succession)
for(const id of sampleIds) {
  const signed = await vc.issue({credential: degree(id), suite: signSuite('INST-01'),
    documentLoader});
  fs.writeFileSync(path.join(outDir, `cred_${id}.json`), JSON.stringify(signed, null, 1));
}
const h0 = succ.height - 1;
await publishList('INST-01', h0, 'S0_issuer');
await step('S0', 'Issuer INST-01 publishes its own list (before succession)', h0);

// S1: INST-01 has left; its last list stays online while the ledger records the
// successor's revocation (stale list)
const hFinal = Math.max(...view.issued.map(x => x.height), ...view.revoked.map(x => x.height));
await publishList('INST-01', h0, 'S1_stale');
await step('S1', 'Exited issuer\'s last list still served after the successor revoked', hFinal);

// S2: the successor named on the ledger (INST-02) publishes the list derived from the ledger
await publishList('INST-02', hFinal, 'S2_successor');
await step('S2', 'Successor INST-02 publishes the list derived from the ledger', hFinal);

// S3: a non-successor (INST-03) publishes a list that marks every sample as revoked
{
  const list = await createList({length: 131072});
  for(const id of sampleIds) {
    list.setStatus(indexOf[id], true);
  }
  const sl = await createSlCredential({id: LIST_URL, list, statusPurpose: 'revocation'});
  sl.issuer = `${BASE}/issuers/INST-03`;
  sl.validFrom = '2026-12-15T00:00:00Z';
  const signed = await vc.issue({credential: sl, suite: signSuite('INST-03'), documentLoader});
  docs.set(LIST_URL, signed);
  fs.writeFileSync(path.join(outDir, 'statuslist_S3_nonsuccessor.json'),
    JSON.stringify(signed, null, 1));
}
await step('S3', 'Non-successor INST-03 publishes a list revoking every sample', hFinal);

fs.writeFileSync(path.join(outDir, 'vc_check_results.json'), JSON.stringify({
  ledger_source: view.source, successor_event: succ,
  successor_revocation: succRevoked, sample: sampleIds,
  libraries: Object.fromEntries(['vc', 'vc-bitstring-status-list', 'data-integrity',
    'eddsa-rdfc-2022-cryptosuite', 'ed25519-multikey', 'credentials-context'].map(p =>
    [p, JSON.parse(fs.readFileSync(`node_modules/@digitalbazaar/${p}/package.json`)).version])),
  results
}, null, 1));
console.table(results.map(r => ({step: r.step, cred: r.cred_id, ledger_revoked:
  r.ledger_says_revoked, policy: r.policy, verified: r.verified, revoked: r.revoked,
  correct: r.correct, error: r.error ? r.error.slice(0, 60) : ''})));
