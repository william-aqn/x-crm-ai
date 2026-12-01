import { useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useRpc } from "@getpaseo/plugin/client";
import { labels, roles, type Role } from "../shared/contracts";
import { productAccessRpc, saveProductAccessRpc } from "../shared/products";
import { Box, Button, Copy, Row, Title } from "./controls";
import { Check } from "./product-edit";
import { useOfficeI18n } from "./i18n";

type Settings = { roles: Role[]; revision: number; writes_enabled: boolean; writer_configured: boolean };

function ProductAccessForm({ scope, initial: loaded, close }: { scope: string; initial: Settings; close: () => void }) {
  const { tr } = useOfficeI18n();
  const [initial] = useState(loaded);
  const [selected, setSelected] = useState(initial.roles);
  const [enabled, setEnabled] = useState(initial.writes_enabled);
  const cache = useQueryClient();
  const save = useMutation({ mutationFn: useRpc(saveProductAccessRpc), retry: false });
  const changed = enabled !== initial.writes_enabled || roles.some(role => initial.roles.includes(role) !== selected.includes(role));
  function apply() {
    save.mutate({ roles: selected, revision: initial.revision, ...(enabled === initial.writes_enabled ? {} :
      { writes_enabled: enabled, previous_writes: initial.writes_enabled }) }, { onSuccess: result => {
      cache.setQueryData([scope, "site-product-access"], result);
      void cache.invalidateQueries({ queryKey: [scope, "site-products"] });
      close();
    } });
  }
  return <>
    <Copy muted>{tr("products.accessHelp")}</Copy>
    {roles.map(role => <Check key={role} title={tr(labels[role])} checked={selected.includes(role)} disabled={save.isPending}
      onPress={() => setSelected(current => current.includes(role) ? current.filter(r => r !== role) : [...current, role])} />)}
    <Check title={tr("products.writeSwitch")} checked={enabled} disabled={save.isPending || !initial.writer_configured}
      onPress={() => setEnabled(!enabled)} />
    <Copy muted>{tr(initial.writer_configured ? "products.writeHelp" : "products.noWriter")}</Copy>
    {save.isError && <Copy>{tr("products.accessFailed")}</Copy>}
    <Row><Button primary title={tr("common.save")} disabled={!changed || save.isPending} onPress={apply} />
      <Button title={tr("common.cancel")} disabled={save.isPending} onPress={close} /></Row>
  </>;
}

export function ProductAccess({ scope }: { scope: string }) {
  const { tr } = useOfficeI18n();
  const [opened, setOpened] = useState(false);
  const read = useRpc(productAccessRpc);
  const query = useQuery({ queryKey: [scope, "site-product-access"], queryFn: () => read({}), enabled: opened,
    refetchOnWindowFocus: false, refetchOnReconnect: false, retry: false });
  return <Box><Title>{tr("products.accessTitle")}</Title>
    {!opened ? <Row><Button title={tr("products.chooseRoles")} onPress={() => setOpened(true)} /></Row> :
      query.isError ? <><Copy>{tr("products.accessFailed")}</Copy><Row>
        <Button title={tr("common.retry")} onPress={() => void query.refetch()} />
        <Button title={tr("common.cancel")} onPress={() => setOpened(false)} /></Row></> :
      query.data && !query.isFetching ? <ProductAccessForm scope={scope} initial={query.data} close={() => setOpened(false)} /> :
      <Copy>{tr("common.loading")}</Copy>}
  </Box>;
}
