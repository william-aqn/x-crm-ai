import { lookup } from "node:dns/promises";
import { request as http } from "node:http";
import { request as https } from "node:https";
import { BlockList, isIP } from "node:net";
import { createBrotliDecompress, createGunzip, createInflate } from "node:zlib";

const blocked = new BlockList();
for (const [ip, bits] of [
  ["0.0.0.0",8],["10.0.0.0",8],["100.64.0.0",10],["127.0.0.0",8],["169.254.0.0",16],
  ["172.16.0.0",12],["192.0.0.0",24],["192.0.2.0",24],["192.88.99.0",24],["192.168.0.0",16],
  ["198.18.0.0",15],["198.51.100.0",24],["203.0.113.0",24],["224.0.0.0",4],["240.0.0.0",4],
] as const) blocked.addSubnet(ip, bits, "ipv4");
for (const [ip,bits] of [["2001::",23],["2001:db8::",32],["2002::",16],["3fff::",20]] as const) {
  blocked.addSubnet(ip,bits,"ipv6");
}
const globalV6 = new BlockList();
globalV6.addSubnet("2000::",3,"ipv6");
export function publicAddress(ip: string) {
  const family = isIP(ip);
  return family === 4 ? !blocked.check(ip,"ipv4") :
    family === 6 && globalV6.check(ip,"ipv6") && !blocked.check(ip,"ipv6");
}
export function pageUrl(value: string) {
  const url = new URL(value);
  if (!["http:","https:"].includes(url.protocol) || url.username || url.password || url.port ||
      value.length > 1800 || /[\u0000-\u0020\\]/.test(value)) throw Error("invalid_source_url");
  return url;
}

