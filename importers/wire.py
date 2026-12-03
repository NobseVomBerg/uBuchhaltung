# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Übergabe des Ergebnisses von ``DocumentParser.parse_document`` vom Kindprozess an den Server: Wert für Wert und Typ für Typ.

Das Ergebnis geht als JSON über stdout (``importers.worker``). :func:`dumps` (Kindseite) und :func:`loads` (Serverseite) kennen genau diese Typen:
``None``, ``bool``, ``int``, ``float`` (endlich), ``str``, ``list`` und ``dict`` mit Textschlüsseln – JSON trägt sie selbst, mit ``int`` und ``float`` an der
Schreibweise der Zahl unterschieden –, dazu ``datetime`` (ohne Zeitzone), ``date``, ``Decimal`` und die nicht endlichen ``float``, die als
``{"$t": <Typ>, "v": <Text>}`` dastehen. Alles andere ist für :func:`dumps` ein ``TypeError`` und beendet das Kind mit einem Fehler: ein ``tuple``, eine
Unterklasse, ``bytes``, ein ``dict`` mit anderem Schlüssel als Text oder mit dem Schlüssel ``$t``, eine ``datetime`` mit Zeitzone – nie ein still veränderter
Wert (kein ``default=str``). Die Ausgabe ist reines ASCII; jeder Text kommt Zeichen für Zeichen unverändert an: Ein Text mit Surrogaten (einzelne Hälften
eines Paars, die in ``str`` vorkommen können) steht als ``{"$t": "surrogates", "v": <je Zeichen sechs Hex-Ziffern>}`` da, nie als JSON-Text – denn ``\\ud83d\\ude00``
im JSON-Text ist EIN Zeichen (U+1F600), und zwei benachbarte Einzelsurrogate verschmölzen sonst auf dem Weg zu einem. Ein Text ohne Surrogate (auch mit echten
Zeichen außerhalb der Basisebene) bleibt ein gewöhnlicher JSON-Text; ein Schlüssel mit Surrogat ist ein ``TypeError``.

