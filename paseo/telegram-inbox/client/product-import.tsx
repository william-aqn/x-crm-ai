import {useRef,useState} from "react";
import {ScrollView,View} from "react-native";
import {useMutation,useQuery,useQueryClient} from "@tanstack/react-query";
import {openExternalUrl,useComposer,useRpc,type PluginScreenProps,type PluginTimelineItemProps} from "@getpaseo/plugin/client";
import {Action} from "@getpaseo/plugin/client/ui";
import {approveImportRpc,importStateRpc,openImportReviewRpc,resumeImportRpc,startImportRpc,stateSchema,target,type ImportAccessMode} from "../shared/product-import";
import {Box,Button,Copy,Field,Palette,Row,Title} from "./controls";
import {Check} from "./product-edit";
import {useOfficeI18n} from "./i18n";

export function ImportForm({openAgent,close}:{openAgent?: (id:string)=>void;close:()=>void}) {
  const {tr,locale,statusText}=useOfficeI18n();
  const [urls,setUrls]=useState(""),[comment,setComment]=useState("");
  const [error,setError]=useState("");
  const start=useMutation({mutationFn:useRpc(startImportRpc),retry:false});
  const attempt=useRef({key:"",task:""}),busy=useRef(false);
  async function submit(accessMode:ImportAccessMode) {
    if(busy.current)return;
    let sources:string[];
    try {
      sources=[...new Set(urls.trim().split(/\s+/).map(item=>{
        const u=new URL(item);
        if(!["https:","http:"].includes(u.protocol)||!u.hostname.includes(".")||u.username||u.password||u.port)throw Error();
        return u.href;
      }))];
      if(sources.length>15||sources.some(u=>u.length>1800))throw Error();
    } catch {setError(tr("products.invalidUrls"));return;}
    const body={urls:sources,comment:comment.trim(),language:locale,access_mode:accessMode};
    const key=JSON.stringify(body);
    if(attempt.current.key!==key)attempt.current={key,task:Array.from({length:32},()=>Math.floor(Math.random()*16).toString(16)).join("")};
    busy.current=true;setError("");
    try {const result=await start.mutateAsync({...body,task:attempt.current.task});
      if(openAgent){openAgent(result.agent);close();}else setError(tr("products.chatInSidebar"));}
    catch(e){setError(statusText(e instanceof Error?e.message:"")||tr("products.importFailed"));}
    finally {busy.current=false;}
  }
  return <ScrollView keyboardShouldPersistTaps="handled" style={{flex:1,minHeight:0}} contentContainerStyle={{gap:10,paddingBottom:16}}>
    <Title>{tr("products.addProduct")}</Title>
    <Copy>{tr("products.linksHelp")}</Copy>
    <Field label={tr("products.sourceLinks")} multi value={urls} change={s=>{if(!busy.current)setUrls(s.slice(0,28000));}}/>
    <Field label={tr("products.importComment")} multi value={comment} change={s=>{if(!busy.current)setComment(s.slice(0,2500));}}/>
    <Copy muted>{tr("products.importAccessHelp")}</Copy>
    {!!error&&<Copy>{error}</Copy>}
    <Row><Button primary title={tr(start.isPending&&start.variables?.access_mode==="full-access"?"products.openingChat":"products.addWithFullAccess")}
        disabled={!urls.trim()||start.isPending} onPress={()=>void submit("full-access")}/>
      <Button title={tr(start.isPending&&start.variables?.access_mode==="auto"?"products.openingChat":"products.addWithPrompts")}
        disabled={!urls.trim()||start.isPending} onPress={()=>void submit("auto")}/>
      <Button title={tr("common.cancel")} disabled={start.isPending} onPress={close}/></Row>
  </ScrollView>;
}

type ReviewProps=PluginTimelineItemProps<{task:string;revision:number}>;
type ReviewTarget=ReturnType<typeof target.parse>;
type ReviewState=ReturnType<typeof stateSchema.parse>;

