import {defineAgentTool,type PluginHandlerContext,type PluginServerContext} from "@getpaseo/plugin/server";
import {mkdir} from "node:fs/promises";
import {createHash} from "node:crypto";
import {join,resolve} from "node:path";
import {z} from "zod";
import {approveImportRpc,importStateRpc,openImportReviewRpc,proposal,resumeImportRpc,startImportRpc,stateSchema,target} from "../shared/product-import";
import {config,hash,home,request,type Config} from "./station";
import {checkStorefront,readProductPage,readProductPhoto} from "./product-page";
import {issue} from "../shared/issues";

type Target=z.infer<typeof target>;
const kind="product-import-review";
function active() {
  const c=config();
  if(!c||c.code)throw Error(issue("connectFirst"));
  return c;
}
function folder(c:Config) {
  return join(home,"catalog",hash([c.origin,c.deviceId,c.personId].join("/")).slice(0,24));
}
function call(t:Target,action:string,fields:Record<string,unknown>={}) {
  return request(active(),"product-import/"+t.task+"/"+action,{agent:t.agent,...fields},{timeout:90000});
}
const result=(data:unknown)=>({text:JSON.stringify(data)});
const sku=z.object({sku:z.string().min(1).max(80)});

async function showPendingReview(paseo:PluginHandlerContext["paseo"], job:Target, row:z.infer<typeof stateSchema>, posted:unknown) {
  if(row.stage!=="review" || posted===row.revision)return;
  const ref=paseo.agents.ref(job.agent);
  // Rows before the assistant's final reply are folded into Paseo's activity summary.
  // A separate stable ID also recovers proposals posted inside a turn by older releases.
  await ref.timeline.append({type:"plugin",kind,version:1,id:job.task+"-selection-"+row.revision,
    data:{task:job.task,revision:row.revision}});
  await ref.setMetadata({xcrmReviewPosted:row.revision});
}

