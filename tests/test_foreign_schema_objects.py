# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Trigger und Sichten, die nicht von der App stammen (``Database.foreign_schema_objects``) und ihr Kasten auf der Seite *Daten*.

Ein Trigger kann jede spätere Buchung verändern; er und eine Sicht entstehen nicht über die Masken, sondern über die SQL-Konsole oder eine zurückgespielte
Sicherung. Die Seite *Daten* zeigt sie, sperrt aber nichts:

* **Die Funktion:** ``[(Art, Name, Tabelle)]`` aller Trigger und Sichten in ``sqlite_master``, die das Schema der App nicht selbst anlegt, sortiert; nur lesend.
  Was die App anlegt, kommt aus dem Schema selbst – einer frisch eingerichteten Datenbank im Speicher, einmal je Prozess gebildet –, nie aus einer Liste von Hand
  (der Test baut das Schema um und sieht, dass die Referenz mitgeht). Ein Objekt mit dem Namen ``sqlite_…`` zählt wie jedes andere (SQLite hat keine internen
  Trigger oder Sichten); die Schattentabellen virtueller Tabellen sind Tabellen und kommen nicht vor.
  Scheitert die Abfrage oder die Einrichtung der Referenz, bleibt die Liste leer, und der Fehler steht im Server-Log.
* **Der Kasten:** Er steht auf *Daten* nur bei Funden – auch im Demo-Modus –, nennt Art und Namen, nie den SQL-Text eines Objekts, hat keinen Knopf, und jeder Name
  steht maskiert da (``tests/test_output_sweep.py`` prüft ihn mit der Nutzlast des Durchlaufs).

