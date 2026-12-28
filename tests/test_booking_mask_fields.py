# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Felder der Buchungsmaske: Ein Betrag mit Bruchteilen eines Cents lässt sich berichtigen, und unverändert gespeichert bleibt jede Spalte, wie sie ist.

Ein Zahlenfeld zählt seine Schritte vom gezeigten Wert aus: Mit Cent-Schritten nimmt es nach −33,3333 kein −33,33 mehr an, der Browser schickt das Formular nicht ab.
Alle Werte sind erfunden.
"""
import pytest

from server.pages_transactions import PageTransactions
from tests.dom_helpers import Dom
from tests.entry_form_helpers import bank_account, coa, execute, query
from tests.entry_form_roundtrip import adopt_row, open_form, submit
from tests.page_js import NO_NODE, use_page

DAY = '2026-03-04'


@pytest.fixture
def giro(tmp_db):
    return bank_account(tmp_db, 'Masken-Bank', 1800)


def entry(db, amount=-119, text='Satz', **fields):
    return db.insert_booking(DAY, amount, booking_type='entry', coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800), text=text, **fields)


def columns(db, booking):
    return query(db, 'SELECT * FROM Bookings WHERE ID = ?', (booking,))[0]


@pytest.mark.parametrize('amount, step', [('-33.3333', '0.0001'), ('-33.33', '0.01')])
def test_the_step_fits_the_shown_amount(tmp_db, giro, amount, step):
    single = entry(tmp_db, float(amount), tax_rate=0.19, tax_amount=-5.3222 if step == '0.0001' else -5.32)
    bank = tmp_db.insert_booking(DAY, float(amount), account_id=giro, booking_type='bank', text='Bewegung')
    dom = Dom(PageTransactions(tmp_db, edit_transaction_id=single))
    assert [dom.one('input', name=name)['step'] for name in ('amount', 'tax_amount')] == [step, step] and dom.one('input', name='amount')['value'] == amount
    assert Dom(PageTransactions(tmp_db, edit_transaction_id=bank)).one('input', name='amount')['step'] == step
    assert Dom(PageTransactions(tmp_db)).one('input', name='amount')['step'] == '0.01'


@NO_NODE
def test_fractions_can_be_corrected(server_port, auto_login, tmp_path):
    db = auto_login.db
    bank_account(db, 'Masken-Bank', 1800)
    booking = entry(db, -33.3333)
    out = use_page(tmp_path, server_port, f'/transactions/edit?id={booking}', "set('amount', '-33.33'); out.fine = $('amount').checkValidity();")
    assert out['fine'] is True


@NO_NODE
@pytest.mark.parametrize('kind', ['Satz', 'neu'])
def test_the_number_can_be_typed_where_there_is_no_editor(server_port, auto_login, tmp_path, kind):
    db = auto_login.db
    bank_account(db, 'Masken-Bank', 1800)
    path = f'/transactions/edit?id={entry(db)}' if kind == 'Satz' else '/transactions'
    out = use_page(tmp_path, server_port, path, "const field = document.querySelector('form[action=\"/transactions/add\"]').elements['document_nr']; set(field, 'B-2'); out.value = field.value;")
    assert out['errors'] == [] and out['value'] == 'B-2'


@pytest.mark.parametrize('fields', [dict(tax_rate=0.0, tax_amount=0.0), dict(tax_rate=0.0), dict(tax_rate=0.19, tax_amount=-19), {}, dict(document_number=' B 1 ', recipient_client=' Firma  Muster ')],
                         ids=['0 % und 0,00', '0 %', '19 %', 'ohne Steuer', 'Leerraum'])
def test_saved_unchanged_nothing_changes(tmp_db, giro, fields):
    booking = entry(tmp_db, **fields)
    before = columns(tmp_db, booking)
    submit(tmp_db, open_form(tmp_db, booking)[0])
    assert columns(tmp_db, booking) == before


def test_a_row_of_the_editor_keeps_its_number_too(tmp_db, giro):
    bank = tmp_db.insert_booking(DAY, -119, account_id=giro, booking_type='bank', text='Bewegung')
    row = entry(tmp_db, parent_booking_id=bank, document_number=' B 1 ')
    before = columns(tmp_db, row)
    post = open_form(tmp_db, bank)[0]
    submit(tmp_db, post)
    assert columns(tmp_db, row) == before
    submit(tmp_db, {**open_form(tmp_db, bank)[0], 'split_docnr': [' B 2 ' if number else '' for number in post['split_docnr']]})
    assert query(tmp_db, 'SELECT DocumentNumber FROM Bookings WHERE ID = ?', (row,)) == [('B 2',)]


@pytest.mark.parametrize('text', ['Rechnung 4711\nMiete September', 'Rechnung 4711 \r\n Miete September'], ids=['LF', 'CR LF'])
def test_a_text_of_several_lines_stays(tmp_db, giro, text):
    """Der Import eines Kontoauszugs speichert den Verwendungszweck mit Umbrüchen. Das Feld einer Zeile nimmt keinen an, und das der Maske schickt ihn als CR LF: beides keine Änderung."""
    bank = tmp_db.insert_booking(DAY, -119, account_id=giro, booking_type='bank', text=text, recipient_client='Firma\nMuster')
    entry(tmp_db, parent_booking_id=bank, text=text, recipient_client='Firma\nMuster', document_number='B\n1')
    single, free = entry(tmp_db, text=text, recipient_client='Firma\nMuster', document_number='B\n1'), entry(tmp_db, -10, text=text, document_number='B\n2')
    before = query(tmp_db, 'SELECT * FROM Bookings')
    for booking in (bank, single):
        post, _options = open_form(tmp_db, booking)
        assert '4711 Miete' in post['split_text'][0] if booking == bank else post['recipient'] == ['Firma Muster']
        submit(tmp_db, post)
        assert query(tmp_db, 'SELECT * FROM Bookings') == before
    post, options = open_form(tmp_db, bank)
    (option,) = [option for option in options if option['value'] == str(free)]
    submit(tmp_db, adopt_row(post, option))
    assert query(tmp_db, 'SELECT Text, DocumentNumber, ParentBooking_ID FROM Bookings WHERE ID = ?', (free,)) == [(text, 'B\n2', bank)]


def test_a_changed_text_keeps_its_lines(tmp_db, giro):
    booking = entry(tmp_db)
    submit(tmp_db, {**open_form(tmp_db, booking)[0], 'text': ['eins\r\nzwei']})
    submit(tmp_db, {'date': [DAY], 'amount': ['-10'], 'account': [str(giro)], 'text': ['drei\r\nvier']})
    assert query(tmp_db, 'SELECT Text FROM Bookings') == [('eins\nzwei',), ('drei\nvier',)]


def test_a_cleared_tax_is_cleared(tmp_db, giro):
    booking = entry(tmp_db, tax_rate=0.19, tax_amount=-19)
    submit(tmp_db, {**open_form(tmp_db, booking)[0], 'tax_rate': [''], 'tax_amount': ['']})
    assert query(tmp_db, 'SELECT TaxRate, TaxAmount FROM Bookings') == [(None, None)]


@pytest.mark.parametrize('kind', ['Satz', 'Bewegung', 'neu'])
def test_the_space_around_number_and_recipient_goes(tmp_db, giro, kind):
    """Beides vergleicht die App mit anderen Buchungen; auch der Buchungssatz-Editor nimmt den Rand seiner Nummern weg."""
    if kind == 'neu':
        post = {'date': [DAY], 'amount': ['-10'], 'account': [str(giro)], 'text': [' Text ']}
    else:
        booking = entry(tmp_db) if kind == 'Satz' else tmp_db.insert_booking(DAY, -10, account_id=giro, booking_type='bank', text=' Text ', recipient_client='Alt')
        post = open_form(tmp_db, booking)[0]
    submit(tmp_db, {**post, 'document_nr': [' 26B 9\t'], 'recipient': ['  Firma  Muster ']})
    assert query(tmp_db, 'SELECT DocumentNumber, RecipientClient FROM Bookings') == [('26B 9', 'Firma  Muster')]


def test_only_a_changed_value_is_trimmed(tmp_db, giro):
    """Der Name aus dem Kontoauszug steht im Bestand mit einem Leerzeichen am Ende: Wer nur den Text ändert, ändert ihn nicht – und seine Sätze behalten ihn auch."""
    bank = tmp_db.insert_booking(DAY, -10, account_id=giro, booking_type='bank', text='alt', recipient_client='Firma ')
    execute(tmp_db, 'UPDATE Bookings SET DocumentNumber = ? WHERE ID = ?', (' B-1', bank))
    submit(tmp_db, {**open_form(tmp_db, bank)[0], 'text': ['neu']})
    assert query(tmp_db, 'SELECT Text, RecipientClient, DocumentNumber FROM Bookings') == [('neu', 'Firma ', ' B-1')]
