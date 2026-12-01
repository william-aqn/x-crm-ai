import {defineRpc} from "@getpaseo/plugin";
import {z} from "zod";

const binding=z.object({port:z.number().int().min(17443).max(17447),revision:z.number().int().nonnegative(),
  label:z.string().max(80),server_id:z.string().max(128),public_key:z.string().max(44),enabled:z.boolean()});
const row=binding.extend({ready:z.boolean(),connections:z.number().int().nonnegative().nullable()});
const settings=z.object({domain:z.string(),synchronized:z.boolean(),slots:z.array(row).length(5)});
export type RelaySlot=z.infer<typeof row>;
export const relayRpc=defineRpc({name:"relay.settings",input:z.object({}),output:settings});
export const saveRelayRpc=defineRpc({name:"relay.save",input:binding,output:settings});
export const stationRelayRpc=defineRpc({name:"relay.station",input:z.object({}),output:z.object({
  server_id:z.string(),public_key:z.string(),hasPassword:z.boolean(),name:z.string()})});
