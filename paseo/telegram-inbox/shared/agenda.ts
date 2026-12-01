import {defineRpc} from "@getpaseo/plugin";
import {z} from "zod";

const id=z.string().min(1).max(180);
const stamp=z.string();
const manager=z.object({id,name:z.string(),archived:z.boolean()});
const assigned=z.object({id,manager_id:id,manager_name:z.string()});
const event=assigned.extend({title:z.string(),start:stamp,end:stamp,location:z.string(),description:z.string(),etag:z.string(),
  all_day:z.boolean(),recurring:z.boolean(),archived_manager:z.boolean()});
const task=assigned.extend({title:z.string(),due:stamp});
export const stages=["new","qualifying","quoted","negotiating","won","lost"] as const;
export const stageNames={new:"stages.new",qualifying:"stages.qualifying",quoted:"stages.quoted",negotiating:"stages.negotiating",won:"stages.won",lost:"stages.lost"} as const;
const deal=assigned.extend({name:z.string(),stage:z.enum(stages),notes:z.string(),client:z.string(),followup:stamp.nullish(),updated_at:stamp});
const lead=z.object({id,name:z.string(),status:z.string(),revision:z.number().int(),preview:z.string(),assignee:z.string().optional(),
  manager_id:z.string().optional(),manager_name:z.string().optional(),needs_attention:z.boolean().optional(),
  reply:z.object({status:z.string().optional(),reason:z.string().optional(),at:stamp.optional()})});
export const agendaRpc=defineRpc({name:"agenda.read",input:z.object({
  day:z.string().regex(/^\d{4}-\d{2}-\d{2}$/).optional(),days:z.union([z.literal(1),z.literal(7)]),manager:id.optional()}),
  output:z.object({date:z.string(),timezone:z.string(),until:stamp,full:z.boolean(),managers:z.array(manager),events:z.array(event),
    tasks:z.array(task),deals:z.array(deal),leads:z.array(lead),memory_pending:z.number().int().nullable()})});
export type Agenda=z.infer<typeof agendaRpc.output>;
const fullText=z.string().max(8000), short=z.string().max(250);
const write=z.discriminatedUnion("kind",[
  z.object({kind:z.literal("event_save"),data:z.object({manager:id,title:short,start:stamp,end:stamp,location:z.string().max(400),
    description:fullText,resource:id.optional(),etag:z.string().optional(),all_day:z.boolean()})}),
  z.object({kind:z.literal("event_delete"),data:z.object({manager:id,resource:id,etag:z.string()})}),
  z.object({kind:z.literal("task_create"),data:z.object({title:short,manager:id,due:stamp})}),
  z.object({kind:z.literal("task_complete"),data:z.object({id})}),
  z.object({kind:z.literal("deal_save"),data:z.object({id:id.optional(),revision:stamp.optional(),manager:id,name:short,client:short,stage:z.enum(stages),
    notes:fullText,followup:stamp.optional()})}),
  z.object({kind:z.literal("lead_seen"),data:z.object({id,revision:z.number().int()})}),
  z.object({kind:z.literal("lead_handoff"),data:z.object({id,revision:z.number().int(),manager:id,person:z.string().max(180).optional()})}),
  z.object({kind:z.literal("calendar_link"),data:z.object({person:id,manager:z.string().max(180)})}),
  z.object({kind:z.literal("calendar_create"),data:z.object({person:id})})
]);
export type AgendaAction=z.infer<typeof write>;
export const agendaActionRpc=defineRpc({name:"agenda.change",input:z.object({operation:write,request_id:z.string().regex(/^[a-f0-9]{32}$/)}),
  output:z.object({ok:z.boolean()})});
export const agendaChatRpc=defineRpc({name:"agenda.assistant",input:z.object({message:z.string().trim().min(1).max(8000),session:z.string().uuid()}),
  output:z.object({reply:z.string()})});
