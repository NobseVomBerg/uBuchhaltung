# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Ein Buchungssatz, dem ein Konto fehlt: Liste, Maske, Speichern und Zuordnen.

So ein Satz entsteht, wenn ein Import ein Konto nennt, das der Kontenrahmen nicht kennt. Die leere Geldseite einer Zahlung nennt ihre Bankbewegung
(``tests/test_booking_bank_account.py``: „wartet“). Hier geht es um das Konto, das nur der Nutzer nennen kann: das Zweckkonto einer Zahlung und jede Seite einer Umbuchung.

- ``matching.lacks_purpose`` ist die eine Stelle dafür; die Liste setzt danach ihren Haken – nur an einen Satz, den die EÜR liest oder der auf beiden Seiten steht
- die Maske führt bei einer Umbuchung auch das Gegenkonto; Soll und Haben bleiben, wie sie sie zeigt, auch wenn mit der Wahl aus der Umbuchung eine Zahlung wird
- von Hand ergänzt steht der Satz da, wie ihn der Import mit dem Konto angelegt hätte, und ein weiterer Lauf erkennt ihn wieder
- eine halbe Umbuchung wird keiner Bankbewegung zugeordnet: In welche Richtung sie das Bankkonto bewegt, stünde erst mit dem fehlenden Konto fest

