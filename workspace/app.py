import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from functools import cache
from html import escape
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from panel_i18n import board_text, catalog as translations, language
from panel_i18n.web import COOKIE, PanelRoute, picker, preferred_language

from workspace.dav import DAV, instant
from workspace.catalog import Catalog
from workspace.site_catalog import SiteCatalog, SiteConflict
from workspace.site_plans import PlanConflict, SitePlans
from workspace.site_fetch import UPLOAD_LIMIT
from workspace import correspondence, customer_replies, dialog_queue, paseo_api, paseo_files, paseo_agenda, paseo_relay
from workspace import account_channels, bot_settings, max_bots, max_station, messengers, staff_messages, telegram_bots, telegram_inbox as inbox
from workspace import audio_share, call_followup, followup_routes, import_workbooks, incoming_media, price_workbook, site_editor_git, sms_settings
from workspace.assistant_prompts import prompt_info, set_prompt, PromptConflict
from workspace.paseo_clients import directory as customer_directory
from workspace.assistant_models import model_info, proposed_model, save_model, ModelConflict, ModelInputError
from workspace.state import (Store, now, resolve, public_manager, manager_create, manager_archive,
                             device_password, deal_save, queue_memory)

store = Store()
site_catalog = SiteCatalog(store)
site_plans = SitePlans(store, site_catalog)
catalog = Catalog(store, site=site_catalog)
ORIGIN = os.getenv('PUBLIC_ORIGIN', 'https://mcp.example.test')
PUBLIC = 'https://' + os.environ['MCP_PUBLIC_DOMAIN'] if os.getenv('MCP_PUBLIC_DOMAIN') else ORIGIN
ORIGINS = {ORIGIN, PUBLIC}
ASSETS = Path(__file__).with_name('static')
OWNER = os.getenv('MCP_OWNER', 'owner')
BODY_LIMIT, OWNER_JSON_LIMIT = 65536, 1024 * 1024


def require_owner(request):
    if (request.headers.get('remote-user') != OWNER or
            not hmac.compare_digest(request.headers.get('x-workspace-proxy', ''), store.read()['board_key'])):
        raise HTTPException(401, board_text('auth.owner_required'))
    if request.method not in ('GET', 'HEAD') and request.headers.get('origin') not in ORIGINS:
        raise HTTPException(403, board_text('auth.bad_origin'))


def require_service(request):
    expected = 'Bearer ' + store.read()['board_key']
    if not hmac.compare_digest(request.headers.get('authorization', ''), expected):
        raise HTTPException(401)


def calendar_window(day, days, tz):
    if days not in (1, 7):
        raise ValueError(board_text('calendar.invalid_period'))
    start = datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=ZoneInfo(tz))
    return start, start + timedelta(days=days)


def calendar_events(s, start, end, managers):
    dav = DAV(s['dav_service_password'])
    try:
        events = []
        for m in managers:
            dav.ensure(m)
            found = dav.events(m, start, end, start.tzinfo)
            for event in found:
                event['archived_manager'] = m['archived']
            events += found
    finally:
        dav.close()
    events.sort(key=lambda e: (e['start'][:10], not e['all_day'], e['start']))
    return events


def public_lead(lead):
    private = {'chat_id', 'account_binding', 'typing_chat', 'requests', 'operator_delivery', 'drawing', 'pending_auto', 'inflight_auto', 'contact_intake'}
    return {k: v for k, v in lead.items() if k not in private and not k.endswith('_bot_id')}


def agenda(day=None, days=1, manager=None):
    s = store.read()
    tz = ZoneInfo(s['timezone'])
    day = day or datetime.now(tz).date().isoformat()
    start, end = calendar_window(day, days, s['timezone'])
    managers = [m for m in s['managers'].values() if not manager or manager in (m['id'], m['name'])]
    events = calendar_events(s, start, end, managers)
    return {'date': day, 'timezone': s['timezone'], 'events': events,
            'messengers': messengers.descriptors(), 'managers': [public_manager(m) for m in s['managers'].values()],
            'tasks': list(s['tasks'].values()), 'deals': list(s['deals'].values()),
            'memory_pending': len(s['memory_queue']),
            'leads': [{**public_lead(lead), 'messages': [{'text': lead['messages'][-1]['text'][:240]}] if lead['messages'] else []}
                      for lead in s['leads'].values()]}


def action(kind, payload):
    # Shared by the owner UI and both MCP clients. Never accepts paths or arbitrary URLs.
    with store.transaction() as s:
        return apply_action(s, kind, payload)


def bind_recipient(state, manager, source, value):
    adapter = messengers.CHANNELS.get(source)
    if not adapter:
        raise ValueError(board_text('api.invalid_json'))
    uid = str(value).strip()
    if uid and uid not in adapter.config(state, 'staff').get('allowed_users', []):
        raise ValueError(board_text('bots.manager_disallowed', channel=messengers.SOURCE_NAMES[source]))
    manager[source + '_id'] = uid


