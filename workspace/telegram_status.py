"""Best-effort Telegram typing status scoped to one running reply."""
import asyncio
from contextlib import asynccontextmanager, suppress

import httpx


@asynccontextmanager
async def typing(client, base, chat_id, active, *, interval=4):
    async def refresh():
        while True:
            try:
                if not active():
                    return
            except Exception:
                return  # Status is optional, including when settings cannot be read.
            started = asyncio.get_running_loop().time()
            try:
                # Telegram clears this after at most 5 seconds or on a bot reply.
                # A slow/failed status request must never delay the actual answer.
                await asyncio.wait_for(client.post(base + '/sendChatAction',
                    json={'chat_id': chat_id, 'action': 'typing'}, timeout=2), timeout=2)
            except (httpx.HTTPError, TimeoutError):
                pass
            await asyncio.sleep(max(0, interval - (asyncio.get_running_loop().time() - started)))

    task = asyncio.create_task(refresh())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
