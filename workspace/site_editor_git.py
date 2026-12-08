"""GitHub access for the owner-configured site editor. No upstream identifiers leave XCRM."""
import base64
import os
import re
import subprocess
from pathlib import Path

import httpx
from fastapi import HTTPException

SHA = re.compile(r'[a-f0-9]{40}')
WORKFLOW = '/actions/workflows/deploy.yml'
BUNDLE_LIMIT = 128 * 1024 * 1024


def repository(value):
    match = re.fullmatch(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)?'
                         r'([a-z0-9-]{1,39})/([a-z0-9_.-]{1,100}?)(?:\.git)?/?', value, re.I | re.ASCII)
    if not match or match[2] in ('.', '..'):
        raise HTTPException(400, 'editorRepo')
    return (match[1] + '/' + match[2]).lower()


def remote(cfg):
    return 'https://github.com/' + cfg['repository'] + '.git'


def credentials(cfg):
    return 'Basic ' + base64.b64encode(('x-access-token:' + cfg['token']).encode('ascii')).decode('ascii')


def git(cfg, *args, cwd=None):
    env = {'PATH': os.defpath, 'LC_ALL': 'C', 'GIT_TERMINAL_PROMPT': '0',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_COUNT': '1',
           'GIT_CONFIG_KEY_0': 'http.' + remote(cfg) + '.extraHeader',
           'GIT_CONFIG_VALUE_0': 'Authorization: ' + credentials(cfg)}
    try:
        result = subprocess.run(['git', '-c', 'core.hooksPath=' + os.devnull, '-c', 'credential.helper=',
                                 '-c', 'http.followRedirects=false', *args], env=env, cwd=cwd,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=180, check=True)
        return result.stdout.decode('utf-8').strip()
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise HTTPException(502, 'editorGit') from None


def connection_error(reply, denied):
    status = reply.status_code
    if status == 429 or (status == 403 and
                         (reply.headers.get('x-ratelimit-remaining') == '0' or 'retry-after' in reply.headers)):
        return 'editorGithubLimit'
    if status == 401 and denied != 'editorPushDenied':
        return 'editorTokenRejected'
    if status == 404 and denied == 'editorWorkflowAccess':
        return 'editorWorkflowMissing'
    if status in (401, 403, 404):
        return denied
    return 'editorGithub'


def github(cfg, path, *, ref=None, denied=None):
    headers = {'Authorization': 'Bearer ' + cfg['token'], 'Accept': 'application/vnd.github+json',
               'X-GitHub-Api-Version': '2026-03-10', 'User-Agent': 'XCRM-site-editor'}
    try:
        with httpx.Client(timeout=20, trust_env=False, follow_redirects=False, headers=headers) as client:
            url = 'https://api.github.com/repos/' + cfg['repository'] + path
            reply = client.post(url, json={'ref': ref}) if ref else client.get(url)
            if not reply.is_success:
                if denied:
                    raise HTTPException(502, connection_error(reply, denied))
                if path == '' and reply.status_code in (401, 403, 404) and connection_error(reply, 'editorGithub') != 'editorGithubLimit':
                    raise HTTPException(403, 'editorGithub')
                raise HTTPException(502, 'editorDispatchUnknown' if ref and reply.status_code >= 500 else 'editorGithub')
            data = {} if reply.status_code == 204 else reply.json()
            if not isinstance(data, dict):
                raise ValueError()
            return data
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, 'editorDispatchUnknown' if ref else 'editorGithub') from None


def refs(cfg, *names):
    output = git(cfg, 'ls-remote', '--refs', remote(cfg), *names)
    pairs = [line.split('\t') for line in output.splitlines()]
    return {name: sha for sha, name in pairs if SHA.fullmatch(sha) and name in names}


def check_push_access(cfg, *, detailed):
    # Git advertises receive-pack before a push. Reading its greeting sends no ref updates.
    prefix = b'001f# service=git-receive-pack\n0000'
    mime = 'application/x-git-receive-pack-advertisement'
    headers = {'Authorization': credentials(cfg), 'Accept': mime, 'Accept-Encoding': 'identity'}
    try:
        with httpx.Client(timeout=20, trust_env=False, follow_redirects=False) as client:
            with client.stream('GET', remote(cfg) + '/info/refs', params={'service': 'git-receive-pack'},
                               headers=headers) as reply:
                if reply.status_code != 200:
                    issue = connection_error(reply, 'editorPushDenied') if detailed else 'editorGithub'
                    if not detailed and reply.status_code in (401,403,404) and connection_error(reply, issue) != 'editorGithubLimit':
                        raise HTTPException(403, issue)
                    raise HTTPException(502, issue)
                if (reply.headers.get('content-type', '').partition(';')[0] != mime
                        or next(reply.iter_bytes(chunk_size=len(prefix)), b'') != prefix):
                    raise HTTPException(502, 'editorGithub')
    except httpx.HTTPError:
        raise HTTPException(502, 'editorGithub') from None


def head(cfg, *, check_workflow=False):
    info = github(cfg, '', denied='editorRepositoryAccess' if check_workflow else None)
    branch = info.get('default_branch')
    if not isinstance(branch, str) or not branch or branch.startswith('-'):
        raise HTTPException(502, 'editorGit')
    git(cfg, 'check-ref-format', '--branch', branch)
    name = 'refs/heads/' + branch
    base = refs(cfg, name).get(name)
    if not base:
        raise HTTPException(502, 'editorGit')
    check_push_access(cfg, detailed=check_workflow)
    if check_workflow and github(cfg, WORKFLOW, denied='editorWorkflowAccess').get('state') != 'active':
        raise HTTPException(502, 'editorWorkflowInactive')
    return branch, base


def tag(sha):
    return 'xcrm-site-' + sha


def push(cfg, job, sha, bundle, authorize):
    branch, base = job['branch'], job['base']
    if github(cfg, '').get('default_branch') != branch:
        raise HTTPException(409, 'editorBaseChanged')
    dest, label = 'refs/heads/' + branch, 'refs/tags/' + tag(sha)
    current = refs(cfg, dest, label)
    if current.get(dest) == sha and current.get(label) == sha:
        return
    if current.get(dest) != base or label in current:
        raise HTTPException(409, 'editorBaseChanged')
    # Only Git metadata and the approved delta are needed on the VPS. No site checkout or build.
    bare = Path(bundle).parent / 'relay.git'
    git(cfg, 'clone', '--bare', '--depth=1', '--filter=blob:none', '--no-tags', '--single-branch',
        '--branch', branch, '--', remote(cfg), str(bare))
    if git(cfg, 'rev-parse', 'HEAD', cwd=bare) != base:
        raise HTTPException(409, 'editorBaseChanged')
    if git(cfg, 'bundle', 'list-heads', str(bundle), cwd=bare) != sha + ' refs/heads/candidate':
        raise HTTPException(400, 'editorBundle')
    git(cfg, 'bundle', 'unbundle', str(bundle), cwd=bare)
    if git(cfg, 'cat-file', '-t', sha, cwd=bare) != 'commit' or git(cfg, 'show', '-s', '--format=%P', sha, cwd=bare) != base:
        raise HTTPException(409, 'editorBaseChanged')
    authorize()
    git(cfg, 'push', '--atomic', '--force-with-lease=' + dest + ':' + base, '--force-with-lease=' + label + ':',
        'origin', sha + ':' + dest, sha + ':' + label, cwd=bare)
