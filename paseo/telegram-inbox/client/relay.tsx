import {useCallback,useEffect,useMemo,useRef,useState} from "react";
import {View} from "react-native";
import {useMutation,useQuery,useQueryClient} from "@tanstack/react-query";
import {useRpc} from "@getpaseo/plugin/client";
import {copyText} from "@getpaseo/plugin/client/ui";
import type {z} from "zod";
import {applyRelayRpc,discardRelayRpc,prepareRelayRpc,relayRpc,saveRelayRpc,stationRelayRpc,type RelaySlot} from "../shared/relay";
import {Box,Button,Copy,Field,Row,Title} from "./controls";
import {pairing,type Pairing} from "./relay-link";
import qrcode from "./qrcode";

function Qr({url}:{url:string}){
  const qr=useMemo(()=>{
    if(!url)return null;
    try {const code=qrcode(0,"M");code.addData(url);code.make();return code;} catch {return null;}
  },[url]);
  const size=qr?.getModuleCount()??0;
  const cell=Math.min(5,Math.max(1,Math.floor(248/(size+8))));
  return qr?<View accessible accessibilityLabel="QR-код подключения к Paseo" style={{alignSelf:"flex-start",padding:4*cell,backgroundColor:"white"}}>
      {Array.from({length:size},(_,y)=>{
        const bars=[];let x=0;
        while(x<size){
          const start=x,dark=qr.isDark(y,x);
          while(x<size&&qr.isDark(y,x)===dark)x++;
          bars.push(<View key={start} style={{width:(x-start)*cell,height:cell,backgroundColor:dark?"black":"white"}}/>);
        }
        return <View key={y} style={{flexDirection:"row"}}>{bars}</View>;
      })}</View>:<Copy>Ссылка слишком длинная для QR.</Copy>;
}
function PairingDetails({value}:{value:Pairing}){
  const [notice,setNotice]=useState("");
  return <><Qr url={value.qrUrl}/><Copy bold>Ссылка для другого ПК</Copy>
    <Field label="Ссылка для подключения" value={value.uri} readOnly/>
    <Row><Button title="Скопировать" onPress={()=>{
      void Promise.resolve().then(()=>copyText(value.uri)).then(()=>setNotice("Ссылка скопирована."),
        ()=>setNotice("Выделите ссылку в поле и скопируйте вручную."));
    }}/>{!!notice&&<Copy muted>{notice}</Copy>}</Row>
    <Copy muted>На другом ПК откройте в Paseo «Добавить хост» и вставьте ссылку. Пароль уже внутри.</Copy></>;
}
function PairCode({domain,slot,close}:{domain:string;slot:RelaySlot;close:()=>void}){
  const [password,setPassword]=useState(""),[pair,setPair]=useState<Pairing|null>(null),[error,setError]=useState(false);
  return <Box><Copy bold>Подключить устройство</Copy>
    {!pair?<><Field label="Пароль этого Paseo" value={password} change={setPassword} secret/>
      <Copy muted>Пароль входит в QR. Откройте сканер в Paseo на телефоне.</Copy>
      <Button title="Показать QR с паролем" disabled={!password} onPress={()=>{
        try {setPair(pairing(domain,slot,password));setPassword("");setError(false);}catch {setError(true);}
      }}/></>:<PairingDetails value={pair}/>}
    {error&&<Copy>Проверьте параметры рабочего места.</Copy>}
    <Button title="Закрыть" onPress={close}/></Box>;
}

