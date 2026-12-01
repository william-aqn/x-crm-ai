"""The shared sales queue and confirmed handoff boundaries for Telegram history."""
import re

from workspace import paseo_access as access

MANAGERS = access.FULL | {'sales'}

# Match requests for contact, including short Telegram commands. A mention of a
# manager, an occupation or a product intended for people is not itself a request.
_STAFF = r'(?:оператор(?:а|ом|у)?|менеджер(?:а|ом|у)?|консультант(?:а|ом|у)?|сотрудник(?:а|ом|у)?|специалист(?:а|ом|у)?)'
_PERSON = r'(?:человек(?:а|ом|у)?|люди|людей|людьми)'
_LIVE = r'(?:(?:жив|реальн)(?:ой|ый|ого|ому|ым|ые|ых|ыми)|настоящ(?:ий|его|ему|им|ие|их|ими))'
_TARGET = rf'(?:{_LIVE}\s+)?(?:{_STAFF}|{_PERSON})'
_CALL = (r'(?:позов(?:и|ите)|позвать|вызов(?:и|ите)|вызвать|зовите|приглас(?:и|ите|ить)|'
         r'подключ(?:и|ите|ить)|соедин(?:и|ите|ить)|свяжи(?:те)?|связаться|свяжет|'
         r'переключ(?:и|ите|ить)|переве(?:ди|дите|сти)|переадресуйте|дай(?:те)?|'
         r'поговорить|поговорю|пообщаться|общаться|связь|чат|нужен|нужна|надо|можно|хочу)')
_FILL = r'(?:(?:мне|меня|нас|пожалуйста|лучше|бы|ли|быстро|уже|другого|вашего|с|со|на|к)\s+)*'
_REQUEST = re.compile(rf'\b{_CALL}\s+{_FILL}{_TARGET}\b')
_SHORT = re.compile(rf'^(?:(?:а|пожалуйста|можно|мне|с|к)\s+)*{_TARGET}(?:\s+(?:пожалуйста|нужен|нужна|есть|можно|онлайн|на связи|в чат))*$')
_AVAILABLE = re.compile(rf'\b(?:есть(?: ли)?|где|пусть|может ли)\s+(?:(?:тут|здесь|у вас|сейчас)\s+)*{_TARGET}\b'
                        r'|\b(?:есть\s+)?кто(?: нибудь| то)?\s+(?:здесь\s+|тут\s+)?живой\b')
_HUMAN_REPLY = re.compile(rf'\b(?:пусть|чтобы|чтоб|когда)\s+(?:мне\s+)?(?:ответит|ответил|напишет|написал|перезвонит)\s+{_TARGET}\b')
_NEGATIVE = re.compile(rf'\b(?:не\s+(?:надо|нужно|нужен|нужна|хочу|нуждаюсь|{_CALL})|без\s+{_TARGET}|{_TARGET}\s+не\s+(?:надо|нужен|нужно))\b')


def wants_person(text):
    text = text.casefold().replace('ё', 'е')
    for clause in re.split(rf'[.!?;\n]+|\s+(?:а|но)\s+|,\s*(?={_CALL}\b)', text):
        words = ' '.join(re.findall(r'[а-я]+', clause))
        if words and not _NEGATIVE.search(words) and (
                _SHORT.fullmatch(words) or _REQUEST.search(words) or _AVAILABLE.search(words) or _HUMAN_REPLY.search(words)):
            return True
    return False


def checkpoint(lead):
    """Release the completed portion of the conversation to the memory workers."""
    lead['memory_ready_through'] = lead.get('message_seq', len(lead.get('messages', [])))


def note_incoming(lead, text):
    if wants_person(text):
        checkpoint(lead)
        request = lead.setdefault('operator_request', {'at':lead['updated_at']})
        delivery = lead.get('operator_delivery', {})
        if delivery.get('status') == 'sending' and request.get('seq', 0) <= delivery.get('through', 0):
            request['at'] = lead['updated_at']
        request['seq'] = lead['last_incoming_seq']
        request['notice'] = 'brief' if len(text.split()) <= 3 else 'standard'


def pending_notice(lead, through):
    request = lead.get('operator_request')
    # Older queued requests have no notice field. Only acknowledge the actual
    # pending turn on upgrade, not a request already answered by the old worker.
    if request and request['seq'] <= through:
        return request.get('notice', 'standard' if request['seq'] == through else None)
    return None


def reason(lead):
    if lead.get('operator_request'):
        return 'operator_request'
    if not lead.get('paseo_assignee') and not lead.get('queue_dismissed') and lead.get('messages'):
        return 'new'
    return None


def holder(lead, stamp):
    key = lead.get('waiting_window')
    if key and lead.get('dialog_viewers', {}).get(key, 0) > stamp:
        return key
    return None


def answered(lead, who, through):
    lead['paseo_assignee'] = who['id']
    lead.pop('waiting_window', None)
    if lead.get('operator_request', {}).get('seq', 0) <= through:
        lead.pop('operator_request', None)

