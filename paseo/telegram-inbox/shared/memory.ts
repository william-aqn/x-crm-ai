import {defineRpc} from "@getpaseo/plugin";
import {z} from "zod";

const client=z.string().min(1).max(160);
const project=z.string().regex(/^[a-f0-9]{32}$/);
const source=z.object({source:z.string(),title:z.string(),page:z.number().int(),date:z.string(),fact:z.string(),excerpt:z.string()});
const summary=z.object({id:project,name:z.string(),summary:z.string(),updated:z.string(),stale:z.boolean(),sources:z.array(source)});
export type Evidence=z.infer<typeof source>;
export type ObjectSummary=z.infer<typeof summary>;
const archiveRow=z.object({source:z.string(),title:z.string(),site:z.string(),buyer:z.string(),reason:z.string(),project:z.string(),sections:z.array(project).default([])});
export const archiveRpc=defineRpc({name:"clients.archive",input:z.object({}),output:z.object({
  updated:z.string(),documents:z.array(archiveRow),
  projects:z.array(z.object({id:project,name:z.string(),client:z.string(),customer:z.string(),own_buyer:z.boolean().optional()})),
})});
export const archiveSummaryRpc=defineRpc({name:"clients.archive-summary",input:z.object({project}),
  output:summary.extend({bindings:z.array(z.object({source:z.string(),site:z.string(),buyer:z.string(),
    direction:z.enum(["sale","purchase","internal","other","unknown"]).optional()}))})});
export const evidenceRpc=defineRpc({name:"clients.evidence",input:z.object({client,dialog:z.string().max(160).optional()}),
  output:z.object({sources:z.array(source),projects:z.array(summary)})});
export const clientFilesRpc=defineRpc({name:"clients.files",
  input:z.object({client:z.string().max(160),project:project.optional(),dialog:z.string().max(160).optional()}),
  output:z.object({files:z.array(z.object({key:z.string(),name:z.string(),size:z.number().int().positive(),url:z.string().url()})),
    mentions:z.array(z.object({name:z.string(),reason:z.enum(["missing","ambiguous","shared"])}))})});
export const memoryQueryRpc=defineRpc({name:"clients.project-query",
  input:z.object({client:z.string().max(160),project,query:z.string().trim().min(1).max(600),mode:z.enum(["recall","reflect"]),from:z.string().max(10),to:z.string().max(10)}),
  output:z.object({text:z.string(),sources:z.array(source)})});
export const projectRpc=defineRpc({name:"clients.project",
  input:z.object({client,name:z.string().trim().min(1).max(140),source:z.string().regex(/^[a-f0-9]{64}$/)}),output:z.object({id:project})});
export const projectLinkRpc=defineRpc({name:"clients.link-project",
  input:z.object({client,project:z.union([project,z.literal("")]),dialog:z.string().min(1).max(160),revision:z.number().int().nonnegative()}),
  output:z.object({ok:z.boolean()})});
