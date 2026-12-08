"""Owner UI bridge to the real Hermes gateway and its native device login.

No Docker socket or host commands. Each container has its own role, credentials and home.
The upstream image's init still owns PID 1 and drops this process to the Hermes user.
"""
import hmac
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from assistant_models import DEFAULT, validate_choice

ROLE = os.environ['AGENT_ROLE']
HOME = Path(os.getenv('HERMES_HOME', '/opt/data'))
KEY = Path(os.environ['AGENT_KEY_FILE']).read_text().strip()
HOME.mkdir(exist_ok=True)
os.umask(0o077)
mutex = threading.RLock()
login = {'status': 'idle'}
login_process = None
gateway = None
settings = None
applied_choice = None
model_check_lock = threading.Lock()
restart = threading.Event()
stop = threading.Event()


def atomic(path, text):
    temp = path.with_suffix('.new')
    temp.write_text(text)
    temp.chmod(0o600)
    temp.replace(path)


def configuration(cfg):
    # Explicit platform lists plus suppression of all built-in toolsets. Only our MCP tools remain.
    import toolsets
    from hermes_cli.config import DEFAULT_CONFIG, save_env_value
    # Hermes resolves profile secrets again while loading gateway configuration.
    # Keep its native secret store consistent with the workspace-owned key.
    save_env_value('API_SERVER_KEY', cfg['api_key'])
    (HOME / '.env').chmod(0o600)
    choice = validate_choice(cfg.get('model_choice', DEFAULT))
    base = {
        '_config_version': DEFAULT_CONFIG['_config_version'],
        'model': {'provider': 'openai-codex', 'default': choice['model']},
        'agent': {'max_turns': 12, 'disabled_toolsets': list(toolsets.TOOLSETS)},
        'platform_toolsets': {p: [] for p in ('cli', 'telegram', 'api_server', 'cron')},
        'memory': {'memory_enabled': False, 'user_profile_enabled': False},
        'approvals': {'mode': 'manual', 'unattended_mode': 'deny', 'cron_mode': 'deny'},
        'terminal': {'cwd': '/opt/data'},
        # Keep the declared adapter setting and native profile secret identical.
        'gateway': {'platforms': {'api_server': {'enabled': True, 'key': cfg['api_key'],
                                                'direct_model_requests': False}}},
    }
    if choice['effort'] is not None:
        base['agent']['reasoning_effort'] = choice['effort']
    if ROLE == 'staff':
        base['gateway']['platforms']['telegram'] = {
            'enabled': bool(cfg['token'] and cfg['allowed_users']),
            'dm_policy': 'allowlist', 'allow_from': cfg['allowed_users'], 'group_policy': 'disabled',
            # Telegram user IDs are positive; no staff member administers this container through slash commands.
            'allow_admin_from': ['0'], 'group_allow_admin_from': ['0'],
            'user_allowed_commands': ['new', 'reset'],
        }
        base['mcp_servers'] = {
            'workspace': {'command': sys.executable, 'args': ['/opt/x-crm-ai/mcp_server.py'],
                          'env': {'WORKSPACE_KEY': KEY}, 'timeout': 65},
            'corporate_memory': {'url': 'http://hindsight:8888/mcp/x-crm-ai/',
                       'tools': {'include': ['recall', 'reflect', 'retain', 'list_documents', 'get_document', 'get_file']}, 'timeout': 120},
        }
    else:
        base['mcp_servers'] = {'sales': {'command': sys.executable, 'args': ['/opt/x-crm-ai/client_mcp.py'],
                                        'env': {'AGENT_KEY_FILE': os.environ['AGENT_KEY_FILE']}, 'timeout': 65}}
    # JSON is a YAML subset; avoid adding another YAML parser to the upstream image.
    atomic(HOME / 'config.yaml', json.dumps(base, ensure_ascii=False, indent=2))
    default_prompt = (Path(__file__).with_name('prompts') / (ROLE + '.md')).read_text(encoding='utf-8')
    atomic(HOME / 'SOUL.md', cfg.get('prompt', default_prompt).strip() + '\n')


def connected():
    try:
        from hermes_cli.auth_codex import _read_codex_tokens
        return bool(_read_codex_tokens(_lock=False)['tokens'].get('refresh_token'))
    except Exception:
        return False


def login_reader(proc):
    global login_process
    # Parse only the one-time code. Raw auth output (including errors) never reaches logs or API.
    for raw in iter(proc.stdout.readline, b''):
        line = re.sub(r'\x1b\[[0-9;]*m', '', raw.decode('utf-8', 'replace'))
        match = re.search(r'\b[A-Z0-9]{4}-[A-Z0-9]{4,5}\b', line)
        if match:
            with mutex:
                if login_process is proc:
                    login.update(status='waiting', code=match.group(0), url='https://auth.openai.com/codex/device')
    code = proc.wait()
    with mutex:
        if login_process is proc:
            login.clear()
            login.update(status='connected' if code == 0 and connected() else 'failed')
            login_process = None
            restart.set()


