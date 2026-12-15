import {useOfficeI18n, labelKey, type Translate} from "./i18n";
import {useEffect,useRef,useState} from "react";
import {View} from "react-native";
import {useMutation,useQuery} from "@tanstack/react-query";
import {useRpc} from "@getpaseo/plugin/client";
import {agendaRpc,agendaChatRpc,stageNames,type Agenda} from "../shared/agenda";
import type {State} from "../shared/contracts";
import {Box,Button,Confirm,Copy,Field,Row,Title} from "./controls";
import {AgendaEditor,ManagerChoice,type Editor} from "./agenda-editor";
import {agendaDate,shiftDay,validDay} from "./agenda-time";
import {randomId,useAgendaChange} from "./agenda-change";

function Clock({zone}:{zone:string}){
  const {tr, locale}=useOfficeI18n();
  const [now,setNow]=useState(()=>new Date().toISOString());
  useEffect(()=>{const timer=setInterval(()=>setNow(new Date().toISOString()),30000);return ()=>clearInterval(timer);},[]);
  return <Copy muted>{new Date(now).toLocaleTimeString(locale,{timeZone:zone,hour:"2-digit",minute:"2-digit"})} · {zone==="Europe/Moscow"?tr("today.moscow"):zone}</Copy>;
}

function StaffChat({refresh}:{refresh:()=>void}){
  const {tr, statusText}=useOfficeI18n();
  const [open,setOpen]=useState(false),[draft,setDraft]=useState(""),[history,setHistory]=useState<{q:string;a:string}[]>([]);
  const [session]=useState(()=>{const id=randomId();return id.slice(0,8)+"-"+id.slice(8,12)+"-4"+id.slice(13,16)+"-8"+id.slice(17,20)+"-"+id.slice(20);});
  const rpc=useRpc(agendaChatRpc),sending=useRef(false);
  const chat=useMutation({mutationFn:rpc,retry:false,onSuccess:(result,input)=>{
    setHistory(h=>[...h,{q:input.message,a:result.reply}]);setDraft("");refresh();
  },onSettled:()=>{sending.current=false;}});
  return <Box><Row><Button title={open?tr("today.collapseAssistant"):tr("today.staffHermes")} onPress={()=>setOpen(!open)}/></Row>
    {open&&<>{history.map((turn,i)=><View key={i}><Copy bold>{turn.q}</Copy><Copy>{turn.a}</Copy></View>)}
      <Field label={tr("today.assistantMessage")} value={draft} change={setDraft} multi/>
      {!!chat.error&&<Copy>{statusText(chat.error.message)}</Copy>}<Row><Button primary title={chat.isPending?tr("today.assistantTyping"):tr("today.sendAssistant")} disabled={!draft.trim()||chat.isPending}
        onPress={()=>{if(!sending.current){sending.current=true;chat.mutate({message:draft.trim(),session});}}}/></Row></>}
    </Box>;
}
const replyStatus={generating:"today.generating",sending:"today.sending",sent:"today.sent",failed:"today.failed",cancelled:"today.cancelled",skipped:"today.skipped"} as const;
const replyReasons={model_auth:"today.modelAuth",model_failed:"today.modelFailed",model_timeout:"today.modelTimeout",
  max_send_blocked:"conversation.maxSendBlocked",
  no_text:"today.noText",rate_limit:"today.rateLimit",
  bot_changed:"today.botChanged",operator_takeover:"today.operatorTakeover",interrupted:"today.interrupted",delivery_unknown:"today.deliveryUnknown"} as const;
function delivery(lead:Agenda["leads"][number],tr:Translate){
  const {status,at,reason}=lead.reply;
  if(status&&["sending","generating"].includes(status)&&at&&Date.now()-Date.parse(at)>240000)return tr("today.unfinished");
  const reasonKey=labelKey(replyReasons,reason) ?? (reason?.endsWith("_timeout")?"conversation.unconfirmed":
    reason?.endsWith("_failed")?"today.deliveryFailed":undefined);
  const stateText=tr(labelKey(replyStatus,status)||"today.awaitingReply");
  return reasonKey?stateText+" · "+tr(reasonKey):stateText;
}

