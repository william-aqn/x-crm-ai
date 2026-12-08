import {useOfficeI18n} from "./i18n";
import {useState} from "react";
import {useRpc} from "@getpaseo/plugin/client";
import {Icon} from "@getpaseo/plugin/client/ui";
import {channelBrand} from "../shared/channels";
import {useMutation} from "@tanstack/react-query";
import {Pressable,ScrollView,Text,View} from "react-native";
import {z} from "zod";
import {card,detail,dialog,recallDialogRpc,type State} from "../shared/contracts";
import {Box,Button,Copy,Field,Row,Title,useColors} from "./controls";
import {Jobs,StationIdentity,type Run} from "./stations";
import {MemoryDetails} from "./memory";
import {Archive} from "./archive";
import {MessageMedia} from "./message-media";
import {InviteButton} from "./invitations";
export type Card=z.infer<typeof card>;
type Dialog=z.infer<typeof dialog>;
export type Detail=z.infer<typeof detail>;

export function Directory({cards,scan,dialogs,open,scope,full}:{cards:Card[];scan?:{completed:number;total:number}|null;dialogs:Dialog[];open:(id:string)=>void;scope:string;full:boolean}){
  const {tr, locale}=useOfficeI18n();
  const [q,set]=useState("");
  const [archive,setArchive]=useState(false);
  const items=cards.filter(c=>(c.name+" "+c.summary).toLocaleLowerCase(locale).includes(q.toLocaleLowerCase(locale)));
  if(full&&archive)return <Archive scope={scope} close={()=>setArchive(false)}/>;
  return <View style={{gap:10}}><Title>{tr("nav.customers")}</Title><Copy muted>{tr("customers.bank",{count:cards.length})}</Copy>
    {full&&scan&&scan.completed<scan.total&&<Copy muted>{tr("customers.scanProgress", {completed:scan.completed, total:scan.total})}</Copy>}
    {full&&<Row><Button title={tr("archive.title")} onPress={()=>setArchive(true)}/></Row>}
    <Field label={tr("customers.search")} value={q} change={set}/>
    {!items.length&&<Copy>{tr("customers.noMatches")}</Copy>}
    {items.map(c=><Box key={c.id}><Copy bold>{c.name}</Copy>
      {c.kind==="prospect"&&<Copy muted>{tr("customers.prospect")}</Copy>}
      {c.kind==="alias"&&<Copy muted>{tr("customers.alias")}</Copy>}
      {!!c.summary&&<Copy>{c.summary}</Copy>}
      {!!c.sources&&<Copy muted>{tr("customers.sources",{count:c.sources})}{c.last?" · "+c.last:""}</Copy>}
      <Row><InviteButton target={{kind:"client",subject:c.id}}/></Row>
      <MemoryDetails scope={scope} client={c.id} hasProjects={c.has_projects} full={full}/>
      <Row>{dialogs.filter(d=>d.client===c.id).map(d=><Button key={d.id} title={tr("customers.conversation",{name:d.name})} onPress={()=>open(d.id)}/>)}</Row></Box>)}</View>;
}

export function DialogList({rows,open,selected,unreadOnly,showAll}:{
  rows:Dialog[];open:(id:string)=>void;selected:string;unreadOnly:boolean;showAll:()=>void;
}) {
  const {tr, when, locale}=useOfficeI18n();
  const [search,setSearch]=useState("");
  const colors=useColors();
  const term=search.trim().toLocaleLowerCase(locale);
  const visible=rows.filter(d=>(!unreadOnly || d.unread) && (d.name+" "+d.preview).toLocaleLowerCase(locale).includes(term))
    .sort((a,b)=>Number(b.unread)-Number(a.unread));
  return <View style={{flex:1,minHeight:0,gap:8}}>
    {unreadOnly&&<Row><Title>{tr("dialogs.unread")}</Title><Button title={tr("dialogs.all")} onPress={showAll}/></Row>}
    <Field label={tr("dialogs.search")} value={search} change={setSearch}/>
    <ScrollView testID="dialog-list" style={{flex:1,minHeight:0}} keyboardShouldPersistTaps="handled" contentContainerStyle={{gap:6}}>
      {!visible.length&&<Copy muted>{term?tr("dialogs.noMatches"):unreadOnly?tr("dialogs.allRead"):tr("dialogs.empty")}</Copy>}
      {visible.map(d=><Pressable key={d.id} accessibilityRole="button" accessibilityLabel={channelBrand(d.channel).name+" · "+(d.unread?tr("dialogs.hasUnread",{name:d.name}):d.name)}
        accessibilityState={{selected:d.id===selected}} onPress={()=>open(d.id)}
        style={{borderWidth:1,borderColor:d.id===selected?colors.accent:colors.border,backgroundColor:d.id===selected?colors.surface2:colors.surface1,
          borderRadius:9,padding:10,gap:3}}>
        <View style={{flexDirection:"row",alignItems:"center",gap:6}}>
          {d.unread&&<View style={{width:8,height:8,borderRadius:4,backgroundColor:colors.accent}}/>}
          <Icon icon={channelBrand(d.channel).icon} size={18}/>
          <Text numberOfLines={1} style={{flex:1,color:colors.foreground,fontSize:15,fontWeight:d.unread?"700":"600"}}>{d.name}</Text>
          <Text style={{fontSize:11,color:colors.foregroundMuted}}>{when(d.updated_at)}</Text>
        </View>
        <Text numberOfLines={2} style={{color:colors.foreground,fontSize:14}}>{d.preview}</Text>
        <Text numberOfLines={1} style={{color:colors.foregroundMuted,fontSize:12}}>
          {channelBrand(d.channel).personal&&tr("dialogs.workAccount",{name:channelBrand(d.channel).name})+" · "}
          {d.mode==="auto"?"Hermes":tr("dialogs.manual")}{d.needs_attention?tr("dialogs.needsAttention"):""}
        </Text>
      </Pressable>)}
    </ScrollView>
  </View>;
}

