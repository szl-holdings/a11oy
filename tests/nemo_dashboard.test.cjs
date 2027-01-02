// SPDX-License-Identifier: Apache-2.0
// Run with node --test tests/nemo_dashboard.test.cjs. No network or browser required.
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const html = readFileSync(join(__dirname, '../web/nemo.html'), 'utf8');
// Extract our two named inline script blocks from the checked-in fixture.
function script(id) {
  const tag = '<script id="' + id + '">';
  const start = html.indexOf(tag);
  const end = html.indexOf('</script>', start);
  assert.ok(start >= 0 && end > start);
  return html.slice(start + tag.length, end);
}
const dashboard = script('nemo-dashboard');
const visualization = script('nemo-visualization');

function diag() {
  return {
    checked_at: new Date().toISOString(), status: 'ok',
    runtime: {
      schema: 'szl.nemo.runtime-status/v1', state: 'READY', transport: 'OLLAMA_LOOPBACK',
      upstream_manifest_match: true, recipe_manifest_match: true,
      upstream_registry_manifest_sha256: 'a'.repeat(64), expected_registry_manifest_sha256: 'a'.repeat(64),
      served_model_digest: 'b'.repeat(64), expected_recipe_sha256: 'b'.repeat(64),
    },
    tiers: {tiers: [{tier_id: 'sovereign-local', sovereign: false, probe_note: {state: 'READY'}}]},
  };
}

async function openPanel(reply, respond=()=>({})) {
  const requests = [], events = {}, pulses = [];
  const node = id => ({style: {}, dataset: {}, appendChild() {},
    addEventListener(type, fn) { (events[id] ||= {})[type] = fn; }});
  const controls = Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)].map(m => [m[1], node(m[1])]));
  const timers = new Set();
  const context = vm.createContext({
    document: {getElementById: k => controls[k], querySelectorAll: () => [], createElement: node},
    window: {addEventListener() {}, SZLHolo:{
      capabilities:()=>({mode:'fixture'}),
      createScene:()=>({addGraph(){},addTrustSphere(){},setLambda(){},start(){},
        stop(){}, dispose(){}, signPulse(id){pulses.push(id);}}),
    }}, AbortController, TextDecoder, atob, setInterval(){return 1;}, clearInterval(){},
    setTimeout(fn) { timers.add(fn); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
    async fetch(url, options = {}) {
      requests.push({url, options});
      return {ok: true, json: async () => {
        if (url.endsWith('/_diag')) return reply;
        if (url.endsWith('/card')) return {base: {}, version: 'fixture'};
        return respond(url,options);
      }};
    },
  });
  vm.runInContext(visualization,context,{timeout:1500});
  const settled = await vm.runInContext(dashboard, context, {timeout: 1500});
  for (const result of settled) assert.equal(result.status, 'fulfilled', String(result.reason));
  return {controls, requests, timers, context, events, pulses};
}

test('opening is read-only and one observation expires across all panels', async () => {
  const {controls, requests, timers} = await openPanel(diag());
  assert.ok(requests.every(r => (r.options.method || 'GET') === 'GET'));
  assert.equal(requests.filter(r => r.url.endsWith('/_diag')).length, 1);
  assert.equal(requests.find(r => r.url.endsWith('/_diag')).options.cache, 'no-store');
  assert.equal(controls.livelbl.textContent, 'MANIFESTS MATCH');
  assert.equal(controls.c_sov.textContent, 'Unverified');
  assert.doesNotMatch(controls.c_sovsub.textContent, /object Object/);
  assert.equal(timers.size, 1);
  [...timers][0]();
  assert.equal(controls.livelbl.textContent, 'UNAVAILABLE');
  assert.equal(controls.recipeMatch.textContent, 'Unverified');
  assert.equal(controls.tiers.textContent, 'Tier information unavailable');
});

test('unavailable, stale, incomplete and contradictory diagnostics stay unavailable', async () => {
  const {context, controls} = await openPanel(null);
  for (const change of [
    d => { d.runtime.state = 'UNAVAILABLE'; },
    d => { d.checked_at = new Date(Date.now() - 61000).toISOString(); },
    d => { d.checked_at = new Date(Date.now() + 60000).toISOString(); },
    d => { delete d.runtime; },
    d => { d.runtime.recipe_manifest_match = 'true'; },
    d => { d.runtime.served_model_digest = 'f'.repeat(64); },
    d => { d.runtime.expected_registry_manifest_sha256 = 'f'.repeat(64); },
    d => { d.runtime.transport = 'CLOUD'; },
  ]) {
    const row = diag();
    change(row);
    context.showRuntime(row);
    assert.equal(controls.livelbl.textContent, 'UNAVAILABLE');
    assert.equal(controls.runtimeStatus.dataset.ready, 'no');
  }
});

const keyid='c'.repeat(64);

function route(query='review') {
  const result = {
    query, schema:'szl.nemo.governed_route/v1', overall_lambda_advisory:0.86,
    experts:[{expert_id:'governance',title:'Review',lambda_advisory:0.86}],
  };
  return fixtureReceipt(result);
}

function fixtureReceipt(result) {
  const statement = {_signing_identity:{keyid,verify_key_url:'/api/a11oy/cosign.pub'}, ...result};
  return {...result,receipt:{
    signed:true, payloadType:'application/vnd.szl.receipt+json',
    payload:Buffer.from(JSON.stringify(statement)).toString('base64'),
    signatures:[{keyid,sig:'fixture'}],
  }};
}

