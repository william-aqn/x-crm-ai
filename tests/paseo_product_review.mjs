import assert from "node:assert/strict";
import {existsSync} from "node:fs";
import {registerHooks} from "node:module";
import {resolve} from "node:path";
import test from "node:test";
import {gzipSync} from "node:zlib";

// Load the plugin's real hooks and RPCs with an in-memory workstation and no shop connection.
const plugin=new URL("../paseo/telegram-inbox/",import.meta.url);
const station="data:text/javascript,"+encodeURIComponent(`
  import {createHash} from "node:crypto";
  export const home="review-fixture",hash=s=>createHash("sha256").update(s).digest("hex"),config=()=>({code:""});
  export const fixture={row:null,actions:[],proposalError:null,drafts:[]};
  export async function request(config,path,body) {
    const action=path.split("/").pop();
    fixture.actions.push(action);
    if(action==="progress")return Object.fromEntries(Object.entries(fixture.row).filter(([k])=>
      ["id","agent","brief","stage","revision","followup","selected","results"].includes(k)));
    if(action==="photo")return {url:null,index:0};
    if(action==="enrichment-preview"){fixture.drafts.push(body.proposal);return {status:"invalid",errors:[]};}
    if(action==="propose" && fixture.proposalError)return fixture.proposalError;
    if(action==="propose")Object.assign(fixture.row,body.proposal,{stage:"review",revision:1});
    else if(action==="price-preview")Object.assign(fixture.row,{stage:"review",revision:1});
    else if(action==="create")return fixture.row.results[body.sku]={status:"updated"};
    else if(action==="verify")return {sku:body.sku,name:body.sku,price:"5.00",published:false,matches:true,url:null,admin_url:"https://shop.test/admin/1"};
    else if(action==="checked")return Object.assign(fixture.row.results[body.sku],{verification:body.verification});
    else if(action==="approve" && body.revision===fixture.row.revision)Object.assign(fixture.row,{stage:"approved",selected:body.skus});
    else if(action!=="state")throw Error("Unexpected action: "+action);
    return fixture.row;
  }
`);
const loader=registerHooks({resolve(specifier,ctx,next){
  if(ctx.parentURL?.startsWith(plugin.href) && specifier.startsWith(".")){
    if(specifier==="./station")return {url:station,shortCircuit:true};
    const source=new URL(specifier+".ts",ctx.parentURL);
    if(existsSync(source))return {url:source.href,shortCircuit:true};
  }
  return next(specifier,ctx);
}});
const {productImports}=await import(new URL("server/product-import.ts",plugin));
const {stateSchema,needsImportWork,proposal}=await import(new URL("shared/product-import.ts",plugin));
const {decodeEnrichmentPayload}=await import(new URL("server/enrichment-payload.ts",plugin));
const {fixture,hash}=await import(station);
loader.deregister();
test.beforeEach(()=>{
  Object.assign(fixture,{row:null,actions:[],proposalError:null,drafts:[]});
});

