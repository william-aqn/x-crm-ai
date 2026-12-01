import {defineRpc} from "@getpaseo/plugin";
import {z} from "zod";

export const audioMode = z.enum(["local", "attachment"]);
export const audioSettings = defineRpc({
  name: "audio.settings",
  input: z.discriminatedUnion("action", [
    z.object({action:z.enum(["read", "pair", "revoke"])}),
    z.object({action:z.literal("mode"), mode:audioMode}),
  ]),
  output: z.object({mode:audioMode, paired:z.boolean(), url:z.string().optional()}),
});
