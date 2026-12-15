import { defineRpc } from "@getpaseo/plugin";
import { z } from "zod";

export const roles = ["integrator", "director", "sales", "accounting", "design"] as const;
export const role = z.enum(roles);
export type Role = z.infer<typeof role>;
export const labels = {
  integrator: "roles.integrator", director: "roles.director", sales: "roles.sales", accounting: "roles.accounting", design: "roles.design",
} as const satisfies Record<Role,string>;
export const kinds = ["sales_check", "invoice_sample", "drawing_pdf"] as const;
export type Kind = typeof kinds[number];
export const kindName = { sales_check: "jobs.stationCheck", invoice_sample: "jobs.sampleInvoice", drawing_pdf: "jobs.drawingPdf" } as const satisfies Record<Kind,string>;
const kind = z.enum(kinds);
const id = z.string().max(160);
const empty = z.object({}).strict();
const waitingReason=z.enum(["new","operator_request"]);
const channel=z.string().regex(/^[a-z][a-z0-9_-]{0,40}$/).default("telegram");
export const person = z.object({id, name:z.string(), role, agenda_manager:z.string().optional()});
export const device = z.object({id, person:id, name:z.string(), profile:role, online:z.boolean(), last_seen:z.number().nullable().optional(), capabilities:z.array(kind), verified:z.array(kind)});
export const job = z.object({id,device:id,dialog:id,kind,status:z.enum(["queued","running","ready","failed"]),test:z.boolean(),created_at:z.string(),error:z.string()});
export const state = z.object({person,device_id:id,calendars:z.array(z.object({id,name:z.string(),archived:z.boolean()})).default([]),devices:z.array(device),people:z.array(person),jobs:z.array(job)});
export type State = z.infer<typeof state>;
export const dialog = z.object({id,name:z.string(),channel,mode:z.enum(["auto","operator"]),revision:z.number().int(),updated_at:z.string(),
  needs_attention:z.boolean(),unread:z.boolean().default(false),writable:z.boolean(),preview:z.string(),operator:z.string(),assignee:z.string(),client:z.string(),project:z.string().default(""),drawing:z.boolean()});
const attachmentId=z.string().regex(/^[a-f0-9]{32}$/);
const receivedMedia=z.object({id:attachmentId,name:z.string(),kind:z.enum(["image","file"]),size:z.number().int().nonnegative().nullable(),
  state:z.enum(["fetching","received","oversize","unavailable"]),thumbnail:z.tuple([z.number().positive(),z.number().positive()]).optional()});
export type ReceivedMedia=z.infer<typeof receivedMedia>;
const message = z.object({seq:z.number(),role:z.enum(["user","operator","assistant"]),text:z.string(),at:z.string(),
  author:z.string().optional(),department:role.optional(),job:id.optional(),incoming_file:z.string().optional(),
  media:z.array(receivedMedia).optional(),media_missing:z.boolean().optional(),
  attachment:z.object({id:attachmentId,name:z.string(),size:z.number().int().positive()}).optional()});
export type DialogMessage=z.infer<typeof message>;
const version = z.object({id,job:id,name:z.string(),number:z.number().int().positive(),at:z.string(),
  state:z.enum(["receiving","pending","ready"]),drawing:z.boolean()});
export const workspaceFilesRpc=defineRpc({name:"workspace.files",input:z.object({workspace:z.string().min(1).max(2048),dialog:id.optional()}),
  output:z.object({linked:z.boolean(),name:z.string(),files:z.array(version)})});
export type FileVersion = z.infer<typeof version>;
export const detail = dialog.extend({
  send_blocked:z.boolean().default(false),
  reply_limits:z.record(z.string(),z.object({text:z.number().int().positive(),caption:z.number().int().positive()})).optional(),
  messages:z.array(message),has_more:z.boolean(),files:z.array(version).default([]),
  memory_stage:z.enum(["collecting","indexing","searchable"]).optional(),
  temporary_access:z.boolean().default(false),waiting:waitingReason.nullable().default(null),
  delivery:z.object({status:z.string(),at:z.string(),revision:z.number(),mine:z.boolean().default(false)}).nullable()});
export const card = z.object({id,name:z.string(),summary:z.string(),sources:z.number(),last:z.string(),has_projects:z.boolean().default(false),
  kind:z.enum(["customer","prospect","alias"]).default("customer")});
const config = z.object({origin:z.string().max(260),name:z.string().trim().min(1).max(80),profile:role});
const pairing = z.object({url:z.string(),code:z.string()});
export const localRpc = defineRpc({name:"station.settings",input:empty,output:config.extend({active:z.boolean(),login:z.enum(["owner","invite"])})});
export const statusRpc = defineRpc({name:"station.status",input:empty,output:z.object({
  name:z.string(),origin:z.string(),state:state.nullable(),pair:pairing.nullable(),message:z.string(),fileIssue:z.string().default(""),codex:z.boolean(),cad:z.boolean()})});
const cpuPercent = z.number().min(0).max(100).nullable();
const containerResource = z.object({
  name:z.string().min(1), state:z.enum(["created","running","paused","restarting","removing","exited","dead","unknown"]),
  cpu_percent:cpuPercent, memory_used:z.number().int().nonnegative().nullable(),
  writable_bytes:z.number().int().nonnegative().nullable(),
});
export type ContainerResource = z.infer<typeof containerResource>;
export const resourceRpc = defineRpc({name:"server.resources",input:empty,output:z.object({
  measured_at:z.string().datetime({offset:true}),disk_free:z.number().nonnegative(),disk_total:z.number().positive(),
  memory_total:z.number().positive(),memory_used:z.number().nonnegative(),cpu_count:z.number().int().positive(),
  cpu_percent:cpuPercent,containers:z.array(containerResource).nullish()})});
