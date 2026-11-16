"""In-memory word index of verified customer cards; Hindsight remains the store."""
import math
import re
import unicodedata
from collections import Counter

import snowballstemmer

RUSSIAN = snowballstemmer.stemmer('russian')
ENGLISH = snowballstemmer.stemmer('english')
WORDS = re.compile(r'[a-zа-я0-9]+(?:[./_-][a-zа-я0-9]+)*')
# Conversation/price boilerplate must not outrank the requested equipment.
STOP = set('а в во для и из к на по с со у о об от до за или без это есть какие какой какая '
           'нужен нужна нужно хочу можно еще мне нас ваш пожалуйста цена цены стоимость сколько '
           'стоит стоят рублей руб оборудование модель модели варианты вариант'.split())
# The number is optional: in "25 м²" the unit is a separate word, and м2 is still not a model code.
MEASURE = re.compile(r'(?:\d+(?:[.,]\d+)?)?(?:м2|м3|м²|м³|квт|вт|мм|см|м|кг|в|kw|w|mm|cm|m2|m3)')


def normalized(text):
    return unicodedata.normalize('NFKC', text).casefold().replace('ё', 'е')


def tokens(text):
    result = set()
    for word in WORDS.findall(normalized(text)):
        if word in STOP:
            continue
        if re.fullmatch('[а-я]+', word):
            word = RUSSIAN.stemWord(word)
        elif re.fullmatch('[a-z]+', word):
            word = ENGLISH.stemWord(word)
        result.add(word)
    return result


def model_codes(text):
    # No fuzzy merging of AC-24X with AC-25X. Room area/power are not model codes.
    return {w for w in WORDS.findall(normalized(text))
            if re.search('[a-zа-я]', w) and re.search(r'\d', w) and not MEASURE.fullmatch(w)}


class WordIndex:
    def __init__(self, cards):
        self.rows = {}
        self.frequency = Counter()
        for identifier, card in cards:
            names = tokens(card['name'] + ' ' + card['model'])
            details = tokens(' '.join(s['name'] + ' ' + s['value'] for s in card['specifications'])
                             + ' ' + card['scope'])
            weights = {t: 1 for t in details}
            weights.update({t: 3 for t in names})
            self.rows[identifier] = (weights, model_codes(card['model']))
            self.frequency.update(weights.keys())

    def rank(self, query):
        wanted, codes = tokens(query), model_codes(query)
        ranked = []
        for identifier, (weights, models) in self.rows.items():
            if codes and not codes <= models:
                continue
            matched = wanted & weights.keys()
            if not matched:
                continue
            score = sum(weights[t] * (1 + math.log((len(self.rows) + 1) / (self.frequency[t] + 1)))
                        for t in matched)
            # Full matches first; no boost for prices that would hide unpriced models.
            ranked.append((len(matched) / max(1, len(wanted)), score, identifier))
        return [identifier for _, _, identifier in sorted(ranked, reverse=True)]
