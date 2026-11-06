"""Owner-managed instructions; tool permissions remain in the service configuration."""
import hashlib
import hmac
import json
import re
from pathlib import Path

MAX_LENGTH = 16000
ROLES = ('staff', 'client')


class PromptConflict(ValueError):
    pass


def default_prompt(role):
    if role not in ROLES:
        raise ValueError('Неизвестный помощник.')
    return (Path(__file__).with_name('prompts') / (role + '.md')).read_text(encoding='utf-8').strip()


def prompt_info(state, role):
    default = default_prompt(role)
    custom = state.get('assistant_prompts', {}).get(role)
    text = custom if custom is not None else default
    version = hashlib.sha256(json.dumps([custom is not None, text], ensure_ascii=False).encode()).hexdigest()
    return {'prompt': text, 'prompt_customized': custom is not None, 'prompt_revision': version,
            'prompt_limit': MAX_LENGTH}


def set_prompt(state, role, data):
    current = prompt_info(state, role)
    if not isinstance(data, dict) or set(data) not in ({'revision', 'prompt'}, {'revision', 'reset'}):
        raise ValueError('Некорректные настройки инструкций.')
    version = data['revision']
    if not isinstance(version, str) or not re.fullmatch(r'[0-9a-f]{64}', version):
        raise ValueError('Обновите страницу настроек перед сохранением.')
    if not hmac.compare_digest(version, current['prompt_revision']):
        raise PromptConflict('Инструкции уже изменены в другой вкладке. Скопируйте свой текст и обновите страницу перед сохранением.')
    text = None
    if 'reset' in data:
        if data['reset'] is not True:
            raise ValueError('Подтвердите возврат к исходным инструкциям.')
    else:
        text = data['prompt']
        if not isinstance(text, str) or len(text) > MAX_LENGTH:
            raise ValueError(f'Инструкции должны быть текстом не длиннее {MAX_LENGTH} символов.')
        text = text.replace('\r\n', '\n').replace('\r', '\n').strip()
        if not text or any(ord(c) < 32 and c not in '\n\t' for c in text):
            raise ValueError('Введите непустые текстовые инструкции.')
        if text == default_prompt(role):
            text = None
    previous = state.get('assistant_prompts', {}).get(role)
    changed = previous != text
    if changed:
        values = state.setdefault('assistant_prompts', {})
        if text is None:
            values.pop(role, None)
        else:
            values[role] = text
        revision = 'hermes_revision' if role == 'staff' else 'client_revision'
        state[revision] += 1
    return {'saved': True, 'changed': changed, **prompt_info(state, role)}
