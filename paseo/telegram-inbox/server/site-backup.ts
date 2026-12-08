import {createHash,randomUUID} from "node:crypto";
import {createReadStream} from "node:fs";
import {lstat,mkdir,mkdtemp,readFile,readdir,rename,rm,writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {z} from "zod";
import {backupRef,type BackupRef} from "../shared/site-editor";
import {hash,request,type Config} from "./station";
import {problem} from "./site-git";
import {unpackBackup,verifiedBackup,type Backup} from "./site-preview";
import {backupProgress,type ReportTransfer} from "./site-transfer";

type Prepared = {backup:Backup|null;stamp:string;source?:BackupRef};
type OnDownload = (sample:Parameters<ReportTransfer>[0]|null)=>void;
const active = new Map<string,Promise<Prepared>>();

async function intact(dir:string) {
  try {
    if (!(await lstat(dir)).isDirectory()) return false;
    const manifest = await lstat(join(dir,"SHA256SUMS"));
    if (!manifest.isFile() || manifest.size>1024) return false;
    const sums = (await readFile(join(dir,"SHA256SUMS"),"utf8")).trimEnd().split("\n");
    const names = ["database.sql.gz","media.tar.gz"];
    if (sums.length!==names.length) return false;
    for (const [i,name] of names.entries()) {
      if (!(await lstat(join(dir,name))).isFile()) return false;
      const checksum = createHash("sha256");
      for await (const chunk of createReadStream(join(dir,name))) checksum.update(chunk);
      if (sums[i]!==checksum.digest("hex")+"  "+name) return false;
    }
    return true;
  } catch {return false;}
}
async function obtain(c:Config,endpoint:string,root:string,source:BackupRef,partial:string,force:boolean,onDownload?:OnDownload) {
  await mkdir(root,{mode:0o700}).catch(e=>{if(e.code!=="EEXIST") throw e;});
  const owner = await lstat(root);
  if (!owner.isDirectory() || (process.getuid && (owner.uid!==process.getuid() || (owner.mode&0o077)!==0)))
    throw problem("editorB2Archive");
  const dir = join(root,source.version);
  if (force || !await intact(dir)) {
    const stage = await mkdtemp(join(root,"incoming-"));
    try {
      const saved=await lstat(partial).catch((e:NodeJS.ErrnoException)=>{if(e.code!=="ENOENT") throw e;return undefined;});
      if (saved && !saved.isFile()) throw problem("editorBackupDisk");
      // Always re-read the final manifest and tar terminator from this authorized response.
      const offset=Math.max(0,(saved?.size??0)-2048);
      onDownload?.({phase:"backupWaiting",done:0,bytes:0});
      try {
        await request(c,endpoint+"/"+source.scope+"/"+source.version+"?stamp="+source.stamp,undefined,
          {backupFile:partial,backupOffset:offset,onBackupChunk:onDownload?backupProgress(onDownload):undefined,timeout:3*60*60*1000});
      } finally {onDownload?.(null);}
      // The extracted files enter the shared cache only after the combined download passes verification.
      await unpackBackup(stage,partial);
      await rm(partial,{force:true});
      // Only replace an invalid copy after its verified replacement is ready.
      const damaged = join(root,"replaced-"+randomUUID());
      let moved = false;
      try {await rename(dir,damaged);moved=true;} catch(e){if ((e as NodeJS.ErrnoException).code!=="ENOENT") throw e;}
      try {await rename(stage,dir);} catch(e){if(moved)await rename(damaged,dir);throw e;}
      if (moved) await rm(damaged,{recursive:true,force:true});
    } finally {await rm(stage,{recursive:true,force:true});}
  }
  const marker = join(root,"current.json"),temp = marker+"."+randomUUID();
  await writeFile(temp,JSON.stringify(source),{mode:0o600,flag:"wx"});
  await rename(temp,marker);
  for (const old of await readdir(root,{withFileTypes:true})) {
    if (old.isDirectory() && /^[a-f0-9]{64}$/.test(old.name) && old.name!==source.version)
      await rm(join(root,old.name),{recursive:true,force:true});
  }
  return dir;
}

async function prepare(c:Config,id:string,requireBackup:boolean,inputs:string,onDownload?:OnDownload,target?:BackupRef|string,
  pin?:(source:BackupRef)=>void,force=false):Promise<Prepared> {
  const endpoint = "site-editor/"+id+"/backup";
  // A legacy job only recorded the timestamp of its restored backup.
  const stamp = typeof target==="string"?target:target?.stamp;
  const query = stamp?"?stamp="+encodeURIComponent(stamp):"?latest=true";
  const source = backupRef.or(z.object({scope:z.literal("")})).parse(await request(c,endpoint+query));
  if (!("version" in source)) {
    if (target || requireBackup) throw problem("editorB2Missing");
    return {backup:null,stamp:""};
  }
  if (typeof target==="object" && source.scope!==target.scope) throw problem("editorB2Changed");
  if ((stamp && source.stamp!==stamp) || (typeof target==="object" && source.version!==target.version))
    throw problem("editorB2Unavailable");
  pin?.(source);
  const root = join(tmpdir(),"xcrm-site-backup-"+hash(c.origin+":"+c.secret+":"+source.scope).slice(0,32));
  const last = active.get(root);
  const task = (last?last.catch(()=>{}):Promise.resolve()).then(async()=>{
    await mkdir(inputs,{recursive:true,mode:0o700});
    const partial=join(inputs,"transfer-"+hash(root+":"+source.version)+".part");
    // At most one unfinished archive per stand, including after a change of backup or registration.
    for (const item of await readdir(inputs,{withFileTypes:true})) {
      const path=join(inputs,item.name);
      if (item.isFile() && /^transfer-[0-9a-f]{64}\.part$/.test(item.name) && path!==partial) await rm(path);
    }
    try {
      const dir = await obtain(c,endpoint,root,source,partial,force,onDownload);
      const backup=await verifiedBackup(dir,inputs);
      await rm(partial,{force:true});
      return {backup,stamp:source.stamp,source};
    } catch (error) {
      if (error instanceof Error && error.message===problem("editorB2Archive").message) await rm(partial,{force:true});
      throw error;
    }
  });
  active.set(root,task);
  try {return await task;}
  finally {if (active.get(root)===task) active.delete(root);}
}

export async function siteBackup(c:Config,id:string,requireBackup:boolean,inputs:string,onDownload?:OnDownload,target?:BackupRef|string,
  pin?:(source:BackupRef)=>void,force=false) {
  let pinned=false;
  try {return await prepare(c,id,requireBackup,inputs,onDownload,target,source=>{pin?.(source);pinned=!!pin;},force);}
  catch(e) {
    if (["EACCES","EPERM","ENOSPC","EIO","EROFS"].includes((e as NodeJS.ErrnoException)?.code??"")) throw problem("editorBackupDisk");
    if (pinned || target || !(e instanceof Error) || !["editorB2Changed","editorB2Unavailable"].some(code=>e.message===problem(code).message)) throw e;
    return prepare(c,id,true,inputs,onDownload,undefined,pin,force);
  }
}
