import {useEffect,useRef,useState} from "react";
import {openExternalUrl,useRpc} from "@getpaseo/plugin/client";
import {Text,View} from "react-native";
import {attachmentStatusRpc,beginAttachmentRpc,discardAttachmentRpc} from "../shared/contracts";
import {Button,Copy,useColors} from "./controls";
import {useOfficeI18n} from "./i18n";
import {pickLocalFile,uploadLocalFile} from "./web";

type Grant={id:string;origin:string;token:string};
type Draft={grant:Grant;ready:boolean;name:string};

export function useDialogAttachment(dialog:string,window:string|undefined){
  const {tr,locale}=useOfficeI18n(),colors=useColors();
  const begin=useRpc(beginAttachmentRpc),status=useRpc(attachmentStatusRpc),discard=useRpc(discardAttachmentRpc);
  const [draft,setDraft]=useState<Draft|null>(null),[busy,setBusy]=useState(false);
  const [error,setError]=useState<"fileSize"|"uploadFailed"|null>(null);
  const serial=useRef(0),working=useRef(false);
  const statusCall=useRef(status);
  statusCall.current=status;
  const id=draft?.grant.id,pending=!!draft&&!draft.ready;
  useEffect(()=>{
    if(!id||!pending)return;
    let active=true,timer:ReturnType<typeof setTimeout>;
    const expires=Date.now()+10*60*1000;
    async function refresh(){
      try{
        const row=await statusCall.current({dialog,id:id!});
        if(!active)return;
        if(row.state==="ready"){
          setDraft(previous=>previous&&previous.grant.id===id?{...previous,ready:true,name:row.name}:previous);
          setError(null);
          return;
        }
      }catch{if(!active)return;}
      if(Date.now()>=expires){setDraft(null);setError("uploadFailed");return;}
      timer=setTimeout(()=>void refresh(),2000);
    }
    void refresh();
    return ()=>{active=false;clearTimeout(timer);};
  },[dialog,id,pending]);
  function chooser(g:Grant){
    return openExternalUrl(g.origin+"/paseo/attach?lang="+encodeURIComponent(locale)+"#"+g.token);
  }
  async function pick(){
    if(!window||working.current||draft)return;
    working.current=true;setBusy(true);setError(null);
    const attempt=++serial.current;
    try {
      const local=pickLocalFile();
      const file=local?await local:null;
      if(local&&!file)return;
      if(file&&(!file.size||file.size>8*1024*1024)){setError("fileSize");return;}
      const grant=await begin({dialog,window});
      if(attempt!==serial.current)return;
      setDraft({grant,name:file?.name||"",ready:false});
      if(file){
        await uploadLocalFile(grant.origin,grant.token,file);
        if(attempt===serial.current)setDraft({grant,name:file.name,ready:true});
      }else await chooser(grant);
    }catch{if(serial.current===attempt)setError("uploadFailed");}
    finally{if(attempt===serial.current){working.current=false;setBusy(false);}}
  }
  function clear(remove:boolean){
    serial.current++;working.current=false;setBusy(false);setError(null);setDraft(null);
    if(remove&&id)void discard({dialog,id}).catch(()=>{});
  }
  const feedback=<>
    {draft&&<View style={{flexDirection:"row",alignItems:"center",gap:6}}>
      <Text numberOfLines={1} style={{flex:1,minWidth:0,color:colors.foreground}}>{draft.name||
        tr(busy?"conversation.uploadingFile":"conversation.waitingForFile")}</Text>
      {pending&&!busy&&<Button title={tr("conversation.openPicker")} onPress={()=>void chooser(draft.grant).catch(()=>setError("uploadFailed"))}/>}
      <Button title={tr("conversation.removeFile")} onPress={()=>clear(true)}/>
    </View>}
    {error&&<Copy>{tr(error==="fileSize"?"conversation.fileSize":"conversation.uploadFailed")}</Copy>}
  </>;
  return {id:draft?.ready?id:undefined, pending:busy||pending, hasDraft:!!draft, feedback, pick, clear};
}
