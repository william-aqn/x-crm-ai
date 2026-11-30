import {useState} from "react";
import {View} from "react-native";
import {openExternalUrl,useRpc} from "@getpaseo/plugin/client";
import {useQuery} from "@tanstack/react-query";
import {clientFilesRpc} from "../shared/memory";
import {Box,Button,Copy} from "./controls";

type Props={scope:string;client:string;project?:string;dialog?:string};
const mentionLabels={missing:"Оригинал пока не найден в архиве.",ambiguous:"По этому названию нельзя определить версию.",
  shared:"В одной записи указаны несколько клиентов. Адресат этого файла требует сверки."};

function sizeLabel(bytes:number){
  if(bytes<1024)return bytes+" Б";
  if(bytes<1024*1024)return Math.ceil(bytes/1024)+" КБ";
  return (bytes/(1024*1024)).toLocaleString("ru-RU",{maximumFractionDigits:1})+" МБ";
}

function FileList({scope,client,project,dialog}:Props){
  const read=useRpc(clientFilesRpc);
  const [message,setMessage]=useState("");
  const list=useQuery({queryKey:[scope,"originals",client,project||"",dialog||""],
    queryFn:()=>read({client,project,dialog}),retry:false,gcTime:0,staleTime:0,refetchInterval:90000});
  if(list.isPending)return <Copy muted>Ищем оригиналы…</Copy>;
  if(list.isError)return <View><Copy>Не удалось загрузить файлы.</Copy><Button title="Повторить загрузку" onPress={()=>void list.refetch()}/></View>;
  const {files,mentions}=list.data;
  function open(url:string){
    if(Date.now()-list.dataUpdatedAt>110000){
      setMessage("Обновляем ссылки…");
      void list.refetch().then(result=>setMessage(result.isSuccess?"Ссылки обновлены. Нажмите на файл ещё раз.":""));
      return;
    }
    setMessage("");
    void openExternalUrl(url).catch(()=>setMessage("Не удалось открыть файл. Нажмите на его имя ещё раз."));
  }
  return <Box>
    {files.length>0?<><Copy bold>Оригиналы · {files.length}</Copy>
      {files.map(file=><View key={file.key} style={{gap:2}}>
        <Button title={file.name} onPress={()=>open(file.url)}/>
        <Copy muted>{sizeLabel(file.size)}{files.some(f=>f.key!==file.key&&f.name===file.name)?" · ID "+file.key.slice(0,8):""}</Copy>
      </View>)}</>:<Copy muted>В доступных источниках пока нет привязанного оригинала.</Copy>}
    {!!mentions.length&&<><Copy bold>Упоминания без привязанного файла</Copy>
      {mentions.map(m=><View key={m.name}><Copy>{m.name}</Copy>
        <Copy muted>{mentionLabels[m.reason]}</Copy></View>)}</>}
    {!!message&&<Copy>{message}</Copy>}
  </Box>;
}

export function Originals(props:Props){
  const [open,setOpen]=useState(false);
  const title=props.project?"Файлы объекта":"Файлы клиента";
  return <View style={{gap:6}}><Button title={open?"Скрыть файлы":title} onPress={()=>setOpen(!open)}/>
    {open&&<FileList {...props}/>}</View>;
}
