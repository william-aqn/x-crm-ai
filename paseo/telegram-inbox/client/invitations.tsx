import {useState} from "react";
import {openExternalUrl,useComposer,useRpc,type PluginTimelineItemProps} from "@getpaseo/plugin/client";
import {Action} from "@getpaseo/plugin/client/ui";
import {invitationReview,type InvitationTarget} from "../shared/invitations";
import {Box,Button,Copy,Palette} from "./controls";
import {useOfficeI18n} from "./i18n";

function useReview(target:InvitationTarget) {
  const {tr,locale,statusText}=useOfficeI18n(), open=useRpc(invitationReview);
  const [busy,setBusy]=useState(false),[error,setError]=useState("");
  async function show(){
    if(busy)return;
    setBusy(true);setError("");
    try {const result=await open({...target,lang:locale.startsWith("en")?"en":"ru"});await openExternalUrl(result.url);}
    catch(e){setError(statusText(e instanceof Error?e.message:"")||tr("audio.inviteError"));}
    finally{setBusy(false);}
  }
  const label=target.kind==="audio"?tr("audio.materials"):target.phone?tr("audio.proposeSms",{number:target.phone}):
    target.kind==="client"?tr("audio.writeClient"):tr("audio.invite");
  return {show,busy,error,label};
}
export function InviteButton({target}:{target:InvitationTarget}){
  const review=useReview(target);
  return <><Button title={review.label} disabled={review.busy} onPress={()=>void review.show()}/>
    {!!review.error&&<Copy>{review.error}</Copy>}</>;
}
export function InviteSuggestion(props:PluginTimelineItemProps<InvitationTarget>){
  return <Palette.Provider value={props.theme.colors}><Box><InviteButton target={props.item.data}/></Box></Palette.Provider>;
}
function AudioAction({job}:{job:string}){
  const review=useReview({kind:"audio",subject:job});
  return <Action icon="Send" title={review.error||review.label} onPress={review.show}/>;
}
export function AudioMaterialsControl(){
  const composer=useComposer(), job=composer.agent.metadata.xcrmAudio;
  return composer.context==="agent"&&typeof job==="string"?<AudioAction job={job}/>:null;
}
