"""Five fixed Paseo endpoints. Only routing metadata crosses the control socket."""
import asyncio
import base64
import csv
import fcntl
import json
import os
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request

from workspace import paseo_access
from workspace.state import atomic

PORTS = range(17443, 17448)
SERVER_ID = re.compile(r'[A-Za-z0-9_-]{6,128}')
CONTROL = '/run/xcrm-relay/control.sock'


def command(line):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(1.5)
        sock.connect(CONTROL)
        sock.sendall((line + '\n').encode('ascii'))
        sock.shutdown(socket.SHUT_WR)
        with sock.makefile('rb') as reply:
            data = reply.read(131073)
    if len(data) > 131072:
        raise OSError('relay response too large')
    return data.decode('ascii').strip()


def change(line):
    if command(line):
        raise OSError('relay command failed')


def route_keys():
    keys = set()
    for line in command('show acl #100').splitlines():
        address, _, key = line.partition(' ')
        if not address.startswith('0x') or not re.fullmatch(r'1744[3-7]/[A-Za-z0-9_-]{6,128}', key):
            raise OSError('unexpected relay ACL')
        keys.add(key)
    return keys


def connections():
    lines = command('show stat').splitlines()
    if not lines or not lines[0].startswith('# pxname,'):
        raise OSError('relay statistics unavailable')
    lines[0] = lines[0][2:]
    return {int(row['pxname'][5:]): (row['status'].startswith('UP'), int(row['scur']))
            for row in csv.DictReader(lines) if row['svname'] == 'relay' and row['pxname'].startswith('slot_')}


def initial():
    return {'slots': [{'port': p, 'revision': 0, 'label': '', 'server_id': '', 'public_key': '',
                       'enabled': False} for p in PORTS], 'disconnect': []}


def update(state, data):
    if not isinstance(data, dict) or set(data) != {'port','revision','label','server_id','public_key','enabled'}:
        raise HTTPException(400, 'relay_invalid')
    port, rev, enabled = data['port'], data['revision'], data['enabled']
    if type(port) is not int or port not in PORTS or type(rev) is not int or type(enabled) is not bool:
        raise HTTPException(400, 'relay_invalid')
    row = state['slots'][port - PORTS.start]
    if row['revision'] != rev:
        raise HTTPException(409, 'relay_changed')
    if any(not isinstance(data[k], str) for k in ('label', 'server_id', 'public_key')):
        raise HTTPException(400, 'relay_invalid')
    label, host, key = (data[k].strip() for k in ('label', 'server_id', 'public_key'))
    if len(label) > 80 or any(ord(c) < 32 for c in label) or (host and not SERVER_ID.fullmatch(host)):
        raise HTTPException(400, 'relay_invalid')
    if bool(key) != bool(host) or (enabled and not host):
        raise HTTPException(400, 'relay_identity')
    if key:
        try:
            raw = base64.b64decode(key, validate=True)
            if len(raw) != 32 or base64.b64encode(raw).decode() != key:
                raise ValueError()
        except ValueError:
            raise HTTPException(400, 'relay_identity') from None
    if host and any(other['server_id'] == host and other['port'] != port for other in state['slots']):
        raise HTTPException(409, 'relay_duplicate')
    values = dict(label=label, server_id=host, public_key=key, enabled=enabled)
    if all(row[k] == v for k, v in values.items()):
        return
    if row['enabled'] and (not enabled or host != row['server_id'] or key != row['public_key']):
        if port not in state['disconnect']:
            state['disconnect'].append(port)
    row.update(values, revision=rev + 1)


def reconcile(state, save):
    desired = {f"{r['port']}/{r['server_id']}" for r in state['slots'] if r['enabled']}
    actual = route_keys()
    for key in sorted(actual - desired):
        change('del acl #100 ' + key)
    # Persist the need to close old sockets across crashes, even after removing the ACL.
    for port in list(state['disconnect']):
        change(f'shutdown sessions server slot_{port}/relay')
        state['disconnect'].remove(port)
        save()
    for key in sorted(desired - actual):
        change('add acl #100 ' + key)
    return connections()


def control(root: Path, data=None):
    path = root / 'paseo-relay.json'
    with (root / '.paseo-relay.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(path.read_text()) if path.exists() else initial()

        def save():
            atomic(path, json.dumps(state, ensure_ascii=False))

        if data is not None:
            update(state, data)
            save()
        try:
            live = reconcile(state, save)
        except (OSError, ValueError):
            live = {}
        domain = os.getenv('MCP_PUBLIC_DOMAIN') or urlsplit(os.getenv('PUBLIC_ORIGIN', 'https://localhost')).hostname
        return {'domain': domain, 'synchronized': len(live) == len(PORTS),
                'slots': [{**r, 'ready': live.get(r['port'], (False, None))[0],
                           'connections': live.get(r['port'], (False, None))[1]} for r in state['slots']]}


async def watch(store):
    while True:
        await asyncio.to_thread(control, store.root)
        await asyncio.sleep(10)


def router(get_store, require_owner, json_body):
    r = APIRouter()

    @r.api_route('/board/api/relay', methods=['GET', 'POST'])
    @r.api_route('/paseo/api/relay', methods=['GET', 'POST'])
    async def settings(request: Request):
        store = get_store()
        if request.url.path.startswith('/board/'):
            require_owner(request)
        else:
            with store.transaction() as s:
                person, _ = paseo_access.identity(s, request.headers.get('authorization', ''))
                paseo_access.admin(person)
        data = None
        if request.method == 'POST':
            data = await json_body(request, 4096)
            if not isinstance(data, dict):
                raise HTTPException(400, 'relay_invalid')
        return await asyncio.to_thread(control, store.root, data)

    return r
