import {issue} from "./shared/issues";
import {productImports} from "./server/product-import";
import {siteEditor} from "./server/site-editor";
import {audioShare} from "./server/audio";
import {localMax} from "./server/local-max";
import {invitations} from "./server/invitations";
import {editProductRpc,productAccessRpc,productsRpc,saveProductAccessRpc} from "./shared/products";
import {beginAttachmentRpc,attachmentStatusRpc,discardAttachmentRpc,recallDialogRpc,draftReplyRpc} from "./shared/contracts";
import type { PluginHandlerContext, PluginServerContext } from "@getpaseo/plugin/server";
import { randomBytes } from "node:crypto";
import { mkdir } from "node:fs/promises";
import { z } from "zod";
import {agendaRpc,agendaActionRpc,agendaChatRpc} from "./shared/agenda";
import {companiesRpc,saveCompaniesRpc} from "./shared/companies";
import {applyRelayRpc,discardRelayRpc,prepareRelayRpc,relayRpc,saveRelayRpc,stationRelayRpc} from "./shared/relay";
import {applyRelay,discardRelay,finishRelay,prepareRelay,relayIdentity} from "./server/relay";
import {archiveRpc,archiveSummaryRpc,clientFilesRpc,evidenceRpc,memoryQueryRpc,projectRpc,projectLinkRpc} from "./shared/memory";
import { actRpc, card, clientOverviewRpc, clientsRpc, detail, dialog, listRpc, localRpc, pinRpc, readRpc, resourceRpc, seenRpc, setupRpc, shortcutsRpc, state, statusRpc, unreadRpc, waitingRpc, windowRpc, workspaceFilesRpc } from "./shared/contracts";
import { ApiError, clearPending, config, defaultOrigin, forget, hash, installationKey, localName, loginBinding, pairing, pending, prepare, request, save, type Config } from "./server/station";
import {adoptedJobs,adoptJobs,bind,folder,linkWorkspace,locate,syncFiles,syncIssue} from "./server/files";
import { health, probe, tick } from "./server/worker";

