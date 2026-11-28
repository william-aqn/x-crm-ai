import {useQuery} from "@tanstack/react-query";
import {useRpc} from "@getpaseo/plugin/client";
import {View} from "react-native";
import {resourceRpc} from "../shared/contracts";
import {Box,Button,Copy,Row,useColors} from "./controls";

const number=new Intl.NumberFormat("ru-RU",{maximumFractionDigits:1});
const gib=(bytes:number)=>number.format(bytes/(1024**3))+" ГиБ";

function Meter({label,text,used}:{label:string;text:string;used:number|null}){
  const c=useColors();
  return <View style={{gap:4,flexGrow:1,flexBasis:170,minWidth:0}}>
    <Copy muted>{label}</Copy><Copy bold>{text}</Copy>
    <View accessible={false} style={{height:4,backgroundColor:c.border,borderRadius:2,overflow:"hidden"}}>
      {used!==null&&<View style={{height:4,width:`${Math.max(0,Math.min(100,used))}%`,backgroundColor:c.accent}}/>}
    </View></View>;
}

export function Resources({scope}:{scope:string}){
  const read=useRpc(resourceRpc);
  const q=useQuery({queryKey:[scope,"resources"],queryFn:()=>read({}),refetchInterval:30000,retry:false});
  const r=q.data;
  return <Box><Row><Copy bold>Ресурсы сервера XCRM</Copy>
    <Button title="Обновить" disabled={q.isFetching} onPress={()=>void q.refetch()}/></Row>
    {r&&<><View style={{flexDirection:"row",flexWrap:"wrap",gap:16}}>
      <Meter label="Диск" text={gib(r.disk_free)+" свободно из "+gib(r.disk_total)} used={100*(1-r.disk_free/r.disk_total)}/>
      <Meter label="Оперативная память" text={gib(r.memory_used)+" занято из "+gib(r.memory_total)} used={100*r.memory_used/r.memory_total}/>
      <Meter label={"Процессор · "+r.cpu_count+" vCPU"} text={r.cpu_percent===null?"Первый замер":number.format(r.cpu_percent)+" %"} used={r.cpu_percent}/>
    </View><Copy muted>Замер {new Date(r.measured_at).toLocaleString("ru-RU")}</Copy></>}
    {q.isError?<Copy>Не удалось обновить показатели сервера.</Copy>:!r?<Copy muted>Получаем показатели…</Copy>:null}</Box>;
}

