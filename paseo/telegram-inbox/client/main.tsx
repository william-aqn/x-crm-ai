import {useOfficeI18n} from "./i18n";
import {useCallback,useEffect,useRef,useState} from "react";
import {Dimensions,Keyboard,KeyboardAvoidingView,Pressable,ScrollView,Text,TurboModuleRegistry,View,type TurboModule} from "react-native";
import {useMutation,useQuery,useQueryClient} from "@tanstack/react-query";
import {openExternalUrl,useRpc,type PluginOpenScreenInput,type PluginScreenProps} from "@getpaseo/plugin/client";
import {actRpc,clientOverviewRpc,listRpc,localRpc,statusRpc,type State} from "../shared/contracts";
import {Box,Button,Copy,Palette,Row} from "./controls";
import {Icon} from "@getpaseo/plugin/client/ui";
import {Today} from "./today";
import {Products} from "./products";
import {Directory,DialogList} from "./dialogs";
import {Conversation} from "./conversation";
import {unreadKey} from "./unread";
import {shortcutsKey} from "./shortcuts";
import {WaitingList,waitingKey} from "./waiting";
import {useConversationVisible} from "./screen-activity";
import {consumeLinkedDialog,openLinkedDialog} from "./dialog-links";
import {Connect,Stations,type Run} from "./stations";

export type Tab="today"|"dialogs"|"conversation"|"clients"|"products"|"stations";
export const titles={today:"nav.today",dialogs:"nav.dialogs",conversation:"nav.dialogs",clients:"nav.customers",products:"nav.products",stations:"nav.settings"} as const satisfies Record<Tab,string>;
type OfficeProps=PluginScreenProps & {initial:Tab;openScreen:(input:PluginOpenScreenInput)=>void};

