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

type FileInput = {
  type:string; accept:string; files:ArrayLike<File>|null; click():void;
  onchange:(()=>void)|null; oncancel:(()=>void)|null;
};

// The web/desktop picker reads the file on the device displaying Paseo, including remote hosts.
export function pickLocalFile(accept=""):Promise<File|null>|undefined {
  const doc=browser.document as {createElement?(type:"input"):FileInput}|undefined;
  if(Platform.OS!=="web"||!doc?.createElement)return;
  const input=doc.createElement("input");
  input.type="file";
  input.accept=accept;
  return new Promise(resolve=>{
    input.onchange=()=>resolve(input.files?.[0]??null);
    input.oncancel=()=>resolve(null);
    input.click();
  });
}

export async function uploadLocalFile(origin:string,token:string,file:File,kind:"attachment"|"workbook"="attachment") {
  const response=await fetch(origin+"/paseo/"+kind+"-upload",{method:"POST",credentials:"omit",redirect:"error",
    headers:{Authorization:"Upload "+token,"Content-Type":"application/octet-stream","X-Filename":encodeURIComponent(file.name)},body:file});
  if(!response.ok)throw Error("Upload failed");
}
