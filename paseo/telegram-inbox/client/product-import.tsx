import {useRef,useState} from "react";
import {Image,ScrollView,View} from "react-native";
import {useMutation,useQuery,useQueryClient} from "@tanstack/react-query";
import {openExternalUrl,useComposer,useRpc,type PluginScreenProps,type PluginTimelineItemProps} from "@getpaseo/plugin/client";
import {Action} from "@getpaseo/plugin/client/ui";
import {approveImportRpc,importStateRpc,needsImportWork,openImportReviewRpc,resumeImportRpc,startImportRpc,target,type ImportAccessMode,type ImportReferenceChange,type ReviewState} from "../shared/product-import";
import {Box,Button,Copy,Field,Palette,Row,Title} from "./controls";
import {Check} from "./product-edit";
import {useOfficeI18n} from "./i18n";
import {useImportWorkbook} from "./import-workbook";

export function ImportForm({openAgent,close}:{openAgent?: (id:string)=>void;close:()=>void}) {
  const {tr,locale,statusText}=useOfficeI18n();
  const [urls,setUrls]=useState(""),[comment,setComment]=useState("");
  const [error,setError]=useState("");
  const start=useMutation({mutationFn:useRpc(startImportRpc),retry:false});
  const file=useImportWorkbook(start.isPending);
  const modes:ImportAccessMode[]=file.attached?["auto","full-access"]:["full-access","auto"];
  const startLabel=file.attached?{auto:"products.startSheets","full-access":"products.startSheetsFull"} as const:
    {auto:"products.addWithPrompts","full-access":"products.addWithFullAccess"} as const;
  const attempt=useRef({key:"",task:""}),busy=useRef(false);
  async function submit(accessMode:ImportAccessMode) {
    if(busy.current||file.waiting)return;
    let sources:string[];
    try {
      sources=[...new Set((urls.trim()?urls.trim().split(/\s+/):[]).map(item=>{
        const u=new URL(item);
        if(!["https:","http:"].includes(u.protocol)||!u.hostname.includes(".")||u.username||u.password||u.port)throw Error();
        return u.href;
      }))];
      if((!sources.length&&!file.selection)||sources.length>15||sources.some(u=>u.length>1800))throw Error();
    } catch {setError(tr("products.invalidUrls"));return;}
    const body={urls:sources,comment:comment.trim(),language:locale,access_mode:accessMode,workbook:file.selection};
    const key=JSON.stringify(body);
    if(attempt.current.key!==key)attempt.current={key,task:Array.from({length:32},()=>Math.floor(Math.random()*16).toString(16)).join("")};
    busy.current=true;setError("");
    try {const result=await start.mutateAsync({...body,task:attempt.current.task});
      if(openAgent){openAgent(result.agent);close();}else setError(tr(file.selection?"products.priceChatInSidebar":"products.chatInSidebar"));}
    catch(e){setError(statusText(e instanceof Error?e.message:"")||tr("products.importFailed"));}
    finally {busy.current=false;}
  }
  return <ScrollView keyboardShouldPersistTaps="handled" style={{flex:1,minHeight:0}} contentContainerStyle={{gap:10,paddingBottom:16}}>
    <Title>{tr("products.addProduct")}</Title>
    <Copy>{tr("products.linksHelp")}</Copy>
    <Field label={tr("products.sourceLinks")} multi value={urls} change={s=>{if(!busy.current)setUrls(s.slice(0,28000));}}/>
    {file.input}
    <Field label={tr("products.importComment")} multi value={comment} change={s=>{if(!busy.current)setComment(s.slice(0,2500));}}/>
    <Copy muted>{tr("products.importAccessHelp")}</Copy>
    {!!error&&<Copy>{error}</Copy>}
    <Row>{modes.map((mode,index)=><Button key={mode} primary={index===0}
        title={tr(start.isPending&&start.variables?.access_mode===mode?"products.openingChat":startLabel[mode])}
        disabled={(!urls.trim()&&!file.selection)||file.waiting||start.isPending} onPress={()=>void submit(mode)}/>)}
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
    const job=(await entry.refetch({throwOnError:true})).data;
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
  if(row.stage==="collecting")return <Copy muted>{tr(row.brief.workbook?"products.preparingPrices":"products.collecting")}</Copy>;
  return <ReviewChoices key={row.id+"-"+row.revision} row={row} openChat={openChat} refresh={()=>void query.refetch()}/>;
}
function ReferenceChanges({changes}:{changes:ImportReferenceChange[]}) {
  const {tr}=useOfficeI18n();
  if(!changes.length)return null;
  return <View style={{gap:2,paddingVertical:4}}>
    <Copy bold>{tr("products.importReferences")}</Copy>
    {changes.map((change,index)=><Copy muted key={index}>{
      change.op==="ensure_category"?tr("products.importNewCategory",{name:change.name??"",slug:change.slug??"",
        catalog:tr(change.show_in_catalog===false?"products.importNo":"products.importYes"),
        home:tr(change.show_in_navigation?"products.importYes":"products.importNo")}):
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
  const [page,setPage]=useState(0);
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
  const workbook=!!row.brief.workbook,enrichment=!!row.brief.enrichment,issues=row.issues??[],notes=row.enrichment_issues??[];
  const paginated=workbook||enrichment;
  const actionable=row.candidates.filter(c=>!c.exists||c.action==="price"||c.action==="enrich");
  const start=page*25,end=start+25,pages=Math.ceil((row.candidates.length+issues.length+notes.length)/25);
  const visible=paginated?row.candidates.slice(start,end):row.candidates;
  const issueLabels={headers:"products.sheetHeaders",price:"products.sheetPrice",sku:"products.sheetSku",kit:"products.sheetKit",
    duplicate:"products.sheetDuplicate",ambiguous:"products.sheetAmbiguous"} as const;
  return <Box><Copy bold>{row.workbook_name||tr("products.reviewTitle")}</Copy>{!!row.summary&&<Copy>{row.summary}</Copy>}
    {enrichment&&<Copy>{tr("products.enrichmentTotals",{count:actionable.length,skipped:notes.length})}</Copy>}
    {workbook&&<>
      <Copy>{tr("products.workbookTotals",{create:row.candidates.filter(c=>c.action==="create").length,
        update:row.candidates.filter(c=>c.action==="price").length,same:row.candidates.filter(c=>c.action==="unchanged").length,
        skipped:issues.length+row.candidates.filter(c=>c.action==="conflict").length})}</Copy>
    </>}
    {paginated&&editing&&!!actionable.length&&<Row>
        <Button title={tr("products.selectChanges")} disabled={!!working} onPress={()=>setSelected(actionable.map(c=>c.sku))}/>
        {workbook&&<Button title={tr("products.selectPrices")} disabled={!!working} onPress={()=>setSelected(actionable.filter(c=>c.action==="price").map(c=>c.sku))}/>}
        <Button title={tr("products.clearSelection")} disabled={!!working||!selected.length} onPress={()=>setSelected([])}/>
      </Row>}
    {visible.map(c=>{
      const saved=row.results[c.sku];
      return <View key={c.sku} style={{gap:2,paddingVertical:4}}>
        <Check title={c.name} checked={skus.includes(c.sku)} disabled={!editing||(c.exists&&c.action!=="price"&&c.action!=="enrich")||!!working}
          onPress={()=>setSelected(current=>current.includes(c.sku)?current.filter(s=>s!==c.sku):[...current,c.sku])}/>
        <Copy>{[c.sku,c.category,c.action==="price"?tr("products.priceChange",{before:c.old_price==null?tr("products.noPrice"):c.old_price+" ₽",after:c.price+" ₽"}):
          c.price===null?tr("products.noPrice"):c.price+" ₽",tr(c.is_published?"products.visible":"products.hidden")].join(" · ")}</Copy>
        {!!c.sheet&&<Copy muted>{c.sheet+" · "+c.row+(c.source_sku&&c.source_sku!==c.sku?" · "+c.source_sku:"")}</Copy>}
        <Copy muted>{c.summary}</Copy>
        {enrichment&&!!c.photo_url&&<Image source={{uri:c.photo_url}} resizeMode="contain" style={{width:180,height:130}} accessibilityLabel={c.name}/>}
        {enrichment&&c.specifications?.map((spec,index)=>{
          const old=c.old_specifications?.find(s=>spec.attribute?s.attribute===spec.attribute:s.name===spec.name);
          return <Copy key={index}>{spec.name+": "+(old?old.value+(old.unit?" "+old.unit:"")+" → ":"")+
            spec.value+(spec.unit?" "+spec.unit:"")}</Copy>;
        })}
        <ReferenceChanges changes={c.reference_changes}/>
        <Row>{!workbook&&<Button title={tr("products.openSource")} onPress={()=>void openExternalUrl(c.source).catch(()=>setError(tr("products.linkFailed")))}/>}
          {!!saved?.admin_url&&<Button title={tr("products.openAdmin")} onPress={()=>void openExternalUrl(saved.admin_url!).catch(()=>setError(tr("products.linkFailed")))}/>}</Row>
        {c.action&&<Copy muted>{tr(({create:"products.planCreate",price:"products.planPrice",enrich:"products.planEnrich",unchanged:enrichment?"products.specsSame":"products.planSame",conflict:"products.conflict"} as const)[c.action])}</Copy>}
        {!paginated&&c.exists&&<Copy muted>{tr("products.existingSku")}</Copy>}
        {saved&&<Copy bold>{tr(saved.status==="updated"?(enrichment?(saved.verification==="verified"?"products.enrichmentVerified":"products.enrichmentSaved"):
          saved.verification==="verified"?"products.priceVerified":"products.priceSaved"):
          saved.status==="conflict"?"products.conflict":saved.status==="created"?(saved.verification==="verified"?"products.importVerified":
          saved.verification?"products.checkIncomplete":"products.importCreated"):saved.status==="invalid"?"products.importInvalid":"products.existingSku")}</Copy>}
        {saved?.errors?.map((problem,index)=>problem.message?<Copy key={index}>{problem.message}</Copy>:null)}
        {saved?.status==="invalid"&&<Copy muted>{tr("products.importRetryHelp")}</Copy>}
      </View>;
    })}
    {workbook&&issues.slice(Math.max(0,start-row.candidates.length),Math.max(0,end-row.candidates.length)).map((i,n)=>
      <Copy muted key={n}>{[i.sheet,i.row||"",i.sku,i.price&&i.price+" ₽",tr(issueLabels[i.code])].filter(Boolean).join(" · ")}</Copy>)}
    {enrichment&&notes.slice(Math.max(0,start-row.candidates.length),Math.max(0,end-row.candidates.length)).map(note=>
      <Copy muted key={note.sku}>{note.sku+" · "+note.reason}</Copy>)}
    {paginated&&pages>1&&<Row><Button title={tr("products.previous")} disabled={!page} onPress={()=>setPage(page-1)}/>
      <Copy>{tr("products.page",{page:page+1,pages})}</Copy><Button title={tr("products.next")} disabled={page+1>=pages} onPress={()=>setPage(page+1)}/></Row>}
    {!!error&&<Copy>{error}</Copy>}
    {editing&&actionable.length>0&&<Row><Button primary title={tr(paginated?"products.applySelected":"products.confirmSelected",{count:selected.length})}
      disabled={!selected.length||!!working} onPress={submit}/></Row>}
    {work.isPending?<Copy muted>{tr("products.sendingSelection")}</Copy>:
      (unfinished||editing)&&working?<Copy muted>{tr("products.importWorking")}</Copy>:null}
    {!editing&&<Row>
      {unfinished&&!working&&<Button title={tr("products.resumeImport")} onPress={submit}/>}
      {openChat&&<Button title={tr("products.openImportChat")} onPress={openChat}/>}
    </Row>}
  </Box>;
}