test("large enrichment transport preserves Unicode and fields and cannot bypass the review endpoint",async()=>{
  const task="c".repeat(32),agentId="e818ffe8-9872-41c6-aef8-ddc238484fb6",hooks={};
  productImports({addHook:(name,fn)=>{hooks[name]=fn;},handle:()=>{}});
  fixture.row={id:task,agent:agentId,brief:{urls:["https://supplier.example/model"],comment:"",language:"ru",enrichment:{parent:"a".repeat(32)}},
    stage:"collecting",revision:0,summary:"",candidates:[],selected:[],results:{}};
  const opening={agentId,cwd:resolve("review-fixture/catalog",hash("//").slice(0,24)),purpose:"interactive",tools:[],
    labels:{source:"xcrm-catalog","xcrm/import":task},metadata:{xcrmProductImport:task,xcrmPriceWorkbook:true}};
  const {tools}=await hooks["agent.open.before"]({request:opening});
  const tool=tools.find(t=>t.name==="xcrm_present_enrichment");
  const draft={revision:0,summary:"Фото и характеристики — полный список",issues:[],candidates:Array.from({length:226},(_,i)=>({
    sku:"QA-"+i,source:"https://supplier.example/model/"+i,summary:"Точная модель",photo_url:"https://supplier.example/image/"+i+".png",
    specifications:Array.from({length:60},(_,j)=>({name:"Размеры "+j,value:"800×300×200",unit:"мм",attribute:null})),
  }))};
  assert.ok(Buffer.byteLength(JSON.stringify(draft))>1024*1024);
  const pack=value=>gzipSync(Buffer.from(JSON.stringify(value))).toString("base64");
  const input={revision:draft.revision,summary:draft.summary,candidates:[],issues:[],proposal_gzip_base64:pack(draft)};
  assert.ok(Buffer.byteLength(JSON.stringify(input))<100000);
  assert.deepEqual(decodeEnrichmentPayload(input),draft);
  assert.deepEqual(decodeEnrichmentPayload(draft),draft);
  const before=fixture.actions.length;
  await tool.execute(input,{});
  assert.deepEqual(fixture.drafts.at(-1),draft);
  assert.deepEqual(fixture.actions.slice(before),["progress","enrichment-preview"]);
  const count=fixture.actions.length;
  for(const invalid of [{...input,revision:1},{...input,summary:"Changed"},{...input,candidates:[draft.candidates[0]]},
    {...input,proposal_gzip_base64:"invalid!"},{...input,proposal_gzip_base64:pack({revision:0,summary:draft.summary,candidates:[{sku:""}]})},
    {...input,proposal_gzip_base64:gzipSync(Buffer.alloc(4*1024*1024+1)).toString("base64")}]){
    await assert.rejects(tool.execute(invalid,{}),/invalid_enrichment_payload/);
  }
  assert.equal(fixture.actions.length,count);
  assert.equal(fixture.row.stage,"collecting");
  assert.deepEqual(fixture.row.selected,[]);
});

test("the selection follows the final reply and a reopened import recovers a folded proposal",async()=>{
  const task="a".repeat(32),agentId="e818ffe8-9872-41c6-aef8-ddc238484fb6";
  const agent={id:agentId,cwd:resolve("review-fixture/catalog",hash("//").slice(0,24)),status:"running",metadata:{xcrmProductImport:task}};
  const job={task,agent:agentId};
  fixture.row={id:task,agent:agentId,brief:{urls:["https://supplier.example/model"],comment:"",language:"en"},
    stage:"collecting",revision:0,summary:"",candidates:[],selected:[],results:{}};
  const hooks={},handlers={},timeline=[];
  productImports({addHook:(name,fn)=>{hooks[name]=fn;},handle:(rpc,fn)=>{handlers[rpc.name]=fn;}});
  const ref={timeline:{append:async row=>{timeline.push(row.id);}},setMetadata:async patch=>Object.assign(agent.metadata,patch)};
  const context={paseo:{agents:{ref:()=>ref,list:async({filter})=>({entries:filter.labels["xcrm/import"]===task?[{agent}]:[]})}}};
  const open=()=>handlers["site.import.open-review"]({task},context);
  const finish=()=>hooks["agent.turn.after"]({agent},context);
  const launch=await hooks["agent.open.before"]({request:{...agent,agentId,purpose:"interactive",labels:{source:"xcrm-catalog","xcrm/import":task},tools:[]}},context);
  const present=launch.tools.find(t=>t.name==="xcrm_present_products");
  assert.ok(!launch.tools.some(t=>t.name==="xcrm_apply_price_batch"));
  fixture.proposalError={status:"invalid",errors:[{sku:"GREY",code:"missing_field",path:"operations[0].hex",message:"Provide HEX."}]};
  const invalid=await present.execute({revision:0,summary:"New color",candidates:[]},context);
  assert.equal(invalid.isError,true);
  assert.deepEqual(JSON.parse(invalid.text),fixture.proposalError);
  assert.equal(fixture.row.revision,0);
  assert.equal(fixture.row.stage,"collecting");
  fixture.proposalError=null;
  await present.execute({revision:0,summary:"No matches",candidates:[]},context);
  assert.deepEqual(await open(),job);
  assert.deepEqual(timeline,[]);
  timeline.push("final answer");
  agent.status="idle";
  await finish();
  await open();
  await finish();
  assert.deepEqual(timeline,["final answer",task+"-selection-1"]);
  delete agent.metadata.xcrmReviewPosted;
  timeline.splice(0,timeline.length,task+"-1","final answer");
  await open();
  await open();
  assert.deepEqual(timeline,[task+"-1","final answer",task+"-selection-1"]);
  await assert.rejects(handlers["site.import.open-review"]({task:"b".repeat(32)},context),/import_missing/);
  delete agent.metadata.xcrmReviewPosted;
  ref.timeline.append=async()=>{throw Error("Timeline unavailable");};
  assert.deepEqual(await open(),job); // The independent selection screen remains usable.
  fixture.row.stage="approved";
  await finish();
  assert.ok(fixture.actions.every(action=>["propose","progress","state"].includes(action)));
});