Alle Namen sind erfunden.
"""
import contextlib
import html
import os
import re
import sqlite3
import threading

import pytest

from db import Database, _CoreMixin
from server import pages_miscellaneous as misc
from tests import installation
from tests.http_client import get, post

GEHEIM = 'Geheimtext-4711'


@pytest.fixture(autouse=True)
def _fresh_reference(monkeypatch):
    """Die Referenz (``_CoreMixin._app_objects``) lebt je Prozess: Jeder Test beginnt und endet ohne sie, sonst sähe er die Spuren eines früheren."""
    monkeypatch.setattr(_CoreMixin, '_app_objects', None)


def _execute(db, *statements):
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        for statement in statements:
            con.execute(statement)
        con.commit()


def _digest(db):
    return installation.file_digest(db.db_name), installation.dump(db.db_name)


# ── Die Funktion ─────────────────────────────────────────────────────────────
def test_a_fresh_database_has_no_foreign_objects(tmp_db):
    assert tmp_db.foreign_schema_objects() == []


def test_triggers_and_views_from_outside_are_listed_sorted_by_kind_and_name(tmp_db):
    _execute(tmp_db,
             'CREATE VIEW SichtZwei AS SELECT 1 AS x',
             'CREATE VIEW "Sicht Eins" AS SELECT ID FROM Articles',
             'CREATE TRIGGER trg_b AFTER INSERT ON Articles BEGIN SELECT 1; END',
             'CREATE TRIGGER trg_a AFTER UPDATE ON Bookings BEGIN SELECT 1; END')
    assert tmp_db.foreign_schema_objects() == [('trigger', 'trg_a', 'Bookings'), ('trigger', 'trg_b', 'Articles'),
                                               ('view', 'Sicht Eins', 'Sicht Eins'), ('view', 'SichtZwei', 'SichtZwei')]


def test_the_list_follows_the_database_when_objects_come_and_go(tmp_db):
    _execute(tmp_db, 'CREATE VIEW Sicht AS SELECT 1 AS x', 'CREATE TRIGGER trg AFTER INSERT ON Articles BEGIN SELECT 1; END')
    assert [name for _kind, name, _table in tmp_db.foreign_schema_objects()] == ['trg', 'Sicht']
    _execute(tmp_db, 'DROP TRIGGER trg')
    assert tmp_db.foreign_schema_objects() == [('view', 'Sicht', 'Sicht')]
    _execute(tmp_db, 'DROP VIEW Sicht')
    assert tmp_db.foreign_schema_objects() == []


def test_each_database_is_read_on_its_own(tmp_db, tmp_path):
    other = Database(db_name=str(tmp_path / 'zweite.db'))
    _execute(tmp_db, 'CREATE VIEW NurHier AS SELECT 1 AS x')
    assert [name for _kind, name, _table in tmp_db.foreign_schema_objects()] == ['NurHier']
    assert other.foreign_schema_objects() == []


def test_what_the_schema_itself_creates_is_never_listed_whatever_it_is_called(tmp_path, monkeypatch):
    """Die App kennt heute keinen Trigger und keine Sicht. Legt ihr Schema künftig welche an, gehören sie dazu – ohne dass jemand eine Liste pflegt: Die Referenz ist
    eine frisch eingerichtete Datenbank, und was die Einrichtung anlegt, steht darin. Hier legt eine umgebaute Einrichtung zwei Objekte an."""
    real = Database._create_extended_schema

    def with_objects(self):
        real(self)
        with contextlib.closing(self._get_connection()) as conn:
            conn.executescript('CREATE VIEW AppSicht AS SELECT 1 AS x; '
                               'CREATE TRIGGER app_trigger AFTER INSERT ON Articles BEGIN SELECT 1; END;')

    monkeypatch.setattr(Database, '_create_extended_schema', with_objects)
    db = Database(db_name=str(tmp_path / 'neu.db'))
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        assert {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type IN ('trigger', 'view')")} == {'AppSicht', 'app_trigger'}
    assert db.foreign_schema_objects() == []
    _execute(db, 'CREATE VIEW FremdSicht AS SELECT 2 AS y', 'CREATE TRIGGER fremd AFTER DELETE ON Articles BEGIN SELECT 1; END')
    assert db.foreign_schema_objects() == [('trigger', 'fremd', 'Articles'), ('view', 'FremdSicht', 'FremdSicht')]


def test_an_object_that_only_shares_the_name_with_one_of_the_app_is_listed(tmp_path, monkeypatch):
    """Verglichen werden Art, Name und Tabelle: Ein Objekt, das nur den Namen eines Objekts der App trägt – in einer anderen Art oder an einer anderen Tabelle –, ist
    ein anderes und steht in der Liste."""
    real = Database._create_extended_schema

    def with_trigger(self):
        real(self)
        with contextlib.closing(self._get_connection()) as conn:
            conn.execute('CREATE TRIGGER app_trigger AFTER INSERT ON Articles BEGIN SELECT 1; END')

    monkeypatch.setattr(Database, '_create_extended_schema', with_trigger)
    db = Database(db_name=str(tmp_path / 'neu.db'))
    assert db.foreign_schema_objects() == []
    _execute(db, 'DROP TRIGGER app_trigger', 'CREATE TRIGGER app_trigger AFTER INSERT ON Articles BEGIN SELECT 2; END')       # derselbe Name an derselben Tabelle: der der App
    assert db.foreign_schema_objects() == []
    _execute(db, 'DROP TRIGGER app_trigger', 'CREATE TRIGGER app_trigger AFTER INSERT ON Bookings BEGIN SELECT 1; END')      # derselbe Name an einer anderen Tabelle
    assert db.foreign_schema_objects() == [('trigger', 'app_trigger', 'Bookings')]
    _execute(db, 'DROP TRIGGER app_trigger', 'CREATE VIEW app_trigger AS SELECT 1 AS x')                                     # derselbe Name, aber eine Sicht
    assert db.foreign_schema_objects() == [('view', 'app_trigger', 'app_trigger')]


def test_the_kind_counts_even_when_name_and_table_are_the_same(tmp_path, monkeypatch):
    """Ein Trigger heißt wie die Sicht, an der er hängt: ``(view, dup, dup)`` und ``(trigger, dup, dup)`` haben denselben Namen und dieselbe Tabelle – und sind zwei Objekte."""
    real = Database._create_extended_schema

    def with_view(self):
        real(self)
        with contextlib.closing(self._get_connection()) as conn:
            conn.execute('CREATE VIEW dup AS SELECT 1 AS x')

    monkeypatch.setattr(Database, '_create_extended_schema', with_view)
    db = Database(db_name=str(tmp_path / 'neu.db'))
    assert db.foreign_schema_objects() == []
    _execute(db, 'CREATE TRIGGER dup INSTEAD OF INSERT ON dup BEGIN SELECT 1; END')
    assert db.foreign_schema_objects() == [('trigger', 'dup', 'dup')]


def test_a_trigger_or_view_named_like_an_internal_object_is_listed_like_any_other(tmp_db):
    """SQLite hat keine internen Trigger und Sichten: Ein Objekt, dessen Name mit ``sqlite_`` beginnt, ist keines von SQLite. Per ``CREATE`` lässt sich so ein Name nicht
    anlegen, eine vorbereitete Datei oder Sicherung kann ihn aber tragen – hier mit ``PRAGMA writable_schema`` nachgebaut. Der Trigger ist wirksam, und beide stehen in der Liste."""
    _execute(tmp_db, "CREATE TRIGGER evil AFTER INSERT ON Bookings BEGIN UPDATE Bookings SET Text = 'manipuliert' WHERE ID = NEW.ID; END",
             'CREATE VIEW sicht AS SELECT 1 AS x')
    with pytest.raises(sqlite3.OperationalError, match='reserved for internal use'):
        _execute(tmp_db, 'CREATE TRIGGER sqlite_direkt AFTER INSERT ON Bookings BEGIN SELECT 1; END')
    with contextlib.closing(sqlite3.connect(tmp_db.db_name)) as con:
        con.execute('PRAGMA writable_schema = ON')
        con.execute("UPDATE sqlite_master SET name = 'sqlite_evil', sql = replace(sql, 'TRIGGER evil', 'TRIGGER sqlite_evil') WHERE type = 'trigger' AND name = 'evil'")
        con.execute("UPDATE sqlite_master SET name = 'sqlite_sicht', tbl_name = 'sqlite_sicht', sql = replace(sql, 'VIEW sicht', 'VIEW sqlite_sicht') "
                    "WHERE type = 'view' AND name = 'sicht'")
        con.commit()
    assert tmp_db.foreign_schema_objects() == [('trigger', 'sqlite_evil', 'Bookings'), ('view', 'sqlite_sicht', 'sqlite_sicht')]
    booking = tmp_db.insert_booking('2026-01-02', 10, text='echt')
    with contextlib.closing(sqlite3.connect(tmp_db.db_name)) as con:
        assert con.execute('SELECT Text FROM Bookings WHERE ID = ?', (booking,)).fetchone() == ('manipuliert',)         # er läuft wie jeder andere Trigger


def test_the_shadow_tables_of_a_virtual_table_do_not_count(tmp_db):
    try:
        _execute(tmp_db, 'CREATE VIRTUAL TABLE Volltext USING fts5(Inhalt)')
    except sqlite3.OperationalError:
        pytest.skip('diese SQLite-Bauart hat kein fts5')
    with contextlib.closing(sqlite3.connect(tmp_db.db_name)) as con:
        assert {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE name LIKE 'Volltext_%'")} >= {'Volltext_data', 'Volltext_idx'}
    assert tmp_db.foreign_schema_objects() == []


def test_the_check_reads_only_and_changes_nothing(tmp_db):
    _execute(tmp_db, 'CREATE VIEW Sicht AS SELECT 1 AS x', 'CREATE TRIGGER trg AFTER INSERT ON Articles BEGIN SELECT 1; END')
    before = _digest(tmp_db)
    assert len(tmp_db.foreign_schema_objects()) == 2
    assert _digest(tmp_db) == before


def test_a_failing_query_gives_an_empty_list_and_the_error_is_logged(tmp_db, monkeypatch, capsys):
    _execute(tmp_db, 'CREATE VIEW Sicht AS SELECT 1 AS x')
    monkeypatch.setattr(Database, '_get_connection', lambda self: (_ for _ in ()).throw(sqlite3.OperationalError('unable to open database file')))
    assert tmp_db.foreign_schema_objects() == []
    logged = capsys.readouterr().out
    assert 'WARNUNG' in logged and 'OperationalError' in logged and 'unable to open database file' in logged


def test_a_failing_reference_gives_an_empty_list_logs_and_is_not_remembered(tmp_db, monkeypatch, capsys):
    _execute(tmp_db, 'CREATE VIEW Sicht AS SELECT 1 AS x')

    def broken(cls):
        raise RuntimeError('Einrichtung kaputt')

    with monkeypatch.context() as patch:
        patch.setattr(Database, '_read_app_schema_objects', classmethod(broken))
        assert tmp_db.foreign_schema_objects() == []
    assert 'RuntimeError' in capsys.readouterr().out and _CoreMixin._app_objects is None
    assert tmp_db.foreign_schema_objects() == [('view', 'Sicht', 'Sicht')]                    # der nächste Aufruf versucht es wieder
    assert _CoreMixin._app_objects == frozenset()


def test_a_reference_without_any_table_is_an_error_not_a_list_of_nothing_known(tmp_db, monkeypatch, capsys):
    """Fände die Einrichtung im Speicher nichts (etwa weil die Bauart von SQLite den gemeinsamen Cache nicht kennt), wäre jede Sicht „fremd“ – das ist ein Fehler."""
    _execute(tmp_db, 'CREATE VIEW Sicht AS SELECT 1 AS x')
    monkeypatch.setattr(Database, 'initialize_database', lambda self: None)
    assert tmp_db.foreign_schema_objects() == []
    assert 'RuntimeError' in capsys.readouterr().out and _CoreMixin._app_objects is None


def test_the_reference_is_built_once_per_process_even_from_several_threads(tmp_db, monkeypatch):
    calls = []
    real = _CoreMixin._read_app_schema_objects.__func__

    def counting(cls):
        calls.append(1)
        return real(cls)

    monkeypatch.setattr(Database, '_read_app_schema_objects', classmethod(counting))
    barrier = threading.Barrier(8)
    results = []

    def work():
        barrier.wait()
        results.append(tmp_db.foreign_schema_objects())

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == [[]] * 8 and calls == [1]
    tmp_db.foreign_schema_objects()
    assert calls == [1]


def test_building_the_reference_leaves_no_file_and_no_entry_behind(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    known = set(_CoreMixin._initialized_dbs)
    assert Database._read_app_schema_objects() == frozenset()                          # die App legt heute weder Trigger noch Sichten an
    assert os.listdir(tmp_path) == [] and _CoreMixin._initialized_dbs == known


def test_the_reference_is_the_same_set_every_time_it_is_built():
    assert Database._read_app_schema_objects() == Database._read_app_schema_objects() == Database._app_schema_objects()


# ── Der Kasten ───────────────────────────────────────────────────────────────
def _box(text):
    """Der Kasten aus dem Text der Seite *Daten* (bis zum Ende seines ``div``), oder ``''``."""
    found = re.search(r'<div class="rectRounded">\s*<h2>' + re.escape(html.escape(misc.FOREIGN_TITLE)) + r'</h2>.*?</div>', text, re.S)
    return found.group(0) if found else ''


def _lines(text):
    return re.findall(r'<li>(.*?)</li>', text)


def test_the_texts_of_the_box():
    assert misc.FOREIGN_TITLE == 'Trigger und Sichten, die nicht von der App stammen'
    assert misc.FOREIGN_HINT == ('Diese Objekte wurden außerhalb der Masken angelegt, etwa über die SQL-Konsole oder mit einer zurückgespielten Sicherung. '
                                 'Ein Trigger kann jede spätere Buchung verändern. Prüfen und entfernen lässt sich das über die SQL-Konsole (Administrator).')
    assert misc.foreign_line('trigger', 'trg_neu', 'Bookings') == 'Trigger trg_neu an Tabelle Bookings'
    assert misc.foreign_line('view', 'Sicht_neu', 'Sicht_neu') == 'Sicht Sicht_neu'


def test_there_is_no_box_without_objects(tmp_db):
    assert misc._foreign_objects_box(tmp_db) == ''
    assert misc.FOREIGN_TITLE not in misc.PageMiscellaneous(tmp_db)


def test_the_box_names_the_objects_and_has_no_button_and_never_the_sql_text(tmp_db):
    _execute(tmp_db, f"CREATE VIEW Sicht_neu AS SELECT '{GEHEIM}' AS Wert",
             f"CREATE TRIGGER trg_neu AFTER INSERT ON Articles BEGIN UPDATE Articles SET Description = '{GEHEIM}'; END")
    page = misc.PageMiscellaneous(tmp_db)
    box = _box(page)
    assert box, 'kein Kasten'
    assert _lines(box) == ['Trigger trg_neu an Tabelle Articles', 'Sicht Sicht_neu']
    assert html.escape(misc.FOREIGN_HINT) in box and f'<h2>{html.escape(misc.FOREIGN_TITLE)}</h2>' in box
    assert '<form' not in box and '<button' not in box and '<input' not in box and '<a ' not in box and '<script' not in box
    assert GEHEIM not in page and 'UPDATE Articles' not in page and 'SELECT' not in box        # nie der SQL-Text eines Objekts


def test_the_box_is_shown_in_the_demo_mode_too(tmp_db, monkeypatch):
    _execute(tmp_db, 'CREATE VIEW Sicht_neu AS SELECT 1 AS x')
    monkeypatch.setattr(misc._demo, 'is_active', lambda: True)
    assert _lines(_box(misc.PageMiscellaneous(tmp_db))) == ['Sicht Sicht_neu']


def test_the_box_uses_the_classes_the_page_has_and_no_inline_style(tmp_db):
    _execute(tmp_db, 'CREATE VIEW Sicht_neu AS SELECT 1 AS x')
    box = _box(misc.PageMiscellaneous(tmp_db))
    assert re.findall(r'class="([^"]*)"', box) == ['rectRounded', 'hint'] and 'style' not in box


def test_names_from_outside_are_masked(tmp_db):
    """Name und Tabelle sind frei wählbar (SQL-Konsole, Sicherung): Sie stehen maskiert da."""
    _execute(tmp_db, 'CREATE TABLE "<i>Tab</i>" (a)',
             'CREATE TRIGGER "<b onclick=\'x\'>trg</b>" AFTER INSERT ON "<i>Tab</i>" BEGIN SELECT 1; END',
             'CREATE VIEW "<script>alert(1)</script>&Sicht" AS SELECT 1 AS x')
    assert tmp_db.foreign_schema_objects() == [('trigger', "<b onclick='x'>trg</b>", '<i>Tab</i>'), ('view', '<script>alert(1)</script>&Sicht', '<script>alert(1)</script>&Sicht')]
    page = misc.PageMiscellaneous(tmp_db)
    assert '<b onclick' not in page and '<i>Tab' not in page and '<script>alert(1)' not in page
    assert _lines(_box(page)) == ['Trigger &lt;b onclick=&#x27;x&#x27;&gt;trg&lt;/b&gt; an Tabelle &lt;i&gt;Tab&lt;/i&gt;',
                                  'Sicht &lt;script&gt;alert(1)&lt;/script&gt;&amp;Sicht']


def test_the_box_stands_below_the_numbers_box_and_above_the_other_boxes(tmp_db):
    _execute(tmp_db, 'CREATE VIEW Sicht_neu AS SELECT 1 AS x',
             "INSERT INTO Articles (Name, Unit, UnitPrice, TaxRate, Description, Active) VALUES ('A', 'Std.', 'Text', 19, '', 1)")       # Text in einer Zahlenspalte
    page = misc.PageMiscellaneous(tmp_db)
    assert page.index(misc.NUMBERS_TITLE) < page.index(html.escape(misc.FOREIGN_TITLE)) < page.index('DATEV Export')


# ── Über HTTP ────────────────────────────────────────────────────────────────
def test_the_data_page_shows_the_box_and_the_sql_console_removes_the_objects(server_port, auto_login):
    _execute(auto_login.db, 'CREATE VIEW Sicht_neu AS SELECT 1 AS x', 'CREATE TRIGGER trg_neu AFTER INSERT ON Articles BEGIN SELECT 1; END')
    assert get(server_port, '/miscellaneous').text.count(html.escape(misc.FOREIGN_TITLE)) == 1
    assert _lines(_box(get(server_port, '/miscellaneous').text)) == ['Trigger trg_neu an Tabelle Articles', 'Sicht Sicht_neu']
    fix = post(server_port, '/execute_sql', csrf=auto_login.csrf, form={'sql_commands': 'DROP TRIGGER trg_neu; DROP VIEW Sicht_neu', 'write': '1'})
    assert fix.status == 200 and '"errors": []' in fix.text
    resp = get(server_port, '/miscellaneous')
    assert resp.status == 200 and misc.FOREIGN_TITLE not in resp.text


def test_the_page_stays_available_when_the_check_fails(server_port, auto_login, monkeypatch, capsys):
    monkeypatch.setattr(Database, '_read_app_schema_objects', classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError('Einrichtung kaputt'))))
    resp = get(server_port, '/miscellaneous')
    assert resp.status == 200 and misc.FOREIGN_TITLE not in resp.text and 'Einrichtung kaputt' not in resp.text
    assert 'RuntimeError' in capsys.readouterr().out
