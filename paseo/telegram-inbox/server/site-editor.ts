import type {PluginHandlerContext,PluginServerContext} from "@getpaseo/plugin/server";
import {randomBytes,randomUUID} from "node:crypto";
import {existsSync,mkdirSync,openAsBlob,readFileSync,readdirSync,renameSync,rmdirSync,unlinkSync,writeFileSync} from "node:fs";
import {mkdir,realpath,rm,writeFile} from "node:fs/promises";
import {join,relative,resolve} from "node:path";
import {z} from "zod";
import {backupList,backupListRpc,backupRef,type BackupRef,closeEditorRpc,commitId,diagnoseEditorRpc,diffEditorRpc,editorId,editorJob,editorJobsRpc,
  openPreviewRpc,publishEditorRpc,restoreBackupRpc,retryEditorRpc,startEditorRpc,testEditorRpc} from "../shared/site-editor";
import {ApiError,config,hash,home,pending,request} from "./station";
import {candidateBundle,checkoutSite,problem,reviewDiff,snapshot,workingTree} from "./site-git";
import {TransferMeter,type ReportTransfer} from "./site-transfer";
import {checkPreviewContainer,checkPreviewDocker,inspectPage,livePreview,pagePath,preparePreviewImage,removePreview,runPreview} from "./site-preview";
import {siteBackup} from "./site-backup";
import {defaultCodexModel} from "./codex-model";
import {diagnosticPrompt} from "./site-diagnostics";
import {windowsDiagnosticContext} from "./site-windows";
import {installPreviewClient,listenForPreview,previewAgentConfig,previewSession,type PreviewInput} from "./site-preview-access";

type Paseo = PluginHandlerContext["paseo"];
const identity = z.object({person:z.string().min(1),device:z.string().min(1),configured:z.boolean()});
const skills = z.object({backup_skill:z.string().min(100),instructions:z.string().min(100),content_skill:z.string().min(100),content_import:z.string().min(100)});
const profileRoot=(origin:string,person:string,device:string)=>join(home,"site-editor",hash(JSON.stringify([origin,person,device])).slice(0,32));
async function station(timeout?:number) {
  const c = config();
  if (!c || c.code || pending()) throw problem("connectFirst");
  const who = identity.parse(await request(c,"site-editor",undefined,{timeout}));
  if (config()?.secret!==c.secret || pending()) throw problem("sign_in");
  const root = profileRoot(c.origin,who.person,who.device);
  mkdirSync(root,{recursive:true,mode:0o700});
  return {root,c,configured:who.configured};
}
type Station = Awaited<ReturnType<typeof station>>;
function write(path:string,value:unknown) {
  const temp = path+"."+randomBytes(8).toString("hex");
  writeFileSync(temp,JSON.stringify(value),{mode:0o600,flag:"wx"});
  renameSync(temp,path);
}
const operation=z.object({kind:z.enum(["initial","test","refresh"]),page:z.string(),
  source:backupRef.optional(),retries:z.number().int().nonnegative().default(0),badCopies:z.number().int().nonnegative().default(0)});
