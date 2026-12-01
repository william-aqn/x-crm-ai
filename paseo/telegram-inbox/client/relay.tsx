import {useOfficeI18n} from "./i18n";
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
  const {tr}=useOfficeI18n();
  const qr=useMemo(()=>{
    if(!url)return null;
    try {const code=qrcode(0,"M");code.addData(url);code.make();return code;} catch {return null;}
  },[url]);
  const size=qr?.getModuleCount()??0;
  const cell=Math.min(5,Math.max(1,Math.floor(248/(size+8))));
  return qr?<View accessible accessibilityLabel={tr("relay.qrLabel")} style={{alignSelf:"flex-start",padding:4*cell,backgroundColor:"white"}}>
      {Array.from({length:size},(_,y)=>{
        const bars=[];let x=0;
        while(x<size){
          const start=x,dark=qr.isDark(y,x);
          while(x<size&&qr.isDark(y,x)===dark)x++;
          bars.push(<View key={start} style={{width:(x-start)*cell,height:cell,backgroundColor:dark?"black":"white"}}/>);
        }
        return <View key={y} style={{flexDirection:"row"}}>{bars}</View>;
      })}</View>:<Copy>{tr("relay.linkTooLong")}</Copy>;
}
function PairingDetails({value}:{value:Pairing}){
  const {tr, statusText}=useOfficeI18n();
  const [notice,setNotice]=useState("");
  return <><Qr url={value.qrUrl}/><Copy bold>{tr("relay.linkForComputer")}</Copy>
    <Field label={tr("relay.connectionLink")} value={value.uri} readOnly/>
    <Row><Button title={tr("common.copy")} onPress={()=>{
      void Promise.resolve().then(()=>copyText(value.uri)).then(()=>setNotice("relay.linkCopied"),
        ()=>setNotice("relay.copyManually"));
    }}/>{!!notice&&<Copy muted>{statusText(notice)}</Copy>}</Row>
    <Copy muted>{tr("relay.pasteInstructions")}</Copy></>;
}
function PairCode({domain,slot,close}:{domain:string;slot:RelaySlot;close:()=>void}){
  const {tr}=useOfficeI18n();
  const [password,setPassword]=useState(""),[pair,setPair]=useState<Pairing|null>(null),[error,setError]=useState(false);
  return <Box><Copy bold>{tr("relay.pairDevice")}</Copy>
    {!pair?<><Field label={tr("relay.password")} value={password} change={setPassword} secret/>
      <Copy muted>{tr("relay.scanInstructions")}</Copy>
      <Button title={tr("relay.showQr")} disabled={!password} onPress={()=>{
        try {setPair(pairing(domain,slot,password));setPassword("");setError(false);}catch {setError(true);}
      }}/></>:<PairingDetails value={pair}/>}
    {error&&<Copy>{tr("relay.checkStation")}</Copy>}
    <Button title={tr("common.close")} onPress={close}/></Box>;
}

type Station=z.infer<typeof stationRelayRpc.output>;
type Preview=z.infer<typeof prepareRelayRpc.output>;
function Setup({slot,station,rotate=false,close,refresh}:{slot:RelaySlot;station:Station;rotate?:boolean;close:()=>void;refresh:()=>void}){
  const {tr, statusText}=useOfficeI18n();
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
    try {await operation();}catch(e){if(active.current)setError(e instanceof Error?e.message:"relay.setupFailed");}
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
      setResult(response.restarting?"relay.restarting":"relay.connected");
      refresh();
    }
  });}
  function copy(value:string,done:string){
    void Promise.resolve().then(()=>copyText(value)).then(()=>{if(active.current)setNotice(done);},
      ()=>{if(active.current)setNotice("relay.manualPasswordCopy");});
  }
  const online=slot.enabled&&slot.revision>initialRevision.current&&(slot.connections??0)>0;
  return <Box><Copy bold>{tr("relay.port",{name:station.name,port:slot.port})}</Copy>
    {result?<><Copy>{online?tr("relay.readyToScan"):statusText(result)}</Copy>{pair&&<PairingDetails value={pair}/>}</>:plan?<>{plan.password?<><Copy>{tr("relay.savePassword")}</Copy>
      <Copy bold>{plan.password}</Copy><Row>
        <Button title={tr("relay.copyPassword")} disabled={busy} onPress={()=>copy(plan.password!,"relay.passwordCopied")}/>
      </Row>{!!notice&&<Copy muted>{statusText(notice)}</Copy>}
      {station.hasPassword&&<Copy>{tr("relay.rotationWarning")}</Copy>}
      </>:<Copy>{tr("relay.keepPasswordNotice")}</Copy>}
      <Copy muted>{tr("relay.restartNotice")}</Copy>
      <Button primary title={busy?tr("relay.applying"):plan.password&&station.hasPassword?tr("relay.changeAndRestart"):tr("relay.connectAndRestart")} disabled={busy} onPress={connect}/>
      {pair&&<><Copy muted>{tr("relay.pendingPairing")}</Copy><PairingDetails value={pair}/></>}
    </>:rotate?<>{busy?<Copy muted>{tr("relay.preparingPassword")}</Copy>:<Button title={tr("common.retry")} onPress={()=>preview(true)}/>}</>:<><Copy muted>{tr("relay.setupNotice")}</Copy>
      <Button primary title={station.hasPassword?tr("relay.usePassword"):tr("relay.createPassword")} disabled={busy} onPress={()=>preview(false)}/>
      {station.hasPassword&&<Button title={tr("relay.newPassword")} disabled={busy} onPress={()=>preview(true)}/>}</>}
    {!!error&&<Copy>{statusText(error)}</Copy>}
    <Button title={result?tr("common.close"):tr("common.cancel")} disabled={busy} onPress={close}/></Box>;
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
  const {tr}=useOfficeI18n();
  const {station,own,refresh}=useRelayInfo(scope,true);
  const [port,setPort]=useState(0);
  const close=useCallback(()=>setPort(0),[]);
  if(!own||!station)return null;
  if(port===own.port)return <Setup slot={own} station={station} rotate close={close} refresh={refresh}/>;
  return own.enabled?<Button title={tr("relay.rotatePaseoPassword")} onPress={()=>setPort(own.port)}/>:null;
}

