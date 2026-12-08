import {useEffect,useRef,useState} from "react";
import {Modal,Pressable,SafeAreaView,StyleSheet,Text,useWindowDimensions,View} from "react-native";
import {openExternalUrl,useRpc} from "@getpaseo/plugin/client";
import {Icon,ScrollView} from "@getpaseo/plugin/client/ui";
import {useMutation,useQuery,useQueryClient} from "@tanstack/react-query";
import {backupListRpc,closeEditorRpc,diagnoseEditorRpc,diffEditorRpc,editorJobsRpc,openPreviewRpc,publishEditorRpc,
  restoreBackupRpc,retryEditorRpc,startEditorRpc,testEditorRpc,type BackupRef,type EditorJob} from "../shared/site-editor";
import {Box,Button,Confirm,Copy,Row,Title,useColors} from "./controls";
import {useOfficeI18n} from "./i18n";
import {randomId} from "./agenda-change";
import {SiteTransfer} from "./site-transfer";

const steps = {checkout:"editor.checkout",chat:"editor.chat",snapshot:"editor.snapshot",refreshBackup:"editor.refreshBackup",backup:"editor.verifyBackup",
  docker:"editor.checkDocker",dockerImage:"editor.prepareImage",dockerStart:"editor.startContainer",downloadBackup:"editor.downloadBackup",
  build:"editor.build",restore:"editor.restore",migrations:"editor.migrations",sqlite:"editor.sqlite",mysql:"editor.mysql",
  pages:"editor.pages",browser:"editor.browser"} as const;
const backupDate = (stamp:string)=>stamp.replace(/^(....)(..)(..)T(..)(..)(..)Z$/, "$3.$2.$1 $4:$5:$6 UTC");

function DiagnosticChat({id,openAgent}:{id?:string;openAgent?:(id:string)=>void}) {
  const {tr,locale,statusText}=useOfficeI18n();
  const diagnose=useRpc(diagnoseEditorRpc),requestId=useRef("");
  const chat=useMutation({mutationFn:diagnose,retry:false});
  function launch() {
    if (!requestId.current) requestId.current=randomId();
    chat.mutate({id,requestId:requestId.current,language:locale.startsWith("ru")?"ru":"en"},{
      onSuccess:({agent})=>{requestId.current="";openAgent?.(agent);},
    });
  }
  return <View style={{alignItems:"flex-start",gap:4}}>
    <Button title={tr(id?"editor.diagnosticChat":"editor.setupHost")} disabled={chat.isPending} onPress={launch}/>
    {chat.error&&<Copy>{statusText(chat.error.message)}</Copy>}
    {chat.isSuccess&&!openAgent&&<Copy muted>{tr("editor.diagnosticInSidebar")}</Copy>}
  </View>;
}

function RetryNotice({retry,git}:{retry:NonNullable<EditorJob["retry"]>;git:boolean}) {
  const {tr}=useOfficeI18n();
  const [now,setNow]=useState(Date.now);
  useEffect(()=>{
    setNow(Date.now());
    const timer=setInterval(()=>setNow(Date.now()),1000);
    return ()=>clearInterval(timer);
  },[retry.at]);
  if (now>=retry.at) return <Copy>{tr("editor.retrying",{attempt:retry.attempt})}</Copy>;
  return <Copy>{tr(retry.reason==="network"?"editor.retryNetwork":git?"editor.retryGitIntegrity":"editor.retryIntegrity",
    {attempt:retry.attempt,seconds:Math.ceil((retry.at-now)/1000)})}</Copy>;
}