def terminate(proc):
    if proc and proc.poll() is None:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, value, status=200):
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        return settings and hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + settings['api_key'])

    def do_GET(self):
        if not self.authorized():
            return self.respond({}, 401)
        if self.path == '/models':
            return self.model_request('catalog')
        if self.path != '/status':
            return self.respond({}, 404)
        with mutex:
            return self.respond({**login, 'connected': connected(), 'role': ROLE,
                                 'gateway_running': gateway is not None and gateway.poll() is None,
                                 'model': (applied_choice or DEFAULT)['model'],
                                 'effort': (applied_choice or DEFAULT)['effort']})

    def model_request(self, command, choice=None):
        if not model_check_lock.acquire(blocking=False):
            return self.respond({'ok': False, 'error': 'busy'}, 409)
        try:
            with mutex:
                if login_process is not None or not connected():
                    return self.respond({'ok': False, 'error': 'not_connected'}, 409)
            result = subprocess.run([sys.executable, str(Path(__file__).with_name('hermes_models.py')), command],
                input=json.dumps(choice or {}), text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=70, cwd='/opt/hermes')
            value = json.loads(result.stdout)
            return self.respond(value)
        except Exception:
            return self.respond({'ok': False, 'error': 'provider_unavailable'}, 503)
        finally:
            model_check_lock.release()

    def do_POST(self):
        global login_process, login
        if not self.authorized():
            return self.respond({}, 401)
        if self.path == '/dialog-reply' and ROLE == 'client':
            import dialog_model
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= dialog_model.MAX_BODY:
                    return self.respond({}, 400)
                turn = json.loads(self.rfile.read(size))
                with mutex:
                    if login_process is not None or not connected():
                        return self.respond({}, 409)
                    cfg, headers = settings, dialog_model.provider_headers()
                result = dialog_model.broker(turn, cfg, KEY, headers)
            except Exception:
                return self.respond({}, 503)
            return self.respond(result)
        if self.path == '/verify-model':
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 2048:
                    return self.respond({'ok': False, 'error': 'invalid_choice'}, 400)
                choice = validate_choice(json.loads(self.rfile.read(size)))
            except (ValueError, TypeError):
                return self.respond({'ok': False, 'error': 'invalid_choice'}, 400)
            return self.model_request('verify', choice)
        if self.path not in ('/login', '/cancel', '/disconnect'):
            return self.respond({}, 404)
        with mutex:
            if model_check_lock.locked():
                return self.respond({'ok': False, 'error': 'busy'}, 409)
            old, login_process = login_process, None
            terminate(old)
            login = {'status': 'idle'}
            if self.path == '/login':
                code = ('from hermes_cli.auth_codex import _codex_device_code_login, _save_codex_tokens; '
                        'd=_codex_device_code_login(); _save_codex_tokens(d["tokens"],d.get("last_refresh"))')
                login_process = subprocess.Popen([sys.executable, '-u', '-c', code], stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True, cwd='/opt/hermes')
                login = {'status': 'starting', 'started_at': int(time.time()), 'expires_at': int(time.time()) + 960}
                threading.Thread(target=login_reader, args=(login_process,), daemon=True).start()
            elif self.path == '/disconnect':
                terminate(gateway)
                # This container only holds its own model session; never touch Hindsight or the other profile.
                for name in ('auth.json', 'auth.json.bak'):
                    (HOME / name).unlink(missing_ok=True)
                restart.set()
            self.respond(dict(login))


def main():
    global settings, gateway, login_process, applied_choice
    # The container's PID namespace changed; only this runner starts a gateway.
    # Keep the upstream cleanup without its competing s6 profile autostart.
    from hermes_cli.container_boot import _cleanup_stale_runtime_files
    _cleanup_stale_runtime_files(HOME)
    server = ThreadingHTTPServer(('0.0.0.0', 8765), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    revision = None
    while not stop.is_set():
        try:
            r = httpx.get('http://workspace:8090/agent-config/' + ROLE,
                         headers={'Authorization': 'Bearer ' + KEY}, timeout=10)
            r.raise_for_status()
            cfg = r.json()
            with mutex:
                settings = cfg
                if login_process and time.time() > login.get('expires_at', 0):
                    old, login_process = login_process, None
                    terminate(old)
                    login.clear()
                    login.update(status='expired')
                if cfg['revision'] != revision or restart.is_set() or gateway is None or gateway.poll() is not None:
                    terminate(gateway)
                    configuration(cfg)
                    env = {**os.environ, 'API_SERVER_ENABLED': 'true', 'API_SERVER_HOST': '0.0.0.0',
                           'API_SERVER_KEY': cfg['api_key'], 'HERMES_TIMEZONE': cfg['timezone'],
                           'HERMES_GATEWAY_NO_SUPERVISE': '1', 'HERMES_LOG_LEVEL': 'WARNING'}
                    for key in ('TELEGRAM_BOT_TOKEN', 'TELEGRAM_ALLOWED_USERS', 'TELEGRAM_ALLOW_ALL_USERS'):
                        env.pop(key, None)
                    if ROLE == 'staff' and cfg['token'] and cfg['allowed_users']:
                        env['TELEGRAM_BOT_TOKEN'] = cfg['token']
                        env['TELEGRAM_ALLOWED_USERS'] = ','.join(cfg['allowed_users'])
                    gateway = subprocess.Popen(['hermes', 'gateway', 'run', '--no-supervise'], env=env,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        cwd='/opt/hermes', start_new_session=True)
                    applied_choice = validate_choice(cfg.get('model_choice', DEFAULT))
                    revision = cfg['revision']
                    restart.clear()
        except Exception as error:
            print('Hermes service configuration unavailable: ' + type(error).__name__, flush=True)
        stop.wait(5)
    terminate(login_process)
    terminate(gateway)
    server.shutdown()


if __name__ == '__main__':
    main()
