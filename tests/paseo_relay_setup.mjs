// Opt-in integration test: an isolated Paseo daemon and a loopback-only CRM fixture.
// Run with node tests/paseo_relay_setup.mjs after installing the plugin's dev dependencies.
import assert from "node:assert/strict";
import {execFile} from "node:child_process";
import {randomUUID} from "node:crypto";
import {mkdtemp,readFile,realpath,rm,writeFile} from "node:fs/promises";
import {createServer} from "node:http";
import {tmpdir} from "node:os";
import {basename,dirname,join,resolve} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {promisify} from "node:util";
import {DaemonClient} from "../paseo/telegram-inbox/node_modules/@getpaseo/client/dist/daemon-client.js";
import {parseRelayConnectionUri} from "../paseo/telegram-inbox/node_modules/@getpaseo/protocol/dist/daemon-endpoints.js";
import relayLinks from "../paseo/telegram-inbox/client/relay-link.js";

const temp=await realpath(tmpdir()), home=await mkdtemp(join(temp,"xcrm-setup-test-"));
const plugin=resolve("paseo/telegram-inbox");
const win=process.platform==="win32", env={...process.env,PASEO_HOME:home};
delete env.PASEO_PASSWORD;delete env.PASEO_HOST;
for(const name of Object.keys(env))if(name.startsWith("PASEO_RELAY_"))delete env[name];
const cli=(...args)=>promisify(execFile)(win?"cmd.exe":"paseo",win?["/d","/c","paseo.cmd",...args]:args,
  {env,windowsHide:true,timeout:95000, cwd:plugin});
const bind=async server=>{await new Promise(r=>server.listen(0,"127.0.0.1",r));return server.address().port;};
const probe=createServer();const port=await bind(probe);await new Promise(r=>probe.close(r));
const address="http://127.0.0.1:"+port;
const rows=Array.from({length:5},(_,i)=>({port:17443+i,revision:0,server_id:"",public_key:"",label:"",
  enabled:false,ready:true,connections:0}));
const person={id:"test-admin",name:"QA",role:"director"};
let password="",allowed=true,apiFailure=null,enabledChecks=0;
const api=createServer(async(req,res)=>{
  try{
    const parts=[];for await(const part of req)parts.push(part);
    const body=Buffer.concat(parts).toString();
    assert.ok(!password||!body.includes(password),"Password sent to CRM");
    const path=req.url.split("/").pop();
    let data={};
    if(path==="presence") data={person,device_id:"qa-pc",people:[person],jobs:[],devices:[]};
    if(path==="relay"){
      if(!allowed){res.writeHead(403,{"content-type":"application/json"});res.end("{}");return;}
      if(body){
        const change=JSON.parse(body),slot=rows.find(s=>s.port===change.port);
        assert.deepEqual(Object.keys(change).sort(),["enabled","label","port","public_key","revision","server_id"]);
        if(slot.revision!==change.revision){res.writeHead(409,{"content-type":"application/json"});res.end('{"detail":"relay_changed"}');return;}
        if(change.enabled){
          assert.equal((await fetch(address+"/api/status")).status,401);
          const verified=await fetch(address+"/api/status",{headers:{Authorization:"Bearer "+password}});
          assert.equal(verified.status,200);assert.equal((await verified.json()).serverId,slot.server_id);
          enabledChecks++;
        }
        if(Object.entries(change).some(([k,v])=>slot[k]!==v))Object.assign(slot,change,{revision:slot.revision+1});
      }
      data={domain:"127.0.0.1",synchronized:true,slots:rows};
    }
    res.writeHead(200,{"content-type":"application/json"});res.end(JSON.stringify(data));
  }catch(error){apiFailure=error;res.writeHead(500);res.end();}
});
const apiPort=await bind(api);
const logger={trace(){},debug(){},info(){},warn(){},error(){},child(){return this;}};
function client(pass){return new DaemonClient({url:"ws://127.0.0.1:"+port+"/ws",clientId:randomUUID(),
  password:pass,clientType:"cli",logger,reconnect:{enabled:false},connectTimeoutMs:5000});}
