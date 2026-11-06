import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx

from workspace.telegram_status import typing


class TypingTests(unittest.IsolatedAsyncioTestCase):
    async def test_refreshes_while_generating_and_stops_before_answer(self):
        calls = []
        repeated = asyncio.Event()
        async def post(url, **kwargs):
            calls.append((url, kwargs))
            if len(calls) == 2:
                repeated.set()
        async with typing(SimpleNamespace(post=post), 'https://example.test/bot', '123', lambda: True, interval=.01):
            await asyncio.wait_for(repeated.wait(), 1)
        count = len(calls)
        await asyncio.sleep(.03)
        self.assertEqual(len(calls), count)
        self.assertEqual(calls[0][0], 'https://example.test/bot/sendChatAction')
        self.assertTrue(all(kw['json'] == {'chat_id': '123', 'action': 'typing'} for _, kw in calls))

    async def test_errors_and_disable_do_not_fail_reply_or_leave_refresh_task(self):
        active = True
        sent = asyncio.Event()
        async def post(*args, **kwargs):
            sent.set()
            raise httpx.ReadTimeout('Synthetic error')
        client = SimpleNamespace(post=AsyncMock(side_effect=post))
        async with typing(client, 'https://example.test', '123', lambda: active, interval=.01):
            await sent.wait()
            active = False
            await asyncio.sleep(.04)
            self.assertEqual(client.post.await_count, 1)
        self.assertEqual(client.post.await_count, 1)

    async def test_model_exception_and_cancellation_cancel_inflight_status(self):
        for failure in (ValueError, asyncio.CancelledError):
            entered, stopped = asyncio.Event(), asyncio.Event()
            async def post(*args, **kwargs):
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()
            with self.assertRaises(failure):
                async with typing(SimpleNamespace(post=post), 'https://example.test', '123', lambda: True):
                    await entered.wait()
                    raise failure()
            self.assertTrue(stopped.is_set())


if __name__ == '__main__':
    unittest.main()