def apply_action(s, kind, payload):
    if kind == 'manager_create':
        recipients = payload.get('recipients', {})
        if not isinstance(recipients, dict):
            raise ValueError(board_text('api.invalid_json'))
        created = manager_create(s, **{k: v for k, v in payload.items() if k != 'recipients'})
        manager = s['managers'][created['id']]
        for source, uid in recipients.items():
            bind_recipient(s, manager, source, uid)
        return public_manager(manager)
    if kind == 'manager_archive':
        return manager_archive(s, **payload)
    if kind in ('manager_messenger', 'manager_telegram'):
        legacy = kind == 'manager_telegram'
        m = resolve(s, 'managers', payload['name'])
        bind_recipient(s, m, 'telegram' if legacy else payload.get('channel'), payload.get('telegram_id' if legacy else 'user_id', ''))
        return public_manager(m)
    if kind == 'deal_save':
        if payload.get('followup'):
            instant(payload['followup'])
        return deal_save(s, **payload)
    if kind == 'task_create':
        title = str(payload['title']).strip()
        if not title or len(title) > 250:
            raise ValueError(board_text('tasks.short_title'))
        m = resolve(s, 'managers', payload.get('manager', 'Команда'))
        due = instant(payload['due']).isoformat()
        item = {'id': secrets.token_hex(8), 'title': title, 'manager_id': m['id'], 'manager_name': m['name'],
                'due': due, 'done': False, 'created_at': now()}
        s['tasks'][item['id']] = item
        return item
    if kind == 'task_complete':
        matches = [t for t in s['tasks'].values() if payload['name'] in (t['id'], t['title']) and not t['done']]
        if len(matches) != 1:
            raise ValueError(board_text('tasks.ambiguous'))
        matches[0].update(done=True, completed_at=now())
        return matches[0]
    if kind == 'lead_handoff':
        lead = s['leads'].get(payload['id'])
        if not lead:
            raise ValueError(board_text('leads.not_found'))
        m = resolve(s, 'managers', payload.get('manager', 'Команда'))
        lead.update(status='manager', manager_id=m['id'], manager_name=m['name'], needs_attention=False,
                    assigned_at=now(), updated_at=now())
        dialog_queue.checkpoint(lead)
        return {'status': 'manager'}
    if kind == 'lead_seen':
        if payload['id'] not in s['leads']:
            raise ValueError(board_text('leads.not_found'))
        s['leads'][payload['id']]['needs_attention'] = False
        return {'seen': True}
    if kind == 'lead_details':
        lead = resolve(s, 'leads', payload['name'])
        return public_lead(lead)
    if kind == 'catalog_refresh':
        # Inside the existing transaction; never reacquire its file lock.
        s.setdefault('catalog', {}).update(requested_at=time.time(), next_attempt=0)
        return {'scheduled': True}
    if kind == 'catalog_rebuild':
        if payload != {'confirm': 'rebuild-customer-bank'}:
            raise ValueError(board_text('catalog.rebuild_confirm_required'))
        state = s.setdefault('catalog', {})
        epoch = state.get('epoch', 0) + 1
        state.update(epoch=epoch, rebuild_epoch=epoch, requested_at=time.time(), next_attempt=0,
                     fingerprint=None, status='pending', items=[], generation=None)
        return {'scheduled': True}
    if kind not in ('event_save', 'event_delete'):
        raise ValueError(board_text('api.unknown_action'))
    m = resolve(s, 'managers', payload.pop('manager', 'Команда'), archived=kind == 'event_delete')
    dav = DAV(s['dav_service_password'])
    try:
        dav.ensure(m)
        if kind == 'event_save':
            return dav.save(m, **payload)
        dav.delete(m, **payload)
        return {'deleted': True}
    finally:
        dav.close()


async def mirror_memory():
    pending = store.read()['memory_queue']
    async with httpx.AsyncClient(timeout=40) as client:
        for document_id, entry in list(pending.items())[:5]:
            if entry.get('retry_after', 0) > time.time() or entry.get('attempts', 0) >= 3:
                continue
            try:
                bank = 'x-crm-ai'
                base = 'http://hindsight:8888/v1/default/banks/' + bank
                with store.transaction() as s:
                    latest = s['memory_queue'].get(document_id)
                    if not latest:
                        continue
                    if not latest.get('active'):
                        latest['active'] = {'id': str(uuid.uuid4()), 'revision': latest['revision'],
                                            'content': latest['content']}
                    active = dict(latest['active'])
                r = await client.post(base + '/memories', json={
                    'items': [{'content': active['content'], 'document_id': document_id,
                               'tags': ['workspace', document_id], 'metadata': {'source': 'workspace'}}],
                    'async': True, 'operation_id': active['id']})
                r.raise_for_status()
                r = await client.get(base + '/operations/' + active['id'])
                r.raise_for_status()
                status = r.json()['status']
                with store.transaction() as s:
                    latest = s['memory_queue'].get(document_id)
                    if not latest:
                        continue
                    if status == 'completed':
                        if latest['revision'] == active['revision']:
                            del s['memory_queue'][document_id]
                        else:
                            latest.pop('active', None)
                    elif status in ('failed', 'cancelled'):
                        latest.pop('active', None)
                        latest.update(attempts=latest.get('attempts', 0) + 1, retry_after=time.time() + 300)
            except (httpx.HTTPError, ValueError):
                return