export function DialogTools({d,state,run,busy,cards,scope}:{d:Detail;state:State;run:Run;busy:boolean;cards:Card[];scope:string}) {
  const {tr, displayName, when}=useOfficeI18n();
  const [query,setQuery]=useState("");
  const search=useMutation({mutationFn:useRpc(recallDialogRpc),retry:false});
  const [candidate,setCandidate]=useState(""),[linking,setLinking]=useState(false);
  const id=d.id, full=["integrator","director"].includes(state.person.role);
  const client=cards.find(c=>c.id===d.client);
  return <ScrollView testID="dialog-tools" style={{flex:1,minHeight:0}} keyboardShouldPersistTaps="handled" contentContainerStyle={{gap:9,paddingVertical:4}}>
    <Box><Copy bold>{tr("customers.insightCard")}</Copy>{client?<><Copy>{client.name}</Copy>{!!client.summary&&<Copy>{client.summary}</Copy>}
      <MemoryDetails key={client.id} scope={scope} client={client.id} hasProjects={client.has_projects} full={full} dialog={d}/></>:<Copy muted>{tr("customers.noLink")}</Copy>}
      {full&&<><Button title={tr("customers.selectCard")} onPress={()=>setLinking(!linking)}/>{linking&&<>
        <Field label={tr("customers.searchByName")} value={candidate} change={setCandidate}/>
        {candidate.trim()&&cards.filter(c=>c.name.toLowerCase().includes(candidate.trim().toLowerCase())).slice(0,10).map(c=><Button key={c.id} title={c.name}
          onPress={()=>run({action:"link-client",dialog:id,revision:d.revision,client:c.id},()=>setLinking(false))}/>)||null}
        {d.client&&<Button title={tr("customers.unlinkCard")} onPress={()=>run({action:"link-client",dialog:id,revision:d.revision,client:""})}/>}</>}</>}</Box>
    <Box><Copy bold>{tr("conversation.searchHistory")}</Copy>
      {d.memory_stage==="collecting"||d.memory_stage==="indexing"?<Copy muted>{tr(d.memory_stage==="collecting"
        ?"conversation.historyCollecting":"conversation.historyIndexing")}</Copy>:<>
      <Field label={tr("conversation.historyQuery")} value={query} change={setQuery}/>
      <Button title={tr("conversation.search")} disabled={!query.trim()||search.isPending} onPress={()=>search.mutate({dialog:id,query:query.trim()})}/>
      {search.isError&&<Copy>{tr("conversation.historySearchError")}</Copy>}
      {search.data&&!search.data.messages.length&&<Copy muted>{tr("conversation.noHistoryHits")}</Copy>}
      {search.data?.messages.map(m=><View key={m.seq}><Copy muted>{when(m.at)} · {m.role==="user"?d.name:m.role==="assistant"?"Hermes":m.author}</Copy>
        {!!m.text&&<Copy>{m.text}</Copy>}<MessageMedia message={m} dialog={id} scope={scope} run={run}/></View>)}
      </>}</Box>
    <Box><Copy bold>{tr("dialogs.assignee")}</Copy>{full?<Row>{state.people.map(p=><Button key={p.id} title={displayName(p.id,p.name)} primary={d.assignee===p.id}
      onPress={()=>run({action:"assign",dialog:id,revision:d.revision,person:p.id})}/>)}</Row>:<Copy>{displayName(d.assignee,state.people.find(p=>p.id===d.assignee)?.name)||tr("dialogs.unassigned")}</Copy>}</Box>
    <Box><Copy bold>{tr("dialogs.orderWork")}</Copy>
      <Button title={tr("dialogs.openAgent")} disabled={busy} onPress={()=>run({action:"order-agent",dialog:id})}/></Box>
    <Box><Copy bold>{tr("dialogs.assignJob")}</Copy>{state.devices.map(pc=><Row key={pc.id}><StationIdentity device={pc} state={state}/>
      {(["integrator","director","accounting"].includes(pc.profile))&&<Button title={tr("jobs.sampleInvoice")} disabled={busy} onPress={()=>run({action:"job",kind:"invoice_sample",dialog:id,device:pc.id})}/>}
      {d.drawing&&["integrator","director","design"].includes(pc.profile)&&<Button title={tr("dialogs.exportPdf")} disabled={busy} onPress={()=>run({action:"job",kind:"drawing_pdf",dialog:id,device:pc.id})}/>}</Row>)}</Box>
    <Jobs state={state} run={run} dialog={id}/></ScrollView>;
}

