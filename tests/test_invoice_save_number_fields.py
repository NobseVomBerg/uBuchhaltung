# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Zahlenspalten beim Speichern einer Rechnung: Skonto-Tage, Skonto-Prozent und Bankverbindung.

``Invoices.SkontoDays`` (INTEGER), ``SkontoPercent`` (REAL) und ``BankAccountId`` (INTEGER) nehmen in SQLite jeden Wert, auch Text. Das Speichern über das Formular
(``handlers._invoice_fields``, auch der Weg der Demodaten) schreibt dort nur NULL oder eine Zahl:

* **Skonto:** „kein Skonto“ in der Form leer (nichts, ``''``, Text nur aus Leerraum) steht als NULL da, in beiden Spalten; ein gültiges Skonto als Zahlen (Tage ganzzahlig,
  Prozent als Kommazahl, nie als Text); eine 0 bleibt 0 (Tage ``integer``, Prozent ``real``). Geprüft wird wie immer (``test_invoice_skonto.py``) – die Prüfung ist
  dieselbe, nur das Gespeicherte ändert sich.
* **Bankverbindung:** nichts und ``''`` sind NULL; sonst gilt nur eine ID in der Form von ``handlers._json_positive_id`` (ganze Zahl oder Ziffern in Normalform), alles andere
  lehnt mit einem festen Satz ab, bevor etwas geschrieben oder eine Nummer vergeben ist. Zu einer ID ohne Konto sagt es wie immer der Fremdschlüssel
  (``test_invoice_save_errors.py``).
* **Ein Angebot** schreibt keine der drei Spalten.
* **Die Sperre** einer versendeten Rechnung behandelt gespeichertes ``''`` und eine Eingabe ohne Wert (und umgekehrt) als dasselbe; geschrieben wird dabei nichts: Der Altbestand
  ``''`` bleibt in einer gesperrten Rechnung stehen. Ein Entwurf, den die Maske unverändert speichert, bekommt NULL.

