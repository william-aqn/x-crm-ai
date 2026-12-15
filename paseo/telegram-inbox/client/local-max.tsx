import {useEffect,useRef,useState} from "react";
import {Image} from "react-native";
import {useRpc} from "@getpaseo/plugin/client";
import {localMaxRpc,type MaxView} from "../shared/local-max";
import {Box,Button,Confirm,Copy,Field,Row,Title} from "./controls";
import {useOfficeI18n} from "./i18n";

export function LocalMax() {
  const {tr}=useOfficeI18n();
  const [open,setOpen]=useState(false);
  return <Box><Title>{tr("localMax.title")}</Title>
    {open?<MaxForm close={()=>setOpen(false)}/>:<Row><Button title={tr("localMax.manage")} onPress={()=>setOpen(true)}/></Row>}
  </Box>;
}

function MaxForm({close}:{close:()=>void}) {
  const {tr}=useOfficeI18n();
  const rpc=useRpc(localMaxRpc);
  const [view,setView]=useState<MaxView>();
  const [chats,setChats]=useState<string>();
  const [password,setPassword]=useState("");
  const [error,setError]=useState(false);
  const [busy,setBusy]=useState(false);
  const sequence=useRef(0);
  const current=useRef(rpc);
  current.current=rpc;
  // Codes and passwords stay in this mounted screen. Do not retain them in query or mutation caches.
  useEffect(()=>{
    let closed=false;
    let timer:ReturnType<typeof setTimeout>;
    async function refresh() {
      const n=sequence.current;
      try {
        let state=await current.current({action:"status"});
        if(!closed&&n===sequence.current&&state.attempt?.phase==="qr")
          state=await current.current({action:"challenge",attempt:state.attempt.id});
        if(!closed&&n===sequence.current) {
          setView(state);
          if(state.attempt?.phase!=="password")setPassword("");
        }
      } catch {
        if(!closed&&n===sequence.current){setError(true);setView(undefined);}
      }
      if(!closed)timer=setTimeout(refresh,2000);
    }
    void refresh();
    return ()=>{closed=true;clearTimeout(timer);};
  },[]);
  async function send(input:Parameters<typeof rpc>[0]) {
    if(busy)return;
    ++sequence.current;
    setBusy(true);setError(false);setPassword("");
    try {setView(await rpc(input));}
    catch {setError(true);}
    finally {++sequence.current;setBusy(false);}
  }
  const attempt=view?.attempt;
  const phase=attempt?.phase;
  const active=phase&&["starting","qr","password","checking","activating"].includes(phase);
  const list=(chats??view?.chats.join(", ")??"").split(/[\s,;]+/).filter(Boolean);
  const valid=list.length<=256&&list.every(v=>/^-?[1-9][0-9]{0,18}$/.test(v));
  return <>
    <Copy muted>{tr("localMax.help")}</Copy>
    {error&&<Copy>{tr("localMax.failure")}</Copy>}
    {!view&&!error&&<Copy>{tr("common.loading")}</Copy>}
    {view&&<>
      <Copy bold>{tr(view.here?view.online?"localMax.online":"localMax.offline":view.configured?"localMax.other":"localMax.empty")}</Copy>
      {view.configured&&<Copy>{tr(view.guest?"localMax.guest":"localMax.manual")}</Copy>}
      {view.service==="error"&&<Copy>{tr("localMax.dockerError")}</Copy>}
      {view.service==="building"&&<Copy>{tr("localMax.building")}</Copy>}
      {(view.service==="idle"||view.service==="error")&&<Row><Button title={tr("localMax.prepare")} primary disabled={busy}
        onPress={()=>void send({action:"prepare"})}/></Row>}
      {view.service==="ready"&&<>
        {attempt&&active?<>
          {phase==="qr"?<>
            <Copy>{tr("localMax.scan")}</Copy>
            {view.qr&&<Image accessibilityLabel={tr("localMax.scan")} source={{uri:"data:image/png;base64,"+view.qr}}
              resizeMode="contain" style={{width:240,height:240,maxWidth:"100%",alignSelf:"center"}}/>}
          </>:phase==="password"?<>
            {attempt.issue==="invalid_password"&&<Copy>{tr("localMax.invalidPassword")}</Copy>}
            <Field label={tr("localMax.password")} secret value={password} change={setPassword}/>
            <Row><Button title={tr("common.confirm")} primary disabled={busy||!password||password.length>256}
              onPress={()=>void send({action:"password",attempt:attempt.id,value:password})}/></Row>
          </>:<Copy>{tr("localMax.connecting")}</Copy>}
          {phase!=="activating"&&<Row><Button title={tr("common.cancel")} disabled={busy}
            onPress={()=>void send({action:"cancel",attempt:attempt.id})}/></Row>}
        </>:<>
          {(phase==="expired"||phase==="failed")&&<Copy>{tr(phase==="expired"?"localMax.expired":"localMax.failure")}</Copy>}
          {view.saved&&!view.connected&&<Copy>{tr("localMax.connecting")}</Copy>}
          {view.connected&&!view.here&&!busy&&<Confirm primary label={tr("localMax.attach")} confirmLabel={tr("localMax.replace")}
            run={()=>void send({action:"attach",revision:view.revision})}/>}
          <Copy muted>{tr("localMax.chats")}</Copy>
          <Field label={tr("localMax.ids")} value={chats??view.chats.join(", ")} change={setChats}/>
          {!valid&&<Copy>{tr("localMax.invalid")}</Copy>}
          <Row><Button primary title={tr("localMax.login")} disabled={busy||!valid}
            onPress={()=>void send({action:"start",revision:view.revision,chats:list})}/></Row>
          {view.saved&&!busy&&<Confirm destructive label={tr("localMax.disconnect")} confirmLabel={tr("localMax.delete")}
            run={()=>void send({action:"disconnect",revision:view.revision})}/>}
        </>}
      </>}
    </>}
    <Row><Button title={tr("localMax.close")} onPress={close}/></Row>
  </>;
}
