"""Reconcile supplier rows against the live shop, including unpublished cards."""
from decimal import Decimal

from pydantic import Field

from workspace import paseo_access as access
from workspace.paseo_products import ProductFields
from workspace.site_catalog import Slug, Strict, Text, norm_sku
from workspace.site_plans import Lenient


class NewCategory(Strict):
    name: Text(120, 1)
    description: Text(350) = ''
    show_in_catalog: bool = True
    show_in_navigation: bool = False


class Group(Strict):
    group: int = Field(ge=1)
    category: Slug
    name_prefix: Text(100) = ''
    brand: Text(120) = ''
    is_published: bool
    create_category: NewCategory | None = None


class PriceProposal(Strict):
    revision: int = Field(ge=0)
    groups: list[Group] = Field(max_length=1000)


class ShopState(ProductFields):
    model_config = {'extra': 'ignore'}
    sku: Text(80, 1)
    category: Slug


class ShopProduct(Lenient):
    pk: int = Field(ge=1)
    version: Text(100, 1)
    state: ShopState


async def reconcile(site, token, records, issues):
    pending, existing, groups = [], [], {}
    for offset in range(0, len(records), 25):
        batch = records[offset:offset + 25]
        skus = [r['sku'] for r in batch]
        response = await site.lookup(token, skus)
        items = response.get('items')
        if not isinstance(items, list) or len(items) != len(batch):
            access.fail(502, 'import_unavailable')
        by_sku = {i.get('query'): i for i in items if isinstance(i, dict)}
        if set(by_sku) != set(skus):
            access.fail(502, 'import_unavailable')
        for r in batch:
            sku = r['sku']
            item = by_sku[sku]
            where = {k: r[k] for k in ('sheet', 'row')}
            if item.get('match') == 'none' and item.get('product') is None:
                group = groups.setdefault((r['sheet'], r['section']), len(groups) + 1)
                pending.append({**r, 'group': group})
                continue
            if item.get('match') not in ('exact', 'normalized'):
                access.fail(502, 'import_unavailable')
            product = ShopProduct.model_validate(item.get('product'))
            saved = product.state
            if (norm_sku(saved.sku) != norm_sku(sku) or item['match'] == 'exact' and saved.sku != sku):
                access.fail(502, 'import_unavailable')
            # lookup returns only the first normalized match. near lists the remaining
            # exact-normalized keys before longer partial matches.
            if item['match'] == 'normalized':
                near = item.get('near')
                if not isinstance(near, list) or any(not isinstance(n, dict) or not isinstance(n.get('sku'), str) for n in near):
                    access.fail(502, 'import_unavailable')
                if any(norm_sku(n['sku']) == norm_sku(sku) for n in near):
                    issues.append({**where, 'sku': sku, 'code': 'ambiguous'})
                    continue
            same = saved.price is not None and Decimal(saved.price) == Decimal(r['price'])
            existing.append({**saved.model_dump(), **where, 'source': source(r), 'source_sku': sku,
                             'summary': r['section'], 'price': r['price'], 'old_price': saved.price,
                             'action': 'unchanged' if same else 'price', 'exists': True, 'photo_url': '',
                             'pk': product.pk, 'version': product.version, 'reference_changes': []})
    return {'candidates': existing, 'workbook_pending': pending, 'issues': issues}


def source(r):
    return f"xlsx:{r['sheet']}!{r['row']}"


def groups(pending):
    result = {}
    for r in pending:
        g = result.setdefault(r['group'], {'group': r['group'], 'sheet': r['sheet'], 'section': r['section'],
                                          'count': 0, 'examples': []})
        g['count'] += 1
        if len(g['examples']) < 3:
            g['examples'].append(r['name'] or r['sku'])
    return list(result.values())
