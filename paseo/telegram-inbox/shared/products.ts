import {defineRpc} from "@getpaseo/plugin";
import {z} from "zod";

const httpsLink = z.string().url().startsWith("https://");
const product = z.object({
  pk: z.number().int().positive(),
  name: z.string(),
  sku: z.string(),
  category: z.string(),
  brand: z.string(),
  price: z.string().regex(/^\d+(?:\.\d{1,2})?$/).nullable(),
  url: httpsLink,
  admin_url: httpsLink,
});

export type SiteProduct = z.infer<typeof product>;
export const productsRpc = defineRpc({
  name: "site.products",
  input: z.object({query: z.string().max(160), page: z.number().int().min(1).max(5000)}),
  output: z.object({
    status: z.enum(["ready","stale","unconfigured","unavailable"]),
    verified_at: z.string().nullable(),
    products: z.array(product),
    total: z.number().int().nonnegative(),
    page: z.number().int().positive(),
    pages: z.number().int().nonnegative(),
  }),
});
