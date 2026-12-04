import {createHash,randomUUID} from "node:crypto";
import {createReadStream} from "node:fs";
import {lstat,mkdir,mkdtemp,readFile,readdir,rename,rm,writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {z} from "zod";
import {hash,request,type Config} from "./station";
import {problem} from "./site-git";
import {unpackBackup,verifiedBackup,type Backup} from "./site-preview";

const digest = z.string().regex(/^[a-f0-9]{64}$/);
const descriptor = z.object({scope:digest,version:digest,stamp:z.string().regex(/^\d{8}T\d{6}Z$/)});
type Copy = {path:string;stamp:string};
type Prepared = {backup:Backup|null;stamp:string};
type OnDownload = (file:string|null)=>void;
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
async function obtain(c:Config,endpoint:string,root:string,scope:string,refresh:boolean,onDownload?:OnDownload):Promise<Copy> {
  await mkdir(root,{mode:0o700}).catch(e=>{if(e.code!=="EEXIST") throw e;});
  const owner = await lstat(root);
  if (!owner.isDirectory() || (process.getuid && (owner.uid!==process.getuid() || (owner.mode&0o077)!==0)))
    throw problem("editorB2Archive");
  const marker = join(root,"current.json");
  let previous;
  try {previous = descriptor.parse(JSON.parse(await readFile(marker,"utf8")));} catch {}
  const current = previous && previous.scope===scope && await intact(join(root,previous.version))?previous:null;
  if (!refresh && current) return {path:join(root,current.version),stamp:current.stamp};
  const latest = descriptor.parse(await request(c,endpoint+"?latest=true"));
  if (latest.scope!==scope) throw problem("editorB2Changed");
  const dir = join(root,latest.version),result = {path:dir,stamp:latest.stamp};
  if (current?.version===latest.version) return result;
  if (!await intact(dir)) {
    const stage = await mkdtemp(join(root,"incoming-"));
    try {
      const payload = join(stage,"payload.tar");
      onDownload?.(payload);
      await request(c,endpoint+"/"+scope+"/"+latest.version,undefined,{backupFile:payload,timeout:3*60*60*1000});
      onDownload?.(null);
      await unpackBackup(stage);
      await rm(payload);
      // Only replace an invalid copy after its verified replacement is ready.
      const damaged = join(root,"replaced-"+randomUUID());
      let moved = false;
      try {await rename(dir,damaged);moved=true;} catch(e){if ((e as NodeJS.ErrnoException).code!=="ENOENT") throw e;}
      try {await rename(stage,dir);} catch(e){if(moved)await rename(damaged,dir);throw e;}
      if (moved) await rm(damaged,{recursive:true,force:true});
    } finally {await rm(stage,{recursive:true,force:true});}
  }
  const temp = marker+"."+randomUUID();
  await writeFile(temp,JSON.stringify(latest),{mode:0o600,flag:"wx"});
  await rename(temp,marker);
  for (const old of await readdir(root,{withFileTypes:true})) {
    if (old.isDirectory() && digest.safeParse(old.name).success && old.name!==latest.version)
      await rm(join(root,old.name),{recursive:true,force:true});
  }
  return result;
}

async function prepare(c:Config,id:string,refresh:boolean,inputs:string,onDownload?:OnDownload):Promise<Prepared> {
  const endpoint = "site-editor/"+id+"/backup";
  const {scope} = z.object({scope:z.union([digest,z.literal("")])}).parse(await request(c,endpoint));
  if (!scope) {
    if (refresh) throw problem("editorB2Missing");
    return {backup:null,stamp:""};
  }
  const root = join(tmpdir(),"xcrm-site-backup-"+hash(c.origin+":"+c.secret+":"+scope).slice(0,32));
  // Serialize cache updates on this machine; a refresh following a cache hit must still check B2.
  const last = active.get(root);
  const task = (last?last.catch(()=>{}):Promise.resolve()).then(async()=>{
    const copy = await obtain(c,endpoint,root,scope,refresh,onDownload);
    // Pin verified bytes for this build before another job refreshes the shared cache.
    return {backup:await verifiedBackup(copy.path,inputs),stamp:copy.stamp};
  });
  active.set(root,task);
  try {return await task;}
  finally {if (active.get(root)===task) active.delete(root);}
}

export async function siteBackup(c:Config,id:string,refresh:boolean,inputs:string,onDownload?:OnDownload) {
  try {return await prepare(c,id,refresh,inputs,onDownload);}
  catch(e) {
    if (!(e instanceof Error) || e.message!==problem("editorB2Changed").message) throw e;
    return prepare(c,id,true,inputs,onDownload);
  }
}
