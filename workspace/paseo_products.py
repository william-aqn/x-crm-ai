"""Staff product browsing, role settings and three explicitly permitted website edits."""
import re
import time
import uuid
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit

from pydantic import Field, StringConstraints, ValidationError

from workspace import paseo_access as access
from workspace.site_catalog import PRODUCTS_PER_PAGE, Ref, Slug, Strict, Text, clean, iso, product_admin_url, settings
from workspace.site_client import SiteError, normalize_origin

Publication = Literal['all', 'published', 'unpublished']
Grouping = Literal['category']
DEFAULT_EDITORS = ('director', 'integrator', 'sales')
Hash = Annotated[str, StringConstraints(pattern=r'^[a-f0-9]{64}$')]
Price = Annotated[str, StringConstraints(pattern=r'^[0-9]{1,10}(?:\.[0-9]{1,2})?$')]


class ProductFields(Strict):
    name: Text(200, 1)
    price: Price | None
    is_published: bool


class ProductRow(ProductFields):
    pk: int = Field(ge=1)
    sku: Text(80, 1)
    brand: Text(120)
    category: Text(120, 1)
    category_slug: Slug | None = None
    thumbnail: Text(2048) | None
    version: Hash


class Section(Ref):
    count: int = Field(ge=1)


class StaffPage(Strict):
    site_url: Text(300)
    publication: Publication
    products: list[ProductRow] = Field(max_length=PRODUCTS_PER_PAGE)
    total: int = Field(ge=0)
    page: int = Field(ge=1)
    writes_enabled: bool
    category: Slug | None = None
    sections: list[Section] | None = Field(default=None, max_length=1000)


class ChangedFields(Strict):
    name: Text(200, 1) | None = None
    price: Price | None = None
    is_published: bool | None = None


class Edit(Strict):
    site: Hash
    version: Hash
    request_id: Annotated[str, StringConstraints(pattern=r'^[a-f0-9]{32}$')]
    fields: ChangedFields


class Receipt(ProductFields):
    pk: int
    version: Hash
    editor: Text(32)


def policy(state):
    return access.registry(state).get('product_access', {'roles': list(DEFAULT_EDITORS), 'revision': 0})


def permitted(state, person):
    return person['id'] == 'owner' or person['role'] in policy(state)['roles']


def access_settings(state, person):
    if person['id'] != 'owner':
        access.fail(403, 'role_denied')
    cfg = settings(state)
    return {**policy(state), 'writes_enabled': cfg['writes_enabled'], 'writer_configured': bool(cfg['writer_token'])}


def save_access(state, person, data):
    current = access_settings(state, person)
    if not isinstance(data, dict) or set(data) - {'roles', 'revision', 'writes_enabled', 'previous_writes'}:
        access.fail(400, 'invalid_request')
    roles = data.get('roles')
    if (not isinstance(roles, list) or len(roles) > len(access.ROLES)
            or any(not isinstance(role, str) or role not in access.ROLES for role in roles)
            or len(roles) != len(set(roles)) or type(data.get('revision')) is not int):
        access.fail(400, 'invalid_request')
    if data['revision'] != current['revision']:
        access.fail(409, 'changed')
    if 'writes_enabled' in data:
        enabled = data['writes_enabled']
        if type(enabled) is not bool or type(data.get('previous_writes')) is not bool:
            access.fail(400, 'invalid_request')
        if data['previous_writes'] != current['writes_enabled']:
            access.fail(409, 'changed')
        if enabled and not current['writer_configured']:
            access.fail(409, 'site_writer_missing')
        cfg = state.setdefault('site', {})
        cfg['writes_enabled'] = enabled
    access.registry(state)['product_access'] = {'roles': sorted(roles), 'revision': current['revision'] + 1}
    return access_settings(state, person)


def site_binding(cfg):
    return access.digest(cfg['origin'] + '\0' + cfg['reader_token'])


def thumbnail_url(value, public_origin):
    if not value:
        return None
    try:
        url = urlsplit(value)
        if (normalize_origin(f'{url.scheme}://{url.netloc}') != public_origin or url.query or url.fragment
                or not url.path.startswith('/media/') or '\\' in unquote(url.path)
                or '..' in unquote(url.path).split('/')):
            return None
    except ValueError:
        return None
    return public_origin + url.path