function verdict() {
  return {
    ok:true, input:'envelope', verdict:'PARTIAL', payloadType:'application/vnd.szl.receipt+json',
    checks:[{check:'signature',status:'VERIFIED',keyid_expected:keyid,
      signatures:[{verified:true,keyid,verified_by:'runtime:/cosign.pub'}]},
      {check:'hash_chain',status:'UNAVAILABLE'}],
  };
}

test('3D is read-only and pulses once per explicit verified route', async () => {
  const {controls,requests,events,context,pulses} = await openPanel(diag(), url => {
    if (url.endsWith('/energy/budget')) return {total_output_bytes:100,total_joules_est:20};
    if (url.endsWith('/route')) return route();
    if (url.endsWith('/verify/receipt')) return verdict();
    return {};
  });
  const posts=()=>requests.filter(r=>r.options.method==='POST');
  controls.q.value='review';
  events.r3d_toggle.click();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(posts().length,0);
  assert.equal(controls.r3d_jtok.textContent,'0.2000 J/byte');
  await events.go.click();
  assert.deepEqual(posts().map(r=>r.url),['/api/a11oy/v1/nemo/route','/api/a11oy/v1/verify/receipt']);
  const {signed,...envelope}=route().receipt;
  assert.deepEqual(JSON.parse(posts()[1].options.body),{envelope});
  assert.equal(controls.r_verify.textContent,'SIGNATURE VERIFIED');
  assert.equal(pulses.length,1);
  events.r3d_toggle.click();
  await context.doRoute('review');
  assert.equal(pulses.length,1);
  assert.equal(posts().filter(r=>r.url.endsWith('/route')).length,2);
});

test('unsigned, unavailable, mismatched and malformed results cannot light the graph', async () => {
  let current, proof;
  const {context,controls,events,pulses}=await openPanel(diag(), url=>{
    if (url.endsWith('/route')) return current;
    if (url.endsWith('/verify/receipt')) return proof;
    return {};
  });
  events.r3d_toggle.click();
  for(const [change,status] of [
    [d=>{delete d.receipt;},'UNSIGNED'],
    [d=>{d.receipt={};},'UNSIGNED'],
    [d=>{d.receipt.signed=false;},'UNSIGNED'],
    [d=>{d.receipt.signatures=['string'];},'UNVERIFIED'],
    [d=>{d.experts[0].title='changed';},'MISMATCH'],
    [()=>{proof=null;},'UNVERIFIED'],
    [()=>{proof={valid:true,signature_valid:true};},'UNVERIFIED'],
    [()=>{proof.verdict='FAIL';},'INVALID'],
    [()=>{proof.checks[0].status='MISMATCH';},'INVALID'],
    [()=>{proof.checks[0].keyid_expected='e'.repeat(64);},'UNVERIFIED'],
    [()=>{proof.checks[0].signatures[0].verified='true';},'UNVERIFIED'],
    [()=>{proof.checks[0].signatures[0].verified_by='legacy';},'UNVERIFIED'],
    [()=>{proof.checks.push(proof.checks[0]);},'UNVERIFIED'],
  ]){
    current=route(); proof=verdict(); change(current);
    await context.doRoute('review');
    assert.equal(controls.r_verify.textContent,status);
    assert.equal(pulses.length,0);
  }
});

test('a valid signature for an unrelated decision cannot verify a plan or delta', async () => {
  const {context,controls}=await openPanel(diag(),url=>{
    if(url.endsWith('/verify/receipt'))return verdict();
    if(url.endsWith('/code'))return {
      schema:'szl.nemo.code_plan/v1',query:'review',restraint:{status:'PENDING'},receipt:route().receipt
    };
    return {schema:'szl.nemo.selfimprove_delta/v1',delta_pct:3,receipt:route().receipt};
  });
  await context.doCode('review');
  await context.doSelfImprove();
  assert.equal(controls.c_verify.textContent,'MISMATCH');
  assert.equal(controls.si_verify.textContent,'MISMATCH');
});

test('pending actions cannot double submit and a failed retry clears prior evidence', async () => {
  for (const [prefix,action,path] of [
    ['r','doRoute','route'],['c','doCode','code'],['si','doSelfImprove','selfimprove']
  ]) {
    let resolve;
    const deferred=new Promise(done=>{resolve=done;});
    let retry=false;
    const {context,controls,requests}=await openPanel(diag(),url=>{
      if(url.endsWith('/verify/receipt'))return deferred;
      if(retry)return null;
      if(url.endsWith('/code'))return fixtureReceipt({
        schema:'szl.nemo.code_plan/v1',query:'review',restraint:{status:'PENDING'}
      });
      if(url.endsWith('/selfimprove'))return {
        ...fixtureReceipt({schema:'szl.nemo.selfimprove_delta/v1',delta_pct:5}),
        voyager_skill_admitted:false,voyager_skill_note:'fixture'
      };
      return route();
    });
    const first=context[action]('review');
    await new Promise(done=>setImmediate(done));
    assert.equal(controls[prefix+'_verify'].textContent,'Checking signature…');
    await context[action]('review');
    assert.equal(requests.filter(r=>r.url.endsWith('/'+path)).length,1);
    resolve(verdict());
    await first;
    assert.equal(controls[prefix+'_verify'].textContent,'SIGNATURE VERIFIED');
    retry=true;
    await context[action]('review');
    assert.equal(controls[prefix+'_verify'].textContent,'—');
    assert.equal(controls[prefix+'_receipt'].textContent,'—');
  }
});
