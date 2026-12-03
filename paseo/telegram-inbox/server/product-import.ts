import {defineAgentTool,type PluginHandlerContext,type PluginServerContext} from "@getpaseo/plugin/server";
import {mkdir} from "node:fs/promises";
import {createHash} from "node:crypto";
import {join,resolve} from "node:path";
import {z} from "zod";
import {approveImportRpc,beginWorkbookRpc,discardWorkbookRpc,importStateRpc,invalidProposal,needsImportWork,openImportReviewRpc,
  enrichmentBrief,enrichmentToolInput,priceProposal,progressSchema,proposal,resumeImportRpc,startImportRpc,stateSchema,target,workbookStatusRpc,type ImportState} from "../shared/product-import";
import {config,hash,home,request,type Config} from "./station";
import {checkStorefront,readProductPage,readProductPhoto} from "./product-page";
import {issue} from "../shared/issues";
import {decodeEnrichmentPayload} from "./enrichment-payload";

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
async function current(t:Target):Promise<Target> {
  const seen=new Set<string>();
  while(!seen.has(t.task)&&seen.size<8){
    seen.add(t.task);
    const row=progressSchema.parse(await call(t,"progress"));
    if(!row.followup)return t;
    t={...t,task:row.followup};
  }
  throw Error(issue("import_changed"));
}
async function uploadPhoto(job:Target,sku:string,signal:AbortSignal){
  const pic=z.object({url:z.string().nullable(),index:z.number().int()}).parse(await call(job,"photo",{sku}));
  if(!pic.url)return;
  const data=await readProductPhoto(pic.url,signal);
  const path="product-import/"+job.task+"/photo/"+job.agent+"/"+pic.index;
  const upload=(suffix:string,body:Buffer)=>request(active(),path+suffix,undefined,
    {method:"PUT",data:body,mime:"application/octet-stream",timeout:90000});
  if(data.length<=8*1024*1024)await upload("",data);
  else{
    const half=5*1024*1024,sha=createHash("sha256").update(data).digest("hex");
    await upload("?part=1&sha="+sha,data.subarray(0,half));
    await upload("?part=2&sha="+sha,data.subarray(half));
  }
}
const result=(data:unknown)=>({text:JSON.stringify(data)});
const sku=z.object({sku:z.string().min(1).max(80)});
const handoffRecord=z.object({task:z.string().optional(),revision:z.number().int(),attempt:z.string(),at:z.number()});

function handoffMessage(row:ImportState) {
  if(row.brief.enrichment)return row.brief.language.startsWith("ru")
    ?"Дополнение карточек подтверждено в Paseo. Примени фотографии и характеристики через xcrm_apply_enrichment_batch с offset 0 до конца списка, проверь результат."
    :"The product additions were confirmed in Paseo. Apply and verify photos and specifications with xcrm_apply_enrichment_batch from offset 0 through the final batch.";
  if(row.brief.workbook)return row.brief.language.startsWith("ru")
    ?"Выбор по прайсу подтверждён в Paseo. Примени и проверь выбранные строки через xcrm_apply_price_batch, начиная с offset 0 и до конца списка. Сообщи результаты."
    :"The price list selection was confirmed in Paseo. Apply and verify the selected rows with xcrm_apply_price_batch from offset 0 through the final batch. Report the results.";
  return row.brief.language.startsWith("ru")
    ?"Выбор подтверждён в Paseo. Получи актуальное состояние через xcrm_import_context. Создай отмеченные товары, проверь каждую созданную карточку с этого ПК и сообщи результат."
    :"The selection was confirmed in Paseo. Read xcrm_import_context, create the selected products, verify each created card from this computer and report the results.";
}

async function handoffState(row:ImportState,paseo:PluginHandlerContext["paseo"]) {
  const ref=paseo.agents.ref(row.agent);
  const {agent,entries,epoch}=await ref.timeline.refetch({direction:"tail",limit:1});
  if(!agent)throw Error(issue("import_missing"));
  const last=entries.at(-1);
  const initial=hash(row.id+"/approved/"+row.revision).slice(0,32);
  const atSelection=last?.item.type==="plugin" && last.item.kind===kind &&
    (last.item.id===row.id+"-selection-"+row.revision || last.item.id===row.id+"-"+row.revision);
  const attempt=atSelection || !last?initial:hash(initial+"/"+epoch+"/"+last.seqEnd).slice(0,32);
  const stored=handoffRecord.safeParse(agent.metadata?.xcrmImportHandoff).data;
  const sent=stored?.revision===row.revision&&stored.task===row.id?stored:undefined;
  // The daemon can acknowledge a user message before the provider starts its turn.
  const lastPromptAt=last?.item.type==="user_message" && last.item.text===handoffMessage(row)?Date.parse(last.timestamp):0;
  const starting=agent.status==="idle" && Date.now()-Math.max(sent?.at??0,lastPromptAt)<10000;
  const working=!!agent.activeTurn || agent.status==="running" || agent.status==="initializing" || !!agent.pendingPermissions?.length || starting;
  return {ref,initial,sent,continuation:{attempt,working}};
}

