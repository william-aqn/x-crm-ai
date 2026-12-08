"""SMS transports. Only the server sees credentials, recipients and invitation URLs."""
from dataclasses import dataclass
import re

import httpx


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str = 'text'
    required: bool = True
    pattern: str = r'[^\x00-\x1f\x7f]{1,128}'


@dataclass(frozen=True)
class Receipt:
    # accepted means the provider accepted this specific SMS, not handset delivery.
    status: str
    reference: str = ''


class Provider:
    code: str
    label: str
    fields: tuple[Field, ...]

    async def verify(self, http, cfg):
        raise NotImplementedError

    async def send(self, http, cfg, phone, message):
        raise NotImplementedError


def client():
    return httpx.AsyncClient(timeout=12, trust_env=False, follow_redirects=False)


def response_data(response):
    if not response.is_success:
        return {}
    value = response.json()
    return value if isinstance(value, dict) else {}


def http_outcome(response):
    return Receipt('failed' if response.is_client_error and response.status_code != 408 else 'unknown')


class SmsRu(Provider):
    code, label = 'sms_ru', 'SMS.RU'
    fields = (Field('api_id', 'sms.api_id', 'password', pattern=r'[!-~]{1,256}'),
              Field('sender', 'sms.sender', required=False))

    async def verify(self, http, cfg):
        response = await http.post('https://sms.ru/my/balance', data={'api_id': cfg['api_id'], 'json': '1'})
        data = response_data(response)
        return data.get('status') == 'OK' and data.get('status_code') == 100

    async def send(self, http, cfg, phone, message):
        params = {'api_id': cfg['api_id'], 'json': '1', 'to': phone, 'msg': message}
        if cfg.get('sender'):
            params['from'] = cfg['sender']
        response = await http.post('https://sms.ru/sms/send', data=params)
        if not response.is_success:
            return http_outcome(response)
        data = response_data(response)
        if data.get('status') == 'ERROR':
            return Receipt('failed')
        items = data.get('sms')
        item = items.get(phone) if isinstance(items, dict) else None
        if not isinstance(item, dict):
            return Receipt('unknown')
        if item.get('status') == 'ERROR':
            return Receipt('failed')
        ref = item.get('sms_id')
        if (data.get('status') == item.get('status') == 'OK' and item.get('status_code') == 100
                and isinstance(ref, str) and re.fullmatch(r'[0-9-]{1,64}', ref)):
            return Receipt('accepted', ref)
        return Receipt('unknown')


class SmsAero(Provider):
    code, label = 'sms_aero', 'SMS Aero'
    fields = (Field('email', 'sms.email', 'email', pattern=r'[^\s@:]+@[^\s@:]+\.[^\s@:]+'),
              Field('api_key', 'sms.api_key', 'password', pattern=r'[!-~]{1,256}'),
              Field('sign', 'sms.sender'))
    base = 'https://gate.smsaero.ru/v2/'

    async def verify(self, http, cfg):
        response = await http.post(self.base + 'balance', auth=(cfg['email'], cfg['api_key']))
        return response_data(response).get('success') is True

    async def send(self, http, cfg, phone, message):
        response = await http.post(self.base + 'sms/send', auth=(cfg['email'], cfg['api_key']),
                                   data={'number': phone, 'text': message, 'sign': cfg['sign']})
        if not response.is_success:
            return http_outcome(response)
        data = response_data(response)
        if data.get('success') is False:
            return Receipt('failed')
        item = data.get('data')
        if isinstance(item, list) and len(item) == 1:
            item = item[0]
        if data.get('success') is True and isinstance(item, dict) and str(item.get('number')) == phone:
            if item.get('status') in (2, 6):
                return Receipt('failed')
            ref = item.get('id')
            if type(ref) is int and ref > 0 and item.get('status') in (0, 1, 3, 4, 8):
                return Receipt('accepted', str(ref))
        return Receipt('unknown')


PROVIDERS = {p.code: p for p in (SmsRu(), SmsAero())}
