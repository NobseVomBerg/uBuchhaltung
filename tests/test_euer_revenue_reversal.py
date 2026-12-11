# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die zurückgenommene Zahlungsumbuchung in der EÜR: „Erlöskonto an Wartekonto“ mit Steuer.

„Wartekonto an Erlöskonto“ (Umbuchung, Betrag und Steuer positiv) bucht mit der Zahlung den Erlös ein und die Umsatzsteuer dazu. Dieselbe Umbuchung
mit vertauschten Konten nimmt beides zurück – so schreibt eine Quelle die Rücknahme einer Zahlung (die App selbst schreibt eine Erstattung als
„Wartekonto an Erlöskonto“ mit negativem Betrag). Die EÜR zieht dann den Nettobetrag vom Erlöskonto ab UND die Steuer von der Umsatzsteuer
(virtuelle Zeile 3806), wie die Summen- und Saldenliste sie im Soll des Steuerkontos bucht (Probe (c), ``check_erfolgskonten_against_euer``).

Eng geschnitten: nur die Umbuchung mit einem Erlöskonto als Konto und einem Wartekonto als Gegenkonto (gleich welches Vorzeichen). Der Debitor als
Gegenkonto, zwei Erlöskonten und jede andere Umbuchung lesen sich wie zuvor – was davon eine Grenze ist, steht in ``docs/regeln/auswertungen.md``.

