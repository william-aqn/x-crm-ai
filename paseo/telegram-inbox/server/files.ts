import {existsSync} from "node:fs";
import {createHash,randomBytes} from "node:crypto";
import {open,readdir,readFile,stat,realpath,mkdir,rename,unlink,lstat,mkdtemp,rmdir} from "node:fs/promises";
import {homedir} from "node:os";
import {basename,extname,isAbsolute,join,parse,relative,sep} from "node:path";
import {z} from "zod";
import {cad} from "./plot";
import {hash,home,installationKey,request,type Config} from "./station";

const MAX=8*1024*1024;
const jobId=/^[a-f0-9]{24}$/;
const sha=z.string().regex(/^[a-f0-9]{64}$/);
const receipt=z.object({id:sha,parts:z.object({pdf:sha,dwg:sha.optional()}),missing:z.array(z.enum(["pdf","dwg"]))});
const entry=z.object({series:sha,primary:sha,kind:z.enum(["pdf","dwg"]),name:z.string(),at:z.number()});
type Entry=z.infer<typeof entry>;
const checksum=(b:Buffer)=>createHash("sha256").update(b).digest("hex");
const ignored=(name:string)=>name.startsWith(".")||name.startsWith("~")||/^(?:node_modules|__pycache__|cache|temp|tmp)$/i.test(name)
  ||/(?:\.tmp|\.bak|\.part|\.autosave)\.(?:pdf|dwg)$/i.test(name);
const missing=(e:unknown)=>(e as NodeJS.ErrnoException).code==="ENOENT";

function spool(c:Config){
  if(!c.deviceId||!c.personId)throw Error("Рабочее место ещё подключается.");
  return join(home,"file-sync",usernameScope(c));
}
function usernameScope(c:Config){
  return hash(installationKey(c.origin)+":"+c.deviceId+":"+c.personId);
}
export function folder(id:string,c:Config){
  if(!jobId.test(id))throw Error("Некорректное задание.");
  const legacy=join(home,"jobs",id);
  if(["https://mcp.topclimat58.ru","https://mcp2.topclimat58.ru"].includes(c.origin)&&existsSync(legacy))return legacy;
  return join(home,"orders",usernameScope(c),id);
}
function queue(c:Config,id:string){
  if(!jobId.test(id))throw Error("Некорректное задание.");
  return join(spool(c),id);
}
async function readOptional(file:string){
  try{return await readFile(file);}catch(e){if(missing(e))return null;throw e;}
}
export async function atomicFile(path:string,data:Buffer|string){
  const temp=path+"."+randomBytes(8).toString("hex")+".tmp";
  const handle=await open(temp,"wx",0o600);
  try{
    try{await handle.writeFile(data);await handle.sync();}finally{await handle.close();}
    await rename(temp,path);
  }finally{await unlink(temp).catch(()=>{});}
}
export function initialFolder(c:Config,id:string){return join(queue(c,id),"initial");}
const adopted=new Set<string>();
export const adoptedJobs=(c:Config)=>!!c.deviceId&&!!c.personId&&adopted.has(usernameScope(c));
export async function adoptJobs(c:Config,jobs:readonly {device:string;id:string;test:boolean}[]){
  if(adoptedJobs(c))return;
  for(const j of jobs){
    if(!j.test&&j.device===c.deviceId&&jobId.test(j.id)&&existsSync(folder(j.id,c)))await bind(c,j.id);
  }
  adopted.add(usernameScope(c));
}
export async function bind(c:Config,id:string){
  await mkdir(folder(id,c),{recursive:true,mode:0o700});
  await mkdir(queue(c,id),{recursive:true,mode:0o700});
}
function sourceKey(rel:string){
  return hash((process.platform==="win32"?rel.toLowerCase():rel).normalize("NFC"));
}
function prefix(dir:string,e:Entry){return join(dir,e.series+"-"+e.primary);}
function valid(data:Buffer,kind:"pdf"|"dwg"){
  return data.length<=MAX && (kind==="dwg"?/^AC10\d{2}/.test(data.subarray(0,6).toString("ascii")):
    data.subarray(0,5).equals(Buffer.from("%PDF-")) && data.subarray(-1024).includes("%%EOF"));
}
async function capture(dir:string,rel:string,kind:"pdf"|"dwg",data:Buffer,preview?:Buffer){
  if(!valid(data,kind))throw Error("Файл не завершён или превышает 8 МиБ.");
  const e:Entry={series:sourceKey(rel),primary:checksum(data),name:basename(rel).slice(0,160),kind,at:Date.now()};
  const base=prefix(dir,e);
  if(!await readOptional(base+".sent") && !await readOptional(base+".json")){
    await atomicFile(base+"."+kind,data);
    if(preview)await atomicFile(base+".pdf",preview);
    await atomicFile(base+".json",JSON.stringify(e)); // Publish the manifest after its immutable bytes.
  }
  return e;
}