function connected() {
  const c=config();
  if(!c) throw Error(issue("connectFirst"));
  return c;
}
function presence(c:Config, withState=false) {
  return request(c,"presence",{installation:installationKey(c.origin),with_state:withState},{timeout:12000});
}
async function readStation(c:Config) {
  const parsed=state.safeParse(await presence(c,true));
  if(!parsed.success) throw Error(issue("invalidState"));
  const info=parsed.data;
  const device=info.devices.find(d=>d.id===info.device_id);
  const login=info.person.id==="owner"?"owner":"invite";
  const profile=device?.profile||c.profile;
  if((pending() || c.code || c.login!==login || c.profile!==profile || c.deviceId!==info.device_id || c.personId!==info.person.id) && (pending()||config())?.secret===c.secret) {
    save({...c,login,profile,code:"",deviceId:info.device_id,personId:info.person.id});
  }
  await adoptJobs({...c,deviceId:info.device_id,personId:info.person.id},info.jobs);
  return info;
}
export default function contribute(server:PluginServerContext) {
  const stopAudio=audioShare(server);
  const stopMax=localMax(server);
  invitations(server);
  productImports(server);
  let host:PluginHandlerContext["paseo"]|undefined;
  const stopSiteEditor=siteEditor(server,()=>host);
  // Finish an approved activation before cancelling or replacing its local credential.
  let changes=Promise.resolve();
  function inLoginOrder<T>(operation:()=>Promise<T>|T) {
    const result=changes.then(operation);
    changes=result.then(()=>{},()=>{});
    return result;
  }
  let heartbeating=false, checkingLogin=false, checkingRelay=false;
  const runJobs=()=>{void tick().catch(()=>{});};
  const poll=()=>{
    const active=config();
    if(active && !active.code)syncFiles(active);
    if(active && !active.code && !checkingRelay) {
      checkingRelay=true;
      void inLoginOrder(()=>finishRelay(active)).catch(()=>{}).finally(()=>{checkingRelay=false;});
    }
    if(active && !active.code && !heartbeating) {
      heartbeating=true;
      void (adoptedJobs(active)?presence(active):readStation(active)).then(runJobs).catch(()=>{}).finally(()=>{heartbeating=false;});
    }
    if((pending() || active?.code) && !checkingLogin) {
      checkingLogin=true;
      void inLoginOrder(async()=>{
        const waiting=pending() || (config()?.code ? config() : null);
        if(waiting) await readStation(waiting);
      }).then(runJobs).catch(()=>{}).finally(()=>{checkingLogin=false;});
    }
  };
  const timer=setInterval(poll,12000);
  const captureTimer=setInterval(()=>{const c=config();if(c&&!c.code)syncFiles(c);},3000);
  poll();
  server.handle(localRpc,(_,{paseo})=>{
    host=paseo;
    const c=pending()||config();
    return {name:c?.name||localName,origin:c?.origin||defaultOrigin,profile:c?.profile||"integrator",login:c?.login||"owner",active:!!config()&&!config()?.code};
  });
  server.handle(statusRpc,()=>inLoginOrder(async()=>{
    const c=pending()||config();
    let message="";
    let current=null;
    if(c) {
      try {
        current=await readStation(c);
      } catch(err) {
        if(!(err instanceof ApiError && err.status===401 && c.code))
          message=err instanceof Error?err.message:issue("offline");
      }
    }
    return {name:c?.name||localName,origin:c?.origin||defaultOrigin,state:current,message,fileIssue:syncIssue(c),pair:!current&&c?.code?pairing(c):null,...health};
  }));
  server.handle(setupRpc,input=>inLoginOrder(async()=>{
    const c=prepare(input.origin,input.name,input.profile);
    const previous=config();
    if(previous && !previous.code && installationKey(previous.origin)===installationKey(c.origin)) {
      // Bind a pre-upgrade login before issuing its successor on this machine.
      try { await presence(previous); }
      catch(e) { if(!(e instanceof ApiError && [401,409].includes(e.status))) throw e; }
    }
    if(input.invite) {
      const former=pending();
      c.code="";c.login="invite";
      save(c,true);
      try { await request(c,"join",{code:input.invite,proof:hash(c.secret),name:c.name,binding:loginBinding(c)},{anonymous:true}); }
      catch(e) {
        if(e instanceof ApiError && e.status>=400 && e.status<500) {
          if(former) save(former,true); else clearPending();
          throw e;
        }
        // An interrupted response can follow a successful redemption. Keep the credential for polling.
      }
    } else save(c,true);
    poll();
    return {ok:true};
  }));
  server.handle(workspaceFilesRpc,async(input,context)=>{
    const c=connected();
    const workspace=await context.paseo.workspaces.ref(input.workspace).refresh();
    if(!workspace?.workspaceDirectory)throw Error(issue("folderUnavailable"));
    const target=input.dialog?await linkWorkspace(c,workspace.workspaceDirectory,input.workspace,input.dialog):await locate(c,workspace.workspaceDirectory);
    if(!target)return {linked:false,name:"",files:[]};
    const result=await request(c,"jobs/"+target+"/files");
    return workspaceFilesRpc.output.parse({...(result as object),linked:true});
  });
  server.handle(agendaRpc,async({day,days,manager})=>{
    const query=new URLSearchParams({days:String(days)});
    if(day)query.set("day",day);
    if(manager)query.set("manager",manager);
    return agendaRpc.output.parse(await request(connected(),"agenda?"+query));
  });
  server.handle(agendaActionRpc,async({operation,request_id})=>
    agendaActionRpc.output.parse(await request(connected(),"agenda/action",{...operation,request_id})));
  server.handle(agendaChatRpc,async input=>
    agendaChatRpc.output.parse(await request(connected(),"agenda/assistant",input,{timeout:245000})));
  server.handle(resourceRpc,async()=>resourceRpc.output.parse(await request(connected(),"resources",undefined,{timeout:9000})));
  server.handle(productsRpc,async ({query,page,publication,group_by,category})=>{
    const params=new URLSearchParams({q:query,page:String(page)});
    if(publication)params.set("publication",publication);
    if(group_by)params.set("group_by",group_by);
    if(category)params.set("category",category);
    const data=productsRpc.output.parse(await request(connected(),"products?"+params));
    if((publication && data.publication!==publication) ||
       (category && data.category!==category && (data.status==="ready"||data.status==="stale")))
      return {...data,publication:publication??data.publication,status:"unavailable" as const,sections:undefined,
        category:undefined,products:[],total:0,page:1,pages:0,can_edit:false,site:null};
    return data;
  });
  server.handle(editProductRpc,async ({pk,...body})=>editProductRpc.output.parse(
    await request(connected(),"products/"+pk+"/edit",body,{timeout:35000})));
  server.handle(productAccessRpc,async ()=>productAccessRpc.output.parse(await request(connected(),"products/access")));
  server.handle(saveProductAccessRpc,async body=>saveProductAccessRpc.output.parse(await request(connected(),"products/access",body)));
  server.handle(listRpc,async()=>z.array(dialog).parse(await request(connected(),"dialogs")));
  server.handle(waitingRpc,async({countOnly})=>{
    const c=config(),empty={enabled:false,count:0,rows:[]};
    if(!c||c.code||pending())return empty;
    try {return waitingRpc.output.parse(await request(c,countOnly?"waiting?count_only=true":"waiting"));}
    catch(e){if(e instanceof ApiError&&e.status===401)return empty;throw e;}
  });
  server.handle(shortcutsRpc,async()=>{
    const c=config();
    if(!c || c.code || pending()) return {pinned:[],recent:[]};
    try {return shortcutsRpc.output.parse(await request(c,"dialog-shortcuts"));}
    catch(e){if(e instanceof ApiError && e.status===401)return {pinned:[],recent:[]};throw e;}
  });
  server.handle(pinRpc,async v=>pinRpc.output.parse(await request(connected(),"dialog-pin",v)));
  server.handle(windowRpc,async v=>windowRpc.output.parse(await request(connected(),"dialog-window",v,{timeout:8000})));
  server.handle(unreadRpc,async(_,{paseo})=>{
    host=paseo;
    const c=config();
    if(!c || c.code || pending()) return {count:0};
    try { return unreadRpc.output.parse(await request(c,"unread")); }
    catch(e) { if(e instanceof ApiError && e.status===401) return {count:0}; throw e; }
  });
  server.handle(seenRpc,async v=>seenRpc.output.parse(await request(connected(),"mark-read",{dialog:v.id,person:v.person,through:v.through,window:v.window})));
  server.handle(clientsRpc,async()=>z.array(card).parse(await request(connected(),"clients")));
  server.handle(clientOverviewRpc,async()=>{
    const data=await request(connected(),"clients?overview=true");
    return clientOverviewRpc.output.parse(Array.isArray(data)?{cards:data,scan:null}:data);
  });
  server.handle(companiesRpc,async()=>companiesRpc.output.parse(await request(connected(),"companies")));
  server.handle(relayRpc,async()=>relayRpc.output.parse(await request(connected(),"relay")));
  server.handle(saveRelayRpc,async v=>saveRelayRpc.output.parse(await request(connected(),"relay",v)));
  server.handle(stationRelayRpc,async()=>{
    const c=connected();
    await request(c,"relay"); // Same live administrator check as editing any station.
    return relayIdentity(c);
  });
  server.handle(prepareRelayRpc,v=>inLoginOrder(()=>prepareRelay(connected(),v)));
  server.handle(applyRelayRpc,({ticket})=>inLoginOrder(()=>applyRelay(connected(),ticket)));
  server.handle(discardRelayRpc,({ticket})=>inLoginOrder(()=>discardRelay(connected(),ticket)));
  server.handle(saveCompaniesRpc,async v=>saveCompaniesRpc.output.parse(await request(connected(),"companies",v)));
  server.handle(archiveRpc,async()=>archiveRpc.output.parse(await request(connected(),"archive")));
  server.handle(archiveSummaryRpc,async v=>archiveSummaryRpc.output.parse(await request(connected(),"archive/"+v.project)));
  server.handle(evidenceRpc,async v=>{
    const path="clients/"+encodeURIComponent(v.client)+"/evidence"+(v.dialog?"?dialog="+encodeURIComponent(v.dialog):"");
    return evidenceRpc.output.parse(await request(connected(),path,undefined,{timeout:60000}));
  });
  server.handle(clientFilesRpc,async input=>{
    const c=connected();
    const rows=z.object({files:z.array(z.object({key:z.string(),name:z.string(),size:z.number(),
      path:z.string().regex(/^\/paseo\/original\/[A-Za-z0-9_-]{43}$/)})),mentions:clientFilesRpc.output.shape.mentions})
      .parse(await request(c,"client-files",input));
    return {files:rows.files.map(({path,...file})=>({...file,url:c.origin+path})),mentions:rows.mentions};
  });
  server.handle(memoryQueryRpc,async v=>memoryQueryRpc.output.parse(await request(connected(),"memory/query",v,{timeout:110000})));
  server.handle(projectRpc,async v=>projectRpc.output.parse(await request(connected(),"memory/project",v,{timeout:60000})));
  server.handle(projectLinkRpc,async v=>projectLinkRpc.output.parse(await request(connected(),"memory/link",v)));
  server.handle(readRpc,async v=>{
    const path="dialogs/"+encodeURIComponent(v.id)+(v.before?"?before="+v.before:"");
    return detail.parse(await request(connected(),path,undefined,{dialogWindow:v.window}));
  });
  server.handle(beginAttachmentRpc,async v=>{
    const c=connected();
    const grant=z.object({id:z.string(),token:z.string()}).parse(await request(c,"dialog-attachments/begin",v));
    return beginAttachmentRpc.output.parse({...grant,origin:c.origin});
  });
  server.handle(attachmentStatusRpc,async v=>attachmentStatusRpc.output.parse(await request(connected(),"dialog-attachments/status",v)));
  server.handle(discardAttachmentRpc,async v=>discardAttachmentRpc.output.parse(await request(connected(),"dialog-attachments/discard",v)));
  server.handle(recallDialogRpc,async v=>recallDialogRpc.output.parse(await request(connected(),"dialog-attachments/recall",v)));
  server.handle(draftReplyRpc,async ({dialog,...v})=>draftReplyRpc.output.parse(
    await request(connected(),"dialogs/"+encodeURIComponent(dialog)+"/draft",v,{timeout:55000})));
  server.handle(actRpc,async(input,context)=>{
    if(input.action==="cancel-login")return inLoginOrder(()=>{clearPending();return {ok:true};});
    if(input.action==="disconnect")return inLoginOrder(async()=>{
      const c=connected();
      try {const s=state.parse(await presence(c,true));await request(c,"revoke-device",{device:s.device_id});}
      catch(e){if(!(e instanceof ApiError && e.status===401)) throw e;}
      forget();return {ok:true};
    });
    const c=connected();
    if(input.action==="probe"){await probe(true);poll();return {ok:true};}
    if(input.action==="agent"||input.action==="order-agent"){
      const s=await readStation(c);
      const active=connected();
      let id:string, test=false;
      if(input.action==="agent"){
        const assignment=s.jobs.find(j=>j.id===input.job && j.device===s.device_id);
        if(!assignment)throw Error(issue("wrongWorkstation"));
        id=assignment.id; test=assignment.test;
      }else{
        id=z.object({id:z.string().regex(/^[a-f0-9]{24}$/)}).parse(await request(active,"open-workspace",{dialog:input.dialog})).id;
      }
      const cwd=folder(id,active);
      if(test)await mkdir(cwd,{recursive:true,mode:0o700});else await bind(active,id);
      const agent=await context.paseo.agents.create({cwd,config:{provider:"codex"},title:"XCRM · "+id,
        labels:{source:"topclimat",job:id}});
      return {ok:true,agent:agent.id};
    }
    const {action,...args}=input;
    const body=action==="job"?{...args,request:("request" in args && args.request)||randomBytes(16).toString("hex")}:args;
    let response:unknown;
    try { response=await request(c,action,body); }
    catch(error) {
      if(action==="reply"&&error instanceof ApiError&&error.status>=400&&error.status<500)
        return {ok:false,status:"rejected",message:error.message};
      throw error;
    }
    const res=z.object({status:z.string().optional(),code:z.string().optional(),path:z.string().optional()}).parse(response);
    if(action==="job") poll();
    return {ok:true,status:res.status,code:res.code,url:res.path&&/^\/paseo\/result\/[A-Za-z0-9_-]+$/.test(res.path)?c.origin+res.path:undefined};
  });
  return ()=>{stopMax();stopAudio();stopSiteEditor();clearInterval(timer);clearInterval(captureTimer);};
}
