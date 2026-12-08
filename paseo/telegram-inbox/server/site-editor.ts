import type {PluginHandlerContext,PluginServerContext} from "@getpaseo/plugin/server";
import {randomBytes,randomUUID} from "node:crypto";
import {existsSync,mkdirSync,openAsBlob,readFileSync,readdirSync,renameSync,rmdirSync,unlinkSync,writeFileSync} from "node:fs";
import {mkdir,realpath,rm,writeFile} from "node:fs/promises";
import {join,relative,resolve} from "node:path";
import {z} from "zod";
import {backupList,backupListRpc,backupRef,type BackupRef,closeEditorRpc,commitId,diffEditorRpc,editorId,editorJob,editorJobsRpc,
  openPreviewRpc,publishEditorRpc,restoreBackupRpc,retryEditorRpc,startEditorRpc,testEditorRpc} from "../shared/site-editor";
import {config,hash,home,pending,request} from "./station";
import {candidateBundle,checkoutSite,problem,reviewDiff,snapshot,workingTree} from "./site-git";
import {TransferMeter,type ReportTransfer} from "./site-transfer";
import {inspectPage,livePreview,pagePath,removePreview,runPreview} from "./site-preview";
import {siteBackup} from "./site-backup";
import {defaultCodexModel} from "./codex-model";
import {installPreviewClient,listenForPreview,previewAgentConfig,previewSession,type PreviewInput} from "./site-preview-access";

type Paseo = PluginHandlerContext["paseo"];
const identity = z.object({person:z.string().min(1),device:z.string().min(1),configured:z.boolean()});
const skills = z.object({backup_skill:z.string().min(100),instructions:z.string().min(100),content_skill:z.string().min(100),content_import:z.string().min(100)});
async function station() {
  const c = config();
  if (!c || c.code || pending()) throw problem("connectFirst");
  const who = identity.parse(await request(c,"site-editor"));
  if (config()?.secret!==c.secret || pending()) throw problem("sign_in");
  const root = join(home,"site-editor",hash(JSON.stringify([c.origin,who.person,who.device])).slice(0,32));
  mkdirSync(root,{recursive:true,mode:0o700});
  return {root,c,configured:who.configured};
}
type Station = Awaited<ReturnType<typeof station>>;
function write(path:string,value:unknown) {
  const temp = path+"."+randomBytes(8).toString("hex");
  writeFileSync(temp,JSON.stringify(value),{mode:0o600,flag:"wx"});
  renameSync(temp,path);
}
const record = editorJob.omit({transfer:true,receivedBytes:true}).extend({tree:z.string(),language:z.string(),agentKey:z.string().uuid(),
  central:z.boolean().default(false),backupChoice:backupRef.nullable().optional()});
