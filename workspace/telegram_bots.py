"""Telegram long polling. Commit the cursor and normalized customer message together."""
import asyncio
import logging

from workspace import customer_replies
from workspace.messengers import TELEGRAM
from workspace.telegram_api import API


def capture(store, cfg, update):
    with store.transaction() as s:
        if cfg != TELEGRAM.config(s, 'client') or update['update_id'] < s['client_cursor']:
            return None
        s['client_cursor'] = update['update_id'] + 1
        incoming = TELEGRAM.normalize(update, cfg)
        if incoming:
            return customer_replies.receive(store, s, TELEGRAM, cfg, incoming)


async def poll(store, wake=None, invitation_wake=None):
    while True:
        try:
            state = store.read()
            cfg = TELEGRAM.config(state, 'client')
            if not cfg.get('enabled') or not cfg.get('token'):
                await asyncio.sleep(3)
                continue
            async with TELEGRAM.client(30) as tg:
                r = await tg.get(API + cfg['token']+'/getUpdates',
                    params={'offset':state['client_cursor'],'timeout':15,'limit':10,'allowed_updates':'["message"]'})
                r.raise_for_status()
                for update in r.json().get('result',[]):
                    lid = capture(store,cfg,update)
                    if invitation_wake is not None:
                        invitation_wake.set()
                    if lid and wake is None:
                        await customer_replies.answer(store, lid)
                    elif wake is not None:
                        wake.set()
        except Exception as e:
            logging.getLogger('workspace').warning('Customer poll failed: %s', type(e).__name__)
            await asyncio.sleep(10)
