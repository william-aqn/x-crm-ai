"""Owner configuration and provider-independent SMS submission."""
import re

import httpx
from fastapi import HTTPException

from panel_i18n import board_text
from workspace import sms_providers as sms


def settings(s):
    return s.setdefault('sms', {'revision': 0, 'active': '', 'accounts': {}})


def describe(s):
    cfg = settings(s)
    providers = []
    for provider in sms.PROVIDERS.values():
        account = cfg['accounts'].get(provider.code, {})
        fields = [{'name': f.name, 'label': board_text(f.label), 'kind': f.kind, 'required': f.required,
                   'configured': bool(account.get(f.name)),
                   'value': '' if f.kind == 'password' else account.get(f.name, '')} for f in provider.fields]
        providers.append({'id': provider.code, 'label': provider.label, 'configured': bool(account), 'fields': fields})
    return {'active': cfg['active'], 'revision': cfg['revision'], 'providers': providers}


def check_revision(cfg, data):
    if type(data.get('revision')) is not int or data['revision'] != cfg['revision']:
        raise HTTPException(409, board_text('sms.changed'))


def credentials(provider, before, changes):
    if not isinstance(changes, dict) or changes.keys() - {f.name for f in provider.fields}:
        raise ValueError(board_text('sms.invalid'))
    account = {}
    for f in provider.fields:
        value = changes.get(f.name, before.get(f.name, ''))
        if not isinstance(value, str) or len(value) > 256:
            raise ValueError(board_text('sms.invalid'))
        value = value.strip()
        if not value and f.kind == 'password':
            value = before.get(f.name, '')
        if (not value and f.required) or (value and not re.fullmatch(f.pattern, value)):
            raise ValueError(board_text('sms.invalid'))
        account[f.name] = value
    return account


async def save(store, data):
    if not isinstance(data, dict) or not isinstance(data.get('provider'), str) or data['provider'] not in sms.PROVIDERS:
        raise ValueError(board_text('sms.invalid'))
    provider = sms.PROVIDERS[data['provider']]
    cfg = settings(store.read())
    check_revision(cfg, data)
    action = data.get('action')
    if action == 'save' and type(data.get('active')) is bool:
        account = credentials(provider, cfg['accounts'].get(provider.code, {}), data.get('fields'))
        try:
            async with sms.client() as http:
                valid = await provider.verify(http, account)
        except (httpx.HTTPError, ValueError, TypeError):
            valid = False
        if not valid:
            raise HTTPException(422, board_text('sms.verify_error'))
    elif action != 'clear':
        raise ValueError(board_text('sms.invalid'))
    with store.transaction() as s:
        cfg = settings(s)
        check_revision(cfg, data)
        if action == 'clear':
            cfg['accounts'].pop(provider.code, None)
        else:
            cfg['accounts'][provider.code] = account
        if action == 'save' and data['active']:
            cfg['active'] = provider.code
        elif cfg['active'] == provider.code:
            cfg['active'] = ''
        cfg['revision'] += 1
        return describe(s)


def active(s):
    cfg = settings(s)
    provider = sms.PROVIDERS.get(cfg['active'])
    if not provider or provider.code not in cfg['accounts']:
        raise HTTPException(409, 'sms_unavailable')
    return provider, cfg['accounts'][provider.code]


async def send(provider, account, phone, message):
    try:
        async with sms.client() as http:
            return await provider.send(http, account, phone, message)
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        return sms.Receipt('unknown')
