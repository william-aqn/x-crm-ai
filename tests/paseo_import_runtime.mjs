// Opt-in smoke test: the real plugin on an isolated daemon, with a loopback CRM fixture.
// Run after npm run typecheck in paseo/telegram-inbox. No production credentials or products.
import assert from "node:assert/strict";
import {execFile} from "node:child_process";
import {randomUUID} from "node:crypto";
import {mkdtemp,realpath,rm,writeFile} from "node:fs/promises";
import {createServer} from "node:http";
import {tmpdir} from "node:os";
import {basename,dirname,join,resolve} from "node:path";
import {promisify} from "node:util";
import {DaemonClient} from "../paseo/telegram-inbox/node_modules/@getpaseo/client/dist/daemon-client.js";

const temp=await realpath(tmpdir()),home=await mkdtemp(join(temp,"xcrm-import-test-"));
const plugin=resolve("paseo/telegram-inbox"),win=process.platform==="win32";
const env={...process.env,PASEO_HOME:home};
delete env.PASEO_PASSWORD;delete env.PASEO_HOST;
for(const name of Object.keys(env))if(name.startsWith("PASEO_RELAY_"))delete env[name];
const cli=(...args)=>promisify(execFile)(win?"cmd.exe":"paseo",win?["/d","/c","paseo.cmd",...args]:args,
  {env,windowsHide:true,timeout:95000,cwd:plugin});
const bind=async server=>{await new Promise(r=>server.listen(0,"127.0.0.1",r));return server.address().port;};
const probe=createServer(),port=await bind(probe);await new Promise(r=>probe.close(r));
const person={id:"test-admin",name:"QA",role:"director"};
const task="c".repeat(32),agent=randomUUID();
const row={id:task,agent,stage:"review",revision:1,brief:{urls:["https://supplier.example/model"],comment:"",language:"ru"},
  summary:"Import fixture",selected:[],results:{},candidates:[{sku:"QA-ONE",name:"QA model",source:"https://supplier.example/model",
    summary:"Exact model",category:"ventilation",price:"1000",is_published:true,exists:false,color:"Grey",color_hex:"#808080",
    specifications:[{name:"Airflow",value:"150",unit:"m3/h",attribute:null,create_attribute:"number"}],
    reference_changes:[{op:"ensure_category",action:"create",name:"Ventilation",slug:"ventilation",show_in_catalog:true,show_in_navigation:false},
      {op:"ensure_color",action:"create",name:"Grey",slug:"grey",hex:"#808080"},
      {op:"ensure_attribute",action:"create",name:"Airflow",slug:"airflow",value_type:"number",unit:"m3/h",categories:["ventilation"]}]}]};
