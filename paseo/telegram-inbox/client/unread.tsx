import {useOfficeI18n} from "./i18n";
import {useEffect,useRef,useSyncExternalStore} from "react";
import {AppState,Platform,Pressable,Text} from "react-native";
import {useQuery,useQueryClient} from "@tanstack/react-query";
import {useRpc,type PluginSidebarItemProps} from "@getpaseo/plugin/client";
import {SidebarRow} from "@getpaseo/plugin/client/ui";
import {watchBrowserFocus,browserForeground} from "./web";
import {seenRpc,unreadRpc} from "../shared/contracts";

export const unreadKey=(host:string)=>["topclimat",host,"unread"] as const;

export function ClientsRow({host,theme,currentScreen,openScreen}:PluginSidebarItemProps) {
  const {tr}=useOfficeI18n();
  const readCount=useRpc(unreadRpc);
  const count=useQuery({queryKey:unreadKey(host.id),queryFn:()=>readCount({}),refetchInterval:4000,
    refetchOnWindowFocus:"always",gcTime:0,retry:false});
  const value=count.isError?0:count.data?.count??0;
  const badge=value>0 ? <Pressable accessibilityRole="button" accessibilityLabel={tr("shortcuts.unreadLabel", {count:value})}
    onPress={()=>openScreen({screenId:"dialogs",params:{view:"unread",opened:String(Date.now())}})} hitSlop={4}
    style={{minWidth:24,minHeight:22,paddingHorizontal:7,alignItems:"center",justifyContent:"center",borderRadius:12,backgroundColor:theme.colors.accent}}>
    <Text style={{color:theme.colors.accentForeground,fontWeight:"700",fontSize:12}}>{value}</Text>
  </Pressable>:undefined;
  return <SidebarRow icon="ContactRound" active={currentScreen?.screenId==="clients"} trailing={badge}
    onPress={()=>openScreen({screenId:"clients",params:{opened:String(Date.now())}})}/>;
}

function foreground() {
  return Platform.OS==="web" ? browserForeground() : AppState.currentState==="active";
}
function watchFocus(update:()=>void) {
  if(Platform.OS==="web") return watchBrowserFocus(update);
  const sub=AppState.addEventListener("change",update);
  return ()=>sub.remove();
}

export function useReadReceipt(host:string,scope:string,id:string,person:string,through:number,unread:boolean,updated:number,window?:string) {
  const active=useSyncExternalStore(watchFocus,foreground,()=>false);
  const mark=useRpc(seenRpc), cache=useQueryClient();
  const confirmed=useRef(0), sending=useRef(new Set<number>());
  useEffect(()=>{
    if(!active || !unread || through<=confirmed.current || sending.current.has(through)) return;
    sending.current.add(through);
    void mark({id,person,through,window}).then(()=>{
      confirmed.current=Math.max(confirmed.current,through);
      void cache.invalidateQueries({queryKey:unreadKey(host)});
      void cache.invalidateQueries({queryKey:[scope,"dialogs"]});
      void cache.invalidateQueries({queryKey:[scope,"dialog",id]});
    }).catch(()=>{}).finally(()=>sending.current.delete(through));
  },[active,through,unread,updated,host,scope,id,person,cache,mark,window]);
}
