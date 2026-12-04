import {defineRpc} from "@getpaseo/plugin";
import {z} from "zod";
import {role} from "./contracts";

const httpsLink = z.string().url().startsWith("https://");
const hash = z.string().regex(/^[0-9a-f]{64}$/);
const price = z.string().regex(/^\d{1,10}(?:\.\d{1,2})?$/).nullable();
export const publications = ["all", "published", "unpublished"] as const;
const publication = z.enum(publications);
export type Publication = z.infer<typeof publication>;
const product = z.object({
  pk: z.number().int().positive(),
  name: z.string(),
  sku: z.string(),
  category: z.string(),
  brand: z.string(),
  price,
  is_published: z.boolean().default(true),
  thumbnail: httpsLink.nullable().default(null),
  version: hash.nullable().default(null),
  url: httpsLink.nullable(),
  admin_url: httpsLink,
});

export type SiteProduct = z.infer<typeof product>;
const categorySlug = z.string().min(1).max(200);
const section = z.object({slug: categorySlug, name: z.string(), count: z.number().int().positive()});
export const productsRpc = defineRpc({
  name: "site.products",
  input: z.object({query: z.string().max(160), page: z.number().int().min(1).max(5000), publication: publication.optional(),
    group_by: z.literal("category").optional(), category: categorySlug.optional()}),
  output: z.object({
    status: z.enum(["ready","stale","unconfigured","unavailable"]),
    verified_at: z.string().nullable(),
    products: z.array(product),
    total: z.number().int().nonnegative(),
    page: z.number().int().positive(),
    pages: z.number().int().nonnegative(),
    publication: publication.default("published"),
    sections: z.array(section).optional(),
    category: categorySlug.optional(),
    can_edit: z.boolean().default(false),
    site: hash.nullable().default(null),
  }),
});

const changes = z.object({
  name: z.string().trim().min(1).max(200).optional(),
  price: price.optional(),
  is_published: z.boolean().optional(),
}).strict();
export type ProductChanges = z.infer<typeof changes>;
export const editProductRpc = defineRpc({
  name: "site.product.edit",
  input: z.object({pk: z.number().int().positive(), site: hash, version: hash,
    request_id: z.string().regex(/^[0-9a-f]{32}$/), fields: changes}),
  output: z.object({status: z.enum(["saved", "conflict", "disabled", "missing", "invalid", "unconfirmed"])}),
});

const access = z.object({roles: z.array(role), revision: z.number().int().nonnegative(),
  writes_enabled: z.boolean(), writer_configured: z.boolean()});
export const productAccessRpc = defineRpc({name: "site.product.access", input: z.object({}), output: access});
export const saveProductAccessRpc = defineRpc({
  name: "site.product.access.save",
  input: access.pick({roles: true, revision: true}).extend({
    writes_enabled: z.boolean().optional(), previous_writes: z.boolean().optional(),
  }), output: access,
});
