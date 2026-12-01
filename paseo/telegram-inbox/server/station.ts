import { createHash, createHmac, randomBytes, randomInt } from "node:crypto";
import { linkSync, mkdirSync, readFileSync, renameSync, writeFileSync, unlinkSync } from "node:fs";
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
  if (proc.status !== 0) throw Error("Хранилище профиля Windows недоступно.");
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
    if (!/^[a-f0-9]{64}$/.test(value)) throw Error("Не удалось прочитать ключ рабочего места.");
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
    if ((err as NodeJS.ErrnoException).code !== "ENOENT") throw Error("Не удалось открыть подключение этого профиля.");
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
  try { url=new URL(origin); } catch { throw Error("Укажите HTTPS-адрес сервера."); }
  if (url.username || url.password || url.search || url.hash || url.pathname!=="/" ||
      (url.protocol!=="https:" && !(url.protocol==="http:" && ["127.0.0.1","[::1]"].includes(url.hostname)))) throw Error("Нужен HTTPS-адрес сервера.");
  return {origin:url.origin,name,profile,secret:randomBytes(32).toString("hex"),code:randomInt(10000000,100000000).toString()};
}
export function pairing(c:Config) {
  const device=hash(c.secret);
  const q=new URLSearchParams({device,name:c.name,profile:c.profile,challenge:hash(device+":"+c.code),binding:loginBinding(c)});
  return {code:c.code,url:c.origin+"/board/paseo/link?"+q.toString()};
}

const errors:Record<string,string> = {
  relay_changed:"Настройки порта уже изменили. Откройте их ещё раз.",
  relay_invalid:"Проверьте название и параметры порта.", relay_identity:"Проверьте ID и открытый ключ Paseo.",
  relay_duplicate:"Это рабочее место уже привязано к другому порту.",
  companies_changed:"Состав группы изменился на другом рабочем месте. Нажмите «Отмена» и откройте актуальную запись.",
  invalid_company:"Проверьте название, ИНН и варианты написания компании.", duplicate_company:"Компания с таким названием и ИНН или таким ИНН уже в группе.",
  invalid_companies:"Список может содержать до 64 компаний.",
  original_unavailable:"Не удалось получить оригинал из Hindsight.", original_pending:"Файл ещё сохраняется.",
  metrics_unavailable:"Показатели сервера временно недоступны.", file_too_large:"Предел одного файла — 8 МиБ.",
  sign_in:"Требуется вход.", invite_expired:"Приглашение истекло или уже использовано.", role_denied:"Действие недоступно для этой роли.",
  dialog_changed:"Диалог обновился. Прочитайте последние сообщения.", dialog_taken:"Диалог уже взял другой сотрудник.",
  queue_taken:"Этот диалог из очереди уже открыл другой менеджер.",
  queue_changed:"Обращение изменилось. Проверьте его в обновлённой очереди.",
  bot_unavailable:"Бот этого диалога отключён или заменён.", takeover_required:"Окно диалога потеряло связь. Дождитесь подключения и проверьте переписку.",
  send_to_takeover:"Диалог переходит к сотруднику при отправке сообщения. Обновите плагин Paseo.",
  send_in_progress:"Предыдущая отправка ещё выполняется.", dwg_required:"В диалоге нужен файл DWG до 8 МиБ.",
  station_unavailable:"Для задания требуется доступное по правам рабочее место нужного профиля.",
  artifact_not_sendable:"Этот файл доступен только для просмотра.", invalid_text:"Проверьте длину текста.",
  person_unavailable:"Участник недоступен.", job_conflict:"Задание уже обрабатывается.", pdf_unavailable:"PDF недоступен.",
  station_conflict:"Ключ этого рабочего места изменился. Подтвердите новый вход в настройках.",
  station_login_stale:"На этом рабочем месте уже подтверждён более новый вход.",
  agenda_denied:"У вас нет доступа к этому календарю.",agenda_changed:"Запись изменилась. Обновите расписание и откройте её ещё раз.",
  agenda_deal_name:"Сделка с таким названием уже есть. Выберите другое название.",agenda_calendar_name:"Календарь с таким именем уже есть. Выберите его в списке.",
  agenda_missing:"Запись уже недоступна.",agenda_manager_missing:"Календарь недоступен.",
  agenda_invalid:"Проверьте поля формы и актуальность записи.",agenda_conflict:"Запись изменилась. Откройте её повторно.",
  agenda_unavailable:"Календарь сейчас недоступен. Повторите запрос позже.",
  station_activation_required:"Рабочее место ещё подтверждает подключение.",
};
export class ApiError extends Error { constructor(public status:number, code:string) { super(errors[code] || "Сервер не смог выполнить операцию."); } }
export async function request(c:Config, path:string, body?:unknown, opts:{method?:string;data?:Uint8Array;mime?:string;lease?:string;dialogWindow?:string;binary?:boolean;anonymous?:boolean;timeout?:number}={}) {
  const headers:Record<string,string> = {};
  if (!opts.anonymous) headers.Authorization="Bearer "+c.secret;
  if (opts.lease) headers["X-Job-Lease"]=opts.lease;
  if (opts.dialogWindow) headers["X-Dialog-Window"]=opts.dialogWindow;
  if (body!==undefined) headers["Content-Type"]="application/json";
  if (opts.data) headers["Content-Type"]=opts.mime||"application/pdf";
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), opts.timeout ?? 60000);
  try {
    let response: Awaited<ReturnType<typeof fetch>>;
    try {
      response = await fetch(c.origin + "/paseo/api/" + path, {
        method:opts.method || (body === undefined ? "GET" : "POST"),
        headers, body:opts.data ? Buffer.from(opts.data) : body === undefined ? undefined : JSON.stringify(body),
        redirect:"error", signal:controller.signal,
      });
    } catch {
      throw Error("Нет связи с сервером ТопКлимат. Проверьте подключение.");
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
    if (opts.binary) return Buffer.from(await response.arrayBuffer());
    if (!jsonResponse) throw Error("По этому адресу открылась веб-страница. Проверьте адрес сервера ТопКлимат.");
    try {
      return await response.json() as unknown;
    } catch {
      throw Error("Сервер прислал неполный ответ. Повторите подключение.");
    }
  } finally {
    clearTimeout(timeout);
  }
}

