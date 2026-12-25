# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Auswahl „vorhandene Buchung zuordnen“ im Buchungssatz-Editor einer Bankbewegung bietet nur Sätze an, die Geld bewegen können.

Kandidat ist ein freier Satz: ein ``entry`` ohne Bankbewegung (``ParentBooking_ID``), ohne eigenes Konto (``Account_ID``), nicht
vom Abgleich gelöst, keine Rechnungszahlung und keine Forderung. Zwei Arten von Sätzen bewegen nie Geld und sind deshalb keine Kandidaten
(``Database._unlinked_entry_sql``): die Umbuchung zwischen Anlage- und Erfolgskonto (AfA, Restbuchwert beim Abgang; Anlagekonten 1–999,
Erfolgskonten 4000–7999) und die Rücknahme einer Forderung (eigenständiger Satz „Konto an 10000“ mit positivem Betrag, ohne Zahlungskonto,
mit der Beleg-Nr. einer Rechnung mit negativem Brutto).

Dieselbe Bedingung gilt für die Anzeige (``Database.get_unlinked_entry_bookings``) und für das Speichern (``Database.adoptable_entry_ids``):
Der Editor lehnt eine solche ID wie jede fremde ab (400, nichts gespeichert). Die Abgrenzung wird von beiden Seiten geprüft – was weiter
Kandidat bleibt (Anlagenkauf gegen ein Zahlungskonto, Umbuchung zweier Erfolgskonten, Satz mit anderer gespeicherter Form, Satz mit leerer
Seite) und was nicht.

