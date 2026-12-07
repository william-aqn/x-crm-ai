import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Image, Modal, Pressable, StyleSheet, Text, useWindowDimensions, View } from "react-native";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { openExternalUrl, useRpc } from "@getpaseo/plugin/client";
import { Icon, ScrollView } from "@getpaseo/plugin/client/ui";
import { productsRpc, publications, type Publication, type SiteProduct } from "../shared/products";
import { QuickEdit } from "./product-edit";
import { ImportForm } from "./product-import";
import { SiteEditor } from "./site-editor";
import { Box, Button, Copy, Field, Row, useColors } from "./controls";
import { useOfficeI18n } from "./i18n";

const filters = { all: "products.allStatuses", published: "products.publishedFilter", unpublished: "products.unpublished" } as const;

function PublicationFilter({value, choose}: {value: Publication; choose: (value: Publication) => void}) {
  const {tr} = useOfficeI18n();
  const colors = useColors(), trigger = useRef<View>(null);
  const {width, height} = useWindowDimensions();
  const [anchor, setAnchor] = useState<{x:number; bottom:number} | null>(null);
  const menuWidth = Math.min(216, width - 16);
  return <>
    <Button title={tr(filters[value])} buttonRef={trigger} expanded={!!anchor} onPress={() =>
      trigger.current?.measureInWindow((x,y,_w,h) => setAnchor({x, bottom:y+h}))}/>
    {anchor && <Modal transparent visible accessibilityLabel={tr("products.publicationStatus")} onRequestClose={() => setAnchor(null)}>
      <View style={{flex:1}}>
        <Pressable accessible={false} focusable={false} style={StyleSheet.absoluteFill} onPress={() => setAnchor(null)}/>
        <View accessibilityRole="menu" accessibilityLabel={tr("products.publicationStatus")} style={{
          position:"absolute", left:Math.max(8, Math.min(anchor.x, width-menuWidth-8)), top:Math.max(8, Math.min(anchor.bottom+4, height-150)),
          width:menuWidth, padding:4, borderWidth:1, borderColor:colors.border, borderRadius:8, backgroundColor:colors.surface0,
        }}>
          {publications.map(option => <Pressable key={option} accessibilityRole="menuitem" accessibilityLabel={tr(filters[option])}
            accessibilityState={{selected:option===value}} onPress={() => {setAnchor(null); choose(option);}}
            style={({pressed}) => ({minHeight:44, paddingHorizontal:10, flexDirection:"row", alignItems:"center", gap:6,
              borderRadius:5, backgroundColor:pressed || option===value ? colors.surface2 : colors.surface0})}>
            <Text style={{flex:1, color:colors.foreground}}>{tr(filters[option])}</Text>
            {option===value && <Icon name="Check" size={16} color={colors.accent}/>}
          </Pressable>)}
        </View>
      </View>
    </Modal>}
  </>;
}

