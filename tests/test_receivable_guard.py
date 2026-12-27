# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Forderung, die die App zu einer Rechnung gebucht hat, folgt der Rechnung.

Datum, Betrag, Steuer, Konten, Währung und Beleg-Nr. ändert die Buchungsmaske nicht – sonst ginge das Debitorenkonto nach der Zahlung nicht mehr auf, und die Rechnung stünde trotzdem
als bezahlt da. Passt eine Forderung schon nicht mehr (aus einer älteren Version), lässt sie sich auf die Werte der Rechnung zurückstellen. Löschen lässt sie sich nur, solange nichts
an ihr hängt. Die Prüfliste nennt eine Forderung, die nicht zu ihrer Rechnung passt oder zu keiner mehr gehört.

Alle Namen, Nummern und Beträge sind erfundene Testwerte.
"""
import html
import re

import pytest

from server import handlers
from server.pages_transactions import PageTransactions
from tests.entry_form_roundtrip import drop_row, open_form
from tests.invoice_world import query_rows, run_sql, set_invoice_status, snapshot
from tests.test_invoice_refund import coa
from tests.test_invoice_storno import cancel, pay, sent, world                     # noqa: F401 – ``world`` ist eine Fixture
from tests.test_mixed_tax_bookings import mixed_sent

LOCKED = 'Das ist die Forderung der Rechnung {}. Datum, Betrag, Steuer, Konten, Währung und Beleg-Nr. gibt die Rechnung vor; sie lassen sich hier nicht ändern.'


def receivables(db, number='T-100'):
    return [found['ID'] for found in query_rows(db, "SELECT ID FROM Bookings WHERE DocumentNumber = ? AND EntryForm = 'transfer' AND ParentBooking_ID IS NULL ORDER BY ID", number)]


def form_of(db, booking, **changes):
    form, _ = open_form(db, booking)
    return {**form, **{name: [str(value)] for name, value in changes.items()}}


def refused(db, booking, message, **changes):
    before = snapshot(db)
    assert handlers.handle_add_transaction(db, form_of(db, booking, **changes)) == (400, message)
    assert snapshot(db) == before


CHANGES = {'date': '2026-06-08', 'amount': '200', 'tax_rate': '7', 'tax_amount': '18', 'currency': 'USD', 'document_nr': 'T-999', 'coa_id': 4400}


@pytest.mark.parametrize('field', CHANGES)
def test_the_mask_does_not_change_the_receivable_of_an_invoice(world, field):
    db = world.db
    sent(world)
    (booking,) = receivables(db)
    value = coa(db, CHANGES[field]) if field == 'coa_id' else CHANGES[field]
    refused(db, booking, LOCKED.format('T-100'), **{field: value})


def test_text_and_recipient_are_free(world):
    db = world.db
    sent(world)
    (booking,) = receivables(db)
    assert handlers.handle_add_transaction(db, form_of(db, booking, recipient='Pinsel', text='siehe Auftrag'))[0] == 303
    assert (db.get_booking_by_id(booking)[6], db.get_booking_by_id(booking)[15]) == ('Pinsel', 'siehe Auftrag')


def page_of(db, booking):
    return PageTransactions(db, edit_transaction_id=booking)


def notes(page):
    return [html.unescape(note) for note in re.findall(r'<p class="warnColor">(.*?)</p>', page)]


SAVE = '<input type="submit" value="Aktualisieren"'


def test_the_mask_says_why_and_offers_no_button(world):
    db, invoice = world.db, sent(world)
    page = page_of(db, receivables(db)[0])
    assert notes(page) == [LOCKED.format('T-100')] and SAVE not in page and 'Abbrechen' in page
    assert f'<a href="/invoice/edit?id={invoice}">Zur Rechnung</a>' in page


def test_a_receivable_that_no_longer_fits_can_be_set_right(world):
    db = world.db
    sent(world)
    (booking,) = receivables(db)
    run_sql(db, 'UPDATE Bookings SET Amount = 2000000 WHERE ID = ?', booking)
    page = page_of(db, booking)
    assert notes(page) == ['Das ist die Forderung der Rechnung T-100, sie passt aber nicht zu ihr. Richtig wären: Betrag 119,00.'] and SAVE in page
    refused(db, booking, LOCKED.format('T-100'), amount='150')
    assert handlers.handle_add_transaction(db, form_of(db, booking, amount='119'))[0] == 303
    assert db.get_booking_by_id(booking)[11] == 119 and notes(page_of(db, booking)) == [LOCKED.format('T-100')]


def test_each_rate_of_an_invoice_with_several_has_its_own_receivable(world):
    db = world.db
    mixed_sent(world)
    first, second = receivables(db, 'M-100')
    for booking in (first, second):
        refused(db, booking, LOCKED.format('M-100'), amount='120')
    run_sql(db, 'UPDATE Bookings SET Amount = 5000000 WHERE ID = ?', second)
    right = '53.5'
    refused(db, second, LOCKED.format('M-100'), amount='119')                                   # der Betrag des anderen Satzes
    assert handlers.handle_add_transaction(db, form_of(db, second, amount=right))[0] == 303


def test_the_counter_booking_of_a_credit_note_follows_it(world):
    db, invoice = world.db, sent(world)
    cancel(world, invoice, '2026-07-02')
    (counter,) = receivables(db, '26R001')
    refused(db, counter, 'Das ist die Gegenbuchung der Stornorechnung 26R001. Datum, Betrag, Steuer, Konten, Währung und Beleg-Nr. gibt die Stornorechnung vor; '
                         'sie lassen sich hier nicht ändern.', amount='-100')


def test_the_editor_of_the_bank_does_not_change_a_receivable_that_an_old_matching_attached(world):
    """Ein früherer Abgleich hat sie an die Bankbewegung gehängt: Unverändert speichern geht, ein anderer Betrag nicht, und mit dem ✕ steht sie wieder für sich."""
    db = world.db
    sent(world)
    (booking,) = receivables(db)
    bank = db.insert_booking('2026-07-01', 119, booking_type='bank', account_id=world.bank, recipient_client='Bau AG')
    run_sql(db, 'UPDATE Bookings SET ParentBooking_ID = ? WHERE ID = ?', bank, booking)
    form, _ = open_form(db, bank)
    assert form['split_id'][0] == str(booking) and handlers.handle_add_transaction(db, form)[0] == 303
    form, _ = open_form(db, bank)
    before = snapshot(db)
    assert handlers.handle_add_transaction(db, {**form, 'split_amount': ['100', *form['split_amount'][1:]]}) == (400, LOCKED.format('T-100')) and snapshot(db) == before
    run_sql(db, "UPDATE Bookings SET Currency = 'USD' WHERE ID = ?", booking)                    # die Rechnung lautet auf eine andere Währung als das Konto
    run_sql(db, "UPDATE Invoices SET Currency = 'USD'")
    form, _ = open_form(db, bank)
    assert handlers.handle_add_transaction(db, form)[0] == 303 and db.get_booking_by_id(booking)[12] == 'USD'
    assert handlers.handle_add_transaction(db, drop_row(form, str(booking)))[0] == 303 and receivables(db) == [booking]


def test_a_receivable_of_another_origin_keeps_its_date_and_its_tax(world):
    """Ein Textimport bucht sie zum Datum seiner Quelle und mit deren Steuer, zu erkennen am Text: Die Maske rät nicht, beides auf die Rechnung umzustellen. Der Betrag gilt für jede."""
    db = world.db
    sent(world)
    (booking,) = receivables(db)
    run_sql(db, "UPDATE Bookings SET Text = 'Forderung Auftrag 7', DateBooking = '2026-06-10', TaxRate = NULL, TaxAmount = NULL WHERE ID = ?", booking)
    assert notes(page_of(db, booking)) == [LOCKED.format('T-100')]
    run_sql(db, 'UPDATE Bookings SET Amount = 2000000 WHERE ID = ?', booking)
    assert notes(page_of(db, booking)) == ['Das ist die Forderung der Rechnung T-100, sie passt aber nicht zu ihr. Richtig wären: Betrag 119,00.']


@pytest.mark.parametrize('table, column', [('Bookings', 'TaxRate'), ('Bookings', 'TaxAmount'), ('Bookings', 'Amount'), ('Invoices', 'TaxRate'), ('Invoices', 'TaxAmount'), ('Invoices', 'SumGross')])
def test_text_in_a_number_column_breaks_neither_the_note_nor_the_deletion(world, table, column):
    """So etwas schreibt nur die SQL-Konsole. Am Satz ist es ein Wert, der nicht passt; an der Rechnung lässt sich nichts mehr vergleichen, und der Satz ist frei."""
    db, invoice = world.db, sent(world)
    (booking,) = receivables(db)
    run_sql(db, f"UPDATE {table} SET {column} = 'kaputt' WHERE ID = ?", booking if table == 'Bookings' else invoice)
    receivable = db.receivable_of(booking)
    assert (receivable and receivable.wrong) == ([{'TaxRate': 'Steuersatz 19 %', 'TaxAmount': 'Steuerbetrag 19,00', 'Amount': 'Betrag 119,00'}[column]] if table == 'Bookings' else None)
    assert delete(db, booking) == (303, '/transactions') and receivables(db) == []


@pytest.mark.parametrize('kind', ['Import', 'von-Hand', 'ohne-Rechnung'])
def test_a_receivable_the_app_did_not_book_stays_free(world, kind):
    db = world.db
    sent(world)
    (booking,) = receivables(db)
    column, value = {'Import': ('SourceGroup', 'G1'), 'von-Hand': ('CounterCOA_ID', coa(db, 4400)), 'ohne-Rechnung': ('DocumentNumber', 'X-1')}[kind]
    run_sql(db, f'UPDATE Bookings SET {column} = ? WHERE ID = ?', value, booking)
    assert notes(page_of(db, booking)) == []
    assert handlers.handle_add_transaction(db, form_of(db, booking, amount='200'))[0] == 303
    assert db.get_booking_by_id(booking)[11] == 200


# ── Löschen ──────────────────────────────────────────────────────────────────

def delete(db, booking):
    return handlers.handle_delete_transaction(db, booking)


def test_an_open_receivable_can_be_deleted_and_the_payment_books_without_it(world):
    db, invoice = world.db, sent(world)
    assert delete(db, receivables(db)[0]) == (303, '/transactions') and receivables(db) == []
    pay(world, invoice, 119)
    assert db.find_payment_inconsistencies() == []


def kept(db, booking, message):
    before = snapshot(db)
    assert delete(db, booking) == (303, '/transactions?err=' + handlers.quote(message, safe='')) and snapshot(db) == before


def test_a_receivable_with_a_payment_stays_until_the_payment_is_gone(world):
    db, invoice = world.db, sent(world)
    pay(world, invoice, 50)
    (booking,) = receivables(db)
    kept(db, booking, 'Das ist die Forderung der Rechnung T-100, und zu ihr gibt es Zahlungen. Sie lässt sich erst löschen, wenn die Zahlungen an der Rechnung entfernt sind.')
    db.unassign_invoice_payment(db.get_invoice_payments(invoice)[0][0])
    assert delete(db, booking) == (303, '/transactions')


def test_the_bookings_of_a_cancelled_invoice_stay(world):
    db, invoice = world.db, sent(world)
    cancel(world, invoice, '2026-07-02')
    kept(db, receivables(db)[0], 'Das ist die Forderung der Rechnung T-100, und zu ihr gibt es eine Stornorechnung. Sie lässt sich nicht löschen.')
    kept(db, receivables(db, '26R001')[0], 'Das ist die Gegenbuchung der Stornorechnung 26R001. Sie lässt sich nicht löschen.')


def second_receivable(db, first, **over):
    """Die Forderung noch einmal, mit anderen Werten in den genannten Spalten."""
    columns = 'DateBooking, RecipientClient, COA_ID, CounterCOA_ID, Amount, Currency, TaxRate, TaxAmount, Text, DocumentNumber, BookingType, EntryForm'
    run_sql(db, f'INSERT INTO Bookings ({columns}) SELECT {columns} FROM Bookings WHERE ID = ?', first)
    (added,) = [booking for booking in receivables(db) if booking > first]
    for column, value in over.items():
        run_sql(db, f'UPDATE Bookings SET {column} = ? WHERE ID = ?', value, added)
    return added


@pytest.mark.parametrize('source', [None, 'G1'], ids=['App', 'Import'])
def test_a_receivable_that_is_there_twice_is_not_locked(world, source):
    """Zweimal gebucht – von einer älteren Version, oder ein Import hat sie dazu gebracht: Eine genügt der Rechnung, die andere lässt sich löschen, und die übrige ist wieder gesperrt."""
    db, invoice = world.db, sent(world)
    pay(world, invoice, 119)
    (first,) = receivables(db)
    second = second_receivable(db, first, SourceGroup=source)
    assert notes(page_of(db, first)) == notes(page_of(db, second)) == []
    gone, stays = (first, second) if source else (second, first)
    assert delete(db, gone) == (303, '/transactions') and receivables(db) == [stays] and db.find_payment_inconsistencies() == []
    assert (delete(db, stays)[1] == '/transactions') is bool(source)                              # eine importierte Forderung ist nie gesperrt


@pytest.mark.parametrize('account, over', [(4345, {}), (4400, {'SourceGroup': 'G1'}), (4830, {'Amount': 50000, 'Text': 'Mahngebühr'})], ids=['falsches-Wartekonto', 'Import-auf-Erlös', 'Gebühr'])
def test_another_row_on_another_account_does_not_unlock_the_receivable(world, account, over):
    """Sie bucht zur selben Beleg-Nr. an Debitoren, aber ohne die echte Forderung ginge das Wartekonto nicht auf. Die andere Zeile lässt sich löschen."""
    db, invoice = world.db, sent(world)
    pay(world, invoice, 119)
    (first,) = receivables(db)
    second = second_receivable(db, first, CounterCOA_ID=coa(db, account), **over)
    assert notes(page_of(db, first)) == [LOCKED.format('T-100')] and notes(page_of(db, second)) == []
    assert delete(db, first)[1] != '/transactions' and delete(db, second) == (303, '/transactions')
    assert receivables(db) == [first] and db.find_payment_inconsistencies() == []


def test_a_receivable_for_a_rate_the_invoice_does_not_have_can_go(world):
    db = world.db
    invoice = mixed_sent(world)
    pay(world, invoice, 50)
    first, second = receivables(db, 'M-100')
    other = db.insert_booking('2026-06-07', 10, coa_id=db.get_booking_by_id(first)[8], counter_coa_id=db.resolve_open_revenue_coa(0), document_number='M-100', booking_type='entry',
                              entry_form='transfer')
    assert delete(db, other) == (303, '/transactions') and delete(db, first)[1] != '/transactions' and receivables(db, 'M-100') == [first, second]


# ── Prüfliste ────────────────────────────────────────────────────────────────

def found(db, invoice=None):
    return [(finding['category'], finding['invoice_number'], finding['text']) for finding in db.find_payment_inconsistencies(invoice)]


def test_the_check_names_a_receivable_that_does_not_fit_its_invoice(world):
    db, invoice, other = world.db, sent(world), sent(world, 'T-200')
    (booking,) = receivables(db)
    run_sql(db, 'UPDATE Bookings SET Amount = 2000000 WHERE ID = ?', booking)
    pay(world, invoice, 119)
    wrong = [('receivable_mismatch', 'T-100', f'Die Forderung (#{booking}) steht mit 200,00 € in den Büchern, die Rechnung lautet über 119,00 €.')]
    assert found(db) == found(db, invoice) == wrong and found(db, other) == []


def test_the_check_names_a_receivable_that_is_booked_twice_and_survives_a_broken_amount(world):
    db, invoice = world.db, sent(world)
    columns = 'DateBooking, COA_ID, CounterCOA_ID, Amount, Currency, TaxRate, TaxAmount, Text, DocumentNumber, BookingType, EntryForm'
    run_sql(db, f'INSERT INTO Bookings ({columns}) SELECT {columns} FROM Bookings WHERE ID = ?', receivables(db)[0])
    first, second = receivables(db)
    assert found(db, invoice) == [('receivable_mismatch', 'T-100', f'Die Forderung (#{first}, #{second}) steht mit 238,00 € in den Büchern, die Rechnung lautet über 119,00 €.')]
    run_sql(db, "UPDATE Bookings SET Amount = 'kaputt', DocumentNumber = 'X' WHERE ID = ?", second)
    assert [text for _category, _number, text in found(db)] == [f'Die Forderung #{second} (0,00 €) dieser Rechnung trägt die Beleg-Nr. „X“, zu der es keine Rechnung gibt.']


def test_the_check_names_a_receivable_without_an_invoice(world):
    db, invoice = world.db, sent(world)
    (booking,) = receivables(db)
    run_sql(db, "UPDATE Bookings SET DocumentNumber = 'T-1OO' WHERE ID = ?", booking)
    assert set_invoice_status(invoice, 'draft')[0] == 200 and set_invoice_status(invoice, 'sent')[0] == 200      # bucht die Forderung ein zweites Mal
    pay(world, invoice, 119)
    assert found(db) == [('receivable_without_invoice', 'T-100', f'Die Forderung #{booking} (119,00 €) dieser Rechnung trägt die Beleg-Nr. „T-1OO“, zu der es keine Rechnung gibt.')]
    assert found(db, invoice) == []                                                              # die Rechnungsseite sucht nicht im ganzen Bestand
    run_sql(db, 'UPDATE Bookings SET DocumentNumber = NULL WHERE ID = ?', booking)
    assert found(db)[0][2] == f'Die Forderung #{booking} (119,00 €) dieser Rechnung trägt keine Beleg-Nr.'


def test_a_receivable_of_an_invoice_with_several_rates_is_reported_once_and_per_rate(world):
    db = world.db
    mixed_sent(world)
    run_sql(db, 'UPDATE Bookings SET Amount = 5000000 WHERE ID = ?', receivables(db, 'M-100')[1])
    assert [category for category, _number, _text in found(db)] == ['rate_split_mismatch']


def test_the_check_is_silent_about_credit_notes_imports_and_several_rates(world):
    db, invoice = world.db, sent(world)
    cancel(world, invoice, '2026-07-02')
    mixed_sent(world)
    sent(world, 'T-300')
    run_sql(db, "UPDATE Bookings SET SourceGroup = 'G1', Amount = 1 WHERE ID = ?", receivables(db, 'T-300')[0])
    assert found(db) == []
