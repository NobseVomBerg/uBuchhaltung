# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Eine Bankzeile ohne Editor und ihr automatischer Satz werden in EINER Transaktion gespeichert: ganz oder gar nicht.

Die Maske einer Bankbewegung ohne Buchungssatz-Editor schrieb erst die Bankzeile (``Database.save_bank_with_rows``) und danach, in eigenen
Schritten auf eigener Verbindung, ihren automatischen Satz: den einen Spiegel (``AutoMirror``) angleichen (``sync_entry_child``) oder bei
einer Bankzeile ohne Satz ein Kind anlegen – bei einer neuen Bankbewegung ebenso. Scheiterte der zweite Schritt, blieb die Bankzeile
geändert zurück, und ihr Eintrag stand schon im Replay-Log. Jetzt gibt der Handler die Werte des Satzes als ``mirror`` an
``save_bank_with_rows``: Bankzeile, Satz und die Prüfung der zugeordneten Zahlung laufen in einer Transaktion, das Replay-Log folgt erst
nach dem Commit, und jeder Fehler und jede Ablehnung (``BankChangeRefused``) nimmt alles zurück.

Ein SQLite-Trigger im Test lässt genau den Satz scheitern (nie die Bankzeile): Die Bankzeile ist dann schon geschrieben, und das Angleichen
oder Anlegen des Satzes bricht ab. Jeder dieser Tests hat eine Gegenprobe – dieselbe Maske ohne den Auslöser speichert beides –, damit er
nicht aus einem anderen Grund besteht. Die Entscheidung, WAS mit dem Satz geschieht, steht in ``save_bank_with_rows`` (``_mirror_step``)
und ist dieselbe wie vorher im Handler: ein AutoMirror-Satz wird angeglichen, ohne Kind entsteht eines, alles andere bleibt. Alle Namen und
Werte sind erfunden.
"""
import os
import re
import sqlite3
from decimal import Decimal

import pytest

import userctx
from db import Database
from server.handlers import handle_add_transaction
from tests.document_helpers import state
from tests.entry_form_helpers import bank_account, coa, execute, query
from tests.entry_form_roundtrip import snapshot
from tests.shortcuts import link_payment

STATE_TABLES = ('Bookings', 'InvoicePayments', 'Invoices')
# der feste Satz, den ``handle_add_transaction`` bei einem unerwarteten Fehler zurückgibt
FIXED_ERROR = 'Die Buchung konnte nicht gespeichert werden. Einzelheiten stehen im Server-Log.'
PAYMENT_TEXT = ('Dieser Bankbewegung ist eine Rechnungszahlung zugeordnet (Rechnung {numbers}). '
                'Bitte zuerst die Zuordnung an der Rechnung entfernen, dann {changes} ändern.')
OK = (303, '/transactions')

# Die Werte der Maske von ``_post`` – so steht der Satz danach in der Datenbank (Beträge in Minor Units)
MASK_VALUES = {'DateBooking': '2026-08-05', 'DateTax': '2026-08-04', 'RecipientClient': 'Neuer Lieferant', 'Amount': -2380000,
               'Currency': 'EUR', 'TaxRate': 0.19, 'TaxAmount': -380000, 'Text': 'Neuer Verwendungszweck',
               'DocumentNumber': 'ER-NEU'}


@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Satz-Bank', 1800)
    return tmp_db


@pytest.fixture
def logged(monkeypatch):
    """Die Beschreibungen der Einträge, die ins Replay-Log gehen (``Database._log_sql``), in ihrer Reihenfolge."""
    entries = []
    monkeypatch.setattr(Database, '_log_sql', lambda self, sql, params, description: entries.append(description))
    return entries


def _giro(db):
    return next(a[0] for a in db.fetch_accounts() if a[1] == 'Satz-Bank')


def _bank(db, amount='-119.00'):
    """Eine Bankbewegung auf dem Girokonto, noch ohne Satz."""
    return db.insert_booking('2026-08-01', Decimal(amount), account_id=_giro(db), booking_type='bank',
                             recipient_client='Bank-Empfänger', text='Alter Verwendungszweck')


def _child(db, bank, auto_mirror, amount='-119.00', coa_number=6815, **over):
    """Ein Satz unter der Bankbewegung (6815 an die Bank), von Hand gesetzt: ``auto_mirror`` bestimmt, ob die App ihn als Spiegel angelegt hat."""
    values = dict(coa_id=coa(db, coa_number), counter_coa_id=coa(db, 1800), booking_type='entry', parent_booking_id=bank,
                  auto_mirror=auto_mirror, recipient_client='Alter Lieferant', text='Alter Satz', document_number='ER-ALT',
                  date_tax='2026-07-31', tax_rate=0.07, tax_amount=Decimal('-7.79'))
    values.update(over)
    return db.insert_booking('2026-08-01', Decimal(amount), **values)


def _post(db, bank=0, coa_number=6850, **over):
    """Die Maske einer Bankbewegung OHNE Buchungssatz-Editor (kein ``split_*``) mit neuen Werten; ``bank`` 0 heißt: eine neue Bewegung.
    ``over`` überschreibt ein Feld (``text='BOOM'`` löst den Auslöser aus)."""
    post = {'transaction_id': [str(bank)], 'date': ['2026-08-05'], 'date_tax': ['2026-08-04'], 'amount': ['-238.00'],
            'account': [str(_giro(db))], 'currency': ['EUR'], 'recipient': ['Neuer Lieferant'],
            'text': ['Neuer Verwendungszweck'], 'document_nr': ['ER-NEU'], 'tax_rate': ['19'], 'tax_amount': ['-38.00'],
            'coa_id': [str(coa(db, coa_number)) if coa_number else '']}
    post.update({name: [str(value)] for name, value in over.items()})
    return post


def _trap(db, event):
    """Der Auslöser: Jedes ``INSERT`` bzw. ``UPDATE`` einer Buchung vom Typ ``entry`` mit dem Text ``BOOM`` scheitert – die Bankzeile
    (Typ ``bank``) nie, sie ist also schon geschrieben, wenn der Satz scheitert."""
    execute(db, f"CREATE TRIGGER boom BEFORE {event} ON Bookings WHEN NEW.BookingType = 'entry' AND NEW.Text = 'BOOM' "
                "BEGIN SELECT RAISE(ABORT, 'boom'); END")


def _everything(db):
    return state(db, *STATE_TABLES)


def _replay_log():
    """Das Replay-Log dieses Tests, wie die App es schreibt: ``(Beschreibungen aus sql_operations.log, Befehle aus sql_operations.sql)``,
    je in der Reihenfolge der Einträge."""
    def read(name):
        path = os.path.join(userctx.user_data_dir(), name)
        if not os.path.exists(path):
            return ''
        with open(path, encoding='utf-8') as handle:
            return handle.read()
    return re.findall(r'^Description: (.*)$', read('sql_operations.log'), re.MULTILINE), read('sql_operations.sql').splitlines()


def _new_in_log(before, after):
    """Was seit ``before`` im Replay-Log dazugekommen ist: ``(Beschreibungen, Befehle)``."""
    return after[0][len(before[0]):], after[1][len(before[1]):]


def _invoice(db):
    return db.insert_invoice({
        'invoice_number': 'RE-SATZ', 'invoice_date': '2026-01-01', 'payment_due_date': '2099-12-31',
        'seller_name': 'Vera Verkäufer', 'seller_company': 'Verkäufer GmbH',
        'buyer_name': 'Kim Käufer', 'buyer_company': 'Käufer AG', 'tax_rate': 0.19,
        'sum_net': 100.00, 'tax_amount': 19.00, 'sum_gross': 119.00, 'amount_due': 119.00,
        'status': 'sent'})


def _columns(rows, booking_id, names):
    """Die Spalten ``names`` der Buchung aus einem Schnappschuss (``snapshot``)."""
    return {name: rows[booking_id][name] for name in names}


# ── ein Fehler beim automatischen Satz: auch die Bankzeile geht zurück ───────────────────────────────

def test_a_failing_sync_of_the_mirror_rolls_back_the_bank_row_and_the_log(db):
    bank = _bank(db)
    mirror = _child(db, bank, auto_mirror=True)
    _trap(db, 'UPDATE')
    before, log = _everything(db), _replay_log()

    status, text = handle_add_transaction(db, _post(db, bank, text='BOOM'))

    assert (status, text) == (500, FIXED_ERROR) and 'boom' not in text
    assert _everything(db) == before                    # die Bankzeile hat jeden alten Wert, der Spiegel auch
    assert _replay_log() == log                         # und nichts davon steht im Replay-Log
    # Gegenprobe: dieselbe Maske ohne den Auslöser speichert beides
    assert handle_add_transaction(db, _post(db, bank)) == OK
    assert query(db, 'SELECT ID, Text FROM Bookings ORDER BY ID') == [(bank, 'Neuer Verwendungszweck'),
                                                                      (mirror, 'Neuer Verwendungszweck')]


def test_a_failing_new_child_of_an_existing_bank_row_rolls_back_the_bank_row_and_the_log(db):
    bank = _bank(db)
    _trap(db, 'INSERT')
    before, log = _everything(db), _replay_log()

    status, text = handle_add_transaction(db, _post(db, bank, text='BOOM'))

    assert (status, text) == (500, FIXED_ERROR) and 'boom' not in text
    assert _everything(db) == before                    # die Bankzeile mit jedem alten Wert, und kein Kind
    assert _replay_log() == log
    # Gegenprobe
    assert handle_add_transaction(db, _post(db, bank)) == OK
    assert query(db, 'SELECT AutoMirror FROM Bookings WHERE ParentBooking_ID = ?', (bank,)) == [(1,)]


def test_a_failing_child_of_a_new_bank_movement_creates_no_bank_row(db):
    _trap(db, 'INSERT')
    before, log = _everything(db), _replay_log()

    status, text = handle_add_transaction(db, _post(db, 0, text='BOOM'))

    assert (status, text) == (500, FIXED_ERROR) and 'boom' not in text
    assert _everything(db) == before                    # keine Bankbewegung, auch nicht ohne Satz
    assert query(db, 'SELECT COUNT(*) FROM Bookings') == [(0,)]
    assert _replay_log() == log
    # Gegenprobe
    assert handle_add_transaction(db, _post(db, 0)) == OK
    assert query(db, 'SELECT BookingType, AutoMirror FROM Bookings ORDER BY ID') == [('bank', 0), ('entry', 1)]


def test_a_refusal_for_an_assigned_payment_rolls_back_the_mirror_with_the_bank_row(db):
    """Die Prüfung der zugeordneten Zahlung läuft nach dem Satz, in derselben Transaktion: Lehnt sie ab, ist der angeglichene Satz so
    wenig geschrieben wie die Bankzeile."""
    invoice = _invoice(db)
    bank = _bank(db, '119.00')
    mirror = _child(db, bank, auto_mirror=True, amount='119.00', coa_number=4400)
    link_payment(db, invoice, bank, 119.0)
    before, log = _everything(db), _replay_log()

    status, text = handle_add_transaction(db, _post(db, bank, coa_number=4300, amount='120.00', tax_amount='19.16', date='2026-08-01'))

    assert (status, text) == (400, PAYMENT_TEXT.format(numbers='RE-SATZ', changes='den Betrag'))
    assert _everything(db) == before                    # Bankzeile UND Spiegel: jeder alte Wert
    assert _replay_log() == log
    # Gegenprobe: bleiben Betrag, Bankkonto und Datum, wie sie sind, speichert dieselbe Maske – und gleicht den Spiegel an
    assert handle_add_transaction(db, _post(db, bank, coa_number=4300, amount='119.00', tax_amount='19.00', date='2026-08-01')) == OK
    assert query(db, 'SELECT COA_ID, Text FROM Bookings WHERE ID = ?', (mirror,)) == [(coa(db, 4300), 'Neuer Verwendungszweck')]


# ── was mit dem automatischen Satz geschieht, ist unverändert ────────────────────────────────────────

def test_the_one_automirror_child_is_aligned_with_the_mask_but_keeps_its_contact(db):
    old_contact, new_contact = db.insert_contact(display_name='Alter Kunde'), db.insert_contact(display_name='Neuer Kunde')
    bank = _bank(db)
    mirror = _child(db, bank, auto_mirror=True, contact_id=old_contact)
    before = snapshot(db)

    assert handle_add_transaction(db, _post(db, bank, contact_id=new_contact)) == OK

    after = snapshot(db)
    assert set(after) == set(before)                    # kein weiteres Kind
    assert _columns(after, mirror, MASK_VALUES) == MASK_VALUES                  # Datum, Text, Beleg-Nr., Betrag, Steuer
    assert _columns(after, mirror, ('COA_ID', 'CounterCOA_ID', 'EntryForm')) == {
        'COA_ID': coa(db, 6850), 'CounterCOA_ID': coa(db, 1800), 'EntryForm': 'purpose_first'}      # das Konto
    assert _columns(after, mirror, ('Contact_ID', 'AutoMirror', 'ParentBooking_ID', 'BookingType', 'Account_ID')) == {
        'Contact_ID': old_contact, 'AutoMirror': 1, 'ParentBooking_ID': bank, 'BookingType': 'entry', 'Account_ID': None}
    assert _columns(after, bank, MASK_VALUES) == MASK_VALUES                    # und die Bankzeile hat die Werte der Maske
    assert after[bank]['Contact_ID'] == new_contact


def test_a_bank_row_without_a_child_gets_exactly_one_automirror_child(db):
    contact = db.insert_contact(display_name='Neuer Kunde')
    bank = _bank(db)

    assert handle_add_transaction(db, _post(db, bank, contact_id=contact)) == OK

    after = snapshot(db)
    (child,) = [row for row in after.values() if row['ParentBooking_ID'] == bank]
    assert {name: child[name] for name in MASK_VALUES} == MASK_VALUES
    assert {name: child[name] for name in ('COA_ID', 'CounterCOA_ID', 'EntryForm', 'Contact_ID', 'AutoMirror', 'BookingType', 'Account_ID')} == {
        'COA_ID': coa(db, 6850), 'CounterCOA_ID': coa(db, 1800), 'EntryForm': 'purpose_first', 'Contact_ID': contact,
        'AutoMirror': 1, 'BookingType': 'entry', 'Account_ID': None}
    # das nächste Speichern gleicht diesen einen Satz an und legt keinen zweiten an
    assert handle_add_transaction(db, _post(db, bank, coa_number=6815)) == OK
    assert query(db, 'SELECT COA_ID, AutoMirror FROM Bookings WHERE ParentBooking_ID = ?', (bank,)) == [(coa(db, 6815), 1)]


def test_a_bank_row_without_a_child_gets_none_when_the_mask_sets_no_account(db):
    bank = _bank(db)

    assert handle_add_transaction(db, _post(db, bank, coa_number=None)) == OK

    assert query(db, 'SELECT COUNT(*) FROM Bookings WHERE ParentBooking_ID = ?', (bank,)) == [(0,)]
    assert query(db, 'SELECT Text FROM Bookings WHERE ID = ?', (bank,)) == [('Neuer Verwendungszweck',)]    # die Bankzeile ist gespeichert


def test_two_children_are_a_split_of_the_user_and_stay_untouched(db):
    bank = _bank(db)
    first = _child(db, bank, auto_mirror=True, amount='-100.00', text='Teil A')
    second = _child(db, bank, auto_mirror=True, amount='-19.00', coa_number=6850, text='Teil B')
    before = snapshot(db)

    assert handle_add_transaction(db, _post(db, bank)) == OK

    after = snapshot(db)
    assert after[first] == before[first] and after[second] == before[second]
    assert set(after) == set(before)
    assert after[bank]['Text'] == 'Neuer Verwendungszweck'


def test_a_single_child_without_automirror_stays_untouched(db):
    bank = _bank(db)
    child = _child(db, bank, auto_mirror=False)
    before = snapshot(db)

    assert handle_add_transaction(db, _post(db, bank)) == OK

    after = snapshot(db)
    assert after[child] == before[child] and set(after) == set(before)
    assert after[bank]['Text'] == 'Neuer Verwendungszweck'


def test_the_bank_account_as_purpose_account_does_not_align_the_mirror(db):
    """Wählt der Nutzer das Konto der Bank selbst, würde aus dem Satz ein Doppik-Spiegel – der Satz bleibt, wie er ist."""
    bank = _bank(db)
    mirror = _child(db, bank, auto_mirror=True)
    before = snapshot(db)

    assert handle_add_transaction(db, _post(db, bank, coa_number=1800)) == OK

    after = snapshot(db)
    assert after[mirror] == before[mirror] and set(after) == set(before)
    assert after[bank]['Text'] == 'Neuer Verwendungszweck'


# ── das Replay-Log: Bankzeile, dann Satz, nach dem Commit ────────────────────────────────────────────

@pytest.mark.parametrize('scenario, descriptions', [
    pytest.param('angleichen', ['Manual booking update', 'Bank booking update (sync entry child)'], id='angleichen'),
    pytest.param('anlegen', ['Manual booking update', 'Manual bank booking completion (entry child)'], id='anlegen'),
    pytest.param('neu', ['Manual booking entry', 'Manual bank booking – auto entry child'], id='neu')])
def test_the_replay_log_gets_the_bank_row_and_then_its_automatic_row(db, scenario, descriptions):
    bank = 0
    if scenario != 'neu':
        bank = _bank(db)
    if scenario == 'angleichen':
        child = _child(db, bank, auto_mirror=True)
    log = _replay_log()

    assert handle_add_transaction(db, _post(db, bank)) == OK

    new_descriptions, statements = _new_in_log(log, _replay_log())
    assert new_descriptions == descriptions
    assert len(statements) == 2
    bank = bank or query(db, "SELECT ID FROM Bookings WHERE BookingType = 'bank'")[0][0]
    if scenario == 'angleichen':
        assert statements[0].startswith('UPDATE Bookings SET') and statements[0].endswith(f'WHERE ID={bank};')
        assert statements[1].startswith('UPDATE Bookings SET') and statements[1].endswith(f'WHERE ID={child};')
    elif scenario == 'anlegen':
        assert statements[0].startswith('UPDATE Bookings SET') and statements[0].endswith(f'WHERE ID={bank};')
        assert statements[1].startswith('INSERT INTO Bookings') and "'entry'" in statements[1]
    else:
        assert statements[0].startswith('INSERT INTO Bookings') and "'bank'" in statements[0]
        assert statements[1].startswith('INSERT INTO Bookings') and "'entry'" in statements[1]


# ── die Bausteine ────────────────────────────────────────────────────────────────────────────────────

def _mirror_values(db):
    return dict(date_booking='2026-08-05', date_tax=None, amount=-238.0, recipient_client='Neuer Lieferant', contact_id=None,
                coa_id=coa(db, 6850), counter_coa_id=coa(db, 1800), currency='EUR', tax_rate=None, tax_amount=None,
                text='Neuer Verwendungszweck', document_number=None)


def test_mirror_and_plan_together_are_a_programming_error_before_anything_is_written(db):
    bank = _bank(db)
    before, called = _everything(db), []

    with pytest.raises(ValueError, match='mirror und plan'):
        db.save_bank_with_rows(bank, {'text': 'Neu'}, plan=lambda: called.append('geplant') or [], mirror=_mirror_values(db))

    assert called == [] and _everything(db) == before   # nicht geplant, nicht geschrieben
    other = sqlite3.connect(db.db_name, timeout=0)      # und keine Schreibsperre bleibt zurück
    try:
        other.execute('BEGIN IMMEDIATE')
    finally:
        other.close()


@pytest.mark.parametrize('children', ['spiegel', 'keines', 'neu'])
def test_the_whole_step_reads_and_writes_on_the_one_connection_of_the_transaction(db, monkeypatch, children):
    """Entschieden und geschrieben wird auf der Verbindung der Transaktion: Zwischen ihrem Beginn und ihrem Ende öffnet der Weg ohne
    Editor keine zweite – eine fremde Verbindung sähe nach dem ersten Schreiben einen anderen Stand oder liefe in die Sperre."""
    bank = None if children == 'neu' else _bank(db)
    if children == 'spiegel':
        _child(db, bank, auto_mirror=True)
    fields = (dict(date_booking='2026-08-05', amount=-238.0, account_id=_giro(db), booking_type='bank', text='Neu') if bank is None
              else {'text': 'Neuer Verwendungszweck', 'amount': -238.0})
    mirror = _mirror_values(db)
    opened, real = [], Database._get_connection

    def counting(self, *args, **kwargs):
        opened.append(1)
        return real(self, *args, **kwargs)
    monkeypatch.setattr(Database, '_get_connection', counting)

    saved = db.save_bank_with_rows(bank, fields, mirror=mirror)

    monkeypatch.undo()
    assert len(opened) == 1                                        # die eine Verbindung der Transaktion
    rows = query(db, 'SELECT COALESCE(AutoMirror, 0), Amount FROM Bookings WHERE ParentBooking_ID = ?', (saved,))
    assert rows == [(1, -2380000)]                                 # und der Satz ist angeglichen bzw. angelegt


@pytest.mark.parametrize('existing', [True, False])
def test_a_row_with_the_same_account_on_both_sides_is_never_created(db, existing):
    """Die Maske lehnt dasselbe Konto auf beiden Seiten vorab ab; die Transaktion legt so einen Satz auch dann nicht an, wenn sie doch
    danach gefragt wird – die Bankzeile wird gespeichert, einen Satz „Bank an Bank“ gibt es nie."""
    bank = _bank(db) if existing else None
    fields = ({'text': 'Neuer Verwendungszweck'} if existing
              else dict(date_booking='2026-08-05', amount=-238.0, account_id=_giro(db), booking_type='bank', text='Neu'))
    mirror = dict(_mirror_values(db), coa_id=coa(db, 1800), counter_coa_id=coa(db, 1800))

    saved = db.save_bank_with_rows(bank, fields, mirror=mirror)

    assert query(db, 'SELECT COUNT(*) FROM Bookings WHERE ParentBooking_ID = ?', (saved,)) == [(0,)]
    assert query(db, 'SELECT Text FROM Bookings WHERE ID = ?', (saved,)) == [('Neuer Verwendungszweck' if existing else 'Neu',)]


def _sync(db, child, text='Neu'):
    """``sync_entry_child`` mit dem Konto 6850 an die Bank."""
    return dict(child_id=child, date_booking='2026-08-05', date_tax=None, amount=Decimal('-100.00'), recipient_client='X',
                coa_id=coa(db, 6850), counter_coa_id=coa(db, 1800), currency='EUR', tax_rate=None, tax_amount=None,
                text=text, document_number=None)


def test_sync_entry_child_with_a_transaction_commits_and_logs_only_with_it(db, logged):
    child = _child(db, _bank(db), auto_mirror=True)

    with db.transaction() as tx:
        db.sync_entry_child(**_sync(db, child), log_description='im Test', tx=tx)
        assert query(db, 'SELECT Text FROM Bookings WHERE ID = ?', (child,)) == [('Alter Satz',)]      # noch nicht fest
        assert logged == []

    assert query(db, 'SELECT Text, COA_ID FROM Bookings WHERE ID = ?', (child,)) == [('Neu', coa(db, 6850))]
    assert logged == ['im Test']


def test_sync_entry_child_with_a_transaction_that_fails_leaves_the_row_and_the_log(db, logged):
    child = _child(db, _bank(db), auto_mirror=True)

    with pytest.raises(RuntimeError):
        with db.transaction() as tx:
            db.sync_entry_child(**_sync(db, child), log_description='im Test', tx=tx)
            raise RuntimeError('danach scheitert etwas')

    assert query(db, 'SELECT Text FROM Bookings WHERE ID = ?', (child,)) == [('Alter Satz',)]
    assert logged == []


def test_sync_entry_child_without_a_transaction_commits_and_logs_on_its_own(db, logged):
    child = _child(db, _bank(db), auto_mirror=True)

    db.sync_entry_child(**_sync(db, child), log_description='allein')

    assert query(db, 'SELECT Text FROM Bookings WHERE ID = ?', (child,)) == [('Neu',)]
    assert logged == ['allein']


def test_sync_entry_child_without_a_transaction_closes_its_connection_when_the_update_fails(db, logged, monkeypatch):
    child = _child(db, _bank(db), auto_mirror=True)
    _trap(db, 'UPDATE')
    values = _sync(db, child, text='BOOM')
    opened = []
    original = Database._get_connection

    def recording(self):
        opened.append(original(self))
        return opened[-1]

    monkeypatch.setattr(Database, '_get_connection', recording)

    with pytest.raises(sqlite3.IntegrityError, match='boom'):
        db.sync_entry_child(**values, log_description='allein')

    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError):       # geschlossen, auch im Fehlerfall
        opened[0].execute('SELECT 1')
    assert logged == []