export const setupRpc = defineRpc({name:"station.connect",input:config.extend({invite:z.string().max(80).optional()}),output:z.object({ok:z.boolean()})});
export const listRpc = defineRpc({name:"dialogs.list",input:empty,output:z.array(dialog)});
export const waitingRpc=defineRpc({name:"dialogs.waiting",input:z.object({countOnly:z.boolean()}),
  output:z.object({enabled:z.boolean(),count:z.number().int().nonnegative(),rows:z.array(z.object({
    id,name:z.string(),channel,reason:waitingReason,since:z.string(),qualified:z.boolean().optional(),through:z.number().int().nonnegative().optional()
  }))})});
const shortcut = z.object({id,name:z.string(),channel});
const shortcuts = z.object({pinned:z.array(shortcut),recent:z.array(shortcut).max(5)});
const windowId = z.string().regex(/^[a-f0-9]{32}$/);
export const beginAttachmentRpc=defineRpc({name:"dialogs.attachment.begin",input:z.object({dialog:id,window:windowId}),
  output:z.object({id:windowId,origin:z.string().url(),token:z.string().regex(/^[A-Za-z0-9_-]{43}$/)})});
const draftRef=z.object({dialog:id,id:windowId});
export const attachmentStatusRpc=defineRpc({name:"dialogs.attachment.status",input:draftRef,
  output:z.object({state:z.string(),name:z.string(),size:z.number().int().nonnegative()})});
export const discardAttachmentRpc=defineRpc({name:"dialogs.attachment.discard",input:draftRef,output:z.object({ok:z.boolean()})});
export const recallDialogRpc=defineRpc({name:"dialogs.recall",input:z.object({dialog:id,query:z.string().min(1).max(600)}),
  output:z.object({messages:z.array(message)})});
export const draftReplyRpc=defineRpc({name:"dialogs.draft-reply",
  input:z.object({dialog:id,window:windowId,revision:z.number().int().nonnegative()}),
  output:z.object({text:z.string().max(3800)})});
export const shortcutsRpc = defineRpc({name:"dialogs.shortcuts",input:empty,output:shortcuts});
export const pinRpc = defineRpc({name:"dialogs.pin",input:z.object({dialog:id,person:id,pinned:z.boolean()}),output:shortcuts});
export const windowRpc = defineRpc({name:"dialogs.window",input:z.object({dialog:id,person:id,device:id,window:windowId,
  operation:z.enum(["enter","claim","view","open","renew","close"])}),output:z.object({status:z.enum(["active","readonly","expired","closed","taken","handled"]),
  revision:z.number().int(),operator:id})});
export const unreadRpc = defineRpc({name:"dialogs.unread",input:empty,output:z.object({count:z.number().int().nonnegative()})});
export const seenRpc = defineRpc({name:"dialogs.mark-read",input:z.object({id,person:id,through:z.number().int().positive(),window:windowId.optional()}),output:z.object({unread:z.boolean()})});
export const clientsRpc = defineRpc({name:"clients.list",input:empty,output:z.array(card)});
export const clientOverviewRpc = defineRpc({name:"clients.overview",input:empty,output:z.object({
  cards:z.array(card),scan:z.object({completed:z.number().int().nonnegative(),total:z.number().int().nonnegative()}).nullable()
})});
export const readRpc = defineRpc({name:"dialogs.read",input:z.object({id,before:z.number().int().positive().optional(),window:windowId.optional()}),output:detail});
const action = z.discriminatedUnion("action",[
  z.object({action:z.literal("dismiss-waiting"),dialog:id,person:id,reason:waitingReason,through:z.number().int().nonnegative()}),
  z.object({action:z.literal("mode"),dialog:id,revision:z.number().int(),mode:z.enum(["auto","operator"]),window:windowId.optional()}),
  z.object({action:z.literal("reply"),dialog:id,revision:z.number().int(),text:z.string().max(4096),department:role,job:id.optional(),version:id.optional(),attachment:windowId.optional(),window:windowId.optional()}),
  z.object({action:z.literal("attachment-link"),dialog:id,attachment:attachmentId,window:windowId.optional(),preview:z.boolean().optional()}),
  z.object({action:z.literal("assign"),dialog:id,revision:z.number().int(),person:id}),
  z.object({action:z.literal("link-client"),dialog:id,revision:z.number().int(),client:id}),
  z.object({action:z.literal("invite"),name:z.string().max(100),role,person:id.optional()}),
  z.object({action:z.literal("revoke"),person:id}),
  z.object({action:z.literal("revoke-device"),device:id}),
  z.object({action:z.literal("job"),dialog:id,device:id,kind,request:z.string().regex(/^[a-f0-9]{32}$/).optional()}),
  z.object({action:z.literal("pdf-link"),job:id}),
  z.object({action:z.literal("version-link"),job:id,version:id,format:z.enum(["pdf","dwg"])}),
  z.object({action:z.literal("agent"),job:id}),
  z.object({action:z.literal("order-agent"),dialog:id}),
  z.object({action:z.literal("probe")}),
  z.object({action:z.literal("cancel-login")}),
  z.object({action:z.literal("disconnect")})
]);
export type Action = z.infer<typeof action>;
export const actRpc = defineRpc({name:"office.action",input:action,output:z.object({ok:z.boolean(),status:z.string().optional(),message:z.string().optional(),code:z.string().optional(),url:z.string().optional(),agent:z.string().optional()})});