type Job = z.infer<typeof record>;
const dirFor = (s:Station,id:string)=>join(s.root,"jobs",editorId.parse(id));
const jobs = new Set<string>();
const checkedAt = new Map<string,number>();
const transfers = new Map<string,TransferMeter>();
function track(dir:string,sample:Parameters<ReportTransfer>[0]) {
  const meter=transfers.get(dir);
  if (meter) meter.update(sample);
  else transfers.set(dir,new TransferMeter(sample));
}
function publicJob(dir:string,job:Job) {
  const transfer=transfers.get(dir)?.read();
  return editorJob.parse({...job,transfer,receivedBytes:transfer?.bytes,canRetry:canRetry(job)});
}
function persist(dir:string,job:Job,patch:Partial<Job>={}) {
  Object.assign(job,patch);
  write(join(dir,"job.json"),job);
  return job;
}
function read(dir:string):Job {
  const file = join(dir,"job.json");
  if (!existsSync(file)) throw problem("editorMissing");
  const job = record.parse(JSON.parse(readFileSync(file,"utf8")));
  if (!jobs.has(dir)) {
    if (job.stage==="dispatching") return persist(dir,job,{stage:"uncertain",issue:"editorDispatchUnknown"});
    if (job.stage==="pushing") return persist(dir,job,{stage:"tested",issue:"editorInterrupted"});
    if (job.stage==="closing") return persist(dir,job,{stage:"failed",step:"remove",issue:"editorCloseInterrupted",url:""});
    if (["preparing","testing"].includes(job.stage)) return persist(dir,job,{stage:"failed",issue:"editorInterrupted",url:""});
  }
  return job;
}
function code(e:unknown) {return e instanceof Error && /^XCRM:\w+$/.test(e.message)?e.message.slice(5):"editorFailed";}
function background(dir:string,job:Job,operation:()=>Promise<void>) {
  jobs.add(dir);
  void operation().catch(e=>persist(dir,job,{stage:"failed",issue:code(e),tests:(e as {test?:string})?.test||""}))
    .finally(()=>jobs.delete(dir));
}
function canRetry(job:Job) {
  return job.central && !job.agent && job.stage==="failed" && ["checkout","chat"].includes(job.step);
}
function prepare(s:Station,dir:string,job:Job,paseo:Paseo) {
  persist(dir,job,{stage:"preparing",step:"checkout",issue:"",tests:""});
  background(dir,job,async()=>{
    const prefix = jobPath(job.id);
    track(dir,{phase:"gitWaiting",done:0});
    let base:string;
    try {
      const source=z.object({base:commitId,sourceScope:z.string().regex(/^[a-f0-9]{64}$/).optional()}).parse(await request(s.c,prefix+"/begin",{}));
      base=source.base;
      if (job.base && base!==job.base) throw problem("editorBaseChanged");
      const cache=source.sourceScope?join(s.root,"git-"+hash(s.c.secret+":"+source.sourceScope)):undefined;
      await checkoutSite(dir,{url:s.c.origin+"/paseo/api/"+prefix+"/source.git",stationSecret:s.c.secret},base,cache,sample=>track(dir,sample));
    } finally {transfers.delete(dir);}
    persist(dir,job,{base,step:"chat"});
    await createChat(s,dir,job,paseo);
    await preview(s,dir,job,true);
  });
  return editorJob.parse(job);
}
async function createChat(s:Station,dir:string,job:Job,paseo:Paseo) {
  const ctx = skills.parse(await request(s.c,"site-editor?skills=true"));
  const refs = join(dir,"skills"), codeSkill = join(refs,"topclimat58-site-code"),content = join(refs,"topclimat58-site");
  const backupSkill = join(refs,"topclimat58-site-backup");
  await mkdir(backupSkill,{recursive:true,mode:0o700});
  await writeFile(join(backupSkill,"SKILL.md"),ctx.backup_skill);
  await mkdir(codeSkill,{recursive:true,mode:0o700});
  await mkdir(content,{recursive:true,mode:0o700});
  await writeFile(join(codeSkill,"SKILL.md"),ctx.instructions);
  await writeFile(join(content,"SKILL.md"),ctx.content_skill);
  await writeFile(join(content,"paseo-import.md"),ctx.content_import);
  const cwd = join(dir,"work");
  const model = await defaultCodexModel(paseo,cwd);
  if (!model) throw problem("editorNoModel");
  await installPreviewClient(dir);
  const agent = await paseo.agents.create({agentId:job.agentKey,idempotencyKey:job.id,cwd,
    title:job.language.startsWith("ru")?"Изменить сайт":"Edit website",
    config:{provider:"codex/"+model,...previewAgentConfig(dir,previewSession(s.c.origin,job.id,job.agentKey)),
      systemPrompt:ctx.instructions+"\n\nSkill file: "+join(codeSkill,"SKILL.md")+
      "\nCatalog content skill: "+join(content,"SKILL.md"),options:{sandbox_mode:"workspace-write",
      approval_policy:"never",sandbox_workspace_write:{network_access:false}}},
    labels:{source:"xcrm-site-editor"},metadata:{xcrmSiteEditor:job.id}});
  if (agent.id!==job.agentKey) throw problem("editorFailed");
  persist(dir,job,{agent:agent.id});
}
async function preview(s:Station,dir:string,job:Job,initial:boolean,path="/",refresh=false,choice?:BackupRef) {
  persist(dir,job,{step:refresh?"refreshBackup":"backup"});
  const pinned = job.backupChoice===undefined ? job.backupStamp||undefined : job.backupChoice??undefined;
  const copy = await siteBackup(s.c,job.id,refresh,join(dir,"backup-inputs"),sample=>{
    if (sample) {
      if (job.step!=="downloadBackup") persist(dir,job,{step:"downloadBackup"});
      track(dir,sample);
    } else {
      transfers.delete(dir);
      persist(dir,job,{step:"backup"});
    }
  },refresh?choice:pinned).finally(()=>transfers.delete(dir));
  // Keep the running preview and its revision available if the requested archive cannot be obtained.
  persist(dir,job,{step:"snapshot"});
  let test = !initial;
  let revision;
  try {
    revision = await snapshot(dir,job.base,initial).catch(e=>{
      if (initial || code(e)!=="editorNoChanges") throw e;
      test = false;
      return snapshot(dir,job.base,true);
    });
  } catch (e) {
    if (copy.backup) for (const file of [copy.backup.sql,copy.backup.archive]) await rm(file,{force:true});
    throw e;
  }
  persist(dir,job,{sha:revision.sha,tree:revision.tree,changes:revision.changes,url:"",issue:"",tests:"",screenshots:[],page:path,
    backupChoice:copy.source??null,backup:false,backupStamp:""});
  const url = await runPreview(dir,copy.backup,test,step=>persist(dir,job,{step}));
  persist(dir,job,{backup:!!copy.backup,backupStamp:copy.stamp});
  if (test) {
    persist(dir,job,{step:"browser",url});
    for (const viewport of ["desktop","mobile"] as const) {
      job.screenshots.push(await inspectPage(dir,job.sha,path,viewport,url));
    }
  }
  persist(dir,job,{url,stage:test?"tested":"preview",step:"",issue:!initial&&!test&&!refresh?"editorNoChanges":""});
}
function startTest(s:Station,dir:string,job:Job,path=job.page||"/",refresh=false,backup?:BackupRef) {
  if (jobs.has(dir)) {
    if (job.stage==="testing" && !refresh) return job;
    throw problem("editorNotReady");
  }
  if (!job.agent || job.step==="remove" || !["preview","tested","failed"].includes(job.stage)) throw problem("editorNotReady");
  persist(dir,job,{stage:"testing",step:refresh?"refreshBackup":"backup",issue:"",tests:""});
  background(dir,job,()=>preview(s,dir,job,false,path,refresh,backup));
  return job;
}
const releaseReceipt = z.object({stage:z.enum(["pushed","submitted","uncertain","deployed","deployFailed"]),issue:z.string()});
const jobPath = (id:string) => "site-editor/"+id;