def notification_targets(s, manager):
    if manager.get('archived'):
        return
    for channel, adapter in messengers.CHANNELS.items():
        cfg = adapter.config(s, 'staff')
        target = manager.get(channel + '_id')
        if target and target in cfg.get('allowed_users', []) and cfg.get('token') and cfg.get('enabled', True):
            yield channel, cfg['token'], target


async def reminders():
    s = store.read()
    if not any(next(notification_targets(s, m), None) for m in s['managers'].values()):
        return
    current = datetime.now(timezone.utc)
    data = await run_in_threadpool(agenda)
    candidates = []
    for event in data['events']:
        if event['all_day']:
            continue
        start = instant(event['start'])
        if current < start <= current + timedelta(minutes=30):
            candidates.append((event['manager_id'], 'event:' + event['uid'] + ':' + event['start'],
                               f"Встреча через {max(1, int((start-current).total_seconds()/60))} мин.: {event['title']}\n{event['location']}"))
    for task in data['tasks']:
        if not task['done'] and instant(task['due']) <= current:
            candidates.append((task['manager_id'], 'task:' + task['id'] + ':' + task['due'], 'Задача: ' + task['title']))
    for deal in data['deals']:
        if deal['stage'] not in ('won', 'lost') and deal.get('followup') and instant(deal['followup']) <= current:
            candidates.append((deal['manager_id'], 'deal:' + deal['id'] + ':' + deal['followup'], 'Нужна обратная связь по КП: ' + deal['name']))
    for lead in s['leads'].values():
        manager_id = lead.get('manager_id', 'team')
        if lead['status'] == 'new' or lead.get('needs_attention') or lead.get('assigned_at'):
            # Coalesce a burst of client messages into one notification per minute.
            stamp = lead['updated_at'][:16] if lead.get('needs_attention') else lead.get('assigned_at', lead['created_at'])
            key = 'lead:' + lead['id'] + ':' + manager_id + ':' + stamp
            caption = 'Уточнение клиента' if lead.get('needs_attention') else 'Заявка клиента'
            candidates.append((manager_id, key, caption + ': ' + lead['name']))
    for manager_id, key, text in candidates:
        for channel, _, _ in notification_targets(s, s['managers'].get(manager_id, {})):
            delivery_key = key if channel == 'telegram' else channel + ':' + key
            with store.transaction() as state:
                current_targets = notification_targets(state, state['managers'].get(manager_id, {}))
                recipient = next((t for t in current_targets if t[0] == channel), None)
                if not recipient or delivery_key in state['notifications']:
                    continue
                _, token, target = recipient
                # Reserve before sending: do not duplicate a notification after an ambiguous network failure.
                state['notifications'][delivery_key] = {'status': 'sending', 'at': now()}
                state['notifications'] = dict(list(state['notifications'].items())[-10000:])
            status = 'unknown'
            try:
                adapter = messengers.CHANNELS[channel]
                async with adapter.client(15) as client:
                    status, _ = await adapter.send(client, token, target, text + '\n' + PUBLIC + '/board/')
            except (httpx.HTTPError, ValueError, AttributeError):
                pass
            with store.transaction() as state:
                state['notifications'][delivery_key]['status'] = status


async def worker():
    while True:
        try:
            await mirror_memory()
            await reminders()
        except Exception as error:
            logging.getLogger('workspace').warning('Background operation failed: %s', type(error).__name__)
        await asyncio.sleep(30)


async def customer_messages(wake=None):
    await telegram_bots.poll(store, wake, getattr(app.state, 'invitation_wake', None))


async def clean_uploads():
    while True:
        await asyncio.to_thread(audio_share.prune, store)
        await asyncio.to_thread(call_followup.prune, store)
        await asyncio.to_thread(import_workbooks.cleanup, store)
        await asyncio.sleep(900)


