# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Tests: Der DATEV-Stapel teilt eine Zahlung auf einem Konto mit Privatanteil nicht auf (``export_to_datev``, ``export/datev.py``).

* **Zwei Sätze, zwei Zeilen:** Eine Gruppe der Quelle (``SourceGroup``) aus „Aufwand an Zahlungskonto“ über die ganze Zahlung Z auf einem
  Konto mit Privatanteil und „Privatkonto an Wertabgabe“ über die Hälfte steht mit den Beträgen des Bestands im Stapel – Z und die Hälfte,
  ohne dritte Zeile –, bei 50 %, 30 % und 0 % Privatanteil gleich.
* **Handler:** Beide IDs stehen je einmal in ``BookingExports``; der Bestand bleibt, wie er ist; die Meldung des Exports (``DatevStack.hint``)
  nennt keine ungeteilten Sätze.

Alle Werte (Beträge, Belegnummern, Konten) sind erfunden.
"""
import csv as _csv

import pytest

import server.handlers as handlers
import userctx
from export import datev
from tests.datev_helpers import confirmed_export
from tests.entry_form_helpers import execute, query
from tests.invoice_world import build_world

_C_AMOUNT, _C_SH, _C_KONTO, _C_GEGENKONTO, _C_BU, _C_BELEG, _C_TEXT, _C_RATE = 0, 1, 6, 7, 8, 10, 13, 40

#: COA-ID → Kontonummer der synthetischen Zeilen
COST, BANK, PRIVATE, LEVY, PLAIN = range(1, 6)
NUMBERS = {COST: 6805, BANK: 1810, PRIVATE: 2100, LEVY: 4640, PLAIN: 6815}
LIQUID = [BANK]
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


def _export(rows, **kwargs):
    """``(csv_bytes, exported_ids)``."""
    return datev.export_to_datev(rows, NUMBERS, '2026-03-01', '2026-03-31', liquid_coa_ids=LIQUID, **kwargs)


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


# ── A: export_to_datev direkt ─────────────────────────────────────────────────

@pytest.mark.parametrize('z, b, cost, levy', [
    (40.37, 20.18, '40,37', '20,18'),
    (40.37, 20.19, '40,37', '20,19'),
    (40.00, 20.00, '40,00', '20,00'),
    (0.02, 0.01, '0,02', '0,01'),
])
def test_a_payment_with_a_private_share_is_two_rows_with_the_amounts_of_the_stock(z, b, cost, levy):
    fields, _ids = _stack([_cost(z=z), _levy(b=b)])
    assert [f[_C_AMOUNT] for f in fields] == [cost, levy]
    assert [(f[_C_KONTO], f[_C_GEGENKONTO]) for f in fields] == [('6805', '1810'), ('2100', '4640')]


def test_each_row_keeps_its_key_its_rate_and_its_text():
    cost, levy = _stack([_cost(), _levy()])[0]
    assert (cost[_C_BU], levy[_C_BU]) == ('401', '101')
    assert (cost[_C_RATE], levy[_C_RATE]) == ('', '19,00')
    assert (cost[_C_BELEG], levy[_C_BELEG]) == ('B1', 'B1')
    assert cost[_C_TEXT] == levy[_C_TEXT] == 'Zahlung B1'


def test_every_booking_id_is_returned_once():
    _fields_, ids = _stack([_cost(number=11), _levy(number=12)])
    assert ids == [11, 12]


def test_two_groups_and_a_row_between_stand_as_the_stock_has_them():
    rows = [_cost(1, z=40.37, group='G1', doc='B1'), _levy(2, b=20.18, group='G1', doc='B1'),
            _row(3, PLAIN, BANK, -12.34, 'purpose_first', doc='B3'),
            _cost(4, z=40.00, group='G2', doc='B4'), _levy(5, b=20.00, group='G2', doc='B4')]
    fields, ids = _stack(rows)
    assert [(f[_C_BELEG], f[_C_KONTO], f[_C_GEGENKONTO], f[_C_AMOUNT]) for f in fields] == [
        ('B1', '6805', '1810', '40,37'), ('B1', '2100', '4640', '20,18'),
        ('B3', '6815', '1810', '12,34'),
        ('B4', '6805', '1810', '40,00'), ('B4', '2100', '4640', '20,00')]
    assert ids == [1, 2, 3, 4, 5]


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
    cost = db.insert_booking(DAY, z, coa_id=cost_coa, counter_coa_id=bank_coa, tax_rate=0.19, tax_amount=-6.45, text='Zahlung',
                             document_number='P-1', entry_form='purpose_first')
    levy = db.insert_booking(DAY, b, coa_id=private_coa, counter_coa_id=levy_coa, tax_rate=0.19, tax_amount=3.22, text='Wertabgabe',
                             document_number='P-1', entry_form='transfer')
    execute(db, 'UPDATE Bookings SET SourceGroup = ? WHERE ID IN (?, ?)', ('G1', cost, levy))
    execute(db, 'UPDATE Bookings SET DatevKey = 401 WHERE ID = ?', (cost,))
    execute(db, 'UPDATE Bookings SET DatevKey = 101 WHERE ID = ?', (levy,))
    execute(db, 'UPDATE ChartOfAccounts SET PrivateSharePercent = ? WHERE ID = ?', (percent, cost_coa))
    return cost, levy


def _handler_lines(db):
    result = confirmed_export(db, '2026-01-01', '2026-12-31')
    assert isinstance(result[0], bytes), result
    return result[0], [_fields(line) for line in _lines(result[0])]


@pytest.mark.parametrize('percent', [50, 30, 0])
def test_the_handler_exports_two_rows_with_the_amounts_of_the_stock_and_no_hint(world, percent):
    db = world.db
    cost, levy = _book_payment(db, percent)
    before = query(db, 'SELECT ID, Amount FROM Bookings ORDER BY ID')

    stack, fields = _handler_lines(db)

    assert [(f[_C_KONTO], f[_C_GEGENKONTO], f[_C_AMOUNT]) for f in fields] == [('6805', '1800', '40,37'), ('2100', '4640', '20,18')]
    assert sorted(row[0] for row in query(db, 'SELECT Booking_ID FROM BookingExports')) == sorted([cost, levy])
    assert query(db, 'SELECT ID, Amount FROM Bookings ORDER BY ID') == before
    assert stack.hint == ''
    assert 'Privatanteil' not in stack.hint and not hasattr(handlers, 'DATEV_UNSPLIT_HINT')


def test_a_group_with_a_third_row_in_another_year_is_no_different(world):
    db = world.db
    _book_payment(db, 50)
    other = db.insert_booking('2025-12-30', -1.00, coa_id=db.get_coa_id_by_account_number(6815), counter_coa_id=db.get_coa_id_by_account_number(1800),
                              text='Nachtrag', document_number='P-1', entry_form='purpose_first')
    execute(db, 'UPDATE Bookings SET SourceGroup = ? WHERE ID = ?', ('G1', other))
    stack, fields = _handler_lines(db)
    assert [f[_C_AMOUNT] for f in fields] == ['40,37', '20,18'] and stack.hint == ''


# ── C: Schreibweise ───────────────────────────────────────────────────────────

def test_an_ordinary_row_writes_the_empty_fields_with_and_without_quotes():
    csv_bytes, _ids = _export([_row(1, PLAIN, BANK, -12.34, 'purpose_first', doc='B1')])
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
