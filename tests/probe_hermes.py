"""Probe the real upstream policy resolver and the role's stdio MCP surface without model calls."""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

import httpx

from hermes_cli.tools_config import _get_platform_tools
from hermes_cli.config import load_env
from gateway.slash_access import policy_from_extra
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# The staff profile gets exactly the shared business tools: calendars/CRM plus three catalogue
# read tools. Site owner (write) tools exist only on the owner's ChatGPT surface.
STAFF_TOOLS = {'get_agenda', 'create_manager', 'delete_manager', 'save_deal', 'create_meeting', 'update_meeting',
               'cancel_meeting', 'create_task', 'complete_task', 'handoff_lead', 'get_lead',
               'refresh_customer_knowledge', 'catalog_search', 'catalog_estimate', 'site_reference'}
CORPORATE_MEMORY = ['recall', 'reflect', 'retain', 'list_documents', 'get_document', 'get_file']
OWNER_TOOLS = {'site_lookup', 'site_attach_image', 'site_preview', 'site_apply', 'site_plan_status',
               'prepare_bot_invitation', 'send_bot_invitation'}


async def main():
    role = os.environ['AGENT_ROLE']
    config = json.loads(Path('/opt/data/config.yaml').read_text())
    assert not Path('/etc/cont-init.d/02-reconcile-profiles').exists(), 'Competing gateway boot manager'
    # A healthy control API alone is insufficient: the real gateway must be
    # owned by our runner and survive configuration polling without restarts.
    deadline = time.monotonic() + 60
    while True:
        try:
            pid = json.loads(Path('/opt/data/gateway.pid').read_text())['pid']
            status = Path(f'/proc/{pid}/status').read_text()
            parent = next(line.split()[1] for line in status.splitlines() if line.startswith('PPid:'))
            assert b'/opt/x-crm-ai/hermes_runner.py' in Path(f'/proc/{parent}/cmdline').read_bytes()
            assert next(line.split()[1] for line in status.splitlines() if line.startswith('Uid:')) == '1000'
            break
        except (FileNotFoundError, KeyError, AssertionError):
            if time.monotonic() >= deadline:
                raise
            await asyncio.sleep(1)
    await asyncio.sleep(6)
    assert json.loads(Path('/opt/data/gateway.pid').read_text())['pid'] == pid, 'Gateway restarted unexpectedly'
    # Probe the actual gateway, not just the runner's separate control API.
    # Upstream profile secrets can override environment-only API_SERVER_KEY.
    async with httpx.AsyncClient(timeout=10) as client:
        key = Path(os.environ['AGENT_KEY_FILE']).read_text().strip()
        response = await client.get('http://workspace:8090/agent-config/' + role,
                                    headers={'Authorization': 'Bearer ' + key})
        response.raise_for_status()
        agent_config = response.json()
        api_key = agent_config['api_key']
        assert config['gateway']['platforms']['api_server']['key'] == api_key, 'Gateway credential mismatch'
        assert load_env().get('API_SERVER_KEY') == api_key, 'Profile credential mismatch'
        assert Path('/opt/data/SOUL.md').read_text().strip() == agent_config['prompt'], 'Assistant instructions not applied'
        choice = agent_config['model_choice']
        assert config['model']['default'] == choice['model'], 'Model choice not applied'
        assert config['model']['provider'] == 'openai-codex', 'Unexpected model provider'
        assert config['agent'].get('reasoning_effort') == choice['effort'], 'Reasoning effort not applied'
        from hermes_constants import resolve_reasoning_config, parse_reasoning_effort
        assert resolve_reasoning_config(config, choice['model']) == parse_reasoning_effort(choice['effort'] or '')
        for credential, status in ((api_key, 200), ('invalid-diagnostic-key', 401)):
            response = await client.get('http://127.0.0.1:8642/v1/models',
                                        headers={'Authorization': 'Bearer ' + credential})
            assert response.status_code == status, 'Gateway API authentication failed'
    expected = {'workspace', 'corporate_memory'} if role == 'staff' else {'sales'}
    for platform in ('cli', 'telegram', 'api_server', 'cron'):
        assert _get_platform_tools(config, platform) == expected, 'Unexpected toolset permission'
    if role == 'staff':
        cfg = config['gateway']['platforms']['telegram']
        assert cfg['group_policy'] == 'disabled'
        assert not policy_from_extra(cfg, 'dm').can_run('123456789', 'config')
        assert config['mcp_servers']['corporate_memory']['tools']['include'] == CORPORATE_MEMORY, 'Unexpected memory tools'
    env = dict(os.environ)
    if role == 'staff':
        env['WORKSPACE_KEY'] = Path(env['AGENT_KEY_FILE']).read_text().strip()
    program = 'mcp_server.py' if role == 'staff' else 'client_mcp.py'
    async with stdio_client(StdioServerParameters(command=sys.executable, args=['/opt/x-crm-ai/' + program], env=env)) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            tools = {t.name for t in (await session.list_tools()).tools}
            if role == 'client':
                assert tools == {'search_sales_info', 'estimate_quote'}
            else:
                assert tools == STAFF_TOOLS and not tools & OWNER_TOOLS, 'Unexpected staff tools'
            print(json.dumps({'role': role, 'tools': sorted(tools), 'native_tools_disabled': True}))


if __name__ == '__main__':
    asyncio.run(main())
