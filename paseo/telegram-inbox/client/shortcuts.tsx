import {useOfficeI18n} from "./i18n";
import {useState} from "react";
import {Pressable,Text,View} from "react-native";
import {useQuery} from "@tanstack/react-query";
import {useRpc,type PluginSidebarItemProps} from "@getpaseo/plugin/client";
import {Icon,SidebarRow} from "@getpaseo/plugin/client/ui";
import {channelBrand} from "../shared/channels";
import {shortcutsRpc} from "../shared/contracts";
import {useObserveScreen} from "./screen-activity";
import {openLinkedDialog} from "./dialog-links";
import {useWaiting} from "./waiting";

export const shortcutsKey=(host:string)=>["topclimat",host,"dialog-shortcuts"] as const;
export function useShortcuts(host:string) {
  const read=useRpc(shortcutsRpc);
  return useQuery({queryKey:shortcutsKey(host),queryFn:()=>read({}),refetchInterval:6000,
    refetchOnWindowFocus:"always",gcTime:0,retry:false});
}

export function DialogsRow({host,theme,currentScreen,openScreen}:PluginSidebarItemProps) {
  const {tr}=useOfficeI18n();
  useObserveScreen(host.id,currentScreen);
  const query=useShortcuts(host.id);
  const queue=useWaiting(host.id,true);
  const inDialogs=currentScreen?.screenId==="dialogs"||currentScreen?.screenId==="conversation";
  const inQueue=inDialogs&&currentScreen?.params?.view==="waiting";
  const [showPins,setPins]=useState(true),[showRecent,setRecent]=useState(true);
  const open=(dialog?:string)=>dialog?openLinkedDialog(host.id,openScreen,dialog):openScreen({screenId:"dialogs",params:{opened:String(Date.now())}});
  const section=(key:"pinned"|"recent",title:string,expanded:boolean,toggle:()=>void)=>{
    const rows=query.isError?[]:query.data?.[key];
    if(!rows?.length)return null;
    return <View>
      <Pressable accessibilityRole="button" accessibilityLabel={title} accessibilityState={{expanded}} onPress={toggle}
        style={{flexDirection:"row",gap:5,alignItems:"center",paddingHorizontal:12,minHeight:30}}>
        <Icon name={expanded?"ChevronDown":"ChevronRight"} size={13} color={theme.colors.foregroundMuted}/>
        <Text style={{fontSize:12,color:theme.colors.foregroundMuted}}>{title}</Text>
      </Pressable>
      {expanded&&<View style={{paddingLeft:12}}>{rows.map(row=><SidebarRow key={row.id} id={key+"-"+row.id}
        icon={channelBrand(row.channel).icon} label={row.name}
        onPress={()=>open(row.id)}/>)}</View>}
    </View>;
  };
  return <View><SidebarRow id="all" icon="MessagesSquare" active={inDialogs&&!inQueue} onPress={()=>open()}/>
    {queue.data?.enabled&&!queue.isError&&<View style={{paddingLeft:12}}>
      <SidebarRow id="waiting" icon="Inbox" label={tr("shortcuts.waiting",{count:queue.data.count})} active={inQueue}
        onPress={()=>openScreen({screenId:"dialogs",params:{view:"waiting",opened:String(Date.now())}})}/>
    </View>}
    {section("pinned",tr("shortcuts.pinned"),showPins,()=>setPins(!showPins))}
    {section("recent",tr("shortcuts.recent"),showRecent,()=>setRecent(!showRecent))}
  </View>;
}

