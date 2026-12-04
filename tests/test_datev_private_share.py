# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Tests für die Zahlung mit Privatanteil im DATEV-Stapel (``export_to_datev(private_share=…)``, ``export/datev.py``).

* **Gestalt:** Eine Gruppe der Quelle (``SourceGroup``) aus genau zwei Sätzen am selben Tag mit derselben Beleg-Nr. – „Aufwand an
  Zahlungskonto“ über die ganze Zahlung Z auf einem Konto mit 50 % Privatanteil und „Privatkonto an Wertabgabe“ über die Hälfte –
  steht im Stapel in drei Zeilen: Aufwand mit Z/2, Wertabgabe mit der Hälfte ihres Betrags (beide kaufmännisch gerundet) und eine
  dritte Zeile „Privatkonto an Zahlungskonto“ über den Rest von Z, ohne Schlüssel, mit Text und Belegfeld des Aufwands.
* **Jede andere Gestalt** (anderer Anteil, andere Form, andere Konten, andere Beträge …) bleibt ungeteilt und wird in
  ``private_unsplit`` gezählt. Ohne ``private_share`` ändert sich am Stapel nichts.
* **Handler:** Der Bestand bleibt, wie er ist (Beträge, ``BookingExports`` mit je einer Zeile je Satz); der zweite Hinweis
  (``DATEV_UNSPLIT_HINT_ONE``) nennt die ungeteilten Sätze.
* **Schreibweise:** leere Felder mit und ohne Anführungszeichen, Vorlauf mit Formatnummer 510.

