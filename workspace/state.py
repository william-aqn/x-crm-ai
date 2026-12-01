"""Small operational registry. Atomic transactions; calendar events live in CalDAV."""
import copy
import fcntl
import hashlib
import json
import os
import re
import secrets
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from workspace.messenger_sources import SOURCE_NAMES
from panel_i18n import board_text

import bcrypt

ROOT = Path(os.getenv('WORKSPACE_DATA', '/data'))
SITE_ORIGIN = 'https://xn--58-6kc5ajgimj2ah.xn--p1ai'


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic(path, data):
    tmp = path.with_name(path.name + '.' + secrets.token_hex(6))
    with tmp.open('x', encoding='utf-8') as f:
        os.chmod(tmp, 0o600)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


class Store:
    def __init__(self, root=ROOT):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / 'registry.json'

    @contextmanager
    def transaction(self):
        with (self.root / '.registry.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = json.loads(self.path.read_text()) if self.path.exists() else {
                'version': 1, 'managers': {}, 'deals': {}, 'tasks': {}, 'memory_queue': {},
                'notifications': {}, 'timezone': 'Europe/Moscow', 'telegram': {'token': '', 'allowed_users': []},
                'hermes_revision': 0,
            }
            original = copy.deepcopy(state)
            yield state
            if state != original or not self.path.exists():
                atomic(self.path, json.dumps(state, ensure_ascii=False, indent=2) + '\n')
                self.write_access(state)

    def read(self):
        with self.transaction() as state:
            return copy.deepcopy(state)

    def initialize(self):
        with self.transaction() as s:
            if 'dav_service_password' not in s:
                s['dav_service_password'] = secrets.token_urlsafe(36)
                s['dav_service_hash'] = bcrypt.hashpw(s['dav_service_password'].encode(), bcrypt.gensalt()).decode()
            if not s['managers']:
                s['managers']['team'] = {'id': 'team', 'name': 'Команда', 'login': 'team',
                    'color': '#e47c56', 'telegram_id': '', 'archived': False, 'password_hash': '', 'created_at': now()}
            if 'board_key' not in s:
                key_file = Path(os.getenv('WORKSPACE_KEY_FILE', '/run/secrets/workspace_key'))
                s['board_key'] = key_file.read_text().strip() if key_file.exists() else secrets.token_urlsafe(48)
            if 'display_key' not in s:
                s['display_key'] = secrets.token_urlsafe(40)
            if 'hermes_key' not in s:
                s['hermes_key'] = secrets.token_urlsafe(48)
            s.setdefault('client_hermes_key', secrets.token_urlsafe(48))
            key_file = Path('/run/secrets/workspace_client_key')
            s.setdefault('client_key', key_file.read_text().strip() if key_file.exists() else secrets.token_urlsafe(48))
            s.setdefault('client_telegram', {'token': '', 'enabled': False, 'username': ''})
            s.setdefault('max_bots', {role: {} for role in ('staff', 'client')})
            s.setdefault('client_cursor', 0)
            s.setdefault('client_revision', 0)
            s.setdefault('leads', {})
            s.setdefault('catalog', {'status': 'pending', 'items': []})
            # Site API tokens are owner secrets like Telegram tokens: never returned or sent to Hermes.
            site = s.setdefault('site', {})
            for key, value in {'origin': SITE_ORIGIN, 'reader_token': '', 'writer_token': '', 'tax': 'with_vat',
                               'writes_enabled': False, 'tokens': {}}.items():
                site.setdefault(key, value)
            s.setdefault('site_sync', {'status': 'not_configured'})
            # Statuses of owner site plans; their bodies and results live in /data/site/plans.
            s.setdefault('site_plans', {})
        # Repair derived files after an interrupted multi-file write.
        with self.transaction() as s:
            self.write_access(s)

    def write_access(self, s):
        if 'dav_service_hash' not in s:
            return
        users = ['board-service:' + s['dav_service_hash']]
        rights = '[service]\nuser = board-service\ncollection = .*\npermissions = RrWw\n\n[root]\nuser = .+\ncollection = \npermissions = R\n'
        for m in s['managers'].values():
            if not m['archived'] and m.get('password_hash'):
                users.append(m['login'] + ':' + m['password_hash'])
                rights += ('\n[' + m['id'] + ']\nuser = ' + re.escape(m['login']) +
                           '\ncollection = ' + re.escape(m['login']) + r'(/[^/]+)?' + '\npermissions = Rrw\n')
        atomic(self.root / 'users', '\n'.join(users) + '\n')
        atomic(self.root / 'rights', rights)


def resolve(state, collection, name, *, archived=False):
    values = state[collection]
    matches = [v for v in values.values() if (v['id'] == name or v['name'].casefold() == name.casefold())
               and (archived or not v.get('archived'))]
    if len(matches) != 1:
        raise ValueError(board_text('records.unique_name', collection=collection))
    return matches[0]


