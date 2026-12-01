"""Owner-managed bot profiles. Every transport uses the same revision and write-only credentials contract."""
import asyncio
from functools import cache
import re

import httpx
from fastapi import HTTPException

from panel_i18n import board_text
from workspace import staff_messages
from workspace.messengers import CHANNELS, SOURCE_NAMES


@cache
def lock_for(source):
    return asyncio.Lock()


def profiles(state, role):
    result = []
    for source, adapter in CHANNELS.items():
        cfg = adapter.config(state, role)
        configured = bool(cfg.get('token'))
        result.append({'channel': source, 'label': SOURCE_NAMES[source], 'name': adapter.public_name(cfg),
                       'configured': configured, 'enabled': bool(cfg.get('enabled', configured)),
                       'allowed_users': cfg.get('allowed_users', []) if role == 'staff' else [],
                       'revision': cfg.get('revision', 0), 'token_hint': board_text(adapter.token_hint),
                       'webhook_issue': bool(state.get(source + '_webhook_issues', {}).get(role))})
    return result


async def save(store, source, data, origin, check_client, *, legacy=False):
    adapter = CHANNELS.get(source)
    role = data.get('role', 'staff')
    if not adapter or role not in ('staff', 'client'):
        raise HTTPException(404)
    allowed = data.get('allowed_users', []) if role == 'staff' else []
    if not isinstance(allowed, list) or len(allowed) > 100:
        raise ValueError(board_text('bots.invalid_ids', channel=SOURCE_NAMES[source]))
    allowed = [str(v).strip() for v in allowed]
    if any(not adapter.valid_user(v) for v in allowed):
        raise ValueError(board_text('bots.invalid_ids', channel=SOURCE_NAMES[source]))
    async with lock_for(source):
        state = store.read()
        before = adapter.config(state, role)
        revision = before.get('revision', 0)
        if (not legacy or 'revision' in data) and (type(data.get('revision')) is not int or data['revision'] != revision):
            raise HTTPException(409, board_text('bots.changed'))
        token = data.get('token', '')
        if not isinstance(token, str):
            raise ValueError(board_text('bots.token_required'))
        token = token.strip() or before.get('token', '')
        revoke = data.get('disconnect') is True
        cfg = {'revision': revision + 1, 'token': '', 'username': '', 'enabled': False, 'allowed_users': list(dict.fromkeys(allowed))}
        async with adapter.client() as http:
            if revoke and role == 'staff' and 'allowed_users' not in data:
                cfg['allowed_users'] = before.get('allowed_users', [])
            if not revoke and (token or not legacy):
                if not re.fullmatch(adapter.token_pattern, token):
                    raise ValueError(board_text('bots.token_required'))
                if role == 'staff' and not allowed:
                    raise ValueError(board_text('bots.invalid_ids', channel=SOURCE_NAMES[source]))
                bot, username = await adapter.identify(http, token)
                other = adapter.config(state, 'client' if role == 'staff' else 'staff')
                if bot == adapter.bot_id(other):
                    raise ValueError(board_text('bots.distinct', channel=SOURCE_NAMES[source]))
                enabled = role == 'staff' or data.get('enabled') is True
                if enabled and role == 'client':
                    await check_client(state)
                cfg.update(token=token, bot_id=bot, username=username, enabled=enabled)
                await adapter.connect(http, cfg, before, role, origin)
            # Revoke locally even if the previous credential can no longer remove its remote subscription.
            with store.transaction() as s:
                target = adapter.config(s, role)
                target.clear()
                target.update(cfg)
                adapter.saved(s, role, before, cfg)
                s.get(source + '_webhook_issues', {}).pop(role, None)
                if role == 'staff':
                    staff_messages.revoke(s, adapter, cfg)
            try:
                cleanup = await adapter.disconnect(http, before, cfg)
            except (httpx.HTTPError, ValueError, AttributeError):
                cleanup = False
        return {'saved': True, 'username': cfg['username'], 'cleanup_ok': cleanup}
