import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Pressable, ScrollView, Text, View } from "react-native";
import { useQuery } from "@tanstack/react-query";
import { openExternalUrl, useRpc } from "@getpaseo/plugin/client";
import { Icon } from "@getpaseo/plugin/client/ui";
import { productsRpc, type SiteProduct } from "../shared/products";
import { Box, Button, Copy, Field, Row, useColors } from "./controls";
import { useOfficeI18n } from "./i18n";

function ProductRow({ item, price, compact, open }: {
  item: SiteProduct;
  price: string;
  compact: boolean;
  open: (url: string) => void;
}) {
  const { tr } = useOfficeI18n();
  const colors = useColors();
  const label = { name: item.name, sku: item.sku };
  const priceLabel = <Text style={{ color: item.price === null ? colors.foregroundMuted : colors.foreground,
    fontSize: 14, fontWeight: "600" }}>{price}</Text>;
  return <View style={{ flexDirection: "row", alignItems: "center", gap: 10, paddingVertical: 8,
    paddingHorizontal: 10, borderBottomWidth: 1, borderColor: colors.border }}>
    <View style={{ flex: 1, minWidth: 0, gap: 3 }}>
      <Pressable accessibilityRole="link" accessibilityLabel={tr("products.open", label)}
        onPress={() => open(item.url)} style={({ pressed }) => ({ flexDirection: "row", alignItems: "center",
          alignSelf: "flex-start", maxWidth: "100%", gap: 5, opacity: pressed ? 0.7 : 1 })}>
        <Text style={{ flexShrink: 1, color: colors.foreground, fontSize: 15, fontWeight: "600",
          textDecorationLine: "underline" }}>{item.name}</Text>
        <Icon name="ExternalLink" size={14} color={colors.foregroundMuted} />
      </Pressable>
      <Copy muted>{[item.sku, item.category, item.brand].filter(Boolean).join(" · ")}</Copy>
      {compact && priceLabel}
    </View>
    {!compact && priceLabel}
    <Pressable accessibilityRole="link" accessibilityLabel={tr("products.edit", label)}
      onPress={() => open(item.admin_url)} style={({ pressed }) => ({ width: 44, height: 44, borderRadius: 7,
        alignItems: "center", justifyContent: "center", backgroundColor: pressed ? colors.surface2 : colors.surface1 })}>
      <Icon name="Pencil" size={18} color={colors.foreground} />
    </Pressable>
  </View>;
}

export function Products({ scope, compact }: { scope: string; compact: boolean }) {
  const { tr, locale, when } = useOfficeI18n();
  const colors = useColors();
  const read = useRpc(productsRpc);
  const [text, setText] = useState("");
  const [params, setParams] = useState({ query: "", page: 1 });
  const [linkFailed, setLinkFailed] = useState(false);
  const term = text.trim();
  useEffect(() => {
    if (term === params.query) return;
    const timer = setTimeout(() => setParams({ query: term, page: 1 }), 220);
    return () => clearTimeout(timer);
  }, [term, params.query]);
  const list = useQuery({
    queryKey: [scope, "site-products", params.query, params.page],
    queryFn: () => read(params),
    staleTime: 30000,
    refetchInterval: 60000,
    retry: false,
  });
  const money = useMemo(() => new Intl.NumberFormat(locale, {
    style: "currency", currency: "RUB", minimumFractionDigits: 0, maximumFractionDigits: 2,
  }), [locale]);

  function open(url: string) {
    setLinkFailed(false);
    void openExternalUrl(url).catch(() => setLinkFailed(true));
  }

  const data = list.data;
  let content: ReactNode;
  if (list.isError) {
    content = <Box><Copy>{tr("products.loadFailed")}</Copy>
      <Row><Button title={tr("common.retry")} onPress={() => void list.refetch()} /></Row></Box>;
  } else if (!data || term !== params.query) {
    content = <Copy muted>{tr("common.loading")}</Copy>;
  } else if (data.status === "unconfigured" || data.status === "unavailable") {
    content = <Box><Copy>{tr(data.status === "unconfigured" ? "products.unconfigured" : "products.unavailable")}</Copy>
      <Row><Button title={tr("common.refresh")} onPress={() => void list.refetch()} /></Row></Box>;
  } else {
    content = <>
      <Copy muted>{tr(params.query ? "products.matches" : "products.published", { total: data.total })}</Copy>
      {data.status === "stale" && <Copy>{tr("products.stale", { date: when(data.verified_at || "") })}</Copy>}
      {data.total === 0 ? <Copy>{tr(params.query ? "products.noMatches" : "products.empty")}</Copy> :
        <ScrollView key={params.query + ":" + data.page} testID="site-products-list" keyboardShouldPersistTaps="handled"
          style={{ flex: 1, minHeight: 0, borderTopWidth: 1, borderColor: colors.border }}>
          {data.products.map(item => <ProductRow key={item.pk} item={item} compact={compact} open={open}
            price={item.price === null ? tr("products.noPrice") : money.format(Number(item.price))} />)}
        </ScrollView>}
      {data.pages > 1 && <Row>
        <Button title={tr("products.previous")} disabled={data.page <= 1} onPress={() => setParams({ ...params, page: data.page - 1 })} />
        <Copy>{tr("products.page", { page: data.page, pages: data.pages })}</Copy>
        <Button title={tr("products.next")} disabled={data.page >= data.pages} onPress={() => setParams({ ...params, page: data.page + 1 })} />
      </Row>}
    </>;
  }
  return <View style={{ flex: 1, minHeight: 0, gap: 8 }}>
    <Field label={tr("products.search")} value={text} change={value => setText(value.slice(0, 160))} />
    {linkFailed && <Copy>{tr("products.linkFailed")}</Copy>}
    {content}
  </View>;
}
