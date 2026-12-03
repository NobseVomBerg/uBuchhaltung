# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Übergabe des Parser-Ergebnisses vom Kindprozess an den Server (``importers.wire``): Wert für Wert und Typ für Typ.

Das Kind schreibt das Ergebnis von ``DocumentParser.parse_document`` mit ``dumps``, der Server liest es mit ``loads``. Geprüft wird: Jeder Typ, den ein Ergebnis
tragen kann (``None``, ``bool``, ``int``, ``float``, ``str``, ``list``, ``dict``, ``datetime``, ``date``, ``Decimal``), kommt als genau dieser Typ mit genau diesem
Wert an – auch ``-0.0``, ``NaN``, ``1.0`` gegen ``1``, ``True`` gegen ``1``; ein Text kommt Zeichen für Zeichen gleich an, auch mit einzelnen Surrogaten (zwei
benachbarte verschmelzen nie zu einem Zeichen: der Text steht dann als eigene Typangabe da); ein Typ, den die Übergabe nicht kennt, ist ein Fehler des Kindes und
nie ein still veränderter Wert (kein ``default=str``); der Dekodierer lehnt alles ab, was ``dumps`` nicht schreibt.

Alle Werte sind erfunden.
"""
import itertools
import json
import math
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from importers import wire


def same(left, right):
    """Gleicher Typ UND gleicher Wert, rekursiv und samt Reihenfolge der Schlüssel – strenger als ``==`` (``1 == 1.0 == True``, ``0.0 == -0.0``, ``NaN != NaN``)."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return list(left) == list(right) and all(same(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(same(a, b) for a, b in zip(left, right))
    if isinstance(left, float):
        return repr(left) == repr(right)                      # ``nan``, ``-0.0`` und jede Stelle
    if isinstance(left, Decimal):
        return repr(left) == repr(right)                      # Vorzeichen, Ziffern, Exponent
    return left == right


def lone_surrogate():
    return 'vor' + chr(0xD800) + 'nach'


def two_lone_surrogates():
    """Hälfte eines Paars und die andere Hälfte, als ZWEI Zeichen – ein Literal ``'\\ud83d\\ude00'`` machte Python selbst zu einem."""
    return chr(0xD83D) + chr(0xDE00)


VALUES = {
    'None': None, 'True': True, 'False': False, 'null': 0, 'eins': 1, 'minus': -5, 'riesig': 2 ** 200, 'Null-Komma': 0.0, 'negative-Null': -0.0,
    'Betrag': -120.5, 'Drittel': 1 / 3, 'zehntel-Summe': 0.1 + 0.2, 'ganzzahliger-float': 1.0, 'grosser-float': 1e22, 'kleinster-float': 5e-324,
    'groesster-float': 1.7976931348623157e308, 'NaN': math.nan, 'plus-unendlich': math.inf, 'minus-unendlich': -math.inf,
    'leerer-Text': '', 'Text': 'Müller & Söhne GmbH – Zahlung', 'Anführungszeichen': '"\\ \n\t  \x00', 'Surrogat': lone_surrogate(),
    'Surrogat-allein': chr(0xD800), 'Surrogat-tief-allein': chr(0xDC00), 'Paar-aus-zwei-Surrogaten': two_lone_surrogates(),
    'vertauschtes-Paar': chr(0xDE00) + chr(0xD83D), 'zwei-hohe': chr(0xD83D) * 2, 'Zeichen-außerhalb-der-Basisebene': '\U0001F600',
    'Surrogate-am-Rand': chr(0xDBFF) + 'x' + chr(0xDFFF), 'Surrogat-neben-echtem-Zeichen': '\U0001F600' + chr(0xD83D),
    'Surrogat-vor-echtem-Zeichen': chr(0xDE00) + '\U0001F600', 'Text-in-Liste-und-dict': [two_lone_surrogates(), {'a': [chr(0xD800)], 'b': 'x' + chr(0xDC00)}],
    'Datum-Uhrzeit': datetime(2025, 1, 3), 'mit-Zeit': datetime(2025, 1, 3, 12, 30, 45, 123456), 'Datum': date(2025, 1, 3),
    'frühestes-Datum': date(1, 1, 1), 'Decimal': Decimal('1234.50'), 'Decimal-Exponent': Decimal('1E+3'), 'negative-Null-Decimal': Decimal('-0'),
    'Decimal-NaN': Decimal('NaN'), 'Decimal-unendlich': Decimal('-Infinity'), 'leere-Liste': [], 'Liste': [1, 1.0, True, None, 'x', [[]]],
    'leeres-dict': {}, 'dict': {'b': 1, 'a': {'x': [None, {'y': 2.5}]}}, 'Schlüssel-mit-Dollar': {'t': 1, '$': 2, '$T': 3},
    'Auszug': {'bank_code': 'VBR', 'iban': None, 'document_date': datetime(2025, 1, 3), 'currency': None, 'transactions': [
        {'date': '2024-12-30', 'amount': -120.5, 'recipient': 'Müller', 'reference': 'R 1\nR 2', 'foreign_iban': '', 'warnings': ['balance']}],
        'warnings': ['no_balance']},
}