async function plotCopy(data:Buffer,dir:string){
  const work=await mkdtemp(join(dir,"plot-"));
  const input=join(work,"xcrm-"+randomBytes(12).toString("hex")+".dwt");
  const pdf=join(work,"drawing.pdf");
  try{
    await atomicFile(input,data);
    await cad("plot",work,input);
    const output=await readFile(pdf);
    if(!valid(output,"pdf"))throw Error("AutoCAD не вернул готовый PDF до 8 МиБ.");
    return output;
  }finally{
    await unlink(pdf).catch(()=>{});await unlink(input).catch(()=>{});await rmdir(work).catch(()=>{});
  }
}
export {plotCopy};

const transfers=new Map<string,Promise<void>>();
function send(c:Config,id:string,dir:string,e:Entry){
  const base=prefix(dir,e);
  const existing=transfers.get(base);
  if(existing)return existing;
  const task=(async()=>{
    if(await readOptional(base+".sent"))return;
    const dwg=e.kind==="dwg"?await readFile(base+".dwg"):undefined;
    let pdf=await readOptional(base+".pdf");
    if(!pdf && dwg){pdf=await plotCopy(dwg,dir);await atomicFile(base+".pdf",pdf);}
    if(!pdf || !valid(pdf,"pdf") || checksum(dwg||pdf)!==e.primary)throw Error("Повреждена локальная копия.");
    const route="jobs/"+id+"/versions";
    const version=receipt.parse(await request(c,route,{series:e.series,name:e.name,pdf:checksum(pdf),dwg:dwg&&e.primary}));
    for(const part of version.missing){
      const data=part==="pdf"?pdf:dwg;
      if(!data || checksum(data)!==version.parts[part])throw Error("Сервер ожидает другую версию файла.");
      receipt.parse(await request(c,route+"/"+version.id+"/"+part,undefined,{method:"PUT",data,mime:part==="pdf"?"application/pdf":"application/octet-stream"}));
    }
    await atomicFile(base+".sent","");
    for(const suffix of [".json",".pdf",".dwg"])await unlink(base+suffix).catch(()=>{});
  })().finally(()=>transfers.delete(base));
  transfers.set(base,task);
  return task;
}

export async function initialDrawing(c:Config,id:string,rel:string,dwg:Buffer,pdf:Buffer){
  const dir=queue(c,id);
  await mkdir(dir,{recursive:true,mode:0o700});
  await atomicFile(join(dir,"generated"),checksum(pdf));
  await send(c,id,dir,await capture(dir,rel,"dwg",dwg,pdf));
}
const observed=new Map<string,{stamp:string;since:number;captured:boolean}>();
export async function scanFolder(c:Config,id:string){
  const dir=queue(c,id), attachment=await externalBinding(dir);
  const root=attachment?.root||folder(id,c);
  if((await lstat(root)).isSymbolicLink())return;
  const actualRoot=await realpath(root);
  const generated=(await readOptional(join(dir,"generated")))?.toString();
  const visited=new Set<string>();
  await walkOutputs(actualRoot,async(resolved,rel,ext,before)=>{
      const stamp=signature(before);
      const marker=dir+"|"+rel;
      visited.add(marker);
      if(attachment?.existing[rel]===stamp)return;
      const seen=observed.get(marker);
      if(!seen || seen.stamp!==stamp){observed.set(marker,{stamp,since:Date.now(),captured:false});return;}
      if(seen.captured || Date.now()-seen.since<1200 || !before.size)return;
      if(before.size>MAX){warnings.set(marker,"Файл превышает 8 МиБ");return;}
      const bytes=await readFile(resolved), after=await stat(resolved);
      if(bytes.length!==before.size || after.mtimeMs!==before.mtimeMs || after.ctimeMs!==before.ctimeMs)return;
      if(!(rel==="result.pdf" && checksum(bytes)===generated)){
        try{await capture(dir,rel,ext===".dwg"?"dwg":"pdf",bytes);}
        catch{warnings.set(marker,"Ожидается готовый PDF или DWG");return;}
      }
      seen.captured=true; warnings.delete(marker);
  });
  for(const marker of observed.keys()){
    if(marker.startsWith(dir+"|")&&!visited.has(marker)){observed.delete(marker);warnings.delete(marker);}
  }
}

