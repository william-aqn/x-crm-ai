import { useRef, useState } from "react";
import { Pressable, Text, View } from "react-native";
import { useMutation } from "@tanstack/react-query";
import { useRpc } from "@getpaseo/plugin/client";
import { Icon } from "@getpaseo/plugin/client/ui";
import { editProductRpc, type ProductChanges, type SiteProduct } from "../shared/products";
import { Button, Copy, Field, Row, useColors } from "./controls";
import { useOfficeI18n } from "./i18n";

export function Check({ title, label, checked, onPress, disabled = false }: {
  title: string; label?: string; checked: boolean; onPress: () => void; disabled?: boolean;
}) {
  const c = useColors();
  return <Pressable accessibilityRole="checkbox" accessibilityLabel={label || title}
    aria-checked={checked} accessibilityState={{ checked, disabled }} disabled={disabled} onPress={onPress}
    style={{ flexDirection: "row", minHeight: 40, alignItems: "center", gap: 7, opacity: disabled ? 0.6 : 1 }}>
    <View style={{ width: 20, height: 20, borderWidth: 1, borderRadius: 4, alignItems: "center",
      justifyContent: "center", borderColor: checked ? c.accent : c.foregroundMuted,
      backgroundColor: checked ? c.accent : c.surface1 }}>
      {checked && <Icon name="Check" size={15} color={c.accentForeground} />}
    </View>
    <Text style={{ color: c.foreground, fontSize: 13 }}>{title}</Text>
  </Pressable>;
}

function priceValue(input: string): string | null | undefined {
  const text = input.trim().replace(/[\s\u00a0\u202f]/g, "").replace(",", ".");
  if (!text) return null;
  if (!/^[0-9]{1,10}(?:\.[0-9]{1,2})?$/.test(text)) return undefined;
  const [whole, fraction = ""] = text.split(".");
  return whole.replace(/^0+(?=\d)/, "") + "." + fraction.padEnd(2, "0");
}

type Draft = { name: string; price: string; original: SiteProduct };

export function QuickEdit({ product, site, refresh, saved }: {
  product: SiteProduct; site: string; refresh: () => void; saved: (name: string) => void;
}) {
  const { tr, statusText } = useOfficeI18n();
  const edit = useRpc(editProductRpc);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [message, setMessage] = useState("");
  const inFlight = useRef(false);
  const retry = useRef({ signature: "", id: "" });
  const mutation = useMutation({ mutationFn: edit, retry: false });

  async function submit(base: SiteProduct, fields: ProductChanges) {
    if (!base.version || inFlight.current) return;
    inFlight.current = true;
    setMessage("");
    const signature = JSON.stringify([site, base.pk, base.version, fields]);
    if (retry.current.signature !== signature) {
      retry.current = { signature, id: Array.from({ length: 32 }, () => Math.floor(Math.random() * 16).toString(16)).join("") };
    }
    try {
      const { status } = await mutation.mutateAsync({ pk: base.pk, site, version: base.version,
        request_id: retry.current.id, fields });
      if (status === "saved") {
        retry.current = { signature: "", id: "" };
        setDraft(null);
        saved(fields.name ?? base.name);
      } else {
        setMessage(tr(({ conflict: "products.conflict", missing: "products.missing", disabled: "products.disabled",
          invalid: "products.invalid", unconfirmed: "products.unconfirmed" } as const)[status]));
      }
      refresh();
    } catch (error) {
      const text = error instanceof Error ? error.message : "";
      setMessage(text.includes("XCRM:role_denied") ? statusText(text) : tr("products.unconfirmed"));
      refresh();
    } finally {
      inFlight.current = false;
    }
  }
  const price = draft ? priceValue(draft.price) : null;
  const changes: ProductChanges = {};
  if (draft) {
    if (draft.name.trim() !== draft.original.name) changes.name = draft.name.trim();
    if (price !== undefined && price !== draft.original.price) changes.price = price;
  }
  const busy = mutation.isPending;
  return <View style={{ gap: 4 }}>
    <Row>
      <Check title={tr(product.is_published ? "products.visible" : "products.hidden")}
        label={tr("products.toggle", { name: product.name })} checked={product.is_published} disabled={busy || !!draft}
        onPress={() => void submit(product, { is_published: !product.is_published })} />
      {!draft && <Button title={tr("products.quickEdit")} disabled={busy} onPress={() => {
        setMessage(""); setDraft({ name: product.name, price: product.price ?? "", original: product });
      }} />}
    </Row>
    {draft && <View style={{ gap: 4 }}>
      <Copy muted>{tr("products.name")}</Copy>
      <Field label={tr("products.name")} value={draft.name} change={name => { if (!busy) setDraft({ ...draft, name: name.slice(0, 200) }); }} />
      <Copy muted>{tr("products.price")}</Copy>
      <Field label={tr("products.price")} value={draft.price} keyboardType="decimal-pad"
        change={value => { if (!busy) setDraft({ ...draft, price: value.slice(0, 20) }); }} />
      {price === undefined && <Copy>{tr("products.badPrice")}</Copy>}
      <Row><Button primary title={tr("common.save")}
        disabled={busy || !draft.name.trim() || price === undefined || !Object.keys(changes).length}
        onPress={() => void submit(draft.original, changes)} />
        <Button title={tr("common.cancel")} disabled={busy} onPress={() => { setDraft(null); setMessage(""); }} /></Row>
    </View>}
    {busy && <Copy muted>{tr("products.saving")}</Copy>}
    {!!message && <Copy>{message}</Copy>}
  </View>;
}
