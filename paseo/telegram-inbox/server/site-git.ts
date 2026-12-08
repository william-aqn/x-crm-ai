import {execFile,spawn} from "node:child_process";
import {promisify} from "node:util";
import {basename,join} from "node:path";
import {existsSync} from "node:fs";
import {access,lstat,mkdir,mkdtemp,rename,rm} from "node:fs/promises";
import {pathToFileURL} from "node:url";
import {issue} from "../shared/issues";
import {gitProgress,type ReportTransfer} from "./site-transfer";

const execute = promisify(execFile);
export const problem = (code:string) => Error(issue(code));
export function requestDeadline() {
  const controller = new AbortController();
  setTimeout(()=>controller.abort(),20000).unref();
  return controller.signal;
}
type StationSource = {url:string; stationSecret:string};

// Keep Git's credential helpers, hooks, global URL rewrites and tracing out of authenticated calls.
function gitEnv() {
  const env = {...process.env};
  for (const key of Object.keys(env)) if (/^(GIT_|GCM_|GH_|GITHUB_)/i.test(key)) delete env[key];
  return {...env,GIT_CONFIG_GLOBAL:"/dev/null",GIT_CONFIG_NOSYSTEM:"1",GIT_TERMINAL_PROMPT:"0",GIT_NO_LAZY_FETCH:"1",
    GIT_AUTHOR_NAME:"XCRM",GIT_AUTHOR_EMAIL:"xcrm@localhost",GIT_COMMITTER_NAME:"XCRM",GIT_COMMITTER_EMAIL:"xcrm@localhost"};
}
const gitOptions=["-c","core.hooksPath=/dev/null","-c","core.autocrlf=false","-c","core.longpaths=true",
  "-c","credential.helper=","-c","http.followRedirects=false","-c","core.quotePath=false"];
async function git(cwd:string,args:string[],readPrefix=false) {
  try {
    const {stdout}=await execute("git",[...gitOptions,...args],
      {cwd,env:gitEnv(),encoding:"utf8",windowsHide:true,timeout:180000,maxBuffer:readPrefix?512*1024:4*1024*1024});
    return stdout.trimEnd();
  } catch (e) {
    const failure = e as {code?:string;stdout?:string};
    if (readPrefix && failure.code==="ERR_CHILD_PROCESS_STDIO_MAXBUFFER" && failure.stdout) return failure.stdout;
    throw problem("editorGit");
  }
}
const store = ["--git-dir=objects.git"];
const baseRef = "refs/heads/base";
const fetchOptions = ["--depth=1","--no-tags","--no-write-fetch-head"];
const cacheTasks = new Map<string,Promise<void>>();
const currentBase = (dir:string,db:string[],ref=baseRef)=>git(dir,[...db,"for-each-ref","--format=%(objectname)",ref]);
function fetchObjects(dir:string,db:string[],source:StationSource,options:string[],refspec:string,report?:ReportTransfer) {
  // Filtered fetches record the remote name in Git config. Bind its URL only for this process.
  const env={...gitEnv(),LC_ALL:"C",GIT_CONFIG_COUNT:"2",GIT_CONFIG_KEY_0:"http."+source.url+".extraHeader",
    GIT_CONFIG_VALUE_0:"Authorization: Bearer "+source.stationSecret,GIT_CONFIG_KEY_1:"remote.xcrm-transfer.url",GIT_CONFIG_VALUE_1:source.url};
  // Stream progress without retaining stderr or imposing a total timeout on a moving download.
  return new Promise<void>((resolve,reject)=>{
    const child=spawn("git",[...gitOptions,...db,"-c","http.lowSpeedLimit=1","-c","http.lowSpeedTime=180",
      "-c","fetch.unpackLimit=1","fetch","--progress",...fetchOptions,...options,"xcrm-transfer",refspec],
    {cwd:dir,env,windowsHide:true,stdio:["ignore","ignore","pipe"]});
    const update=report && gitProgress(report);
    let tail="",slow=false,network=false,corrupt=false;
    child.stderr.setEncoding("utf8").on("data",(chunk:string)=>{
      update?.(chunk);
      const text=tail+chunk;
      slow ||= /curl 28\b|operation too slow/i.test(text);
      corrupt ||= /pack (?:checksum|is corrupted|has bad object)|packfile .* does not match|SHA1 mismatch|inflate(?: returned|: data stream error)/i.test(text);
      network ||= /curl (?:5|6|7|16|18|35|52|55|56|92)\b|early EOF|unexpected disconnect|remote end hung up|connection (?:reset|refused|timed out)|could not (?:resolve host|connect)|(?:error:|HTTP) (?:408|425|429|5\d\d)\b/i.test(text);
      tail=text.slice(-96);
    });
    child.once("error",()=>reject(problem("editorGit")));
    child.once("close",code=>{
      if (code===0) resolve();
      else reject(problem(slow?"editorGitTimeout":network?"editorGitConnection":corrupt?"editorGitIntegrity":"editorGit"));
    });
  });
}

