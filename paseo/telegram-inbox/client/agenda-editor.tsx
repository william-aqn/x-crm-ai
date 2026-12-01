import {useOfficeI18n} from "./i18n";
import {useState} from "react";
import {View} from "react-native";
import {stages,stageNames,type Agenda,type AgendaAction} from "../shared/agenda";
import type {State} from "../shared/contracts";
import {Box,Button,Copy,Field,Row,Title} from "./controls";
import {formInstant,localMinute,validDay} from "./agenda-time";

export type Editor = {kind:"event";item?:Agenda["events"][number]}|{kind:"deal";item?:Agenda["deals"][number]}|
  {kind:"task"}|{kind:"handoff";item:Agenda["leads"][number]};
type Save=(operation:AgendaAction,done?:()=>void)=>void;
export function ManagerChoice({managers,value,change}:{managers:Agenda["managers"];value:string;change:(id:string)=>void}){
  const {displayName}=useOfficeI18n();
  return <Row>{managers.map(m=><Button key={m.id} title={displayName(m.id,m.name)} primary={m.id===value} onPress={()=>change(m.id)}/>)}</Row>;
}

export function AgendaEditor({editor,agenda,people,manager:filter,save,close,busy}:{editor:Editor;agenda:Agenda;people:State["people"];manager:string;save:Save;close:()=>void;busy:boolean}){
  const {tr, statusText, displayName}=useOfficeI18n();
  const event=editor.kind==="event"?editor.item:undefined,deal=editor.kind==="deal"?editor.item:undefined;
  const managers=agenda.managers.filter(m=>!m.archived);
  const [manager,choose]=useState(event?.manager_id||deal?.manager_id||filter||managers.find(m=>m.id==="team")?.id||managers[0]?.id||"");
  const linked=(calendar:string)=>{
    const assigned=people.filter(p=>p.agenda_manager===calendar);
    return assigned.length===1?assigned[0].id:"";
  };
  const [recipient,setRecipient]=useState(editor.kind==="handoff"?editor.item.assignee||linked(manager):"");
  const [title,setTitle]=useState(event?.title||deal?.name||"");
  const [start,setStart]=useState(event?localMinute(event.start,agenda.timezone):agenda.date+(editor.kind==="task"?" 17:00":" 14:00"));
  const [end,setEnd]=useState(event?localMinute(event.end,agenda.timezone):agenda.date+" 15:00");
  const [location,setLocation]=useState(event?.location||""),[notes,setNotes]=useState(event?.description||deal?.notes||"");
  const [customer,setCustomer]=useState(deal?.client||""),[stage,setStage]=useState(deal?.stage||"new");
  const [follow,setFollow]=useState(localMinute(deal?.followup||"",agenda.timezone)),[error,setError]=useState("");
  const allDay=!!event?.all_day;
  function submit(){
    try{
      setError("");
      if(!manager)throw Error("agenda.chooseAssignee");
      if(editor.kind!=="handoff"&&!title.trim())throw Error("agenda.enterTitle");
      let op:AgendaAction;
      switch(editor.kind){
        case "event":{
          if(allDay&&(!validDay(start)||!validDay(end)))throw Error("agenda.invalidDate");
          const from=allDay?start:formInstant(start,agenda.timezone),to=allDay?end:formInstant(end,agenda.timezone);
          if(to<=from)throw Error("agenda.endAfterStart");
          op={kind:"event_save",data:{manager,title:title.trim(),start:from,end:to,location,description:notes,all_day:allDay,
            ...(event?{resource:event.id,etag:event.etag}:{})}};break;
        }
        case "task":op={kind:"task_create",data:{manager,title:title.trim(),due:formInstant(start,agenda.timezone)}};break;
        case "deal":op={kind:"deal_save",data:{manager,name:title.trim(),stage,client:customer,notes,followup:follow?formInstant(follow,agenda.timezone):undefined,
          ...(deal?{id:deal.id,revision:deal.updated_at}:{})}};break;
        case "handoff":op={kind:"lead_handoff",data:{id:editor.item.id,revision:editor.item.revision,manager,person:recipient}};break;
      }
      save(op,close);
    }catch(e){setError(e instanceof Error?e.message:"agenda.checkFields");}
  }
  const heading=editor.kind==="event"?(event?tr("agenda.editMeeting"):tr("agenda.newMeeting")):editor.kind==="task"?tr("agenda.newTask"):editor.kind==="deal"?(deal?tr("agenda.editDeal"):tr("agenda.newDeal")):tr("agenda.handOff");
  const dateField=(label:string,value:string,change:(text:string)=>void)=><View style={{gap:3}}><Copy>{label}</Copy><Field label={label} value={value} change={change}/></View>;
  return <Box><Title>{heading}</Title>
    {editor.kind==="handoff"?<Copy bold>{editor.item.name}</Copy>:<Field label={tr("common.title")} value={title} change={setTitle}/>}
    <Copy muted>{tr("agenda.assignee")}</Copy>
    {event?<Copy>{displayName(event.manager_id,event.manager_name)}</Copy>:<ManagerChoice managers={managers} value={manager} change={id=>{choose(id);if(editor.kind==="handoff")setRecipient(linked(id));}}/>}
    {editor.kind==="handoff"&&<><Copy muted>{tr("agenda.conversationRecipient")}</Copy><Row>
      <Button title={tr("agenda.calendarOnly")} primary={!recipient} onPress={()=>setRecipient("")}/>
      {people.map(p=><Button key={p.id} title={displayName(p.id,p.name)} primary={p.id===recipient} onPress={()=>setRecipient(p.id)}/>)}</Row></>}
    {editor.kind!=="handoff"&&<Copy muted>{agenda.timezone} · {allDay?tr("agenda.dateFormat"):tr("agenda.dateTimeFormat")}</Copy>}
    {editor.kind==="event"&&<>{dateField(tr("agenda.start"),start,setStart)}{dateField(allDay?tr("agenda.exclusiveEnd"):tr("agenda.end"),end,setEnd)}
      <Field label={tr("agenda.location")} value={location} change={setLocation}/><Field label={tr("agenda.description")} value={notes} change={setNotes} multi/></>}
    {editor.kind==="task"&&dateField(tr("agenda.due"),start,setStart)}
    {editor.kind==="deal"&&<><Field label={tr("common.customer")} value={customer} change={setCustomer}/><Copy muted>{tr("agenda.stage")}</Copy>
      <Row>{stages.map(s=><Button key={s} title={tr(stageNames[s])} primary={stage===s} onPress={()=>setStage(s)}/>)}</Row>
      {dateField(tr("agenda.nextContact"),follow,setFollow)}<Field label={tr("agenda.notes")} value={notes} change={setNotes} multi/></>}
    {!!error&&<Copy>{statusText(error)}</Copy>}<Row><Button title={tr("common.save")} primary onPress={submit} disabled={busy}/>
      <Button title={tr("common.cancel")} onPress={close} disabled={busy}/></Row></Box>;
}
