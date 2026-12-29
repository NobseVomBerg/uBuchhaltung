# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Geldtransit in der Split-Summe: „Aufwand an 1460“ neben „1460 an Bank“ zählt auf dem Konto der Bankbewegung nicht noch einmal.

Trägt eine Bankbewegung einen Spiegel zwischen ihrem Konto und einem anderen eigenen Konto (Verrechnungskonto 1460 mit
eigenem Zahlungskonto, Kasse), wirkt ein ganz kontierter Satz, der über dieses Konto läuft und das Konto der Bewegung
nicht berührt, auf die Bewegung nicht (``db.matching.transit_coa_ids``, ``bank_effect(…, transit=…)``). Ohne den Spiegel bleibt
alles wie bisher. So rechnen die Prüfung (``find_unbalanced_splits``), der Editor und die Buchungsliste.

Reine Funktionen mit erfundenen COA-IDs (Konto der Bewegung 1, andere eigene Konten 2 bis 4, Zweckkonten 10 und 11) und die
Seiten mit einer Datenbank: Giro auf 1800, Verrechnungskonto ohne Bank auf 1460 als eigenes Konto, dazu die Kasse 1600.
Alle Namen und Beträge sind erfunden, die Seiten werden nur gelesen.
"""
from contextlib import closing
from decimal import Decimal

import pytest

from money import to_minor
from db.matching import bank_effect, settled_transit_coa_ids, transit_coa_ids
from server.pages_dashboard import PageDashboard
from server.pages_transactions import PageTransactions
from tests.dom_helpers import data_block, Dom
from tests.entry_form_helpers import bank_account, coa, execute
from tests.entry_form_roundtrip import editor_rest, editor_rows
from tests.shortcuts import dashboard

D1, D2 = '2026-01-01', '2026-12-31'
DAY = '2026-05-04'

# ── reine Funktionen ─────────────────────────────────────────────────────────

GIRO, CLEARING, CASH, OTHER, COST, COST_2 = 1, 2, 3, 4, 10, 11
PARENT = frozenset({GIRO})
OWN = frozenset({GIRO, CLEARING, CASH, OTHER})
SIDES = ['mirror_coa', 'mirror_counter', 'mirror_legacy', None]


@pytest.mark.parametrize('form', SIDES, ids=lambda form: form or 'ohne-Form')
@pytest.mark.parametrize('coa_id, counter_id', [(CLEARING, GIRO), (GIRO, CLEARING)], ids=['andere-vorne', 'giro-vorne'])
def test_a_mirror_between_the_account_of_the_movement_and_another_own_account_names_the_other_one(form, coa_id, counter_id):
    assert transit_coa_ids([(form, coa_id, counter_id)], PARENT, OWN) == frozenset({CLEARING})


def test_every_other_account_of_a_mirror_counts():
    rows = [('mirror_counter', CLEARING, GIRO), ('mirror_coa', GIRO, CASH), (None, OTHER, GIRO)]
    assert transit_coa_ids(rows, PARENT, OWN) == frozenset({CLEARING, CASH, OTHER})


@pytest.mark.parametrize('row', [
    pytest.param(('mirror_coa', CLEARING, CASH), id='spiegel-zwischen-anderen-konten'),
    pytest.param((None, CASH, OTHER), id='spiegel-ohne-form-zwischen-anderen-konten'),
    pytest.param(('purpose_first', COST, GIRO), id='zahlung-purpose-first'),
    pytest.param(('liquid_first', GIRO, COST), id='zahlung-liquid-first'),
    pytest.param(('purpose_first', GIRO, CLEARING), id='zahlung-zwischen-eigenen-konten-purpose-first'),
    pytest.param(('liquid_first', CLEARING, GIRO), id='zahlung-zwischen-eigenen-konten-liquid-first'),
    pytest.param(('transfer', COST, COST_2), id='umbuchung'),
    pytest.param((None, GIRO, None), id='leere-gegenseite'),
    pytest.param((None, None, CLEARING), id='leere-kontoseite'),
    pytest.param(('mirror_coa', None, None), id='beide-seiten-leer'),
    pytest.param(('purpose_first', COST, None), id='zweckkonto-ohne-geldseite'),
])
def test_anything_but_such_a_mirror_names_nothing(row):
    assert transit_coa_ids([row], PARENT, OWN) == frozenset()


@pytest.mark.parametrize('parent', [None, frozenset(), set(), []], ids=['None', 'frozenset', 'set', 'Liste'])
def test_without_an_account_of_the_movement_nothing_is_named(parent):
    assert transit_coa_ids([('mirror_counter', CLEARING, GIRO)], parent, OWN) == frozenset()


def test_without_rows_nothing_is_named():
    assert transit_coa_ids([], PARENT, OWN) == frozenset()
    assert transit_coa_ids(iter(()), PARENT, OWN) == frozenset()


def test_the_rows_may_be_a_generator():
    rows = (row for row in [('mirror_counter', CLEARING, GIRO)])
    assert transit_coa_ids(rows, PARENT, OWN) == frozenset({CLEARING})


# (Form, Betrag, Konto, Gegenkonto, transit) → (Wirkung mit transit, Wirkung ohne)
EFFECTS = [
    pytest.param('purpose_first', -100, COST, CLEARING, {CLEARING}, 0, -100, id='aufwand-an-transitkonto'),
    pytest.param('liquid_first', 100, CLEARING, COST, {CLEARING}, 0, 100, id='transitkonto-an-aufwand'),
    pytest.param('purpose_first', -100, COST, CASH, {CASH}, 0, -100, id='aufwand-an-kasse'),
    pytest.param('liquid_first', -100, CASH, COST, {CASH}, 0, -100, id='kasse-an-aufwand'),
    pytest.param(None, -100, COST, CLEARING, {CLEARING}, 0, -100, id='ohne-form'),
    pytest.param('purpose_first', -100, COST, CLEARING, {CLEARING, CASH}, 0, -100, id='zwei-transitkonten'),
    pytest.param('purpose_first', -100, COST, CASH, {CLEARING}, -100, -100, id='anderes-eigenes-konto-ist-kein-transit'),
    pytest.param('purpose_first', -30, COST, GIRO, {CLEARING}, -30, -30, id='berührt-das-konto-der-bewegung'),
    pytest.param('liquid_first', -30, GIRO, COST, {CLEARING}, -30, -30, id='konto-der-bewegung-vorne'),
    pytest.param('purpose_first', -30, COST, None, {CLEARING}, -30, -30, id='unvollständig-gegenkonto-leer'),
    pytest.param(None, -30, None, CLEARING, {CLEARING}, -30, -30, id='unvollständig-konto-leer'),
    pytest.param('purpose_first', -30, CLEARING, None, {CLEARING}, -30, -30, id='unvollständig-transitkonto-ohne-gegenseite'),
    pytest.param('transfer', -30, COST, COST_2, {CLEARING}, 0, 0, id='reine-umbuchung'),
    pytest.param('transfer', -30, COST, CLEARING, {CLEARING}, 0, -30, id='umbuchung-ueber-transitkonto'),
    pytest.param('mirror_counter', -100, CLEARING, GIRO, {CLEARING}, -100, -100, id='der-spiegel-selbst-counter'),
    pytest.param('mirror_coa', -100, GIRO, CLEARING, {CLEARING}, -100, -100, id='der-spiegel-selbst-coa'),
    pytest.param('mirror_coa', -100, CLEARING, GIRO, {CLEARING}, 100, 100, id='der-spiegel-selbst-gegenlaeufig'),
    pytest.param('mirror_legacy', -100, CLEARING, GIRO, {CLEARING}, -100, -100, id='der-spiegel-selbst-legacy'),
    pytest.param(None, -100, CLEARING, GIRO, {CLEARING}, -100, -100, id='der-spiegel-selbst-ohne-form'),
    pytest.param('mirror_counter', -100, CASH, OTHER, {CASH}, 0, 0, id='spiegel-anderer-konten'),
    # ein Spiegel unbekannter Lesart zwischen zwei ANDEREN eigenen Konten zählt roh wie bisher – er wird nicht zum Transit-Satz
    pytest.param('mirror_legacy', -50, CLEARING, CASH, {CLEARING}, -50, -50, id='spiegel-anderer-konten-legacy'),
    pytest.param(None, -50, CLEARING, CASH, {CLEARING}, -50, -50, id='spiegel-anderer-konten-ohne-form'),
    # eine Zahlung (kein Spiegel) zwischen Transitkonto und Konto der Bewegung bewegt das Konto der Bewegung: sie zählt
    pytest.param('purpose_first', -100, CLEARING, GIRO, {CLEARING}, -100, -100, id='zahlung-transitkonto-an-konto-der-bewegung'),
    pytest.param('liquid_first', -100, GIRO, CLEARING, {CLEARING}, -100, -100, id='zahlung-konto-der-bewegung-an-transitkonto'),
    # … zwischen Transitkonto und einem anderen eigenen Konto bewegt sie es nicht
    pytest.param('purpose_first', -50, CLEARING, CASH, {CLEARING}, 0, -50, id='zahlung-transitkonto-an-anderes-eigenes-konto'),
]


@pytest.mark.parametrize('form, amount, coa_id, counter_id, transit, with_transit, without', EFFECTS)
def test_the_effect_on_the_account_of_the_movement(form, amount, coa_id, counter_id, transit, with_transit, without):
    assert bank_effect(form, amount, coa_id, counter_id, PARENT, OWN, frozenset(transit)) == with_transit
    # ohne Angabe von transit gilt das alte Ergebnis
    assert bank_effect(form, amount, coa_id, counter_id, PARENT, OWN) == without
    assert bank_effect(form, amount, coa_id, counter_id, PARENT, OWN, ()) == without
    assert bank_effect(form, amount, coa_id, counter_id, PARENT, OWN, frozenset()) == without


def test_without_an_account_of_the_movement_the_transit_changes_nothing():
    for parent in (None, frozenset()):
        assert bank_effect('purpose_first', -100, COST, CLEARING, parent, OWN, frozenset({CLEARING})) == \
            bank_effect('purpose_first', -100, COST, CLEARING, parent, OWN) == -100


def test_the_amount_may_be_empty():
    assert bank_effect('purpose_first', None, COST, CLEARING, PARENT, OWN, frozenset({CLEARING})) == 0
    assert bank_effect('purpose_first', None, COST, CASH, PARENT, OWN) == 0


# ── mit Datenbank ────────────────────────────────────────────────────────────

MIRROR = 'mirror_counter'        # „1460 an 1800“ über −100: der Betrag steht auf dem Konto der Bank (Gegenkonto)
PAID = 'purpose_first'


@pytest.fixture
def db(tmp_db):
    """Giro auf 1800, Verrechnungskonto ohne Bank auf 1460 als eigenes Konto (per SQL: die App kann das noch nicht), Kasse 1600."""
    bank_account(tmp_db, 'Transit-Giro', 1800)
    execute(tmp_db, "INSERT INTO Accounts (Name, IsCash, SKRAccount) VALUES ('Verrechnung', 1, 1460)")
    return tmp_db


def _giro(db):
    return next(a[0] for a in db.fetch_accounts() if a[1] == 'Transit-Giro')


def _movement(db, amount):
    return db.insert_booking(DAY, Decimal(amount), account_id=_giro(db), booking_type='bank',
                             recipient_client='Transit-Empfänger', text='Transit-Bewegung')


def _child(db, bank, amount, number, counter, form):
    return db.insert_booking(DAY, Decimal(amount), coa_id=coa(db, number), counter_coa_id=coa(db, counter),
                             booking_type='entry', parent_booking_id=bank, entry_form=form, text='Transit-Satz')


def _unbalanced(db):
    return [(row[0], row[3]) for row in db.find_unbalanced_splits(D1, D2)]


def _dump(db):
    with closing(db._get_connection()) as conn:
        return list(conn.iterdump())


def test_the_clearing_account_is_an_own_account(db):
    assert coa(db, 1460) in db.get_bank_coa_ids() and coa(db, 1600) in db.get_bank_coa_ids()


@pytest.mark.parametrize('form', [MIRROR, 'mirror_legacy', None], ids=['counter', 'legacy', 'ohne-Form'])
def test_the_transit_through_the_clearing_account_adds_up(db, form):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, form)
    _child(db, bank, '-100', 6815, 1460, PAID)
    assert _unbalanced(db) == []


def test_the_mirror_alone_adds_up(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    assert _unbalanced(db) == []


def test_the_transit_may_be_split_over_two_rows(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-60', 6815, 1460, PAID)
    _child(db, bank, '-40', 6800, 1460, PAID)
    assert _unbalanced(db) == []


def test_a_row_booked_too_much_on_the_account_of_the_movement_is_reported(db):
    """„1460 an 1800“ −100 und „6815 an 1800“ −30 bei −100: Die App liefert den Rest +30 (zu viel kontiert)."""
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-30', 6815, 1800, PAID)
    assert _unbalanced(db) == [(bank, Decimal('30'))]


def test_the_transit_and_a_row_on_the_account_of_the_movement_add_up_together(db):
    bank = _movement(db, '-130')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-100', 6815, 1460, PAID)
    _child(db, bank, '-30', 6800, 1800, PAID)
    assert _unbalanced(db) == []


@pytest.mark.parametrize('counter', [1460, 1600], ids=['verrechnung', 'kasse'])
def test_without_the_mirror_a_row_over_another_own_account_counts_as_before(db, counter):
    """„6815 an 1600“ bzw. „6815 an 1460“ als einziges Kind einer Giro-Bewegung zählt mit."""
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 6815, counter, PAID)
    assert _unbalanced(db) == []
    other = _movement(db, '-50')
    _child(db, other, '-20', 6815, counter, PAID)
    assert _unbalanced(db) == [(other, Decimal('-30'))]


def test_the_same_pattern_over_the_cash_account_adds_up(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1600, 1800, MIRROR)
    _child(db, bank, '-100', 6815, 1600, PAID)
    assert _unbalanced(db) == []


def test_a_transit_row_that_pays_in_the_other_direction_cancels_too(db):
    """„Transitkonto an Aufwand“ (liquid_first) neben dem Spiegel: wirkt auf die Bewegung ebenfalls nicht."""
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-100', 1460, 6815, 'liquid_first')
    assert _unbalanced(db) == []


def test_a_row_over_the_cash_account_beside_a_mirror_over_1460_counts_as_before(db):
    """Der Spiegel nennt nur 1460; „6815 an 1600“ läuft nicht über das Transitkonto und zählt mit dem Betrag."""
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-100', 6815, 1600, PAID)
    assert _unbalanced(db) == [(bank, Decimal('100'))]


# ── der Editor ───────────────────────────────────────────────────────────────

def test_the_editor_shows_no_rest_for_the_transit_and_the_row_over_1460_carries_no_sign(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    over = _child(db, bank, '-100', 6815, 1460, PAID)

    rows, amount = editor_rows(db, bank)

    assert editor_rest(db, bank) == 0.0
    (row,) = [r for r in rows if r['id'] == str(over)]
    assert row['sign'] == 0.0 and row['coa'] == coa(db, 6815)
    assert amount == 0.0            # der ausgeblendete Spiegel (−100) mindert den Betrag der Summenzeile


def test_the_row_over_1460_carries_the_sign_zero_in_the_page(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-100', 6815, 1460, PAID)
    assert 'data-sign="0"' in PageTransactions(db, edit_transaction_id=bank)


def test_the_editor_shows_no_rest_when_the_transit_is_split(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-60', 6815, 1460, PAID)
    _child(db, bank, '-40', 6800, 1460, PAID)
    assert editor_rest(db, bank) == 0.0


def test_the_editor_deducts_the_effect_of_a_hidden_mirror_from_the_amount(db):
    """−130 mit ausgeblendetem Spiegel „1600 an 1800“ −100 und „6815 an 1800“ −30: Rest 0."""
    bank = _movement(db, '-130')
    _child(db, bank, '-100', 1600, 1800, MIRROR)
    _child(db, bank, '-30', 6815, 1800, PAID)

    rows, amount = editor_rows(db, bank)

    assert len(rows) == 1 and rows[0]['sign'] == 1.0         # der Spiegel steht nicht im Editor
    assert amount == -30.0 and editor_rest(db, bank) == 0.0
    assert _unbalanced(db) == []


def test_the_editor_keeps_its_rest_without_a_mirror(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-60', 6815, 1800, PAID)

    rows, amount = editor_rows(db, bank)

    assert amount == -100.0 and [r['sign'] for r in rows] == [1.0]
    assert editor_rest(db, bank) == -40.0
    assert _unbalanced(db) == [(bank, Decimal('-40'))]


def test_the_editor_shows_the_too_much_booked_rest_the_check_reports(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-30', 6815, 1800, PAID)
    assert editor_rest(db, bank) == 30.0 and _unbalanced(db) == [(bank, Decimal('30'))]


# ── die Buchungsliste ────────────────────────────────────────────────────────

COMPLETE = 'Bank + Buchungssätze vollständig'


def test_the_list_counts_the_transit_movement_as_complete(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-100', 6815, 1460, PAID)

    html = PageTransactions(db, date_from=D1, date_to=D2)

    assert COMPLETE in html and 'offener Rest' not in html and "class='transaction-row row-ok split-row'" in html


def test_the_list_counts_a_movement_with_the_mirror_alone_as_complete(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    html = PageTransactions(db, date_from=D1, date_to=D2)
    assert COMPLETE in html and 'offener Rest' not in html


def test_the_list_still_shows_a_rest_when_the_row_beside_the_mirror_books_too_much(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-30', 6815, 1800, PAID)
    html = PageTransactions(db, date_from=D1, date_to=D2)
    assert 'offener Rest' in html and COMPLETE not in html


# ── Dashboard und rein lesend ────────────────────────────────────────────────

def test_the_dashboard_does_not_fail_for_the_transit_movement(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-100', 6815, 1460, PAID)

    totals, monthly = dashboard(db, D1, D2)

    assert isinstance(totals, dict) and isinstance(monthly, list)
    assert isinstance(PageDashboard(db, D1, D2), str)


def test_all_of_it_only_reads(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-100', 6815, 1460, PAID)
    other = _movement(db, '-130')
    _child(db, other, '-100', 1600, 1800, MIRROR)
    _child(db, other, '-30', 6815, 1800, PAID)
    before = _dump(db)

    db.find_unbalanced_splits(D1, D2)
    for booking in (bank, other):
        editor_rows(db, booking)
        editor_rest(db, booking)
        PageTransactions(db, edit_transaction_id=booking)
    PageTransactions(db, date_from=D1, date_to=D2)
    dashboard(db, D1, D2)
    PageDashboard(db, D1, D2)

    assert _dump(db) == before

# ── bekannte Lesart (Teil 2) ─────────────────────────────────────────────────

# ── der Abgleich über Quellgruppen ───────────────────────────────────────────

def _group(db, name, rows):
    """Unverknüpfte Sätze einer Quellgruppe am Tag der Bewegung; ``rows``: ``(Konto, Gegenkonto, Betrag, Form)``."""
    ids = [db.insert_booking(DAY, Decimal(amount), coa_id=coa(db, number), counter_coa_id=coa(db, counter),
                             booking_type='entry', entry_form=form, text='Transit-Gruppe')
           for number, counter, amount, form in rows]
    execute(db, f"UPDATE Bookings SET SourceGroup = '{name}' WHERE ID IN ({', '.join(str(i) for i in ids)})")
    for ident, (_number, _counter, _amount, form) in zip(ids, rows):
        if form is None:                      # ohne Angabe leitet `insert_booking` die Form ab; hier steht sie nicht
            execute(db, f'UPDATE Bookings SET EntryForm = NULL WHERE ID = {ident}')
    return ids


def _children(db, bank):
    with closing(db._get_connection()) as conn:
        return sorted(row[0] for row in conn.execute('SELECT ID FROM Bookings WHERE ParentBooking_ID = ?', (bank,)))


def test_the_mirror_row_of_the_group_is_read_as_the_check_reads_it(db):
    """Der Spiegel „1460 an 1800“ mit ``mirror_counter`` über −100 bewegt den Giro um −100 (das Konto der Bank steht auf der Gegenseite)."""
    parent = frozenset({coa(db, 1800)})
    own = db.get_bank_coa_ids()
    assert bank_effect(MIRROR, -100, coa(db, 1460), coa(db, 1800), parent, own) == -100
    assert bank_effect('mirror_coa', -100, coa(db, 1800), coa(db, 1460), parent, own) == -100


@pytest.mark.parametrize('mirror', [(1460, 1800, MIRROR), (1800, 1460, 'mirror_coa')], ids=['counter', 'coa'])
def test_one_group_with_a_mirror_of_a_known_reading_is_linked_and_adds_up(db, mirror):
    number, counter, form = mirror
    bank = _movement(db, '-100')
    ids = _group(db, 'G1', [(number, counter, '-100', form), (6300, 1460, '-100', PAID)])

    db.link_bank_to_entries()

    assert _children(db, bank) == sorted(ids)
    assert _unbalanced(db) == []


@pytest.mark.parametrize('form', ['mirror_legacy', None], ids=['legacy', 'ohne-Form'])
def test_one_group_with_a_mirror_of_an_unknown_reading_is_not_linked(db, form):
    bank = _movement(db, '-100')
    _group(db, 'G1', [(1460, 1800, '-100', form), (6300, 1460, '-100', PAID)])

    db.link_bank_to_entries()

    assert _children(db, bank) == []


def test_two_groups_that_do_not_add_up_together_are_not_linked(db):
    """G1 (Spiegel −60, „6300 an 1460“ −60) und G2 („6310 an 1460“ −30, „6320 an 1800“ −10) ergeben −70, nicht −100."""
    bank = _movement(db, '-100')
    _group(db, 'G1', [(1460, 1800, '-60', MIRROR), (6300, 1460, '-60', PAID)])
    _group(db, 'G2', [(6310, 1460, '-30', PAID), (6320, 1800, '-10', PAID)])

    db.link_bank_to_entries()

    assert _children(db, bank) == []


def test_two_groups_that_add_up_together_are_both_linked(db):
    bank = _movement(db, '-100')
    first = _group(db, 'G1', [(1460, 1800, '-60', MIRROR), (6300, 1460, '-60', PAID)])
    second = _group(db, 'G2', [(6320, 1800, '-40', PAID)])

    db.link_bank_to_entries()

    assert _children(db, bank) == sorted(first + second)
    assert _unbalanced(db) == []


def test_two_groups_with_an_unknown_mirror_are_not_linked_together(db):
    bank = _movement(db, '-100')
    _group(db, 'G1', [(1460, 1800, '-60', 'mirror_legacy'), (6300, 1460, '-60', PAID)])
    _group(db, 'G2', [(6320, 1800, '-40', PAID)])

    db.link_bank_to_entries()

    assert _children(db, bank) == []


# ── die Zählung der Liquiditätsrechnung (Voranmeldung) ───────────────────────

def _ustva_unbalanced(db):
    report = db.get_ustva(2026, 5, 'monat')
    return report.unbalanced_count, report.unbalanced_amount


def test_the_count_of_unbalanced_movements_leaves_the_transit_movement_out(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-100', 6815, 1460, PAID)
    assert _ustva_unbalanced(db) == (0, 0)


def test_the_count_of_unbalanced_movements_counts_a_row_booked_too_much(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-30', 6815, 1800, PAID)
    assert _ustva_unbalanced(db) == (1, to_minor(Decimal('30')))
    assert _unbalanced(db) == [(bank, Decimal('30'))]


# ── der freie Betrag eines Ausgangs ──────────────────────────────────────────

def _free(db, booking):
    with closing(db._get_connection()) as conn:
        return db._booking_free_outgoing_minor(conn, booking, db.get_bank_coa_ids())


def test_nothing_of_the_transit_movement_is_free(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-100', 6815, 1460, PAID)
    assert _free(db, bank) == 0


def test_the_free_amount_without_a_mirror_stays_as_before(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-30', 6815, 1800, PAID)
    assert _free(db, bank) == to_minor(Decimal('70'))


# ── der Editor: Wirkung der ausgeblendeten Spiegel ───────────────────────────

def _hidden_effect(db, bank):
    return data_block(Dom(PageTransactions(db, edit_transaction_id=bank)), 'SPLIT_DATA')['hiddenEffect']


def test_the_page_carries_the_effect_of_the_hidden_mirror(db):
    bank = _movement(db, '-130')
    _child(db, bank, '-100', 1600, 1800, MIRROR)
    _child(db, bank, '-30', 6815, 1800, PAID)
    assert _hidden_effect(db, bank) == -100.0


def test_the_page_carries_the_effect_of_a_hidden_mirror_over_1460(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-100', 1460, 1800, MIRROR)
    _child(db, bank, '-100', 6815, 1460, PAID)
    assert _hidden_effect(db, bank) == -100.0


def test_the_page_carries_no_hidden_effect_without_a_hidden_mirror(db):
    bank = _movement(db, '-100')
    _child(db, bank, '-60', 6815, 1800, PAID)
    assert _hidden_effect(db, bank) == 0.0


# ── Zwischenkonto nur, wenn es genau aufgeht ────────────────────────────────

# (Sätze als (Form, Betrag, Konto, Gegenkonto)) → Zwischenkonten
SETTLED = [
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), ('purpose_first', -100, COST, CLEARING)], {CLEARING}, id='genau'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), ('purpose_first', -60, COST, CLEARING),
                  ('purpose_first', -40, COST_2, CLEARING)], {CLEARING}, id='genau-in-zwei-teilen'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO)], set(), id='nur-der-spiegel-reicht-nichts-weiter'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), ('purpose_first', -60, COST, CLEARING)], set(), id='teilbetrag'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), ('purpose_first', -10, COST, CLEARING)], set(), id='tippfehler'),
    pytest.param([('mirror_counter', -100, CASH, GIRO), ('purpose_first', -30, COST, CASH)], set(), id='barbeleg-unter-abhebung'),
    pytest.param([('mirror_coa', -100, CLEARING, GIRO), ('purpose_first', -100, COST, CLEARING)], set(), id='spiegel-gegenläufig'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), ('purpose_first', -100, COST, CLEARING),
                  ('mirror_counter', -50, CASH, GIRO), ('purpose_first', -20, COST, CASH)], {CLEARING}, id='eines-von-zweien'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), ('purpose_first', -100, COST, CLEARING),
                  ('purpose_first', -30, COST, GIRO)], {CLEARING}, id='satz-am-konto-der-bewegung-zählt-nicht-zum-transit'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), ('purpose_first', -100, COST, CLEARING),
                  ('purpose_first', -30, COST, None)], {CLEARING}, id='unvollständiger-satz-zählt-nicht-zum-transit'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), ('purpose_first', None, COST, CLEARING)], set(), id='leerer-betrag'),
    pytest.param([('purpose_first', -100, COST, CLEARING)], set(), id='ohne-spiegel'),
    pytest.param([('mirror_counter', -60, CLEARING, GIRO), ('mirror_counter', -40, CLEARING, GIRO),
                  ('purpose_first', -100, COST, CLEARING)], {CLEARING}, id='zwei-spiegel-zusammen'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), ('liquid_first', -100, CLEARING, COST)], {CLEARING}, id='geldkonto-vorne'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), (None, -100, COST, CLEARING)], {CLEARING}, id='zahlung-ohne-form'),
    # nur die Geldseite einer Zahlung sagt, was das Konto abgibt
    pytest.param([('mirror_coa', -100, GIRO, CASH), ('transfer', -100, COST, CASH)], set(), id='umbuchung-über-das-konto'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), ('purpose_first', -100, COST, CLEARING),
                  ('transfer', 0, COST, CLEARING)], set(), id='umbuchung-daneben'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), ('purpose_first', -100, CLEARING, COST)], set(), id='konto-auf-der-zweckseite'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), ('mirror_coa', -100, COST, CLEARING)], set(), id='spiegel-form-ohne-spiegel'),
    # ein Satz zwischen zwei Kandidaten: Geldseite zählt, das andere Konto scheidet aus
    pytest.param([('mirror_counter', -60, CLEARING, GIRO), ('mirror_counter', -40, CASH, GIRO), ('purpose_first', -20, CASH, CLEARING),
                  ('purpose_first', -40, COST, CLEARING), ('purpose_first', -20, COST_2, CASH)], {CLEARING}, id='satz-zwischen-zwei-kandidaten'),
    pytest.param([('mirror_counter', -100, CLEARING, GIRO), ('purpose_first', -100, COST, CLEARING),
                  ('mirror_counter', -50, CLEARING, OTHER)], set(), id='spiegel-zu-einem-dritten-konto'),
]


@pytest.mark.parametrize('entries, expected', SETTLED)
def test_an_account_is_a_transit_account_only_if_the_rows_over_it_add_up_to_the_mirror(entries, expected):
    assert settled_transit_coa_ids(iter(entries), PARENT, OWN) == frozenset(expected)
    assert settled_transit_coa_ids(entries, PARENT, OWN, known_reading=True) == frozenset(expected)


@pytest.mark.parametrize('form', ['mirror_legacy', None])
def test_a_mirror_of_an_unknown_reading_settles_only_for_the_check(form):
    entries = [(form, -100, CLEARING, GIRO), ('purpose_first', -100, COST, CLEARING)]
    assert settled_transit_coa_ids(entries, PARENT, OWN) == frozenset({CLEARING})
    assert settled_transit_coa_ids(entries, PARENT, OWN, known_reading=True) is None         # der Abgleich verknüpft dann nicht
    # auch neben einem Spiegel bekannter Lesart zum selben Konto, und auch, wenn es roh gelesen nicht aufginge
    mixed = [('mirror_counter', -60, CLEARING, GIRO), (form, -40, CLEARING, GIRO), ('purpose_first', -100, COST, CLEARING)]
    assert settled_transit_coa_ids(mixed, PARENT, OWN) == frozenset({CLEARING})
    assert settled_transit_coa_ids(mixed, PARENT, OWN, known_reading=True) is None
    half = [(form, -50, CLEARING, GIRO), ('purpose_first', -20, COST, CLEARING)]
    assert settled_transit_coa_ids(half, PARENT, OWN) == frozenset()
    assert settled_transit_coa_ids(half, PARENT, OWN, known_reading=True) is None
    # der Spiegel allein (kein Satz über das Konto) braucht keine Lesart des Transits
    assert settled_transit_coa_ids([(form, -100, CLEARING, GIRO)], PARENT, OWN, known_reading=True) == frozenset()


def test_without_an_account_of_the_movement_nothing_is_settled():
    entries = [('mirror_counter', -100, CLEARING, GIRO), ('purpose_first', -100, COST, CLEARING)]
    for parent in (None, frozenset()):
        assert settled_transit_coa_ids(entries, parent, OWN) == frozenset()


@pytest.mark.parametrize('transit, amount', [(1460, '-10'), (1460, '-60'), (1600, '-30')],
                         ids=['tippfehler', 'teilbetrag', 'barbeleg-unter-abhebung'])
def test_a_transit_that_does_not_add_up_is_reported_and_counts_in_the_editor(db, transit, amount):
    """Was nicht genau aufgeht, zählt mit: Die Bewegung fällt in der Prüfung auf, der Editor rechnet den Satz mit."""
    bank = _movement(db, '-100')
    _child(db, bank, '-100', transit, 1800, MIRROR)
    over = _child(db, bank, amount, 6815, transit, PAID)

    assert _unbalanced(db) == [(bank, -Decimal(amount))]
    rows, _amount = editor_rows(db, bank)
    (row,) = [r for r in rows if r['id'] == str(over)]
    assert row['sign'] == 1.0
    assert editor_rest(db, bank) == float(-Decimal(amount))
    html = PageTransactions(db, date_from=D1, date_to=D2)
    assert 'offener Rest' in html and COMPLETE not in html


def test_a_group_whose_transit_does_not_add_up_is_not_linked(db):
    bank = _movement(db, '-100')
    _group(db, 'G1', [(1460, 1800, '-100', MIRROR), (6300, 1460, '-60', PAID)])

    db.link_bank_to_entries()

    assert _children(db, bank) == []


def test_a_group_over_a_mirror_of_an_unknown_reading_is_not_linked_even_if_it_adds_up_raw(db):
    """Roh gelesen ginge es auf (−50 + −50); die Prüfung läse danach einen Geldtransit und meldete einen Rest."""
    bank = _movement(db, '-100')
    _group(db, 'G1', [(1800, 1460, '-50', 'mirror_legacy'), (6300, 1460, '-50', PAID)])

    db.link_bank_to_entries()

    assert _children(db, bank) == []


@pytest.mark.parametrize('rows, rest', [
    ([('-100', 1800, 1600, 'mirror_coa'), ('-100', 6300, 1600, 'transfer')], None),
    ([('-60', 1460, 1800, MIRROR), ('-40', 1600, 1800, MIRROR), ('-20', 1600, 1460, PAID), ('-40', 6300, 1460, PAID),
      ('-20', 6310, 1600, PAID)], '20'),
], ids=['umbuchung-über-die-kasse', 'satz-zwischen-zwei-zwischenkonten'])
def test_a_transit_that_is_not_read_safely_is_reported(db, rows, rest):
    bank = _movement(db, '-100')
    for amount, number, counter, form in rows:
        _child(db, bank, amount, number, counter, form)

    reported = _unbalanced(db)

    assert [ident for ident, _rest in reported] == [bank]
    if rest is not None:
        assert reported[0][1] == Decimal(rest)