function ProductRow({ item, price, compact, open, site, refresh, saved }: {
  item: SiteProduct;
  price: string;
  compact: boolean;
  open: (url: string) => void;
  site: string | null;
  refresh: () => void;
  saved: (name: string) => void;
}) {
  const { tr } = useOfficeI18n();
  const colors = useColors();
  const label = { name: item.name, sku: item.sku };
  const [failedPhoto, setFailedPhoto] = useState("");
  const priceLabel = <Text style={{ color: item.price === null ? colors.foregroundMuted : colors.foreground,
    fontSize: 14, fontWeight: "600" }}>{price}</Text>;
  const nameStyle = { flexShrink: 1, color: colors.foreground, fontSize: 15, fontWeight: "600" as const };
  return <View style={{ gap: 4, paddingVertical: 8, paddingHorizontal: 10, borderBottomWidth: 1, borderColor: colors.border }}>
    <View style={{ flexDirection: "row", alignItems: "center", gap: 10 }}>
    <View style={{ width: 48, height: 48, borderRadius: 6, overflow: "hidden", backgroundColor: colors.surface1,
      alignItems: "center", justifyContent: "center" }}>
      {item.thumbnail && failedPhoto !== item.thumbnail
        ? <Image source={{ uri: item.thumbnail }} style={{ width: 48, height: 48 }} resizeMode="cover"
            accessible={false} onError={() => setFailedPhoto(item.thumbnail!)} />
        : <Icon name="Image" size={18} color={colors.foregroundMuted} />}
    </View>
    <View style={{ flex: 1, minWidth: 0, gap: 3 }}>
      {item.url ? <Pressable accessibilityRole="link" accessibilityLabel={tr("products.open", label)}
        onPress={() => open(item.url!)} style={({ pressed }) => ({ flexDirection: "row", alignItems: "center",
          alignSelf: "flex-start", maxWidth: "100%", gap: 5, opacity: pressed ? 0.7 : 1 })}>
        <Text style={[nameStyle, { textDecorationLine: "underline" }]}>{item.name}</Text>
        <Icon name="ExternalLink" size={14} color={colors.foregroundMuted} />
      </Pressable> : <Text style={nameStyle}>{item.name}</Text>}
      <Copy muted>{[item.sku, item.category, item.brand].filter(Boolean).join(" · ")}</Copy>
      {compact && priceLabel}
    </View>
    {!compact && priceLabel}
    <Pressable accessibilityRole="link" accessibilityLabel={tr("products.edit", label)}
      onPress={() => open(item.admin_url)} style={({ pressed }) => ({ width: 44, height: 44, borderRadius: 7,
        alignItems: "center", justifyContent: "center", backgroundColor: pressed ? colors.surface2 : colors.surface1 })}>
      <Icon name="Pencil" size={18} color={colors.foreground} />
    </Pressable>
    </View>
    {site && item.version ? <QuickEdit product={item} site={site} refresh={refresh} saved={saved} /> :
      <Copy muted>{tr(item.is_published ? "products.visible" : "products.hidden")}</Copy>}
  </View>;
}

