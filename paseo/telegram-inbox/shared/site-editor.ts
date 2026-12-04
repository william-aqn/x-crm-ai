import {defineRpc} from "@getpaseo/plugin";
import {z} from "zod";

const empty = z.object({}).strict();
export const editorId = z.string().regex(/^[a-f0-9]{32}$/);
export const commitId = z.string().regex(/^[a-f0-9]{40}$/);
export const editorStages = z.enum(["preparing","preview","testing","tested","failed",
  "pushing","pushed","dispatching","submitted","uncertain","deployed","deployFailed","closing"]);
export const editorJob = z.object({
  id: editorId, agent: z.string().uuid().optional(),
  base: z.string(), sha: z.string(), stage: editorStages, step: z.string(),
  issue: z.string(), tests: z.string(), changes: z.string(), url: z.string(), backup: z.boolean(), backupStamp:z.string().default(""),
  created: z.number(), screenshots:z.array(z.string()), page:z.string(),
  receivedBytes:z.number().int().nonnegative().optional(),canRetry:z.boolean().optional(),
});
export type EditorJob = z.infer<typeof editorJob>;
const jobKey = z.object({id: editorId});
export const editorJobsRpc = defineRpc({name:"site.editor.jobs",input:empty,output:z.array(editorJob)});
export const startEditorRpc = defineRpc({name:"site.editor.start",input:jobKey.extend({language:z.string().max(25)}),output:editorJob});
export const retryEditorRpc = defineRpc({name:"site.editor.retry",input:jobKey,output:editorJob});
export const testEditorRpc = defineRpc({name:"site.editor.test",input:jobKey,output:editorJob});
export const openPreviewRpc = defineRpc({name:"site.editor.preview",input:jobKey,output:z.object({url:z.string().regex(/^http:\/\/127\.0\.0\.1:\d+$/)})});
export const diffEditorRpc = defineRpc({name:"site.editor.diff",input:jobKey.extend({sha:commitId}),
  output:z.object({diff:z.string(),truncated:z.boolean()})});
export const publishEditorRpc = defineRpc({name:"site.editor.publish",input:jobKey.extend({sha:commitId}),output:editorJob});
export const closeEditorRpc = defineRpc({name:"site.editor.close",input:jobKey,output:z.object({ok:z.boolean()})});
