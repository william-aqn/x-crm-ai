import {useEffect,useRef,useState,useSyncExternalStore} from "react";
import {AppState,Platform} from "react-native";
import {useQueryClient} from "@tanstack/react-query";
import {useRpc} from "@getpaseo/plugin/client";
import {windowRpc} from "../shared/contracts";
import {browserVisible,watchBrowserFocus} from "./web";
import {waitingKey} from "./waiting";

function visible(){return Platform.OS==="web"?browserVisible():AppState.currentState==="active";}
function subscribe(update:()=>void) {
  if(Platform.OS==="web")return watchBrowserFocus(update);
  const sub=AppState.addEventListener("change",update);
  return ()=>sub.remove();
}

type WindowState={token:string;ready:boolean;offline:boolean;unavailable:string};
const initial:WindowState={token:"",ready:false,offline:false,unavailable:""};

export function useDialogWindow(host:string,scope:string,dialog:string,person:string,device:string,fromQueue:boolean) {
  const foreground=useSyncExternalStore(subscribe,visible,()=>false);
  const call=useRpc(windowRpc),cache=useQueryClient();
  const [state,setState]=useState(initial);
  const visited=useRef(false);
  const closing=useRef<Promise<unknown>>(Promise.resolve());
  const reply=useRef<{token:string;complete:Promise<unknown>}|null>(null);
  // The host may replace its RPC context without changing the open conversation.
  const latest=useRef(call);
  latest.current=call;
  useEffect(()=>{
    setState(initial);
    if(!foreground)return;
    const token=Array.from({length:32},()=>Math.floor(Math.random()*16).toString(16)).join("");
    const args={dialog,person,device,window:token};
    let alive=true,registered=false,timer:ReturnType<typeof setTimeout>,pending:Promise<void>;
    async function update() {
      await closing.current;
      if(!alive)return;
      let delay=8000;
      try {
        const opening=!registered;
        const operation=registered?"renew":fromQueue&&!visited.current?"claim":"enter";
        const result=await latest.current({...args,operation});
        if(!alive)return;
        if(opening)void cache.invalidateQueries({queryKey:waitingKey(host)});
        if(result.status==="taken"||result.status==="handled"){
          setState({...initial,unavailable:result.status==="taken"?"Этот диалог уже открыл другой менеджер.":"Этот диалог больше не ждёт обработки."});
          return;
        }
        registered=result.status==="active";
        if(registered)visited.current=true;
        setState({...initial,token:registered?token:"",ready:registered||result.status==="readonly"});
        if(result.status==="expired")delay=1000;
      } catch {
        if(alive)setState({...initial,offline:true});
        delay=3000;
      }
      if(alive)timer=setTimeout(()=>{pending=update();},delay);
    }
    pending=update();
    return ()=>{
      alive=false;
      clearTimeout(timer);
      // Leaving immediately after Send must not close the window ahead of its reply RPC.
      const sending=reply.current?.token===token?reply.current.complete:undefined;
      closing.current=Promise.allSettled([pending,sending]).then(()=>latest.current({...args,operation:"close"})).then(()=>{
        void cache.invalidateQueries({queryKey:[scope,"dialogs"]});
        void cache.invalidateQueries({queryKey:waitingKey(host)});
      }).catch(()=>{});
    };
  },[host,scope,dialog,person,device,fromQueue,foreground,cache]);
  const current=foreground?state:initial;
  return {...current,trackReply(complete:void|Promise<unknown>){
    reply.current={token:current.token,complete:Promise.resolve(complete)};
  }};
}

