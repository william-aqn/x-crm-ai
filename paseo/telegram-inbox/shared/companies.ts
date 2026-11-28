import {defineRpc} from "@getpaseo/plugin";
import {z} from "zod";

const company=z.object({
  name:z.string().trim().min(1).max(160),
  inn:z.string().regex(/^(?:\d{10}|\d{12})?$/),
  aliases:z.array(z.string().trim().min(1).max(160)).max(24),
});
const settings=z.object({revision:z.number().int().nonnegative(),companies:z.array(company).max(64)});
export type Companies=z.infer<typeof settings>;
export const companiesRpc=defineRpc({name:"settings.companies",input:z.object({}),output:settings});
export const saveCompaniesRpc=defineRpc({name:"settings.save-companies",input:settings,output:settings});