def public_manager(m):
    return {k: v for k, v in m.items() if k != 'password_hash'}


def queue_memory(s, kind, item):
    # Stable document IDs replace the current record in memory instead of accumulating stale summaries.
    key = 'workspace-' + kind + '-' + item['id']
    private = {'password_hash', *(code + '_id' for code in SOURCE_NAMES)}
    data = {k: v for k, v in item.items() if k not in private}
    text = ('Операционный реестр x-crm-ai. Тип: ' + kind + '. Состояние на ' + now() + '.\n' +
            json.dumps(data, ensure_ascii=False) + '\nТекущее состояние уточнять инструментами доски.')
    previous = s['memory_queue'].get(key, {})
    s['memory_queue'][key] = {'content': text, 'revision': str(uuid.uuid4()),
                            **({'active': previous['active']} if previous.get('active') else {})}


def manager_create(s, name, telegram_id='', color='#e47c56'):
    name = name.strip()
    if not name or len(name) > 100 or any(m['name'].casefold() == name.casefold() and not m['archived'] for m in s['managers'].values()):
        raise ValueError(board_text('managers.unique_name'))
    if telegram_id and (not re.fullmatch(r'[1-9][0-9]{0,19}', telegram_id) or telegram_id not in s['telegram']['allowed_users']):
        raise ValueError(board_text('managers.allow_id'))
    if not re.fullmatch(r'#[0-9a-fA-F]{6}', color):
        raise ValueError(board_text('managers.invalid_color'))
    uid = secrets.token_hex(8)
    m = dict(id=uid, name=name, login='m-' + uid, color=color, telegram_id=telegram_id,
             archived=False, password_hash='', created_at=now())
    s['managers'][uid] = m
    queue_memory(s, 'manager', m)
    return public_manager(m)


def manager_archive(s, name, transfer_to=None):
    m = resolve(s, 'managers', name)
    if m['id'] == 'team':
        raise ValueError(board_text('managers.team_protected'))
    related = [d for d in s['deals'].values() if d.get('manager_id') == m['id'] and d['stage'] not in ('won', 'lost')]
    tasks = [t for t in s['tasks'].values() if t.get('manager_id') == m['id'] and not t['done']]
    leads = [v for v in s['leads'].values() if v.get('manager_id') == m['id']]
    if (related or tasks or leads) and not transfer_to:
        raise ValueError(board_text('managers.transfer_required', deals=len(related), tasks=len(tasks), leads=len(leads)))
    if transfer_to:
        target = resolve(s, 'managers', transfer_to)
        if target['id'] == m['id']:
            raise ValueError(board_text('managers.choose_other'))
        for d in related:
            d['manager_id'], d['manager_name'], d['updated_at'] = target['id'], target['name'], now()
            queue_memory(s, 'deal', d)
        for task in tasks:
            task['manager_id'] = target['id']
            task['manager_name'] = target['name']
        for lead in leads:
            lead.update(manager_id=target['id'], manager_name=target['name'], assigned_at=now())
    m.update(archived=True, password_hash='', telegram_id='', archived_at=now())
    for source in SOURCE_NAMES:
        if source + '_id' in m:
            m[source + '_id'] = ''
    queue_memory(s, 'manager', m)
    return {'archived': m['name'], 'transferred_deals': len(related), 'transferred_tasks': len(tasks),
            'calendar_preserved': True}


def device_password(s, name):
    m = resolve(s, 'managers', name)
    password = secrets.token_urlsafe(27)
    m['password_hash'] = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    return {'username': m['login'], 'password': password}


def deal_save(s, name, manager='Команда', stage='new', client='', notes='', followup=None, *, record_id=None):
    if stage not in ('new', 'qualifying', 'quoted', 'negotiating', 'won', 'lost'):
        raise ValueError(board_text('deals.unknown_stage'))
    name = name.strip()
    if not name or len(name) > 160 or len(notes) > 8000 or len(client) > 200:
        raise ValueError(board_text('deals.invalid_fields'))
    matches = [d for d in s['deals'].values() if d['id'] == name or d['name'].casefold() == name.casefold()]
    if record_id is not None:
        existing = s['deals'].get(record_id)
        if (record_id and not existing) or any(d['id'] != record_id for d in matches):
            raise ValueError(board_text('deals.ambiguous'))
        matches = [existing] if existing else []
    if len(matches) > 1:
        raise ValueError(board_text('deals.ambiguous'))
    m = resolve(s, 'managers', manager)
    d = matches[0] if matches else {'id': secrets.token_hex(8), 'created_at': now()}
    d.update(name=name if not matches or name != d['id'] else d['name'], client=client, notes=notes,
             stage=stage, manager_id=m['id'], manager_name=m['name'], followup=followup, updated_at=now())
    s['deals'][d['id']] = d
    queue_memory(s, 'deal', d)
    return copy.deepcopy(d)