@asynccontextmanager
async def lifespan(app):
    store.initialize()
    inbox.initialize(store)
    originals = asyncio.create_task(paseo_files.run(store))
    media = asyncio.create_task(incoming_media.run(store))
    upload_cleanup = asyncio.create_task(clean_uploads())
    transcripts = asyncio.create_task(correspondence.run(store))
    relay = asyncio.create_task(paseo_relay.watch(store))
    task = asyncio.create_task(worker())
    wake = asyncio.Event()
    app.state.customer_wake = wake
    app.state.invitation_wake = asyncio.Event()
    accounts = asyncio.create_task(account_channels.poll(store, wake))
    customers = asyncio.create_task(customer_messages(wake))
    replies = asyncio.create_task(customer_replies.dispatch(store, wake))
    invitations = asyncio.create_task(call_followup.run(store, app.state.invitation_wake))
    app.state.staff_wake = asyncio.Event()
    staff = asyncio.create_task(staff_messages.staff_worker(store, app.state.staff_wake, ask_assistant))
    max_hooks = asyncio.create_task(max_bots.maintain_subscriptions(store))
    projection = asyncio.create_task(catalog.run())
    directory_task = asyncio.create_task(customer_directory.index.run(store,customer_directory.invalidate))
    site_sync = asyncio.create_task(site_catalog.run())
    # Expires plans, prunes the journal and reconciles plans left applying by a restart.
    plans = asyncio.create_task(site_plans.run())
    yield
    task.cancel()
    accounts.cancel()
    customers.cancel()
    replies.cancel()
    invitations.cancel()
    staff.cancel()
    max_hooks.cancel()
    originals.cancel()
    media.cancel()
    upload_cleanup.cancel()
    transcripts.cancel()
    relay.cancel()
    directory_task.cancel()
    await asyncio.gather(accounts, replies, invitations, staff, max_hooks, originals, media, upload_cleanup, transcripts, directory_task, relay, return_exceptions=True)
    projection.cancel()
    site_sync.cancel()
    plans.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    try:
        await site_sync
    except asyncio.CancelledError:
        pass
    try:
        await plans
    except asyncio.CancelledError:
        pass
    try:
        await projection
    except asyncio.CancelledError:
        pass
    try:
        await customers
    except asyncio.CancelledError:
        pass


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def body_limit(path):
    if path == '/paseo/api/local-max/sync':
        return max_station.EVENT_LIMIT
    if path == '/paseo/api/local-max/result':
        return max_station.PART_LIMIT
    if re.fullmatch(r'/paseo/api/site-editor/[a-f0-9]{32}/[a-f0-9]{40}/publish', path):
        return site_editor_git.BUNDLE_LIMIT
    if path == '/paseo/workbook-upload':
        return price_workbook.MAX_BYTES
    if path.startswith('/paseo/audio/uploads/') and audio_share.ID.fullmatch(path.rsplit('/', 1)[-1]):
        return audio_share.MAX_BYTES
    if re.fullmatch(r'/paseo/api/product-import/[a-f0-9]{32}/photo/[a-f0-9-]{36}/[0-9]{1,4}', path):
        return 8 * 1024 * 1024
    if re.fullmatch(r'/paseo/api/product-import/[a-f0-9]{32}/enrichment-preview', path):
        return 4 * 1024 * 1024
    if re.fullmatch(r'/paseo/api/product-import/[a-f0-9]{32}/(?:propose|price-preview|approve)', path):
        return 512 * 1024
    if path in ('/paseo/attachment-upload', '/paseo/materials/file') or re.fullmatch(r'/paseo/api/jobs/[a-f0-9]{24}/(?:pdf|versions/[a-f0-9]{64}/(?:dwg|pdf))', path):
        return 8 * 1024 * 1024
    if path == '/internal/site/owner/images':
        return UPLOAD_LIMIT
    return OWNER_JSON_LIMIT if path.startswith('/internal/site/owner/') else BODY_LIMIT


async def json_body(request, limit=OWNER_JSON_LIMIT):
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise HTTPException(413, board_text('api.too_large'))
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise ValueError(board_text('api.invalid_json')) from None