async function workflowStatus(s:Station,dir:string,job:Job) {
  if (!job.central || !["submitted","uncertain"].includes(job.stage) || jobs.has(dir) || Date.now()-(checkedAt.get(dir)??0)<20000) return job;
  checkedAt.set(dir,Date.now());
  try {
    const result = releaseReceipt.parse(await request(s.c,jobPath(job.id)+"/status"));
    if (!existsSync(join(dir,"job.json")) || jobs.has(dir)) return job;
    const current = read(dir);
    if (current.sha!==job.sha || !["submitted","uncertain"].includes(current.stage)) return current;
    return persist(dir,current,result);
  } catch {return job;} // Keep the receipt while XCRM or GitHub is unreachable.
}

async function publish(s:Station,dir:string,job:Job,sha:string) {
  if (!job.central) throw problem("editorTargetChanged");
  if (sha!==job.sha || !["tested","pushed","submitted","uncertain","dispatching","pushing","deployed","deployFailed"].includes(job.stage))
    throw problem("editorNotReady");
  if (jobs.has(dir) || !["tested","pushed"].includes(job.stage)) return job;
  jobs.add(dir);
  const release = jobPath(job.id)+"/"+sha;
  try {
    if (job.stage==="tested") {
      if (await workingTree(dir)!==job.tree) {
        persist(dir,job,{stage:"failed",issue:"editorWorkChanged"});
        throw problem("editorWorkChanged");
      }
      persist(dir,job,{stage:"pushing",issue:""});
      try {
        const bundle = await candidateBundle(dir,job.base,sha);
        try {
          const data = await openAsBlob(bundle);
          if (data.size>128*1024*1024) throw problem("editorBundle");
          const result = await request(s.c,release+"/publish",undefined,{method:"PUT",data,mime:"application/x-git-bundle",timeout:600000});
          persist(dir,job,releaseReceipt.parse(result));
        } finally {await rm(bundle,{force:true});}
      } catch (e) {persist(dir,job,{stage:"tested",issue:code(e)});throw e;}
    }
    if (job.stage!=="pushed") return job;
    persist(dir,job,{stage:"dispatching"});
    try {
      persist(dir,job,releaseReceipt.parse(await request(s.c,release+"/dispatch",{})));
    } catch (e) {
      const error = code(e);
      const lost = ["serverOffline","incompleteResponse","unexpectedWebPage","editorDispatchUnknown"].includes(error);
      persist(dir,job,{stage:lost?"uncertain":"pushed",issue:lost?"editorDispatchUnknown":error});
    }
    return job;
  } finally {jobs.delete(dir);}
}

