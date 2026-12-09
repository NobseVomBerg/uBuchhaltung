# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Import aus der WISO-Datenbank bringt die Angaben der Quelle mit (2.12.0).

* **Leser:** ``WisoBooking.stamp`` (Zeitpunkt des Satzes), ``stack_text`` (der Text, wie die Quelle ihn in den Stapel schreibt: Leerraum zu einem Leerzeichen, links ohne Rand,
  rechts mit – immer ``stack_text.rstrip() == text``), ``key_absent`` (die Spalte ``DATEVVATKEY`` ist da und der Wert NULL) und ``WisoAccount.private_percent`` (ganz, 1 bis 100).
* **Import:** Neue, übernommene und wiedererkannte Sätze bekommen eine Zeile in ``BookingSources``; ``Bookings`` bleibt dabei, wie es ist. Ein zweiter Lauf mit derselben Datei
  schreibt nichts. Das Kennzeichen 0 an ``Bookings.DatevKey`` („die Quelle nennt keinen Schlüssel“) gilt unter denselben Bedingungen wie ein Schlüssel. Der Privatanteil der Konten
  geht nur an ein Konto der App ohne Anteil, nie über einen vorhandenen.
* **Ergebnisseite:** drei neue Zeilen, nur bei einer Zahl über 0, Kontonummern maskiert.

