# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Zahlenspalten beim Speichern von Rechnung und Angebot: Position, Menge, Einzelpreis, Steuersätze und Kontakte.

``InvoiceItems.Position`` (INTEGER), ``Quantity`` (REAL), ``TaxRate`` (REAL) und ``Invoices.TaxRate`` (REAL) nehmen in SQLite jeden Wert, auch Text; ``CustomerId`` und ``OwnCompanyId``
läsen ``true`` als Kontakt 1. Gespeichert wird die Zahl, mit der gerechnet wurde, nie der Text der Anfrage (``handlers._store_as_numbers``, ``_contact_id``), für Rechnung und Angebot gleich:

* **Gültige JSON-Zahlen** stehen so da, wie sie immer dastanden (``typeof`` und Wert, Byte für Byte).
* **Position:** die Zeile der Maske als ``int`` – dieselbe Lesart wie die Meldungen von ``_tax_fields`` (``_read_position``: ganze Zahl von 1 bis 9999). Alles andere lehnt mit festem Satz ab (400),
  bevor etwas geschrieben oder eine Nummer vergeben ist.
* **Menge, Steuersatz je Position, Steuersatz im Kopf:** Prüfung und Rechnung bleiben, wie sie sind (gleiche Annahmen, gleiche Ablehnungen, gleiche Summen); was die Rechnung als Zahl gelesen
  hat, steht als diese Zahl da – ``''`` als Menge als 1, die Menge, mit der gerechnet wird. Was sie ablehnt (``' '``, Text ohne Zahl), lehnt weiter ab.
* **Was sich nicht als dieselbe Zahl speichern ließe, lehnt ab,** bevor etwas geschrieben oder eine Nummer vergeben ist, unabhängig vom Preis: bei der Menge ein Wert, der nicht endlich ist oder dessen Betrag 1e12
  erreicht, und ein Text, dessen Kommazahl nicht dieselbe Zahl ist (``'1e999'`` stünde bei Preis 0 als ``inf`` da; der Satz ist der jeder unlesbaren Menge); beim Steuersatz ein Wert, der nicht endlich ist, und ein
  Text, dessen Kommazahl nicht dieselbe Zahl ist (``'1.00000000000000001'`` stünde als ``1.0`` da, und die App liest ``1.0`` als 100 %; ``TAX_RATE_INVALID`` im Kopf, ``TAX_ITEM_INVALID`` an einer Position).
  Die Anfragen stehen als JSON-Text da, wie sie der echte Handler bekommt (``send_literal``: ``json.loads`` liest ``1e400`` als ``inf``, ``Infinity`` und ``NaN`` als Zahlen).
* **Einzelpreis:** steht über ``to_minor`` immer als ganze Zahl (Minor Units), in jeder Form; ``to_minor`` und die Spalte lehnen ab, was nicht endlich oder zu groß ist – der Preis braucht keine eigene Prüfung.
* **Kontakte:** ``customerId`` und ``ownCompanyId`` gelten nur als ganze Zahl oder Ziffern in Normalform; alles andere ist „Kunde nicht gefunden“ bzw. „Eigene Firma nicht gefunden“ (fehlt der
  Wert, bleibt es „Pflichtfelder fehlen“).
* **Eine eingefrorene Rechnung** schreibt nichts: Ihre Werte gehen so, wie sie kommen, in den Vergleich der Sperre – ein Altwert im Bestand lässt sie nicht als geändert erscheinen und blockiert
  keine Berichtigung; ein Altwert bleibt stehen. Ein Entwurf, den die Maske speichert, bekommt Zahlen.