function BackupPicker({scope,value,stand,apply,cancel}:{scope:string;value?:BackupRef;stand?:EditorJob;
  apply:(backup?:BackupRef)=>void;cancel:()=>void}) {
  const {tr,statusText} = useOfficeI18n(),read = useRpc(backupListRpc);
  const [picked,setPicked] = useState(value);
  const list = useQuery({queryKey:[scope,"editor-backups"],queryFn:()=>read({}),retry:false,refetchOnMount:"always"});
  const data = list.data;
  const matches = (item:{stamp:string;version:string})=>!!picked && picked.scope===data?.scope &&
    picked.stamp===item.stamp && picked.version===item.version;
  const missing = !!picked && !!data && !data.backups.some(matches);
  return <Box><Copy bold>{tr("editor.chooseBackup")}{stand?" · "+tr("editor.stand",{id:stand.id.slice(0,8)}):""}</Copy>
    {!!stand?.backupStamp&&<Copy muted>{tr("editor.fromBackup")} · {backupDate(stand.backupStamp)}</Copy>}
    {list.isFetching&&<Copy muted>{tr("common.loading")}</Copy>}
    {list.error&&<><Copy>{statusText(list.error.message)}</Copy>
      <Row><Button title={tr("editor.reloadBackups")} onPress={()=>void list.refetch()}/></Row></>}
    {data&&!list.isError&&<>
      <ScrollView nestedScrollEnabled keyboardShouldPersistTaps="handled" style={{maxHeight:190}}
        contentContainerStyle={{gap:4,alignItems:"flex-start"}}>
        <Button title={data.latestStamp?tr("editor.latestDated",{date:backupDate(data.latestStamp)}):tr("editor.latestBackup")}
          primary={!picked} selected={!picked} onPress={()=>setPicked(undefined)}/>
        {data.backups.map(item=><Button key={item.stamp} title={backupDate(item.stamp)} primary={matches(item)}
          selected={matches(item)} onPress={()=>setPicked({...item,scope:data.scope})}/>)}
      </ScrollView>
      {!data.backups.length&&<Copy>{tr(data.scope?"issue.editorB2Empty":"editor.noBackupStorage")}</Copy>}
      {missing&&<Copy>{tr("issue.editorB2Unavailable")}</Copy>}
    </>}
    <Row><Button title={tr(stand?"editor.restoreBackup":"editor.selectBackup")} primary
      disabled={!data || list.isFetching || list.isError || missing || (!data.backups.length && (!!stand || !!data.scope))}
      onPress={()=>apply(picked)}/><Button title={tr("common.cancel")} onPress={cancel}/></Row>
  </Box>;
}

