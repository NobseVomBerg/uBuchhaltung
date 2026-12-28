# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Neue Zeilen im Buchungssatz-Editor: Beleg-Nr. und Text kommen aus der Maske, wie sie gerade ausgefüllt ist, und keine Zeile verschwindet still.

* „+ Teilbuchung“ liest die Felder oben beim Klick, nicht den Stand vom Öffnen: Sonst stünde der Satz ohne die eben eingetippte Nummer da – und im Buchungsstapel ein leeres Belegfeld.
* Eine neue Zeile folgt der Beleg-Nr. oben, bis jemand ihre eigene ändert; ein gespeicherter Satz behält seine.
* Jeder Buchstabe steht einmal.
* Eine Zeile ohne Betrag wird abgelehnt, nicht mit 0,00 gespeichert und nicht weggelassen; nur eine ganz leere entfällt.

Die echte Maske läuft mit ihren Skripten gegen den echten Server (``tests/page_js.py``). Alle Werte sind erfunden.
"""
import pytest

from server.handlers import SPLIT_AMOUNT_MISSING, handle_add_transaction
from server.pages_transactions import PageTransactions
from tests.dom_helpers import Dom
from tests.entry_form_helpers import bank_account, coa, query
from tests.entry_form_roundtrip import add_row, open_form, submit
from tests.page_js import NO_NODE, use_page

DAY = '2026-03-04'
FORM = "document.querySelector('form[action=\"/transactions/add\"]')"
NUMBERS = "splitRows().map(row => row.querySelector('[name=split_docnr]').value)"
HELPERS = f"""
    const form = {FORM}, top = name => form.elements[name], rows = () => splitRows();
    const cell = (index, name) => rows()[index].querySelector('[name=split_' + name + ']'), remove = index => splitRemove(rows()[index].querySelector('a'));