Alle Werte (Beträge, Belegnummern, Konten) sind erfunden.
"""
import csv as _csv
import sqlite3
from contextlib import closing
from decimal import Decimal

import pytest

import server.handlers as handlers
import userctx
from export import datev
from tests.datev_helpers import confirmed_export
from tests.entry_form_helpers import execute, query
from tests.invoice_world import build_world

_C_AMOUNT, _C_SH, _C_KONTO, _C_GEGENKONTO, _C_BU, _C_BELEG, _C_TEXT, _C_RATE = 0, 1, 6, 7, 8, 10, 13, 40

#: COA-ID → Kontonummer der synthetischen Zeilen
COST, BANK, PRIVATE, LEVY, PLAIN, WRONG_LEVY, WRONG_PRIVATE = range(1, 8)
NUMBERS = {COST: 6805, BANK: 1810, PRIVATE: 2100, LEVY: 4640, PLAIN: 6815, WRONG_LEVY: 4400, WRONG_PRIVATE: 1800}
LIQUID = [BANK]
SHARE = {COST: 50}
DAY = '2026-03-10'


def _row(number, coa_id, counter_coa_id, amount, form, key=None, rate=None, date=DAY, doc='B1', group=None, text=None):
    """Ein Buchungstupel wie ``SELECT * FROM Bookings`` (24 Spalten) – nur mit den Feldern, die der Export liest."""
    row = [None] * 24
    row[0], row[1], row[8], row[9], row[11] = number, date, coa_id, counter_coa_id, amount
    row[12], row[13], row[15], row[16] = 'EUR', rate, text or f'Zahlung {doc}', doc
    row[21], row[22], row[23] = group, form, key
    return tuple(row)


def _cost(number=1, z=40.37, **over):
    args = dict(coa_id=COST, counter_coa_id=BANK, amount=-z, form='purpose_first', key=401, rate=0.19, group='G1')
    args.update(over)
    return _row(number, args.pop('coa_id'), args.pop('counter_coa_id'), args.pop('amount'), args.pop('form'), **args)


def _levy(number=2, b=20.18, **over):
    args = dict(coa_id=PRIVATE, counter_coa_id=LEVY, amount=b, form='transfer', key=101, rate=0.19, group='G1')
    args.update(over)
    return _row(number, args.pop('coa_id'), args.pop('counter_coa_id'), args.pop('amount'), args.pop('form'), **args)


def _export(rows, share=SHARE, unsplit=None, **kwargs):
    """``(csv_bytes, exported_ids)``."""
    if share is not None:
        kwargs['private_share'] = share
    return datev.export_to_datev(rows, NUMBERS, '2026-03-01', '2026-03-31', liquid_coa_ids=LIQUID,
                                 private_unsplit=unsplit, **kwargs)


def _lines(csv_bytes):
    """Die Zeilen des Stapels nach Vorlauf und Spaltenkopf (roh)."""
    return [line for line in csv_bytes.decode('cp1252').split('\r\n') if line][2:]


def _fields(line):
    fields = next(_csv.reader([line], delimiter=';', quotechar='"'))
    assert len(fields) == 124, line
    return fields


def _stack(rows, **kwargs):
    csv_bytes, ids = _export(rows, **kwargs)
    return [_fields(line) for line in _lines(csv_bytes)], ids


def _comma(value):
    return f'{Decimal(str(value)):.2f}'.replace('.', ',')


# ── A: export_to_datev direkt ─────────────────────────────────────────────────

@pytest.mark.parametrize('z, b, cost, levy, rest', [
    (40.37, 20.18, '20,19', '10,09', '20,18'),
    (40.37, 20.19, '20,19', '10,10', '20,18'),
    (40.01, 20.00, '20,01', '10,00', '20,00'),
    (40.00, 20.00, '20,00', '10,00', '20,00'),
    (0.02, 0.01, '0,01', '0,01', '0,01'),
])
def test_a_payment_with_a_private_share_is_three_rows_in_this_order(z, b, cost, levy, rest):
    fields, _ids = _stack([_cost(z=z), _levy(b=b)])
    assert len(fields) == 3
    assert [f[_C_AMOUNT] for f in fields] == [cost, levy, rest]
    assert [(f[_C_KONTO], f[_C_GEGENKONTO]) for f in fields] == [('6805', '1810'), ('2100', '4640'), ('2100', '1810')]


def test_the_third_row_is_the_private_account_against_the_payment_account_with_the_data_of_the_expense():
    csv_bytes, _ids = _export([_cost(), _levy()])
    raw = [line.split(';') for line in _lines(csv_bytes)]
    cost, levy, third = (_fields(line) for line in _lines(csv_bytes))
    assert (third[_C_KONTO], third[_C_GEGENKONTO]) == (levy[_C_KONTO], cost[_C_GEGENKONTO]) == ('2100', '1810')
    assert third[_C_SH] == cost[_C_SH]
    assert third[_C_BU] == '0' and cost[_C_BU] == '401' and levy[_C_BU] == '101'
    assert third[_C_BELEG] == cost[_C_BELEG] == 'B1'
    assert third[_C_TEXT] == cost[_C_TEXT] == 'Zahlung B1'
    assert third[_C_RATE] == '' and levy[_C_RATE] == '19,00'
    assert [raw[2][i] for i in range(124) if i not in (0, 6, 8)] == [raw[0][i] for i in range(124) if i not in (0, 6, 8)]


def test_every_booking_id_is_returned_once_for_the_three_rows():
    _fields_, ids = _stack([_cost(number=11), _levy(number=12)])
    assert ids == [11, 12]


def test_without_a_private_share_or_with_an_empty_one_the_stack_has_two_full_rows_and_is_the_same_byte_for_byte():
    rows = [_cost(), _levy()]
    default, ids = _export(rows, share=None)
    empty, ids_empty = _export(rows, share={})
    assert default.split(b'\r\n')[1:] == empty.split(b'\r\n')[1:]
    assert ids == ids_empty == [1, 2]
    fields = [_fields(line) for line in _lines(default)]
    assert [f[_C_AMOUNT] for f in fields] == ['40,37', '20,18']


def _three_sets():
    return [_cost(), _levy(), _row(3, PLAIN, BANK, -5.0, 'purpose_first', doc='B1', group='G1')]


@pytest.mark.parametrize('case, rows, share', [
    ('Anteil 30', [_cost(), _levy()], {COST: 30}),
    ('ohne Gruppe', [_cost(group=None), _levy(group=None)], SHARE),
    ('drei Sätze', _three_sets(), SHARE),
    ('anderer Tag', [_cost(), _levy(date='2026-03-11')], SHARE),
    ('andere Beleg-Nr.', [_cost(), _levy(doc='B2')], SHARE),
    ('Aufwand liquid_first', [_cost(form='liquid_first'), _levy()], SHARE),
    ('Wertabgabe purpose_first', [_cost(), _levy(form='purpose_first')], SHARE),
    ('Gegenkonto kein Zahlungskonto', [_cost(counter_coa_id=WRONG_LEVY), _levy()], SHARE),
    ('B nicht die Hälfte', [_cost(z=40.00), _levy(b=20.02)], SHARE),
    ('2100 an 4400', [_cost(), _levy(counter_coa_id=WRONG_LEVY)], SHARE),
    ('1800 an 4640', [_cost(), _levy(coa_id=WRONG_PRIVATE)], SHARE),
    ('Bruchteil eines Cents', [_cost(z=40.375), _levy(b=20.19)], SHARE),
    ('Aufwand positiv', [_cost(z=-40.00), _levy(b=20.00)], SHARE),
    ('Rest bliebe leer', [_cost(z=0.01), _levy(b=0.01)], SHARE),
])
def test_any_other_shape_stays_unsplit_and_is_counted(case, rows, share):
    unsplit = []
    csv_bytes, ids = _export(rows, share=share, unsplit=unsplit)
    fields = [_fields(line) for line in _lines(csv_bytes)]
    assert len(fields) == len(rows), case
    assert ids == [row[0] for row in rows], case
    assert [f[_C_AMOUNT] for f in fields] == [_comma(abs(row[11])) for row in rows], case
    assert unsplit == [1], case


@pytest.mark.parametrize('sizes, lines', [({'G1': 2}, 3), ({'G1': 3}, 2), ({}, 2), (None, 3)])
def test_a_group_with_a_third_row_outside_the_stack_stays_unsplit(sizes, lines):
    """``source_group_sizes`` nennt die Sätze der Gruppe im ganzen Bestand: Nur mit genau zwei wird aufgeteilt; ohne die Angabe zählt der Stapel."""
    unsplit = []
    rows, ids = _stack([_cost(), _levy()], unsplit=unsplit, source_group_sizes=sizes)
    assert len(rows) == lines and ids == [1, 2]
    assert unsplit == ([] if lines == 3 else [1])


def test_the_group_is_read_without_its_margin():
    rows, _ids = _stack([_cost(group=' G1'), _levy(group='G1 ')], source_group_sizes={'G1': 2})
    assert len(rows) == 3


@pytest.mark.parametrize('length, lines', [(22, 2), (23, 3)])
def test_short_rows_do_not_fail_and_are_split_only_with_a_stored_form(length, lines):
    """Zeilen ohne die Spalte der Form (22 Spalten) bleiben ungeteilt; fehlt nur die Spalte des Schlüssels (23), trägt die Zeile ihre Form."""
    unsplit = []
    rows, ids = _stack([_cost()[:length], _levy()[:length]], unsplit=unsplit)
    assert len(rows) == lines and ids == [1, 2] and unsplit == ([1] if lines == 2 else [])


def test_a_split_group_leaves_private_unsplit_empty():
    unsplit = []
    _export([_cost(), _levy()], unsplit=unsplit)
    assert unsplit == []


def test_a_levy_before_the_expense_still_gets_the_third_row_after_both():
    fields, ids = _stack([_levy(number=2), _cost(number=1)])
    assert [(f[_C_KONTO], f[_C_GEGENKONTO], f[_C_AMOUNT]) for f in fields] == [
        ('2100', '4640', '10,09'), ('6805', '1810', '20,19'), ('2100', '1810', '20,18')]
    assert ids == [2, 1]


def test_two_groups_in_one_stack_are_split_independently_and_a_row_between_stays_untouched():
    rows = [_cost(1, z=40.37, group='G1', doc='B1'), _levy(2, b=20.18, group='G1', doc='B1'),
            _row(3, PLAIN, BANK, -12.34, 'purpose_first', doc='B3'),
            _cost(4, z=40.00, group='G2', doc='B4'), _levy(5, b=20.00, group='G2', doc='B4')]
    unsplit = []
    fields, ids = _stack(rows, unsplit=unsplit)
    assert [(f[_C_BELEG], f[_C_KONTO], f[_C_GEGENKONTO], f[_C_AMOUNT]) for f in fields] == [
        ('B1', '6805', '1810', '20,19'), ('B1', '2100', '4640', '10,09'), ('B1', '2100', '1810', '20,18'),
        ('B3', '6815', '1810', '12,34'),
        ('B4', '6805', '1810', '20,00'), ('B4', '2100', '4640', '10,00'), ('B4', '2100', '1810', '20,00')]
    assert ids == [1, 2, 3, 4, 5] and unsplit == []


# ── B: über den Handler ───────────────────────────────────────────────────────

@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    userctx.set_user('anna')
    return build_world(tmp_db)


def _book_payment(db, percent, z=-40.37, b=20.18):
    """Aufwand 6805 an 1800 und Wertabgabe 2100 an 4640 als Gruppe der Quelle; 6805 trägt ``percent`` Privatanteil."""
    cost_coa, bank_coa = db.get_coa_id_by_account_number(6805), db.get_coa_id_by_account_number(1800)
    private_coa, levy_coa = db.get_coa_id_by_account_number(2100), db.get_coa_id_by_account_number(4640)
    assert None not in (cost_coa, bank_coa, private_coa, levy_coa)
    cost = db.insert_booking(DAY, z, coa_id=cost_coa, counter_coa_id=bank_coa, tax_rate=0.19, text='Zahlung',
                             document_number='P-1', entry_form='purpose_first')
    levy = db.insert_booking(DAY, b, coa_id=private_coa, counter_coa_id=levy_coa, tax_rate=0.19, text='Wertabgabe',
                             document_number='P-1', entry_form='transfer')
    execute(db, 'UPDATE Bookings SET SourceGroup = ? WHERE ID IN (?, ?)', ('G1', cost, levy))
    execute(db, 'UPDATE Bookings SET DatevKey = 401 WHERE ID = ?', (cost,))
    execute(db, 'UPDATE Bookings SET DatevKey = 101 WHERE ID = ?', (levy,))
    execute(db, 'UPDATE ChartOfAccounts SET PrivateSharePercent = ? WHERE ID = ?', (percent, cost_coa))
    return cost, levy


def test_the_handler_leaves_a_group_unsplit_that_has_a_third_row_in_another_year(world):
    db = world.db
    _book_payment(db, 50)
    other = db.insert_booking('2025-12-30', -1.00, coa_id=db.get_coa_id_by_account_number(6815), counter_coa_id=db.get_coa_id_by_account_number(1800),
                              text='Nachtrag', document_number='P-1', entry_form='purpose_first')
    execute(db, 'UPDATE Bookings SET SourceGroup = ? WHERE ID = ?', ('G1', other))
    assert db.get_source_group_sizes('2026-01-01', '2026-12-31') == {'G1': 3}
    result, lines = _handler_lines(db)
    assert len(lines) == 2 and result.hint == handlers.DATEV_UNSPLIT_HINT_ONE


def _handler_lines(db):
    result = confirmed_export(db, '2026-01-01', '2026-12-31')
    assert isinstance(result[0], bytes), result
    return result[0], [_fields(line) for line in _lines(result[0])]


def test_the_handler_exports_three_rows_and_leaves_the_stock_as_it_is(world):
    db = world.db
    cost, levy = _book_payment(db, 50)
    before = query(db, 'SELECT ID, Amount FROM Bookings ORDER BY ID')

    stack, fields = _handler_lines(db)

    assert [(f[_C_KONTO], f[_C_GEGENKONTO], f[_C_AMOUNT]) for f in fields] == [
        ('6805', '1800', '20,19'), ('2100', '4640', '10,09'), ('2100', '1800', '20,18')]
    assert sorted(row[0] for row in query(db, 'SELECT Booking_ID FROM BookingExports')) == sorted([cost, levy])
    assert len(query(db, 'SELECT Booking_ID FROM BookingExports')) == 2
    assert query(db, 'SELECT ID, Amount FROM Bookings ORDER BY ID') == before
    assert stack.hint == ''


def test_the_handler_leaves_a_payment_with_another_share_unsplit_and_names_it_in_the_hint(world):
    db = world.db
    _book_payment(db, 30)

    stack, fields = _handler_lines(db)

    assert [f[_C_AMOUNT] for f in fields] == ['40,37', '20,18']
    assert stack.hint == handlers.DATEV_UNSPLIT_HINT_ONE
    assert len(query(db, 'SELECT Booking_ID FROM BookingExports')) == 2


def test_only_whole_percents_from_1_to_100_count_as_a_private_share(world):
    db = world.db
    ids = [db.get_coa_id_by_account_number(n) for n in (6805, 6815, 6222, 4300, 4400, 4640, 2100)]
    assert None not in ids
    values = [0, None, 150, -5, 'abc', 1, 100]
    with closing(sqlite3.connect(db.db_name)) as con:
        for coa_id, value in zip(ids, values):
            con.execute('UPDATE ChartOfAccounts SET PrivateSharePercent = ? WHERE ID = ?', (value, coa_id))
        con.commit()
    shares = db.get_private_share_percents()
    for coa_id in ids[:5]:
        assert coa_id not in shares
    assert (shares[ids[5]], shares[ids[6]]) == (1, 100)
    assert all(isinstance(v, int) and 1 <= v <= 100 for v in shares.values())


# ── C: Schreibweise ───────────────────────────────────────────────────────────

def test_an_ordinary_row_writes_the_empty_fields_with_and_without_quotes():
    csv_bytes, _ids = _export([_row(1, PLAIN, BANK, -12.34, 'purpose_first', doc='B1')], share=None)
    raw = _lines(csv_bytes)[0].split(';')
    assert len(raw) == 124
    for i in (16, 17, 42, 43, 46, 98, 103, 107, 110, 121):
        assert raw[i] == '', i
    for i in (90, 116, 117):
        assert raw[i] == '""', i
    assert raw[100] == '0' and raw[105] == '' and raw[113] == '0'


def test_the_header_row_carries_the_format_number_510():
    csv_bytes, _ids = _export([_cost(), _levy()])
    assert csv_bytes.decode('cp1252').split('\r\n')[0].split(';')[1] == '510'
