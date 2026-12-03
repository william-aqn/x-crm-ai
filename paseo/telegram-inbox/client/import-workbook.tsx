import {useRef,useState} from "react";
import {ScrollView} from "react-native";
import {openExternalUrl,useRpc} from "@getpaseo/plugin/client";
import {useQuery} from "@tanstack/react-query";
import {beginWorkbookRpc,discardWorkbookRpc,workbookStatusRpc} from "../shared/product-import";
import {Button,Copy,Field,Row} from "./controls";
import {Check} from "./product-edit";
import {useOfficeI18n} from "./i18n";
import {pickLocalFile,uploadLocalFile} from "./web";

const mdvSheets=new Set(["RAC inverter","RAC on-off","Multi","PAC on-off","PAC ERP inverter","Зимние комплекты"]);

export function useImportWorkbook(locked:boolean) {
  const {tr,locale,statusText}=useOfficeI18n();
  const begin=useRpc(beginWorkbookRpc),status=useRpc(workbookStatusRpc),discard=useRpc(discardWorkbookRpc);
  const [grant,setGrant]=useState<Awaited<ReturnType<typeof begin>>>();
  const [sheets,setSheets]=useState<string[]>([]),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const [filter,setFilter]=useState("");
  const picking=useRef(false);
  const read=useQuery({queryKey:["xcrm-workbook",grant?.id],enabled:!!grant,
    queryFn:()=>status({id:grant!.id}),retry:false,refetchInterval:q=>q.state.data?.name||q.state.error?false:2000});
  const file=read.data;
  const names=file?.sheets??[];
  const words=filter.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const matches=names.filter(s=>words.every(word=>s.toLowerCase().includes(word)));
  const preset=names.filter(s=>mdvSheets.has(s));
  const choose=(g:NonNullable<typeof grant>)=>openExternalUrl(g.origin+"/paseo/attach?kind=workbook&lang="+encodeURIComponent(locale)+"#"+g.token);
  async function pick() {
    if(picking.current||locked)return;
    picking.current=true;setBusy(true);setError("");
    let g:typeof grant;
    try {
      const local=pickLocalFile(".xlsx"),picked=local?await local:null;
      if(local&&!picked)return;
      if(picked&&(!/\.xlsx$/i.test(picked.name)||!picked.size||picked.size>32*1024*1024)){
        setError(tr("products.workbookSize"));return;
      }
      g=await begin({});
      if(picked)await uploadLocalFile(g.origin,g.token,picked,"workbook");
      else await choose(g);
      setGrant(g);
    }catch(e){
      if(g)void discard({id:g.id}).catch(()=>{});
      setError(statusText(e instanceof Error?e.message:"")||tr("products.workbookFailed"));
    }finally{picking.current=false;setBusy(false);}
  }
  function remove() {
    if(!grant||locked)return;
    void discard({id:grant.id}).catch(()=>{});
    setGrant(undefined);setError("");setFilter("");setSheets([]);
  }
  const input=<>
    {!grant&&<Row><Button title={tr(busy?"conversation.uploadingFile":"products.attachWorkbook")} disabled={busy||locked} onPress={()=>void pick()}/></Row>}
    {grant&&<>
      <Row><Copy bold>{file?.name||tr("conversation.waitingForFile")}</Copy>
        {!file?.name&&!read.isError&&<Button title={tr("conversation.openPicker")} disabled={locked} onPress={()=>void choose(grant).catch(()=>setError(tr("products.workbookFailed")))}/>}
        <Button title={tr("conversation.removeFile")} disabled={locked} onPress={remove}/></Row>
      {file?.name&&<>
        <Copy bold>{tr("products.sheetsFound",{count:names.length})}</Copy>
        <Field label={tr("products.sheetFilter")} value={filter} change={s=>{if(!locked)setFilter(s);}}/>
        <Row>
          <Button title={tr("products.markMatches",{count:matches.length})}
            disabled={locked||matches.every(s=>sheets.includes(s))}
            onPress={()=>setSheets(current=>names.filter(s=>current.includes(s)||matches.includes(s)))}/>
          {preset.length===mdvSheets.size&&<Button title={tr("products.mdvSheets")} disabled={locked}
            onPress={()=>{setSheets(preset);setFilter("");}}/>}
          <Button title={tr("products.clearSelection")} disabled={locked||!sheets.length} onPress={()=>setSheets([])}/>
        </Row>
        {matches.length?<ScrollView style={{maxHeight:250}} nestedScrollEnabled keyboardShouldPersistTaps="handled">
          {matches.map(name=><Check key={name} title={name} checked={sheets.includes(name)} disabled={locked}
            onPress={()=>setSheets(current=>current.includes(name)?current.filter(s=>s!==name):names.filter(s=>s===name||current.includes(s)))}/>)}
        </ScrollView>:<Copy muted>{tr("products.noMatchingSheets")}</Copy>}
        <Copy>{tr("products.sheetsSelected",{chosen:sheets.length,total:names.length})}</Copy>
      </>}
    </>}
    {(error||read.isError)&&<Copy>{error||statusText(read.error?.message??"")||tr("products.workbookFailed")}</Copy>}
  </>;
  return {input,attached:!!grant,waiting:busy||!!grant&&(!file?.name||!sheets.length),
    selection:grant&&file?.name&&sheets.length?{id:grant.id,sheets}:undefined};
}
