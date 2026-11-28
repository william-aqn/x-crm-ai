import {useRef} from "react";
import {useQueryClient,useMutation} from "@tanstack/react-query";
import {useRpc} from "@getpaseo/plugin/client";
import {agendaActionRpc,type AgendaAction} from "../shared/agenda";

export function randomId(){
  return Array.from({length:32},()=>Math.floor(Math.random()*16).toString(16)).join("");
}
export function useAgendaChange(scope:string,stationHost?:string){
  const rpc=useRpc(agendaActionRpc),cache=useQueryClient();
  const previous=useRef({signature:"",id:""}),busy=useRef(false);
  const change=useMutation({mutationFn:rpc,retry:false,onSettled:()=>{
    busy.current=false;
    void cache.invalidateQueries({queryKey:[scope,"agenda"]});
    void cache.invalidateQueries({queryKey:[scope,"dialogs"]});
    if(stationHost)void cache.invalidateQueries({queryKey:["topclimat",stationHost,"station"]});
  }});
  function save(operation:AgendaAction,done?:()=>void){
    if(busy.current)return;
    const signature=JSON.stringify(operation);
    if(previous.current.signature!==signature)previous.current={signature,id:randomId()};
    busy.current=true;
    change.mutate({operation,request_id:previous.current.id},{onSuccess:()=>{previous.current={signature:"",id:""};done?.();}});
  }
  return {save,busy:change.isPending,error:change.error?.message,reset:change.reset};
}
