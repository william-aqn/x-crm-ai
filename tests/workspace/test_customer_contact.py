import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from contextlib import nullcontext

import httpx

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='contact-tests-'))
from workspace import customer_contact as contact, customer_replies, max_bots, telegram_bots, telegram_inbox as inbox
from workspace.messengers import MAX, TELEGRAM
from workspace.state import Store


class ContactTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.store.initialize()
        self.seq = 0
        self.reply = 'Подберём оборудование для вашей комнаты.'
        self.tg = {'username': 'fixture', 'token': '43210:test', 'enabled': True}
        self.mx = {'bot_id': '43210', 'token': 'test', 'enabled': True, 'secret': 'fixture'}
        with self.store.transaction() as s:
            s['client_telegram'] = self.tg
            s['max_bots']['client'] = self.mx
        self.original_http = httpx.AsyncClient

    def receive(self, adapter, text, *, card=None, user=123):
        self.seq += 1
        if adapter is TELEGRAM:
            msg = {'chat': {'id': user, 'type': 'private'}, 'from': {'id': user}, 'text': text}
            if card:
                msg['contact'] = card
            telegram_bots.capture(self.store, self.tg, {'update_id': self.seq, 'message': msg})
            cfg = self.tg
        else:
            body = {'mid': 'fixture-' + str(self.seq), 'text': text}
            if card:
                body['attachments'] = [{'type': 'contact', 'payload': card}]
            event = {'update_type': 'message_created', 'message': {'body': body,
                     'sender': {'user_id': user, 'is_bot': False}, 'recipient': {'chat_type': 'dialog', 'user_id': 43210}}}
            max_bots.capture(self.store, 'client', self.mx['bot_id'], self.mx['secret'], event)
            cfg = self.mx
        return adapter.dialog_id(self.store.read()['leads'], cfg, str(user))

    async def answer(self, adapter, lid, *, fail=False):
        def model(req):
            self.assertEqual(req.url.host, 'hermes-client')
            return httpx.Response(200, json={'choices': [{'message': {'content': self.reply}}]})
        send = AsyncMock(return_value=('failed' if fail else 'sent', None))
        with patch.object(httpx, 'AsyncClient', lambda **kw: self.original_http(transport=httpx.MockTransport(model))), \
             patch.object(adapter, 'typing', return_value=nullcontext()), patch.object(adapter, 'send', send):
            await customer_replies.answer(self.store, lid)
        return send.await_args.args[3]

    async def test_contact_is_requested_on_first_inquiry_and_only_confirmed_delivery_counts(self):
        for adapter in (TELEGRAM, MAX):
            lid = self.receive(adapter, '/start')
            self.assertNotIn(contact.QUESTION, await self.answer(adapter, lid))
            self.receive(adapter, 'Нужен бризер с подогревом.')
            self.assertIn(contact.QUESTION, await self.answer(adapter, lid, fail=True))
            self.assertEqual(self.store.read()['leads'][lid]['contact_intake']['status'], 'due')
            self.store = Store(self.store.root)
            inbox.initialize(self.store)
            self.receive(adapter, 'Комната 10 м², монтаж тоже нужен.')
            self.assertEqual(await self.answer(adapter, lid), self.reply + '\n\n' + contact.QUESTION)
            self.receive(adapter, 'Позовите менеджера')
            self.assertEqual(await self.answer(adapter, lid), customer_replies.HANDOFF_NOTICES['brief'])
            self.assertEqual(self.store.read()['leads'][lid]['contact_intake']['status'], 'asked')

    async def test_native_cards_are_visible_in_the_dialog_and_contact_is_not_requested_again(self):
        cards = [(TELEGRAM, {'phone_number': '+1 (202) 555-0148', 'first_name': 'not-copied'}, '+1 (202) 555-0148'),
                 (MAX, {'vcf_info': 'BEGIN:VCARD\r\nFN:not-copied\r\nitem1.TEL;VALUE=uri:tel:+1202555\r\n 0148\r\n'
                                    'EMAIL:fixture@example.invalid\r\nNOTE:not-copied\r\nEND:VCARD'}, '+12025550148')]
        for adapter, card, value in cards:
            lid = self.receive(adapter, '', card=card)
            row = self.store.read()['leads'][lid]['messages'][0]
            self.assertIn(value, row['text'])
            self.assertNotIn('not-copied', row['text'])
            self.assertFalse(row['media_only'])
            if adapter is MAX:
                self.assertIn('fixture@example.invalid', row['text'])
            self.reply = 'Спасибо! Какой у вас номер телефона?'
            self.assertEqual(await self.answer(adapter, lid), 'Спасибо!')
            self.assertEqual(self.store.read()['leads'][lid]['contact_intake']['status'], 'provided')

    async def test_existing_dialog_replays_archived_contact_and_operator_questions(self):
        for user, role, text, status in (
            (101, 'user', 'Мой номер 8 (000) 000-00-00', 'provided'),
            (102, 'user', 'Пишите на fixture@example.invalid', 'provided'),
            (103, 'operator', 'Оставьте свои контакты для связи', 'asked'),
            (104, 'user', 'Лучше пишите в этом чате', 'declined'),
        ):
            lid = self.receive(TELEGRAM, 'Здравствуйте', user=user)
            with self.store.transaction() as s:
                lead = s['leads'][lid]
                inbox.append_message(self.store, lead, role, text)
                for _ in range(inbox.TAIL_SIZE):
                    inbox.append_message(self.store, lead, 'assistant', 'Понял.')
            self.receive(TELEGRAM, 'Соедините с менеджером', user=user)
            self.assertEqual(await self.answer(TELEGRAM, lid), customer_replies.HANDOFF_NOTICES['brief'])
            self.assertEqual(self.store.read()['leads'][lid]['contact_intake']['status'], status)

    def test_request_wording_and_inputs(self):
        for text in ('Какой номер заказа?', 'Спасибо, телефон для связи получили.', 'Остаёмся на связи.'):
            self.assertFalse(contact.asks_for_contact(text), text)
        for text in ('Ваш заказ № 89990000000', 'бризер X89990000000', 'Комната 10 м², монтаж 20 000 ₽'):
            self.assertFalse(contact.has_contact(text), text)
        for text in ('Пишите здесь', 'Не хочу оставлять телефон', 'Телефон не дам'):
            self.assertEqual(contact.advance('due', {'role': 'user', 'text': text}), 'declined')
        self.assertEqual(contact.advance('missing', {'role': 'user', 'text': 'fixture@example.invalid.pdf',
                                                     'media_only': True}), 'due')
        model_question = 'Оставьте, пожалуйста, телефон для связи.'
        self.assertEqual(contact.compose(model_question, 'due', True, 1000), model_question)
        long_reply = contact.compose('я' * 4000, 'due', True, 3500)
        self.assertEqual(len(long_reply), 3500)
        self.assertTrue(long_reply.endswith(contact.QUESTION))
