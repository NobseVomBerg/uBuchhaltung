# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Hinweistext der Zelle „SKR“ in der Buchungsliste: beide Konten eines Satzes als „Soll an Haben“.

* **Rein** (``sides_title``, ``_skr_cell``): Die Erwartungen stehen in der Buchhaltung, nicht im Code – Geldkonto vorne, Zweckkonto vorne und
  Umbuchung, je mit positivem und negativem Betrag; dazu die Gegenprobe gegen die Lesart des Exports (``ledger_form``, ``coa_in_soll``). Fehlt
  eine Seite, ist ein Konto unbekannt oder der Betrag keine Zahl, bleibt der Text leer. Die Zelle maskiert den Text.
* **Liste** (``PageTransactions``): Der Hinweis steht an der Zelle „SKR“ der Einzelzeile, der Kindzeile und der zusammengeführten Zeile einer
  Bankbewegung mit einem Satz; die Kopfzeile eines Splits zeigt weiter nur „Split n×“. Ein Kontoname mit Markup erscheint maskiert.

Alle Namen, Nummern und Beträge sind erfundene Testwerte; ein „heute“ steht nie da.
"""
from decimal import Decimal

import pytest

from db.matching import FORM_LIQUID_FIRST, FORM_PURPOSE_FIRST, FORM_TRANSFER, coa_in_soll, ledger_form
from server.pages_transactions import PageTransactions, _skr_cell, sides_title
from tests.entry_form_helpers import execute, query
from tests.liquidity_helpers import two_banks
from tests.susa_helpers import coa, mask
from tests.test_receivable_row import DOCNR, FIRST_DAY, LAST_DAY, SKR, TEXT, Table

LABELS = {1: '1800 Bank', 2: '6815 Bürobedarf', 3: '4400 Erlöse', 4: '4405 Wartekonto', 5: '10000 Debitoren'}
LIQUID = {1}
DAY = '2026-03-04'


def _title(form, coa_id, counter_id, amount):
    return sides_title(form, coa_id, counter_id, amount, LABELS, LIQUID)


# ══ A. Rein ══════════════════════════════════════════════════════════════════
CASES = [
    pytest.param(FORM_LIQUID_FIRST, 1, 3, Decimal('10'), '1800 Bank an 4400 Erlöse', id='geldkonto-vorne-plus'),
    pytest.param(FORM_LIQUID_FIRST, 1, 3, Decimal('-10'), '4400 Erlöse an 1800 Bank', id='geldkonto-vorne-minus'),
    pytest.param(FORM_PURPOSE_FIRST, 2, 1, Decimal('-23.80'), '6815 Bürobedarf an 1800 Bank', id='zweckkonto-vorne-ausgabe'),
    pytest.param(FORM_PURPOSE_FIRST, 2, 1, Decimal('23.80'), '1800 Bank an 6815 Bürobedarf', id='zweckkonto-vorne-erstattung'),
    pytest.param(FORM_TRANSFER, 4, 3, Decimal('10'), '4405 Wartekonto an 4400 Erlöse', id='umbuchung-plus'),
    pytest.param(FORM_TRANSFER, 4, 3, Decimal('-10'), '4400 Erlöse an 4405 Wartekonto', id='umbuchung-minus'),
    pytest.param(FORM_TRANSFER, 4, 5, Decimal('10'), '4405 Wartekonto an 10000 Debitoren', id='umbuchung-debitoren'),
    pytest.param(FORM_TRANSFER, 4, 3, Decimal('0'), '4405 Wartekonto an 4400 Erlöse', id='betrag-null-wie-plus'),
    pytest.param(None, 2, 1, Decimal('-23.80'), '6815 Bürobedarf an 1800 Bank', id='ohne-form-wie-zweckkonto-vorne'),
]


@pytest.mark.parametrize('form, coa_id, counter_id, amount, expected', CASES)
def test_sides_are_read_as_debit_and_credit(form, coa_id, counter_id, amount, expected):
    """Soll und Haben stehen so, wie die Buchhaltung sie liest."""
    assert _title(form, coa_id, counter_id, amount) == expected


@pytest.mark.parametrize('form, coa_id, counter_id, amount, expected', CASES)
def test_the_field_account_stands_left_exactly_when_the_export_puts_it_in_the_debit(form, coa_id, counter_id, amount, expected):
    """Das Konto links von „ an “ ist das Feld „Konto“ genau dann, wenn der Export es ins Soll stellt."""
    _form, side = ledger_form(form, coa_id, counter_id, LIQUID)
    left = expected.split(' an ')[0]
    assert (left == LABELS[coa_id]) is coa_in_soll(amount >= 0, side)


@pytest.mark.parametrize('coa_id, counter_id, amount', [
    (None, 3, Decimal('1')), (1, None, Decimal('1')), (0, 3, Decimal('1')), (1, 0, Decimal('1')),
    (99, 3, Decimal('1')), (1, 99, Decimal('1')),
    (1, 3, True), (1, 3, False), (1, 3, None), (1, 3, '12'), (1, 3, float('nan'))])
def test_the_title_is_empty_when_nothing_can_be_said(coa_id, counter_id, amount):
    assert _title(FORM_LIQUID_FIRST, coa_id, counter_id, amount) == ''


@pytest.mark.parametrize('amount', [Decimal('12.50'), 12, 12.5])
def test_decimal_int_and_float_are_numbers(amount):
    assert _title(FORM_LIQUID_FIRST, 1, 3, amount) == '1800 Bank an 4400 Erlöse'


def test_the_cell_masks_the_title():
    cell = _skr_cell('6815', "a'b<c>&")
    assert cell.startswith("<td title='") and cell.endswith("'>6815</td>")
    inner = cell[len("<td title='"):-len("'>6815</td>")]
    assert "'" not in inner and '<' not in inner and '>' not in inner
    assert '&' not in inner.replace('&amp;', '').replace('&lt;', '').replace('&gt;', '').replace('&#x27;', '').replace('&#39;', '').replace('&quot;', '')


def test_the_cell_without_a_title_has_no_title_attribute():
    assert _skr_cell('6815', '') == '<td>6815</td>'


# ══ B. Die Liste ═════════════════════════════════════════════════════════════
def _label(db, number):
    coa_id = coa(db, number)
    assert coa_id is not None, number
    number_, name = query(db, 'SELECT AccountNumber, Name FROM ChartOfAccounts WHERE ID = ?', (coa_id,))[0]
    return f'{number_} {name}'


def _table(db):
    return Table(PageTransactions(db, date_from=FIRST_DAY, date_to=LAST_DAY))


def _titles(row):
    return row.cells[SKR].attrs.get('title')


def _row_by_doc(table, doc):
    found = [row for row in table.data_rows() if row.cells[DOCNR].text == doc]
    assert len(found) == 1, (doc, len(found))
    return found[0]


def test_the_merged_row_of_a_bank_movement_with_one_entry_carries_the_title(tmp_db):
    two_banks(tmp_db)
    mask(tmp_db, 'Probe-Giro', 6815, '-23.80', DAY, document='M-1')
    rows = [row for row in _table(tmp_db).data_rows() if row.cells[DOCNR].text == 'M-1']
    assert len(rows) == 2                      # die zusammengeführte Zeile und die (verborgene) Kindzeile
    for row in rows:
        assert _titles(row) == f"{_label(tmp_db, 6815)} an {_label(tmp_db, 1800)}"
        assert row.cells[SKR].text == '6815'


def test_the_header_of_a_split_shows_the_counter_and_no_title_and_each_child_its_own(tmp_db):
    two_banks(tmp_db)
    account = query(tmp_db, "SELECT ID FROM Accounts WHERE Name = 'Probe-Giro'")[0][0]
    bank = tmp_db.insert_booking(DAY, Decimal('-30.00'), account_id=account, booking_type='bank', recipient_client='Papier Peters')
    for number, amount, doc in ((6815, '-10.00', 'S-1'), (4400, '-20.00', 'S-2')):
        tmp_db.insert_booking(DAY, Decimal(amount), coa_id=coa(tmp_db, number), counter_coa_id=coa(tmp_db, 1800), booking_type='entry',
                              parent_booking_id=bank, document_number=doc, text='Teil ' + doc)
    table = _table(tmp_db)
    [header] = [row for row in table.data_rows() if row.cells[SKR].text.startswith('Split')]
    assert header.cells[SKR].text == 'Split 2×' and ' an ' not in (_titles(header) or '')
    assert _titles(_row_by_doc(table, 'S-1')) == f"{_label(tmp_db, 6815)} an {_label(tmp_db, 1800)}"
    assert _titles(_row_by_doc(table, 'S-2')) == f"{_label(tmp_db, 4400)} an {_label(tmp_db, 1800)}"


def test_a_standalone_transfer_carries_the_title(tmp_db):
    tmp_db.insert_booking(DAY, Decimal('10.00'), coa_id=coa(tmp_db, 4405), counter_coa_id=coa(tmp_db, 4400), booking_type='entry',
                          document_number='U-1', text='Umbuchung')
    row = _row_by_doc(_table(tmp_db), 'U-1')
    assert _titles(row) == f"{_label(tmp_db, 4405)} an {_label(tmp_db, 4400)}"


def test_an_entry_without_a_counter_account_has_no_title(tmp_db):
    tmp_db.insert_booking(DAY, Decimal('-5.00'), coa_id=coa(tmp_db, 6815), booking_type='entry', document_number='L-1', text='Lose')
    assert _titles(_row_by_doc(_table(tmp_db), 'L-1')) is None


def test_an_account_name_with_markup_is_masked_in_the_title(tmp_db):
    execute(tmp_db, 'UPDATE ChartOfAccounts SET Name = ? WHERE ID = ?', ("<b>x'y</b>", coa(tmp_db, 4405)))
    tmp_db.insert_booking(DAY, Decimal('10.00'), coa_id=coa(tmp_db, 4405), counter_coa_id=coa(tmp_db, 4400), booking_type='entry',
                          document_number='U-2', text='Umbuchung')
    page = PageTransactions(tmp_db, date_from=FIRST_DAY, date_to=LAST_DAY)
    assert '<b>x' not in page
    assert "<b>x'y</b>" in (_titles(_row_by_doc(Table(page), 'U-2')) or '')