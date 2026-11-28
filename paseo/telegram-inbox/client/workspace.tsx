import {useState} from "react";
import {useMutation,useQuery} from "@tanstack/react-query";
import {ScrollView} from "react-native";
import {useRpc,type PluginWorkspacePanelProps} from "@getpaseo/plugin/client";
import {actRpc,listRpc,statusRpc,workspaceFilesRpc} from "../shared/contracts";
import {Box,Button,Copy,Field,Palette,Title} from "./controls";
import {PublishedFile} from "./transcript";

export function OrderFiles(props:PluginWorkspacePanelProps){
  const workspace=props.workspaceId,read=useRpc(workspaceFilesRpc),list=useRpc(listRpc),act=useRpc(actRpc);
  const [search,setSearch]=useState("");
  const status=useRpc(statusRpc);
  const identity=useQuery({queryKey:["topclimat",props.host.id,"station"],queryFn:()=>status({}),refetchInterval:6000,retry:false});
  const station=identity.isError?null:identity.data?.state?.device_id;
  const query=useQuery({queryKey:["xcrm-workspace",props.host.id,station,workspace],queryFn:()=>read({workspace}),enabled:!!station,refetchInterval:6000,retry:false});
  const bind=useMutation({mutationFn:(dialog:string)=>read({workspace,dialog}),onSuccess:()=>query.refetch(),retry:false});
  const action=useMutation({mutationFn:act,retry:false});
  const data=!station||query.isError?undefined:query.data;
  const dialogs=useQuery({queryKey:["xcrm-workspace-dialogs",props.host.id,station,workspace],queryFn:()=>list({}),enabled:data?.linked===false,retry:false});
  return <Palette.Provider value={props.theme.colors}><ScrollView style={{flex:1,backgroundColor:props.theme.colors.surface0}}
    contentContainerStyle={{gap:10,padding:12}} keyboardShouldPersistTaps="handled">
    {data?.linked?<><Title>{data.name}</Title>{!data.files.length&&<Copy muted>Здесь появятся PDF и чертежи заказа.</Copy>}
      {data.files.slice().reverse().map(v=><PublishedFile key={v.job+v.id} file={v}
        run={(input,done)=>action.mutate(input,{onSuccess:r=>done?.(r)})}/>)}</>:
      data?<Box><Title>Связать с заказом</Title><Copy>Новые и изменённые PDF и DWG в этой папке будут доступны участникам выбранного диалога.</Copy>
        <Field label="Найти диалог" value={search} change={setSearch}/>
        {(dialogs.data||[]).filter(d=>d.name.toLocaleLowerCase().includes(search.toLocaleLowerCase())).map(d=>
          <Button key={d.id} disabled={bind.isPending} title={"Связать · "+d.name} onPress={()=>bind.mutate(d.id)}/>)}
        {dialogs.isError?<Button title="Обновить диалоги" onPress={()=>void dialogs.refetch()}/>:dialogs.data?.length===0?<Copy muted>Нет доступных диалогов.</Copy>:null}
      </Box>:query.isError?<><Copy>{query.error.message}</Copy><Button title="Обновить" onPress={()=>void query.refetch()}/></>:<Copy muted>{!station&&!identity.isLoading?"Подключите рабочее место в настройках XCRM.":"Загрузка…"}</Copy>}
    {(action.error||bind.error)&&<Copy>{(action.error||bind.error)?.message}</Copy>}
  </ScrollView></Palette.Provider>;
}