type Station=z.infer<typeof stationRelayRpc.output>;
type Preview=z.infer<typeof prepareRelayRpc.output>;
function Setup({slot,station,rotate=false,close,refresh}:{slot:RelaySlot;station:Station;rotate?:boolean;close:()=>void;refresh:()=>void}){
  const prepare=useRpc(prepareRelayRpc),apply=useRpc(applyRelayRpc),discard=useRpc(discardRelayRpc);
  const [plan,setPlan]=useState<Preview|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const [notice,setNotice]=useState(""),[result,setResult]=useState(""),[pair,setPair]=useState<Pairing|null>(null);
  const active=useRef(true),working=useRef(false),startedRotation=useRef(false),initialRevision=useRef(slot.revision);
  const draftTicket=useRef(""),discardRef=useRef(discard);
  discardRef.current=discard;
  useEffect(()=>{active.current=true;return ()=>{
    active.current=false;
    if(draftTicket.current)void discardRef.current({ticket:draftTicket.current}).catch(()=>{});
  };},[]);
  async function run(operation:()=>Promise<void>){
    if(working.current)return;
    working.current=true;setBusy(true);setError("");setNotice("");
    try {await operation();}catch(e){if(active.current)setError(e instanceof Error?e.message:"Не удалось настроить ПК.");}
    finally{working.current=false;if(active.current)setBusy(false);}
  }
  function preview(replacePassword:boolean){void run(async()=>{
    const data=await prepare({port:slot.port,revision:slot.revision,replacePassword,boundOnly:rotate});
    if(!active.current){void discard({ticket:data.ticket}).catch(()=>{});return;}
    draftTicket.current=data.ticket;setPlan(data);setPair(data.password?pairing(data.domain,data.slot,data.password):null);
  });}
  useEffect(()=>{
    if(rotate&&!startedRotation.current){startedRotation.current=true;preview(true);}
  },[rotate]);
  function connect(){if(plan)void run(async()=>{
    const response=await apply({ticket:plan.ticket});
    draftTicket.current="";
    if(active.current){
      setPlan(null);
      setResult(response.restarting?"Paseo перезапускается. Подключайте телефон, когда у порта появится соединение.":"ПК подключён.");
      refresh();
    }
  });}
  function copy(value:string,done:string){
    void Promise.resolve().then(()=>copyText(value)).then(()=>{if(active.current)setNotice(done);},
      ()=>{if(active.current)setNotice("Копирование недоступно. Сохраните пароль выделением текста.");});
  }
  const online=slot.enabled&&slot.revision>initialRevision.current&&(slot.connections??0)>0;
  return <Box><Copy bold>{station.name} · порт {slot.port}</Copy>
    {result?<><Copy>{online?"ПК подключён. Можно сканировать QR на телефоне.":result}</Copy>{pair&&<PairingDetails value={pair}/>}</>:plan?<>{plan.password?<><Copy>Сохраните этот пароль. Он показывается один раз.</Copy>
      <Copy bold>{plan.password}</Copy><Row>
        <Button title="Скопировать пароль" disabled={busy} onPress={()=>copy(plan.password!,"Пароль скопирован.")}/>
      </Row>{!!notice&&<Copy muted>{notice}</Copy>}
      {station.hasPassword&&<Copy>После смены пароля прежний QR перестанет работать. Чтобы снова подключить телефон, отсканируйте новый QR.</Copy>}
      </>:<Copy>Будет использован действующий пароль этого ПК.</Copy>}
      <Copy muted>При перезапуске Paseo ненадолго прервёт соединение.</Copy>
      <Button primary title={busy?"Применяем…":plan.password&&station.hasPassword?"Сменить пароль и перезапустить":"Подключить и перезапустить"} disabled={busy} onPress={connect}/>
      {pair&&<><Copy muted>QR и ссылка заработают после подключения ПК.</Copy><PairingDetails value={pair}/></>}
    </>:rotate?<>{busy?<Copy muted>Готовим новый пароль…</Copy>:<Button title="Повторить" onPress={()=>preview(true)}/>}</>:<><Copy muted>Плагин настроит защищённый доступ к этому рабочему месту.</Copy>
      <Button primary title={station.hasPassword?"Использовать текущий пароль":"Создать пароль"} disabled={busy} onPress={()=>preview(false)}/>
      {station.hasPassword&&<Button title="Задать новый пароль" disabled={busy} onPress={()=>preview(true)}/>}</>}
    {!!error&&<Copy>{error}</Copy>}
    <Button title={result?"Закрыть":"Отмена"} disabled={busy} onPress={close}/></Box>;
}

function useRelayInfo(scope:string,enabled:boolean){
  const get=useRpc(relayRpc),local=useRpc(stationRelayRpc);
  const key=[scope,"relay"];
  const query=useQuery({queryKey:key,queryFn:()=>get({}),enabled,refetchInterval:enabled?10000:false,retry:false});
  const identity=useQuery({queryKey:[scope,"relay-local"],queryFn:()=>local({}),enabled,retry:false,
    refetchInterval:q=>enabled&&q.state.data?.pendingPort?8000:false});
  const station=identity.data;
  const own=station&&query.data?.slots.find(s=>s.server_id===station.server_id && s.public_key===station.public_key);
  const refresh=()=>{void query.refetch();void identity.refetch();};
  return {query,identity,station,own,refresh,key};
}

export function WorkstationPassword({scope}:{scope:string}){
  const {station,own,refresh}=useRelayInfo(scope,true);
  const [port,setPort]=useState(0);
  const close=useCallback(()=>setPort(0),[]);
  if(!own||!station)return null;
  if(port===own.port)return <Setup slot={own} station={station} rotate close={close} refresh={refresh}/>;
  return own.enabled?<Button title="Пересоздать пароль Paseo" onPress={()=>setPort(own.port)}/>:null;
}

