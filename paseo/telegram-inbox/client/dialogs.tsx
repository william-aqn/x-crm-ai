import {useState} from "react";
import {Pressable,ScrollView,Text,View} from "react-native";
import {z} from "zod";
import {card,detail,dialog,type State} from "../shared/contracts";
import {Box,Button,Copy,Field,Row,Title,useColors,when} from "./controls";
import {Jobs,StationIdentity,type Run} from "./stations";
import {MemoryDetails} from "./memory";
import {Archive} from "./archive";
export type Card=z.infer<typeof card>;
type Dialog=z.infer<typeof dialog>;
export type Detail=z.infer<typeof detail>;

export function Directory({cards,scan,dialogs,open,scope,full}:{cards:Card[];scan?:{completed:number;total:number}|null;dialogs:Dialog[];open:(id:string)=>void;scope:string;full:boolean}){
  const [q,set]=useState("");
  const [archive,setArchive]=useState(false);
  const items=cards.filter(c=>(c.name+" "+c.summary).toLocaleLowerCase().includes(q.toLocaleLowerCase()));
  if(full&&archive)return <Archive scope={scope} close={()=>setArchive(false)}/>;
  return <View style={{gap:10}}><Title>Клиенты</Title><Copy muted>Корпоративная память Hindsight · {cards.length}</Copy>
    {full&&scan&&scan.completed<scan.total&&<Copy muted>{`Проверено документов · ${scan.completed} из ${scan.total}`}</Copy>}
    {full&&<Row><Button title="Объекты из архива" onPress={()=>setArchive(true)}/></Row>}
    <Field label="Найти клиента или сведения о нём" value={q} change={set}/>
    {!items.length&&<Copy>Подтверждённых сведений по запросу пока нет.</Copy>}
    {items.map(c=><Box key={c.id}><Copy bold>{c.name}</Copy>
      {c.kind==="prospect"&&<Copy muted>Потенциальный клиент</Copy>}
      {c.kind==="alias"&&<Copy muted>Клиент указан по рабочему названию</Copy>}
      {!!c.summary&&<Copy>{c.summary}</Copy>}
      {!!c.sources&&<Copy muted>{c.sources} ист. в Hindsight{c.last?" · "+c.last:""}</Copy>}
      <MemoryDetails scope={scope} client={c.id} hasProjects={c.has_projects} full={full}/>
      <Row>{dialogs.filter(d=>d.client===c.id).map(d=><Button key={d.id} title={"Диалог · "+d.name} onPress={()=>open(d.id)}/>)}</Row></Box>)}</View>;
}

export function DialogList({rows,open,selected,unreadOnly,showAll}:{
  rows:Dialog[];open:(id:string)=>void;selected:string;unreadOnly:boolean;showAll:()=>void;
}) {
  const [search,setSearch]=useState("");
  const colors=useColors();
  const term=search.trim().toLocaleLowerCase();
  const visible=rows.filter(d=>(!unreadOnly || d.unread) && (d.name+" "+d.preview).toLocaleLowerCase().includes(term))
    .sort((a,b)=>Number(b.unread)-Number(a.unread));
  return <View style={{flex:1,minHeight:0,gap:8}}>
    {unreadOnly&&<Row><Title>Непрочитанные чаты</Title><Button title="Все чаты" onPress={showAll}/></Row>}
    <Field label="Найти по имени или сообщению" value={search} change={setSearch}/>
    <ScrollView testID="dialog-list" style={{flex:1,minHeight:0}} keyboardShouldPersistTaps="handled" contentContainerStyle={{gap:6}}>
      {!visible.length&&<Copy muted>{term?"Ничего не найдено":unreadOnly?"Все диалоги прочитаны":"Доступных диалогов пока нет."}</Copy>}
      {visible.map(d=><Pressable key={d.id} accessibilityRole="button" accessibilityLabel={d.name+(d.unread?", есть новые сообщения":"")}
        accessibilityState={{selected:d.id===selected}} onPress={()=>open(d.id)}
        style={{borderWidth:1,borderColor:d.id===selected?colors.accent:colors.border,backgroundColor:d.id===selected?colors.surface2:colors.surface1,
          borderRadius:9,padding:10,gap:3}}>
        <View style={{flexDirection:"row",alignItems:"center",gap:6}}>
          {d.unread&&<View style={{width:8,height:8,borderRadius:4,backgroundColor:colors.accent}}/>}
          <Text numberOfLines={1} style={{flex:1,color:colors.foreground,fontSize:15,fontWeight:d.unread?"700":"600"}}>{d.name}</Text>
          <Text style={{fontSize:11,color:colors.foregroundMuted}}>{when(d.updated_at)}</Text>
        </View>
        <Text numberOfLines={2} style={{color:colors.foreground,fontSize:14}}>{d.preview}</Text>
        <Text numberOfLines={1} style={{color:colors.foregroundMuted,fontSize:12}}>
          {d.mode==="auto"?"Hermes":"Ручной режим"}{d.needs_attention?" · Требует внимания":""}
        </Text>
      </Pressable>)}
    </ScrollView>
  </View>;
}

