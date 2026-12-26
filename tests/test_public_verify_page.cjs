// SPDX-License-Identifier: Apache-2.0
// (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');
const html = fs.readFileSync(path.join(__dirname, '../web/verify-receipt.html'), 'utf8');
const script = html.match(/<script>\s*([\s\S]*?)<\/script>/i)[1];

class Element {
  constructor() { this.value=''; this.textContent=''; this.innerHTML=''; this.disabled=false; this.listeners={}; this.children=[]; this.classes=new Set(['hide']); this.classList={add:x=>this.classes.add(x),remove:x=>this.classes.delete(x)}; }
  addEventListener(type, fn) { this.listeners[type]=fn; }
  fire(type) { return this.listeners[type]?.({target:this}); }
  insertAdjacentHTML(_, value) { this.innerHTML += value; }
  appendChild(child) { this.children.push(child); }
  scrollIntoView() {}
  focus() { this.focused=true; }
}
function setup(fetcher=()=>Promise.reject(new Error('offline')), search='') {
  const elements=new Map(), timers=new Map(), replaced=[]; let timerId=0;
  const get=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  const sandbox={TextEncoder,TextDecoder,Uint8Array,URLSearchParams,AbortController,atob,btoa,
    location:{origin:'http://localhost',search},
    window:{crypto:crypto.webcrypto,location:{origin:'http://localhost',pathname:'/verify',search}},
    document:{getElementById:get,createElement:()=>new Element(),addEventListener(){}},history:{replaceState(_state,_title,url){replaced.push(url);}},navigator:{},fetch:fetcher,
    setTimeout(fn){timers.set(++timerId,fn);return timerId;},clearTimeout(id){timers.delete(id);}};
  vm.runInNewContext(script,sandbox,{timeout:1000});
  return {get,timers,replaced,click:id=>get(id).fire('click'),edit:(id,value)=>{get(id).value=value;get(id).fire('input');},
    result:()=>JSON.parse(get('raw').textContent),hidden:()=>get('result').classes.has('hide')};
}
const keyPair=crypto.generateKeyPairSync('ec',{namedCurve:'prime256v1'});
const publicKey=keyPair.publicKey.export({type:'spki',format:'pem'});
function fixture(encoding='ieee-p1363', payload=Buffer.from('{"text":"café Λ","decision":"DENY"}'), payloadType='application/vnd.szl.khipu+json') {
  const type=Buffer.from(payloadType);
  const pae=Buffer.concat([Buffer.from(`DSSEv1 ${type.length} `),type,Buffer.from(` ${payload.length} `),payload]);
  const sig=crypto.sign('sha256',pae,{key:keyPair.privateKey,dsaEncoding:encoding});
  return {payloadType,payload:payload.toString('base64'),signatures:[{keyid:'test-key',sig:sig.toString('base64')}]};
}
function fill(h, envelope=fixture()) { h.get('env').value=JSON.stringify(envelope); h.get('publicKey').value=publicKey; h.get('expectedKeyId').value='test-key'; return envelope; }
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function onlineResult(statuses=['VERIFIED','UNAVAILABLE','UNAVAILABLE'], verdict='PARTIAL') {
  return {ok:true,verdict,checks:['signature','payload_digest','hash_chain'].map((check,i)=>({check,status:statuses[i]}))};
}