Alle Namen, Adressen und Nummern sind erfundene Testwerte.
"""
import contextlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

import server.handlers as handlers
from tests.invoice_world import build_world, finance, make_invoice, make_payload, run_sql, save_raw, snapshot

NBSP = '\u00a0'
LOCKED = ['sent', 'overdue', 'partial_payment', 'partial', 'paid']
WAYS = ['Rechnung', 'Angebot']

POSITION_MESSAGE = 'Die Positionen ließen sich nicht lesen – bitte die Seite neu laden.'
UNREADABLE_MESSAGE = 'Speichern fehlgeschlagen: Beträge, Mengen oder Positionen sind ungültig – es wurde nichts gespeichert.'
ITEM_RATE_MESSAGE = 'Position 1: Ungültiger Steuersatz.'
HEAD_RATE_MESSAGE = 'Ungültiger Steuersatz – bitte 0 oder einen Satz von 1 bis 100 Prozent angeben.'
CONTACT_MESSAGES = {'customerId': 'Kunde nicht gefunden', 'ownCompanyId': 'Eigene Firma nicht gefunden'}
REQUIRED_MESSAGE = 'Pflichtfelder fehlen'


class _Missing:
    """Der Schlüssel fehlt im Formular (feste Darstellung: Test-IDs dürfen sich von Prozess zu Prozess nicht unterscheiden)."""
    def __repr__(self):
        return 'MISSING'


MISSING = _Missing()

#: Die Position des Formulars: 2 × 100,00 netto zu 19 % (Netto 200,00, Steuer 38,00, Brutto 238,00 – Minor Units)
ITEM = {'position': 1, 'quantity': 2, 'unit': 'C62', 'description': 'Beratung', 'unitPrice': 100.0, 'taxRate': 19}
BASE_SUMS = (2000000, 380000, 2380000)


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    world = build_world(tmp_db)
    world.saves = 0
    return world


def _without_missing(values):
    return {key: value for key, value in values.items() if value is not MISSING}


def payload_of(way, world, item=None, items=None, **head):
    """Das Formular von Rechnung oder Angebot mit einer Position (``ITEM``, ``item`` überschreibt Felder, ``MISSING`` entfernt sie) und ohne Skonto; ``head`` überschreibt Felder des Kopfs."""
    world.saves += 1
    items = [_without_missing({**ITEM, **(item or {})})] if items is None else [_without_missing(one) for one in items]
    if way == 'Rechnung':
        return _without_missing(make_payload(world, items=items, invoiceNumber=f'26R{100 + world.saves}', discountPercentage=None, discountDays=None, **head))
    payload = {'quoteNumber': f'26A{100 + world.saves}', 'quoteDate': '2026-06-07', 'customerId': world.cust, 'ownCompanyId': world.own,
               'validUntil': '2026-07-07', 'taxRate': 0.19, 'status': 'draft', 'items': items}
    payload.update(head)
    return _without_missing(payload)


def send(way, world, item=None, items=None, **head):
    """Speichern wie die Maske; ``Outcome(ok, error, doc_id, status)`` – ``status`` nur bei der Rechnung ein anderer als 200, wenn sie ihn setzt."""
    payload = payload_of(way, world, item, items, **head)
    return transmit(way, payload)


def transmit(way, payload):
    handler = save_raw if way == 'Rechnung' else (lambda body: handlers.handle_quote_save(json.dumps(body).encode()))
    return outcome(handler(payload))


def transmit_text(way, text):
    """Der Body als JSON-Text, so wie der echte Handler ihn bekommt (``json.loads``: ``1e400`` wird zu ``inf``, ``Infinity`` und ``NaN`` sind Zahlen) – kein Python-Wert von Hand."""
    handler = handlers.handle_invoice_save if way == 'Rechnung' else handlers.handle_quote_save
    return outcome(handler(text.encode()))


def outcome(raw):
    answer = json.loads(raw)
    return SimpleNamespace(ok=answer['success'], error=answer.get('error'), doc_id=answer.get('invoice_id', answer.get('quote_id')),
                           status=getattr(raw, 'status', 200))


def send_literal(way, world, literal, item=None, items=None, **head):
    """Wie ``send``, nur steht ``literal`` (JSON-Text) dort, wo das Formular ``'@@'`` trägt: Die Zahl steht in der Anfrage, wie sie ein Client schreibt."""
    payload = payload_of(way, world, item, items, **head)
    return transmit_text(way, json.dumps(payload).replace('"@@"', literal))


def cells(db, doc_id):
    """``(typeof, Wert)`` von Position, Menge, Einzelpreis und Steuersatz der ersten Position, direkt per SQL gelesen."""
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        row = con.execute('SELECT typeof(Position), Position, typeof(Quantity), Quantity, typeof(PricePerUnit), PricePerUnit, typeof(TaxRate), TaxRate '
                          'FROM InvoiceItems WHERE InvoiceId = ? ORDER BY ID', (doc_id,)).fetchone()
    return {'position': row[0:2], 'quantity': row[2:4], 'unitPrice': row[4:6], 'taxRate': row[6:8]}


def head_cells(db, doc_id):
    """``(typeof, Wert)`` von Steuersatz, Kunde und eigener Firma im Kopf, dazu die Summen."""
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        row = con.execute('SELECT typeof(TaxRate), TaxRate, typeof(CustomerId), CustomerId, typeof(OwnCompanyId), OwnCompanyId, SumNet, TaxAmount, SumGross '
                          'FROM Invoices WHERE ID = ?', (doc_id,)).fetchone()
    return {'taxRate': row[0:2], 'customerId': row[2:4], 'ownCompanyId': row[4:6], 'sums': row[6:9]}


def all_cells(db, doc_id):
    """``(typeof, Wert)`` von Position, Menge und Steuersatz jeder Position, in der Reihenfolge der Zeilen."""
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute('SELECT typeof(Position), Position, typeof(Quantity), Quantity, typeof(TaxRate), TaxRate FROM InvoiceItems WHERE InvoiceId = ? ORDER BY ID',
                           (doc_id,)).fetchall()


# ── Gültige JSON-Zahlen: gespeichert wie vor der Änderung ─────────────────────

# (Feld der Position, Wert im Formular, (typeof, Wert) in der Spalte) – so stand es vor der Änderung da: eine Spalte REAL macht aus einer ganzen Zahl eine Kommazahl, der Einzelpreis steht in Minor Units
VALID_ITEM_NUMBERS = [
    ('position', 1, ('integer', 1)), ('position', 3, ('integer', 3)), ('position', 9999, ('integer', 9999)),
    ('quantity', 1, ('real', 1.0)), ('quantity', 2, ('real', 2.0)), ('quantity', 2.0, ('real', 2.0)), ('quantity', 2.5, ('real', 2.5)),
    ('quantity', 0.1, ('real', 0.1)), ('quantity', 0, ('real', 0.0)), ('quantity', -1, ('real', -1.0)),
    ('unitPrice', 100.0, ('integer', 1000000)), ('unitPrice', 100, ('integer', 1000000)), ('unitPrice', 12.5, ('integer', 125000)),
    ('unitPrice', 0, ('integer', 0)), ('unitPrice', None, ('integer', 0)), ('unitPrice', False, ('integer', 0)),
    ('taxRate', 19, ('real', 19.0)), ('taxRate', 19.0, ('real', 19.0)),
]


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('field, value, expected', VALID_ITEM_NUMBERS, ids=repr)
def test_a_valid_json_number_of_a_position_is_stored_as_it_always_was(world, way, field, value, expected):
    out = send(way, world, item={field: value})

    assert out.ok is True, out.error
    assert cells(world.db, out.doc_id)[field] == expected
    assert world.db.non_numeric_values() == []


# (Satz im Kopf, Satz der Position, (typeof, Wert) im Kopf)
VALID_HEAD_RATES = [(0.19, 19, ('real', 0.19)), (19, 19, ('real', 19.0)), (19.0, 19, ('real', 19.0)), (0.07, 7, ('real', 0.07)), (0.055, 5.5, ('real', 0.055)),
                    (0.0, 0, ('real', 0.0)), (0, 0, ('real', 0.0))]


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('head, item_rate, expected', VALID_HEAD_RATES, ids=repr)
def test_a_valid_json_rate_in_the_head_is_stored_as_it_always_was(world, way, head, item_rate, expected):
    out = send(way, world, item={'taxRate': item_rate}, taxRate=head)

    assert out.ok is True, out.error
    assert head_cells(world.db, out.doc_id)['taxRate'] == expected
    assert cells(world.db, out.doc_id)['taxRate'] == ('real', float(item_rate))
    assert world.db.non_numeric_values() == []


@pytest.mark.parametrize('way', WAYS)
def test_an_invoice_without_tax_stores_the_placeholder_and_a_rate_of_zero(world, way):
    out = send(way, world, item={'taxRate': 19}, showTax=False, taxRate=0)

    assert out.ok is True, out.error
    assert head_cells(world.db, out.doc_id)['taxRate'] == ('real', -1.0)
    assert cells(world.db, out.doc_id)['taxRate'] == ('real', 0.0)


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('seven', [7, ' 7 ', NBSP + '7' + NBSP], ids=repr)
def test_a_rate_per_position_stores_the_rates_as_numbers_and_the_head_as_the_highest_as_a_fraction(world, way, seven):
    items = [{**ITEM, 'position': 1, 'taxRate': 19}, {**ITEM, 'position': 2, 'taxRate': seven}]

    out = send(way, world, items=items, taxMode='mixed')

    assert out.ok is True, out.error
    assert head_cells(world.db, out.doc_id)['taxRate'] == ('real', 0.19)
    assert [row[4:6] for row in all_cells(world.db, out.doc_id)] == [('real', 19.0), ('real', 7.0)]
    assert world.db.non_numeric_values() == []


@pytest.mark.parametrize('way', WAYS)
def test_a_position_stores_the_row_of_the_mask_even_with_gaps(world, way):
    """Die Maske lässt leere Zeilen aus: Die Positionen heißen dann 1 und 3."""
    out = send(way, world, items=[{**ITEM, 'position': 1}, {**ITEM, 'position': 3, 'description': 'Material'}])

    assert out.ok is True, out.error
    assert [row[0:2] for row in all_cells(world.db, out.doc_id)] == [('integer', 1), ('integer', 3)]


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('as_text', [False, True], ids=['Zahl', 'Ziffern'])
def test_a_contact_id_in_normal_form_is_stored_as_an_integer(world, way, as_text):
    make = str if as_text else int

    out = send(way, world, customerId=make(world.cust), ownCompanyId=make(world.own2))

    assert out.ok is True, out.error
    cells_of_head = head_cells(world.db, out.doc_id)
    assert (cells_of_head['customerId'], cells_of_head['ownCompanyId']) == (('integer', world.cust), ('integer', world.own2))


# ── Text-Formen derselben Zahl: als Zahl gespeichert, nie als Text ─────────────

# (Feld, Text im Formular, (typeof, Wert) in der Spalte, Summen) – die Summen sind die der Zahl, mit der gerechnet wird: sie ändern sich nicht
TEXT_ACCEPTED = [
    ('quantity', '2', ('real', 2.0), BASE_SUMS), ('quantity', ' 2 ', ('real', 2.0), BASE_SUMS), ('quantity', NBSP + '2' + NBSP, ('real', 2.0), BASE_SUMS),
    ('quantity', '+2', ('real', 2.0), BASE_SUMS), ('quantity', '2.0', ('real', 2.0), BASE_SUMS), ('quantity', '1e0', ('real', 1.0), (1000000, 190000, 1190000)),
    ('quantity', '', ('real', 1.0), (1000000, 190000, 1190000)),                      # leer rechnet die Rechnung als 1
    ('quantity', '1,5', ('real', 1.5), (1500000, 285000, 1785000)), ('quantity', '1_0', ('real', 10.0), (10000000, 1900000, 11900000)),
    ('quantity', '1.234,5', ('real', 1234.5), (1234500000, 234555000, 1469055000)),   # Tausenderpunkt und Dezimalkomma: gelesen wie die Rechnung, nicht über float()
    ('unitPrice', '100', ('integer', 1000000), BASE_SUMS), ('unitPrice', ' 100 ', ('integer', 1000000), BASE_SUMS),
    ('unitPrice', NBSP + '100' + NBSP, ('integer', 1000000), BASE_SUMS), ('unitPrice', '12,5', ('integer', 125000), (250000, 47500, 297500)),
    ('unitPrice', '', ('integer', 0), (0, 0, 0)),
    ('taxRate', '19', ('real', 19.0), BASE_SUMS), ('taxRate', ' 19 ', ('real', 19.0), BASE_SUMS), ('taxRate', NBSP + '19' + NBSP, ('real', 19.0), BASE_SUMS),
    ('taxRate', '1_9', ('real', 19.0), BASE_SUMS), ('taxRate', '1.9e1', ('real', 19.0), BASE_SUMS),
]


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('field, text, expected, sums', TEXT_ACCEPTED, ids=repr)
def test_a_text_the_invoice_reads_as_a_number_is_stored_as_that_number(world, way, field, text, expected, sums):
    out = send(way, world, item={field: text})

    assert out.ok is True, out.error
    assert cells(world.db, out.doc_id)[field] == expected
    assert head_cells(world.db, out.doc_id)['sums'] == sums
    assert world.db.non_numeric_values() == []


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('text, expected', [('0.19', ('real', 0.19)), (' 0.19 ', ('real', 0.19)), (NBSP + '0.19' + NBSP, ('real', 0.19)), ('19', ('real', 19.0)),
                                            ('1.9e-1', ('real', 0.19))], ids=repr)
def test_a_text_rate_in_the_head_is_stored_as_the_same_number_not_as_percent(world, way, text, expected):
    out = send(way, world, taxRate=text)

    assert out.ok is True, out.error
    assert head_cells(world.db, out.doc_id)['taxRate'] == expected
    assert head_cells(world.db, out.doc_id)['sums'] == BASE_SUMS
    assert world.db.non_numeric_values() == []


@pytest.mark.parametrize('way', WAYS)
def test_a_position_without_its_own_rate_takes_the_text_rate_of_the_head_as_a_number(world, way):
    out = send(way, world, item={'taxRate': MISSING}, taxRate=NBSP + '0.19' + NBSP)

    assert out.ok is True, out.error
    assert cells(world.db, out.doc_id)['taxRate'] == ('real', 0.19)
    assert head_cells(world.db, out.doc_id)['taxRate'] == ('real', 0.19)
    assert world.db.non_numeric_values() == []


@pytest.mark.parametrize('way', WAYS)
def test_a_form_in_text_throughout_has_the_sums_of_the_form_in_numbers(world, way):
    items = [{'position': 1, 'quantity': '2,0', 'unit': 'C62', 'description': 'Beratung', 'unitPrice': '100,00', 'taxRate': ' 19 '},
             {'position': 2, 'quantity': NBSP + '1' + NBSP, 'unit': 'C62', 'description': 'Material', 'unitPrice': NBSP + '50.50' + NBSP, 'taxRate': '19'}]
    in_numbers = [{**items[0], 'quantity': 2, 'unitPrice': 100.0, 'taxRate': 19}, {**items[1], 'quantity': 1, 'unitPrice': 50.5, 'taxRate': 19}]

    text = send(way, world, items=items, taxRate=' 0.19 ')
    numbers = send(way, world, items=in_numbers, taxRate=0.19)

    assert text.ok is True and numbers.ok is True, (text.error, numbers.error)
    assert head_cells(world.db, text.doc_id)['sums'] == head_cells(world.db, numbers.doc_id)['sums'] == (2505000, 476000, 2981000)
    assert all_cells(world.db, text.doc_id) == all_cells(world.db, numbers.doc_id)
    assert world.db.non_numeric_values() == []


# ── Was die Rechnung ablehnt, lehnt weiter ab ─────────────────────────────────

# (Feld, Wert, Art der Antwort) – die Sätze (``REFUSALS``) sind die, die es vor der Änderung gab
STILL_REFUSED = [
    ('quantity', ' ', 'unreadable'), ('quantity', NBSP, 'unreadable'), ('quantity', 'abc', 'unreadable'), ('quantity', '1.5.5', 'unreadable'),
    ('quantity', True, 'unreadable'), ('quantity', [2], 'unreadable'),
    ('unitPrice', ' ', 'unreadable'), ('unitPrice', 'abc', 'unreadable'), ('unitPrice', True, 'unreadable'),
    ('taxRate', '', 'item rate'), ('taxRate', ' ', 'item rate'), ('taxRate', NBSP, 'item rate'), ('taxRate', None, 'item rate'),
    ('taxRate', True, 'item rate'), ('taxRate', 'abc', 'item rate'),
]
REFUSALS = {'unreadable': UNREADABLE_MESSAGE, 'item rate': ITEM_RATE_MESSAGE}


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('field, value, kind', STILL_REFUSED, ids=repr)
def test_what_the_invoice_refused_is_still_refused_and_nothing_is_written(world, way, field, value, kind):
    before = snapshot(world.db)

    out = send(way, world, item={field: value})

    assert (out.ok, out.error) == (False, REFUSALS[kind])
    assert snapshot(world.db) == before


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('value', ['', ' ', NBSP, None, 'abc', True], ids=repr)
def test_an_unreadable_rate_in_the_head_is_still_refused(world, way, value):
    before = snapshot(world.db)

    out = send(way, world, taxRate=value)

    assert (out.ok, out.error) == (False, HEAD_RATE_MESSAGE)
    assert snapshot(world.db) == before


@pytest.mark.parametrize('way', WAYS)
def test_a_missing_quantity_is_still_refused_by_the_database(world, way):
    before = snapshot(world.db)

    out = send(way, world, item={'quantity': MISSING})

    assert (out.ok, out.error) == (False, 'Speichern fehlgeschlagen: In einer Position fehlt die Menge – es wurde nichts gespeichert.')
    assert snapshot(world.db) == before


# ── Position: nur die Zeile der Maske ─────────────────────────────────────────

# Alles, was sich nicht als ganze Zahl von 1 bis 9999 lesen lässt – auch, was die Spalte vorher annahm (``'2'``, ``2.0``, ``true``, ``0``, ``-1``, ``10000``)
BAD_POSITIONS = [MISSING, None, '', ' ', 'x', '1', '2', ' 2 ', NBSP + '2' + NBSP, True, False, 1.0, 2.0, 2.5, 0, -1, 10000, 10 ** 30, [1], {'a': 1}]


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('position', BAD_POSITIONS, ids=repr)
def test_a_position_that_is_not_a_row_of_the_mask_is_refused_before_anything_is_written(world, way, position):
    before = snapshot(world.db)

    out = send(way, world, item={'position': position})

    assert (out.ok, out.error) == (False, POSITION_MESSAGE)
    assert out.status == 400
    assert snapshot(world.db) == before                      # nichts angelegt, keine Nummer verbraucht


@pytest.mark.parametrize('way', WAYS)
def test_one_bad_position_among_good_ones_refuses_the_whole_form(world, way):
    before = snapshot(world.db)

    out = send(way, world, items=[{**ITEM, 'position': 1}, {**ITEM, 'position': 'x', 'description': 'Material'}])

    assert (out.ok, out.error) == (False, POSITION_MESSAGE)
    assert snapshot(world.db) == before


@pytest.mark.parametrize('way', WAYS)
def test_a_refused_position_leaves_an_existing_document_as_it_is(world, way):
    created = send(way, world)
    assert created.ok is True, created.error
    before = snapshot(world.db)

    out = send(way, world, item={'position': '1', 'quantity': 5}, **{'invoiceId' if way == 'Rechnung' else 'quoteId': created.doc_id})

    assert (out.ok, out.error) == (False, POSITION_MESSAGE)
    assert snapshot(world.db) == before


@pytest.mark.parametrize('value', [1, 9999, 0, -1, 10000, True, 1.0, '1', None, [1]], ids=repr)
def test_the_messages_and_the_stored_position_read_a_position_the_same_way(value):
    read = handlers._read_position(value)

    assert handlers._position_number({'position': value}, 7) == (7 if read is None else read)
    if read is None:
        with pytest.raises(handlers._SaveRefused) as refused:
            handlers._stored_position(value)
        assert (refused.value.text, refused.value.status) == (POSITION_MESSAGE, 400)
    else:
        assert handlers._stored_position(value) == read


# ── Kontakte: streng wie _json_positive_id ────────────────────────────────────

# Truthy, aber keine ID in der Form von ``_json_positive_id``: Die Datenbank las ``true`` als Kontakt 1, ``'01'``, ``' 1'`` und ``1.0`` als 1, eine Liste scheiterte beim Binden
UNUSABLE_IDS = [True, 1.5, 1.0, '01', ' 1', '1 ', '+1', '1.0', '1e0', 'x', '\u0663', [1], {'id': 1}, -1, 2 ** 63, 10 ** 30, '9' * 30]
# Fehlt der Wert (nichts, leer, 0, ``false``, leere Liste): Die Pflichtfeld-Prüfung greift davor
MISSING_IDS = [MISSING, None, '', 0, False, []]


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('key', list(CONTACT_MESSAGES))
@pytest.mark.parametrize('value', UNUSABLE_IDS, ids=repr)
def test_a_contact_that_is_not_an_id_is_not_found_and_nothing_is_written(world, way, key, value):
    before = snapshot(world.db)

    out = send(way, world, **{key: value})

    assert (out.ok, out.error) == (False, CONTACT_MESSAGES[key])
    assert snapshot(world.db) == before                      # nichts angelegt, keine Nummer verbraucht


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('key', list(CONTACT_MESSAGES))
@pytest.mark.parametrize('value', MISSING_IDS, ids=repr)
def test_a_missing_contact_stays_a_missing_required_field(world, way, key, value):
    before = snapshot(world.db)

    out = send(way, world, **{key: value})

    assert (out.ok, out.error) == (False, REQUIRED_MESSAGE)
    assert snapshot(world.db) == before


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('key', list(CONTACT_MESSAGES))
def test_a_contact_that_does_not_exist_is_still_not_found(world, way, key):
    out = send(way, world, **{key: 99999})

    assert (out.ok, out.error) == (False, CONTACT_MESSAGES[key])


# ── Eine eingefrorene Rechnung: roh in den Vergleich, nichts geschrieben ───────

def _set_old_text_values(world, invoice_id):
    """Altbestand: Text in den Zahlenspalten (zurückgespielte Sicherung, SQL-Konsole) – leere Position, leere und kommagetrennte Menge, Satz mit geschütztem Leerzeichen."""
    run_sql(world.db, 'UPDATE InvoiceItems SET Position = ?, TaxRate = ? WHERE InvoiceId = ?', '', NBSP + '19' + NBSP, invoice_id)
    run_sql(world.db, 'UPDATE InvoiceItems SET Quantity = ? WHERE ID = (SELECT MIN(ID) FROM InvoiceItems WHERE InvoiceId = ?)', '', invoice_id)
    run_sql(world.db, 'UPDATE InvoiceItems SET Quantity = ? WHERE ID = (SELECT MAX(ID) FROM InvoiceItems WHERE InvoiceId = ?)', '1,5', invoice_id)
    run_sql(world.db, 'UPDATE Invoices SET TaxRate = ? WHERE ID = ?', NBSP + '0.19' + NBSP, invoice_id)


def _the_same_old_values_again():
    """Das Formular, wie ein Client es mit den Werten des Altbestands zurückschickt (Text bleibt Text)."""
    return [{'position': '', 'quantity': '', 'unit': 'Std.', 'description': 'Beratung', 'unitPrice': 100.0, 'taxRate': NBSP + '19' + NBSP},
            {'position': '', 'quantity': '1,5', 'unit': 'Stk.', 'description': 'Material', 'unitPrice': 50.5, 'taxRate': NBSP + '19' + NBSP}]


OLD_TEXT_COLUMNS = {('InvoiceItems', 'Position'), ('InvoiceItems', 'Quantity'), ('InvoiceItems', 'TaxRate'), ('Invoices', 'TaxRate')}


def _old_text_columns(db):
    return {(table, column) for table, column, _count, _blank in db.non_numeric_values()}


@pytest.mark.parametrize('status', LOCKED)
def test_old_text_values_do_not_make_a_locked_invoice_look_changed_and_nothing_is_rewritten(world, status):
    invoice_id = make_invoice(world, status)
    _set_old_text_values(world, invoice_id)
    assert _old_text_columns(world.db) == OLD_TEXT_COLUMNS
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, items=_the_same_old_values_again(), taxRate=NBSP + '0.19' + NBSP))

    assert json.loads(raw) == {'success': True, 'invoice_id': invoice_id} and raw.status == 200
    assert snapshot(world.db) == before                      # Spalte für Spalte: Der Altwert bleibt, nichts wird still umgeschrieben
    assert _old_text_columns(world.db) == OLD_TEXT_COLUMNS


@pytest.mark.parametrize('status', LOCKED)
def test_old_text_values_do_not_block_a_correction_of_a_locked_invoice(world, status):
    invoice_id = make_invoice(world, status)
    _set_old_text_values(world, invoice_id)
    locked_before = finance(world.db, invoice_id)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, documentVersion=1, paymentTerms='Zahlbar sofort', items=_the_same_old_values_again(),
                                taxRate=NBSP + '0.19' + NBSP))

    assert json.loads(raw) == {'success': True, 'invoice_id': invoice_id, 'documentVersion': 2} and raw.status == 200
    assert finance(world.db, invoice_id) == locked_before    # die gesperrten Spalten, die Positionen samt Text, unverändert
    assert _old_text_columns(world.db) == OLD_TEXT_COLUMNS


@pytest.mark.parametrize('status', LOCKED)
@pytest.mark.parametrize('position', ['x', '', 0, 2.5, None, MISSING], ids=repr)
def test_the_position_of_a_locked_invoice_is_never_read_or_compared(world, status, position):
    """Die Zeilennummer ist nicht gesperrt und wird bei einer eingefrorenen Rechnung nie geschrieben: Sie lehnt nichts ab."""
    invoice_id = make_invoice(world, status)
    before = snapshot(world.db)
    items = [_without_missing({'position': position, 'quantity': 2, 'unit': 'Std.', 'description': 'Beratung', 'unitPrice': 100.0, 'taxRate': 19}),
             _without_missing({'position': position, 'quantity': 1, 'unit': 'Stk.', 'description': 'Material', 'unitPrice': 50.5, 'taxRate': 19})]

    raw = save_raw(make_payload(world, invoiceId=invoice_id, items=items))

    assert json.loads(raw) == {'success': True, 'invoice_id': invoice_id} and raw.status == 200
    assert snapshot(world.db) == before


@pytest.mark.parametrize('status', LOCKED)
@pytest.mark.parametrize('quantity', [2, 2.0, '2', ' 2 ', NBSP + '2' + NBSP, '2.0'], ids=repr)
def test_the_same_quantity_in_another_form_is_no_change_for_a_locked_invoice(world, status, quantity):
    invoice_id = make_invoice(world, status)
    before = snapshot(world.db)
    items = [{'position': 1, 'quantity': quantity, 'unit': 'Std.', 'description': 'Beratung', 'unitPrice': 100.0, 'taxRate': 19},
             {'position': 2, 'quantity': 1, 'unit': 'Stk.', 'description': 'Material', 'unitPrice': 50.5, 'taxRate': 19}]

    raw = save_raw(make_payload(world, invoiceId=invoice_id, items=items))

    assert json.loads(raw) == {'success': True, 'invoice_id': invoice_id} and raw.status == 200
    assert snapshot(world.db) == before


@pytest.mark.parametrize('status', LOCKED)
@pytest.mark.parametrize('field, value', [('quantity', '3'), ('quantity', ' 3 '), ('quantity', 3), ('taxRate', '7'), ('unitPrice', '101')], ids=repr)
def test_a_different_value_in_text_is_still_a_change_for_a_locked_invoice(world, status, field, value):
    invoice_id = make_invoice(world, status)
    before = snapshot(world.db)
    items = [{'position': 1, 'quantity': 2, 'unit': 'Std.', 'description': 'Beratung', 'unitPrice': 100.0, 'taxRate': 19, field: value},
             {'position': 2, 'quantity': 1, 'unit': 'Stk.', 'description': 'Material', 'unitPrice': 50.5, 'taxRate': 19}]
    extra = {'taxRate': 0.07} if field == 'taxRate' else {}
    if field == 'taxRate':
        items[1]['taxRate'] = '7'

    raw = save_raw(make_payload(world, invoiceId=invoice_id, items=items, **extra))

    assert raw.status == 409
    assert json.loads(raw)['success'] is False
    assert snapshot(world.db) == before


# ── Ein Entwurf (bearbeitbar) bekommt Zahlen ──────────────────────────────────

@pytest.mark.parametrize('status', ['draft', 'finalized'])
def test_a_draft_with_old_text_values_gets_numbers_when_the_form_saves_it(world, status):
    invoice_id = make_invoice(world, status)
    _set_old_text_values(world, invoice_id)
    assert _old_text_columns(world.db) == OLD_TEXT_COLUMNS

    raw = save_raw(make_payload(world, invoiceId=invoice_id, discountDays=None, discountPercentage=None))

    assert json.loads(raw) == {'success': True, 'invoice_id': invoice_id}
    assert world.db.non_numeric_values() == []
    assert [row[0:2] for row in all_cells(world.db, invoice_id)] == [('integer', 1), ('integer', 2)]
    assert [row[2:4] for row in all_cells(world.db, invoice_id)] == [('real', 2.0), ('real', 1.0)]
    assert head_cells(world.db, invoice_id)['taxRate'] == ('real', 0.19)


def test_a_quote_with_old_text_values_gets_numbers_when_the_form_saves_it(world):
    created = send('Angebot', world, items=[{**ITEM, 'position': 1}, {**ITEM, 'position': 2, 'description': 'Material'}])
    _set_old_text_values(world, created.doc_id)
    assert _old_text_columns(world.db) == OLD_TEXT_COLUMNS

    out = send('Angebot', world, items=[{**ITEM, 'position': 1}, {**ITEM, 'position': 2, 'description': 'Material'}], quoteId=created.doc_id)

    assert out.ok is True, out.error
    assert world.db.non_numeric_values() == []


# ── Die Summen ändern sich nicht ──────────────────────────────────────────────

@pytest.mark.parametrize('way', WAYS)
def test_the_sums_of_an_example_invoice_are_the_known_ones(world, way):
    """Netto 250,50, Steuer 47,60, Brutto 298,10 – vor und nach der Änderung dieselben (``tests/invoice_world.GROSS``)."""
    out = send(way, world, items=[{**ITEM, 'position': 1, 'quantity': 2, 'unitPrice': 100.0},
                                  {**ITEM, 'position': 2, 'quantity': 1, 'unitPrice': 50.5, 'description': 'Material'}])

    assert out.ok is True, out.error
    assert head_cells(world.db, out.doc_id)['sums'] == (2505000, 476000, 2981000)
    assert world.db.non_numeric_values() == []


# ── Was sich nicht als dieselbe Zahl speichern ließe: abgelehnt, bevor etwas geschrieben ist ──────────────────

# Die Menge als JSON-Text, so wie der echte Handler sie bekommt: Der Leseweg (``json.loads``) lehnt nichts davon vorher ab – ``1e400`` wird zu ``inf``, ``Infinity`` und ``NaN`` sind Zahlen.
UNSTORABLE_QUANTITIES = [
    '"1e999"', '"-1e999"', '"1e309"', '"1e9999999"', '"1e-9999999"',                              # Text, riesiger Exponent: die Kommazahl wäre ``inf`` (oder 0)
    '"1e12"', '"-1e12"', '"1000000000000"', '"1e13"',                                              # Text, der Betrag erreicht 1e12
    '"1.00000000000000001"', '"2.00000000000000001"', '"0.1000000000000000055511151231257827"',  # Text mit mehr Stellen, als eine Kommazahl trägt
    '"Infinity"', '"-Infinity"', '"NaN"',                                                          # Text, nicht endlich
    '1e400', '-1e400', 'Infinity', '-Infinity', 'NaN',                                             # JSON-Zahl, nicht endlich
    '1e12', '-1e12', '1000000000000', '9007199254740993', '10000000000000000000000000',           # JSON-Zahl, der Betrag erreicht 1e12
]
PRICES = [pytest.param({'unitPrice': 0}, id='price_0'), pytest.param({'unitPrice': MISSING}, id='no_price'), pytest.param({'unitPrice': 100.0}, id='price_100')]


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('price', PRICES)
@pytest.mark.parametrize('literal', UNSTORABLE_QUANTITIES)
def test_a_quantity_that_would_not_be_stored_as_the_number_it_was_read_as_is_refused_before_anything_is_written(world, way, price, literal):
    before = snapshot(world.db)

    out = send_literal(way, world, literal, item={**price, 'quantity': '@@'})

    assert (out.ok, out.error, out.status) == (False, UNREADABLE_MESSAGE, 200)      # der Satz jeder unlesbaren Menge, kein Wert der Anfrage darin
    assert snapshot(world.db) == before                                              # nichts angelegt, keine Nummer verbraucht


# Ein Satz als Text mit mehr Stellen, als eine Kommazahl trägt: ``_tax_fields`` liest ihn über ``Decimal`` (etwa 1 %, 19 %, 7 %), die Spalte bekäme eine andere Zahl – bei ``1.00000000000000001`` die ``1.0``, die die App als 100 % liest
LONG_RATES = ['"1.00000000000000001"', '"19.00000000000000001"', '"0.19000000000000001"', '"7.000000000000000001"', '"0.0700000000000000055511151231257827"']
NOT_FINITE_RATES = ['1e400', '-1e400', 'Infinity', '-Infinity', 'NaN', '"Infinity"', '"-Infinity"', '"NaN"']


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('literal', LONG_RATES)
def test_a_text_rate_in_the_head_with_more_digits_than_a_comma_number_carries_is_refused(world, way, literal):
    before = snapshot(world.db)

    out = send_literal(way, world, literal, item={'taxRate': MISSING}, taxRate='@@')       # die Position ohne eigenen Satz nimmt den des Kopfs

    assert (out.ok, out.error, out.status) == (False, HEAD_RATE_MESSAGE, 200)
    assert snapshot(world.db) == before


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('literal', ['"19.00000000000000001"', '"19.000000000000000001"', '"18.99999999999999999"'])
def test_a_text_rate_at_a_position_with_more_digits_than_a_comma_number_carries_is_refused_with_the_row_of_the_mask(world, way, literal):
    before = snapshot(world.db)

    out = send_literal(way, world, literal, item={'position': 3, 'taxRate': '@@'})        # der Kopf trägt 0,19: Für ``_tax_fields`` ist es derselbe Satz

    assert (out.ok, out.error, out.status) == (False, 'Position 3: Ungültiger Steuersatz.', 200)
    assert snapshot(world.db) == before


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('literal', NOT_FINITE_RATES)
def test_a_rate_that_is_not_finite_is_refused_in_the_head_and_at_a_position(world, way, literal):
    before = snapshot(world.db)

    in_head = send_literal(way, world, literal, item={'taxRate': MISSING}, taxRate='@@')
    at_position = send_literal(way, world, literal, item={'taxRate': '@@'})

    assert [(one.ok, one.error, one.status) for one in (in_head, at_position)] == [(False, HEAD_RATE_MESSAGE, 200), (False, ITEM_RATE_MESSAGE, 200)]
    assert snapshot(world.db) == before


@pytest.mark.parametrize('value', [float('inf'), float('-inf'), float('nan'), 'Infinity', '-Infinity', 'NaN', 'sNaN', '1e999', '1e-999', '1.00000000000000001', '0.1000000000000000055511151231257827'],
                         ids=repr)
def test_a_rate_that_is_not_the_same_number_as_a_comma_number_is_never_stored(value):
    """Auch wo ``_tax_fields`` es nicht vorher abfängt: Die Stelle, die den Satz zur Zahl macht, lehnt mit dem festen Satz ab, den sie bekommt."""
    with pytest.raises(handlers._SaveRefused) as refused:
        handlers._stored_rate(value, HEAD_RATE_MESSAGE)

    assert (refused.value.text, refused.value.status) == (HEAD_RATE_MESSAGE, 200)


@pytest.mark.parametrize('value', ['1e999', '1e9999999', '-1e9999999', '1e999999999999999999', '1e-9999999', '1e12', -10 ** 12, 1e12, 10 ** 25, '1.00000000000000001', float('inf'), float('-inf'), float('nan'),
                                   'Infinity', 'NaN', 'sNaN'], ids=repr)
def test_a_quantity_that_is_not_a_value_of_a_document_is_never_stored(value):
    """Der Satz ist der jeder unlesbaren Menge: Die Ablehnung geht über denselben Weg (``ValueError``, ``_save_error_text``) – auch bei einem riesigen Exponenten, den ``abs`` nur mit ``Overflow`` verlöre."""
    with pytest.raises(ValueError) as refused:
        handlers._stored_quantity(value)

    assert handlers._save_error_text(refused.value) == UNREADABLE_MESSAGE


@pytest.mark.parametrize('value', ['abc', ' ', True, [2]], ids=repr)
def test_a_quantity_that_cannot_be_read_is_never_stored(value):
    with pytest.raises((ValueError, TypeError)) as refused:
        handlers._stored_quantity(value)

    assert handlers._save_error_text(refused.value) == UNREADABLE_MESSAGE


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('field, literal, message', [pytest.param('quantity', '"1e999"', UNREADABLE_MESSAGE, id='quantity_1e999'), pytest.param('quantity', '1e12', UNREADABLE_MESSAGE, id='quantity_1e12'),
                                                    pytest.param('quantity', '"1.00000000000000001"', UNREADABLE_MESSAGE, id='quantity_many_digits'),
                                                    pytest.param('taxRate', '"19.00000000000000001"', ITEM_RATE_MESSAGE, id='rate_many_digits')])
def test_a_refused_number_leaves_an_existing_document_as_it_is(world, way, field, literal, message):
    created = send(way, world)
    assert created.ok is True, created.error
    before = snapshot(world.db)

    out = send_literal(way, world, literal, item={'unitPrice': 0, field: '@@'}, **{'invoiceId' if way == 'Rechnung' else 'quoteId': created.doc_id})

    assert (out.ok, out.error) == (False, message)
    assert snapshot(world.db) == before


# Der Einzelpreis braucht keine eigene Prüfung: ``to_minor`` lehnt ab, was nicht endlich ist oder in keine Minor Unit passt, und was für eine Spalte von 64 Bit zu groß ist, lehnt das Schreiben ab – in
# EINER Transaktion, ohne dass etwas stehen bleibt. Der Satz ist der der unlesbaren Menge.
UNSTORABLE_PRICES = ['"1e999"', '"-1e999"', '"1e309"', '"1e9999999"', '"Infinity"', '"-Infinity"', '"NaN"', '1e400', '-1e400', 'Infinity', '-Infinity', 'NaN',
                     '"1e30"', '1e30', '"1e20"', '1e15', '10000000000000000000000000']


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('literal', UNSTORABLE_PRICES)
def test_a_price_that_is_not_finite_or_too_large_is_refused_and_nothing_is_written(world, way, literal):
    before = snapshot(world.db)

    out = send_literal(way, world, literal, item={'unitPrice': '@@'})

    assert (out.ok, out.error, out.status) == (False, UNREADABLE_MESSAGE, 200)
    assert snapshot(world.db) == before


# ── Was weiter angenommen wird: gespeichert, wie die Rechnung es liest ────────────────────────────────────────

# (Menge als JSON-Text, (typeof, Wert) in der Spalte, Summen bei 100,00 € netto je Stück zu 19 %): gewöhnliche JSON-Zahlen, Texte derselben Zahl, knapp unter den Grenzen
ACCEPTED_QUANTITIES = [
    ('0.1', ('real', 0.1), (100000, 19000, 119000)), ('2.5', ('real', 2.5), (2500000, 475000, 2975000)), ('12.5', ('real', 12.5), (12500000, 2375000, 14875000)),
    ('0', ('real', 0.0), (0, 0, 0)), ('-1', ('real', -1.0), (-1000000, -190000, -1190000)),
    ('999999999999', ('real', 999999999999.0), (999999999999000000, 189999999999810000, 1189999999998810000)),               # knapp unter 1e12
    ('"0.1"', ('real', 0.1), (100000, 19000, 119000)), ('"19.0"', ('real', 19.0), (19000000, 3610000, 22610000)), ('"1e2"', ('real', 100.0), (100000000, 19000000, 119000000)),
    ('"999999999999"', ('real', 999999999999.0), (999999999999000000, 189999999999810000, 1189999999998810000)),
    ('"1e11"', ('real', 100000000000.0), (100000000000000000, 19000000000000000, 119000000000000000)),
    ('"2.0000000000000000000000"', ('real', 2.0), (2000000, 380000, 2380000)),                                              # viele Stellen, aber dieselbe Zahl
    ('"0.30000000000000004"', ('real', 0.30000000000000004), (300000, 57000, 357000)),                                      # 17 Stellen: die kürzeste Darstellung dieser Kommazahl
]


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('literal, expected, sums', ACCEPTED_QUANTITIES)
def test_a_quantity_that_is_the_same_number_as_a_comma_number_is_stored_as_the_number_it_was_read_as(world, way, literal, expected, sums):
    out = send_literal(way, world, literal, item={'quantity': '@@'})

    assert out.ok is True, out.error
    assert cells(world.db, out.doc_id)['quantity'] == expected
    assert head_cells(world.db, out.doc_id)['sums'] == sums
    assert world.db.non_numeric_values() == []


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('price', PRICES)
@pytest.mark.parametrize('literal, expected', [('999999999999', ('real', 999999999999.0)), ('"999999999999"', ('real', 999999999999.0)), ('"1e2"', ('real', 100.0)), ('"0.1"', ('real', 0.1))])
def test_a_quantity_below_the_limit_is_stored_whatever_the_price_is(world, way, price, literal, expected):
    out = send_literal(way, world, literal, item={**price, 'quantity': '@@'})

    assert out.ok is True, out.error
    assert cells(world.db, out.doc_id)['quantity'] == expected


# (Satz im Kopf als JSON-Text – die Position ohne eigenen Satz nimmt ihn –, (typeof, Wert) im Kopf und an der Position, Summen bei 200,00 € netto)
ACCEPTED_HEAD_RATES = [
    ('"0.1"', ('real', 0.1), (2000000, 200000, 2200000)),                                        # bis 1 ein Bruch: 10 %
    ('"19.0"', ('real', 19.0), BASE_SUMS), ('"1e2"', ('real', 100.0), (2000000, 2000000, 4000000)), ('"0.07"', ('real', 0.07), (2000000, 140000, 2140000)),
    ('"19.0000000000000000000"', ('real', 19.0), BASE_SUMS),                                     # viele Stellen, aber dieselbe Zahl
]


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('literal, expected, sums', ACCEPTED_HEAD_RATES)
def test_a_text_rate_in_the_head_that_is_the_same_number_as_a_comma_number_is_stored_as_the_number_it_was_read_as(world, way, literal, expected, sums):
    out = send_literal(way, world, literal, item={'taxRate': MISSING}, taxRate='@@')

    assert out.ok is True, out.error
    assert head_cells(world.db, out.doc_id)['taxRate'] == expected
    assert cells(world.db, out.doc_id)['taxRate'] == expected
    assert head_cells(world.db, out.doc_id)['sums'] == sums
    assert world.db.non_numeric_values() == []


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('literal', ['"19.0"', '"19.0000000000000000000"', '"1.9e1"'])
def test_a_text_rate_at_a_position_that_is_the_same_number_as_a_comma_number_is_stored_as_that_number(world, way, literal):
    out = send_literal(way, world, literal, item={'taxRate': '@@'})

    assert out.ok is True, out.error
    assert cells(world.db, out.doc_id)['taxRate'] == ('real', 19.0)
    assert head_cells(world.db, out.doc_id)['taxRate'] == ('real', 0.19)
    assert head_cells(world.db, out.doc_id)['sums'] == BASE_SUMS


@pytest.mark.parametrize('way', WAYS)
def test_text_rates_of_a_form_with_a_rate_per_position_are_stored_as_numbers(world, way):
    items = [{**ITEM, 'position': 1, 'taxRate': '@@'}, {**ITEM, 'position': 2, 'taxRate': '7.0'}]

    out = send_literal(way, world, '"19.0"', items=items, taxMode='mixed')

    assert out.ok is True, out.error
    assert [row[4:6] for row in all_cells(world.db, out.doc_id)] == [('real', 19.0), ('real', 7.0)]
    assert head_cells(world.db, out.doc_id)['taxRate'] == ('real', 0.19)


# ── Eine eingefrorene Rechnung prüft nichts davon ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize('status', LOCKED)
def test_an_old_quantity_beyond_the_limit_neither_refuses_nor_blocks_a_locked_invoice(world, status):
    """Eine Menge ab 1e12 nimmt das Speichern nicht an; steht sie im Bestand (Sicherung, SQL-Konsole), gehört sie zur eingefrorenen Rechnung: Sie wird nicht geprüft, blockiert keine Berichtigung und bleibt stehen."""
    invoice_id = make_invoice(world, status)
    run_sql(world.db, 'UPDATE InvoiceItems SET Quantity = ? WHERE ID = (SELECT MIN(ID) FROM InvoiceItems WHERE InvoiceId = ?)', 1e12, invoice_id)
    before = snapshot(world.db)
    items = [{'position': 1, 'quantity': 1000000000000, 'unit': 'Std.', 'description': 'Beratung', 'unitPrice': 100.0, 'taxRate': 19},
             {'position': 2, 'quantity': 1, 'unit': 'Stk.', 'description': 'Material', 'unitPrice': 50.5, 'taxRate': 19}]

    raw = save_raw(make_payload(world, invoiceId=invoice_id, items=items))

    assert json.loads(raw) == {'success': True, 'invoice_id': invoice_id} and raw.status == 200
    assert snapshot(world.db) == before


@pytest.mark.parametrize('status', LOCKED)
def test_a_locked_invoice_takes_a_text_rate_with_many_digits_raw_into_the_comparison(world, status):
    """Der Satz mit mehr Stellen, als eine Kommazahl trägt, ist für den Vergleich der Sperre derselbe wie der gespeicherte: Er lehnt nicht ab und schreibt nichts."""
    invoice_id = make_invoice(world, status)
    before = snapshot(world.db)
    items = [{'position': 1, 'quantity': 2, 'unit': 'Std.', 'description': 'Beratung', 'unitPrice': 100.0, 'taxRate': '19.00000000000000001'},
             {'position': 2, 'quantity': 1, 'unit': 'Stk.', 'description': 'Material', 'unitPrice': 50.5, 'taxRate': '19.00000000000000001'}]

    raw = save_raw(make_payload(world, invoiceId=invoice_id, items=items, taxRate='0.19000000000000001'))

    assert json.loads(raw) == {'success': True, 'invoice_id': invoice_id} and raw.status == 200
    assert snapshot(world.db) == before
