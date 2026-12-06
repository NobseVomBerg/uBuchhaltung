# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Mehrere Spannen der EÜR in einem Lesen (``Database.get_euer_data_spans``, ``db/reporting.py``).

* Für jede Spanne ist das Ergebnis genau das von ``get_euer_data(von, bis, account_ids)`` – ohne Kontofilter, mit einem Konto und mit
  allen Konten als Liste –, auf einem Bestand mit allen Arten von Sätzen (Kinder unter Bankbewegungen zweier Konten mit und ohne Steuer,
  eigenständige Sätze auf Kasse und 1460, Umbuchungen vom Wartekonto, AfA und Restbuchwert, Privatentnahme, Spiegel zwischen eigenen
  Konten) über zwei Jahre und auf dem Demobestand.
* Monate, ganze Jahre, ein Teilmonat, ein Jahreswechsel, ein einzelner Tag, leere und verkehrte Spannen, sich überschneidende Spannen
  und dieselbe Spanne zweimal.
* Ein Datum mit angehängter Uhrzeit verhält sich in beiden Wegen gleich.
* Eine Spanne außerhalb des gelesenen Zeitraums ist ein ``ValueError``; die Datenbank bleibt Zeile für Zeile dieselbe; keine Spannen
  geben ``[]``; die Reihenfolge der Ergebnisse ist die der Spannen.

