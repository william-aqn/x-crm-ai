import {useState} from "react";
import {View} from "react-native";
import {useRpc} from "@getpaseo/plugin/client";
import {useMutation,useQuery,useQueryClient} from "@tanstack/react-query";
import {evidenceRpc,memoryQueryRpc,projectRpc,projectLinkRpc,type Evidence,type ObjectSummary} from "../shared/memory";
import {Box,Button,Copy,Field,Row,when} from "./controls";
import {Originals} from "./originals";

type Context={scope:string;client:string;full:boolean;dialog?:{id:string;revision:number;project:string}};

function Sources({rows,choose}:{rows:Evidence[];choose?:(s:Evidence)=>void}){
  return <View style={{gap:6}}>{rows.map((row,i)=><Box key={row.source+"-"+row.page+"-"+i}>
    {!!row.fact&&row.fact!==row.title&&<Copy bold>{row.fact}</Copy>}
    <Copy>{row.title}</Copy>
    <Copy muted>{[row.date,row.page>0?"Фрагмент "+row.page:""].filter(Boolean).join(" · ")}</Copy>
    <Copy>{row.excerpt}</Copy>
    {choose&&<Button title="Привязать документ к объекту" onPress={()=>choose(row)}/>}
  </Box>)}</View>;
}

export function ObjectView({project,context}:{project:ObjectSummary;context:Context}){
  const [showSources,sources]=useState(false),[search,setSearch]=useState(false);
  const [query,setQuery]=useState(""),[from,setFrom]=useState(""),[to,setTo]=useState("");
  const ask=useRpc(memoryQueryRpc),link=useRpc(projectLinkRpc),cache=useQueryClient();
  const result=useMutation({mutationFn:ask,retry:false});
  const binding=useMutation({mutationFn:link,retry:false,onSuccess:()=>cache.invalidateQueries({queryKey:[context.scope]})});
  const bound=context.dialog?.project===project.id;
  function run(mode:"recall"|"reflect"){
    result.mutate({client:context.client,project:project.id,mode,query:query.trim(),from:from.trim(),to:to.trim()});
  }
  return <Box><Copy bold>{project.name}</Copy>
    <Copy>{project.summary||"Сводка ожидает подтверждённых источников."}</Copy>
    {!!project.updated&&<Copy muted>{"Обновлено "+when(project.updated)+(project.stale?" · Есть изменения в источниках":"")}</Copy>}
    <Originals scope={context.scope} client={context.client} project={project.id} dialog={context.dialog?.id}/>
    <Row>{project.sources.length>0&&<Button title={showSources?"Скрыть основания":"На чём основано"} onPress={()=>sources(!showSources)}/>}
      <Button title="Вопрос по объекту" onPress={()=>setSearch(!search)}/></Row>
    {showSources&&<Sources rows={project.sources}/>}
    {context.full&&context.dialog&&<Button title={bound?"Отвязать от диалога":"Привязать к диалогу"} disabled={binding.isPending}
      onPress={()=>{const d=context.dialog;if(d)binding.mutate({client:context.client,project:bound?"":project.id,dialog:d.id,revision:d.revision});}}/>}
    {binding.isError&&<Copy>Не удалось изменить привязку. Обновите сведения диалога.</Copy>}
    {search&&<View style={{gap:6}}>
      <Field label="Вопрос по этому объекту" value={query} change={setQuery}/>
      <Field label="С даты · ГГГГ-ММ-ДД" value={from} change={setFrom}/>
      <Field label="По дату · ГГГГ-ММ-ДД" value={to} change={setTo}/>
      <Row><Button title="Найти факты" disabled={!query.trim()||result.isPending} onPress={()=>run("recall")}/>
        <Button title="Обобщить" disabled={!query.trim()||!!from||!!to||result.isPending} onPress={()=>run("reflect")}/></Row>
      {result.isPending&&<Copy muted>Ищем в документах объекта…</Copy>}
      {result.isError&&<Copy>Не удалось получить ответ. Проверьте даты и повторите поиск.</Copy>}
      {result.data&&<>{!!result.data.text&&<Copy>{result.data.text}</Copy>}
        {result.data.sources.length?<Sources rows={result.data.sources}/>:<Copy>Подтверждённых сведений по запросу пока нет.</Copy>}</>}
    </View>}
  </Box>;
}

export function MemoryDetails(props:Context&{hasProjects:boolean}){
  const [open,setOpen]=useState(!!props.dialog&&props.hasProjects),[selected,choose]=useState<Evidence|null>(null),[name,setName]=useState("");
  const read=useRpc(evidenceRpc),create=useRpc(projectRpc),cache=useQueryClient();
  const detail=useQuery({queryKey:[props.scope,"evidence",props.client,props.dialog?.id||""],queryFn:()=>read({client:props.client,dialog:props.dialog?.id}),
    enabled:open,staleTime:0,gcTime:0,retry:false,refetchInterval:open&&props.hasProjects?60000:false});
  const save=useMutation({mutationFn:create,retry:false,onSuccess:async()=>{
    choose(null);setName("");await cache.invalidateQueries({queryKey:[props.scope]});
  }});
  return <View style={{gap:6}}>
    <Originals scope={props.scope} client={props.client} dialog={props.dialog?.id}/>
    <Button title={open?"Свернуть":props.hasProjects?"Сводка по объекту и основания":"На чём основано"} onPress={()=>setOpen(!open)}/>
    {open&&<>{detail.isPending&&<Copy muted>Читаем источники…</Copy>}
      {detail.isError&&<Button title="Повторить загрузку источников" onPress={()=>void detail.refetch()}/>}
      {detail.data&&!detail.isError&&<>
        {detail.data.projects.map(p=><ObjectView key={p.id} project={p} context={props}/>)}
        <Sources rows={detail.data.sources} choose={props.full?choose:undefined}/>
        {!detail.data.projects.length&&!detail.data.sources.length&&<Copy muted>Доступных подтверждающих фрагментов пока нет.</Copy>}
      </>}
      {selected&&props.full&&<Box><Copy>{selected.title}</Copy>
        <Field label="Название объекта" value={name} change={setName}/>
        <Row>{detail.data?.projects.map(p=><Button key={p.id} title={p.name} onPress={()=>setName(p.name)}/>)}</Row>
        <Row><Button primary title="Сохранить привязку" disabled={!name.trim()||save.isPending}
          onPress={()=>save.mutate({client:props.client,name,source:selected.source})}/><Button title="Отмена" onPress={()=>choose(null)}/></Row>
        {save.isError&&<Copy>Не удалось привязать источник. Проверьте объект и повторите.</Copy>}
      </Box>}
    </>}
  </View>;
}
