import {useOfficeI18n, type Translate} from "./i18n";
import {useState} from "react";
import {View} from "react-native";
import {openExternalUrl,useRpc} from "@getpaseo/plugin/client";
import {useQuery} from "@tanstack/react-query";
import {clientFilesRpc} from "../shared/memory";
import {Box,Button,Copy} from "./controls";

type Props={scope:string;client:string;project?:string;dialog?:string};
const mentionLabels={missing:"files.missing",ambiguous:"files.ambiguous",
  shared:"files.shared"} as const;

function sizeLabel(bytes:number,locale:string,tr:Translate){
  if(bytes<1024)return tr("files.bytes",{size:bytes});
  if(bytes<1024*1024)return tr("files.kib",{size:Math.ceil(bytes/1024)});
  return tr("files.mib",{size:(bytes/(1024*1024)).toLocaleString(locale,{maximumFractionDigits:1})});
}

function FileList({scope,client,project,dialog}:Props){
  const {tr, statusText, locale}=useOfficeI18n();
  const read=useRpc(clientFilesRpc);
  const [message,setMessage]=useState("");
  const list=useQuery({queryKey:[scope,"originals",client,project||"",dialog||""],
    queryFn:()=>read({client,project,dialog}),retry:false,gcTime:0,staleTime:0,refetchInterval:90000});
  if(list.isPending)return <Copy muted>{tr("files.finding")}</Copy>;
  if(list.isError)return <View><Copy>{tr("files.loadFailed")}</Copy><Button title={tr("common.retryLoad")} onPress={()=>void list.refetch()}/></View>;
  const {files,mentions}=list.data;
  function open(url:string){
    if(Date.now()-list.dataUpdatedAt>110000){
      setMessage("files.refreshingLinks");
      void list.refetch().then(result=>setMessage(result.isSuccess?"files.linksRefreshed":""));
      return;
    }
    setMessage("");
    void openExternalUrl(url).catch(()=>setMessage("files.openFailed"));
  }
  return <Box>
    {files.length>0?<><Copy bold>{tr("files.originals",{count:files.length})}</Copy>
      {files.map(file=><View key={file.key} style={{gap:2}}>
        <Button title={file.name} onPress={()=>open(file.url)}/>
        <Copy muted>{sizeLabel(file.size,locale,tr)}{files.some(f=>f.key!==file.key&&f.name===file.name)?" · ID "+file.key.slice(0,8):""}</Copy>
      </View>)}</>:<Copy muted>{tr("files.noOriginal")}</Copy>}
    {!!mentions.length&&<><Copy bold>{tr("files.mentions")}</Copy>
      {mentions.map(m=><View key={m.name}><Copy>{m.name}</Copy>
        <Copy muted>{tr(mentionLabels[m.reason])}</Copy></View>)}</>}
    {!!message&&<Copy>{statusText(message)}</Copy>}
  </Box>;
}

export function Originals(props:Props){
  const {tr}=useOfficeI18n();
  const [open,setOpen]=useState(false);
  const title=props.project?tr("files.projectFiles"):tr("files.customerFiles");
  return <View style={{gap:6}}><Button title={open?tr("files.hide"):title} onPress={()=>setOpen(!open)}/>
    {open&&<FileList {...props}/>}</View>;
}