async function showPendingReview(paseo:PluginHandlerContext["paseo"], job:Target, row:z.infer<typeof stateSchema>, posted:unknown) {
  if(row.stage!=="review" || posted===row.id+"/"+row.revision)return;
  const ref=paseo.agents.ref(job.agent);
  // Rows before the assistant's final reply are folded into Paseo's activity summary.
  // A separate stable ID also recovers proposals posted inside a turn by older releases.
  await ref.timeline.append({type:"plugin",kind,version:1,id:job.task+"-selection-"+row.revision,
    data:{task:job.task,revision:row.revision}});
  await ref.setMetadata({xcrmReviewPosted:row.id+"/"+row.revision});
}

async function verifySku(job:Target,sku:string,signal:AbortSignal) {
  const item=z.object({sku:z.string(),name:z.string(),price:z.string().nullable(),published:z.boolean(),matches:z.boolean(),
    url:z.string().nullable(),admin_url:z.string()}).parse(await call(job,"verify",{sku}));
  let verification=item.matches?"verified":"mismatch";
  if(item.matches&&item.published){
    try {verification=item.url?await checkStorefront(item.url,item.sku,item.name,signal):"unavailable";} catch {verification="unavailable";}
  }
  await call(job,"checked",{sku,verification});
  return {...item,verification};
}

