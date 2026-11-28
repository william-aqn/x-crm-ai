import type {PluginOpenScreenInput} from "@getpaseo/plugin/client";

const pending=new Map<string,{visit:string;dialog:string}>();

// A shortcut opens the list first so native Back has a real destination.
// The list consumes the request once. Its URL remains a list even if Paseo remounts it.
export function openLinkedDialog(host:string,open:(route:PluginOpenScreenInput)=>void,dialog:string) {
  const visit=String(Date.now());
  pending.set(host,{visit,dialog});
  open({screenId:"dialogs",params:{opened:visit}});
}

export function consumeLinkedDialog(host:string,visit?:string) {
  const request=pending.get(host);
  if(!request||request.visit!==visit)return;
  pending.delete(host);
  return request.dialog;
}