:func:`loads` lehnt alles ab, was :func:`dumps` nicht schreibt (``ValueError``, ohne den Inhalt zu nennen): anderes als ASCII, die Konstanten
``NaN``/``Infinity``, eine Zahl, die endlos wird, einen doppelten Schlüssel, einen Typ, den es nicht kennt, einen Typ mit anderen Schlüsseln als ``$t`` und
``v`` oder mit einem Wert, den :func:`dumps` so nicht geschrieben hätte (``'2025-1-3'`` statt ``'2025-01-03'``), einen JSON-Text oder Schlüssel mit einem Einzelsurrogat.
"""
import json
import math
import re
from datetime import date, datetime
from decimal import Decimal

TAG = '$t'
_NON_FINITE = {'nan': math.nan, 'inf': math.inf, '-inf': -math.inf}
_SURROGATE = re.compile(r'[\ud800-\udfff]')
_CODE_POINTS = re.compile('(?:[0-9a-f]{6})*')       # die Schreibweise eines Textes mit Surrogaten: je Zeichen sechs Hex-Ziffern
_MAX_CODE_POINT = 0x10FFFF


class _Surrogates(str):
    """Ein gelesener Text mit Surrogaten – so unterscheidet :func:`loads` ihn von einem JSON-Text, der keines tragen darf."""


def _has_surrogate(text):
    return not text.isascii() and _SURROGATE.search(text) is not None


def _encode(value):
    kind = type(value)
    if kind is str:
        return {TAG: 'surrogates', 'v': ''.join(f'{ord(char):06x}' for char in value)} if _has_surrogate(value) else value
    if value is None or kind in (bool, int):
        return value
    if kind is float:
        if math.isfinite(value):
            return value
        return {TAG: 'float', 'v': 'nan' if math.isnan(value) else ('inf' if value > 0 else '-inf')}
    if kind is list:
        return [_encode(item) for item in value]
    if kind is dict:
        if TAG in value or any(type(key) is not str or _has_surrogate(key) for key in value):
            raise TypeError('Ein dict hat nur Textschlüssel ohne Surrogate, und der Schlüssel "$t" ist für Typangaben reserviert.')
        return {key: _encode(item) for key, item in value.items()}
    if kind is datetime:
        if value.tzinfo is not None or value.fold:
            raise TypeError('Eine datetime mit Zeitzone oder fold lässt sich nicht übergeben.')
        return {TAG: 'datetime', 'v': value.isoformat()}
    if kind is date:
        return {TAG: 'date', 'v': value.isoformat()}
    if kind is Decimal:
        return {TAG: 'decimal', 'v': str(value)}
    raise TypeError(f'Der Typ {kind.__name__} lässt sich nicht übergeben.')


def dumps(value) -> bytes:
    """``value`` als JSON in ASCII; ein Typ, den die Übergabe nicht kennt, ist ein ``TypeError``."""
    return json.dumps(_encode(value), ensure_ascii=True, allow_nan=False, separators=(',', ':')).encode('ascii')


def _refuse_constant(name):
    raise ValueError('Konstante')


def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError('Zahl')
    return value


def _decode_tagged(obj):
    if set(obj) != {TAG, 'v'} or not isinstance(obj['v'], str):
        raise ValueError('Typangabe')
    kind, text = obj[TAG], obj['v']
    if kind == 'float':
        if text not in _NON_FINITE:
            raise ValueError('float')
        return _NON_FINITE[text]
    if kind == 'decimal':
        value = Decimal(text)
        if str(value) != text:
            raise ValueError('decimal')
        return value
    if kind == 'datetime':
        value = datetime.fromisoformat(text)
        if value.tzinfo is not None or value.fold or value.isoformat() != text:
            raise ValueError('datetime')
        return value
    if kind == 'date':
        value = date.fromisoformat(text)
        if value.isoformat() != text:
            raise ValueError('date')
        return value
    if kind == 'surrogates':
        if _CODE_POINTS.fullmatch(text) is None:
            raise ValueError('surrogates')
        codes = [int(text[start:start + 6], 16) for start in range(0, len(text), 6)]
        if max(codes, default=0) > _MAX_CODE_POINT:
            raise ValueError('surrogates')
        value = ''.join(map(chr, codes))
        if not _has_surrogate(value):                    # ohne Surrogat steht der Text als JSON-Text da
            raise ValueError('surrogates')
        return _Surrogates(value)
    raise ValueError('Typ')


def _decode_object(pairs):
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError('doppelter Schlüssel')
    obj = dict(pairs)
    return _decode_tagged(obj) if TAG in obj else obj


def _settle(root):
    """Jeder Text des gelesenen Ergebnisses ist entweder ein Text mit Surrogaten aus einer Typangabe (er wird ein gewöhnlicher ``str``) oder frei von Surrogaten –
    ein JSON-Text oder Schlüssel mit einem Einzelsurrogat hat :func:`dumps` nie geschrieben (``ValueError``). Ohne Rekursion: Die Tiefe begrenzt der Leser."""
    holder = [root]                      # die Wurzel wird wie jeder andere Eintrag behandelt
    pending = [holder]
    while pending:
        node = pending.pop()
        for slot in (range(len(node)) if type(node) is list else list(node)):
            if type(slot) is str and _has_surrogate(slot):
                raise ValueError('Surrogat im Schlüssel')
            item = node[slot]
            kind = type(item)
            if kind is str:
                if _has_surrogate(item):
                    raise ValueError('Surrogat')
            elif kind is _Surrogates:
                node[slot] = str(item)
            elif kind is list or kind is dict:
                pending.append(item)
    return holder[0]


def loads(data):
    """Das, was :func:`dumps` geschrieben hat – oder ``ValueError`` (nie mit dem Inhalt der Daten im Text)."""
    try:
        if not isinstance(data, (bytes, bytearray)) or not data.isascii():
            raise ValueError('Eingabe')
        return _settle(json.loads(data.decode('ascii'), object_pairs_hook=_decode_object, parse_float=_finite_float, parse_constant=_refuse_constant))
    except Exception:                    # auch RecursionError und InvalidOperation: für den Aufrufer ist es nur „nicht lesbar“
        raise ValueError('Das Ergebnis des Kindprozesses ist nicht lesbar.') from None
