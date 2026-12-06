import {createHmac,randomBytes} from "node:crypto";
import {watch} from "node:fs";
import {lstat,mkdir,open,readdir,realpath,rename,unlink,writeFile} from "node:fs/promises";
import {join,relative} from "node:path";
import {z} from "zod";
import {backupRef} from "../shared/site-editor";
import {installationKey} from "./station";
import {previewInboxName} from "./site-git";

const name = "xcrm_site_preview";
const serverName = "xcrm_preview";
export const previewInput = z.object({action:z.enum(["status","test","browse","list_backups","refresh_backup"]),
  path:z.string().max(1500).optional(),backup:backupRef.optional(),viewport:z.enum(["desktop","mobile"]).optional()}).strict();
export type PreviewInput = z.infer<typeof previewInput>;
const description = "Check this site's local preview, test a frozen version, browse a local page in Chromium or list and restore a dated backup. Pass the affected HTML path for test or browse. Test captures desktop and mobile. Poll status for completion.";
const controlDir = (dir:string)=>join(dir,"preview-control");
const clientFile = (dir:string)=>join(controlDir(dir),"client.cjs");
export function previewSession(origin:string,id:string,agent:string) {
  return createHmac("sha256",installationKey(origin)).update("xcrm-site-preview/v1/"+id+"/"+agent).digest("hex");
}

// This private launcher is also the command interface for chats created before exact MCP grants.
// Node and the copy of Node embedded in Paseo can both run it using only their standard library.
const client = String.raw`
const fs = require("node:fs/promises"), crypto = require("node:crypto"), path = require("node:path");
const readline = require("node:readline");
async function call(input) {
  const key=process.env.XCRM_SITE_PREVIEW_SESSION;
  if(!key) throw new Error("XCRM:role_denied");
  const dir=path.dirname(__dirname),id=crypto.randomBytes(16).toString("hex");
  const inbox=path.join(dir,"work",".xcrm-preview-"+path.basename(dir));
  const file=path.join(inbox,id+".req"),response=path.join(__dirname,id+".json");
  const body=JSON.stringify({input,created:Date.now()});
  const mac=crypto.createHmac("sha256",key).update(id+"\n"+body).digest("hex");
  try {
    await fs.writeFile(file+".tmp",JSON.stringify({body,mac}),{flag:"wx",mode:0o600});
    await fs.rename(file+".tmp",file);
    for(let i=0;i<1200;i++){
      let data;
      try {data=await fs.readFile(response,"utf8");}
      catch(e){if(e.code!=="ENOENT") throw e;await new Promise(r=>setTimeout(r,100));continue;}
      const reply=JSON.parse(data);
      if(reply.error) throw new Error(reply.error);
      return reply.result;
    }
    throw new Error("XCRM:editorNotReady");
  } finally {await Promise.all([file,file+".tmp"].map(p=>fs.unlink(p).catch(()=>{})));}
}
const tool = `+JSON.stringify({name,description,inputSchema:z.toJSONSchema(previewInput)})+String.raw`;
async function handle(message) {
  const {id,method,params}=message;
  if(id===undefined) return;
  const send=body=>process.stdout.write(JSON.stringify({jsonrpc:"2.0",id,...body})+"\n");
  if(method==="initialize") return send({result:{protocolVersion:params.protocolVersion,capabilities:{tools:{}},serverInfo:{name:"xcrm-preview",version:"1"}}});
  if(method==="ping") return send({result:{}});
  if(method==="tools/list") return send({result:{tools:[tool]}});
  if(method!=="tools/call" || params?.name!==tool.name) return send({error:{code:-32601,message:"Unknown method or tool"}});
  try {send({result:{content:[{type:"text",text:JSON.stringify(await call(params.arguments))}]}});}
  catch(e){send({result:{isError:true,content:[{type:"text",text:e.message}]}});}
}
if(process.argv.length===2) {
  readline.createInterface({input:process.stdin}).on("line",line=>{
    try {void handle(JSON.parse(line)).catch(()=>{});} catch {}
  });
} else {
  const [action,page,viewport]=process.argv.slice(2);
  const input=action==="refresh_backup"&&page?{action,backup:JSON.parse(page)}:{action,path:page,viewport};
  call(input).then(result=>console.log(JSON.stringify(result))).catch(e=>{console.error(e.message);process.exitCode=1;});
}
`;

