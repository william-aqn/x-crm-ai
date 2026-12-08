"""Staff review of one SMS invitation, from a client card, a recording or a Paseo chat."""
import re
import time
import uuid
from urllib.parse import unquote

from fastapi import APIRouter, Request

from workspace import audio_share, call_followup as flow, parties, paseo_access as access, paseo_jobs, paseo_memory
from workspace.paseo_clients import directory


BASE = '/paseo/materials'


def ticket(request):
    match = re.fullmatch(r'Review ([A-Za-z0-9_-]{43})', request.headers.get('authorization', ''))
    if not match:
        access.fail(401, 'review_expired')
    return match[1]


def router(get_store, json_body):
    r = APIRouter()

    @r.post('/paseo/api/invitations/open')
    async def open_invitation(request: Request):
        auth, store = request.headers.get('authorization', ''), get_store()
        with store.transaction() as s:
            who, device = access.identity(s, auth)
            company_revision = parties.settings(s)['revision']
        data = await json_body(request, 16384)
        if not isinstance(data, dict):
            access.fail(400, 'invalid_review')
        kind, subject, draft = data.get('kind'), data.get('subject'), data.get('draft', '')
        if (kind not in ('audio', 'client', 'chat') or not isinstance(subject, str) or not 1 <= len(subject) <= 256
                or not isinstance(draft, str) or len(draft) > 3000 or not isinstance(data.get('context', ''), str)
                or len(data.get('context', '')) > 128):
            access.fail(400, 'invalid_review')
        if kind == 'audio' and not audio_share.ID.fullmatch(subject):
            access.fail(400, 'invalid_review')
        if kind == 'client':
            paseo_memory.select_projects(s, who, subject)
            cards = await directory.for_state(s)
        phone = flow.number(data['phone']) if data.get('phone') else ''
        channel = data.get('channel', '')
        if channel and (not isinstance(channel, str) or channel not in flow.CHANNELS):
            access.fail(400, 'invalid_review')
        with store.transaction() as s:
            who, device = access.identity(s, auth)
            client = customer = chat = ''
            if kind == 'audio':
                job = subject
            else:
                if kind == 'client':
                    paseo_memory.select_projects(s, who, subject)
                    card = paseo_memory.archive_clients(s, cards).get(subject)
                    if not card or parties.settings(s)['revision'] != company_revision:
                        access.fail(404, 'client_missing')
                    client, customer, chat = subject, card['name'], data.get('context', '')
                    if not phone and not chat:
                        phone = flow.client_phone(s, client, who)
                else:
                    chat = subject
                registration = access.digest(auth[7:])
                history = [row for row in flow.rows(s).values() if row['kind'] == kind and row['client'] == client
                           and row['chat'] == chat and row['registration'] == registration and row['until'] > time.time()
                           and flow.current_author(s, row)]
                job = history[-1]['id'] if history else str(uuid.uuid4())
            grant = flow.open_review(s, auth, job, draft, kind=kind, client=client, customer=customer, chat=chat,
                                     phone=phone, channel=channel)
        return {'token': grant}

    @r.get(BASE + '/review')
    def review(request: Request):
        with get_store().transaction() as s:
            return flow.view(s, flow.authorized(s, ticket(request)))

    @r.post(BASE + '/file')
    async def upload(request: Request):
        store, token = get_store(), ticket(request)
        with store.transaction() as s:
            row = flow.authorized(s, token)
            if row['state'] != 'draft':
                access.fail(409, 'review_changed')
        name = unquote(request.headers.get('x-filename', '')[:1024])
        revision = request.headers.get('x-review-revision', '')
        if not re.fullmatch(r'[0-9]{1,10}', revision):
            access.fail(400, 'invalid_review')
        data = bytearray()
        async for part in request.stream():
            if len(part) > paseo_jobs.MAX_FILE - len(data):
                access.fail(413, 'file_too_large')
            data.extend(part)
        with store.transaction() as s:
            row = flow.authorized(s, token)
            flow.add_file(store, row, int(revision), name, data)
            return flow.view(s, row)

    @r.post(BASE + '/{action}')
    async def change(action: str, request: Request):
        store, token = get_store(), ticket(request)
        data = await json_body(request, 16384)
        if not isinstance(data, dict):
            access.fail(400, 'invalid_review')
        if action == 'send':
            return await flow.submit(store, token, data)
        with store.transaction() as s:
            row = flow.authorized(s, token)
            if action == 'remove':
                flow.remove_file(row, data.get('revision'), data.get('id'))
            elif action == 'new' and row['kind'] == 'client' and row['state'] != 'draft':
                if (type(data.get('revision')) is not int or data['revision'] != row['revision']
                        or row['state'] in ('sms_sending', 'delivering', 'queued')):
                    access.fail(409, 'review_changed')
                _, who, device = access.ticket_identity(s, token)
                # Retrying the same action opens the same new draft. Other tabs keep their own review binding.
                new = flow.rows(s).get(row.get('successor'))
                if not new:
                    new_id = str(uuid.uuid4())
                    new = {k: row[k] for k in ('kind', 'person', 'device', 'registration', 'client',
                                               'customer', 'companies_revision', 'chat')}
                    new.update(id=new_id, state='draft', revision=0, message='', files=[], channel='',
                               phone=flow.client_phone(s, row['client'], who),
                               until=time.time()+flow.DAY)
                    flow.rows(s)[new_id] = new
                    row['successor'] = new_id
                return {**flow.view(s, new), 'ticket': flow.review_ticket(s, new, who, device)}
            else:
                flow.control(row, data.get('revision'), action)
            return flow.view(s, row)

    return r