for(const encoding of ['ieee-p1363','der']) test(`real ${encoding} DSSE verifies only within supplied-key scope`,async()=>{
  let requests=0; const h=setup(()=>{requests++;throw new Error('network forbidden');}); const env=fill(h,fixture(encoding));
  h.get('expectedDigest').value=crypto.createHash('sha256').update(Buffer.from(env.payload,'base64')).digest('hex');
  await h.click('go'); const result=h.result();
  assert.equal(result.checks[0].status,'VERIFIED'); assert.equal(result.checks[1].status,'VERIFIED');
  assert.equal(result.verdict,'PARTIAL'); assert.equal(result.evidence.authorization,'UNKNOWN');
  assert.equal(result.evidence.signerState,'SIGNED_UNVERIFIED'); assert.equal(result.checks[2].status,'UNAVAILABLE'); assert.equal(requests,0);
});
test('one-byte payload mutation fails signature verification',async()=>{
  const h=setup(), env=fixture(); const bytes=Buffer.from(env.payload,'base64');bytes[2]^=1;env.payload=bytes.toString('base64');fill(h,env);
  await h.click('go'); assert.equal(h.result().verdict,'FAIL'); assert.equal(h.result().checks[0].status,'MISMATCH');
});
test('PAE uses UTF-8 byte lengths for a non-ASCII payload type',async()=>{
  const h=setup();fill(h,fixture('der',Buffer.from('exact bytes'),'application/example;name=Λ'));await h.click('go');
  assert.equal(h.result().checks[0].status,'VERIFIED');assert.equal(h.result().verdict,'PARTIAL');
});
test('matching key id cannot make a signature pass under a different public key',async()=>{
  const h=setup();fill(h);const wrong=crypto.generateKeyPairSync('ec',{namedCurve:'prime256v1'});
  h.get('publicKey').value=wrong.publicKey.export({type:'spki',format:'pem'});await h.click('go');
  assert.equal(h.result().checks[0].status,'MISMATCH');assert.equal(h.result().verdict,'FAIL');
});
test('independent digest mismatch overrides a valid signature',async()=>{
  const h=setup();fill(h);h.get('expectedDigest').value='0'.repeat(64);await h.click('go');assert.equal(h.result().verdict,'FAIL');
});
test('URL-safe payload/signature and share encoding verify exact bytes',async()=>{
  const h=setup(), env=fixture();env.payload=Buffer.from(env.payload,'base64').toString('base64url');env.signatures[0].sig=Buffer.from(env.signatures[0].sig,'base64').toString('base64url');fill(h,env);
  h.get('env').value=Buffer.from(JSON.stringify(env)).toString('base64url');await h.click('go');assert.equal(h.result().checks[0].status,'VERIFIED');
});
test('missing signature is unsigned even with a supplied key',async()=>{
  const h=setup(), env=fixture();env.signatures=[];fill(h,env);await h.click('go');assert.equal(h.result().evidence.signerState,'UNSIGNED');assert.equal(h.result().verdict,'INCONCLUSIVE');
});

