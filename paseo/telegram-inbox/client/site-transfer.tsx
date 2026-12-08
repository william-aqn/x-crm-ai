import {useEffect,useRef,useState} from "react";
import {Animated,Easing,Text,View} from "react-native";
import type {TransferProgress} from "../shared/site-editor";
import {Copy,useColors} from "./controls";
import {useOfficeI18n} from "./i18n";

const labels={gitWaiting:"editor.waitGit",gitCounting:"editor.countGit",gitCompressing:"editor.compressGit",
  gitReceiving:"editor.receiveGit",gitResolving:"editor.resolveGit",gitCheckout:"editor.checkoutFiles",gitCached:"editor.cachedGit",
  backupWaiting:"editor.waitBackup",backupDatabase:"editor.transferDatabase",backupMedia:"editor.transferMedia",
  backupData:"editor.transferBackup"} as const;

export function SiteTransfer({progress}:{progress:TransferProgress}) {
  const {tr,locale}=useOfficeI18n(),colors=useColors();
  const {phase,done,total,etaSeconds,elapsedSeconds,bytesPerSecond}=progress;
  const percent=total?Math.min(100,Math.floor(done*100/total)):undefined;
  const label=tr(labels[phase]);
  const indeterminate=percent===undefined, animation=useRef(new Animated.Value(0)).current;
  const [width,setWidth]=useState(0);
  useEffect(()=>{
    if (!indeterminate) return;
    animation.setValue(0);
    const loop=Animated.loop(Animated.timing(animation,{toValue:1,duration:1600,easing:Easing.linear,useNativeDriver:false,isInteraction:false}));
    loop.start();
    return ()=>loop.stop();
  },[animation,indeterminate]);
  function size(bytes:number) {
    const unit=bytes>=1048576?"mib":bytes>=1024?"kib":"bytes";
    const value=bytes/(unit==="mib"?1048576:unit==="kib"?1024:1);
    return tr(`files.${unit}`,{size:value.toLocaleString(locale,{maximumFractionDigits:unit==="bytes"?0:1})});
  }
  function duration(seconds:number) {
    if (seconds<60) return tr("editor.seconds",{seconds});
    if (seconds<3600) return tr("editor.minutesSeconds",{minutes:Math.floor(seconds/60),seconds:seconds%60});
    return tr("editor.hoursMinutes",{hours:Math.floor(seconds/3600),minutes:Math.floor(seconds/60)%60});
  }
  const details:string[]=[];
  if (total) {
    const quantity=phase.startsWith("backup")?size:(n:number)=>n.toLocaleString(locale);
    details.push(tr("editor.transferOf",{done:quantity(done),total:quantity(total)}));
  }
  if (progress.bytes && (!total || phase==="gitReceiving")) details.push(size(progress.bytes));
  if (bytesPerSecond) details.push(tr("editor.transferRate",{size:size(bytesPerSecond)}));
  if (phase==="backupData" && done===total) details.push(tr("editor.waitArchiveCheck"));
  if (etaSeconds) details.push(tr(phase==="backupDatabase"||phase==="backupMedia"?"editor.fileEta":"editor.transferEta",{time:duration(etaSeconds)}));
  else if (elapsedSeconds>0 && (!total || done<total)) details.push(tr("editor.transferElapsed",{time:duration(elapsedSeconds)}));
  return <View style={{gap:4}}>
    <View style={{flexDirection:"row",alignItems:"center",gap:8}}>
      <Text style={{flex:1,color:colors.foreground,fontSize:13,fontWeight:"600"}}>{label}</Text>
      {percent!==undefined&&<Copy bold>{percent.toLocaleString(locale)}%</Copy>}
    </View>
    <View accessibilityRole="progressbar" accessibilityLabel={label}
      aria-valuemin={indeterminate?undefined:0} aria-valuemax={indeterminate?undefined:100} aria-valuenow={percent}
      accessibilityValue={percent===undefined?undefined:{min:0,max:100,now:percent}} onLayout={e=>setWidth(e.nativeEvent.layout.width)}
      style={{height:6,borderRadius:3,overflow:"hidden",backgroundColor:colors.surface2}}>
      {percent!==undefined?<View style={{height:6,borderRadius:3,backgroundColor:colors.accent,width:`${percent}%`}}/>:
        <Animated.View style={{height:6,width:width*0.3,borderRadius:3,backgroundColor:colors.accent,
          transform:[{translateX:animation.interpolate({inputRange:[0,1],outputRange:[-width*0.3,width]})}]}}/>}
    </View>
    {details.length>0&&<Copy muted>{details.join(" · ")}</Copy>}
  </View>;
}
