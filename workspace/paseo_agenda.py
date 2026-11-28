"""The Today screen uses the board's calendar and records, scoped to the signed-in person."""
import hashlib
import json
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from panel_i18n import board_text
from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from workspace import paseo_access as access, telegram_inbox as inbox
from workspace.dav import instant
from workspace.state import manager_create


def fields(row, keys):
    return {k: row[k] for k in keys.split() if k in row}


def calendars(s, who):
    if who['role'] in access.FULL:
        return s['managers']
    key = who.get('agenda_manager')
    manager = s['managers'].get(key)
    return {key: manager} if manager and not manager['archived'] else {}


def read_agenda(s, who, day, days, manager, window, events):
    full = who['role'] in access.FULL
    allowed = calendars(s, who)
    if manager and manager not in allowed:
        access.fail(403, 'agenda_denied')
    selected = {manager: allowed[manager]} if manager else allowed
    if (day and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day)) or days not in (1, 7):
        access.fail(400, 'agenda_invalid')
    day = day or datetime.now(ZoneInfo(s['timezone'])).date().isoformat()
    start, end = window(day, days, s['timezone'])
    rows = events(s, start, end, selected.values()) if selected else []
    tasks = [fields(t, 'id title manager_id manager_name due') for t in s['tasks'].values()
             if t['manager_id'] in selected and not t['done'] and instant(t['due']) < end]
    deals = [fields(d, 'id name client stage manager_id manager_name followup notes updated_at') for d in s['deals'].values()
             if d['manager_id'] in selected and d['stage'] not in ('won', 'lost')]
    leads = []
    for lead in s['leads'].values():
        if not lead.get('chat_id') or not access.can_view(who, lead) or (manager and lead.get('manager_id') != manager):
            continue
        messages = lead.get('messages', [])
        leads.append({**fields(lead, 'id name status manager_id manager_name needs_attention'),
                      'preview': messages[-1]['text'][:240] if messages else '',
                      'revision': lead.get('inbox_revision', 0), 'assignee': lead.get('paseo_assignee', ''),
                      'reply': fields(lead.get('reply') or {}, 'status reason at')})
    leads.sort(key=lambda lead: not lead.get('needs_attention'))
    return {'date': day, 'timezone': s['timezone'], 'full': full, 'until': end.isoformat(),
            'managers': [fields(m, 'id name archived') for m in allowed.values()],
            'events': rows, 'tasks': sorted(tasks, key=lambda t: instant(t['due'])), 'deals': deals, 'leads': leads,
            'memory_pending': len(s['memory_queue']) if full else None}


# Validate the public form independently of the RPC client. Calendar/registry internals receive only these keys.
FORMS = {
    'event_save': ('manager title start end', 'location description resource etag all_day'),
    'event_delete': ('manager resource etag', ''),
    'task_create': ('manager title due', ''),
    'task_complete': ('id', ''),
    'deal_save': ('manager name stage', 'id revision notes client followup'),
    'lead_handoff': ('id revision manager', 'person'),
    'lead_seen': ('id revision', ''),
    'calendar_link': ('person manager', ''),
    'calendar_create': ('person', ''),
}