for (const kind of ['verified signature', 'unsigned envelope', 'missing public key']) {
  test(`local ${kind} is reported evidence without a live measurement claim`, async () => {
    const h = setup(), env = fixture();
    if (kind === 'unsigned envelope') env.signatures = [];
    fill(h, env);
    if (kind === 'missing public key') h.get('publicKey').value = '';
    await h.click('go');
    const result = h.result();
    const expected = {
      'verified signature': 'VERIFIED',
      'unsigned envelope': 'UNSIGNED-LOCAL',
      'missing public key': 'UNAVAILABLE'
    };
    assert.equal(result.checks[0].status, expected[kind]);
    assert.equal(result.evidence.evidenceClass, 'REPORTED');
    assert.equal(result.evidence.runtimeState, 'NOT_PROBED');
    assert.equal(result.evidence.authorization, 'UNKNOWN');
    assert.match(result.evidence.bound, /Does not establish trusted signer identity/);
  });
}
for(const kind of ['missing type','missing signatures','duplicate key','wrong key','oversize','bad base64','private pem']) test(`${kind} cannot preserve a prior verification`,async()=>{
  const h=setup();fill(h);await h.click('go');assert.equal(h.result().checks[0].status,'VERIFIED');let env=fixture();
  if(kind==='missing type')delete env.payloadType;
  if(kind==='missing signatures')delete env.signatures;
  if(kind==='duplicate key')env.signatures.push(env.signatures[0]);
  if(kind==='wrong key')env.signatures[0].keyid='other';
  if(kind==='bad base64')env.payload='%%%';
  fill(h,env);if(kind==='oversize')h.get('env').value='x'.repeat(262145);
  if(kind==='private pem')h.get('publicKey').value=keyPair.privateKey.export({type:'pkcs8',format:'pem'});
  await h.click('go');assert.equal(h.hidden(),true);assert.match(h.get('status').textContent,/UNAVAILABLE/);assert.equal(h.get('go').disabled,false);
});
test('clear and input edits invalidate even an uncancellable late response',async()=>{
  for(const action of ['clear','edit']){
    let respond;const h=setup(()=>new Promise(r=>respond=r));fill(h);const running=h.click('goOnline');
    if(action==='clear')h.click('clear');else h.edit('env','different input');
    respond({ok:true,json:async()=>onlineResult()});await running;assert.equal(h.hidden(),true);assert.equal(h.get('raw').textContent,'');
  }
});
test('older response cannot overwrite newer verification',async()=>{
  const responses=[];const h=setup(()=>new Promise(r=>responses.push(r)));fill(h);const older=h.click('goOnline');h.edit('rid','new');const newer=h.click('goOnline');
  responses[1]({ok:true,json:async()=>onlineResult(['MISMATCH','UNAVAILABLE','UNAVAILABLE'],'FAIL')});await newer;
  responses[0]({ok:true,json:async()=>onlineResult()});await older;assert.equal(h.result().verdict,'FAIL');
});
test('deadline includes a stalled response body and late success stays hidden',async()=>{
  let body;const h=setup(async()=>({ok:true,json:()=>new Promise(r=>body=r)}));fill(h);const running=h.click('goOnline');await tick();
  [...h.timers.values()][0]();await running;assert.equal(h.hidden(),true);assert.match(h.get('status').textContent,/timed out/);
  body(onlineResult());await tick();assert.equal(h.hidden(),true);assert.equal(h.timers.size,0);
});
test('HTTP errors, malformed checks, and inconsistent PASS all fail closed',async()=>{
  for(const response of [{ok:false,status:503,json:async()=>onlineResult()},
    {ok:true,json:async()=>({ok:true,verdict:'PASS',checks:[]})},
    {ok:true,json:async()=>onlineResult(['VERIFIED','UNAVAILABLE','UNAVAILABLE'],'PASS')}]){
    const h=setup(async()=>response);fill(h);await h.click('goOnline');assert.equal(h.hidden(),true);assert.match(h.get('status').textContent,/UNAVAILABLE/);
  }
});
test('legacy query links warn, scrub address, and never submit verification automatically',()=>{
  let calls=0;const h=setup(()=>{calls++;},'?receipt=abc123');assert.equal(h.get('rid').value,'abc123');assert.equal(calls,0);
  assert.deepEqual(h.replaced,['/verify']);assert.match(h.get('status').textContent,/already reached the hosting edge/);
  const env=setup(()=>{calls++;},'?envelope=abc123');assert.equal(env.get('env').value,'abc123');assert.deepEqual(env.replaced,['/verify']);assert.equal(calls,0);
  const duplicate=setup(()=>{calls++;},'?receipt=abc&receipt=def');assert.equal(duplicate.get('rid').value,'');assert.deepEqual(duplicate.replaced,['/verify']);assert.equal(calls,0);
  const clean=setup(()=>{calls++;},'');assert.deepEqual(clean.replaced,[]);assert.equal(calls,0);
});
test('legacy runtime links are neither rendered nor shown in raw details',async()=>{
  const res=onlineResult();res.shareable_link={by_envelope:'/verify?envelope=secret-test-data',by_receipt_id:'/verify?receipt=secret-test-id'};
  const h=setup(async()=>({ok:true,json:async()=>res}));fill(h);await h.click('goOnline');
  assert.equal(h.result().verdict,'PARTIAL');assert.equal(h.result().shareable_link,undefined);
  assert.doesNotMatch(h.get('raw').textContent,/secret-test/);
  assert.doesNotMatch(html,/data-copy="share(?:Id|Env)"/);
  assert.match(html,/<meta name="referrer" content="no-referrer"/);
});


