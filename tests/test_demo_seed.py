# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Erweiterte Demodaten (demo/seed.py): konsistent über die App-Codepfade."""
import datetime
import sqlite3

import pytest

import demo
from demo import seed as demo_seed
import userctx
from db import Database, invoice_storno
from tests import installation


@pytest.fixture(autouse=True)
def _data_root(tmp_path, monkeypatch):
    monkeypatch.setattr(userctx, "DATA_ROOT", str(tmp_path / "data"))
    userctx._mode_cache.clear()
    yield
    userctx._mode_cache.clear()


def _build(tmp_path, today):
    db = Database(str(tmp_path / f"demo_{today}.db"))
    db.load_test_seed_data(include_invoices=False)
    demo_seed.DemoScenario(db, today=today).load_all()
    return db


@pytest.mark.parametrize("today", [
    datetime.date(2026, 11, 3),      # Herbst: beide Jahre gut gefüllt
    datetime.date(2027, 1, 5),       # Jahresanfang: laufendes Jahr fast leer
    datetime.date(2026, 6, 30),
])
def test_demo_scenario_is_consistent(tmp_path, today):
    db = _build(tmp_path, today)
    con = sqlite3.connect(db.db_name)

    # keine Zahlung vor dem Rechnungsdatum, keine Zahlung in der Zukunft
    rows = con.execute(
        "SELECT i.InvoiceNumber, i.InvoiceDate, p.PaymentDate FROM InvoicePayments p "
        "JOIN Invoices i ON i.ID = p.InvoiceID").fetchall()
    assert rows
    for number, inv_date, pay_date in rows:
        assert pay_date >= inv_date, number
        assert pay_date <= today.isoformat(), number

    # Splits gehen auf, DATEV-Export läuft für beide Jahre ohne Fehler durch
    from server.handlers import handle_datev_export
    for year in (today.year - 1, today.year):
        d_from, d_to = f"{year}-01-01", f"{year}-12-31"
        assert db.find_unbalanced_splits(d_from, d_to) == []
        if year == today.year and today.month == 1 and today.day < 8:
            continue                       # kaum Buchungen im frischen Jahr
        result, name = handle_datev_export(db, {"date_from": [d_from], "date_to": [d_to]})
        assert isinstance(result, (bytes, bytearray)), (year, name)
        assert name.endswith(".csv")

    # Debitoren und Wartekonten sind Bestandskonten und bleiben aus der EÜR heraus
    euer = {r[0]: r[2] for r in db.get_euer_data(f"{today.year - 1}-01-01", f"{today.year - 1}-12-31")}
    assert not {10000, 4405, 4345, 4340} & set(euer)


def test_demo_prepare_fills_euer_current_year(tmp_path, monkeypatch):
    """Über den echten Startpfad (Profil „full“: drei volle Vorjahre und das laufende Jahr): EÜR des laufenden Jahres nicht leer,
    Einnahmen > Betriebsausgaben. Der DATEV-Export des Vorjahres liefert die Datei ohne Hinweis; der des laufenden Jahres
    verlangt die Bestätigung – drei Bankbewegungen des laufenden Monats sind absichtlich noch nicht gebucht."""
    monkeypatch.setenv(demo.ENV_VAR, "1")
    assert demo.prepare(log=lambda m: None) == demo.SEEDED
    db = installation.open_db(demo.USERNAME)             # data/users/demo/buch.db
    year = datetime.date.today().year
    d_from, d_to = f"{year}-01-01", f"{year}-12-31"
    euer = db.get_euer_data(d_from, d_to)
    assert euer, "EÜR des laufenden Jahres ist leer"
    revenue = sum(v for n, _, v in euer if 4000 <= n < 5000)
    expenses = -sum(v for n, _, v in euer if 6000 <= n < 7000)
    if datetime.date.today() >= datetime.date(year, 3, 1):
        assert revenue > expenses > 0
    from server.handlers import handle_datev_export
    result, _ = handle_datev_export(db, {"date_from": [f"{year - 1}-01-01"], "date_to": [f"{year - 1}-12-31"]})
    assert isinstance(result, (bytes, bytearray))
    status, location = handle_datev_export(db, {"date_from": [d_from], "date_to": [d_to]})
    assert status == 303 and "datev_export=confirm" in location


def test_demo_has_open_overdue_and_partial_invoices(tmp_path):
    db = _build(tmp_path, datetime.date(2026, 11, 3))
    con = sqlite3.connect(db.db_name)
    statuses = {r[0] for r in con.execute("SELECT Status FROM Invoices")}
    assert {"paid", "partial_payment", "sent"} <= statuses
    assert con.execute("SELECT COUNT(*) FROM Trips").fetchone()[0] >= 5
    # Splits vorhanden (Bankbewegung mit mehreren Buchungssätzen)
    multi = con.execute(
        "SELECT COUNT(*) FROM (SELECT ParentBooking_ID FROM Bookings "
        "WHERE ParentBooking_ID IS NOT NULL GROUP BY ParentBooking_ID HAVING COUNT(*) > 1)"
    ).fetchone()[0]
    assert multi >= 3


