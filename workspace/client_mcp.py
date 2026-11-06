"""Customer agent: read the automatic Hindsight projection, with no write tools."""
import os
from pathlib import Path

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

mcp = MCPServer('Customer Hindsight knowledge')


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
async def search_sales_info(query: str) -> dict:
    """Найти автоматически подготовленные сведения Hindsight об услугах, условиях и ориентировочных ценах.
    Если данных недостаточно, уточни потребность клиента и передай вопрос менеджеру.
    История других клиентов и корпоративная база недоступны."""
    key = Path(os.getenv('AGENT_KEY_FILE', '/run/secrets/workspace_client_key')).read_text().strip()
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get('http://workspace:8090/client/knowledge', params={'query': query[:1000]},
                             headers={'Authorization': 'Bearer ' + key})
        r.raise_for_status()
        return r.json()


if __name__ == '__main__':
    mcp.run()
