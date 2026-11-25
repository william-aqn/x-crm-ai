"""Request-local interface text. Message codes are shared across language catalogs."""
import json
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache
from pathlib import Path

LANGUAGES = {"ru": "Русский", "en": "English"}
language = ContextVar("panel_language", default="ru")


@cache
def catalog(domain, locale):
    return json.loads(Path(__file__).with_name(f"{domain}.{locale}.json").read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Message:
    """Render background status in the language of the browser that reads it."""
    code: str
    values: dict


def settings_text(code, **values):
    if isinstance(code, Message):
        code, values = code.code, code.values
    if not code:
        return ""
    template = catalog("settings", language.get())[code]
    return template.format(**values) if values else template


def board_text(code, **values):
    template = catalog("board", language.get())[code]
    return template.format(**values) if values else template
