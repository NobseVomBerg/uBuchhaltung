# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Schlüssel und Text aus der Zahlung beim Import einer WISO-Datenbank (``docs/regeln/import.md``, „Schlüssel aus der Zahlung“ und „Stapeltext“).

Trägt die Zahlung eines Satzes (``MOV_PAYMENTS``: ``TAXKEYNO``, ``NOTES``) einen Steuerschlüssel und ist am Satz kein BU-Schlüssel gespeichert, schreibt
die Quelle für die gemessenen Paare (13010/22102 → 490, 3010/21201 → 401, jeweils nur beim passenden Steuersatz) einen Schlüssel in den Stapel und
bei denselben Buchungsschlüsseln die Notiz der Zahlung als Text. Geprüft wird der Leser, der Import (``Bookings.DatevKey``), der zweite Lauf und der
Stapel des Exports. Alle Namen, Texte und Beträge sind erfunden.
"""
import csv as _csv
import sqlite3
from contextlib import closing

import pytest

import server.handlers as handlers
import userctx
from importers.wiso_fdb import WisoDatabase
from tests.datev_helpers import confirmed_export
from tests.entry_form_helpers import bank_account, execute, query, wiso_database, wiso_row
from tests.wiso_bank_helpers import T_PAYMENTS, bank_tables

PAYMENT = 1                              # die Zahlung, auf die die Sätze zeigen


@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Quellen-Bank', 1800)
    return tmp_db


@pytest.fixture
def handler_db(db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: db)
    userctx.set_user('anna')
    return db


def _source(tmp_path, rows, payments=((PAYMENT, None, 13010, 'Gebühr\r\n'),), name='db.fdb', **bank):
    """Eine WISO-Datenbank mit den Spalten ``DATEVVATKEY``, ``PAYMENTID`` und ``POSTINGKEYNO`` und den Zahlungen ``payments``
    (``(Zahlung, Umsatz, TAXKEYNO, NOTES)``; ohne Umsatz, es gibt keine Kontoumsätze)."""
    return wiso_database(tmp_path / name, rows, key_column=True, posting_key=True, bank=bank_tables(payments=payments, **bank))


def _booking_row(ref, posting=22102, payment=PAYMENT, rate=None, text=None, **extra):
    """Ein Satz einer Ausgabe (SKR03 4980 an 1200) mit Zahlung und Buchungsschlüssel; ``rate``: Steuersatz in Prozent oder ``None`` für keine Steuer."""
    fields = dict(extra)
    if payment is not None:
        fields['PAYMENTID'] = payment
    if posting is not None:
        fields['POSTINGKEYNO'] = posting
    if rate is None:
        return wiso_row(4980, 1200, 10.0, ref, text=text, **fields)
    return wiso_row(4980, 1200, 119.0, ref, text=text, AMOUNTNET=round(119.0 / (1 + rate / 100), 2), TAXRATE=rate, **fields)


def _read(path):
    with WisoDatabase(str(path)) as wiso:
        return wiso.bookings()


def _import(db, path):
    result = db.import_wiso_fdb(path, with_assets=False, with_invoices=False)
    assert result['errors'] == [] and result['blocker'] == [], result
    return result


def _keys(db):
    return dict(query(db, "SELECT DocumentNumber, DatevKey FROM Bookings WHERE BookingType = 'entry'"))


def _dump(db):
    with closing(sqlite3.connect(db.db_name)) as conn:
        return list(conn.iterdump())


def _stack(db):
    """``{Belegfeld 1: Felder der Zeile}`` des Stapels für 2026 und der Stapel selbst (mit seinem Hinweis)."""
    result = confirmed_export(db, '2026-01-01', '2026-12-31')
    assert isinstance(result[0], bytes), result
    lines = [line for line in result[0].decode('cp1252').split('\r\n') if line][2:]
    fields = [next(_csv.reader([line], delimiter=';', quotechar='"')) for line in lines]
    return {f[10]: f for f in fields}, result[0]


# ── Der Leser: Steuerschlüssel und Buchungsschlüssel ─────────────────────────

def test_the_reader_takes_the_keys_of_the_payment_and_of_the_booking(tmp_path):
    rows = [_booking_row('R-1')]
    (booking,) = _read(_source(tmp_path, rows))
    assert (booking.payment_tax_key, booking.posting_key, booking.key_absent) == (13010, 22102, True)


def test_a_booking_with_a_stored_key_is_not_absent(tmp_path):
    (booking,) = _read(_source(tmp_path, [_booking_row('R-2', DATEVVATKEY=402)]))
    assert (booking.datev_key, booking.key_absent, booking.payment_tax_key) == (402, False, 13010)


@pytest.mark.parametrize('payments, payment', [
    ([(PAYMENT, None, 13010, 'x')], None),                      # der Satz nennt keine Zahlung
    ([(PAYMENT, None, None, 'x')], PAYMENT),                    # die Zahlung nennt keinen Steuerschlüssel
    ([(PAYMENT, None, 13010, 'x')], 99),                        # die Zahlung ist unbekannt
], ids=['ohne-Zahlung', 'ohne-Steuerschluessel', 'unbekannte-Zahlung'])
def test_without_a_payment_with_a_key_the_booking_has_no_payment_key(tmp_path, payments, payment):
    (booking,) = _read(_source(tmp_path, [_booking_row('R-3', payment=payment)], payments=payments))
    assert booking.payment_tax_key is None and booking.posting_key == 22102


@pytest.mark.parametrize('bank', [dict(drop={T_PAYMENTS: ['TAXKEYNO']}), dict(skip=[T_PAYMENTS])], ids=['Spalte-fehlt', 'Tabelle-fehlt'])
def test_without_the_column_or_the_table_no_booking_has_a_payment_key_and_the_import_runs(db, tmp_path, bank):
    rows = [_booking_row('R-4'), _booking_row('R-5', posting=21201, rate=19.0)]
    path = _source(tmp_path, rows, **bank)
    assert [b.payment_tax_key for b in _read(path)] == [None, None]
    result = _import(db, path)
    assert result['imported'] == 2 and _keys(db) == {'R-4': 0, 'R-5': 0}         # ohne Zahlungsschlüssel bleibt es bei der 0


# ── Der Leser: der Stapeltext ────────────────────────────────────────────────

@pytest.mark.parametrize('payments, extra, expected', [
    ([(PAYMENT, None, 13010, 'Gebühr\r\n')], dict(posting=22102), 'Gebühr '),                       # 22102 mit Steuerschlüssel an der Zahlung
    ([(PAYMENT, None, None, 'Gebühr\r\n')], dict(posting=22102), 'Gebühr '),                        # … und ohne
    ([(PAYMENT, None, 3010, 'Gebühr\r\n')], dict(posting=21201), 'Gebühr '),                        # das Paar 3010/21201
    ([(PAYMENT, None, 13010, 'Zahlung für März')], dict(posting=22102, text='Kontoführung'), 'Zahlung für März'),   # der Text des Satzes ist ein anderer
    ([(PAYMENT, None, 13010, 'Gebühr\r\n')], dict(posting=22102, DATEVVATKEY=402), 'Gebühr'),       # gespeicherter Schlüssel: der Text des Satzes
    ([(PAYMENT, None, 13010, 'Gebühr\r\n')], dict(posting=11201), 'Gebühr'),                        # anderer Buchungsschlüssel
    ([(PAYMENT, None, 13010, 'Gebühr\r\n')], dict(posting=22102, payment=None), 'Gebühr'),          # ohne Zahlung
    ([(PAYMENT, None, 13010, '')], dict(posting=22102), 'Gebühr'),                                  # leere Notiz
    ([(PAYMENT, None, 13010, ' \r\n ')], dict(posting=22102), 'Gebühr'),                            # Notiz nur aus Leerraum
], ids=['22102-mit-Schluessel', '22102-ohne-Schluessel', '3010-21201', 'anderer-Text', 'gespeicherter-Schluessel', 'anderer-Buchungsschluessel',
        'ohne-Zahlung', 'leere-Notiz', 'Notiz-Leerraum'])
def test_the_stack_text_is_the_note_of_the_payment_only_for_a_booking_without_a_stored_key_and_with_a_matching_posting_key(tmp_path, payments, extra, expected):
    extra = dict(extra)
    text = extra.pop('text', 'Gebühr')
    posting = extra.pop('posting')
    (booking,) = _read(_source(tmp_path, [_booking_row('R-6', posting=posting, text=text, **extra)], payments=payments))
    assert booking.stack_text == expected


# ── Der Import: BU-Schlüssel aus der Zahlung ─────────────────────────────────

@pytest.mark.parametrize('taxkey, posting, rate, stored, expected', [
    (13010, 22102, None, None, 490),                    # ohne Vorsteuerabzug, Ausgabe ohne Steuer
    (3010, 21201, 19.0, None, 401),                     # Vorsteuer, Ausgabe mit 19 %
    (3010, 21201, 7.0, None, 0), (3010, 21201, None, None, 0),            # derselbe Schlüssel mit dem falschen Steuersatz
    (13010, 22102, 19.0, None, 0),
    (13010, 21201, None, None, 0), (2010, 11201, None, None, 0),          # ein anderes Paar
    (3010, 21201, 19.0, 402, 402),                      # ein gespeicherter Schlüssel gilt
], ids=['490', '401', '401-mit-7-Prozent', '401-ohne-Steuer', '490-mit-19-Prozent', 'Paar-13010-21201', 'Paar-2010-11201', 'gespeichert'])
def test_the_import_writes_the_key_of_the_payment_only_for_the_measured_pair_and_its_rate(db, tmp_path, taxkey, posting, rate, stored, expected):
    extra = {'DATEVVATKEY': stored} if stored is not None else {}
    path = _source(tmp_path, [_booking_row('K-1', posting=posting, rate=rate, **extra)], payments=[(PAYMENT, None, taxkey, 'Gebühr')])
    _import(db, path)
    assert _keys(db) == {'K-1': expected}


def test_the_stack_names_the_key_490_without_a_tax_column_and_without_a_hint(handler_db, tmp_path):
    _import(handler_db, _source(tmp_path, [_booking_row('K-2')]))
    rows, stack = _stack(handler_db)
    fields = rows['K-2']
    assert (fields[8], fields[40]) == ('490', '')                       # BU-Schlüssel 490, keine Steuerspalte
    assert stack.hint == '' and 'Steuersatz ohne BU-Schlüssel' not in stack.hint


def test_the_stack_names_the_key_401_for_the_payment_with_19_percent(handler_db, tmp_path):
    _import(handler_db, _source(tmp_path, [_booking_row('K-3', posting=21201, rate=19.0)], payments=[(PAYMENT, None, 3010, 'Gebühr')]))
    rows, stack = _stack(handler_db)
    assert rows['K-3'][8] == '401' and stack.hint == ''


def test_the_stack_with_a_wrong_rate_names_no_key_and_the_hint_comes(handler_db, tmp_path):
    """3010/21201 mit 7 %: Der Schlüssel 401 gehört zu 19 %, der Satz bleibt ohne Schlüssel, und der Export meldet den Steuersatz ohne Schlüssel."""
    _import(handler_db, _source(tmp_path, [_booking_row('K-4', posting=21201, rate=7.0)], payments=[(PAYMENT, None, 3010, 'Gebühr')]))
    assert _keys(handler_db) == {'K-4': 0}
    rows, stack = _stack(handler_db)
    assert rows['K-4'][8] != '401' and 'Steuersatz ohne BU-Schlüssel' in stack.hint


# ── Der zweite Lauf ──────────────────────────────────────────────────────────

def test_a_second_run_replaces_the_zero_by_the_key_and_a_third_one_changes_nothing(db, tmp_path):
    rows = [_booking_row('Z-1')]
    _import(db, _source(tmp_path, rows, payments=[(PAYMENT, None, None, 'Gebühr')], name='first.fdb'))
    assert _keys(db) == {'Z-1': 0}                                      # die Zahlung nennt noch keinen Steuerschlüssel

    second = _source(tmp_path, rows, payments=[(PAYMENT, None, 13010, 'Gebühr')], name='second.fdb')
    result = _import(db, second)
    assert _keys(db) == {'Z-1': 490} and result['datev_keys_filled'] == 1 and result['imported'] == 0

    before = _dump(db)
    third = _import(db, second)
    assert third['datev_keys_filled'] == 0 and third['datev_no_key_marked'] == 0 and third['imported'] == 0
    assert _keys(db) == {'Z-1': 490}
    assert _dump(db) == before


# ── Der Stapel: Text ─────────────────────────────────────────────────────────

def test_the_stack_writes_the_text_of_the_payment_with_its_trailing_blank_and_follows_a_changed_text(handler_db, tmp_path):
    _import(handler_db, _source(tmp_path, [_booking_row('T-1', text='Gebühr')]))
    assert _stack(handler_db)[0]['T-1'][13] == 'Gebühr '                # der Text der Zahlung samt Leerzeichen am Ende

    execute(handler_db, "UPDATE Bookings SET Text = 'Gebühr neu' WHERE DocumentNumber = 'T-1'")
    assert _stack(handler_db)[0]['T-1'][13] == 'Gebühr neu'              # jemand hat den Text geändert: Der geänderte steht im Stapel


def test_the_stack_text_rule_in_the_stack(handler_db, tmp_path):
    """Semikolon als Doppelpunkt, jeder Zeilenwechsel ein Leerzeichen, zwei Leerzeichen bleiben zwei."""
    row = wiso_row(4980, 1200, 10.0, 'T-2', text='Miete; Januar \r\nzweite Zeile')
    _import(handler_db, wiso_database(tmp_path / 'plain.fdb', [row]))
    assert _stack(handler_db)[0]['T-2'][13] == 'Miete: Januar  zweite Zeile'