def execute(s, who, kind, data, key, apply):
    if not isinstance(kind, str) or kind not in FORMS or not isinstance(data, dict):
        access.fail(400, 'invalid_request')
    required, optional = (v.split() for v in FORMS[kind])
    if set(required) - data.keys() or data.keys() - set(required + optional):
        access.fail(400, 'invalid_request')
    for field, value in data.items():
        if field == 'all_day' and type(value) is bool:
            continue
        if field == 'revision' and kind.startswith('lead_') and type(value) is int:
            continue
        if field == 'all_day' or not isinstance(value, str) or len(value) > 8000:
            access.fail(400, 'invalid_request')
    data = dict(data)
    allowed = calendars(s, who)
    if kind in ('calendar_link', 'calendar_create'):
        access.admin(who)
        person = access.registry(s)['people'].get(data['person'])
        if not person or person.get('revoked') or person['role'] in access.FULL:
            access.fail(404, 'person_unavailable')
        manager = data.get('manager', '')
        if kind == 'calendar_create':
            if person.get('agenda_manager') in s['managers']:
                access.fail(409, 'agenda_changed')
            manager = manager_create(s, person['name'])['id']
        if manager and (manager not in allowed or allowed[manager]['archived']):
            access.fail(400, 'agenda_manager_missing')
        person['agenda_manager'] = manager
        return
    if 'manager' in data and data['manager'] not in allowed:
        access.fail(403, 'agenda_denied')
    if kind == 'task_complete':
        task = s['tasks'].get(data['id'])
        if not task or task['manager_id'] not in allowed:
            access.fail(404, 'agenda_missing')
        if task['done']:
            return
        data = {'name': task['id']}
    elif kind == 'deal_save':
        record = data.pop('id', '')
        revision = data.pop('revision', '')
        if record:
            deal = s['deals'].get(record)
            if not deal or deal['manager_id'] not in allowed:
                access.fail(404, 'agenda_missing')
            if deal['updated_at'] != revision:
                access.fail(409, 'agenda_changed')
        data['record_id'] = record
    elif kind.startswith('lead_'):
        lead = access.visible_lead(s, who, data['id'])
        if kind == 'lead_handoff':
            access.admin(who)
            if 'person' in data:
                recipient = data.pop('person')
                employee = access.registry(s)['people'].get(recipient)
                if recipient and (not employee or employee.get('revoked')):
                    access.fail(400, 'person_unavailable')
                lead['paseo_assignee'] = recipient
        if lead.get('inbox_revision', 0) != data.pop('revision'):
            access.fail(409, 'agenda_changed')
        inbox.touch(lead)
    elif kind == 'event_save':
        if ('etag' in data) != ('resource' in data) or ('resource' in data and not (data['etag'] and data['resource'])):
            access.fail(400, 'invalid_request')
        if 'resource' not in data:
            data['create_resource'] = hashlib.sha256((who['id'] + ':' + key).encode()).hexdigest()[:32] + '.ics'
    elif kind == 'event_delete':
        data['single_only'] = True
    apply(s, kind, data)


def router(get_store, window, events, apply, ask, json_body):
    r = APIRouter(prefix='/paseo/api/agenda')

    @r.get('')
    def today(request: Request, day: str = '', days: int = 1, manager: str = ''):
        s = get_store().read()
        who, _ = access.identity(s, request.headers.get('authorization', ''))
        try:
            return read_agenda(s, who, day, days, manager, window, events)
        except httpx.HTTPError:
            access.fail(503, 'agenda_unavailable')
        except (ValueError, OverflowError):
            access.fail(400, 'agenda_invalid')

    def mutate(auth, body):
        with get_store().transaction() as s:
            who, _ = access.identity(s, auth)
            if not isinstance(body, dict) or set(body) != {'kind', 'data', 'request_id'}:
                access.fail(400, 'invalid_request')
            key = body.get('request_id')
            if not isinstance(key, str) or not re.fullmatch('[a-f0-9]{32}', key):
                access.fail(400, 'invalid_request')
            history = access.registry(s).setdefault('agenda_requests', {})
            stamp = time.time()
            for old in [k for k, v in history.items() if v['at'] < stamp - 86400]:
                del history[old]
            operation = who['id'] + ':' + key
            fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
            if operation in history:
                if history[operation]['hash'] != fingerprint:
                    access.fail(409, 'agenda_changed')
            else:
                try:
                    execute(s, who, body.get('kind'), body.get('data'), key, apply)
                except (ValueError, OverflowError) as error:
                    if str(error) in (board_text('calendar.conflict'), board_text('calendar.conflict_other_device')):
                        access.fail(409, 'agenda_conflict')
                    if str(error) == board_text('deals.ambiguous'):
                        access.fail(409, 'agenda_deal_name')
                    if str(error) == board_text('managers.unique_name'):
                        access.fail(409, 'agenda_calendar_name')
                    access.fail(400, 'agenda_invalid')
                except httpx.HTTPError:
                    access.fail(503, 'agenda_unavailable')
                history[operation] = {'hash': fingerprint, 'at': stamp}
        return {'ok': True}

    @r.post('/action')
    async def change(request: Request):
        body = await json_body(request)
        return await run_in_threadpool(mutate, request.headers.get('authorization', ''), body)

    @r.post('/assistant')
    async def assistant(request: Request):
        s = get_store().read()
        who, _ = access.identity(s, request.headers.get('authorization', ''))
        access.admin(who)
        body = await json_body(request)
        if not isinstance(body, dict) or not isinstance(body.get('message'), str) or not isinstance(body.get('session'), str):
            access.fail(400, 'invalid_request')
        return await ask(body, 'paseo', who['id'])

    return r
