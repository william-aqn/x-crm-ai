import {defineRpc} from "@getpaseo/plugin";
import {z} from "zod";

const attempt=z.object({id:z.string(),phase:z.string(),issue:z.string()});
const view=z.object({
  revision:z.string(),here:z.boolean(),configured:z.boolean(),online:z.boolean(),guest:z.boolean(),
  service:z.enum(["idle","building","ready","error"]),saved:z.boolean(),connected:z.boolean(),
  chats:z.array(z.string()),attempt:attempt.nullable(),qr:z.string().optional()
});
export type MaxView=z.infer<typeof view>;
const ticket=z.string().regex(/^[a-f0-9]{32}$/);
const revision=z.string().regex(/^(none|[a-f0-9]{32})$/);
const action=z.discriminatedUnion("action",[
  z.object({action:z.literal("status")}),
  z.object({action:z.literal("prepare")}),
  z.object({action:z.literal("start"),revision,chats:z.array(z.string().regex(/^-?[1-9][0-9]{0,18}$/)).max(256)}),
  z.object({action:z.literal("challenge"),attempt:ticket}),
  z.object({action:z.literal("password"),attempt:ticket,value:z.string().min(1).max(256)}),
  z.object({action:z.literal("cancel"),attempt:ticket}),
  z.object({action:z.literal("attach"),revision}),
  z.object({action:z.literal("disconnect"),revision})
]);
export const localMaxRpc=defineRpc({name:"max.local",input:action,output:view});
