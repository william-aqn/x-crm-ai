import {defineRpc} from "@getpaseo/plugin";
import {z} from "zod";

const ticket=z.string().regex(/^[a-f0-9]{32}$/);
const sku=z.string().trim().min(1).max(80);
const accessMode=z.enum(["auto","full-access"]);
export type ImportAccessMode=z.infer<typeof accessMode>;
const sheetName=z.string().min(1).max(31);
export const workbook=z.object({id:ticket,sheets:z.array(sheetName).min(1).max(128)});
export type WorkbookSelection=z.infer<typeof workbook>;
export const beginWorkbookRpc=defineRpc({name:"site.import.workbook.begin",input:z.object({}),
  output:z.object({id:ticket,origin:z.string().url(),token:z.string().min(1)})});
export const workbookStatusRpc=defineRpc({name:"site.import.workbook.status",input:z.object({id:ticket}),
  output:z.object({name:z.string(),sheets:z.array(sheetName)})});
export const discardWorkbookRpc=defineRpc({name:"site.import.workbook.discard",input:z.object({id:ticket}),output:z.object({ok:z.boolean()})});
const newCategory=z.object({name:z.string().min(1).max(120),description:z.string().max(350).optional(),
  show_in_catalog:z.boolean().optional(),show_in_navigation:z.boolean().optional()});
export const priceProposal=z.object({revision:z.number().int().nonnegative(),groups:z.array(z.object({
  group:z.number().int().positive(),category:z.string().min(1).max(200),name_prefix:z.string().max(100).optional(),
  brand:z.string().max(120).optional(),is_published:z.boolean(),create_category:newCategory.nullable().optional(),
})).max(1000)});
export const brief=z.object({urls:z.array(z.string().url().max(1800)).max(15),workbook:workbook.optional(),comment:z.string().max(2500),language:z.string().min(2).max(12),
  access_mode:accessMode.optional(),enrichment:z.object({parent:ticket}).optional()});
export const candidate=z.object({
  sku,name:z.string().trim().min(1).max(200),source:z.string().url().max(1800),summary:z.string().min(1).max(1200),
  category:z.string().min(1).max(200),create_category:newCategory.nullable().optional(),price:z.string().regex(/^\d{1,10}(?:\.\d{1,2})?$/).nullable(),is_published:z.boolean(),
  brand:z.string().max(120).optional(),color:z.string().max(120).optional(),color_hex:z.string().max(7).optional(),
  series:z.string().max(120).optional(),card_description:z.string().max(500).optional(),description_md:z.string().max(6000).optional(),
  seo_title:z.string().max(200).optional(),seo_description:z.string().max(500).optional(),photo_url:z.string().max(1800).optional(),
  specifications:z.array(z.object({name:z.string().min(1).max(120),value:z.string().min(1).max(240),
    unit:z.string().max(40).optional(),attribute:z.string().max(120).nullable().optional(),
    create_attribute:z.enum(["number","text"]).nullable().optional().describe("Create or reuse a dictionary attribute with this row's name and unit, scoped to the product category. Use only if no suitable attribute exists; leave attribute null. Omit for a manual row."),
    add_to_category:z.boolean().optional().describe("Explicitly allow the existing attribute to be used in this product's category. Requires attribute; cannot combine with create_attribute.")})).max(60).optional(),
});
export const proposal=z.object({revision:z.number().int().nonnegative(),summary:z.string().min(1).max(2400),candidates:z.array(candidate).max(15)});
export const enrichmentBrief=z.object({request_id:ticket,urls:z.array(z.string().url().max(1800)).min(1).max(15),comment:z.string().max(2500).optional()});
export const enrichmentProposal=z.object({revision:z.number().int().nonnegative(),summary:z.string().min(1).max(2400),
  candidates:z.array(candidate.pick({sku:true,source:true,summary:true,photo_url:true,specifications:true})).max(1000),
  issues:z.array(z.object({sku,reason:z.string().min(1).max(500)})).max(1000).optional()});
