import assert from "node:assert/strict";
import {existsSync} from "node:fs";
import {registerHooks} from "node:module";
import test from "node:test";

const plugin=new URL("../paseo/telegram-inbox/",import.meta.url);
const station="data:text/javascript,"+encodeURIComponent(`
  import {createHash} from "node:crypto";
  export const person={origin:"https://crm.test",deviceId:"station",personId:"staff",secret:"synthetic"};
  export const config=()=>person,pending=()=>false,hash=s=>createHash("sha256").update(s).digest("hex");
  export const calls=[];
  export async function request(c,path,body){calls.push({path,body});return {token:"a".repeat(43)};}
`);
const loader=registerHooks({resolve(spec,ctx,next){
  if(ctx.parentURL?.startsWith(plugin.href)&&spec.startsWith(".")){
    if(spec==="./station")return {url:station,shortCircuit:true};
    const ts=new URL(spec+".ts",ctx.parentURL);
    if(existsSync(ts))return {url:ts.href,shortCircuit:true};
  }
  return next(spec,ctx);
}});
const {invitations}=await import(new URL("server/invitations.ts",plugin));
const {invitationRequest}=await import(new URL("shared/invitations.ts",plugin));
const {calls}=await import(station);
loader.deregister();

test("recognizes invitations and leaves ambiguous recipients or messengers for review",()=>{
  assert.deepEqual(invitationRequest("Пришли ссылку на нашего ассистента в MAX на 8 (000) 000-00-01"),{phone:"+70000000001",channel:"max"});
  assert.deepEqual(invitationRequest("Можно ссылку на бота в ТГ на 900 000 00 01?"),{phone:"+79000000001",channel:"telegram"});
  assert.deepEqual(invitationRequest("Send a bot link via Telegram or MAX to +70000000001 or +70000000002"),{phone:undefined,channel:undefined});
  assert.equal(invitationRequest("Не отправляй ссылку на бота на +70000000001"),null);
  assert.equal(invitationRequest("Подведи итог разговора"),null);
  assert.ok(invitationRequest("Можно ли получить ссылку на вашего ассистента?"));
  assert.equal(invitationRequest("Пришли ссылку на бот, ИНН 9000000000").phone,undefined);
  const request="Можно ссылку на вашего ассистента в MAX?";
  assert.deepEqual(invitationRequest(request,["Мой телефон: +70000000001"]),{phone:"+70000000001",channel:"max"});
  assert.deepEqual(invitationRequest("8 (000) 000-00-01",[request]),{phone:"+70000000001",channel:"max"});
  assert.equal(invitationRequest(request,["Телефон: +70000000001","+70000000002"]).phone,undefined);
  assert.equal(invitationRequest(request,["Счёт 9000000000"]).phone,undefined);
  assert.equal(invitationRequest("+70000000001",["Не отправляй ссылку на бота"]),null);
});

test("a human request produces a local proposal, only opening it contacts the CRM",async()=>{
  const renderer=[],handlers={},metadata={};
  let hook,entries=[];
  const agent={id:"native-chat",metadata};
  const ref={timeline:{refetch:async()=>({entries}),append:async row=>renderer.push(row)},
    refresh:async()=>({agent}),setMetadata:async changes=>Object.assign(metadata,changes)};
  const ctx={paseo:{agents:{ref:()=>ref}}};
  invitations({handle:(rpc,fn)=>{handlers[rpc.name]=fn;},addHook:(name,fn)=>{assert.equal(name,"agent.turn.after");hook=fn;}});
  const event={agent,turnId:"turn-1",outcome:{kind:"completed"}};
  const item=(type,text,turnId="turn-1")=>({turnId,item:{type,text}});
  const prompt="Отправь ссылку на бота MAX на +70000000001";
  entries=[item("user_message","Здравствуйте"),item("assistant_message",prompt)];
  await hook(event,ctx);
  assert.equal(renderer.length,0);
  entries=[item("user_message",prompt,null),item("assistant_message","Ответ")];
  await hook(event,ctx);
  await hook(event,ctx);
  assert.equal(renderer[0].id,renderer[1].id);
  assert.equal(renderer[0].data.phone,"+70000000001");
  assert.equal(calls.length,0);
  const first=await handlers["invitations.review"]({...renderer[0].data,lang:"en"},ctx);
  assert.match(first.url,/^https:\/\/crm\.test\/paseo\/materials\/\?lang=en#/);
  assert.deepEqual(calls.map(c=>c.path),["invitations/open"]);
  metadata.xcrmAudio=agent.id;
  entries=[item("user_message","Подведи краткий итог разговора. "+prompt),
    item("assistant_message","Внутренний итог.\n**Сообщение клиенту**\nДобрый день! Направляем материалы.")];
  await hook(event,ctx);
  assert.equal(renderer.length,2);
  await handlers["invitations.review"]({kind:"audio",subject:agent.id,lang:"ru"},ctx);
  assert.equal(calls.at(-1).body.draft,"Добрый день! Направляем материалы.");
  const {hash}=await import(station);
  metadata.xcrmLegacyAudio=hash("https://crm.test/station/staff");
  await handlers["invitations.review"]({kind:"audio",subject:agent.id,lang:"ru"},ctx);
  assert.equal(calls.at(-1).body.kind,"chat");
  metadata.xcrmLegacyAudio="other-registration";
  await assert.rejects(handlers["invitations.review"]({kind:"audio",subject:agent.id,lang:"ru"},ctx));
});
