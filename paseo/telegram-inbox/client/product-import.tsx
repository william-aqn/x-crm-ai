import {useRef,useState} from "react";
import {ScrollView,View} from "react-native";
import {useMutation,useQuery,useQueryClient} from "@tanstack/react-query";
import {openExternalUrl,useComposer,useRpc,type PluginScreenProps,type PluginTimelineItemProps} from "@getpaseo/plugin/client";
import {Action} from "@getpaseo/plugin/client/ui";
import {approveImportRpc,importStateRpc,needsImportWork,openImportReviewRpc,resumeImportRpc,startImportRpc,target,type ImportAccessMode,type ImportReferenceChange,type ReviewState} from "../shared/product-import";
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
      {job.success?<Review hostId={props.host.id} job={job.data} openChat={props.navigation?
        ()=>props.navigation!.openAgent({agentId:job.data.agent,serverId:props.host.id}):undefined}/>:<Copy>{tr("issue.import_missing")}</Copy>}
    </ScrollView>
  </Palette.Provider>;
}
export function ImportReview(props:ReviewProps) {
  return <Palette.Provider value={props.theme.colors}><Review hostId={props.host.id} job={{task:props.item.data.task,agent:props.agentId}}
    expectedRevision={props.item.data.revision}/></Palette.Provider>;
}
function Review({hostId,job,expectedRevision,openChat}:{hostId:string;job:ReviewTarget;expectedRevision?:number;openChat?:()=>void}) {
  const {tr,statusText}=useOfficeI18n();
  const read=useRpc(importStateRpc);
  const query=useQuery({queryKey:["xcrm-product-import",hostId,job.agent,job.task],queryFn:()=>read(job),retry:false,
    refetchInterval:q=>q.state.data?.stage==="done"&&!needsImportWork(q.state.data)?false:7000});
  const row=query.data;
  if(query.isError)return <Box><Copy>{statusText(query.error.message)}</Copy><Button title={tr("common.retry")} onPress={()=>void query.refetch()}/></Box>;
  if(!row)return <Copy muted>{tr("common.loading")}</Copy>;
  if(expectedRevision!==undefined && row.revision!==expectedRevision)return <Copy muted>{tr("products.olderReview")}</Copy>;
  if(row.stage==="collecting")return <Copy muted>{tr("products.collecting")}</Copy>;
  return <ReviewChoices key={row.id+"-"+row.revision} row={row} openChat={openChat} refresh={()=>void query.refetch()}/>;
}
function ReferenceChanges({changes}:{changes:ImportReferenceChange[]}) {
  const {tr}=useOfficeI18n();
  if(!changes.length)return null;
  return <View style={{gap:2,paddingVertical:4}}>
    <Copy bold>{tr("products.importReferences")}</Copy>
    {changes.map((change,index)=><Copy muted key={index}>{
      change.op==="ensure_brand"?tr("products.importNewBrand",{name:change.name??""}):
      change.op==="ensure_color"?tr("products.importNewColor",{name:change.name??"",hex:change.hex??""}):
      change.op==="ensure_attribute"?tr("products.importNewAttribute",{name:change.name??"",
        type:tr(change.value_type==="number"?"products.importNumber":"products.importText"),unit:change.unit||tr("products.importNoUnit")}):
      tr("products.importAttributeCategory",{name:change.name??change.attribute??"",category:change.category??""})
    }</Copy>)}
    {changes.some(change=>change.op==="ensure_attribute")&&<Copy muted>{tr("products.importAttributeFilters")}</Copy>}
  </View>;
}
function ReviewChoices({row,refresh,openChat}:{row:ReviewState;refresh:()=>void;openChat?:()=>void}) {
  const {tr,statusText}=useOfficeI18n();
  const [selected,setSelected]=useState<string[]>([]),[error,setError]=useState("");
  const approve=useRpc(approveImportRpc),resume=useRpc(resumeImportRpc);
  const job={task:row.id,agent:row.agent};
  const cache=useQueryClient();
  const busy=useRef(false);
  const [accepted,setAccepted]=useState<string>();
  const editing=row.stage==="review",skus=editing?selected:row.selected;
  const action=editing?"approve":row.continuation?.attempt??"resume";
  type Choice={skus:string[]}|{attempt?:string};
  const work=useMutation({mutationFn:(choice:Choice)=>"skus" in choice?approve({...job,revision:row.revision,skus:choice.skus}):resume({...job,attempt:choice.attempt}),retry:false,
    onSuccess:(result,choice)=>{
      if(result.dispatched){setAccepted("skus" in choice?"approve":choice.attempt??"resume");openChat?.();}
      else setError(tr("products.resumeHelp"));
      void cache.invalidateQueries({predicate:q=>q.queryKey[1]==="site-products"});
    },
    onError:e=>setError(statusText(e.message)),
    onSettled:()=>{busy.current=false;refresh();}});
  function submit() {
    if(busy.current || accepted===action || (!editing && row.continuation?.working))return;
    busy.current=true;setError("");work.mutate(editing?{skus:selected}:{attempt:row.continuation?.attempt});
  }
  const working=work.isPending || accepted===action || row.continuation?.working;
  const unfinished=needsImportWork(row);
  return <Box><Copy bold>{tr("products.reviewTitle")}</Copy><Copy>{row.summary}</Copy>
    {row.candidates.map(c=>{
      const saved=row.results[c.sku];
      return <View key={c.sku} style={{gap:2,paddingVertical:4}}>
        <Check title={c.name} checked={skus.includes(c.sku)} disabled={!editing||c.exists||!!working}
          onPress={()=>setSelected(current=>current.includes(c.sku)?current.filter(s=>s!==c.sku):[...current,c.sku])}/>
        <Copy>{[c.sku,c.category,c.price===null?tr("products.noPrice"):c.price+" ₽",tr(c.is_published?"products.visible":"products.hidden")].join(" · ")}</Copy>
        <Copy muted>{c.summary}</Copy>
        <ReferenceChanges changes={c.reference_changes}/>
        <Row><Button title={tr("products.openSource")} onPress={()=>void openExternalUrl(c.source).catch(()=>setError(tr("products.linkFailed")))}/>
          {!!saved?.admin_url&&<Button title={tr("products.openAdmin")} onPress={()=>void openExternalUrl(saved.admin_url!).catch(()=>setError(tr("products.linkFailed")))}/>}</Row>
        {c.exists&&<Copy muted>{tr("products.existingSku")}</Copy>}
        {saved&&<Copy bold>{tr(saved.status==="created"?(saved.verification==="verified"?"products.importVerified":
          saved.verification?"products.checkIncomplete":"products.importCreated"):saved.status==="invalid"?"products.importInvalid":"products.existingSku")}</Copy>}
        {saved?.errors?.map((problem,index)=>problem.message?<Copy key={index}>{problem.message}</Copy>:null)}
        {saved?.status==="invalid"&&<Copy muted>{tr("products.importRetryHelp")}</Copy>}
      </View>;
    })}
    {!!error&&<Copy>{error}</Copy>}
    {editing&&row.candidates.some(c=>!c.exists)&&<Row><Button primary title={tr("products.confirmSelected",{count:selected.length})}
      disabled={!selected.length||!!working} onPress={submit}/></Row>}
    {work.isPending?<Copy muted>{tr("products.sendingSelection")}</Copy>:
      (unfinished||editing)&&working?<Copy muted>{tr("products.importWorking")}</Copy>:null}
    {!editing&&<Row>
      {unfinished&&!working&&<Button title={tr("products.resumeImport")} onPress={submit}/>}
      {openChat&&<Button title={tr("products.openImportChat")} onPress={openChat}/>}
    </Row>}
  </Box>;
}