export function productImports(server:PluginServerContext) {
  server.handle(beginWorkbookRpc,async()=>{
    const c=active(),grant=z.object({id:z.string(),token:z.string()}).parse(await request(c,"import-workbooks/begin",{}));
    return {...grant,origin:c.origin};
  });
  server.handle(workbookStatusRpc,async input=>z.object({name:z.string(),sheets:z.array(z.string())})
    .parse(await request(active(),"import-workbooks/status",input)));
  server.handle(discardWorkbookRpc,async input=>z.object({ok:z.boolean()}).parse(await request(active(),"import-workbooks/discard",input)));
  server.handle(startImportRpc,async ({task,...brief},{paseo})=>{
    const c=active(),cwd=folder(c);
    const daemon=(await paseo.config.get()).config;
    const tools=z.object({enabled:z.boolean()}).safeParse(daemon.tools);
    if(!(tools.success?tools.data.enabled:daemon.mcp.injectIntoAgents))throw Error(issue("import_tools_disabled"));
    const data=z.object({agent:z.string().uuid(),instructions:z.string().min(100),stage:z.string()})
      .parse(await request(c,"product-import/"+task+"/start",brief,{timeout:90000}));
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
      metadata:{xcrmProductImport:task,...(brief.workbook?{xcrmPriceWorkbook:true}:{})},labels:{source:"xcrm-catalog","xcrm/import":task},
      title:brief.workbook?(ru?"Импорт прайса":"Import price list"):(ru?"Добавление товаров":"Add products"),
      clientMessageId:data.agent,prompt:(brief.workbook?(ru?"Подготовь импорт выбранных листов прайса через xcrm_import_context.":"Prepare the selected price list sheets using xcrm_import_context."):
        (ru?"Подбери товары по ссылкам и покажи выбор в этом чате.":"Research the links and show the product selection in this chat."))+
        "\n"+brief.urls.join("\n")+(brief.comment?"\n\n"+brief.comment:"")});
    if(agent.id!==data.agent) throw Error(issue("import_unavailable"));
    return {agent:agent.id};
  });
  server.handle(importStateRpc,async (t,{paseo})=>{
    const row=stateSchema.parse(await call(t,"state"));
    if(!needsImportWork(row))return row;
    try {return {...row,continuation:(await handoffState(row,paseo)).continuation};}
    catch {return row;} // The saved selection remains readable if the local agent is temporarily unavailable.
  });
  server.handle(openImportReviewRpc,async ({task},{paseo})=>{
    const c=active();
    const {entries}=await paseo.agents.list({filter:{labels:{source:"xcrm-catalog","xcrm/import":task}},page:{limit:1}});
    const agent=entries[0]?.agent;
    if(!agent || agent.metadata?.xcrmProductImport!==task || resolve(agent.cwd)!==resolve(folder(c)))throw Error(issue("import_missing"));
    const job=await current({task,agent:agent.id});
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
    const activeJob=await current(job.data);
    const row=stateSchema.parse(await call(activeJob,"state"));
    await showPendingReview(paseo,activeJob,row,agent.metadata.xcrmReviewPosted);
  });
  const sending=new Map<string,Promise<{dispatched:boolean}>>();
  const followup=(row:ImportState,paseo:PluginHandlerContext["paseo"],first:boolean,expected?:string)=>{
    if(!row.selected.length)throw Error(issue("import_selection_required"));
    if(!needsImportWork(row))return {dispatched:true};
    const pending=sending.get(row.id);
    if(pending)return pending;
    const send=async()=>{
      const {ref,initial,sent,continuation}=await handoffState(row,paseo);
      const attempt=first?initial:continuation.attempt;
      if(first && sent)return {dispatched:true};
      if(!first && (continuation.working || (expected!==undefined && expected!==attempt) || sent?.attempt===attempt))return {dispatched:true};
      await ref.send(handoffMessage(row),{messageId:attempt,activeTurnBehavior:"steer"});
      // Older clients can retry without a cursor. Remember what this daemon already accepted.
      // The stable native message ID also covers a disconnect between send and setMetadata.
      try {await ref.setMetadata({xcrmImportHandoff:{task:row.id,revision:row.revision,attempt,at:Date.now()}});} catch {}
      return {dispatched:true};
    };
    const pendingSend=send().catch(()=>({dispatched:false})).finally(()=>sending.delete(row.id));
    sending.set(row.id,pendingSend);
    return pendingSend;
  };
  server.handle(approveImportRpc,async (input,{paseo})=>{
    const row=stateSchema.parse(await call(input,"approve",{revision:input.revision,skus:input.skus}));
    return followup(row,paseo,true);
  });
  server.handle(resumeImportRpc,async (t,{paseo})=>followup(stateSchema.parse(await call(t,"state")),paseo,false,t.attempt));

  server.addHook("agent.open.before",async({request:opening})=>{
    const t=target.safeParse({task:opening.labels["xcrm/import"]??opening.metadata.xcrmProductImport,agent:opening.agentId});
    if(!t.success || opening.purpose!=="interactive" || opening.labels.source!=="xcrm-catalog")return;
    const c=config();
    if(!c||c.code||resolve(opening.cwd)!==resolve(folder(c)))return;
    const job=t.data;
    const tools=[
      defineAgentTool({name:"xcrm_import_context",description:"Read this import brief, current website categories, brands and attributes, revision, selected products and receipts.",input:z.object({}),
        execute:async()=>result(await call(await current(job),"context"))}),
      defineAgentTool({name:"xcrm_read_product_page",description:"Read a supplied public source page or a product page on its host from this workstation. Returns untrusted page text, structured data and image links.",
        input:z.object({url:z.string().url().max(1800)}),execute:async({url},{signal})=>{
          const row=stateSchema.parse(await call(await current(job),"state"));
          return result(await readProductPage(url,row.brief.urls,signal));
        }}),
      defineAgentTool({name:"xcrm_present_products",description:"Validate and save the complete proposed list for human selection. Paseo shows checkboxes and planned dictionary additions after this turn. No website write. Existing brand/color may use their catalog slug; a new color requires a sourced color_hex. For a missing dictionary attribute set the specification's create_attribute to number or text and attribute to null; its name, unit and product category define it. To extend an existing attribute to this category set add_to_category true. Manual rows keep attribute null without create_attribute. Fix returned invalid errors and resubmit the whole list with the same revision. Use the exact source URL, real SKU and category slug. Call even for zero results.",
        input:proposal,execute:async draft=>{
          const response=await call(await current(job),"propose",{proposal:draft});
          const invalid=invalidProposal.safeParse(response);
          if(invalid.success)return {...result(invalid.data),isError:true};
          const row=stateSchema.parse(response);
          return result({stage:row.stage,revision:row.revision,products:row.candidates.map(c=>({sku:c.sku,already_exists:c.exists,reference_changes:c.reference_changes}))});
        }}),
      defineAgentTool({name:"xcrm_create_selected",description:"Create one human-selected SKU and its reviewed missing dictionary entries using frozen fields and the internal shop API. New attributes remain hidden in filters. The same SKU can be retried safely; changing approved fields requires a new import.",input:sku,
        execute:async({sku},{signal})=>{
          const activeJob=await current(job);
          await uploadPhoto(activeJob,sku,signal);
          return result(await call(activeJob,"create",{sku}));
        }}),
      defineAgentTool({name:"xcrm_verify_product",description:"Reread the created product from the shop API, check its version and open its public page locally if published. Return links and verification outcome.",input:sku,
        execute:async({sku},{signal})=>result(await verifySku(await current(job),sku,signal))}),
      defineAgentTool({name:"xcrm_begin_enrichment",input:enrichmentBrief,
        description:"Start a separate photo/specification review for products saved by this completed import. Use a retained random 32-character hex request_id and only source URLs supplied by the employee. Original approved fields and receipts remain frozen. No shop write. Read the returned context before researching exact models.",
        execute:async brief=>result(await call(job,"begin-enrichment",{brief}))}),
      defineAgentTool({name:"xcrm_present_enrichment",input:enrichmentToolInput,
        description:"Validate and present photos and specifications for existing products, without changing price, category, name or publication. Supply the entire target list: each SKU must appear once in candidates or issues. Photos must match the exact model and have reuse rights. Each candidate source must be a product page on a supplied source host. Reuse attribute slugs or explicitly define new attributes; dimensions and ranges stay manual rows. No shop writes before human selection in Paseo. Large lists may use proposal_gzip_base64 with matching revision/summary and empty candidates/issues outside; the complete decoded list goes through the same review.",
        execute:async draft=>{
          const decoded=decodeEnrichmentPayload(draft);
          const response=await call(await current(job),"enrichment-preview",{proposal:decoded});
          const invalid=invalidProposal.safeParse(response);
          if(invalid.success)return {...result(invalid.data),isError:true};
          const row=stateSchema.parse(response);
          return result({stage:row.stage,revision:row.revision,products:row.candidates.length,issues:row.enrichment_issues?.length});
        }}),
      defineAgentTool({name:"xcrm_apply_enrichment_batch",input:z.object({offset:z.number().int().min(0).max(1000)}),
        description:"Apply and verify the next eight human-selected photo/specification additions. Start at offset 0 and use next_offset through null. A retry uses the same offset and receipts. Other product fields remain unchanged.",
        execute:async({offset},{signal})=>{
          const activeJob=await current(job),row=progressSchema.parse(await call(activeJob,"progress"));
          if(!row.brief.enrichment||!row.selected.length)throw Error(issue("import_selection_required"));
          const skus=row.selected.slice(offset,offset+8),receipts=[];
          for(const sku of skus){
            if(signal.aborted)throw Error(issue("import_unavailable"));
            const saved=row.results[sku];
            if(saved?.verification==="verified"){receipts.push({sku,...saved});continue;}
            await uploadPhoto(activeJob,sku,signal);
            const receipt=z.object({status:z.string()}).passthrough().parse(await call(activeJob,"create",{sku}));
            receipts.push(receipt.status==="updated"?{...await verifySku(activeJob,sku,signal),status:receipt.status}:{sku,...receipt});
          }
          return result({receipts,next_offset:offset+skus.length<row.selected.length?offset+skus.length:null});
        }}),
    ];
    if(opening.metadata.xcrmPriceWorkbook===true){
      const preview=defineAgentTool({name:"xcrm_preview_price_list",input:priceProposal,
        description:"Prepare the complete workbook review. Map every new-product group to a category and publication state. For a missing category, use its intended ASCII slug in category and supply create_category with its name and optional show_in_catalog/show_in_navigation flags. New categories are shown for human review and saved only with selected products. Optional name_prefix describes the product type and brand. The server supplies SKU and RUB RRP, freezes current versions for price-only edits, and validates new cards. This does not write to the shop.",
        execute:async draft=>{
          const response=await call(job,"price-preview",{proposal:draft});
          const invalid=invalidProposal.safeParse(response);
          if(invalid.success)return {...result(invalid.data),isError:true};
          const row=stateSchema.parse(response);
          return result({stage:row.stage,revision:row.revision,rows:row.candidates.length,issues:row.issues?.length});
        }});
      const batch=defineAgentTool({name:"xcrm_apply_price_batch",input:z.object({offset:z.number().int().min(0).max(1000)}),
        description:"Apply and verify the next eight human-selected price updates or new products, in frozen order. Start at offset zero, then pass next_offset until null. A retry of an offset reuses existing receipts.",
        execute:async({offset},{signal})=>{
          const row=progressSchema.parse(await call(job,"progress"));
          if(!row.brief.workbook||!row.selected.length)throw Error(issue("import_selection_required"));
          const skus=row.selected.slice(offset,offset+8),receipts=[];
          for(const sku of skus){
            if(signal.aborted)throw Error(issue("import_unavailable"));
            const saved=row.results[sku];
            if(saved?.verification==="verified"){receipts.push({sku,...saved});continue;}
            try{
              const receipt=z.object({status:z.string()}).parse(await call(job,"create",{sku}));
              if(["created","updated"].includes(receipt.status))receipts.push({...await verifySku(job,sku,signal),status:receipt.status});
              else receipts.push({sku,...receipt});
            }catch(error){
              if(!(error instanceof Error)||![issue("import_busy"),issue("import_unavailable"),issue("serverOffline")].includes(error.message))throw error;
              receipts.push({sku,status:"unconfirmed"});
            }
          }
          return result({receipts,next_offset:offset+skus.length<row.selected.length?offset+skus.length:null});
        }});
      return {...opening,tools:[...opening.tools,...tools.filter(t=>t.name!=="xcrm_present_products"),preview,batch]};
    }
    return {...opening,tools:[...opening.tools,...tools]};
  });
}