async function closePreview(s:Station,id:string,paseo:Paseo) {
  const dir = dirFor(s,id);
  if (!existsSync(dir)) return {ok:true};
  if (jobs.has(dir)) throw problem("editorNotReady");
  jobs.add(dir);
  try {
    if (relative(join(await realpath(s.root),"jobs",id),await realpath(dir))) throw problem("editorCloseFiles");
    const row = join(dir,"job.json");
    if (!existsSync(row)) {
      // A workstation can stop between unlinking the last file and removing its empty directory.
      try {rmdirSync(dir);} catch {throw problem("editorCloseFiles");}
      return {ok:true};
    }
    const job = read(dir);
    if (job.id!==id || (job.agent && job.agent!==job.agentKey)) throw problem("editorCloseChat");
    persist(dir,job,{stage:"closing",step:"remove",url:"",issue:"",tests:""});
    let issue = "editorCloseChat";
    try {
      const chat = paseo.agents.ref(job.agentKey);
      const agent = (await chat.refresh())?.agent;
      if (agent && !agent.archivedAt) {
        if (agent.id!==job.agentKey || agent.metadata?.xcrmSiteEditor!==id || relative(join(dir,"work"),agent.cwd)) throw problem(issue);
        // The provider and its tools can hold the working directory open on Windows.
        await chat.archive();
      }
      issue = "editorCloseDocker";
      await removePreview(dir);
      issue = "editorCloseFiles";
      for (const name of readdirSync(dir)) {
        if (name!=="job.json") await rm(join(dir,name),{recursive:true,force:true,maxRetries:5,retryDelay:200});
      }
      // Keep the card available for retries until the last resource has been removed.
      unlinkSync(row);
      rmdirSync(dir);
    } catch {
      persist(dir,job,{stage:"failed",issue});
      throw problem(issue);
    }
    checkedAt.delete(dir);
    return {ok:true};
  } finally {jobs.delete(dir);}
}

// Older previews remain available for local review. Discard the old local credentials
// without decrypting them or sending them to the central configuration.
function upgradeProfiles() {
  const parent = join(home,"site-editor");
  if (!existsSync(parent)) return;
  for (const profile of readdirSync(parent,{withFileTypes:true})) {
    if (!profile.isDirectory() || !editorId.safeParse(profile.name).success) continue;
    const root = join(parent,profile.name),file = join(root,"settings.json");
    if (!existsSync(file)) continue;
    // This file belonged exclusively to the retired workstation settings.
    unlinkSync(file);
    const jobsRoot = join(root,"jobs");
    if (existsSync(jobsRoot)) for (const task of readdirSync(jobsRoot,{withFileTypes:true})) {
      if (!task.isDirectory() || !editorId.safeParse(task.name).success) continue;
      const dir = join(jobsRoot,task.name),row = join(dir,"job.json");
      const fetchHead = join(dir,"objects.git","FETCH_HEAD");
      if (existsSync(fetchHead)) unlinkSync(fetchHead);
      if (existsSync(row)) {
        let previous;
        try {previous = JSON.parse(readFileSync(row,"utf8"));} catch {continue;}
        if (previous && typeof previous==="object") {
          for (const key of ["repository","branch","actions","runId","backupPath"]) delete previous[key];
          write(row,previous);
        }
      }
    }
  }
}