test("the workbook chat presents groups and resumes price and enrichment batches from compact receipts",async()=>{
  const task="d".repeat(32),agentId="e818ffe8-9872-41c6-aef8-ddc238484fb6";
  const hooks={},context={signal:new AbortController().signal};
  productImports({addHook:(name,fn)=>{hooks[name]=fn;},handle:()=>{}});
  const opening={agentId,cwd:resolve("review-fixture/catalog",hash("//").slice(0,24)),purpose:"interactive",tools:[],
    labels:{source:"xcrm-catalog","xcrm/import":task},metadata:{xcrmProductImport:task,xcrmPriceWorkbook:true}};
  const {tools}=await hooks["agent.open.before"]({request:opening});
  assert.ok(!tools.some(t=>t.name==="xcrm_present_products"));
  const preview=tools.find(t=>t.name==="xcrm_preview_price_list"),apply=tools.find(t=>t.name==="xcrm_apply_price_batch");
  const row=fixture.row={id:task,agent:agentId,brief:{urls:[],workbook:{id:task,sheets:["Prices"]},language:"en",comment:""},
    stage:"collecting",revision:0,summary:"",selected:[],candidates:[],results:{}};
  assert.equal(JSON.parse((await preview.execute({revision:0,groups:[]},context)).text).stage,"review");
  await assert.rejects(apply.execute({offset:0},context),/selection_required/);
  row.stage="approved";row.selected=Array.from({length:10},(_,i)=>"QA-"+i);
  const run=async offset=>JSON.parse((await apply.execute({offset},context)).text);
  const first=await run(0);
  assert.equal(first.next_offset,8);
  assert.deepEqual(first.receipts.map(r=>r.sku),row.selected.slice(0,8));
  assert.ok(first.receipts.every(r=>r.status==="updated"&&r.verification==="verified"));
  const before=fixture.actions.length;
  await run(0);
  assert.deepEqual(fixture.actions.slice(before),["progress"]);
  const last=await run(first.next_offset);
  assert.equal(last.next_offset,null);
  assert.deepEqual(last.receipts.map(r=>r.sku),row.selected.slice(8));
  assert.equal(needsImportWork(row),false);
  const enrich=tools.find(t=>t.name==="xcrm_apply_enrichment_batch");
  delete row.brief.workbook;
  row.brief.enrichment={parent:"a".repeat(32)};
  row.results=Object.fromEntries(row.selected.slice(0,3).map(sku=>[sku,{status:"updated",verification:"verified"}]));
  const start=fixture.actions.length;
  const enriched=JSON.parse((await enrich.execute({offset:0},context)).text);
  assert.equal(enriched.next_offset,8);
  assert.equal(enriched.receipts.length,8);
  assert.ok(enriched.receipts.every(r=>r.status==="updated"&&r.verification==="verified"));
  assert.equal(fixture.actions.slice(start).filter(a=>a==="create").length,5);
  assert.ok(!fixture.actions.slice(start).includes("state"));
  const retry=fixture.actions.length;
  await enrich.execute({offset:0},context);
  assert.deepEqual(fixture.actions.slice(retry),["progress","progress"]);
  const finished=JSON.parse((await enrich.execute({offset:8},context)).text);
  assert.equal(finished.next_offset,null);
  assert.equal(finished.receipts.length,2);
  assert.equal(needsImportWork(row),false);
});

