import {useOfficeI18n} from "./i18n";
import {useState} from "react";
import {View} from "react-native";
import {useRpc} from "@getpaseo/plugin/client";
import {useMutation,useQuery,useQueryClient} from "@tanstack/react-query";
import {evidenceRpc,memoryQueryRpc,projectRpc,projectLinkRpc,type Evidence,type ObjectSummary} from "../shared/memory";
import {Box,Button,Copy,Field,Row} from "./controls";
import {Originals} from "./originals";

type Context={scope:string;client:string;full:boolean;dialog?:{id:string;revision:number;project:string}};

function Sources({rows,choose}:{rows:Evidence[];choose?:(s:Evidence)=>void}){
  const {tr}=useOfficeI18n();
  return <View style={{gap:6}}>{rows.map((row,i)=><Box key={row.source+"-"+row.page+"-"+i}>
    {!!row.fact&&row.fact!==row.title&&<Copy bold>{row.fact}</Copy>}
    <Copy>{row.title}</Copy>
    <Copy muted>{[row.date,row.page>0?tr("memory.passage",{number:row.page}):""].filter(Boolean).join(" · ")}</Copy>
    <Copy>{row.excerpt}</Copy>
    {choose&&<Button title={tr("memory.linkDocument")} onPress={()=>choose(row)}/>}
  </Box>)}</View>;
}

export function ObjectView({project,context}:{project:ObjectSummary;context:Context}){
  const {tr, when}=useOfficeI18n();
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
    <Copy>{project.summary||tr("memory.awaitingSources")}</Copy>
    {!!project.updated&&<Copy muted>{tr("memory.updated",{when:when(project.updated)})+(project.stale?tr("memory.sourcesChanged"):"")}</Copy>}
    <Originals scope={context.scope} client={context.client} project={project.id} dialog={context.dialog?.id}/>
    <Row>{project.sources.length>0&&<Button title={showSources?tr("memory.hideSources"):tr("memory.evidence")} onPress={()=>sources(!showSources)}/>}
      <Button title={tr("memory.projectQuestion")} onPress={()=>setSearch(!search)}/></Row>
    {showSources&&<Sources rows={project.sources}/>}
    {context.full&&context.dialog&&<Button title={bound?tr("memory.unlinkDialog"):tr("memory.linkDialog")} disabled={binding.isPending}
      onPress={()=>{const d=context.dialog;if(d)binding.mutate({client:context.client,project:bound?"":project.id,dialog:d.id,revision:d.revision});}}/>}
    {binding.isError&&<Copy>{tr("memory.dialogLinkFailed")}</Copy>}
    {search&&<View style={{gap:6}}>
      <Field label={tr("memory.question")} value={query} change={setQuery}/>
      <Field label={tr("memory.from")} value={from} change={setFrom}/>
      <Field label={tr("memory.through")} value={to} change={setTo}/>
      <Row><Button title={tr("memory.findFacts")} disabled={!query.trim()||result.isPending} onPress={()=>run("recall")}/>
        <Button title={tr("memory.reflect")} disabled={!query.trim()||!!from||!!to||result.isPending} onPress={()=>run("reflect")}/></Row>
      {result.isPending&&<Copy muted>{tr("memory.searching")}</Copy>}
      {result.isError&&<Copy>{tr("memory.answerFailed")}</Copy>}
      {result.data&&<>{!!result.data.text&&<Copy>{result.data.text}</Copy>}
        {result.data.sources.length?<Sources rows={result.data.sources}/>:<Copy>{tr("customers.noMatches")}</Copy>}</>}
    </View>}
  </Box>;
}

export function MemoryDetails(props:Context&{hasProjects:boolean}){
  const {tr}=useOfficeI18n();
  const [open,setOpen]=useState(!!props.dialog&&props.hasProjects),[selected,choose]=useState<Evidence|null>(null),[name,setName]=useState("");
  const read=useRpc(evidenceRpc),create=useRpc(projectRpc),cache=useQueryClient();
  const detail=useQuery({queryKey:[props.scope,"evidence",props.client,props.dialog?.id||""],queryFn:()=>read({client:props.client,dialog:props.dialog?.id}),
    enabled:open,staleTime:0,gcTime:0,retry:false,refetchInterval:open&&props.hasProjects?60000:false});
  const save=useMutation({mutationFn:create,retry:false,onSuccess:async()=>{
    choose(null);setName("");await cache.invalidateQueries({queryKey:[props.scope]});
  }});
  return <View style={{gap:6}}>
    <Originals scope={props.scope} client={props.client} dialog={props.dialog?.id}/>
    <Button title={open?tr("common.collapse"):props.hasProjects?tr("memory.summaryEvidence"):tr("memory.evidence")} onPress={()=>setOpen(!open)}/>
    {open&&<>{detail.isPending&&<Copy muted>{tr("memory.loadingSources")}</Copy>}
      {detail.isError&&<Button title={tr("memory.retrySources")} onPress={()=>void detail.refetch()}/>}
      {detail.data&&!detail.isError&&<>
        {detail.data.projects.map(p=><ObjectView key={p.id} project={p} context={props}/>)}
        <Sources rows={detail.data.sources} choose={props.full?choose:undefined}/>
        {!detail.data.projects.length&&!detail.data.sources.length&&<Copy muted>{tr("memory.noEvidence")}</Copy>}
      </>}
      {selected&&props.full&&<Box><Copy>{selected.title}</Copy>
        <Field label={tr("memory.projectName")} value={name} change={setName}/>
        <Row>{detail.data?.projects.map(p=><Button key={p.id} title={p.name} onPress={()=>setName(p.name)}/>)}</Row>
        <Row><Button primary title={tr("memory.saveLink")} disabled={!name.trim()||save.isPending}
          onPress={()=>save.mutate({client:props.client,name,source:selected.source})}/><Button title={tr("common.cancel")} onPress={()=>choose(null)}/></Row>
        {save.isError&&<Copy>{tr("memory.sourceLinkFailed")}</Copy>}
      </Box>}
    </>}
  </View>;
}