export async function installPreviewClient(dir:string) {
  await mkdir(controlDir(dir),{recursive:true,mode:0o700});
  const file=clientFile(dir),temp=file+"."+randomBytes(8).toString("hex");
  await writeFile(temp,client,{mode:0o600,flag:"wx"});
  await rename(temp,file);
}
export function previewAgentConfig(dir:string,session:string) {
  return {mcpServers:{[serverName]:{type:"stdio" as const,command:process.execPath,args:[clientFile(dir)],
    env:{ELECTRON_RUN_AS_NODE:"1",XCRM_SITE_PREVIEW_SESSION:session}}},
    toolPolicy:{preapproved:[{kind:"mcp" as const,server:serverName,tool:name}]}};
}

export async function listenForPreview(dir:string,key:string,run:(input:PreviewInput)=>Promise<unknown>) {
  const inbox=join(dir,"work",previewInboxName(dir)),out=controlDir(dir);
  await mkdir(inbox,{recursive:true,mode:0o700});
  if(relative(join(await realpath(dir),"work",previewInboxName(dir)),await realpath(inbox))) throw Error("XCRM:editorNotReady");
  await writeFile(join(inbox,".gitignore"),"*\n",{flag:"wx",mode:0o600}).catch(e=>{if(e.code!=="EEXIST") throw e;});
  // The sandbox can write requests in its own checkout. Replies stay in the station-owned directory.
  const active=new Set<string>();
  const lifetime=120000;
  async function receive(file:string) {
    if(!/^[a-f0-9]{32}\.req$/.test(file)||active.has(file)) return;
    active.add(file);
    const id=file.slice(0,32),reply=join(out,id+".json");
    try {
      if(await lstat(reply).catch(()=>null)) return;
      const path=join(inbox,file),info=await lstat(path);
      if(!info.isFile()||info.nlink!==1||info.size>8192) return;
      const handle=await open(path,"r");
      let request;
      try {
        const bytes=Buffer.alloc(8193),{bytesRead}=await handle.read(bytes);
        if(bytesRead>8192) return;
        request=JSON.parse(bytes.toString("utf8",0,bytesRead));
      } finally {await handle.close();}
      let response;
      try {
        if(typeof request.body!=="string"||request.mac!==createHmac("sha256",key).update(id+"\n"+request.body).digest("hex")) throw Error("XCRM:role_denied");
        const {created,input}=JSON.parse(request.body);
        if(!Number.isSafeInteger(created)||Math.abs(Date.now()-created)>lifetime) throw Error("XCRM:editorNotReady");
        response={result:await run(previewInput.parse(input))};
      } catch(e) {response={error:e instanceof Error&&/^XCRM:\w+$/.test(e.message)?e.message:"XCRM:editorFailed"};}
      const temp=reply+"."+randomBytes(8).toString("hex");
      await writeFile(temp,JSON.stringify(response),{flag:"wx",mode:0o600});
      await rename(temp,reply);
      setTimeout(()=>void unlink(reply).catch(()=>{}),lifetime+10000).unref();
    } finally {active.delete(file);}
  }
  const deliver=(file:string)=>void receive(file).catch(()=>{});
  const watcher=watch(inbox,{persistent:false},(_event,file)=>{if(file) deliver(file);});
  const scan=()=>void readdir(inbox).then(files=>files.forEach(deliver),()=>{});
  // Filesystem notifications can be coalesced or dropped on workstation volumes.
  const timer=setInterval(scan,3000);timer.unref();watcher.on("error",()=>watcher.close());scan();
  for(const name of await readdir(out)) {
    if(/^[a-f0-9]{32}\.json(?:\.[a-f0-9]{16})?$/.test(name)){
      const path=join(out,name),info=await lstat(path).catch(()=>null);
      if(info&&Date.now()-info.mtimeMs>lifetime+10000) await unlink(path).catch(()=>{});
    }
  }
  return ()=>{clearInterval(timer);watcher.close();};
}
