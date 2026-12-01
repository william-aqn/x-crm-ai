import {useOfficeI18n} from "./i18n";
import {useState} from "react";
import {View} from "react-native";
import {useMutation,useQuery,useQueryClient} from "@tanstack/react-query";
import {useRpc} from "@getpaseo/plugin/client";
import {companiesRpc,saveCompaniesRpc,type Companies} from "../shared/companies";
import {Box,Button,Confirm,Copy,Field,Row,Title} from "./controls";

type Draft={base:Companies;index:number;name:string;inn:string;aliases:string};

export function OurCompanies({scope}:{scope:string}){
  const {tr, statusText}=useOfficeI18n();
  const get=useRpc(companiesRpc),save=useRpc(saveCompaniesRpc),cache=useQueryClient();
  const key=[scope,"companies"];
  const query=useQuery({queryKey:key,queryFn:()=>get({}),retry:false});
  const [draft,edit]=useState<Draft|null>(null);
  const mutation=useMutation({mutationFn:save,retry:false,onSuccess:data=>{
    cache.setQueryData(key,data);
    void cache.invalidateQueries({queryKey:[scope]});
    edit(null);
  }});
  function begin(index:number){
    if(!query.data)return;
    const row=query.data.companies[index];
    mutation.reset();
    edit({base:query.data,index,name:row?.name??"",inn:row?.inn??"",aliases:row?.aliases.join("\n")??""});
  }
  function submit(remove=false){
    if(!draft||mutation.isPending)return;
    const companies=[...draft.base.companies];
    const aliases=draft.aliases.split("\n").map(v=>v.trim()).filter(Boolean);
    if(remove)companies.splice(draft.index,1);
    else companies[draft.index]={name:draft.name.trim(),inn:draft.inn.trim(),aliases};
    mutation.mutate({revision:draft.base.revision,companies});
  }
  const badInn=!!draft?.inn.trim()&&!/^(?:\d{10}|\d{12})$/.test(draft.inn.trim());
  return <Box><Title>{tr("companies.title")}</Title>
    {query.isPending?<Copy muted>{tr("companies.loading")}</Copy>:query.isError&&!draft?
      <Button title={tr("companies.retry")} onPress={()=>void query.refetch()}/>:draft?
      <View style={{gap:7}}>
        <Field label={tr("companies.legalName")} value={draft.name} change={name=>edit({...draft,name})}/>
        <Field label={tr("companies.taxIdOptional")} value={draft.inn} change={inn=>edit({...draft,inn})}/>
        {badInn&&<Copy>{tr("companies.invalidTaxId")}</Copy>}
        <Field label={tr("companies.aliases")} value={draft.aliases} change={aliases=>edit({...draft,aliases})} multi/>
        <Row><Button title={tr("companies.save")} primary disabled={mutation.isPending||badInn||!draft.name.trim()} onPress={()=>submit()}/>
          <Button title={tr("common.cancel")} disabled={mutation.isPending} onPress={()=>{edit(null);mutation.reset();void query.refetch();}}/></Row>
        {draft.index<draft.base.companies.length&&!mutation.isPending&&<Confirm label={tr("companies.remove")} run={()=>submit(true)}/>}
        {mutation.isError&&<Copy>{statusText(mutation.error.message)}</Copy>}
      </View>:<>
        {query.data?.companies.map((c,i)=><View key={i} style={{gap:3}}>
          <Row><Copy bold>{c.name}</Copy><Button title={tr("common.edit")} onPress={()=>begin(i)}/></Row>
          {!!c.inn&&<Copy muted>{tr("companies.taxId",{id:c.inn})}</Copy>}
          {!!c.aliases.length&&<Copy muted>{c.aliases.join(" · ")}</Copy>}
        </View>)}
        <Button title={tr("companies.add")} onPress={()=>begin(query.data?.companies.length??0)}/>
      </>}
  </Box>;
}
