import {execFile} from "node:child_process";
import {promisify} from "node:util";
import {basename,join} from "node:path";
import {existsSync} from "node:fs";
import {access,mkdtemp,readdir,rename,rm,stat} from "node:fs/promises";
import {issue} from "../shared/issues";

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
  return {...env,GIT_CONFIG_GLOBAL:"/dev/null",GIT_CONFIG_NOSYSTEM:"1",GIT_TERMINAL_PROMPT:"0",
    GIT_AUTHOR_NAME:"XCRM",GIT_AUTHOR_EMAIL:"xcrm@localhost",GIT_COMMITTER_NAME:"XCRM",GIT_COMMITTER_EMAIL:"xcrm@localhost"};
}
async function git(cwd:string,args:string[],source?:StationSource,readPrefix=false) {
  const env:NodeJS.ProcessEnv = gitEnv();
  if (source) {
    env.GIT_CONFIG_COUNT = "1";
    env.GIT_CONFIG_KEY_0 = "http." + source.url + ".extraHeader";
    env.GIT_CONFIG_VALUE_0 = "Authorization: Bearer " + source.stationSecret;
  }
  try {
    // Let Git finish an active download and close its own HTTP helpers on a stalled connection.
    const network = source ? ["-c","http.lowSpeedLimit=1","-c","http.lowSpeedTime=180"] : [];
    const {stdout} = await execute("git",["-c","core.hooksPath=/dev/null","-c","core.autocrlf=false","-c","core.longpaths=true",
      "-c","credential.helper=","-c","http.followRedirects=false","-c","core.quotePath=false",...network,...args],
    {cwd,env,encoding:"utf8",windowsHide:true,timeout:source?0:180000,maxBuffer:readPrefix?512*1024:4*1024*1024});
    return stdout.trimEnd();
  } catch (e) {
    const failure = e as {code?:string;stdout?:string;stderr?:string};
    if (readPrefix && failure.code==="ERR_CHILD_PROCESS_STDIO_MAXBUFFER" && failure.stdout) return failure.stdout;
    if (source && /curl 28\b|operation too slow/i.test(failure.stderr??"")) throw problem("editorGitTimeout");
    throw problem("editorGit");
  }
}
const store = ["--git-dir=objects.git"];
export async function checkoutBytes(dir:string) {
  const packs = join(dir,"objects.git","objects","pack");
  try {
    const sizes = await Promise.all((await readdir(packs)).filter(name=>name.startsWith("tmp_pack_") || name.endsWith(".pack"))
      .map(name=>stat(join(packs,name)).then(file=>file.size,()=>0)));
    return Math.max(0,...sizes);
  } catch {return 0;}
}
export async function checkoutSite(dir:string,source:StationSource,base:string) {
  await git(dir,["init","--bare","objects.git"]);
  if (await git(dir,[...store,"for-each-ref","--format=%(objectname)","refs/heads/base"])!==base) {
    await git(dir,[...store,"fetch","--quiet","--depth=1","--no-tags","--no-write-fetch-head",source.url,base+":refs/heads/base"],source);
  }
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
  const patch = await git(dir,[...store,"diff","--no-ext-diff","--no-textconv","--no-color",base,sha],undefined,true);
  return {diff:patch.slice(0,60000),truncated:patch.length>60000};
}
export async function candidateBundle(dir:string,base:string,sha:string) {
  await git(dir,[...store,"update-ref","refs/heads/candidate",sha]);
  const bundle = join(dir,"candidate.bundle");
  await git(dir,[...store,"bundle","create",bundle,"refs/heads/candidate","^"+base]);
  return bundle;
}
