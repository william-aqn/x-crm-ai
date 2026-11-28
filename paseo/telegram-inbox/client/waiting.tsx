import {useState} from "react";
import {Pressable,ScrollView,Text,View} from "react-native";
import {useQuery} from "@tanstack/react-query";
import {useRpc} from "@getpaseo/plugin/client";
import {Icon} from "@getpaseo/plugin/client/ui";
import {waitingRpc} from "../shared/contracts";
import {Button,Copy,Field,useColors,when} from "./controls";
import type {Run} from "./stations";

export const waitingKey=(host:string)=>["topclimat",host,"waiting"] as const;
export function useWaiting(host:string,countOnly:boolean) {
  const read=useRpc(waitingRpc);
  return useQuery({queryKey:[...waitingKey(host),countOnly],queryFn:()=>read({countOnly}),refetchInterval:4000,
    refetchOnWindowFocus:"always",gcTime:0,retry:false});
}

export function WaitingList({host,person,open,run,busy}:{host:string;person:string;open:(id:string)=>void;run:Run;busy:boolean}) {
  const query=useWaiting(host,false),colors=useColors();
  const [search,setSearch]=useState("");
  if(query.isError)return <View><Copy>Не удалось загрузить очередь.</Copy><Button title="Обновить" onPress={()=>void query.refetch()}/></View>;
  if(!query.data)return <Copy muted>Загрузка очереди…</Copy>;
  const term=search.trim().toLocaleLowerCase();
  const rows=query.data.rows.filter(row=>row.name.toLocaleLowerCase().includes(term));
  return <View style={{flex:1,minHeight:0,gap:8}}>
    <Field label="Найти по имени" value={search} change={setSearch}/>
    <ScrollView testID="waiting-list" style={{flex:1,minHeight:0}} keyboardShouldPersistTaps="handled" contentContainerStyle={{gap:6}}>
      {!rows.length&&<Copy muted>{term?"Ничего не найдено":"Все диалоги обработаны или уже открыты менеджерами."}</Copy>}
      {rows.map(({id,name,reason,since,through})=><View key={id}
        style={{borderWidth:1,borderColor:colors.border,backgroundColor:colors.surface1,borderRadius:9}}>
        <Pressable accessibilityRole="button" accessibilityLabel={name} onPress={()=>open(id)}
          style={({pressed})=>({padding:10,minHeight:44,gap:4,opacity:pressed?.75:1})}>
          <View style={{flexDirection:"row",alignItems:"center",gap:6}}>
            <Text numberOfLines={1} style={{flex:1,color:colors.foreground,fontSize:15,fontWeight:"600"}}>{name}</Text>
            <Text style={{fontSize:11,color:colors.foregroundMuted}}>{when(since)}</Text>
          </View>
          <Text style={{color:reason==="operator_request"?colors.foreground:colors.foregroundMuted,fontSize:13}}>
            {reason==="operator_request"?"Клиент просит человека":"Без ответственного"}
          </Text>
        </Pressable>
        {through!==undefined&&<Pressable accessibilityRole="button" accessibilityLabel={`Обработка не нужна · ${name}`}
          disabled={busy} accessibilityState={{disabled:busy}}
          onPress={()=>void run({action:"dismiss-waiting",dialog:id,person,reason,through})}
          style={({pressed})=>({minHeight:44,paddingHorizontal:10,flexDirection:"row",alignItems:"center",gap:6,
            borderTopWidth:1,borderTopColor:colors.border,opacity:busy?.5:pressed?.75:1})}>
          <Icon name="Check" size={16} color={colors.foregroundMuted}/>
          <Text style={{fontSize:13,fontWeight:"600",color:colors.foreground}}>Обработка не нужна</Text>
        </Pressable>}
      </View>)}
    </ScrollView>
  </View>;
}
