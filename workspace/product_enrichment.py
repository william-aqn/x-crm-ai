"""A separate, human-reviewed import of photos and specifications for existing cards."""
import hashlib
import json
import uuid
from urllib.parse import urlsplit

from pydantic import Field

from workspace import paseo_access as access, product_import as imports
from workspace.site_catalog import Strict, Text
from workspace.site_client import SiteError, problem_errors
from workspace.state import atomic


class Begin(Strict):
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    urls: list[Text(1800, 1)] = Field(min_length=1, max_length=15)
    comment: Text(2500) = ''


class Addition(Strict):
    sku: Text(80, 1)
    source: Text(1800, 1)
    summary: Text(1200, 1)
    photo_url: Text(1800) = ''
    specifications: list[imports.Spec] = Field(default_factory=list, max_length=60)


class Note(Strict):
    sku: Text(80, 1)
    reason: Text(500, 1)


class Proposal(Strict):
    revision: int = Field(ge=0)
    summary: Text(2400, 1)
    candidates: list[Addition] = Field(max_length=1000)
    issues: list[Note] = Field(default_factory=list, max_length=1000)


def site_problem(error, phase, sku=None):
    if error.code in ('forbidden', 'invalid_token', 'writes_disabled'):
        raise error
    # SiteError codes are sanitized by SiteClient; never include response bodies or tokens.
    return {**({'sku': sku} if sku else {}), 'code': 'site_' + error.code,
            'message': f'Website {phase} failed ({error.code}). Retry the same proposal.'}


def begin(store, auth, key, agent, payload):
    draft = Begin.model_validate(payload)
    if len(set(draft.urls)) != len(draft.urls) or not all(imports.public_url(u) for u in draft.urls):
        access.fail(422, 'import_invalid')
    child = uuid.uuid5(uuid.NAMESPACE_URL, f'xcrm/enrichment/{key}/{draft.request_id}').hex
    path = imports.task_path(store, child)
    with imports.locked(store, auth, key, agent) as (parent, _):
        if parent['stage'] != 'done' or parent['brief'].get('enrichment'):
            access.fail(409, 'import_changed')
        brief = {'urls': draft.urls, 'comment': draft.comment, 'language': parent['brief']['language'],
                 'enrichment': {'parent': key}}
        if parent['brief'].get('access_mode'):
            brief['access_mode'] = parent['brief']['access_mode']
        if path.exists():
            row = json.loads(path.read_text(encoding='utf-8'))
            if row['owner'] != parent['owner'] or row['agent'] != agent or row['brief'] != brief:
                access.fail(409, 'import_changed')
        else:
            previous = parent.get('followup')
            if previous:
                previous_row = json.loads(imports.task_path(store, previous).read_text(encoding='utf-8'))
                if previous_row['stage'] != 'done':
                    access.fail(409, 'import_changed')
            targets = {sku: r['pk'] for sku, r in parent['results'].items()
                       if sku in parent['selected'] and r['status'] in ('created', 'updated')}
            if not targets:
                access.fail(409, 'import_not_created')
            row = {'id': child, 'agent': agent, 'owner': parent['owner'], 'brief': brief, 'targets': targets,
                   'stage': 'collecting', 'revision': 0, 'summary': '', 'candidates': [], 'selected': [],
                   'results': {}, 'prepared': {}, 'enrichment_issues': []}
            atomic(path, json.dumps(row, ensure_ascii=False, separators=(',', ':')))
        parent['followup'] = child
        return imports.view(row)


