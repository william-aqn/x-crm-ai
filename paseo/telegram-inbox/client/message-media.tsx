import {openExternalUrl,useRpc} from "@getpaseo/plugin/client";
import {Icon} from "@getpaseo/plugin/client/ui";
import {useQuery} from "@tanstack/react-query";
import {useState} from "react";
import {Image,Pressable,Text,View} from "react-native";
import {actRpc,type DialogMessage,type ReceivedMedia} from "../shared/contracts";
import {Button,Copy,useColors} from "./controls";
import {useOfficeI18n} from "./i18n";
import type {Run} from "./stations";

type Props={dialog:string;scope:string;window?:string;run:Run};

function MediaFile({file,dialog,scope,window,run}:Props&{file:ReceivedMedia}){
  const {tr,locale}=useOfficeI18n(),colors=useColors(),link=useRpc(actRpc);
  const [failedUrl,setFailedUrl]=useState("");
  const action={action:"attachment-link" as const,dialog,attachment:file.id,window};
  const dimensions=file.thumbnail;
  const preview=useQuery({queryKey:[scope,"dialog-photo",dialog,file.id,window],enabled:!!dimensions,
    queryFn:async()=>{
      const {url}=await link({...action,preview:true});
      if(!url)throw Error();
      return url;
    },retry:false,gcTime:0,staleTime:Infinity});
  const open=()=>run(action,result=>{if(result.url)void openExternalUrl(result.url);});
  const size=file.size?new Intl.NumberFormat(locale,{style:"unit",unit:file.size>=1e6?"megabyte":"kilobyte",
    maximumFractionDigits:1}).format(file.size/(file.size>=1e6?1e6:1e3)):"";
  if(file.state!=="received")return <View><Copy>{file.name}</Copy>
    <Copy muted>{tr(file.state==="fetching"?"conversation.receivingFile":file.state==="oversize"?"conversation.oversizedFile":"conversation.missingFile")}</Copy>
  </View>;
  if(dimensions){
    const aspect=dimensions[0]/dimensions[1];
    return <View style={{gap:4,maxWidth:"100%"}}>
      <Pressable onPress={open} accessibilityRole="button" accessibilityLabel={tr("conversation.openPhoto")}>
        <View style={{width:Math.min(260,dimensions[0],220*aspect),maxWidth:"100%",aspectRatio:aspect,
          borderRadius:6,overflow:"hidden",alignItems:"center",justifyContent:"center",backgroundColor:colors.surface2}}>
          {preview.data&&failedUrl!==preview.data
            ? <Image source={{uri:preview.data}} resizeMode="contain" accessibilityLabel={file.name}
                onError={()=>setFailedUrl(preview.data!)} style={{width:"100%",height:"100%"}}/>
            : <Icon icon="Image" size={24}/>}
        </View>
        <Text style={{color:colors.foreground,fontSize:13}}>{tr("conversation.openPhoto")}{size?" · "+size:""}</Text>
      </Pressable>
      {(preview.isError||!!failedUrl&&failedUrl===preview.data)&&
        <Button title={tr("conversation.previewRetry")} onPress={()=>{setFailedUrl("");void preview.refetch();}}/>}
    </View>;
  }
  return <Pressable accessibilityRole="button" accessibilityLabel={tr("conversation.downloadFile",{name:file.name})}
    onPress={open} style={{flexDirection:"row",alignItems:"center",gap:8,paddingVertical:6}}>
    <Icon icon="FileText" size={20}/>
    <View style={{flexShrink:1}}><Text style={{color:colors.foreground,fontWeight:"600"}}>{file.name}</Text>
      <Text style={{color:colors.foregroundMuted,fontSize:12}}>{size}</Text></View>
    <Icon icon="Download" size={16}/>
  </Pressable>;
}

export function MessageMedia({message,...props}:Props&{message:DialogMessage}){
  const {tr}=useOfficeI18n();
  const sent=message.attachment;
  return <>
    {message.media?.map(file=><MediaFile key={file.id} file={file} {...props}/>)}
    {sent&&<Button title={tr("conversation.downloadFile",{name:sent.name})} onPress={()=>
      props.run({action:"attachment-link",dialog:props.dialog,attachment:sent.id,window:props.window},r=>{if(r.url)void openExternalUrl(r.url);})}/>}
    {!message.media?.length&&message.incoming_file&&message.incoming_file!==message.text&&<Copy muted>{message.incoming_file}</Copy>}
    {message.media_missing&&<Copy muted>{tr("conversation.missingFile")}</Copy>}
  </>;
}
