import {useOfficeI18n, labelKey} from "./i18n";
import {useEffect,useState} from "react";
import {useMutation,useQuery,useQueryClient} from "@tanstack/react-query";
import {useRpc} from "@getpaseo/plugin/client";
import {Platform,Pressable,ScrollView,Text,TextInput,View} from "react-native";
import {Icon} from "@getpaseo/plugin/client/ui";
import {channelBrand} from "../shared/channels";
import {labels,pinRpc,readRpc,draftReplyRpc,type Role,type State} from "../shared/contracts";
import {Button,Copy,RoleSelect,Row,useColors} from "./controls";
import {DialogTools,type Card} from "./dialogs";
import type {Run} from "./stations";
import {Transcript} from "./transcript";
import {shortcutsKey,useShortcuts} from "./shortcuts";
import {useDialogWindow} from "./dialog-window";
import {useDialogAttachment} from "./dialog-attachment";

type Panel="messages"|"details"|"reply";
const deliveryNames={sending:"conversation.sending",sent:"conversation.delivered",
  failed:"conversation.rejected",unknown:"conversation.unconfirmed"} as const;

export function Conversation({id,host,state,run,busy,scope,cards,close,fromQueue,unavailable}:{id:string;host:string;state:State;run:Run;busy:boolean;scope:string;cards:Card[];close?:()=>void;fromQueue:boolean;unavailable:(message:string)=>void}) {
  const {tr, when, displayName}=useOfficeI18n();
  const read=useRpc(readRpc), pin=useRpc(pinRpc), colors=useColors(),cache=useQueryClient();
  const [focused,setFocused]=useState(false),[shortViewport,setShortViewport]=useState(false);
  const compactComposer=focused&&shortViewport;
  const session=useDialogWindow(host,scope,id,state.person.id,state.device_id,fromQueue);
  const window=session.token||undefined;
  const file=useDialogAttachment(id,window);
  const info=useQuery({queryKey:[scope,"dialog",id,window??""],queryFn:()=>read({id,window}),enabled:session.ready,refetchInterval:4000,gcTime:0,retry:false});
  useEffect(()=>{if(session.unavailable)unavailable(session.unavailable);},[session.unavailable,unavailable]);
  const [panel,setPanel]=useState<Panel>("messages"),[draft,setDraft]=useState("");
  const suggestion=useMutation({mutationFn:useRpc(draftReplyRpc),retry:false});
  const [dept,setDept]=useState<Role>(state.person.role),[attachment,setFile]=useState(""),[held,setHeld]=useState(false);
  const d=session.ready&&!info.isError?info.data:undefined, full=["integrator","director"].includes(state.person.role);
  const mine=d?.mode==="operator" && d.operator===state.person.id;
  const manual=d?.mode==="operator";
  const resume=mine || (manual && !d.operator && channelBrand(d.channel).personal);
  const editable=!!d?.writable;
  const shortcuts=useShortcuts(host);
  const pinned=!!shortcuts.data?.pinned.some(row=>row.id===id);
  const pinChange=useMutation({mutationFn:pin,retry:false,onSuccess:data=>cache.setQueryData(shortcutsKey(host),data)});
  const status=session.offline?tr("conversation.reconnecting"):!d?(info.isError?tr("conversation.unavailable"):tr("conversation.loading")):!d.writable?tr("conversation.readOnly"):
    mine?tr("conversation.youAreReplying",{role:tr(labels[dept])}):
    d.mode==="auto"?tr("conversation.hermesReplying"):!d.operator?tr("dialogs.manual"):tr("conversation.handledBy",{name:displayName(d.operator,state.people.find(p=>p.id===d.operator)?.name)||tr("conversation.employee")});
  const delivery=d?.delivery?.mine && labelKey(deliveryNames,d.delivery.status);
  const projects=state.jobs.filter(j=>j.dialog===id && j.kind==="drawing_pdf" && j.status==="ready");
  const versions=(d?.files||[]).filter(v=>v.drawing&&v.state==="ready");
  const olderJobs=projects.filter(j=>!versions.some(v=>v.job===j.id));
  const selectedVersion=versions.find(v=>v.job+"/"+v.id===attachment);
  const currentPanel=panel==="reply"&&!editable?"messages":panel;
  const hasContent=!!(draft.trim()||file.id||attachment);
  function submit() {
    if(!d || !editable || !session.token || busy || !hasContent || file.pending || held) return;
    setHeld(true);
    const complete=run({action:"reply",dialog:id,revision:d.revision,window:session.token,text:draft.trim(),department:dept,job:selectedVersion?.job||attachment,version:selectedVersion?.id,attachment:file.id},result=>{
      if(result.status==="sent") {setDraft("");setFile("");file.clear(false);}
      if(result.status==="sent"||result.status==="rejected"||result.status==="failed")setHeld(false);
    });
    session.trackReply(complete);
  }

  function toggleMode(){
    if(!d||!session.token||busy)return;
    session.trackReply(run({action:"mode",dialog:id,revision:d.revision,window:session.token,mode:resume?"auto":"operator"},
      ()=>void info.refetch()));
  }
  const statusText=<Text numberOfLines={compactComposer?1:2} style={{flexShrink:1,minWidth:0,color:colors.foregroundMuted,fontSize:12,lineHeight:16}}>
    {status}{attachment?tr("conversation.pdfAttached"):""}{mine&&delivery?" · "+tr(delivery):""}</Text>;
  const miniInfo=editable?<Pressable testID="responder-switch" accessibilityRole="switch"
    accessibilityLabel={resume?tr("conversation.returnToHermes"):tr("conversation.takeOver")} accessibilityState={{checked:manual,disabled:busy||!session.token}}
    disabled={busy||!session.token} onPress={toggleMode}
    style={[{minHeight:44,minWidth:44,flexDirection:"row",alignItems:"center",gap:6},compactComposer?{maxWidth:"25%"}:{flex:1}]}>
    <View style={{width:32,height:20,borderRadius:10,padding:2,justifyContent:"center",alignItems:manual?"flex-end":"flex-start",
      backgroundColor:manual?colors.accent:colors.surface2,borderWidth:1,borderColor:manual?colors.accent:colors.border}}>
      <View style={{width:14,height:14,borderRadius:7,backgroundColor:manual?colors.accentForeground:colors.foregroundMuted}}/>
    </View>{compactComposer?<Text numberOfLines={1} style={{flexShrink:1,fontSize:11,color:colors.foregroundMuted}}>
      {mine?tr("conversation.you"):d?.mode==="auto"?"Hermes":tr(d?.operator?"conversation.colleague":"dialogs.manual")}</Text>:statusText}
  </Pressable>:<View style={{flex:1,minWidth:0}}>{statusText}</View>;
  return <View testID="conversation" style={{flex:1,minHeight:0,minWidth:0,gap:compactComposer?2:6}}
    onLayout={Platform.OS==="android"?e=>setShortViewport(e.nativeEvent.layout.height<150):undefined}>
    {!compactComposer&&<View style={{flexDirection:"row",alignItems:"center",gap:6}}>
      {close&&<Button title={tr("conversation.backToList")} onPress={close}/>}
      {d&&<View accessible accessibilityLabel={channelBrand(d.channel).name}><Icon icon={channelBrand(d.channel).icon} size={20}/></View>}
      <View style={{flex:1,minWidth:0}}>
        <Text numberOfLines={1} style={{color:colors.foreground,fontSize:19,fontWeight:"700"}}>{d?.name||tr("conversation.title")}</Text>
        {d&&channelBrand(d.channel).personal&&<Text style={{fontSize:12,color:colors.foregroundMuted}}>{tr("dialogs.workAccount",{name:channelBrand(d.channel).name})}</Text>}
        {d?.waiting==="operator_request"&&<Text numberOfLines={1} style={{fontSize:12,color:colors.foregroundMuted}}>{tr("conversation.humanRequested")}</Text>}
      </View>
      {!d?.temporary_access&&<Pressable accessibilityRole="button" accessibilityLabel={pinned?tr("conversation.unpin"):tr("conversation.pin")} accessibilityState={{selected:pinned}}
        disabled={!d||!shortcuts.data||shortcuts.isError||pinChange.isPending}
        onPress={()=>pinChange.mutate({dialog:id,person:state.person.id,pinned:!pinned})}
        style={{width:40,minHeight:40,alignItems:"center",justifyContent:"center"}}>
        <Icon name={pinned?"PinOff":"Pin"} size={20} color={pinned?colors.accent:colors.foregroundMuted}/>
      </Pressable>}
      {!d?.temporary_access&&<Button title={currentPanel==="details"?tr("conversation.backToMessages"):tr("conversation.details")} disabled={!d}
        onPress={()=>setPanel(currentPanel==="details"?"messages":"details")}/>}
    </View>}
    {pinChange.isError&&<Copy>{tr("conversation.pinFailed")}</Copy>}
    {d?.send_blocked&&<Copy>{tr("conversation.maxSendBlocked")}</Copy>}
    {!d?<View style={{flex:1}}><Copy>{session.offline?tr("conversation.retrying"):info.isError?tr("conversation.loadFailed"):tr("conversation.loadingMessages")}</Copy>
      {info.isError&&<Button title={tr("common.refresh")} onPress={()=>void info.refetch()}/>}</View>:
      currentPanel==="details"?<DialogTools d={d} cards={cards} state={state} run={run} busy={busy} scope={scope}/>:
      currentPanel==="reply"?<ScrollView testID="reply-options" keyboardShouldPersistTaps="handled" style={{flex:1,minHeight:0}} contentContainerStyle={{gap:10,paddingVertical:5}}>
        <Copy bold>{tr("conversation.replyAs")}</Copy>
        {d&&window&&channelBrand(d.channel).personal&&d.mode==="operator"&&(!d.operator||mine)&&<>
          <Button title={tr("conversation.prepareDraft")} disabled={busy||suggestion.isPending||!!draft||file.hasDraft||!!attachment} onPress={()=>
            suggestion.mutate({dialog:id,window,revision:d.revision},{onSuccess:value=>setDraft(current=>current||value.text)})}/>
          {suggestion.isError&&<Copy>{tr("conversation.draftFailed")}</Copy>}
        </>}
        <RoleSelect value={dept} change={setDept} allowed={full?undefined:[state.person.role]}/>
        {(!!versions.length||!!olderJobs.length)&&<><Copy bold>{tr("conversation.attachProject")}</Copy><Row>{versions.map(v=>
          <Button key={v.job+v.id} disabled={file.hasDraft||file.pending||busy} primary={attachment===v.job+"/"+v.id} title={tr("conversation.version",{name:v.name,number:v.number})}
            onPress={()=>setFile(attachment===v.job+"/"+v.id?"":v.job+"/"+v.id)}/>)}{olderJobs.map(j=><Button key={j.id} disabled={file.hasDraft||file.pending||busy} primary={attachment===j.id}
          title={"PDF · "+when(j.created_at)} onPress={()=>setFile(attachment===j.id?"":j.id)}/>)}</Row></>}
        <Button title={tr("conversation.backToMessages")} onPress={()=>setPanel("messages")}/>
      </ScrollView>:<Transcript run={run} d={d} host={host} scope={scope} person={state.person.id} updated={info.dataUpdatedAt} window={window}/>}
    <View testID="dialog-composer" style={{flexShrink:0,gap:compactComposer?0:5,paddingTop:compactComposer?0:6,borderTopWidth:1,borderColor:colors.border,backgroundColor:colors.surface0}}>
      {!compactComposer&&<View style={{flexDirection:"row",alignItems:"center",gap:6}}>
        {miniInfo}
        {editable&&<Button title={currentPanel==="reply"?tr("common.done"):tr("conversation.replyOptions")} onPress={()=>setPanel(currentPanel==="reply"?"messages":"reply")}/>}
      </View>}
      {file.feedback}
      <View style={{flexDirection:"row",alignItems:"center",gap:6}}>
        {compactComposer&&miniInfo}
        {editable&&<Pressable testID="attach-file" accessibilityRole="button" accessibilityLabel={tr("conversation.attachFile")}
          disabled={!window||busy||held||!!attachment||file.hasDraft||file.pending}
          style={{width:40,minHeight:44,alignItems:"center",justifyContent:"center",opacity:busy||held||attachment||file.hasDraft||file.pending?0.45:1}}
          onPress={()=>void file.pick()}><Icon name="Paperclip" size={21} color={colors.foreground}/></Pressable>}
        <TextInput testID="reply-input" accessibilityLabel={tr("conversation.messageCustomer")} placeholder={tr(file.hasDraft||attachment?"conversation.caption":"conversation.messageCustomer")} multiline disableFullscreenUI
          onFocus={()=>setFocused(true)} onBlur={()=>setFocused(false)} editable={editable&&!busy} value={draft} onChangeText={setDraft} maxLength={d?.reply_limits?.[dept]?.[file.hasDraft||attachment?"caption":"text"] ?? 4096}
          placeholderTextColor={colors.foregroundMuted} style={{flex:1,minWidth:0,height:44,paddingHorizontal:10,paddingVertical:7,
            textAlignVertical:"center",borderWidth:1,borderColor:colors.border,borderRadius:7,fontSize:15,
            backgroundColor:colors.surface1,color:colors.foreground}}/>
        <Button title={tr("common.send")} primary disabled={!editable||!session.token||busy||held||!hasContent||file.pending} onPress={submit}/>
      </View>
      {held&&!busy&&<Button title={tr("conversation.reviewedHistory")} onPress={()=>setHeld(false)}/>}
    </View>
  </View>;
}