type Stamp={size:number;mtimeMs:number;ctimeMs:number};
const signature=(s:Stamp)=>[s.size,s.mtimeMs,s.ctimeMs].join("/");
async function walkOutputs(root:string,visit:(file:string,rel:string,ext:string,info:Stamp)=>Promise<void>){
  async function walk(current:string):Promise<void>{
    for(const item of await readdir(current,{withFileTypes:true})){
      if(item.isSymbolicLink()||ignored(item.name))continue;
      const file=join(current,item.name);
      if(item.isDirectory()){await walk(file);continue;}
      const ext=extname(item.name).toLowerCase();
      if(!item.isFile()||(ext!==".pdf"&&ext!==".dwg"))continue;
      const path=await realpath(file);
      const rel=relative(root,path).split(sep).join("/");
      if(!isAbsolute(rel)&&rel!==".."&&!rel.startsWith("../"))await visit(path,rel,ext,await stat(path));
    }
  }
  await walk(root);
}

const binding=z.object({root:z.string(),existing:z.record(z.string(),z.string())});
async function externalBinding(dir:string){
  const raw=await readOptional(join(dir,"workspace.json"));
  return raw?binding.parse(JSON.parse(raw.toString())):null;
}
function inside(root:string,path:string){
  const diff=relative(root,path);
  return diff===""||(!isAbsolute(diff)&&diff!==".."&&!diff.startsWith(".."+sep));
}
export async function locate(c:Config,root:string){
  const path=await realpath(root);
  for(const id of await bindings(c)){
    const other=(await externalBinding(queue(c,id)))?.root||folder(id,c);
    if(relative(other,path)==="")return id;
    if(inside(other,path)||inside(path,other))throw Error("Вложенная папка уже связана с заказом.");
  }
  return null;
}
let bindingWork=Promise.resolve();
export function linkWorkspace(c:Config,root:string,workspace:string,dialog:string){
  const task=bindingWork.then(async()=>{
    const path=await realpath(root);
    const existing=await locate(c,path);
    if(existing)return existing;
    if(path===parse(path).root||inside(path,homedir())||inside(home,path)||inside(path,home))
      throw Error("Выберите папку рабочего проекта.");
    const files:Record<string,string>=Object.create(null);
    await walkOutputs(path,async(_file,rel,_ext,info)=>{files[rel]=signature(info);});
    const {id}=z.object({id:z.string().regex(jobId)}).parse(await request(c,"open-workspace",{dialog,workspace:hash(workspace)}));
    const dir=queue(c,id);
    await mkdir(dir,{recursive:true,mode:0o700});
    await atomicFile(join(dir,"workspace.json"),JSON.stringify({root:path,existing:files}));
    return id;
  });
  bindingWork=task.then(()=>{},()=>{});
  return task;
}

const warnings=new Map<string,string>();
const delays=new Map<string,number>();
let collecting=false,uploading=false;
export function syncIssue(c:Config|null){
  if(!c?.deviceId||!c.personId)return "";
  const base=spool(c)+sep;
  return [...warnings].find(([k])=>k.startsWith(base))?.[1]||"";
}
async function bindings(c:Config){
  try{return (await readdir(spool(c),{withFileTypes:true})).filter(d=>d.isDirectory()&&jobId.test(d.name)).map(d=>d.name);}
  catch(e){if(missing(e))return [];throw e;}
}
export function syncFiles(c:Config){
  if(!c.deviceId||!c.personId)return;
  if(!collecting){
    collecting=true;
    void (async()=>{for(const id of await bindings(c)){
      try{await scanFolder(c,id);}catch{warnings.set(queue(c,id)+"/scan","Не удалось прочитать папку заказа");continue;}
      warnings.delete(queue(c,id)+"/scan");
    }})().catch(()=>{}).finally(()=>{collecting=false;});
  }
  if(!uploading){
    uploading=true;
    void (async()=>{for(const id of await bindings(c)){
      const dir=queue(c,id);
      const pending:Entry[]=[];
      for(const name of await readdir(dir)){
        if(!/^[a-f0-9]{64}-[a-f0-9]{64}\.json$/.test(name))continue;
        const body=await readOptional(join(dir,name));
        if(body)pending.push(entry.parse(JSON.parse(body.toString())));
      }
      const blocked=new Set<string>();
      for(const e of pending.sort((a,b)=>a.at-b.at)){
        if(blocked.has(e.series))continue;
        const key=prefix(dir,e);
        if((delays.get(key)||0)>Date.now()){blocked.add(e.series);continue;}
        try{await send(c,id,dir,e);delays.delete(key);warnings.delete(key);}
        catch{blocked.add(e.series);delays.set(key,Date.now()+30000);
          warnings.set(key,e.kind==="dwg"?"Чертёж в очереди. Проверяются AutoCAD и связь с сервером.":"PDF в очереди. Ожидание связи с сервером.");}
      }
    }})().catch(()=>{}).finally(()=>{uploading=false;});
  }
}