export function Products({ scope, compact, full, openAgent }: { scope: string; compact: boolean; full:boolean; openAgent?:(id:string)=>void }) {
  const { tr, locale, when } = useOfficeI18n();
  const colors = useColors();
  const read = useRpc(productsRpc);
  const [text, setText] = useState("");
  const [adding,setAdding]=useState(false);
  const [params, setParams] = useState<{query: string; page: number; publication: Publication; category?: string | null}>({
    query: "", page: 1, publication: "all",
  });
  const cache = useQueryClient();
  const refresh = () => { void cache.invalidateQueries({ queryKey: [scope, "site-products"] }); };
  const [savedName, setSavedName] = useState("");
  const [linkFailed, setLinkFailed] = useState(false);
  const term = text.trim();
  useEffect(() => {
    if (term === params.query) return;
    const timer = setTimeout(() => setParams(current => ({ ...current, query: term, page: 1, category: undefined })), 220);
    return () => clearTimeout(timer);
  }, [term, params.query]);
  const { query, publication, page } = params;
  const overview = useQuery({
    queryKey: [scope, "site-products", publication, query, "sections"],
    queryFn: () => read({ query, publication, page: 1, group_by: "category" }),
    staleTime: 30000,
    refetchInterval: 60000,
    retry: false,
  });
  const directory = overview.data;
  const sections = directory?.sections;
  const section = params.category === undefined && query && sections?.length === 1
    ? sections[0] : sections?.find(item => item.slug === params.category);
  const needsPage = !!directory && (directory.status === "ready" || directory.status === "stale")
    && (!!section || (!sections && page > 1));
  const details = useQuery({
    queryKey: [scope, "site-products", publication, query, "rows", section?.slug, page],
    queryFn: () => read({ query, publication, page, category: section?.slug }),
    enabled: needsPage,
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

  function chooseCategory(category: string | null) {
    setSavedName("");
    setParams(current => ({ ...current, category, page: 1 }));
  }

  const list = needsPage && !overview.isError ? details : overview;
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
      <Copy muted>{tr(params.query ? "products.matches" : "products.total", { total: data.total })}</Copy>
      {data.status === "stale" && <Copy>{tr("products.stale", { date: when(data.verified_at || "") })}</Copy>}
      {data.total === 0 ? <Copy>{tr(params.query ? "products.noMatches" : "products.empty")}</Copy> : sections && !section ?
        <ScrollView key={publication + ":" + query} testID="site-product-sections" keyboardShouldPersistTaps="handled"
          style={{ flex: 1, minHeight: 0, borderTopWidth: 1, borderColor: colors.border }}>
          {sections.map(item => <Pressable key={item.slug} accessibilityRole="button"
            accessibilityLabel={tr("products.openSection", { name: item.name, count: item.count })}
            onPress={() => chooseCategory(item.slug)}
            style={({ pressed }) => ({ flexDirection: "row", alignItems: "center", gap: 12, minHeight: 52,
              paddingVertical: 9, paddingHorizontal: 10, borderBottomWidth: 1, borderColor: colors.border,
              backgroundColor: pressed ? colors.surface2 : "transparent" })}>
            <Icon name="Folder" size={20} color={colors.foregroundMuted} />
            <Text style={{ flex: 1, color: colors.foreground, fontWeight: "600", fontSize: 15 }}>{item.name}</Text>
            <Text style={{ color: colors.foregroundMuted, fontVariant: ["tabular-nums"] }}>{item.count}</Text>
            <Icon name="ChevronRight" size={16} color={colors.foregroundMuted} />
          </Pressable>)}
        </ScrollView> :
        <ScrollView key={[publication, query, section?.slug, data.page].join(":")} testID="site-products-list" keyboardShouldPersistTaps="handled"
          style={{ flex: 1, minHeight: 0, borderTopWidth: 1, borderColor: colors.border }}>
          {data.products.map(item => <ProductRow key={(data.site ?? "") + item.pk} item={item} compact={compact} open={open}
            site={data.can_edit ? data.site : null} refresh={refresh} saved={setSavedName}
            price={item.price === null ? tr("products.noPrice") : money.format(Number(item.price))} />)}
        </ScrollView>}
      {data.pages > 1 && <Row>
        <Button title={tr("products.previous")} disabled={data.page <= 1} onPress={() => setParams({ ...params, page: data.page - 1 })} />
        <Copy>{tr("products.page", { page: data.page, pages: data.pages })}</Copy>
        <Button title={tr("products.next")} disabled={data.page >= data.pages} onPress={() => setParams({ ...params, page: data.page + 1 })} />
      </Row>}
    </>;
  }
  if(adding)return <ImportForm openAgent={openAgent} close={()=>setAdding(false)}/>;
  return <View style={{ flex: 1, minHeight: 0, gap: 8 }}>
    <Row>
      <View style={{flexGrow:1, flexBasis:compact?"100%":190, minWidth:0}}>
        <Field label={tr("products.search")} value={text} change={value => setText(value.slice(0, 160))} />
      </View>
      <PublicationFilter value={publication} choose={value => {
        if (value !== publication) {setSavedName(""); setParams({publication:value, query:term, page:1});}
      }}/>
      {directory?.can_edit&&<Button title={tr("products.addProduct")} primary onPress={()=>setAdding(true)}/>}
      {full&&<SiteEditor scope={scope} openAgent={openAgent}/>}
    </Row>
    {section && term === query && <Row>
      <Button title={tr("products.allSections")} onPress={() => chooseCategory(null)} />
      <Text style={{ color: colors.foreground, fontSize: 16, fontWeight: "600", flexShrink: 1 }}>{section.name}</Text>
    </Row>}
    {!!savedName && <Copy>{tr("products.saved", { name: savedName })}</Copy>}
    {linkFailed && <Copy>{tr("products.linkFailed")}</Copy>}
    {content}
  </View>;
}