"""


def movement(db, account, amount=-119, number=None, rows=(), text='Bewegung'):
    """Eine Bankbewegung mit den Sätzen ``rows``: ``(Betrag, Beleg-Nr.)``."""
    bank = db.insert_booking(DAY, amount, account_id=account, booking_type='bank', text=text, recipient_client='Firma Muster', document_number=number)
    for value, row_number in rows:
        db.insert_booking(DAY, value, booking_type='entry', parent_booking_id=bank, coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800), text='Satz', document_number=row_number)
    return bank


def children(db, bank):
    return query(db, 'SELECT Amount, DocumentNumber, Text FROM Bookings WHERE ParentBooking_ID = ? ORDER BY ID', (bank,))


@pytest.fixture
def mask(server_port, auto_login, tmp_path):
    db = auto_login.db
    account = bank_account(db, 'Editor-Bank', 1800)

    def use(program, **booking):
        bank = movement(db, account, **booking)
        out = use_page(tmp_path, server_port, f'/transactions/edit?id={bank}', HELPERS + program + f'\nout.numbers = {NUMBERS};')
        assert out['errors'] == []
        return out, children(db, bank)
    use.coa = coa(db, 6815)
    return use


# ── Die Nummer und der Text einer neuen Zeile ────────────────────────────────

@NO_NODE
def test_a_new_row_takes_what_stands_in_the_mask(mask):
    """Nummer und Text oben eingetippt, dann „+ Teilbuchung“: Der gespeicherte Satz trägt beides."""
    out, saved = mask(f"""
        set(top('document_nr'), '26B020'); set(top('text'), 'Druckerpapier'); splitAdd(); out.added = [cell(0, 'docnr').value, cell(0, 'text').value, cell(0, 'amount').value];
        cell(0, 'coa').value = '{mask.coa}'; await submit(form);""")
    assert out['added'] == ['26B020_A', 'Druckerpapier', '-119.00'] and saved == [(-1190000, '26B020_A', 'Druckerpapier')]


@NO_NODE
def test_a_new_row_follows_the_number_typed_afterwards(mask):
    """Erst „+ Teilbuchung“, dann die Nummer: Auch dann bleibt der Satz nicht ohne."""
    out, saved = mask(f"""
        splitAdd(); out.before = {NUMBERS}; set(top('document_nr'), '2', '26B02', '26B020'); out.after = {NUMBERS};
        set(top('document_nr'), ''); out.cleared = {NUMBERS}; set(top('document_nr'), ' 26B021 '); cell(0, 'coa').value = '{mask.coa}'; await submit(form);""")
    assert (out['before'], out['after'], out['cleared']) == ([''], ['26B020_A'], ['']) and saved == [(-1190000, '26B021_A', 'Bewegung')]


@NO_NODE
def test_an_own_number_and_a_saved_row_stay(mask):
    out, _ = mask("splitAdd(); splitAdd(); set(cell(2, 'docnr'), 'R-7'); set(top('document_nr'), '26B030');", amount=-300, rows=[(-100, None)])
    assert out['numbers'] == ['', '26B030_B', 'R-7']


@NO_NODE
def test_a_payment_row_and_the_template_get_no_number(mask):
    out, _ = mask("rows()[0].classList.add('splitLocked'); splitAdd(); set(top('document_nr'), '26B030'); out.template = document.querySelector('tr.splitTemplate [name=split_docnr]').value;",
                  amount=-300, rows=[(-100, None)])
    assert out['numbers'] == ['', '26B030_B'] and out['template'] == ''


# ── Jeder Buchstabe einmal ───────────────────────────────────────────────────

@NO_NODE
def test_no_letter_stands_twice(mask):
    rows = [(-100, '26B002_A'), (-100, '26B002_B'), (-100, '26B002_C')]
    out, _ = mask('remove(1); splitAdd(); splitAdd();', amount=-300, number='26B002', rows=rows)
    assert out['numbers'] == ['26B002_A', '26B002_C', '26B002_D', '26B002_E']
    out, _ = mask('splitAdd(); splitAdd(); splitAdd(); remove(0); splitAdd();', number='26B002')
    assert out['numbers'] == ['26B002_B', '26B002_C', '26B002_D']


@NO_NODE
def test_the_second_row_beside_a_plain_number_is_the_second_letter(mask):
    assert mask('splitAdd();', number='26B002', rows=[(-119, '26B002')])[0]['numbers'] == ['26B002', '26B002_B']


@NO_NODE
def test_after_z_the_letters_go_on(mask):
    numbers = mask('for (let i = 0; i < 54; i++) splitAdd();', number='N')[0]['numbers']
    assert numbers[24:29] == ['N_Y', 'N_Z', 'N_AA', 'N_AB', 'N_AC'] and numbers[51:] == ['N_AZ', 'N_BA', 'N_BB'] and len(set(numbers)) == 54


# ── 🪄 und der Beleg ─────────────────────────────────────────────────────────

@NO_NODE
def test_the_rows_of_a_suggestion_follow_too(mask):
    single = "suggestFillSplit([{amount: '-10.00', coa_id: 1, text: 'Vorlage'}]);"
    split = "suggestFillSplit([{amount: '-10.00', text: 'a'}, {amount: '-20.00', text: 'b'}]);"
    out, _ = mask(f"set(top('text'), 'Neuer Text'); {single} out.text = cell(0, 'text').value; set(top('document_nr'), '26B040'); out.single = {NUMBERS}; {split}")
    assert out['text'] == 'Neuer Text' and out['single'] == ['26B040'] and out['numbers'] == ['26B040_A', '26B040_B']      # ein Satz trägt die Nummer selbst, eine Aufteilung Buchstaben


@NO_NODE
def test_a_text_of_several_lines_becomes_one(mask):
    """Das Feld der Zeile nimmt keinen Umbruch an: Ohne Leerraum klebten die Wörter aneinander."""
    out, _ = mask("splitAdd(); out.first = cell(0, 'text').value; set(top('text'), 'eins \\n\\n zwei'); splitAdd(); out.second = cell(1, 'text').value;", text='Rechnung 4711\nMiete')
    assert (out['first'], out['second']) == ('Rechnung 4711 Miete', 'eins zwei')


@NO_NODE
def test_the_number_of_an_assigned_receipt_reaches_a_new_row(mask):
    assert mask("splitAdd(); txTakeNumber('26B050');")[0]['numbers'] == ['26B050_A']
    assert mask("splitAdd(); txTakeNumber('26B050');", number='26B001')[0]['numbers'] == ['26B001_A']               # die Bewegung hat schon eine


# ── „Zurück“ ─────────────────────────────────────────────────────────────────

def test_the_browser_puts_nothing_back_into_the_rows(tmp_db):
    """Lädt der Browser die Seite bei „Zurück“ neu, setzt er alte Eingaben der Reihe nach wieder ein. Die Zeilen, die ein Skript angelegt hat, gibt es dann nicht mehr: Ihre Werte
    kämen in die unsichtbare Vorlage (und mit ihr als Satz in die Bücher) oder, nach einem ✕, in eine andere Zeile."""
    bank = movement(tmp_db, bank_account(tmp_db, 'Editor-Bank', 1800), rows=[(-119, 'B-1')])
    dom = Dom(PageTransactions(tmp_db, edit_transaction_id=bank))
    fields = [field for kind in ('input', 'select') for field in dom.all(kind) if field.get('name', '').startswith('split_') and field['name'] != 'split_loaded']
    assert len(fields) == 2 * 10 and {field.get('autocomplete') for field in fields} == {'off'}                                # ein Satz und die Vorlage


# ── Eine Zeile ohne Betrag ───────────────────────────────────────────────────

@NO_NODE
@pytest.mark.parametrize('program, row', [
    ("set(cell(0, 'amount'), '');", 1), ("set(cell(1, 'amount'), ''); cell(1, 'coa').value = '';", 2), ("splitAdd(); set(cell(2, 'amount'), '');", 3)],
    ids=['Betrag geleert', 'Betrag und Konto geleert', 'neue Zeile'])
def test_a_row_without_an_amount_is_refused_and_the_entries_stay(mask, program, row):
    before = [(-1000000, '26B002_A', 'Satz'), (-190000, '26B002_B', 'Satz')]
    out, saved = mask(program + "set(top('text'), 'geändert'); await submit(form); out.message = message(); out.text = top('text').value;", rows=[(-100, '26B002_A'), (-19, '26B002_B')])
    assert out['message'] == SPLIT_AMOUNT_MISSING.format(row=row) and out['went'] == [] and out['text'] == 'geändert' and saved == before


@pytest.fixture
def giro(tmp_db):
    return bank_account(tmp_db, 'Zeilen-Bank', 1800)


@pytest.mark.parametrize('values', [dict(split_text='nur Text'), dict(split_docnr='B-1'), dict(split_tax_rate='19'), dict(split_tax_amount='-1'), dict(split_coa='6815')],
                         ids=lambda values: next(iter(values)))
def test_nothing_that_was_entered_is_dropped(tmp_db, giro, values):
    bank = movement(tmp_db, giro, rows=[(-119, 'B-0')])
    if 'split_coa' in values:
        values = dict(split_coa=coa(tmp_db, 6815))
    post, _ = open_form(tmp_db, bank)
    assert handle_add_transaction(tmp_db, add_row(post, **values)) == (400, SPLIT_AMOUNT_MISSING.format(row=2))
    assert children(tmp_db, bank) == [(-1190000, 'B-0', 'Satz')]


def test_an_empty_row_is_still_nothing(tmp_db, giro):
    bank = movement(tmp_db, giro, rows=[(-119, 'B-0')])
    post, _ = open_form(tmp_db, bank)
    submit(tmp_db, add_row(post))
    submit(tmp_db, add_row(open_form(tmp_db, bank)[0], split_text='  '))
    assert children(tmp_db, bank) == [(-1190000, 'B-0', 'Satz')]
