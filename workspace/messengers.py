"""Adapters available to the board, inbox and outgoing delivery workers."""
from workspace.max_api import Max
from workspace.messenger_sources import SOURCE_NAMES
from workspace.telegram_api import Telegram

TELEGRAM, MAX = Telegram(), Max()
CHANNELS = {adapter.code: adapter for adapter in (TELEGRAM, MAX)}


def channel(lead):
    return lead.get('channel', TELEGRAM.code)


def for_lead(lead):
    return CHANNELS[channel(lead)]


def descriptors():
    return [{'channel': source, 'label': SOURCE_NAMES[source]} for source in CHANNELS]
