import {useOfficeI18n} from "./i18n";
import {useState} from "react";
import {useMutation} from "@tanstack/react-query";
import {openExternalUrl,useRpc} from "@getpaseo/plugin/client";
import {View} from "react-native";
import {kindName,kinds,labels,setupRpc,type State,type Role,type Action} from "../shared/contracts";
import {Box,Button,Confirm,Copy,Field,RoleSelect,Row,Title,useColors} from "./controls";

import {useAgendaChange} from "./agenda-change";
import {ManagerChoice} from "./agenda-editor";
import {Resources} from "./resources";
import {OurCompanies} from "./companies";
import {ProductAccess} from "./product-access";
import {LocalMax} from "./local-max";
import {RelaySettings,WorkstationPassword} from "./relay";
import {AudioSettings} from "./audio-settings";

export type Run=(action:Action,done?:(r:{code?:string;status?:string;url?:string;agent?:string})=>void)=>void|Promise<unknown>;
export function StationIdentity({device,state}:{device:State["devices"][number];state:State}) {
  const {tr, when}=useOfficeI18n();
  const colors=useColors();
  const sameName=state.devices.some(d=>d.id!==device.id && d.name===device.name);
  const lastSeen=device.last_seen ? when(new Date(device.last_seen*1000).toISOString()) : "";
  return <View style={{gap:2,flexShrink:1}}>
    <Copy bold>{device.name}{sameName?" · "+device.id.slice(-6): ""}{device.id===state.device_id?tr("stations.thisComputer"):""}</Copy>
    <Row><View accessible={false} style={{width:8,height:8,borderRadius:4,backgroundColor:device.online?colors.statusSuccess:colors.foregroundMuted}}/>
      <Copy muted={!device.online}>{device.online?tr("stations.online"):tr("stations.offline")} · {tr(labels[device.profile])}</Copy></Row>
    {!device.online && <Copy muted>{lastSeen?tr("stations.lastSeen",{when:lastSeen}):tr("stations.neverSeen")}</Copy>}
  </View>;
}
export function Connect({initial,origin,profile:initialRole,login,refresh,cancel}:{initial:string;origin:string;profile:Role;login:"owner"|"invite";refresh:()=>void;cancel?:()=>void}){
  const {tr, statusText}=useOfficeI18n();
  const [server,setServer]=useState(origin),[name,setName]=useState(initial),[profile,setRole]=useState<Role>(initialRole),[invite,setInvite]=useState("");
  const [staff,setStaff]=useState(login==="invite");
  const connect=useRpc(setupRpc);
  const mutation=useMutation({mutationFn:connect,retry:false,onSuccess:refresh});
  return <Box><Title>{tr("stations.connect")}</Title>
    <Field label={tr("stations.serverUrl")} value={server} change={setServer}/><Field label={tr("stations.computerName")} value={name} change={setName}/>
    <Row><Button title={tr("stations.owner")} primary={!staff} onPress={()=>setStaff(false)}/><Button title={tr("stations.invited")} primary={staff} onPress={()=>setStaff(true)}/></Row>
    {staff?<Field label={tr("stations.invitation")} value={invite} change={setInvite} secret/>:<><Copy muted>{tr("stations.purpose")}</Copy><RoleSelect value={profile} change={setRole}/></>}
    <Button title={staff?tr("stations.acceptInvite"):tr("stations.loginCode")} disabled={mutation.isPending||!name.trim()||(staff&&!invite.trim())}
      onPress={()=>mutation.mutate({origin:server,name,profile,invite:staff?invite.trim():undefined})}/>
    {cancel&&<Button title={tr("stations.backToLogin")} onPress={cancel}/>}{mutation.error&&<Copy>{statusText(mutation.error.message)}</Copy>}</Box>;
}
export function Jobs({state,run,dialog}:{state:State;run:Run;dialog?:string}){
  const {tr}=useOfficeI18n();
  const rows=state.jobs.filter(j=>dialog===undefined||j.dialog===dialog);
  const status={queued:tr("jobs.queued"),running:tr("jobs.running"),ready:tr("jobs.ready"),failed:tr("jobs.failed")};
  return <>{rows.map(j=><Box key={j.id}><Copy bold>{tr(kindName[j.kind])}{j.test?tr("jobs.test"):""}</Copy>
    <Copy muted>{state.devices.find(d=>d.id===j.device)?.name||tr("jobs.assignedStation")} · {status[j.status]}</Copy>
    <Row>{j.status==="ready"&&<Button title={tr("jobs.openPdf")} onPress={()=>run({action:"pdf-link",job:j.id},r=>{if(r.url)void openExternalUrl(r.url);})}/>}
    {j.device===state.device_id&&<Button title={tr("jobs.openAgent")} onPress={()=>run({action:"agent",job:j.id})}/>}</Row></Box>)}</>;
}
export function Stations({host,scope,state,run,health,busy,editLogin}:{host:string;scope:string;state:State;run:Run;health:{cad:boolean;codex:boolean;fileIssue?:string};busy:boolean;editLogin:()=>void}){
  const {tr, statusText, displayName}=useOfficeI18n();
  const [inviteName,setName]=useState(""),[role,setRole]=useState<Role>("sales"),[code,setCode]=useState("");
  const calendar=useAgendaChange(scope,host),[choosing,setChoosing]=useState("");
  const calendars=state.calendars??[];
  const full=["integrator","director"].includes(state.person.role);
  return <View style={{gap:12}}><Row><Title>{tr("nav.settings")}</Title><Button title={tr("stations.editSignIn")} onPress={editLogin}/></Row>
    {state.person.id==="owner"&&<><LocalMax key={scope}/><ProductAccess scope={scope}/></>}
    {full&&<><RelaySettings scope={scope}/><OurCompanies scope={scope}/></>}<Resources scope={scope}/>{!!health.fileIssue&&<Box><Copy bold>{tr("stations.uploads")}</Copy><Copy>{statusText(health.fileIssue)}</Copy></Box>}<Title>{tr("stations.title")}</Title><Copy>{displayName(state.person.id,state.person.name)} · {tr(labels[state.person.role])}</Copy>
    {state.devices.map(d=><Box key={d.id}><StationIdentity device={d} state={state}/>
      {full&&d.id===state.device_id&&<WorkstationPassword scope={scope}/>}
      {d.id===state.device_id&&<><AudioSettings scope={scope}/><Copy>Codex {health.codex?tr("stations.available"):tr("stations.notFound")} · AutoCAD MCP {health.cad?tr("stations.ready"):tr("stations.awaitingAdapter")}</Copy>
      <Row><Button title={tr("stations.checkApps")} disabled={busy} onPress={()=>run({action:"probe"})}/></Row></>}
      <Row>{kinds.filter(k=>["integrator","director"].includes(d.profile)||({sales_check:"sales",invoice_sample:"accounting",drawing_pdf:"design"}[k]===d.profile))
        .map(k=><Button key={k} title={d.verified.includes(k)?"✓ "+tr(kindName[k]):tr("stations.test",{job:tr(kindName[k])})} disabled={busy}
          onPress={()=>run({action:"job",kind:k,dialog:"",device:d.id})}/>)}</Row>
      {full&&d.id!==state.device_id&&<Confirm label={tr("stations.revokeDevice")} run={()=>run({action:"revoke-device",device:d.id})}/>}</Box>)}
    {full&&<Box><Title>{tr("stations.people")}</Title>{state.people.map(p=><Row key={p.id}><Copy>{displayName(p.id,p.name)} · {tr(labels[p.role])}</Copy>
      {p.id!=="owner"&&<Button title={tr("stations.inviteDevice")} onPress={()=>run({action:"invite",name:p.name,role:p.role,person:p.id},r=>setCode(r.code||""))}/>}
      {p.id!=="owner"&&p.id!==state.person.id&&<Confirm label={tr("stations.revoke")} run={()=>run({action:"revoke",person:p.id})}/>}</Row>)}
      <Field label={tr("stations.employeeName")} value={inviteName} change={setName}/><RoleSelect value={role} change={setRole}/>
      <Button title={tr("stations.createInvite")} disabled={!inviteName.trim()||busy} onPress={()=>run({action:"invite",name:inviteName.trim(),role},r=>{setCode(r.code||"");setName("");})}/>
      {code?<><Copy muted>{tr("stations.inviteExpiry")}</Copy><Copy bold>{code}</Copy><Button title={tr("stations.hideCode")} onPress={()=>setCode("")}/></>:null}</Box>}
    {full&&state.people.some(p=>!["integrator","director"].includes(p.role))&&<Box><Title>{tr("stations.calendars")}</Title>
      {state.people.filter(p=>!["integrator","director"].includes(p.role)).map(p=><View key={p.id} style={{gap:5}}>
        <Row><Copy bold>{displayName(p.id,p.name)}</Copy><Button title={displayName(p.agenda_manager,calendars.find(m=>m.id===p.agenda_manager)?.name)||tr("stations.linkCalendar")} onPress={()=>setChoosing(choosing===p.id?"":p.id)}/></Row>
        {choosing===p.id&&<><ManagerChoice managers={calendars} value={p.agenda_manager||""} change={manager=>calendar.save({kind:"calendar_link",data:{person:p.id,manager}},()=>setChoosing(""))}/>
          <Row>{p.agenda_manager?<Button title={tr("stations.unlinkCalendar")} disabled={calendar.busy} onPress={()=>calendar.save({kind:"calendar_link",data:{person:p.id,manager:""}},()=>setChoosing(""))}/>:
          <Button title={tr("stations.createCalendar")} disabled={calendar.busy} onPress={()=>calendar.save({kind:"calendar_create",data:{person:p.id}},()=>setChoosing(""))}/>}</Row></>}
      </View>)}{!!calendar.error&&<Copy>{statusText(calendar.error)}</Copy>}</Box>}
    <Title>{tr("jobs.title")}</Title><Jobs state={state} run={run}/><Confirm label={tr("stations.disconnect")} run={()=>run({action:"disconnect"})}/></View>;
}