export function ImportReviewControl({hostId,open}:{hostId:string;open:(job:ReviewTarget)=>void}) {
  const composer=useComposer();
  const task=composer.agent.metadata.xcrmProductImport;
  if(composer.context!=="agent" || typeof task!=="string" || !/^[a-f0-9]{32}$/.test(task))return null;
  return <ReviewAction key={task} hostId={hostId} task={task} open={open}/>;
}
function ReviewAction({hostId,task,open}:{hostId:string;task:string;open:(job:ReviewTarget)=>void}) {
  const {tr}=useOfficeI18n();
  const locate=useRpc(openImportReviewRpc);
  // Opening an existing import also restores proposals folded by older Paseo clients.
  const entry=useQuery({queryKey:["xcrm-import-entry",hostId,task],queryFn:()=>locate({task}),retry:false,staleTime:60000});
  return <Action title={tr("products.chooseProducts")} icon="ListChecks" onPress={async()=>{
    const job=entry.data || (await entry.refetch({throwOnError:true})).data;
    if(job)open(job);
  }}/>;
}
export function ImportReviewScreen(props:PluginScreenProps) {
  const {tr}=useOfficeI18n();
  const job=target.safeParse(props.params);
  return <Palette.Provider value={props.theme.colors}>
    <ScrollView style={{flex:1,backgroundColor:props.theme.colors.surface0}} contentContainerStyle={{padding:props.layout.compact?10:18}}>
      {job.success?<Review hostId={props.host.id} job={job.data}/>:<Copy>{tr("issue.import_missing")}</Copy>}
    </ScrollView>
  </Palette.Provider>;
}
export function ImportReview(props:ReviewProps) {
  return <Palette.Provider value={props.theme.colors}><Review hostId={props.host.id} job={{task:props.item.data.task,agent:props.agentId}}
    expectedRevision={props.item.data.revision}/></Palette.Provider>;
}
function Review({hostId,job,expectedRevision}:{hostId:string;job:ReviewTarget;expectedRevision?:number}) {
  const {tr,statusText}=useOfficeI18n();
  const read=useRpc(importStateRpc);
  const query=useQuery({queryKey:["xcrm-product-import",hostId,job.agent,job.task],queryFn:()=>read(job),retry:false,
    refetchInterval:q=>q.state.data?.stage==="done"&&q.state.data.selected.every(s=>q.state.data?.results[s]?.status!=="created"||!!q.state.data?.results[s]?.verification)?false:7000});
  const row=query.data;
  if(query.isError)return <Box><Copy>{statusText(query.error.message)}</Copy><Button title={tr("common.retry")} onPress={()=>void query.refetch()}/></Box>;
  if(!row)return <Copy muted>{tr("common.loading")}</Copy>;
  if(expectedRevision!==undefined && row.revision!==expectedRevision)return <Copy muted>{tr("products.olderReview")}</Copy>;
  if(row.stage==="collecting")return <Copy muted>{tr("products.collecting")}</Copy>;
  return <ReviewChoices key={row.id+"-"+row.revision} row={row} refresh={()=>void query.refetch()}/>;
}
function ReviewChoices({row,refresh}:{row:ReviewState;refresh:()=>void}) {
  const {tr,statusText}=useOfficeI18n();
  const [selected,setSelected]=useState<string[]>([]),[error,setError]=useState("");
  const approve=useRpc(approveImportRpc),resume=useRpc(resumeImportRpc);
  const job={task:row.id,agent:row.agent};
  const cache=useQueryClient();
  const work=useMutation({mutationFn:async(again:boolean)=>again?resume(job):approve({...job,revision:row.revision,skus:selected}),retry:false,
    onSuccess:result=>{setError(result.dispatched?"":tr("products.resumeHelp"));refresh();void cache.invalidateQueries({predicate:q=>q.queryKey[1]==="site-products"});},
    onError:e=>{setError(statusText(e.message));refresh();}});
  const editing=row.stage==="review",skus=editing?selected:row.selected;
  const showResume=!editing&&row.selected.some(s=>!row.results[s]||(row.results[s].status==="created"&&row.results[s].verification!=="verified"));
  return <Box><Copy bold>{tr("products.reviewTitle")}</Copy><Copy>{row.summary}</Copy>
    {row.candidates.map(c=>{
      const saved=row.results[c.sku];
      return <View key={c.sku} style={{gap:2,paddingVertical:4}}>
        <Check title={c.name} checked={skus.includes(c.sku)} disabled={!editing||c.exists||work.isPending}
          onPress={()=>setSelected(current=>current.includes(c.sku)?current.filter(s=>s!==c.sku):[...current,c.sku])}/>
        <Copy>{[c.sku,c.category,c.price===null?tr("products.noPrice"):c.price+" ₽",tr(c.is_published?"products.visible":"products.hidden")].join(" · ")}</Copy>
        <Copy muted>{c.summary}</Copy>
        <Row><Button title={tr("products.openSource")} onPress={()=>void openExternalUrl(c.source).catch(()=>setError(tr("products.linkFailed")))}/>
          {!!saved?.admin_url&&<Button title={tr("products.openAdmin")} onPress={()=>void openExternalUrl(saved.admin_url!).catch(()=>setError(tr("products.linkFailed")))}/>}</Row>
        {c.exists&&<Copy muted>{tr("products.existingSku")}</Copy>}
        {saved&&<Copy bold>{tr(saved.status==="created"?(saved.verification==="verified"?"products.importVerified":
          saved.verification?"products.checkIncomplete":"products.importCreated"):saved.status==="invalid"?"products.importInvalid":"products.existingSku")}</Copy>}
      </View>;
    })}
    {!!error&&<Copy>{error}</Copy>}
    {editing&&row.candidates.some(c=>!c.exists)&&<Row><Button primary title={tr("products.confirmSelected",{count:selected.length})}
      disabled={!selected.length||work.isPending} onPress={()=>work.mutate(false)}/></Row>}
    {showResume&&<Row><Button title={tr("products.resumeImport")} disabled={work.isPending} onPress={()=>work.mutate(true)}/></Row>}
  </Box>;
}