export function RelaySettings({scope}:{scope:string}){
  const [open,setOpen]=useState(false),[draft,edit]=useState<RelaySlot|null>(null),[code,show]=useState<RelaySlot|null>(null);
  const [mode,setMode]=useState<"choose"|"auto"|"manual"|"rotate">("choose");
  const closeCode=useCallback(()=>show(null),[]);
  const closeSetup=useCallback(()=>{edit(null);setMode("choose");},[]);
  const save=useRpc(saveRelayRpc),cache=useQueryClient();
  const {key,query,identity,station,own:ownSlot,refresh}=useRelayInfo(scope,open);
  const written=useMutation({mutationFn:save,retry:false,onSuccess:result=>{cache.setQueryData(key,result);edit(null);},
    onError:()=>{void query.refetch();}});
  const [consent,setConsent]=useState(false);
  const info=query.data;
  function start(slot:RelaySlot){written.reset();edit({...slot});show(null);setConsent(slot.enabled);setMode("choose");}
  function submit(slot:RelaySlot){
    const {port,revision,label,server_id,public_key,enabled}=slot;
    written.mutate({port,revision,label,server_id,public_key,enabled});
  }
  return <Box><Row><Title>Paseo Relay</Title><Button title={open?"Свернуть":"Управление"} onPress={()=>{setOpen(!open);show(null);edit(null);}}/></Row>
    {open&&<>{query.isError&&<Button title="Повторить загрузку" onPress={()=>void query.refetch()}/>}
      {info?<><Copy muted>{info.synchronized?(info.slots.every(s=>s.ready)?"Релей доступен":"Релей ожидает запуска"):"Нет связи со шлюзом. Настройки ожидают применения."}</Copy>
        {info.slots.map(slot=><Box key={slot.port}><Copy bold>{slot.label||"Свободный порт"} · {slot.port}{slot.port===ownSlot?.port?" · Этот ПК":""}</Copy>
          <Copy muted>{info.domain}:{slot.port} · {slot.enabled?"Включён":"Выключен"}{slot.connections!==null?" · Соединений "+slot.connections:""}</Copy>
          {station?.pendingPort===slot.port&&<Copy muted>{station.issue||"Ожидаем перезапуска и проверки пароля на рабочем месте."}</Copy>}
          {draft?.port===slot.port?(mode==="auto"||mode==="rotate")&&station?<Setup key={slot.port} slot={slot} station={station} rotate={mode==="rotate"} close={closeSetup}
            refresh={refresh}/>:mode==="choose"?<>
            {station?ownSlot&&ownSlot.port!==slot.port?<Copy>Этот ПК уже привязан к порту {ownSlot.port}. Откройте плагин на ПК, который хотите подключить.</Copy>:
              (!slot.server_id||slot.port===ownSlot?.port)&&<Button primary title="Настроить этот ПК" onPress={()=>setMode("auto")}/>:identity.isError?
              <Button title="Повторить проверку этого ПК" onPress={()=>void identity.refetch()}/>:<Copy muted>Проверяем рабочее место…</Copy>}
            <Row><Button title="Настроить вручную" onPress={()=>setMode("manual")}/><Button title="Отмена" onPress={closeSetup}/></Row>
          </>:<><Field label="Название рабочего места" value={draft.label} change={label=>edit({...draft,label})}/>
            <Field label="ID сервера Paseo" value={draft.server_id} change={server_id=>{edit({...draft,server_id});setConsent(false);}}/>
            <Field label="Открытый ключ рабочего места (Base64)" value={draft.public_key} change={public_key=>{edit({...draft,public_key});setConsent(false);}}/>
            <Button title={consent?"✓ Пароль на рабочем месте включён":"Подтвердить, что на рабочем месте включён пароль"} onPress={()=>setConsent(!consent)}/>
            <Row><Button title="Сохранить и включить" primary disabled={written.isPending||!consent||!draft.server_id||!draft.public_key}
              onPress={()=>submit({...draft,enabled:true})}/><Button title="Отмена" onPress={()=>edit(null)}/></Row>
          </>:<Row><Button title={slot.server_id?"Настроить":"Привязать"} onPress={()=>start(slot)}/>
            {slot.enabled&&<><Button title="QR с паролем" onPress={()=>{edit(null);show(code?.port===slot.port?null:{...slot});}}/>
              {slot.port===ownSlot?.port&&<Button title="Пересоздать пароль" disabled={written.isPending} onPress={()=>{
                start(slot);setMode("rotate");
              }}/>}
              <Button title="Отключить" disabled={written.isPending} onPress={()=>submit({...slot,enabled:false})}/></>}
            {!slot.enabled&&slot.server_id&&<Button title="Освободить" disabled={written.isPending} onPress={()=>submit({...slot,label:"",server_id:"",public_key:""})}/>}
          </Row>}
          {code?.port===slot.port&&<>{code.revision!==slot.revision&&<Copy>Настройки порта изменились. Проверьте ссылку перед подключением.</Copy>}
            <PairCode key={code.port} domain={info.domain} slot={code} close={closeCode}/></>}
        </Box>)}</>:query.isPending&&<Copy muted>Проверяем релей…</Copy>}
      {written.isError&&<Copy>{written.error.message}</Copy>}</>}</Box>;
}