async def listing(store, catalog, auth, publication, query, page, group_by=None, category=None):
    with store.transaction() as s:
        access.identity(s, auth)
        cfg = settings(s)
    if group_by and category:
        access.fail(422, 'invalid_request')
    if publication is None:  # Previous plugin versions expect published rows with a storefront URL.
        return catalog.products_page(s, query, page, group_by=group_by, category=category)

    listing = None
    if cfg['reader_token']:
        try:
            async with catalog.client_factory(cfg['origin']) as site:
                raw = await site.office_products(cfg['reader_token'], publication, query, page,
                                                 group_by=group_by, category=category)
            listing = StaffPage.model_validate_json(raw)
            public = normalize_origin(listing.site_url)
            pages = (listing.total + PRODUCTS_PER_PAGE - 1) // PRODUCTS_PER_PAGE
            start = (listing.page - 1) * PRODUCTS_PER_PAGE
            if listing.publication != publication or listing.category != category:
                raise ValueError('invalid_product_filter')
            if listing.sections is not None:
                if (group_by != 'category' or listing.products or listing.page != 1
                        or len({c.slug for c in listing.sections}) != len(listing.sections)
                        or sum(c.count for c in listing.sections) != listing.total):
                    raise ValueError('invalid_sections')
                pages = 0
            elif (listing.page != min(page, max(pages, 1))
                    or len(listing.products) != min(PRODUCTS_PER_PAGE, listing.total - start)
                    or len({p.pk for p in listing.products}) != len(listing.products)
                    or any(p.category_slug != category for p in listing.products)
                    or any(p.is_published != (publication == 'published') for p in listing.products if publication != 'all')):
                raise ValueError('invalid_page')
        except (SiteError, ValueError):
            listing = None
    with store.transaction() as s:
        who, _ = access.identity(s, auth)
        current = settings(s)
        if site_binding(cfg) != site_binding(current):
            listing = None
        allowed = permitted(s, who) and bool(current['writer_token']) and current['writes_enabled']
    if listing is None:
        result = {'status': 'unavailable' if current['reader_token'] else 'unconfigured', 'products': [],
                  'page': 1, 'pages': 0, 'total': 0, 'verified_at': None}
        if publication == 'published':
            result = catalog.products_page(s, query, page, group_by=group_by, category=category)
            if result['status'] == 'ready':
                result['status'] = 'stale'
            for row in result['products']:
                row.update(is_published=True, thumbnail=None, version=None)
        return {**result, 'publication': publication, 'can_edit': False, 'site': None}
    products = []
    for row in listing.products:
        products.append({'pk': row.pk, 'sku': row.sku, 'name': clean(row.name), 'category': clean(row.category),
                         'brand': clean(row.brand), 'price': row.price, 'is_published': row.is_published,
                         'thumbnail': thumbnail_url(row.thumbnail, public), 'version': row.version,
                         'url': f'{public}/catalog/item/{row.pk}/' if row.is_published else None,
                         'admin_url': product_admin_url(current['origin'], row.pk)})
    result = {'status': 'ready', 'products': products, 'total': listing.total, 'page': listing.page, 'pages': pages,
            'verified_at': iso(time.time()), 'publication': publication, 'site': site_binding(current),
            'can_edit': bool(allowed and listing.writes_enabled)}
    if listing.sections is not None:
        result['sections'] = [{'slug': c.slug, 'name': clean(c.name), 'count': c.count} for c in listing.sections]
    if category is not None:
        result['category'] = category
    return result


async def edit(store, catalog, auth, pk, data):
    with store.transaction() as s:
        who, _ = access.identity(s, auth)
        if not permitted(s, who):
            access.fail(403, 'role_denied')
        cfg = settings(s)
    if not cfg['writes_enabled'] or not cfg['writer_token'] or not cfg['reader_token']:
        return {'status': 'disabled'}
    try:
        operation = Edit.model_validate(data)
    except ValidationError:
        access.fail(422, 'invalid_request')
    if operation.site != site_binding(cfg):
        return {'status': 'conflict'}
    changes = operation.fields.model_dump(exclude_unset=True)
    if ('name' in changes and (not changes['name'] or not changes['name'].strip()
                               or re.search(r'[\x00-\x1f\x7f]', changes['name'])) or not changes
            or 'is_published' in changes and changes['is_published'] is None):
        access.fail(422, 'invalid_request')
    if 'name' in changes:
        changes['name'] = changes['name'].strip()
    request_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"xcrm/product/{who['id']}/{operation.request_id}"))
    try:
        async with catalog.client_factory(cfg['origin']) as site:
            response = await site.edit_office_product(cfg['writer_token'], pk, request_id,
                {'version': operation.version, 'actor': who['id'], 'fields': changes})
        receipt = Receipt.model_validate(response)
        if receipt.pk != pk or receipt.editor != who['id']:
            raise ValueError('invalid_receipt')
        for field, value in changes.items():
            saved = getattr(receipt, field)
            if field == 'price' and saved is not None and value is not None:
                saved, value = Decimal(saved), Decimal(value)
            if saved != value:
                raise ValueError('unexpected_value')
    except SiteError as error:
        status = {'version_conflict': 'conflict', 'not_found': 'missing', 'writes_disabled': 'disabled',
                  'forbidden': 'disabled', 'invalid_token': 'disabled', 'validation_failed': 'invalid',
                  'idempotency_mismatch': 'conflict'}.get(error.code, 'unconfirmed')
        if status == 'unconfirmed':
            catalog.request_sync()
        return {'status': status}
    except ValueError:
        catalog.request_sync()
        return {'status': 'unconfirmed'}
    catalog.request_sync()
    return {'status': 'saved'}
