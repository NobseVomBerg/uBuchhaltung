# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Buchungssatz-Editor der Bankbewegung: Verwendungszweck und Beleg-Nr. stehen nur in den Feldern der Maske, nie im Skript.

Ein Zeilenumbruch im Verwendungszweck (der Import eines PDF-Auszugs verbindet dessen Zeilen damit) oder ein Backslash am Ende könnte in einem Skript die Zeichenkette beenden, und
der ganze Block des Editors fiele aus (weder „+ Teilbuchung“ noch die Summenzeile liefen). Der Editor liest beides darum beim Klick aus den Feldern.

Geprüft wird, was die Seite baut und was das Skript damit tut:

* die Maske lässt sich bauen, ihr Aufbau und ihre Skriptblöcke hängen nicht vom Wert ab;
* jeder Skriptblock ist gültiges JavaScript (``node --check``);
* „+ Teilbuchung“ (``splitAdd``) legt eine Zeile mit genau dem gespeicherten Verwendungszweck und der Beleg-Nr. mit Buchstabe an (``tests/page_js.py``: die echte Seite).

Alle Werte sind erfundene Testdaten.
"""
import subprocess

import pytest

from db import Database
from server.handlers import split_line_text
from server.pages_transactions import PageTransactions
from tests.dom_helpers import Dom, assert_same_structure
from tests.entry_form_helpers import execute
from tests.page_js import NO_NODE, NODE, use_page

# (Verwendungszweck, Beleg-Nr.) – was in einer Bankbewegung stehen kann
CASES = {
    'Zeilenumbruch': ('Zeile eins\nZeile zwei', 'B-1\nB-2'),
    'Windows-Zeilenumbruch': ('Zeile eins\r\nZeile zwei', 'B-1\r\nB-2'),
    'Backslash-am-Ende': ('Ende\\', 'B-1\\'),
    'Backslash-mitten': ('C:\\Pfad\\datei und \\n kein Umbruch', 'B\\n1'),
    'Skriptende': ('</script><b>fett</b>', '</script><i>'),
    'Kaufmannsund': ('A & B', 'A & B'),
    'Entität-als-Text': ('Fish &amp; Chips &lt;b&gt;', '&quot;1&quot;'),
    'Anführungszeichen': ('Er sagte "Hallo" und \'Tschüss\' und `mehr`', '"1"\'2\''),
    'Zeilentrenner': ('Vor\u2028Nach\u2029Ende', 'B\u20281'),
    'Kommentar': ('<!-- Kommentar', '-->'),
    'Umlaute': ('Größe 10 € für Müller – ä ö ü ß 日本', 'Ä-1'),
    'Platzhalter': ('${x} {text} {bank_text} %s __TAX_PCT__', '{bank_docnr}'),
    'leer': ('', ''),
    'alles-zusammen': ('Zeile\n</script>\\ & "x" \'y\' <!--', '</script>\\\n&'),
}


def bank_booking(db, text, docnumber, amount=119.00):
    """Eine Bankbewegung (Zahlungseingang) mit diesem Verwendungszweck und dieser Beleg-Nr.; das Konto gibt es je Datenbank nur einmal."""
    if not [a for a in db.fetch_accounts() if a[1] == 'Editor-Bank']:
        db.insert_account('Editor-Bank', 'Ich', 'DE00EDITOR', 'BIC', 'Bank', is_cash=0, skr_account=1800)
    account = [a for a in db.fetch_accounts() if a[1] == 'Editor-Bank'][0][0]
    return db.insert_booking('2026-03-01', amount, account_id=account, booking_type='bank', recipient_client='Käufer AG', text=text, document_number=docnumber)


# ── Die Seite ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('name', list(CASES))
def test_no_script_of_the_mask_carries_the_value(tmp_db, name):
    """Dieselbe Bewegung mit harmlosem Text hat Zeichen für Zeichen dieselben Skripte."""
    text, docnumber = CASES[name]
    booking = bank_booking(tmp_db, text, docnumber)
    scripts = Dom(PageTransactions(tmp_db, edit_transaction_id=booking)).scripts
    execute(tmp_db, 'UPDATE Bookings SET Text = ?, DocumentNumber = ?', ('Büromaterial', 'B-1'))
    assert scripts == Dom(PageTransactions(tmp_db, edit_transaction_id=booking)).scripts
    (editor,) = [script for script in scripts if 'function splitAdd()' in script]
    assert editor.rstrip().endswith('splitRecalc();'), 'der Block des Editors ist abgeschnitten'


def test_the_value_does_not_change_the_structure_of_the_page(tmp_db):
    """Ein ``</script><b>`` im Verwendungszweck und in der Beleg-Nr. fügt kein Element und keinen Skriptblock hinzu."""
    hostile = bank_booking(tmp_db, '</script><b>fett</b>\\', '</script><i>\n&')
    benign_db = Database(db_name=tmp_db.db_name + '.benign')
    benign = bank_booking(benign_db, 'Büromaterial', 'B-1')
    assert_same_structure(PageTransactions(tmp_db, edit_transaction_id=hostile), PageTransactions(benign_db, edit_transaction_id=benign))


# ── Gültiges JavaScript und der gespeicherte Text ────────────────────────────

@NO_NODE
@pytest.mark.parametrize('name', list(CASES))
def test_the_block_of_the_editor_is_valid_javascript(tmp_db, tmp_path, name):
    text, docnumber = CASES[name]
    page = PageTransactions(tmp_db, edit_transaction_id=bank_booking(tmp_db, text, docnumber))
    for index, block in enumerate(Dom(page).scripts):                                   # jeder Block der Seite, nicht nur der des Editors
        source = tmp_path / f'block{index}.js'
        source.write_text(block, encoding='utf-8')
        done = subprocess.run([NODE, '--check', str(source)], capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, f'Block {index}: {done.stderr}'


@NO_NODE
@pytest.mark.parametrize('name', [*CASES, 'NULL'])
def test_a_new_row_gets_exactly_the_stored_text(server_port, auto_login, tmp_path, name):
    db, (text, docnumber) = auto_login.db, CASES.get(name, (None, None))
    booking = bank_booking(db, text or '', docnumber or '')
    if name == 'NULL':
        execute(db, 'UPDATE Bookings SET Text = NULL, DocumentNumber = NULL')
    out = use_page(tmp_path, server_port, f'/transactions/edit?id={booking}', """
        out.summary = $('splitSummary').textContent; splitAdd();
        out.row = Object.fromEntries(['text', 'docnr', 'amount'].map(name => [name, splitRows()[0].querySelector('[name=split_' + name + ']').value]));""")
    assert out['summary'] == ''                                                         # der Block lief bis zur Summenzeile (ohne Zeilen bleibt sie leer)
    assert out['row'] == {'text': split_line_text(text), 'docnr': f'{split_line_text(docnumber).strip()}_A' if docnumber else '', 'amount': '119.00'}
