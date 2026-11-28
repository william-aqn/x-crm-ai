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
  return <Row>{managers.map(m=><Button key={m.id} title={m.name} primary={m.id===value} onPress={()=>change(m.id)}/>)}</Row>;
}

export function AgendaEditor({editor,agenda,people,manager:filter,save,close,busy}:{editor:Editor;agenda:Agenda;people:State["people"];manager:string;save:Save;close:()=>void;busy:boolean}){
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
      if(!manager)throw Error("Выберите ответственного.");
      if(editor.kind!=="handoff"&&!title.trim())throw Error("Заполните название.");
      let op:AgendaAction;
      switch(editor.kind){
        case "event":{
          if(allDay&&(!validDay(start)||!validDay(end)))throw Error("Укажите дату в формате ГГГГ-ММ-ДД.");
          const from=allDay?start:formInstant(start,agenda.timezone),to=allDay?end:formInstant(end,agenda.timezone);
          if(to<=from)throw Error("Окончание должно быть позже начала.");
          op={kind:"event_save",data:{manager,title:title.trim(),start:from,end:to,location,description:notes,all_day:allDay,
            ...(event?{resource:event.id,etag:event.etag}:{})}};break;
        }
        case "task":op={kind:"task_create",data:{manager,title:title.trim(),due:formInstant(start,agenda.timezone)}};break;
        case "deal":op={kind:"deal_save",data:{manager,name:title.trim(),stage,client:customer,notes,followup:follow?formInstant(follow,agenda.timezone):undefined,
          ...(deal?{id:deal.id,revision:deal.updated_at}:{})}};break;
        case "handoff":op={kind:"lead_handoff",data:{id:editor.item.id,revision:editor.item.revision,manager,person:recipient}};break;
      }
      save(op,close);
    }catch(e){setError(e instanceof Error?e.message:"Проверьте поля формы.");}
  }
  const heading=editor.kind==="event"?(event?"Изменить встречу":"Новая встреча"):editor.kind==="task"?"Новая задача":editor.kind==="deal"?(deal?"Изменить сделку":"Новая сделка"):"Передать заявку";
  const dateField=(label:string,value:string,change:(text:string)=>void)=><View style={{gap:3}}><Copy>{label}</Copy><Field label={label} value={value} change={change}/></View>;
  return <Box><Title>{heading}</Title>
    {editor.kind==="handoff"?<Copy bold>{editor.item.name}</Copy>:<Field label="Название" value={title} change={setTitle}/>}
    <Copy muted>Ответственный</Copy>
    {event?<Copy>{event.manager_name}</Copy>:<ManagerChoice managers={managers} value={manager} change={id=>{choose(id);if(editor.kind==="handoff")setRecipient(linked(id));}}/>}
    {editor.kind==="handoff"&&<><Copy muted>Кто получит диалог в Paseo</Copy><Row>
      <Button title="Только передать в календарь" primary={!recipient} onPress={()=>setRecipient("")}/>
      {people.map(p=><Button key={p.id} title={p.name} primary={p.id===recipient} onPress={()=>setRecipient(p.id)}/>)}</Row></>}
    {editor.kind!=="handoff"&&<Copy muted>{agenda.timezone} · {allDay?"ГГГГ-ММ-ДД":"ГГГГ-ММ-ДД ЧЧ:ММ"}</Copy>}
    {editor.kind==="event"&&<>{dateField("Начало",start,setStart)}{dateField(allDay?"Окончание (дата не включается)":"Окончание",end,setEnd)}
      <Field label="Место" value={location} change={setLocation}/><Field label="Описание" value={notes} change={setNotes} multi/></>}
    {editor.kind==="task"&&dateField("Срок",start,setStart)}
    {editor.kind==="deal"&&<><Field label="Клиент" value={customer} change={setCustomer}/><Copy muted>Этап</Copy>
      <Row>{stages.map(s=><Button key={s} title={stageNames[s]} primary={stage===s} onPress={()=>setStage(s)}/>)}</Row>
      {dateField("Следующий контакт",follow,setFollow)}<Field label="Заметки" value={notes} change={setNotes} multi/></>}
    {!!error&&<Copy>{error}</Copy>}<Row><Button title="Сохранить" primary onPress={submit} disabled={busy}/>
      <Button title="Отмена" onPress={close} disabled={busy}/></Row></Box>;
}