test('preserved math demonstration distinguishes hidden weak from false friend at policy 0.80',()=>{
  const h=setup();const rows=h.get('demoBody').children;
  assert.equal(rows.length,5);assert.match(rows[3].innerHTML,/hidden_weak/);assert.equal(rows[3].className,'dang');
  assert.match(rows[4].innerHTML,/false_friend/);assert.equal(rows[4].className,'admit');
  assert.match(h.get('liar70').textContent,/0.70.*POLICY 0.80/);
});
for(const action of ['loadAxes','loadFriend','loadLambda','tamper']) test(`demo control ${action} invalidates old results and pending work`,async()=>{
  let respond,requests=0;const h=setup(()=>{requests++;return new Promise(r=>respond=r);});fill(h);
  await h.click('go');assert.equal(h.hidden(),false);h.click(action);assert.equal(h.hidden(),true);assert.equal(requests,0);
  fill(h);const pending=h.click('goOnline');h.click(action);
  respond({ok:true,json:async()=>onlineResult()});await pending;assert.equal(h.hidden(),true);assert.equal(requests,1);
  assert.equal(h.get('go').disabled,false);
});
test('tamper control changes exactly one decoded byte without replacing its signature',()=>{
  const h=setup(),env=fill(h);h.click('tamper');const changed=JSON.parse(h.get('env').value);
  const before=Buffer.from(env.payload,'base64'),after=Buffer.from(changed.payload,'base64');
  assert.equal(before.length,after.length);assert.equal(before.filter((b,i)=>b!==after[i]).length,1);
  assert.deepEqual(changed.signatures,env.signatures);
});

for (const kind of ['trailing DER', 'negative DER scalar', 'noncanonical base64', 'payload byte bound', 'envelope UTF8 bound', 'signature count']) {
  test(`parser rejects ${kind} without preserving a prior verdict`, async () => {
    const h = setup();
    fill(h);
    await h.click('go');
    assert.equal(h.result().checks[0].status, 'VERIFIED');
    const env = fixture('der');
    const expected = {
      'trailing DER': /Unsupported P-256 signature encoding/,
      'negative DER scalar': /Invalid DER scalar/,
      'noncanonical base64': /Noncanonical or oversized base64 input/,
      'payload byte bound': /Noncanonical or oversized base64 input/,
      'envelope UTF8 bound': /Envelope exceeds 256 KiB/,
      'signature count': /up to 16 signatures/
    };
    if (kind === 'trailing DER') {
      const bytes = Buffer.from(env.signatures[0].sig, 'base64');
      env.signatures[0].sig = Buffer.concat([bytes, Buffer.from([0])]).toString('base64');
    }
    if (kind === 'negative DER scalar') {
      const bytes = Buffer.from(env.signatures[0].sig, 'base64');
      bytes[4] |= 0x80;
      env.signatures[0].sig = bytes.toString('base64');
    }
    if (kind === 'noncanonical base64') env.payload = 'Zh==';
    if (kind === 'payload byte bound') env.payload = Buffer.alloc(131073).toString('base64');
    if (kind === 'signature count') env.signatures = Array(17).fill(env.signatures[0]);
    fill(h, env);
    if (kind === 'envelope UTF8 bound') h.get('env').value = 'é'.repeat(131073);
    await h.click('go');
    assert.equal(h.hidden(), true);
    assert.equal(h.get('raw').textContent, '');
    assert.match(h.get('status').textContent, expected[kind]);
    assert.equal(h.get('go').disabled, false);
  });
}

