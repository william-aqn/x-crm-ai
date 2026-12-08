"""Adapters available to the board, inbox and outgoing delivery workers."""
from workspace.max_api import Max
from workspace.account_channels import ACCOUNT_CODES, AccountChannel
from workspace.messenger_sources import SOURCE_NAMES
from workspace.telegram_api import Telegram

TELEGRAM, MAX = Telegram(), Max()
CHANNELS = {adapter.code: adapter for adapter in (TELEGRAM, MAX)}
ACCOUNT_CHANNELS = {code: AccountChannel(code) for code in ACCOUNT_CODES}


def channel(lead):
    return lead.get('channel', TELEGRAM.code)


def for_lead(lead):
    source = channel(lead)
    return ACCOUNT_CHANNELS[source] if source in ACCOUNT_CHANNELS else CHANNELS[source]


def descriptors():
    return [{'channel': source, 'label': SOURCE_NAMES[source]} for source in CHANNELS]
