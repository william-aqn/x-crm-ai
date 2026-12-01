import {defineTranslations, useTranslation} from "@getpaseo/plugin/client";
import {en} from "./locale-en";
import {ru} from "./locale-ru";

export const messages = defineTranslations({resources:{en, ru}});
export type Translate = ReturnType<typeof useTranslation<typeof en>>["t"];

// Keep transient notices as keys so switching languages also updates an open form.
const noticeKeys = [
  "conversation.alreadyOpened", "conversation.noLongerWaiting", "main.messageRejected", "main.checkDelivery",
  "agenda.chooseAssignee", "agenda.enterTitle", "agenda.invalidDate", "agenda.endAfterStart", "agenda.checkFields",
  "agenda.dateTimeInvalid", "agenda.timeDoesNotExist", "files.refreshingLinks", "files.linksRefreshed",
  "files.openFailed", "relay.linkCopied", "relay.copyManually", "relay.setupFailed", "relay.restarting",
  "relay.connected", "relay.manualPasswordCopy", "relay.passwordCopied",
] as const;
const isIssue = (code:string):code is keyof typeof en.issue => Object.prototype.hasOwnProperty.call(en.issue, code);

export function labelKey<Key extends string>(labels:Record<string,Key>, code?:string): Key|undefined {
  return code && Object.prototype.hasOwnProperty.call(labels,code) ? labels[code] : undefined;
}

function statusText(tr:Translate, value?:string) {
  if (!value) return "";
  const notice = noticeKeys.find(key=>key===value);
  if (notice) return tr(notice);
  // Paseo can wrap a failed RPC in a diagnostic before it reaches the screen.
  const match = /\bXCRM:(\w+)(?::(\d+))?/.exec(value);
  if (!match) return value;
  const [,code,port] = match;
  if (code==="boundToPort" && port) return tr("relay.boundToPort",{port});
  return isIssue(code) ? tr(`issue.${code}`) : tr("issue.requestFailed");
}

export function useOfficeI18n() {
  const {t:tr, locale} = useTranslation(messages);
  function when(stamp:string) {
    const date=new Date(stamp);
    return Number.isNaN(date.getTime())?"":date.toLocaleString(locale,{day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit"});
  }
  function displayName(id?:string,name?:string) {
    if(id==="owner" && name===ru.roles.owner)return tr("roles.owner");
    if(id==="team" && name===ru.today.team)return tr("today.team");
    return name||"";
  }
  return {tr, locale, when, displayName, statusText:(value?:string)=>statusText(tr,value)};
}
