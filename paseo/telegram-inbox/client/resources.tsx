import {useOfficeI18n, type Translate} from "./i18n";
import {useQuery} from "@tanstack/react-query";
import {useRpc} from "@getpaseo/plugin/client";
import {useState} from "react";
import {StyleSheet, View} from "react-native";
import {resourceRpc, type ContainerResource} from "../shared/contracts";
import {Box,Button,Copy,Row,useColors} from "./controls";


function Meter({label,text,used}:{label:string;text:string;used:number|null}){
  const c=useColors();
  return <View style={{gap:4,flexGrow:1,flexBasis:170,minWidth:0}}>
    <Copy muted>{label}</Copy><Copy bold>{text}</Copy>
    <View accessible={false} style={{height:4,backgroundColor:c.border,borderRadius:2,overflow:"hidden"}}>
      {used!==null&&<View style={{height:4,width:`${Math.max(0,Math.min(100,used))}%`,backgroundColor:c.accent}}/>}
    </View></View>;
}

function containerBytes(bytes:number|null, format:Intl.NumberFormat, tr:Translate){
  if(bytes===null)return "—";
  if(bytes>=1024**3)return tr("resources.gib",{value:format.format(bytes/1024**3)});
  if(bytes>=1024**2)return tr("files.mib",{size:format.format(bytes/1024**2)});
  if(bytes>=1024)return tr("files.kib",{size:format.format(bytes/1024)});
  return tr("files.bytes",{size:format.format(bytes)});
}

const table=StyleSheet.create({
  row:{flexDirection:"row",alignItems:"center",gap:12},
  name:{flex:2,minWidth:0},
  values:{flexDirection:"row",gap:10},
  value:{flex:1,minWidth:0,justifyContent:"space-between"},
});

function ContainerTable({rows}:{rows?:ContainerResource[]|null}){
  const {tr,locale}=useOfficeI18n();
  const colors=useColors();
  const [compact,setCompact]=useState(false);
  const number=new Intl.NumberFormat(locale,{maximumFractionDigits:1});
  const percent=new Intl.NumberFormat(locale,{style:"percent",maximumFractionDigits:1});
  const labels=[tr("resources.hostCpu"),tr("resources.ram"),tr("resources.disk")];
  function metrics(row?:ContainerResource){
    const values=row ? [row.cpu_percent===null?"—":percent.format(row.cpu_percent/100),
      containerBytes(row.memory_used,number,tr),containerBytes(row.writable_bytes,number,tr)] : labels;
    return <View style={[table.values,!compact&&{flex:3}]}>
      {values.map((value,i)=><View key={labels[i]} style={table.value}>
        {compact&&<Copy muted>{labels[i]}</Copy>}<Copy muted={!row}>{value}</Copy>
      </View>)}
    </View>;
  }
  return <View onLayout={e=>setCompact(e.nativeEvent.layout.width<550)} style={{gap:6}}>
    <View style={table.row}><View style={table.name}><Copy bold>{tr("resources.containers")}</Copy></View>
      {!compact&&!!rows?.length&&metrics()}</View>
    {rows?.map(row=><View key={row.name} style={[compact?{gap:4}:table.row,
      {paddingTop:6,borderTopWidth:StyleSheet.hairlineWidth,borderColor:colors.border}]}>
      <View style={!compact&&table.name}><Copy bold>{row.name}</Copy>
        {row.state!=="running"&&<Copy muted>{tr(`containerStates.${row.state}`)}</Copy>}</View>
      {metrics(row)}
    </View>)}
    <Copy muted>{!rows ? tr("resources.containersUnavailable") :
      rows.length ? tr("resources.diskScope") : tr("resources.noContainers")}</Copy>
  </View>;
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
    </View><Copy muted>{tr("resources.measured",{when:new Date(r.measured_at).toLocaleString(locale)})}</Copy>
    <ContainerTable rows={r.containers}/></>}
    {q.isError?<Copy>{tr("resources.refreshFailed")}</Copy>:!r?<Copy muted>{tr("resources.loading")}</Copy>:null}</Box>;
}

