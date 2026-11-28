import {useState} from "react";
import {View} from "react-native";
import {useRpc} from "@getpaseo/plugin/client";
import {useQuery} from "@tanstack/react-query";
import {archiveRpc,archiveSummaryRpc} from "../shared/memory";
import {Box,Button,Copy,Field,Row,Title,when} from "./controls";
import {ObjectView} from "./memory";

const reasons:Record<string,string>={
  no_site:"В документе не указан конкретный объект",unit_missing:"Не удалось установить помещение",
  ambiguous:"Есть несколько возможных соответствий",conflict:"Реквизиты источников расходятся",
  file_only:"Название есть только в имени файла или его описании",multiple:"В документе несколько объектов",
  source_quality:"Недостаточно читаемых реквизитов",supplier:"Материал поставщика",
  general:"Справочный или внутренний материал",template:"Образец или учебный документ",
  partial:"Отдельные фрагменты привязаны к объектам",
};
const reference=new Set(["supplier","general","template"]);
const directionLabel={sale:"Наша продажа",purchase:"Наша закупка",internal:"Внутри группы",other:"",unknown:""};
const tabs={projects:"Объекты",review:"Нужна сверка",other:"Прочие материалы"};
type Tab=keyof typeof tabs;

export function Archive({scope,close}:{scope:string;close:()=>void}){
  const [tab,setTab]=useState<Tab>("projects");
  const [filter,setFilter]=useState(""),[limit,setLimit]=useState(25),[selected,select]=useState("");
  const load=useRpc(archiveRpc),summary=useRpc(archiveSummaryRpc);
  const index=useQuery({queryKey:[scope,"archive"],queryFn:()=>load({}),gcTime:0,retry:false});
  const detail=useQuery({queryKey:[scope,"archive-summary",selected],queryFn:()=>summary({project:selected}),
    enabled:!!selected,refetchInterval:selected?60000:false,gcTime:0,retry:false});
  if(index.isPending)return <Copy muted>Загружаем архив…</Copy>;
  if(index.isError)return <Row><Button title="К клиентам" onPress={close}/><Button title="Повторить загрузку" onPress={()=>void index.refetch()}/></Row>;
  const {projects,documents,updated}=index.data;
  const current=projects.find(p=>p.id===selected);
  if(current){
    const files=documents.filter(d=>d.project===current.id||d.sections.includes(current.id));
    return <View style={{gap:8}}><Row><Button title="К объектам" onPress={()=>select("")}/></Row>
      <Copy>{current.own_buyer?"Покупатель из нашей группы · "+current.customer:current.customer||"Заказчик не установлен"}</Copy>
      {detail.data?<ObjectView project={detail.data} context={{scope,client:current.client,full:true}}/>:
        <><Title>{current.name}</Title>{detail.isPending?<Copy muted>Читаем сводку…</Copy>:<Button title="Повторить загрузку сводки" onPress={()=>void detail.refetch()}/>}</>}
      <Copy bold>{"Документы · "+files.length}</Copy>
      {files.map(d=>{
        const bindings=detail.data?.bindings.filter(row=>row.source===d.source)||[];
        return <Box key={d.source}><Copy bold>{d.title}</Copy>{bindings.map((b,i)=><View key={i}>
          {!!b.direction&&!!directionLabel[b.direction]&&<Copy bold>{directionLabel[b.direction]}</Copy>}
          {!!b.site&&<Copy>{b.site}</Copy>}{!!b.buyer&&b.buyer!==b.site&&<Copy>{b.buyer}</Copy>}</View>)}</Box>;
      })}
    </View>;
  }
  const term=filter.trim().toLocaleLowerCase();
  const matches=(...values:string[])=>values.some(x=>x.toLocaleLowerCase().includes(term));
  const files=documents.filter(d=>matches(d.title,d.buyer,d.site));
  const fileProjects=new Set(files.map(d=>d.project));
  files.forEach(d=>d.sections.forEach(pid=>fileProjects.add(pid)));
  const shown=projects.filter(p=>matches(p.name,p.customer)||fileProjects.has(p.id));
  const labels=new Map<string,number>();
  projects.forEach(p=>labels.set(p.name,(labels.get(p.name)||0)+1));
  const review=files.filter(d=>!d.project&&!reference.has(d.reason));
  const other=files.filter(d=>!d.project&&reference.has(d.reason));
  const listing=tab==="other"?other:review;
  const counts={projects:shown.length,review:review.length,other:other.length};
  return <View style={{gap:8}}><Row><Button title="К клиентам" onPress={close}/><Title>Объекты из архива</Title></Row>
    {!!updated&&<Copy muted>{"Сверка "+when(updated)+" · документов "+documents.length}</Copy>}
    <Field label="Найти объект, заказчика или документ" value={filter} change={v=>{setFilter(v);setLimit(25);}}/>
    <Row>{(Object.keys(tabs) as Tab[]).map(k=><Button key={k} title={tabs[k]+" · "+counts[k]} primary={tab===k} onPress={()=>{setTab(k);setLimit(25);}}/>)}</Row>
    {tab==="projects"?shown.slice(0,limit).map(p=><Box key={p.id}><Button title={p.name} onPress={()=>select(p.id)}/>
      <Copy muted>{p.own_buyer?"Покупатель из нашей группы · "+p.customer:p.customer||"Заказчик не установлен"}</Copy>
      {(labels.get(p.name)||0)>1&&<Copy muted>{documents.find(d=>d.project===p.id)?.title}</Copy>}</Box>):
      listing.slice(0,limit).map(d=><Box key={d.source}><Copy bold>{d.title}</Copy>
        {!!(d.site||d.buyer)&&<Copy>{[d.site,d.buyer].filter(Boolean).join(" · ")}</Copy>}
        <Copy muted>{reasons[d.reason]||"Требуется сверка источников"}</Copy>
        {projects.filter(p=>d.sections.includes(p.id)).map(p=><Button key={p.id} title={p.name} onPress={()=>select(p.id)}/>)}</Box>)}
    {!counts[tab]&&<Copy muted>Записей нет.</Copy>}
    {counts[tab]>limit&&<Button title="Показать ещё" onPress={()=>setLimit(limit+25)}/>}
  </View>;
}