Probe (c) vergleicht die Steuer nur, wenn die EÜR eine Steuerzeile hat: Deshalb prüft ``_listed_sales_tax`` die Steuerkonten der Liste hier direkt.
"""
import pytest

from db import Database
from db.reporting import NEUTRAL_ACCOUNT_NUMBERS
from db.ustva import KIND_MONTH
from money import to_minor
from tests import liquidity_helpers
from tests import susa_helpers as helpers
from tests.susa_helpers import minor, raw_bank, raw_entry
from tests.test_ustva import check_invariants

SPAN = ('2026-01-01', '2026-12-31')
GROSS, TAX = minor('119.00'), minor('19.00')


@pytest.fixture
def bank(tmp_db):
    tmp_db.insert_account('Probe-Giro', 'Ich', 'DE02', 'BIC', 'Bank', is_cash=0, skr_account=1800)
    return tmp_db, helpers.account_id(tmp_db, 'Probe-Giro')


def _euer(db, span=SPAN):
    """Die Zeilen der EÜR als ``{Kontonummer: Minor Units}`` – die echte und die virtuelle Zeile 3806 addiert."""
    rows = {}
    for number, _name, total in db.get_euer_data(*span):
        rows[number] = rows.get(number, 0) + to_minor(total)
    return rows


def _movement(db, account, day, amount, coa, counter, gross=GROSS, tax=TAX, rate=0.19):
    """Eine Bankbewegung mit einer Umbuchung darunter (``coa`` an ``counter``)."""
    parent = raw_bank(db, day, account, amount)
    raw_entry(db, day, coa, counter, gross, form='transfer', parent=parent, rate=rate, tax=tax)
    return parent


def _susa_deviations(db, month=12):
    return helpers.check_erfolgskonten_against_euer(db, db.get_susa(2026, month))


def _listed_sales_tax(db, year=2026):
    """Umsatzsteuer laut Summen- und Saldenliste im Jahr: Haben − Soll der Konten 3801 und 3806 und von „Steuer ohne Steuerkonto“."""
    accounts = helpers.accounts_of(db.get_susa(year, 12))
    return sum(found.ytd_haben - found.ytd_soll for key, found in accounts.items() if key in (3801, 3806, helpers.susa.TAX_UNASSIGNED))


def _paid_and_taken_back(db, account):
    """Eine bezahlte Rechnung und die Rücknahme der Zahlung, je mit dem Geldsatz dazu: Beide Bankbewegungen gehen auf."""
    paid = raw_bank(db, '2026-03-05', account, GROSS)
    raw_entry(db, '2026-03-05', 1800, 10000, GROSS, form='liquid_first', parent=paid)
    raw_entry(db, '2026-03-05', 4405, 4400, GROSS, form='transfer', parent=paid, rate=0.19, tax=TAX)
    back = raw_bank(db, '2026-03-20', account, -GROSS)
    raw_entry(db, '2026-03-20', 1800, 10000, -GROSS, form='liquid_first', parent=back)
    raw_entry(db, '2026-03-20', 4400, 4405, GROSS, form='transfer', parent=back, rate=0.19, tax=TAX)


# ── Die Rücknahme ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_a_payment_and_its_reversal_leave_neither_revenue_nor_sales_tax(bank):
    db, account = bank
    _movement(db, account, '2026-03-05', GROSS, 4405, 4400)
    _movement(db, account, '2026-03-20', -GROSS, 4400, 4405)
    rows = _euer(db)
    assert rows.get(4400, 0) == 0
    assert rows.get(3806, 0) == 0 == _listed_sales_tax(db)
    assert _susa_deviations(db) == []


def test_a_reversal_alone_takes_net_and_tax_back(bank):
    db, account = bank
    _movement(db, account, '2026-03-20', -GROSS, 4400, 4405)
    rows = _euer(db)
    assert (rows.get(4400), rows.get(3806)) == (-(GROSS - TAX), -TAX)
    assert _listed_sales_tax(db) == -TAX
    assert _susa_deviations(db) == []


def test_the_same_accounts_with_a_negative_amount_are_a_payment(bank):
    """Konto Erlöskonto, Gegenkonto Wartekonto, Betrag und Steuer negativ: wirtschaftlich „Wartekonto an Erlöskonto“ – Erlös und Steuer kommen dazu."""
    db, account = bank
    _movement(db, account, '2026-03-05', GROSS, 4400, 4405, gross=-GROSS, tax=-TAX)
    rows = _euer(db)
    assert (rows.get(4400), rows.get(3806)) == (GROSS - TAX, TAX)
    assert _listed_sales_tax(db) == TAX
    assert _susa_deviations(db) == []


def test_a_reversal_under_a_cash_account_is_read_the_same_way(tmp_db):
    kasse = helpers.account_id(tmp_db, 'Kasse')
    raw_entry(tmp_db, '2026-03-20', 4400, 4405, GROSS, form='transfer', rate=0.19, tax=TAX, account=kasse)
    rows = _euer(tmp_db)
    assert (rows.get(4400), rows.get(3806)) == (-(GROSS - TAX), -TAX)


def test_the_payment_alone_is_read_as_before(bank):
    db, account = bank
    _movement(db, account, '2026-03-05', GROSS, 4405, 4400)
    rows = _euer(db)
    assert (rows.get(4400), rows.get(3806)) == (GROSS - TAX, TAX)
    assert _susa_deviations(db) == []


def test_a_reversal_in_another_year_takes_the_tax_back_in_its_own_year(bank):
    db, account = bank
    _movement(db, account, '2025-12-20', GROSS, 4405, 4400)
    _movement(db, account, '2026-01-10', -GROSS, 4400, 4405)
    assert _euer(db, ('2025-01-01', '2025-12-31')).get(3806) == TAX
    assert _euer(db).get(3806) == -TAX


@pytest.mark.parametrize('waiting, revenue, rate, tax', [(4405, 4400, 0.19, '19.00'), (4345, 4300, 0.07, '7.79')], ids=['19', '7'])
def test_every_waiting_account_counts(bank, waiting, revenue, rate, tax):
    db, account = bank
    _movement(db, account, '2026-03-05', GROSS, waiting, revenue, tax=minor(tax), rate=rate)
    _movement(db, account, '2026-03-20', -GROSS, revenue, waiting, tax=minor(tax), rate=rate)
    rows = _euer(db)
    assert rows.get(revenue, 0) == 0 and rows.get(3806, 0) == 0 == _listed_sales_tax(db)
    assert _susa_deviations(db) == []


def test_the_reconciliation_figure_of_the_advance_return_follows(bank):
    """``EuerTotals.vat_minor`` trägt dieselben Summanden wie die Zeile 3806 – auch den abgezogenen."""
    db, account = bank
    _movement(db, account, '2026-03-05', GROSS, 4405, 4400)
    _movement(db, account, '2026-03-20', -GROSS, 4400, 4405)
    conn = db._get_connection()
    try:
        cursor = conn.cursor()
        totals = db._euer_totals(cursor, db._euer_entries(cursor, *SPAN))
    finally:
        conn.close()
    assert (totals.vat_minor, totals.ust_total, totals.input_tax_minor) == (0, 0, 0)


def _advance_return(db, month):
    """Die Voranmeldung eines Monats: Kennzahl 81 je Konto, die Gründe unter „Nicht zugeordnet“, Kz 83 und die Abstimmung mit der EÜR."""
    report = db.get_ustva(2026, month, KIND_MONTH)
    check_invariants(report, month)
    accounts = [(line.number, line.count, line.base, line.tax) for line in report.figures[0].accounts]
    return accounts, [group.key for group in report.unassigned], report.prepayment, (report.recon_page, report.recon_euer, report.recon_difference)


def test_the_advance_return_takes_the_reversal_off_the_figure_of_its_payment(bank):
    """Zahlung und Rücknahme im selben Monat: Kennzahl 81 steht auf 0, nichts steht unter „Nicht zugeordnet“, die Abstimmung geht auf."""
    db, account = bank
    _paid_and_taken_back(db, account)
    assert _advance_return(db, 3) == ([(4400, 2, 0, 0)], [], 0, (0, 0, 0))


def test_a_reversal_in_a_later_month_makes_the_figure_negative_there_and_leaves_the_month_of_the_payment(bank):
    """Die Rücknahme mindert im Monat, in dem sie gebucht ist: Der Monat der Zahlung bleibt, der spätere trägt Kennzahl 81 mit Minuszeichen – beide Abstimmungen gehen auf."""
    db, account = bank
    _movement(db, account, '2026-03-05', GROSS, 4405, 4400)
    _movement(db, account, '2026-04-20', -GROSS, 4400, 4405)
    assert _advance_return(db, 3) == ([(4400, 1, GROSS - TAX, TAX)], [], TAX, (TAX, TAX, 0))
    assert _advance_return(db, 4) == ([(4400, 1, TAX - GROSS, -TAX)], [], -TAX, (-TAX, -TAX, 0))


def test_both_spellings_of_a_refund_give_the_same_advance_return(bank):
    """„Erlöskonto an Wartekonto“ mit positivem Betrag (so schreibt eine Quelle die Rücknahme) und „Wartekonto an Erlöskonto“ mit negativem (so schreibt die App die Erstattung)
    sind dieselbe Buchung: Die Voranmeldung zeigt für beide dieselben Zahlen, und die EÜR führt dieselbe Umsatzsteuer."""
    db, account = bank
    _movement(db, account, '2026-03-20', -GROSS, 4400, 4405)
    _movement(db, account, '2026-04-20', -GROSS, 4405, 4400, gross=-GROSS, tax=-TAX)
    assert _advance_return(db, 3) == _advance_return(db, 4) == ([(4400, 1, TAX - GROSS, -TAX)], [], -TAX, (-TAX, -TAX, 0))
    assert _euer(db, ('2026-03-01', '2026-03-31')).get(3806, 0) == _euer(db, ('2026-04-01', '2026-04-30')).get(3806, 0) == -TAX


@pytest.mark.parametrize('coa, counter', [(4400, 10000), (6885, 4405)], ids=['an-den-Debitor', 'Anlagenverkauf-an-Wartekonto'])
def test_what_the_statement_reads_differently_stays_unassigned_in_the_advance_return(bank, coa, counter):
    """„Erlöskonto an Debitor“ und 6884–6892 gegen ein Wartekonto liest die EÜR nicht als Rücknahme (Grenzen): Die Voranmeldung mindert dort keine Kennzahl."""
    db, account = bank
    _movement(db, account, '2026-03-20', -GROSS, coa, counter)
    accounts, reasons, _prepayment, _recon = _advance_return(db, 3)
    assert (accounts, reasons) == ([], ['transfer_other'])


def test_the_liquidity_statement_leaves_nothing_unassigned(bank):
    db, account = bank
    _paid_and_taken_back(db, account)
    report = db.get_liquidity(2026, 3, 'jahr')
    assert not any(liquidity_helpers.unassigned_of(report).values())


def test_the_waiting_accounts_are_stock_accounts_of_the_statement():
    """Der Zweig verlässt sich darauf: Ein Wartekonto ist kein Erlöskonto der EÜR und kein Zweckkonto (sonst liefe die Steuer über einen anderen Zweig)."""
    assert {number for number, _name in Database.OPEN_REVENUE_ACCOUNTS.values()} <= set(NEUTRAL_ACCOUNT_NUMBERS)


# ── Was sich nicht ändert ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_a_reversal_without_tax_changes_only_the_revenue(bank):
    db, account = bank
    _movement(db, account, '2026-03-20', -GROSS, 4400, 4405, tax=None, rate=None)
    rows = _euer(db)
    assert rows.get(4400) == -GROSS and 3806 not in rows


def test_revenue_against_the_debtor_is_read_as_before(bank):
    """„Erlöskonto an Debitor“ gehört nicht zu dieser Regel und liest sich wie zuvor: Der Nettobetrag geht vom Erlöskonto ab, die Steuer steht in keiner
    Zeile. Eine Grenze (die Liste bucht hier brutto), kein Ziel – ``docs/regeln/auswertungen.md``."""
    db, account = bank
    _movement(db, account, '2026-03-20', -GROSS, 4400, 10000)
    rows = _euer(db)
    assert rows.get(4400) == -(GROSS - TAX) and 3806 not in rows


def test_a_transfer_between_two_revenue_accounts_is_read_as_before(bank):
    db, account = bank
    _movement(db, account, '2026-03-20', GROSS, 4400, 4300)
    rows = _euer(db)
    assert (rows.get(4400), rows.get(4300), rows.get(3806)) == (-(GROSS - TAX), GROSS - TAX, TAX)


def test_revenue_against_an_expense_account_is_read_as_before(bank):
    """Ein Erlöskonto im Soll gegen ein Aufwandskonto: Die Steuer geht wie bisher in die Vorsteuer – nicht zusätzlich von der Umsatzsteuer ab."""
    db, account = bank
    _movement(db, account, '2026-03-20', -GROSS, 4400, 6300)
    rows = _euer(db)
    assert rows.get(4400) == -(GROSS - TAX) and rows.get(6300) == GROSS - TAX
    assert 3806 not in rows and rows.get(1406) == TAX


def test_a_free_reversal_is_not_read(bank):
    """Ohne Bankbewegung liest die EÜR die Umbuchung nicht – daran ändert sich nichts."""
    db, _account = bank
    raw_entry(db, '2026-03-20', 4400, 4405, GROSS, form='transfer', rate=0.19, tax=TAX)
    assert _euer(db) == {}
