import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import test from "node:test";

const source = readFileSync(process.argv[2] || new URL("../static/3d/surfaces/atlas.js", import.meta.url), "utf8");
const map = { label:"MODELED", surface_count:10, clusters_total:8, coverage:1,
  clusters:Array.from({length:8}, (_,i)=>({cluster:i+1,key:"c"+i,name:"cluster "+i})) };
const organism = { petals:map.clusters.map(c=>({cluster:c.cluster,angle_deg:c.cluster*45})) };
function app() {
  const fields = new Map(), polls = [], chips = {}, badge = {state:"init", set(s){this.state=s},tick(){}};
  function el() {
    const e = { style:{}, value:"", textContent:"", innerHTML:"", appendChild() {}, addEventListener(k,f){this[k]=f;} };
    e.querySelector = id => {
      if (!e.innerHTML.includes('id="'+id.slice(1)+'"')) return null;
      if (!fields.has(id)) fields.set(id, el());
      return fields.get(id);
    };
    return e;
  }
  class Obj {
    constructor() {this.children=[];this.userData={};this.rotation={};this.position={};}
    add(o){this.children.push(o);o.parent=this;}
    remove(o){this.children=this.children.filter(c=>c!==o);}
    traverse(f){ f(this); this.children.forEach(c=>c.traverse(f)); }
    clone(){return new Obj();}
    multiplyScalar(){return this;}
    setFromPoints(){return this;}
    dispose(){}
  }
  const THREE = Object.fromEntries("Group Raycaster Vector2 Vector3 Mesh SphereGeometry MeshStandardMaterial TorusGeometry MeshBasicMaterial BufferGeometry LineBasicMaterial Line".split(" ").map(k=>[k,Obj]));
  const stage={scene:new Obj(), onFrame() {}};
  const ctx={THREE,stage,container:el(), live:{createBadge:()=>badge,poll:(url,delay,data,opts={})=>{
    const p={url,stopped:false, stop(){this.stopped=true},send(state,payload){const meta={state,at:10};
      if(opts.badge)opts.badge.set(state,meta);
      opts.onState?.(meta); if(state==="live"||state==="degraded") data(payload,meta);
    }}; polls.push(p);return p;
  }}};
  const env = {document:{createElement:el},setInterval:()=>1,clearInterval(){}, createShowcase:()=>({body:el(),setChip:(k,v)=>chips[k]=v,destroy(){}})};
  const code = source.replace(/^import .*_showcase\.js";$/m,"").replace(/^export default {/m,"globalThis.atlas = {");
  vm.runInNewContext(code,env);
  const {atlas}=env;atlas.mount(ctx);
  const core=()=>[badge.state, txt("atlas-feed-map"), txt("atlas-feed-organism")];
  const txt=id=>fields.get("#"+id)?.textContent;
  return {fields,polls,chips,ctx,atlas,core,txt,scene:()=>stage.scene.children[0]?.children.length};
}
test("valid map cannot hide missing layout in either response order",()=>{
  for(const order of [[0,1],[1,0]]){
    const h=app();
    for(const id of order) id===0?h.polls[0].send("live",map):h.polls[1].send("missing");
    assert.deepEqual(h.core(),["degraded","LIVE","NO-LIVE-DATA"]);
    assert.match(h.txt("atlas-total"),/10/); assert.equal(h.scene(),2); h.atlas.unmount();
  }
});
test("live layout cannot override failed classification or its cleared metrics",()=>{
  const h=app(); h.polls[0].send("error");h.polls[1].send("live",organism);
  assert.deepEqual(h.core(),["degraded","OFFLINE","LIVE"]);assert.equal(h.txt("atlas-total"),"NO-LIVE-DATA");
});
test("admit both valid payloads, drop old scene on shape loss, and recover",()=>{
  const h=app(); h.polls[0].send("live",map);h.polls[1].send("live",organism);
  assert.deepEqual(h.core(),["live","LIVE","LIVE"]); assert.equal(h.scene(),10);
  for(const bad of [{}, { clusters:[] }, { clusters:Array(8).fill(map.clusters[0]) }]){
    h.polls[0].send("live",bad); assert.deepEqual(h.core(),["degraded","INVALID DATA","LIVE"]);assert.equal(h.scene(),2);
  }
  h.polls[0].send("live",{payload:map});assert.equal(h.scene(),10);
  h.polls[1].send("live",{});assert.deepEqual(h.core(),["degraded","LIVE","INVALID DATA"]);assert.equal(h.scene(),2);
  h.polls[1].send("degraded",organism);assert.deepEqual(h.core(),["degraded","LIVE","DEGRADED"]);
  h.polls[1].send("live",organism);assert.deepEqual(h.core(),["live","LIVE","LIVE"]);
});
test("missing health and gaps remain independent of valid core feeds",()=>{
  const h=app(); h.polls[0].send("live",map);h.polls[1].send("live",organism);
  h.polls[2].send("missing");h.polls[3].send("missing");
  assert.equal(h.txt("atlas-brain-health"),"NO-LIVE-DATA");assert.equal(h.txt("atlas-brain-gaps"),"NO-LIVE-DATA");
  assert.equal(h.chips.brain,"BRAIN: NO-LIVE-DATA");assert.equal(h.core()[0],"live");
  h.polls[3].send("live",{estate_verdict:"VERIFIED"});h.polls[2].send("live",{});
  assert.equal(h.txt("atlas-brain-health"),"INVALID DATA");assert.equal(h.txt("atlas-brain-gaps"),"VERIFIED");
  h.polls[0].send("missing");assert.equal(h.txt("atlas-brain-gaps"),"VERIFIED");
});
test("in-flight results after unmount cannot update the new mount",()=>{
  const h=app();h.atlas.unmount();h.atlas.mount(h.ctx);
  h.polls[0].send("live",map);h.polls[1].send("live",organism);h.polls[2].send("live",{verdict:"OLD"});
  assert.deepEqual(h.core(),["init","LOADING","LOADING"]);assert.equal(h.txt("atlas-brain-health"),"LOADING");
});
test("requesting a new topic replaces both polls and discards old results",()=>{
  const h=app();h.fields.get("#atlas-brain-query").value="new terms";h.fields.get("#atlas-brain-run").click();
  assert.equal(h.polls.length,6);assert.ok(h.polls.slice(2,4).every(p=>p.stopped));
  assert.ok(h.polls.slice(4).every(p=>p.url.includes("q=new%20terms")));
  h.polls[4].send("live",{verdict:"NEW"});h.polls[5].send("missing");h.polls[2].send("live",{verdict:"OLD"});
  assert.equal(h.txt("atlas-brain-health"),"NEW");assert.equal(h.txt("atlas-brain-gaps"),"NO-LIVE-DATA");
});
test("explanation stays consistent with missing feeds and does not assert full coverage",()=>{
  const h=app();h.polls[0].send("missing");h.polls[1].send("live",organism);
  h.fields.get("#atlas-plain").click();h.fields.get("#atlas-info").click();
  assert.match(h.txt("atlas-plainbox"),/Classification: NO-LIVE-DATA/);
  assert.doesNotMatch(h.fields.get("#atlas-infobox").innerHTML,/coverage 1\.0, zero orphans/);
});

test("reject impossible coverage and admit bounded values from the map contract", () => {
  const h = app();
  h.polls[1].send("live", organism);
  for (const fields of [
    {coverage:-0.01}, {coverage:1.01}, {coverage:"1"},
    {surface_count:-1}, {total_classified:1.5}, {surface_count:0,total_classified:1},
    {coverage:1,surface_count:10,total_classified:8},
  ]) {
    h.polls[0].send("live", {...map, ...fields});
    assert.deepEqual(h.core(), ["degraded","INVALID DATA","LIVE"]);
    assert.equal(h.txt("atlas-coverage"), "NO-LIVE-DATA");
  }
  h.polls[0].send("live", {...map, surface_count:0, total_classified:0, coverage:0});
  assert.deepEqual(h.core(), ["degraded","NO-LIVE-DATA","LIVE"]);
  assert.equal(h.txt("atlas-coverage"), "NO-LIVE-DATA");
  for (const [total, classified, coverage] of [[10,0,0], [3,1,0.333333], [10,10,1]]) {
    h.polls[0].send("live", {...map, surface_count:total, total_classified:classified, coverage});
    assert.deepEqual(h.core(), ["live","LIVE","LIVE"]);
  }
  h.atlas.unmount();
});

test("coverage requires both counts, and rounding cannot certify full classification", () => {
  const h = app();
  h.polls[1].send("live", organism);
  function expectCoverage(payload, display, mark) {
    h.polls[0].send("live", payload);
    assert.deepEqual(h.core(), ["live", "LIVE", "LIVE"]);
    assert.equal(h.txt("atlas-coverage"), display);
    const marks = h.fields.get("#atlas-inv").innerHTML;
    assert.ok(marks.match(/coverage 1\.0<\/span><span[^>]*>(.*?)<\/span>/)?.[1] === mark);
  }
  expectCoverage({...map, total_classified:null}, "—", "…");
  expectCoverage({...map, surface_count:null, total_classified:10}, "—", "…");
  expectCoverage({...map, coverage:1, surface_count:3000000, total_classified:2999999},
    "<100% (2999999/3000000)", "✗");
  expectCoverage({...map, coverage:0, surface_count:3000000, total_classified:1},
    ">0% (1/3000000)", "✗");
  expectCoverage({...map, total_classified:10}, "100.0% (10/10)", "✓");
  h.atlas.unmount();
});
