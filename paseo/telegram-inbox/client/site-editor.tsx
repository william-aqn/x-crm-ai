import {useEffect,useRef,useState} from "react";
import {ScrollView,View} from "react-native";
import {openExternalUrl,useRpc} from "@getpaseo/plugin/client";
import {useMutation,useQuery,useQueryClient} from "@tanstack/react-query";
import {backupListRpc,closeEditorRpc,diffEditorRpc,editorJobsRpc,openPreviewRpc,publishEditorRpc,
  restoreBackupRpc,retryEditorRpc,startEditorRpc,testEditorRpc,type BackupRef,type EditorJob} from "../shared/site-editor";
import {Box,Button,Confirm,Copy,Row} from "./controls";
import {useOfficeI18n} from "./i18n";

const steps = {checkout:"editor.checkout",chat:"editor.chat",snapshot:"editor.snapshot",refreshBackup:"editor.refreshBackup",backup:"editor.verifyBackup",
  downloadBackup:"editor.downloadBackup",
  build:"editor.build",restore:"editor.restore",migrations:"editor.migrations",sqlite:"editor.sqlite",mysql:"editor.mysql",
  pages:"editor.pages",browser:"editor.browser"} as const;
const backupDate = (stamp:string)=>stamp.replace(/^(....)(..)(..)T(..)(..)(..)Z$/, "$3.$2.$1 $4:$5:$6 UTC");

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

