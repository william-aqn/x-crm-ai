import {useOfficeI18n} from "./i18n";
import { createContext, useContext, useState } from "react";
import type { PluginScreenProps } from "@getpaseo/plugin/client";
import { Icon } from "@getpaseo/plugin/client/ui";
import { Pressable, Text, TextInput, View, type TextInputProps } from "react-native";
import { labels, roles, type Role } from "../shared/contracts";

type Colors=PluginScreenProps["theme"]["colors"];
export const Palette=createContext<Colors|null>(null);
export function useColors(){return useContext(Palette)!;}
export function Copy({children,muted=false,bold=false}:{children:React.ReactNode;muted?:boolean;bold?:boolean}){
  const c=useColors(); return <Text selectable style={{color:muted?c.foregroundMuted:c.foreground,fontSize:14,lineHeight:21,fontWeight:bold?"600":"400"}}>{children}</Text>;
}
export function Title({children}:{children:React.ReactNode}) {const c=useColors();return <Text style={{color:c.foreground,fontSize:22,fontWeight:"700"}}>{children}</Text>;}
export function Box({children}:{children:React.ReactNode}) {const c=useColors();return <View style={{padding:14,gap:9,borderWidth:1,borderColor:c.border,borderRadius:10,backgroundColor:c.surface1}}>{children}</View>;}
export function Row({children}:{children:React.ReactNode}){return <View style={{flexDirection:"row",alignItems:"center",flexWrap:"wrap",gap:7}}>{children}</View>;}
export function Button({title,onPress,primary=false,disabled=false,selected,icon,expanded,destructive,buttonRef}:{
  title:string;onPress:()=>void;primary?:boolean;disabled?:boolean;selected?:boolean;icon?:string;expanded?:boolean;
  destructive?:boolean;buttonRef?:React.Ref<View>;
}){
  const c=useColors(), color=primary?c.accentForeground:destructive?c.statusDanger:c.foreground;
  return <Pressable ref={buttonRef} accessibilityRole="button" accessibilityLabel={title} accessibilityState={{disabled,selected,expanded}} disabled={disabled} onPress={onPress}
    style={({pressed})=>({paddingHorizontal:12,paddingVertical:8,borderRadius:7,borderWidth:1,borderColor:primary?c.accent:c.border,
      flexDirection:"row",alignItems:"center",justifyContent:"center",gap:5,maxWidth:"100%",
      backgroundColor:primary?c.accent:c.surface1,opacity:disabled?.45:pressed?.75:1})}>
    {icon&&<Icon name={icon} size={15} color={color}/>}
    <Text style={{flexShrink:1,color,fontSize:13,fontWeight:"600"}}>{title}</Text>
    {expanded!==undefined&&<Icon name={expanded?"ChevronUp":"ChevronDown"} size={14} color={color}/>}
  </Pressable>;
}
export function Field({label,value,change,multi=false,secret=false,readOnly=false,keyboardType}:{label:string;value:string;multi?:boolean;secret?:boolean;keyboardType?:TextInputProps["keyboardType"]}&
  ({readOnly:true;change?:never}|{readOnly?:false;change:(s:string)=>void})){
  const c=useColors();return <TextInput accessibilityLabel={label} placeholder={label} value={value} onChangeText={change} multiline={multi} keyboardType={keyboardType}
    readOnly={readOnly} selectTextOnFocus={readOnly} secureTextEntry={secret} autoCapitalize="none" placeholderTextColor={c.foregroundMuted} style={{padding:10,fontSize:15,minHeight:multi?76:40,
      color:c.foreground,borderWidth:1,borderColor:c.border,borderRadius:6,backgroundColor:c.surface0,textAlignVertical:multi?"top":"center"}}/>;
}
export function RoleSelect({value,change,allowed=roles}:{value:Role;change:(r:Role)=>void;allowed?:readonly Role[]}){
  const {tr}=useOfficeI18n();
  return <Row>{allowed.map(r=><Button key={r} title={tr(labels[r])} primary={r===value} onPress={()=>change(r)}/>)}</Row>;
}
export function Confirm({label,confirmLabel,primary,destructive,run}:{
  label:string;confirmLabel?:string;primary?:boolean;destructive?:boolean;run:()=>void;
}){
  const {tr}=useOfficeI18n();
  const [armed,set]=useState(false);return <Row><Button title={armed?(confirmLabel??tr("common.confirm")):label}
    primary={primary} destructive={destructive} onPress={()=>{if(armed){set(false);run();}else set(true);}}/>
  {armed&&<Button title={tr("common.cancel")} onPress={()=>set(false)}/>}</Row>;
}