Alle Namen, Adressen und Nummern sind erfundene Testwerte.
"""
import contextlib
import json
import sqlite3

import pytest

import server.handlers as handlers
from db.invoice_lock import check_changes
from tests.invoice_world import (build_world, columns, finance, make_invoice, make_payload, run_sql, save, save_open,
                                 save_raw, snapshot)

BANK_MESSAGE = 'Bitte eine gültige Bankverbindung wählen.'
LOCKED = ['sent', 'overdue', 'partial_payment', 'partial', 'paid']


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    return build_world(tmp_db)


def typeofs(db, invoice_id):
    """Der Speichertyp (``typeof``) von Skonto-Tagen, Skonto-Prozent und Bankverbindung, direkt per SQL gelesen."""
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute('SELECT typeof(SkontoDays), typeof(SkontoPercent), typeof(BankAccountId) FROM Invoices WHERE ID = ?',
                           (invoice_id,)).fetchone()


def stored(db, invoice_id):
    """``(typeof, Wert)`` von Tagen, Prozent und Bankverbindung, wie sie in der Datenbank stehen."""
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute('SELECT typeof(SkontoDays), SkontoDays, typeof(SkontoPercent), SkontoPercent, typeof(BankAccountId), BankAccountId '
                           'FROM Invoices WHERE ID = ?', (invoice_id,)).fetchone()


def set_columns(db, invoice_id, value):
    """Die drei Spalten an der App vorbei auf ``value`` setzen (SQL-Konsole, zurückgespielte Sicherung)."""
    run_sql(db, 'UPDATE Invoices SET SkontoDays = ?, SkontoPercent = ?, BankAccountId = ? WHERE ID = ?', value, value, value, invoice_id)


# ── Skonto: leer ist NULL ─────────────────────────────────────────────────────

EMPTY = [None, '', '  ', ' \t\n ', '\u00a0']


@pytest.mark.parametrize('empty', EMPTY, ids=repr)
def test_an_empty_skonto_is_stored_as_null_in_both_columns(world, empty):
    answer = save(make_payload(world, discountDays=empty, discountPercentage=empty))

    assert answer['success'] is True
    assert typeofs(world.db, answer['invoice_id'])[:2] == ('null', 'null')


@pytest.mark.parametrize('first, second', [(None, ''), ('', '  '), ('  ', None)], ids=repr)
def test_every_empty_form_of_the_two_fields_may_differ(world, first, second):
    answer = save(make_payload(world, discountDays=first, discountPercentage=second))

    assert answer['success'] is True
    assert typeofs(world.db, answer['invoice_id'])[:2] == ('null', 'null')


# ── Skonto: eine 0 bleibt 0 ───────────────────────────────────────────────────

ZERO_BOTH = ('integer', 0, 'real', 0.0)


@pytest.mark.parametrize('percent, days, expected', [
    (0, 0, ZERO_BOTH), (0.0, 0.0, ZERO_BOTH), ('0', '0', ZERO_BOTH), (' 0 ', ' 0 ', ZERO_BOTH), ('\u00a00\u00a0', '\u00a00\u00a0', ZERO_BOTH),
    (0, None, ('null', None, 'real', 0.0)), (0, '', ('null', None, 'real', 0.0)),
    (None, 0, ('integer', 0, 'null', None)), ('', 0, ('integer', 0, 'null', None)),
], ids=repr)
def test_a_zero_stays_a_zero_and_nothing_next_to_it_becomes_text(world, percent, days, expected):
    answer = save(make_payload(world, discountPercentage=percent, discountDays=days))

    assert answer['success'] is True
    assert stored(world.db, answer['invoice_id'])[:4] == expected


# ── Skonto: gültig sind Zahlen ────────────────────────────────────────────────

@pytest.mark.parametrize('percent, days, expected', [
    (2, 7, (7, 2.0)), (2.5, 14, (14, 2.5)), (0.5, 1, (1, 0.5)), (99.99, 3, (3, 99.99)),
    ('2', '7', (7, 2.0)), (' 2.5 ', ' 14 ', (14, 2.5)), ('2.50', '07', (7, 2.5)), (2, 7.0, (7, 2.0)),
    ('\u00a02\u00a0', '\u00a07\u00a0', (7, 2.0)),        # Leerraum, den Python abschneidet, SQLite aber nicht: als Text bliebe es stehen
], ids=repr)
def test_a_valid_skonto_is_stored_as_numbers(world, percent, days, expected):
    answer = save(make_payload(world, discountPercentage=percent, discountDays=days))

    assert answer['success'] is True
    row = columns(world.db, answer['invoice_id'])
    assert typeofs(world.db, answer['invoice_id'])[:2] == ('integer', 'real')
    assert (row['SkontoDays'], row['SkontoPercent']) == expected


# ── Bankverbindung ────────────────────────────────────────────────────────────

@pytest.mark.parametrize('empty', [None, ''], ids=repr)
def test_no_bank_account_is_stored_as_null(world, empty):
    answer = save(make_payload(world, bankAccountId=empty))

    assert answer['success'] is True
    row = columns(world.db, answer['invoice_id'])
    assert typeofs(world.db, answer['invoice_id'])[2] == 'null'
    assert (row['BankName'], row['BankIBAN'], row['BankBIC']) == ('', '', '')


@pytest.mark.parametrize('as_text', [False, True], ids=['Zahl', 'Ziffern'])
def test_a_valid_bank_account_is_stored_as_its_id(world, as_text):
    answer = save(make_payload(world, bankAccountId=str(world.bank) if as_text else world.bank))

    assert answer['success'] is True
    row = columns(world.db, answer['invoice_id'])
    assert typeofs(world.db, answer['invoice_id'])[2] == 'integer'
    assert (row['BankAccountId'], row['BankIBAN']) == (world.bank, 'DE89370400440532013000')


# Text (auch nur Leerraum), Wahrheitswerte, Brüche, Listen, 0, negative und zu große Zahlen, Ziffern nicht in Normalform – nichts davon ist eine ID
BAD_BANKS = ['  ', ' \t', 'abc', '01', ' 1', '1 ', '+1', '1.0', '1e0', '\u0663', True, False, 0, -1, 1.0, 1.5, [], [1], {}, {'id': 1},
             10 ** 30, 2 ** 63, float('inf'), '9' * 30]


@pytest.mark.parametrize('bank', BAD_BANKS, ids=repr)
def test_a_bank_account_in_the_wrong_form_is_refused_and_nothing_is_written(world, bank):
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, bankAccountId=bank))

    assert json.loads(raw) == {'success': False, 'error': BANK_MESSAGE}
    assert raw.status == 400
    assert world.db.fetch_invoices() == []
    assert snapshot(world.db) == before                      # auch keine Rechnungsnummer verbraucht


def test_a_refused_bank_account_leaves_an_existing_draft_as_it_is(world):
    invoice_id = make_invoice(world, 'draft')
    before = snapshot(world.db)

    answer = save(make_payload(world, invoiceId=invoice_id, bankAccountId='abc', paymentTerms='Zahlbar sofort'))

    assert answer == {'success': False, 'error': BANK_MESSAGE}
    assert snapshot(world.db) == before


def test_a_refused_bank_account_of_a_sent_invoice_changes_nothing_either(world):
    invoice_id = make_invoice(world, 'sent')
    before = snapshot(world.db)

    answer = save(make_payload(world, invoiceId=invoice_id, documentVersion=1, bankAccountId=True, paymentTerms='Zahlbar sofort'))

    assert answer == {'success': False, 'error': BANK_MESSAGE}
    assert snapshot(world.db) == before


# ── Ein Angebot schreibt keine der drei Spalten ───────────────────────────────

def _quote_payload(world, **over):
    payload = {'quoteNumber': '26A100', 'quoteDate': '2026-06-07', 'customerId': world.cust, 'ownCompanyId': world.own, 'validUntil': '2026-07-07',
               'taxRate': 0.19, 'status': 'draft',
               'items': [{'position': 1, 'quantity': 1, 'unit': 'C62', 'description': 'Beratung', 'unitPrice': 100.0, 'taxRate': 19}]}
    payload.update(over)
    return payload


@pytest.mark.parametrize('values', [
    {'bankAccountId': 'WORLD', 'discountDays': 7, 'discountPercentage': 2},
    {'bankAccountId': 'abc', 'discountDays': '', 'discountPercentage': 'zwei'},
], ids=['gueltig', 'unbrauchbar'])
def test_a_quote_never_writes_the_three_columns(world, values):
    values = {key: world.bank if value == 'WORLD' else value for key, value in values.items()}

    created = json.loads(handlers.handle_quote_save(json.dumps(_quote_payload(world, **values)).encode()))
    assert created['success'] is True
    assert typeofs(world.db, created['quote_id']) == ('null', 'null', 'null')

    updated = json.loads(handlers.handle_quote_save(json.dumps(_quote_payload(world, quoteId=created['quote_id'], introText='neu', **values)).encode()))
    assert updated == {'success': True, 'quote_id': created['quote_id']}
    assert typeofs(world.db, created['quote_id']) == ('null', 'null', 'null')


# ── Die Sperre: gespeichertes '' und eine Eingabe ohne Wert sind dasselbe ──────

@pytest.mark.parametrize('stored_value, sent_value', [('', None), (None, ''), ('', ''), (None, None)], ids=repr)
def test_empty_text_and_nothing_are_the_same_for_the_lock(stored_value, sent_value):
    row = {'Status': 'sent', 'SkontoDays': stored_value, 'SkontoPercent': stored_value, 'BankAccountId': stored_value}

    assert check_changes(row, {'skonto_days': sent_value, 'skonto_percent': sent_value, 'bank_account_id': sent_value}) == []


@pytest.mark.parametrize('status', LOCKED)
def test_a_sent_invoice_with_old_empty_text_is_not_changed_by_a_form_without_values(world, status):
    """Altbestand: ``''`` in den drei Spalten. Die Maske schickt für „leer“ ``null`` – das ist keine Änderung, und es wird nichts geschrieben, auch nicht NULL."""
    invoice_id = make_invoice(world, status)
    set_columns(world.db, invoice_id, '')
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, discountDays=None, discountPercentage=None, bankAccountId=None))

    assert json.loads(raw) == {'success': True, 'invoice_id': invoice_id} and raw.status == 200
    assert snapshot(world.db) == before
    assert typeofs(world.db, invoice_id) == ('text', 'text', 'text')


@pytest.mark.parametrize('status', LOCKED)
def test_a_sent_invoice_without_values_is_not_changed_by_a_form_with_empty_text(world, status):
    invoice_id = make_invoice(world, status)
    set_columns(world.db, invoice_id, None)
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, discountDays='', discountPercentage='', bankAccountId=''))

    assert json.loads(raw) == {'success': True, 'invoice_id': invoice_id} and raw.status == 200
    assert snapshot(world.db) == before
    assert typeofs(world.db, invoice_id) == ('null', 'null', 'null')


@pytest.mark.parametrize('status', LOCKED)
def test_a_correction_of_a_sent_invoice_leaves_old_empty_text_where_it_is(world, status):
    """Die Maske schickt für eine versendete Rechnung nur die geänderten Felder: Eine Berichtigung des Zahlungshinweises schreibt die drei Spalten nicht um."""
    invoice_id = make_invoice(world, status)
    set_columns(world.db, invoice_id, '')
    locked_before = finance(world.db, invoice_id)

    assert save_open(world, invoice_id, paymentTerms='Zahlbar sofort') == {'success': True, 'invoice_id': invoice_id, 'documentVersion': 2}

    assert typeofs(world.db, invoice_id) == ('text', 'text', 'text')
    assert finance(world.db, invoice_id) == locked_before
    assert columns(world.db, invoice_id)['PaymentTerms'] == 'Zahlbar sofort'


@pytest.mark.parametrize('status', ['draft', 'finalized'])
def test_a_draft_with_old_empty_text_gets_null_when_the_form_saves_it_unchanged(world, status):
    """Ein Entwurf ist bearbeitbar: Die Maske schickt ``null`` für „leer“, und das schreibt NULL an die Stelle des ``''``."""
    invoice_id = make_invoice(world, status)
    set_columns(world.db, invoice_id, '')
    assert world.db.non_numeric_values() == [('Invoices', 'BankAccountId', 1, 1), ('Invoices', 'SkontoDays', 1, 1), ('Invoices', 'SkontoPercent', 1, 1)]

    answer = save(make_payload(world, invoiceId=invoice_id, discountDays=None, discountPercentage=None, bankAccountId=None))

    assert answer == {'success': True, 'invoice_id': invoice_id}
    assert typeofs(world.db, invoice_id) == ('null', 'null', 'null')
    assert world.db.non_numeric_values() == []


# ── Nach dem Speichern steht kein Text in einer Zahlenspalte ───────────────────

@pytest.mark.parametrize('percent, days, bank', [
    (None, None, None), ('', '', ''), ('  ', '  ', None), (0, 0, None), ('0', '', None), ('', 0, None),
    (2, 7, 'ID'), ('2', '7', 'Ziffern'), (' 2.5 ', ' 14 ', 'ID'), ('\u00a02\u00a0', '\u00a07\u00a0', 'ID'),
], ids=repr)
def test_a_form_save_leaves_no_text_in_a_number_column(world, percent, days, bank):
    banks = {None: None, '': '', 'ID': world.bank, 'Ziffern': str(world.bank)}

    answer = save(make_payload(world, discountPercentage=percent, discountDays=days, bankAccountId=banks[bank]))

    assert answer['success'] is True
    assert world.db.non_numeric_values() == []