export function DialogTools({d,state,run,busy,cards,scope}:{d:Detail;state:State;run:Run;busy:boolean;cards:Card[];scope:string}) {
  const [candidate,setCandidate]=useState(""),[linking,setLinking]=useState(false);
  const id=d.id, full=["integrator","director"].includes(state.person.role);
  const client=cards.find(c=>c.id===d.client);
  return <ScrollView testID="dialog-tools" style={{flex:1,minHeight:0}} keyboardShouldPersistTaps="handled" contentContainerStyle={{gap:9,paddingVertical:4}}>
    <Box><Copy bold>Клиент в Hindsight</Copy>{client?<><Copy>{client.name}</Copy>{!!client.summary&&<Copy>{client.summary}</Copy>}
      <MemoryDetails key={client.id} scope={scope} client={client.id} hasProjects={client.has_projects} full={full} dialog={d}/></>:<Copy muted>Связь с карточкой не выбрана.</Copy>}
      {full&&<><Button title="Выбрать карточку" onPress={()=>setLinking(!linking)}/>{linking&&<>
        <Field label="Введите имя из Hindsight" value={candidate} change={setCandidate}/>
        {candidate.trim()&&cards.filter(c=>c.name.toLowerCase().includes(candidate.trim().toLowerCase())).slice(0,10).map(c=><Button key={c.id} title={c.name}
          onPress={()=>run({action:"link-client",dialog:id,revision:d.revision,client:c.id},()=>setLinking(false))}/>)||null}
        {d.client&&<Button title="Отвязать карточку" onPress={()=>run({action:"link-client",dialog:id,revision:d.revision,client:""})}/>}</>}</>}</Box>
    <Box><Copy bold>Ответственный сотрудник</Copy>{full?<Row>{state.people.map(p=><Button key={p.id} title={p.name} primary={d.assignee===p.id}
      onPress={()=>run({action:"assign",dialog:id,revision:d.revision,person:p.id})}/>)}</Row>:<Copy>{state.people.find(p=>p.id===d.assignee)?.name||"Пока не назначен"}</Copy>}</Box>
    <Box><Copy bold>Работа по заказу</Copy>
      <Button title="Открыть чат с агентом" disabled={busy} onPress={()=>run({action:"order-agent",dialog:id})}/></Box>
    <Box><Copy bold>Поручить рабочему месту</Copy>{state.devices.map(pc=><Row key={pc.id}><StationIdentity device={pc} state={state}/>
      {(["integrator","director","accounting"].includes(pc.profile))&&<Button title="Учебный счёт" disabled={busy} onPress={()=>run({action:"job",kind:"invoice_sample",dialog:id,device:pc.id})}/>}
      {d.drawing&&["integrator","director","design"].includes(pc.profile)&&<Button title="Построить PDF" disabled={busy} onPress={()=>run({action:"job",kind:"drawing_pdf",dialog:id,device:pc.id})}/>}</Row>)}</Box>
    <Jobs state={state} run={run} dialog={id}/></ScrollView>;
}

