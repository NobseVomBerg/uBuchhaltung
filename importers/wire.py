# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Übergabe des Ergebnisses von ``DocumentParser.parse_document`` vom Kindprozess an den Server: Wert für Wert und Typ für Typ.

Das Ergebnis geht als JSON über stdout (``importers.worker``). :func:`dumps` (Kindseite) und :func:`loads` (Serverseite) kennen genau diese Typen:
``None``, ``bool``, ``int``, ``float`` (endlich), ``str``, ``list`` und ``dict`` mit Textschlüsseln – JSON trägt sie selbst, mit ``int`` und ``float`` an der
Schreibweise der Zahl unterschieden –, dazu ``datetime`` (ohne Zeitzone), ``date``, ``Decimal`` und die nicht endlichen ``float``, die als
``{"$t": <Typ>, "v": <Text>}`` dastehen. Alles andere ist für :func:`dumps` ein ``TypeError`` und beendet das Kind mit einem Fehler: ein ``tuple``, eine
Unterklasse, ``bytes``, ein ``dict`` mit anderem Schlüssel als Text oder mit dem Schlüssel ``$t``, eine ``datetime`` mit Zeitzone – nie ein still veränderter
Wert (kein ``default=str``). Die Ausgabe ist reines ASCII; jeder Text, auch mit einem einzelnen Surrogat, kommt unverändert an.

:func:`loads` lehnt alles ab, was :func:`dumps` nicht schreibt (``ValueError``, ohne den Inhalt zu nennen): anderes als ASCII, die Konstanten
``NaN``/``Infinity``, eine Zahl, die endlos wird, einen doppelten Schlüssel, einen Typ, den es nicht kennt, einen Typ mit anderen Schlüsseln als ``$t`` und
``v`` oder mit einem Wert, den :func:`dumps` so nicht geschrieben hätte (``'2025-1-3'`` statt ``'2025-01-03'``).
"""
import json
import math
from datetime import date, datetime
from decimal import Decimal

TAG = '$t'
_NON_FINITE = {'nan': math.nan, 'inf': math.inf, '-inf': -math.inf}


def _encode(value):
    kind = type(value)
    if value is None or kind in (bool, int, str):
        return value
    if kind is float:
        if math.isfinite(value):
            return value
        return {TAG: 'float', 'v': 'nan' if math.isnan(value) else ('inf' if value > 0 else '-inf')}
    if kind is list:
        return [_encode(item) for item in value]
    if kind is dict:
        if TAG in value or any(type(key) is not str for key in value):
            raise TypeError('Ein dict hat nur Textschlüssel, und der Schlüssel "$t" ist für Typangaben reserviert.')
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
    raise ValueError('Typ')


def _decode_object(pairs):
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError('doppelter Schlüssel')
    obj = dict(pairs)
    return _decode_tagged(obj) if TAG in obj else obj


def loads(data):
    """Das, was :func:`dumps` geschrieben hat – oder ``ValueError`` (nie mit dem Inhalt der Daten im Text)."""
    try:
        if not isinstance(data, (bytes, bytearray)) or not data.isascii():
            raise ValueError('Eingabe')
        return json.loads(data.decode('ascii'), object_pairs_hook=_decode_object, parse_float=_finite_float, parse_constant=_refuse_constant)
    except Exception:                    # auch RecursionError und InvalidOperation: für den Aufrufer ist es nur „nicht lesbar“
        raise ValueError('Das Ergebnis des Kindprozesses ist nicht lesbar.') from None