test('offline DSSE verifies arbitrary binary payload bytes without JSON reinterpretation', async () => {
  let requests = 0;
  const h = setup(() => { requests++; throw new Error('network forbidden'); });
  fill(h, fixture('der', Buffer.from([0xff, 0x00, 0x80, 0x7f])));
  await h.click('go');
  const result = h.result();
  assert.equal(result.checks[0].status, 'VERIFIED');
  assert.equal(result.verdict, 'PARTIAL');
  assert.equal(result.checks[1].status, 'UNAVAILABLE');
  assert.equal(result.checks[2].status, 'UNAVAILABLE');
  assert.equal(result.evidence.authorization, 'UNKNOWN');
  assert.equal(requests, 0);
});

// Public, synthetic test-only DSSE vector and public key from governed-receipt-spec
// 33f1d8f1305bc6b472ff879cf8aea992046151ed, conformance/szl-receipt-v1/
// valid/signature-verified.json (index 0), keys/test-p256.pub. No private key.
test('pinned public conformance sample verifies offline and detects tampering',async()=>{
  const env={"payloadType":"application/vnd.szl.receipt+json","payload":"eyJhY3Rpb24iOiJjb25mb3JtYW5jZS1maXh0dXJlIiwibnMiOiJzemwtcmVjZWlwdC12MSIsInNlcSI6MCwicHJldiI6IjAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAiLCJkaWdlc3QiOiJmMjM4MDFmZGY0NDNkMzEzNWNmZGYwNzg3Njg4ZGNhYzY3ZTIwNDIwOGU4NGE4MTczM2ExODk1NWI4NjI2ZDM1IiwicGF5bG9hZF9kaWdlc3QiOiI1NDhjZmQ0NTVjNzE2MjNkZGNhZmYyZmI5MTY1ZDA2YTE3Mzg0OTAyMGNmNGNiNGFjMGM5Nzc1MGMyYzY1YTM4IiwidHMiOiIyMDI2LTEyLTA1VDA0OjAwOjAwWiIsInByb2ZpbGUiOiJzemwtZ292ZXJuZWQtcmVjZWlwdC1wcm9maWxlL3YxIn0=","signatures":[{"keyid":"szl-receipt-v1-test-only","sig":"MEUCIQDkddpBd8rhqBRZoOE10Tmg8rrkMDyzjfW3qRpvQnPs5AIgWIkfYY40SwTzU8N69nBIl6g61Rl5FK99iXDYNzFXYpU="}],"_pae_sha256":"deeb67d2ea6c5474ead2f6550dec165cf7e1d28ba19e18a999daa2c471bd030e","signed":true};
  const pub="-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE9+c3ZP5iG6hLQXD082Qww2Xf1xe8\n+jePBT6fuzT0fxegIdl6fssh0E9YBMNc1X+npJ/ZyV0xUpRR5HtvhUJU+A==\n-----END PUBLIC KEY-----\n";
  let calls=0; const h=setup(()=>{calls++;throw new Error('network forbidden');});
  h.get('env').value=JSON.stringify(env);h.get('publicKey').value=pub;h.get('expectedKeyId').value='szl-receipt-v1-test-only';
  await h.click('go');assert.equal(h.result().verdict,'PARTIAL');assert.equal(h.result().checks[0].status,'VERIFIED');
  assert.equal(h.result().checks[2].status,'UNAVAILABLE');assert.equal(h.result().checks[3].status,'UNAVAILABLE');
  h.click('tamper');await h.click('go');assert.equal(h.result().verdict,'FAIL');assert.equal(h.result().checks[0].status,'MISMATCH');assert.equal(calls,0);
  await h.click('runSample');
  const [displayed,key]=h.get('sampleData').textContent.split('\n\n');
  assert.deepEqual(JSON.parse(displayed),{payloadType:env.payloadType,payload:env.payload,signatures:env.signatures});
  assert.equal(key,pub.trim());
  assert.equal(h.result().verdict,'PARTIAL');
  assert.equal(h.result().evidence.evidenceClass,'SAMPLE');
  assert.equal(h.result().evidence.sampleModified,false);
  assert.equal(h.result().evidence.runtimeState,'NOT_PROBED');
  assert.equal(h.result().evidence.authorization,'UNKNOWN');
  assert.deepEqual(h.result().checks.map(c=>c.status),['VERIFIED','UNAVAILABLE','UNAVAILABLE','UNAVAILABLE','UNAVAILABLE']);
  assert.match(h.get('resultScope').textContent,/1 of 5/);
  await h.click('compareSample');
  const modified=JSON.parse(h.get('sampleData').textContent.split('\n\n')[0]);
  const before=Buffer.from(env.payload,'base64'),after=Buffer.from(modified.payload,'base64');
  assert.equal(after.length,before.length);
  assert.equal(after.filter((b,i)=>b!==before[i]).length,1);
  assert.deepEqual(modified.signatures,env.signatures);
  assert.equal(h.result().verdict,'FAIL');
  assert.equal(h.result().checks[0].status,'MISMATCH');
  assert.equal(h.result().evidence.sampleModified,true);
  await h.click('compareSample');
  assert.equal(h.result().verdict,'PARTIAL');
  assert.equal(h.result().evidence.sampleModified,false);
  assert.equal(calls,0);
});

