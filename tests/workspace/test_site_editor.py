import os
import gzip
import hashlib
import io
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager, ExitStack
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from panel_i18n import catalog

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='site-editor-tests-'))
from workspace import app, paseo_access as access, site_editor_git as git, site_editor_b2 as b2
from workspace.state import Store


@contextmanager
def serve(application):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        server = uvicorn.Server(uvicorn.Config(application, log_level='error', access_log=False, lifespan='off'))
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(500):
                if server.started:
                    break
                time.sleep(.01)
            if not server.started:
                raise RuntimeError('Test HTTP service did not start')
            yield 'http://127.0.0.1:' + str(sock.getsockname()[1])
        finally:
            server.should_exit = True
            thread.join(10)


def command(*args, cwd):
    return subprocess.check_output(['git', '-c', 'user.name=Test', '-c', 'user.email=test@localhost',
                                    *args], cwd=cwd, stderr=subprocess.PIPE, text=True).strip()


class EditorTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.store = Store(self.root / 'crm')
        self.store.initialize()
        stack.enter_context(patch.object(app, 'store', self.store))
        self.owner = {'Remote-User': app.OWNER, 'X-Workspace-Proxy': self.store.read()['board_key'], 'Origin': app.ORIGIN}
        self.auth = {'Authorization': 'Bearer ' + 'c' * 64}
        with self.store.transaction() as s:
            access.register_owner(s, access.digest('c' * 64), 'Computer 1', 'integrator')
            access.register_owner(s, access.digest('d' * 64), 'Computer 2', 'integrator')
        self.addr = stack.enter_context(serve(app.app))
        self.http = stack.enter_context(httpx.Client(base_url=self.addr, trust_env=False, timeout=60))
        self.board = '/board/api/site/editor'
        self.api = '/paseo/api/site-editor'
        self.form = {'action': 'save', 'revision': 0, 'repository': 'https://github.com/private-owner/secret-shop.git',
                     'token': 'synthetic-owner-pat'}

    def change(self, **fields):
        data = {**self.form, **fields}
        return self.http.post(self.board, headers=self.owner, json=data)

    def test_owner_write_only_fields_conflicts_rotation_and_disconnection(self):
        clean = {'configured': False, 'revision': 0}
        self.assertEqual(self.http.get(self.board, headers=self.owner).json(), clean)
        for headers, status in [(self.auth, 401), ({**self.owner, 'Origin': 'http://elsewhere.test'}, 403)]:
            self.assertEqual(self.http.post(self.board, headers=headers, json=self.form).status_code, status)
        for source in ['https://elsewhere.test/shop/repo', 'https://user:pass@github.com/org/shop', 'org/..', 'E:\\private']:
            self.assertEqual(self.change(repository=source).status_code, 400)
        with patch.object(git, 'head', return_value=('main', 'a' * 40)) as head:
            self.assertEqual(self.change(action='check').json(), clean)
            self.assertNotIn('site_editor', self.store.read())
            self.assertEqual(self.change().json(), {'configured': True, 'revision': 1})
            central = self.store.read()['site_editor']
            self.assertEqual(central['repository'], 'private-owner/secret-shop')
            self.assertEqual(self.change().status_code, 409)
            self.assertEqual(self.change(repository='other/site', token='', revision=1).status_code, 400)
            self.assertEqual(self.change(repository='', token='rotated-pat', revision=1).status_code, 200)
            self.assertEqual(self.store.read()['site_editor']['binding'], central['binding'])
            self.assertEqual(self.change(action='check', repository='', token='', revision=2).status_code, 200)
            self.assertEqual(head.call_args.args[0]['token'], 'rotated-pat')
            for path, headers in [(self.board, self.owner), ('/board/api/settings', self.owner),
                                  (self.api, self.auth), (self.api + '?skills=true', self.auth),
                                  ('/paseo/api/status', self.auth)]:
                r = self.http.get(path, headers=headers)
                self.assertEqual(r.status_code, 200, path)
                for private in [central['repository'], self.form['token'], 'rotated-pat', 'E:\\ai\\topclimat58-site']:
                    self.assertNotIn(private, r.text)
            r = self.change(action='clear', revision=2)
            self.assertEqual(r.json(), {'configured': False, 'revision': 3})
            self.assertNotIn('rotated-pat', self.store.path.read_text())
            self.assertEqual(self.http.post(self.api + '/' + '1' * 32 + '/begin', headers=self.auth).status_code, 409)

    def test_owner_connection_identifies_the_failed_step_without_mutating_github(self):
        greeting = b'001f# service=git-receive-pack\n0000'
        mime = 'application/x-git-receive-pack-advertisement'
        git_client = httpx.Client
        texts = catalog('board', 'ru')
        cases = [
            ('repository', 401, {}, 'token_rejected'),
            ('repository', 404, {}, 'repository_access'),
            ('repository', 403, {'x-ratelimit-remaining': '0'}, 'rate_limited'),
            ('repository', 503, {}, 'github_failed'),
            ('push', 401, {}, 'push_denied'),
            ('push', 403, {}, 'push_denied'),
            ('push', 200, {'content-type': 'text/html'}, 'github_failed'),
            ('push', 200, {'content-type': mime}, 'github_failed'),  # wrong greeting
            ('workflow', 403, {}, 'workflow_access'),
            ('workflow', 404, {}, 'workflow_missing'),
            ('workflow', 429, {}, 'rate_limited'),
            ('workflow', 200, {}, 'workflow_inactive'),
        ]
        for failing, status, headers, expected in cases:
            with self.subTest(failing=failing, status=status, expected=expected):
                visited = []
                def serve_git(request):
                    self.assertEqual(request.method, 'GET')
                    if request.url.host == 'github.com':
                        step = 'push'
                        self.assertEqual(request.url.params.get('service'), 'git-receive-pack')
                        self.assertEqual(request.headers['authorization'], git.credentials(self.form))
                    else:
                        self.assertEqual(request.url.host, 'api.github.com')
                        self.assertEqual(request.headers['authorization'], 'Bearer ' + self.form['token'])
                        step = 'workflow' if request.url.path.endswith(git.WORKFLOW) else 'repository'
                    visited.append(step)
                    if step == failing:
                        return httpx.Response(status, headers=headers,
                                              json={'state':'disabled_manually','message':self.form['token']})
                    if step == 'repository':
                        return httpx.Response(200, json={'default_branch':'main','permissions':{'push':True}})
                    return httpx.Response(200, headers={'content-type':mime}, content=greeting)

                with patch.object(httpx, 'Client', side_effect=lambda **kw: git_client(
                        transport=httpx.MockTransport(serve_git), **kw)), \
                        patch.object(git, 'refs', return_value={'refs/heads/main':'a'*40}):
                    res = self.http.post(self.board, headers={**self.owner, 'Accept-Language':'ru'}, json=self.form)
                self.assertEqual(res.status_code, 502)
                self.assertEqual(res.json(), {'detail': texts['site_git.' + expected]})
                self.assertEqual(visited[-1], failing)
                self.assertNotIn('site_editor', self.store.read())

    def test_real_private_git_relay_approval_and_reconciliation(self):
        remote = self.root / 'secret-shop.git'
        seed = self.root / 'seed'
        command('init', '-b', 'main', seed, cwd=self.root)
        (seed / 'content').write_text('original')
        binary = hashlib.shake_256(b'catalogue image').digest(256*1024)
        (seed / 'image.bin').write_bytes(binary)
        command('add', '.', cwd=seed)
        command('commit', '-m', 'base', cwd=seed)
        base = command('rev-parse', 'HEAD', cwd=seed)
        command('clone', '--bare', seed, remote, cwd=self.root)
        command('config', 'uploadpack.allowFilter', 'true', cwd=remote)
        command('config', 'http.receivepack', 'true', cwd=remote)
        upstream, seen, dispatches = FastAPI(), [], []

        @upstream.api_route('/secret-shop.git/{part:path}', methods=['GET', 'POST'])
        async def service(request: Request, part: str):
            expected = git.credentials({'token':self.form['token']})
            seen.append((part, request.headers.get('authorization') == expected))
            if not seen[-1][1]:
                return Response(status_code=401)
            data = await request.body()
            env = {'PATH':os.defpath, 'GIT_PROJECT_ROOT':str(self.root), 'GIT_HTTP_EXPORT_ALL':'1',
                   'PATH_INFO':request.url.path, 'REQUEST_METHOD':request.method, 'REMOTE_USER':'fixture',
                   'QUERY_STRING':request.url.query, 'CONTENT_TYPE':request.headers.get('content-type', ''),
                   'CONTENT_LENGTH':str(len(data)), 'HTTP_GIT_PROTOCOL':request.headers.get('git-protocol', '')}
            result = subprocess.check_output(['git', 'http-backend'], input=data, env=env, stderr=subprocess.PIPE)
            headers, _, payload = result.partition(b'\r\n\r\n')
            mime = next(h.split(b': ', 1)[1] for h in headers.splitlines() if h.lower().startswith(b'content-type:'))
            return Response(payload, media_type=mime.decode())

        upstream_url = self.enterContext(serve(upstream))
        self.enterContext(patch.object(git, 'remote', return_value=upstream_url + '/secret-shop.git'))
        def rest(cfg, path, *, ref=None, denied=None):
            self.assertEqual(cfg['token'], self.form['token'])
            if not path:
                return {'default_branch': 'main'}  # GitHub can omit the account permissions object.
            if path == git.WORKFLOW:
                return {'state': 'active'}
            if ref:
                dispatches.append(ref)
                raise HTTPException(502, 'editorDispatchUnknown')
            return {'workflow_runs': [{'id':6, 'event':'workflow_dispatch', 'head_branch':dispatches[0],
                                       'head_sha':dispatches[0][10:], 'status':'completed', 'conclusion':'success'}]}
        self.enterContext(patch.object(git, 'github', side_effect=rest))
        self.assertEqual(self.change().status_code, 200)
        self.assertEqual(command('for-each-ref', '--format=%(refname)', cwd=remote), 'refs/heads/main')
        self.assertEqual(dispatches, [])
        path = self.api + '/' + '1' * 32
        other = self.api + '/' + '2' * 32
        for task in [path, other]:
            self.assertEqual(self.http.post(task + '/begin', headers=self.auth).json(),
                             {'base':base,'sourceScope':access.digest(self.store.read()['site_editor']['binding'])})
        source = path + '/source.git'
        self.assertEqual(self.http.get(source + '/info/refs?service=git-upload-pack').status_code, 401)
        self.assertEqual(self.http.get(source + '/info/refs?service=git-upload-pack',
                                       headers={'Authorization':'Bearer ' + 'd' * 64}).status_code, 404)
        self.assertEqual(self.http.get(source + '/info/refs?service=git-receive-pack', headers=self.auth).status_code, 403)
        self.assertEqual(self.http.post(source + '/git-receive-pack', headers=self.auth).status_code, 404)
        work = self.root / 'work'
        command('init', work, cwd=self.root)
        command('-c', 'http.extraHeader=Authorization: ' + self.auth['Authorization'], 'fetch', '--depth=1',
                self.addr + source, base, cwd=work)
        command('checkout', '-b', 'candidate', base, cwd=work)
        (work / 'content').write_text('approved output')
        (work / 'image.bin').write_bytes(binary[:90000] + b'edit' + binary[90004:])
        command('commit', '-am', 'tested', cwd=work)
        sha = command('rev-parse', 'HEAD', cwd=work)
        bundle = self.root / 'candidate.bundle'
        command('bundle', 'create', bundle, 'refs/heads/candidate', '^' + base, cwd=work)
        headers = {**self.auth, 'Content-Type':'application/x-git-bundle'}
        def send(key, revision):
            return self.http.put(key + '/' + revision + '/publish', content=bundle.read_bytes(), headers=headers)
        self.assertEqual(self.http.post(path + '/' + sha + '/dispatch', headers=self.auth).status_code, 409)
        self.assertEqual(send(path, 'f' * 40).status_code, 400)
        self.assertEqual(command('rev-parse', 'main', cwd=remote), base)
        self.assertEqual(send(path, sha).json(), {'stage':'pushed', 'issue':''})
        self.assertEqual(send(path, sha).json()['stage'], 'pushed')
        self.assertEqual(command('rev-parse', 'main', cwd=remote), sha)
        self.assertEqual(command('rev-parse', 'refs/tags/' + git.tag(sha), cwd=remote), sha)
        self.assertEqual(send(other, 'f' * 40).json()['detail'], 'editorBaseChanged')
        for _ in range(2):
            self.assertEqual(self.http.post(path + '/' + sha + '/dispatch', headers=self.auth).json()['stage'], 'uncertain')
        self.assertEqual(dispatches, [git.tag(sha)])
        self.assertEqual(self.http.get(path + '/status', headers=self.auth).json(), {'stage':'deployed', 'issue':''})
        self.assertTrue(seen and all(correct_auth for _, correct_auth in seen))
        self.assertEqual(self.change(repository='another/site', revision=1).status_code, 200)
        self.assertEqual(self.http.get(path + '/status', headers=self.auth).json()['detail'], 'editorTargetChanged')
        with self.store.transaction() as s:
            s['paseo']['people']['owner']['role'] = 'sales'
        self.assertEqual(self.http.get(source + '/info/refs?service=git-upload-pack', headers=self.auth).status_code, 403)

    def test_b2_ranges_finish_before_slow_consumption_and_retry_only_the_incomplete_range(self):
        body = b'ABCDEFGHIJ'
        snapshot = {'size':len(body), 'id':'version-one', 'url':'https://storage.example/file', 'headers':{}}
        calls, closed = [], []

        class Block(httpx.SyncByteStream):
            def __init__(self, value):
                self.value = value
            def __iter__(self):
                yield self.value
            def close(self):
                closed.append(True)

        def backend(request):
            self.assertEqual(request.method, 'GET')
            self.assertEqual(request.url.params['fileId'], snapshot['id'])
            span = request.headers['range']
            calls.append(span)
            lo, hi = map(int, span.removeprefix('bytes=').split('-'))
            value = body[lo:hi + 1]
            if span == 'bytes=4-7' and calls.count(span) == 1:
                value = value[:1]
            return httpx.Response(206, headers={'X-Bz-File-Id':snapshot['id'], 'Content-Range':f'bytes {lo}-{hi}/10'},
                                  stream=Block(value))

        with patch.object(b2, 'RANGE_BYTES', 4), httpx.Client(transport=httpx.MockTransport(backend)) as http:
            parts = (b2.read_range(http, snapshot, i) for i in range(0, len(body), 4))
            self.assertEqual(next(parts), body[:4])
            self.assertEqual((len(closed), calls), (1, ['bytes=0-3']))
            self.assertEqual(b''.join(parts), body[4:])
            self.assertEqual(calls, ['bytes=0-3', 'bytes=4-7', 'bytes=4-7', 'bytes=8-9'])
            self.assertEqual(len(closed), 4)
        expected = {'X-Bz-File-Id':'version-one', 'Content-Range':'bytes 0-3/10'}
        for status, headers, data in [(200, expected, body), (206, {**expected, 'X-Bz-File-Id':'other'}, body[:4]),
                                      (206, {**expected, 'Content-Range':'bytes 1-4/10'}, body[:4]),
                                      (206, expected, body[:5]), (206, expected, b'')]:
            with self.subTest(status=status, headers=headers, length=len(data)), patch.object(b2, 'RANGE_BYTES', 4):
                with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, headers=headers, content=data))) as http:
                    with self.assertRaises((ValueError, EOFError)):
                        b2.read_range(http, snapshot, 0)

    def test_b2_read_ahead_is_bounded_and_delivers_ranges_in_order(self):
        body = b'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
        entered, completed = [], []
        lock, release, wave = threading.Lock(), threading.Event(), threading.Barrier(3)
        def part(http, snapshot, start, stopped):
            with lock:
                entered.append(start)
            if start < 12:
                wave.wait(3)
            if start == 0:
                self.assertTrue(release.wait(3))
            with lock:
                completed.append(start)
            if start == 8:
                release.set()
            return body[start:start+4]
        stopped = threading.Event()
        with patch.object(b2,'RANGE_BYTES',4), patch.object(b2,'read_range',part), ThreadPoolExecutor(3) as pool:
            parts = b2.ordered_ranges(None, {'size':len(body)}, pool, stopped)
            self.assertEqual(next(parts), body[:4])
            self.assertEqual(set(entered), {0,4,8})
            self.assertLess(completed.index(8), completed.index(0))
            self.assertEqual(b''.join(parts), body[4:])
        self.assertTrue(stopped.is_set())
        stopped.clear()
        with patch.object(b2,'RANGE_BYTES',4), patch.object(b2,'read_range',part), ThreadPoolExecutor(3) as pool:
            parts = b2.ordered_ranges(None, {'size':len(body)}, pool, stopped)
            next(parts); parts.close()
            self.assertTrue(stopped.is_set())

    def test_b2_rejects_mutation_and_unknown_rights_and_streams_only_verified_restore_inputs(self):
        prefix, bucket, key = 'website/', 'backup-bucket', 'fixture-read-key'
        name, password = 'topclimat58-site-20261204T010000Z', 'archive test password'
        original = {'database.sql.gz':gzip.compress(b'CREATE DATABASE test;'), 'media.tar.gz':gzip.compress(b'test media'),
                    'env':b'SECRET_PRODUCTION_ENV_VALUE', 'manifest.json':b'{}'}
        gnupg = self.root / 'gnupg'
        gnupg.mkdir(mode=0o700)
        def encrypt(folder, entries):
            manifest = ''.join(hashlib.sha256(v).hexdigest() + '  ' + k + '\n' for k,v in entries.items()).encode()
            plain, cipher = self.root / 'in.tar', self.root / (folder + '.gpg')
            with tarfile.open(plain, 'w') as archive:
                for entry, data in {**entries,'SHA256SUMS':manifest}.items():
                    member = tarfile.TarInfo(folder + '/' + entry)
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
            subprocess.run(['gpg','--homedir',str(gnupg),'--batch','--pinentry-mode','loopback','--passphrase-fd','0',
                            '--symmetric','--cipher-algo','AES256','--compress-algo','none','--output',cipher,plain],
                           input=password.encode()+b'\n',stderr=subprocess.PIPE,check=True)
            return cipher.read_bytes()
        encrypted = encrypt(name, original)
        old_name = name.replace('20261204','20261203')
        old_inputs = {k:gzip.compress(('older '+k).encode()) for k in b2.PARTS}
        old_encrypted = encrypt(old_name, old_inputs)
        digest = hashlib.sha256(encrypted).hexdigest()
        caps = ['readFiles','listFiles']
        allowed = {'buckets':[{'id':'one', 'name':bucket}], 'namePrefix':prefix+'topclimat58-site-', 'capabilities':caps}
        item = {'bucketId':'one','action':'upload','contentLength':len(encrypted),'fileId':'object-2',
                'fileName':prefix+name+'.tar.gpg','fileInfo':{'sha256':digest}}
        old = {**item,'fileId':'older','fileName':prefix+old_name+'.tar.gpg','contentLength':len(old_encrypted),
               'fileInfo':{'sha256':hashlib.sha256(old_encrypted).hexdigest()}}
        reads = []
        def backend(request):
            self.assertEqual(request.method, 'GET')
            op = request.url.path.rsplit('/',1)[1]
            reads.append(op)
            if op == 'b2_authorize_account':
                self.assertTrue(request.headers['authorization'].startswith('Basic '))
                return httpx.Response(200,json={'authorizationToken':'session-token','apiInfo':{'storageApi':{
                    'apiUrl':'https://api001.backblazeb2.com','downloadUrl':'https://f001.backblazeb2.com','allowed':allowed}}})
            self.assertEqual(request.headers['authorization'], 'session-token')
            if op == 'b2_list_file_names':
                if 'startFileName' not in request.url.params:
                    return httpx.Response(200,json={'files':[old], 'nextFileName':item['fileName']})
                other = {**item,'fileName':prefix+'extra/'+name+'.tar.gpg'}
                return httpx.Response(200,json={'files':[other,item],'nextFileName':None})
            self.assertEqual(op, 'b2_download_file_by_id')
            file_id = request.url.params['fileId']
            return httpx.Response(200,headers={'x-bz-file-id':file_id},content={'object-2':encrypted,'older':old_encrypted}[file_id])
        self.enterContext(patch.object(b2,'client',side_effect=lambda:httpx.Client(transport=httpx.MockTransport(backend))))
        form = {'action':'save','revision':0,'key_id':'key-id','key':key,'bucket':bucket,'prefix':prefix,'passphrase':password}
        url = self.board+'/backup'
        self.assertEqual(self.http.post(url,headers=self.auth,json=form).status_code,401)
        self.assertEqual(self.http.post(url,headers={**self.owner,'Origin':'http://elsewhere.test'},json=form).status_code,403)
        for extra in ['writeFiles','deleteFiles','writeKeys','writeBucketLogging','bypassGovernance','newCapability']:
            caps.append(extra)
            for action in ['check','save']:
                self.assertEqual(self.http.post(url,headers=self.owner,json={**form,'action':action}).status_code,422)
            caps.pop()
        self.assertEqual(set(reads), {'b2_authorize_account'})
        self.assertNotIn('site_editor_b2',self.store.read())
        caps.remove('readFiles')
        self.assertEqual(self.http.post(url,headers=self.owner,json=form).status_code,422)
        caps.append('readFiles')
        self.assertEqual(self.http.post(url,headers=self.owner,json={**form,'action':'check','passphrase':''}).json()['configured'],False)
        self.assertEqual(self.http.post(url,headers=self.owner,json={**form,'passphrase':''}).status_code,422)
        self.assertNotIn('site_editor_b2',self.store.read())
        result = self.http.post(url,headers=self.owner,json=form)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json(),{'bucket':bucket,'prefix':prefix,'configured':True,'revision':1})
        with patch.object(git,'head',return_value=('main','a'*40)):
            self.change()
            task = self.api+'/'+'f'*32
            self.assertEqual(self.http.post(task+'/begin',headers=self.auth).status_code,200)
        metadata = self.http.get(task+'/backup?latest=true',headers=self.auth).json()
        self.assertEqual(metadata['version'],digest)
        self.assertEqual(metadata['stamp'],'20261204T010000Z')
        download = task+'/backup/'+metadata['scope']+'/'+digest
        listing = self.api+'/backups'
        self.assertIn(self.http.get(listing).status_code,(401,403))
        options = self.http.get(listing,headers=self.auth).json()
        self.assertEqual(options,{'scope':metadata['scope'],'latestStamp':'20261204T010000Z','backups':[
            {'stamp':'20261204T010000Z','version':digest},{'stamp':'20261203T010000Z','version':old['fileInfo']['sha256']}]})
        chosen = options['backups'][1]
        self.assertEqual(self.http.get(task+'/backup',params={'stamp':chosen['stamp']},headers=self.auth).json(),
                         {**chosen,'scope':metadata['scope']})
        old_url = task+'/backup/'+metadata['scope']+'/'+chosen['version']+'?stamp='+chosen['stamp']
        self.assertEqual(self.http.get(old_url,headers={'Authorization':'Bearer '+'d'*64}).status_code,404)
        old_response = self.http.get(old_url,headers=self.auth)
        self.assertEqual(old_response.status_code,200)
        with tarfile.open(fileobj=io.BytesIO(old_response.content)) as archive:
            for entry in b2.PARTS:
                self.assertEqual(archive.extractfile(entry).read(),old_inputs[entry])
        for offset in (0, 529, len(old_response.content)-2048):
            resumed = self.http.get(old_url,headers={**self.auth,'X-XCRM-Backup-Offset':str(offset)})
            self.assertEqual(resumed.headers['x-xcrm-backup-offset'],str(offset))
            self.assertEqual(resumed.content,old_response.content[offset:])
        self.assertEqual(self.http.get(old_url,headers={**self.auth,'X-XCRM-Backup-Offset':'-1'}).status_code,400)
        self.assertEqual(self.http.get(old_url,headers={'X-XCRM-Backup-Offset':'12'}).status_code,401)
        self.assertEqual(self.http.get(download+'?stamp='+chosen['stamp'],headers=self.auth).json()['detail'],'editorB2Unavailable')
        old['action']='hide'
        self.assertEqual(self.http.get(old_url,headers=self.auth).json()['detail'],'editorB2Unavailable')
        self.assertEqual(self.http.get(task+'/backup?stamp='+chosen['stamp'],headers=self.auth).status_code,409)
        old['action']='upload'
        item['fileInfo']={}
        self.assertEqual(self.http.get(task+'/backup?latest=true',headers=self.auth).json()['detail'],'editorB2Archive')
        self.assertEqual(self.http.get(listing,headers=self.auth).json()['backups'],[chosen])
        item['fileInfo']={'sha256':digest}
        self.assertEqual(self.http.get(download,headers={'Authorization':'Bearer '+'d'*64}).status_code,404)
        response = self.http.get(download,headers=self.auth)
        self.assertEqual(response.status_code,200,response.text[:100] if response.status_code!=200 else '')
        with tarfile.open(fileobj=io.BytesIO(response.content)) as archive:
            self.assertEqual(set(archive.getnames()),{*b2.PARTS,'SHA256SUMS'})
            for entry in b2.PARTS:
                self.assertEqual(archive.extractfile(entry).read(),original[entry])
        selected = b2.snapshot(self.store.read()['site_editor_b2'])
        with patch.object(b2,'read_range',side_effect=httpx.ReadTimeout('synthetic outage')):
            with self.assertRaisesRegex(ConnectionError,'^backup_read_interrupted$'):
                b''.join(b2.download(selected,password,529))
        for private in [original['env'],password.encode(),key.encode(),bucket.encode(),b'session-token']:
            self.assertNotIn(private,response.content)
            self.assertNotIn(private,str(metadata).encode())
        caps.append('writeFiles')
        self.assertEqual(self.http.get(download,headers=self.auth).json()['detail'],'editorB2Rights')
        self.assertEqual(self.http.get(download,headers={**self.auth,'X-XCRM-Backup-Offset':'529'}).json()['detail'],'editorB2Rights')
        self.assertEqual(self.http.get(listing,headers=self.auth).json()['detail'],'editorB2Rights')
        caps.pop()
        for wrong in ['bad password','bad hash']:
            bad = {'name':name+'.tar.gpg','size':len(encrypted),'version':digest if wrong=='bad password' else '0'*64}
            pieces = bytearray()
            try:
                for block in b2.filtered_tar([encrypted],bad,'wrong' if wrong=='bad password' else password):
                    pieces.extend(block)
            except (HTTPException,tarfile.TarError):
                pass
            self.assertNotIn(b'SHA256SUMS',pieces)
        self.assertEqual(self.http.post(url,headers=self.owner,json={'revision':1,'action':'clear'}).status_code,200)
        self.assertEqual(self.http.get(task+'/backup',headers=self.auth).json(),{'scope':''})
        self.assertEqual(self.http.get(listing,headers=self.auth).json(),{'scope':'','latestStamp':'','backups':[]})
        self.assertEqual(self.http.get(download,headers=self.auth).status_code,409)