@pytest.mark.parametrize('name', VALUES)
def test_every_type_arrives_as_that_type_with_that_value(name):
    value = VALUES[name]
    assert same(wire.loads(wire.dumps(value)), value)


def test_the_types_that_look_alike_stay_apart():
    result = wire.loads(wire.dumps([1, 1.0, True, 0, False, 0.0, Decimal(1), datetime(2025, 1, 3), date(2025, 1, 3), '1']))
    assert [type(item) for item in result] == [int, float, bool, int, bool, float, Decimal, datetime, date, str]
    assert same(result, [1, 1.0, True, 0, False, 0.0, Decimal(1), datetime(2025, 1, 3), date(2025, 1, 3), '1'])
    assert math.copysign(1, wire.loads(wire.dumps(-0.0))) == -1.0                              # das Vorzeichen der Null
    assert math.isnan(wire.loads(wire.dumps(math.nan))) and wire.loads(wire.dumps(-math.inf)) == -math.inf


def test_the_output_is_one_line_of_plain_ascii_without_default_str():
    payload = wire.dumps({'text': 'Müller – ', 'date': datetime(2025, 1, 3), 'amount': 1.5})
    assert payload.isascii() and b'\n' not in payload
    assert json.loads(payload) == {'text': 'Müller – ', 'date': {'$t': 'datetime', 'v': '2025-01-03T00:00:00'}, 'amount': 1.5}
    assert wire.dumps(math.nan) == b'{"$t":"float","v":"nan"}'                                 # nie die bloße Konstante ``NaN``


def test_a_text_with_surrogates_is_a_type_of_its_own_and_a_text_without_them_stays_plain_json():
    """``\\ud83d\\ude00`` im JSON-Text ist EIN Zeichen: Zwei Einzelsurrogate dürften nie so dastehen, sonst verschmölzen sie auf dem Weg."""
    assert wire.dumps('\U0001F600') == b'"\\ud83d\\ude00"'                                          # ein echtes Zeichen: wie ein gewöhnlicher Text
    assert wire.dumps(two_lone_surrogates()) == b'{"$t":"surrogates","v":"00d83d00de00"}'      # zwei Zeichen: nie derselbe Text
    assert wire.dumps(chr(0xD800)) == b'{"$t":"surrogates","v":"00d800"}'
    assert wire.dumps('a' + chr(0xDC00) + '\U0001F600') == b'{"$t":"surrogates","v":"00006100dc0001f600"}'      # alle Zeichen als Zahlen, auch die echten
    assert wire.dumps(['x', chr(0xD800)]) == b'["x",{"$t":"surrogates","v":"00d800"}]'
    assert wire.dumps({'a': chr(0xD800)}) == b'{"a":{"$t":"surrogates","v":"00d800"}}'
    joined = wire.loads(wire.dumps(two_lone_surrogates()))
    assert len(joined) == 2 and [ord(char) for char in joined] == [0xD83D, 0xDE00] and joined != '\U0001F600'
    assert wire.loads(wire.dumps('\U0001F600')) == '\U0001F600' and len(wire.loads(wire.dumps('\U0001F600'))) == 1


ALPHABET = ['a', 'é', chr(0xD800), chr(0xDC00), '\U0001F600', chr(0xD83D), chr(0xDE00), chr(0xDBFF), chr(0xDFFF)]


def test_every_combination_of_surrogates_and_characters_comes_back_character_for_character():
    """Alle Texte bis zu vier Zeichen aus: gewöhnliche Zeichen, echte Zeichen außerhalb der Basisebene, hohe und tiefe Einzelsurrogate – einzeln, als Paar, vertauscht,
    am Rand, gemischt –, als Wert, in einer Liste, als Wert eines ``dict``."""
    count = 0
    for length in range(5):
        for chars in itertools.product(ALPHABET, repeat=length):
            text = ''.join(chars)
            back = wire.loads(wire.dumps(text))
            assert type(back) is str and [ord(char) for char in back] == [ord(char) for char in text], ascii(text)
            assert same(wire.loads(wire.dumps([text, {'k': text}])), [text, {'k': text}])
            count += 1
    assert count == sum(len(ALPHABET) ** n for n in range(5))


def test_the_decoder_hands_out_plain_str_even_for_a_text_with_surrogates():
    back = wire.loads(wire.dumps([two_lone_surrogates(), {'a': chr(0xD800)}]))
    assert type(back[0]) is str and type(back[1]['a']) is str and type(wire.loads(wire.dumps(chr(0xD800)))) is str


