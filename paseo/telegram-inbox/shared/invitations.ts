import {defineRpc} from "@getpaseo/plugin";
import {z} from "zod";

export const invitationTarget=z.object({
  kind:z.enum(["client","chat","audio"]), subject:z.string().min(1).max(256),
  phone:z.string().max(32).optional(), channel:z.enum(["telegram","max"]).optional(),context:z.string().max(128).optional(),
});
export type InvitationTarget=z.infer<typeof invitationTarget>;
export const invitationReview=defineRpc({name:"invitations.review",
  input:invitationTarget.extend({lang:z.enum(["ru","en"])}),output:z.object({url:z.string()})});

function asksForInvitation(prompt:string) {
  const bot=/(?:бот[а-я]*|ассистент[а-я]*|помощник[а-я]*|\b(?:bot|assistant)\b)/u;
  const link=/(?:ссылк|линк|пригла[сш]|инвайт|\b(?:invite|invitation|link)\b)/u;
  const ask=/(?:отправ[ьи]|пришл|присла|присыл|скин|сброс|кинь|дайте|дай|вышл|выслать|перешл|пригласи|поделис|поделитесь|пошли|направ[ьи]|(?:можно|хочу|прошу)\s+(?:ли\s+)?(?:(?:мне|ему|нам|получить)\s+)*(?:ссылк|линк)|пожалуйста|send|share|invite|can i (?:get|have))/u;
  return bot.test(prompt)&&link.test(prompt)&&ask.test(prompt)&&
    !/(?:не\s+(?:надо\s+|нужно\s+)?(?:отправ|присыл|приглаш|скид|посыл|кида|шли)|do not send|don't send)/u.test(prompt);
}

function phoneNumbers(prompt:string) {
  const phones=new Set<string>();
  for(const match of prompt.matchAll(/(?<![\p{L}\d+])(?:\+[1-9](?:[ ()-]*\d){6,14}|[78](?:[ ()-]*\d){10}|9(?:[ ()-]*\d){9})(?![\p{L}\d])/gu)){
    if(/(?:инн|артикул|заказа?|сч[её]та?|sku)\s*[:№#-]?\s*$/u.test(prompt.slice(0,match.index)))continue;
    const raw=match[0].replace(/[ ()-]/g,"");
    phones.add(raw.startsWith("+")?raw:"+7"+raw.slice(-10));
  }
  return phones;
}

// Use a separately supplied contact only when the customer's own message identifies it as a phone
// or consists solely of the number. Earlier quotes, order identifiers and agent replies are excluded.
const contactLine=/^(?:(?:(?:мой|наш|его|ее|контактный)\s+)?(?:телефон|номер)(?:\s+(?:телефона|клиента|получателя|для связи))?|(?:my |customer's |contact )?(?:phone(?: number)?|number))?\s*[:—-]?\s*\+?[0-9][0-9 ()-]{6,30}[.!]?$/iu;
function normalized(text:string){return text.toLowerCase().replace(/ё/g,"е").trim();}

export function invitationRequest(text:string,previous:readonly string[] = []) {
  let prompt=normalized(text);
  const phones=phoneNumbers(prompt),recent=previous.slice(-4).map(normalized);
  if(asksForInvitation(prompt)){
    if(!phones.size){
      for(const earlier of recent)for(const line of earlier.split("\n")){
        if(contactLine.test(line.trim()))for(const number of phoneNumbers(line))phones.add(number);
      }
    }
  }else{
    const request=recent.at(-1);
    if(phones.size!==1||!contactLine.test(prompt)||!request||!asksForInvitation(request)||phoneNumbers(request).size)return null;
    prompt=request;
  }
  const telegram=/(?:телеграм|телег[уе]|\btelegram\b|(?:^|\s)тг(?:$|\W))/u.test(prompt);
  const max=/(?:макс|мах(?:е|а)?(?:\s|$)|\bmax\b)/u.test(prompt);
  return {phone:phones.size===1?[...phones][0]:undefined,
    channel:telegram!==max?(telegram?"telegram" as const:"max" as const):undefined};
}