Die Formulare stammen aus dem HTML der echten Maske (``tests/entry_form_roundtrip.py``). Alle Namen, Nummern und Beträge sind erfunden;
Stichtage sind feste Tage.
"""
from decimal import Decimal

import pytest

from db.matching import FORM_PURPOSE_FIRST, FORM_TRANSFER
from server.handlers import handle_add_transaction
from server.pages_transactions import PageTransactions
from tests.entry_form_helpers import bank_account, coa, execute, query
from tests.entry_form_roundtrip import open_form
from tests.test_receivable_row import _reversal, _sent_invoice, _storno_invoice
from tests.test_split_editor_adopt_guard import NOT_ADOPTABLE, _everything, _movement, _new_post, _update_post

DAY = '2026-07-15'
DERIVED = object()          # die Form, die ``insert_booking`` aus den Konten ableitet


@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Wächter-Bank', 1800)
    for number in (520, 470, 6222, 6815, 6300, 3150, 4400, 4405, 10000, 1800):
        assert coa(tmp_db, number) is not None, number     # die Konten der Testdaten, die diese Datei braucht
    return tmp_db


def _entry(db, coa_nr, counter_nr, amount='-50.00', form=DERIVED, number=None, text='Freier Satz', **over):
    """Ein freier Buchungssatz (``entry``, ohne Bankbewegung, ohne eigenes Konto); ``form`` ist die gespeicherte Form
    (``None`` = per SQL auf NULL: eine Zeile ohne Form)."""
    values = dict(coa_id=coa(db, coa_nr), counter_coa_id=coa(db, counter_nr), booking_type='entry', document_number=number, text=text)
    values.update(over)
    booking = db.insert_booking(DAY, Decimal(amount), **values)
    if form is not DERIVED:
        execute(db, 'UPDATE Bookings SET EntryForm = ? WHERE ID = ?', (form, booking))
    return booking


def _candidates(db):
    return {row[0] for row in db.get_unlinked_entry_bookings(limit=10000)}


def _adoptable(db, *ids):
    return db.adoptable_entry_ids(list(ids))


def _is_candidate(db, booking):
    """Der Satz steht in der Auswahl UND der Editor darf ihn beim Speichern zuordnen – beide Wege sagen dasselbe."""
    shown = booking in _candidates(db)
    assert (booking in _adoptable(db, booking)) == shown
    return shown


# ── 1. Ein gewöhnlicher freier Satz ──────────────────────────────────────────────────────────────

def test_an_ordinary_free_entry_is_a_candidate(db):
    free = _entry(db, 6815, 1800)

    assert free in _candidates(db)
    assert _adoptable(db, free) == {free}


# ── 2. Die Umbuchung zwischen Anlage- und Erfolgskonto ───────────────────────────────────────────

@pytest.mark.parametrize('coa_nr, counter_nr, amount', [
    pytest.param(6222, 520, '300.00', id='afa-aufwand-an-anlage'),
    pytest.param(520, 6222, '300.00', id='anlage-an-aufwand'),
    pytest.param(6222, 520, '-300.00', id='afa-negativer-betrag'),
    pytest.param(520, 6222, '-300.00', id='anlage-an-aufwand-negativer-betrag'),
    pytest.param(6815, 470, '12.50', id='anderes-anlagekonto-und-erfolgskonto'),
    pytest.param(4400, 520, '80.00', id='erloeskonto-statt-aufwand'),
])
def test_a_transfer_between_an_asset_and_a_profit_account_is_no_candidate(db, coa_nr, counter_nr, amount):
    transfer = _entry(db, coa_nr, counter_nr, amount, form=FORM_TRANSFER)

    assert transfer not in _candidates(db)
    assert _adoptable(db, transfer) == set()


def test_the_depreciation_does_not_keep_an_ordinary_entry_out_of_the_list(db):
    """Neben der AfA steht der gewöhnliche Satz weiter in der Auswahl – nur die AfA fehlt."""
    depreciation = _entry(db, 6222, 520, '300.00', form=FORM_TRANSFER)
    free = _entry(db, 6815, 1800)

    assert _candidates(db) == {free}
    assert _adoptable(db, depreciation, free) == {free}


def test_an_entry_of_the_same_amount_is_offered_first_and_never_missing(db):
    """Die Auswahl zeigt höchstens 50 Buchungen: Liegen so viele andere näher am Datum der Bewegung, steht die mit demselben Betrag trotzdem darin – an erster Stelle."""
    wanted = _entry(db, 6815, 1800, '-119.00')
    execute(db, "UPDATE Bookings SET DateBooking = '2026-07-01' WHERE ID = ?", (wanted,))
    for _ in range(55):
        _entry(db, 6300, 1800, '-20.00')

    _post, options = open_form(db, _movement(db, amount='-119.00', date=DAY))

    offered = [option['value'] for option in options if option['value']]            # ohne „-- vorhandene Buchung zuordnen --“
    assert (offered[0], len(offered)) == (str(wanted), 50)


# ── 3. Abgrenzung: weiter Kandidat ───────────────────────────────────────────────────────────────

def test_a_depreciation_of_an_older_form_is_no_candidate(db):
    """„6222 an nichts“: Der Form nach eine Zahlung ohne Geldkonto – ein Jahr des AfA-Plans verweist auf den Satz, also bewegt er nie Geld."""
    depreciation, ordinary = _entry(db, 6222, None, '-600.00'), _entry(db, 6815, None, '-600.00')
    asset = db.insert_asset('Altlaptop', '2026-01-10', 1800.0, 3, coa_id=coa(db, 520))
    execute(db, "INSERT INTO AssetDepreciations (Asset_ID, Year, DepreciationAmount, BookValue, Booking_ID, Status) VALUES (?, 2026, 6000000, 12000000, ?, 'posted')",
            (asset, depreciation))

    assert (_is_candidate(db, depreciation), _is_candidate(db, ordinary)) == (False, True)


def test_the_purchase_of_an_asset_against_a_payment_account_stays_a_candidate(db):
    purchase = _entry(db, 520, 1800, '-1200.00')

    assert db.get_payment_coa_ids() >= {coa(db, 1800)}
    assert query(db, 'SELECT EntryForm, Account_ID FROM Bookings WHERE ID = ?', (purchase,))[0][0] != FORM_TRANSFER
    assert _is_candidate(db, purchase)


def test_the_purchase_of_an_asset_stays_a_candidate_with_the_payment_account_on_the_other_side(db):
    purchase = _entry(db, 1800, 520, '1200.00')

    assert _is_candidate(db, purchase)


def test_a_transfer_between_two_profit_accounts_stays_a_candidate(db):
    transfer = _entry(db, 6815, 6300, '40.00', form=FORM_TRANSFER)

    assert _is_candidate(db, transfer)


def test_a_transfer_between_two_asset_accounts_stays_a_candidate(db):
    transfer = _entry(db, 520, 470, '500.00', form=FORM_TRANSFER)

    assert _is_candidate(db, transfer)


@pytest.mark.parametrize('coa_nr, counter_nr', [
    pytest.param(520, 3150, id='anlage-gegen-verbindlichkeit'),
    pytest.param(3150, 520, id='verbindlichkeit-gegen-anlage'),
    pytest.param(6815, 3150, id='aufwand-gegen-verbindlichkeit'),
])
def test_a_transfer_with_an_account_that_is_neither_asset_nor_profit_stays_a_candidate(db, coa_nr, counter_nr):
    transfer = _entry(db, coa_nr, counter_nr, '700.00', form=FORM_TRANSFER)

    assert _is_candidate(db, transfer)


@pytest.mark.parametrize('coa_nr, counter_nr', [
    pytest.param(6222, 520, id='aufwand-an-anlage'),
    pytest.param(520, 6222, id='anlage-an-aufwand'),
])
def test_an_entry_with_an_asset_and_a_profit_account_but_another_stored_form_stays_a_candidate(db, coa_nr, counter_nr):
    """Maßgeblich ist die gespeicherte Form: Nur die Umbuchung (``transfer``) bewegt nie Geld."""
    entry = _entry(db, coa_nr, counter_nr, '300.00', form=FORM_PURPOSE_FIRST)

    assert _is_candidate(db, entry)


# ── 4. Ohne gespeicherte Form ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('coa_nr, counter_nr', [
    pytest.param(6222, 520, id='aufwand-an-anlage'),
    pytest.param(520, 6222, id='anlage-an-aufwand'),
])
def test_a_transfer_between_an_asset_and_a_profit_account_without_a_stored_form_is_no_candidate_either(db, coa_nr, counter_nr):
    transfer = _entry(db, coa_nr, counter_nr, '300.00', form=None)
    assert query(db, 'SELECT EntryForm FROM Bookings WHERE ID = ?', (transfer,)) == [(None,)]

    assert transfer not in _candidates(db)
    assert _adoptable(db, transfer) == set()


@pytest.mark.parametrize('stored', ['', 'xyz'], ids=['leer', 'unbekannt'])
def test_an_unknown_stored_form_is_read_like_no_form(db, stored):
    """Eine gespeicherte Form außerhalb der bekannten (leer, ein fremder Wert – so schreibt sie nur ein Eingriff an der App vorbei) wird wie
    keine gelesen, wie ``matching.read_entry_form`` es tut: Die Umbuchung Aufwand/Anlage ist kein Kandidat, derselbe Satz gegen ein
    Zahlungskonto bleibt einer."""
    from db.matching import ENTRY_FORMS
    assert stored not in ENTRY_FORMS
    transfer = _entry(db, 6222, 520, '300.00', form=stored)
    purchase = _entry(db, 520, 1800, '-300.00', form=stored)

    assert transfer not in _candidates(db) and _adoptable(db, transfer) == set()
    assert purchase in _candidates(db) and _adoptable(db, purchase) == {purchase}


@pytest.mark.parametrize('coa_nr, counter_nr', [
    pytest.param(6222, 1800, id='aufwand-gegen-zahlungskonto'),
    pytest.param(1800, 6222, id='zahlungskonto-gegen-aufwand'),
    pytest.param(520, 1800, id='anlage-gegen-zahlungskonto'),
    pytest.param(1800, 520, id='zahlungskonto-gegen-anlage'),
])
def test_the_same_kind_of_entry_with_a_payment_account_and_without_a_stored_form_stays_a_candidate(db, coa_nr, counter_nr):
    entry = _entry(db, coa_nr, counter_nr, '-300.00', form=None)

    assert _is_candidate(db, entry)


def test_a_row_without_a_form_and_with_a_free_side_stays_a_candidate(db):
    """Die Form ohne Gegenkonto ist keine Umbuchung: Es sind nicht beide Seiten kontiert."""
    entry = _entry(db, 520, None, '300.00', form=None)

    assert _is_candidate(db, entry)
    assert _is_candidate(db, _entry(db, None, 6222, '300.00', form=None))


# ── 5. Die Rücknahme einer Forderung ─────────────────────────────────────────────────────────────

def test_the_reversal_of_a_receivable_is_no_candidate(db):
    number, _counter = _storno_invoice(db)
    reversal = _reversal(db, number)

    assert reversal not in _candidates(db)
    assert _adoptable(db, reversal) == set()


def test_the_same_entry_with_the_number_of_an_ordinary_invoice_is_a_candidate(db):
    _storno_invoice(db)
    _sent_invoice(db, 'R26-0042', gross=119.00, day='2026-05-02')
    entry = _reversal(db, 'R26-0042')

    assert _is_candidate(db, entry)


def test_the_same_entry_without_a_document_number_is_a_candidate(db):
    _storno_invoice(db)
    entry = _reversal(db, None)

    assert _is_candidate(db, entry)


def test_the_same_entry_with_an_unknown_document_number_is_a_candidate(db):
    _storno_invoice(db)
    entry = _reversal(db, 'KEINE-RECHNUNG')

    assert _is_candidate(db, entry)


def test_the_same_entry_with_a_payment_account_on_the_other_side_is_a_candidate(db):
    number, _counter = _storno_invoice(db)
    entry = _reversal(db, number, coa_id=coa(db, 1800))

    assert _is_candidate(db, entry)


# ── 6. Eine leere Seite des Satzes (der Betrag ist nie NULL: ``Bookings.Amount`` ist NOT NULL) ─────────────────────────────────────────────────────

def test_a_free_entry_without_a_counter_account_is_a_candidate(db):
    entry = _entry(db, 6815, None, '-5.00')

    assert _is_candidate(db, entry)


def test_a_free_entry_without_an_account_is_a_candidate(db):
    entry = _entry(db, None, 1800, '-5.00')

    assert _is_candidate(db, entry)


def test_a_free_entry_without_any_account_is_a_candidate(db):
    entry = _entry(db, None, None, '-5.00')

    assert _is_candidate(db, entry)


def test_a_free_entry_without_an_account_and_without_a_form_is_a_candidate(db):
    entry = _entry(db, None, None, '-5.00', form=None)

    assert _is_candidate(db, entry)


# ── 7. Speichern im Editor ───────────────────────────────────────────────────────────────────────

def _depreciation(db):
    return _entry(db, 6222, 520, '300.00', form=FORM_TRANSFER, number='AFA-1')


def _reversal_of_a_receivable(db):
    number, _counter = _storno_invoice(db)
    return _reversal(db, number)


EXCLUDED = {'afa-umbuchung': _depreciation, 'ruecknahme-einer-forderung': _reversal_of_a_receivable}


@pytest.mark.parametrize('name', EXCLUDED)
def test_the_editor_refuses_an_entry_that_never_moves_money_and_stores_nothing(db, name):
    bank = _movement(db)
    excluded = EXCLUDED[name](db)
    post_data = _update_post(db, bank, [str(excluded)])
    before = _everything(db)

    assert handle_add_transaction(db, post_data) == (400, f'Zeile 1: {NOT_ADOPTABLE}')

    assert _everything(db) == before
    assert query(db, 'SELECT ParentBooking_ID FROM Bookings WHERE ID = ?', (excluded,)) == [(None,)]
    assert query(db, 'SELECT Text FROM Bookings WHERE ID = ?', (bank,)) == [('Zuordnungsziel',)]


@pytest.mark.parametrize('name', EXCLUDED)
def test_the_same_entry_is_refused_for_a_new_bank_movement_and_no_movement_arises(db, name):
    excluded = EXCLUDED[name](db)
    post_data = _new_post(db, [str(excluded)])
    before = _everything(db)

    assert handle_add_transaction(db, post_data) == (400, f'Zeile 1: {NOT_ADOPTABLE}')

    assert _everything(db) == before


def test_the_editor_names_the_row_of_the_refused_entry(db):
    bank = _movement(db)
    free = _entry(db, 6815, 1800, number='ER-1')
    depreciation = _depreciation(db)
    post_data = _update_post(db, bank, [str(free), str(depreciation)])
    before = _everything(db)

    assert handle_add_transaction(db, post_data) == (400, f'Zeile 2: {NOT_ADOPTABLE}')

    assert _everything(db) == before                      # auch der gültige Satz in Zeile 1 ist nicht zugeordnet
    assert query(db, 'SELECT ParentBooking_ID FROM Bookings WHERE ID = ?', (free,)) == [(None,)]


def test_the_editor_adopts_an_ordinary_free_entry_on_the_same_path(db):
    """Gegenprobe: Dasselbe Formular mit einem gewöhnlichen freien Satz wird gespeichert, der Satz hängt dann unter der Bewegung."""
    bank = _movement(db)
    free = _entry(db, 6815, 1800, number='ER-FREI')

    status, _location = handle_add_transaction(db, _update_post(db, bank, [str(free)]))

    assert status == 303
    assert query(db, 'SELECT ParentBooking_ID FROM Bookings WHERE ID = ?', (free,)) == [(bank,)]


# ── 8. Die Maske der Bankbewegung ────────────────────────────────────────────────────────────────

def test_the_form_has_no_selection_when_only_excluded_entries_are_free(db):
    bank = _movement(db)
    _depreciation(db)
    _reversal_of_a_receivable(db)

    page = PageTransactions(db, edit_transaction_id=bank)

    assert 'id="adoptSelect"' not in page
    assert open_form(db, bank)[1] == []


def test_the_form_offers_the_ordinary_entry_but_not_the_excluded_ones(db):
    bank = _movement(db)
    depreciation = _depreciation(db)
    reversal = _reversal_of_a_receivable(db)
    free = _entry(db, 6815, 1800, number='ER-FREI')

    page = PageTransactions(db, edit_transaction_id=bank)
    _post, options = open_form(db, bank)

    assert 'id="adoptSelect"' in page
    values = [option['value'] for option in options if option['value']]     # ohne den Platzhalter „zuordnen“
    assert values == [str(free)]
    assert str(depreciation) not in values and str(reversal) not in values


def test_the_form_without_any_free_entry_has_no_selection(db):
    bank = _movement(db)

    assert 'id="adoptSelect"' not in PageTransactions(db, edit_transaction_id=bank)


# ── 9. Auswahl und Prüfung beim Speichern stimmen überein ────────────────────────────────────────

def test_the_candidates_are_exactly_the_ids_the_editor_may_adopt_for_a_mixed_set(db):
    number, receivable = _storno_invoice(db)
    expected_in = {
        _entry(db, 6815, 1800, number='ER-1'),
        _entry(db, 520, 1800, '-1200.00'),
        _entry(db, 6815, 6300, '40.00', form=FORM_TRANSFER),
        _entry(db, 520, 3150, '700.00', form=FORM_TRANSFER),
        _entry(db, 6222, 520, '300.00', form=FORM_PURPOSE_FIRST),
        _entry(db, 6222, 1800, '-300.00', form=None),
        _entry(db, 6815, None, '-5.00'),
        _reversal(db, None),
    }
    expected_out = {
        _entry(db, 6222, 520, '300.00', form=FORM_TRANSFER),
        _entry(db, 520, 6222, '-300.00', form=FORM_TRANSFER),
        _entry(db, 6222, 520, '300.00', form=None),
        _reversal(db, number),
    }
    bank = _movement(db)
    child = _entry(db, 6815, 1800, parent_booking_id=bank)           # hängt schon unter einer Bewegung
    own = _entry(db, 6815, 1800, account_id=db.fetch_accounts()[0][0])      # hat ein eigenes Konto
    resolved = _entry(db, 6815, 1800)
    execute(db, "UPDATE Bookings SET Status = 'resolved' WHERE ID = ?", (resolved,))
    all_ids = [row[0] for row in query(db, 'SELECT ID FROM Bookings ORDER BY ID')]
    assert {receivable, bank, child, own, resolved} <= set(all_ids)

    shown = _candidates(db)
    adoptable = db.adoptable_entry_ids(all_ids)

    assert shown == adoptable
    assert shown == expected_in
    assert not (shown & expected_out)
