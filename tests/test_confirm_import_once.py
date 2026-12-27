# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Derselbe Kontoauszug, zugleich in zwei Fenstern bestätigt: Jede Bewegung entsteht einmal (``handlers.handle_confirm_import``).

* Je Beleg EINE Transaktion: Einordnen, Anlegen und Nachtragen der Texte sehen denselben Stand – wer gleichzeitig denselben Auszug bestätigt, wartet und findet danach
  lauter Duplikate. Scheitert ein Umsatz, entsteht keiner des Belegs; die Belege davor bleiben.
* Zwei Bestätigungen derselben Vorschau laufen nacheinander, und Verwerfen wartet auf einen laufenden Import: Die Datei der Vorschau verschwindet nie unter ihm.

Alle Namen, Beträge und IBANs sind erfundene Testwerte.
"""
import contextlib
import json
import threading

import pytest

import userctx
from db import Database
from importers.document_parser import pending_import_path
from server import handlers
from tests.test_confirm_import import IBAN_A, IBAN_B, _bank_bookings, _txn, db_two_accounts, pending_factory  # noqa: F401

GONE = 'Diese Vorschau gibt es nicht mehr – sie ist schon importiert oder verworfen.'
ROWS = 6


def statement(name='januar.xml', iban=IBAN_A, rows=ROWS, month='01'):
    return {'filename': name, 'bank_code': 'CAMT', 'iban': iban, 'document_date': f'2025-{month}-31',
            'transactions': [_txn(f'2025-{month}-{day:02d}', -10.0 - day, f'Umsatz {day}') for day in range(1, rows + 1)]}


def confirm(db, import_id, **form):
    status, body = handlers.handle_confirm_import(db, {'import_id': [import_id], **{name: [str(value)] for name, value in form.items()}})
    return status, json.loads(body)


def preview_path(import_id):
    return pending_import_path(userctx.user_data_dir(), import_id)


class Overlap:
    """Zwei Anfragen zugleich: Die erste hält beim dritten Umsatz an, bis die zweite unterwegs ist."""

    def __init__(self, monkeypatch):
        self.writing, self.go_on, self.answers = threading.Event(), threading.Event(), {}
        insert, seen = Database.insert_booking, []

        def slow(db, *args, **kwargs):
            seen.append(1)
            if len(seen) == 3:
                self.writing.set()
                assert self.go_on.wait(10)
            return insert(db, *args, **kwargs)
        monkeypatch.setattr(Database, 'insert_booking', slow)

    def run(self, first, second):
        user = userctx.get_user()

        def call(name, action):
            userctx.set_user(user)
            self.answers[name] = action()
        threads = [threading.Thread(target=call, args=pair) for pair in (('erste', first), ('zweite', second))]
        threads[0].start()
        assert self.writing.wait(10)
        threads[1].start()
        threads[1].join(0.3)
        assert threads[1].is_alive() and self.answers == {}, 'die zweite Anfrage hat nicht gewartet'
        self.go_on.set()
        for thread in threads:
            thread.join(20)
        return self.answers['erste'], self.answers['zweite']


# ── 1. Zugleich ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize('lock', [True, False], ids=['wie-im-Betrieb', 'nur-die-Transaktion'])
def test_one_statement_confirmed_in_two_windows_is_imported_once(db_two_accounts, pending_factory, monkeypatch, lock):
    """Zwei Vorschauen desselben Auszugs. Dass nichts doppelt entsteht, hängt an der Transaktion – auch ohne die Reihenfolge im Prozess."""
    if not lock:
        monkeypatch.setattr(handlers, '_IMPORT_LOCK', contextlib.nullcontext())
    ids = [pending_factory([statement()]) for _ in range(2)]

    (status, first), (second_status, second) = Overlap(monkeypatch).run(*[lambda import_id=import_id: confirm(db_two_accounts, import_id) for import_id in ids])

    assert (status, second_status) == (200, 200) and len(_bank_bookings(db_two_accounts)) == ROWS
    assert [(answer['results'][0]['inserted'], answer['results'][0]['skipped']) for answer in (first, second)] == [(ROWS, 0), (0, ROWS)]


def test_one_preview_confirmed_twice_is_imported_once_and_the_second_answer_says_so(db_two_accounts, pending_factory, monkeypatch):
    import_id = pending_factory([statement()])
    call = lambda: confirm(db_two_accounts, import_id)

    (status, first), second = Overlap(monkeypatch).run(call, call)

    assert status == 200 and first['results'][0]['inserted'] == ROWS and first['all_done'] is True
    assert second == (404, {'ok': False, 'error': GONE}) and len(_bank_bookings(db_two_accounts)) == ROWS


def test_two_windows_import_the_files_of_one_preview_one_by_one(db_two_accounts, pending_factory, monkeypatch):
    """Fenster 1 übernimmt den ersten Beleg, Fenster 2 den zweiten: Danach ist die Vorschau erledigt – keines schreibt den Stand des anderen zurück."""
    import_id = pending_factory([statement(), statement('februar.xml', month='02')])

    (_, first), (_, second) = Overlap(monkeypatch).run(*[lambda index=index: confirm(db_two_accounts, import_id, file_index=index) for index in (0, 1)])

    assert (first['all_done'], second['all_done']) == (False, True) and preview_path(import_id) is None
    assert len(_bank_bookings(db_two_accounts)) == 2 * ROWS


def test_discarding_waits_for_a_running_import(db_two_accounts, pending_factory, monkeypatch):
    import_id = pending_factory([statement(), statement('februar.xml', month='02')])
    discard = lambda: handlers.handle_import_discard(db_two_accounts, json.dumps({'importId': import_id}).encode())

    (status, first), second = Overlap(monkeypatch).run(lambda: confirm(db_two_accounts, import_id, file_index=0), discard)

    assert status == 200 and first['results'][0]['inserted'] == ROWS and second[0] == 200
    assert preview_path(import_id) is None                          # der Import schreibt sie nicht nach dem Verwerfen wieder hin


# ── 2. Ganz oder gar nicht ───────────────────────────────────────────────────

def test_a_failing_row_takes_its_whole_file_back(db_two_accounts, pending_factory, monkeypatch, capsys):
    import_id = pending_factory([statement('b.xml', IBAN_B), statement()])
    insert = Database.insert_booking
    logged = []

    def fail(db, *args, **kwargs):
        if kwargs['text'] == 'Umsatz 4' and kwargs['log_description'].startswith('CAMT') and kwargs['account_id'] == account:
            raise OSError('Platte voll')
        return insert(db, *args, **kwargs)
    account = next(line[0] for line in db_two_accounts.fetch_accounts() if line[1] == 'Konto A')
    monkeypatch.setattr(Database, 'insert_booking', fail)
    monkeypatch.setattr(Database, '_log_sql', lambda db, sql, params, description: logged.append(description))

    status, answer = confirm(db_two_accounts, import_id)

    assert status == 500 and 'Platte' not in answer['error'] and 'Platte voll' in capsys.readouterr().err
    assert [line[0] for line in _bank_bookings(db_two_accounts)] == [account + 1] * ROWS                    # der erste Beleg steht, vom zweiten nichts
    assert len(logged) == ROWS                                                                             # im Protokoll steht nur, was gespeichert ist

    monkeypatch.setattr(Database, 'insert_booking', insert)
    status, answer = confirm(db_two_accounts, import_id)                                                   # die Vorschau ist noch da
    assert status == 200 and [(line['inserted'], line['skipped']) for line in answer['results']] == [(0, ROWS), (ROWS, 0)]
    assert len(_bank_bookings(db_two_accounts)) == 2 * ROWS


def test_a_longer_text_is_added_in_the_same_transaction(db_two_accounts, pending_factory, monkeypatch):
    """Das Nachtragen eines abgeschnittenen Verwendungszwecks gehört dazu: Scheitert es, ist auch der neue Umsatz nicht da."""
    short = {**statement(rows=1), 'transactions': [_txn('2025-01-01', -11.0, 'Umsatz')]}
    assert confirm(db_two_accounts, pending_factory([short]))[0] == 200
    longer = statement(rows=2)
    update = Database.update_booking_text
    monkeypatch.setattr(Database, 'update_booking_text', lambda *args, **kwargs: 1 / 0)
    assert confirm(db_two_accounts, pending_factory([longer]))[0] == 500
    assert [line[2] for line in _bank_bookings(db_two_accounts)] == ['Umsatz']

    monkeypatch.setattr(Database, 'update_booking_text', update)
    status, answer = confirm(db_two_accounts, pending_factory([longer]))
    assert status == 200 and answer['results'][0]['text_updated'] == 1 and answer['results'][0]['inserted'] == 1
    assert [line[2] for line in _bank_bookings(db_two_accounts)] == ['Umsatz 1', 'Umsatz 2']


def test_nobody_else_writes_between_the_check_and_the_import(db_two_accounts, pending_factory, monkeypatch):
    """Eine von Hand angelegte Bewegung über denselben Betrag am selben Tag: Entweder der Import kennt sie schon, oder sie wartet, bis er fertig ist."""
    account = next(line[0] for line in db_two_accounts.fetch_accounts() if line[1] == 'Konto A')
    import_id = pending_factory([statement()])
    by_hand = lambda: Database.insert_booking.__wrapped__ if False else db_two_accounts.insert_booking(
        date_booking='2025-02-01', amount=-1, account_id=account, booking_type='bank', text='von Hand')

    (status, first), booking_id = Overlap(monkeypatch).run(lambda: confirm(db_two_accounts, import_id), by_hand)

    assert status == 200 and first['results'][0]['inserted'] == ROWS
    ids = [line[0] for line in db_two_accounts._get_connection().execute("SELECT ID FROM Bookings WHERE BookingType = 'bank' ORDER BY ID")]
    assert ids[-1] == booking_id and len(ids) == ROWS + 1                                                  # sie kam nach dem ganzen Beleg