export function RelaySettings({scope}:{scope:string}){
  const {tr, statusText}=useOfficeI18n();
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
  return <Box><Row><Title>Paseo Relay</Title><Button title={open?tr("common.collapse"):tr("relay.manage")} onPress={()=>{setOpen(!open);show(null);edit(null);}}/></Row>
    {open&&<>{query.isError&&<Button title={tr("common.retryLoad")} onPress={()=>void query.refetch()}/>}
      {info?<><Copy muted>{info.synchronized?(info.slots.every(s=>s.ready)?tr("relay.available"):tr("relay.starting")):tr("relay.gatewayOffline")}</Copy>
        {info.slots.map(slot=><Box key={slot.port}><Copy bold>{slot.label||tr("relay.freePort")} · {slot.port}{slot.port===ownSlot?.port?tr("relay.thisComputer"):""}</Copy>
          <Copy muted>{info.domain}:{slot.port} · {slot.enabled?tr("relay.enabled"):tr("relay.disabled")}{slot.connections!==null?" · "+tr("relay.connections",{count:slot.connections}):""}</Copy>
          {station?.pendingPort===slot.port&&<Copy muted>{statusText(station.issue)||tr("relay.awaitingRestart")}</Copy>}
          {draft?.port===slot.port?(mode==="auto"||mode==="rotate")&&station?<Setup key={slot.port} slot={slot} station={station} rotate={mode==="rotate"} close={closeSetup}
            refresh={refresh}/>:mode==="choose"?<>
            {station?ownSlot&&ownSlot.port!==slot.port?<Copy>{tr("relay.boundToPort",{port:ownSlot.port})}</Copy>:
              (!slot.server_id||slot.port===ownSlot?.port)&&<Button primary title={tr("relay.setupComputer")} onPress={()=>setMode("auto")}/>:identity.isError?
              <Button title={tr("relay.recheckComputer")} onPress={()=>void identity.refetch()}/>:<Copy muted>{tr("relay.checkingStation")}</Copy>}
            <Row><Button title={tr("relay.manualSetup")} onPress={()=>setMode("manual")}/><Button title={tr("common.cancel")} onPress={closeSetup}/></Row>
          </>:<><Field label={tr("relay.stationName")} value={draft.label} change={label=>edit({...draft,label})}/>
            <Field label={tr("relay.serverId")} value={draft.server_id} change={server_id=>{edit({...draft,server_id});setConsent(false);}}/>
            <Field label={tr("relay.publicKey")} value={draft.public_key} change={public_key=>{edit({...draft,public_key});setConsent(false);}}/>
            <Button title={consent?tr("relay.passwordConfirmed"):tr("relay.confirmPassword")} onPress={()=>setConsent(!consent)}/>
            <Row><Button title={tr("relay.saveEnable")} primary disabled={written.isPending||!consent||!draft.server_id||!draft.public_key}
              onPress={()=>submit({...draft,enabled:true})}/><Button title={tr("common.cancel")} onPress={()=>edit(null)}/></Row>
          </>:<Row><Button title={slot.server_id?tr("relay.configure"):tr("relay.link")} onPress={()=>start(slot)}/>
            {slot.enabled&&<><Button title={tr("relay.withPassword")} onPress={()=>{edit(null);show(code?.port===slot.port?null:{...slot});}}/>
              {slot.port===ownSlot?.port&&<Button title={tr("relay.rotatePassword")} disabled={written.isPending} onPress={()=>{
                start(slot);setMode("rotate");
              }}/>}
              <Button title={tr("relay.disable")} disabled={written.isPending} onPress={()=>submit({...slot,enabled:false})}/></>}
            {!slot.enabled&&slot.server_id&&<Button title={tr("relay.release")} disabled={written.isPending} onPress={()=>submit({...slot,label:"",server_id:"",public_key:""})}/>}
          </Row>}
          {code?.port===slot.port&&<>{code.revision!==slot.revision&&<Copy>{tr("relay.changed")}</Copy>}
            <PairCode key={code.port} domain={info.domain} slot={code} close={closeCode}/></>}
        </Box>)}</>:query.isPending&&<Copy muted>{tr("relay.checking")}</Copy>}
      {written.isError&&<Copy>{statusText(written.error.message)}</Copy>}</>}</Box>;
}
