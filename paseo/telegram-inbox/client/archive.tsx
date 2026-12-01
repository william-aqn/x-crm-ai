import {useOfficeI18n, labelKey} from "./i18n";
import {useState} from "react";
import {View} from "react-native";
import {useRpc} from "@getpaseo/plugin/client";
import {useQuery} from "@tanstack/react-query";
import {archiveRpc,archiveSummaryRpc} from "../shared/memory";
import {Box,Button,Copy,Field,Row,Title} from "./controls";
import {ObjectView} from "./memory";

const reasons={
  no_site:"archive.noSite",unit_missing:"archive.unitMissing",
  ambiguous:"archive.ambiguous",conflict:"archive.conflict",
  file_only:"archive.fileOnly",multiple:"archive.multiple",
  source_quality:"archive.sourceQuality",supplier:"archive.supplier",
  general:"archive.general",template:"archive.template",
  partial:"archive.partial",
} as const;
const reference=new Set(["supplier","general","template"]);
const directionLabel={sale:"archive.sale",purchase:"archive.purchase",internal:"archive.internal",other:null,unknown:null} as const;
const tabs={projects:"archive.projects",review:"archive.review",other:"archive.other"} as const;
type Tab=keyof typeof tabs;

export function Archive({scope,close}:{scope:string;close:()=>void}){
  const {tr, when, locale}=useOfficeI18n();
  const [tab,setTab]=useState<Tab>("projects");
  const [filter,setFilter]=useState(""),[limit,setLimit]=useState(25),[selected,select]=useState("");
  const load=useRpc(archiveRpc),summary=useRpc(archiveSummaryRpc);
  const index=useQuery({queryKey:[scope,"archive"],queryFn:()=>load({}),gcTime:0,retry:false});
  const detail=useQuery({queryKey:[scope,"archive-summary",selected],queryFn:()=>summary({project:selected}),
    enabled:!!selected,refetchInterval:selected?60000:false,gcTime:0,retry:false});
  if(index.isPending)return <Copy muted>{tr("archive.loading")}</Copy>;
  if(index.isError)return <Row><Button title={tr("archive.backToCustomers")} onPress={close}/><Button title={tr("common.retryLoad")} onPress={()=>void index.refetch()}/></Row>;
  const {projects,documents,updated}=index.data;
  const current=projects.find(p=>p.id===selected);
  if(current){
    const files=documents.filter(d=>d.project===current.id||d.sections.includes(current.id));
    return <View style={{gap:8}}><Row><Button title={tr("archive.backToProjects")} onPress={()=>select("")}/></Row>
      <Copy>{current.own_buyer?tr("archive.groupBuyer",{name:current.customer}):current.customer||tr("archive.unknownBuyer")}</Copy>
      {detail.data?<ObjectView project={detail.data} context={{scope,client:current.client,full:true}}/>:
        <><Title>{current.name}</Title>{detail.isPending?<Copy muted>{tr("archive.loadingSummary")}</Copy>:<Button title={tr("archive.retrySummary")} onPress={()=>void detail.refetch()}/>}</>}
      <Copy bold>{tr("archive.documents",{count:files.length})}</Copy>
      {files.map(d=>{
        const bindings=detail.data?.bindings.filter(row=>row.source===d.source)||[];
        return <Box key={d.source}><Copy bold>{d.title}</Copy>{bindings.map((b,i)=><View key={i}>
          {!!b.direction&&directionLabel[b.direction]&&<Copy bold>{tr(directionLabel[b.direction]!)}</Copy>}
          {!!b.site&&<Copy>{b.site}</Copy>}{!!b.buyer&&b.buyer!==b.site&&<Copy>{b.buyer}</Copy>}</View>)}</Box>;
      })}
    </View>;
  }
  const term=filter.trim().toLocaleLowerCase(locale);
  const matches=(...values:string[])=>values.some(x=>x.toLocaleLowerCase(locale).includes(term));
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
  return <View style={{gap:8}}><Row><Button title={tr("archive.backToCustomers")} onPress={close}/><Title>{tr("archive.title")}</Title></Row>
    {!!updated&&<Copy muted>{tr("archive.reviewed",{when:when(updated),count:documents.length})}</Copy>}
    <Field label={tr("archive.search")} value={filter} change={v=>{setFilter(v);setLimit(25);}}/>
    <Row>{(Object.keys(tabs) as Tab[]).map(k=><Button key={k} title={tr(tabs[k])+" · "+counts[k]} primary={tab===k} onPress={()=>{setTab(k);setLimit(25);}}/>)}</Row>
    {tab==="projects"?shown.slice(0,limit).map(p=><Box key={p.id}><Button title={p.name} onPress={()=>select(p.id)}/>
      <Copy muted>{p.own_buyer?tr("archive.groupBuyer",{name:p.customer}):p.customer||tr("archive.unknownBuyer")}</Copy>
      {(labels.get(p.name)||0)>1&&<Copy muted>{documents.find(d=>d.project===p.id)?.title}</Copy>}</Box>):
      listing.slice(0,limit).map(d=><Box key={d.source}><Copy bold>{d.title}</Copy>
        {!!(d.site||d.buyer)&&<Copy>{[d.site,d.buyer].filter(Boolean).join(" · ")}</Copy>}
        <Copy muted>{tr(labelKey(reasons,d.reason)||"archive.reviewSources")}</Copy>
        {projects.filter(p=>d.sections.includes(p.id)).map(p=><Button key={p.id} title={p.name} onPress={()=>select(p.id)}/>)}</Box>)}
    {!counts[tab]&&<Copy muted>{tr("archive.empty")}</Copy>}
    {counts[tab]>limit&&<Button title={tr("common.showMore")} onPress={()=>setLimit(limit+25)}/>}
  </View>;
}
