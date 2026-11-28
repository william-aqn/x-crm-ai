import {useEffect,useRef,useState} from "react";
import {ScrollView,Text,View} from "react-native";
import {openExternalUrl,useRpc} from "@getpaseo/plugin/client";
import {labels,readRpc,type FileVersion} from "../shared/contracts";
import {Box,Button,Copy,Row,useColors,when} from "./controls";
import type {Detail} from "./dialogs";
import {useReadReceipt} from "./unread";

import type {Run} from "./stations";

export function PublishedFile({file,run}:{file:FileVersion;run:Run}){
  function open(format:"pdf"|"dwg"){
    run({action:"version-link",job:file.job,version:file.id,format},r=>{if(r.url)void openExternalUrl(r.url);});
  }
  return <Box><Copy bold>{file.drawing?"Чертёж обновлён":"Файл заказа"} · версия {file.number}</Copy>
    <Copy>{file.name} · {when(file.at)}</Copy>
    {file.state==="ready"?<Row><Button title="Открыть PDF" onPress={()=>open("pdf")}/>
      {file.drawing&&<Button title="Скачать DWG" onPress={()=>open("dwg")}/>}</Row>:
      <Copy muted>{file.state==="receiving"?"Загружается с рабочего места":"Сохраняется в Hindsight"}</Copy>}</Box>;
}

type Messages=Detail["messages"];
function appendPage(previous:Messages, latest:Messages):Messages {
  if(!latest.length) return previous;
  const last=previous[previous.length-1]?.seq??0;
  if(!last || latest[0].seq>last+1) return latest;
  if(latest[latest.length-1].seq<=last) return previous;
  return previous.concat(latest.filter(m=>m.seq>last));
}

export function Transcript({d,host,scope,person,updated,run,window}:{run:Run;d:Detail;host:string;scope:string;person:string;updated:number;window?:string}) {
  const colors=useColors(), read=useRpc(readRpc);
  const [rows,setRows]=useState<Messages>(d.messages);
  useEffect(()=>setRows(previous=>appendPage(previous,d.messages)),[d.messages]);
  const [loading,setLoading]=useState(false),[historyError,setHistoryError]=useState(""),[exhausted,setExhausted]=useState(0);
  const [away,setAway]=useState(false),[through,setThrough]=useState(0);
  const [roomForJump,setRoomForJump]=useState(false);
  const scroll=useRef<ScrollView>(null);
  const metrics=useRef({height:0,content:0,y:0});
  const follow=useRef(true);
  const anchor=useRef<{seq:number;y:number;height:number}|null>(null);
  const lastBubble=useRef({seq:0,bottom:0});
  const first=rows[0]?.seq??0, last=rows[rows.length-1]?.seq??0;
  useReadReceipt(host,scope,d.id,person,through,d.unread,updated,window);

  function checkVisible() {
    const {height,y}=metrics.current, bubble=lastBubble.current;
    setThrough(height>0 && bubble.seq===last && bubble.bottom<=y+height+4 ? last : 0);
  }
  function toLatest() {
    follow.current=true;
    setAway(false);
    scroll.current?.scrollToEnd({animated:false});
  }
  async function older() {
    if(loading||!first) return;
    setLoading(true);setHistoryError("");
    try {
      const page=await read({id:d.id,before:first,window});
      if(!page.has_more) setExhausted(page.messages[0]?.seq??first);
      if(page.messages.length) {
        anchor.current={seq:first,y:metrics.current.y,height:metrics.current.content};
        follow.current=false;
        setRows(prev=>prev[0]?.seq===first ? [...page.messages,...prev] : prev);
      }
    } catch {setHistoryError("Не удалось загрузить предыдущие сообщения.");}
    finally {setLoading(false);}
  }
  return <View style={{flex:1,minHeight:0,minWidth:0}}
    onLayout={e=>setRoomForJump(e.nativeEvent.layout.height>=96)}>
    <ScrollView testID="dialog-messages" ref={scroll} style={{flex:1,minHeight:0}} keyboardShouldPersistTaps="handled"
      scrollEventThrottle={16} contentContainerStyle={{paddingVertical:6,paddingHorizontal:2,gap:7}}
      onLayout={e=>{
        metrics.current.height=e.nativeEvent.layout.height;
        if(follow.current) scroll.current?.scrollToEnd({animated:false});
        checkVisible();
      }}
      onContentSizeChange={(_,height)=>{
        metrics.current.content=height;
        const saved=anchor.current;
        if(saved && first<saved.seq) {
          anchor.current=null;
          scroll.current?.scrollTo({y:Math.max(0,saved.y+height-saved.height),animated:false});
        } else if(follow.current) scroll.current?.scrollToEnd({animated:false});
        checkVisible();
      }}
      onScroll={e=>{
        const {contentOffset,contentSize,layoutMeasurement}=e.nativeEvent;
        metrics.current={y:contentOffset.y,content:contentSize.height,height:layoutMeasurement.height};
        const near=contentSize.height-contentOffset.y-layoutMeasurement.height<32;
        follow.current=near;setAway(!near);checkVisible();
      }}>
      {first>1 && first!==exhausted && (d.has_more||first<d.messages[0]?.seq) &&
        <Button title="Предыдущие сообщения" disabled={loading} onPress={()=>void older()}/>}
      {historyError?<Copy>{historyError}</Copy>:null}
      {[...rows.map(m=>({at:m.at,m})),...d.files.map(file=>({at:file.at,file}))]
        .sort((a,b)=>a.at.localeCompare(b.at)).map(item=>{
        if("file" in item)return <PublishedFile key={item.file.job+item.file.id} file={item.file} run={run}/>;
        const m=item.m;
        const incoming=m.role==="user";
        const author=incoming?d.name:m.role==="assistant"?"Hermes":(m.author||"Сотрудник")+(m.department?" · "+labels[m.department]:"");
        return <View key={m.seq} onLayout={m.seq===last?e=>{
          const {y,height}=e.nativeEvent.layout;
          lastBubble.current={seq:m.seq,bottom:y+height};
          checkVisible();
        }:undefined} style={{alignSelf:incoming?"flex-start":"flex-end",maxWidth:"90%",minWidth:0,
          paddingHorizontal:12,paddingVertical:8,borderWidth:1,borderColor:colors.border,borderRadius:10,
          backgroundColor:incoming?colors.surface1:colors.surface2,gap:2}}>
          <Text selectable style={{color:colors.foregroundMuted,fontSize:12}}>{author} · {when(m.at)}</Text>
          <Text selectable style={{color:colors.foreground,fontSize:15,lineHeight:21}}>{m.text}</Text>
          {m.job?<Copy muted>Прикреплён PDF</Copy>:null}
        </View>;
      })}
    </ScrollView>
    {away&&roomForJump&&<View style={{alignSelf:"flex-end",paddingVertical:2}}>
      <Button title={d.unread?"К новым сообщениям":"К последним"} onPress={toLatest}/>
    </View>}
  </View>;
}

