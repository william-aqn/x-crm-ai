"""Owner-managed MAX subscriptions, authenticated webhook intake."""
import asyncio
import hashlib
import hmac
import time

import httpx
from fastapi import HTTPException

from workspace import bot_settings, customer_replies, max_api, staff_messages
from workspace.messengers import MAX


async def check_subscriptions(store):
    # MAX removes subscriptions after prolonged downtime. Restore the saved authenticated endpoint.
    async with bot_settings.lock_for(MAX.code):
        for role, cfg in store.read()['max_bots'].items():
            if not cfg.get('enabled'):
                continue
            try:
                async with max_api.client() as http:
                    await max_api.subscribe(http, cfg, refresh=False)
                failed = False
            except (httpx.HTTPError, HTTPException, ValueError, TypeError):
                failed = True
            with store.transaction() as s:
                if failed:
                    s.setdefault('max_webhook_issues', {})[role] = True
                else:
                    s.get('max_webhook_issues', {}).pop(role, None)


async def maintain_subscriptions(store):
    while True:
        await check_subscriptions(store)
        await asyncio.sleep(1800)


def authorize(cfg, bot, secret):
    if (not cfg.get('enabled') or bot != cfg.get('bot_id') or not secret or not secret.isascii()
            or not hmac.compare_digest(cfg['secret'], secret)):
        raise HTTPException(403)


def capture(store, role, bot, secret, update):
    with store.transaction() as s:
        cfg = s['max_bots'][role]
        authorize(cfg, bot, secret)
        try:
            incoming = MAX.normalize(update, cfg)
        except (KeyError, AttributeError, TypeError):
            incoming = None
        if not incoming:
            return
        if role == 'staff' and incoming.peer not in cfg['allowed_users']:
            return
        key = hashlib.sha256(f"{role}:{bot}:{incoming.peer}:{update['update_type']}:{incoming.receipt}".encode()).hexdigest()
        stamp = time.time()
        seen = s.setdefault('max_seen', {})
        if stamp >= s.get('max_prune_at', 0):
            s['max_seen'] = seen = {k: at for k, at in seen.items() if at > stamp - 86400}
            s['max_prune_at'] = stamp + 3600
        if key in seen:
            return
        seen[key] = stamp
        if role == 'staff':
            staff_messages.enqueue(s, MAX, cfg, key, incoming)
            return
        customer_replies.receive(store, s, MAX, cfg, incoming)