test("review contracts preserve new dictionaries, errors and legacy manual rows",()=>{
  const card={sku:"ONE",name:"One",source:"https://supplier.example/model",summary:"Exact model",
    category:"ventilation",price:null,is_published:false,
    specifications:[{name:"Airflow",value:"150",unit:"m3/h",attribute:null,create_attribute:"number"},
      {name:"Dimensions",value:"800×300×200",attribute:null}],exists:false,
    reference_changes:[{op:"ensure_attribute",action:"create",name:"Airflow",slug:"airflow",value_type:"number",unit:"m3/h",categories:["ventilation"]}]};
  const row=stateSchema.parse({id:"c".repeat(32),agent:"e818ffe8-9872-41c6-aef8-ddc238484fb6",stage:"done",revision:1,
    brief:{urls:[card.source],comment:"",language:"ru"},summary:"Found",candidates:[card],selected:["ONE"],
    results:{ONE:{status:"invalid",errors:[{code:"attribute_conflict",message:"Different unit.",path:null,suggestion:null,allowed:null}]}}});
  assert.deepEqual(row.candidates[0].reference_changes,card.reference_changes);
  assert.equal(row.candidates[0].specifications[0].create_attribute,"number");
  assert.equal(row.candidates[0].specifications[1].create_attribute,undefined);
  assert.equal(row.results.ONE.errors[0].message,"Different unit.");
  assert.equal(needsImportWork(row),true);
  row.results.ONE={status:"created",verification:"verified"};
  assert.equal(needsImportWork(row),false);
  const legacy=structuredClone(row);delete legacy.candidates[0].reference_changes;
  assert.deepEqual(stateSchema.parse(legacy).candidates[0].reference_changes,[]);
  // Review-only additions cannot be supplied by an agent in a proposal.
  assert.equal(proposal.parse({revision:0,summary:"Found",candidates:[card]}).candidates[0].reference_changes,undefined);
});

test("approval and resume hand off once per attempt, including concurrent views and a lost acknowledgement",async()=>{
  const task="b".repeat(32),agentId="e818ffe8-9872-41c6-aef8-ddc238484fb6",job={task,agent:agentId};
  const row=fixture.row={id:task,agent:agentId,brief:{urls:["https://supplier.example/model"],comment:"",language:"en"},
    stage:"review",revision:1,summary:"Matches",candidates:[],selected:[],results:{}};
  const snapshot={status:"idle",metadata:{}},entries=[{seqEnd:10,item:{type:"plugin",kind:"product-import-review",id:task+"-selection-1"}}];
  const sent=[];
  let loseAck=true;
  const ref={timeline:{refetch:async()=>({agent:snapshot,epoch:"history",entries:entries.slice(-1)})},
    send:async(text,{messageId})=>{
      if(!sent.includes(messageId)){
        sent.push(messageId);
        entries.push({seqEnd:entries.at(-1).seqEnd+1,timestamp:new Date().toISOString(),item:{type:"user_message",text}});
      }
      if(loseAck){loseAck=false;throw Error("Disconnected after acceptance");}
    },setMetadata:async patch=>Object.assign(snapshot.metadata,patch)};
  const context={paseo:{agents:{ref:()=>ref}}};
  function register(){
    const api={};
    productImports({addHook:()=>{},handle:(rpc,fn)=>{api[rpc.name]=input=>fn(input,context);}});
    return api;
  }
  let api=register();
  const approve=()=>api["site.import.approve"]({...job,revision:1,skus:["ONE","TWO"]});
  const resume=attempt=>api["site.import.resume"]({...job,attempt});
  const state=()=>api["site.import.state"](job);
  assert.equal((await approve()).dispatched,false);
  assert.equal((await state()).continuation.working,true); // Accepted in Paseo before "running".
  assert.equal((await resume()).dispatched,true);
  assert.equal(sent.length,1);
  api=register(); // Lost response and plugin reload, same native ID on re-approval.
  await Promise.all([approve(),approve()]);
  assert.equal(sent.length,1);
  snapshot.status="running";
  row.results.ONE={status:"created",verification:"verified"};
  await Promise.all([resume(),resume()]);
  assert.equal(sent.length,1);
  snapshot.status="error";
  entries.push({seqEnd:14,item:{type:"error",message:"Provider stopped"}});
  const interrupted=(await state()).continuation;
  assert.equal(interrupted.working,false);
  await Promise.all([resume(interrupted.attempt),resume(interrupted.attempt)]);
  assert.equal(sent.length,2);
  assert.notEqual(sent[0],sent[1]);
  // An old open screen must not send another command when the next turn finishes.
  entries.push({seqEnd:18,item:{type:"assistant_message",text:"Paused"}});
  api=register();
  await resume(interrupted.attempt);
  await approve();
  assert.equal(sent.length,2);
  row.results.TWO={status:"created",verification:"verified"};
  row.stage="done";
  assert.equal((await state()).continuation,undefined);
  await resume();
  assert.equal(sent.length,2);
});