export function siteEditor(server:PluginServerContext) {
  upgradeProfiles();
  const connections=new Map<string,Promise<()=>void>>();
  function disconnect(agent:string) {
    const connection=connections.get(agent);
    connections.delete(agent);
    void connection?.then(close=>close(),()=>{});
  }
  server.handle(editorJobsRpc,async()=>{
    const s = await station(),dir = join(s.root,"jobs");
    if (!existsSync(dir)) return [];
    const ids = readdirSync(dir).filter(id=>editorId.safeParse(id).success && existsSync(join(dir,id,"job.json")));
    const rows = await Promise.all(ids.map(async id=>{
      const task = dirFor(s,id);
      const job = await workflowStatus(s,task,read(task));
      return publicJob(task,job);
    }));
    return rows.sort((a,b)=>b.created-a.created);
  });
  server.handle(backupListRpc,async()=>backupList.parse(await request((await station()).c,"site-editor/backups")));
  server.handle(startEditorRpc,async({id,language,backup},{paseo})=>{
    const s = await station(),dir = dirFor(s,id);
    if (existsSync(join(dir,"job.json"))) return editorJob.parse(read(dir));
    if (!s.configured) throw problem("editorSettings");
    mkdirSync(dir,{recursive:true,mode:0o700});
    return prepare(s,dir,{id,agentKey:randomUUID(),language,stage:"preparing",step:"checkout",central:true,base:"",
      sha:"",tree:"",url:"",backup:false,backupStamp:"",backupChoice:backup??null,created:Date.now(),
      changes:"",tests:"",issue:"",page:"/",screenshots:[]},paseo);
  });
  server.handle(retryEditorRpc,async({id},{paseo})=>{
    const s = await station(),dir = dirFor(s,id),job = read(dir);
    if (jobs.has(dir) && job.stage==="preparing") return editorJob.parse(job);
    if (jobs.has(dir) || !canRetry(job)) throw problem("editorNotReady");
    if (!s.configured) throw problem("editorSettings");
    return prepare(s,dir,job,paseo);
  });
  server.handle(testEditorRpc,async({id})=>{
    const s = await station(),dir = dirFor(s,id);
    return editorJob.parse(startTest(s,dir,read(dir)));
  });
  server.handle(restoreBackupRpc,async({id,backup})=>{
    const s = await station(),dir = dirFor(s,id);
    return editorJob.parse(startTest(s,dir,read(dir),undefined,true,backup));
  });
  server.handle(openPreviewRpc,async({id})=>{
    const dir = dirFor(await station(),id),job = read(dir);
    if (!job.url || jobs.has(dir)) throw problem("editorNotReady");
    const url = await livePreview(dir,job.url);
    if (url!==job.url && !jobs.has(dir) && existsSync(join(dir,"job.json"))) {
      const current = read(dir);
      if (current.sha===job.sha) persist(dir,current,{url});
    }
    return {url};
  });
  server.handle(diffEditorRpc,async({id,sha})=>{
    const dir = dirFor(await station(),id),job = read(dir);
    if (job.step==="remove" || job.sha!==sha || !job.changes) throw problem("editorNotReady");
    return reviewDiff(dir,job.base,sha);
  });
  server.handle(publishEditorRpc,async({id,sha})=>{
    const s = await station(),dir = dirFor(s,id);
    return editorJob.parse(await publish(s,dir,read(dir),sha));
  });
  server.handle(closeEditorRpc,async({id},{paseo})=>closePreview(await station(),id,paseo));
  server.addHook("agent.open.before",async({request:opening})=>{
    const id = editorId.safeParse(opening.metadata.xcrmSiteEditor);
    if (!id.success || opening.purpose!=="interactive" || opening.labels.source!=="xcrm-site-editor") return;
    const owner=await station(),dir=dirFor(owner,id.data),opened=read(dir);
    if (opened.agentKey!==opening.agentId || resolve(opening.cwd)!==resolve(dir,"work")) throw problem("role_denied");
    const session=previewSession(owner.c.origin,id.data,opening.agentId);
    if (!connections.has(opening.agentId)) {
      const connect=async()=>{
        await installPreviewClient(dir);
        return listenForPreview(dir,session,async({action,path,backup,viewport}:PreviewInput)=>{
          const s=await station();
          if (dirFor(s,id.data)!==dir) throw problem("role_denied");
          const job=read(dir);
          if (job.agentKey!==opening.agentId || job.stage==="closing") throw problem("role_denied");
          if (action==="list_backups") return backupList.parse(await request(s.c,"site-editor/backups"));
          if (action==="browse") {
            if (jobs.has(dir) || !job.url) throw problem("editorNotReady");
            jobs.add(dir);
            try {return {sha:job.sha,screenshot:await inspectPage(dir,job.sha,pagePath(path||job.page),viewport||"desktop",job.url)};}
            finally {jobs.delete(dir);}
          }
          const state=action==="status"?await workflowStatus(s,dir,job):startTest(s,dir,job,pagePath(path||job.page),action==="refresh_backup",backup);
          return publicJob(dir,state);
        });
      };
      const connection=connect();
      connections.set(opening.agentId,connection);
      try {await connection;}
      catch(e) {if(connections.get(opening.agentId)===connection) connections.delete(opening.agentId);throw e;}
    } else await connections.get(opening.agentId);
    return {...opening,env:{...opening.env,XCRM_SITE_PREVIEW_SESSION:session},appendSystemPrompt:[...(opening.appendSystemPrompt??[]),
      "Use the xcrm_preview server's xcrm_site_preview tool. Older chats use the equivalent workstation command. "+
      "If that tool is absent or reports an unavailable approval, from the working copy run node ../preview-control/client.cjs status, "+
      "test /affected/path/, browse /affected/path/ desktop (or mobile), list_backups, or refresh_backup [backup JSON]. "+
      "The command runs the same preview actions. Poll status until tested or failed and inspect the returned screenshots."]};
  });
  server.addHook("agent.archive.after",async({agent})=>disconnect(agent.id));
  return ()=>{for(const id of connections.keys()) disconnect(id);};
}
