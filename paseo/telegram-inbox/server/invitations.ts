import type {PluginServerContext} from "@getpaseo/plugin/server";
import {z} from "zod";
import {invitationRequest,invitationReview} from "../shared/invitations";
import {issue} from "../shared/issues";
import {config,hash,pending,request} from "./station";

export function invitations(server:PluginServerContext) {
  server.handle(invitationReview,async ({lang,...target},{paseo})=>{
    const c=config();
    if(!c?.personId||!c.deviceId||pending())throw Error(issue("connectFirst"));
    let draft="";
    let subject=target.subject,kind=target.kind;
    if(target.kind==="audio"){
      const agent=(await paseo.agents.ref(target.subject).refresh())?.agent;
      if(agent?.metadata?.xcrmAudio!==target.subject)throw Error(issue("requestFailed"));
      if(typeof agent.metadata.xcrmAudioDraft==="string") draft=agent.metadata.xcrmAudioDraft.slice(0,3000);
      if(agent.metadata.xcrmLegacyAudio){
        if(agent.metadata.xcrmLegacyAudio!==hash([c.origin,c.deviceId,c.personId].join("/")))throw Error(issue("requestFailed"));
        kind="chat";subject="audio-"+agent.id;
      }
    }
    const {token}=z.object({token:z.string().regex(/^[\w-]{43}$/)}).parse(await request(c,"invitations/open",{...target,kind,subject,draft}));
    return {url:c.origin+"/paseo/materials/?lang="+lang+"#"+token};
  });
  server.addHook("agent.turn.after",async ({agent,turnId,outcome},{paseo})=>{
    const c=config();
    if(!turnId||agent.background||!c?.personId||pending())return;
    const ref=paseo.agents.ref(agent.id);
    const page=await ref.timeline.refetch({direction:"tail",limit:16,wholeTurns:true});
    const entries=page.entries.filter(entry=>entry.turnId===turnId);
    if(!entries.length)return;
    // Some providers append the initiating prompt just before assigning a turn ID.
    const prompts=page.entries.filter(entry=>entry.item.type==="user_message");
    const lastPrompt=prompts.at(-1);
    if(lastPrompt&&!lastPrompt.turnId&&page.entries.slice(page.entries.indexOf(lastPrompt)+1).some(e=>e.turnId&&e.turnId!==turnId))return;
    const user=(lastPrompt&&(!lastPrompt.turnId||lastPrompt.turnId===turnId))?lastPrompt.item:undefined;
    if(!user||user.type!=="user_message")return;
    if(agent.metadata.xcrmAudio===agent.id&&(user.clientMessageId===agent.id||user.text.startsWith("Подведи краткий итог разговора"))){
      const answer=entries.filter(entry=>entry.item.type==="assistant_message").map(entry=>entry.item.type==="assistant_message"?entry.item.text:"").join("\n");
      const match=/(?:^|\n)[#*\s]*Сообщение клиенту\s*[:*]*\s*\n([\s\S]+)/iu.exec(answer);
      if(outcome.kind==="completed"&&match?.[1].trim())await ref.setMetadata({xcrmAudioDraft:match[1].trim().slice(0,3000)});
      return;
    }
    // Only the employee's message can create a suggestion. The turn's files, tool outputs
    // and assistant response never supply a recipient or authorize an SMS.
    const recent=prompts.slice(-5,-1).flatMap(({item})=>item.type==="user_message"&&item.clientMessageId!==agent.id?[item.text]:[]);
    const intent=invitationRequest(user.text,recent);
    if(!intent||config()?.secret!==c.secret||pending())return;
    const subject=hash(c.origin+"/"+c.deviceId+"/"+c.personId+"/"+agent.id+"/"+turnId);
    await ref.timeline.append({type:"plugin",kind:"sms-invitation",version:1,id:"invite-"+subject,
      data:{kind:"chat",subject,...(intent.phone?{phone:intent.phone}:{}),...(intent.channel?{channel:intent.channel}:{})}});
  });
}
