import {spawn} from "node:child_process";
import {createInterface} from "node:readline";
import {mkdir,mkdtemp,rm,writeFile} from "node:fs/promises";
import {join} from "node:path";
import {tmpdir} from "node:os";
import {hash,type Config} from "./station";
import {maxSources} from "./max-source";

const dockerfile=`FROM python:3.13-slim-trixie@sha256:ae14d4ce8771606477a81446e7ef429edd6762305fc50c84507c1041fa8285d1
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
RUN pip install --no-cache-dir fastapi==0.162.0 httpx==0.28.1 max-mcp-server==0.1.0 qrcode==8.2 Pillow==13.0.0
RUN install -d -o 1000 -g 1000 -m 700 /accounts
WORKDIR /app
COPY workspace /app/workspace
USER 1000:1000
CMD ["python3","-m","workspace.max_local"]
`;

export function maxVolume(c:Config) {
  return "xcrm-max-"+hash([c.origin,c.deviceId,c.personId].join("/")).slice(0,20);
}

function docker(args:string[],timeout:number) {
  return new Promise<boolean>(resolve=>{
    const command=spawn("docker",args,{windowsHide:true,stdio:"ignore",timeout});
    command.once("error",()=>resolve(false));
    command.once("exit",code=>resolve(code===0));
  });
}

export async function buildMax() {
  const sources=maxSources();
  const image="xcrm-max:"+hash(dockerfile+JSON.stringify(sources)).slice(0,24);
  if(await docker(["image","inspect",image],12000))return image;
  const dir=await mkdtemp(join(tmpdir(),"xcrm-max-"));
  try {
    await mkdir(join(dir,"workspace"));
    await writeFile(join(dir,"Dockerfile"),dockerfile);
    for(const [file,source] of Object.entries(sources)) {
      if(!/^[a-z_]+\.py$/.test(file))throw Error("source");
      await writeFile(join(dir,"workspace",file),source);
    }
    if(!await docker(["build","-t",image,dir],600000))throw Error("docker");
    return image;
  } finally {await rm(dir,{recursive:true,force:true});}
}

// Privileged values never enter command-line arguments, Docker logs, exposed ports or the build context.
export function runMax(c:Config,image:string,onClose:()=>void) {
  const child=spawn("docker",["run","--rm","-i","--read-only","--log-driver","none","--cap-drop","ALL",
    "--security-opt","no-new-privileges","--tmpfs","/tmp:rw,noexec,nosuid,size=96m",
    "--mount","type=volume,source="+maxVolume(c)+",target=/accounts",image],
    {windowsHide:true,stdio:["pipe","pipe","ignore"]});
  let id=0,ended=false;
  const requests=new Map<number,{finish:(result:unknown,failed:boolean)=>void}>();
  function close() {
    if(ended)return;
    ended=true;
    child.stdin.end();
    for(const item of requests.values())item.finish(null,true);
    onClose();
  }
  child.once("error",close);
  child.once("exit",close);
  child.stdin.on("error",close);
  createInterface({input:child.stdout}).on("line",line=>{
    try {
      const row=JSON.parse(line);
      requests.get(row.id)?.finish(row.result,!!row.error);
    } catch { close(); }
  });
  function call<T>(action:string,data:unknown={}):Promise<T> {
    return new Promise((resolve,reject)=>{
      if(ended)return reject(Error("unavailable"));
      const n=++id;
      const timer=setTimeout(()=>{close();child.kill();},55000);
      requests.set(n,{finish(result,failed) {
        clearTimeout(timer);
        requests.delete(n);
        if(failed)reject(Error("unavailable"));
        else resolve(result as T);
      }});
      child.stdin.write(JSON.stringify({id:n,action,data})+"\n");
    });
  }
  return {call,close};
}
