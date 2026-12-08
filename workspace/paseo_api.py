"""Paseo UI/worker API. Browser approval alone uses the existing owner session."""
import re
import json
import hmac
from html import escape
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from panel_i18n import catalog as translations
from panel_i18n.web import preferred_language

from workspace.messengers import for_lead
from workspace import paseo_access as a, paseo_jobs as jobs, paseo_files as files, telegram_inbox as inbox
from workspace.paseo_clients import directory
from workspace import paseo_distribution, paseo_memory, paseo_originals, memory_events, parties
from workspace import correspondence, dialog_attachments as attachments, dialog_queue
from workspace import import_workbooks, paseo_products, product_import, site_editor


def token(request):
    return request.headers.get('authorization', '')


def revision(data):
    v = data.get('revision')
    if type(v) is not int or not 0 <= v < 2**53:
        a.fail(400, 'invalid_revision')
    return v


def router(get_store, require_owner, json_body, get_site_catalog):
    r = APIRouter()

    r.include_router(paseo_distribution.router(lambda: get_store().root / 'paseo-releases'))
    r.include_router(site_editor.router(get_store, require_owner, json_body))

    @r.get('/paseo/attach')
    def chooser(request: Request, lang: str = '', kind: str = ''):
        locale = preferred_language(lang.lower().split('-')[0], request.headers.get('accept-language', ''))
        words = translations('board', locale)
        def label(key):
            prefix = 'paseo.workbook_' if kind == 'workbook' and key in ('title', 'hint', 'done', 'size') else 'paseo.attachment_'
            return escape(words[prefix + key], quote=True)
        input_attrs = 'accept=".xlsx" data-workbook="1"' if kind == 'workbook' else ''
        return HTMLResponse(f"""<!doctype html><html lang="{locale}"><meta charset="utf-8">
            <meta name="viewport" content="width=device-width,initial-scale=1"><title>{label('title')}</title>
            <style>body{{font:1rem system-ui;max-width:28rem;margin:10vh auto;padding:1rem;color-scheme:light dark}}
            input,button{{font:inherit;margin:1rem 0;max-width:100%}}button{{padding:.5rem 1rem}}</style>
            <main><h1>{label('title')}</h1><p>{label('hint')}</p><input type="file" id="file" {input_attrs} aria-label="{label('title')}">
            <p role="status" id="status" data-done="{label('done')}" data-error="{label('error')}"
            data-size="{label('size')}" data-busy="{label('busy')}"></p></main>
            <script src="/paseo/attachment-picker.js" defer></script></html>""",
            headers={'Content-Language': locale})

    @r.get('/paseo/attachment-picker.js')
    def chooser_script():
        return FileResponse(Path(__file__).parent / 'static/attachment-picker.js', media_type='application/javascript')

    # This endpoint accepts only a one-use, upload-only capability. No ambient cookies or station credentials.
    cors = {'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Methods': 'POST',
            'Access-Control-Allow-Headers': 'Authorization, Content-Type, X-Filename'}

    @r.options('/paseo/attachment-upload')
    @r.options('/paseo/workbook-upload')
    def upload_options():
        return Response(status_code=204, headers=cors)

    @r.post('/paseo/workbook-upload')
    async def upload_price_workbook(request: Request):
        bearer = re.fullmatch(r'Upload ([A-Za-z0-9_-]{43})', token(request))
        if not bearer:
            a.fail(401, 'attachment_unavailable')
        await import_workbooks.receive(get_store(), bearer[1], unquote(request.headers.get('x-filename', '')), request.stream())
        return Response(status_code=204, headers=cors)

    @r.post('/paseo/api/import-workbooks/{action}')
    async def import_workbook(action: str, request: Request):
        store = get_store()
        data = await json_body(request, 1024)
        with store.transaction() as s:
            person, device = a.identity(s, token(request))
            if action == 'begin':
                return import_workbooks.begin(store, s, person, device)
            binding, _ = import_workbooks.owner(s, person, device)
            if not isinstance(data, dict) or not isinstance(data.get('id'), str):
                a.fail(422, 'import_invalid')
            row = import_workbooks.owned(store, s, binding, data['id'])
            if action == 'status':
                return {k: row[k] for k in ('name', 'sheets')}
            if action == 'discard':
                row['until'] = 0
                import_workbooks.prune(store, s)
                return {'ok': True}
            a.fail(404, 'import_missing')

    @r.post('/paseo/attachment-upload')
    async def upload_dialog_file(request: Request):
        bearer = re.fullmatch(r'Upload ([A-Za-z0-9_-]{43})', token(request))
        if not bearer:
            a.fail(401, 'attachment_unavailable')
        store, grant = get_store(), bearer[1]
        with store.transaction() as s:
            attachments.upload_grant(s, grant)
        name = attachments.filename(unquote(request.headers.get('x-filename', '')))
        body = await file_body(request)
        with store.transaction() as s:
            attachments.receive(store, s, grant, name, body)
        return Response(status_code=204, headers=cors)

    @r.post('/paseo/api/dialog-attachments/{operation}')
    async def dialog_attachment(request: Request, operation: str):
        store, auth = get_store(), token(request)
        data = await json_body(request, 4096)
        if not isinstance(data, dict) or not re.fullmatch('[a-f0-9]{24}', str(data.get('dialog', ''))):
            a.fail(400, 'invalid_request')
        dialog, key = data['dialog'], data.get('id', '')
        if not isinstance(dialog, str) or not isinstance(key, str):
            a.fail(400, 'invalid_request')
        if operation == 'recall':
            return await correspondence.search(store, auth, dialog, data.get('query'))
        with store.transaction() as s:
            who, device = a.identity(s, auth)
            if operation == 'begin':
                lead = inbox.readable_dialog(s, who, device, dialog, data.get('window'))
                return attachments.begin(store, s, who, device, lead, data.get('window'))
            row = attachments.own(s, who, device, dialog, key)
            if operation == 'status':
                return attachments.status(row)
            if operation == 'discard' and row['state'] in ('empty', 'ready', 'unknown'):
                row['until'] = 0
                attachments.prune(store, s)
                return {'ok': True}
            a.fail(409, 'attachment_unavailable')

    @r.post('/internal/paseo/memory-event')
    async def memory_event(request: Request):
        body = await request.body()
        if len(body) > 65536 or not hmac.compare_digest(
                request.headers.get('x-hindsight-signature', ''), memory_events.signature(body)):
            a.fail(403, 'invalid_event')
        try:
            event = json.loads(body)
        except ValueError:
            a.fail(400, 'invalid_event')
        if (isinstance(event, dict) and event.get('bank_id') == paseo_memory.BANK
                and event.get('event') in memory_events.EVENTS and event.get('status') == 'completed'):
            directory.sources_changed()
        return {'ok': True}

    @r.api_route('/board/paseo/link', methods=['GET', 'POST'])
    async def link(request: Request):
        require_owner(request)
        q = request.query_params
        key, name, profile = a.proof(q.get('device')), a.clean(q.get('name')), a.role(q.get('profile'))
        check = a.proof(q.get('challenge'))
        if request.method == 'POST':
            form = parse_qs((await request.body()).decode('ascii', errors='ignore'))
            if not a.pairing_code_ok(key, form.get('code', [''])[0], check):
                a.fail(403, 'incorrect_pairing_code')
            with get_store().transaction() as s:
                a.register_owner(s, key, name, profile, q.get('binding'))
            body = '<h1>Компьютер подключён</h1><p>Вернитесь в Paseo и откройте рабочее место.</p>'
        else:
            body = ('<h1>Подключить компьютер владельца</h1><p>' + escape(name) + ' · ' + a.ROLES[profile] +
                    '</p><p>На этом компьютере будет доступ владельца. Введите восемь цифр, показанных в вашем Paseo.</p>'
                    '<form method="post"><label>Код из Paseo <input name="code" inputmode="numeric" '
                    'pattern="[0-9]{8}" maxlength="8" required></label> <button>Подключить</button></form>')
        # Caddy defaults to no-referrer. A native form POST would send Origin: null.
        # Send only the origin of this page, so the owner gate can verify the browser.
        return HTMLResponse('<!doctype html><html lang="ru"><head><meta charset="utf-8">'
                            '<meta name="referrer" content="strict-origin"><meta name="viewport" '
                            'content="width=device-width,initial-scale=1"><title>Paseo · ТопКлимат</title></head><body><main>'
                            + body + '</main></body></html>', headers={'Cache-Control': 'private, no-store'})

    def office_state(s, who, device):
        state = a.public_state(s, who, device)
        state['calendars'] = [{k: m[k] for k in ('id', 'name', 'archived')} for m in s['managers'].values()
                              if who['role'] in a.FULL and not m['archived']]
        state['jobs'] = [jobs.public(j) for j in reversed(a.registry(s)['jobs'].values()) if jobs.visible(s, who, j)][:200]
        return state

    @r.get('/paseo/api/status')
    def status(request: Request):
        with get_store().transaction() as s:
            return office_state(s, *a.identity(s, token(request)))

    @r.get('/paseo/api/resources')
    async def resources(request: Request):
        with get_store().transaction() as s:
            a.identity(s, token(request))
        try:
            return (await files.bridge('GET', 'resources', timeout=5)).json()
        except (httpx.HTTPError, OSError, ValueError):
            a.fail(503, 'metrics_unavailable')

    @r.get('/paseo/api/dialogs')
    def dialogs(request: Request):
        return inbox.conversations(get_store(), token(request))

    @r.get('/paseo/api/products')
    async def products(request: Request, q: str = Query('', max_length=160), page: int = Query(1, ge=1, le=5000),
                       publication: paseo_products.Publication | None = None, group_by: paseo_products.Grouping | None = None,
                       category: paseo_products.Slug | None = None):
        return await paseo_products.listing(get_store(), get_site_catalog(), token(request), publication, q, page,
                                            group_by=group_by, category=category)

    @r.get('/paseo/api/products/access')
    def product_access(request: Request):
        with get_store().transaction() as s:
            who, _ = a.identity(s, token(request))
            return paseo_products.access_settings(s, who)

    @r.get('/paseo/api/site-editor')
    def editor_context(request: Request, skills: bool = False):
        state = get_store().read()
        result = site_editor.actor(state, token(request))
        result['configured'] = bool(state.get('site_editor', {}).get('binding'))
        if skills:
            root = Path(__file__).resolve().parents[1] / 'chatgpt/skills'
            result['instructions'] = (root / 'topclimat58-site-code/SKILL.md').read_text(encoding='utf-8')
            result['backup_skill'] = (root / 'topclimat58-site-backup/SKILL.md').read_text(encoding='utf-8')
            result['content_skill'] = (root / 'topclimat58-site/SKILL.md').read_text(encoding='utf-8')
            result['content_import'] = (root / 'topclimat58-site/paseo-import.md').read_text(encoding='utf-8')
        return result

    @r.post('/paseo/api/product-import/{key}/{action}')
    async def import_products(key: str, action: str, request: Request):
        store, auth = get_store(), token(request)
        with store.transaction() as s:
            product_import.authorize(s, auth)
        limit = 4 * 1024 * 1024 if action == 'enrichment-preview' else (
            512 * 1024 if action in ('propose', 'price-preview', 'approve') else 32768)
        data = await json_body(request, limit)
        return await product_import.dispatch(store, get_site_catalog(), auth, key, action, data)

    @r.put('/paseo/api/product-import/{key}/photo/{agent}/{index}')
    async def import_photo(key: str, agent: str, index: int, request: Request, part: int = 0, sha: str = ''):
        return await product_import.receive_photo(get_store(), token(request), key, agent, index, request.stream(), part, sha)

    @r.post('/paseo/api/products/access')
    async def save_product_access(request: Request):
        data = await json_body(request, 2048)
        with get_store().transaction() as s:
            who, _ = a.identity(s, token(request))
            return paseo_products.save_access(s, who, data)

    @r.post('/paseo/api/products/{pk}/edit')
    async def edit_product(pk: int, request: Request):
        if pk < 1:
            a.fail(400, 'invalid_request')
        data = await json_body(request, 4096)
        return await paseo_products.edit(get_store(), get_site_catalog(), token(request), pk, data)

    @r.get('/paseo/api/waiting')
    def waiting(request: Request, count_only: bool = False):
        return inbox.waiting_dialogs(get_store(), token(request), count_only)

    @r.get('/paseo/api/unread')
    def unread(request: Request):
        return inbox.unread_count(get_store(), token(request))

    @r.get('/paseo/api/dialog-shortcuts')
    def dialog_shortcuts(request: Request):
        with get_store().transaction() as s:
            who, _ = a.identity(s, token(request))
            return inbox.shortcuts(s, who)

    @r.get('/paseo/api/dialogs/{lead_id}')
    def dialog(request: Request, lead_id: str, before: int | None = None):
        if before is not None and not 1 <= before <= 2**53 - 1:
            a.fail(400, 'invalid_cursor')
        return inbox.detail(get_store(), token(request), lead_id, before, request.headers.get('x-dialog-window'))

    @r.post('/paseo/api/dialogs/{lead_id}/draft')
    async def draft(request: Request, lead_id: str):
        from workspace.customer_replies import operator_draft
        data = await json_body(request, 1024)
        if set(data) != {'window', 'revision'}:
            a.fail(400, 'invalid_request')
        return await operator_draft(get_store(), token(request), lead_id, data['window'], revision(data))

    @r.get('/paseo/api/clients')
    async def clients(request: Request, overview: bool = False):
        store = get_store()
        with store.transaction() as s:
            a.identity(s, token(request))
            config = parties.settings(s)
        rows = await directory.for_state(s)
        with store.transaction() as s:
            who, _ = a.identity(s, token(request))
            if parties.settings(s) != config:
                a.fail(409, 'companies_changed')
            rows = paseo_memory.archive_clients(s, rows)
            allowed = {lead.get('paseo_client') for lead in s['leads'].values() if a.can_view(who, lead)}
            scoped = {p['client'] for p in paseo_memory.projects(s).values()}
            visible_projects = {p['client'] for p in paseo_memory.projects(s).values() if paseo_memory.visible(s, who, p)}
        full = who['role'] in a.FULL
        cards = sorted((dict(v, has_projects=k in visible_projects) if full or k not in scoped
                       else dict(v, summary='', sources=0, last='', has_projects=k in visible_projects)
                       for k, v in rows.items() if full or k in allowed), key=lambda v: v['name'].casefold())
        return {'cards':cards, 'scan':directory.progress if full else None} if overview else cards

    @r.get('/paseo/api/companies')
    def get_companies(request: Request):
        with get_store().transaction() as s:
            a.admin(a.identity(s, token(request))[0])
            return parties.settings(s)

    @r.post('/paseo/api/companies')
    async def save_companies(request: Request):
        data = await json_body(request, 65536)
        with get_store().transaction() as s:
            a.admin(a.identity(s, token(request))[0])
            previous = parties.settings(s)
            result = parties.save(s, data)
        if result != previous:
            directory.sources_changed()
        return result

    @r.get('/paseo/api/archive')
    def archive(request: Request):
        return paseo_memory.archive_index(get_store(), token(request))

    @r.get('/paseo/api/archive/{project}')
    async def archived_project(request: Request, project: str):
        try:
            return await paseo_memory.archive_summary(get_store(), token(request), project)
        except httpx.HTTPError:
            a.fail(503, 'memory_unavailable')

    @r.get('/paseo/api/clients/{client}/evidence')
    async def evidence(request: Request, client: str, dialog: str = ''):
        try:
            return await paseo_memory.card_detail(get_store(), token(request), client, dialog)
        except (httpx.HTTPError, OSError, ValueError):
            a.fail(503, 'memory_unavailable')

    @r.post('/paseo/api/client-files')
    async def client_files(request: Request):
        data = await json_body(request, 4096)
        try:
            return await paseo_originals.listing(get_store(), token(request), data)
        except (httpx.HTTPError, OSError, ValueError):
            a.fail(503, 'memory_unavailable')

    @r.get('/paseo/original/{ticket}')
    async def client_original(ticket: str):
        try:
            return await paseo_originals.download(get_store(), ticket)
        except HTTPException as error:
            status = error.status_code
        except httpx.HTTPStatusError as error:
            status = 404 if error.response.status_code == 404 else 503
        except (httpx.HTTPError, OSError, ValueError):
            status = 503
        message = ('Архив временно недоступен. Повторите загрузку из карточки в Paseo.' if status == 503 else
                   'Ссылка на файл больше не действует. Откройте список файлов в Paseo ещё раз.')
        return Response(message, status_code=status, media_type='text/plain',
                        headers={'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer'})

    @r.post('/paseo/api/memory/{operation}')
    async def memory_operation(request: Request, operation: str):
        data = await json_body(request, 8192)
        if not isinstance(data, dict) or not isinstance(data.get('client'), str):
            a.fail(400, 'invalid_request')
        store, auth = get_store(), token(request)
        try:
            if operation == 'query':
                return await paseo_memory.ask(store, auth, data)
            if operation == 'project' and isinstance(data.get('source'), str):
                return await paseo_memory.provision(store, data['client'], data.get('name'), data['source'], auth=auth)
            if operation == 'link' and isinstance(data.get('project'), str) and isinstance(data.get('dialog'), str):
                return paseo_memory.bind_dialog(store, auth, data['client'], data['project'], data['dialog'], revision(data))
            a.fail(400, 'invalid_request')
        except (httpx.HTTPError, OSError, ValueError):
            a.fail(503, 'memory_unavailable')

    @r.post('/paseo/api/{action}')
    async def change(request: Request, action: str):
        store, auth = get_store(), token(request)
        data = await json_body(request, 65536)
        if not isinstance(data, dict):
            a.fail(400, 'invalid_request')
        for field in ('person', 'job', 'device', 'client', 'department', 'kind', 'version', 'attachment'):
            if field in data and not isinstance(data[field], str):
                a.fail(400, 'invalid_request')
        lead_id = data.get('dialog', '')
        if not isinstance(lead_id, str):
            a.fail(400, 'invalid_request')
        if action == 'join':
            with store.transaction() as s:
                return a.redeem(s, data)
        if action == 'mark-read':
            return inbox.mark_read(store, auth, lead_id, data.get('person'), data.get('through'), data.get('window'))
        if action == 'dialog-pin':
            return inbox.pin_dialog(store, auth, lead_id, data.get('person'), data.get('pinned'))
        if action == 'dialog-window':
            result = inbox.dialog_window(store, auth, lead_id, data)
            wake = getattr(request.app.state, 'customer_wake', None)
            if result['status'] == 'closed' and wake:
                wake.set()
            return result
        if action == 'presence':
            with store.transaction() as s:
                who, device = a.station_presence(s, auth, data.get('installation'))
                return office_state(s, who, device) if data.get('with_state') is True else {'ok': True}
        if action == 'mode':
            mode = data.get('mode')
            if mode not in ('auto', 'operator'):
                a.fail(400, 'invalid_request')
            result = inbox.set_mode(store, auth, lead_id, revision(data), mode, data.get('window'))
            wake = getattr(request.app.state, 'customer_wake', None)
            if mode == 'auto' and wake:
                wake.set()
            return result
        if action == 'reply':
            text = data.get('text')
            if not isinstance(text, str) or not (text.strip() or data.get('attachment') or data.get('job')) or len(text) > 4096:
                a.fail(400, 'invalid_text')
            return await inbox.operator_reply(store, auth, lead_id, revision(data), text.strip(),
                                              data.get('department'), data.get('job',''), data.get('version',''), data.get('window'),
                                              data.get('attachment', ''))
        if action == 'link-client' and data.get('client'):
            with store.transaction() as s:
                who, _ = a.identity(s, auth)
                a.admin(who)
                config = parties.settings(s)
            available = await directory.for_state(s)
        with store.transaction() as s:
            who, device = a.identity(s, auth)
            if action == 'link-client' and data.get('client') and parties.settings(s) != config:
                a.fail(409, 'companies_changed')
            p = a.registry(s)
            if action == 'attachment-link':
                inbox.readable_dialog(s, who, device, lead_id, data.get('window'))
                preview = data.get('preview', False)
                if type(preview) is not bool:
                    a.fail(400, 'invalid_request')
                row = attachments.available(s, data.get('attachment', ''), preview)
                if row['dialog'] != lead_id:
                    a.fail(404, 'attachment_unavailable')
                ticket = a.issue_ticket(a.active_tickets(s), who, device, attached=row['id'], preview=preview, window=data.get('window'))
                return {'path': '/paseo/result/' + ticket}
            if action == 'dismiss-waiting':
                return inbox.dismiss_waiting(s, who, lead_id, data)
            if action == 'open-workspace':
                return files.open_workspace(s, who, device, lead_id, data.get('workspace'))
            if action == 'invite':
                return a.invite(s, who, data.get('name'), data.get('role'), data.get('person'))
            if action in ('pdf-link', 'version-link'):
                job = files.target_for(s, who, data.get('job'))
                extra = {}
                if action == 'version-link':
                    kind = data.get('format')
                    if kind not in ('dwg', 'pdf'):
                        a.fail(400, 'invalid_format')
                    job = files.version_owner(s, job, data.get('version'))
                    v = files.version_for(job, data.get('version'), kind)
                    if v['state'] != 'ready':
                        a.fail(409, 'original_pending')
                    extra = {'version': v['id'], 'format': kind}
                elif job['status'] != 'ready':
                    a.fail(409, 'pdf_unavailable')
                ticket = a.issue_ticket(a.active_tickets(s), who, device, job=job['id'], **extra)
                return {'path':'/paseo/result/'+ticket}
            if action == 'revoke':
                a.revoke(s, who, data.get('person'))
            elif action == 'revoke-device':
                if data.get('device') != device['id']:
                    a.admin(who)
                for d in p['devices'].values():
                    if d['id'] == data.get('device'):
                        d['revoked'] = True
                        d['revoked_through'] = p.get('registration_seq', 0)
            elif action in ('assign', 'link-client'):
                a.admin(who)
                if action == 'link-client' and data.get('client') and data['client'] not in paseo_memory.archive_clients(s, available):
                    a.fail(404, 'client_missing')
                lead = a.visible_lead(s, who, lead_id)
                if revision(data) != lead.get('inbox_revision', 0):
                    a.fail(409, 'dialog_changed')
                if action == 'assign':
                    if lead.get('operator_delivery', {}).get('status') == 'sending':
                        a.fail(409, 'send_in_progress')
                    person = data.get('person', '')
                    if person and (person not in p['people'] or p['people'][person].get('revoked')):
                        a.fail(400, 'person_unavailable')
                    if lead.get('paseo_assignee') and not person:
                        lead.pop('queue_dismissed', None)
                    lead['paseo_assignee'] = person
                    if person:
                        dialog_queue.checkpoint(lead)
                    if not lead.get('operator_request'):
                        lead.pop('waiting_window', None)
                else:
                    if lead.get('paseo_client', '') != data.get('client', ''):
                        lead.pop('paseo_project', None)
                    lead['paseo_client'] = data.get('client','')
                inbox.touch(lead)
            elif action == 'job':
                return jobs.create(s, who, device, data)
            elif action == 'pulse':
                return jobs.pulse(s, who, device, data.get('capabilities'))
            elif action == 'job-error':
                job = jobs.verify_worker(s, who, device, data.get('job'), data.get('lease'))
                job.update(status='failed', error='adapter_failed')
            else:
                a.fail(404, 'unknown_action')
        return {'ok': True}

    def ticket_job(store, ticket):
        with store.transaction() as s:
            entry, who, _ = a.ticket_identity(s, ticket)
            if 'job' not in entry:
                a.fail(404, 'ticket_expired')
            return entry, files.target_for(s, who, entry['job'])

    @r.get('/paseo/result/{ticket}')
    async def download(ticket: str):
        store = get_store()
        headers = {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer'}
        def dialog_file():
            with store.transaction() as s:
                entry, who, device = a.ticket_identity(s, ticket)
                if 'attached' not in entry:
                    return None
                preview = entry.get('preview', False)
                row = attachments.available(s, entry['attached'], preview)
                inbox.readable_dialog(s, who, device, row['dialog'], entry.get('window'))
                return row, preview
        attached = dialog_file()
        if attached:
            row, preview = attached
            payload = await attachments.original(store, row, preview)
            dialog_file()
            mime = 'image/jpeg' if preview else row.get('mime', 'application/octet-stream')
            disposition = 'inline' if mime.startswith('image/') else 'attachment'
            name = 'preview.jpg' if preview else row['name']
            headers.update({'Content-Disposition': disposition + "; filename*=UTF-8''" + quote(name, safe=''),
                            'Content-Security-Policy': "sandbox; default-src 'none'"})
            return Response(payload, media_type=mime, headers=headers)
        entry, job = ticket_job(store, ticket)
        if 'version' in entry:
            kind = entry['format']
            v = files.version_for(job, entry['version'], kind)
            payload = await files.read_original(v, kind)
            ticket_job(store, ticket)  # Recheck access after reading across services.
            basename = v['name'].rsplit('.', 1)[0] + '-v' + str(v['number']) + '.' + kind
            disposition = 'inline' if kind == 'pdf' else 'attachment'
            headers['Content-Disposition'] = disposition + "; filename*=UTF-8''" + quote(basename, safe='')
            return Response(payload, media_type='application/pdf' if kind == 'pdf' else 'application/octet-stream', headers=headers)
        headers['Content-Disposition'] = 'inline; filename="result.pdf"'
        return Response(jobs.read_pdf(store, job), media_type='application/pdf', headers=headers)

    @r.get('/paseo/api/jobs/{job_id}/pdf')
    def pdf(request: Request, job_id: str):
        store = get_store()
        with store.transaction() as s:
            who, _ = a.identity(s, token(request))
            data = jobs.read_pdf(store, jobs.job_for(s, who, job_id))
        return Response(data, media_type='application/pdf')

    async def file_body(request):
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > jobs.MAX_FILE:
                a.fail(413, 'file_too_large')
            body.extend(chunk)
        return body

    @r.get('/paseo/api/jobs/{job_id}/files')
    def order_files(request: Request, job_id: str):
        with get_store().transaction() as s:
            who, _ = a.identity(s, token(request))
            job = files.target_for(s, who, job_id)
            lead = a.visible_lead(s, who, job['dialog'])
            return {'name': lead['name'], 'files': files.by_dialog(s, lead['id'])}

    @r.post('/paseo/api/jobs/{job_id}/versions')
    async def reserve_version(request: Request, job_id: str):
        spec = await json_body(request, 4096)
        if not isinstance(spec, dict):
            a.fail(400, 'invalid_version')
        with get_store().transaction() as s:
            who, device = a.identity(s, token(request))
            job = files.worker_job(s, who, device, job_id)
            return files.receipt(files.reserve(s, job, spec.get('series'), spec.get('name'), spec.get('pdf'), spec.get('dwg')))

    @r.put('/paseo/api/jobs/{job_id}/versions/{version}/{kind}')
    async def upload_part(request: Request, job_id: str, version: str, kind: str):
        store = get_store()
        def target(s):
            who, device = a.identity(s, token(request))
            job = files.worker_job(s, who, device, job_id)
            owner = files.version_owner(s, job, version)
            return owner, files.version_for(owner, version, kind)
        with store.transaction() as s:
            target(s)
        body = await file_body(request)
        with store.transaction() as s:
            job, v = target(s)
            return files.receive(store, job, v, kind, body)

    @r.put('/paseo/api/jobs/{job_id}/pdf')
    async def upload(request: Request, job_id: str):
        store, auth = get_store(), token(request)
        lease = request.headers.get('x-job-lease', '')
        with store.transaction() as s:
            who, device = a.identity(s, auth)
            jobs.verify_worker(s, who, device, job_id, lease)
        body = await file_body(request)
        with store.transaction() as s:
            who, device = a.identity(s, auth)
            return jobs.complete(store, s, who, device, job_id, lease, body)

    @r.get('/paseo/api/jobs/{job_id}/input')
    async def source(request: Request, job_id: str):
        with get_store().transaction() as s:
            who, device = a.identity(s, token(request))
            job = jobs.verify_worker(s, who, device, job_id, request.headers.get('x-job-lease', ''))
            lead = a.visible_lead(s, who, job['dialog'])
            cfg = inbox.client_config(s, lead)
            if not inbox.writable(lead, cfg) or not job.get('source'):
                a.fail(409, 'dwg_required')
            file_id, key = job['source']['file'], cfg['token']
        adapter = for_lead(lead)
        async with adapter.client(25) as http:
            try:
                data = await adapter.read_drawing(http, key, file_id, lead['chat_id'], jobs.MAX_FILE)
                if not re.match(b'AC10[0-9][0-9]', data):
                    raise ValueError()
            except (httpx.HTTPError, KeyError, ValueError, TypeError):
                a.fail(409, 'dwg_unavailable')
        return Response(bytes(data), media_type='application/octet-stream')

    return r