Alle Namen, Nummern und Beträge sind erfunden.
"""
import csv as _csv
import os
import sqlite3
from contextlib import closing

import pytest

import server.handlers as handlers
import userctx
from db import Database
from importers.wiso_fdb import WisoDatabase, _STAMP, _stack_text
from server.pages_miscellaneous import _import_notices
from tests.datev_helpers import confirmed_export
from tests.entry_form_helpers import bank_account, coa, csv_export, execute, query, wiso_database, wiso_row

NOTE_SOURCE = 'WISO-Datenbank-Import: Angaben der Quelle zum Satz'
NOTE_NO_KEY = 'WISO-Datenbank-Import: Satz ohne BU-Schlüssel der Quelle gekennzeichnet'
NOTE_SHARE = 'WISO-Datenbank-Import: Privatanteil am Konto übernommen'
STAMP = '2026-01-02 10:30:15'


@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Quellen-Bank', 1800)
    return tmp_db


@pytest.fixture
def logged(monkeypatch):
    """Die Einträge, die ins Replay-Log gehen: ``(SQL, Parameter, Beschreibung)``."""
    entries = []
    monkeypatch.setattr(Database, '_log_sql', lambda self, sql, params, description: entries.append((sql, params, description)))
    return entries


def _import(db, path, **kwargs):
    result = db.import_wiso_fdb(path, with_assets=False, with_invoices=False, **kwargs)
    assert result['errors'] == [] and result['blocker'] == [], result
    return result


def _sources(db):
    """``{Belegnummer: (Zeitpunkt, Satznummer, Stapeltext)}`` aller Zeilen von ``BookingSources``."""
    return {doc: (stamp, row_id, text) for doc, stamp, row_id, text in query(
        db, 'SELECT b.DocumentNumber, s.Stamp, s.SourceRow, s.StackText FROM BookingSources s JOIN Bookings b ON b.ID = s.Booking_ID ORDER BY b.ID')}


def _keys(db):
    return dict(query(db, "SELECT DocumentNumber, DatevKey FROM Bookings WHERE BookingType = 'entry'"))


def _bookings(db):
    return query(db, 'SELECT * FROM Bookings ORDER BY ID')


def _read(path):
    with WisoDatabase(str(path)) as wiso:
        return wiso.bookings()


def _rated(ref, rate=19.0, gross=119.0, **extra):
    return wiso_row(4980, 1200, gross, ref, AMOUNTNET=round(gross / (1 + rate / 100), 2), TAXRATE=rate, **extra)


# ── Der Leser ────────────────────────────────────────────────────────────────

def test_the_stack_text_has_no_left_edge_and_keeps_the_right_one_as_it_is():
    # die Testdatenbank (Textspalte) schneidet Leerzeichen rechts selbst ab, darum der Aufruf ohne Datenbank
    assert _stack_text("  Porto  ") == "Porto  "
    assert _stack_text("   ") is None and _stack_text(None) is None and _stack_text(5) is None and _stack_text(b'Porto') is None


@pytest.mark.parametrize('text, stack', [
    ('Miete; Januar', 'Miete: Januar'), (';', ':'),                                   # ein Semikolon schreibt die Quelle als Doppelpunkt
    ('Kauf \x93Lampe\x94', 'Kauf \u201cLampe\u201d'), ('A \x96 B', 'A \u2013 B'),      # 0x80–0x9F sind Zeichen in Windows-1252
    ('A\x81B', 'A\x81B'),                                                             # dort nicht belegt: bleibt
    ('A  B', 'A  B'), ('A \r\nB', 'A  B'), ('A\r\n B', 'A  B'), ('A\r\n\r\nB', 'A  B'),   # nichts wird zusammengezogen: je Zeilenwechsel ein Leerzeichen
    ('A\rB\nC\tD', 'A B C D'), ('A\x00B', 'AB'),
], ids=['Semikolon', 'nur-Semikolon', 'Anfuehrungszeichen', 'Gedankenstrich', 'unbelegt', 'zwei-Leerzeichen', 'Leerzeichen-vor-Umbruch',
        'Leerzeichen-nach-Umbruch', 'zwei-Umbrueche', 'einzelne-Zeichen', 'Nullzeichen'])
def test_the_stack_text_follows_the_measured_rule(text, stack):
    assert _stack_text(text) == stack


@pytest.mark.parametrize('text, stack', [
    ('Porto', 'Porto'),
    ('Zeile eins\nZeile zwei', 'Zeile eins Zeile zwei'),
    ('Porto\n', 'Porto '),
    ('Porto \r\n', 'Porto  '),
    ('A \r\n  B\t C', 'A    B  C'),
    ('\nPorto\nMarken\n', 'Porto Marken '),
], ids=['einfach', 'mehrzeilig', 'Zeilenwechsel-am-Ende', 'CRLF-am-Ende', 'Leerraum-gemischt', 'Zeilenwechsel-davor-und-dahinter'])
def test_the_reader_gives_the_text_the_way_the_source_writes_it_into_the_stack(tmp_path, text, stack):
    (booking,) = _read(wiso_database(tmp_path / 'db.fdb', [wiso_row(4980, 1200, 10.0, 'L-1', text=text)]))
    assert booking.stack_text == stack
    assert ' '.join(booking.stack_text.split()) == booking.text         # der Text des Satzes bleibt der ohne Rand, Leerraum zu einem Leerzeichen
    assert not booking.stack_text.startswith(' ') and '\n' not in booking.stack_text


def test_a_text_that_is_only_white_space_has_no_stack_text(tmp_path):
    (booking,) = _read(wiso_database(tmp_path / 'db.fdb', [wiso_row(4980, 1200, 10.0, 'L-2', text=' \n ')]))
    assert booking.stack_text is None and booking.text == ''


def test_the_reader_takes_the_time_of_the_record_and_the_number_of_the_row(tmp_path):
    rows = [wiso_row(4980, 1200, 10.0, 'Z-1', ACCOUNTING_DATE=STAMP), wiso_row(4980, 1200, 20.0, 'Z-2')]
    first, second = _read(wiso_database(tmp_path / 'db.fdb', rows))
    assert (first.stamp, first.source_id) == (STAMP, 1) and (second.stamp, second.source_id) == ('2026-01-02 00:00:00', 2)
    assert first.date == '2026-01-02'                                   # der Satz selbst trägt das Datum ohne Uhrzeit


@pytest.mark.parametrize('value, taken', [(STAMP, True), ('2026-01-02 00:00:00', True), ('2026-01-02', False), ('02.01.2026 10:30:15', False),
                                          ('2026-01-02T10:30:15', False), ('2026-01-02 10:30', False), ('', False),
                                          ('2026-01-02 10:30:15\n', False), ('2026-01-02 10:30:15 x', False)])
def test_only_a_time_in_the_form_year_month_day_hour_minute_second_is_a_stamp(value, taken):
    assert bool(_STAMP.fullmatch(value)) is taken


@pytest.mark.parametrize('column, stored, absent', [(True, None, True), (True, 401, False), (True, 0, False), (True, 10000, False), (False, 401, False), (False, None, False)],
                         ids=['Spalte-und-NULL', 'Spalte-und-Schlüssel', 'Spalte-und-0', 'Spalte-und-außerhalb', 'ohne-Spalte-mit-Wert', 'ohne-Spalte'])
def test_the_source_names_no_key_only_with_the_column_and_a_null(tmp_path, column, stored, absent):
    row = wiso_row(4980, 1200, 10.0, 'K-1')
    if column:
        row['DATEVVATKEY'] = stored
    (booking,) = _read(wiso_database(tmp_path / 'db.fdb', [row], key_column=column))
    assert booking.key_absent is absent


@pytest.mark.parametrize('stored, expected', [(50, 50), (50.0, 50), (100, 100), (1, 1), (0, None), (None, None), (150, None), (12.5, None), (-5, None), (100.5, None)])
def test_the_reader_takes_a_private_share_as_a_whole_number_from_1_to_100(tmp_path, stored, expected):
    path = wiso_database(tmp_path / 'db.fdb', [wiso_row(4980, 1200, 10.0, 'P-1')], private_percent={4980: stored})
    with WisoDatabase(str(path)) as wiso:
        assert wiso.chart()[4980].private_percent == expected


def test_a_database_without_the_column_has_no_private_share(tmp_path):
    path = wiso_database(tmp_path / 'db.fdb', [wiso_row(4980, 1200, 10.0, 'P-2')])
    with WisoDatabase(str(path)) as wiso:
        assert wiso.chart()[4980].private_percent is None


# ── Der Import legt die Angaben an ───────────────────────────────────────────

def _two_rows(tmp_path, name='db.fdb', taxed=False, **kwargs):
    rows = [wiso_row(4980, 1200, 119.0, 'A-1', text='Porto\n', ACCOUNTING_DATE=STAMP, ACCOUNTINGID=801),
            wiso_row(4980, 1200, 59.5, 'A-2', text='Zeile eins\nZeile zwei', ACCOUNTING_DATE='2026-01-03 09:00:00', ACCOUNTINGID=802)]
    if taxed:
        rows[0].update(AMOUNTNET=100.0, TAXRATE=19.0)
        rows[1].update(AMOUNTNET=50.0, TAXRATE=19.0)
    return wiso_database(tmp_path / name, rows, **kwargs)


def test_a_new_booking_gets_a_row_with_the_time_the_number_and_the_stack_text(db, tmp_path):
    result = _import(db, _two_rows(tmp_path))

    assert result['imported'] == 2 and result['sources_noted'] == 2
    assert _sources(db) == {'A-1': (STAMP, 1, 'Porto '), 'A-2': ('2026-01-03 09:00:00', 2, 'Zeile eins Zeile zwei')}
    assert query(db, "SELECT DocumentNumber, Text, DateBooking FROM Bookings WHERE BookingType = 'entry' ORDER BY ID") == [
        ('A-1', 'Porto', '2026-01-02'), ('A-2', 'Zeile eins Zeile zwei', '2026-01-03')]      # Text ohne Rand, Datum ohne Uhrzeit


def test_a_second_run_with_the_same_file_writes_nothing_and_logs_nothing(db, tmp_path, logged):
    _import(db, _two_rows(tmp_path))
    before, stock, entries = _sources(db), _bookings(db), list(logged)

    again = _import(db, _two_rows(tmp_path, 'again.fdb'))

    assert again['sources_noted'] == 0 and again['imported'] == 0
    assert _sources(db) == before and _bookings(db) == stock
    assert logged == entries and not [entry for entry in logged[len(entries):] if 'BookingSources' in entry[0]]


def test_a_recognised_booking_without_a_row_gets_it_back_and_the_booking_stays_as_it_is(db, tmp_path, logged):
    _import(db, _two_rows(tmp_path))
    execute(db, "DELETE FROM BookingSources WHERE Booking_ID = (SELECT ID FROM Bookings WHERE DocumentNumber = 'A-2')")
    assert set(_sources(db)) == {'A-1'}
    stock = _bookings(db)
    logged.clear()

    result = _import(db, _two_rows(tmp_path, 'again.fdb'))

    assert result['imported'] == 0 and result['sources_noted'] == 1
    assert _sources(db)['A-2'] == ('2026-01-03 09:00:00', 2, 'Zeile eins Zeile zwei')
    assert _bookings(db) == stock                                                           # keine Spalte von Bookings ändert sich
    notes = [entry for entry in logged if entry[2] == NOTE_SOURCE]
    assert len(notes) == 1 and 'BookingSources' in notes[0][0] and notes[0][1][1:4] == ('2026-01-03 09:00:00', 2, 'Zeile eins Zeile zwei')


def test_a_changed_time_of_the_source_is_noted_again(db, tmp_path):
    _import(db, _two_rows(tmp_path))
    rows = [wiso_row(4980, 1200, 119.0, 'A-1', text='Porto\n', ACCOUNTING_DATE='2026-01-02 11:45:00', ACCOUNTINGID=801),
            wiso_row(4980, 1200, 59.5, 'A-2', text='Zeile eins\nZeile zwei', ACCOUNTING_DATE='2026-01-03 09:00:00', ACCOUNTINGID=802)]

    result = _import(db, wiso_database(tmp_path / 'later.fdb', rows))

    assert result['imported'] == 0 and result['sources_noted'] == 1
    assert _sources(db)['A-1'] == ('2026-01-02 11:45:00', 1, 'Porto ')
    assert query(db, 'SELECT COUNT(*) FROM BookingSources') == [(2,)]                       # ersetzt, nicht verdoppelt


def test_a_csv_booking_taken_over_gets_a_row_too(db, tmp_path, logged):
    assert db.import_wiso_csv(csv_export(('6850', '1800', '119,00', 'A-1', '', '02.01.2026', 'Porto'),
                                         ('6850', '1800', '59,50', 'A-2', '', '03.01.2026', 'Zeile eins Zeile zwei')))['imported'] == 2
    assert _sources(db) == {}                                                               # der Textimport kennt keine Quelle
    stock = _bookings(db)
    logged.clear()

    result = _import(db, _two_rows(tmp_path, taxed=True))

    assert (result['imported'], result['adopted'], result['sources_noted']) == (0, 2, 2)
    assert _sources(db) == {'A-1': (STAMP, 1, 'Porto '), 'A-2': ('2026-01-03 09:00:00', 2, 'Zeile eins Zeile zwei')}
    assert [row[:1] for row in _bookings(db)] == [row[:1] for row in stock]
    assert sum(entry[2] == NOTE_SOURCE for entry in logged) == 2


def _logged_note(db, tmp_path, logged):
    """Der Befehl aus dem Replay-Log (``sql``, ``params``) für Satz A-1: Ein neuer Satz steht nicht im Log, erst der zweite Lauf an einem Satz ohne Zeile."""
    _import(db, _two_rows(tmp_path))
    execute(db, "DELETE FROM BookingSources WHERE Booking_ID = (SELECT ID FROM Bookings WHERE DocumentNumber = 'A-1')")
    logged.clear()
    _import(db, _two_rows(tmp_path, 'again.fdb'))
    (entry,) = [entry for entry in logged if entry[2] == NOTE_SOURCE]
    return entry[0], entry[1]


def test_the_command_of_the_log_does_nothing_when_the_booking_is_missing(db, tmp_path, logged):
    sql, params = _logged_note(db, tmp_path, logged)
    booking_id = params[0]
    db.delete_transaction(booking_id)
    assert query(db, 'SELECT COUNT(*) FROM Bookings WHERE ID = ?', (booking_id,)) == [(0,)]
    assert query(db, 'SELECT COUNT(*) FROM BookingSources WHERE Booking_ID = ?', (booking_id,)) == [(0,)]
    before = query(db, 'SELECT * FROM BookingSources ORDER BY Booking_ID')

    with closing(sqlite3.connect(db.db_name)) as con:
        con.execute('PRAGMA foreign_keys = ON')
        con.execute(sql, params)                                        # kein Fehler
        con.commit()
        assert con.execute('SELECT COUNT(*) FROM BookingSources WHERE Booking_ID = ?', (booking_id,)).fetchone() == (0,)

    assert query(db, 'SELECT * FROM BookingSources ORDER BY Booking_ID') == before


def test_the_command_of_the_log_writes_the_row_when_the_booking_exists(db, tmp_path, logged):
    sql, params = _logged_note(db, tmp_path, logged)
    execute(db, 'DELETE FROM BookingSources WHERE Booking_ID = ?', (params[0],))

    with closing(sqlite3.connect(db.db_name)) as con:
        con.execute('PRAGMA foreign_keys = ON')
        con.execute(sql, params)
        con.commit()

    assert _sources(db)['A-1'] == (STAMP, 1, 'Porto ')


def test_a_stamp_set_by_sql_with_a_line_break_or_text_behind_it_is_read_as_none(db):
    booking = db.insert_booking('2026-01-02', -1.0, booking_type='entry', document_number='Z-9', text='Porto', coa_id=coa(db, 6815),
                                counter_coa_id=coa(db, 1800), entry_form='purpose_first')
    for stamp in ('2026-01-02 10:30:15\n', '2026-01-02 10:30:15 x', '2026-01-02 10:30:15'):
        execute(db, 'INSERT OR REPLACE INTO BookingSources (Booking_ID, Stamp, SourceRow, StackText) VALUES (?, ?, 4, ?)', (booking, stamp, 'Porto '))
        expected = stamp if stamp == STAMP else None
        assert db.get_booking_sources('2026-01-01', '2026-01-31') == {booking: (expected, 4, 'Porto ')}, repr(stamp)


def test_a_booking_without_any_source_data_gets_no_row(db, tmp_path):
    path = wiso_database(tmp_path / 'db.fdb', [wiso_row(4980, 1200, 10.0, 'E-1', text=' ')])
    _import(db, path)
    assert 'E-1' not in _sources(db) or _sources(db)['E-1'][2] is None


# ── Kennzeichen 0 ────────────────────────────────────────────────────────────

def test_a_new_booking_without_a_key_in_a_database_with_the_column_is_marked_and_one_without_the_column_is_not(db, tmp_path):
    with_column = wiso_database(tmp_path / 'with.fdb', [wiso_row(4980, 1200, 10.0, 'M-1')], key_column=True)
    assert _import(db, with_column)['imported'] == 1 and _keys(db) == {'M-1': 0}
    execute(db, "DELETE FROM Bookings WHERE DocumentNumber = 'M-1'")

    without = wiso_database(tmp_path / 'without.fdb', [wiso_row(4980, 1200, 10.0, 'M-1')])
    assert _import(db, without)['imported'] == 1 and _keys(db) == {'M-1': None}


def test_the_reimport_marks_a_row_without_a_key_and_counts_it_apart(db, tmp_path):
    _import(db, wiso_database(tmp_path / 'old.fdb', [_rated('M-2', ACCOUNTINGID=811)]))
    assert _keys(db) == {'M-2': None}

    result = _import(db, wiso_database(tmp_path / 'new.fdb', [_rated('M-2', ACCOUNTINGID=811)], key_column=True))

    assert (result['imported'], result['datev_no_key_marked'], result['datev_keys_filled'], result['datev_key_rate_mismatches']) == (0, 1, 0, 0)
    assert _keys(db) == {'M-2': 0}


def test_the_mark_goes_nowhere_but_to_an_empty_row_with_the_same_rate(db, tmp_path):
    _import(db, wiso_database(tmp_path / 'old.fdb', [_rated('M-3', rate=19.0, ACCOUNTINGID=821), _rated('M-4', ACCOUNTINGID=822)]))
    execute(db, "UPDATE Bookings SET DatevKey = 402 WHERE DocumentNumber = 'M-4'")
    stock = _bookings(db)

    result = _import(db, wiso_database(tmp_path / 'new.fdb', [_rated('M-3', rate=7.0, ACCOUNTINGID=821), _rated('M-4', ACCOUNTINGID=822)], key_column=True))

    assert result['imported'] == 0
    assert (result['datev_no_key_marked'], result['datev_keys_filled'], result['datev_key_rate_mismatches']) == (0, 0, 0)       # kein echter Schlüssel blieb liegen
    assert _keys(db) == {'M-3': None, 'M-4': 402}                       # anderer Satz: bleibt leer; ein vorhandener Schlüssel bleibt
    assert _bookings(db) == stock


def test_a_real_key_that_does_not_fit_the_rate_is_still_counted_as_a_mismatch(db, tmp_path):
    _import(db, wiso_database(tmp_path / 'old.fdb', [_rated('M-5', rate=19.0, ACCOUNTINGID=831)]))

    result = _import(db, wiso_database(tmp_path / 'new.fdb', [_rated('M-5', rate=7.0, ACCOUNTINGID=831, DATEVVATKEY=402)], key_column=True))

    assert (result['datev_key_rate_mismatches'], result['datev_keys_filled'], result['datev_no_key_marked']) == (1, 0, 0)
    assert _keys(db) == {'M-5': None}


def test_the_mark_is_replaced_when_the_source_names_a_key_later(db, tmp_path, logged):
    _import(db, wiso_database(tmp_path / 'first.fdb', [_rated('M-6', ACCOUNTINGID=841)], key_column=True))
    assert _keys(db) == {'M-6': 0}
    logged.clear()

    result = _import(db, wiso_database(tmp_path / 'second.fdb', [_rated('M-6', ACCOUNTINGID=841, DATEVVATKEY=401)], key_column=True))

    assert (result['imported'], result['datev_keys_filled'], result['datev_no_key_marked'], result['datev_key_rate_mismatches']) == (0, 1, 0, 0)
    assert _keys(db) == {'M-6': 401}
    (entry,) = [entry for entry in logged if entry[2] == 'WISO-Datenbank-Import: BU-Schlüssel nachgetragen']
    assert entry[0].startswith('UPDATE Bookings SET DatevKey = ?') and entry[1][0] == 401
    assert not [entry for entry in logged if entry[2] == NOTE_NO_KEY]


def test_the_mark_stays_when_the_later_key_belongs_to_another_rate(db, tmp_path):
    _import(db, wiso_database(tmp_path / 'first.fdb', [_rated('M-9', rate=19.0, ACCOUNTINGID=881)], key_column=True))
    assert _keys(db) == {'M-9': 0}

    result = _import(db, wiso_database(tmp_path / 'second.fdb', [_rated('M-9', rate=7.0, ACCOUNTINGID=881, DATEVVATKEY=402)], key_column=True))

    assert (result['datev_key_rate_mismatches'], result['datev_keys_filled'], result['datev_no_key_marked']) == (1, 0, 0)
    assert _keys(db) == {'M-9': 0}


def test_a_later_run_without_a_key_never_takes_a_real_key_back_and_counts_nothing(db, tmp_path, logged):
    _import(db, wiso_database(tmp_path / 'first.fdb', [_rated('M-10', ACCOUNTINGID=891, DATEVVATKEY=401)], key_column=True))
    logged.clear()

    result = _import(db, wiso_database(tmp_path / 'second.fdb', [_rated('M-10', ACCOUNTINGID=891)], key_column=True))

    assert (result['datev_keys_filled'], result['datev_no_key_marked'], result['datev_key_rate_mismatches']) == (0, 0, 0)
    assert _keys(db) == {'M-10': 401} and not [entry for entry in logged if 'DatevKey' in entry[0]]


def test_a_real_key_is_never_replaced_by_the_mark(db, tmp_path):
    _import(db, wiso_database(tmp_path / 'first.fdb', [_rated('M-7', ACCOUNTINGID=851, DATEVVATKEY=401)], key_column=True))

    result = _import(db, wiso_database(tmp_path / 'second.fdb', [_rated('M-7', ACCOUNTINGID=851)], key_column=True))

    assert (result['datev_keys_filled'], result['datev_no_key_marked']) == (0, 0) and _keys(db) == {'M-7': 401}


def test_the_mark_goes_into_the_replay_log_with_its_own_text(db, tmp_path, logged):
    _import(db, wiso_database(tmp_path / 'old.fdb', [_rated('M-8', ACCOUNTINGID=861)]))
    logged.clear()

    _import(db, wiso_database(tmp_path / 'new.fdb', [_rated('M-8', ACCOUNTINGID=861)], key_column=True))

    (entry,) = [entry for entry in logged if entry[2] == NOTE_NO_KEY]
    assert entry[0].startswith('UPDATE Bookings SET DatevKey = ?') and entry[1][0] == 0


def test_a_csv_booking_taken_over_gets_the_mark_only_where_it_has_no_key(db, tmp_path):
    assert db.import_wiso_csv(csv_export(('6850', '1800', '119,00', 'C-1', '401'), ('6850', '1800', '59,50', 'C-2', '')))['imported'] == 2
    path = wiso_database(tmp_path / 'db.fdb', [_rated('C-1', ACCOUNTINGID=871), _rated('C-2', gross=59.5, ACCOUNTINGID=872)], key_column=True)

    result = _import(db, path)

    assert (result['imported'], result['adopted']) == (0, 2)
    assert _keys(db) == {'C-1': 401, 'C-2': 0}                          # der Schlüssel der Textdatei bleibt, der fehlende wird gekennzeichnet


def _marked(db, key, doc, with_coa=True, with_rate=True):
    booking = db.insert_booking('2026-01-02', -10.0, booking_type='entry', document_number=doc, text='Porto', coa_id=coa(db, 6815) if with_coa else None,
                                counter_coa_id=coa(db, 1800), tax_rate=0.19 if with_rate else None, entry_form='purpose_first')
    execute(db, 'UPDATE Bookings SET DatevKey = ? WHERE ID = ?', (key, booking))
    return booking


def _stored_key(db, booking):
    return query(db, 'SELECT DatevKey FROM Bookings WHERE ID = ?', (booking,))[0][0]


def test_backfilling_the_rate_drops_the_mark(db):
    booking = _marked(db, 0, 'B-1', with_rate=False)
    assert query(db, 'SELECT TaxRate FROM Bookings WHERE ID = ?', (booking,)) == [(None,)]

    db.backfill_booking_fields(booking, tax_rate=0.19)

    assert _stored_key(db, booking) is None
    assert query(db, 'SELECT TaxRate FROM Bookings WHERE ID = ?', (booking,)) == [(0.19,)]


def test_backfilling_the_account_drops_the_mark(db):
    booking = _marked(db, 0, 'B-2', with_coa=False)
    assert query(db, 'SELECT COA_ID FROM Bookings WHERE ID = ?', (booking,)) == [(None,)]

    db.backfill_booking_fields(booking, coa_id=coa(db, 6815))

    assert _stored_key(db, booking) is None
    assert query(db, 'SELECT COA_ID FROM Bookings WHERE ID = ?', (booking,)) == [(coa(db, 6815),)]


def test_the_mark_stays_when_the_booking_has_its_account_and_its_rate(db):
    booking = _marked(db, 0, 'B-3')

    db.backfill_booking_fields(booking, coa_id=coa(db, 6300), tax_rate=0.07)

    assert _stored_key(db, booking) == 0
    assert query(db, 'SELECT COA_ID, TaxRate FROM Bookings WHERE ID = ?', (booking,)) == [(coa(db, 6815), 0.19)]      # vorhandene Werte bleiben


def test_the_mark_stays_when_nothing_is_backfilled(db):
    booking = _marked(db, 0, 'B-4', with_coa=False, with_rate=False)

    db.backfill_booking_fields(booking, document_number='B-4a')

    assert _stored_key(db, booking) == 0


@pytest.mark.parametrize('with_coa, with_rate', [(True, False), (False, True), (False, False), (True, True)], ids=['ohne-Satz', 'ohne-Konto', 'ohne-beides', 'mit-beidem'])
def test_a_real_key_stays_in_every_case(db, with_coa, with_rate):
    booking = _marked(db, 401, 'B-5', with_coa=with_coa, with_rate=with_rate)

    db.backfill_booking_fields(booking, coa_id=coa(db, 6300), tax_rate=0.07)

    assert _stored_key(db, booking) == 401


def _replay_lines():
    path = os.path.join(userctx.user_data_dir(), 'sql_operations.sql')
    if not os.path.exists(path):
        return []
    with open(path, encoding='utf-8') as handle:
        return handle.read().splitlines()


def _state(database, booking):
    return query(database, 'SELECT COA_ID, EntryForm, Amount, DatevKey FROM Bookings WHERE ID = ?', (booking,))


def test_the_command_of_the_backfill_is_one_line_without_a_comment_and_replays_the_result(db, tmp_path):
    second = Database(db_name=str(tmp_path / 'second.db'))
    bank_account(second, 'Quellen-Bank', 1800)
    first_id = _marked(db, 0, 'B-7', with_coa=False)
    second_id = _marked(second, 0, 'B-7', with_coa=False)
    assert first_id == second_id
    start = _state(second, second_id)
    assert start == _state(db, first_id) and start[0][0] is None and start[0][3] == 0       # beide im Ausgangszustand
    lines_before = _replay_lines()

    db.backfill_booking_fields(first_id, coa_id=coa(db, 6815))

    after = _state(db, first_id)
    assert after[0][0] == coa(db, 6815) and after[0][3] is None
    written = _replay_lines()[len(lines_before):]
    assert len(written) == 1, written                                    # eine einzige Zeile
    statement = written[0]
    assert statement.startswith('UPDATE Bookings SET ') and '--' not in statement

    with closing(sqlite3.connect(second.db_name)) as con:
        con.execute(statement)
        con.commit()
    assert _state(second, second_id) == after                            # Konto, Form, Betrag und DatevKey (NULL) wie in der ersten Datenbank


def test_a_booking_without_a_key_stays_without_one(db):
    booking = _marked(db, None, 'B-6', with_rate=False)

    db.backfill_booking_fields(booking, tax_rate=0.19)

    assert _stored_key(db, booking) is None


# ── Privatanteil ─────────────────────────────────────────────────────────────

#: SKR03 → SKR04 der Konten, die der Privatanteil trifft (``extra_chart`` der Testdatenbank); 4980 → 6850 gehört schon zum Standard
CHART = ((4800, 6805, 'Reparaturen'), (4930, 6815, 'Bürobedarf'), (4900, 6300, 'Sonstige Aufwendungen'), (4210, 6310, 'Miete'), (4220, 6320, 'Heizung'),
         (4230, 6330, 'Strom'))


def _share(db, number):
    return query(db, 'SELECT PrivateSharePercent FROM ChartOfAccounts WHERE Framework = ? AND AccountNumber = ?', (4, number))[0][0]


def _set_share(db, number, percent):
    assert coa(db, number), number
    execute(db, 'UPDATE ChartOfAccounts SET PrivateSharePercent = ? WHERE Framework = ? AND AccountNumber = ?', (percent, 4, number))


def _shared(tmp_path, percents, name='db.fdb'):
    return wiso_database(tmp_path / name, [wiso_row(4980, 1200, 10.0, 'S-1')], extra_chart=CHART, private_percent=percents)


def test_the_account_without_a_share_gets_the_share_of_the_source(db, tmp_path, logged):
    assert _share(db, 6850) in (None, 0)

    result = _import(db, _shared(tmp_path, {4980: 50}))

    assert _share(db, 6850) == 50
    assert (result['private_shares_set'], result['private_share_accounts']) == (1, [6850])
    assert (result['private_share_conflicts'], result['private_share_conflict_accounts']) == (0, [])
    (entry,) = [entry for entry in logged if entry[2] == NOTE_SHARE]
    assert entry[1] == (50, 4, 6850) and 'COALESCE(PrivateSharePercent, 0) = 0' in entry[0]


def test_a_different_share_of_the_app_stays_and_is_counted(db, tmp_path):
    _set_share(db, 6815, 30)

    result = _import(db, _shared(tmp_path, {4930: 50}))

    assert _share(db, 6815) == 30
    assert (result['private_shares_set'], result['private_share_accounts']) == (0, [])
    assert (result['private_share_conflicts'], result['private_share_conflict_accounts']) == (1, [6815])


def test_the_same_share_changes_and_counts_nothing(db, tmp_path, logged):
    _set_share(db, 6300, 50)

    result = _import(db, _shared(tmp_path, {4900: 50}))

    assert _share(db, 6300) == 50
    assert (result['private_shares_set'], result['private_share_conflicts']) == (0, 0)
    assert not [entry for entry in logged if entry[2] == NOTE_SHARE]


@pytest.mark.parametrize('value', [0, None, 150, 12.5, -5], ids=['null', 'leer', 'über-100', 'Kommazahl', 'negativ'])
def test_a_share_of_the_source_that_does_not_count_sets_and_counts_nothing(db, tmp_path, value):
    result = _import(db, _shared(tmp_path, {4980: value}))

    assert _share(db, 6850) in (None, 0)
    assert (result['private_shares_set'], result['private_share_conflicts']) == (0, 0)


def test_a_zero_share_of_the_app_counts_as_none_and_is_set(db, tmp_path):
    _set_share(db, 6805, 0)

    result = _import(db, _shared(tmp_path, {4800: 100}))

    assert _share(db, 6805) == 100 and result['private_share_accounts'] == [6805]


def test_a_database_without_the_column_does_nothing(db, tmp_path):
    _set_share(db, 6815, 30)
    before = query(db, 'SELECT ID, PrivateSharePercent FROM ChartOfAccounts ORDER BY ID')

    result = _import(db, wiso_database(tmp_path / 'db.fdb', [wiso_row(4980, 1200, 10.0, 'S-2')], extra_chart=CHART))

    assert query(db, 'SELECT ID, PrivateSharePercent FROM ChartOfAccounts ORDER BY ID') == before
    assert (result['private_shares_set'], result['private_share_conflicts']) == (0, 0)


def test_two_accounts_of_the_source_with_different_shares_for_one_number_write_nothing(db, tmp_path):
    chart = CHART + ((4981, 6850, 'Zweites Konto zur selben Nummer'),)
    path = wiso_database(tmp_path / 'db.fdb', [wiso_row(4980, 1200, 10.0, 'S-3')], extra_chart=chart, private_percent={4980: 50, 4981: 30})

    result = _import(db, path)

    assert _share(db, 6850) in (None, 0)
    assert (result['private_shares_set'], result['private_share_conflicts'], result['private_share_conflict_accounts']) == (0, 1, [6850])


def test_the_second_run_sets_nothing_again_and_never_overwrites(db, tmp_path):
    _import(db, _shared(tmp_path, {4980: 50}))
    _set_share(db, 6850, 40)                                            # der Nutzer hat ihn geändert

    again = _import(db, _shared(tmp_path, {4980: 50}, 'again.fdb'))

    assert _share(db, 6850) == 40
    assert (again['private_shares_set'], again['private_share_conflicts'], again['private_share_conflict_accounts']) == (0, 1, [6850])


# ── Die Ergebnisseite ────────────────────────────────────────────────────────

def test_the_page_names_the_marked_rows_and_the_shares():
    html = _import_notices({'datev_no_key_marked': 3, 'private_shares_set': 2, 'private_share_accounts': [6805, 6850],
                            'private_share_conflicts': 1, 'private_share_conflict_accounts': [6815]})
    assert '3 Sätze ohne BU-Schlüssel der Quelle gekennzeichnet' in html
    assert 'Privatanteil an 2 Konten übernommen (6805, 6850)' in html
    assert 'Privatanteil an 1 Konten weicht von der Quelle ab und bleibt (6815)' in html


@pytest.mark.parametrize('key, other', [('datev_no_key_marked', {}), ('private_shares_set', {'private_share_accounts': [6850]}),
                                        ('private_share_conflicts', {'private_share_conflict_accounts': [6850]})])
@pytest.mark.parametrize('value', [0, None, '3', True, -1, 2.5, []])
def test_each_line_needs_a_valid_count_above_zero(key, other, value):
    html = _import_notices({key: value, **other})
    assert 'gekennzeichnet' not in html and 'Privatanteil' not in html


def test_the_page_says_nothing_of_the_new_counts_when_they_are_zero_or_missing():
    for result in ({}, {'datev_no_key_marked': 0, 'private_shares_set': 0, 'private_share_conflicts': 0, 'sources_noted': 5}):
        html = _import_notices(result)
        assert 'gekennzeichnet' not in html and 'Privatanteil' not in html and 'Angaben der Quelle' not in html


def test_the_account_numbers_are_masked_and_only_whole_numbers_get_through():
    html = _import_notices({'private_shares_set': 3, 'private_share_accounts': [6805, '<b>x</b>', True, 6.5, '<script>alert(1)</script>', 6850]})
    assert '<b>' not in html and '<script>' not in html and '(6805, 6850)' in html


@pytest.mark.parametrize('accounts', [None, 'abc', 6805, {}, [], ['<b>']], ids=['None', 'Text', 'Zahl', 'Wörterbuch', 'leer', 'nur-Text'])
def test_a_list_that_is_none_has_empty_parentheses_and_no_markup(accounts):
    html = _import_notices({'private_shares_set': 1, 'private_share_accounts': accounts})
    assert '<b>' not in html and 'Privatanteil an 1 Konten übernommen ()' in html


def test_a_long_list_of_numbers_is_cut():
    html = _import_notices({'private_shares_set': 40, 'private_share_accounts': list(range(6000, 6040))})
    assert '6029, …)' in html and '6030' not in html


# ── Ende zu Ende: Import, danach der Export des Handlers ─────────────────────

def _stack(db):
    result = confirmed_export(db, '2026-01-01', '2026-12-31')
    assert isinstance(result[0], bytes), result
    lines = [line for line in result[0].decode('cp1252').split('\r\n') if line][2:]
    return [next(_csv.reader([line], delimiter=';', quotechar='"')) for line in lines]


@pytest.fixture
def handler_db(db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: db)
    userctx.set_user('anna')
    return db


def _day(time):
    return f'2026-01-02 {time}'


def test_after_the_import_the_stack_follows_the_source_with_its_text_and_the_mark(handler_db, tmp_path):
    rows = [wiso_row(4980, 1200, 11.9, 'E-1', text='Porto\n', ACCOUNTING_DATE=_day('10:30:15'), ACCOUNTINGID=901, AMOUNTNET=10.0, TAXRATE=19.0),
            wiso_row(4980, 1200, 23.8, 'E-2', text='Marken', ACCOUNTING_DATE=_day('09:00:00'), ACCOUNTINGID=902, AMOUNTNET=20.0, TAXRATE=19.0),
            wiso_row(8400, 1200, 119.0, 'E-3', text='Erlös\nJanuar', ACCOUNTING_DATE=_day('08:00:00'), ACCOUNTINGID=903, AMOUNTNET=100.0, TAXRATE=19.0)]
    _import(handler_db, wiso_database(tmp_path / 'db.fdb', rows, key_column=True))

    fields = _stack(handler_db)

    assert [f[10] for f in fields] == ['E-3', 'E-2', 'E-1']            # der Stapel folgt dem Zeitpunkt der Quelle, nicht der Reihenfolge der IDs
    assert [f[13] for f in fields] == ['Erlös Januar', 'Marken', 'Porto ']       # der Text so, wie die Quelle ihn schreibt: Zeilenwechsel am Ende wird zum Leerzeichen
    assert fields[0][8] == '0'                                           # 19 % auf einem Erlöskonto, die Quelle nennt keinen Schlüssel: 0, nicht abgeleitet
    assert len(query(handler_db, 'SELECT Booking_ID FROM BookingExports')) == 3


def test_after_the_import_a_payment_with_a_private_share_is_two_rows_with_the_text_of_the_source(handler_db, tmp_path):
    rows = [wiso_row(4980, 1200, 40.37, 'P-1', text='Zahlung\n', ACCOUNTING_DATE=_day('11:00:00'), ACCOUNTINGID=950, AMOUNTNET=33.92, TAXRATE=19.0),
            wiso_row(1800, 8900, 20.18, 'P-1', text='Wertabgabe', ACCOUNTING_DATE=_day('11:00:00'), ACCOUNTINGID=950)]
    path = wiso_database(tmp_path / 'db.fdb', rows, extra_chart=((1800, 2100, 'Privatentnahmen'), (8900, 4640, 'Wertabgabe')), private_percent={4980: 50})
    _import(handler_db, path)
    fields = _stack(handler_db)

    assert [(f[0], f[6], f[7], f[10]) for f in fields] == [('40,37', '6850', '1800', 'P-1'), ('20,18', '2100', '4640', 'P-1')]
    assert [f[13] for f in fields] == ['Zahlung ', 'Wertabgabe']     # jeder Satz mit seinem Text, der Aufwand samt Leerzeichen
    assert len(query(handler_db, 'SELECT Booking_ID FROM BookingExports')) == 2


def test_a_record_without_a_group_of_the_source_never_gets_the_mark():
    """Die 0 gibt es nur an einem Satz mit Quellgruppe: Nur den erkennt der nächste Lauf sicher wieder und kann die 0 durch einen später genannten Schlüssel ersetzen."""
    from db.wiso_fdb_import import _source_key
    from importers.wiso_fdb import WisoBooking
    assert _source_key(WisoBooking(key_absent=True, group='7')) == 0
    assert _source_key(WisoBooking(key_absent=True, group='')) is None
    assert _source_key(WisoBooking(key_absent=False, group='7')) is None
    assert _source_key(WisoBooking(datev_key=401, key_absent=True, group='')) == 401


@pytest.mark.parametrize('payment, posting, expected', [
    (13010, 22102, 490), (3010, 21201, 401),                      # die gemessenen Paare: Die Quelle schreibt den Schlüssel, ohne ihn zu speichern
    (13010, 21201, 0), (3010, 22102, 0), (13010, None, 0), (2010, 11201, 0), (99999, 22102, 0),      # jedes andere Paar: ohne Schlüssel
    (None, 22102, 0), (None, 21201, 0), (None, None, 0),                                              # die Zahlung nennt keinen Steuerschlüssel
])
def test_the_key_of_the_payment_names_the_key_only_for_the_measured_pairs(payment, posting, expected):
    """Am Satz ist kein Schlüssel gespeichert: Trägt die Zahlung des Satzes einen Steuerschlüssel, schreibt die Quelle für bestimmte Paare aus
    ihm und dem Buchungsschlüssel des Satzes doch einen BU-Schlüssel. Nur diese Paare bekommen ihn; alles andere bleibt bei der 0."""
    from db.wiso_fdb_import import _source_key
    from importers.wiso_fdb import PAYMENT_KEY_TO_DATEV, WisoBooking
    rate = {490: None, 401: 0.19}.get(expected)                   # der Satz, zu dem der Schlüssel gehört
    booking = WisoBooking(key_absent=True, group='7', payment_tax_key=payment, posting_key=posting, tax_rate=rate)

    assert _source_key(booking) == expected and PAYMENT_KEY_TO_DATEV == {(13010, 22102): 490, (3010, 21201): 401}
    assert _source_key(WisoBooking(datev_key=402, key_absent=True, group='7', payment_tax_key=payment, posting_key=posting)) == 402   # ein gespeicherter gilt
    assert _source_key(WisoBooking(key_absent=True, group='', payment_tax_key=payment, posting_key=posting)) is None                  # ohne Gruppe nie
    assert _source_key(WisoBooking(key_absent=False, group='7', payment_tax_key=payment, posting_key=posting)) is None                # Spalte fehlt: ableiten


@pytest.mark.parametrize('payment, posting, rate, expected', [
    (3010, 21201, 0.19, 401), (3010, 21201, 0.07, 0), (3010, 21201, None, 0), (3010, 21201, 0.16, 0), (3010, 21201, 0.0, 0),
    (13010, 22102, None, 490), (13010, 22102, 0.0, 490), (13010, 22102, 0.19, 0), (13010, 22102, 0.07, 0),
])
def test_the_key_of_the_payment_needs_the_rate_it_belongs_to(payment, posting, rate, expected):
    """401 heißt 19 % Vorsteuer, 490 keine Steuer: Trägt der Satz einen anderen Steuersatz, bekommt er den Schlüssel nicht – er bleibt bei der 0,
    und der Export meldet einen Steuersatz ohne Schlüssel, statt dem Steuerbüro einen falschen Satz zu nennen."""
    from db.wiso_fdb_import import _source_key
    from importers.wiso_fdb import WisoBooking
    assert _source_key(WisoBooking(key_absent=True, group='7', payment_tax_key=payment, posting_key=posting, tax_rate=rate)) == expected