Die Formulare stammen aus dem HTML der echten Maske (``tests/entry_form_roundtrip.py``). Alle Namen und Werte sind erfunden.
"""
import html
import random
import re
from decimal import Decimal
from types import SimpleNamespace

import pytest

from db import Database
from db.invoice_payments import ENTRY_CHANGED
from db.matching import (FORM_LIQUID_FIRST as LIQUID, FORM_PURPOSE_FIRST as PURPOSE, FORM_TRANSFER as TRANSFER, MIRROR_FORMS, coa_in_soll, lacks_purpose,
                         ledger_form)
from server.handlers import DEPRECIATION_COUNTER_KEPT, INVALID_REQUEST, handle_add_transaction
from server.pages_transactions import INCOMPLETE_ENTRY_HINT, TRANSFER_SIDES_HINT, WAITING_FOR_MOVEMENT_HINT, WAITING_HINT, PageTransactions
from tests.entry_form_helpers import bank_account, cash_account_id, coa, csv_export, datev_rows, euer, execute, query
from tests.entry_form_roundtrip import adopt_row, differences, editor_rest, open_form, snapshot, submit
from tests.dom_helpers import Dom, expanded
from tests.test_wiso_csv_amounts import TABLE_HEAD

DAY = '2026-01-02'
UNKNOWN = 3300                       # steht nicht im Kontenrahmen der App


@pytest.fixture
def w(tmp_db):
    assert coa(tmp_db, UNKNOWN) is None
    return SimpleNamespace(db=tmp_db, giro=bank_account(tmp_db, 'Giro Alpha', 1800), beta=bank_account(tmp_db, 'Giro Beta', 1810), cash=cash_account_id(tmp_db))


def _entry(w, front, counter, form, amount='119.00', **more):
    values = dict(coa_id=coa(w.db, front), counter_coa_id=coa(w.db, counter), entry_form=form, tax_rate=0.19, tax_amount=Decimal(amount) * 19 / 119, text='Büromaterial',
                  recipient_client='Papierladen Muster', document_number='ER-1', booking_type='entry')
    values.update(more)
    return w.db.insert_booking(DAY, Decimal(amount), **values)


def _movement(w, amount, account=None):
    return w.db.insert_booking(DAY, Decimal(amount), account_id=account or w.giro, booking_type='bank', recipient_client='Papierladen Muster', text='Umsatz')


def _stands(w, booking):
    """(Konto, Gegenkonto, Betrag, Steuer, Form) eines Satzes."""
    names, row = w.db.get_coa_id_to_number_map(), snapshot(w.db)[booking]
    return names.get(row['COA_ID']), names.get(row['CounterCOA_ID']), row['Amount'] / 10_000, None if row['TaxAmount'] is None else row['TaxAmount'] / 10_000, row['EntryForm']


def _refused(w, post):
    before = snapshot(w.db)
    status, message = handle_add_transaction(w.db, post)
    assert status == 400 and snapshot(w.db) == before
    return message


# ── welches Konto fehlt ─────────────────────────────────────────────────────────

@pytest.mark.parametrize('form, front, counter, expected', [
    (PURPOSE, 1, 9, False), (PURPOSE, 1, None, False), (PURPOSE, None, 9, True), (PURPOSE, None, None, True),
    (LIQUID, 9, 1, False), (LIQUID, None, 1, False), (LIQUID, 9, None, True), (LIQUID, None, None, True),
    (TRANSFER, 1, 2, False), (TRANSFER, 1, None, True), (TRANSFER, None, 2, True), (TRANSFER, None, None, True),
    *((form, 9, 8, False) for form in MIRROR_FORMS),
    (None, 1, 9, False), (None, 1, None, False), (None, None, 1, False), (None, 9, None, True), (None, None, 9, True), (None, None, None, True), (None, 1, 2, False), (None, 9, 8, False)])
def test_the_empty_money_side_of_a_payment_is_no_missing_account(form, front, counter, expected):
    """8 und 9 sind Zahlungskonten, 1 und 2 keine. Ohne gespeicherte Form liest sich der Satz mit den Zahlungskonten von jetzt."""
    assert lacks_purpose(form, front, counter, {8, 9}) is expected


# ── die Liste ───────────────────────────────────────────────────────────────────

BOOKED = ('✓', 'Buchung vollständig gebucht')
MISSING = ('Konto fehlt', INCOMPLETE_ENTRY_HINT)


def _rows(w):
    """Die Zeilen der Liste: ``[(Klasse, [(Abzeichen, Hinweis)])]``."""
    page = PageTransactions(w.db, date_from='2026-01-01', date_to='2026-12-31')
    table = expanded(page).split("<table id='transactionsTable'>")[1].split('</table>')[0]
    return [(css, [(text, html.unescape(hint)) for hint, text in re.findall(r"<span class='badge bg-(?:green|orange|gray)' title='([^']*)'>([^<]*)</span>", body)])
            for css, body in re.findall(r"<tr class='([^']*)'(.*?)</tr>", table, re.S)]


@pytest.mark.parametrize('form, front, counter, expected', [
    (TRANSFER, 6815, 3150, BOOKED), (TRANSFER, 6220, 520, BOOKED), (TRANSFER, 6815, None, MISSING), (TRANSFER, None, 4400, MISSING), (TRANSFER, None, None, None),
    (LIQUID, 1600, None, MISSING), (LIQUID, 1460, None, MISSING), (LIQUID, 1800, None, MISSING), (PURPOSE, None, 1600, MISSING), (PURPOSE, None, None, None),
    (LIQUID, 1600, 4400, BOOKED), (LIQUID, 1800, 4400, ('wartet', WAITING_FOR_MOVEMENT_HINT)), (LIQUID, None, 4400, ('wartet', WAITING_HINT))])
def test_half_an_entry_says_that_an_account_is_missing(w, form, front, counter, expected):
    """Ein Satz ganz ohne Konto hat kein Abzeichen: Er ist noch nicht kontiert, und die leere Spalte „SKR“ zeigt es."""
    _entry(w, front, counter, form)

    assert _rows(w) == [('transaction-row', [expected] if expected else [])]


@pytest.mark.parametrize('front, counter', [(6300, 1800), (None, None), (6300, 1600)], ids=['wartet', 'ohne Konto', 'vollständig'])
def test_a_group_with_half_an_entry_says_so_whatever_the_other_one_is(w, front, counter):
    """Vor „wartet“: Das fehlende Konto wählt der Nutzer am Satz selbst."""
    _entry(w, 6815, None, TRANSFER)
    _entry(w, front, counter, PURPOSE, '-10.00')

    assert _rows(w)[0] == ('transaction-row group-row split-row', [MISSING])


@pytest.mark.parametrize('form, front, counter', [(form, front, counter) for form in (PURPOSE, LIQUID) for money in (1600, 1460) for purpose in (4400, 6815, None)
                                                  for front, counter in [(purpose, money) if form == PURPOSE else (money, purpose)]])
def test_the_tick_of_a_cash_entry_means_that_the_profit_statement_reads_it(w, form, front, counter):
    _entry(w, front, counter, form)

    assert (_rows(w) == [('transaction-row', [BOOKED])]) is bool(euer(w.db))


@pytest.mark.parametrize('form, front, counter, amount, movement, complete', [
    (PURPOSE, 6815, 1800, '-119.00', '-119.00', True), (PURPOSE, 6815, None, '-119.00', '-119.00', True), (PURPOSE, None, 1800, '-119.00', '-119.00', False),
    (LIQUID, 1800, 4400, '119.00', '119.00', True), (LIQUID, None, 4400, '119.00', '119.00', True), (LIQUID, 1800, None, '119.00', '119.00', False),
    (TRANSFER, 6815, None, '119.00', '119.00', False), (TRANSFER, None, 4400, '119.00', '119.00', False)])
def test_a_movement_is_complete_when_every_entry_names_its_purpose(w, form, front, counter, amount, movement, complete):
    """Der Betrag geht überall auf. Eine leere Geldseite nennt die Bewegung selbst; ohne Zweckkonto fehlt der Umsatz in der EÜR."""
    _entry(w, front, counter, form, amount, parent_booking_id=_movement(w, movement))

    (css, badges), (child_css, child) = _rows(w)
    assert (css, child_css) == (f"transaction-row {'row-ok' if complete else 'row-open'}", 'child-row')
    assert badges == [('✓', 'Bank + Buchungssätze vollständig') if complete else ('offen', 'Buchungssätze unvollständig: es fehlt ein Konto')]
    assert child == [BOOKED if complete else MISSING]


def test_a_depreciation_of_the_old_form_keeps_its_tick(w):
    """Ein Aufwandskonto ohne Gegenkonto, auf das ein Jahr des AfA-Plans verweist: Die EÜR liest es, und es wartet auf keine Bankbewegung."""
    asset = w.db.insert_asset('Altlaptop', DAY, 1800.0, 3, coa_id=coa(w.db, 520))
    booking = _entry(w, 6220, None, PURPOSE, '-600.00', tax_rate=None, tax_amount=None)
    execute(w.db, "INSERT INTO AssetDepreciations (Asset_ID, Year, DepreciationAmount, BookValue, Booking_ID, Status) VALUES (?, 2026, 6000000, 12000000, ?, 'posted')",
            (asset, booking))

    assert _rows(w) == [('transaction-row', [BOOKED])] and euer(w.db) == {6220: Decimal('-600')}


# ── die Maske ───────────────────────────────────────────────────────────────────

def _counter_field(w, booking=None):
    """Die Auswahl „Gegenkonto“ der Maske: ``None`` ohne Zeile, sonst (Optionen, gewählter Wert, Hinweis)."""
    page = PageTransactions(w.db, edit_transaction_id=booking)
    cells = re.findall(r'<tr><td>Gegenkonto:</td><td>(.*?)</td></tr>', page, re.S)
    assert page.count('name="counter_coa_id"') == len(cells) <= 1
    if not cells:
        return None
    options = [(option['value'], 'selected' in option) for option in Dom(cells[0]).all('option')]
    return options, ([value for value, selected in options if selected] or [options[0][0]])[0], re.findall(r'<div class="hint">(.*?)</div>', cells[0])


@pytest.mark.parametrize('front, counter', [(6815, 3150), (6220, 520), (6815, None), (None, 4400), (None, None)])
def test_the_mask_of_a_transfer_names_its_counter_account(w, front, counter):
    """Ohne gespeichertes Gegenkonto ist keines vorgewählt; steht eines da, gibt es kein „keines“."""
    options, chosen, hints = _counter_field(w, _entry(w, front, counter, TRANSFER))
    accounts = [str(row[0]) for row in w.db.fetch_chart_of_accounts() if row[7] or row[0] == coa(w.db, counter)]

    assert [value for value, _selected in options] == [*([] if counter else ['']), *accounts]
    assert chosen == str(coa(w.db, counter) or '') and hints == [TRANSFER_SIDES_HINT]


def test_only_a_transfer_has_the_field(w):
    movement = _movement(w, '-119.00')
    others = [None, movement, _entry(w, 6815, 1800, PURPOSE, '-119.00', parent_booking_id=movement), _entry(w, 6815, None, PURPOSE, '-119.00'), _entry(w, 1800, 4400, LIQUID),
              _entry(w, 1800, None, LIQUID), _entry(w, 1800, 1460, 'mirror_coa')]

    assert [_counter_field(w, booking) for booking in others] == [None] * len(others)


def test_a_hidden_account_stays_chosen_and_names_are_escaped(w):
    execute(w.db, "UPDATE ChartOfAccounts SET ShowInMenu = 0, Name = '<b>\"Bank\" & Co</b>' WHERE AccountNumber = 3150")
    booking = _entry(w, 6815, 3150, TRANSFER)
    page = PageTransactions(w.db, edit_transaction_id=booking)

    assert _counter_field(w, booking)[1] == str(coa(w.db, 3150)) and '<b>"Bank"' not in page and '3150 - &lt;b&gt;' in page
    assert str(coa(w.db, 3150)) not in [value for value, _selected in _counter_field(w, _entry(w, 6815, None, TRANSFER))[0]]


@pytest.mark.parametrize('form, front, counter, amount, below', [
    *((*entry, below) for below in (False, True) for entry in [
        (TRANSFER, 6815, None, '119.00'), (TRANSFER, None, 4400, '119.00'), (TRANSFER, 6815, None, '-119.00'), (TRANSFER, None, None, '119.00'), (TRANSFER, 6815, 3150, '119.00'),
        (LIQUID, 1800, None, '119.00'), (PURPOSE, None, 1800, '-119.00')]),
    (LIQUID, None, 4400, '119.00', False)])                       # unter einer Bewegung füllt der Editor die leere Geldseite
def test_saved_unchanged_nothing_changes(w, form, front, counter, amount, below):
    movement = _movement(w, '119.00') if below else None
    booking = _entry(w, front, counter, form, amount, parent_booking_id=movement)
    before = snapshot(w.db)

    for opened in filter(None, (booking, movement)):
        submit(w.db, open_form(w.db, opened)[0])
    assert differences(before, snapshot(w.db)) == []


def test_a_transfer_without_a_stored_form_gets_one_only_with_other_accounts(w):
    """Eine Zeile aus der SQL-Konsole: Die Maske liest sie als Umbuchung und schreibt die Form erst, wenn sich ein Konto ändert."""
    booking = _entry(w, 6815, 3150, TRANSFER)
    execute(w.db, 'UPDATE Bookings SET EntryForm = NULL')
    before = snapshot(w.db)
    submit(w.db, open_form(w.db, booking)[0])
    assert snapshot(w.db) == before

    submit(w.db, _choose(w, booking, counter_coa_id=1800))
    assert _stands(w, booking) == (6815, 1800, -119, -19, PURPOSE)


def test_a_payment_without_its_purpose_shows_that_nothing_is_chosen(w):
    """Mit dem Geldkonto vorn stünde sonst die Bank im Feld „SKR-Konto“ – als wäre nichts mehr zu wählen."""
    booking = _entry(w, 1600, None, LIQUID)
    post, _options = open_form(w.db, booking)
    assert post['coa_id'] == ['']

    submit(w.db, dict(post, coa_id=[str(coa(w.db, 4400))]))
    assert _stands(w, booking) == (1600, 4400, 119, 19, LIQUID) and euer(w.db) == {4400: 100, 3806: 19}


@pytest.mark.parametrize('chosen', [1460, 1810, 1600])
def test_a_money_account_in_the_empty_field_does_not_replace_the_bank(w, chosen):
    """Das Feld fragt nach dem fehlenden Konto: Ein Zahlungskonto macht den Satz zum Übertrag, die Bank bleibt."""
    booking = _entry(w, 1800, None, LIQUID)
    assert 'dasselbe Konto (1800)' in _refused(w, _choose(w, booking, coa_id=1800))

    submit(w.db, _choose(w, booking, coa_id=chosen))
    assert _stands(w, booking)[:3] == (1800, chosen, 119) and _stands(w, booking)[4] == 'mirror_coa'


@pytest.mark.parametrize('key', [94, 0])
def test_the_key_of_the_source_stays_when_only_the_missing_account_is_named(w, key):
    def after(front, counter, **chosen):
        booking = _entry(w, front, counter, TRANSFER)
        execute(w.db, 'UPDATE Bookings SET DatevKey = ? WHERE ID = ?', (key, booking))
        submit(w.db, _choose(w, booking, **chosen))
        return snapshot(w.db)[booking]['DatevKey']

    assert [after(6815, None, counter_coa_id=3150), after(6815, None, counter_coa_id=1800), after(None, 4400, coa_id=3150)] == [key] * 3
    assert [after(6815, None, coa_id=6300, counter_coa_id=3150), after(6815, 3150, counter_coa_id=3160),
            after(6815, None, counter_coa_id=3150, tax_rate='7')] == [None] * 3                      # anderes Konto oder anderer Satz


def test_the_asset_account_of_a_depreciation_is_shown_but_stays(w):
    asset = w.db.insert_asset('Altlaptop', DAY, 1800.0, 3, coa_id=coa(w.db, 520))
    booking = _entry(w, 6220, 520, TRANSFER, '600.00', tax_rate=None, tax_amount=None)
    execute(w.db, "INSERT INTO AssetDepreciations (Asset_ID, Year, DepreciationAmount, BookValue, Booking_ID, Status) VALUES (?, 2026, 6000000, 12000000, ?, 'posted')",
            (asset, booking))
    post, _options = open_form(w.db, booking)
    before = snapshot(w.db)

    assert _counter_field(w, booking)[1] == str(coa(w.db, 520)) and 'counter_coa_id' not in post
    assert _refused(w, dict(post, counter_coa_id=[str(coa(w.db, 1600))])) == DEPRECIATION_COUNTER_KEPT
    submit(w.db, post)
    assert snapshot(w.db) == before


# ── das fehlende Konto wählen ───────────────────────────────────────────────────

def _choose(w, booking, **fields):
    """Die Maske öffnen, Felder ändern (Konten als Nummer) und abschicken – die Felder kommen zurück."""
    post, _options = open_form(w.db, booking)
    for name, value in fields.items():
        assert name in post, name
        post[name] = [str(coa(w.db, value or None) or '') if name in ('coa_id', 'counter_coa_id') else value]
    return post


@pytest.mark.parametrize('front, counter, amount, chosen, expected', [
    (6815, None, '119.00', dict(counter_coa_id=3150), (6815, 3150, 119, 19, TRANSFER)),
    (6815, None, '119.00', dict(counter_coa_id=1800), (6815, 1800, -119, -19, PURPOSE)),                       # Aufwand im Soll: Das Geld geht ab
    (6815, None, '-119.00', dict(counter_coa_id=1800), (6815, 1800, 119, 19, PURPOSE)),
    (None, 4400, '119.00', dict(coa_id=3150), (3150, 4400, 119, 19, TRANSFER)),
    (None, 4400, '119.00', dict(coa_id=1800), (1800, 4400, 119, 19, LIQUID)),
    (None, None, '119.00', dict(coa_id=6815, counter_coa_id=3150), (6815, 3150, 119, 19, TRANSFER)),
    (None, None, '119.00', dict(coa_id=1800, counter_coa_id=1810), (1800, 1810, 119, 19, 'mirror_coa')),
    (6815, 3150, '119.00', dict(counter_coa_id=3160), (6815, 3160, 119, 19, TRANSFER)),                        # eine falsche Wahl berichtigen
    (6815, 3150, '119.00', dict(counter_coa_id=1800), (6815, 1800, -119, -19, PURPOSE)),
    (6815, None, '119.00', dict(amount='238.00', tax_amount='38.00', counter_coa_id=3150), (6815, 3150, 238, 38, TRANSFER)),
    (6815, None, '119.00', dict(amount='238.00', tax_amount='38.00', counter_coa_id=1800), (6815, 1800, -238, -38, PURPOSE)),
    (6815, None, '119.00', dict(amount='238.00', counter_coa_id=1800), (6815, 1800, -238, -19, PURPOSE)),
    (6815, None, '119.00', dict(tax_amount='7.79', counter_coa_id=1800), (6815, 1800, -119, -7.79, PURPOSE)),
    (6815, None, '119.00', dict(tax_amount='', counter_coa_id=1800), (6815, 1800, -119, None, PURPOSE)),
    (6815, None, '119.00', dict(amount='-238.00', tax_amount='-38.00', counter_coa_id=1800), (6815, 1800, 238, 38, PURPOSE)),
    (6815, None, '119.00', dict(amount='-119.00', tax_amount='-19.00', counter_coa_id=1800), (6815, 1800, 119, 19, PURPOSE)),     # gedreht wieder der gespeicherte Betrag
    (6815, None, '119.00', dict(coa_id=6300), (6300, None, 119, 19, TRANSFER)),                                # das andere Konto fehlt weiter
    (None, 4400, '119.00', dict(counter_coa_id=4300), (None, 4300, 119, 19, TRANSFER)),
    (None, None, '119.00', dict(coa_id=6815), (6815, None, 119, 19, TRANSFER))])
def test_soll_and_haben_stay_as_the_mask_shows_them(w, front, counter, amount, chosen, expected):
    """In einer Umbuchung heißt ein positiver Betrag „SKR-Konto im Soll“ (so steht es unter dem Feld). Wählt der Nutzer ein Zahlungskonto, ist der Satz eine Zahlung und trägt
    die Richtung des Geldes – der Betrag dreht, auch ein neu eingetragener, und mit ihm die Steuer."""
    booking = _entry(w, front, counter, TRANSFER, amount)
    submit(w.db, _choose(w, booking, **chosen))

    assert _stands(w, booking) == expected


def test_whatever_is_chosen_soll_and_haben_are_the_ones_of_the_mask(w):
    """Zufällige Umbuchungen, halb und ganz, zufällige Konten und Beträge: Gelesen wie im Buchungsstapel, bucht der gespeicherte Satz genau, was in der Maske stand."""
    rng, money, kinds = random.Random(218), w.db.get_payment_coa_ids(), set()
    for _ in range(70):
        stored = rng.choice([(6815, None), (None, 4400), (None, None), (6815, 3150), (4405, 4400)])
        booking = _entry(w, *stored, TRANSFER, rng.choice(['119.00', '-119.00']), tax_rate=None, tax_amount=None)
        chosen = [rng.choice([6300, 4400, 3150, 1800, 1460, 1600, *([None] if side is None else [])]) for side in stored]
        if chosen[0] == chosen[1] is not None:
            continue
        post = _choose(w, booking, coa_id=chosen[0] or '', counter_coa_id=chosen[1] or '', **rng.choice([{}, {'amount': '50.00'}, {'amount': '-50.00'}]))
        submit(w.db, post)

        front, counter, amount, _tax, form = _stands(w, booking)
        _form, side = ledger_form(form, coa(w.db, front), coa(w.db, counter), money)
        shown = float(post['amount'][0])
        assert ((front, counter) if coa_in_soll(amount >= 0, side) else (counter, front)) == (tuple(chosen) if shown >= 0 else tuple(chosen[::-1])), (stored, chosen, shown)
        assert abs(amount) == abs(shown)
        kinds.add(form)
    assert {TRANSFER, PURPOSE, LIQUID, 'mirror_coa'} <= kinds                                # jede Form kam vor


def test_the_completed_entry_counts(w):
    """„6815 an …“ über die Kasse zählt sofort, über die Bank unter ihrer Bankbewegung; bis dahin zählt der Satz nirgends."""
    cash, bank = _entry(w, 6815, None, TRANSFER), _entry(w, 6815, None, TRANSFER, document_number='ER-2')
    movement = _movement(w, '-119.00')
    assert euer(w.db) == {}

    submit(w.db, _choose(w, cash, counter_coa_id=1600))
    assert euer(w.db) == {6815: -100, 1406: -19}

    submit(w.db, _choose(w, bank, counter_coa_id=1800))
    assert euer(w.db) == {6815: -100, 1406: -19}
    post, options = open_form(w.db, movement)
    submit(w.db, adopt_row(post, next(option for option in options if option['value'] == str(bank))))
    assert euer(w.db) == {6815: -200, 1406: -38} and [css for css, _badges in _rows(w)] == ['transaction-row row-ok', 'child-row', 'transaction-row']


def test_an_entry_below_its_movement_gets_the_bank(w):
    """Schon zugeordnet, aber ohne Gegenkonto: Mit der Bank dreht der Betrag, und die Bewegung geht auf."""
    movement = _movement(w, '-119.00')
    booking = _entry(w, 6815, None, TRANSFER, parent_booking_id=movement)
    assert editor_rest(w.db, movement) == -238

    submit(w.db, _choose(w, booking, counter_coa_id=1800))
    assert editor_rest(w.db, movement) == 0 and _rows(w)[0] == ('transaction-row row-ok', [('✓', 'Bank + Buchungssätze vollständig')])


def test_the_editor_leaves_a_transfer_a_transfer(w):
    """Ein anderes SKR-Konto in der Zeile des Editors sagt nichts über die leere Seite."""
    movement = _movement(w, '-119.00')
    booking = _entry(w, 6815, None, TRANSFER, parent_booking_id=movement)
    post, _options = open_form(w.db, movement)
    post['split_coa'][0] = str(coa(w.db, 6300))
    submit(w.db, post)

    assert _stands(w, booking) == (6300, None, 119, 19, TRANSFER)


# ── von Hand ergänzt wie importiert ─────────────────────────────────────────────

@pytest.mark.parametrize('line, field, number', [
    (('6815', '{}', '119,00', 'ER-7', '401'), 'counter_coa_id', 3150), (('{}', '4400', '119,00', 'AR-7', '101'), 'coa_id', 3150), (('6815', '{}', '-59,50', 'ER-8', '401'), 'counter_coa_id', 3150),
    (('6815', '{}', '119,00', 'ER-9', '401'), 'counter_coa_id', 1810), (('{}', '4400', '119,00', 'AR-9', '101'), 'coa_id', 1810), (('1600', '{}', '119,00', 'AR-8', '101'), 'coa_id', 4400),
    (('{}', '1600', '119,00', 'ER-5', '401'), 'coa_id', 6815)], ids=lambda value: value if isinstance(value, str) else '')
def test_completed_by_hand_it_is_the_entry_the_import_would_have_made(tmp_path, line, field, number):
    """Zwei Bestände: Der eine kennt das Konto, im anderen heißt es noch ``UNKNOWN`` und wird in der Maske gewählt. Danach stehen beide gleich da, auch im Buchungsstapel, und dieselbe
    Datei legt nichts mehr an."""
    known, late = (Database(db_name=str(tmp_path / name)) for name in ('kennt.db', 'kennt-nicht.db'))
    bank_account(known, 'Zweites', 1810)
    known.import_wiso_csv(csv_export(tuple(part.format(number) for part in line)))
    unknown = csv_export(tuple(part.format(UNKNOWN) for part in line))
    late.import_wiso_csv(unknown)
    world = SimpleNamespace(db=late)
    ((booking, row),) = snapshot(late).items()
    assert None in (row['COA_ID'], row['CounterCOA_ID']) and _rows(world)[0][1] == [MISSING]
    bank_account(late, 'Zweites', 1810)

    submit(late, _choose(world, booking, **{field: number}))

    ((expected_id, _row),) = snapshot(known).items()
    assert _stands(world, booking) == _stands(SimpleNamespace(db=known), expected_id)
    assert datev_rows(late) == datev_rows(known)
    before = snapshot(late)
    assert late.import_wiso_csv(unknown)['imported'] == 0 and snapshot(late) == before


@pytest.mark.parametrize('line, category, amount, expected', [
    ((f'{UNKNOWN}', '4400', '119,00', 'AR-1', '101'), 'Erlöse 19% USt', '119,00', (None, 4400, 119, 19, TRANSFER)),
    ((f'{UNKNOWN}', '3301', '119,00', 'ER-3', '401'), 'Bürobedarf', '-119,00', (None, None, 119, 19, TRANSFER)),
    ((f'{UNKNOWN}', '1460', '119,00', 'ER-2', '401'), 'Verrechnungskonto', '-119,00', (None, 1460, -119, -19, PURPOSE)),
    ((f'{UNKNOWN}', '1800', '119,00', 'ER-1', '401'), 'Bürobedarf', '-119,00', (6815, 1800, -119, -19, PURPOSE))])
def test_the_table_export_names_the_purpose_of_a_payment_only(w, line, category, amount, expected):
    """Die Kategorie eines Kontoumsatzes ist sein Zweckkonto. Auf welche Seite einer Umbuchung es gehört, sagt sie nicht, und „4400 an 4400“ buchte nichts."""
    w.db.import_wiso_csv(csv_export(line))
    result = w.db.import_wiso_csv((TABLE_HEAD + f'02.01.2026;Muster;;Posten {line[3]};{category};{line[3]};{amount}\n').encode('utf-8'))

    ((booking, row),) = snapshot(w.db).items()
    assert _stands(w, booking) == expected and (result['updated'], row['RecipientClient']) == (1, 'Muster')


# ── abgelehnt, nichts gespeichert ───────────────────────────────────────────────

def test_what_the_mask_refuses(w):
    booking = _entry(w, 6815, None, TRANSFER)
    assert 'dasselbe Konto (6815)' in _refused(w, _choose(w, booking, counter_coa_id=6815))
    assert _refused(w, dict(_choose(w, booking), counter_coa_id=['999999'])) == 'Dieses Gegenkonto gibt es nicht (mehr). Bitte die Seite neu laden.'
    assert _refused(w, dict(_choose(w, booking), counter_coa_id=['12x'])) == INVALID_REQUEST


def test_a_window_that_shows_an_older_state_is_refused(w):
    """Aus der Umbuchung ist in einem anderen Fenster eine Zahlung geworden: Das Feld der alten Maske gibt es für sie nicht mehr."""
    booking = _entry(w, 6815, None, TRANSFER)
    old = _choose(w, booking, counter_coa_id=3150)
    submit(w.db, _choose(w, booking, counter_coa_id=1800))

    assert _refused(w, old) == ENTRY_CHANGED
    del old['loaded_state']
    assert _refused(w, old) == ENTRY_CHANGED


@pytest.mark.parametrize('kind', ['neu', 'bank'])
def test_the_field_belongs_to_a_transfer(w, kind):
    post, _options = open_form(w.db, _movement(w, '-119.00') if kind == 'bank' else None)
    post.update(date=[DAY], amount=['-119.00'], account=[str(w.giro)], counter_coa_id=[str(coa(w.db, 3150))])

    assert _refused(w, post) == INVALID_REQUEST


def test_a_mask_without_the_field_keeps_the_counter_account(w):
    booking = _entry(w, 6815, 3150, TRANSFER)
    post = _choose(w, booking, coa_id=6300)
    del post['counter_coa_id']
    submit(w.db, post)

    assert _stands(w, booking) == (6300, 3150, 119, 19, TRANSFER)


# ── zuordnen ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('front, counter, offered', [(6815, None, False), (None, 4400, False), (None, None, False), (6815, 3150, True)])
def test_half_a_transfer_is_assigned_to_no_movement(w, front, counter, offered):
    """Weder in der Auswahl noch über seine ID; die ganze Umbuchung gehört wie bisher zum Beleg."""
    booking = _entry(w, front, counter, TRANSFER)
    movement = _movement(w, '119.00')
    post, options = open_form(w.db, movement)

    assert ([option['value'] for option in options if option['value']] == [str(booking)]) is offered
    assert w.db.adoptable_entry_ids([booking], w.giro) == ({booking} if offered else set())
    if not offered:
        option = dict(value=str(booking), amount='119.00', docnr='', text='', coa='')
        assert _refused(w, adopt_row(post, option)) == 'Zeile 1: Dieser Buchungssatz lässt sich keiner Bankbewegung zuordnen.'


@pytest.mark.parametrize('form, front, counter, amount', [(PURPOSE, None, 1800, '-119.00'), (PURPOSE, 6815, None, '-119.00'), (LIQUID, 1800, None, '119.00'), (LIQUID, None, 4400, '119.00')])
def test_a_payment_without_an_account_is_still_offered(w, form, front, counter, amount):
    """Bei einer Zahlung steht die Richtung fest; das Zweckkonto wählt der Nutzer in der Zeile des Editors."""
    booking = _entry(w, front, counter, form, amount)
    _post, options = open_form(w.db, _movement(w, amount))

    assert [option['value'] for option in options if option['value']] == [str(booking)]


def test_a_transfer_already_below_a_movement_stays_there(w):
    movement = _movement(w, '119.00')
    booking = _entry(w, None, 4400, TRANSFER, parent_booking_id=movement)
    before = snapshot(w.db)
    submit(w.db, open_form(w.db, movement)[0])

    assert snapshot(w.db) == before and query(w.db, 'SELECT ParentBooking_ID FROM Bookings WHERE ID = ?', (booking,)) == [(movement,)]
