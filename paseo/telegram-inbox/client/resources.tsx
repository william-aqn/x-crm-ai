import {useOfficeI18n} from "./i18n";
import {useQuery} from "@tanstack/react-query";
import {useRpc} from "@getpaseo/plugin/client";
import {View} from "react-native";
import {resourceRpc} from "../shared/contracts";
import {Box,Button,Copy,Row,useColors} from "./controls";


function Meter({label,text,used}:{label:string;text:string;used:number|null}){
  const c=useColors();
  return <View style={{gap:4,flexGrow:1,flexBasis:170,minWidth:0}}>
    <Copy muted>{label}</Copy><Copy bold>{text}</Copy>
    <View accessible={false} style={{height:4,backgroundColor:c.border,borderRadius:2,overflow:"hidden"}}>
      {used!==null&&<View style={{height:4,width:`${Math.max(0,Math.min(100,used))}%`,backgroundColor:c.accent}}/>}
    </View></View>;
}

export function Resources({scope}:{scope:string}){
  const {tr, locale}=useOfficeI18n();
  const number=new Intl.NumberFormat(locale,{maximumFractionDigits:1});
  const gib=(bytes:number)=>tr("resources.gib",{value:number.format(bytes/(1024**3))});
  const read=useRpc(resourceRpc);
  const q=useQuery({queryKey:[scope,"resources"],queryFn:()=>read({}),refetchInterval:30000,retry:false});
  const r=q.data;
  return <Box><Row><Copy bold>{tr("resources.title")}</Copy>
    <Button title={tr("common.refresh")} disabled={q.isFetching} onPress={()=>void q.refetch()}/></Row>
    {r&&<><View style={{flexDirection:"row",flexWrap:"wrap",gap:16}}>
      <Meter label={tr("resources.disk")} text={tr("resources.freeOf",{free:gib(r.disk_free),total:gib(r.disk_total)})} used={100*(1-r.disk_free/r.disk_total)}/>
      <Meter label={tr("resources.memory")} text={tr("resources.usedOf",{used:gib(r.memory_used),total:gib(r.memory_total)})} used={100*r.memory_used/r.memory_total}/>
      <Meter label={tr("resources.cpu",{count:r.cpu_count})} text={r.cpu_percent===null?tr("resources.firstSample"):(r.cpu_percent/100).toLocaleString(locale,{style:"percent",maximumFractionDigits:1})} used={r.cpu_percent}/>
    </View><Copy muted>{tr("resources.measured",{when:new Date(r.measured_at).toLocaleString(locale)})}</Copy></>}
    {q.isError?<Copy>{tr("resources.refreshFailed")}</Copy>:!r?<Copy muted>{tr("resources.loading")}</Copy>:null}</Box>;
}

