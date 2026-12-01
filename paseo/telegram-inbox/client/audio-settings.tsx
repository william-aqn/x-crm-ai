import {useState} from "react";
import {useMutation,useQuery,useQueryClient} from "@tanstack/react-query";
import {openExternalUrl,useRpc} from "@getpaseo/plugin/client";
import {copyText} from "@getpaseo/plugin/client/ui";
import {audioSettings} from "../shared/audio";
import {Box,Button,Copy,Field,Row} from "./controls";
import {useOfficeI18n} from "./i18n";

export function AudioSettings({scope}:{scope:string}){
  const {tr,statusText}=useOfficeI18n(), call=useRpc(audioSettings);
  const [url,setUrl]=useState(""), [copied,setCopied]=useState(false);
  const cache=useQueryClient(), queryKey=[scope,"audio-settings"];
  const state=useQuery({queryKey,queryFn:()=>call({action:"read"}),retry:false});
  const change=useMutation({mutationFn:call,onSuccess:result=>{
    cache.setQueryData(queryKey,{mode:result.mode,paired:result.paired});
    setUrl(result.url||"");setCopied(false);
  }});
  const mode=state.data?.mode;
  return <Box><Copy bold>{tr("audio.title")}</Copy>
    <Row>{(["local","attachment"] as const).map(value=><Button key={value} title={tr("audio."+value as "audio.local"|"audio.attachment")}
      selected={value===mode} disabled={!state.data||change.isPending} onPress={()=>change.mutate({action:"mode",mode:value})}/>)}</Row>
    <Copy muted>{tr(mode==="attachment"?"audio.attachmentHint":"audio.localHint")}</Copy>
    <Row><Button title={tr("audio.pair")} disabled={!state.data||change.isPending} onPress={()=>change.mutate({action:"pair"})}/>
    {(state.data?.paired||url)&&<Button title={tr("audio.revoke")} disabled={change.isPending} onPress={()=>change.mutate({action:"revoke"})}/>}</Row>
    {!!url&&<><Copy>{tr("audio.expires")}</Copy><Field readOnly label={tr("audio.pair")} value={url}/>
      <Row><Button title={tr("audio.open")} onPress={()=>void openExternalUrl(url)}/>
      <Button title={tr(copied?"audio.copied":"common.copy")} onPress={()=>void Promise.resolve(copyText(url)).then(()=>setCopied(true)).catch(()=>{})}/></Row></>}
    {(change.error||state.error)&&<Copy>{statusText((change.error||state.error)?.message)||tr("audio.unavailable")}</Copy>}
  </Box>;
}