class Text(str):
    pass


class Number(int):
    pass


class Real(float):
    pass


class Table(dict):
    pass


class Sequence(list):
    pass


class Amount(Decimal):
    pass


class Moment(datetime):
    pass


class Day(date):
    pass


UNKNOWN = {
    'tuple': (1, 2), 'set': {1}, 'frozenset': frozenset({1}), 'bytes': b'x', 'bytearray': bytearray(b'x'), 'object': object(), 'complex': 1j,
    'range': range(3), 'Funktion': print, 'Unterklasse-str': Text('x'), 'Unterklasse-int': Number(1), 'Unterklasse-float': Real(1.5),
    'Unterklasse-dict': Table(), 'Unterklasse-list': Sequence(), 'Unterklasse-Decimal': Amount('1'), 'Unterklasse-datetime': Moment(2025, 1, 3),
    'Unterklasse-date': Day(2025, 1, 3), 'timedelta': timedelta(days=1), 'datetime-mit-Zeitzone': datetime(2025, 1, 3, tzinfo=timezone.utc),
    'datetime-mit-fold': datetime(2025, 1, 3, fold=1), 'dict-mit-Zahl-als-Schlüssel': {1: 'a'}, 'dict-mit-Tupel-als-Schlüssel': {(1, 2): 'a'},
    'dict-mit-Typangabe': {'$t': 'date', 'v': '2025-01-03'}, 'dict-nur-mit-dem-Schlüssel': {'$t': 'x'},
    'dict-mit-Surrogat-im-Schlüssel': {chr(0xD800): 'a'}, 'dict-mit-Surrogatpaar-im-Schlüssel': {two_lone_surrogates(): 'a'},
}


@pytest.mark.parametrize('name', UNKNOWN)
def test_a_type_the_codec_does_not_know_is_an_error_never_a_changed_value(name):
    value = UNKNOWN[name]
    for wrapped in (value, [value], {'a': value}, {'a': [{'b': value}]}):
        with pytest.raises(TypeError):
            wire.dumps(wrapped)


def test_the_error_names_the_type_and_never_the_value():
    with pytest.raises(TypeError) as caught:
        wire.dumps({'text': 'Geheimnis', 'x': ('Geheimnis',)})
    assert 'tuple' in str(caught.value) and 'Geheimnis' not in str(caught.value)


def test_a_cycle_is_an_error_too():
    loop = []
    loop.append(loop)
    with pytest.raises(RecursionError):
        wire.dumps(loop)