@app.middleware('http')
async def security_headers(request, call_next):
    is_board = request.url.path.startswith('/board/')
    locale = preferred_language(request.cookies.get(COOKIE), request.headers.get('accept-language', '')) if is_board else 'ru'
    token = language.set(locale)
    try:
        if int(request.headers.get('content-length', '0')) > body_limit(request.url.path):
            response = JSONResponse({'detail': board_text('api.too_large')}, status_code=413)
        else:
            response = await call_next(request)
        if is_board:
            response.headers.setdefault('Content-Language', locale)
            if 'Vary' not in response.headers:
                response.headers.add_vary_header('Cookie, Accept-Language')
        response.headers.update({'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer'})
        response.headers.setdefault('Content-Security-Policy',
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        return response
    finally:
        language.reset(token)


@app.exception_handler(ValueError)
async def bad_input(request, error):
    return JSONResponse({'detail': str(error)}, status_code=400)


@app.exception_handler(ModelInputError)
async def bad_model(request, error):
    return JSONResponse({'detail': board_text(str(error))}, status_code=409 if isinstance(error, ModelConflict) else 400)


@app.exception_handler(httpx.HTTPError)
async def unavailable(request, error):
    return JSONResponse({'detail': board_text('api.unavailable')}, status_code=503)


@app.get('/health')
def health():
    return {'status': 'ok'}


# Register the explicit relay POST before the legacy /paseo/api/{action} route.
app.include_router(paseo_relay.router(lambda: store, require_owner, json_body))
app.include_router(audio_share.router(lambda: store, json_body))
app.include_router(followup_routes.router(lambda: store, json_body))
app.include_router(max_station.router(lambda: store, json_body))
app.include_router(paseo_api.router(lambda: store, require_owner, json_body, lambda: site_catalog))


board_pages = APIRouter(route_class=PanelRoute)


@cache
def board_template(code, filename='index.html'):
    messages = translations('board', code)
    source = (ASSETS / filename).read_text(encoding='utf-8')
    source = re.sub(r'\[\[([^\]\n]+)\]\]', lambda m: escape(messages[m[1]]), source)
    # This inert JSON block contains only shipped interface strings. Never embed registry data.
    encoded = json.dumps(messages, ensure_ascii=False).replace('<', '\\u003c')
    return source.replace('__PANEL_LANG__', code).replace('__PANEL_MESSAGES__', encoded)


@board_pages.get('/board/')
def board(request: Request):
    require_owner(request)
    code = language.get()
    return HTMLResponse(board_template(code).replace('__LANGUAGE_PICKER__', picker(board_text('common.language'))))


app.include_router(board_pages)


@app.get('/paseo/materials/')
def materials_form(request: Request, lang: str = ''):
    code = lang if lang in ('ru', 'en') else preferred_language('', request.headers.get('accept-language', ''))
    return HTMLResponse(board_template(code, 'materials.html'), headers={'Content-Language': code})


@app.get('/paseo/materials/app.js')
def materials_script():
    return FileResponse(ASSETS / 'materials.js', media_type='application/javascript')


@app.get('/board/api/sms')
def sms_accounts(request: Request):
    require_owner(request)
    return sms_settings.describe(store.read())


@app.post('/board/api/sms')
async def save_sms_account(request: Request):
    require_owner(request)
    return await sms_settings.save(store, await json_body(request, 8192))


@app.get('/board/invitations/{job}')
def owner_invitation_review(job: str, request: Request):
    require_owner(request)
    with store.transaction() as s:
        grant = call_followup.owner_ticket(s, job)
    return RedirectResponse('/paseo/materials/?lang=' + language.get() + '#' + grant, status_code=303)


@app.post('/internal/invitations/owner/{action}')
async def owner_invitation_action(action: Literal['prepare', 'send'], request: Request):
    require_service(request)
    data = await json_body(request, 2048)
    if not isinstance(data, dict):
        raise HTTPException(400, 'invalid_review')
    if action == 'prepare':
        if data.get('channel') not in ('telegram', 'max', None):
            raise HTTPException(400, 'invalid_review')
        with store.transaction() as s:
            return call_followup.owner_proposal(s, data.get('phone'), data.get('channel'), PUBLIC)
    job = data.get('invitation_id')
    if not isinstance(job, str) or not audio_share.ID.fullmatch(job):
        raise HTTPException(400, 'invalid_review')
    return await call_followup.owner_send(store, job, data.get('confirm'))


@app.get('/board/assets/{name}')
def assets(name: str, request: Request):
    require_owner(request)
    if name in ('qrcode.js', 'relay-link.js'):
        return FileResponse(ASSETS.parent.parent / 'paseo/telegram-inbox/client' / name, media_type='application/javascript')
    if name not in ('board.css', 'i18n.js', 'board.js', 'models.js', 'accounts.js', 'site.js', 'relay.js', 'sms.js', 'exo2-regular.woff2', 'exo2-bold.woff2'):
        raise HTTPException(404)
    return FileResponse(ASSETS / name)


@app.get('/board/api/agenda')
def get_agenda(request: Request, day: str | None = None, days: int = 1, manager: str | None = None):
    require_owner(request)
    return agenda(day, days, manager)


@app.post('/board/api/actions/{kind}')
async def post_action(kind: str, request: Request):
    require_owner(request)
    return await run_in_threadpool(action, kind, await request.json())


@app.post('/board/api/calendar-access')
async def calendar_access(request: Request):
    require_owner(request)
    data = await request.json()
    with store.transaction() as s:
        creds = device_password(s, data['manager'])
    return {**creds, 'server': PUBLIC + '/caldav/', 'calendar': PUBLIC + '/caldav/' + creds['username'] + '/calendar/'}


@app.get('/board/api/work-accounts')
async def work_accounts(request: Request):
    require_owner(request)
    return await account_channels.owner_accounts(store)


@app.post('/board/api/work-accounts/{platform}/{action}')
async def work_account_action(platform: str, action: str, request: Request):
    require_owner(request)
    if platform == 'max' and action != 'guest-replies':
        raise HTTPException(409, board_text('accounts.local_max'))
    result = await account_channels.owner_accounts(store, platform, action, await json_body(request, 8192))
    wake = getattr(request.app.state, 'customer_wake', None)
    if action == 'guest-replies' and wake is not None:
        wake.set()
    return result


@app.get('/board/api/settings')
async def settings(request: Request, role: str = 'staff'):
    require_owner(request)
    s = store.read()
    if role not in ('staff', 'client'):
        raise HTTPException(404)
    host, api_key = ('hermes', s['hermes_key']) if role == 'staff' else ('hermes-client', s['client_hermes_key'])
    status = {'connected': False, 'status': 'unavailable'}
    try:
        async with httpx.AsyncClient(timeout=4) as client:
            r = await client.get(f'http://{host}:8765/status', headers={'Authorization': 'Bearer ' + api_key})
            if r.is_success:
                status = r.json()
    except httpx.HTTPError:
        pass
    cfg = s['telegram'] if role == 'staff' else s['client_telegram']
    return {'telegram_configured': bool(cfg['token']), 'allowed_users': s['telegram']['allowed_users'] if role == 'staff' else [],
            'telegram_username': cfg.get('username'), 'enabled': cfg.get('enabled', True), 'timezone': s['timezone'],
            'messengers': bot_settings.profiles(s, role),
            'hermes': status, 'memory_pending': len(s['memory_queue']),
            'notification_errors': sum(n['status'] != 'sent' for n in s['notifications'].values()),
            **prompt_info(s, role), **model_info(s, role)}


async def model_control(role, path, choice=None):
    if role not in ('staff', 'client'):
        raise HTTPException(404)
    s = store.read()
    host, key = ('hermes', s['hermes_key']) if role == 'staff' else ('hermes-client', s['client_hermes_key'])
    try:
        async with httpx.AsyncClient(timeout=75) as client:
            url = f'http://{host}:8765/' + path
            headers = {'Authorization': 'Bearer ' + key}
            r = await client.get(url, headers=headers) if choice is None else await client.post(url, headers=headers, json=choice)
            result = r.json()
            if r.is_success and result.get('ok') is True:
                if choice is not None and any(result.get(k) != choice[k] for k in ('model', 'effort')):
                    raise ValueError('Model verification mismatch')
                return result
            code = result.get('error')
    except (httpx.HTTPError, ValueError):
        code = 'provider_unavailable'
    messages = {'unsupported_choice': 'model.unsupported', 'busy': 'model.busy',
                'not_connected': 'model.connect_required', 'check_failed': 'model.tool_failed'}
    raise HTTPException(409 if code in ('busy', 'not_connected') else 400,
        board_text(messages.get(code, 'model.check_failed')))


@app.get('/board/api/models/{role}')
async def available_agent_models(role: str, request: Request):
    require_owner(request)
    result = await model_control(role, 'models')
    return {'models': result['models']}


@app.post('/board/api/models/{role}')
async def save_agent_model(role: str, request: Request):
    require_owner(request)
    if role not in ('staff', 'client'):
        raise HTTPException(404)
    payload = await request.json()
    before = store.read()
    choice = proposed_model(before, role, payload)
    if choice != model_info(before, role)['model_choice']:
        await model_control(role, 'verify-model', choice)
    with store.transaction() as s:
        return save_model(s, role, payload)


@app.post('/board/api/prompts/{role}')
async def save_prompt(role: str, request: Request):
    require_owner(request)
    if role not in ('staff', 'client'):
        raise HTTPException(404)
    body = await request.body()
    if len(body) > 65536:
        raise HTTPException(413, board_text('prompts.too_long'))
    try:
        payload = json.loads(body)
    except ValueError:
        raise ValueError(board_text('prompts.invalid')) from None
    try:
        with store.transaction() as s:
            return set_prompt(s, role, payload)
    except PromptConflict as error:
        raise HTTPException(409, str(error)) from None


@app.get('/board/api/catalog')
async def catalog_status(request: Request, query: str = '', offset: int = 0):
    require_owner(request)
    if len(query) > 1000 or not 0 <= offset <= 100000:
        raise HTTPException(400)
    return await catalog.summary(query, offset)


@app.post('/board/api/messengers/{source}')
@app.post('/board/api/telegram')
async def messenger_settings(request: Request, source: str = 'telegram'):
    require_owner(request)
    data = await json_body(request, BODY_LIMIT)
    if not isinstance(data, dict):
        raise ValueError(board_text('api.invalid_json'))
    legacy = request.url.path == '/board/api/telegram'
    return await bot_settings.save(store, 'telegram' if legacy else source, data, PUBLIC, check_client_ready, legacy=legacy)


async def check_client_ready(state):
    if not state.get('catalog', {}).get('items'):
        raise ValueError(board_text('telegram.catalog_pending'))
    if not any(notification_targets(state, state['managers']['team'])):
        raise ValueError(board_text('telegram.team_recipient_required'))
    async with httpx.AsyncClient(timeout=5) as client:
        check = await client.get('http://hermes-client:8765/status',
                                 headers={'Authorization': 'Bearer ' + state['client_hermes_key']})
        check.raise_for_status()
        if not check.json().get('connected'):
            raise ValueError(board_text('telegram.client_login_required'))


@app.post('/hooks/max/{role}/{bot}')
async def max_webhook(request: Request, role: Literal['staff', 'client'], bot: str):
    secret = request.headers.get('x-max-bot-api-secret', '')
    max_bots.authorize(store.read()['max_bots'][role], bot, secret)
    update = await json_body(request, BODY_LIMIT)
    max_bots.capture(store, role, bot, secret, update)
    wake = request.app.state.staff_wake if role == 'staff' else request.app.state.customer_wake
    wake.set()
    if role == 'client' and getattr(request.app.state, 'invitation_wake', None):
        request.app.state.invitation_wake.set()
    return {'ok': True}


@app.get('/board/api/site')
def site_settings(request: Request):
    require_owner(request)
    return site_catalog.public()


@app.post('/board/api/site')
async def save_site_settings(request: Request):
    require_owner(request)
    try:
        return await site_catalog.save_settings(await request.json())
    except SiteConflict as error:
        raise HTTPException(409, str(error)) from None


@app.post('/board/api/site/sync')
async def site_sync_now(request: Request):
    require_owner(request)
    site_catalog.request_sync()
    return {'scheduled': True}


@app.get('/board/api/site/plans')
def site_journal(request: Request):
    # Read-only journal of ChatGPT site plans; confirmation happens only in ChatGPT.
    require_owner(request)
    return {'plans': site_plans.journal()}


@app.post('/board/api/hermes/{kind}')
async def hermes_control(kind: str, request: Request, role: str = 'staff'):
    require_owner(request)
    if kind not in ('login', 'cancel', 'disconnect'):
        raise HTTPException(404)
    s = store.read()
    if role not in ('staff', 'client'):
        raise HTTPException(404)
    host, api_key = ('hermes', s['hermes_key']) if role == 'staff' else ('hermes-client', s['client_hermes_key'])
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(f'http://{host}:8765/' + kind, headers={'Authorization': 'Bearer ' + api_key})
        if r.status_code == 409:
            raise HTTPException(409, board_text('model.wait'))
        r.raise_for_status()
        return r.json()


@app.post('/board/api/assistant')
async def assistant(request: Request):
    require_owner(request)
    data = await request.json()
    return await ask_assistant(data, 'board', OWNER)


async def ask_assistant(data, surface, person):
    message = str(data.get('message', '')).strip()
    session = str(data.get('session', ''))
    if not message or len(message) > 8000 or not re.fullmatch(r'[a-f0-9-]{36}', session):
        raise ValueError(board_text('staff_chat.invalid'))
    s = store.read()
    async with httpx.AsyncClient(timeout=240) as client:
        r = await client.post('http://hermes:8642/v1/chat/completions',
            headers={'Authorization': 'Bearer ' + s['hermes_key'], 'X-Hermes-Session-Key': surface + ':' + person + ':' + session,
                     'X-Hermes-Session-Id': surface + '-' + __import__('hashlib').sha256((person + ':' + session).encode()).hexdigest()[:32]},
            json={'model': 'hermes-agent', 'messages': [{'role': 'user', 'content': message}], 'stream': False})
        if not r.is_success:
            raise ValueError(board_text('staff_chat.incomplete'))
        result = r.json()
        return {'reply': result['choices'][0]['message'].get('content', '')}


app.include_router(paseo_agenda.router(lambda: store, calendar_window, calendar_events, apply_action, ask_assistant, json_body))


@app.get('/internal/agenda')
def internal_agenda(request: Request, day: str | None = None, days: int = 1, manager: str | None = None):
    require_service(request)
    return agenda(day, days, manager)


@app.post('/internal/actions/{kind}')
async def internal_action(kind: str, request: Request):
    require_service(request)
    return await run_in_threadpool(action, kind, await request.json())


@app.get('/internal/site/search')
async def internal_site_search(request: Request, query: str = '', kind: Literal['all', 'product', 'work', 'knowledge'] = 'all',
                               source: Literal['all', 'site', 'kp'] = 'all', limit: int = 10):
    require_service(request)
    if len(query) > 1000 or not 1 <= limit <= 20:
        raise ValueError('Запрос — до 1000 символов, limit — от 1 до 20.')
    site = site_catalog.search(query, kind=kind, owner=True, limit=limit) if source != 'kp' else []
    kp = [c | {'source': 'kp'} for c in await catalog.search(query, kind=kind, owner=True, limit=limit)] \
        if source != 'site' else []
    if kind == 'all':
        # As for customers: site cards first, but up to a third of a mixed search stays for КП works and products.
        site = site[:limit - min(len(kp), limit // 3)]
    return {'items': (site + kp)[:limit], 'kind': kind, 'source': source, 'site': site_catalog.info(),
            'instruction': 'source=site — опубликованный товар сайта: точная цена pricing.low за шт., НДС в pricing.tax, '
                           'ссылка url. stale=true — снимок сайта старше часа: предупреди и сверь цену на сайте. '
                           'source=kp — проверенный ориентир из прошлых КП, цена всегда диапазон. '
                           'Суммы считай только catalog_estimate. Наличие и сроки поставки подтверждает менеджер.'}


@app.post('/internal/site/estimate')
async def internal_site_estimate(request: Request):
    require_service(request)
    payload = await request.json()
    if not isinstance(payload, dict) or set(payload) != {'items'}:
        raise ValueError('Передайте только список позиций items.')
    return {**await catalog.estimate(payload['items'], owner=True), 'site': site_catalog.info()}


@app.get('/internal/site/reference')
def internal_site_reference(request: Request, category: str | None = None):
    require_service(request)
    if category is not None and len(category) > 200:
        raise ValueError('Слишком длинный slug категории.')
    return site_catalog.reference(category)


async def owner_call(call, *args):
    try:
        return await call(*args)
    except PlanConflict as error:
        raise HTTPException(409, str(error)) from None


# Owner site tools: only the owner's ChatGPT surface (memory/site_owner_tools.py) calls these routes.
@app.post('/internal/site/owner/lookup')
async def owner_site_lookup(request: Request):
    require_service(request)
    return await site_plans.lookup(await json_body(request))


@app.post('/internal/site/owner/images')
async def owner_site_image(request: Request):
    require_service(request)
    try:
        return await site_plans.attach(request.stream())
    except OverflowError:
        raise HTTPException(413, 'Фото больше допустимого размера.') from None


@app.post('/internal/site/owner/preview')
async def owner_site_preview(request: Request):
    require_service(request)
    return await owner_call(site_plans.preview, await json_body(request))


@app.post('/internal/site/owner/apply')
async def owner_site_apply(request: Request):
    require_service(request)
    return await owner_call(site_plans.apply, await json_body(request))


@app.get('/internal/site/owner/status')
async def owner_site_status(request: Request, plan_id: str = ''):
    require_service(request)
    return await site_plans.status(plan_id)


@app.get('/agent-config/{role}')
def agent_config(role: str, request: Request):
    s = store.read()
    if role not in ('staff', 'client'):
        raise HTTPException(404)
    expected = s['board_key'] if role == 'staff' else s['client_key']
    if not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + expected):
        raise HTTPException(401)
    return {'role': role, 'revision': s['hermes_revision'] if role == 'staff' else s['client_revision'],
            'model_choice': model_info(s, role)['model_choice'],
            'prompt': prompt_info(s, role)['prompt'],
            'token': s['telegram']['token'] if role == 'staff' else '',
            'allowed_users': s['telegram']['allowed_users'] if role == 'staff' else [],
            'api_key': s['hermes_key'] if role == 'staff' else s['client_hermes_key'],
            'timezone': s['timezone']}


@app.get('/client/knowledge')
async def client_knowledge(request: Request, query: str = '', kind: Literal['all', 'product', 'work', 'knowledge'] = 'all'):
    s = store.read()
    if not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + s['client_key']):
        raise HTTPException(401)
    if len(query) > 1000:
        raise ValueError('Слишком длинный запрос.')
    # Fresh published site cards first, then the filtered КП bank; neither is client-writable.
    return {'items': site_catalog.client_items(query, kind, await catalog.search(query, kind=kind)), 'kind': kind,
            'instruction': 'Это проверенные сведения только для чтения. source=site — товар, опубликованный на сайте компании: '
                           'точная цена сайта и ссылка url; наличие и срок поставки подтверждает менеджер. '
                           'source=kp — автоматически отфильтрованный ориентир из прошлых КП, цена — диапазон. '
                           'product — оборудование или материалы; work — только работы. '
                           'Модель и мощность в work описывают применимость работы, а не предлагаемое оборудование. '
                           'Типоразмер не является названием модели. Наличие монтажной услуги не подтверждает подбор оборудования. '
                           'Если сведений недостаточно, уточните вопрос у менеджера. Ориентир цены не является окончательным КП.'}


@app.post('/client/estimate')
async def client_estimate(request: Request):
    if not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + store.read()['client_key']):
        raise HTTPException(401)
    body = await request.body()
    if len(body) > 16000:
        raise HTTPException(413)
    try:
        payload = json.loads(body)
        if not isinstance(payload, dict) or set(payload) != {'items'}:
            raise ValueError('Передайте только список позиций items.')
        return await catalog.estimate(payload['items'])
    except (ValueError, TypeError):
        raise HTTPException(400, 'Проверьте позиции каталога и количества. Цены заданы каталогом.') from None
