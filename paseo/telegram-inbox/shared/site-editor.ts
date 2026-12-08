import {defineRpc} from "@getpaseo/plugin";
import {z} from "zod";

const empty = z.object({}).strict();
export const editorId = z.string().regex(/^[a-f0-9]{32}$/);
export const commitId = z.string().regex(/^[a-f0-9]{40}$/);
const digest = z.string().regex(/^[a-f0-9]{64}$/);
const archive = z.object({stamp:z.string().regex(/^\d{8}T\d{6}Z$/),version:digest});
export const backupRef = archive.extend({scope:digest});
export type BackupRef = z.infer<typeof backupRef>;
export const backupList = z.object({scope:digest.or(z.literal("")),latestStamp:archive.shape.stamp.or(z.literal("")),backups:z.array(archive)});
export const editorStages = z.enum(["preparing","preview","testing","tested","failed",
  "pushing","pushed","dispatching","submitted","uncertain","deployed","deployFailed","closing"]);
const count = z.number().int().nonnegative();
const transfer = z.object({
  phase:z.enum(["gitWaiting","gitCounting","gitCompressing","gitReceiving","gitResolving","gitCheckout","gitCached",
    "backupWaiting","backupDatabase","backupMedia","backupData"]),
  done:count,total:z.number().int().positive().optional(),bytes:count.optional(),
  bytesPerSecond:z.number().positive().optional(),etaSeconds:count.optional(),elapsedSeconds:count,
});
export type TransferProgress = z.infer<typeof transfer>;
export const editorJob = z.object({
  id: editorId, agent: z.string().uuid().optional(),
  base: z.string(), sha: z.string(), stage: editorStages, step: z.string(),
  issue: z.string(), tests: z.string(), changes: z.string(), url: z.string(), backup: z.boolean(), backupStamp:z.string().default(""),
  created: z.number(), screenshots:z.array(z.string()), page:z.string(),
  receivedBytes:count.optional(),transfer:transfer.optional(),canRetry:z.boolean().optional(),
  retry:z.object({attempt:count,at:count,reason:z.enum(["network","integrity"])}).optional(),
});
export type EditorJob = z.infer<typeof editorJob>;
const jobKey = z.object({id: editorId});
export const diagnoseEditorRpc = defineRpc({name:"site.editor.diagnose",
  input:z.object({id:editorId.optional(),requestId:editorId,language:z.enum(["ru","en"])}).strict(),
  output:z.object({agent:z.string().uuid()})});
export const editorJobsRpc = defineRpc({name:"site.editor.jobs",input:empty,output:z.array(editorJob)});
export const backupListRpc = defineRpc({name:"site.editor.backups",input:empty,output:backupList});
const restoreInput = jobKey.extend({backup:backupRef.optional()});
export const startEditorRpc = defineRpc({name:"site.editor.start",input:restoreInput.extend({language:z.string().max(25)}),output:editorJob});
export const restoreBackupRpc = defineRpc({name:"site.editor.restore",input:restoreInput,output:editorJob});
export const retryEditorRpc = defineRpc({name:"site.editor.retry",input:jobKey,output:editorJob});
export const testEditorRpc = defineRpc({name:"site.editor.test",input:jobKey,output:editorJob});
export const openPreviewRpc = defineRpc({name:"site.editor.preview",input:jobKey,output:z.object({url:z.string().regex(/^http:\/\/127\.0\.0\.1:\d+$/)})});
export const diffEditorRpc = defineRpc({name:"site.editor.diff",input:jobKey.extend({sha:commitId}),
  output:z.object({diff:z.string(),truncated:z.boolean()})});
export const publishEditorRpc = defineRpc({name:"site.editor.publish",input:jobKey.extend({sha:commitId}),output:editorJob});
export const closeEditorRpc = defineRpc({name:"site.editor.close",input:jobKey,output:z.object({ok:z.boolean()})});
