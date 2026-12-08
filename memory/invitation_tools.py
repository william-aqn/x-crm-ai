"""The OAuth owner's ChatGPT invitation tools. The workspace holds both SMS and bot credentials."""
from typing import Annotated, Literal

import httpx
from mcp.types import ToolAnnotations
from pydantic import Field

from business_tools import workspace_key
from chat_files import check_bank


async def invitation_request(action, body):
    check_bank()
    try:
        async with httpx.AsyncClient(timeout=45, trust_env=False, follow_redirects=False) as http:
            response = await http.post('http://workspace:8090/internal/invitations/owner/' + action, json=body,
                                       headers={'Authorization': 'Bearer ' + workspace_key()})
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return {'error': 'workspace_unavailable'}
    if response.is_success:
        return data
    known = ('sms_unavailable', 'bot_unavailable', 'choose_channel', 'invalid_phone', 'review_changed',
             'invitation_missing', 'confirmation_mismatch')
    return {'error': data['detail'] if isinstance(data, dict) and data.get('detail') in known else 'workspace_unavailable'}


def register_invitation_tools(mcp):
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def prepare_bot_invitation(phone: Annotated[str, Field(min_length=7, max_length=32)],
                                     channel: Literal['telegram', 'max'] | None = None) -> dict:
        """Подготовить предложение, когда владелец просит отправить человеку по SMS ссылку на клиентского бота
        или ассистента в Telegram или MAX. Бери номер из явной просьбы владельца, при неоднозначности уточни его.
        При choose_channel предложи выбор. Покажи confirm_text с номером и мессенджером и дождись согласия.
        Для проверки или добавления материалов доступна review_url. Этот вызов не отправляет SMS."""
        return await invitation_request('prepare', {'phone': phone, 'channel': channel})

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=True))
    async def send_bot_invitation(invitation_id: Annotated[str, Field(max_length=36)],
                                  confirm: Annotated[str, Field(max_length=200)]) -> dict:
        """Отправить одну платную SMS после явного согласия владельца на показанные номер и мессенджер.
        Передай invitation_id и точный confirm_text из prepare_bot_invitation. Повтор с тем же ID безопасен.
        waiting означает, что провайдер принял SMS. При sms_unknown не создавай новое приглашение автоматически."""
        return await invitation_request('send', {'invitation_id': invitation_id, 'confirm': confirm})