async def propose(store, catalog, auth, key, agent, payload):
    draft = Proposal.model_validate(payload)
    stamp = hashlib.sha256(draft.model_dump_json().encode()).hexdigest()
    with imports.locked(store, auth, key, agent) as (row, cfg):
        if not row['brief'].get('enrichment'):
            access.fail(409, 'import_changed')
        if row.get('enrichment_proposal') == stamp:
            return imports.view(row)
        imports.editable(row, draft.revision)
        targets, urls = row['targets'], row['brief']['urls']
    skus = [c.sku for c in draft.candidates]
    noted = [n.sku for n in draft.issues]
    if len(set(skus + noted)) != len(skus + noted) or set(skus + noted) != set(targets):
        access.fail(422, 'import_invalid')
    hosts = {urlsplit(u).hostname for u in urls}
    for card in draft.candidates:
        if (not imports.public_url(card.source) or urlsplit(card.source).hostname not in hosts
                or not (card.photo_url or card.specifications)
                or card.photo_url and (not imports.public_url(card.photo_url) or not card.photo_url.startswith('https://'))):
            access.fail(422, 'import_invalid')
    # Validate attribute definitions across the entire review, not just one API batch.
    definitions = {}
    for card in draft.candidates:
        for spec in card.specifications:
            if (spec.create_attribute and spec.attribute or spec.add_to_category and not spec.attribute
                    or spec.create_attribute and spec.add_to_category):
                access.fail(422, 'import_invalid')
            if spec.create_attribute:
                name = ' '.join(spec.name.casefold().replace('ё', 'е').split())
                definition = (spec.create_attribute, spec.unit.strip())
                if name in definitions and definitions[name] != definition:
                    access.fail(422, 'import_invalid')
                definitions[name] = definition
    reference = catalog.reference()
    cards, errors = [], []
    async with catalog.client_factory(cfg['origin']) as site:
        found = {}
        for offset in range(0, len(skus), 50):
            try:
                response = await site.lookup(cfg['writer_token'], skus[offset:offset + 50])
            except SiteError as error:
                return {'status': 'invalid', 'errors': [site_problem(error, 'lookup')]}
            for item in response.get('items', []):
                found[item.get('query')] = item
        if set(found) != set(skus):
            access.fail(502, 'import_unavailable')
        for addition in draft.candidates:
            item = found[addition.sku]
            product = item.get('product')
            if (item.get('match') != 'exact' or not product or product.get('pk') != targets[addition.sku]
                    or product.get('state', {}).get('sku') != addition.sku):
                errors.append({'sku': addition.sku, 'code': 'product_changed', 'message': 'The original product no longer matches.'})
                continue
            before = product['state']
            if addition.photo_url and before.get('cover'):
                errors.append({'sku': addition.sku, 'code': 'photo_exists', 'message': 'This product already has a photo; keep it.'})
                continue
            card = imports.Candidate(sku=addition.sku, name=before['name'], category=before['category'],
                                     price=before['price'], is_published=before['is_published'],
                                     source=addition.source, summary=addition.summary, photo_url=addition.photo_url,
                                     specifications=addition.specifications).model_dump()
            cards.append({**card, 'action': 'enrich', 'exists': True, 'pk': product['pk'],
                          'version': product['version'], 'before': before, 'reference_changes': []})
        async def validate(card):
            try:
                ops, preview = await imports.validate_card(site, cfg['writer_token'], card, None, reference)
            except SiteError as error:
                errors.append(site_problem(error, 'validation', card['sku']))
                return False
            if not preview.valid:
                errors.extend({'sku': card['sku'], **e} for e in problem_errors(preview.errors)
                              or [{'code': 'validation_failed'}])
                return
            if (len(preview.items) != 1 or preview.items[0].pk != card['pk']
                    or preview.expected_versions != {card['sku']: card['version']}):
                errors.append({'sku': card['sku'], 'code': 'product_changed'})
                return
            card['reference_changes'] = imports.reference_changes(ops, preview)
            if preview.items[0].action == 'unchanged' and not card['photo_url']:
                card['action'] = 'unchanged'
        # A dry run may temporarily insert shared dictionary rows before rolling back.
        # Serialize those transactions so concurrent cards do not contend for the same keys.
        for card in cards:
            if await validate(card) is False:
                break
    with imports.locked(store, auth, key, agent) as (row, _):
        imports.editable(row, draft.revision)
        if errors:
            return {'status': 'invalid', 'errors': errors[:100]}
        row.update(stage='review', revision=draft.revision + 1, summary=draft.summary,
                   candidates=cards, enrichment_issues=[n.model_dump() for n in draft.issues],
                   enrichment_proposal=stamp)
        return imports.view(row)
