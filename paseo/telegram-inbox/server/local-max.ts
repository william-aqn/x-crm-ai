import type {PluginServerContext} from "@getpaseo/plugin/server";
import {localMaxRpc,type MaxView} from "../shared/local-max";
import {issue} from "../shared/issues";
import {ApiError,config,pending,request,type Config} from "./station";
import {buildMax,runMax} from "./max-docker";

type Station=Pick<MaxView,"configured"|"online"|"here"|"guest"|"chats"|"revision">&{
  session:string;previous?:string;routes?:unknown[]
};
type Login=Pick<MaxView,"configured"|"online"|"chats"|"revision"|"attempt"|"qr">;
type Profile={binding:string;account:string;online:boolean;chats:string[]};
type Packet={binding:string;journal:string;events:unknown[];online:boolean};
type Worker=ReturnType<typeof runMax>;
type Task={id:string;kind:"reply"|"attachment";route:string;body:unknown};
const invalid=()=>Error(issue("station_conflict"));

function owner() {
  const c=config();
  return c&&!pending()&&!c.code&&c.personId==="owner"&&c.deviceId?c:null;
}

async function remote(c:Config) {
  return await request(c,"local-max/status",undefined,{timeout:8000}) as Station;
}

async function exchange(c:Config,worker:Worker,revision:string,binding:string) {
  const packet=await worker.call<Packet>("packet",{binding});
  const result=await request(c,"local-max/sync",{...packet,revision},{timeout:12000}) as {ack:number;task?:Task};
  if(result.ack)await worker.call("ack",{binding,journal:packet.journal,seq:result.ack});
  const task=result.task;
  if(!task||owner()?.secret!==c.secret)return;
  // Never run the task again after an ambiguous response. Only the local receipt journal
  // knows if a specific messenger operation was accepted.
  const reply=await worker.call<{status:number;bytes:string}>("task",{binding,task});
  const bytes=Buffer.from(reply.bytes,"base64"), size=4*1024*1024;
  const status=[200,403,404,409,413].includes(reply.status)?reply.status:502;
  for(let offset=0;offset<Math.max(1,bytes.length);offset+=size) {
    await request(c,"local-max/result",undefined,{method:"POST",data:bytes.subarray(offset,offset+size),
      mime:"application/octet-stream",timeout:12000,
      maxTransfer:{id:task.id,revision,offset,status,final:offset+size>=bytes.length}});
  }
}

export function localMax(server:PluginServerContext) {
  let stopped=false,service:MaxView["service"]="idle",worker:Worker|undefined;
  let who="",retryAt=0,nextCheck=0,stagedUntil=0;
  let target:Station|undefined,active:{binding:string;revision:string}|undefined;
  let queue=Promise.resolve();
  function serial<T>(fn:()=>Promise<T>) {
    const run=queue.then(fn);
    queue=run.then(()=>{},()=>{});
    return run;
  }
  function stop() {
    who="";
    active=target=undefined;
    stagedUntil=0;
    worker?.close();
    worker=undefined;
    service="idle";
  }
  function prepare(c:Config) {
    if(service==="building"||worker)return;
    service="building";
    who=c.secret;
    void buildMax().then(async image=>{
      if(stopped||who!==c.secret||owner()?.secret!==who)return;
      const child=runMax(c,image,()=>{
        if(worker===child) {
          worker=active=target=undefined;
          service="error";
          retryAt=Date.now()+15000;
        }
      });
      worker=child;
      await child.call("status");
      if(worker===child)service="ready";
    }).catch(()=>{
      if(who===c.secret) {
        worker?.close();
        service="error";
        retryAt=Date.now()+15000;
      }
    });
  }
  async function attach(c:Config,local:Worker,expected:Station) {
    const profile=await local.call<Profile>("profile");
    if(!profile.online||owner()?.secret!==c.secret||worker!==local)throw invalid();
    const info=await request(c,"local-max/activate",{...profile,revision:expected.revision,previous:expected.previous}) as Station;
    await local.call("seed",{binding:profile.binding,routes:info.routes||[]});
    active={binding:profile.binding,revision:info.revision};
    target=undefined;
    stagedUntil=0;
    return info;
  }
  async function poll() {
    const c=owner();
    if(stopped||!c||who&&who!==c.secret) {stop();return;}
    if(active&&worker&&!target) {
      await exchange(c,worker,active.revision,active.binding);
      return;
    }
    if(Date.now()<nextCheck)return;
    nextCheck=Date.now()+(worker?2000:15000);
    const info=await remote(c);
    if(stopped||owner()?.secret!==c.secret)return;
    if(!info.here&&!target&&Date.now()>stagedUntil) {stop();return;}
    if(info.here&&Date.now()>=retryAt)prepare(c);
    const local=worker;
    if(!local||service!=="ready")return;
    const state=await local.call<Login>("status");
    if(target&&["expired","failed","cancelled"].includes(state.attempt?.phase||""))target=undefined;
    if(target&&state.attempt?.phase==="connected") {
      if(info.revision!==target.revision) {target=undefined;active=undefined;return;}
      if(state.online)await attach(c,local,target);
      return;
    }
    if(info.here&&info.session===state.revision&&state.online&&!active)await attach(c,local,info);
    if(active&&info.here&&info.revision===active.revision)await exchange(c,local,active.revision,active.binding);
  }
  let polling=false;
  function tick() {
    if(stopped||polling)return;
    polling=true;
    void serial(poll).catch(error=>{
      if(error instanceof ApiError&&[401,403,409].includes(error.status))stop();
    }).finally(()=>{polling=false;});
  }
  server.handle(localMaxRpc,input=>serial(async():Promise<MaxView>=>{
    const c=owner();
    if(!c||stopped)throw invalid();
    if(who&&who!==c.secret)stop();
    let info=await remote(c);
    if(stopped||owner()?.secret!==c.secret)throw invalid();
    if("revision" in input&&input.revision!==info.revision)throw invalid();
    if(input.action==="prepare") {
      stagedUntil=Date.now()+900000;
      prepare(c);
    }
    const local=service==="ready"?worker:undefined;
    let state=await local?.call<Login>("status");
    if(input.action!=="status"&&input.action!=="prepare") {
      if(!local||!state)throw invalid();
      stagedUntil=Date.now()+900000;
      switch(input.action) {
        case "start":
          state=await local.call<Login>("start",{revision:state.revision,chats:input.chats});
          target=info;
          nextCheck=0;
          break;
        case "password":case "challenge":case "cancel": {
          const {action,...data}=input;
          state=await local.call<Login>(action,data);
          if(action==="cancel")target=undefined;
          break;
        }
        case "attach":
          info=await attach(c,local,info);
          break;
        case "disconnect":
          if(info.here)info=await request(c,"local-max/disconnect",{revision:info.revision}) as Station;
          state=await local.call<Login>("disconnect",{revision:state.revision});
          stop();
          break;
      }
    }
    return {configured:info.configured,online:info.online,revision:info.revision,here:info.here,guest:info.guest,
      chats:state?.configured?state.chats:info.chats,service,saved:!!state?.configured,
      connected:!!state?.online,attempt:state?.attempt||null,qr:state?.qr||undefined};
  }));
  const timer=setInterval(tick,1400);
  tick();
  return ()=>{stopped=true;clearInterval(timer);stop();};
}
