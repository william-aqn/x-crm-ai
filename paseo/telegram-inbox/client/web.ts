import {Platform} from "react-native";

interface FocusTarget {
  addEventListener?(name:string,callback:()=>void):void;
  removeEventListener?(name:string,callback:()=>void):void;
}
const browser=globalThis as typeof globalThis & {
  document?:FocusTarget & {hidden?:boolean;hasFocus?:()=>boolean};
  window?:FocusTarget;
};
export function browserForeground() {
  return Platform.OS==="web" && !!browser.document && !browser.document.hidden && (browser.document.hasFocus?.()??true);
}
export function browserVisible() {return !!browser.document && !browser.document.hidden;}
export function watchBrowserFocus(update:()=>void) {
  if(Platform.OS!=="web") return ()=>{};
  const {document,window}=browser;
  document?.addEventListener?.("visibilitychange",update);
  window?.addEventListener?.("focus",update);
  window?.addEventListener?.("blur",update);
  return ()=>{
    document?.removeEventListener?.("visibilitychange",update);
    window?.removeEventListener?.("focus",update);
    window?.removeEventListener?.("blur",update);
  };
}
