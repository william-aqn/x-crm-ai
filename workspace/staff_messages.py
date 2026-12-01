"""Allowlisted private staff conversations for transports served by the workspace."""
import asyncio
import logging
import uuid

import httpx
from fastapi import HTTPException

from workspace.messengers import CHANNELS


def allowed(adapter, cfg, job):
    return cfg.get('enabled') and adapter.bot_id(cfg) == job['bot'] and job['user'] in cfg['allowed_users']


def enqueue(state, adapter, cfg, receipt, incoming):
    queue = state.setdefault('staff_messages', {})
    if len(queue) >= 500:
        raise HTTPException(503)  # Roll back the receipt so the provider can redeliver.
    queue[adapter.code + ':' + receipt] = {'channel': adapter.code, 'user': incoming.peer, 'bot': adapter.bot_id(cfg),
                                           'chat': incoming.typing_chat, 'text': incoming.text}


def revoke(state, adapter, cfg):
    queue = state.get('staff_messages', {})
    for key, job in list(queue.items()):
        if job['channel'] == adapter.code and not allowed(adapter, cfg, job):
            del queue[key]


async def staff_one(store, ask):
    with store.transaction() as s:
        queue = s.get('staff_messages', {})
        if not queue:
            return False
        # A staff model call can modify CRM. Claim once before calling it, also across restarts.
        job = queue.pop(next(iter(queue)))
        adapter = CHANNELS[job['channel']]
        cfg = adapter.config(s, 'staff')
        if not allowed(adapter, cfg, job):
            return True
    def active():
        return allowed(adapter, adapter.config(store.read(), 'staff'), job)

    identity = job['bot'] + ':' + job['user']
    session = str(uuid.uuid5(uuid.NAMESPACE_URL, f'xcrm:{adapter.code}:staff:{identity}'))
    async with adapter.client() as http:
        reply = 'Отправьте вопрос текстом.'
        if job['text']:
            async with adapter.typing(http, cfg['token'], job['chat'], active):
                if not active():
                    return True
                try:
                    result = await ask({'message': job['text'], 'session': session}, adapter.code + '-staff', identity)
                    reply = result['reply'] or 'Помощник не вернул ответ.'
                except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
                    reply = 'Не удалось получить ответ помощника. Если вы меняли данные, проверьте результат в CRM.'
        for offset in range(0, len(reply), adapter.text_limit):
            latest = adapter.config(store.read(), 'staff')
            if not allowed(adapter, latest, job):
                break
            status, _ = await adapter.send(http, latest['token'], job['user'], reply[offset:offset + adapter.text_limit], active=active)
            if status != 'sent':
                break
    return True


async def staff_worker(store, wake, ask):
    while True:
        wake.clear()
        try:
            if await staff_one(store, ask):
                continue
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            logging.getLogger('workspace').warning('Staff message delivery unconfirmed')
            await asyncio.sleep(1)
            continue
        await wake.wait()
