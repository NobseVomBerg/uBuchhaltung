# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Ein Konto, das ein früherer Import der WISO-Datenbank nicht kannte, trägt ein weiterer nach.

Der erste Lauf kam ohne den Standard-Kontenrahmen: Die Sätze stehen in den Büchern, auf einer Seite ohne Konto. Nennt die Datei es jetzt, bekommt die
Zeile es – nur die leere Seite, nur wenn sonst alles gleicht und der Satz mit dem Konto nicht anders zu lesen ist. Nichts davon legt eine Buchung an.
"""
import os
import time
from decimal import Decimal

import pytest

import userctx
from tests.entry_form_helpers import bank_account, euer, execute, query, wiso_database, wiso_row
from tests.test_wiso_fdb_completeness import standard_chart
from tests.test_wiso_fdb_subaccounts_afa import CHART, CORRECTED_PLAN, _afa_records, _asset, _correction, _fdb

ACCOUNTS = "SELECT b.Text, c.AccountNumber, g.AccountNumber, b.Amount, b.EntryForm FROM Bookings b LEFT JOIN ChartOfAccounts c ON c.ID = b.COA_ID " \
           "LEFT JOIN ChartOfAccounts g ON g.ID = b.CounterCOA_ID ORDER BY b.ID"


@pytest.fixture
def db(tmp_db):
    os.makedirs(userctx.user_data_dir(), exist_ok=True)
    bank_account(tmp_db, 'Giro', 1800)
    return tmp_db


def load(db, path, **kwargs):
    return db.import_wiso_fdb(path, today='2026-06-30', **kwargs)


def sql_log():
    with open(os.path.join(userctx.user_data_dir(), 'sql_operations.sql'), encoding='utf-8') as handle:
        return handle.read()


def unmapped(path, *more):
    """Zwei Sätze auf dem Konto 4711, das nur der Standard-Kontenrahmen kennt, und einer auf einem bekannten."""
    return wiso_database(path, [wiso_row(4711, 1200, 119.0, 'U-1', 'Papier', TAXRATE=19.0, AMOUNTNET=100.0), wiso_row(4980, 1200, 20.0, 'U-2', 'Kabel'),
                                wiso_row(1200, 4711, 30.0, 'U-3', 'Gutschrift'), *more])


def test_a_later_run_with_the_standard_chart_fills_in_the_account(db, tmp_path):
    client, standard = unmapped(tmp_path / 'a.fdb'), standard_chart(tmp_path / 'b.fdb', (4711, 6815, 'Bürobedarf'))
    first = load(db, client)
    assert list(first['missing_coa']) == [4711] and [row[1:3] for row in query(db, ACCOUNTS)] == [(None, 1800), (6850, 1800), (1800, None)]

    second = load(db, client, standard_chart_path=standard)
    assert (second['imported'], second['skipped'], second['accounts_filled'], second['form_conflicts_count'], second['missing_coa']) == (0, 3, 2, 0, {})
    assert query(db, ACCOUNTS) == [('Papier', 6815, 1800, -1_190_000, 'purpose_first'), ('Kabel', 6850, 1800, -200_000, 'purpose_first'),
                                   ('Gutschrift', 1800, 6815, 300_000, 'liquid_first')]
    assert sql_log().count('UPDATE Bookings SET COA_ID = COALESCE(COA_ID, ') == 2

    third = load(db, client, standard_chart_path=standard)
    assert (third['skipped'], third['accounts_filled']) == (3, 0)


def test_an_account_that_makes_the_entry_a_different_one_is_not_filled_in(db, tmp_path):
    """4711 ist im Standard-Kontenrahmen ein Zahlungskonto der App: Der Satz hieße mit ihm etwas anderes. Er bleibt und wird genannt."""
    bank_account(db, 'Zweites', 1810)
    client = wiso_database(tmp_path / 'a.fdb', [wiso_row(4980, 4711, 20.0, 'U-1', 'Kabel')])
    load(db, client)
    before = query(db, ACCOUNTS)
    result = load(db, client, standard_chart_path=standard_chart(tmp_path / 'b.fdb', (4711, 1810, 'Bank 2')))
    assert query(db, ACCOUNTS) == before == [('Kabel', 6850, None, 200_000, 'transfer')]
    assert (result['imported'], result['accounts_filled'], result['form_conflicts_count']) == (0, 0, 1)


@pytest.mark.parametrize('change', ["Amount = -999", "Text = 'von Hand'", "DateBooking = '2026-01-03'", "COA_ID = (SELECT ID FROM ChartOfAccounts WHERE AccountNumber = 6805)",
                                    "CounterCOA_ID = (SELECT ID FROM ChartOfAccounts WHERE AccountNumber = 1600)"])
@pytest.mark.parametrize('number', ['U-1', 'U-3'])
def test_an_entry_the_user_changed_stays_as_it_is(db, tmp_path, number, change):
    """In U-1 fehlt das Konto, in U-3 das Gegenkonto."""
    client = unmapped(tmp_path / 'a.fdb')
    load(db, client)
    execute(db, f"UPDATE Bookings SET {change} WHERE DocumentNumber = '{number}'")
    before = query(db, f"SELECT * FROM Bookings WHERE DocumentNumber = '{number}'")
    result = load(db, client, standard_chart_path=standard_chart(tmp_path / 'b.fdb', (4711, 6815, 'Bürobedarf')))
    assert query(db, f"SELECT * FROM Bookings WHERE DocumentNumber = '{number}'") == before and (result['imported'], result['accounts_filled']) == (0, 1)


def test_an_account_the_user_assigned_stays_when_the_file_still_does_not_know_it(db, tmp_path):
    """So rät es die Seite: das Konto anlegen und den Buchungen zuweisen. Ein weiterer Lauf legt sie nicht noch einmal an."""
    client = unmapped(tmp_path / 'a.fdb')
    load(db, client)
    execute(db, 'UPDATE Bookings SET COA_ID = (SELECT ID FROM ChartOfAccounts WHERE AccountNumber = 6815) WHERE COA_ID IS NULL')
    before = query(db, ACCOUNTS)
    for standard in (None, standard_chart(tmp_path / 'b.fdb', (4711, 6815, 'Bürobedarf'))):
        result = load(db, client, standard_chart_path=standard)
        assert result['imported'] == 0 and before[0][1] == 6815 == query(db, ACCOUNTS)[0][1]
    assert query(db, ACCOUNTS)[:2] == before[:2] and result['accounts_filled'] == 1                    # nur die Gutschrift, die noch leer war


def test_two_equal_entries_each_get_their_own_account(db, tmp_path):
    """Gleicher Tag, Betrag und Text, zwei unbekannte Konten: Der Vermerk der Quelle sagt, welche Zeile welcher Satz ist."""
    rows = [wiso_row(account, 1200, 50.0, 'U-1', 'gleich', ACCOUNTINGID=700, ID=number) for number, account in ((1, 4711), (2, 4712))]
    load(db, wiso_database(tmp_path / 'a.fdb', rows))
    turned = wiso_database(tmp_path / 'c.fdb', rows[::-1])
    result = load(db, turned, standard_chart_path=standard_chart(tmp_path / 'b.fdb', (4711, 6815, 'Bürobedarf'), (4712, 6805, 'Telefon')))
    assert result['accounts_filled'] == 2 and [row[1] for row in query(db, ACCOUNTS)] == [6815, 6805]


STANDARD = (4711, 6815, 'Bürobedarf'), (4712, 6805, 'Telefon')
#: Zwei Sätze eines Vorgangs, auf der bekannten Seite, im Text und am Tag gleich
FIRST = dict(account=4711, counter=1200, gross=50.0, ref='U-1', text='gleich', ACCOUNTINGID=700, ID=1)


def without_notes(db, tmp_path, second, change='SELECT 1'):
    """Zwei Sätze (``FIRST`` und ein zweiter, der in ``second`` abweicht), importiert von einer Version ohne die Vermerke der Quelle; danach ein Lauf mit dem
    Standard-Kontenrahmen und der umgekehrten Reihenfolge. Ergebnis und Konten der Zeilen."""
    rows = [wiso_row(**{**FIRST, **more}) for more in ({}, {'account': 4712, 'ID': 2, **second})]
    load(db, wiso_database(tmp_path / 'a.fdb', rows))
    execute(db, 'DELETE FROM BookingSources')
    execute(db, change)
    result = load(db, wiso_database(tmp_path / 'c.fdb', rows[::-1]), standard_chart_path=standard_chart(tmp_path / 'b.fdb', *STANDARD))
    assert result['imported'] == 0
    return result, [row[1] for row in query(db, ACCOUNTS)]


@pytest.mark.parametrize('second', [dict(TAXRATE=7.0), dict(ref='U-2'), dict(account=4712, counter=1200, gross=-50.0)], ids=['Steuersatz', 'Beleg-Nr.', 'Vorzeichen'])
def test_without_a_note_of_the_source_every_detail_tells_two_entries_apart(db, tmp_path, second):
    if 'gross' in second:                                                                              # ein Vorzeichen trägt nur eine Umbuchung
        second = {**second, 'counter': 4980}
        with pytest.MonkeyPatch.context() as patch:
            patch.setitem(FIRST, 'counter', 4980)
            result, accounts = without_notes(db, tmp_path, second)
    else:
        result, accounts = without_notes(db, tmp_path, second)
    assert (result['accounts_filled'], result['accounts_unclear'], accounts) == (2, 0, [6815, 6805])


def test_an_account_that_would_be_a_guess_stays_empty_and_is_counted(db, tmp_path):
    """Nichts unterscheidet die beiden Zeilen: Welche zu welchem Konto gehört, weiß nur der Nutzer – auch, wenn eine davon in der App gelöscht ist."""
    result, accounts = without_notes(db, tmp_path, {})
    assert (result['accounts_filled'], result['accounts_unclear'], accounts) == (0, 2, [None, None])
    execute(db, 'DELETE FROM Bookings WHERE ID = (SELECT MIN(ID) FROM Bookings)')
    result = load(db, str(tmp_path / 'c.fdb'), standard_chart_path=str(tmp_path / 'b.fdb'))
    assert (result['imported'], result['accounts_filled'], result['accounts_unclear']) == (0, 0, 1)


def test_an_account_that_is_still_unknown_makes_the_other_a_guess_too(db, tmp_path):
    """Von zwei gleichen Sätzen kennt der Kontenrahmen erst ein Konto: Welche Zeile es bekommt, steht darum noch nicht fest. Auch später nicht. Der dritte hat
    einen eigenen Text, ihn betrifft das nicht."""
    rows = [wiso_row(**FIRST), wiso_row(**{**FIRST, 'account': 4712, 'ID': 2}), wiso_row(**{**FIRST, 'text': 'anders', 'ID': 3})]
    file = wiso_database(tmp_path / 'a.fdb', rows)
    load(db, file)
    execute(db, 'DELETE FROM BookingSources')
    one, both = standard_chart(tmp_path / 'd.fdb', STANDARD[0]), standard_chart(tmp_path / 'b.fdb', *STANDARD)
    for chart, filled, unclear in ((one, 1, 1), (both, 0, 2), (both, 0, 2)):
        result = load(db, file, standard_chart_path=chart)
        assert (result['imported'], result['accounts_filled'], result['accounts_unclear']) == (0, filled, unclear)
        assert query(db, NOTES) == [('U-1', None, None), ('U-1', None, None), ('U-1', 6815, 3)]


@pytest.mark.parametrize('unknown, known', [('account', 'counter'), ('counter', 'account')])
def test_an_entry_that_differs_on_the_known_side_is_no_guess(db, tmp_path, unknown, known):
    """Der andere Satz bucht auf der bekannten Seite ein anderes Konto: Seine Zeile kann es nicht sein, auch solange der Kontenrahmen seine zweite nicht kennt."""
    entries = [{**FIRST, 'ID': number, unknown: late, known: account} for number, late, account in ((1, 4711, 1200), (2, 4712, 8400), (3, 4713, 8400))]
    file = wiso_database(tmp_path / 'a.fdb', [wiso_row(**entry) for entry in entries])
    load(db, file)
    execute(db, 'DELETE FROM BookingSources')
    result = load(db, file, standard_chart_path=standard_chart(tmp_path / 'd.fdb', STANDARD[0]))
    assert result['accounts_filled'] == 1 and [row[2] for row in query(db, NOTES)] == [1, None, None]
    assert query(db, ACCOUNTS)[0][1:3] == ((6815, 1800) if unknown == 'account' else (1800, 6815))


def test_equal_entries_with_the_same_account_are_no_guess(db, tmp_path):
    result, accounts = without_notes(db, tmp_path, {'account': 4711})
    assert (result['accounts_filled'], result['accounts_unclear'], accounts) == (2, 0, [6815, 6815])


def test_an_entry_the_user_deleted_does_not_give_its_account_to_another(db, tmp_path):
    result, accounts = without_notes(db, tmp_path, {'ref': 'U-2'}, change="DELETE FROM Bookings WHERE DocumentNumber = 'U-1'")
    assert (result['accounts_filled'], accounts) == (1, [6805])


def test_an_entry_without_a_form_stays_empty_and_is_counted(db, tmp_path):
    """Wie die App seinen Betrag liest, stünde mit dem Konto nicht fest."""
    client = unmapped(tmp_path / 'a.fdb')
    load(db, client)
    execute(db, 'UPDATE Bookings SET EntryForm = NULL')
    before = query(db, ACCOUNTS)
    result = load(db, client, standard_chart_path=standard_chart(tmp_path / 'b.fdb', *STANDARD))
    assert (result['imported'], result['accounts_filled'], result['accounts_unclear']) == (0, 0, 2) and query(db, ACCOUNTS) == before


@pytest.mark.parametrize('group', [None, 700])
@pytest.mark.parametrize('change', ["Text = 'Druckerpapier'", 'Amount = 2 * Amount', "DateBooking = '2026-01-03'"])
def test_a_changed_entry_is_neither_added_again_nor_left_empty_in_silence(db, tmp_path, group, change):
    """Geändert ist nur eines; dass auf der einen Seite noch kein Konto steht, ist keine zweite Abweichung."""
    client = wiso_database(tmp_path / 'a.fdb', [wiso_row(4711, 1200, 50.0, 'U-1', 'Papier', ACCOUNTINGID=group)])
    load(db, client)
    result = load(db, client)                                    # das Konto fehlt weiter: nichts nachzutragen
    assert (result['skipped'], result['accounts_filled'], result['accounts_unclear']) == (1, 0, 0)
    execute(db, f'UPDATE Bookings SET {change}')
    before = query(db, ACCOUNTS)
    result = load(db, client, standard_chart_path=standard_chart(tmp_path / 'b.fdb', *STANDARD))
    assert (result['imported'], result['skipped'], result['accounts_filled'], result['accounts_unclear']) == (0, 1, 0, 1) and query(db, ACCOUNTS) == before


NOTES = 'SELECT b.DocumentNumber, c.AccountNumber, s.SourceRow FROM Bookings b LEFT JOIN ChartOfAccounts c ON c.ID = b.COA_ID ' \
        'LEFT JOIN BookingSources s ON s.Booking_ID = b.ID ORDER BY b.ID'


@pytest.mark.parametrize('case', ['Reihenfolge', 'gelöscht', 'nur ein Konto bekannt'])
def test_a_run_in_between_does_not_mix_up_two_entries(db, tmp_path, case):
    """Die beiden Sätze unterscheidet nur die Beleg-Nr. Ein Lauf, der ihre Konten nicht (oder nur eines) kennt, vermerkt an jeder Zeile den richtigen – der
    nächste, der sie kennt, vertraut dem Vermerk."""
    rows = [wiso_row(**FIRST), wiso_row(**{**FIRST, 'account': 4712, 'ref': 'U-2', 'ID': 2})]
    load(db, wiso_database(tmp_path / 'a.fdb', rows))
    execute(db, 'DELETE FROM BookingSources')
    if case == 'gelöscht':
        execute(db, "DELETE FROM Bookings WHERE DocumentNumber = 'U-1'")
    file = wiso_database(tmp_path / 'c.fdb', rows if case == 'gelöscht' else rows[::-1])
    first = load(db, file, **({'standard_chart_path': standard_chart(tmp_path / 'd.fdb', STANDARD[0])} if case.startswith('nur') else {}))
    second = load(db, file, standard_chart_path=standard_chart(tmp_path / 'b.fdb', *STANDARD))
    want = [('U-1', 6815, 1), ('U-2', 6805, 2)]
    assert query(db, NOTES) == (want[1:] if case == 'gelöscht' else want)
    assert first['accounts_filled'] + second['accounts_filled'] == len(query(db, NOTES)) and second['accounts_unclear'] == 0


def test_two_equal_entries_with_unknown_accounts_get_no_note(db, tmp_path):
    """Solange ihre Konten fehlen, sind sie nicht zu unterscheiden: Ein Vermerk wäre geraten, und der nächste Lauf vertraute ihm. Was sonst ganz gleicht und
    einmalig ist, bekommt ihn."""
    rows = [wiso_row(**FIRST), wiso_row(**{**FIRST, 'account': 4712, 'ID': 2}), wiso_row(4711, 1200, 50.0, 'U-3', 'einmalig', ACCOUNTINGID=700, ID=3)]
    file = wiso_database(tmp_path / 'a.fdb', rows)
    load(db, file)
    execute(db, 'DELETE FROM BookingSources')
    execute(db, 'DELETE FROM Bookings WHERE ID = (SELECT MIN(ID) FROM Bookings)')
    load(db, file)
    assert query(db, NOTES) == [('U-1', None, None), ('U-3', None, 3)]
    result = load(db, file, standard_chart_path=standard_chart(tmp_path / 'b.fdb', *STANDARD))
    assert query(db, NOTES) == [('U-1', None, None), ('U-3', 6815, 3)] and (result['accounts_filled'], result['accounts_unclear']) == (1, 1)


@pytest.mark.parametrize('change', ["Text = 'von Hand'", "DocumentNumber = 'U-9'", 'TaxRate = 0.07', 'Amount = -1 - Amount'])
def test_an_entry_that_only_resembles_the_one_of_the_file_gets_no_note(db, tmp_path, change):
    file = wiso_database(tmp_path / 'a.fdb', [wiso_row(**FIRST)])
    load(db, file)
    execute(db, 'DELETE FROM BookingSources')
    execute(db, f'UPDATE Bookings SET {change}')
    assert load(db, file)['skipped'] == 1 and query(db, 'SELECT COUNT(*) FROM BookingSources') == [(0,)]


def test_entries_that_differ_in_their_sign_keep_their_notes_apart(db, tmp_path):
    rows = [wiso_row(8400, 4980, gross, 'U-1', 'gleich', ACCOUNTINGID=700, ID=number) for number, gross in ((1, 50.0), (2, -50.0))]
    load(db, wiso_database(tmp_path / 'a.fdb', rows))
    execute(db, 'DELETE FROM BookingSources')
    load(db, wiso_database(tmp_path / 'b.fdb', rows[::-1]))
    assert query(db, 'SELECT b.Amount, s.SourceRow FROM Bookings b JOIN BookingSources s ON s.Booking_ID = b.ID ORDER BY 2') == [(500_000, 1), (-500_000, 2)]


def test_the_entry_of_another_record_is_not_taken_even_if_it_looks_the_same(db, tmp_path):
    """Der erste Satz ist in der App gelöscht, der zweite steht dort jetzt auf dem Konto des ersten."""
    file = wiso_database(tmp_path / 'a.fdb', [wiso_row(**{**FIRST, 'account': account, 'ID': number}) for number, account in ((1, 4980), (2, 8400))])
    load(db, file)
    execute(db, 'DELETE FROM Bookings WHERE ID = (SELECT MIN(ID) FROM Bookings)')
    execute(db, 'UPDATE Bookings SET COA_ID = (SELECT ID FROM ChartOfAccounts WHERE AccountNumber = 6850)')
    assert load(db, file)['imported'] == 0 and query(db, NOTES) == [('U-1', 6850, 2)]


def test_an_entry_that_reads_differently_belongs_to_the_record_with_its_amount(db, tmp_path):
    """4711 ist inzwischen ein Zahlungskonto: Beide Sätze liest der Import anders, das Vorzeichen sagt nichts, der Betrag schon."""
    bank_account(db, 'Zweites', 1810)
    file = wiso_database(tmp_path / 'a.fdb', [wiso_row(4980, 4711, gross, 'U-1', 'Kabel', ACCOUNTINGID=700, ID=number) for number, gross in ((1, 20.0), (2, 30.0))])
    load(db, file)
    execute(db, 'DELETE FROM BookingSources')
    execute(db, 'DELETE FROM Bookings WHERE Amount = 200000')
    result = load(db, file, standard_chart_path=standard_chart(tmp_path / 'b.fdb', (4711, 1810, 'Bank 2')))
    assert (result['imported'], result['form_conflicts_count'], result['accounts_unclear']) == (0, 1, 0) and query(db, NOTES) == [('U-1', 6850, 2)]


def test_a_noted_entry_gets_its_record_before_one_without_a_note(db, tmp_path):
    rows = [wiso_row(**{**FIRST, 'ID': number}) for number in (1, 2)]
    file = wiso_database(tmp_path / 'a.fdb', rows)
    load(db, file)
    execute(db, 'DELETE FROM BookingSources WHERE SourceRow = 1')
    execute(db, 'UPDATE BookingSources SET SourceRow = 1')
    result = load(db, file, standard_chart_path=standard_chart(tmp_path / 'b.fdb', *STANDARD))
    assert result['accounts_filled'] == 2 and query(db, NOTES) == [('U-1', 6815, 2), ('U-1', 6815, 1)]


def test_a_note_that_stands_twice_counts_once(db, tmp_path):
    file = wiso_database(tmp_path / 'a.fdb', [wiso_row(**{**FIRST, 'account': account, 'ID': number}) for number, account in ((1, 4711), (2, 4712))])
    load(db, file)
    execute(db, 'UPDATE BookingSources SET SourceRow = 1')
    result = load(db, file, standard_chart_path=standard_chart(tmp_path / 'b.fdb', *STANDARD))
    assert (result['accounts_filled'], result['accounts_unclear']) == (1, 1) and [row[1] for row in query(db, NOTES)] == [6815, None]


def test_a_noted_entry_gets_the_details_an_older_version_left_out(db, tmp_path):
    file = wiso_database(tmp_path / 'a.fdb', [wiso_row(**{**FIRST, 'account': account, 'ID': number}) for number, account in ((1, 4711), (2, 4712))])
    load(db, file)
    execute(db, 'UPDATE BookingSources SET Stamp = NULL')
    load(db, file)
    assert query(db, 'SELECT COUNT(Stamp) FROM BookingSources') == [(2,)]


def test_a_note_at_the_wrong_entry_is_no_proof(db, tmp_path):
    """Eine ältere Version hat die Vermerke vertauscht: Die Beleg-Nr. widerspricht, also bleibt beides leer und wird genannt."""
    rows = [wiso_row(**FIRST), wiso_row(**{**FIRST, 'account': 4712, 'ref': 'U-2', 'ID': 2})]
    file = wiso_database(tmp_path / 'a.fdb', rows)
    load(db, file)
    execute(db, 'UPDATE BookingSources SET SourceRow = 3 - SourceRow')
    result = load(db, file, standard_chart_path=standard_chart(tmp_path / 'b.fdb', *STANDARD))
    assert (result['imported'], result['accounts_filled'], result['accounts_unclear']) == (0, 0, 2) and [row[1] for row in query(db, NOTES)] == [None, None]


def test_an_entry_with_an_account_comes_before_one_that_only_resembles(db, tmp_path):
    """U-2 ist in der App gelöscht, sein Konto kennt der Lauf noch nicht: Die Zeile von U-1 bekommt trotzdem ihr Konto."""
    rows = [wiso_row(**{**FIRST, 'account': 4712, 'ref': 'U-2', 'ID': 2}), wiso_row(**FIRST)]
    file = wiso_database(tmp_path / 'a.fdb', rows)
    load(db, file)
    execute(db, 'DELETE FROM BookingSources')
    execute(db, "DELETE FROM Bookings WHERE DocumentNumber = 'U-2'")
    result = load(db, file, standard_chart_path=standard_chart(tmp_path / 'b.fdb', STANDARD[0]))
    assert (result['accounts_filled'], result['accounts_unclear']) == (1, 0) and query(db, NOTES) == [('U-1', 6815, 1)]


def test_many_equal_entries_cost_no_time(db, tmp_path):
    """Jeder Satz mit jeder Zeile verglichen, wären es bei 1.500 schon viele Sekunden – mitten in der Transaktion."""
    file = wiso_database(tmp_path / 'a.fdb', [wiso_row(**{**FIRST, 'ID': number}) for number in range(1, 1501)])
    load(db, file)
    execute(db, 'DELETE FROM BookingSources')
    started = time.process_time()
    result = load(db, file, standard_chart_path=standard_chart(tmp_path / 'b.fdb', *STANDARD))
    assert result['accounts_filled'] == 1500 and time.process_time() - started < 6


def test_an_entry_without_a_group_gets_its_account_too(db, tmp_path):
    client = wiso_database(tmp_path / 'a.fdb', [wiso_row(4711, 1200, 50.0, 'U-1', 'Papier', ACCOUNTINGID=None)])
    load(db, client)
    for filled in (1, 0):
        result = load(db, client, standard_chart_path=standard_chart(tmp_path / 'b.fdb', (4711, 6815, 'Bürobedarf')))
        assert (result['imported'], result['accounts_filled']) == (0, filled) and [row[1] for row in query(db, ACCOUNTS)] == [6815]


def test_a_correction_of_a_depreciation_counts_with_the_account_it_gets(db_with_coa, tmp_path):
    """Die Korrektur mindert ihr Jahr, weil das Anlagekonto im Soll steht – das weiß erst der Lauf, der das Konto kennt."""
    db, asset = db_with_coa, _asset(plan=CORRECTED_PLAN)
    execute(db, 'DELETE FROM AssetDepreciations')
    execute(db, 'DELETE FROM Assets')
    chart = [row for row in CHART if row[0] != 320]
    file = _fdb(tmp_path / 'a.fdb', _afa_records(asset) + [_correction(asset, 200.0)], assets=[asset], chart=chart)
    year = "SELECT DepreciationAmount, Status FROM AssetDepreciations WHERE Year = 2025"
    assert load(db, file)['imported'] == 3 and query(db, year) == [(14_187_500, 'booked')]            # ohne Konto zählt jeder Satz dazu
    result = load(db, file, standard_chart_path=standard_chart(tmp_path / 'b.fdb', (320, 520, 'Pkw')))
    assert (result['imported'], result['accounts_filled']) == (0, 3) and query(db, year) == [(10_187_500, 'booked')]


def test_the_filled_account_counts_in_the_profit_statement(db, tmp_path):
    client = unmapped(tmp_path / 'a.fdb')
    load(db, client)
    execute(db, "INSERT INTO Bookings (DateBooking, Amount, BookingType, Account_ID, COA_ID) SELECT '2026-01-02', -1190000, 'bank', a.ID, c.ID "
                'FROM Accounts a, ChartOfAccounts c WHERE a.SKRAccount = 1800 AND c.AccountNumber = 1800')
    execute(db, "UPDATE Bookings SET ParentBooking_ID = (SELECT ID FROM Bookings WHERE BookingType = 'bank') WHERE DocumentNumber = 'U-1'")
    assert 6815 not in euer(db)
    load(db, client, standard_chart_path=standard_chart(tmp_path / 'b.fdb', (4711, 6815, 'Bürobedarf')))
    assert Decimal(str(abs(euer(db)[6815]))) == 100