Alle Namen, Nummern und Beträge sind erfunden.
"""
import calendar
import sqlite3
from contextlib import closing
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import pytest

import auth
from demo import seed as demo_seed
import userctx
from db import Database
from server.handlers import handle_add_transaction
from tests.entry_form_helpers import bank_account, cash_account_id, coa, execute

DATE_FROM, DATE_TO = '2025-01-01', '2026-12-31'
DEMO_TODAY = date(2026, 11, 3)              # ein fester Tag, nie die Uhr


def month(year, number):
    return f'{year}-{number:02d}-01', f'{year}-{number:02d}-{calendar.monthrange(year, number)[1]:02d}'


MONTHS = [month(year, number) for year in (2025, 2026) for number in range(1, 13)]
SPANS = MONTHS + [
    ('2025-01-01', '2025-12-31'), ('2026-01-01', '2026-12-31'), (DATE_FROM, DATE_TO),      # ganze Jahre
    ('2025-03-10', '2025-03-20'),                                                          # ein Teilmonat
    ('2025-12-15', '2026-01-15'),                                                          # über den Jahreswechsel
    ('2025-03-31', '2025-03-31'), ('2026-01-01', '2026-01-01'), ('2026-12-31', '2026-12-31'),   # einzelne Tage
    ('2026-07-04', '2026-07-04'), ('2025-02-11', '2025-02-11'),                            # leer: kein Satz in der Spanne
    ('2026-05-10', '2026-05-01'),                                                          # verkehrt: von nach bis
    ('2025-03-01', '2025-06-30'), ('2025-05-01', '2025-09-30'),                            # überschneiden sich
    ('2026-02-01', '2026-02-28'), ('2026-02-01', '2026-02-28'),                            # dieselbe Spanne zweimal
]


def dump(db):
    with closing(sqlite3.connect(db.db_name)) as conn:
        return list(conn.iterdump())


# ── ein Bestand mit allen Arten von Sätzen ──────────────────────────────────────────────────────────────────────────

def _tax(gross, rate):
    return (Decimal(gross) * rate / (100 + rate)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def mask(db, account, number, gross, day, rate=None):
    """Eine Bankbewegung (oder Kassenbewegung) über die Buchungsmaske mit ihrem Buchungssatz, auf Wunsch mit Steuer."""
    form = {'transaction_id': ['0'], 'date': [day], 'amount': [gross], 'currency': ['EUR'], 'account': [str(account)],
            'coa_id': [str(coa(db, number))]}
    if rate:
        form.update({'tax_rate': [str(rate)], 'tax_amount': [str(_tax(gross, rate))]})
    assert handle_add_transaction(db, form)[0] == 303


def standalone(db, number, counter, amount, day, account_id=None, rate=None):
    """Ein eigenständiger Buchungssatz ohne Bankbewegung, wie ihn die WISO-Importe anlegen."""
    return db.insert_booking(day, Decimal(amount), account_id=account_id, coa_id=coa(db, number), counter_coa_id=coa(db, counter),
                             tax_rate=None if rate is None else rate / 100,
                             tax_amount=None if rate is None else _tax(amount, rate), booking_type='entry')


def build(db):
    """Zwei Jahre mit allen Arten von Sätzen; liefert die Konten-IDs ``(Giro, Tagesgeld, Kasse)``."""
    giro, tages, kasse = bank_account(db, 'Giro-Eins', 1800), bank_account(db, 'Tages-Zwei', 1810), cash_account_id(db)
    for coa_number in (4300, 4400, 6815, 2100, 6220, 6222, 6895, 520, 1460, 1600):
        assert coa(db, coa_number) is not None, coa_number
    for year in (2025, 2026):
        for number in range(1, 13):
            day = f'{year}-{number:02d}'
            step = number + (year - 2025) * 3
            mask(db, giro, 4400, f'{100 + step * 17}.00', f'{day}-10', 19)               # Kinder mit 19 %
            mask(db, tages, 4300, f'{60 + step * 5}.00', f'{day}-12', 7)                 # Kinder mit 7 %
            mask(db, giro, 6815, f'-{40 + step * 3}.50', f'{day}-14', 19)
            mask(db, tages, 6815, f'-{20 + step}.00', f'{day}-15', 7)
            mask(db, giro, 6815, f'-{10 + step}.00', f'{day}-16')                        # ohne Steuer
            if number % 3 == 0:
                mask(db, kasse, 6815, f'-{5 + step}.00', f'{day}-18', 19)                # Kind unter einer Kassenbewegung
                standalone(db, 6815, 1600, f'-{7 + step}.00', f'{day}-19', rate=19)      # eigenständig auf der Kasse
                standalone(db, 6815, 1460, f'-{9 + step}.00', f'{day}-20', rate=19)      # eigenständig auf 1460
            if number % 4 == 0:
                standalone(db, 4400, 1460, f'{50 + step}.00', f'{day}-21')               # Umbuchung Wartekonto → Erlöskonto
                mask(db, giro, 2100, f'-{30 + step}.00', f'{day}-22')                    # Privatentnahme
            if number % 6 == 0:
                mask(db, giro, 1810, '-100.00', f'{day}-23')                             # Spiegel zwischen eigenen Konten
                mask(db, tages, 1800, '100.00', f'{day}-24')
        standalone(db, 6220, 520, '600.00', f'{year}-12-31')                              # AfA
        standalone(db, 6895, 520, '1200.00', f'{year}-06-30')                             # Restbuchwert
    for day in ('2025-03-31', '2025-04-01', '2025-12-31', '2026-01-01', '2026-02-28', '2026-03-31'):
        mask(db, giro, 4400, '23.80', day, 19)                                          # Spannengrenzen
        standalone(db, 6815, 1600, '-3.00', day)
    mask(db, giro, 4400, '11.00', '2024-12-31')                                         # vor und nach dem gelesenen Zeitraum
    mask(db, giro, 4400, '13.00', '2027-01-01')
    return giro, tages, kasse


@pytest.fixture(scope='module')
def stock(tmp_path_factory):
    """Der Bestand, einmal gebaut; die Datenwurzel liegt unter ``tmp_path_factory`` (nichts davon landet im echten data/).
    Tests ändern ihn nicht – wer ändern will, baut sich mit ``build`` einen eigenen."""
    root = tmp_path_factory.mktemp('euer_spans')
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(userctx, 'DATA_ROOT', str(root / 'data'))
        patch.setattr(auth, 'AUTH_DB', str(root / 'data' / 'auth.db'))
        userctx._mode_cache.clear()
        db = Database(str(root / 'stock.db'))
        accounts = build(db)
    userctx._mode_cache.clear()
    return db, accounts


@pytest.fixture(scope='module')
def demo_db(tmp_path_factory):
    """Der Demobestand, einmal geladen (Profil ``test``, fester Stichtag – wie in ``tests/test_bwa.py``)."""
    root = tmp_path_factory.mktemp('euer_spans_demo')
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(userctx, 'DATA_ROOT', str(root / 'data'))
        patch.setattr(auth, 'AUTH_DB', str(root / 'data' / 'auth.db'))
        userctx._mode_cache.clear()
        db = Database(str(root / 'demo.db'))
        db.load_test_seed_data(include_invoices=False, include_dated=False)
        demo_seed.load_demo_scenario(db, today=DEMO_TODAY, profile='test')
    userctx._mode_cache.clear()
    return db


def filters(accounts):
    """Kontofilter: keiner, ein Konto, alle Konten als Liste."""
    return {'ohne-Filter': None, 'ein-Konto': [accounts[0]], 'alle-Konten': list(accounts)}


FILTER_IDS = ['ohne-Filter', 'ein-Konto', 'alle-Konten']


def single_runs(db, spans, account_ids):
    return [db.get_euer_data(first, last, account_ids) for first, last in spans]


# ── gleich wie ``get_euer_data`` ────────────────────────────────────────────────────────────────────────────────────

def test_the_stock_has_something_in_most_spans_and_all_kinds_of_accounts(stock):
    db, accounts = stock
    rows = db.get_euer_data(DATE_FROM, DATE_TO)
    numbers = {number for number, _name, _total in rows}

    assert {4300, 4400, 6815, 6220, 6895, 2100} <= numbers
    assert sum(1 for first, last in MONTHS if db.get_euer_data(first, last)) == 24
    assert db.get_euer_data(DATE_FROM, DATE_TO, [accounts[0]]) != rows != db.get_euer_data(DATE_FROM, DATE_TO, [accounts[1]])


@pytest.mark.parametrize('which', FILTER_IDS)
def test_every_span_gives_what_get_euer_data_gives(stock, which):
    db, accounts = stock
    account_ids = filters(accounts)[which]

    result = db.get_euer_data_spans(DATE_FROM, DATE_TO, SPANS, account_ids)

    assert len(result) == len(SPANS)
    for span, rows, expected in zip(SPANS, result, single_runs(db, SPANS, account_ids)):
        assert rows == expected, span


@pytest.mark.parametrize('which', FILTER_IDS)
@pytest.mark.parametrize('span', SPANS[:: 3] + SPANS[-9:], ids=lambda span: f'{span[0]}..{span[1]}')
def test_one_span_alone_gives_what_get_euer_data_gives(stock, span, which):
    db, accounts = stock
    account_ids = filters(accounts)[which]

    assert db.get_euer_data_spans(DATE_FROM, DATE_TO, [span], account_ids) == [db.get_euer_data(*span, account_ids)]


def test_the_spans_differ_from_each_other_and_the_empty_ones_are_empty(stock):
    db, _accounts = stock
    result = db.get_euer_data_spans(DATE_FROM, DATE_TO, SPANS)
    named = dict(zip(SPANS, result))

    assert len({repr(rows) for rows in result}) > 20                       # nicht alle gleich
    for empty in (('2026-07-04', '2026-07-04'), ('2025-02-11', '2025-02-11'), ('2026-05-10', '2026-05-01')):
        assert named[empty] == [], empty
    assert named[('2025-03-31', '2025-03-31')] != [] and named[('2026-01-01', '2026-01-01')] != []


@pytest.mark.parametrize('window', [('2025-01-01', '2026-12-31'), ('2024-01-01', '2027-12-31'), ('2025-03-01', '2025-03-31')],
                         ids=['zwei-Jahre', 'weiter-als-die-Spannen', 'genau-die-Spanne'])
def test_the_window_does_not_change_what_a_span_gives(stock, window):
    db, _accounts = stock
    spans = [span for span in SPANS if window[0] <= span[0] and span[1] <= window[1]]

    assert db.get_euer_data_spans(*window, spans) == single_runs(db, spans, None)


def test_the_same_span_twice_and_overlapping_spans_each_give_their_own_rows(stock):
    db, _accounts = stock
    spans = [('2026-02-01', '2026-02-28'), ('2026-02-01', '2026-02-28'), ('2025-03-01', '2025-06-30'), ('2025-05-01', '2025-09-30')]

    first, again, early, late = db.get_euer_data_spans(DATE_FROM, DATE_TO, spans)

    assert first == again == db.get_euer_data(*spans[0]) and first is not again
    assert early == db.get_euer_data(*spans[2]) and late == db.get_euer_data(*spans[3]) and early != late


@pytest.mark.parametrize('which', FILTER_IDS)
def test_the_demo_stock_gives_the_same_in_every_span(demo_db, which):
    accounts = [row[0] for row in demo_db.fetch_accounts()]
    with_rows = [account for account in accounts if demo_db.get_euer_data(DATE_FROM, DATE_TO, [account])]
    assert with_rows
    account_ids = {'ohne-Filter': None, 'ein-Konto': [with_rows[0]], 'alle-Konten': accounts}[which]   # „ein Konto“: eines mit Zeilen
    spans = [month(year, number) for year in (2025, 2026) for number in range(1, 13)] + [
        ('2025-01-01', '2025-12-31'), ('2026-01-01', '2026-12-31'), ('2025-01-01', '2026-12-31'), ('2025-12-15', '2026-01-15'),
        ('2026-03-10', '2026-03-20'), ('2026-10-31', '2026-10-31'), ('2026-11-03', '2026-11-03')]

    result = demo_db.get_euer_data_spans(DATE_FROM, DATE_TO, spans, account_ids)

    for span, rows, expected in zip(spans, result, single_runs(demo_db, spans, account_ids)):
        assert rows == expected, span
    assert any(rows for rows in result)


# ── ein Datum mit Uhrzeit ───────────────────────────────────────────────────────────────────────────────────────────

def test_a_date_with_a_time_behaves_the_same_in_both_ways(tmp_db):
    """``2026-03-31 10:00`` liegt – als Text verglichen, wie die Abfragen es tun – hinter ``2026-03-31``: in beiden Wegen im selben
    Zeitraum oder in keinem."""
    accounts = build(tmp_db)
    execute(tmp_db, "UPDATE Bookings SET DateBooking = '2026-03-31 10:00' WHERE DateBooking = '2026-03-31'")
    spans = [('2026-03-01', '2026-03-31'), ('2026-03-31', '2026-03-31'), ('2026-04-01', '2026-04-30'), ('2026-03-31', '2026-04-01'),
             ('2026-03-01', '2026-04-30'), (DATE_FROM, DATE_TO)]

    for account_ids in (None, [accounts[0]], list(accounts)):
        result = tmp_db.get_euer_data_spans(DATE_FROM, DATE_TO, spans, account_ids)
        for span, rows, expected in zip(spans, result, single_runs(tmp_db, spans, account_ids)):
            assert rows == expected, (span, account_ids)


# ── verweigern, nichts schreiben, Reihenfolge ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('span', [('2024-12-31', '2025-01-31'), ('2024-01-01', '2024-12-31'), ('2026-12-01', '2027-01-01'),
                                  ('2027-01-01', '2027-01-31'), ('2024-12-31', '2027-01-01')],
                         ids=['vor-dem-Beginn-ragend', 'ganz-davor', 'nach-dem-Ende-ragend', 'ganz-danach', 'beides'])
def test_a_span_outside_the_window_is_refused_and_nothing_is_written(tmp_db, span):
    build(tmp_db)
    before = dump(tmp_db)

    with pytest.raises(ValueError):
        tmp_db.get_euer_data_spans(DATE_FROM, DATE_TO, [('2025-02-01', '2025-02-28'), span])
    with pytest.raises(ValueError):
        tmp_db.get_euer_data_spans(DATE_FROM, DATE_TO, [span])

    assert dump(tmp_db) == before


def test_a_span_on_the_edge_of_the_window_is_read(stock):
    db, _accounts = stock

    assert db.get_euer_data_spans(DATE_FROM, DATE_TO, [(DATE_FROM, DATE_FROM), (DATE_TO, DATE_TO)]) == [
        db.get_euer_data(DATE_FROM, DATE_FROM), db.get_euer_data(DATE_TO, DATE_TO)]


def test_no_spans_give_an_empty_list(stock):
    db, accounts = stock

    assert db.get_euer_data_spans(DATE_FROM, DATE_TO, []) == []
    assert db.get_euer_data_spans(DATE_FROM, DATE_TO, [], [accounts[0]]) == []
    assert db.get_euer_data_spans(DATE_FROM, DATE_TO, iter(())) == []


def test_the_read_changes_nothing(tmp_db):
    accounts = build(tmp_db)
    before = dump(tmp_db)

    for account_ids in (None, [accounts[0]], list(accounts)):
        tmp_db.get_euer_data_spans(DATE_FROM, DATE_TO, SPANS, account_ids)
    tmp_db.get_euer_data_spans(DATE_FROM, DATE_TO, [])

    assert dump(tmp_db) == before


def test_the_results_come_in_the_order_of_the_spans(stock):
    db, _accounts = stock
    forward = db.get_euer_data_spans(DATE_FROM, DATE_TO, MONTHS)
    backward = db.get_euer_data_spans(DATE_FROM, DATE_TO, MONTHS[::-1])
    shuffled_spans = MONTHS[5:] + MONTHS[:5]

    assert backward == forward[::-1]
    assert db.get_euer_data_spans(DATE_FROM, DATE_TO, shuffled_spans) == forward[5:] + forward[:5]
    assert forward[0] != forward[1]


def test_the_spans_may_be_any_iterable_of_pairs(stock):
    db, _accounts = stock
    wanted = db.get_euer_data_spans(DATE_FROM, DATE_TO, MONTHS[:3])

    assert db.get_euer_data_spans(DATE_FROM, DATE_TO, [list(span) for span in MONTHS[:3]]) == wanted
    assert db.get_euer_data_spans(DATE_FROM, DATE_TO, iter(MONTHS[:3])) == wanted
    assert db.get_euer_data_spans(DATE_FROM, DATE_TO, tuple(MONTHS[:3])) == wanted
