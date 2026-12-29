# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Liste der Buchungen: Filterleiste, Farbe der Zeilen, Aufklappen, Bearbeiten und Löschen.

* Der Filter zeigt, was er sagt: Vorgewählt ist keine Währung, 0 ist ein Betrag, die Suche liest auch den Text des einen Satzes unter einer Bewegung, und nach einem Import
  gilt er weiter.
* Grün hinterlegt ist nur, was vollständig gebucht ist – wie das Abzeichen daneben.
* Die Teilbuchungen einer Zeile entstehen erst beim Aufklappen; bis dahin sind sie Text, den der Browser nicht zu Elementen macht.
* Der Stift holt nur die Maske, nicht noch einmal die ganze Liste. Er ist ein Verweis: Mit der Strg-Taste öffnet der Browser einen neuen Tab.
* Klick, Hinweistext und Suche hängen an der Tabelle, nicht an jeder Zeile – sie trägt nichts doppelt.
* Jede Bankbewegung lässt sich löschen, auch mit mehreren Sätzen; die Rückfrage nennt, was mitgeht.

Die Seite läuft mit ihrem Skript (``tests/page_js.py``). Alle Namen und Werte sind erfunden.
"""
import re

import pytest

from server.handlers import link_booking_to_invoice_capped
from server.pages_transactions import PageTransactions
from tests.dom_helpers import Dom, expanded
from tests.entry_form_helpers import bank_account, coa, execute, query
from tests.page_js import NO_NODE, use_page
from tests.test_document_page_layout import rule

DAY = '2026-03-04'
LIST = '/transactions?from=2026-01-01&to=2026-12-31'
SHOWN = "document.querySelectorAll('.transaction-row').filter(row => row.style.display !== 'none').map(row => row.children[2].textContent)"


@pytest.fixture
def giro(tmp_db):
    return bank_account(tmp_db, 'Listen-Bank', 1800)


def movement(db, account, amount, text='Bewegung', rows=(), **extra):
    """Eine Bankbewegung mit den Sätzen ``rows``: ``(Betrag, Konto oder None, Text)``."""
    bank = db.insert_booking(DAY, amount, account_id=account, booking_type='bank', text=text, recipient_client='Firma Muster', **extra)
    for value, number, row_text in rows:
        db.insert_booking(DAY, value, booking_type='entry', parent_booking_id=bank, coa_id=coa(db, number), counter_coa_id=coa(db, 1800), text=row_text)
    return bank


def row_of(db, booking):
    """Die Zeile einer Buchung in der Liste (auch eine Kindzeile)."""
    page = PageTransactions(db, date_from='2026-01-01', date_to='2026-12-31')
    (row,) = [row for row in re.findall(r"<tr class='(?:transaction|child)-row.*?</tr>", page, re.S) if f"href='/transactions/edit?id={booking}'" in row]
    return row


def question(row):
    """Der Text der Rückfrage am Papierkorb, wie der Browser ihn liest."""
    (link,) = [link for link in Dom(row).all('a') if link.get('title') == 'Löschen']
    assert (link['data-id'],) == tuple(address['href'].rpartition('=')[2] for address in Dom(row).all('a') if '/edit?' in address['href'])
    return link['data-ask']


# ── Die Filterleiste ─────────────────────────────────────────────────────────

@pytest.fixture
def filtered(server_port, auto_login, tmp_path):
    db = auto_login.db
    account = bank_account(db, 'Filter-Bank', 1800)
    movement(db, account, -119, 'Papier', [(-119, 6815, 'Heftklammern')], document_number='B-2026-0017')
    movement(db, account, -50, 'Server', currency='USD')
    movement(db, account, 0, 'Abschluss')
    movement(db, account, 80, 'Erstattung', [(50, 6815, 'Kopierpapier'), (30, 6815, 'Toner')])
    return lambda program='': use_page(tmp_path, server_port, LIST, program + f'out.shown = {SHOWN}.map(text => text.split(" ")[0]).sort();')


@NO_NODE
def test_the_list_starts_with_everything_and_the_search_finds_every_currency(filtered):
    everything = ['Abschluss', 'Erstattung', 'Papier', 'Server']
    assert filtered("out.currency = $('currencyFilter').value;") | {'errors': [], 'posts': [], 'went': []} == {'currency': '', 'shown': everything, 'errors': [], 'posts': [], 'went': []}
    assert filtered("set('txSearch', 'server');")['shown'] == ['Server']
    assert filtered("set('currencyFilter', 'EUR');")['shown'] == ['Abschluss', 'Erstattung', 'Papier']


@NO_NODE
@pytest.mark.parametrize('fields, shown', [
    ({'minAmount': '0'}, ['Abschluss', 'Erstattung']), ({'maxAmount': '0'}, ['Abschluss', 'Papier', 'Server']), ({'minAmount': '0', 'maxAmount': '0'}, ['Abschluss']),
    ({'minAmount': '-50'}, ['Abschluss', 'Erstattung', 'Server']), ({'minAmount': ''}, ['Abschluss', 'Erstattung', 'Papier', 'Server'])],
    ids=['ab 0', 'bis 0', 'genau 0', 'ab -50', 'leer'])
def test_zero_is_an_amount(filtered, fields, shown):
    assert filtered(''.join(f"set('{name}', '{value}');" for name, value in fields.items()))['shown'] == shown


@NO_NODE
@pytest.mark.parametrize('text, shown', [('heftklammern', ['Papier']), ('papier', ['Erstattung', 'Papier']), ('toner', ['Erstattung']), ('muster', ['Abschluss', 'Erstattung', 'Papier', 'Server'])])
def test_the_search_reads_the_rows_under_a_movement(filtered, text, shown):
    assert filtered(f"set('txSearch', '{text}');")['shown'] == shown


@NO_NODE
def test_the_filter_stays_after_the_list_was_loaded_again(filtered):
    """Nach einem Import holt die Seite die Liste neu, der Suchtext bleibt stehen."""
    out = filtered("""
        set('txSearch', 'server'); DOMParser = class { parseFromString() { return {getElementById: () => null}; } };
        document.querySelectorAll('.transaction-row').forEach(row => { row.style.display = ''; }); refreshTable(); await settled();
    """)
    assert out['shown'] == ['Server']


# ── Aufklappen ───────────────────────────────────────────────────────────────
ROW = "const row = text => document.querySelectorAll('.transaction-row').find(row => row.children[2].textContent === text);"
BELOW = "const below = () => document.querySelectorAll('.child-row').map(row => row.children[2].textContent);"


@NO_NODE
def test_the_rows_below_a_movement_exist_only_while_it_is_open(filtered):
    out = filtered(ROW + BELOW + """
        out.start = below(); click(row('Erstattung').children[0]); out.open = below(); out.sign = row('Erstattung').querySelector('.split-toggle-icon').textContent;
        out.order = document.querySelectorAll('#transactionsTable tr').map(row => row.children[2].textContent).filter(text => ['Erstattung', 'Kopierpapier', 'Toner'].includes(text));
        click(row('Erstattung').children[0]); out.closed = below(); out.after = row('Erstattung').querySelector('.split-toggle-icon').textContent;
    """)
    assert (out['start'], out['open'], out['closed']) == ([], ['Kopierpapier', 'Toner'], []) and (out['sign'], out['after']) == ('▼', '▶')
    assert out['order'] == ['Erstattung', 'Kopierpapier', 'Toner']


@NO_NODE
def test_a_movement_with_one_row_opens_at_its_sign_only(filtered):
    """Ihre Zeile zeigt den einen Satz schon selbst; der Klick auf sie bleibt frei."""
    out = filtered(ROW + BELOW + "click(row('Papier').children[0]); out.row = below(); click(row('Papier').querySelector('.split-toggle-icon')); out.sign = below();")
    assert (out['row'], out['sign']) == ([], ['Heftklammern'])


@NO_NODE
def test_a_row_the_filter_hides_takes_its_open_rows_with_it(filtered):
    out = filtered(ROW + BELOW + """
        click(row('Erstattung').children[0]); click(row('Papier').querySelector('.split-toggle-icon')); set('txSearch', 'toner'); out.kept = below();
        set('txSearch', 'server'); out.hidden = below(); set('txSearch', ''); out.back = below(); out.sign = row('Erstattung').querySelector('.split-toggle-icon').textContent;
    """)
    assert (out['kept'], out['hidden'], out['back'], out['sign']) == (['Kopierpapier', 'Toner'], [], [], '▶')


def test_rows_below_a_row_are_text_until_then(tmp_db, giro):
    """Der Browser legt für sie kein Element an, bis jemand aufklappt: Das spart bei jedem Laden. Ein Wert kann den Text nicht vorzeitig beenden. Es ist EIN Text für die ganze
    Liste, hinter ihrer letzten Zeile: An jedem ``</script>`` hält der Browser beim Lesen an, und bei tausend Texten zwischen den Zeilen dauert das Laden ein Mehrfaches."""
    movement(tmp_db, giro, -119, 'Papier', [(-100, 6815, '</script><b>a'), (-19, 6815, '<!--<script>b')]), movement(tmp_db, giro, -50, 'Eins', [(-50, 6815, 'c')])
    page = PageTransactions(tmp_db, date_from='2026-01-01', date_to='2026-12-31')
    ((shown, block),) = re.findall(r"<table id='transactionsTable'>(.*?</tr>)<script type='text/html'>(.*?)</script></table>", page, re.S)
    assert "class='child-row'" not in shown and [tag for tag, _attrs in Dom(block).tags].count('tr') == 3
    assert '<b>' not in block and '<!--' not in block and block.endswith('</tr>')


def test_a_list_without_rows_below_carries_no_text(tmp_db, giro):
    movement(tmp_db, giro, -119, 'Papier')
    assert "<script type='text/html'>" not in PageTransactions(tmp_db, date_from='2026-01-01', date_to='2026-12-31')


@NO_NODE
def test_after_an_import_the_rows_below_are_those_of_the_new_list(filtered):
    """``refreshTable`` tauscht den Inhalt der Tabelle: Danach gilt der Text der neuen Liste."""
    out = filtered(ROW + BELOW + """
        click(row('Erstattung').children[0]); click(row('Erstattung').children[0]);
        const text = document.querySelector('#transactionsTable script'), fresh = document.createElement('script'); fresh.type = 'text/html'; fresh.textContent = text.textContent.replaceAll('Toner', 'Tinte');
        text.after(fresh); text.remove(); click(row('Erstattung').children[0]); out.below = below();
    """)
    assert out['below'] == ['Kopierpapier', 'Tinte']


# ── Bearbeiten ───────────────────────────────────────────────────────────────
PENCIL = ROW + "const pencil = text => row(text).querySelectorAll('a')[0]; const mask = () => named('text') && document.querySelector('textarea').value;"


@NO_NODE
def test_the_pencil_fetches_the_mask_and_leaves_the_list_alone(filtered):
    out = filtered(PENCIL + """
        const list = row('Server'), address = pencil('Server').getAttribute('href'); out.before = mask();
        out.stopped = click(pencil('Server')).defaultPrevented; await settled();
        out.mask = mask(); out.same = row('Server') === list; out.fetched = fetched(); out.wanted = [address + '&part=form']; out.address = location.pathname + location.search === address;
        out.works = typeof suggestAppendRow;
    """)
    assert out['stopped'] and out['same'] and out['address'] and out['went'] == [] and (out['before'], out['mask'], out['works']) == ('', 'Server', 'function')
    assert out['fetched'] == out['wanted']


@NO_NODE
def test_the_pencil_of_a_row_that_opens_on_a_click_only_edits(filtered):
    out = filtered(PENCIL + BELOW + "click(pencil('Erstattung')); await settled(); out.below = below(); out.mask = mask();")
    assert (out['below'], out['mask']) == ([], 'Erstattung')


@NO_NODE
@pytest.mark.parametrize('key', ['ctrlKey', 'metaKey', 'shiftKey'])
def test_with_a_key_the_browser_opens_the_mask_elsewhere(filtered, key):
    out = filtered(PENCIL + f"out.stopped = click(pencil('Server'), {{{key}: true}}).defaultPrevented; await settled(); out.fetched = fetched();")
    assert (out['stopped'], out['fetched'], out['went']) == (False, [], [])


@NO_NODE
def test_the_pencil_of_a_row_below_works_like_any_other(filtered):
    out = filtered(PENCIL + """
        click(row('Erstattung').children[0]); const toner = document.querySelectorAll('.child-row')[1]; click(toner.querySelectorAll('a')[0]); await settled(); out.mask = mask();
        click(toner.querySelectorAll('a')[1]); out.asked = asked();
    """)
    assert out['mask'] == 'Toner' and re.fullmatch(r'Buchung #\d+ wirklich löschen\?', out['asked'])


# ── Was eine Zeile trägt ─────────────────────────────────────────────────────

def test_a_row_carries_no_script_and_nothing_twice(tmp_db, giro):
    """Bei tausend Zeilen zählt jedes Attribut: kein Skript an einer Zeile, kein Hinweistext, der nur den Text der Zelle wiederholt, kein Suchtext, den die Zelle schon zeigt."""
    movement(tmp_db, giro, -119, 'Papier'), movement(tmp_db, giro, -50, 'Eins', [(-50, 6815, 'Eins')]), movement(tmp_db, giro, 80, 'Zwei', [(50, 6815, 'a'), (30, 6815, 'b')])
    tmp_db.insert_booking(DAY, -10, booking_type='entry', coa_id=coa(tmp_db, 6815), counter_coa_id=coa(tmp_db, 1800), text='Einzeln', recipient_client='Firma Muster')
    page = PageTransactions(tmp_db, date_from='2026-01-01', date_to='2026-12-31')
    table = expanded(page[page.index("<table id='transactionsTable'>"):])
    table = table[:table.index('</table>')]
    assert table.count('<tr') == 1 + 4 + 3 and "data-click" not in table and "data-change" not in table
    assert [found.group(0) for found in re.finditer(r"<td[^>]* title='([^']*)'[^>]*>\1<", table)] == []
    rows = {Dom(row).tags[0][1].get('data-text'): Dom(row).tags[0][1] for row in re.findall(r"<tr class='transaction-row.*?</tr>", table, re.S)}
    assert sorted(rows, key=str) == [None, 'Zwei a b'] and all('data-recipient' not in attributes for attributes in rows.values())


@NO_NODE
def test_a_shortened_cell_tells_its_text_when_the_pointer_comes(filtered):
    """Empfänger, Text, Konto und Beleg-Nr. sind in der Liste gekürzt. Ein eigener Hinweistext einer Zelle bleibt."""
    out = filtered(ROW + """
        const cells = row('Papier').children; out.before = cells.map(cell => cell.title); [...cells].forEach(cell => fire('mouseover', cell)); out.titles = cells.map(cell => cell.title);
        fire('mouseover', document.querySelector('#transactionsTable th')); out.fine = true;
    """)
    before, titles = out['before'], out['titles']
    assert [index for index, title in enumerate(before) if title] == [7] and titles[7] == before[7]                                  # „Soll an Haben“
    assert {index: title for index, title in enumerate(titles) if title and index != 7} == {1: 'Firma Muster', 2: 'Papier', 6: 'Filter-Bank', 8: 'B-2026-0017'} and out['fine']


# ── Farbe und Abzeichen ──────────────────────────────────────────────────────

@pytest.mark.parametrize('rows, complete', [
    ([(-119, 6815, 'ganz')], True), ([(-100, 6815, 'Rest offen')], False), ([(-119, None, 'ohne Konto')], False),
    ([(-100, 6815, 'a'), (-19, 6815, 'b')], True), ([(-100, 6815, 'a'), (-10, 6815, 'b')], False), ([(-100, 6815, 'a'), (-19, None, 'b')], False)],
    ids=['ein Satz', 'ein Satz, Rest', 'ein Satz ohne Konto', 'zwei Sätze', 'zwei Sätze, Rest', 'zwei Sätze, einer ohne Konto'])
def test_only_a_complete_movement_is_green(tmp_db, giro, rows, complete):
    row = row_of(tmp_db, movement(tmp_db, giro, -119, rows=rows))
    assert Dom(row).tags[0][1]['class'].split()[:2] == ['transaction-row', 'row-ok' if complete else 'row-open'] and ('>✓<' in row) is complete and ('>offen<' in row) is not complete


def test_what_opens_on_a_click_shows_a_hand():
    assert 'cursor: pointer' in rule('.split-row, #transactionsTable .split-toggle-icon')


def test_two_badges_do_not_hide_the_actions():
    """Die Zellen der Liste sind einzeilig und schneiden ab. In der letzten verschwänden so Stift und Papierkorb: Sie bricht um."""
    assert 'white-space: normal' in rule('#transactionsTable td:last-child') and 'white-space: nowrap' in rule('#transactionsTable .badge')


# ── Löschen ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('rows, text', [([], ''), ([(-119, 6815, 'a')], ''), ([(-100, 6815, 'a'), (-19, 6815, 'b')], ' mit 2 Buchungssätzen')], ids=['ohne Satz', 'ein Satz', 'zwei Sätze'])
def test_every_movement_can_be_deleted(tmp_db, giro, rows, text):
    bank = movement(tmp_db, giro, -119, rows=rows)
    assert question(row_of(tmp_db, bank)) == f'Buchung #{bank}{text} wirklich löschen?'
    tmp_db.delete_transaction(bank)
    assert query(tmp_db, 'SELECT COUNT(*) FROM Bookings') == [(0,)]


def paid(db, giro, *numbers):
    """Eine Bankbewegung, die diese Rechnungen über je 119,00 € bezahlt."""
    bank = db.insert_booking(DAY, 119 * len(numbers), account_id=giro, booking_type='bank', text='Zahlung', recipient_client='Firma Muster')
    for number in numbers:
        invoice = db.insert_invoice({'invoice_number': number, 'invoice_date': '2026-01-01', 'payment_due_date': '2026-02-01', 'seller_name': 'Eigene Firma', 'seller_company': 'Eigene Firma', 'buyer_name': 'Kunde', 'buyer_company': 'Kunde',
                                    
                                     'tax_rate': 0.19, 'sum_net': 100, 'tax_amount': 19, 'sum_gross': 119, 'amount_due': 119, 'status': 'sent'})
        db.ensure_receivable_booking(invoice)
        assert link_booking_to_invoice_capped(db, invoice, bank) == (True, None)
    return bank


def test_the_question_names_the_invoices_that_lose_their_payment(tmp_db, giro):
    one, two = paid(tmp_db, giro, '26R001'), paid(tmp_db, giro, '26R002', '26R003')
    assert question(row_of(tmp_db, one)) == f'Buchung #{one} mit 2 Buchungssätzen wirklich löschen? Die Zuordnung zur Rechnung 26R001 entfällt.'
    assert question(row_of(tmp_db, two)) == f'Buchung #{two} mit 4 Buchungssätzen wirklich löschen? Die Zuordnung zu den Rechnungen 26R002, 26R003 entfällt.'


def test_an_invoice_that_is_assigned_twice_is_named_once(tmp_db, giro):
    """Ein alter Bestand kann dieselbe Zuordnung doppelt tragen; dann gibt es den eindeutigen Index nicht."""
    bank = paid(tmp_db, giro, '26R001', '26R002')
    execute(tmp_db, 'DROP INDEX ux_invoicepayments_invoice_booking')
    execute(tmp_db, 'INSERT INTO InvoicePayments (InvoiceID, BookingID, Amount, PaymentDate) SELECT InvoiceID, BookingID, Amount, PaymentDate FROM InvoicePayments')
    assert tmp_db.invoice_numbers_by_booking() == {bank: ['26R001', '26R002']}


def test_the_question_at_a_row_of_a_payment_names_the_invoice_whose_payment_goes(tmp_db, giro):
    """Eine Bewegung bezahlt zwei Rechnungen: Ein Satz nimmt die Zahlung seiner Rechnung ganz mit, die andere bleibt."""
    bank = paid(tmp_db, giro, '26R001', '26R002')
    for number, left in (('26R002', ['26R001']), ('26R001', [])):
        first = query(tmp_db, 'SELECT MIN(ID) FROM Bookings WHERE ParentBooking_ID = ? AND DocumentNumber = ?', (bank, number))[0][0]
        assert question(row_of(tmp_db, first)) == f'Buchung #{first} wirklich löschen? Die ganze Zuordnung zur Rechnung {number} entfällt.'
        tmp_db.delete_transaction(first)
        assert tmp_db.invoice_numbers_by_booking().get(bank, []) == left


def test_the_question_at_a_row_whose_payment_is_gone_names_no_invoice(tmp_db, giro):
    bank = paid(tmp_db, giro, '26R001')
    execute(tmp_db, 'DELETE FROM InvoicePayments')
    first = query(tmp_db, 'SELECT MIN(ID) FROM Bookings WHERE ParentBooking_ID = ?', (bank,))[0][0]
    assert question(row_of(tmp_db, first)) == f'Buchung #{first} wirklich löschen?'


@pytest.mark.parametrize('rows', [[(119, 4400, 'a')], [(100, 4400, 'a'), (19, 4400, 'b')]], ids=['ein Satz', 'zwei Sätze'])
def test_the_question_names_an_invoice_that_is_assigned_to_a_row(tmp_db, giro, rows):
    """Ein Import ordnet die Zahlung einem Satz zu, der danach unter die Bewegung kommt: Mit ihr geht auch die Zuordnung."""
    paid(tmp_db, giro, '26R001')
    bank = movement(tmp_db, giro, 119, rows=rows)
    row = query(tmp_db, 'SELECT MAX(ID) FROM Bookings WHERE ParentBooking_ID = ?', (bank,))[0][0]
    execute(tmp_db, 'UPDATE InvoicePayments SET BookingID = ?', (row,))
    count = ' mit 2 Buchungssätzen' if len(rows) > 1 else ''
    assert question(row_of(tmp_db, bank)) == f'Buchung #{bank}{count} wirklich löschen? Die Zuordnung zur Rechnung 26R001 entfällt.'
    assert question(row_of(tmp_db, row)) == f'Buchung #{row} wirklich löschen? Die Zuordnung zur Rechnung 26R001 entfällt.'
    tmp_db.delete_transaction(bank)
    assert query(tmp_db, 'SELECT COUNT(*) FROM InvoicePayments') == [(0,)]


def test_the_question_counts_only_what_goes(tmp_db, giro):
    """In einem alten Bestand kann die Forderung einer Rechnung unter der Bewegung hängen: Das Löschen löst sie nur."""
    paid(tmp_db, giro, '26R001')
    receivable = query(tmp_db, "SELECT ID FROM Bookings WHERE BookingType = 'entry' AND ParentBooking_ID IS NULL")[0][0]
    bank = movement(tmp_db, giro, 238, rows=[(119, 4400, 'a'), (119, 4400, 'b')])
    execute(tmp_db, 'UPDATE Bookings SET ParentBooking_ID = ? WHERE ID = ?', (bank, receivable))
    assert question(row_of(tmp_db, bank)) == f'Buchung #{bank} mit 2 Buchungssätzen wirklich löschen?'
    tmp_db.delete_transaction(bank)
    assert query(tmp_db, 'SELECT ParentBooking_ID FROM Bookings WHERE ID = ?', (receivable,)) == [(None,)]


def test_a_number_cannot_leave_the_question(tmp_db, giro):
    """Die Nummer einer Rechnung ist freier Text: Sie steht im Skript eines Attributs."""
    hostile = '\'"><b>&quot;</script>\\\u2028'
    bank = paid(tmp_db, giro, '26R001')
    execute(tmp_db, 'UPDATE Invoices SET InvoiceNumber = ?', (hostile,))
    row = row_of(tmp_db, bank)
    assert question(row).endswith(f'Die Zuordnung zur Rechnung {hostile} entfällt.') and '<b>' not in row


@NO_NODE
def test_the_bin_asks_before_it_deletes(filtered):
    out = filtered(ROW + """
        const bin = row('Erstattung').querySelectorAll('a')[1]; out.id = bin.dataset.id; out.stopped = click(bin).defaultPrevented; out.asked = asked();
        out.open = document.querySelectorAll('.child-row').length; out.early = out.sent; agree();
    """)
    assert out['stopped'] and out['open'] == 0 and out['asked'] == f"Buchung #{out['id']} mit 2 Buchungssätzen wirklich löschen?"
    assert 'early' not in out and out['sent'] == f"/transactions/delete?id={out['id']}"