async function fetchBase(dir:string,db:string[],source:StationSource,base:string,report?:ReportTransfer) {
  // Keep the commit, trees and small blobs in one complete pack. Large blobs can then finish independently.
  const pendingRef="refs/xcrm/downloading";
  if (await currentBase(dir,db,pendingRef)!==base) {
    await fetchObjects(dir,db,source,["--filter=blob:limit=2m"],"+"+base+":"+pendingRef,report);
  }
  const missing=async()=>(await git(dir,[...db,"rev-list","--objects","--no-object-names","--missing=print",base]))
    .split("\n").filter(line=>line.startsWith("?")).map(line=>line.slice(1));
  const objects=await missing();
  for (const oid of objects) {
    if (!/^[a-f0-9]{40}$/.test(oid)) throw problem("editorGit");
    await fetchObjects(dir,db,source,["--refetch","--no-filter"],oid,report);
  }
  if (objects.length && (await missing()).length) throw problem("editorGit");
  await git(dir,[...db,"update-ref",baseRef,base]);
  await git(dir,[...db,"update-ref","-d",pendingRef,base]);
}

async function cachedCheckout(dir:string,cache:string,source:StationSource,base:string,report?:ReportTransfer) {
  const previous=cacheTasks.get(cache)??Promise.resolve();
  const task=previous.catch(()=>{}).then(async()=>{
    await mkdir(cache,{recursive:true,mode:0o700});
    const owner=await lstat(cache);
    if (!owner.isDirectory() || (process.getuid && (owner.uid!==process.getuid() || (owner.mode&0o077)!==0)))
      throw problem("editorGit");
    await git(cache,["init","--bare","."]);
    const cached=await currentBase(cache,[])===base;
    if (!cached) await fetchBase(cache,[],source,base,report);
    report?.({phase:cached?"gitCached":"gitCheckout",done:0});
    // Each job owns its objects. Deleting a stand or advancing the cache cannot change another checkout.
    try {
      await git(dir,[...store,"fetch","--quiet",...fetchOptions,pathToFileURL(cache).href,base+":"+baseRef]);
    } catch {
      report?.({phase:"gitWaiting",done:0});
      await fetchBase(dir,store,source,base,report);
      report?.({phase:"gitCheckout",done:0});
      // Discard the broker's cache only if its objects failed verification and the direct fetch succeeded.
      try {await git(cache,["fsck","--full","--no-dangling",base]);}
      catch {await rm(cache,{recursive:true,force:true,maxRetries:3});}
    }
  });
  cacheTasks.set(cache,task);
  try {await task;} finally {if (cacheTasks.get(cache)===task) cacheTasks.delete(cache);}
}

export async function checkoutSite(dir:string,source:StationSource,base:string,cache?:string,report?:ReportTransfer) {
  await git(dir,["init","--bare","objects.git"]);
  if (await currentBase(dir,store)!==base) {
    if (cache) await cachedCheckout(dir,cache,source,base,report);
    else {
      await fetchBase(dir,store,source,base,report);
      report?.({phase:"gitCheckout",done:0});
    }
  } else report?.({phase:"gitCached",done:0});
  if (await git(dir,[...store,"rev-parse","refs/heads/base"])!==base) throw problem("editorBaseChanged");
  const work = join(dir,"work");
  if (!existsSync(work)) {
    const stage = await mkdtemp(join(dir,"checkout-"));
    try {
      await git(dir,["clone","--no-hardlinks","--config","core.longpaths=true","--branch","base","objects.git",stage]);
      await git(stage,["remote","remove","origin"]);
      await rename(stage,work);
    } finally {await rm(stage,{recursive:true,force:true,maxRetries:3});}
  } else {
    if (await git(work,["rev-parse","HEAD"])!==base) throw problem("editorBaseChanged");
    if ((await git(work,["remote"])).split("\n").includes("origin")) await git(work,["remote","remove","origin"]);
  }
  await git(dir,[...store,"symbolic-ref","HEAD","refs/heads/base"]);
  await git(dir,[...store,"read-tree",base]);
  await access(join(dir,"work","public_html","HelloDjango","manage.py")).catch(()=>{throw problem("editorGit");});
}
// The broker owns this index and object database. The editable clone has its own Git configuration.
export const previewInboxName=(dir:string)=>".xcrm-preview-"+basename(dir);
export async function workingTree(dir:string) {
  const work = ["--git-dir="+join(dir,"objects.git"),"--work-tree="+join(dir,"work")];
  await git(join(dir,"work"),[...work,"add","-A","--",".",":(top,exclude,literal)"+previewInboxName(dir)]);
  return git(dir,[...store,"write-tree"]);
}
export async function snapshot(dir:string,base:string,initial:boolean) {
  const tree = initial ? "" : await workingTree(dir);
  let sha = base, changes = "";
  if (!initial) {
    if (tree===await git(dir,[...store,"rev-parse",base+"^{tree}"])) throw problem("editorNoChanges");
    sha = await git(dir,[...store,"commit-tree",tree,"-p",base,"-m","Update website from Paseo"]);
    changes = await git(dir,[...store,"diff","--stat",base,sha]);
  }
  const source = join(dir,"source");
  try {await access(join(source,".git"));}
  catch {await git(dir,[...store,"worktree","add","--detach",source,sha]);}
  await git(source,["checkout","--detach","--force",sha]);
  return {sha,changes,tree};
}
export async function reviewDiff(dir:string,base:string,sha:string) {
  const patch = await git(dir,[...store,"diff","--no-ext-diff","--no-textconv","--no-color",base,sha],true);
  return {diff:patch.slice(0,60000),truncated:patch.length>60000};
}
export async function candidateBundle(dir:string,base:string,sha:string) {
  await git(dir,[...store,"update-ref","refs/heads/candidate",sha]);
  const bundle = join(dir,"candidate.bundle");
  await git(dir,[...store,"bundle","create",bundle,"refs/heads/candidate","^"+base]);
  return bundle;
}