export function Today({scope,people,openDialog}:{scope:string;people:State["people"];openDialog:(id:string)=>void}){
  const {tr, statusText, locale, displayName}=useOfficeI18n();
  const [day,setDay]=useState(""),[days,setDays]=useState<1|7>(1),[manager,setManager]=useState("");
  const [draftDate,setDraftDate]=useState<string|null>(null),[filterOpen,setFilterOpen]=useState(false);
  const [editor,setEditor]=useState<Editor|null>(null),[width,setWidth]=useState(0);
  const rpc=useRpc(agendaRpc),query=useQuery({queryKey:[scope,"agenda",day,days,manager],queryFn:()=>rpc({day:day||undefined,days,manager:manager||undefined}),refetchInterval:30000,retry:false});
  const change=useAgendaChange(scope);
  function edit(next:Editor){change.reset();setEditor(next);}
  const refresh=()=>{void query.refetch();};
  const data=query.data;
  if(!data)return <Box><Copy>{statusText(query.error?.message)||tr("today.loading")}</Copy>{query.isError&&<Row><Button title={tr("common.retry")} onPress={refresh}/>{!!manager&&<Button title={tr("today.clearFilter")} onPress={()=>setManager("")}/>}</Row>}</Box>;
  const writable=data.managers.some(m=>!m.archived);
  const follow=data.deals.filter(d=>d.followup&&Date.parse(d.followup)<Date.parse(data.until));
  const date=(s:string)=>agendaDate(s,data.timezone,locale);
  const steps=data.tasks.length+follow.length;
  const managerName=displayName(manager,data.managers.find(m=>m.id===manager)?.name);
  const problem=change.error||query.error?.message;
  if(editor)return <View style={{gap:8}}>{!!problem&&<Copy>{statusText(problem)}</Copy>}<AgendaEditor editor={editor} agenda={data} people={people} manager={manager} busy={change.busy}
    save={change.save} close={()=>setEditor(null)}/></View>;
  return <View style={{gap:12}} onLayout={e=>setWidth(e.nativeEvent.layout.width)}>
    <Row><Title>{days===1?date(data.date):date(data.date)+" — "+date(shiftDay(data.date,6))}</Title><Clock zone={data.timezone}/></Row>
    <Row><Button title="←" onPress={()=>setDay(shiftDay(data.date,-1))}/><Button title={tr("nav.today")} onPress={()=>{setDay("");setDraftDate(null);refresh();}}/>
      <Button title="→" onPress={()=>setDay(shiftDay(data.date,1))}/><Button title={tr("today.date")} onPress={()=>setDraftDate(draftDate===null?data.date:null)}/>
      <Button title={tr("today.day")} primary={days===1} onPress={()=>setDays(1)}/><Button title={tr("today.week")} primary={days===7} onPress={()=>setDays(7)}/>
      {data.full&&<Button title={managerName||tr("today.teamFilter")} onPress={()=>setFilterOpen(!filterOpen)}/>}</Row>
    {draftDate!==null&&<><Field label={tr("today.dateField")} value={draftDate} change={setDraftDate}/>
      <Row><Button title={tr("today.goToDate")} disabled={!validDay(draftDate)} onPress={()=>{setDay(draftDate);setDraftDate(null);}}/></Row></>}
    {filterOpen&&data.full&&<ManagerChoice managers={[{id:"",name:tr("today.teamFilter"),archived:false},...data.managers]} value={manager}
      change={id=>{setManager(id);setFilterOpen(false);}}/>}
    <Row><Copy>{tr("today.meetings",{count:data.events.length})}</Copy><Copy>{tr("today.pending",{count:steps})}</Copy><Copy>{tr("today.requests",{count:data.leads.filter(l=>l.status==="new"||l.needs_attention).length})}</Copy></Row>
    {writable?<Row><Button primary title={tr("today.addMeeting")} onPress={()=>edit({kind:"event"})}/><Button title={tr("today.addTask")} onPress={()=>edit({kind:"task"})}/>
      <Button title={tr("today.addDeal")} onPress={()=>edit({kind:"deal"})}/></Row>:<Copy muted>{tr("today.calendarSetup")}</Copy>}
    {!!problem&&<Copy>{statusText(problem)}</Copy>}
    <View style={{flexDirection:width>=940?"row":"column",gap:12}}>
      <View style={{flexGrow:1,flexBasis:width>=940?0:"auto",minWidth:0,gap:8}}><Title>{tr("today.schedule")}</Title>
        {data.events.length===0&&<Copy muted>{tr("today.noMeetings")}</Copy>}
        {data.events.map(e=><Box key={[e.manager_id,e.id,e.start].join("/")}><Copy bold>{e.title}</Copy>
          <Copy>{e.all_day?date(e.start)+tr("today.allDay"):date(e.start)+" — "+date(e.end)}</Copy><Copy muted>{displayName(e.manager_id,e.manager_name)}{e.archived_manager?tr("today.archived"):""}</Copy>
          {!!e.location&&<Copy>{e.location}</Copy>}{!!e.description&&<Copy>{e.description}</Copy>}
          {e.recurring?<Copy muted>{tr("today.recurring")}</Copy>:<Row>{!e.archived_manager&&<Button title={tr("common.edit")} onPress={()=>edit({kind:"event",item:e})}/>}
            <Confirm label={tr("today.cancelMeeting")} run={()=>change.save({kind:"event_delete",data:{manager:e.manager_id,resource:e.id,etag:e.etag}})}/></Row>}</Box>)}
      </View>
      <View style={{flexGrow:1,flexBasis:width>=940?0:"auto",minWidth:0,gap:8}}><Title>{tr("today.nextStep")}</Title>
        {steps===0&&<Copy muted>{tr("today.noSteps")}</Copy>}
        {data.tasks.map(t=><Box key={t.id}><Copy bold>{t.title}</Copy><Copy muted>{displayName(t.manager_id,t.manager_name)} · {date(t.due)}{Date.parse(t.due)<Date.now()?tr("today.overdue"):""}</Copy>
          <Row><Button title={tr("today.complete")} disabled={change.busy} onPress={()=>change.save({kind:"task_complete",data:{id:t.id}})}/></Row></Box>)}
        {follow.map(d=><Box key={d.id}><Copy bold>{d.name}</Copy><Copy muted>{tr("today.followUp",{name:displayName(d.manager_id,d.manager_name),when:date(d.followup!)})}</Copy>
          <Row><Button title={tr("today.updateDeal")} onPress={()=>edit({kind:"deal",item:d})}/></Row></Box>)}
      </View>
      <View style={{flexGrow:1,flexBasis:width>=940?0:"auto",minWidth:0,gap:8}}><Title>{tr("today.dealsRequests")}</Title>
        {data.deals.length===0&&<Copy muted>{tr("today.noDeals")}</Copy>}
        {data.deals.map(d=><Box key={d.id}><Copy bold>{d.name}</Copy><Copy>{tr(stageNames[d.stage])}</Copy><Copy muted>{[d.client,displayName(d.manager_id,d.manager_name)].filter(Boolean).join(" · ")}</Copy>
          <Row><Button title={tr("today.openDeal")} onPress={()=>edit({kind:"deal",item:d})}/></Row></Box>)}
        {data.leads.map(l=><Box key={l.id}><Copy bold>{l.name}</Copy><Copy muted>{l.status==="manager"?tr("today.withManager",{name:displayName(l.manager_id,l.manager_name)||tr("today.team")}):tr("today.customerMessage")}</Copy>
          <Copy>{l.preview}</Copy><Copy muted>{delivery(l,tr)}</Copy><Row><Button title={tr("today.openConversation")} onPress={()=>openDialog(l.id)}/>
          {l.status==="manager"?l.needs_attention&&<Button title={tr("today.processed")} disabled={change.busy} onPress={()=>change.save({kind:"lead_seen",data:{id:l.id,revision:l.revision}})}/>:
            data.full&&writable&&<Button title={tr("today.handOff")} onPress={()=>edit({kind:"handoff",item:l})}/>}</Row></Box>)}
      </View>
    </View>
    {data.full&&<StaffChat refresh={refresh}/>}
    <Row><Copy muted>{tr("memory.updated",{when:new Date(query.dataUpdatedAt).toLocaleTimeString(locale,{timeZone:data.timezone,hour:"2-digit",minute:"2-digit"})})}{data.memory_pending===null?"":data.memory_pending?" · "+tr("today.memoryPending",{count:data.memory_pending}):tr("today.memorySynced")}</Copy>
      <Button title={tr("common.refresh")} onPress={refresh}/></Row>
  </View>;
}
