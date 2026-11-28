import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { mkdir, readFile, writeFile, stat, rename } from "node:fs/promises";
import { join } from "node:path";
import { z } from "zod";
import { job, type Kind } from "../shared/contracts";
import {cad} from "./plot";
import {atomicFile,bind,folder,initialDrawing,initialFolder,plotCopy} from "./files";
import { invoicePdf } from "./invoice";
import { config, home, request, type Config } from "./station";

const exec = promisify(execFile);
const work = job.extend({lease:z.string()});
let probing:Promise<void>|undefined;
let checked = 0;
export const health = {codex:false,cad:false};
export async function probe(force=false) {
  if (probing) return probing;
  if (!force && Date.now()-checked<60000) return;
  probing = (async()=>{
    const results=await Promise.allSettled([
      exec(process.platform==="win32"?"codex.exe":"codex",["--version"],{timeout:8000,windowsHide:true}),
      process.platform==="win32" ? cad("probe",home) : Promise.reject(),
    ]);
    health.codex=results[0].status==="fulfilled";health.cad=results[1].status==="fulfilled";
    checked=Date.now();
  })().finally(()=>{probing=undefined;});
  return probing;
}

// This document is a local test fixture with no bank details and cannot be sent to a client.
export function samplePdf(id:string,invoice:boolean) {
  if(invoice) return invoicePdf(id);
  const lines=["TOPCLIMAT  /  WORKSTATION CHECK","Test job: "+id,"Document generated on the assigned workstation."];
  const content="BT /F1 13 Tf 50 765 Td 25 TL "+lines.map((line,i)=>(i?"T* ":"")+"("+line+") Tj").join("\n")+" ET";
  const objects=["<< /Type /Catalog /Pages 2 0 R >>","<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>","<< /Length "+content.length+" >>\nstream\n"+content+"\nendstream"];
  let doc="%PDF-1.4\n"; const offsets=[0];
  for(const [i,obj] of objects.entries()){offsets.push(doc.length);doc+=(i+1)+" 0 obj\n"+obj+"\nendobj\n";}
  const start=doc.length;
  doc+="xref\n0 6\n0000000000 65535 f \n"+offsets.slice(1).map(n=>String(n).padStart(10,"0")+" 00000 n \n").join("");
  return Buffer.from(doc+"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n"+start+"\n%%EOF\n","ascii");
}
async function produce(c:Config,j:z.infer<typeof work>) {
  if (!/^[a-f0-9]{24}$/.test(j.id)) throw Error("job");
  const dir=folder(j.id,c);
  await mkdir(dir,{recursive:true,mode:0o700});
  const file=join(dir,"result.pdf");
  if(j.kind==="drawing_pdf" && !j.test){
    // A lease retry always exports the original assignment, even if the operator has since edited the working DWG.
    const cache=initialFolder(c,j.id);
    await mkdir(cache,{recursive:true,mode:0o700});
    const once=async(path:string,load:()=>Promise<Buffer>)=>{
      try{return await readFile(path);}catch(e){if((e as NodeJS.ErrnoException).code!=="ENOENT")throw e;}
      const data=await load();
      await atomicFile(path,data);
      return data;
    };
    const dwg=await once(join(cache,"source.dwg"),async()=>{
      const input=await request(c,"jobs/"+j.id+"/input",undefined,{binary:true,lease:j.lease});
      if(!Buffer.isBuffer(input) || input.length>8*1024*1024)throw Error("input");
      return input;
    });
    const pdf=await once(join(cache,"preview.pdf"),()=>plotCopy(dwg,cache));
    const name="input-"+j.id+".dwg";
    // Stage the pair before exposing these files to the background scanner.
    await initialDrawing(c,j.id,name,dwg,pdf);
    for(const [path,data] of [[join(dir,name),dwg],[file,pdf]] as const){
      try{await writeFile(path,data,{mode:0o600,flag:"wx"});}
      catch(e){if((e as NodeJS.ErrnoException).code!=="EEXIST")throw e;}
    }
    return pdf;
  }
  try { if ((await stat(file)).size>0) return await readFile(file); } catch {}
  if (j.kind==="drawing_pdf") {
    await cad("test",dir);
    await rename(join(dir,"drawing.pdf"),file);
  } else {
    await writeFile(file+".tmp",samplePdf(j.id,j.kind==="invoice_sample"),{mode:0o600});
    await rename(file+".tmp",file);
  }
  if ((await stat(file)).size>8*1024*1024) throw Error("size");
  return await readFile(file);
}
let busy=false;
export async function tick() {
  if(busy) return;
  busy=true;
  try {
    const c=config();
    if (!c || c.code) return;
    await probe();
    const capabilities:Kind[]=["sales_check","invoice_sample"];
    if (health.cad) capabilities.push("drawing_pdf");
    const next=z.object({job:work.nullable()}).parse(await request(c,"pulse",{capabilities})).job;
    if (!next) return;
    if(!next.test)await bind(c,next.id);
    let data:Buffer;
    try {data=await produce(c,next);} catch {
      if(next.test)await request(c,"job-error",{job:next.id,lease:next.lease});
      // The server reissues the lease on interruptions. The snapshot stays on this workstation.
      return;
    }
    await request(c,"jobs/"+next.id+"/pdf",undefined,{method:"PUT",data,lease:next.lease});
  } finally {busy=false;}
}