function JobCard({scope,job,openAgent,refresh,prepareChat}:{scope:string;job:EditorJob;openAgent?:(id:string)=>void;
  refresh:()=>void;prepareChat:(request:()=>Promise<EditorJob>)=>Promise<void>}) {
  const {tr,statusText} = useOfficeI18n();
  const colors = useColors();
  const removing = job.step==="remove" || job.stage==="closing";
  const [section,setSection] = useState<"more"|"details"|"backup"|null>(null);
  const [shown,setShown] = useState("");
  const restore = useRpc(restoreBackupRpc);
  const rebuild = useMutation({mutationFn:(backup?:BackupRef)=>restore({id:job.id,backup}),onSettled:refresh,retry:false});
  const diff = useRpc(diffEditorRpc);
  const patch = useQuery({queryKey:[scope,"site-editor-diff",job.id,job.sha],enabled:section==="details"&&!removing&&!!job.sha&&shown===job.sha,
    queryFn:()=>diff({id:job.id,sha:job.sha}),retry:false,staleTime:Infinity});
  const test = useRpc(testEditorRpc),publish = useRpc(publishEditorRpc),close = useRpc(closeEditorRpc);
  const retry = useRpc(retryEditorRpc);
  const openPreview = useRpc(openPreviewRpc);
  const action = useMutation({mutationFn:async(kind:"test"|"publish"|"close"|"preview"|"retry")=>{
    if (kind==="retry") await prepareChat(()=>retry({id:job.id}));
    if (kind==="test") await test({id:job.id});
    if (kind==="publish") await publish({id:job.id,sha:job.sha});
    if (kind==="close") await close({id:job.id});
    if (kind==="preview") await openExternalUrl((await openPreview({id:job.id})).url+job.page);
  },onSettled:refresh,retry:false});
  const busy = action.isPending||rebuild.isPending||["preparing","testing","pushing","dispatching","closing"].includes(job.stage);
  const canRebuild = !!job.agent && !removing && ["preview","tested","failed"].includes(job.stage);
  const step = steps[job.step as keyof typeof steps];
  const issueText = job.issue ? statusText("XCRM:"+job.issue) : "";
  const actionError = statusText(action.error?.message);
  const canApprove = !!job.sha && (job.stage==="tested" || job.stage==="pushed");
  const canOpen = !removing && !!job.url;
  const canChat = !removing && !!job.agent && !!openAgent;
  const hasDetails = !removing && !!(job.sha || job.url || job.backupStamp || job.changes);
  let primary: "remove"|"approve"|"retry"|"test"|"preview"|"chat"|undefined;
  if (!busy) {
    if (removing) primary="remove";
    else if (canApprove) primary="approve";
    else if (job.canRetry) primary="retry";
    else if (canRebuild) primary="test";
    else if (canOpen) primary="preview";
    else if (canChat) primary="chat";
  }
  const canRemove=(!busy || !!job.retry) && !removing;
  const hasMore = hasDetails || (canChat && primary!=="chat") || canRemove;
  const revision = job.sha.slice(0,12);
  const failed = job.stage==="failed" || job.stage==="deployFailed";
  const ready = job.stage==="tested" || job.stage==="deployed";
  if (section==="backup" && canRebuild && !busy) return <BackupPicker scope={scope} stand={job} cancel={()=>setSection(null)}
    apply={backup=>{setSection(null);rebuild.mutate(backup);}}/>;
  return <Box><Copy bold>{tr("editor.stand",{id:job.id.slice(0,8)})}</Copy>
    <View style={{flexDirection:"row",alignItems:"center",gap:7}}>
      <Icon name={failed?"CircleAlert":ready?"CircleCheck":"Clock"} size={16}
        color={failed?colors.statusDanger:ready?colors.statusSuccess:colors.foregroundMuted}/>
      <Text style={{flex:1,color:colors.foreground,fontSize:14}}>{tr(removing && failed?"editor.removeFailed":`editor.${job.stage}`)}{step?" · "+tr(step):""}</Text>
    </View>
    {job.retry && <RetryNotice retry={job.retry} git={job.step==="checkout"}/>}
    {!job.retry && (job.stage==="preparing" || job.stage==="testing") && (job.step==="checkout" || job.step==="downloadBackup") &&
      <SiteTransfer progress={job.transfer??{phase:job.step==="checkout"?"gitWaiting":"backupWaiting",done:0,bytes:job.receivedBytes,elapsedSeconds:0}}/>}
    {!!issueText&&<Copy>{issueText}{job.tests?" "+job.tests:""}</Copy>}
    {job.stage==="failed" && step && !removing && <DiagnosticChat id={job.id} openAgent={openAgent}/>}
    {(primary || hasMore) && <Row>
      {primary==="approve" && <Confirm key={job.stage+job.sha} primary label={tr("editor.approveVersion")}
        confirmLabel={tr("editor.approve",{sha:revision})} run={()=>action.mutate("publish")}/>}
      {primary==="test" && <Button primary title={tr("editor.runTests")} onPress={()=>action.mutate("test")}/>}
      {primary==="preview" && <Button primary title={tr("editor.openStand")} onPress={()=>action.mutate("preview")}/>}
      {primary==="chat" && <Button primary title={tr("editor.openChat")} onPress={()=>openAgent!(job.agent!)}/>}
      {primary==="retry" && <Button primary title={tr("editor.retrySetup")} onPress={()=>action.mutate("retry")}/>}
      {primary==="remove" && <Confirm destructive label={tr("editor.retryRemove")} confirmLabel={tr("editor.remove")} run={()=>action.mutate("close")}/>}
      {hasMore && <Button title={tr("editor.more")} expanded={!!section} onPress={()=>{setSection(section?null:"more");setShown("");}}/>}
    </Row>}
    {hasMore && section==="more" && <View style={{alignItems:"flex-start",gap:6,borderTopWidth:1,borderColor:colors.border,paddingTop:8}}>
      {hasDetails&&<Button title={tr("editor.details")} onPress={()=>setSection("details")}/>}
      {canChat&&primary!=="chat"&&<Button title={tr("editor.openChat")} onPress={()=>openAgent!(job.agent!)}/>}
      {canOpen&&primary!=="preview"&&<Button title={tr("editor.openPreview")} disabled={busy} onPress={()=>action.mutate("preview")}/>}
      {canRebuild&&primary!=="test"&&<Button title={tr("editor.runTests")} disabled={busy} onPress={()=>action.mutate("test")}/>}
      {canRebuild&&<Button title={tr("editor.switchBackup")} disabled={busy} onPress={()=>setSection("backup")}/>}
      {canRemove&&<Confirm destructive label={tr("editor.removeStand")} confirmLabel={tr("editor.remove")} run={()=>action.mutate("close")}/>}
    </View>}
    {hasDetails && section==="details" && <View style={{gap:6,borderTopWidth:1,borderColor:colors.border,paddingTop:8}}>
      {!!revision&&<Copy bold>{tr("editor.version",{sha:revision})}</Copy>}
      {!!(job.url||job.backupStamp)&&<Copy muted>{tr(job.backup||job.backupStamp?"editor.fromBackup":"editor.fromGit")}{job.backupStamp?" · "+backupDate(job.backupStamp):""}</Copy>}
      {!!job.url&&<Copy muted>{job.url}</Copy>}
      {!!job.changes&&<><Copy>{job.changes}</Copy><Row><Button title={tr(shown===job.sha?"editor.hideDiff":"editor.showDiff")}
        onPress={()=>setShown(shown===job.sha?"":job.sha)}/></Row></>}
      {!!shown&&shown===job.sha&&<><ScrollView horizontal><Copy>{patch.data?.diff||(patch.error?statusText(patch.error.message):tr("common.loading"))}</Copy></ScrollView>
        {patch.data?.truncated&&<Copy muted>{tr("editor.diffLimit")}</Copy>}</>}
    </View>}
    {!!rebuild.error&&<Copy>{statusText(rebuild.error.message)}</Copy>}
    {!!actionError&&actionError!==issueText&&<Copy>{actionError}</Copy>}
  </Box>;
}
export function SiteEditor({scope,openAgent}:{scope:string;openAgent?:(id:string)=>void}) {
  const {tr,locale,statusText} = useOfficeI18n(),read = useRpc(editorJobsRpc),start = useRpc(startEditorRpc);
  const colors = useColors(), {width} = useWindowDimensions();
  const [expanded,setExpanded] = useState(false),[waiting,setWaiting] = useState("");
  const [form,setForm] = useState<"new"|"backup"|null>(null),[backup,setBackup] = useState<BackupRef>();
  const attempt = useRef({source:"",id:""}), visit = useRef(0);
  const cache = useQueryClient();
  const list = useQuery({queryKey:[scope,"editor-jobs"],queryFn:()=>read({}),refetchInterval:expanded||waiting?2500:false,retry:false});
  function dismiss() {
    visit.current++;
    setExpanded(false);setWaiting("");setForm(null);setBackup(undefined);
  }
  const openChat=openAgent?(id:string)=>{dismiss();openAgent(id);}:undefined;
  async function prepareChat(request:()=>Promise<EditorJob>) {
    const opened = visit.current;
    const job = await request();
    cache.setQueryData<EditorJob[]>([scope,"editor-jobs"],rows=>[job,...(rows??[]).filter(row=>row.id!==job.id)]);
    if (opened===visit.current) setWaiting(job.id);
  }
  const begin = useMutation({mutationFn:async()=>{
    const source = backup?[backup.scope,backup.stamp,backup.version].join("/"):"latest";
    if (attempt.current.source!==source) attempt.current={source,id:randomId()};
    await prepareChat(()=>start({id:attempt.current.id,language:locale,backup}));
    attempt.current={source:"",id:""};setBackup(undefined);setForm(null);
  },onSettled:()=>void list.refetch(),retry:false});
  const job = list.data?.find(item=>item.id===waiting);
  useEffect(()=>{
    if (job?.agent) {
      setWaiting("");
      if (openAgent) {dismiss();openAgent(job.agent);}
    }
    else if (job?.stage==="failed") setWaiting("");
  },[job,openAgent]);
  const count = list.data?.length;
  return <>
    <Button title={count?tr("editor.siteCount",{count}):tr("editor.site")} icon="PanelsTopLeft"
      onPress={()=>{setExpanded(true);void list.refetch({cancelRefetch:false});}}/>
    {expanded&&<Modal transparent visible accessibilityLabel={tr("editor.panelTitle")} onRequestClose={dismiss}>
      <View style={{flex:1,flexDirection:"row",justifyContent:"flex-end"}}>
        <Pressable accessible={false} focusable={false} style={[StyleSheet.absoluteFill,{backgroundColor:colors.foreground,opacity:0.22}]}
          onPress={dismiss}/>
        <SafeAreaView style={{width:"100%",maxWidth:width<600?undefined:460,backgroundColor:colors.surface0,
          borderLeftWidth:width<600?0:1,borderColor:colors.border}}>
          <View style={{flexDirection:"row",gap:8,alignItems:"center",paddingHorizontal:16,paddingVertical:10,borderBottomWidth:1,borderColor:colors.border}}>
            <View style={{flex:1}}><Title>{tr("editor.panelTitle")}</Title></View>
            <Pressable accessibilityRole="button" accessibilityLabel={tr("editor.closePanel")} onPress={dismiss}
              style={({pressed})=>({width:44,height:44,alignItems:"center",justifyContent:"center",borderRadius:7,backgroundColor:pressed?colors.surface2:colors.surface1})}>
              <Icon name="X" color={colors.foreground} size={20}/>
            </Pressable>
          </View>
          <ScrollView keyboardShouldPersistTaps="handled" style={{flex:1,minHeight:0}} contentContainerStyle={{padding:16,gap:12}}>
            {!form&&<Row><Button title={tr("editor.change")} primary icon="Plus" disabled={begin.isPending||!!waiting}
              onPress={()=>{begin.reset();setForm("new");}}/><DiagnosticChat openAgent={openChat}/></Row>}
            {form==="new"&&<Box><Copy bold>{tr("editor.newStand")}</Copy>
              <Row><Button title={tr("editor.backupForNew",{date:backup?backupDate(backup.stamp):tr("editor.latestBackup")})}
                expanded={false} disabled={begin.isPending} onPress={()=>setForm("backup")}/></Row>
              <Row><Button title={tr("editor.startStand")} primary disabled={begin.isPending} onPress={()=>begin.mutate()}/>
                <Button title={tr("common.cancel")} disabled={begin.isPending} onPress={()=>{setForm(null);setBackup(undefined);begin.reset();}}/></Row>
            </Box>}
            {form==="backup"&&<BackupPicker scope={scope} value={backup} cancel={()=>setForm("new")}
              apply={next=>{setBackup(next);setForm("new");}}/>}
            {!!begin.error&&<Copy>{statusText(begin.error.message)}</Copy>}
            {list.isPending&&<Copy muted>{tr("common.loading")}</Copy>}
            {list.error&&<Box><Copy>{statusText(list.error.message)}</Copy><Row><Button title={tr("common.retry")} onPress={()=>void list.refetch()}/></Row></Box>}
            {!list.isError&&count===0&&<Copy muted>{tr("editor.emptyStands")}</Copy>}
            {list.data?.map(item=><JobCard key={item.id} job={item} scope={scope}
              openAgent={openChat} prepareChat={prepareChat} refresh={()=>void list.refetch()}/>)}
          </ScrollView>
        </SafeAreaView>
      </View>
    </Modal>}
  </>;
}
