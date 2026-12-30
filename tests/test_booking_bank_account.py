# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Das Bankkonto einer Buchung: Maske, Speichern und Liste.

Geld zählt in EÜR und Dashboard nur an einer Stelle: ein Satz unter seiner Bankbewegung, ein Satz auf der Kasse oder auf dem Verrechnungskonto 1460. Geprüft werden

- ``Database.standalone_payments``: welcher eigenständige Satz Geld bewegt, über welches Konto – und dass „wartet“ genau das heißt, was die EÜR nicht liest
- das Feld „Bankkonto“ der Maske: Nichts ist vorgewählt, was nicht gespeichert ist; wo ein Konto keinen Sinn hat, gibt es kein Feld
- das Speichern: Aus einem Satz ohne Bankkonto wird mit der Wahl eine Bankbewegung samt Satz, sonst folgt seine Geldseite; eine Bankbewegung behält ihr Konto, und ihre
  Sätze folgen einem Wechsel – ganz oder gar nicht. Keine Zahlung steht danach doppelt auf dem Konto
- der Textimport erkennt eine Buchung wieder, deren Bankkonto gewechselt hat
- die Liste: kein Haken für eine Buchung, die noch nicht zählt

Die Formulare stammen aus dem HTML der echten Maske (``tests/entry_form_roundtrip.py``). Alle Namen und Werte sind erfunden.
"""
import datetime
import random
import re
from decimal import Decimal
from html.parser import HTMLParser
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlsplit

import pytest

import server.handlers as handlers
from db import Database
from db import invoice_payments as texts
from db.euer import german_date
from db.matching import CLEARING_DAYS, ENTRY_FORMS, SAME_MOVEMENT_DAYS, ClearingTransfer, StandalonePayment
from server.handlers import ACCOUNT_UNKNOWN, ENTRY_BELONGS_HERE, NO_ACCOUNT, handle_add_transaction
from server.pages_miscellaneous import PageMiscellaneous
from server.pages_transactions import INCOMPLETE_ENTRY_HINT, MISSING_ACCOUNT_HINT, WAITING_FOR_MOVEMENT_HINT, WAITING_HINT, PageTransactions
from tests.dom_helpers import expanded
from tests.entry_form_helpers import cash_account_id, coa, csv_export, datev_rows, euer, execute, query
from tests.entry_form_roundtrip import add_row, adopt_row, differences, editor_rest, open_form, snapshot, submit
from tests.shortcuts import link_payment
from tests.test_wiso_csv_amounts import _upload as upload_wiso_text

DAY = '2026-03-10'


# ── der Bestand ─────────────────────────────────────────────────────────────────

@pytest.fixture
def w(tmp_db):
    """Zwei Bankkonten (1800, 1810), eines ohne Nummer im Kontenrahmen, die Standard-Kasse (1600)."""
    def account(name, skr):
        assert tmp_db.insert_account(name, 'Test GmbH', f'DE00 {name}', 'TESTDEXX', 'Testbank', is_cash=0, skr_account=skr)
        return next(row[0] for row in tmp_db.fetch_accounts() if row[1] == name)
    return SimpleNamespace(db=tmp_db, alpha=account('Giro Alpha', 1800), beta=account('Giro Beta', 1810), bare=account('Giro Gamma', None),
                           cash=cash_account_id(tmp_db))


def _entry(w, front=6815, counter=None, amount='-119.00', **more):
    values = dict(coa_id=coa(w.db, front), counter_coa_id=coa(w.db, counter), tax_rate=0.19, tax_amount=Decimal(amount) * 19 / 119, text='Büromaterial',
                  recipient_client='Papierladen Muster', document_number='ER-1', date_tax=DAY, booking_type='entry')
    values.update(more)
    key = values.pop('datev_key', None)
    booking = w.db.insert_booking(values.pop('date', DAY), Decimal(amount), **values)
    execute(w.db, 'UPDATE Bookings SET DatevKey = ? WHERE ID = ?', (key, booking))      # den BU-Schlüssel bringt nur ein Import mit
    return booking


def _movement(w, account, amount='-119.00', date=DAY, **more):
    return w.db.insert_booking(date, Decimal(amount), account_id=account, booking_type='bank', recipient_client='Papierladen Muster', text='Umsatz', **more)


def _row(w, booking_id):
    return snapshot(w.db)[booking_id]


def _numbers(w, booking_id):
    """(Konto, Gegenkonto) als Nummern."""
    names, row = w.db.get_coa_id_to_number_map(), _row(w, booking_id)
    return names.get(row['COA_ID']), names.get(row['CounterCOA_ID'])


def _movements(w):
    return [row[0] for row in query(w.db, "SELECT ID FROM Bookings WHERE BookingType = 'bank' ORDER BY ID")]


# ── standalone_payments ─────────────────────────────────────────────────────────

FRONTS = (4400, 6815, 6220, 520, 2100, 1600, 1460, 1800, 1810, 3300, None)


def test_waiting_means_exactly_that_the_profit_statement_does_not_read_the_entry(w):
    """Zufällige Kontenpaare, Formen und eigene Konten: Für jeden Satz, der als Zahlung gilt, ist ``waits`` das Gegenteil von „die EÜR liest ihn“ – gemessen an den Sätzen,
    die sie einsammelt."""
    rng, db = random.Random(190), w.db
    ids = [db.insert_booking(DAY, Decimal(rng.choice(['-10.00', '10.00'])), coa_id=coa(db, rng.choice(FRONTS)), counter_coa_id=coa(db, rng.choice(FRONTS)),
                             account_id=rng.choice([None, None, w.alpha, w.bare, w.cash]), booking_type='entry',
                             entry_form=rng.choice([None, *ENTRY_FORMS])) for _ in range(400)]
    conn = db._get_connection()
    try:
        read = set(db._euer_entries(conn.cursor(), DAY, DAY).entries)
    finally:
        conn.close()
    payments = db.standalone_payments(ids)

    assert {booking_id: payment.waits for booking_id, payment in payments.items()} == {booking_id: booking_id not in read for booking_id in payments}
    assert {payment.waits for payment in payments.values()} == {True, False} and len(payments) > 100          # beides kam vor


@pytest.mark.parametrize('front, counter, account, expected', [
    (6815, None, None, ('purpose_first', None, None, True)),
    (6815, None, 'alpha', ('purpose_first', None, None, True)),             # ein Bankkonto am Satz selbst bewegt kein Geld
    (6815, None, 'cash', ('purpose_first', None, 'cash', False)),
    (6815, 1800, None, ('purpose_first', 1800, 'alpha', True)),
    (6815, 1800, 'beta', ('purpose_first', 1800, 'alpha', True)),           # maßgeblich ist die Geldseite
    (1810, 4400, None, ('liquid_first', 1810, 'beta', True)),
    (6815, 1600, None, ('purpose_first', 1600, 'cash', False)),
    (1600, 4400, None, ('liquid_first', 1600, 'cash', False)),
    (6815, 1460, None, ('purpose_first', 1460, None, False)),
    (6815, 520, None, None),                                                # Umbuchung
    (1800, 1810, None, None),                                               # Spiegel
], ids=lambda value: str(value))
def test_the_money_side_and_its_account(w, front, counter, account, expected):
    booking = _entry(w, front, counter, account_id=getattr(w, account) if account else None)
    if expected is not None:
        form, money, own, waits = expected
        expected = StandalonePayment(form, coa(w.db, money), getattr(w, own) if own else None, waits)

    assert w.db.standalone_payments([str(booking), 999_999]) == ({booking: expected} if expected else {})


def test_what_is_complete_without_money_or_belongs_elsewhere_is_no_standalone_payment(w):
    db = w.db
    asset = db.insert_asset('Altlaptop', '2026-01-10', 1800.0, 3, coa_id=coa(db, 520))
    old_depreciation = _entry(w, 6220, None, '-600.00', account_id=w.alpha)
    execute(db, "INSERT INTO AssetDepreciations (Asset_ID, Year, DepreciationAmount, BookValue, Booking_ID, Status) VALUES (?, 2026, 6000000, 12000000, ?, 'posted')",
            (asset, old_depreciation))
    resolved, payment = _entry(w, 6815, 1800), _entry(w, 6815, 1800)
    execute(db, "UPDATE Bookings SET Status = 'resolved' WHERE ID = ?", (resolved,))
    execute(db, "UPDATE Bookings SET Status = 'invoice_payment' WHERE ID = ?", (payment,))
    bank = _movement(w, w.alpha)
    child = _entry(w, 6815, 1800, parent_booking_id=bank)

    assert db.standalone_payments([old_depreciation, resolved, payment, bank, child]) == {}
    assert db.standalone_payments([]) == {}


# ── das Feld der Maske ──────────────────────────────────────────────────────────

class _Select(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.required, self.options, self._open = None, [], False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'select':
            self.required = 'required' in attrs
        elif tag == 'option':
            self.options.append([attrs['value'], '', 'selected' in attrs])
            self._open = True

    def handle_data(self, data):
        if self._open:
            self.options[-1][1] += data

    def handle_endtag(self, tag):
        if tag == 'option':
            self._open = False


def _cell(w, booking_id=None, **more):
    """Die Zelle „Bankkonto“ der Maske: ``None`` ohne Zeile, sonst das HTML."""
    page = PageTransactions(w.db, edit_transaction_id=booking_id, **more)
    cells = re.findall(r'<tr><td>Bankkonto:</td><td>(.*?)</td></tr>', page, re.S)
    assert len(cells) <= 1
    return cells[0] if cells else None


def _choice(cell):
    """(Pflichtfeld, Werte in ihrer Reihenfolge, gewählter Wert) – gewählt ist wie im Browser ohne Vorgabe der erste."""
    select = _Select()
    select.feed(cell)
    chosen = [value for value, _label, selected in select.options if selected]
    assert len(chosen) <= 1
    return select.required, [value for value, _label, _selected in select.options], (chosen or [select.options[0][0]])[0]


def _account_values(w):
    return [str(row[0]) for row in w.db.fetch_accounts()]


def test_a_new_booking_asks_for_the_bank_account(w):
    """Nichts vorgewählt: Der Browser verlangt die Wahl – auch die, dass die Buchung noch keines hat."""
    assert _choice(_cell(w)) == (True, ['', NO_ACCOUNT, *_account_values(w)], '')


def test_a_movement_offers_only_accounts_and_shows_the_stored_one(w):
    assert _choice(_cell(w, _movement(w, w.beta))) == (True, _account_values(w), str(w.beta))


def test_a_movement_without_an_account_asks_for_it(w):
    """Ohne gespeichertes Konto ist keines vorgewählt, auch wenn sein SKR-Konto eines nennt."""
    assert _choice(_cell(w, _movement(w, None, coa_id=coa(w.db, 1800)))) == (True, ['', *_account_values(w)], '')


@pytest.mark.parametrize('front, counter, own, chosen, required, first, hint', [
    (6815, 1800, None, 'alpha', True, None, WAITING_FOR_MOVEMENT_HINT),
    (1810, 4400, None, 'beta', True, None, WAITING_FOR_MOVEMENT_HINT),
    (6815, 1600, None, 'cash', True, None, None),
    (6815, None, 'cash', 'cash', True, None, None),
    (6815, None, None, NO_ACCOUNT, True, NO_ACCOUNT, WAITING_HINT),
    (6815, None, 'alpha', NO_ACCOUNT, True, NO_ACCOUNT, WAITING_HINT),
    (6815, 1460, None, '', False, '', None),
], ids=['bank-hinten', 'bank-vorne', 'kasse', 'kasse-am-satz', 'ohne-konto', 'bankkonto-nur-am-satz', 'verrechnungskonto'])
def test_a_standalone_payment_shows_the_account_it_moves_money_on(w, front, counter, own, chosen, required, first, hint):
    cell = _cell(w, _entry(w, front, counter, account_id=getattr(w, own) if own else None))
    chosen = str(getattr(w, chosen)) if hasattr(w, chosen or '-') else chosen

    assert _choice(cell) == (required, [*([] if first is None else [first]), *_account_values(w)], chosen)
    assert re.findall(r'<div class="hint">(.*?)</div>', cell) == ([hint] if hint else [])
    assert ('1460' in cell) == (counter == 1460)


def test_a_row_below_a_movement_names_the_account_and_links_the_movement(w):
    bank = _movement(w, w.beta)
    cell = _cell(w, _entry(w, 6815, 1810, parent_booking_id=bank))

    assert cell == f'Giro Beta – <a href="/transactions/edit?id={bank}">Bankbewegung vom 10.03.2026</a>'


@pytest.mark.parametrize('front, counter', [(6815, 520), (1800, 1810)], ids=['umbuchung', 'spiegel'])
def test_what_has_no_bank_account_shows_no_field(w, front, counter):
    assert _cell(w, _entry(w, front, counter)) is None


def test_the_names_of_the_accounts_are_escaped(w):
    hostile = '<b>"Bank" & Co</b>'
    execute(w.db, 'UPDATE Accounts SET Name = ? WHERE ID = ?', (hostile, w.alpha))
    execute(w.db, "UPDATE ChartOfAccounts SET Name = ? WHERE AccountNumber = 1460", (hostile,))
    bank = _movement(w, w.alpha)

    for booking in (None, bank, _entry(w, 6815, 1800, parent_booking_id=bank), _entry(w, 6815, 1800), _entry(w, 6815, 1460)):
        cell = _cell(w, booking)
        assert '<b>' not in cell and '&lt;b&gt;&quot;Bank&quot; &amp; Co&lt;/b&gt;' in cell


# ── eine neue Buchung ───────────────────────────────────────────────────────────

def _new(w, **fields):
    return {'transaction_id': [''], 'date': [DAY], 'amount': ['-119.00'], 'currency': ['EUR'], 'recipient': ['Papierladen Muster'], 'text': ['Büromaterial'],
            'coa_id': [str(coa(w.db, 6815))], 'tax_rate': ['19'], 'tax_amount': ['-19.00'], 'document_nr': ['ER-1'], **{name: [value] for name, value in fields.items()}}


@pytest.mark.parametrize('fields', [{'account': NO_ACCOUNT}, {'account': ''}, {}], ids=['ohne-bankkonto', 'leer', 'fehlt'])
def test_a_new_booking_without_a_bank_account_waits_for_its_movement(w, fields):
    submit(w.db, _new(w, **fields))

    ((booking, row),) = snapshot(w.db).items()
    assert (row['BookingType'], row['Account_ID'], row['ParentBooking_ID'], row['EntryForm']) == ('entry', None, None, 'purpose_first')
    assert w.db.standalone_payments([booking])[booking].waits and euer(w.db) == {}


def test_a_new_booking_with_a_bank_account_is_a_movement_with_its_entry(w):
    submit(w.db, _new(w, account=str(w.beta)))

    movement, entry = snapshot(w.db).values()
    assert (movement['BookingType'], movement['Account_ID']) == ('bank', w.beta)
    assert (entry['ParentBooking_ID'], entry['Account_ID']) == (movement['ID'], None) and _numbers(w, entry['ID']) == (6815, 1810)


@pytest.mark.parametrize('booking', ['neu', 'satz', 'bewegung'])
def test_an_account_that_does_not_exist_is_refused(w, booking):
    stored = {'neu': lambda: '', 'satz': lambda: str(_entry(w)), 'bewegung': lambda: str(_movement(w, w.alpha))}[booking]()
    before = snapshot(w.db)

    assert handle_add_transaction(w.db, _new(w, transaction_id=stored, account='999999')) == (400, ACCOUNT_UNKNOWN)

    assert snapshot(w.db) == before


# ── ein eigenständiger Satz bekommt sein Bankkonto ──────────────────────────────

@pytest.mark.parametrize('stuck', [False, True], ids=['ohne-konto', 'bankkonto-am-satz'])
@pytest.mark.parametrize('chosen, number', [('alpha', 1800), ('beta', 1810), ('cash', 1600)])
def test_choosing_an_account_for_an_entry_without_one_creates_its_movement(w, chosen, number, stuck):
    """Die Bewegung entsteht mit den Angaben der Maske, der Satz steht mit dem Konto der Bank darunter und zählt; ein Bankkonto am Satz selbst ist danach weg. Alles andere
    an ihm bleibt."""
    account = getattr(w, chosen)
    booking = _entry(w, account_id=w.alpha if stuck else None)
    before = _row(w, booking)
    assert euer(w.db) == {}
    post, _options = open_form(w.db, booking)
    post['account'] = [str(account)]

    submit(w.db, post)

    (bank,) = _movements(w)
    after, movement = _row(w, booking), _row(w, bank)
    assert {name for name in after if after[name] != before[name]} == {'CounterCOA_ID', 'ParentBooking_ID', *(['Account_ID'] if stuck else [])}
    assert (after['ParentBooking_ID'], after['Account_ID']) == (bank, None) and _numbers(w, booking) == (6815, number)
    assert movement['Account_ID'] == account
    for name in ('DateBooking', 'DateTax', 'Amount', 'RecipientClient', 'Text', 'DocumentNumber', 'Currency', 'TaxRate', 'TaxAmount', 'COA_ID'):
        assert movement[name] == before[name], name
    assert euer(w.db) == {6815: Decimal('-100.00'), 1406: Decimal('-19.00')}
    assert w.db.find_unbalanced_splits(DAY, DAY) == []


def test_the_other_fields_of_the_mask_are_saved_in_the_same_step(w):
    booking = _entry(w)
    post, _options = open_form(w.db, booking)
    post.update({'account': [str(w.alpha)], 'amount': ['-238.00'], 'tax_amount': ['-38.00'], 'date': ['2026-03-12'], 'text': ['Papier und Toner'],
                 'coa_id': [str(coa(w.db, 6300))]})

    submit(w.db, post)

    (bank,) = _movements(w)
    for row in (_row(w, booking), _row(w, bank)):
        assert (row['Amount'], row['TaxAmount'], row['DateBooking'], row['Text']) == (-2380000, -380000, '2026-03-12', 'Papier und Toner')
    assert _numbers(w, booking) == (6300, 1800) and _numbers(w, bank)[0] == 6300


@pytest.mark.parametrize('front, counter, amount, chosen, expected, creates', [
    (6815, 1800, '-119.00', 'beta', (6815, 1810), False),
    (1800, 4400, '119.00', 'beta', (1810, 4400), False),
    (6815, 1800, '-119.00', 'cash', (6815, 1600), False),
    (1800, 4400, '119.00', 'cash', (1600, 4400), False),
    (6815, 1600, '-119.00', 'alpha', (6815, 1800), True),
    (1600, 4400, '119.00', 'alpha', (1800, 4400), True),
    (6815, 1460, '-119.00', 'alpha', (6815, 1800), True),
    (6815, 1460, '-119.00', 'cash', (6815, 1600), False),
], ids=lambda value: str(value))
def test_the_money_side_follows_the_chosen_account(w, front, counter, amount, chosen, expected, creates):
    """Die Geldseite wechselt, Zweckkonto, Betrag und Form bleiben. Was bisher ohne Bankbewegung zählt (Kasse, Verrechnungskonto) und auf eine Bank kommt, bekommt die
    Bewegung dazu: Sonst zählte es nicht mehr."""
    booking = _entry(w, front, counter, amount)
    before = _row(w, booking)
    post, _options = open_form(w.db, booking)
    post['account'] = [str(getattr(w, chosen))]

    submit(w.db, post)

    after = _row(w, booking)
    assert _numbers(w, booking) == expected
    assert [after[name] for name in ('Amount', 'TaxAmount', 'EntryForm', 'Account_ID')] == [before[name] for name in ('Amount', 'TaxAmount', 'EntryForm', 'Account_ID')]
    assert _movements(w) == ([after['ParentBooking_ID']] if creates else []) and (after['ParentBooking_ID'] is not None) == creates
    counts = creates or chosen == 'cash'
    assert bool(euer(w.db)) == counts and w.db.find_unbalanced_splits(DAY, DAY) == []


@pytest.mark.parametrize('key', [None, 0, 401])
def test_a_brought_key_stays_when_only_the_bank_changes(w, key):
    booking = _entry(w, 6815, 1800, datev_key=key)
    post, _options = open_form(w.db, booking)
    post['account'] = [str(w.beta)]
    submit(w.db, post)
    assert (_row(w, booking)['DatevKey'], _numbers(w, booking)) == (key, (6815, 1810))

    post, _options = open_form(w.db, booking)                    # mit dem Zweckkonto fällt er wie bei jedem Satz
    post['account'], post['coa_id'] = [str(w.alpha)], [str(coa(w.db, 6300))]
    submit(w.db, post)
    assert (_row(w, booking)['DatevKey'], _numbers(w, booking)) == (None, (6300, 1800))


def _refused(w, booking, message, **fields):
    post, _options = open_form(w.db, booking)
    post.update({name: [value] for name, value in fields.items()})
    before = snapshot(w.db)

    assert handle_add_transaction(w.db, post) == (400, message)

    assert differences(before, snapshot(w.db)) == []


def test_an_account_without_a_number_is_refused(w):
    _refused(w, _entry(w), texts.BANK_CHANGE_NO_NUMBER, account=str(w.bare), text='Geändert')
    _refused(w, _entry(w, 6815, 1800), texts.BANK_CHANGE_NO_NUMBER, account=str(w.bare), text='Geändert')


def test_a_booking_that_moves_no_money_takes_no_account(w):
    for front, counter in ((6815, 520), (1800, 1810)):
        _refused(w, _entry(w, front, counter), texts.ENTRY_NO_ACCOUNT, account=str(w.beta), text='Geändert')


def test_bank_account_and_chart_account_that_contradict_each_other_are_refused(w):
    """Geldkonto vorne: „SKR-Konto“ zeigt das Geldkonto. Wer dort 1810 und als Bankkonto die Kasse wählt, meint nicht beides."""
    _refused(w, _entry(w, 1800, 4400, '119.00'), texts.ENTRY_ACCOUNT_CONFLICT, account=str(w.cash), coa_id=str(coa(w.db, 1810)))


def test_the_same_account_on_both_sides_is_refused(w):
    _refused(w, _entry(w), texts.ENTRY_SAME_ACCOUNT, account=str(w.beta), coa_id=str(coa(w.db, 1810)))


def _choose(w, booking, account, **fields):
    """In der Maske des Satzes ein Bankkonto wählen und speichern: die Antwort."""
    post, _options = open_form(w.db, booking)
    post.update({'account': [str(account)], **{name: [value] for name, value in fields.items()}})
    return handle_add_transaction(w.db, post)


def _adopt(w, bank, booking):
    """Den Satz im Editor der Bankbewegung über „vorhandene Buchung zuordnen“ zuordnen."""
    post, options = open_form(w.db, bank)
    submit(w.db, adopt_row(post, next(option for option in options if option['value'] == str(booking))))


@pytest.mark.parametrize('days', [0, SAME_MOVEMENT_DAYS, -SAME_MOVEMENT_DAYS])
@pytest.mark.parametrize('front, counter, own, amount, expected', [
    (6815, None, None, '-119.00', (6815, 1800)), (6815, None, 'cash', '-119.00', (6815, 1800)), (6815, 1600, None, '-119.00', (6815, 1800)),
    (6815, 1600, 'cash', '-119.00', (6815, 1800)), (6815, 1460, None, '-119.00', (6815, 1800)), (6815, 1810, None, '-119.00', (6815, 1800)),
    (1600, 4400, None, '119.00', (1800, 4400)), (1460, 4400, None, '119.00', (1800, 4400)),
], ids=lambda value: str(value))
def test_an_open_movement_of_the_same_amount_gets_the_entry(w, front, counter, own, amount, expected, days):
    """Der Kontoauszug hat die Zahlung schon gebracht: Eine zweite Bewegung stünde doppelt auf dem Konto. Der Satz nennt danach das gewählte Konto und wartet, die Antwort
    führt zur Bewegung – dort zugeordnet, stimmt alles."""
    date = {0: '2026-03-10', 14: '2026-03-24', -14: '2026-02-24'}[days]
    bank = _movement(w, w.alpha, amount, date=date)
    booking = _entry(w, front, counter, amount, account_id=getattr(w, own) if own else None)

    status, location = _choose(w, booking, w.alpha, text='Papier und Toner')

    assert status == 303 and urlsplit(location).path == '/transactions/edit'
    assert parse_qs(urlsplit(location).query) == {'id': [str(bank)], 'msg': [ENTRY_BELONGS_HERE]}
    row = _row(w, booking)
    assert _movements(w) == [bank] and _numbers(w, booking) == expected
    assert (row['ParentBooking_ID'], row['Account_ID'], row['Text']) == (None, None, 'Papier und Toner')
    assert w.db.standalone_payments([booking])[booking].waits and euer(w.db) == {}

    _adopt(w, bank, booking)

    assert _row(w, booking)['ParentBooking_ID'] == bank and _numbers(w, booking) == expected
    assert euer(w.db) and w.db.find_unbalanced_splits('2026-01-01', '2026-12-31') == []


def test_other_movements_do_not_block_the_new_one(w):
    """Anderer Betrag, anderes Konto, zu weit weg oder schon mit Buchungssatz: Das ist eine andere Zahlung."""
    others = [_movement(w, w.alpha, '-120.00'), _movement(w, w.alpha, '119.00'), _movement(w, w.beta), _movement(w, w.alpha, date='2026-03-25'),
              _movement(w, w.alpha, date='2026-02-23')]
    booked = _movement(w, w.alpha)
    _entry(w, 6815, 1800, parent_booking_id=booked)
    booking = _entry(w)
    post, _options = open_form(w.db, booking)
    post['account'] = [str(w.alpha)]

    submit(w.db, post)

    (bank,) = set(_movements(w)) - {*others, booked}
    assert _row(w, booking)['ParentBooking_ID'] == bank


def _paid_by_clearing(amount='119,00', date='10.03.2026', count=1):
    many = texts.ENTRY_CLEARING_TRANSFERS.format(count=count, amount=amount, date=date)
    return texts.ENTRY_PAID_BY_CLEARING.format(transfers=many if count > 1 else texts.ENTRY_CLEARING_TRANSFER.format(amount=amount, date=date))


def _transfer(w, account, number, amount='-119.00', date=DAY, movement=True, front=1460, form='mirror_counter'):
    """Ein Übertrag über das Verrechnungskonto, unter seiner Bankbewegung oder (``movement=False``) noch frei: die ID der Bewegung bzw. des Satzes."""
    bank = _movement(w, account, amount, date=date) if movement else None
    transfer = _entry(w, front, number, amount, date=date, parent_booking_id=bank, tax_rate=None, tax_amount=None, entry_form=form)
    return bank or transfer


@pytest.mark.parametrize('front, counter, amount, transit', [
    (6815, 1460, '-119.00', (1460, 1800, '-119.00', 'mirror_counter')), (6815, 1460, '-119.00', (1460, 1800, '119.00', 'mirror_coa')),
    (6815, 1460, '-119.00', (1460, 1800, '-119.00', 'mirror_legacy')), (1460, 4400, '119.00', (1460, 1800, '119.00', 'mirror_counter')),
    (1460, 4400, '119.00', (1800, 1460, '119.00', 'mirror_coa')),
], ids=['ausgabe-maske', 'ausgabe-import', 'ausgabe-altbestand', 'einnahme-maske', 'einnahme-import'])
def test_a_payment_that_already_left_the_bank_by_the_clearing_account_is_not_booked_twice(w, front, counter, amount, transit):
    """„1460 an Bank“ unter der Bankbewegung und „Aufwand an 1460“ für sich: Das Geld steht schon auf dem Konto. Mit einer zweiten Bewegung wäre es doppelt abgegangen."""
    bank = _movement(w, w.alpha, amount)
    *sides, transit_amount, form = transit
    _entry(w, *sides, transit_amount, parent_booking_id=bank, tax_rate=None, tax_amount=None, entry_form=form)
    assert w.db.find_unbalanced_splits(DAY, DAY) == []

    _refused(w, _entry(w, front, counter, amount), _paid_by_clearing(), account=str(w.alpha), text='Geändert')


def test_a_collective_payment_by_the_clearing_account_covers_its_parts(w):
    """Eine Überweisung über 238,00 für zwei Belege: Auch ein Teil davon ist schon bezahlt. Genannt wird der Übertrag mit dem gleichen Betrag, sonst der nächste."""
    _transfer(w, w.alpha, 1800, '-238.00', '2026-03-12')
    part = _entry(w, 6815, 1460)
    _refused(w, part, _paid_by_clearing('238,00', '12.03.2026'), account=str(w.alpha))

    _transfer(w, w.alpha, 1800, date='2026-03-20')
    _refused(w, part, _paid_by_clearing('119,00', '20.03.2026'), account=str(w.alpha))


def test_a_payment_in_parts_by_the_clearing_account_counts_as_a_whole(w):
    _transfer(w, w.alpha, 1800, '-60.00', '2026-03-12')
    booking = _entry(w, 6815, 1460)
    assert w.db.clearing_transfers_like(w.alpha, coa(w.db, 1460), Decimal('-119.00'), DAY) == [ClearingTransfer(600000, '2026-03-12', False, 2)]
    _transfer(w, w.alpha, 1800, '-59.00', '2026-04-11')

    _refused(w, booking, _paid_by_clearing('119,00', '11.04.2026', 2), account=str(w.alpha))


@pytest.mark.parametrize('date', ['2026-02-24', '2026-05-09'])
def test_a_card_statement_may_follow_weeks_after_the_purchase(w, date):
    """Die Abrechnung bucht die Karte erst Wochen später vom Konto ab: So lange danach gilt der Übertrag als mögliche Zahlung, davor nur wenige Tage."""
    assert ((datetime.date(2026, 3, 10) - datetime.date(2026, 2, 24)).days, (datetime.date(2026, 5, 9) - datetime.date(2026, 3, 10)).days) == (SAME_MOVEMENT_DAYS, CLEARING_DAYS)
    _transfer(w, w.alpha, 1800, '-500.00', date)
    _refused(w, _entry(w, 6815, 1460), _paid_by_clearing('500,00', german_date(date)), account=str(w.alpha))


@pytest.mark.parametrize('front, number, amount, form', [(1460, 1800, '119.00', 'mirror_coa'), (1460, 1800, '-119.00', 'mirror_counter'), (1800, 1460, '-119.00', 'mirror_coa')])
def test_a_transfer_that_still_waits_for_its_movement_is_the_payment_too(w, front, number, amount, form):
    """Aus dem Textimport stehen „1460 an Bank“ und „Aufwand an 1460“ nebeneinander, der Kontoauszug fehlt noch oder ist noch nicht zugeordnet: Eine eigene Bewegung für den
    Aufwand stünde neben dem Übertrag."""
    transfer = _transfer(w, None, number, amount, movement=False, front=front, form=form)
    booking = _entry(w, 6815, 1460)
    waits = texts.ENTRY_CLEARING_WAITS.format(amount='119,00', date='10.03.2026')
    _refused(w, booking, waits, account=str(w.alpha), text='Geändert')

    bank = _movement(w, w.alpha)                                         # der Kontoauszug bringt die Bewegung: Sie gehört dem Übertrag
    _refused(w, booking, waits, account=str(w.alpha), text='Geändert')

    _adopt(w, bank, transfer)
    _refused(w, booking, _paid_by_clearing(), account=str(w.alpha), text='Geändert')

    other = _movement(w, w.alpha)                                        # der Ausweg der Meldung: eine Bewegung ohne Buchungssatz für die andere Zahlung
    assert _choose(w, booking, w.alpha) == (303, f"/transactions/edit?id={other}&msg={quote(ENTRY_BELONGS_HERE, safe='')}")


def test_two_movements_and_one_waiting_transfer_leave_one_for_the_entry(w):
    _transfer(w, None, 1800, movement=False)
    first, _second = _movement(w, w.alpha), _movement(w, w.alpha)
    assert _choose(w, _entry(w, 6815, 1460), w.alpha)[1].startswith(f'/transactions/edit?id={first}&')


def test_a_clearing_transfer_that_does_not_fit_does_not_block(w):
    """Kleinerer Betrag, andere Richtung, anderes Konto, zu früh oder zu spät – oder das Verrechnungskonto geht unter der Bewegung schon auf: Das ist eine andere Zahlung."""
    others = [_transfer(w, w.alpha, 1800, '-118.99'), _transfer(w, w.alpha, 1800, '119.00'), _transfer(w, w.beta, 1810), _transfer(w, w.alpha, 1800, date='2026-02-23'),
              _transfer(w, w.alpha, 1800, date='2026-05-10')]
    settled = _transfer(w, w.alpha, 1800)
    _entry(w, 6300, 1460, parent_booking_id=settled)
    lonely = _movement(w, w.alpha, '-200.00')
    _entry(w, 6300, 1460, '-200.00', parent_booking_id=lonely)           # ohne Übertrag hat diese Bewegung nichts weitergegeben
    booking = _entry(w, 6815, 1460)

    assert _choose(w, booking, w.alpha) == (303, '/transactions')

    (bank,) = set(_movements(w)) - {*others, settled, lonely}
    assert _row(w, booking)['ParentBooking_ID'] == bank and _numbers(w, booking) == (6815, 1800)


@pytest.mark.parametrize('arrival', ['2026-02-24', '2026-03-10', '2026-03-24'])
@pytest.mark.parametrize('movement', [True, False], ids=['unter-der-bewegung', 'frei'])
def test_a_transfer_to_another_bank_by_the_clearing_account_is_no_payment(w, arrival, movement):
    """Bank → 1460 → andere Bank: Die 1.000 sind angekommen und haben den Aufwand nicht bezahlt. Kommt derselbe Betrag auf DASSELBE Konto zurück, bleibt er mögliche Zahlung (Kauf
    und Rückgabe)."""
    _transfer(w, w.alpha, 1800, '-1000.00')
    bank = _movement(w, w.beta, '1000.00', date=arrival) if movement else None
    _entry(w, 1810, 1460, '1000.00', date=arrival, parent_booking_id=bank, tax_rate=None, tax_amount=None, entry_form='mirror_coa')
    assert _choose(w, _entry(w, 6815, 1460), w.alpha) == (303, '/transactions')

    _transfer(w, w.alpha, 1800, '-1000.00')                              # eine zweite, die nicht weiterging – und eine, die auf dasselbe Konto zurückkam
    _transfer(w, w.alpha, 1800, '1000.00')
    _refused(w, _entry(w, 6815, 1460), _paid_by_clearing('1.000,00'), account=str(w.alpha))


def test_an_expense_moved_from_the_cash_register_leaves_the_withdrawal_alone(w):
    """Eine Abhebung über denselben Betrag ist nicht die Zahlung: Das Geld liegt in der Kasse, die Ausgabe ging von der Bank ab."""
    withdrawal = _movement(w, w.alpha)
    _entry(w, 1600, 1800, parent_booking_id=withdrawal, tax_rate=None, tax_amount=None)
    booking = _entry(w, 6815, 1600)

    assert _choose(w, booking, w.alpha) == (303, '/transactions')

    assert len(_movements(w)) == 2 and _numbers(w, booking) == (6815, 1800)


def test_a_second_account_with_the_same_number_is_refused(w):
    """Am Satz steht nur die Nummer im Kontenrahmen: Die Wahl ließe sich nicht speichern."""
    execute(w.db, 'UPDATE Accounts SET SKRAccount = 1800 WHERE ID = ?', (w.bare,))
    _refused(w, _entry(w, 6815, 1800), texts.ENTRY_SAME_NUMBER, account=str(w.bare), text='Geändert')


def test_cash_at_the_entry_itself_gives_way_to_the_bank_of_its_money_side(w):
    """Am Satz steht die Kasse, auf seiner Geldseite schon die Bank: Mit deren Wahl entsteht die Bewegung, und die Kasse am Satz ist weg."""
    booking = _entry(w, 6815, 1800, account_id=w.cash)

    assert _choose(w, booking, w.alpha) == (303, '/transactions')

    (bank,) = _movements(w)
    assert (_row(w, booking)['ParentBooking_ID'], _row(w, booking)['Account_ID']) == (bank, None) and _numbers(w, booking) == (6815, 1800)


def test_an_entry_changed_in_the_meantime_is_not_overwritten(w):
    booking = _entry(w)
    stored = w.db.get_booking_by_id(booking)
    execute(w.db, "UPDATE Bookings SET Text = 'im zweiten Fenster geändert' WHERE ID = ?", (booking,))
    before = snapshot(w.db)

    with pytest.raises(texts.BankChangeRefused) as refused:
        w.db.save_entry_on_account(stored, w.alpha, {'text': 'veraltet'}, {'date_booking': DAY, 'amount': -119.0})

    assert str(refused.value) == texts.ENTRY_CHANGED and snapshot(w.db) == before


def test_a_failure_takes_the_new_movement_back(w, monkeypatch):
    """Scheitert das Schreiben des Satzes, entsteht auch die Bankbewegung nicht, und im SQL-Protokoll steht nichts."""
    booking, logged = _entry(w), []
    post, _options = open_form(w.db, booking)
    post['account'] = [str(w.alpha)]
    before, original = snapshot(w.db), Database.update_booking_fields

    def failing(self, booking_id, *args, **fields):
        if 'text' in fields:
            raise RuntimeError('Schreibfehler')
        return original(self, booking_id, *args, **fields)
    monkeypatch.setattr(Database, 'update_booking_fields', failing)
    monkeypatch.setattr(Database, '_log_sql', lambda self, sql, params, description: logged.append(description))

    status, _message = handle_add_transaction(w.db, post)

    assert status == 500 and snapshot(w.db) == before and logged == []


def test_a_row_below_a_movement_ignores_the_field(w):
    """Unter einer Bankbewegung gilt deren Konto: Ein mitgeschicktes Feld ändert nichts und legt nichts an."""
    bank = _movement(w, w.alpha)
    booking = _entry(w, 6815, 1800, parent_booking_id=bank)
    before = snapshot(w.db)
    post, _options = open_form(w.db, booking)
    assert 'account' not in post
    post['account'] = [str(w.beta)]

    submit(w.db, post)

    assert differences(before, snapshot(w.db)) == []


def test_an_assigned_invoice_payment_moves_with_its_entry(w):
    """Die Zuordnung hängt am Satz und bleibt: Er steht danach unter der neuen Bankbewegung über denselben Betrag."""
    invoice = w.db.insert_invoice({'invoice_number': 'RE-1', 'invoice_date': DAY, 'payment_due_date': '2026-04-10', 'seller_name': 'Vera Verkäufer',
                                   'seller_company': 'Verkäufer GmbH', 'buyer_name': 'Kim Käufer', 'buyer_company': 'Käufer AG', 'tax_rate': 0.19,
                                   'sum_net': 100.0, 'tax_amount': 19.0, 'sum_gross': 119.0, 'amount_due': 119.0, 'status': 'sent'})
    booking = _entry(w, 4400, 1600, '119.00')
    link_payment(w.db, invoice, booking, 119.0)                # so ordnet der Import zu
    before = query(w.db, 'SELECT * FROM InvoicePayments')
    assert len(before) == 1
    post, _options = open_form(w.db, booking)
    post['account'] = [str(w.alpha)]

    submit(w.db, post)

    assert query(w.db, 'SELECT * FROM InvoicePayments') == before
    assert _row(w, _row(w, booking)['ParentBooking_ID'])['Amount'] == 1190000


# ── eine Bankbewegung behält ihr Konto, ihre Sätze folgen ihm ───────────────────

def _without_editor(post):
    return {name: values for name, values in post.items() if not name.startswith('split_')}


@pytest.mark.parametrize('with_editor', [True, False], ids=['mit-editor', 'ohne-editor'])
@pytest.mark.parametrize('sent', ['', NO_ACCOUNT])
def test_a_movement_does_not_lose_its_bank_account(w, sent, with_editor):
    bank = _movement(w, w.alpha)
    _entry(w, 6815, 1800, parent_booking_id=bank)
    post, _options = open_form(w.db, bank)
    post['account'], post['text'] = [sent], ['Geändert']
    before = snapshot(w.db)

    assert handle_add_transaction(w.db, post if with_editor else _without_editor(post)) == (400, texts.BANK_ACCOUNT_REQUIRED)

    assert snapshot(w.db) == before


def test_a_movement_without_the_field_keeps_its_account_and_one_without_an_account_takes_it(w):
    bank, bare = _movement(w, w.alpha), _movement(w, None, date='2026-03-11')
    post, _options = open_form(w.db, bank)
    del post['account']
    submit(w.db, post)
    assert _row(w, bank)['Account_ID'] == w.alpha

    post, _options = open_form(w.db, bare)
    submit(w.db, post)                                           # leer gelassen (das verhindert im Browser das Pflichtfeld): bleibt, wie es ist
    assert _row(w, bare)['Account_ID'] is None
    post['account'] = [str(w.beta)]
    submit(w.db, post)
    assert _row(w, bare)['Account_ID'] == w.beta


def test_the_rows_of_a_movement_follow_its_new_bank_account(w):
    """Aufteilung mit Zweckkonto vorne, Geldkonto vorne, einem ausgeblendeten Übertrag zur Kasse und einer Umbuchung: Was über das alte Konto lief, läuft über das neue;
    die Umbuchung, Beträge, Formen und BU-Schlüssel bleiben – in der EÜR ändert sich nichts, im Stapel nur die Bank."""
    bank = _movement(w, w.alpha, '-60.00')
    rows = [_entry(w, 6815, 1800, '-50.00', parent_booking_id=bank, document_number='A', datev_key=401),
            _entry(w, 1800, 4400, '40.00', parent_booking_id=bank, document_number='B'),
            _entry(w, 1600, 1800, '-50.00', parent_booking_id=bank, document_number='C', tax_rate=None, tax_amount=None, entry_form='mirror_counter'),
            _entry(w, 4405, 4400, '30.00', parent_booking_id=bank, document_number='D')]
    before, figures, stack = snapshot(w.db), euer(w.db), datev_rows(w.db)
    assert w.db.find_unbalanced_splits(DAY, DAY) == []
    post, _options = open_form(w.db, bank)
    post['account'] = [str(w.beta)]

    submit(w.db, post)

    assert [_numbers(w, row) for row in rows] == [(6815, 1810), (1810, 4400), (1600, 1810), (4405, 4400)]
    after = snapshot(w.db)
    changed = {row: {name for name in after[row] if after[row][name] != before[row][name]} for row in after}
    assert changed == {bank: {'Account_ID'}, rows[0]: {'CounterCOA_ID'}, rows[1]: {'COA_ID'}, rows[2]: {'CounterCOA_ID'}, rows[3]: set()}
    assert euer(w.db) == figures and w.db.find_unbalanced_splits(DAY, DAY) == []
    assert datev_rows(w.db) == {number: tuple('1810' if value == '1800' else value for value in row) for number, row in stack.items()}


def test_random_splits_keep_their_figures_when_the_bank_account_changes(w):
    """Zufällige Aufteilungen: Nach dem Wechsel von 1800 auf 1810 stehen EÜR, offener Rest und jede Zeile des Stapels wie vorher da, nur mit der anderen Bank."""
    rng, db = random.Random(1810), w.db
    pairs = [(6815, 1800), (6300, 1800), (1800, 4400), (4400, 1800), (1600, 1800), (1800, 1600), (6815, 1600), (6815, 1460), (4405, 4400), (6220, 520)]
    banks = []
    for number in range(25):
        bank = _movement(w, w.alpha, f'{rng.randint(-900, 900)}.00', date=f'2026-03-{number + 1:02d}')
        banks.append(bank)
        for position in range(rng.randint(1, 4)):
            front, counter = rng.choice(pairs)
            _entry(w, front, counter, f'{rng.choice([-1, 1]) * rng.randint(1, 300)}.00', parent_booking_id=bank, date=f'2026-03-{number + 1:02d}',
                   document_number=f'{number}-{position}')
    figures, rest, stack = euer(db), db.find_unbalanced_splits('2026-03-01', '2026-03-31'), datev_rows(db)

    for bank in banks:
        post, _options = open_form(db, bank)
        post['account'] = [str(w.beta)]
        submit(db, post)

    assert euer(db) == figures and db.find_unbalanced_splits('2026-03-01', '2026-03-31') == rest and len(rest) > 5
    assert datev_rows(db) == {number: tuple('1810' if value == '1800' else value for value in row) for number, row in stack.items()}
    assert not {1800} & {number for booking in snapshot(db) for number in _numbers(w, booking)}


def test_new_and_adopted_rows_of_the_same_save(w):
    """Eine neue Zeile bucht gleich über das neue Konto; ein Satz, der erst mit diesem Speichern zugeordnet wird, sagt selbst, worüber er bezahlt wurde."""
    bank = _movement(w, w.alpha, '-357.00')
    first = _entry(w, 6815, 1800, parent_booking_id=bank)
    free = _entry(w, 6300, 1800, document_number='ER-2')
    post, options = open_form(w.db, bank)
    post = adopt_row(post, next(option for option in options if option['value'] == str(free)))
    post = add_row(post, split_amount='-119.00', split_coa=str(coa(w.db, 6805)))
    post['account'] = [str(w.beta)]

    submit(w.db, post)

    (new,) = set(snapshot(w.db)) - {bank, first, free}
    assert [_numbers(w, row) for row in (first, free, new)] == [(6815, 1810), (6300, 1800), (6805, 1810)]


def test_a_row_without_a_counter_account_gets_the_new_one(w):
    bank = _movement(w, w.alpha)
    row = _entry(w, 6815, None, parent_booking_id=bank)
    post, _options = open_form(w.db, bank)
    post['account'] = [str(w.beta)]

    submit(w.db, post)

    assert _numbers(w, row) == (6815, 1810)


def test_the_rows_of_a_movement_without_an_account_follow_the_chosen_one(w):
    """Die Sätze nennen 1800, an der Bewegung fehlt das Konto: Gewählt wird 1810 – sonst buchte der Stapel das Geld von einem Konto, das die Bewegung nicht nennt."""
    bank = _movement(w, None, '-60.00')
    rows = [_entry(w, 6815, 1800, '-50.00', parent_booking_id=bank), _entry(w, 1800, 4400, '40.00', parent_booking_id=bank),
            _entry(w, 1600, 1800, '-50.00', parent_booking_id=bank, tax_rate=None, tax_amount=None, entry_form='mirror_counter'),
            _entry(w, 4405, 4400, '30.00', parent_booking_id=bank)]
    before = snapshot(w.db)
    post, _options = open_form(w.db, bank)
    post['account'] = [str(w.beta)]

    submit(w.db, post)

    assert [_numbers(w, row) for row in rows] == [(6815, 1810), (1810, 4400), (1600, 1810), (4405, 4400)]
    after = snapshot(w.db)
    assert {name for row in after for name in after[row] if after[row][name] != before[row][name]} == {'Account_ID', 'COA_ID', 'CounterCOA_ID'}
    assert w.db.find_unbalanced_splits(DAY, DAY) == []


@pytest.mark.parametrize('counters', [(1800, 1810), (1600,), (1460,), (1810,)], ids=['zwei-banken', 'kasse', 'verrechnungskonto', 'das-gewählte'])
def test_the_rows_of_a_movement_without_an_account_stay_when_they_do_not_name_one_other_bank(w, counters):
    """Zwei verschiedene Banken, die Kasse oder 1460: Welches Konto die Bewegung meinte, sagen die Sätze nicht – sie bleiben, wie sie sind."""
    bank = _movement(w, None)
    rows = [_entry(w, 6815, counter, parent_booking_id=bank) for counter in counters]
    post, _options = open_form(w.db, bank)
    post['account'] = [str(w.beta)]

    submit(w.db, post)

    assert [_numbers(w, row) for row in rows] == [(6815, counter) for counter in counters] and _row(w, bank)['Account_ID'] == w.beta


@pytest.mark.parametrize('adopted', [False, True], ids=['unter-der-bewegung', 'zugeordnet'])
def test_a_row_whose_money_side_is_empty_keeps_its_purpose(w, adopted):
    """„— an 4400“ (Geldkonto vorne, leer): Der Editor zeigt 4400, und Speichern füllt die leere Geldseite mit dem Konto der Bank. Zweckkonto, Betrag und Form bleiben."""
    bank = _movement(w, w.alpha, '119.00')
    row = _entry(w, None, 4400, '119.00', parent_booking_id=None if adopted else bank)
    before = _row(w, row)
    assert before['EntryForm'] == 'liquid_first'
    if adopted:
        _adopt(w, bank, row)
    else:
        submit(w.db, open_form(w.db, bank)[0])

    after = _row(w, row)
    assert _numbers(w, row) == (1800, 4400) and editor_rest(w.db, bank) == 0
    assert {name for name in after if after[name] != before[name]} == {'COA_ID', *(['ParentBooking_ID'] if adopted else [])}
    assert euer(w.db) == {4400: Decimal('100.00'), 3806: Decimal('19.00')}


@pytest.mark.parametrize('chosen, expected', [(6300, (1800, 6300)), (None, (1800, None))], ids=['anderes-konto', 'geleert'])
def test_the_purpose_of_a_row_whose_money_side_is_empty_can_be_changed(w, chosen, expected):
    bank = _movement(w, w.alpha, '119.00')
    row = _entry(w, None, 4400, '119.00', parent_booking_id=bank)
    post, _options = open_form(w.db, bank)
    post['split_coa'][0] = str(coa(w.db, chosen)) if chosen else ''

    submit(w.db, post)

    assert _numbers(w, row) == expected and _row(w, row)['Amount'] == 1190000


def test_a_transfer_to_the_chosen_account_refuses_the_change(w):
    bank = _movement(w, w.alpha)
    _entry(w, 1810, 1800, parent_booking_id=bank, tax_rate=None, tax_amount=None)
    _refused(w, bank, texts.BANK_CHANGE_SAME_ACCOUNT, account=str(w.beta), text='Geändert')


def test_rows_cannot_follow_to_an_account_without_a_number(w):
    for account in (w.alpha, None):
        bank = _movement(w, account)
        _entry(w, 6815, 1800, parent_booking_id=bank)
        _refused(w, bank, texts.BANK_CHANGE_NO_NUMBER, account=str(w.bare), text='Geändert')

    alone = _movement(w, w.alpha, date='2026-03-20')             # ohne Sätze steht dem Wechsel nichts im Weg
    post, _options = open_form(w.db, alone)
    post['account'] = [str(w.bare)]
    submit(w.db, post)
    assert _row(w, alone)['Account_ID'] == w.bare


# ── der Textimport nach einem Kontowechsel ──────────────────────────────────────

def _import(w, *lines):
    result = w.db.import_wiso_csv(csv_export(*lines))
    assert result['errors'] == []
    return result['imported'], result['skipped']


def _imported(w, *lines):
    """Die Zeilen importieren: die IDs ihrer Sätze."""
    before = set(snapshot(w.db))
    assert _import(w, *lines) == (len(lines), 0)
    return sorted(set(snapshot(w.db)) - before)


def _under(w, account, amount, *entries):
    """Eine Bankbewegung (Text wie vom Kontoauszug) über den Sätzen."""
    bank = _movement(w, account, amount, date='2026-01-02')
    for entry in entries:
        w.db.update_booking_fields(entry, parent_booking_id=bank)
    return bank


@pytest.mark.parametrize('line, amount, chosen', [
    (('1800', '4400', '119,00', 'RE-7', '401'), '119.00', 'beta'),
    (('1800', '4400', '119,00', 'RE-7', '401'), '119.00', 'cash'),
    (('1460', '4400', '119,00', 'RE-7', '401'), '119.00', 'beta'),
    (('6815', '1800', '119,00', 'RE-7', '401'), '-119.00', 'beta'),
    (('1800', '4400', '119,00', '', '401'), '119.00', 'beta'),
], ids=lambda value: ';'.join(value[:2]) + (' ohne Beleg-Nr.' if not value[3] else '') if isinstance(value, tuple) else value)
@pytest.mark.parametrize('below_a_movement', [False, True], ids=['eigenständig', 'unter-der-bewegung'])
def test_the_text_import_knows_a_booking_whose_account_has_changed(w, line, amount, chosen, below_a_movement):
    """Mit dem Geldkonto vorne gehört das Konto zum Schlüssel der Duplikatsuche. Nach dem Wechsel steht dort ein anderes eigenes Konto: Derselbe Import legt trotzdem nichts
    ein zweites Mal an, auch ein dritter nicht."""
    (entry,) = _imported(w, line)
    if below_a_movement:
        assert _choose(w, _under(w, w.alpha, amount, entry), getattr(w, chosen))[0] == 303
    else:
        assert _choose(w, entry, getattr(w, chosen))[0] == 303
    before = snapshot(w.db)

    assert _import(w, line) == _import(w, line) == (0, 1)

    assert differences(before, snapshot(w.db)) == []


def test_the_text_import_knows_transfers_of_a_movement_whose_account_has_changed(w):
    """Übertrag zwischen Bank und Kasse, die Bank auf der einen oder der anderen Seite – auch einer aus einer älteren Version, dessen Betrag gegenläufig gespeichert ist,
    und ein Satz auf einem Konto, das dort als Kasse galt."""
    w.db.insert_chart_of_accounts(4, 1050, 'Vorrat Bürobedarf', 'Test')
    lines = (('1600', '1800', '100,00', 'A', ''), ('1800', '1600', '70,00', 'B', ''), ('1600', '1800', '60,00', 'C', ''), ('1800', '1600', '50,00', 'D', ''),
             ('1050', '1800', '30,00', 'E', ''), ('1800', '1050', '20,00', 'F', ''))
    entries = _imported(w, *lines)
    for entry, stored in zip(entries[2:], (-600000, -500000, 300000, 200000)):
        execute(w.db, "UPDATE Bookings SET EntryForm = 'mirror_legacy', Amount = ? WHERE ID = ?", (stored, entry))
    assert _import(w, *lines) == (0, len(lines))                        # so erkennt der Import sie vor dem Wechsel
    assert _choose(w, _under(w, w.alpha, '-30.00', *entries), w.beta)[0] == 303
    assert all(1810 in _numbers(w, entry) and 1800 not in _numbers(w, entry) for entry in entries)
    before = snapshot(w.db)

    assert _import(w, *lines) == (0, len(lines))

    assert differences(before, snapshot(w.db)) == []


@pytest.mark.parametrize('stored, amount, more', [
    ((1810, 4400), '119.01', {}), ((1810, 4401), '119.00', {}), ((1810, 4400), '119.00', {'date': '2026-01-03'}),
    ((1810, 4400), '119.00', {'document_number': 'RE-8'}), ((4405, 4400), '119.00', {}),
], ids=['anderer-betrag', 'anderes-zweckkonto', 'anderes-datum', 'andere-beleg-nr', 'umbuchung'])
def test_the_text_import_creates_what_only_resembles_a_booking(w, stored, amount, more):
    if coa(w.db, 4401) is None:
        w.db.insert_chart_of_accounts(4, 4401, 'Erlöse Test', 'Test')
    _entry(w, *stored, amount, **{'date': '2026-01-02', 'document_number': 'RE-7', **more})
    assert _import(w, ('1800', '4400', '119,00', 'RE-7', '401')) == (1, 0)


def test_the_text_import_knows_a_booking_without_a_money_account_again(w):
    """Alles andere gleicht: nichts doppelt. Das fehlende Konto trägt der Import nur nach, wenn auch der Text gleicht – sonst sagt er, dass es fehlt."""
    line = ('1800', '4400', '119,00', 'RE-7', '401')
    booking = _entry(w, None, 4400, '119.00', date='2026-01-02', document_number='RE-7')
    result = w.db.import_wiso_csv(csv_export(line))
    assert (result['imported'], result['skipped'], result['accounts_filled'], result['unclear_count']) == (0, 1, 0, 1)
    assert _numbers(w, booking) == (None, 4400)
    execute(w.db, "UPDATE Bookings SET Text = 'Posten RE-7'")
    result = w.db.import_wiso_csv(csv_export(line))
    assert (result['imported'], result['accounts_filled'], result['unclear_count']) == (0, 1, 0) and _numbers(w, booking) == (1800, 4400)


def test_the_text_import_does_not_ask_for_the_text(w):
    """Den Text hat vielleicht der Tabellen-Export überschrieben: Ohne Beleg-Nr. zählen Datum, Zweckkonto und Betrag – und die Anzahl, wie mit dem Zweckkonto vorne."""
    alpha, beta = (('1800', '7100', '1,00', '', '', '02.01.2026', 'Zinsen Alpha'), ('1810', '7100', '1,00', '', '', '02.01.2026', 'Zinsen Beta'))
    (entry,) = _imported(w, alpha)
    assert _choose(w, entry, w.beta, text='Umsatz Zinsen')[0] == 303
    assert _import(w, alpha) == (0, 1)
    assert _import(w, alpha, beta) == (1, 1)


def test_the_text_import_counts_every_booking_once(w):
    """Zwei gleiche Zeilen, eine davon jetzt auf 1810: beide sind da. Eine dritte ist neu – ebenso eine, deren Gegenstück die Datei selbst mit 1810 nennt."""
    alpha, beta = ('1800', '4400', '119,00', 'RE-7', '401'), ('1810', '4400', '119,00', 'RE-7', '401')
    first, second = _imported(w, alpha, alpha)
    assert _choose(w, first, w.beta)[0] == 303
    assert _import(w, alpha, alpha) == (0, 2)
    assert _import(w, beta, alpha) == _import(w, alpha, beta) == (0, 2)
    assert _import(w, alpha, alpha, alpha) == (1, 2)
    assert [_numbers(w, row) for row in snapshot(w.db)] == [(1810, 4400), (1800, 4400), (1800, 4400)]

    _entry(w, 1810, 4400, '50.00', date='2026-01-02', document_number='RE-9')
    assert _import(w, ('1810', '4400', '50,00', 'RE-9', ''), ('1800', '4400', '50,00', 'RE-9', '')) == (1, 1)


@pytest.mark.parametrize('first, second, own', [
    (('1600', '4400', '50,00', '', ''), ('1800', '4400', '50,00', '', ''), 1600),
    (('1600', '4400', '50,00', 'RE-7', ''), ('1800', '4400', '50,00', 'RE-7', ''), 1600),
    (('1460', '1800', '500,00', '', ''), ('1600', '1800', '500,00', '', ''), 1460),
    (('1800', '1460', '500,00', '', ''), ('1810', '1460', '500,00', '', ''), 1800),
], ids=['erlös', 'erlös-mit-beleg-nr', 'abhebung', 'übertrag'])
def test_the_text_import_names_the_other_account_of_a_skipped_row(w, first, second, own):
    """Eine Datei, die nur einen Teil nennt: Ob die Zeile die vorhandene Buchung nach einem Kontowechsel ist oder eine zweite Zahlung, weiß der Import nicht. Er legt nichts an
    und sagt, mit welchem Konto die Buchung in der App steht."""
    _imported(w, first)

    result = w.db.import_wiso_csv(csv_export(second, ('6815', '1800', '7,00', 'NEU', '')))

    assert (result['imported'], [row.get('konto_app') for row in result['skipped_rows']]) == (1, [own])
    result = w.db.import_wiso_csv(csv_export(first))                     # dieselbe Zeile noch einmal ist ein gewöhnliches Duplikat
    assert ['konto_app' in row for row in result['skipped_rows']] == [False]


def test_the_page_shows_the_other_account_of_a_skipped_row(w):
    def skipped(*lines):
        """Ob der Hinweis dasteht, und die Zeilen der beiden Listen: auf demselben und auf einem anderen Bankkonto."""
        assert upload_wiso_text(w.db, csv_export(*lines))[0] == 303
        page = PageMiscellaneous(w.db)
        tables = dict(re.findall(r'<summary>(Übersprungene Zeilen|Anderes Bankkonto)[^<]*</summary>(<table>.*?</table>)', page))
        return 'gelten als dieselbe Buchung' in page, *([re.findall('<td>([^<]*)</td>', row)[3:] for row in tables.get(title, '').split('<tr>')[2:]]
                                                        for title in ('Übersprungene Zeilen', 'Anderes Bankkonto'))
    cash, bank = ('1600', '4400', '50,00', 'RE-7', ''), ('1800', '4400', '50,00', 'RE-7', '')
    assert upload_wiso_text(w.db, csv_export(cash, cash))[0] == 303

    same = ['1600', '50.0', 'Posten RE-7']
    assert skipped(cash) == (False, [same], [])
    assert skipped(bank, cash) == (True, [same], [['1800', '50.0', 'Posten RE-7', '1600']])


# ── die Liste ───────────────────────────────────────────────────────────────────

def _badges(w, row_class=r'[^\']*'):
    """Die Abzeichen der Listenzeilen: ``[(Text, Hinweis)]``."""
    page = PageTransactions(w.db, date_from='2026-01-01', date_to='2026-12-31')
    table = expanded(page).split("<table id='transactionsTable'>")[1].split('</table>')[0]
    rows = re.findall(rf"<tr class='({row_class})(?: split-row)?'(.*?)</tr>", table, re.S)
    return [[(text, hint) for hint, text in re.findall(r"<span class='badge bg-(?:green|orange|gray)' title='([^']*)'>([^<]*)</span>", body)] for _class, body in rows]


BOOKED, MISSING = ('✓', 'Buchung vollständig gebucht'), ('Konto fehlt', INCOMPLETE_ENTRY_HINT)


@pytest.mark.parametrize('front, counter, own, expected', [
    (6815, None, None, ('wartet', WAITING_HINT)),
    (6815, None, 'alpha', ('wartet', WAITING_HINT)),
    (6815, 1800, None, ('wartet', WAITING_FOR_MOVEMENT_HINT)),
    (1800, 4400, None, ('wartet', WAITING_FOR_MOVEMENT_HINT)),
    (None, 1800, None, MISSING),
    (6815, 1600, None, BOOKED),
    (6815, None, 'cash', BOOKED),
    (6815, 1460, None, BOOKED),
    (6815, 520, None, BOOKED),
], ids=lambda value: str(value)[:12])
def test_only_what_counts_has_the_tick(w, front, counter, own, expected):
    """Wo der Haken stünde, steht sonst, was dem Satz fehlt: seine Bankbewegung oder ein Konto (``tests/test_entry_missing_account.py``)."""
    _entry(w, front, counter, account_id=getattr(w, own) if own else None)

    assert _badges(w) == [[expected]]


def test_a_group_with_a_waiting_entry_has_no_tick(w):
    """Mehrere Sätze eines Belegs ohne Bankbewegung stehen als Gruppe: Wartet einer, wartet sie."""
    _entry(w, 6815, 1600)
    _entry(w, 6300, 1800)

    header, *members = _badges(w)
    assert header == [('wartet', WAITING_FOR_MOVEMENT_HINT)]
    assert sorted(members) == sorted([[BOOKED], [('wartet', WAITING_FOR_MOVEMENT_HINT)]])


def test_a_group_with_an_entry_without_an_account_has_no_badge(w):
    _entry(w, 6300, 1800)
    _entry(w, None, None)

    header, *members = _badges(w)
    assert header == []
    assert sorted(members) == [[], [('wartet', WAITING_FOR_MOVEMENT_HINT)]]


@pytest.mark.parametrize('children', [0, 1, 2])
def test_a_movement_without_an_account_is_marked(w, children):
    """Auch vollständig kontiert zählt sie nicht: kein Haken, kein grüner Hintergrund."""
    bank = _movement(w, None, f'{-119 * max(children, 1)}.00')
    for number in range(children):
        _entry(w, 6815, 1800, parent_booking_id=bank, document_number=f'ER-{number}')
    missing = ('Konto fehlt', MISSING_ACCOUNT_HINT)

    assert _badges(w, 'transaction-row row-open') == [[missing] if children else [('offen', 'Noch nicht verbucht'), missing]]
    assert _badges(w, 'transaction-row row-ok') == []


def test_a_movement_with_its_account_keeps_the_tick(w):
    bank = _movement(w, w.alpha)
    _entry(w, 6815, 1800, parent_booking_id=bank)
    assert _badges(w, 'transaction-row row-ok') == [[('✓', 'Bank + Buchungssätze vollständig')]]


def test_the_list_asks_the_database_once_for_all_entries(w, monkeypatch):
    calls, original = [], Database.standalone_payments
    monkeypatch.setattr(Database, 'standalone_payments', lambda self, ids, **kwargs: calls.append(1) or original(self, ids, **kwargs))
    for number in range(12):
        _entry(w, 6815, 1800, document_number=f'ER-{number}')

    assert len(_badges(w)) == 12 and len(calls) == 1


def test_the_handler_names_the_empty_choice_like_the_mask():
    assert handlers.NO_ACCOUNT == NO_ACCOUNT == 'none'