export const enrichmentToolInput=enrichmentProposal.extend({proposal_gzip_base64:z.string().max(80000).optional()
  .describe("For a large proposal, gzip the complete UTF-8 proposal JSON and Base64-encode it here. Keep the same revision and summary outside, and use empty candidates and issues. The decoded proposal gets the same validation and human review; maximum decoded size is 4 MiB.")});
export const importProblem=z.object({sku:z.string().optional(),code:z.string(),message:z.string().nullable().optional(),
  path:z.string().nullable().optional(),suggestion:z.string().nullable().optional(),allowed:z.array(z.string()).nullable().optional()});
export const invalidProposal=z.object({status:z.literal("invalid"),errors:z.array(importProblem)});
const referenceChange=z.object({op:z.enum(["ensure_category","ensure_brand","ensure_color","ensure_attribute","attribute_add_category"]),
  action:z.enum(["create","update"]),slug:z.string().nullable(),name:z.string().optional(),hex:z.string().optional(),
  value_type:z.enum(["number","text"]).optional(),unit:z.string().optional(),categories:z.array(z.string()).optional(),
  attribute:z.string().optional(),category:z.string().optional(),description:z.string().optional(),
  show_in_catalog:z.boolean().optional(),show_in_navigation:z.boolean().optional()});
export type ImportReferenceChange=z.infer<typeof referenceChange>;
export const importItem=z.object({task:ticket,revision:z.number().int().nonnegative()});
export const target=z.object({task:ticket,agent:z.string().uuid()});
export const stateSchema=z.object({
  id:ticket,agent:z.string().uuid(),stage:z.enum(["collecting","review","approved","done"]),revision:z.number().int(),
  followup:ticket.optional(),enrichment_issues:z.array(z.object({sku,reason:z.string()})).optional(),
  brief,summary:z.string(),workbook_name:z.string().optional(),issues:z.array(z.object({
    sheet:sheetName,row:z.number().int(),sku:z.string().optional(),price:z.string().optional(),
    code:z.enum(["headers","price","sku","kit","duplicate","ambiguous"]),
  })).optional(),candidates:z.array(candidate.extend({source:z.string().max(1800),exists:z.boolean(),reference_changes:z.array(referenceChange).default([]),
    action:z.enum(["price","create","enrich","unchanged","conflict"]).optional(),sheet:sheetName.optional(),row:z.number().int().optional(),
    old_specifications:z.array(z.object({name:z.string(),value:z.string(),unit:z.string(),attribute:z.string().nullable()})).optional(),
    source_sku:z.string().optional(),old_price:z.string().nullable().optional()})),selected:z.array(sku),
  results:z.record(z.string(),z.object({status:z.enum(["created","updated","exists","invalid","conflict"]),
    verification:z.enum(["verified","mismatch","unavailable"]).optional(),admin_url:z.string().optional(),errors:z.array(importProblem).optional()})),
});
export type ImportState=z.infer<typeof stateSchema>;
export const progressSchema=stateSchema.pick({id:true,agent:true,brief:true,stage:true,revision:true,followup:true,selected:true,results:true});
export function needsImportWork(row:ImportState) {
  return row.selected.some(sku=>{
    const receipt=row.results[sku];
    return !receipt || receipt.status==="invalid" || (["created","updated"].includes(receipt.status) && receipt.verification!=="verified");
  });
}
const attempt=z.string().regex(/^[a-f0-9]{32}$/);
const reviewState=stateSchema.extend({continuation:z.object({working:z.boolean(),attempt}).optional()});
export type ReviewState=z.infer<typeof reviewState>;
export const startImportRpc=defineRpc({name:"site.import.start",input:brief.extend({task:ticket}),output:z.object({agent:z.string().uuid()})});
export const openImportReviewRpc=defineRpc({name:"site.import.open-review",input:z.object({task:ticket}),output:target});
export const importStateRpc=defineRpc({name:"site.import.state",input:target,output:reviewState});
export const approveImportRpc=defineRpc({name:"site.import.approve",input:target.extend({revision:z.number().int(),skus:z.array(sku).min(1).max(1000)}),
  output:z.object({dispatched:z.boolean()})});
export const resumeImportRpc=defineRpc({name:"site.import.resume",input:target.extend({attempt:attempt.optional()}),output:z.object({dispatched:z.boolean()})});