type Operation=z.infer<typeof operation>;
const record = editorJob.omit({transfer:true,receivedBytes:true}).extend({tree:z.string(),language:z.string(),agentKey:z.string().uuid(),
  central:z.boolean().default(false),backupChoice:backupRef.nullable().optional(),resume:operation.nullable().optional()});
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
    if (job.central && job.resume===undefined && !job.sha && transferSteps.has(job.step) &&
      (job.stage==="preparing" || job.stage==="failed" && legacyTransferErrors.has(job.issue))) {
      // Old initial stands recorded their backup choice. A legacy refresh of an existing preview did not.
      return persist(dir,job,{stage:"preparing",issue:"",resume:operation.parse({kind:"initial",page:job.page||"/",source:job.backupChoice??undefined})});
    }
    if (job.stage==="dispatching") return persist(dir,job,{stage:"uncertain",issue:"editorDispatchUnknown"});
    if (job.stage==="pushing") return persist(dir,job,{stage:"tested",issue:"editorInterrupted"});
    if (job.stage==="closing") return persist(dir,job,{stage:"failed",step:"remove",issue:"editorCloseInterrupted",url:""});
    if (!job.resume && ["preparing","testing"].includes(job.stage)) return persist(dir,job,{stage:"failed",issue:"editorInterrupted",url:""});
  }
  return job;
}
function code(e:unknown) {return e instanceof Error && /^XCRM:\w+$/.test(e.message)?e.message.slice(5):"editorFailed";}
const transferSteps=new Set(["docker","checkout","chat","dockerImage","dockerStart","backup","refreshBackup","downloadBackup"]);
const legacyTransferErrors=new Set(["editorGit","editorGitTimeout","editorBackup","editorB2Archive","editorInterrupted","serverOffline","incompleteResponse"]);
function retryReason(error:unknown):"integrity"|"network"|undefined {
  const issue=code(error);
  if (["editorBackup","editorB2Archive","editorGitIntegrity"].includes(issue)) return "integrity";
  if (issue==="editorDockerImage" && (error as {network?:boolean}).network) return "network";
  if (error instanceof ApiError) {
    if ([408,425,429].includes(error.status) || error.status>=500) return "network";
    return;
  }
  if (["editorGitConnection","editorGitTimeout","serverOffline","incompleteResponse"].includes(issue)) return "network";
  if (["ECONNRESET","ETIMEDOUT","ECONNREFUSED","EAI_AGAIN"].includes((error as NodeJS.ErrnoException)?.code??"")) return "network";
}
function canRetry(job:Job) {
  return job.central && !job.agent && job.stage==="failed" && ["docker","checkout","chat"].includes(job.step);
}
async function checkout(s:Station,dir:string,job:Job) {
  const prefix = jobPath(job.id);
  track(dir,{phase:"gitWaiting",done:0});
  try {
    const source=z.object({base:commitId,sourceScope:z.string().regex(/^[a-f0-9]{64}$/).optional()}).parse(await request(s.c,prefix+"/begin",{}));
    const base=source.base;
    if (job.base && base!==job.base) throw problem("editorBaseChanged");
    if (!job.base) persist(dir,job,{base});
    const cache=source.sourceScope?join(s.root,"git-"+hash(s.c.secret+":"+source.sourceScope)):undefined;
    await checkoutSite(dir,{url:s.c.origin+"/paseo/api/"+prefix+"/source.git",stationSecret:s.c.secret},base,cache,sample=>track(dir,sample));
  } finally {transfers.delete(dir);}
  if (job.resume) {job.resume.retries=0;job.resume.badCopies=0;}
  persist(dir,job,{step:"chat"});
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
async function preview(s:Station,dir:string,job:Job,plan:Operation) {
  const initial=plan.kind==="initial",refresh=plan.kind==="refresh",path=plan.page;
  persist(dir,job,{step:"dockerImage"});
  await preparePreviewImage(dir);
  persist(dir,job,{step:"dockerStart"});
  await checkPreviewContainer(dir);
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
  },plan.source??(refresh?undefined:pinned),source=>{
    plan.source=source;
    persist(dir,job,{resume:plan});
  },plan.badCopies>0).finally(()=>transfers.delete(dir));
  // Keep the running preview and its revision available if the requested archive cannot be obtained.
  persist(dir,job,{step:"snapshot",resume:null,retry:undefined});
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

async function removeEmptyJob(dir:string,row?:string) {
  for (let attempt=0;;attempt++) {
    try {
      if (row && existsSync(row)) unlinkSync(row);
      rmdirSync(dir);
      return;
    } catch (error) {
      const code=(error as NodeJS.ErrnoException).code;
      if (code==="ENOENT" && !existsSync(dir)) return;
      if (attempt>=5 || !["EBUSY","EPERM","EACCES","ENOTEMPTY"].includes(code??"")) throw error;
      // Windows may briefly keep the last entry open after the Git process exits.
      await new Promise(resolve=>setTimeout(resolve,200*(attempt+1)));
    }
  }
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
      try {await removeEmptyJob(dir);} catch {throw problem("editorCloseFiles");}
      return {ok:true};
    }
    const job = read(dir);
    if (job.id!==id || (job.agent && job.agent!==job.agentKey)) throw problem("editorCloseChat");
    persist(dir,job,{stage:"closing",step:"remove",url:"",issue:"",tests:"",retry:undefined,resume:null});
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
      await removeEmptyJob(dir,row);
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

