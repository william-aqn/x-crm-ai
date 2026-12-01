import {useState} from "react";
import {useMutation} from "@tanstack/react-query";
import {openExternalUrl,useRpc} from "@getpaseo/plugin/client";
import {View} from "react-native";
import {kindName,kinds,labels,setupRpc,type State,type Role,type Action} from "../shared/contracts";
import {Box,Button,Confirm,Copy,Field,RoleSelect,Row,Title,useColors,when} from "./controls";

import {useAgendaChange} from "./agenda-change";
import {ManagerChoice} from "./agenda-editor";
import {Resources} from "./resources";
import {OurCompanies} from "./companies";
import {RelaySettings,WorkstationPassword} from "./relay";

export type Run=(action:Action,done?:(r:{code?:string;status?:string;url?:string;agent?:string})=>void)=>void|Promise<unknown>;
export function StationIdentity({device,state}:{device:State["devices"][number];state:State}) {
  const colors=useColors();
  const sameName=state.devices.some(d=>d.id!==device.id && d.name===device.name);
  const lastSeen=device.last_seen ? when(new Date(device.last_seen*1000).toISOString()) : "";
  return <View style={{gap:2,flexShrink:1}}>
    <Copy bold>{device.name}{sameName?" · "+device.id.slice(-6): ""}{device.id===state.device_id?" · этот ПК":""}</Copy>
    <Row><View accessible={false} style={{width:8,height:8,borderRadius:4,backgroundColor:device.online?colors.statusSuccess:colors.foregroundMuted}}/>
      <Copy muted={!device.online}>{device.online?"Онлайн":"Офлайн"} · {labels[device.profile]}</Copy></Row>
    {!device.online && <Copy muted>{lastSeen?"Последняя связь "+lastSeen:"Ещё не выходило на связь"}</Copy>}
  </View>;
}
export function Connect({initial,origin,profile:initialRole,login,refresh,cancel}:{initial:string;origin:string;profile:Role;login:"owner"|"invite";refresh:()=>void;cancel?:()=>void}){
  const [server,setServer]=useState(origin),[name,setName]=useState(initial),[profile,setRole]=useState<Role>(initialRole),[invite,setInvite]=useState("");
  const [staff,setStaff]=useState(login==="invite");
  const connect=useRpc(setupRpc);
  const mutation=useMutation({mutationFn:connect,retry:false,onSuccess:refresh});
  return <Box><Title>Подключить рабочее место</Title>
    <Field label="HTTPS-адрес сервера" value={server} change={setServer}/><Field label="Название компьютера" value={name} change={setName}/>
    <Row><Button title="Я владелец" primary={!staff} onPress={()=>setStaff(false)}/><Button title="Есть приглашение" primary={staff} onPress={()=>setStaff(true)}/></Row>
    {staff?<Field label="Одноразовое приглашение" value={invite} change={setInvite} secret/>:<><Copy muted>Назначение этого компьютера</Copy><RoleSelect value={profile} change={setRole}/></>}
    <Button title={staff?"Принять приглашение":"Получить код входа"} disabled={mutation.isPending||!name.trim()||(staff&&!invite.trim())}
      onPress={()=>mutation.mutate({origin:server,name,profile,invite:staff?invite.trim():undefined})}/>
    {cancel&&<Button title="Вернуться к текущему входу" onPress={cancel}/>}{mutation.error&&<Copy>{mutation.error.message}</Copy>}</Box>;
}
export function Jobs({state,run,dialog}:{state:State;run:Run;dialog?:string}){
  const rows=state.jobs.filter(j=>dialog===undefined||j.dialog===dialog);
  const status={queued:"В очереди",running:"Выполняется",ready:"PDF готов",failed:"Ошибка адаптера"};
  return <>{rows.map(j=><Box key={j.id}><Copy bold>{kindName[j.kind]}{j.test?" · проверка":""}</Copy>
    <Copy muted>{state.devices.find(d=>d.id===j.device)?.name||"Назначенное рабочее место"} · {status[j.status]}</Copy>
    <Row>{j.status==="ready"&&<Button title="Открыть PDF" onPress={()=>run({action:"pdf-link",job:j.id},r=>{if(r.url)void openExternalUrl(r.url);})}/>}
    {j.device===state.device_id&&<Button title="Открыть локального агента" onPress={()=>run({action:"agent",job:j.id})}/>}</Row></Box>)}</>;
}
export function Stations({host,scope,state,run,health,busy,editLogin}:{host:string;scope:string;state:State;run:Run;health:{cad:boolean;codex:boolean;fileIssue?:string};busy:boolean;editLogin:()=>void}){
  const [inviteName,setName]=useState(""),[role,setRole]=useState<Role>("sales"),[code,setCode]=useState("");
  const calendar=useAgendaChange(scope,host),[choosing,setChoosing]=useState("");
  const calendars=state.calendars??[];
  const full=["integrator","director"].includes(state.person.role);
  return <View style={{gap:12}}><Row><Title>Настройки XCRM</Title><Button title="Изменить настройки входа" onPress={editLogin}/></Row>
    {full&&<><RelaySettings scope={scope}/><OurCompanies scope={scope}/></>}<Resources scope={scope}/>{!!health.fileIssue&&<Box><Copy bold>Выгрузка файлов</Copy><Copy>{health.fileIssue}</Copy></Box>}<Title>Рабочие места</Title><Copy>{state.person.name} · {labels[state.person.role]}</Copy>
    {state.devices.map(d=><Box key={d.id}><StationIdentity device={d} state={state}/>
      {full&&d.id===state.device_id&&<WorkstationPassword scope={scope}/>}
      {d.id===state.device_id&&<><Copy>Codex {health.codex?"доступен":"не обнаружен"} · AutoCAD MCP {health.cad?"готов":"ожидает программу или адаптер"}</Copy>
      <Row><Button title="Проверить программы" disabled={busy} onPress={()=>run({action:"probe"})}/></Row></>}
      <Row>{kinds.filter(k=>["integrator","director"].includes(d.profile)||({sales_check:"sales",invoice_sample:"accounting",drawing_pdf:"design"}[k]===d.profile))
        .map(k=><Button key={k} title={(d.verified.includes(k)?"✓ ":"Тест · ")+kindName[k]} disabled={busy}
          onPress={()=>run({action:"job",kind:k,dialog:"",device:d.id})}/>)}</Row>
      {full&&d.id!==state.device_id&&<Confirm label="Отозвать доступ ПК" run={()=>run({action:"revoke-device",device:d.id})}/>}</Box>)}
    {full&&<Box><Title>Сотрудники</Title>{state.people.map(p=><Row key={p.id}><Copy>{p.name} · {labels[p.role]}</Copy>
      {p.id!=="owner"&&<Button title="Пригласить на ПК" onPress={()=>run({action:"invite",name:p.name,role:p.role,person:p.id},r=>setCode(r.code||""))}/>}
      {p.id!=="owner"&&p.id!==state.person.id&&<Confirm label="Отозвать" run={()=>run({action:"revoke",person:p.id})}/>}</Row>)}
      <Field label="Имя нового сотрудника" value={inviteName} change={setName}/><RoleSelect value={role} change={setRole}/>
      <Button title="Создать приглашение" disabled={!inviteName.trim()||busy} onPress={()=>run({action:"invite",name:inviteName.trim(),role},r=>{setCode(r.code||"");setName("");})}/>
      {code?<><Copy muted>Одноразовый код действует 15 минут</Copy><Copy bold>{code}</Copy><Button title="Скрыть код" onPress={()=>setCode("")}/></>:null}</Box>}
    {full&&state.people.some(p=>!["integrator","director"].includes(p.role))&&<Box><Title>Календари сотрудников</Title>
      {state.people.filter(p=>!["integrator","director"].includes(p.role)).map(p=><View key={p.id} style={{gap:5}}>
        <Row><Copy bold>{p.name}</Copy><Button title={calendars.find(m=>m.id===p.agenda_manager)?.name||"Подключить календарь"} onPress={()=>setChoosing(choosing===p.id?"":p.id)}/></Row>
        {choosing===p.id&&<><ManagerChoice managers={calendars} value={p.agenda_manager||""} change={manager=>calendar.save({kind:"calendar_link",data:{person:p.id,manager}},()=>setChoosing(""))}/>
          <Row>{p.agenda_manager?<Button title="Отвязать календарь" disabled={calendar.busy} onPress={()=>calendar.save({kind:"calendar_link",data:{person:p.id,manager:""}},()=>setChoosing(""))}/>:
          <Button title="Создать личный календарь" disabled={calendar.busy} onPress={()=>calendar.save({kind:"calendar_create",data:{person:p.id}},()=>setChoosing(""))}/>}</Row></>}
      </View>)}{!!calendar.error&&<Copy>{calendar.error}</Copy>}</Box>}
    <Title>Задания</Title><Jobs state={state} run={run}/><Confirm label="Отключить этот профиль" run={()=>run({action:"disconnect"})}/></View>;
}

