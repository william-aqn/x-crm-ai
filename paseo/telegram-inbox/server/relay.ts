import {randomBytes} from "node:crypto";
import {mkdirSync,readFileSync,rmSync} from "node:fs";
import {join} from "node:path";
import {z} from "zod";
import {prepareRelayRpc,relayRpc,type RelaySlot} from "../shared/relay";
import {hashSync} from "./bcrypt";
import {configSnapshot,daemonCommand,daemonConfig,daemonHome,expectedRelay,matchesRelay,readConfig,requiresPassword,writeJson} from "./relay-daemon";
import {hash,home,request,type Config} from "./station";

const hashed=/^\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}$/;
const checkpoint=join(home,"relay-setup.json");
const pendingSchema=z.object({owner:z.string(),port:z.number().int(),revision:z.number().int(),endpoint:z.string(),
  server_id:z.string(),public_key:z.string(),fingerprint:z.string(),previousPid:z.number().int(),started:z.number()});
type Pending=z.infer<typeof pendingSchema>;
type Prepare=z.infer<typeof prepareRelayRpc.input>;
type Settings=z.infer<typeof relayRpc.output>;
type Ticket={owner:string,input:Prepare,server_id:string,public_key:string,endpoint:string,
  fingerprint:string,newHash:string|null};
const tickets=new Map<string,Ticket>();
const changed="Настройки изменились. Откройте настройку порта ещё раз.";
let issue="";

function pending():Pending|null {
  try {return pendingSchema.parse(JSON.parse(readFileSync(checkpoint,"utf8")));}
  catch(e){if((e as NodeJS.ErrnoException).code==="ENOENT")return null;throw Error("Не удалось прочитать состояние настройки релея.");}
}
function clearPending(){rmSync(checkpoint,{force:true});issue="";}
function owner(c:Config){return hash(c.origin+"\n"+c.secret);}
function fingerprint(config:ReturnType<typeof readConfig>) {
  const d=config.daemon;
  return hash(JSON.stringify([d?.auth?.password??null,...Object.keys(expectedRelay("")).map(k=>d?.relay?.[k]??null)]));
}
function identity(name:string) {
  try {
    const server_id=readFileSync(join(daemonHome,"server-id"),"utf8").trim();
    const public_key=JSON.parse(readFileSync(join(daemonHome,"daemon-keypair.json"),"utf8")).publicKeyB64;
    if(!/^[A-Za-z0-9_-]{6,128}$/.test(server_id)||typeof public_key!=="string"||
      !/^[A-Za-z0-9+/]{43}=$/.test(public_key)||Buffer.from(public_key,"base64").length!==32)throw Error();
    return {server_id,public_key,name};
  } catch {throw Error("Не удалось прочитать идентификатор этого Paseo.");}
}
export function relayIdentity(c:Config) {
  const work=pending();
  return {...identity(c.name),hasPassword:hashed.test(readConfig().daemon?.auth?.password??""),
    pendingPort:work?.owner===owner(c)?work.port:null,issue:work?.owner===owner(c)?issue:""};
}
async function settings(c:Config,body?:unknown) {
  return relayRpc.output.parse(await request(c,"relay",body,{timeout:10000}));
}
function target(info:Settings,port:number,revision:number,id:ReturnType<typeof identity>) {
  const row=info.slots.find(s=>s.port===port);
  if(!row||row.revision!==revision)throw Error(changed);
  if(row.server_id && (row.server_id!==id.server_id||row.public_key!==id.public_key))throw Error("Этот порт занят другим ПК.");
  const other=info.slots.find(s=>s.server_id===id.server_id && s.port!==port);
  if(other)throw Error("Этот ПК уже привязан к порту "+other.port+". Для другого ПК откройте плагин на нём.");
  if(!info.synchronized||!row.ready)throw Error("Шлюз ещё не готов. Повторите настройку, когда релей будет доступен.");
  if(!/^[a-z0-9.-]+$/i.test(info.domain))throw Error("Проверьте адрес релея в XCRM.");
  return {...row,label:row.label||id.name,server_id:id.server_id,public_key:id.public_key};
}
function binding(s:RelaySlot,enabled:boolean) {
  const {port,revision,label,server_id,public_key}=s;
  return {port,revision,label,server_id,public_key,enabled};
}
export async function prepareRelay(c:Config,input:Prepare) {
  const info=await settings(c); // Recheck the live CRM role before touching the local daemon.
  const id=identity(c.name),slot=target(info,input.port,input.revision,id);
  if(input.boundOnly && (!slot.enabled||!input.replacePassword))throw Error("Для смены пароля выберите включённый порт этого ПК.");
  if(Object.keys(process.env).some(k=>(k==="PASEO_PASSWORD"||k.startsWith("PASEO_RELAY_")) && !!process.env[k]))
    throw Error("Параметры релея или пароль заданы при запуске Paseo. Обратитесь к администратору ПК.");
  const config=readConfig(),current=config.daemon?.auth?.password;
  if(current&&!hashed.test(current))throw Error("Формат пароля этого Paseo не поддерживается.");
  const password=!current||input.replacePassword?randomBytes(24).toString("base64url"):null;
  if(tickets.size>=32)tickets.delete(tickets.keys().next().value!);
  const ticket=randomBytes(24).toString("hex");
  tickets.set(ticket,{owner:owner(c),input,server_id:id.server_id,public_key:id.public_key,
    endpoint:info.domain+":"+slot.port,fingerprint:fingerprint(config),newHash:password?hashSync(password,12):null});
  return {ticket,password,domain:info.domain,slot};
}
export function discardRelay(c:Config,key:string) {
  if(tickets.get(key)?.owner===owner(c))tickets.delete(key);
  return {ok:true};
}

