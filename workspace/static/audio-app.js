"use strict";
const el = id => document.getElementById(id);
const messages = {format:"Этот формат не поддерживается.",size:"Нужен непустой файл до 128 МиБ.",
  pair_required:"Подключите телефон через настройки рабочего места в Paseo.",pair_invalid:"Ссылка истекла. Откройте новую ссылку из Paseo.",
  busy:"Идёт другая загрузка. Попробуйте ещё раз.",queue_full:"Очередь заполнена. Дождитесь обработки записей.",
  storage:"Телефону не удалось сохранить запись. Выберите файл вручную.",one_file:"Выберите одну запись.",
  offline:"Связь с XCRM прервалась. Можно повторить отправку.",missing:"Срок хранения задания истёк.",
  recognizer_missing:"На рабочем месте требуется uv для запуска GigaAM.",
  model_unavailable:"Не удалось запустить GigaAM. Проверьте доступ рабочего места к пакетам и весам модели.",
  decode_failed:"Не удалось прочитать звуковую дорожку.",too_long:"Запись превышает два часа.",no_speech:"Речь не обнаружена.",
  chat_failed:"Рабочее место не смогло создать чат. Проверьте Paseo и подключение Codex."};
const query = new URLSearchParams(location.search);
let draft, connected=false, sending=false, polling=false;
let jobs=JSON.parse(localStorage.getItem("audio.jobs")||"[]");
const notice=code=>{el("message").textContent=messages[code]||code;};
function showPair(){connected=false;localStorage.removeItem("audio.station");el("pairing").hidden=false;el("station").textContent=messages.pair_required;enable();}
function enable(){el("send").disabled=!draft||!connected||sending;}
async function api(path,options={}) {
  const headers=new Headers(options.headers);
  const token=localStorage.getItem("audio.phone");
  if(token)headers.set("Authorization","Bearer "+token);
  let response;
  try {response=await fetch("./"+path,{...options,headers,cache:"no-store",redirect:"error",credentials:"omit"});}
  catch {throw Error("offline");}
  const body=await response.json().catch(()=>({}));
  if(!response.ok){if(response.status===401)showPair();throw Error(messages[body.detail]?body.detail:"offline");}
  return body;
}
function setStation(info) {
  connected=true;el("pairing").hidden=true;
  localStorage.setItem("audio.station",JSON.stringify({name:info.name,mode:info.mode}));
  el("station").textContent=info.name+" · "+(info.mode==="local"?"Распознавание GigaAM v4":"Оригинал вложением в чат");
  enable();
}
async function loadStation(){
  try {setStation(await api("phone/status"));}
  catch(e){
    const cached=localStorage.getItem("audio.station");
    if(e.message==="offline"&&cached)setStation(JSON.parse(cached));
    else showPair();
    notice(e.message);
  }
}
async function pair(value){
  const code=value.trim().split("#").pop();
  if(!/^[a-f0-9]{32}$/.test(code))throw Error("pair_invalid");
  const secret=Array.from(crypto.getRandomValues(new Uint8Array(32)),n=>n.toString(16).padStart(2,"0")).join("");
  // Keep the new credential if the server accepts the exchange but its response is lost.
  const previous=localStorage.getItem("audio.phone");
  localStorage.setItem("audio.phone",secret);
  try {
    const state=await api("pair",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({code,secret})});
    jobs=[];localStorage.removeItem("audio.jobs");el("pair").value="";setStation(state);notice("");
  } catch(e) {
    if(e.message!=="offline" && previous)localStorage.setItem("audio.phone",previous);
    throw e;
  }
}
function renderJobs(){
  const list=el("jobs"); list.replaceChildren();el("recent").hidden=!jobs.length;
  for(const item of jobs){
    const li=document.createElement("li"),name=document.createElement("strong"),status=document.createElement("small");
    name.textContent=item.name;li.append(name,status);
    status.textContent=({queued:"В очереди на рабочем месте",processing:"Обрабатывается на ПК",chat:"Чат создан",failed:messages[item.error]||"Ошибка",expired:messages.missing})[item.state];
    if(item.state==="chat" && /^[A-Za-z0-9_-]{1,128}$/.test(item.server) && item.agent===item.id){
      const a=document.createElement("a");a.className="action";a.href="paseo://h/"+item.server+"/agent/"+item.id;a.textContent="Открыть чат в Paseo";li.append(a);
    }else if(item.state==="failed"){
      const b=document.createElement("button");b.textContent="Повторить";b.onclick=async()=>{b.disabled=true;try{Object.assign(item,await api("jobs/"+item.id+"/retry",{method:"POST"}));saveJobs();}catch(e){notice(e.message);b.disabled=false;}};li.append(b);
    }
    list.append(li);
  }
}
function saveJobs(){localStorage.setItem("audio.jobs",JSON.stringify(jobs));renderJobs();}
async function refresh(){
  if(!connected || polling || document.hidden)return;
  polling=true;
  try {
    for (const item of jobs.filter(j=>["queued","processing"].includes(j.state))){
      try {Object.assign(item,await api("jobs/"+item.id));}
      catch(e){if(e.message==="missing")item.state="expired";else break;}
    }
    saveJobs();
  } finally {polling=false;}
}
async function select(id){
  draft=await audioDrafts.get(id);
  el("selection").textContent=draft?draft.file.name:"";el("selection").hidden=!draft;
  enable();
}
el("connect").onclick=()=>pair(el("pair").value).catch(e=>notice(e.message));
el("file").onchange=async()=>{
  const file=el("file").files[0];if(!file)return;
  try{const id=await audioDrafts.save(file);if(draft)await audioDrafts.remove(draft.id);history.replaceState(null,"","?draft="+id);await select(id);notice("");}
  catch(e){notice(messages[e.message]?e.message:"storage");}
};
el("send").onclick=async()=>{
  if(!draft||sending)return;
  const current=draft;sending=true;el("file").disabled=true;enable();notice("Отправляем запись…");
  try {
    const row=await api("uploads/"+current.id,{method:"PUT",body:current.file,headers:{"X-Audio-Format":audioDrafts.format(current.file),"X-Audio-Name":encodeURIComponent(Array.from(current.file.name).slice(0,100).join(""))}});
    jobs=[{...row,name:current.file.name},...jobs.filter(j=>j.id!==row.id)].slice(0,20);saveJobs();
    await audioDrafts.remove(current.id);draft=null;el("selection").hidden=true;el("file").value="";history.replaceState(null,"","./");notice("Запись принята. Эту страницу можно закрыть.");
  }catch(e){notice(e.message);}finally{sending=false;el("file").disabled=false;enable();}
};
(async()=>{
  renderJobs();
  if("serviceWorker" in navigator)await navigator.serviceWorker.register("./sw.js").catch(()=>notice("Установка обработчика «Поделиться» не удалась. Доступен выбор файла."));
  await audioDrafts.prune().catch(()=>{});
  if(query.get("draft"))await select(query.get("draft"));
  if(query.get("error"))notice(messages[query.get("error")]||messages.storage);
  const code=location.hash.slice(1);
  if(code){history.replaceState(null,"",location.pathname+location.search);try{await pair(code);}catch(e){showPair();notice(e.message);}}
  else if(localStorage.getItem("audio.phone"))await loadStation();
  else showPair();
  await refresh();
})().catch(()=>notice("storage"));
setInterval(refresh,5000);
document.addEventListener("visibilitychange",refresh);
window.addEventListener("online",async()=>{
  if(localStorage.getItem("audio.phone")){await loadStation();if(connected){notice("");await refresh();}}
});
