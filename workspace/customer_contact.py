"""Contact requests in the private customer conversation, across bot transports."""
import re

from workspace.correspondence import history
from workspace.messenger import EMAIL_ADDRESS

QUESTION = 'Какой номер телефона или адрес электронной почты передать менеджеру для связи?'
_SEP = r'[ ()\u00a0-]*'
PHONE = re.compile(rf'(?<![\w+])(?:\+[1-9](?:{_SEP}[0-9]){{6,14}}|[78](?:{_SEP}[0-9]){{10}}|'
                   rf'[3489](?:{_SEP}[0-9]){{9}})(?![\w-])')
REFERENCE = re.compile(r'(?:заказ[а]?|артикул|инн|сч[её]та?|код|sku|модель)\s*[:№#-]?\s*$', re.I)
COURTESY = re.compile(r'(?:(?:всем |и вам )?(?:здравствуйте|здравствуй|привет(?:ствую)?|добры[йе] (?:день|вечер)|'
                      r'доброе утро|доброго (?:дня|вечера)|спасибо|благодарю|хорошо|ладно|ок(?:ей)?|понятно|'
                      r'до свидания|hello|hi|ok|thanks)[\s,!.?…]*)+', re.I)
CONTACT = (r'(?:телефон(?:а|у|ы|ом)?|номер(?:ом)?(?=\s*(?:$|[?!.,:]|телефона|для связи|для звонка))|'
           r'контакт(?:ы|а|ов|ами|ные данные|ными данными)?|почт(?:а|у|е|ой|ы)|e-?mail)\b')
ASK = re.compile(r'\b(?:остав(?:ь|ьте)|пришл(?:и|ите)|напиши(?:те)?|укажи(?:те)?|скажите|подскажите|'
                 r'сообщи(?:те)?|поделись|поделитесь|дайте|како[йеяю]|какая|можно (?:ваш|твой))\b'
                 rf'[^.!?\n]{{0,65}}\b{CONTACT}', re.I)
CHAT_ONLY = re.compile(r'\b(?:пиши(?:те)?|напиши(?:те)?|отве(?:чай(?:те)?|ть(?:те)?)|общаться|давайте|'
                       r'лучше|удобнее|только|можно)\s+(?:(?:мне|нам|лучше|только|пожалуйста|прямо)\s+)*'
                       r'(?:здесь|сюда|тут|в (?:этом )?чат(?:е)?|в переписке)\b|'
                       r'\b(?:без звонков|не звоните|не перезванивайте)\b', re.I)
DECLINES = re.compile(rf'\bне (?:хочу|буду|могу|готов[аы]?|дам|даю|оставлю|предоставлю)\b[^.!?\n]{{0,35}}\b(?:{CONTACT}|номер\b)|'
                      rf'\b(?:{CONTACT}|номер\b)[^.!?\n]{{0,30}}\bне (?:дам|даю|оставлю|давать|укажу|буду|хочу|сообщаю|оставляю)\b', re.I)


def has_contact(text):
    return bool(EMAIL_ADDRESS.search(text) or any(not REFERENCE.search(text[:m.start()]) for m in PHONE.finditer(text)))


def asks_for_contact(text):
    return bool(ASK.search(text))


def advance(status, row):
    text = row['text'].strip()
    if row['role'] != 'user':
        if status in ('missing', 'due') and asks_for_contact(text):
            return 'asked'
        return status
    if row.get('media_only'):
        # A filename can contain a phone number. Only the customer's message counts.
        return 'due' if status == 'missing' else status
    if row.get('shared_contact') or has_contact(text):
        return 'provided'
    if CHAT_ONLY.search(text) or DECLINES.search(text):
        return 'declined'
    if status == 'missing' and re.search(r'\w', text) and not text.startswith('/') and not COURTESY.fullmatch(text):
        return 'due'
    return status


def review(store, lead):
    saved = lead.get('contact_intake', {})
    after, status = saved.get('through', 0), saved.get('status', 'missing')
    end = lead.get('message_seq', len(lead['messages']))
    while after < end:
        rows = history(store, lead, after, end, 100)
        if not rows:
            break
        for row in rows:
            status = advance(status, row)
        after = rows[-1]['seq']
    # Keep only progress in the registry. The original contact stays in its message.
    lead['contact_intake'] = {'through': end, 'status': status}
    return status


def compose(reply, status, handoff, limit):
    reply = reply[:limit]
    if status == 'due' or (status == 'missing' and handoff):
        if not asks_for_contact(reply):
            room = max(0, limit - len(QUESTION) - 2)
            return (reply[:room].rstrip() + '\n\n' + QUESTION).lstrip()[:limit]
    elif status in ('asked', 'declined', 'provided') and asks_for_contact(reply):
        sentences = re.split(r'(?<=[.!?…])(?=\s)|(?<=\n)', reply)
        reply = ''.join(s for s in sentences if not asks_for_contact(s)).strip() or (
            'Спасибо, контакт для связи получили.' if status == 'provided' else 'Я на связи.')
    return reply[:limit]