BAD = {
    'kein-ASCII': 'ä'.encode('utf-8'), 'Latin-1': b'"\xe4"', 'NaN': b'NaN', 'Infinity': b'Infinity', 'minus-Infinity': b'-Infinity', 'in-einer-Liste': b'[NaN]',
    'Zahl-wird-endlos': b'1e999', 'negative-Zahl-wird-endlos': b'[-1e999]', 'doppelter-Schlüssel': b'{"a":1,"a":2}',
    'doppelter-Schlüssel-tief': b'[{"a":{"b":1,"b":2}}]', 'unbekannter-Typ': b'{"$t":"bytes","v":"AA=="}', 'ohne-Typ-Wert': b'{"$t":"date"}',
    'ohne-Typ': b'{"v":"2025-01-03","$t":"date","x":1}', 'zusätzlicher-Schlüssel': b'{"$t":"date","v":"2025-01-03","w":1}',
    'Wert-keine-Zeichenkette': b'{"$t":"date","v":20250103}', 'Wert-ein-Objekt': b'{"$t":"date","v":{"$t":"date","v":"2025-01-03"}}',
    'Datum-ohne-Nullen': b'{"$t":"date","v":"2025-1-3"}', 'Datum-kompakt': b'{"$t":"date","v":"20250103"}', 'Datum-Woche': b'{"$t":"date","v":"2025-W01-5"}',
    'Datum-mit-Uhrzeit': b'{"$t":"date","v":"2025-01-03T00:00:00"}', 'Datum-gibt-es-nicht': b'{"$t":"date","v":"2025-02-30"}',
    'Zeit-nur-Datum': b'{"$t":"datetime","v":"2025-01-03"}', 'Zeit-mit-Zeitzone': b'{"$t":"datetime","v":"2025-01-03T00:00:00+01:00"}',
    'Zeit-mit-Z': b'{"$t":"datetime","v":"2025-01-03T00:00:00Z"}', 'Zeit-mit-Leerzeichen': b'{"$t":"datetime","v":"2025-01-03 00:00:00"}',
    'Zeit-ohne-Sekunden': b'{"$t":"datetime","v":"2025-01-03T00:00"}', 'Zeit-kein-Text': b'{"$t":"datetime","v":"gestern"}',
    'Decimal-Exponent-klein': b'{"$t":"decimal","v":"1e2"}', 'Decimal-Leerraum': b'{"$t":"decimal","v":" 1"}', 'Decimal-Unterstrich': b'{"$t":"decimal","v":"1_0"}',
    'Decimal-kein-Text': b'{"$t":"decimal","v":"abc"}', 'Decimal-inf': b'{"$t":"decimal","v":"inf"}', 'Decimal-leer': b'{"$t":"decimal","v":""}',
    'float-Zahl-als-Text': b'{"$t":"float","v":"1.5"}', 'float-NaN-gross': b'{"$t":"float","v":"NaN"}', 'float-Unendlich': b'{"$t":"float","v":"Infinity"}',
    'Surrogat-im-JSON-Text': b'"\\ud800"', 'tiefes-Surrogat-im-JSON-Text': b'"\\udc00"', 'vertauschtes-Paar-im-JSON-Text': b'"\\ude00\\ud83d"',
    'zwei-hohe-im-JSON-Text': b'"\\ud83d\\ud83d"', 'Surrogat-nach-Paar': b'"\\ud83d\\ude00\\ud83d"', 'Surrogat-in-Liste': b'["a","\\ud83d"]',
    'Surrogat-im-Wert': b'{"a":"\\ud800"}', 'Surrogat-tief-im-Baum': b'{"a":[{"b":["\\udfff"]}]}', 'Surrogat-im-Schlüssel': b'{"\\ud800":1}',
    'Schlüssel-mit-vertauschtem-Paar': b'{"\\ude00\\ud83d":1}',
    'Surrogate-ohne-Surrogat': b'{"$t":"surrogates","v":"000061"}', 'Surrogate-leer': b'{"$t":"surrogates","v":""}',
    'Surrogate-Hex-groß': b'{"$t":"surrogates","v":"00D800"}', 'Surrogate-mit-Leerzeichen': b'{"$t":"surrogates","v":"00d800 00dc00"}',
    'Surrogate-zu-kurz': b'{"$t":"surrogates","v":"d800"}', 'Surrogate-zu-lang': b'{"$t":"surrogates","v":"0000d800"}',
    'Surrogate-kein-Hex': b'{"$t":"surrogates","v":"00d80g"}', 'Surrogate-hinter-U+10FFFF': b'{"$t":"surrogates","v":"110000"}',
    'Surrogate-kein-Text': b'{"$t":"surrogates","v":55296}', 'Surrogate-in-Liste-statt-Text': b'{"$t":"surrogates","v":["00d800"]}',
    'Surrogate-mit-Vorzeichen': b'{"$t":"surrogates","v":"+0d800"}', 'Surrogate-mit-Unterstrich': b'{"$t":"surrogates","v":"00_800"}',
    'leer': b'', 'nur-Leerraum': b' ', 'offen': b'{', 'Komma-am-Ende': b'[1,]', 'Rest-dahinter': b'{} x', 'zwei-Werte': b'1 2', 'Einzelquote': b"{'a': 1}",
    'zu-tief': b'[' * 100_000, 'zu-lange-Zahl': b'1' * 5000, 'kein-Bytes': None, 'ein-Text': '{}', 'eine-Zahl': 5,
}


@pytest.mark.parametrize('name', BAD)
def test_the_decoder_refuses_everything_the_encoder_does_not_write(name):
    with pytest.raises(ValueError) as caught:
        wire.loads(BAD[name])
    assert str(caught.value) == 'Das Ergebnis des Kindprozesses ist nicht lesbar.'          # nie ein Teil der Daten im Text


def test_the_decoder_accepts_what_the_encoder_writes_and_a_bytearray():
    assert wire.loads(bytearray(wire.dumps({'a': [1, 2.5, None]}))) == {'a': [1, 2.5, None]}
    assert same(wire.loads(b'{"a":1,"b":1.0,"c":true,"d":[],"e":{}}'), {'a': 1, 'b': 1.0, 'c': True, 'd': [], 'e': {}})


def test_the_decoder_accepts_a_real_character_outside_the_basic_plane_written_as_a_pair_and_a_key_with_one():
    assert wire.loads(b'"\\ud83d\\ude00"') == '\U0001F600' and wire.loads(b'{"\\ud83d\\ude00":1}') == {'\U0001F600': 1}      # ein Paar ist EIN Zeichen: das schreibt ``dumps``
    assert wire.loads(b'{"$t":"surrogates","v":"00d83d00de00"}') == two_lone_surrogates()                         # zwei Zeichen: nur in der Typangabe
    assert wire.loads(b'{"$t":"surrogates","v":"01f60000d83d"}') == '\U0001F600' + chr(0xD83D)
