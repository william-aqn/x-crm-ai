"""Probe the real upstream policy resolver and the role's stdio MCP surface without model calls."""
import asyncio
import json
import os
import sys
from pathlib import Path

from hermes_cli.tools_config import _get_platform_tools
from gateway.slash_access import policy_from_extra
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    role = os.environ['AGENT_ROLE']
    config = json.loads(Path('/opt/data/config.yaml').read_text())
    expected = {'workspace', 'corporate_memory'} if role == 'staff' else {'sales'}
    for platform in ('cli', 'telegram', 'api_server', 'cron'):
        assert _get_platform_tools(config, platform) == expected, 'Unexpected toolset permission'
    if role == 'staff':
        cfg = config['gateway']['platforms']['telegram']
        assert cfg['group_policy'] == 'disabled'
        assert not policy_from_extra(cfg, 'dm').can_run('123456789', 'config')
    env = dict(os.environ)
    if role == 'staff':
        env['WORKSPACE_KEY'] = Path(env['AGENT_KEY_FILE']).read_text().strip()
    program = 'mcp_server.py' if role == 'staff' else 'client_mcp.py'
    async with stdio_client(StdioServerParameters(command=sys.executable, args=['/opt/x-crm-ai/' + program], env=env)) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            tools = {t.name for t in (await session.list_tools()).tools}
            if role == 'client':
                assert tools == {'search_sales_info'}
            else:
                assert {'get_agenda', 'create_meeting', 'create_manager', 'delete_manager', 'save_deal', 'handoff_lead'} <= tools
            print(json.dumps({'role': role, 'tools': sorted(tools), 'native_tools_disabled': True}))


if __name__ == '__main__':
    asyncio.run(main())
