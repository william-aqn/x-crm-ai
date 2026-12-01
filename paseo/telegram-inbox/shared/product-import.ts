import {defineRpc} from "@getpaseo/plugin";
import {z} from "zod";

const ticket=z.string().regex(/^[a-f0-9]{32}$/);
const sku=z.string().trim().min(1).max(80);
const accessMode=z.enum(["auto","full-access"]);
export type ImportAccessMode=z.infer<typeof accessMode>;
export const brief=z.object({urls:z.array(z.string().url().max(1800)).min(1).max(15),comment:z.string().max(2500),language:z.string().min(2).max(12),
  access_mode:accessMode.optional()});
export const candidate=z.object({
  sku,name:z.string().trim().min(1).max(200),source:z.string().url().max(1800),summary:z.string().min(1).max(1200),
  category:z.string().min(1).max(200),price:z.string().regex(/^\d{1,10}(?:\.\d{1,2})?$/).nullable(),is_published:z.boolean(),
  brand:z.string().max(120).optional(),color:z.string().max(120).optional(),color_hex:z.string().max(7).optional(),
  series:z.string().max(120).optional(),card_description:z.string().max(500).optional(),description_md:z.string().max(6000).optional(),
  seo_title:z.string().max(200).optional(),seo_description:z.string().max(500).optional(),photo_url:z.string().max(1800).optional(),
  specifications:z.array(z.object({name:z.string().min(1).max(120),value:z.string().min(1).max(240),
    unit:z.string().max(40).optional(),attribute:z.string().max(120).nullable().optional()})).max(60).optional(),
});
export const proposal=z.object({revision:z.number().int().nonnegative(),summary:z.string().min(1).max(2400),candidates:z.array(candidate).max(15)});
export const importItem=z.object({task:ticket,revision:z.number().int().nonnegative()});
export const target=z.object({task:ticket,agent:z.string().uuid()});
export const stateSchema=z.object({
  id:ticket,agent:z.string().uuid(),stage:z.enum(["collecting","review","approved","done"]),revision:z.number().int(),
  brief,summary:z.string(),candidates:z.array(candidate.extend({exists:z.boolean()})),selected:z.array(sku),
  results:z.record(z.string(),z.object({status:z.enum(["created","exists","invalid","conflict"]),
    verification:z.enum(["verified","mismatch","unavailable"]).optional(),admin_url:z.string().optional()})),
});
export type ImportState=z.infer<typeof stateSchema>;
export function needsImportWork(row:ImportState) {
  return row.selected.some(sku=>{
    const receipt=row.results[sku];
    return !receipt || (receipt.status==="created" && receipt.verification!=="verified");
  });
}
const attempt=z.string().regex(/^[a-f0-9]{32}$/);
const reviewState=stateSchema.extend({continuation:z.object({working:z.boolean(),attempt}).optional()});
export type ReviewState=z.infer<typeof reviewState>;
export const startImportRpc=defineRpc({name:"site.import.start",input:brief.extend({task:ticket}),output:z.object({agent:z.string().uuid()})});
export const openImportReviewRpc=defineRpc({name:"site.import.open-review",input:z.object({task:ticket}),output:target});
export const importStateRpc=defineRpc({name:"site.import.state",input:target,output:reviewState});
export const approveImportRpc=defineRpc({name:"site.import.approve",input:target.extend({revision:z.number().int(),skus:z.array(sku).min(1).max(15)}),
  output:z.object({dispatched:z.boolean()})});
export const resumeImportRpc=defineRpc({name:"site.import.resume",input:target.extend({attempt:attempt.optional()}),output:z.object({dispatched:z.boolean()})});
