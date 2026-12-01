"""A workstation fetches the public plugin with ordinary Git, across successive releases."""
import asyncio
import io
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from fastapi import FastAPI

from workspace import paseo_distribution as dist


class DistributionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / 'plugin'
        self.source.mkdir()
        for name in dist.REQUIRED:
            (self.source / name).write_text(name)
        (self.source / 'client').mkdir()
        (self.source / 'client/chat.tsx').write_text('version one')
        (self.source / 'private.json').write_text('private')
        (self.source / 'node_modules').mkdir()
        (self.source / 'node_modules/test.ts').write_text('private')
        self.enterContext(patch.object(dist, 'SOURCE', self.source))
        self.addCleanup(dist.current_repository.cache_clear)
        self.app = FastAPI()
        self.app.include_router(dist.router(lambda: self.root / 'releases'))

    def test_git_update_and_rollback_only_publish_plugin_files(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            server = uvicorn.Server(uvicorn.Config(self.app, log_level='error', access_log=False, ws='none'))
            thread = threading.Thread(target=server.run, kwargs={'sockets':[listener]})
            thread.start()
            try:
                for _ in range(100):
                    if server.started:
                        break
                    time.sleep(.03)
                self.assertTrue(server.started)
                origin = f'http://127.0.0.1:{listener.getsockname()[1]}'
                url = origin + dist.URL
                worktree = self.root / 'installed'
                def git(*args):
                    return subprocess.run(['git', *map(str, args)], capture_output=True, text=True,
                                          check=True, timeout=15).stdout.strip()
                git('-c', 'protocol.version=2', 'clone', '--depth', '1', url, worktree)
                listed = git('-C', worktree, 'ls-tree', '-r', '--name-only', 'HEAD').splitlines()
                with zipfile.ZipFile(io.BytesIO(dist.package())) as z:
                    self.assertEqual(set(listed), set(z.namelist()))
                self.assertEqual(set(listed), {*dist.REQUIRED, 'client/chat.tsx'})
                first = git('-C', worktree, 'rev-parse', 'HEAD')
                self.assertEqual(git('ls-remote', origin + dist.LEGACY_URL, 'HEAD').split()[0], first)
                (self.source / 'private.json').write_text('changed private')
                dist.current_repository.cache_clear()
                self.assertEqual(git('ls-remote', url, 'HEAD').split()[0], first)
                (self.source / 'client/chat.tsx').unlink()
                (self.source / 'client/files.tsx').write_text('version two')
                dist.current_repository.cache_clear()
                git('-C', worktree, '-c', 'protocol.version=0', 'pull', '--ff-only')
                second = git('-C', worktree, 'rev-parse', 'HEAD')
                self.assertEqual(git('ls-remote', origin + dist.LEGACY_URL, 'HEAD').split()[0], second)
                self.assertNotEqual(first, second)
                self.assertFalse((worktree / 'client/chat.tsx').exists())
                self.assertEqual((worktree / 'client/files.tsx').read_text(), 'version two')
                self.assertEqual(git('-C', worktree, 'rev-parse', 'HEAD^'), first)
                (self.source / 'client/files.tsx').unlink()
                (self.source / 'client/chat.tsx').write_text('version one')
                dist.current_repository.cache_clear()
                git('-C', worktree, 'pull', '--ff-only')
                self.assertEqual(git('-C', worktree, 'rev-parse', 'HEAD^'), second)
                self.assertEqual(git('-C', worktree, 'diff', first, 'HEAD'), '')
            finally:
                server.should_exit = True
                thread.join(timeout=8)

    def test_feed_is_fetch_only_and_bounds_requests(self):
        async def check():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),base_url='http://local') as c:
                for url in (dist.URL, dist.LEGACY_URL):
                    for lang, title in [('en','XCRM for Paseo'), ('ru','XCRM для Paseo')]:
                        page = await c.get(url, headers={'Accept-Language':lang})
                        self.assertEqual(page.status_code,200)
                        self.assertEqual(page.headers['Content-Language'],lang)
                        self.assertIn(title,page.text)
                self.assertEqual((await c.get(dist.URL + '/info/refs?service=git-receive-pack')).status_code,403)
                self.assertEqual((await c.post(dist.URL + '/git-receive-pack',content=b'test')).status_code,404)
                self.assertEqual((await c.get(dist.URL + '/config')).status_code,404)
                target = dist.URL + '/git-upload-pack'
                self.assertEqual((await c.post(target,content=b'test')).status_code,415)
                headers = {'Content-Type':'application/x-git-upload-pack-request'}
                self.assertEqual((await c.post(target,headers=headers,content=b'x'*(dist.MAX_REQUEST+1))).status_code,413)
                with patch.object(dist, 'git_response') as backend:
                    import gzip
                    bad = gzip.compress(b'x'*(dist.MAX_REQUEST+1))
                    self.assertEqual((await c.post(target,headers={**headers,'Content-Encoding':'gzip'},content=bad)).status_code,413)
                    backend.assert_not_called()
        asyncio.run(check())

