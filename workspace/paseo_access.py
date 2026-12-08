"""Device credentials are bound to a person. A workstation profile controls execution, never human permissions."""
import hashlib
import hmac
import re
import secrets
import time

from fastapi import HTTPException

ROLES = {'integrator': 'Интегратор', 'director': 'Директор', 'sales': 'Менеджер',
         'accounting': 'Бухгалтерия', 'design': 'Проектный отдел'}
FULL = {'integrator', 'director'}
ONLINE_SECONDS = 90
HEARTBEAT_WRITE_SECONDS = 25


def fail(code, detail):
    raise HTTPException(code, detail)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def registry(s):
    return s.setdefault('paseo', {'people': {}, 'devices': {}, 'invites': {}, 'jobs': {}})


def clean(value, limit=100):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
        fail(400, 'invalid_text')
    return value.strip()


def role(value):
    if not isinstance(value, str) or value not in ROLES:
        fail(400, 'invalid_role')
    return value


def proof(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
        fail(400, 'invalid_device')
    return value


def identity(s, authorization, *, allow_pending=False):
    credential = re.fullmatch(r'Bearer ([0-9a-f]{64})', authorization)
    p = registry(s)
    key = digest(credential[1]) if credential else ''
    device = p['devices'].get(key)
    person = p['people'].get(device['person']) if device else None
    if not person or person.get('revoked') or device.get('revoked'):
        fail(401, 'sign_in')
    if device.get('pending_binding') and not allow_pending:
        fail(409, 'station_activation_required')
    return person, device


def active_tickets(s):
    p = registry(s)
    p['tickets'] = {k: v for k, v in p.get('tickets', {}).items() if v['until'] > time.time()}
    return p['tickets']


def issue_ticket(tickets, person, device, **claims):
    value = secrets.token_urlsafe(32)
    tickets[digest(value)] = dict(claims, device=device['id'], person=person['id'], until=time.time()+120)
    return value


def ticket_identity(s, ticket):
    p = registry(s)
    entry = p.get('tickets', {}).get(digest(ticket))
    if not entry or entry['until'] <= time.time():
        fail(404, 'ticket_expired')
    person = p['people'].get(entry['person'])
    device = next((d for d in p['devices'].values() if d['id'] == entry['device'] and d['person'] == entry['person']
                   and not d.get('revoked') and not d.get('pending_binding')), None)
    if not person or person.get('revoked') or not device:
        fail(404, 'ticket_expired')
    return entry, person, device


def admin(person):
    if person['role'] not in FULL:
        fail(403, 'role_denied')


def can_view(person, lead):
    return person['role'] in FULL or lead.get('paseo_assignee') == person['id']


def visible_lead(s, person, lead_id):
    lead = s['leads'].get(lead_id)
    if not lead or not lead.get('chat_id') or not can_view(person, lead):
        fail(404, 'dialog_missing')
    return lead


def register_device(p, key, person, name, profile, binding=None):
    proof(key)
    if binding is not None:
        proof(binding)
    name, profile = clean(name), role(profile)
    if person['role'] not in FULL and profile != person['role']:
        fail(403, 'role_denied')
    existing = p['devices'].get(key)
    if existing:
        if existing['person'] == person['id'] and not existing.get('revoked'):
            return existing
        fail(409, 'device_exists')
    if sum(not d.get('revoked') for d in p['devices'].values()) >= 1000:
        fail(409, 'device_limit')
    p['registration_seq'] = p.get('registration_seq', 0) + 1
    device = {'id': secrets.token_hex(12), 'person': person['id'], 'name': name, 'profile': profile,
              'heartbeat': 0, 'capabilities': [], 'verified': [], 'registration': p['registration_seq']}
    if binding is not None:
        device['pending_binding'] = binding
    p['devices'][key] = device
    return device


def owner_person(s):
    return registry(s)['people'].setdefault('owner', {'id': 'owner', 'name': 'Владелец', 'role': 'integrator'})


def register_owner(s, key, name, profile, binding=None):
    return register_device(registry(s), key, owner_person(s), name, profile, binding)


def invite(s, who, name, new_role, person_id=None):
    admin(who)
    p = registry(s)
    if person_id is None:
        name, new_role = clean(name), role(new_role)
        person_id = secrets.token_hex(12)
        p['people'][person_id] = {'id': person_id, 'name': name, 'role': new_role}
    if person_id == 'owner' or person_id not in p['people'] or p['people'][person_id].get('revoked'):
        fail(400, 'person_unavailable')
    code = secrets.token_urlsafe(24)
    p['invites'] = {k: v for k, v in p['invites'].items() if v['until'] > time.time() and v['person'] != person_id}
    p['invites'][digest(code)] = {'person': person_id, 'until': time.time() + 900}
    return {'code': code}


def redeem(s, data):
    p = registry(s)
    entry = p['invites'].get(digest(clean(data.get('code'), 64)))
    if not entry or entry['until'] < time.time():
        fail(403, 'invite_expired')
    person = p['people'][entry['person']]
    if person.get('revoked'):
        fail(403, 'person_unavailable')
    register_device(p, data.get('proof'), person, data.get('name'), person['role'], data.get('binding'))
    del p['invites'][digest(data['code'])]
    return {'ok': True}


def revoke(s, who, person_id):
    admin(who)
    p = registry(s)
    if person_id in ('owner', who['id']) or person_id not in p['people']:
        fail(409, 'person_unavailable')
    p['people'][person_id]['revoked'] = True
    p['invites'] = {k: v for k, v in p['invites'].items() if v['person'] != person_id}


def record_heartbeat(device, stamp):
    if not device['heartbeat'] or not 0 <= stamp - device['heartbeat'] < HEARTBEAT_WRITE_SECONDS:
        device['heartbeat'] = stamp


def replace_registration(p, previous, current):
    """Both credentials belong to the same verified installation and person. Caller holds the transaction."""
    if previous is current or previous['person'] != current['person']:
        fail(409, 'station_conflict')
    stable_id, provisional_id = previous['id'], current['id']
    previous['revoked'] = True
    previous.pop('installation', None)
    current['id'] = stable_id
    current['verified'] = sorted(set(previous['verified']) | set(current['verified']))
    # Approved registrations normally have no jobs yet. Legacy registrations can already have work.
    for job in p['jobs'].values():
        if job['device'] == provisional_id:
            job['device'] = stable_id
    for ticket, entry in list(p.get('tickets', {}).items()):
        if entry['device'] in (stable_id, provisional_id):
            del p['tickets'][ticket]


def station_presence(s, auth, installation):
    who, device = identity(s, auth, allow_pending=True)
    fingerprint = digest(proof(installation))
    if device.get('installation') != fingerprint:
        if device.get('installation'):
            fail(409, 'station_conflict')
        binding = device.get('pending_binding')
        if binding and not hmac.compare_digest(binding, digest(installation + ':' + digest(auth[7:]))):
            fail(403, 'station_conflict')
        p = registry(s)
        previous = next((d for d in p['devices'].values()
                         if d['person'] == who['id'] and d.get('installation') == fingerprint), None)
        if previous:
            # A completed newer login wins even if a delayed request from an older one arrives.
            retired_at = max(previous.get('registration', 0), previous.get('revoked_through', 0))
            if not binding or device['registration'] <= retired_at:
                fail(409, 'station_login_stale')
            replace_registration(p, previous, device)
        device['installation'] = fingerprint
        device.pop('pending_binding', None)
    record_heartbeat(device, time.time())
    return who, device


def public_state(s, who, device):
    p = registry(s)
    people = [v for v in p['people'].values() if not v.get('revoked') and (who['role'] in FULL or v['id'] == who['id'])]
    stamp = time.time()
    devices = []
    for d in p['devices'].values():
        if d.get('revoked') or d.get('pending_binding') or p['people'][d['person']].get('revoked'):
            continue
        seen = d['heartbeat']
        devices.append({k: d[k] for k in ('id', 'name', 'profile', 'person', 'capabilities', 'verified')} |
                       {'online': bool(seen) and 0 <= stamp - seen < ONLINE_SECONDS, 'last_seen': seen or None})
    devices.sort(key=lambda d: (d['id'] != device['id'], not d['online'], d['name'].casefold(), d['id']))
    return {'person': who, 'device_id': device['id'], 'devices': devices, 'people': people}


def pairing_code_ok(key, code, challenge):
    return (bool(re.fullmatch('[0-9]{8}', code)) and bool(re.fullmatch('[0-9a-f]{64}', challenge))
            and hmac.compare_digest(digest(proof(key) + ':' + code), challenge))