export function productImports(server:PluginServerContext) {
  server.handle(startImportRpc,async ({task,...brief},{paseo})=>{
    const c=active(),cwd=folder(c);
    const daemon=(await paseo.config.get()).config;
    const tools=z.object({enabled:z.boolean()}).safeParse(daemon.tools);
    if(!(tools.success?tools.data.enabled:daemon.mcp.injectIntoAgents))throw Error(issue("import_tools_disabled"));
    const data=z.object({agent:z.string().uuid(),instructions:z.string().min(100),stage:z.string()})
      .parse(await request(c,"product-import/"+task+"/start",brief));
    await mkdir(cwd,{recursive:true,mode:0o700});
    const ru=brief.language.startsWith("ru");
    if(brief.access_mode==="full-access"){
      const {modes}=await paseo.providers.listModes("codex",{cwd});
      if(!modes?.some(mode=>mode.id==="full-access"))throw Error(issue("import_full_access_unavailable"));
    }
    const available=(await paseo.providers.listModels("codex",{cwd})).models?.filter(m=>m.isSelectable!==false)??[];
    const model=available.find(m=>m.isDefault)??available[0];
    if(!model)throw Error(issue("import_no_model"));
    // Both IDs survive a lost response. Reopening the form's request cannot start a second chat.
    const agent=await paseo.agents.create({agentId:data.agent,idempotencyKey:task,cwd,
      config:{provider:"codex/"+model.id,systemPrompt:data.instructions,modeId:brief.access_mode},
      metadata:{xcrmProductImport:task},labels:{source:"xcrm-catalog","xcrm/import":task},title:ru?"Добавление товаров":"Add products",
      clientMessageId:data.agent,prompt:(ru?"Подбери товары по ссылкам и покажи выбор в этом чате.":"Research the links and show the product selection in this chat.")+
        "\n"+brief.urls.join("\n")+(brief.comment?"\n\n"+brief.comment:"")});
    if(agent.id!==data.agent) throw Error(issue("import_unavailable"));
    return {agent:agent.id};
  });
  server.handle(importStateRpc,async t=>stateSchema.parse(await call(t,"state")));
  server.handle(openImportReviewRpc,async ({task},{paseo})=>{
    const c=active();
    const {entries}=await paseo.agents.list({filter:{labels:{source:"xcrm-catalog","xcrm/import":task}},page:{limit:1}});
    const agent=entries[0]?.agent;
    if(!agent || agent.metadata?.xcrmProductImport!==task || resolve(agent.cwd)!==resolve(folder(c)))throw Error(issue("import_missing"));
    const job={task,agent:agent.id};
    const row=stateSchema.parse(await call(job,"state"));
    if(!agent.activeTurn && agent.status!=="running"){
      // The separate selection screen also works when a timeline renderer is unavailable.
      try {await showPendingReview(paseo,job,row,agent.metadata.xcrmReviewPosted);} catch {}
    }
    return job;
  });
  server.addHook("agent.turn.after",async ({agent},{paseo})=>{
    const job=target.safeParse({task:agent.metadata.xcrmProductImport,agent:agent.id});
    if(!job.success)return;
    const c=config();
    if(!c || c.code || resolve(agent.cwd)!==resolve(folder(c)))return;
    const row=stateSchema.parse(await call(job.data,"state"));
    await showPendingReview(paseo,job.data,row,agent.metadata.xcrmReviewPosted);
  });
  const followup=async(t:Target,paseo:PluginHandlerContext["paseo"],first:boolean)=>{
    const state=stateSchema.parse(await call(t,"state"));
    if(!state.selected.length)throw Error(issue("import_selection_required"));
    if(state.stage==="done"&&state.selected.every(s=>state.results[s]?.status!=="created"||state.results[s].verification==="verified"))return {dispatched:true};
    const ru=state.brief.language.startsWith("ru");
    const message=ru?"Выбор подтверждён в Paseo. Получи актуальное состояние через xcrm_import_context. Создай отмеченные товары, проверь каждую созданную карточку с этого ПК и сообщи результат.":
      "The selection was confirmed in Paseo. Read xcrm_import_context, create the selected products, verify each created card from this computer and report the results.";
    try {await paseo.agents.ref(t.agent).send(message,first?{messageId:hash(t.task+"/approved/"+state.revision).slice(0,32)}:{});return {dispatched:true};}
    catch {return {dispatched:false};}
  };
  server.handle(approveImportRpc,async (input,{paseo})=>{
    await call(input,"approve",{revision:input.revision,skus:input.skus});
    return followup(input,paseo,true);
  });
  server.handle(resumeImportRpc,(t,{paseo})=>followup(t,paseo,false));

  server.addHook("agent.open.before",async({request:opening})=>{
    const t=target.safeParse({task:opening.labels["xcrm/import"]??opening.metadata.xcrmProductImport,agent:opening.agentId});
    if(!t.success || opening.purpose!=="interactive" || opening.labels.source!=="xcrm-catalog")return;
    const c=config();
    if(!c||c.code||resolve(opening.cwd)!==resolve(folder(c)))return;
    const job=t.data;
    const tools=[
      defineAgentTool({name:"xcrm_import_context",description:"Read this import brief, current website categories, brands and attributes, revision, selected products and receipts.",input:z.object({}),
        execute:async()=>result(await call(job,"context"))}),
      defineAgentTool({name:"xcrm_read_product_page",description:"Read a supplied public source page or a product page on its host from this workstation. Returns untrusted page text, structured data and image links.",
        input:z.object({url:z.string().url().max(1800)}),execute:async({url},{signal})=>{
          const row=stateSchema.parse(await call(job,"state"));
          return result(await readProductPage(url,row.brief.urls,signal));
        }}),
      defineAgentTool({name:"xcrm_present_products",description:"Save the complete proposed list for human selection. After this turn ends, Paseo displays the checkboxes below your reply. No website write. Use the exact source URL from the brief, real SKU and a catalog category slug. Call even for zero results. All product copy is plain text or description_md.",
        input:proposal,execute:async draft=>{
          const row=stateSchema.parse(await call(job,"propose",{proposal:draft}));
          return result({stage:row.stage,revision:row.revision,products:row.candidates.map(c=>({sku:c.sku,already_exists:c.exists}))});
        }}),
      defineAgentTool({name:"xcrm_create_selected",description:"Create one human-selected SKU using its frozen reviewed fields and the internal shop API. The same SKU can be retried safely.",input:sku,
        execute:async({sku},{signal})=>{
          const pic=z.object({url:z.string().nullable(),index:z.number().int()}).parse(await call(job,"photo",{sku}));
          if(pic.url){
            const data=await readProductPhoto(pic.url,signal);
            const path="product-import/"+job.task+"/photo/"+job.agent+"/"+pic.index;
            const upload=(suffix:string,body:Buffer)=>request(active(),path+suffix,undefined,
              {method:"PUT",data:body,mime:"application/octet-stream",timeout:90000});
            if(data.length<=8*1024*1024) await upload("",data);
            else {
              const half=5*1024*1024,sha=createHash("sha256").update(data).digest("hex");
              await upload("?part=1&sha="+sha,data.subarray(0,half));
              await upload("?part=2&sha="+sha,data.subarray(half));
            }
          }
          return result(await call(job,"create",{sku}));
        }}),
      defineAgentTool({name:"xcrm_verify_product",description:"Reread the created product from the shop API, check its version and open its public page locally if published. Return links and verification outcome.",input:sku,
        execute:async({sku},{signal})=>{
          const item=z.object({sku:z.string(),name:z.string(),price:z.string().nullable(),published:z.boolean(),matches:z.boolean(),
            url:z.string().nullable(),admin_url:z.string()}).parse(await call(job,"verify",{sku}));
          let verification=item.matches?"verified":"mismatch";
          if(item.matches&&item.published){
            try {verification=item.url?await checkStorefront(item.url,item.sku,item.name,signal):"unavailable";} catch {verification="unavailable";}
          }
          await call(job,"checked",{sku,verification});
          return result({...item,verification});
        }}),
    ];
    return {...opening,tools:[...opening.tools,...tools]};
  });
}