function JobCard({scope,job,openAgent,refresh,waitForChat}:{scope:string;job:EditorJob;openAgent?:(id:string)=>void;refresh:()=>void;waitForChat:(job:EditorJob)=>void}) {
  const {tr,locale,statusText} = useOfficeI18n();
  const removing = job.step==="remove" || job.stage==="closing";
  const [shown,setShown] = useState("");
  const [choosing,setChoosing] = useState(false);
  const restore = useRpc(restoreBackupRpc);
  const rebuild = useMutation({mutationFn:(backup?:BackupRef)=>restore({id:job.id,backup}),onSettled:refresh,retry:false});
  const diff = useRpc(diffEditorRpc);
  const patch = useQuery({queryKey:[scope,"site-editor-diff",job.id,job.sha],enabled:!removing&&!!job.sha&&shown===job.sha,
    queryFn:()=>diff({id:job.id,sha:job.sha}),retry:false,staleTime:Infinity});
  const test = useRpc(testEditorRpc),publish = useRpc(publishEditorRpc),close = useRpc(closeEditorRpc);
  const retry = useRpc(retryEditorRpc);
  const openPreview = useRpc(openPreviewRpc);
  const action = useMutation({mutationFn:async(kind:"test"|"publish"|"close"|"preview"|"retry")=>{
    if (kind==="retry") waitForChat(await retry({id:job.id}));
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
  if (canRebuild&&!busy&&choosing) return <BackupPicker scope={scope} stand={job} cancel={()=>setChoosing(false)}
    apply={backup=>{setChoosing(false);rebuild.mutate(backup);}}/>;
  return <Box><Copy bold>{tr("editor.stand",{id:job.id.slice(0,8)})} {job.sha.slice(0,12)}</Copy>
    <Copy>{tr(removing && job.stage==="failed"?"editor.removeFailed":`editor.${job.stage}`)}{step?" · "+tr(step):""}</Copy>
    {!removing&&<>
      {!!job.receivedBytes&&<Copy muted>{tr("editor.received",{size:(job.receivedBytes/1048576).toLocaleString(locale,{maximumFractionDigits:1})})}</Copy>}
      {!!job.url && <Copy muted>{tr(job.backup?"editor.fromBackup":"editor.fromGit")}{job.backupStamp?" · "+backupDate(job.backupStamp):""}</Copy>}
      {!!job.changes&&<><Copy>{job.changes}</Copy><Row><Button title={tr(shown===job.sha?"editor.hideDiff":"editor.showDiff")}
        onPress={()=>setShown(shown===job.sha?"":job.sha)}/></Row></>}
      {!!shown&&shown===job.sha&&<><Copy>{patch.data?.diff||(patch.error?statusText(patch.error.message):tr("common.loading"))}</Copy>
        {patch.data?.truncated&&<Copy muted>{tr("editor.diffLimit")}</Copy>}</>}
    </>}
    {!!issueText&&<Copy>{issueText} {job.tests}</Copy>}
    <Row>{!removing&&<>
        {job.agent&&openAgent&&<Button title={tr("editor.openChat")} onPress={()=>openAgent(job.agent!)}/>}
        {job.canRetry&&<Button title={tr("editor.retrySetup")} disabled={busy} onPress={()=>action.mutate("retry")}/>}
        {!!job.url&&<Button title={tr("editor.openPreview")} disabled={busy} onPress={()=>action.mutate("preview")}/>}
        {canRebuild&&<><Button title={tr("editor.runTests")} disabled={busy} onPress={()=>action.mutate("test")}/>
          <Button title={tr("editor.switchBackup")} disabled={busy} selected={choosing} onPress={()=>setChoosing(!choosing)}/></>}
        {!busy&&["tested","pushed"].includes(job.stage)&&<Confirm key={job.sha} label={tr("editor.approve",{sha:job.sha.slice(0,12)})}
          run={()=>action.mutate("publish")}/>}
      </>}
      {!busy&&<Confirm label={tr("editor.remove")} run={()=>action.mutate("close")}/>}</Row>
    {!!rebuild.error&&<Copy>{statusText(rebuild.error.message)}</Copy>}
    {!removing&&!!job.url&&<Copy muted>{job.url}</Copy>}{!!actionError&&actionError!==issueText&&<Copy>{actionError}</Copy>}
  </Box>;
}
export function SiteEditor({scope,openAgent}:{scope:string;openAgent?:(id:string)=>void}) {
  const {tr,locale,statusText} = useOfficeI18n(),read = useRpc(editorJobsRpc),start = useRpc(startEditorRpc);
  const [expanded,setExpanded] = useState(false),[waiting,setWaiting] = useState("");
  const [choosing,setChoosing] = useState(false),[backup,setBackup] = useState<BackupRef>();
  const attempt = useRef("");
  const cache = useQueryClient();
  const list = useQuery({queryKey:[scope,"editor-jobs"],queryFn:()=>read({}),refetchInterval:expanded||waiting?2500:false,retry:false});
  function waitForChat(job:EditorJob) {
    cache.setQueryData<EditorJob[]>([scope,"editor-jobs"],rows=>[job,...(rows??[]).filter(row=>row.id!==job.id)]);
    setExpanded(true);setWaiting(job.id);
  }
  const begin = useMutation({mutationFn:async()=>{
    attempt.current ||= Array.from({length:32},()=>Math.floor(Math.random()*16).toString(16)).join("");
    const job = await start({id:attempt.current,language:locale,backup});
    attempt.current="";setBackup(undefined);waitForChat(job);void list.refetch();
  },retry:false});
  const job = list.data?.find(item=>item.id===waiting);
  useEffect(()=>{
    if (job?.agent) {setWaiting("");openAgent?.(job.agent);}
    else if (job?.stage==="failed") setWaiting("");
  },[job,openAgent]);
  return <View style={{gap:6,flexShrink:1}}><Row>
    <Button title={tr("editor.change")} primary disabled={begin.isPending||!!waiting||choosing} onPress={()=>begin.mutate()}/>
    <Button title={tr("editor.backupForNew",{date:backup?backupDate(backup.stamp):tr("editor.latestBackup")})}
      disabled={begin.isPending||!!waiting} selected={choosing} onPress={()=>setChoosing(!choosing)}/>
    {(!!list.data?.length||expanded)&&<Button title={tr("editor.previews",{count:list.data?.length??0})}
      selected={expanded} onPress={()=>setExpanded(!expanded)}/>}</Row>
    {choosing&&<BackupPicker scope={scope} value={backup} cancel={()=>setChoosing(false)}
      apply={next=>{if(next?.version!==backup?.version || next?.scope!==backup?.scope || next?.stamp!==backup?.stamp) attempt.current="";
        setBackup(next);setChoosing(false);}}/>}
    {!!begin.error&&<Copy>{statusText(begin.error.message)}</Copy>}
    {expanded&&<ScrollView keyboardShouldPersistTaps="handled" style={{maxHeight:340}} contentContainerStyle={{gap:6}}>
      {list.data?.map(item=><JobCard key={item.id} job={item} scope={scope} openAgent={openAgent} waitForChat={waitForChat} refresh={()=>void list.refetch()}/>)}
      {list.error&&<Copy>{statusText(list.error.message)}</Copy>}
    </ScrollView>}
  </View>;
}
