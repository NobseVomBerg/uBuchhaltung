# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Import der Textexporte bis in die Bücher und auf die Seite: Was fehlt, steht da, und ein weiterer Import ergänzt es, ohne etwas doppelt anzulegen.

Das Lesen und Zuordnen selbst prüft ``tests/test_wiso_text.py``; hier geht es um das, was geschrieben, gezählt und dem Nutzer gesagt wird.
"""
import json
import os
import re

import pytest

import userctx
from db import Database, wiso_import
from server import handlers
from server.pages_miscellaneous import PageMiscellaneous, _import_notices, _text_import_items
from tests.dom_helpers import script_file
from tests.entry_form_helpers import bank_account, coa, csv_export, execute, query
from tests.test_wiso_csv_format import _upload
from tests.test_wiso_fdb_limits import query_of

ROWS = ('SELECT b.DocumentNumber, c.AccountNumber, g.AccountNumber, b.Amount, b.EntryForm FROM Bookings b LEFT JOIN ChartOfAccounts c ON c.ID = b.COA_ID '
        'LEFT JOIN ChartOfAccounts g ON g.ID = b.CounterCOA_ID ORDER BY b.ID')


@pytest.fixture
def db(tmp_db):
    os.makedirs(userctx.user_data_dir(), exist_ok=True)
    bank_account(tmp_db, 'Giro', 1800)
    return tmp_db


def add_account(db, number, name='Neu'):
    db.insert_chart_of_accounts(4, number, name, 'Test')


def sql_log():
    path = os.path.join(userctx.user_data_dir(), 'sql_operations.sql')
    return open(path, encoding='utf-8').read() if os.path.exists(path) else ''


def stored_result():
    with open(os.path.join(userctx.user_data_dir(), 'wiso_import_result.json'), encoding='utf-8') as handle:
        return json.load(handle)


def upload(db, data):
    status, location = _upload(db, data)
    assert status == 303
    return query_of(location)


def table_export(*lines, footer=True):
    """Tabellen-Export; lines: (Datum, Empfänger, IBAN, Zweck, Kategorie, Beleg-Nr., Betrag)."""
    text = 'Buchungsdatum;Empf./Auft.;Konto-Nr. / IBAN;Verwendungszweck;Kategorie;opt. Beleg Nr.;Betrag\n'
    return (text + ''.join(';'.join(f'"{value}"' for value in line) + '\n' for line in lines) + (f'{len(lines)};;;;;;0,00\n' if footer else '')).encode('cp1252')


@pytest.mark.parametrize('file', [csv_export(('6815', '1800', '119,00', 'R-1', '401')), table_export(('02.01.2026', 'Laden', '', 'Papier', '', 'R-1', '-119,00'))])
def test_the_chart_is_read_in_the_state_that_is_written(db, monkeypatch, file):
    """Der Import sperrt zuerst: Kein Konto entsteht oder verschwindet zwischen dem Lesen des Kontenrahmens und dem Schreiben."""
    statements, opened = [], db._get_connection

    def traced():
        conn = opened()
        conn.set_trace_callback(statements.append)
        return conn
    monkeypatch.setattr(db, '_get_connection', traced)
    assert db.import_wiso_csv(file)['errors'] == []
    assert next(sql for sql in statements if not sql.startswith('PRAGMA')) == 'BEGIN IMMEDIATE'


# ── Fibu-Export: fehlende Konten ─────────────────────────────────────────────
UNKNOWN = csv_export(('6901', '1800', '119,00', 'R-1', '401'), ('1800', '6902', '50,00', 'R-2', ''), ('6901', '6902', '5,00', 'R-3', ''), ('6815', '1800', '7,00', 'R-4', ''))


@pytest.mark.parametrize('order', [(6901, 6902), (6902, 6901)])
def test_accounts_that_are_missing_are_named_and_a_second_import_fills_them_in(db, order):
    first = db.import_wiso_csv(UNKNOWN)
    assert (first['imported'], first['missing_coa'], first['missing_counter_coa'], first['accounts_filled']) == (4, [6901], [6902], 0)
    before = query(db, ROWS)
    assert before == [('R-1', None, 1800, -1_190_000, 'purpose_first'), ('R-2', 1800, None, 500_000, 'liquid_first'), ('R-3', None, None, 50_000, 'transfer'),
                      ('R-4', 6815, 1800, -70_000, 'purpose_first')]

    for number in order:
        add_account(db, number)
        result = db.import_wiso_csv(UNKNOWN)
        left = set(order[1:]) if number == order[0] else set()
        assert (result['imported'], result['skipped'], result['accounts_filled'], result['possible_duplicates_count']) == (0, 4, 2, 0)
        assert {*result['missing_coa'], *result['missing_counter_coa']} == left
    assert query(db, ROWS) == [('R-1', 6901, 1800, *before[0][3:]), ('R-2', 1800, 6902, *before[1][3:]), ('R-3', 6901, 6902, *before[2][3:]), before[3]]
    assert sql_log().count('UPDATE Bookings SET COA_ID = COALESCE(COA_ID, ') == 4

    result = db.import_wiso_csv(UNKNOWN)
    assert (result['skipped'], result['accounts_filled'], result['unclear_count']) == (4, 0, 0)


def test_a_movement_of_the_bank_does_not_swallow_a_line_with_an_unknown_account(db):
    """Die Bewegung trägt die Beleg-Nr. (etwa der bezahlten Rechnung), aber kein Konto: Sie ist nicht der Satz der Datei."""
    movement = db.insert_booking('2026-01-02', -119.0, booking_type='bank', text='Umsatz', document_number='R-1')
    result = db.import_wiso_csv(csv_export(('6901', '1800', '119,00', 'R-1', '401')))
    assert (result['imported'], result['skipped']) == (1, 0) and [row[0] for row in query(db, 'SELECT ID FROM Bookings')] == [movement, movement + 1]


def test_an_account_that_became_a_money_account_is_named_and_changes_nothing(db):
    """Mit ihm hieße die Buchung etwas anderes: Sie bleibt, bis der Nutzer sie löscht – der nächste Import legt sie dann richtig an."""
    add_account(db, 1820)
    file = csv_export(('6815', '1820', '10,00', 'R-1', ''))
    db.import_wiso_csv(file)
    bank_account(db, 'Zweites', 1820)
    result = db.import_wiso_csv(file)
    assert (result['imported'], result['skipped'], result['accounts_filled'], result['form_conflicts_count']) == (0, 1, 0, 1)
    assert query(db, ROWS) == [('R-1', 6815, 1820, 100_000, 'transfer')]
    assert result['form_conflicts'] == [{'id': 1, 'date': '2026-01-02', 'amount': 10.0, 'text': 'Posten R-1', 'stored': 'transfer', 'fresh': 'purpose_first'}]
    execute(db, 'DELETE FROM Bookings')
    assert db.import_wiso_csv(file)['imported'] == 1 and query(db, ROWS) == [('R-1', 6815, 1820, -100_000, 'purpose_first')]


def test_the_list_of_bookings_that_read_differently_is_limited(db, monkeypatch):
    add_account(db, 1820)
    file = csv_export(*[('6815', '1820', '10,00', f'R-{number}', '') for number in range(3)])
    db.import_wiso_csv(file)
    bank_account(db, 'Zweites', 1820)
    monkeypatch.setattr(wiso_import, 'MAX_ADOPTED_ROWS', 2)
    result = db.import_wiso_csv(file)
    assert result['form_conflicts_count'] == 3 and [row['text'] for row in result['form_conflicts']] == ['Posten R-0', 'Posten R-1']


TWINS = ('6901', '1800', '50,00', 'R-1', ''), ('6902', '1800', '50,00', 'R-1', '')


@pytest.mark.parametrize('before, change', [(TWINS, 'DELETE FROM Bookings WHERE ID = 1'), (TWINS[1:], ''), ((('6815', *TWINS[0][1:]), TWINS[1]), 'UPDATE Bookings SET COA_ID = {} WHERE ID = 1')],
                         ids=['gelöscht', 'längere Datei', 'umkontiert'])
def test_an_account_that_would_be_a_guess_stays_empty_in_every_run(db, before, change):
    """Zwei Zeilen, die nur ihr Konto unterscheidet, und eine Buchung ohne: Sie bleibt, wie sie ist, und die übrige Zeile wird genannt statt gebucht – sonst hielte
    der nächste Lauf die Frage für beantwortet und trüge das falsche Konto ein."""
    db.import_wiso_csv(csv_export(*before))
    if change:
        execute(db, change.format(coa(db, 4400)))
    for number in (6901, 6902):
        add_account(db, number)
    file, state = csv_export(before[0] if before[0][0] == '6815' else TWINS[0], TWINS[1]), query(db, ROWS)
    booking = query(db, 'SELECT ID FROM Bookings WHERE COA_ID IS NULL')[0][0]
    accounts = [f'{"6815" if before[0][0] == "6815" else "6901"} an 1800', '6902 an 1800']
    for _run in range(2):
        result = db.import_wiso_csv(file)
        assert (result['imported'], result['skipped'], result['accounts_filled'], result['held'], result['unclear_count']) == (0, 1, 0, 1, 1)
        assert result['unclear_rows'] == [{'id': booking, 'date': '2026-01-02', 'amount': -50.0, 'text': 'Posten R-1', 'konten': accounts, 'zeilen': [1, 2]}]
        assert query(db, ROWS) == state

    execute(db, f'UPDATE Bookings SET COA_ID = {coa(db, 6902)} WHERE COA_ID IS NULL')                 # von Hand zugewiesen: Jetzt steht die Antwort fest
    result = db.import_wiso_csv(file)
    assert (result['imported'], result['held'], result['unclear_count']) == (1, 0, 0) and query(db, ROWS)[-1][1] == int(accounts[0][:4])


@pytest.mark.parametrize('doc', ['', 'R-1'])
def test_a_text_that_the_table_export_filled_in_makes_no_second_booking(db, doc):
    """Die Zeile hat keinen Text, die Buchung inzwischen einen. Eintragen lässt sich das Konto damit nicht mehr sicher; die Seite nennt es."""
    file = csv_export(('6901', '1800', '50,00', doc, '', '02.01.2026', ''))
    db.import_wiso_csv(file)
    assert db.import_wiso_csv(table_export(('02.01.2026', 'Laden', '', 'Monatsbeitrag', '', doc, '-50,00')))['updated'] == 1
    add_account(db, 6901)
    result = db.import_wiso_csv(file)
    assert (result['imported'], result['accounts_filled'], result['held'], [row['konten'] for row in result['unclear_rows']]) == (0, 0, 0, [['6901 an 1800']])
    assert query(db, ROWS) == [(doc, None, 1800, -500_000, 'purpose_first')]


def test_an_account_that_was_assigned_by_hand_is_not_missing(db):
    """Sonst folgte der Nutzer dem Rat, es zu ergänzen, und der Satz stünde danach zweimal da."""
    file = csv_export(('6901', '1800', '50,00', 'R-1', ''), ('6901', '1800', '60,00', 'R-2', ''))
    db.import_wiso_csv(file)
    execute(db, f"UPDATE Bookings SET COA_ID = {coa(db, 6815)} WHERE DocumentNumber = 'R-1'")
    assert db.import_wiso_csv(file)['missing_coa'] == [6901]                                          # zu R-2 fehlt es noch
    execute(db, f'UPDATE Bookings SET COA_ID = {coa(db, 6815)}')
    result = db.import_wiso_csv(file)
    assert (result['missing_coa'], result['imported'], result['skipped'], result['unclear_count']) == ([], 0, 2, 0)


def test_the_unknown_account_of_a_line_that_waits_is_named_with_it(db):
    """Die Zeile ist nicht gebucht: Unter den fehlenden Konten hieße es, ihre Buchung sei importiert."""
    line = ('6901', '1800', '50,00', 'R-1', '', '02.01.2026', 'Papier')
    db.import_wiso_csv(csv_export(line))
    add_account(db, 6901)
    result = db.import_wiso_csv(csv_export(line, ('6903', '1800', '50,00', 'R-1', '', '02.01.2026', 'Toner')))
    assert (result['held'], result['missing_coa'], result['missing_counter_coa']) == (1, [], [])
    assert result['unclear_rows'][0]['konten'] == ['6901 an 1800 (gleicher Text und Steuersatz)', '6903 an 1800']


def test_the_accounts_of_the_line_that_agrees_with_the_booking_come_first(db):
    """Die Buchung heißt „Papier“, der neue Posten „Toner“ steht in der Datei davor: Welches Konto zu ihr passt, soll die Seite sagen."""
    paper, toner = ('6901', '1800', '50,00', 'R-1', '401', '02.01.2026', 'Papier'), ('6815', '1800', '50,00', 'R-1', '401', '02.01.2026', 'Toner')
    db.import_wiso_csv(csv_export(paper))
    add_account(db, 6901)
    result = db.import_wiso_csv(csv_export(toner, paper))
    assert result['held'] == 1 and result['unclear_rows'][0]['konten'] == ['6901 an 1800 (gleicher Text und Steuersatz)', '6815 an 1800']
    execute(db, f'UPDATE Bookings SET COA_ID = {coa(db, 6901)}')
    result = db.import_wiso_csv(csv_export(toner, paper))
    assert (result['imported'], result['held'], result['possible_duplicates_count']) == (1, 0, 0)


def test_a_booking_an_older_version_made_twice_is_named(db):
    """Nach dem Ergänzen des Kontos stand der Satz ein zweites Mal da, der alte ohne Konto blieb."""
    file = csv_export(('6901', '1800', '50,00', 'R-1', ''))
    db.import_wiso_csv(file)
    add_account(db, 6901)
    execute(db, 'INSERT INTO Bookings (DateBooking, DocumentNumber, Text, Amount, BookingType, EntryForm, CounterCOA_ID, COA_ID) SELECT DateBooking, DocumentNumber, Text, '
                f'Amount, BookingType, EntryForm, CounterCOA_ID, {coa(db, 6901)} FROM Bookings')
    result = db.import_wiso_csv(file)
    assert (result['imported'], result['accounts_filled'], result['unclear_count'], [row['id'] for row in result['possible_duplicates']]) == (0, 0, 0, [1])


@pytest.mark.parametrize('before, after', [('', 'R-1'), ('R-1', 'R-2'), ('R-1', '')])
def test_a_booking_whose_number_changed_in_the_app_is_named(db, before, after):
    """Unter der neuen Beleg-Nr. erkennt der Import sie nicht wieder und legt den Satz noch einmal an: Das darf nicht ungesagt bleiben."""
    file = csv_export(('6815', '1800', '50,00', before, '', '02.01.2026', 'Papier'))
    db.import_wiso_csv(file)
    execute(db, f"UPDATE Bookings SET DocumentNumber = '{after}'")
    result = db.import_wiso_csv(file)
    assert (result['imported'], [row['id'] for row in result['possible_duplicates']]) == (1, [1])


def test_a_movement_and_its_entry_do_not_stand_for_two_lines(db):
    """Bewegung und Satz tragen dieselbe Beleg-Nr., dasselbe Konto und denselben Betrag: ein Vorgang. Die zweite Zeile ist neu."""
    account = query(db, "SELECT ID FROM Accounts WHERE Name = 'Giro'")[0][0]
    movement = dict(date_booking='2026-01-02', amount=-50.0, coa_id=coa(db, 6815), text='Papier', document_number='R-1')
    db.save_bank_with_rows(None, dict(movement, account_id=account, booking_type='bank'), mirror=dict(movement, counter_coa_id=coa(db, 1800)))
    file = csv_export(('6815', '1800', '50,00', 'R-1', '', '02.01.2026', 'Papier'), ('6815', '1800', '50,00', 'R-1', '', '02.01.2026', 'Toner'))
    first, second = db.import_wiso_csv(file), db.import_wiso_csv(file)
    assert [(result['imported'], result['skipped']) for result in (first, second)] == [(1, 1), (0, 2)]


def test_a_booking_without_a_form_stays_empty_and_is_named(db):
    file = csv_export(('6901', '1800', '50,00', 'R-1', ''))
    db.import_wiso_csv(file)
    execute(db, 'UPDATE Bookings SET EntryForm = NULL')
    add_account(db, 6901)
    result = db.import_wiso_csv(file)
    assert (result['imported'], result['accounts_filled'], result['unclear_count'], result['form_conflicts_count']) == (0, 0, 1, 0)
    assert result['unclear_rows'][0]['konten'] == ['6901 an 1800'] and result['unclear_rows'][0]['zeilen'] == [1]


def test_a_new_booking_that_resembles_one_in_the_books_is_named(db, monkeypatch):
    file = csv_export(('6815', '1800', '10,00', 'R-1', ''), ('6815', '1800', '20,00', 'R-1', ''), ('6815', '1800', '30,00', 'R-1', ''))
    db.import_wiso_csv(file)
    execute(db, f'UPDATE Bookings SET COA_ID = {coa(db, 4400)}, CounterCOA_ID = {coa(db, 6850)}')
    monkeypatch.setattr(wiso_import, 'MAX_ADOPTED_ROWS', 2)
    result = db.import_wiso_csv(file)
    assert (result['imported'], result['possible_duplicates_count']) == (3, 3)
    assert result['possible_duplicates'] == [{'id': number, 'date': '2026-01-02', 'amount': -10.0 * number, 'text': 'Posten R-1'} for number in (1, 2)]


# ── Fibu-Export: was sich nicht lesen lässt ──────────────────────────────────
@pytest.mark.parametrize('line, reason', [
    ('9;02.01.2026;6815;1800;Papier; Stifte;R-9;10,00;;', '10 Felder statt 9 – nicht gelesen (ein Semikolon oder Anführungszeichen im Text?)'),
    ('9;02.01.2026;6815;1800;"Papier;R-9;10,00;;', 'ein Anführungszeichen ohne Ende – nicht gelesen'),
    ('9;02.01.2026;6815;1800;"Papier\nStifte";R-9;10,00;;;', '10 Felder statt 9 – nicht gelesen (ein Semikolon oder Anführungszeichen im Text?), ebenso die folgende Zeile'),
    ('9;31.02.2026;6815;1800;Papier;R-9;10,00;;', "Ungültiges Datum '31.02.2026'"), ('9;;6815;1800;Papier;R-9;10,00;;', "Ungültiges Datum ''"),
    ('9;02.01.2026;6815;1800;Papier;R-9;zehn;;', "Ungültiger Betrag 'zehn'"), ('9;02.01.2026;6815;1800;Papier;R-9;' + '1' * 50 + ';;', f"Ungültiger Betrag '{'1' * 30}'"),
    ('9;02.01.2026;6815a;1800;Papier;R-9;10,00;;', "KONTO '6815a' ist keine Kontonummer"), ('9;02.01.2026;6815;18.00;Papier;R-9;10,00;;', "GEGENKONTO '18.00' ist keine Kontonummer"),
    ('9;02.01.2026;6815;\u0661\u0668;Papier;R-9;10,00;;', "GEGENKONTO '\u0661\u0668' ist keine Kontonummer"),
    ('9;02.01.2026;1234567890;1800;Papier;R-9;10,00;;', "KONTO '1234567890' ist keine Kontonummer")],
    ids=['Semikolon', 'Anführungszeichen', 'zwei Zeilen', 'Datum', 'ohne Datum', 'Betrag', 'langer Betrag', 'Konto', 'Gegenkonto', 'fremde Ziffern', 'langes Konto'])
def test_a_line_that_cannot_be_read_is_named_and_books_nothing(db, line, reason):
    """Verschobene Felder trügen sonst den Betrag eines anderen."""
    data = csv_export(('6815', '1800', '1,00', 'R-1', '')) + f'{line}\n3;02.01.2026;6815;1800;Papier;R-3;3,00;;\n'.encode()
    result = db.import_wiso_csv(data)
    assert result['errors'] == [f'Zeile 2: {reason}'] and [row[0] for row in query(db, ROWS)] == ['R-1', 'R-3']


def test_a_text_over_two_lines_and_a_time_are_read(db):
    data = csv_export(('6815', '1800', '1,00', 'R-1', '')) + b'2;02.01.2026 00:00:00;6815;1800;"Papier\nund Stifte";R-2;2,00;;\n'
    assert db.import_wiso_csv(data)['errors'] == [] and query(db, 'SELECT DateBooking, Text FROM Bookings')[1] == ('2026-01-02', 'Papier und Stifte')
    assert (db.import_wiso_csv(data)['imported'], db.import_wiso_csv(data)['skipped']) == (0, 2)


def test_what_the_file_does_not_say_is_named(db):
    """Leere Kontofelder und fehlende Spalten: Die Sätze stehen in den Büchern, aber nicht vollständig."""
    head = 'ID;DATUM;KONTO;GEGENKONTO;TEXT;REFERENZNUMMER;BRUTTOBETRAG;SCHLUESSEL;USTIDENTNUMMER\n'
    file = f'{head}1;02.01.2026;;1800;a;R-1;1,00;;\n2;02.01.2026;6815;;b;R-2;2,00;;\n3;02.01.2026;6815;1800;c;R-3;3,00;;\n'.encode()
    first, second = db.import_wiso_csv(file), db.import_wiso_csv(file)
    assert (first['imported'], first['accounts_empty'], first['columns_missing'], second['skipped'], second['accounts_empty']) == (3, 2, [], 3, 0)
    assert '2 neue Buchungen stehen ohne Konto da: Ihre Zeilen nennen kein KONTO' in _import_notices(first)
    assert 'Eine neue Buchung steht ohne Konto da: Ihre Zeile nennt kein KONTO' in _import_notices({'accounts_empty': 1})
    result = db.import_wiso_csv(b'DATUM;KONTO;GEGENKONTO;BRUTTOBETRAG;TEXT\n02.01.2026;6815;1800;5,00;x\n')
    assert (result['imported'], result['columns_missing']) == (1, ['REFERENZNUMMER', 'SCHLUESSEL'])
    assert 'Der Datei fehlen die Spalten REFERENZNUMMER, SCHLUESSEL.' in _import_notices(result) and 'fehlt die Spalte A&amp;B.' in _import_notices({'columns_missing': ['A&B']})


def test_a_line_that_fails_for_another_reason_keeps_the_cause_in_the_log(db, monkeypatch, capsys):
    original = wiso_import.parse_key

    def parse(value):
        if value == '401':
            raise RuntimeError('geheim')
        return original(value)
    monkeypatch.setattr(wiso_import, 'parse_key', parse)
    result = db.import_wiso_csv(csv_export(('6815', '1800', '1,00', 'R-1', '401'), ('6815', '1800', '2,00', 'R-2', '')))
    assert result['errors'] == ['Zeile 1: ließ sich nicht verarbeiten – Einzelheiten stehen im Server-Log'] and result['imported'] == 1
    assert 'geheim' in capsys.readouterr().err


def test_the_sum_of_unknown_tax_keys_counts_those_beyond_the_list(db):
    result = db.import_wiso_csv(csv_export(*[('6815', '1800', '1,00', f'R-{number}', str(5000 + number)) for number in range(60)]))
    assert len(result['unknown_tax_keys']) == 50 and result['unknown_tax_key_rows'] == 60
    assert 'Unbekannte Steuerschlüssel &ndash; 60 Zeilen' in _import_notices(result) and '&ndash; 2 Zeilen' in _import_notices(
        {'unknown_tax_keys': [{'schluessel': '9', 'anzahl': 2}]})


# ── Tabellen-Export ──────────────────────────────────────────────────────────
DETAILS = 'SELECT DocumentNumber, RecipientClient, ForeignBankAccount, Text, COA_ID FROM Bookings ORDER BY ID'


def test_the_table_export_fills_empty_fields_and_keeps_every_other(db):
    db.import_wiso_csv(csv_export(('6815', '1800', '10,00', 'R-1', ''), ('6815', '1800', '20,00', 'R-2', ''), ('6815', '1800', '30,00', 'R-3', '')))
    execute(db, "UPDATE Bookings SET RecipientClient = 'Beispiel GmbH' WHERE DocumentNumber = 'R-2'")
    execute(db, "UPDATE Bookings SET RecipientClient = 'laden ', ForeignBankAccount = 'DE02 1203', Text = '' WHERE DocumentNumber = 'R-3'")
    account = coa(db, 6815)
    result = db.import_wiso_csv(table_export(('02.01.2026', 'Laden\nHamburg', '', 'Papier', '', 'R-1', '-10,00'), ('02.01.2026', 'Amt', '', 'Gebühr', '', 'R-2', '-20,00'),
                                             ('02.01.2026', 'Laden', 'DE021203', 'Zeile  1\nZeile 2', '', 'R-3', '-30,00')))
    assert (result['updated'], result['skipped'], result['recipients_kept'], result['not_found'], result['errors']) == (2, 1, 1, [], [])
    assert query(db, DETAILS) == [('R-1', 'Laden Hamburg', None, 'Posten R-1', account), ('R-2', 'Beispiel GmbH', None, 'Posten R-2', account),
                                  ('R-3', 'laden ', 'DE02 1203', 'Zeile 1 Zeile 2', account)]
    assert sql_log().count('UPDATE Bookings SET RecipientClient = ') == 1 and sql_log().count('UPDATE Bookings SET Text = ') == 1


def test_lines_without_a_certain_booking_are_named_with_the_reason(db):
    db.import_wiso_csv(csv_export(('6815', '1800', '10,00', '', '', '02.01.2026', 'gleich'), ('6815', '1800', '10,00', '', '', '02.01.2026', 'gleich'),
                                  ('6815', '1800', '20,00', 'R-2', '')))
    before = query(db, DETAILS)
    result = db.import_wiso_csv(table_export(
        ('02.01.2026', 'Fern', '', 'x', '', 'R-9', '-9,00'), ('02.01.2026', 'Laden', '', 'gleich', '', '', '-10,00'), ('02.01.2026', 'Amt', '', 'gleich', '', '', '-10,00'),
        ('02.01.2026', 'Kunde', '', 'Erstattung', '', 'R-2', '20,00'), ('02.01.2026', 'x', '', 'y', '', '', 'viel')))
    assert [(row['zeile'], row['grund']) for row in result['not_found']] == [(1, 'keine passende Buchung'), (2, 'nicht eindeutig'), (3, 'nicht eindeutig'), (4, 'keine passende Buchung')]
    assert result['not_found'][3] == {'zeile': 4, 'datum': '2026-01-02', 'beleg': 'R-2', 'betrag': 20.0, 'text': 'Erstattung', 'grund': 'keine passende Buchung'}
    assert result['errors'] == ["Zeile 5: Ungültiger Betrag 'viel'"] and result['updated'] == 0 and query(db, DETAILS) == before


def test_the_open_lines_stand_in_the_order_of_the_file(db):
    result = db.import_wiso_csv(table_export(*[(day, 'x', '', 'y', '', 'R-9', '1,00') for day in ('02.01.2026', '03.01.2026', '02.01.2026')]))
    assert [row['zeile'] for row in result['not_found']] == [1, 2, 3]


@pytest.mark.parametrize('names, filled', [(['Bürokosten'], True), (['Bürokosten', 'bürokosten '], False), ([], False)], ids=['eines', 'zwei', 'keines'])
def test_the_category_names_an_account_only_if_there_is_just_one(db, names, filled):
    for number, name in enumerate(names, start=6901):
        add_account(db, number, name)
    execute(db, "INSERT INTO Bookings (DateBooking, DocumentNumber, Amount, Text, BookingType, EntryForm) VALUES ('2026-01-02', 'R-1', -100000, 'a', 'entry', 'purpose_first')")
    db.import_wiso_csv(table_export(('02.01.2026', 'Laden', '', 'a', 'Bürokosten', 'R-1', '-10,00')))
    assert query(db, 'SELECT COA_ID FROM Bookings') == [(coa(db, 6901) if filled else None,)]


def test_a_line_without_a_category_names_no_account(db):
    """Auch nicht das eine, das im Kontenrahmen keine Bezeichnung hat."""
    add_account(db, 6901, '')
    execute(db, "INSERT INTO Bookings (DateBooking, DocumentNumber, Amount, Text, BookingType, EntryForm) VALUES ('2026-01-02', 'R-1', -100000, 'a', 'entry', 'transfer')")
    assert db.import_wiso_csv(table_export(('02.01.2026', 'Laden', '', 'a', '', 'R-1', '-10,00')))['updated'] == 1
    assert query(db, 'SELECT COA_ID FROM Bookings') == [(None,)]


@pytest.mark.parametrize('stamp', ['', ' 00:00:00'])
def test_a_broken_line_of_the_table_export_costs_no_other_and_lends_its_recipient_to_none(db, stamp):
    db.import_wiso_csv(csv_export(*[('6815', '1800', f'{number},00', f'R-{number}', '') for number in range(1, 5)]))
    rows = [f'02.01.2026{stamp};Firma {number};;Zweck {number};;R-{number};-{number},00' for number in range(1, 5)]
    rows[1], rows[2] = f'02.01.2026{stamp};Firma 2;;"Zweck 2;;R-2;-2,00', f'02.01.2026{stamp};Firma 3;;"Zweck" 3;;R-3;-3,00'
    result = db.import_wiso_csv(('Buchungsdatum;Empf./Auft.;Konto-Nr. / IBAN;Verwendungszweck;Kategorie;opt. Beleg Nr.;Betrag\n' + '\n'.join(rows) + '\n4;;;;;;-10,00\n').encode())
    assert result['errors'] == ['Zeile 2: ein Anführungszeichen ohne Ende – nicht gelesen'] and result['updated'] == 3
    assert [row[1] for row in query(db, DETAILS)] == ['Firma 1', None, 'Firma 3', 'Firma 4']


def test_a_line_that_fails_in_the_table_export_keeps_the_cause_in_the_log(db, monkeypatch, capsys):
    monkeypatch.setattr(wiso_import, '_iso_date', lambda value: 1 / 0)
    result = db.import_wiso_csv(table_export(('02.01.2026', 'Laden', '', 'a', '', '', '-10,00')))
    assert result['errors'] == ['Zeile 1: ließ sich nicht verarbeiten – Einzelheiten stehen im Server-Log'] and 'ZeroDivisionError' in capsys.readouterr().err


# ── Die Antwort und das gespeicherte Ergebnis ────────────────────────────────
def failing(*_args, **_kwargs):
    raise RuntimeError('geheim')


def test_the_answer_counts_everything_the_page_turns_yellow_for(db):
    """Die Meldung nach dem Lauf liest ihre Zahlen aus der Adresse: Heißt eine dort anders, bliebe sie grün."""
    script = script_file('data_page', 'WISO-Textexport: Ergebnis')
    asked = set(re.findall(r"p\.get\('(\w+)'\)", script)) - {'wiso_import'} | set(re.findall(r"\['(\w+)', '", script))
    answer = upload(db, UNKNOWN + b'9;kaputt;\n')
    assert asked | {'wiso_import'} == set(answer) and (answer['missing'], answer['err_count'], answer['imported']) == ('2', '1', '4')
    assert {'not_found', 'missing', 'unclear', 'held', 'possible', 'conflicts', 'err_count'} <= asked

    execute(db, f"UPDATE Bookings SET COA_ID = {coa(db, 4400)} WHERE DocumentNumber = 'R-4'")
    add_account(db, 6901)
    execute(db, f"UPDATE Bookings SET CounterCOA_ID = {coa(db, 6850)}, EntryForm = 'transfer', Amount = 119 * 10000 WHERE DocumentNumber = 'R-1'")
    answer = upload(db, UNKNOWN)
    assert (answer['possible'], answer['conflicts'], answer['skipped']) == ('2', '0', '2')
    assert upload(db, table_export(('02.01.2026', 'x', '', 'y', '', 'R-9', '1,00')))['not_found'] == '1'
    execute(db, "DELETE FROM Bookings WHERE DocumentNumber = 'R-3'")
    execute(db, "UPDATE Bookings SET Text = 'x' WHERE DocumentNumber = 'R-2'")
    add_account(db, 6902)
    answer = upload(db, UNKNOWN + csv_export(('1800', '6815', '50,00', 'R-2', '')).split(b'\n', 1)[1])
    assert (answer['unclear'], answer['held']) == ('1', '1')


def test_a_refused_file_is_an_error_and_replaces_the_result_of_the_one_before(db):
    upload(db, UNKNOWN)
    assert 'Konten, die der Kontenrahmen nicht kennt' in PageMiscellaneous(db)
    answer = upload(db, b'a;b\n1;2\n')
    assert answer['wiso_import'] == 'error' and answer['msg'].startswith('Unbekanntes Format') and stored_result()['failed'] == answer['msg']
    page = PageMiscellaneous(db)
    assert f'<p class="errorColor">\u274c {answer["msg"]}</p>' in page and 'Konten, die der Kontenrahmen nicht kennt' not in page


def test_an_import_that_fails_says_what_is_in_the_books(db, monkeypatch, capsys):
    """Die Buchungen kommen in einer Transaktion: ganz oder gar nicht. Scheitert erst das Verknüpfen danach, stehen sie da."""
    with monkeypatch.context() as patch:
        patch.setattr(Database, 'link_bank_to_entries', failing)
        assert upload(db, UNKNOWN) == {'wiso_import': 'error', 'msg': handlers.WISO_TEXT_LINK_FAILED}
    assert stored_result()['failed'] == handlers.WISO_TEXT_LINK_FAILED and stored_result()['missing_coa'] == [6901] and len(query(db, ROWS)) == 4
    page = PageMiscellaneous(db)
    assert handlers.WISO_TEXT_LINK_FAILED in page and 'KONTO: 6901' in page and 'geheim' in capsys.readouterr().err
    with monkeypatch.context() as patch:
        patch.setattr(Database, 'import_wiso_csv', failing)
        assert upload(db, UNKNOWN) == {'wiso_import': 'error', 'msg': handlers.WISO_IMPORT_FAILED}
    assert stored_result() == {'filename': stored_result()['filename'], 'failed': handlers.WISO_IMPORT_FAILED} and 'KONTO: 6901' not in PageMiscellaneous(db)
    assert upload(db, UNKNOWN)['wiso_import'] == 'ok' and 'failed' not in stored_result()


# ── Die Seite ────────────────────────────────────────────────────────────────
class Asked(dict):
    """Ein Ergebnis, das sich merkt, wonach die Seite fragt."""

    def __init__(self, *args):
        super().__init__(*args)
        self.asked = set()

    def get(self, key, default=None):
        self.asked.add(key)
        return super().get(key, default)


def test_the_page_shows_everything_the_import_reports(db):
    """Auf der Seite stand einst ein Feld, das der Import nie schrieb, und seines blieb ungesagt."""
    silent = {'format', 'imported', 'updated', 'skipped'}                              # die Zähler der Meldung
    listed = {key: [{}] for key in ('possible_duplicates', 'form_conflicts', 'unknown_tax_keys', 'unclear_rows')}      # nach dem Zähler einer Liste fragt sie nur, wenn etwas darin steht
    results = [Asked({**db.import_wiso_csv(UNKNOWN), **listed}), Asked(db.import_wiso_csv(table_export(('02.01.2026', 'x', '', 'y', '', 'R-9', '1,00'))))]
    for result in results:
        _text_import_items(result)
        assert set(result) - result.asked == silent


def test_the_box_names_missing_accounts_and_what_to_do(db):
    html = _import_notices({'missing_coa': [6901, 6903], 'missing_counter_coa': [6902]})
    assert '<p>KONTO: 6901, 6903</p><p>GEGENKONTO: 6902</p>' in html and 'dieselbe Datei noch einmal importieren' in html
    assert 'GEGENKONTO' not in _import_notices({'missing_coa': [6901]}) and _import_notices({'missing_coa': [], 'missing_counter_coa': []}) == ''


def test_the_box_names_the_bookings_whose_account_is_not_certain():
    row = {'id': 7, 'date': '2026-01-02', 'amount': -50.0, 'text': 'a<b', 'konten': ['6901 an 1800', '6902 an 1800'], 'zeilen': [3, 5]}
    html = _import_notices({'unclear_rows': [row], 'unclear_count': 1, 'held': 1})
    assert ('<td>2026-01-02</td><td>-50,00\u00a0€</td><td>a&lt;b</td><td><a href="/transactions/edit?id=7">7</a></td><td>6901 an 1800 oder 6902 an 1800</td><td>3, 5</td></tr>'
            in html.replace('&nbsp;', '\u00a0').replace('-50,00 €', '-50,00\u00a0€')), html
    assert '<summary>Ohne Konto (1)</summary>' in html and 'Eine Zeile der Datei könnte auch dazugehören und ist darum <strong>noch nicht gebucht</strong>' in html
    assert '2 Zeilen der Datei könnten auch dazugehören und sind darum' in _import_notices({'unclear_rows': [row], 'held': 2})
    alone = _import_notices({'unclear_rows': [{**row, 'id': '<x>', 'konten': [f'{number}&' for number in range(12)], 'zeilen': 'x'}]})
    assert 'noch nicht gebucht' not in alone and '<td>&lt;x&gt;</td>' in alone and '9&amp; …</td><td></td>' in alone
    many = _import_notices({'unclear_rows': [{**row, 'zeilen': list(range(1, 41))}], 'held': 39})
    assert f'<td>{", ".join(map(str, range(1, 41)))}</td>' in many                                    # jede wartende Zeile, nicht nur ihre Zahl


def test_the_box_lists_lines_and_their_reasons():
    row = {'zeile': 3, 'datum': '2026-01-02', 'beleg': 'R-1', 'ref': 'R-1', 'konto': '6815', 'betrag': 5.0, 'text': 'a<b', 'grund': 'nicht eindeutig'}
    html = _import_notices({'errors': ['Zeile 2: <x>'], 'not_found': [row], 'skipped_rows': [row, {**row, 'konto_app': 1810}], 'recipients_kept': 2})
    assert '<h3>\u26a0\ufe0f Nicht gelesene Zeilen &ndash; 1</h3><ul><li>Zeile 2: &lt;x&gt;</li></ul>' in html
    assert '<summary>Nicht zugeordnete Zeilen (1)</summary>' in html and '<td>a&lt;b</td><td>nicht eindeutig</td></tr>' in html
    assert '<summary>Anderes Bankkonto (1)</summary>' in html and '<td>a&lt;b</td><td>1810</td></tr>' in html
    assert '<summary>Übersprungene Zeilen (Duplikate) (1)</summary>' in html and 'Bei 2 Zeilen steht an der Buchung schon ein anderer Empfänger' in html
    assert 'Bei 1 Zeile steht' in _import_notices({'recipients_kept': 1})


def test_a_long_list_ends_at_its_limit():
    """Eine Datei mit tausenden schon vorhandenen Zeilen machte sonst jeden Aufruf der Seite langsam."""
    rows = [{'zeile': number} for number in range(501)]
    html = _import_notices({'skipped_rows': rows})
    assert '(Duplikate) (501)</summary>' in html and html.count('<tr>') == 501 and 'Genannt werden die ersten 500.' in html
    assert 'Genannt werden' not in _import_notices({'skipped_rows': rows[:499]})


@pytest.mark.parametrize('value', [None, 'x', 7, {'a': 1}, [None, 3, 'x']], ids=str)
def test_a_result_file_changed_by_hand_does_not_break_the_page(value):
    keys = ('errors', 'missing_coa', 'missing_counter_coa', 'skipped_rows', 'not_found', 'possible_duplicates', 'form_conflicts', 'recipients_kept', 'accounts_filled',
            'unclear_rows', 'unclear_count', 'held', 'accounts_empty', 'columns_missing', 'unknown_tax_keys', 'unknown_tax_key_rows')
    assert isinstance(_import_notices(dict.fromkeys(keys, value)), str)


@pytest.mark.parametrize('name', ['wiso_import_result.json', 'wiso_fdb_result.json'])
def test_a_result_file_that_holds_no_result_leaves_the_page_as_it_is(db, name):
    empty = PageMiscellaneous(db)
    with open(os.path.join(userctx.user_data_dir(), name), 'w', encoding='utf-8') as file:
        file.write('"x"')
    assert PageMiscellaneous(db) == empty
