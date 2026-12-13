# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Jahresbuchung der geringwertigen Wirtschaftsgüter (``db/year_end.py``, Einstellung ``SETTING_GWG_YEAR_END``): „6260 an 0670“ zum 31.12. je abgeschlossenem Jahr (bei einem Überhang im Haben „0670 an 6260“).

* **Ein- und ausgeschaltet:** Ohne die Einstellung schreibt ein Lauf nichts; ausgeschaltet bleiben vorhandene Jahresbuchungen stehen.
* **Betrag und Form:** EIN Satz je Jahr über Soll minus Haben aller übrigen Sätze auf 0670 – netto, wo der Kauf Vorsteuer trägt, brutto ohne Steuer; was von Hand schon ausgebucht ist, zählt mit.
  Die Buchung ist eine Umbuchung (``transfer``) zum 31.12. ohne Bankkonto und ohne Elternsatz; ``YearEndBookings`` nennt sie.
* **Nur abgeschlossene Jahre**, ein zweiter Lauf ändert nichts; ein späterer Kauf, ein gelöschter Kauf, eine Erstattung und eine Änderung von Hand führen die Buchung nach.
  Eine Netto-Erstattung (mehr im Haben als im Soll) wird zur Rücknahme „0670 an 6260“: Der Satz trägt den Betrag positiv, in ``entries`` steht er negativ.
* **Schon exportiert:** Ändert der Lauf eine exportierte Jahresbuchung, wird ``ChangedSinceExport`` 1 (``reexport``), bis ein Export sie wieder führt; ihre Zeile in ``BookingExports`` bleibt.
* **Importe und Abgleich** lassen die Jahresbuchungen, wie sie sind; was der Lauf schreibt, steht nach dem Commit im SQL-Protokoll.
* **Nichts still falsch:** Fehlt ein Konto, lässt sich ein Satz auf 0670 nicht lesen oder trägt einer Steuersatz ohne Steuerbetrag (``tax_unclear``), wird nichts geschrieben und der
  Grund genannt; Konten legt der Lauf nie an.
* **Die Summen- und Saldenliste** zeigt nach dem Lauf keine Jahresbewegung mehr auf 0670; ``gwg_year_end_status`` liest nur.
* **Über HTTP:** ``POST /assets/gwg-year-end`` schaltet ein (und bucht sofort) oder aus, per GET gibt es die Aktion nicht, die Seite ``/assets`` trägt den Kasten, und jede andere schreibende Anfrage führt
  die Buchung nach (nicht nach ``/backup/restore``); ein Fehler des Laufs ändert keine Antwort (``handlers.sync_year_end_bookings``), nur ein Fehler beim Speichern der Einstellung antwortet 500.