type Resource="page"|"image";
async function get(start: URL, resource: Resource, signal: AbortSignal):Promise<{url:string;body:string;type:string;bytes?:Buffer}> {
  let url = start;
  for (let hop=0; hop<=4; hop++) {
    const hostname = url.hostname.replace(/^\[|\]$/g,"");
    const addresses = await lookup(hostname,{all:true});
    if (!addresses.length || !addresses.every(a=>publicAddress(a.address))) throw Error("public_page_required");
    const pin = addresses.find(a=>a.family===4) ?? addresses[0];
    const res = await new Promise<import("node:http").IncomingMessage>((resolve,reject) => {
      // Dial the checked address, retaining the original Host and TLS name. No cookies or proxy credentials.
      const req = (url.protocol==="https:" ? https : http)({
        hostname:pin.address, family:pin.family, path:url.pathname+url.search, method:"GET",
        servername:isIP(hostname) ? undefined : hostname, signal, agent:false,
        headers:{Host:url.host,"User-Agent":"Mozilla/5.0 (compatible; XCRM product review)",
          Accept:resource==="image"?"image/*":"text/html, application/xhtml+xml, application/json, text/plain;q=0.8","Accept-Encoding":"gzip, br, deflate"},
      },resolve);
      req.on("error",reject);req.end();
    });
    const status = res.statusCode ?? 0;
    if ([301,302,303,307,308].includes(status) && res.headers.location) {
      res.destroy();
      const next = pageUrl(new URL(res.headers.location,url).href);
      if (url.protocol==="https:" && next.protocol!=="https:") throw Error("insecure_redirect");
      url=next;
      continue;
    }
    if (status<200 || status>=300) {res.destroy();throw Error("source_http_"+status);}
    const type=String(res.headers["content-type"]??"");
    if (resource==="page"&&!/^(text\/(?:html|plain)|application\/(?:json|xhtml\+xml))/i.test(type)) {res.destroy();throw Error("unsupported_page_type");}
    const limit=(resource==="image"?10:2)*1024*1024;
    if (Number(res.headers["content-length"])>limit) {res.destroy();throw Error("source_too_large");}
    const encoding=res.headers["content-encoding"];
    const decoder=encoding==="gzip"?createGunzip():encoding==="br"?createBrotliDecompress():encoding==="deflate"?createInflate():null;
    if (encoding && encoding!=="identity" && !decoder) {res.destroy();throw Error("unsupported_encoding");}
    if (decoder) res.on("error",error=>decoder.destroy(error));
    const stream=decoder?res.pipe(decoder):res;
    const chunks:Buffer[]=[];let size=0;
    try {
      for await (const chunk of stream) {
        size+=chunk.length;
        if (size>limit) throw Error("source_too_large");
        chunks.push(Buffer.from(chunk));
      }
    } finally {res.destroy();decoder?.destroy();}
    const bytes=Buffer.concat(chunks);
    if (resource==="image")return {url:url.href,body:"",type,bytes};
    const charset=/charset\s*=\s*["']?([\w-]+)/i.exec(type)?.[1] ??
      /charset\s*=\s*["']?([\w-]+)/i.exec(bytes.subarray(0,2000).toString("ascii"))?.[1] ?? "utf-8";
    let body;
    try {body=new TextDecoder(charset).decode(bytes);} catch {body=bytes.toString("utf8");}
    return {url:url.href,body,type};
  }
  throw Error("redirect_limit");
}

function plain(html:string) {
  const entities:Record<string,string>={amp:"&",lt:"<",gt:">",quot:'"',apos:"'",nbsp:" "};
  return html.replace(/<[^>]{1,2048}>/g," ").replace(/&(#x[\da-f]+|#\d+|amp|lt|gt|quot|apos|nbsp);/gi,(_,e:string)=>{
    if (e[0]!=="#") return entities[e.toLowerCase()]??" ";
    const n=e[1].toLowerCase()==="x"?parseInt(e.slice(2),16):Number(e.slice(1));
    return n>0 && n<=0x10ffff ? String.fromCodePoint(n) : " ";
  }).replace(/\s+/g," ").trim();
}
function links(html:string,base:string,pattern:RegExp,limit:number) {
  const values=new Set<string>();
  for (const match of html.matchAll(pattern)) {
    if(match[1].startsWith("#"))continue;
    try {
      const url=pageUrl(new URL(plain(match[1]),base).href);
      values.add(url.href);
    } catch {continue;}
    if(values.size>=limit)break;
  }
  return [...values];
}
function anchoredCard(html:string,url:string) {
  const id=/^#product-(\d+)$/.exec(new URL(url).hash)?.[1];
  if(!id)return null;
  for(const match of html.matchAll(/<article\b([^>]*)>[\s\S]*?<\/article\s*>/gi)) {
    if(/\bid=["']product-(\d+)["']/i.exec(match[1])?.[1]===id)return match[0];
  }
  return null;
}
const detailLinks=(html:string,base:string)=>links(html,base,/\bdata-product-info\s*=\s*["']([^"']+)["']/gi,40);
async function timedGet(url:URL,resource:Resource,signal:AbortSignal) {
  const timer=new AbortController(),abort=()=>timer.abort();
  const timeout=setTimeout(abort,18000);
  signal.addEventListener("abort",abort,{once:true});
  if(signal.aborted)abort();
  try {return await get(url,resource,timer.signal);}
  finally {clearTimeout(timeout);signal.removeEventListener("abort",abort);}
}
export async function readProductPage(value:string, sources:string[], signal:AbortSignal) {
  const url=pageUrl(value);
  if (!sources.some(s=>pageUrl(s).hostname.replace(/^www\./,"")===url.hostname.replace(/^www\./,""))) throw Error("source_not_in_brief");
  const {url:final,body,type}=await timedGet(url,"page",signal);
  if (!/html/i.test(type)) return {url:final,text:body.slice(0,22000)};
  const structured = [...body.matchAll(/<script\b[^>]*type\s*=\s*["']application\/ld\+json["'][^>]*>([\s\S]*?)<\/script\s*>/gi)]
    .map(m=>m[1]).join("\n").slice(0,16000);
  const content=(anchoredCard(body,final)??body).replace(/<!--[\s\S]*?-->|<(script|style|svg|nav|footer)\b[^>]*>[\s\S]*?<\/\1\s*>/gi," ");
  return {url:final,title:plain(/<title[^>]*>([\s\S]*?)<\/title>/i.exec(body)?.[1]??""),
    text:plain(content).slice(0,24000),structured,
    images:links(content,final,/<img\b[^>]*?\b(?:data-src|src)\s*=\s*["']([^"']+)["']/gi,40),
    product_details:detailLinks(content,final),links:links(content,final,/<a\b[^>]*?\bhref\s*=\s*["']([^"']+)["']/gi,65)};
}
export async function checkStorefront(value:string,sku:string,name:string,signal:AbortSignal) {
  const page=await timedGet(pageUrl(value),"page",signal);
  if(!/html/i.test(page.type)||new URL(page.url).origin!==new URL(value).origin)return "unavailable";
  const normalize=(text:string)=>text.normalize("NFKC").replace(/\s+/g," ").trim().toLowerCase();
  const card=anchoredCard(page.body,page.url);
  if(card) {
    const heading=/<h3\b[^>]*>([\s\S]*?)<\/h3>/i.exec(card);
    if(!heading||normalize(plain(heading[1]))!==normalize(name))return "mismatch";
    const details=detailLinks(card,page.url)[0];
    if(details&&new URL(details).origin===new URL(value).origin){
      const info=await timedGet(pageUrl(details),"page",signal);
      if(new URL(info.url).origin!==new URL(value).origin)return "unavailable";
      const item=JSON.parse(info.body) as {sku?:string;name?:string};
      return item.sku===sku&&item.name===name?"verified":"mismatch";
    }
    return normalize(plain(card)).includes(normalize(sku))?"verified":"mismatch";
  }
  const title=/<h1\b[^>]*>([\s\S]*?)<\/h1>/i.exec(page.body);
  const visible=plain(page.body.replace(/<(script|style)\b[^>]*>[\s\S]*?<\/\1\s*>/gi," "));
  return title && normalize(plain(title[1]))===normalize(name) && normalize(visible).includes(normalize(sku)) ? "verified":"mismatch";
}
export async function readProductPhoto(value:string,signal:AbortSignal) {
  const url=pageUrl(value);
  if(url.protocol!=="https:")throw Error("https_photo_required");
  return (await timedGet(url,"image",signal)).bytes!;
}
