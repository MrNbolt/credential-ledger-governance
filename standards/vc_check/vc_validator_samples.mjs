// Samples for the 1EdTech Open Badges 3.0 public validator (Journal paper 2, item 23).
// Same OpenBadgeCredential as vc_check.mjs, but the issuer is a did:key so that an external
// validator can resolve the verification key from the identifier. Two variants:
//   A: with the BitstringStatusListEntry pointing to the test ledger's (offline) list URL
//   B: identical but without credentialStatus
// Both are verified locally (proof only) before they are written.
// Run: node vc_validator_samples.mjs out_validator/
import * as vc from '@digitalbazaar/vc';
import {DataIntegrityProof} from '@digitalbazaar/data-integrity';
import {cryptosuite as eddsaRdfc2022} from '@digitalbazaar/eddsa-rdfc-2022-cryptosuite';
import * as Ed25519Multikey from '@digitalbazaar/ed25519-multikey';
import * as didKey from '@digitalbazaar/did-method-key';
import * as credCtx from '@digitalbazaar/credentials-context';
import * as diCtx from '@digitalbazaar/data-integrity-context';
import * as mkCtx from '@digitalbazaar/multikey-context';
import didCtx from 'did-context';
import obCtx from '@digitalcredentials/open-badges-context';
import {createHash} from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

const outDir = process.argv[2];
fs.mkdirSync(outDir, {recursive: true});
const docs = new Map();
for(const m of [credCtx.contexts, diCtx.contexts, mkCtx.contexts, didCtx.contexts,
  obCtx.contexts]) {
  for(const [u, d] of m) {
    docs.set(u, d);
  }
}
const resolver = didKey.driver();
resolver.use({multibaseMultikeyHeader: 'z6Mk', fromMultibase: Ed25519Multikey.from});
const documentLoader = async url => {
  if(docs.has(url)) {
    return {contextUrl: null, documentUrl: url, document: docs.get(url)};
  }
  if(url.startsWith('did:key:')) {
    return {contextUrl: null, documentUrl: url, document: await resolver.get({url})};
  }
  throw new Error(`not available offline: ${url}`);
};

const seed = createHash('sha256').update('vccheck/INST-01').digest();
const kp = await Ed25519Multikey.generate({seed});
const did = `did:key:${kp.publicKeyMultibase}`;
kp.controller = did;
kp.id = `${did}#${kp.publicKeyMultibase}`;
const suite = new DataIntegrityProof({signer: kp.signer(), cryptosuite: eddsaRdfc2022});

const BASE = 'https://ledger.example';
const base = {
  '@context': ['https://www.w3.org/ns/credentials/v2',
    'https://purl.imsglobal.org/spec/ob/v3p0/context-3.0.3.json'],
  id: `${BASE}/credentials/CRED-1-000014`,
  type: ['VerifiableCredential', 'OpenBadgeCredential'],
  issuer: {id: did, type: ['Profile'], name: 'INST-01 (synthetic test institution)'},
  validFrom: '2026-06-30T00:00:00Z',
  name: 'Bachelor of Technology (synthetic)',
  credentialSubject: {
    type: ['AchievementSubject'],
    identifier: [{type: 'IdentityObject', identityHash: 'sha256$' +
      createHash('sha256').update('student-of-CRED-1-000014').digest('hex'),
    identityType: 'identifier', hashed: true, salt: 'synthetic'}],
    achievement: {id: `${BASE}/achievements/btech`, type: ['Achievement'],
      name: 'Bachelor of Technology', description: 'Synthetic degree for testing.',
      criteria: {narrative: 'Completion of the programme (synthetic).'},
      achievementType: 'BachelorDegree'}
  }
};
const variants = {
  A_with_status: {...base, credentialStatus: {id: `${BASE}/status/INST-01/revocation#13`,
    type: 'BitstringStatusListEntry', statusPurpose: 'revocation', statusListIndex: '13',
    statusListCredential: `${BASE}/status/INST-01/revocation`}},
  B_without_status: base
};
for(const [name, cred] of Object.entries(variants)) {
  const signed = await vc.issue({credential: structuredClone(cred), suite, documentLoader});
  const res = await vc.verifyCredential({credential: signed,
    suite: new DataIntegrityProof({cryptosuite: eddsaRdfc2022}), documentLoader,
    checkStatus: async () => ({verified: true})});
  console.log(name, 'local proof verification:', res.verified,
    res.verified ? '' : JSON.stringify(res.error).slice(0, 300));
  fs.writeFileSync(path.join(outDir, `${name}.json`), JSON.stringify(signed, null, 1));
}
console.log('issuer', did);