async function liveDaemon(serverId:string) {
  const live=await daemonCommand("status");
  if(live.connectedDaemon!=="reachable" || live.serverId!==serverId || !Number.isInteger(live.workerPid)||typeof live.listen!=="string")
    throw Error("Рабочий ПК пока не подтвердил состояние демона. Повторите через несколько секунд.");
  return live;
}

export async function applyRelay(c:Config,key:string) {
  const plan=tickets.get(key);
  if(!plan||plan.owner!==owner(c))throw Error("Этот черновик уже закрыт. Откройте настройку порта ещё раз.");
  const info=await settings(c),id=identity(c.name);
  const slot=target(info,plan.input.port,plan.input.revision,id);
  if(slot.server_id!==plan.server_id||slot.public_key!==plan.public_key||plan.endpoint!==info.domain+":"+slot.port||
      fingerprint(readConfig())!==plan.fingerprint)throw Error(changed);
  const live=await liveDaemon(id.server_id);
  if(!plan.newHash && matchesRelay(readConfig().daemon?.relay,plan.endpoint) &&
      matchesRelay(live.relay,plan.endpoint) && await requiresPassword(live.listen)) {
    await settings(c,binding(slot,true));
    tickets.delete(key);clearPending();
    return {restarting:false};
  }
  // Reserve the identity with a CLOSED route. Optimistic revision also protects competing PCs.
  const reservation=await settings(c,binding(slot,false));
  const reserved=reservation.slots.find(s=>s.port===slot.port)!;
  if(!reservation.synchronized||!reserved.ready||reserved.enabled)throw Error("Порт зарезервирован. Дождитесь связи со шлюзом и повторите настройку.");
  const {config,digest}=configSnapshot();
  if(fingerprint(config)!==plan.fingerprint)throw Error(changed);
  config.daemon??={};
  if(plan.newHash)config.daemon.auth={...config.daemon.auth,password:plan.newHash};
  config.daemon.relay={...config.daemon.relay,...expectedRelay(plan.endpoint)};
  mkdirSync(home,{recursive:true,mode:0o700});
  const work:Pending={owner:plan.owner,port:slot.port,revision:reserved.revision,endpoint:plan.endpoint,
    server_id:id.server_id,public_key:id.public_key,fingerprint:fingerprint(config),previousPid:live.workerPid,started:Date.now()};
  writeJson(daemonConfig,config,digest);
  writeJson(checkpoint,work);
  issue="";tickets.delete(key);
  // The replacement plugin finishes the reservation even if the initiating UI disconnects.
  void daemonCommand("restart").catch(()=>{issue="Paseo не подтвердил перезапуск. Повторите настройку этого ПК.";});
  return {restarting:true};
}

export async function finishRelay(c:Config) {
  const work=pending();
  if(!work||work.owner!==owner(c))return;
  const info=await settings(c),slot=info.slots.find(s=>s.port===work.port);
  if(!slot||slot.revision!==work.revision||slot.server_id!==work.server_id||slot.public_key!==work.public_key||
    work.endpoint!==info.domain+":"+work.port||slot.enabled){clearPending();return;}
  if(!info.synchronized||!slot.ready){issue="Ожидаем связи со шлюзом.";return;}
  if(fingerprint(readConfig())!==work.fingerprint){issue=changed;return;}
  let live;
  try {live=await liveDaemon(work.server_id);}
  catch {issue="Ожидаем ответа от перезапущенного Paseo.";return;}
  if(live.workerPid===work.previousPid){
    if(Date.now()-work.started>90000)issue="Демон ещё не перезапустился. Откройте «Настроить» и повторите подключение.";
    return;
  }
  if(!matchesRelay(live.relay,work.endpoint)||!await requiresPassword(live.listen)){
    issue="Paseo не подтвердил пароль и защищённый адрес. Проверьте параметры запуска или повторите настройку.";return;
  }
  await settings(c,binding(slot,true));
  clearPending();
}