def test_invoice_list_statistics_use_gross_and_payments(tmp_path):
    """Statistik der Rechnungsliste: Brutto-Summe, bezahlt (inkl. Teilzahlung), offen – ohne Stornorechnungen; eine
    stornierte Rechnung zählt nur in der Summe, nicht in „bezahlt“ und „offen“."""
    import re
    from server.pages_invoice import PageInvoice
    db = _build(tmp_path, datetime.date(2026, 11, 3))
    con = sqlite3.connect(db.db_name)
    rows = con.execute("SELECT SumGross, AmountDue, Status FROM Invoices "
                       "WHERE DocumentType = 'invoice' AND InvoiceKind IS NOT 'storno'").fetchall()
    gross = sum(g for g, _due, _status in rows)
    paid_expected = sum(g - due for g, due, status in rows if status != 'cancelled')
    open_expected = sum(due for _g, due, status in rows if status not in ('paid', 'cancelled'))
    html = PageInvoice(db, {"date_from": "2000-01-01", "date_to": "2100-12-31"})
    m = re.search(r"Gesamtsumme: ([\d.,]+) € \| \s*Bezahlt: ([\d.,]+) € \| \s*Offen: ([\d.,]+) €", html)
    assert m, "Statistikzeile nicht gefunden"
    total, paid, open_ = (float(x.replace('.', '').replace(',', '.')) for x in m.groups())
    assert total == pytest.approx(gross / 10000, abs=0.01)
    assert open_ == pytest.approx(open_expected / 10000, abs=0.01)
    assert paid == pytest.approx(paid_expected / 10000, abs=0.01) and paid > 0
    assert "Stornorechnungen (nicht mitgezählt): 1" in html


@pytest.mark.parametrize("today", [
    datetime.date(2027, 3, 31),      # Storno am 1.1.: Rechnung im Vorjahr, Stornorechnung gleich im neuen Jahr
    datetime.date(2027, 4, 1),       # Storno am 2.1.
    datetime.date(2027, 4, 2),
    datetime.date(2027, 4, 4),
    datetime.date(2028, 3, 31),      # Schaltjahr
    datetime.date(2026, 11, 3),      # mitten im Jahr: Rechnung und Stornorechnung im selben Jahr
])
def test_demo_credit_note_is_never_dated_in_the_future_and_numbers_stay_consistent(tmp_path, monkeypatch, today):
    """Das Stornodatum liegt nie nach dem Szenariodatum – auch an Jahresgrenzen, wo die Stornorechnung einen neuen
    Nummernkreis anlegt und die Rechnungen danach in diesem Kreis weiterzählen. Der Server-Tag ist auf einen früheren
    Tag gestellt: Das Szenario läuft zu seinem eigenen Datum, die Prüfung „nicht in der Zukunft“ misst daran."""
    monkeypatch.setattr(invoice_storno, "_today", lambda: datetime.date(2026, 1, 1))
    db = _build(tmp_path, today)
    con = sqlite3.connect(db.db_name)
    ((storno_number, storno_date, original_id),) = con.execute(
        "SELECT InvoiceNumber, InvoiceDate, CancelsInvoiceId FROM Invoices WHERE InvoiceKind = 'storno'").fetchall()
    original_date = con.execute("SELECT InvoiceDate FROM Invoices WHERE ID = ?", (original_id,)).fetchone()[0]
    assert original_date <= storno_date <= today.isoformat()
    assert storno_number[:2] == storno_date[2:4]                       # Nummer aus dem Kreis des Jahres des Stornodatums
    # je Jahr zählt der Kreis genau bis zur höchsten vergebenen Nummer: keine doppelte, keine Lücke am Jahreswechsel
    numbers = [r[0] for r in con.execute("SELECT InvoiceNumber FROM Invoices WHERE InvoiceNumber LIKE '__R___'")]
    for _id, _type, year, letter, _prefix, current, _desc, _fmt in db.fetch_number_ranges("invoice"):
        in_year = sorted(int(n[3:]) for n in numbers if n[:3] == f"{year % 100:02d}{letter}")
        assert in_year == list(range(1, current + 1)), (year, in_year, current)


def test_demo_has_a_credit_note_pair_with_a_counter_booking(tmp_path):
    """Die Demo enthält ein Storno-Paar, entstanden über ``cancel_invoice``: Stornorechnung mit eigener Nummer,
    Ursprungsrechnung storniert, Forderung und Gegenbuchung heben sich auf."""
    db = _build(tmp_path, datetime.date(2026, 11, 3))
    con = sqlite3.connect(db.db_name)
    ((storno_id, storno_number, original_id, gross),) = con.execute(
        "SELECT ID, InvoiceNumber, CancelsInvoiceId, SumGross FROM Invoices WHERE InvoiceKind = 'storno'").fetchall()
    original_number, status, original_gross = con.execute(
        "SELECT InvoiceNumber, Status, SumGross FROM Invoices WHERE ID = ?", (original_id,)).fetchone()
    assert status == "cancelled" and gross == -original_gross and gross < 0
    debtors = con.execute(
        "SELECT SUM(Amount) FROM Bookings WHERE DocumentNumber IN (?, ?) AND BookingType = 'entry' "
        "AND COA_ID = (SELECT ID FROM ChartOfAccounts WHERE AccountNumber = 10000)",
        (original_number, storno_number)).fetchone()[0]
    assert debtors == 0
    assert db.find_payment_inconsistencies() == []


def test_the_scenario_without_the_generator_has_no_payment_with_a_discount(tmp_path):
    """Das von Hand gepflegte Szenario bleibt, wie es war: keine Zuordnung mit Skonto (das Beispiel dazu hat nur das Profil ``full`` des Erzeugers, ``tests/test_demo_history.py``)."""
    db = _build(tmp_path, datetime.date(2026, 11, 3))
    con = sqlite3.connect(db.db_name)
    assert con.execute("SELECT COUNT(*) FROM InvoicePayments WHERE SkontoAmount IS NOT NULL").fetchone() == (0,)
    assert db.find_payment_inconsistencies() == []
