import {useEffect,useRef,useState} from "react";
import {View} from "react-native";
import {useMutation,useQuery} from "@tanstack/react-query";
import {useRpc} from "@getpaseo/plugin/client";
import {agendaRpc,agendaChatRpc,stageNames,type Agenda} from "../shared/agenda";
import type {State} from "../shared/contracts";
import {Box,Button,Confirm,Copy,Field,Row,Title} from "./controls";
import {AgendaEditor,ManagerChoice,type Editor} from "./agenda-editor";
import {localMinute,shiftDay,validDay} from "./agenda-time";
import {randomId,useAgendaChange} from "./agenda-change";

function Clock({zone}:{zone:string}){
  const [now,setNow]=useState(()=>new Date().toISOString());
  useEffect(()=>{const timer=setInterval(()=>setNow(new Date().toISOString()),30000);return ()=>clearInterval(timer);},[]);
  return <Copy muted>{localMinute(now,zone).slice(11)} · {zone==="Europe/Moscow"?"МСК":zone}</Copy>;
}

function StaffChat({refresh}:{refresh:()=>void}){
  const [open,setOpen]=useState(false),[draft,setDraft]=useState(""),[history,setHistory]=useState<{q:string;a:string}[]>([]);
  const [session]=useState(()=>{const id=randomId();return id.slice(0,8)+"-"+id.slice(8,12)+"-4"+id.slice(13,16)+"-8"+id.slice(17,20)+"-"+id.slice(20);});
  const rpc=useRpc(agendaChatRpc),sending=useRef(false);
  const chat=useMutation({mutationFn:rpc,retry:false,onSuccess:(result,input)=>{
    setHistory(h=>[...h,{q:input.message,a:result.reply}]);setDraft("");refresh();
  },onSettled:()=>{sending.current=false;}});
  return <Box><Row><Button title={open?"Свернуть помощника":"Служебный Hermes"} onPress={()=>setOpen(!open)}/></Row>
    {open&&<>{history.map((turn,i)=><View key={i}><Copy bold>{turn.q}</Copy><Copy>{turn.a}</Copy></View>)}
      <Field label="Сообщение помощнику" value={draft} change={setDraft} multi/>
      {!!chat.error&&<Copy>{chat.error.message}</Copy>}<Row><Button primary title={chat.isPending?"Hermes отвечает…":"Отправить помощнику"} disabled={!draft.trim()||chat.isPending}
        onPress={()=>{if(!sending.current){sending.current=true;chat.mutate({message:draft.trim(),session});}}}/></Row></>}
    </Box>;
}
const replyStatus:Record<string,string>={generating:"Готовится ответ",sending:"Отправляется в Telegram",sent:"Ответ отправлен",failed:"Не удалось ответить",cancelled:"Автоответ отменён",skipped:"Автоответ пропущен"};
const replyReasons:Record<string,string>={model_auth:"Требуется вход в модель",model_failed:"Ошибка модели",model_timeout:"Модель не ответила вовремя",
  telegram_failed:"Ошибка Telegram",telegram_timeout:"Доставка не подтверждена",no_text:"Нет текста",rate_limit:"Достигнут лимит ответов",
  bot_changed:"Бот заменён",operator_takeover:"Диалог ведёт сотрудник",interrupted:"Обработка прервана",delivery_unknown:"Исход доставки неизвестен"};
function delivery(lead:Agenda["leads"][number]){
  const {status,at,reason}=lead.reply;
  if(status&&["sending","generating"].includes(status)&&at&&Date.now()-Date.parse(at)>240000)return "Ответ не завершён";
  return [replyStatus[status||""]||"Ожидает ответа",replyReasons[reason||""]].filter(Boolean).join(" · ");
}

