import {issue} from "../shared/issues";
import { createHash, createHmac, randomBytes, randomInt } from "node:crypto";
import { createReadStream, linkSync, mkdirSync, readFileSync, renameSync, writeFileSync, unlinkSync } from "node:fs";
import {open} from "node:fs/promises";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import { homedir, hostname } from "node:os";
import { join } from "node:path";
import { spawnSync } from "node:child_process";
import { z } from "zod";
import { role } from "../shared/contracts";

export const defaultOrigin = "https://mcp.topclimat58.ru";
export const localName = hostname();
export const home = join(process.env.PASEO_HOME || join(homedir(), ".paseo"), "topclimat-workstation");
const file = join(home, "connection.json");
const schema = z.object({origin:z.string(), name:z.string(), profile:role, deviceId:z.string().optional(), personId:z.string().optional(), login:z.enum(["owner","invite"]).optional(), secret:z.string().regex(/^[a-f0-9]{64}$/), code:z.string()});
export type Config = z.infer<typeof schema>;
let current: Config | null | undefined;
let attempt: Config | null | undefined;
export const hash = (s:string) => createHash("sha256").update(s).digest("hex");

function vault(value: string, read: boolean): string {
  if (process.platform !== "win32") return value;
  const method = read ? "Unprotect" : "Protect";
  const input = read ? "[Convert]::FromBase64String($v)" : "[Text.Encoding]::UTF8.GetBytes($v)";
  const result = read ? "[Text.Encoding]::UTF8.GetString($b)" : "[Convert]::ToBase64String($b)";
  const script = "Add-Type -AssemblyName System.Security; $v=[Console]::In.ReadToEnd(); $b=[Security.Cryptography.ProtectedData]::"+method+"("+input+",$null,'CurrentUser'); [Console]::Write("+result+")";
  const proc = spawnSync("powershell.exe",["-NoProfile","-NonInteractive","-EncodedCommand",Buffer.from(script,"utf16le").toString("base64")],
    {input:value,encoding:"utf8",windowsHide:true,timeout:10000});
  if (proc.status !== 0) throw Error(issue("profileStorage"));
  return proc.stdout.trim();
}
let seed: string | undefined;
export function installationKey(origin:string):string {
  if (!seed) {
    const target=join(home,"installation.key");
    let encrypted:string;
    try { encrypted=readFileSync(target,"utf8"); }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
      mkdirSync(home,{recursive:true,mode:0o700});
      const temp=target+"."+randomBytes(8).toString("hex");
      writeFileSync(temp,vault(randomBytes(32).toString("hex"),false),{mode:0o600,flag:"wx"});
      try {
        // Publish a complete key exactly once, including when two daemons start together.
        try { linkSync(temp,target); }
        catch (e) { if ((e as NodeJS.ErrnoException).code !== "EEXIST") throw e; }
      } finally { unlinkSync(temp); }
      encrypted=readFileSync(target,"utf8");
    }
    const value=vault(encrypted,true);
    if (!/^[a-f0-9]{64}$/.test(value)) throw Error(issue("readStationKey"));
    seed=value;
  }
  // Both production addresses terminate at the same CRM. Custom servers have separate keys.
  const scope=origin==="https://mcp2.topclimat58.ru" ? defaultOrigin : origin;
  return createHmac("sha256",seed).update(scope).digest("hex");
}
export function loginBinding(c:Config) {
  return hash(installationKey(c.origin)+":"+hash(c.secret));
}
function readConfig(path:string):Config|null {
  try { return schema.parse(JSON.parse(vault(readFileSync(path,"utf8"),true))); }
  catch (err) {
    if ((err as NodeJS.ErrnoException).code !== "ENOENT") throw Error(issue("openProfile"));
    return null;
  }
}
export function config(): Config|null {
  if(current===undefined) current=readConfig(file);
  return current;
}
export function pending(): Config|null {
  if(attempt===undefined) attempt=readConfig(file+".pending");
  return attempt;
}
export function save(c: Config, staging=false) {
  mkdirSync(home,{recursive:true,mode:0o700});
  const dest=staging?file+".pending":file;
  const tmp = dest+"."+randomBytes(6).toString("hex");
  // ASCII JSON also round-trips through Windows PowerShell's redirected console encoding.
  const json = JSON.stringify(c).replace(/[^\x00-\x7f]/g, ch=>"\\u"+ch.charCodeAt(0).toString(16).padStart(4,"0"));
  writeFileSync(tmp,vault(json,false),{mode:0o600,flag:"wx"}); renameSync(tmp,dest);
  if(staging) attempt=c;
  else {current=c;clearPending();}
}
export function clearPending() {
  try {unlinkSync(file+".pending");} catch(e){if((e as NodeJS.ErrnoException).code!=="ENOENT") throw e;}
  attempt=null;
}
export function forget() {
  clearPending();
  try { unlinkSync(file); } catch (e) { if ((e as NodeJS.ErrnoException).code!=="ENOENT") throw e; }
  current=null;
}
export function prepare(origin:string,name:string,profile:Config["profile"]):Config {
  let url: URL;
  try { url=new URL(origin); } catch { throw Error(issue("serverAddress")); }
  if (url.username || url.password || url.search || url.hash || url.pathname!=="/" ||
      (url.protocol!=="https:" && !(url.protocol==="http:" && ["127.0.0.1","[::1]"].includes(url.hostname)))) throw Error(issue("httpsRequired"));
  return {origin:url.origin,name,profile,secret:randomBytes(32).toString("hex"),code:randomInt(10000000,100000000).toString()};
}
export function pairing(c:Config) {
  const device=hash(c.secret);
  const q=new URLSearchParams({device,name:c.name,profile:c.profile,challenge:hash(device+":"+c.code),binding:loginBinding(c)});
  return {code:c.code,url:c.origin+"/board/paseo/link?"+q.toString()};
}