const seen=[];
const draftDialog="d".repeat(24),draftWindow="e".repeat(32),draftRequests=[];
const api=createServer(async(req,res)=>{
  const isDraft=req.url==="/paseo/api/dialogs/"+draftDialog+"/draft";
  const parts=[];
  for await(const part of req){if(isDraft)parts.push(part);}
  const action=req.url.split("/").pop();seen.push(action);
  let data={};
  if(isDraft){
    draftRequests.push({method:req.method,body:JSON.parse(Buffer.concat(parts).toString())});
    data={text:"Fixture draft"};
  }
  if(action==="presence")data={person,device_id:"qa-pc",people:[person],jobs:[],devices:[]};
  if(action==="site-editor")data={person:person.id,device:"qa-pc",configured:true};
  if(req.url==="/paseo/api/site-editor/backups")data={scope:"a".repeat(64),latestStamp:"20261205T080000Z",
    backups:[{stamp:"20261205T080000Z",version:"2".repeat(64)},{stamp:"20261119T070000Z",version:"1".repeat(64)}]};
  if(action==="state")data=row;
  const url=new URL(req.url,"http://127.0.0.1");
  if(url.pathname==="/paseo/api/invitations/open")data={token:"i".repeat(43)};
  if(url.pathname==="/paseo/api/products"){
    const params=url.searchParams;
    data={status:"ready",verified_at:null,publication:params.get("publication"),products:[],page:1,pages:0,total:0};
    if(params.get("group_by")==="category" && params.get("q")==="QA"){
      data.sections=[{slug:"duct",name:"Duct units",count:2}];data.total=2;
    }else if(params.get("category")==="duct")data.category="duct";
  }
  if(req.url==="/paseo/api/import-workbooks/begin")data={id:task,token:"fixture-upload"};
  if(req.url==="/paseo/api/import-workbooks/status")data={name:"supplier.xlsx",sheets:["RAC inverter","Prices"]};
  res.writeHead(200,{"content-type":"application/json"});res.end(JSON.stringify(data));
});
const apiPort=await bind(api);
const logger={trace(){},debug(){},info(){},warn(){},error(){},child(){return this;}};
let conn,started=false;
try{
  await writeFile(join(home,"config.json"),JSON.stringify({pluginsEnabled:true,
    daemon:{listen:"127.0.0.1:"+port,relay:{enabled:false},mcp:{enabled:false}}}));
  await cli("daemon","start","--timeout","75");started=true;
  await cli("plugin","install",".");
  conn=new DaemonClient({url:"ws://127.0.0.1:"+port+"/ws",clientId:randomUUID(),clientType:"cli",logger,
    reconnect:{enabled:false},connectTimeoutMs:5000});
  await conn.connect();
  const rpc=(name,input={})=>conn.invokePluginRpc("topclimat-office",name,input);
  await rpc("station.connect",{name:"QA PC",profile:"director",origin:"http://127.0.0.1:"+apiPort,invite:"qa"});
  assert.equal((await rpc("station.status")).state.person.role,"director");
  assert.deepEqual(await rpc("dialogs.draft-reply",{dialog:draftDialog,window:draftWindow,revision:7}),{text:"Fixture draft"});
  assert.deepEqual(draftRequests,[{method:"POST",body:{window:draftWindow,revision:7}}]);
  assert.ok(!seen.includes("reply"));
  const query={publication:"unpublished",query:"QA",page:1};
  const directory=await rpc("site.products",{...query,group_by:"category"});
  assert.deepEqual(directory.sections,[{slug:"duct",name:"Duct units",count:2}]);
  assert.equal((await rpc("site.products",{...query,category:"duct"})).category,"duct");
  assert.equal((await rpc("site.products",{...query,category:"ignored"})).status,"unavailable");
  await assert.rejects(rpc("site.editor.save",{repository:"hidden/shop",token:"test-pat",backup:"local"}));
  await assert.rejects(rpc("site.editor.check",{}));
  async function check(){
    const state=await rpc("site.import.state",{task,agent});
    assert.deepEqual(state.candidates[0].reference_changes,row.candidates[0].reference_changes);
    assert.equal(state.candidates[0].specifications[0].create_attribute,"number");
  }
  await check();
  await cli("plugin","reload","topclimat-office");
  const invite=await rpc("invitations.review",{kind:"client",subject:"qa-client",lang:"ru"});
  assert.equal(invite.url,"http://127.0.0.1:"+apiPort+"/paseo/materials/?lang=ru#"+"i".repeat(43));
  const listing=await cli("plugin","ls","--json");
  assert.match(listing.stdout,/"status":\s*"running"/);
  await assert.rejects(rpc("site.editor.settings"));
  assert.deepEqual(await rpc("site.editor.jobs"),[]);
  await assert.rejects(rpc("site.editor.diagnose",{requestId:task,id:task,language:"ru"}),/editorMissing/);
  const choices=await rpc("site.editor.backups");
  assert.deepEqual(choices.backups.map(row=>row.stamp),["20261205T080000Z","20261119T070000Z"]);
  // The fixture omits a Git source. This leaves an actual persisted preview without a chat.
  const previewId=randomUUID().replaceAll("-","");
  await rpc("site.editor.start",{id:previewId,language:"ru",backup:{...choices.backups[1],scope:choices.scope}});
  for(let i=0;i<100;i++){
    const [preview]=await rpc("site.editor.jobs");
    if(preview.stage==="failed")break;
    await new Promise(resolve=>setTimeout(resolve,100));
  }
  assert.equal((await rpc("site.editor.jobs"))[0].stage,"failed");
  assert.deepEqual(await rpc("site.editor.close",{id:previewId}),{ok:true});
  assert.deepEqual(await rpc("site.editor.jobs"),[]);
  await check();
  const grant=await rpc("site.import.workbook.begin");
  assert.equal(grant.origin,"http://127.0.0.1:"+apiPort);
  assert.deepEqual((await rpc("site.import.workbook.status",{id:grant.id})).sheets,["RAC inverter","Prices"]);
  row.stage="done";row.selected=["QA-ONE"];
  row.results["QA-ONE"]={status:"invalid",errors:[{code:"attribute_conflict",message:"Unit differs."}]};
  assert.equal((await rpc("site.import.state",{task,agent})).results["QA-ONE"].errors[0].message,"Unit differs.");
  row.brief.workbook={id:task,sheets:["Prices"]};row.brief.urls=[];
  Object.assign(row.candidates[0],{source:"xlsx:Prices!4",sheet:"Prices",row:4,action:"price",old_price:"1100.00"});
  row.results["QA-ONE"]={status:"updated",verification:"verified"};
  const prices=await rpc("site.import.state",{task,agent});
  assert.equal(prices.candidates[0].old_price,"1100.00");
  assert.equal(prices.results["QA-ONE"].status,"updated");
  delete row.brief.workbook;row.brief.urls=["https://supplier.example/model"];
  row.brief.enrichment={parent:"a".repeat(32)};
  row.enrichment_issues=[{sku:"QA-TWO",reason:"No exact source"}];
  Object.assign(row.candidates[0],{source:row.brief.urls[0],action:"enrich",exists:true,
    photo_url:"https://supplier.example/model.png",old_specifications:[]});
  const additions=await rpc("site.import.state",{task,agent});
  assert.equal(additions.brief.enrichment.parent,"a".repeat(32));
  assert.equal(additions.candidates[0].action,"enrich");
  assert.equal(additions.candidates[0].photo_url,"https://supplier.example/model.png");
  assert.deepEqual(additions.enrichment_issues,row.enrichment_issues);
  assert.ok(!seen.some(action=>["approve","create","apply"].includes(action)));
  console.log("Passed: isolated install and reload, central website editor settings, link import, workbook upload grant, price receipt and enrichment review.");
}finally{
  await conn?.close();
  let stopped=!started;
  if(started){try{await cli("daemon","stop");stopped=true;}catch{console.error("The isolated import test daemon could not be stopped.");}}
  await new Promise(r=>api.close(r));
  if(stopped && dirname(await realpath(home))===temp && basename(home).startsWith("xcrm-import-test-"))await rm(home,{recursive:true,force:true});
}
