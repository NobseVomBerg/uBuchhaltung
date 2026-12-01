# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Buchungssatz-Editor liest Zeilen nur zusammen mit ihrer ``split_id``.

Die Maske schickt je Zeile ein Feld ``split_id`` – bei einer neuen Zeile leer. Bringt eine Anfrage Zeilen (``split_amount``), muss
``split_id`` mit gleich vielen Einträgen dabei sein; fehlt das Feld ganz, ist das ``INVALID_REQUEST`` (400): Es wird nichts
gespeichert, kein vorhandener Satz gilt als entfernt und keine Zeile als neu. Die übrigen Feldlisten dürfen weiter fehlen.

Die Formulare stammen aus dem HTML der echten Maske (``tests/entry_form_roundtrip.py``). Alle Namen und Werte sind erfunden.
"""
from decimal import Decimal

import pytest

from server.handlers import INVALID_REQUEST, handle_add_transaction
from tests.document_helpers import state
from tests.entry_form_helpers import bank_account, children, coa
from tests.entry_form_roundtrip import add_row, open_form, snapshot

STATE_TABLES = ('Bookings', 'InvoicePayments', 'Invoices')
DAY = '2026-08-01'


@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Editor-Bank', 1800)
    return tmp_db


def _giro(db):
    return next(a[0] for a in db.fetch_accounts() if a[1] == 'Editor-Bank')


def _bank_with_two_rows(db):
    """Eine Bankbewegung über 100,00 mit zwei Buchungssätzen; liefert (Bewegung, erster Satz, zweiter Satz)."""
    bank = db.insert_booking(DAY, Decimal('-100.00'), account_id=_giro(db), booking_type='bank',
                             recipient_client='Bank-Empfänger', text='Zwei Teile')
    rows = [db.insert_booking(DAY, Decimal(amount), coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800), booking_type='entry',
                              parent_booking_id=bank, text=text, document_number=f'ER-{text}')
            for amount, text in (('-60.00', 'Teil A'), ('-40.00', 'Teil B'))]
    return bank, rows[0], rows[1]


def _without(post, *names):
    return {name: list(values) for name, values in post.items() if name not in names}


def _new_post(db):
    """Eine neue Bankbewegung mit einer Zeile im Editor (von Hand gebaut: Die Maske für eine neue Buchung hat keinen Editor)."""
    return {'transaction_id': ['0'], 'date': [DAY], 'amount': ['-60.00'], 'account': [str(_giro(db))],
            'currency': ['EUR'], 'recipient': ['Neue Bewegung'], 'text': ['Neuer Verwendungszweck'],
            'split_id': [''], 'split_text': ['Teil A'], 'split_counter_coa': [''], 'split_amount': ['-60.00'],
            'split_coa': [str(coa(db, 6815))], 'split_tax_rate': [''], 'split_tax_amount': [''], 'split_docnr': ['']}


def test_rows_without_any_split_id_are_refused_and_nothing_changes(db):
    bank, first, second = _bank_with_two_rows(db)
    post, _options = open_form(db, bank)
    assert post['split_id'][:2] == [str(first), str(second)] and len(post['split_amount']) == 3     # zwei Sätze und die Vorlagenzeile
    before, books = snapshot(db), state(db, *STATE_TABLES)

    assert handle_add_transaction(db, _without(post, 'split_id')) == (400, INVALID_REQUEST)

    assert snapshot(db) == before and state(db, *STATE_TABLES) == books                # kein Satz entfernt, keiner neu
    assert [row[0] for row in children(db, bank)] == [first, second]


def test_a_new_row_without_any_split_id_is_refused_too(db):
    bank, first, second = _bank_with_two_rows(db)
    post, _options = open_form(db, bank)
    post = add_row(post, split_amount='-5.00', split_coa=str(coa(db, 6815)), split_text='Neue Zeile')
    before = snapshot(db)

    assert handle_add_transaction(db, _without(post, 'split_id')) == (400, INVALID_REQUEST)

    assert snapshot(db) == before


def test_a_list_of_the_wrong_length_is_refused_as_before(db):
    bank, first, second = _bank_with_two_rows(db)
    post, _options = open_form(db, bank)
    before = snapshot(db)
    post['split_id'] = post['split_id'][:-1]                       # eine Zeile weniger als Beträge
    assert handle_add_transaction(db, post) == (400, INVALID_REQUEST)
    assert snapshot(db) == before


def test_a_new_bank_movement_with_rows_but_no_split_id_is_refused(db):
    before = snapshot(db)

    assert handle_add_transaction(db, _without(_new_post(db), 'split_id')) == (400, INVALID_REQUEST)

    assert snapshot(db) == before                                 # nicht einmal die Bankbewegung ist angelegt


def test_empty_split_ids_for_new_rows_still_work(db):
    status, location = handle_add_transaction(db, _new_post(db))
    assert (status, location) == (303, '/transactions')
    (bank,) = [booking for booking, row in snapshot(db).items() if row['BookingType'] == 'bank']
    assert [(row[1], row[3]) for row in children(db, bank)] == [(6815, -60 * 10 ** 4)]


def test_the_open_mask_saves_unchanged_and_with_a_new_row(db):
    bank, first, second = _bank_with_two_rows(db)
    post, _options = open_form(db, bank)
    status, _location = handle_add_transaction(db, post)
    assert status == 303 and [row[0] for row in children(db, bank)] == [first, second]
    status, _location = handle_add_transaction(db, add_row(post, split_amount='-5.00', split_coa=str(coa(db, 6815)),
                                                           split_text='Neue Zeile'))
    assert status == 303 and [row[0] for row in children(db, bank)][:2] == [first, second] and len(children(db, bank)) == 3


@pytest.mark.parametrize('missing', ['split_text', 'split_docnr', 'split_counter_coa', 'split_tax_rate', 'split_tax_amount'])
def test_the_other_lists_may_still_be_missing(db, missing):
    post = _without(_new_post(db), missing)
    assert handle_add_transaction(db, post)[0] == 303