const apiErrors=new Set([
  "editorSettings","editorTargetChanged","editorBaseChanged","editorNotReady","editorMissing",
  "editorGit","editorGithub","editorBundle","editorDispatchUnknown",
  "editorB2","editorB2Rights","editorB2Read","editorB2Empty","editorB2Archive","editorB2Changed","editorB2Unavailable",
  "import_invalid","import_changed","import_disabled","import_missing","import_photo","import_busy",
  "import_unavailable","import_selection_required","import_not_created",
  "workbook_expired","workbook_large","workbook_invalid","workbook_headers","workbook_sheets",
  "attachment_unavailable", "too_many_drafts", "invalid_filename", "attachment_size",
  "relay_changed", "relay_invalid", "relay_identity", "relay_duplicate", "companies_changed",
  "invalid_company", "duplicate_company", "invalid_companies", "original_unavailable",
  "original_pending", "metrics_unavailable", "file_too_large", "sign_in", "invite_expired",
  "role_denied", "dialog_changed", "dialog_taken", "queue_taken", "queue_changed", "bot_unavailable",
  "takeover_required", "send_to_takeover", "send_in_progress", "dwg_required", "station_unavailable",
  "artifact_not_sendable", "invalid_text", "person_unavailable", "job_conflict", "pdf_unavailable",
  "station_conflict", "station_login_stale", "agenda_denied", "agenda_changed", "agenda_deal_name",
  "agenda_calendar_name", "agenda_missing", "agenda_manager_missing", "agenda_invalid",
  "agenda_conflict", "agenda_unavailable", "station_activation_required",
]);
export class ApiError extends Error {
  constructor(public status:number, code:string) {
    super(issue(apiErrors.has(code)?code:"requestFailed"));
  }
}
export async function request(c:Config, path:string, body?:unknown, opts:{method?:string;data?:Uint8Array|Blob;mime?:string;lease?:string;dialogWindow?:string;binary?:boolean;backupFile?:string;backupOffset?:number;onBackupChunk?:(chunk:Uint8Array,cached?:boolean)=>void;anonymous?:boolean;timeout?:number;
  maxTransfer?:{id:string;revision:string;offset:number;status:number;final:boolean}}={}) {
  const headers:Record<string,string> = {};
  if(opts.maxTransfer) {
    const t=opts.maxTransfer;
    headers["X-Max-Transfer"]=t.id;
    headers["X-Max-Revision"]=t.revision;
    headers["X-Max-Offset"]=String(t.offset);
    headers["X-Max-Status"]=String(t.status);
    headers["X-Max-Final"]=t.final?"1":"0";
  }
  if (!opts.anonymous) headers.Authorization="Bearer "+c.secret;
  if (opts.lease) headers["X-Job-Lease"]=opts.lease;
  if (opts.dialogWindow) headers["X-Dialog-Window"]=opts.dialogWindow;
  if (body!==undefined) headers["Content-Type"]="application/json";
  if (opts.data) headers["Content-Type"]=opts.mime||"application/pdf";
  if (opts.backupOffset!==undefined) {
    headers["X-XCRM-Backup-Offset"]=String(opts.backupOffset);
    headers["Accept-Encoding"]="identity";
  }
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), opts.timeout ?? 60000);
  try {
    let response: Awaited<ReturnType<typeof fetch>>;
    try {
      response = await fetch(c.origin + "/paseo/api/" + path, {
        method:opts.method || (body === undefined ? "GET" : "POST"),
        headers, body:opts.data instanceof Blob ? opts.data : opts.data ? Buffer.from(opts.data) : body === undefined ? undefined : JSON.stringify(body),
        redirect:"error", signal:controller.signal,
      });
    } catch {
      throw Error(issue("serverOffline"));
    }
    const jsonResponse = response.headers.get("content-type")?.toLowerCase().includes("application/json");
    if (!response.ok) {
      let code = "";
      if (jsonResponse) {
        try {
          const payload = await response.json() as {detail?:unknown};
          if (typeof payload.detail === "string") code = payload.detail;
        } catch {}
      }
      throw new ApiError(response.status, code);
    }
    if (opts.backupFile) {
      if (!response.body || response.headers.get("content-type")!=="application/x-tar") throw Error(issue("editorB2Archive"));
      const echoed=response.headers.get("x-xcrm-backup-offset");
      if (opts.backupOffset!==undefined && echoed!==null && echoed!==String(opts.backupOffset)) throw Error(issue("editorB2Archive"));
      // Older relays return a full tar. Only append when the relay acknowledges the exact offset.
      const offset=echoed===null?0:opts.backupOffset??0;
      const file=await open(opts.backupFile,offset?"r+":opts.backupOffset===undefined?"wx":"w",0o600);
      let received=0;
      try {
        await file.truncate(offset);
        if (offset && opts.onBackupChunk) {
          for await (const chunk of createReadStream(opts.backupFile,{end:offset-1})) opts.onBackupChunk(chunk,true);
          opts.onBackupChunk(Buffer.alloc(0));
        }
        await pipeline(Readable.fromWeb(response.body),async function* (chunks) {
          for await (const chunk of chunks) {received+=chunk.length;opts.onBackupChunk?.(chunk);yield chunk;}
        },file.createWriteStream({start:offset}));
      } catch (error) {
        if (["EACCES","EPERM","ENOSPC","EIO","EROFS"].includes((error as NodeJS.ErrnoException).code??""))
          throw Error(issue("editorBackupDisk"));
        throw Error(issue("serverOffline"));
      } finally {await file.close();}
      if (opts.backupOffset!==undefined && received<2048) throw Error(issue("editorB2Archive"));
      return;
    }
    if (opts.binary) return Buffer.from(await response.arrayBuffer());
    if (!jsonResponse) throw Error(issue("unexpectedWebPage"));
    try {
      return await response.json() as unknown;
    } catch {
      throw Error(issue("incompleteResponse"));
    }
  } finally {
    clearTimeout(timeout);
  }
}