export function siteEditor(server:PluginServerContext,connectedHost?:()=>Paseo|undefined) {
  upgradeProfiles();
  const connections=new Map<string,Promise<()=>void>>();
  const queued=new Set<string>();
  let host:Paseo|undefined,loadedProfile="",stopped=false;

  function run(dir:string,job:Job,authorized?:Station) {
    host??=connectedHost?.();
    const plan=job.resume;
    if (!plan || !["preparing","testing"].includes(job.stage)) {queued.delete(dir);return;}
    queued.add(dir);
    if (stopped || jobs.has(dir) || (job.retry?.at??0)>Date.now() || (!host && !job.agent && job.step==="chat")) return;
    jobs.add(dir);
    void (async()=>{
      const s=authorized??await station();
      if (dirFor(s,job.id)!==dir || config()?.secret!==s.c.secret || pending()) throw problem("role_denied");
      if (!s.configured) throw problem("editorSettings");
      if (job.retry) persist(dir,job,{retry:undefined});
      // Older pending jobs retain their Git/chat checkpoint while Docker is checked.
      try {await checkPreviewDocker(dir);}
      catch (error) {job.step="docker";throw error;}
      if (plan.kind==="initial" && !job.agent) {
        if (job.step==="docker") persist(dir,job,{step:"checkout"});
        if (job.step==="checkout") await checkout(s,dir,job);
        if (!host || stopped) return;
        await createChat(s,dir,job,host);
      }
      if (config()?.secret!==s.c.secret || pending()) throw problem("sign_in");
      await preview(s,dir,job,plan);
    })().catch(error=>{
      const reason=job.resume && transferSteps.has(job.step) && retryReason(error);
      if (reason && (reason==="network" || plan.badCopies<2)) {
        plan.retries++;
        if (reason==="integrity") plan.badCopies++;
        const delay=Math.min(120_000,3000*2**Math.min(6,plan.retries-1));
        persist(dir,job,{issue:"",resume:plan,retry:{attempt:plan.retries+1,at:Date.now()+delay,reason}});
      } else {
        const issue=reason==="integrity" && job.step!=="checkout"?"editorBackupIntegrity":code(error);
        persist(dir,job,{stage:"failed",resume:null,retry:undefined,issue,tests:(error as {test?:string})?.test||""});
      }
    }).finally(()=>{jobs.delete(dir);if (!job.resume) queued.delete(dir);});
  }
  function begin(s:Station,dir:string,job:Job,kind:Operation["kind"],page=job.page||"/",source?:BackupRef) {
    const initial=kind==="initial";
    persist(dir,job,{stage:initial?"preparing":"testing",step:"docker",
      issue:"",tests:"",retry:undefined,resume:operation.parse({kind,page,source})});
    run(dir,job,s);
    return job;
  }
  function startTest(s:Station,dir:string,job:Job,path=job.page||"/",refresh=false,backup?:BackupRef) {
    if (job.stage==="testing" && !refresh) return job;
    if (jobs.has(dir) || !job.agent || job.step==="remove" || !["preview","tested","failed"].includes(job.stage))
      throw problem("editorNotReady");
    return begin(s,dir,job,refresh?"refresh":"test",path,backup);
  }
  // Recover on daemon startup, even with no Products window. Only pending transfers need further polling.
  function tick() {
    const c=config();
    if (!c || c.code || pending()) {loadedProfile="";queued.clear();return;}
    const root=c.personId && c.deviceId?profileRoot(c.origin,c.personId,c.deviceId):undefined;
    if (root && loadedProfile!==root) {
      loadedProfile=root;queued.clear();
      const parent=join(root,"jobs");
      if (existsSync(parent)) for (const id of readdirSync(parent)) {
        if (editorId.safeParse(id).success) queued.add(join(parent,id));
      }
    }
    for (const dir of queued) {
      if (jobs.has(dir)) continue;
      try {
        const job=read(dir);
        if (root && join(root,"jobs",job.id)!==dir) {queued.delete(dir);continue;}
        run(dir,job);
      } catch {queued.delete(dir);}
    }
  }
  const timer=setInterval(()=>{
    // A profile may be unavailable while a workstation logs in or its home is being mounted.
    try {tick();} catch {loadedProfile="";}
  },2000);
  timer.unref();
  function disconnect(agent:string) {
    const connection=connections.get(agent);
    connections.delete(agent);
    void connection?.then(close=>close(),()=>{});
  }
  server.handle(editorJobsRpc,async(_,{paseo})=>{
    host=paseo;
    const s = await station(),dir = join(s.root,"jobs");
    if (!existsSync(dir)) return [];
    const ids = readdirSync(dir).filter(id=>editorId.safeParse(id).success && existsSync(join(dir,id,"job.json")));
    const rows = await Promise.all(ids.map(async id=>{
      const task = dirFor(s,id);
      const job = await workflowStatus(s,task,read(task));
      run(task,job,s);
      return publicJob(task,job);
    }));
    return rows.sort((a,b)=>b.created-a.created);
  });
  server.handle(backupListRpc,async()=>backupList.parse(await request((await station()).c,"site-editor/backups")));
  server.handle(diagnoseEditorRpc,async({id,requestId,language},{paseo})=>{
    // The site-editor endpoint authorizes the current director/integrator and workstation.
    const s=await station();
    const job=id?read(dirFor(s,id)):undefined;
    if (job && job.id!==id) throw problem("editorMissing");
    const cwd=join(s.root,"diagnostics");
    await mkdir(cwd,{recursive:true,mode:0o700});
    const [{modes},model]=await Promise.all([paseo.providers.listModes("codex",{cwd}),defaultCodexModel(paseo,cwd)]);
    if (!model) throw problem("editorNoModel");
    if (!modes?.some(mode=>mode.id==="full-access")) throw problem("editorDiagnosticMode");
    if (pending() || config()?.secret!==s.c.secret) throw problem("sign_in");
    const key="xcrm-site-diagnose-"+hash(JSON.stringify([s.root,id??"",requestId]));
    const title=language==="ru"?"Диагностика стенда XCRM":"XCRM preview diagnostics";
    const agent=await paseo.agents.create({cwd,idempotencyKey:key,clientMessageId:key,
      config:{provider:"codex/"+model,modeId:"full-access"},title:id?title+" · "+id.slice(0,8):title,
      labels:{source:"xcrm-site-diagnostics"},prompt:diagnosticPrompt(language,job)});
    return {agent:agent.id};
  });
  server.handle(startEditorRpc,async({id,language,backup},{paseo})=>{
    host=paseo;
    const s = await station(),dir = dirFor(s,id);
    if (existsSync(join(dir,"job.json"))) return editorJob.parse(read(dir));
    if (jobs.has(dir)) throw problem("editorNotReady");
    if (!s.configured) throw problem("editorSettings");
    mkdirSync(dir,{recursive:true,mode:0o700});
    return editorJob.parse(begin(s,dir,{id,agentKey:randomUUID(),language,stage:"preparing",step:"checkout",central:true,base:"",
      sha:"",tree:"",url:"",backup:false,backupStamp:"",backupChoice:backup??null,created:Date.now(),
      changes:"",tests:"",issue:"",page:"/",screenshots:[]},"initial","/",backup));
  });
  server.handle(retryEditorRpc,async({id},{paseo})=>{
    host=paseo;
    const s = await station(),dir = dirFor(s,id),job = read(dir);
    if (jobs.has(dir) && job.stage==="preparing") return editorJob.parse(job);
    if (jobs.has(dir) || !canRetry(job)) throw problem("editorNotReady");
    if (!s.configured) throw problem("editorSettings");
    return editorJob.parse(begin(s,dir,job,"initial",job.page||"/",job.backupChoice??undefined));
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
  server.addHook("agent.open.before",async({request:opening},context)=>{
    if (context) host=context.paseo;
    if (opening.purpose!=="interactive") return;
    if (opening.labels.source==="xcrm-site-diagnostics") {
      // The inventory is optional and shares Paseo's 30-second hook deadline with station authorization.
      const inventoryDeadline=Date.now()+27_000;
      const owner=await station(27_000);
      if (resolve(opening.cwd)!==resolve(owner.root,"diagnostics")) throw problem("role_denied");
      if (process.platform==="win32") {
        const instructions=await windowsDiagnosticContext(inventoryDeadline-Date.now(),context?.signal);
        if (pending() || config()?.secret!==owner.c.secret) throw problem("sign_in");
        return {...opening,appendSystemPrompt:[...(opening.appendSystemPrompt??[]),instructions]};
      }
      return;
    }
    const id = editorId.safeParse(opening.metadata.xcrmSiteEditor);
    if (!id.success || opening.labels.source!=="xcrm-site-editor") return;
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
  return ()=>{stopped=true;clearInterval(timer);queued.clear();for(const id of connections.keys()) disconnect(id);};
}