Alle Namen, Jahre und Beträge sind erfunden; gerechnet wird immer an einem festen Tag (``today=``).
"""
import datetime
import time
from contextlib import closing

import pytest

import server.handlers as handlers
from db.settings import SETTING_GWG_YEAR_END
from db.year_end import GWG_OFF, GWG_OK, GwgYearEnd, gwg_entry_text
from money import to_minor
from server.pages_assets import PageAssets
from db import Database
from tests.entry_form_helpers import bank_account, coa, execute, query, wiso_database, wiso_row
from tests.http_client import get, post

#: Der Tag, an dem gerechnet wird: abgeschlossen sind die Jahre bis 2024
TODAY = datetime.date(2025, 3, 1)
NET = {2021: 100.0, 2022: 50.0, 2023: 150.0}


def _on(db):
    db.set_setting(SETTING_GWG_YEAR_END, '1')


def _minor(value):
    return to_minor(value)


def _buy(db, date, gross, tax=None, text='Werkzeugkoffer'):
    """Ein Kauf auf 0670 (Ausgabe, ``purpose_first``, Gegenkonto Bank 1800); mit ``tax`` trägt er 19 % Vorsteuer (``gross`` ist der Bruttobetrag)."""
    return db.insert_booking(date, -gross, booking_type='entry', coa_id=coa(db, 670), counter_coa_id=coa(db, 1800), entry_form='purpose_first',
                             tax_rate=0.19 if tax else None, tax_amount=-tax if tax else None, text=text, document_number=f'GWG-{date}-{gross}')


def _refund(db, date, gross):
    return db.insert_booking(date, gross, booking_type='entry', coa_id=coa(db, 670), counter_coa_id=coa(db, 1800), entry_form='purpose_first', text='Erstattung')


def _by_hand(db, date, amount):
    """Von Hand ausgebucht: ein eigener Satz „6260 an 0670“ (Umbuchung, Betrag positiv)."""
    return db.insert_booking(date, amount, booking_type='entry', coa_id=coa(db, 6260), counter_coa_id=coa(db, 670), entry_form='transfer', text='AfA von Hand')


def _year_end(db):
    """Die Jahresbuchungen: ``{Jahr: (ID, Datum, COA_ID, CounterCOA_ID, Betrag, Form, Account_ID, ParentBooking_ID, Typ, Art)}``."""
    rows = query(db, 'SELECT y.Year, b.ID, b.DateBooking, b.COA_ID, b.CounterCOA_ID, b.Amount, b.EntryForm, b.Account_ID, b.ParentBooking_ID, b.BookingType, y.Kind '
                     'FROM YearEndBookings y JOIN Bookings b ON b.ID = y.Booking_ID ORDER BY y.Year')
    return {row[0]: row[1:] for row in rows}


def _count(db, table):
    return query(db, f'SELECT COUNT(*) FROM {table}')[0][0]


def _snapshot(db):
    return query(db, 'SELECT * FROM Bookings ORDER BY ID'), query(db, 'SELECT * FROM YearEndBookings ORDER BY Booking_ID')


@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Werkzeug-Bank', 1800)
    return tmp_db


@pytest.fixture
def on(db):
    _on(db)
    return db


# ── a) Ausgeschaltet ─────────────────────────────────────────────────────────

def test_a_without_the_setting_nothing_is_written_even_with_purchases_on_the_account(db):
    _buy(db, '2021-05-10', 119.0, tax=19.0)
    before = _snapshot(db)

    result = db.sync_gwg_year_end(today=TODAY)

    assert result == GwgYearEnd(GWG_OFF) and result.state == 'off'
    assert _snapshot(db) == before and db.gwg_year_end_enabled() is False


@pytest.mark.parametrize('value', ['0', 'ja', ' 1', '1 ', 'true'])
def test_a_only_the_value_one_turns_it_on(db, value):
    _buy(db, '2021-05-10', 100.0)
    db.set_setting(SETTING_GWG_YEAR_END, value)

    assert db.gwg_year_end_enabled() is False
    assert db.sync_gwg_year_end(today=TODAY).state == 'off' and _year_end(db) == {}


# ── b) Betrag ────────────────────────────────────────────────────────────────

def test_b_a_purchase_with_input_tax_is_booked_net(on):
    _buy(on, '2021-05-10', 119.0, tax=19.0)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'ok' and result.written == 1 and result.removed == 0 and result.reexport == ()
    assert result.entries == ((2021, _minor(100.0)),)
    assert _year_end(on)[2021][4] == _minor(100.0)


def test_b_a_purchase_without_tax_is_booked_in_full(on):
    _buy(on, '2022-02-01', 50.0)

    assert on.sync_gwg_year_end(today=TODAY).entries == ((2022, _minor(50.0)),)


def test_b_two_purchases_of_a_year_make_one_booking_over_the_sum(on):
    _buy(on, '2023-01-15', 119.0, tax=19.0)
    _buy(on, '2023-11-20', 50.0)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.written == 1 and result.entries == ((2023, _minor(NET[2023]),),)
    assert list(_year_end(on)) == [2023] and _count(on, 'YearEndBookings') == 1


def test_b_every_closed_year_gets_its_own_booking(on):
    _buy(on, '2021-05-10', 119.0, tax=19.0)
    _buy(on, '2022-02-01', 50.0)
    _buy(on, '2023-01-15', 150.0)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.written == 3 and result.entries == tuple((year, _minor(amount)) for year, amount in sorted(NET.items()))


# ── c) Form ──────────────────────────────────────────────────────────────────

def test_c_the_booking_is_a_transfer_on_the_31st_of_december_with_the_two_accounts(on):
    _buy(on, '2021-05-10', 119.0, tax=19.0)
    on.sync_gwg_year_end(today=TODAY)

    booking_id, date, coa_id, counter_id, amount, form, account_id, parent_id, booking_type, kind = _year_end(on)[2021]

    assert (date, coa_id, counter_id) == ('2021-12-31', coa(on, 6260), coa(on, 670))
    assert amount == _minor(100.0) and amount > 0
    assert (form, booking_type, kind) == ('transfer', 'entry', 'gwg')
    assert account_id is None and parent_id is None
    assert query(on, 'SELECT DateTax, TaxRate, TaxAmount, Text FROM Bookings WHERE ID = ?', (booking_id,)) == [('2021-12-31', None, None, gwg_entry_text(2021))]
    assert query(on, 'SELECT Kind, Year FROM YearEndBookings WHERE Booking_ID = ?', (booking_id,)) == [('gwg', 2021)]


# ── d) Laufendes Jahr ────────────────────────────────────────────────────────

def test_d_the_current_year_gets_nothing_and_the_next_year_gets_the_booking(on):
    _buy(on, '2024-06-10', 80.0)

    for today in (datetime.date(2024, 1, 1), datetime.date(2024, 6, 11), datetime.date(2024, 12, 31)):
        assert on.sync_gwg_year_end(today=today) == GwgYearEnd('ok') and _year_end(on) == {}
    result = on.sync_gwg_year_end(today=datetime.date(2025, 1, 1))

    assert result.written == 1 and result.entries == ((2024, _minor(80.0)),)


# ── e) Zweiter Lauf ──────────────────────────────────────────────────────────

def test_e_a_second_run_changes_nothing(on):
    _buy(on, '2021-05-10', 119.0, tax=19.0)
    _buy(on, '2022-02-01', 50.0)
    first = on.sync_gwg_year_end(today=TODAY)
    ids, rows, before = {y: v[0] for y, v in _year_end(on).items()}, _count(on, 'Bookings'), _snapshot(on)

    second = on.sync_gwg_year_end(today=TODAY)

    assert first.written == 2 and (second.written, second.removed) == (0, 0) and second.entries == first.entries
    assert {y: v[0] for y, v in _year_end(on).items()} == ids and _count(on, 'Bookings') == rows and _snapshot(on) == before


# ── f) Später Kauf ───────────────────────────────────────────────────────────

def test_f_a_later_purchase_in_an_old_year_adjusts_the_same_booking(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    booking_id = _year_end(on)[2021][0]

    _buy(on, '2021-09-09', 40.0)
    result = on.sync_gwg_year_end(today=TODAY)

    assert result.written == 1 and result.removed == 0 and result.entries == ((2021, _minor(140.0)),)
    assert _year_end(on)[2021][0] == booking_id and _count(on, 'YearEndBookings') == 1


# ── g) Von Hand ausgebucht ───────────────────────────────────────────────────

def test_g_what_was_booked_out_by_hand_is_not_booked_twice(on):
    _buy(on, '2021-05-10', 100.0)
    _by_hand(on, '2021-12-31', 30.0)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.entries == ((2021, _minor(70.0)),) and result.written == 1
    assert _count(on, 'Bookings') == 3                                                        # Kauf, Satz von Hand und die Jahresbuchung über den Rest


def test_g_when_everything_is_booked_out_there_is_no_booking(on):
    _buy(on, '2021-05-10', 100.0)
    by_hand = _by_hand(on, '2021-12-31', 100.0)
    before = _count(on, 'Bookings')

    result = on.sync_gwg_year_end(today=TODAY)

    assert result == GwgYearEnd('ok') and _year_end(on) == {} and _count(on, 'Bookings') == before
    assert query(on, 'SELECT COUNT(*) FROM Bookings WHERE ID = ?', (by_hand,)) == [(1,)]


# ── h) Kauf gelöscht ─────────────────────────────────────────────────────────

def test_h_deleting_the_purchase_deletes_the_booking_and_leaves_no_zero_booking(on):
    purchase = _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    assert len(_year_end(on)) == 1

    on.delete_transaction(purchase)
    result = on.sync_gwg_year_end(today=TODAY)

    assert result.removed == 1 and result.written == 0 and result.entries == ()
    assert _count(on, 'YearEndBookings') == 0 and _count(on, 'Bookings') == 0
    assert query(on, 'SELECT COUNT(*) FROM Bookings WHERE Amount = 0') == [(0,)]


# ── i) Netto-Erstattung ──────────────────────────────────────────────────────

def test_i_a_year_with_a_net_refund_gets_the_reversal_0670_to_6260(on):
    _refund(on, '2022-04-04', 25.0)
    _buy(on, '2021-05-10', 100.0)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'ok' and result.written == 2
    assert result.entries == ((2021, _minor(100.0)), (2022, -_minor(25.0)))
    booked = _year_end(on)
    assert booked[2021][2:4] == (coa(on, 6260), coa(on, 670)) and booked[2021][4] == _minor(100.0)
    assert booked[2022][1] == '2022-12-31' and booked[2022][2:4] == (coa(on, 670), coa(on, 6260))      # Konten getauscht
    assert booked[2022][4] == _minor(25.0)                                                             # im Satz positiv
    assert on.gwg_year_end_status(today=TODAY) == GwgYearEnd(GWG_OK, entries=result.entries)


def test_i_a_reversal_becomes_a_write_off_when_the_year_turns_positive(on):
    refund = _refund(on, '2022-04-04', 25.0)
    on.sync_gwg_year_end(today=TODAY)
    assert _year_end(on)[2022][4] == _minor(25.0) and _year_end(on)[2022][2] == coa(on, 670)
    on.delete_transaction(refund)
    _buy(on, '2022-06-01', 40.0)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.entries == ((2022, _minor(40.0)),) and result.written == 1
    assert _year_end(on)[2022][2:5] == (coa(on, 6260), coa(on, 670), _minor(40.0))


def test_i_a_second_run_leaves_a_reversal_as_it_is(on):
    _refund(on, '2022-04-04', 25.0)
    on.sync_gwg_year_end(today=TODAY)
    before = _snapshot(on)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.written == 0 and result.removed == 0 and result.entries == ((2022, -_minor(25.0)),) and _snapshot(on) == before


def test_i_the_trial_balance_shows_no_movement_on_0670_after_a_reversal(on):
    _refund(on, '2022-04-04', 25.0)
    on.sync_gwg_year_end(today=TODAY)

    asset = _susa_account(on, 2022, 670)
    assert asset is not None and asset.closing == asset.opening == 0


# ── j) Von Hand verändert ────────────────────────────────────────────────────

def test_j_a_booking_changed_by_hand_is_restored_but_keeps_its_text(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    booking_id = _year_end(on)[2021][0]
    execute(on, 'UPDATE Bookings SET Amount = ?, COA_ID = ?, Text = ? WHERE ID = ?', (_minor(7.0), coa(on, 6815), 'Mein eigener Text', booking_id))

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.written == 1 and result.entries == ((2021, _minor(100.0)),)
    year_end = _year_end(on)[2021]
    assert year_end[0] == booking_id and year_end[2] == coa(on, 6260) and year_end[3] == coa(on, 670) and year_end[4] == _minor(100.0)
    assert query(on, 'SELECT Text FROM Bookings WHERE ID = ?', (booking_id,)) == [('Mein eigener Text',)]


def test_j_the_date_and_the_form_are_restored_too(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    booking_id = _year_end(on)[2021][0]
    execute(on, "UPDATE Bookings SET DateBooking = '2021-06-30', EntryForm = 'purpose_first' WHERE ID = ?", (booking_id,))

    assert on.sync_gwg_year_end(today=TODAY).written == 1

    assert _year_end(on)[2021][1] == '2021-12-31' and _year_end(on)[2021][5] == 'transfer'


# ── k) Jahresbuchung gelöscht ────────────────────────────────────────────────

def test_k_a_deleted_booking_takes_its_row_along_and_the_next_run_makes_it_again(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    booking_id = _year_end(on)[2021][0]

    with closing(on._get_connection()) as conn:                                               # die Verbindung der Anwendung schaltet die Fremdschlüssel ein
        conn.execute('DELETE FROM Bookings WHERE ID = ?', (booking_id,))
        conn.commit()
    assert _count(on, 'YearEndBookings') == 0

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.written == 1 and result.entries == ((2021, _minor(100.0)),)
    assert len(_year_end(on)) == 1 and _year_end(on)[2021][4] == _minor(100.0)


# ── l) Konten fehlen ─────────────────────────────────────────────────────────

def test_l_without_the_expense_account_nothing_is_written_and_no_account_is_made(on):
    _buy(on, '2021-05-10', 100.0)
    execute(on, 'DELETE FROM ChartOfAccounts WHERE ID = ?', (coa(on, 6260),))
    accounts, before = _count(on, 'ChartOfAccounts'), _snapshot(on)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'expense_missing' and (result.written, result.removed) == (0, 0)
    assert _snapshot(on) == before and _count(on, 'ChartOfAccounts') == accounts
    assert on.gwg_year_end_status(today=TODAY).state == 'expense_missing'


def test_l_without_the_asset_account_there_is_nothing_to_do(on):
    execute(on, 'DELETE FROM ChartOfAccounts WHERE ID = ?', (coa(on, 670),))
    accounts, before = _count(on, 'ChartOfAccounts'), _snapshot(on)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'no_account' and (result.written, result.removed) == (0, 0)
    assert _snapshot(on) == before and _count(on, 'ChartOfAccounts') == accounts


# ── m) Unlesbares Datum ──────────────────────────────────────────────────────

def test_m_a_booking_with_an_unreadable_date_stops_the_run(on):
    _buy(on, '2021-05-10', 100.0)
    broken = _buy(on, '2022-05-10', 30.0)
    execute(on, "UPDATE Bookings SET DateBooking = 'kein Datum' WHERE ID = ?", (broken,))
    before = _snapshot(on)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'unreadable' and (result.written, result.removed) == (0, 0)
    assert _snapshot(on) == before and _year_end(on) == {}


# ── n) Probe gegen die Summen- und Saldenliste ───────────────────────────────

def _susa_account(db, year, key):
    report = db.get_susa(year, 12)
    return next((account for total in report.groups for account in total.accounts if account.key == key), None)


def test_n_the_trial_balance_shows_no_movement_on_0670_after_the_run_and_the_expense_matches(on):
    _buy(on, '2021-05-10', 119.0, tax=19.0)
    _buy(on, '2022-02-01', 50.0)
    _buy(on, '2023-01-15', 119.0, tax=19.0)
    _buy(on, '2023-11-20', 50.0)
    _by_hand(on, '2022-12-31', 20.0)
    on.sync_gwg_year_end(today=TODAY)
    booked = dict(on.gwg_year_end_status(today=TODAY).entries)
    assert booked == {2021: _minor(100.0), 2022: _minor(30.0), 2023: _minor(150.0)}

    for year in (2021, 2022, 2023, 2024):
        asset = _susa_account(on, year, 670)
        if year == 2024:
            assert asset is None or asset.closing == asset.opening == 0
            continue
        assert asset is not None and asset.closing == asset.opening == 0, year                # die Jahresbewegung auf 0670 ist null

    for year in (2021, 2022, 2023):
        expense = _susa_account(on, year, 6260)
        by_hand = _minor(20.0) if year == 2022 else 0
        assert expense is not None and expense.ytd_soll - expense.ytd_haben == booked[year] + by_hand, year


def test_n_without_the_run_the_trial_balance_still_shows_the_purchases_on_0670(on):
    _buy(on, '2021-05-10', 100.0)

    asset = _susa_account(on, 2021, 670)

    assert asset is not None and asset.closing - asset.opening == _minor(100.0)


# ── o) Stand lesen ───────────────────────────────────────────────────────────

def test_o_the_status_only_reads(on):
    _buy(on, '2021-05-10', 100.0)
    before, rows = _snapshot(on), (_count(on, 'Bookings'), _count(on, 'YearEndBookings'))

    status = on.gwg_year_end_status(today=TODAY)

    assert status.state == 'ok' and status.entries == () and status.written == 0 and status.removed == 0
    assert _snapshot(on) == before and rows == (_count(on, 'Bookings'), _count(on, 'YearEndBookings'))


def test_o_the_status_is_off_without_the_setting_but_names_existing_bookings(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    on.set_setting(SETTING_GWG_YEAR_END, None)
    before = _snapshot(on)

    status = on.gwg_year_end_status(today=TODAY)

    assert status.state == GWG_OFF and status.entries == ((2021, _minor(100.0)),) and status.reexport == ()
    assert _snapshot(on) == before


def test_o_the_status_names_the_bookings_when_it_is_on(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)

    status = on.gwg_year_end_status(today=TODAY)

    assert status == GwgYearEnd(GWG_OK, entries=((2021, _minor(100.0)),))


# ── o2) Steuer unklar ────────────────────────────────────────────────────────

def _rate_without_amount(db, date, gross, rate=0.19, key=None):
    """Ein Kauf auf 0670 mit Steuersatz (oder Steuerschlüssel), aber ohne Steuerbetrag."""
    booking = db.insert_booking(date, -gross, booking_type='entry', coa_id=coa(db, 670), counter_coa_id=coa(db, 1800), entry_form='purpose_first',
                                tax_rate=rate, tax_amount=None, text='Steuer offen', document_number=f'GWG-{date}-{gross}')
    if key is not None:
        execute(db, 'UPDATE Bookings SET TaxRate = NULL, DatevKey = ? WHERE ID = ?', (key, booking))
    return booking


def test_o_a_rate_without_a_tax_amount_stops_the_run_and_writes_nothing(on):
    _rate_without_amount(on, '2021-05-10', 119.0)
    _buy(on, '2022-02-01', 50.0)
    before = _snapshot(on)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result == GwgYearEnd('tax_unclear') and result.state == 'tax_unclear'
    assert _snapshot(on) == before and _count(on, 'YearEndBookings') == 0
    assert on.gwg_year_end_status(today=TODAY).state == 'tax_unclear'


def test_o_the_run_goes_on_once_the_tax_amount_is_there(on):
    booking = _rate_without_amount(on, '2021-05-10', 119.0)
    assert on.sync_gwg_year_end(today=TODAY).state == 'tax_unclear'

    execute(on, 'UPDATE Bookings SET TaxAmount = ? WHERE ID = ?', (-_minor(19.0), booking))
    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'ok' and result.entries == ((2021, _minor(100.0)),)


def test_o_a_rate_in_the_current_year_stops_the_run_too(on):
    _rate_without_amount(on, '2025-02-01', 119.0)                                    # wie ein unlesbarer Satz: jedes Datums
    _buy(on, '2022-02-01', 50.0)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'tax_unclear' and _count(on, 'YearEndBookings') == 0


# ── o3) Schon exportiert ─────────────────────────────────────────────────────

def _export(db, booking):
    """Der Satz steht in einem Buchungsstapel (eine Zeile in ``BookingExports``)."""
    execute(db, "INSERT INTO BookingExports (Booking_ID, ExportedAt) VALUES (?, '2026-08-01 10:00:00')", (booking,))


def _changed(db, booking):
    return query(db, 'SELECT ChangedSinceExport FROM YearEndBookings WHERE Booking_ID = ?', (booking,))[0][0]


def _exports(db, booking):
    return query(db, 'SELECT COUNT(*) FROM BookingExports WHERE Booking_ID = ?', (booking,))[0][0]


def test_o_a_new_booking_is_not_marked_as_changed(on):
    _buy(on, '2021-05-10', 100.0)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.reexport == () and _changed(on, _year_end(on)[2021][0]) == 0


def test_o_an_exported_booking_that_stays_the_same_keeps_its_export(on):
    _buy(on, '2021-05-10', 100.0)
    booking = on.sync_gwg_year_end(today=TODAY) and _year_end(on)[2021][0]
    _export(on, booking)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.written == 0 and result.reexport == () and _exports(on, booking) == 1 and _changed(on, booking) == 0


def test_o_a_changed_exported_booking_keeps_its_export_and_is_named(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    booking = _year_end(on)[2021][0]
    _export(on, booking)
    _buy(on, '2021-09-09', 30.0)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.written == 1 and result.entries == ((2021, _minor(130.0)),) and result.reexport == (2021,)
    assert _exports(on, booking) == 1 and _changed(on, booking) == 1                 # das Merkmal „exportiert“ bleibt, wie es ist
    assert query(on, 'SELECT ExportedAt FROM BookingExports WHERE Booking_ID = ?', (booking,)) == [('2026-08-01 10:00:00',)]
    assert on.gwg_year_end_status(today=TODAY).reexport == (2021,)
    assert on.sync_gwg_year_end(today=TODAY).reexport == (2021,)                    # bleibt genannt, bis ein Export sie wieder führt


def test_o_the_note_goes_when_an_export_carries_the_booking_again(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    booking = _year_end(on)[2021][0]
    _export(on, booking)
    _buy(on, '2021-09-09', 30.0)
    assert on.sync_gwg_year_end(today=TODAY).reexport == (2021,)

    on.mark_datev_export([booking], '2026-09-01')                                    # der nächste Stapel führt die Jahresbuchung wieder

    assert on.sync_gwg_year_end(today=TODAY).reexport == () and on.gwg_year_end_status(today=TODAY).reexport == ()
    assert _changed(on, booking) == 0
    assert query(on, 'SELECT ExportedAt FROM BookingExports WHERE Booking_ID = ?', (booking,)) == [('2026-08-01 10:00:00',)]     # nur der erste Export zählt


def test_o_an_export_of_other_bookings_leaves_the_note(on):
    purchase = _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    booking = _year_end(on)[2021][0]
    _export(on, booking)
    _buy(on, '2021-09-09', 30.0)
    on.sync_gwg_year_end(today=TODAY)

    on.mark_datev_export([purchase], '2026-09-01')

    assert on.gwg_year_end_status(today=TODAY).reexport == (2021,) and _changed(on, booking) == 1


def test_o_an_unexported_booking_that_changes_is_not_named(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    _buy(on, '2021-09-09', 30.0)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.written == 1 and result.reexport == () and _changed(on, _year_end(on)[2021][0]) == 0


def test_o_the_status_names_the_note_also_when_it_is_off(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    booking = _year_end(on)[2021][0]
    _export(on, booking)
    _buy(on, '2021-09-09', 30.0)
    on.sync_gwg_year_end(today=TODAY)
    on.set_setting(SETTING_GWG_YEAR_END, None)

    assert on.gwg_year_end_status(today=TODAY).reexport == (2021,)


# ── p) HTTP ──────────────────────────────────────────────────────────────────

PATH = '/assets/gwg-year-end'


@pytest.fixture
def books(auto_login):
    """Die Datenbank des angemeldeten Administrators mit zwei Käufen in weit zurückliegenden Jahren (damit das echte Heute keine Rolle spielt)."""
    db = auto_login.db
    bank_account(db, 'Werkzeug-Bank', 1800)
    purchases = {2019: _buy(db, '2019-05-10', 119.0, tax=19.0), 2020: _buy(db, '2020-03-03', 60.0)}
    return type('Books', (), {'db': db, 'csrf': auto_login.csrf, 'purchases': purchases})()


def _wait_for(check, seconds=10.0):
    """Eine Anfrage sendet ihre Antwort, bevor der Nachlauf der Jahresbuchung fertig ist: kurz warten, bis die Bedingung gilt."""
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, 'Die Jahresbuchung wurde nicht nachgeführt'
        time.sleep(0.05)


def test_p_posting_with_enabled_turns_it_on_and_books_at_once(server_port, books):
    assert books.db.gwg_year_end_enabled() is False

    response = post(server_port, PATH, form={'enabled': '1'}, csrf=books.csrf)

    assert response.status == 303 and response.headers['Location'] == '/assets'
    assert books.db.gwg_year_end_enabled() is True
    assert {year: values[4] for year, values in _year_end(books.db).items()} == {2019: _minor(100.0), 2020: _minor(60.0)}


def test_p_posting_without_the_field_turns_it_off_and_keeps_the_bookings(server_port, books):
    post(server_port, PATH, form={'enabled': '1'}, csrf=books.csrf)
    before = _year_end(books.db)
    assert len(before) == 2

    response = post(server_port, PATH, form={}, csrf=books.csrf)

    assert response.status == 303 and response.headers['Location'] == '/assets'
    assert books.db.gwg_year_end_enabled() is False and _year_end(books.db) == before


def test_p_a_get_never_changes_the_setting(server_port, books):
    before = _snapshot(books.db)

    response = get(server_port, f'{PATH}?enabled=1')

    assert response.status in (404, 405)
    assert books.db.gwg_year_end_enabled() is False and _snapshot(books.db) == before


def test_p_without_a_token_nothing_changes(server_port, books):
    response = post(server_port, PATH, form={'enabled': '1'})

    assert response.status == 403 and books.db.gwg_year_end_enabled() is False and _year_end(books.db) == {}


def test_p_the_assets_page_carries_the_box_and_shows_the_booking(server_port, books):
    page = get(server_port, '/assets').text
    assert 'id="gwg_year_end"' in page and 'name="enabled"' in page and ' checked>' not in page.split('id="gwg_year_end"', 1)[1].split('</form>', 1)[0]
    assert '<table class="reportTable"><tr><th>Jahr</th>' not in page.split('id="gwg_year_end"', 1)[1]

    post(server_port, PATH, form={'enabled': '1'}, csrf=books.csrf)
    page = get(server_port, '/assets').text
    box = page.split('id="gwg_year_end"', 1)[1]

    assert ' checked>' in box.split('</form>', 1)[0]
    assert '<td>2019</td>' in box and '<td>2020</td>' in box and '100,00' in box and '60,00' in box


def test_p_any_other_write_brings_the_booking_up_to_date_without_a_further_call(server_port, books):
    post(server_port, PATH, form={'enabled': '1'}, csrf=books.csrf)
    assert _year_end(books.db)[2019][4] == _minor(100.0)

    form = {'transaction_id': str(books.purchases[2019]), 'date': '2019-05-10', 'amount': '-200', 'coa_id': str(coa(books.db, 670)), 'currency': 'EUR'}
    response = post(server_port, '/transactions/add', form=form, csrf=books.csrf)

    assert response.status == 303
    _wait_for(lambda: _year_end(books.db)[2019][4] == _minor(200.0))
    assert _year_end(books.db)[2020][4] == _minor(60.0)


def test_p_a_restore_request_does_not_trigger_the_run_but_the_next_write_does(server_port, books):
    books.db.set_setting(SETTING_GWG_YEAR_END, '1')

    post(server_port, '/backup/restore', form={}, csrf=books.csrf)
    time.sleep(1.0)                                                                 # der Nachlauf käme nach der Antwort – kurz abwarten, dass er ausbleibt
    assert _year_end(books.db) == {}

    form = {'transaction_id': str(books.purchases[2019]), 'date': '2019-05-10', 'amount': '-200', 'coa_id': str(coa(books.db, 670)), 'currency': 'EUR'}
    post(server_port, '/transactions/add', form=form, csrf=books.csrf)

    _wait_for(lambda: sorted(_year_end(books.db)) == [2019, 2020])


def test_p_the_handler_switches_on_and_off_directly(books):
    assert handlers.handle_set_gwg_year_end(books.db, {'enabled': ['1']}) == (303, '/assets')
    assert books.db.gwg_year_end_enabled() is True and sorted(_year_end(books.db)) == [2019, 2020]

    assert handlers.handle_set_gwg_year_end(books.db, {'enabled': ['2']}) == (303, '/assets')

    assert books.db.gwg_year_end_enabled() is False and sorted(_year_end(books.db)) == [2019, 2020]


def test_p_the_page_names_the_state_when_it_cannot_book(books):
    handlers.handle_set_gwg_year_end(books.db, {'enabled': ['1']})
    execute(books.db, 'DELETE FROM YearEndBookings')
    execute(books.db, 'DELETE FROM Bookings WHERE COA_ID = ?', (coa(books.db, 6260),))
    execute(books.db, 'DELETE FROM ChartOfAccounts WHERE ID = ?', (coa(books.db, 6260),))

    page = PageAssets(books.db)

    assert 'Im Kontenrahmen fehlt das Konto 6260.' in page


# ── q) Fehler im Nachlauf ────────────────────────────────────────────────────

def test_q_a_failing_run_after_a_request_is_swallowed(db, monkeypatch, capsys):
    def boom(today=None):
        raise RuntimeError('geheim-im-log')

    monkeypatch.setattr(db, 'sync_gwg_year_end', boom)

    assert handlers.sync_year_end_bookings(db) is None

    assert 'geheim-im-log' in capsys.readouterr().err                                         # der volle Fehler steht im Server-Log


def test_q_a_failing_run_in_the_switch_still_answers_as_usual_and_keeps_the_setting(db, monkeypatch, capsys):
    def boom(today=None):
        raise RuntimeError('geheim-im-log')

    monkeypatch.setattr(db, 'sync_gwg_year_end', boom)

    assert handlers.handle_set_gwg_year_end(db, {'enabled': ['1']}) == (303, '/assets')

    assert db.gwg_year_end_enabled() is True                                          # gespeichert ist die Einstellung schon
    assert 'geheim-im-log' in capsys.readouterr().err


def test_q_a_failing_save_answers_with_a_fixed_sentence(db, monkeypatch, capsys):
    def boom(key, value):
        raise RuntimeError('geheim-im-log')

    monkeypatch.setattr(db, 'set_setting', boom)

    status, body = handlers.handle_set_gwg_year_end(db, {'enabled': ['1']})

    assert status == 500 and body == handlers.GWG_YEAR_END_FAILED and 'geheim' not in body
    assert db.gwg_year_end_enabled() is False
    assert 'geheim-im-log' in capsys.readouterr().err


# ── r) Über die Jahresgrenze: nichts wird doppelt abgeschrieben ──────────────

def _expense_of_year(db, year):
    """Soll minus Haben des Jahres auf 6260 laut Summen- und Saldenliste (0, wenn das Konto im Jahr nicht vorkommt)."""
    account = _susa_account(db, year, 6260)
    return 0 if account is None else account.ytd_soll - account.ytd_haben


def test_r_a_write_off_by_hand_in_a_later_year_is_taken_back_by_that_year(on):
    _buy(on, '2022-12-20', 500.0)
    assert on.sync_gwg_year_end(today=datetime.date(2023, 6, 1)).entries == ((2022, _minor(500.0)),)

    _by_hand(on, '2023-12-31', 500.0)                                                  # dasselbe Gut ein Jahr später noch einmal ausgebucht
    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'ok' and result.entries == ((2022, _minor(500.0)), (2023, -_minor(500.0)))
    assert _expense_of_year(on, 2022) == _minor(500.0) and _expense_of_year(on, 2023) == 0     # ein Gut von 500 steht mit 500 im Aufwand
    for year in (2022, 2023):
        asset = _susa_account(on, year, 670)
        assert asset.closing == 0, year


def test_r_until_the_later_year_is_closed_the_earlier_booking_stays(on):
    _buy(on, '2022-12-20', 500.0)
    on.sync_gwg_year_end(today=datetime.date(2023, 6, 1))
    _by_hand(on, '2023-12-31', 500.0)

    result = on.sync_gwg_year_end(today=datetime.date(2023, 12, 31))                   # 2023 läuft noch

    assert result.entries == ((2022, _minor(500.0)),) and result.written == 0


def test_r_the_plan_of_an_asset_on_0670_booked_in_a_later_year_is_taken_back(on):
    _buy(on, '2022-12-20', 500.0)                                                      # bezahlt 2022 …
    on.sync_gwg_year_end(today=datetime.date(2023, 6, 1))
    asset = on.insert_asset('Werkzeugkoffer', '2023-01-05', 500.0, 1, coa_id=coa(on, 670), depreciation_method='GWG')   # … geliefert 2023
    on.book_depreciation(asset, 2023, coa_id_expense=coa(on, 6260))

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.entries == ((2022, _minor(500.0)), (2023, -_minor(500.0)))
    assert _expense_of_year(on, 2022) + _expense_of_year(on, 2023) == _minor(500.0)


def test_r_a_refund_in_the_following_year_reduces_the_expense_of_that_year(on):
    _buy(on, '2022-11-01', 119.0, tax=19.0)
    _refund(on, '2023-01-10', 100.0)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.entries == ((2022, _minor(100.0)), (2023, -_minor(100.0)))
    assert _expense_of_year(on, 2022) == _minor(100.0) and _expense_of_year(on, 2023) == -_minor(100.0)


# ── s) Was die Liste nicht bucht, hält den Lauf an ───────────────────────────

@pytest.mark.parametrize('change', [
    'UPDATE Bookings SET BookingType = NULL WHERE ID = ?',
    'UPDATE Bookings SET Amount = 0, TaxAmount = -190000 WHERE ID = ?',
    "UPDATE Bookings SET EntryForm = 'mirror_legacy' WHERE ID = ?",
    "UPDATE Bookings SET Amount = 'viel' WHERE ID = ?",
], ids=['ohne-buchungsart', 'betrag-0-mit-steuer', 'umbuchung-unbekannter-richtung', 'betrag-kein-zahlwert'])
def test_s_a_row_on_0670_the_list_does_not_book_stops_the_run(on, change):
    _buy(on, '2021-05-10', 100.0)
    odd = _buy(on, '2022-02-01', 50.0)
    execute(on, change, (odd,))
    before = _snapshot(on)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'unreadable' and result.written == 0
    assert _snapshot(on) == before and _count(on, 'YearEndBookings') == 0


def test_s_a_tax_key_without_a_tax_amount_stops_the_run(on):
    _rate_without_amount(on, '2021-05-10', 119.0, key=401)

    assert on.sync_gwg_year_end(today=TODAY).state == 'tax_unclear' and _count(on, 'YearEndBookings') == 0


def test_s_a_row_that_names_no_key_and_no_rate_is_booked_in_full(on):
    booking = _buy(on, '2021-05-10', 80.0)
    execute(on, 'UPDATE Bookings SET DatevKey = 0 WHERE ID = ?', (booking,))            # die Quelle nennt ausdrücklich keinen Schlüssel

    assert on.sync_gwg_year_end(today=TODAY).entries == ((2021, _minor(80.0)),)


# ── t) Der Kasten nennt Rücknahme und geänderte Jahre ────────────────────────

def test_t_the_page_explains_a_negative_booking_and_names_a_year_changed_since_its_export(books):
    handlers.handle_set_gwg_year_end(books.db, {'enabled': ['1']})
    page = PageAssets(books.db)
    assert 'nimmt Abschreibung zurück' not in page and 'Seit dem Export' not in page

    _export(books.db, _year_end(books.db)[2019][0])
    _buy(books.db, '2019-08-01', 30.0)                                                 # ändert die exportierte Jahresbuchung 2019
    _refund(books.db, '2018-04-01', 40.0)                                              # 2018: nur eine Erstattung
    handlers.sync_year_end_bookings(books.db)
    page = PageAssets(books.db)

    assert 'Seit dem Export des Buchungsstapels geändert oder dazugekommen: 2019' in page
    assert 'nimmt Abschreibung zurück' in page and '-40,00' in page



# ── u) Import aus der Quelldatenbank, automatischer Abgleich, Kennzeichen −1, Protokoll ──

GWG_CHART = ((480, 670, 'Geringwertige Wirtschaftsgüter'), (4855, 6260, 'Sofortabschreibung'))


def _source(tmp_path, name, *more):
    """Eine synthetische Quelldatenbank mit zwei Käufen auf 0670 (2021 und 2022, je 19 % Vorsteuer) und den Sätzen ``more``."""
    rows = [wiso_row(480, 1200, 119.0, 'G-1', text='Akkuschrauber', AMOUNTNET=100.0, TAXRATE=19.0, ACCOUNTING_DATE='2021-05-10 00:00:00', ACCOUNTINGID=901),
            wiso_row(480, 1200, 59.5, 'G-2', text='Leiter', AMOUNTNET=50.0, TAXRATE=19.0, ACCOUNTING_DATE='2022-03-01 00:00:00', ACCOUNTINGID=902), *more]
    return wiso_database(tmp_path / name, rows, extra_chart=GWG_CHART)


def _import(db, path):
    result = db.import_wiso_fdb(path, with_assets=False, with_invoices=False)
    assert result['errors'] == [] and result['blocker'] == [], result
    return result


def test_u_a_second_import_from_the_source_database_leaves_the_year_end_bookings_alone(on, tmp_path):
    assert _import(on, _source(tmp_path, 'eins.fdb'))['imported'] == 2
    assert on.sync_gwg_year_end(today=TODAY).entries == ((2021, _minor(100.0)), (2022, _minor(50.0)))
    before, stock = _year_end(on), _snapshot(on)

    again = _import(on, _source(tmp_path, 'zwei.fdb'))
    on.link_bank_to_entries()
    result = on.sync_gwg_year_end(today=TODAY)

    assert again['imported'] == 0 and not again.get('adopted')
    assert result.state == 'ok' and result.written == 0 and result.removed == 0
    assert _year_end(on) == before and _snapshot(on) == stock
    assert query(on, "SELECT COUNT(*) FROM Bookings b JOIN YearEndBookings y ON y.Booking_ID = b.ID WHERE COALESCE(b.SourceGroup, '') <> ''") == [(0,)]


def test_u_a_write_off_that_arrives_with_a_later_import_is_not_booked_twice(on, tmp_path):
    _import(on, _source(tmp_path, 'eins.fdb'))
    on.sync_gwg_year_end(today=TODAY)
    own = wiso_row(4855, 480, 100.0, 'AFA-21', text='Ausbuchung im Quellsystem', ACCOUNTING_DATE='2021-12-31 00:00:00', ACCOUNTINGID=950)

    _import(on, _source(tmp_path, 'zwei.fdb', own))                                   # die Quelle bucht 2021 jetzt selbst aus
    on.link_bank_to_entries()
    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'ok'
    asset, expense = _susa_account(on, 2021, 670), _susa_account(on, 2021, 6260)
    assert asset.closing == 0 and expense.ytd_soll - expense.ytd_haben == _minor(100.0)        # einmal im Aufwand, gleich welcher Satz ihn trägt
    assert on.sync_gwg_year_end(today=TODAY).written == 0


def test_u_the_matching_never_hangs_a_year_end_booking_under_a_bank_movement(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    before = _year_end(on)
    account = query(on, 'SELECT ID FROM Accounts WHERE SKRAccount = 1800')[0][0]
    for amount in (100.0, -100.0):                                                     # Bewegungen am 31.12. über genau den Betrag der Jahresbuchung
        on.insert_booking('2021-12-31', amount, account_id=account, booking_type='bank', text='Sammelbewegung')

    on.link_bank_to_entries()
    result = on.sync_gwg_year_end(today=TODAY)

    assert _year_end(on) == before and result.written == 0 and result.removed == 0
    assert query(on, 'SELECT ParentBooking_ID, Status FROM Bookings WHERE ID = ?', (before[2021][0],)) == [(None, 'posted')]


def test_u_a_purchase_marked_as_without_tax_statement_is_booked_in_full(on):
    on.insert_booking('2021-05-10', -238.0, booking_type='entry', coa_id=coa(on, 670), counter_coa_id=coa(on, 1800), entry_form='purpose_first',
                      tax_rate=-1, tax_amount=None, text='Kleingerät')              # Kennzeichen −1: kein Steuerausweis

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'ok' and result.entries == ((2021, _minor(238.0)),)


def test_u_what_the_run_writes_goes_into_the_log_after_the_commit_and_a_run_without_changes_logs_nothing(on, monkeypatch):
    entries = []
    monkeypatch.setattr(Database, '_log_sql', lambda self, sql, params, description: entries.append((sql, params, description)))
    purchase = _buy(on, '2021-05-10', 100.0)
    entries.clear()

    on.sync_gwg_year_end(today=TODAY)
    booking = _year_end(on)[2021][0]

    assert [description for _sql, _params, description in entries] == ['GWG year end: insert booking', 'GWG year end: link']
    assert entries[1][1] == (booking, 'gwg', 2021)
    entries.clear()
    on.sync_gwg_year_end(today=TODAY)
    assert entries == []

    execute(on, 'DELETE FROM Bookings WHERE ID = ?', (purchase,))
    on.sync_gwg_year_end(today=TODAY)

    assert [description for _sql, _params, description in entries] == ['GWG year end: unlink', 'GWG year end: delete booking']
    assert entries[1][:2] == ('DELETE FROM Bookings WHERE ID = ?', (booking,))


# ── v) Steuer wie im Export des Buchungsstapels ──────────────────────────────

def _taxed(db, tax_rate, datev_key=None, tax=19.0, gross=119.0):
    """Ein Kauf auf 0670 über ``gross`` mit gespeichertem Steuerbetrag ``tax`` (``None``: keiner), Steuersatz und BU-Schlüssel wie genannt."""
    booking = db.insert_booking('2021-05-10', -gross, booking_type='entry', coa_id=coa(db, 670), counter_coa_id=coa(db, 1800), entry_form='purpose_first',
                                tax_rate=tax_rate, tax_amount=-tax if tax else None, text='Messgerät')
    execute(db, 'UPDATE Bookings SET TaxRate = ?, DatevKey = ? WHERE ID = ?', (tax_rate, datev_key, booking))
    return booking


@pytest.mark.parametrize('tax_rate, datev_key', [(-1, None), (None, None), (0.055, None), (0.19, 0)],
                         ids=['kennzeichen-ohne-ausweis', 'kein-satz', 'satz-ausserhalb-der-tabelle', 'quelle-nennt-keinen-schluessel'])
def test_v_a_tax_amount_the_export_would_not_show_stops_the_run(on, tax_rate, datev_key):
    _taxed(on, tax_rate, datev_key)                                                    # die Liste nähme 19 heraus, der Stapel trüge 119 ohne Steuer
    before = _snapshot(on)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'tax_unclear' and _snapshot(on) == before and _count(on, 'YearEndBookings') == 0


@pytest.mark.parametrize('tax_rate, datev_key, tax, booked', [
    (0.19, None, 19.0, 100.0),                # Satz der Tabelle: der Export leitet den Schlüssel ab
    (0.19, 401, 19.0, 100.0),                 # gespeicherter Schlüssel mit Satz
    (None, 401, 19.0, 100.0),                 # der Schlüssel allein trägt die Steuer
    (0.19, 0, None, 119.0),                   # die Quelle nennt keinen Schlüssel, kein Steuerbetrag: beide brutto
    (-1, None, None, 119.0),                  # ohne Steuerausweis
], ids=['abgeleitet', 'gespeichert', 'nur-schluessel', 'kein-schluessel-brutto', 'ohne-ausweis'])
def test_v_where_list_and_export_agree_the_run_books(on, tax_rate, datev_key, tax, booked):
    _taxed(on, tax_rate, datev_key, tax=tax)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'ok' and result.entries == ((2021, _minor(booked)),)


@pytest.mark.parametrize('tax_rate, datev_key, tax', [(0.19, 94, None), (None, 94, None), (None, 40, None), (0.19, 40, 19.0), (0.19, 94, 19.0)],
                         ids=['satz-ohne-betrag', 'nur-schluessel', 'schluessel-40-allein', 'schluessel-40-mit-betrag', 'mit-betrag'])
def test_v_a_stored_key_outside_the_table_always_stops_the_run(on, tax_rate, datev_key, tax):
    _taxed(on, tax_rate, datev_key, tax=tax)                                           # was dieser Schlüssel im Stapel bewirkt, kennt die Tabelle nicht

    assert on.sync_gwg_year_end(today=TODAY).state == 'tax_unclear' and _count(on, 'YearEndBookings') == 0


def test_w_correcting_a_booking_leaves_the_tax_date_the_export_stamped(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    booking = _year_end(on)[2021][0]
    assert query(on, 'SELECT DateTax FROM Bookings WHERE ID = ?', (booking,)) == [('2021-12-31',)]
    on.mark_datev_export([booking], '2026-09-01')
    _buy(on, '2021-09-09', 30.0)

    on.sync_gwg_year_end(today=TODAY)

    assert query(on, 'SELECT DateTax, Amount FROM Bookings WHERE ID = ?', (booking,)) == [('2026-09-01', _minor(130.0))]


# ── w) Vermerk beim Anlegen, Lauf vor dem Export, ausstehender Lauf, Schlüssel an der Jahresbuchung ──

def test_w_a_booking_made_in_a_year_that_was_already_exported_is_named(on):
    purchase = _buy(on, '2021-05-10', 100.0)
    _export(on, purchase)                                                              # aus 2021 stand schon ein Satz in einem Stapel
    _buy(on, '2022-02-01', 50.0)                                                       # 2022 noch nicht

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.entries == ((2021, _minor(100.0)), (2022, _minor(50.0))) and result.reexport == (2021,)
    assert on.gwg_year_end_status(today=TODAY).reexport == (2021,)

    on.mark_datev_export([_year_end(on)[2021][0]], '2026-09-01')

    assert on.gwg_year_end_status(today=TODAY).reexport == ()


def test_w_the_export_brings_the_bookings_up_to_date_before_it_reads_the_stack(on, monkeypatch):
    calls = []
    monkeypatch.setattr(handlers, 'sync_year_end_bookings', lambda db: calls.append('lauf'))
    monkeypatch.setattr(on, 'check_transfers', lambda *args: calls.append('stapel') or (_ for _ in ()).throw(RuntimeError('ende')))

    handlers.handle_datev_export(on, {'date_from': ['2021-01-01'], 'date_to': ['2021-12-31']})

    assert calls[:2] == ['lauf', 'stapel']


def test_w_the_status_says_when_a_run_is_still_due(on):
    _buy(on, '2021-05-10', 100.0)
    assert on.gwg_year_end_status(today=TODAY).pending is True                          # noch kein Lauf

    on.sync_gwg_year_end(today=TODAY)
    assert on.gwg_year_end_status(today=TODAY).pending is False

    _buy(on, '2021-09-09', 30.0)
    status = on.gwg_year_end_status(today=TODAY)
    assert status.pending is True and status.entries == ((2021, _minor(100.0)),)


def test_w_the_page_says_when_a_run_is_still_due(books):
    books.db.set_setting(SETTING_GWG_YEAR_END, '1')                                    # eingeschaltet, aber noch kein Lauf

    page = PageAssets(books.db)
    assert 'noch nicht auf dem Stand des Bestands' in page

    handlers.sync_year_end_bookings(books.db)
    assert 'noch nicht auf dem Stand des Bestands' not in PageAssets(books.db)


def test_w_a_tax_key_set_on_the_year_end_booking_is_taken_off_again(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    booking = _year_end(on)[2021][0]
    execute(on, 'UPDATE Bookings SET DatevKey = 401 WHERE ID = ?', (booking,))

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.written == 1 and query(on, 'SELECT DatevKey, Amount FROM Bookings WHERE ID = ?', (booking,)) == [(None, _minor(100.0))]


# ── x) Beträge von Liste und Stapel: Satz des Schlüssels, Rundung, Umbuchung; Hinweis am Stapel ──

@pytest.mark.parametrize('tax_rate, datev_key, tax', [
    (0.19, 402, 19.0),                        # der Schlüssel steht für den ermäßigten Satz, die Steuer für den Regelsatz
    (0.07, 401, 7.79),                        # umgekehrt
    (0.19, None, 7.79),                       # abgeleiteter Schlüssel zum Regelsatz, die Steuer zum ermäßigten
    (0.19, None, 18.98),                      # zwei Cent neben der Steuer, die der Empfänger rechnet
    (0.19, 401, -19.0),                       # Steuerbetrag mit dem anderen Vorzeichen
], ids=['schluessel-anderer-satz', 'satz-anderer-schluessel', 'steuer-anderer-satz', 'zwei-cent', 'vorzeichen'])
def test_x_a_tax_amount_that_does_not_fit_the_rate_of_the_key_stops_the_run(on, tax_rate, datev_key, tax):
    _taxed(on, tax_rate, datev_key, tax=tax)

    assert on.sync_gwg_year_end(today=TODAY).state == 'tax_unclear' and _count(on, 'YearEndBookings') == 0


@pytest.mark.parametrize('tax, booked', [(19.01, 99.99), (18.99, 100.01), (19.0, 100.0)], ids=['ein-cent-mehr', 'ein-cent-weniger', 'genau'])
def test_x_a_rounding_difference_of_one_cent_is_booked(on, tax, booked):
    _taxed(on, 0.19, None, tax=tax)

    result = on.sync_gwg_year_end(today=TODAY)

    assert result.state == 'ok' and result.entries == ((2021, _minor(booked)),)


def test_x_a_tax_key_on_a_transfer_between_two_ledger_accounts_stops_the_run(on):
    booking = on.insert_booking('2021-05-10', 119.0, booking_type='entry', coa_id=coa(on, 670), counter_coa_id=coa(on, 6260), entry_form='transfer',
                                tax_rate=0.19, tax_amount=19.0, text='Umbuchung mit Steuer')
    execute(on, 'UPDATE Bookings SET DatevKey = 401 WHERE ID = ?', (booking,))

    assert on.sync_gwg_year_end(today=TODAY).state == 'tax_unclear' and _count(on, 'YearEndBookings') == 0


def test_x_the_export_names_a_year_end_booking_that_is_not_up_to_date(on):
    _buy(on, '2021-05-10', 100.0)
    on.sync_gwg_year_end(today=TODAY)
    assert handlers._datev_gwg_hint(on) == ''                                          # auf dem Stand: kein Hinweis

    _taxed(on, 0.19, 0)                                                                # hält den Lauf an
    assert handlers._datev_gwg_hint(on) == handlers.DATEV_GWG_HINT

    on.set_setting(SETTING_GWG_YEAR_END, None)
    assert handlers._datev_gwg_hint(on) == ''                                          # ausgeschaltet: kein Hinweis


def test_x_the_hint_stands_on_the_delivered_stack(on):
    _buy(on, '2019-05-10', 100.0)
    blocked = _taxed(on, 0.19, 0)

    stack, _filename = handlers.handle_datev_export(on, {'date_from': ['2019-01-01'], 'date_to': ['2019-12-31']})
    assert isinstance(stack, bytes) and handlers.DATEV_GWG_HINT in stack.hint

    execute(on, 'DELETE FROM Bookings WHERE ID = ?', (blocked,))
    stack, _filename = handlers.handle_datev_export(on, {'date_from': ['2019-01-01'], 'date_to': ['2019-12-31']})
    assert isinstance(stack, bytes) and handlers.DATEV_GWG_HINT not in stack.hint
    assert _year_end(on)[2019][4] == _minor(100.0)                                     # der Export hat die Jahresbuchung vor dem Lesen angelegt


# ── y) Reihenfolge im Kasten ─────────────────────────────────────────────────

def test_y_the_box_lists_the_newest_year_first(books):
    _buy(books.db, '2021-02-02', 40.0)                                                 # drei Jahre (2019, 2020, 2021), angelegt in steigender Folge
    handlers.handle_set_gwg_year_end(books.db, {'enabled': ['1']})
    assert [year for year, _amount in books.db.gwg_year_end_status().entries] == [2019, 2020, 2021]     # der Stand selbst steigt mit dem Jahr

    table = PageAssets(books.db).split('id="gwg_year_end"', 1)[1].split('</table>', 1)[0]
    rows = [row.split('</td>', 1)[0] for row in table.split('<tr><td>')[1:]]

    assert rows == ['2021', '2020', '2019']