let conn,started=false;
try{
  await writeFile(join(home,"config.json"),JSON.stringify({pluginsEnabled:true,daemon:{listen:"127.0.0.1:"+port,relay:{enabled:false},mcp:{enabled:false}}}));
  await cli("daemon","start","--timeout","75");started=true;
  await cli("plugin","install",".");
  conn=client();await conn.connect();
  const rpc=(name,input={})=>conn.invokePluginRpc("topclimat-office",name,input);
  await rpc("station.connect",{name:"QA PC",profile:"director",origin:"http://127.0.0.1:"+apiPort,invite:"qa"});
  assert.equal((await rpc("station.status")).state.person.role,"director");
  const first={port:17444,revision:0,replacePassword:false};
  allowed=false;await assert.rejects(rpc("relay.prepare",first));allowed=true;
  await assert.rejects(rpc("relay.prepare",{...first,replacePassword:true,boundOnly:true}));
  const cancelled=await rpc("relay.prepare",first);
  assert.equal((await rpc("relay.discard",{ticket:cancelled.ticket})).ok,true);
  await assert.rejects(rpc("relay.apply",{ticket:cancelled.ticket}));
  const prepared=await rpc("relay.prepare",first);
  password=prepared.password;assert.ok(password?.length>=24);
  const pair=relayLinks.pairing(prepared.domain,prepared.slot,password);
  const pasted=parseRelayConnectionUri(pair.uri);
  assert.ok(pasted.password===password);assert.equal(pasted.offer.serverId,prepared.slot.server_id);
  assert.equal(pasted.offer.relay.endpoint,"127.0.0.1:17444");assert.equal(pasted.offer.relay.useTls,true);
  assert.ok(parseRelayConnectionUri(pair.qrUrl).password===password);
  assert.equal(rows[1].server_id,"");assert.equal((await fetch(address+"/api/status")).status,200);
  allowed=false;await assert.rejects(rpc("relay.apply",{ticket:prepared.ticket}));allowed=true;
  const response=await rpc("relay.apply",{ticket:prepared.ticket});
  assert.equal(response.restarting,true);await conn.close();conn=null;
  for(let n=0;n<120&&!rows[1].enabled&&!apiFailure;n++)await delay(500);
  if(apiFailure)throw apiFailure;
  assert.equal(rows[1].enabled,true,"Replacement daemon did not activate its reserved port");
  assert.equal(enabledChecks,1);assert.equal(rows.filter(s=>s.server_id).length,1);
  conn=client(password);await conn.connect();await conn.ping();
  assert.equal((await rpc("relay.station")).pendingPort,null);
  assert.equal((await rpc("relay.station")).hasPassword,true);
  await assert.rejects(rpc("relay.apply",{ticket:prepared.ticket}));
  await assert.rejects(rpc("relay.prepare",{...first,port:17445}));
  const content=await readFile(join(home,"config.json"),"utf8"),config=JSON.parse(content);
  assert.ok(!content.includes(password));assert.match(config.daemon.auth.password,/^\$2[aby]\$12\$/);
  assert.equal(config.pluginsEnabled,true);assert.equal(config.daemon.mcp.enabled,false);
  assert.deepEqual(config.daemon.relay,{enabled:true,endpoint:"127.0.0.1:17444",publicEndpoint:"127.0.0.1:17444",
    useTls:true,publicUseTls:true,requireProtectedSecurity:true});
  const keep=await rpc("relay.prepare",{...first,revision:rows[1].revision});
  assert.equal(keep.password,null);
  assert.equal((await rpc("relay.apply",{ticket:keep.ticket})).restarting,false);
  const rotation=()=>rpc("relay.prepare",{...first,revision:rows[1].revision,replacePassword:true,boundOnly:true});
  const old=await rotation();
  assert.ok(old.password && old.password!==password);
  rows[1].revision++;await assert.rejects(rpc("relay.apply",{ticket:old.ticket}));
  assert.equal(JSON.parse(await readFile(join(home,"config.json"),"utf8")).daemon.auth.password,config.daemon.auth.password);
  const wrongKey=rows[1].public_key;
  rows[1].public_key=Buffer.alloc(32,43).toString("base64");
  await assert.rejects(rotation());rows[1].public_key=wrongKey;
  const beforeRotation=enabledChecks,previous=password,updated=await rotation();
  assert.ok(updated.password && updated.password!==previous);
  assert.equal((await fetch(address+"/api/status",{headers:{Authorization:"Bearer "+previous}})).status,200);
  password=updated.password;
  assert.equal((await rpc("relay.apply",{ticket:updated.ticket})).restarting,true);
  await conn.close();conn=null;
  for(let n=0;n<120&&enabledChecks===beforeRotation&&!apiFailure;n++)await delay(500);
  if(apiFailure)throw apiFailure;
  assert.equal(enabledChecks,beforeRotation+1);assert.equal(rows[1].enabled,true);
  assert.equal((await fetch(address+"/api/status",{headers:{Authorization:"Bearer "+previous}})).status,401);
  const rejected=client(previous);
  try {await assert.rejects(rejected.connect());}finally{await rejected.close();}
  conn=client(password);await conn.connect();await conn.ping();
  assert.equal((await rpc("relay.station")).pendingPort,null);
  assert.equal(rows.filter(s=>s.server_id).length,1);
  const log=await readFile(join(home,"daemon.log"),"utf8");
  assert.ok([password,previous,old.password].every(secret=>!log.includes(secret)),"Password in daemon log");
  console.log("Passed: protected setup, same-host rotation, old login revoked, new login accepted, marker identity, one-time display, conflicts, access and logs.");
}finally{
  await conn?.close();
  let stopped=!started;
  if(started){try{await cli("daemon","stop");stopped=true;}catch{console.error("The isolated test daemon could not be stopped.");}}
  await new Promise(r=>api.close(r));
  if(stopped && dirname(await realpath(home))===temp && basename(home).startsWith("xcrm-setup-test-"))await rm(home,{recursive:true,force:true});
}
