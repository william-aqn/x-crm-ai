import {useEffect,useSyncExternalStore} from "react";
import type {PluginScreenLocation} from "@getpaseo/plugin/client";

// Paseo reports the current route to sidebar contributions even when the native navigation stack
// retains a covered screen. Only the visible conversation should renew its operator session.
const routes=new Map<string,string>();
const listeners=new Set<()=>void>();
function notify(){for(const listener of listeners)listener();}
function subscribe(listener:()=>void){listeners.add(listener);return ()=>{listeners.delete(listener);};}

export function useObserveScreen(host:string,current:PluginScreenLocation|null) {
  const key=current?.screenId==="conversation"?current.params.opened||current.params.dialog:"";
  useEffect(()=>{
    routes.set(host,key);
    notify();
    return ()=>{routes.delete(host);notify();};
  },[host,key]);
}

export function useConversationVisible(host:string,route:string) {
  return useSyncExternalStore(subscribe,()=>!routes.has(host)||routes.get(host)===route,()=>false);
}

