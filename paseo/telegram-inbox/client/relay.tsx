import {useCallback,useEffect,useMemo,useState} from "react";
import {AppState,View} from "react-native";
import {useMutation,useQuery,useQueryClient} from "@tanstack/react-query";
import {useRpc} from "@getpaseo/plugin/client";
import {relayRpc,saveRelayRpc,stationRelayRpc,type RelaySlot} from "../shared/relay";
import {Box,Button,Copy,Field,Row,Title} from "./controls";
import {link} from "./relay-link";
import qrcode from "./qrcode";

function PairCode({domain,slot,close}:{domain:string;slot:RelaySlot;close:()=>void}){
  const [password,setPassword]=useState(""),[url,setUrl]=useState(""),[error,setError]=useState(false);
  useEffect(()=>{
    const timer=setTimeout(close,120000);
    const subscription=AppState?.addEventListener?.("change",state=>{if(state!=="active")close();});
    return ()=>{clearTimeout(timer);subscription?.remove();};
  },[close]);
  const qr=useMemo(()=>{
    if(!url)return null;
    try {const code=qrcode(0,"M");code.addData(url);code.make();return code;} catch {return null;}
  },[url]);
  const size=qr?.getModuleCount()??0;
  const cell=Math.min(5,Math.max(1,Math.floor(248/(size+8))));
  return <Box><Copy bold>Подключить устройство</Copy>
    {!url?<><Field label="Пароль этого Paseo" value={password} change={setPassword} secret/>
      <Copy muted>Пароль входит в QR. Откройте сканер в Paseo на телефоне.</Copy>
      <Button title="Показать QR с паролем" disabled={!password} onPress={()=>{
        try {setUrl(link(domain,slot,password));setPassword("");}catch {setError(true);}
      }}/></>:qr?<View accessible accessibilityLabel="QR-код подключения к Paseo" style={{alignSelf:"flex-start",padding:4*cell,backgroundColor:"white"}}>
      {Array.from({length:size},(_,y)=>{
        const bars=[];let x=0;
        while(x<size){
          const start=x,dark=qr.isDark(y,x);
          while(x<size&&qr.isDark(y,x)===dark)x++;
          bars.push(<View key={start} style={{width:(x-start)*cell,height:cell,backgroundColor:dark?"black":"white"}}/>);
        }
        return <View key={y} style={{flexDirection:"row"}}>{bars}</View>;
      })}</View>:<Copy>Ссылка слишком длинная для QR.</Copy>}
    {error&&<Copy>Проверьте параметры рабочего места.</Copy>}
    <Button title="Закрыть" onPress={close}/></Box>;
}

export function RelaySettings({scope}:{scope:string}){
  const [open,setOpen]=useState(false),[draft,edit]=useState<RelaySlot|null>(null),[code,show]=useState(0);
  const closeCode=useCallback(()=>show(0),[]);
  const get=useRpc(relayRpc),save=useRpc(saveRelayRpc),local=useRpc(stationRelayRpc),cache=useQueryClient();
  const key=[scope,"relay"];
  const query=useQuery({queryKey:key,queryFn:()=>get({}),enabled:open,refetchInterval:open?10000:false,retry:false});
  const identity=useQuery({queryKey:[scope,"relay-local"],queryFn:()=>local({}),enabled:open&&!!draft,retry:false});
  const written=useMutation({mutationFn:save,retry:false,onSuccess:result=>{cache.setQueryData(key,result);edit(null);show(0);},
    onError:()=>{void query.refetch();}});
  const [consent,setConsent]=useState(false);
  const info=query.data;
  function start(slot:RelaySlot){written.reset();edit({...slot});show(0);setConsent(slot.enabled);}
  function submit(slot:RelaySlot){
    const {port,revision,label,server_id,public_key,enabled}=slot;
    written.mutate({port,revision,label,server_id,public_key,enabled});
  }
  return <Box><Row><Title>Paseo Relay</Title><Button title={open?"Свернуть":"Управление"} onPress={()=>{setOpen(!open);show(0);edit(null);}}/></Row>
    {open&&<>{query.isError&&<Button title="Повторить загрузку" onPress={()=>void query.refetch()}/>}
      {info?<><Copy muted>{info.synchronized?(info.slots.every(s=>s.ready)?"Релей доступен":"Релей ожидает запуска"):"Нет связи со шлюзом. Настройки ожидают применения."}</Copy>
        {info.slots.map(slot=><Box key={slot.port}><Copy bold>{slot.label||"Свободный порт"} · {slot.port}</Copy>
          <Copy muted>{info.domain}:{slot.port} · {slot.enabled?"Включён":"Выключен"}{slot.connections!==null?" · Соединений "+slot.connections:""}</Copy>
          {draft?.port===slot.port?<><Field label="Название рабочего места" value={draft.label} change={label=>edit({...draft,label})}/>
            <Button title="Подставить этот ПК" disabled={!identity.data?.hasPassword} onPress={()=>{
              if(identity.data){const {name,server_id,public_key}=identity.data;edit({...draft,label:draft.label||name,server_id,public_key});setConsent(false);}
            }}/>
            {identity.data&&!identity.data.hasPassword&&<Copy muted>Для этого ПК сначала задайте пароль командой paseo daemon set-password и перезапустите Paseo.</Copy>}
            <Field label="ID сервера Paseo" value={draft.server_id} change={server_id=>{edit({...draft,server_id});setConsent(false);}}/>
            <Field label="Открытый ключ рабочего места (Base64)" value={draft.public_key} change={public_key=>{edit({...draft,public_key});setConsent(false);}}/>
            <Button title={consent?"✓ Пароль на рабочем месте включён":"Подтвердить, что на рабочем месте включён пароль"} onPress={()=>setConsent(!consent)}/>
            <Row><Button title="Сохранить и включить" primary disabled={written.isPending||!consent||!draft.server_id||!draft.public_key}
              onPress={()=>submit({...draft,enabled:true})}/><Button title="Отмена" onPress={()=>edit(null)}/></Row>
          </>:<Row><Button title={slot.server_id?"Настроить":"Привязать"} onPress={()=>start(slot)}/>
            {slot.enabled&&<><Button title="QR с паролем" onPress={()=>{edit(null);show(code===slot.port?0:slot.port);}}/>
              <Button title="Отключить" disabled={written.isPending} onPress={()=>submit({...slot,enabled:false})}/></>}
            {!slot.enabled&&slot.server_id&&<Button title="Освободить" disabled={written.isPending} onPress={()=>submit({...slot,label:"",server_id:"",public_key:""})}/>}
          </Row>}
          {code===slot.port&&slot.enabled&&<PairCode key={slot.revision} domain={info.domain} slot={slot} close={closeCode}/>}
        </Box>)}</>:query.isPending&&<Copy muted>Проверяем релей…</Copy>}
      {written.isError&&<Copy>{written.error.message}</Copy>}</>}</Box>;
}