interface NativeSafeArea extends TurboModule {
  getConstants():{initialWindowMetrics?:{insets:{bottom:number}}|null};
}
export function Main(props:OfficeProps) {
  return <Palette.Provider value={props.theme.colors}><Surface key={JSON.stringify([props.host.id,props.initial,props.params?.opened,props.params?.view,props.params?.dialog])} {...props}/></Palette.Provider>;
}
function Surface(props:OfficeProps){
  const {tr, statusText}=useOfficeI18n();
  const {host,layout,theme}=props;
  const androidDialogs=(props.initial==="dialogs"||props.initial==="conversation")&&layout.platform==="android";
  const avoidAndroidKeyboard=androidDialogs||(props.initial==="products"&&layout.platform==="android");
  // Measure from the app root. Android can temporarily pan the window while rotating the keyboard.
  const frame=useRef<View>(null);
  const [screenTop,setScreenTop]=useState(0);
  const [bottomClearance,setBottomClearance]=useState(60);
  const [ime,setIme]=useState(false);
  useEffect(()=>{
    if(!androidDialogs)return;
    setIme(Keyboard.isVisible());
    const show=Keyboard.addListener("keyboardDidShow",()=>setIme(true));
    const hide=Keyboard.addListener("keyboardDidHide",()=>setIme(false));
    return ()=>{show.remove();hide.remove();};
  },[androidDialogs]);
  function measureFrame(){
    frame.current?.measure((_x,_y,_w,height,_pageX,pageY)=>{
      if(height<=0)return;
      setScreenTop(pageY);
      const bottom=TurboModuleRegistry.get<NativeSafeArea>("RNCSafeAreaContext")?.getConstants()?.initialWindowMetrics?.insets.bottom??0;
      // Leave thumb room above gesture and three-button navigation, accounting for space the host already provided.
      const existing=Math.max(0,Dimensions.get("screen").height-pageY-height);
      setBottomClearance(Math.max(12,Math.max(48,bottom)+12-existing));
    });
  }
  const status=useRpc(statusRpc),local=useRpc(localRpc),act=useRpc(actRpc);
  const [editing,setEditing]=useState(false);
  const key=["topclimat",host.id];
  const cache=useQueryClient();
  const saved=useQuery({queryKey:[...key,"settings"],queryFn:()=>local({}),retry:false});
  const s=useQuery({queryKey:[...key,"station"],queryFn:()=>status({}),refetchInterval:editing?false:6000,retry:false});
  const refresh=()=>{setEditing(false);void cache.resetQueries({queryKey:unreadKey(host.id)});void cache.resetQueries({queryKey:shortcutsKey(host.id)});void cache.resetQueries({queryKey:waitingKey(host.id)});void saved.refetch();void s.refetch();};
  const back=<Button title={tr("main.backToSignIn")} onPress={()=>{setEditing(true);void saved.refetch();}}/>;
  const pair=s.data?.pair;
  const form=<Connect initial={saved.data?.name||s.data?.name||""} origin={saved.data?.origin||s.data?.origin||"https://mcp.topclimat58.ru"}
    profile={saved.data?.profile||"integrator"} login={saved.data?.login||"owner"} refresh={refresh} cancel={saved.data?.active?()=>{void act({action:"cancel-login"}).then(refresh);}:undefined}/>;
  if(!editing && !s.isError && !s.data?.message && s.data?.state) {
    return <View ref={frame} collapsable={false} style={{flex:1,minWidth:0,minHeight:0,backgroundColor:theme.colors.surface0}}
      onLayout={avoidAndroidKeyboard?measureFrame:undefined}>
      <KeyboardAvoidingView behavior={avoidAndroidKeyboard||layout.platform==="ios"?"padding":undefined}
        keyboardVerticalOffset={avoidAndroidKeyboard?screenTop:0} style={{flex:1,minWidth:0,minHeight:0}}>
        <View style={{flex:1,minWidth:0,minHeight:0,overflow:"hidden",paddingHorizontal:layout.compact?8:14,paddingTop:androidDialogs?4:8,
          paddingBottom:androidDialogs?(props.initial==="conversation"&&!ime?bottomClearance:4):8}}>
          <Office key={s.data.state.device_id} {...props} state={s.data.state} health={s.data} editLogin={()=>setEditing(true)}/>
        </View>
      </KeyboardAvoidingView>
    </View>;
  }
  let content;
  if(editing) content=saved.isLoading?<Copy>{tr("main.readSettings")}</Copy>:form;
  else if(s.isError||s.data?.message) content=<Box><Copy>{statusText(s.data?.message||s.error?.message)||tr("main.statusFailed")}</Copy>
    <Row>{back}<Button title={tr("common.refresh")} onPress={()=>void s.refetch()}/></Row></Box>;
  else if(!s.data) content=<Box><Copy>{tr("main.connecting")}</Copy>{back}</Box>;
  else if(pair) content=<Box><Copy bold>{tr("main.pairingCode",{code:pair.code})}</Copy><Copy>{tr("main.confirmCode")}</Copy>
    <Row><Button primary title={tr("main.ownerSignIn")} onPress={()=>void openExternalUrl(pair.url)}/><Button title={tr("main.checkConnection")} onPress={refresh}/>{back}</Row></Box>;
  else content=form;
  return <ScrollView style={{flex:1,backgroundColor:theme.colors.surface0}} contentContainerStyle={{padding:layout.compact?12:22,gap:12}}>{content}</ScrollView>;
}
function Office(props:OfficeProps & {state:State;health:{cad:boolean;codex:boolean};editLogin:()=>void}){
  const {tr, statusText}=useOfficeI18n();
  const detailScreen=props.initial==="conversation";
  const tab=detailScreen?"dialogs":props.initial;
  const [selected,select]=useState(detailScreen?props.params?.dialog||"":"");
  const navigate=(screenId:Tab,params?:Record<string,string>)=>props.openScreen({screenId,params:{...params,opened:String(Date.now())}});
  const requested=props.params?.dialog,opened=props.params?.opened;
  const shown=useConversationVisible(props.host.id,opened||requested||"");
  const linkedOnMount=useRef(false);
  useEffect(()=>{
    if(props.initial!=="dialogs"||linkedOnMount.current)return;
    const dialog=consumeLinkedDialog(props.host.id,opened)||requested;
    if(!dialog)return;
    linkedOnMount.current=true;
    props.openScreen({screenId:"conversation",params:{dialog,opened:opened||String(Date.now())}});
  },[props.initial,props.host.id,requested,opened,props.openScreen]);
  const openLinked=(id:string)=>openLinkedDialog(props.host.id,props.openScreen,id);
  const [notice,setNotice]=useState(""),[width,setWidth]=useState(0);
  const canQueue=["sales","director","integrator"].includes(props.state.person.role);
  const [filter,setFilter]=useState(canQueue&&props.params?.view==="waiting"?"waiting":props.params?.view==="unread"?"unread":"all");
  const [fromQueue,setFromQueue]=useState(props.params?.view==="waiting");
  const unavailable=useCallback((message:string)=>{select("");setFilter("waiting");setNotice(message);},[]);
  function openDialog(id:string){
    setNotice("");
    if(detailScreen){setFromQueue(filter==="waiting");select(id);}
    else navigate("conversation",{dialog:id,view:filter});
  }
  const compact=props.layout.compact || (width>0 && width<680);
  const list=useRpc(listRpc), cards=useRpc(clientOverviewRpc),act=useRpc(actRpc);
  const client=useQueryClient(), scope="topclimat:"+props.host.id+":"+props.state.device_id;
  const dialogs=useQuery({queryKey:[scope,"dialogs"],queryFn:()=>list({}),refetchInterval:6000,enabled:tab==="dialogs"||tab==="clients",retry:false});
  const clients=useQuery({queryKey:[scope,"clients","overview"],queryFn:()=>cards({}),enabled:tab==="clients"||!!selected,staleTime:60000,
    refetchInterval:query=>{const scan=query.state.data?.scan;return scan&&scan.completed<scan.total?20000:60000;},retry:false});
  const mutation=useMutation({mutationFn:act,retry:false});
  const inFlight=useRef(false);
  const pendingKeys=useRef(new Map<string,string>());
  const run:Run=(action,done)=>{
    if(inFlight.current)return;
    inFlight.current=true;
    let jobKey="";
    if(action.action==="job"){
      jobKey=[action.device,action.dialog,action.kind].join("/");
      const ref=pendingKeys.current.get(jobKey)||Array.from({length:32},()=>Math.floor(Math.random()*16).toString(16)).join("");
      pendingKeys.current.set(jobKey,ref);
      action={...action,request:ref};
    }
    setNotice("");
    return mutation.mutateAsync(action,{onSuccess:r=>{
      if(jobKey)pendingKeys.current.delete(jobKey);
      if(action.action==="disconnect"){
        client.removeQueries({queryKey:[scope]});
        void client.resetQueries({queryKey:unreadKey(props.host.id)});
        void client.resetQueries({queryKey:shortcutsKey(props.host.id)});
        void client.resetQueries({queryKey:waitingKey(props.host.id)});
      }
      if(r.agent&&props.navigation){select("");props.navigation.openAgent({agentId:r.agent});}
      if(action.action==="reply"&&r.status!=="sent")
        setNotice(r.message||(r.status==="failed"?"main.messageRejected":"main.checkDelivery"));
      done?.(r);
    },onError:e=>setNotice(e.message),onSettled:()=>{
      inFlight.current=false;
      if(action.action==="reply"||action.action==="mode")void client.invalidateQueries({queryKey:shortcutsKey(props.host.id)});
      if(["reply","mode","assign","dismiss-waiting"].includes(action.action))void client.invalidateQueries({queryKey:waitingKey(props.host.id)});
      void client.invalidateQueries({queryKey:[scope]});void client.invalidateQueries({queryKey:["topclimat",props.host.id,"station"]});
    }}).catch(()=>undefined);
  };
  const loadError=(message:string,retry:()=>void)=><Box><Copy>{message}</Copy>
    <Row><Button title={tr("main.backToSignIn")} onPress={props.editLogin}/><Button title={tr("common.refresh")} onPress={retry}/></Row></Box>;
  return <View style={{flex:1,minHeight:0,minWidth:0,gap:8}} onLayout={e=>setWidth(e.nativeEvent.layout.width)}>
    {tab!=="dialogs"&&<View style={{flexDirection:"row",alignItems:"center",gap:6}}>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{flex:1}} contentContainerStyle={{gap:6,alignItems:"center"}}>
        {(["today","dialogs","clients","products"] as const).map(t=><Button key={t} primary={tab===t} title={tr(titles[t])} onPress={()=>navigate(t)}/>)}
      </ScrollView>
      {tab!=="stations"&&<Pressable accessibilityRole="button" accessibilityLabel={tr("nav.settings")} onPress={()=>navigate("stations")}
        style={{height:44,width:44,alignItems:"center",justifyContent:"center"}}>
        <Icon name="Settings" size={20} color={props.theme.colors.foreground}/>
      </Pressable>}
    </View>}
    {notice?<Text accessibilityRole="alert" numberOfLines={3} style={{fontSize:13,color:props.theme.colors.foreground}}>{statusText(notice)}</Text>:null}
    {tab==="products"?<Products scope={scope} compact={compact} full={["integrator","director"].includes(props.state.person.role)} openAgent={props.navigation?id=>props.navigation!.openAgent({agentId:id}):undefined}/>:tab!=="dialogs"?<ScrollView style={{flex:1,minHeight:0}} keyboardShouldPersistTaps="handled" contentContainerStyle={{paddingBottom:8}}>
      {tab==="today"?<Today scope={scope} people={props.state.people} openDialog={openLinked}/>:tab==="stations"?<Stations host={props.host.id} scope={scope} state={props.state} run={run} health={props.health} busy={mutation.isPending} editLogin={props.editLogin}/>:
        clients.isError?loadError(tr("main.loadCardsFailed"),()=>void clients.refetch()):
        clients.data?<Directory cards={clients.data.cards} scan={clients.data.scan} dialogs={dialogs.data||[]} open={openLinked} scope={scope} full={["integrator","director"].includes(props.state.person.role)}/>:
        <Copy>{tr("main.loadCards")}</Copy>}
    </ScrollView>:<View style={{flex:1,minHeight:0,minWidth:0,flexDirection:compact?"column":"row",gap:12}}>
      {(!selected||!compact)&&<View style={[{minHeight:0,minWidth:0,gap:8},selected?{width:Math.min(320,Math.max(215,width*.32))}:{flex:1}]}>
        {canQueue&&filter!=="unread"&&<Row><Button title={tr("dialogs.all")} primary={filter==="all"} onPress={()=>setFilter("all")}/>
          <Button title={tr("dialogs.waiting")} primary={filter==="waiting"} onPress={()=>setFilter("waiting")}/></Row>}
        {canQueue&&filter==="waiting"?<WaitingList host={props.host.id} person={props.state.person.id} open={openDialog} run={run} busy={mutation.isPending}/>:dialogs.isError?loadError(tr("main.loadDialogsFailed"),()=>void dialogs.refetch()):
         <DialogList rows={dialogs.data||[]} selected={selected}
           open={openDialog} unreadOnly={filter==="unread"} showAll={()=>setFilter("all")}/>}
      </View>}
      {!!selected&&shown&&<Conversation key={selected} id={selected} host={props.host.id} scope={scope} state={props.state} fromQueue={fromQueue} unavailable={unavailable}
        cards={clients.data?.cards||[]} run={run} busy={mutation.isPending} close={props.layout.compact?undefined:()=>select("")}/>}
    </View>}
  </View>;
}