export function Today({scope,people,openDialog}:{scope:string;people:State["people"];openDialog:(id:string)=>void}){
  const [day,setDay]=useState(""),[days,setDays]=useState<1|7>(1),[manager,setManager]=useState("");
  const [draftDate,setDraftDate]=useState<string|null>(null),[filterOpen,setFilterOpen]=useState(false);
  const [editor,setEditor]=useState<Editor|null>(null),[width,setWidth]=useState(0);
  const rpc=useRpc(agendaRpc),query=useQuery({queryKey:[scope,"agenda",day,days,manager],queryFn:()=>rpc({day:day||undefined,days,manager:manager||undefined}),refetchInterval:30000,retry:false});
  const change=useAgendaChange(scope);
  function edit(next:Editor){change.reset();setEditor(next);}
  const refresh=()=>{void query.refetch();};
  const data=query.data;
  if(!data)return <Box><Copy>{query.error?.message||"Загружаем расписание…"}</Copy>{query.isError&&<Row><Button title="Повторить" onPress={refresh}/>{!!manager&&<Button title="Сбросить фильтр" onPress={()=>setManager("")}/>}</Row>}</Box>;
  const writable=data.managers.some(m=>!m.archived);
  const follow=data.deals.filter(d=>d.followup&&Date.parse(d.followup)<Date.parse(data.until));
  const date=(s:string)=>localMinute(s,data.timezone), steps=data.tasks.length+follow.length;
  const managerName=data.managers.find(m=>m.id===manager)?.name;
  const problem=change.error||query.error?.message;
  if(editor)return <View style={{gap:8}}>{!!problem&&<Copy>{problem}</Copy>}<AgendaEditor editor={editor} agenda={data} people={people} manager={manager} busy={change.busy}
    save={change.save} close={()=>setEditor(null)}/></View>;
  return <View style={{gap:12}} onLayout={e=>setWidth(e.nativeEvent.layout.width)}>
    <Row><Title>{days===1?data.date:data.date+" — "+shiftDay(data.date,6)}</Title><Clock zone={data.timezone}/></Row>
    <Row><Button title="←" onPress={()=>setDay(shiftDay(data.date,-1))}/><Button title="Сегодня" onPress={()=>{setDay("");setDraftDate(null);refresh();}}/>
      <Button title="→" onPress={()=>setDay(shiftDay(data.date,1))}/><Button title="Дата" onPress={()=>setDraftDate(draftDate===null?data.date:null)}/>
      <Button title="День" primary={days===1} onPress={()=>setDays(1)}/><Button title="Неделя" primary={days===7} onPress={()=>setDays(7)}/>
      {data.full&&<Button title={managerName||"Вся команда"} onPress={()=>setFilterOpen(!filterOpen)}/>}</Row>
    {draftDate!==null&&<><Field label="Дата, ГГГГ-ММ-ДД" value={draftDate} change={setDraftDate}/>
      <Row><Button title="Перейти к дате" disabled={!validDay(draftDate)} onPress={()=>{setDay(draftDate);setDraftDate(null);}}/></Row></>}
    {filterOpen&&data.full&&<ManagerChoice managers={[{id:"",name:"Вся команда",archived:false},...data.managers]} value={manager}
      change={id=>{setManager(id);setFilterOpen(false);}}/>}
    <Row><Copy>Встречи · {data.events.length}</Copy><Copy>Ждут действия · {steps}</Copy><Copy>Входящие заявки · {data.leads.filter(l=>l.status==="new"||l.needs_attention).length}</Copy></Row>
    {writable?<Row><Button primary title="Добавить встречу" onPress={()=>edit({kind:"event"})}/><Button title="Добавить задачу" onPress={()=>edit({kind:"task"})}/>
      <Button title="Добавить сделку" onPress={()=>edit({kind:"deal"})}/></Row>:<Copy muted>Календарь для этого сотрудника подключается в настройках XCRM.</Copy>}
    {!!problem&&<Copy>{problem}</Copy>}
    <View style={{flexDirection:width>=940?"row":"column",gap:12}}>
      <View style={{flexGrow:1,flexBasis:width>=940?0:"auto",minWidth:0,gap:8}}><Title>Расписание</Title>
        {data.events.length===0&&<Copy muted>Встреч на этот период нет.</Copy>}
        {data.events.map(e=><Box key={[e.manager_id,e.id,e.start].join("/")}><Copy bold>{e.title}</Copy>
          <Copy>{e.all_day?e.start+" · весь день":date(e.start)+" — "+date(e.end)}</Copy><Copy muted>{e.manager_name}{e.archived_manager?" · архив":""}</Copy>
          {!!e.location&&<Copy>{e.location}</Copy>}{!!e.description&&<Copy>{e.description}</Copy>}
          {e.recurring?<Copy muted>Повторяющаяся встреча</Copy>:<Row>{!e.archived_manager&&<Button title="Изменить" onPress={()=>edit({kind:"event",item:e})}/>}
            <Confirm label="Отменить встречу" run={()=>change.save({kind:"event_delete",data:{manager:e.manager_id,resource:e.id,etag:e.etag}})}/></Row>}</Box>)}
      </View>
      <View style={{flexGrow:1,flexBasis:width>=940?0:"auto",minWidth:0,gap:8}}><Title>Следующий шаг</Title>
        {steps===0&&<Copy muted>На этот период задач и контактов нет.</Copy>}
        {data.tasks.map(t=><Box key={t.id}><Copy bold>{t.title}</Copy><Copy muted>{t.manager_name} · {date(t.due)}{Date.parse(t.due)<Date.now()?" · просрочена":""}</Copy>
          <Row><Button title="Выполнено" disabled={change.busy} onPress={()=>change.save({kind:"task_complete",data:{id:t.id}})}/></Row></Box>)}
        {follow.map(d=><Box key={d.id}><Copy bold>{d.name}</Copy><Copy muted>Следующий контакт · {d.manager_name} · {date(d.followup!)}</Copy>
          <Row><Button title="Обновить сделку" onPress={()=>edit({kind:"deal",item:d})}/></Row></Box>)}
      </View>
      <View style={{flexGrow:1,flexBasis:width>=940?0:"auto",minWidth:0,gap:8}}><Title>Сделки и заявки</Title>
        {data.deals.length===0&&<Copy muted>Открытых сделок нет.</Copy>}
        {data.deals.map(d=><Box key={d.id}><Copy bold>{d.name}</Copy><Copy>{stageNames[d.stage]}</Copy><Copy muted>{[d.client,d.manager_name].filter(Boolean).join(" · ")}</Copy>
          <Row><Button title="Открыть сделку" onPress={()=>edit({kind:"deal",item:d})}/></Row></Box>)}
        {data.leads.map(l=><Box key={l.id}><Copy bold>{l.name}</Copy><Copy muted>{l.status==="manager"?"У менеджера · "+(l.manager_name||"Команда"):"Сообщение клиента"}</Copy>
          <Copy>{l.preview}</Copy><Copy muted>{delivery(l)}</Copy><Row><Button title="Открыть диалог" onPress={()=>openDialog(l.id)}/>
          {l.status==="manager"?l.needs_attention&&<Button title="Обработано" disabled={change.busy} onPress={()=>change.save({kind:"lead_seen",data:{id:l.id,revision:l.revision}})}/>:
            data.full&&writable&&<Button title="Передать менеджеру" onPress={()=>edit({kind:"handoff",item:l})}/>}</Row></Box>)}
      </View>
    </View>
    {data.full&&<StaffChat refresh={refresh}/>}
    <Row><Copy muted>Обновлено {date(new Date(query.dataUpdatedAt).toISOString()).slice(11)}{data.memory_pending===null?"":data.memory_pending?" · в очереди памяти "+data.memory_pending:" · память синхронизирована"}</Copy>
      <Button title="Обновить" onPress={refresh}/></Row>
  </View>;
}
