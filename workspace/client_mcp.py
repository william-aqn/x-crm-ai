"""Customer agent: read the automatic Hindsight projection, with no write tools."""
import os
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

mcp = MCPServer('Customer Hindsight knowledge')


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
async def search_sales_info(query: str, kind: Literal['all', 'product', 'work', 'knowledge'] = 'all') -> dict:
    """Найти проверенные сведения об оборудовании, услугах, условиях и ценах.
    source=site — товар с сайта компании: точная цена сайта и ссылка url. source=kp — ориентир из КП (диапазон).
    Для подбора оборудования укажи kind=product, для монтажа/обслуживания kind=work.
    Поиск работ не подбирает кондиционер: модель/мощность в work — применимость услуги.
    Типоразмер в specifications не является заводской моделью. kind=all — смешанный поиск.
    Если данных недостаточно, уточни потребность клиента и передай вопрос менеджеру.
    История других клиентов и корпоративная база недоступны."""
    key = Path(os.getenv('AGENT_KEY_FILE', '/run/secrets/workspace_client_key')).read_text().strip()
    async with httpx.AsyncClient(timeout=55) as client:
        r = await client.get('http://workspace:8090/client/knowledge', params={'query': query[:1000], 'kind': kind},
                             headers={'Authorization': 'Bearer ' + key})
        r.raise_for_status()
        return r.json()


class QuoteItem(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    item_id: str = Field(description='item_id найденной позиции search_sales_info; пользователь его вводить не должен.')
    quantity: float = Field(gt=0, le=100000)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
async def estimate_quote(items: list[QuoteItem]) -> dict:
    """Рассчитать предварительное КП по найденным позициям и количествам.
    Сначала найди оборудование и работы через search_sales_info, уточни вариант и состав.
    Работа не заменяет оборудование. Итог только по work — стоимость работ, без кондиционера.
    ID бери из результата поиска сам. Цены и сумму считает сервер; не подставляй цены клиента.
    Передай все выбранные позиции. Не называй неполный расчёт окончательной общей стоимостью.
    """
    key = Path(os.getenv('AGENT_KEY_FILE', '/run/secrets/workspace_client_key')).read_text().strip()
    async with httpx.AsyncClient(timeout=55) as client:
        r = await client.post('http://workspace:8090/client/estimate', json={'items': [i.model_dump() for i in items]},
                              headers={'Authorization': 'Bearer ' + key})
        r.raise_for_status()
        return r.json()


if __name__ == '__main__':
    mcp.run()
