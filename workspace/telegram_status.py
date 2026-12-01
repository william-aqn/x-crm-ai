"""Best-effort Telegram typing status scoped to one running reply."""
from workspace.messenger import while_typing


def typing(client, base, chat_id, active, *, interval=4):
    return while_typing(lambda: client.post(base + '/sendChatAction',
        json={'chat_id': chat_id, 'action': 'typing'}, timeout=2), active, interval)
