"""Provision the corporate bank on first install, preserving any operator overrides."""
import json
from memory_events import EVENTS, URL, signing_key
from urllib.error import HTTPError
from urllib.request import Request, urlopen


BANK_URL = 'http://127.0.0.1:8888/v1/default/banks/x-crm-ai'
RETAIN_MISSION = (
    'Из подтверждённых рабочих документов и записей сотрудников извлекай проверяемые сведения '
    'об объекте, заказчике, оборудовании, работах, объёмах, цене, валюте, НДС и сроках. '
    'Сохраняй заводские коды моделей, единицы измерения, даты и номера редакций в исходном виде. '
    'Отличай запрос, предложение, согласование, оплату и фактическое выполнение по явной формулировке '
    'источника. Отделяй пожелание от обязательства. При расхождении укажи источники и даты обеих версий. '
    'Указывай ответственного, только если он назван. Сохраняй открытые вопросы и условия. '
    'Слова клиента, процитированные в документе, атрибутируй клиенту. Не додумывай недостающие сведения.'
)
REFLECT_MISSION = (
    'Помогай сотрудникам ТопКлимат проверять историю объекта по документам. '
    'Для суммы, срока или согласования указывай документ и дату при наличии. '
    'Отдельно отмечай, была ли цена предложена или подтверждена заказчиком. '
    'При расхождениях называй обе версии и открытый вопрос.'
)


def request(method, path='', data=None):
    body = None if data is None else json.dumps(data).encode()
    req = Request(BANK_URL + path, data=body, method=method, headers={'Content-Type': 'application/json'})
    with urlopen(req, timeout=30) as response:
        return json.load(response)


def provision():
    try:
        request('GET', '/stats')
    except HTTPError as error:
        if error.code != 404:
            raise
        request('PUT', data={})
    entry = request('GET', '/config')
    defaults = {'retain_mission': RETAIN_MISSION, 'reflect_mission': REFLECT_MISSION}
    missing = {k: v for k, v in defaults.items() if k not in entry['overrides']}
    if missing:
        request('PATCH', '/config', {'updates': missing})
    updated = request('GET', '/config')
    if not defaults.keys() <= updated['overrides'].keys():
        raise RuntimeError('Corporate bank missions were not saved')
    hooks = request('GET', '/webhooks')
    items = hooks if isinstance(hooks, list) else hooks['items']
    if not any(hook['url'] == URL for hook in items):
        request('POST', '/webhooks', {'url': URL, 'secret': signing_key(), 'event_types': EVENTS})


if __name__ == '__main__':
    provision()