test('sample isolates form values, survives invalid inputs and never populates an online request',async()=>{
  const calls=[];
  const h=setup(async(_,request)=>{calls.push(JSON.parse(request.body));return {ok:true,json:async()=>onlineResult()};});
  const form={env:'unparsed user data',rid:'invalid id',publicKey:'unrelated key',expectedKeyId:'different',expectedDigest:'bad'};
  for (const [id,value] of Object.entries(form)) h.edit(id,value);
  await h.click('runSample');await h.click('compareSample');
  for (const [id,value] of Object.entries(form)) assert.equal(h.get(id).value,value);
  assert.equal(h.get('verdict').focused,true);
  h.click('returnToReceipt');
  assert.equal(h.get('env').focused,true);
  assert.equal(h.hidden(),true);
  assert.equal(h.get('sampleData').textContent,'');
  assert.equal(h.get('sampleStatus').textContent,'');
  assert.equal(calls.length,0);
  h.click('clear');await h.click('runSample');await h.click('goOnline');
  assert.equal(calls.length,0);
  assert.equal(h.hidden(),true);
  h.edit('rid','only-this-id');await h.click('runSample');await h.click('goOnline');
  assert.deepEqual(calls,[{receipt_id:'only-this-id'}]);
  assert.equal(h.get('sampleData').textContent,'');
  assert.match(h.get('sourceLabel').textContent,/runtime response/);
});

test('sample supersedes pending online work and is itself invalidated by edits',async()=>{
  let respond;
  const h=setup(()=>new Promise(r=>respond=r));fill(h);
  const online=h.click('goOnline');
  await h.click('runSample');
  respond({ok:true,json:async()=>onlineResult(['VERIFIED','VERIFIED','VERIFIED'],'PASS')});
  await online;
  assert.equal(h.result().verdict,'PARTIAL');
  assert.equal(h.result().evidence.evidenceClass,'SAMPLE');
  const changed=h.click('compareSample');
  h.edit('env','new input');
  await changed;
  assert.equal(h.hidden(),true);
  assert.equal(h.get('sampleData').textContent,'');
  assert.equal(h.get('raw').textContent,'');
  assert.equal(h.get('runSample').disabled,false);
});

test('invalid online-only lookup id cannot block a separate offline check',async()=>{
  const h=setup();fill(h);h.edit('rid','invalid id');
  await h.click('go');assert.equal(h.result().verdict,'PARTIAL');
  await h.click('goOnline');assert.equal(h.hidden(),true);
  assert.match(h.get('status').textContent,/Invalid receipt id/);
});
