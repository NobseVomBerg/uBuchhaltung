# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Wer schreibt, schließt seine Verbindung – auch wenn das Schreiben scheitert.

Eine Verbindung, die mit offener Transaktion liegen bleibt, hält die Schreibsperre der Datenbank: Bis Python sie zufällig aufräumt, scheitert jedes Speichern in allen
Fenstern („database is locked“) – nach einem gescheiterten Festschreiben sogar das Lesen.

* Die Regel, statisch geprüft (``ast``, alle Module der App): Was über eine selbst geöffnete Verbindung schreibt oder festschreibt, steht in ``with self.transaction()``,
  in ``with closing(…)`` oder in einem ``try``, dessen ``finally`` sie schließt. ``with <Verbindung>`` allein genügt nicht: Es schreibt fest, schließt aber nicht.
* Jede schreibende Methode, die das betrifft, einmal mit einer abgelehnten Anweisung und einmal mit einem gescheiterten Festschreiben: Danach ist keine Verbindung offen.

Alle Namen, Nummern und Beträge sind erfundene Testwerte.
"""
import ast
import contextlib
import pathlib
import re
import sqlite3
from types import SimpleNamespace

import pytest

import auth
from db import Database, SchemaTooNewError
from tests.entry_form_helpers import CSV_HEADER, execute, query

ROOT = pathlib.Path(__file__).resolve().parent.parent

# ── Die Regel ────────────────────────────────────────────────────────────────

_WRITES = re.compile(r'\s*(INSERT|UPDATE|DELETE|REPLACE|BEGIN)\b', re.IGNORECASE)


def _opens(node):
    """Öffnet dieser Ausdruck eine Verbindung (auch ``tx.conn if tx else self._get_connection()``)?"""
    if isinstance(node, ast.IfExp):
        return _opens(node.body) or _opens(node.orelse)
    if not isinstance(node, ast.Call):
        return False
    name = getattr(node.func, 'attr', getattr(node.func, 'id', ''))
    return name in ('_get_connection', '_conn') or (name == 'connect' and getattr(getattr(node.func, 'value', None), 'id', '') == 'sqlite3')


def _own_nodes(function):
    """Die Knoten einer Funktion ohne die Körper der Funktionen darin – die werden für sich geprüft."""
    waiting = list(ast.iter_child_nodes(function))
    while waiting:
        node = waiting.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            waiting.extend(ast.iter_child_nodes(node))


def _text(node, constants):
    """Der Anfang des SQL-Texts eines Arguments: eine Konstante, ein f-String, eine Verkettung oder ein Name, dem die Funktion so etwas zuweist."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else ''
    if isinstance(node, ast.JoinedStr):
        return _text(node.values[0], constants) if node.values else ''
    if isinstance(node, ast.BinOp):
        return _text(node.left, constants)
    if isinstance(node, ast.Name):
        return constants.get(node.id, '')
    return ''


def unprotected_writes(tree):
    """``[(Zeile, Funktion)]`` – die Stellen, an denen eine Funktion schreibt oder festschreibt, ohne dass ihre selbst geöffnete Verbindung danach sicher zu ist."""
    found = []
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodes = list(_own_nodes(function))
        assigned = [node for node in nodes if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)]
        opened = {node.targets[0].id for node in assigned if _opens(node.value)}
        opened |= {getattr(node.target, 'id', '') for node in nodes if isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and _opens(node.value)}
        opened |= {getattr(item.optional_vars, 'id', '') for node in nodes if isinstance(node, ast.With) for item in node.items if _opens(item.context_expr)}
        if not opened:
            continue
        constants = {}
        for node in assigned:
            constants[node.targets[0].id] = _text(node.value, constants)
        safe = {id(inner) for node in nodes if isinstance(node, ast.With) and any('transaction(' in ast.unparse(item.context_expr) for item in node.items)
                for inner in ast.walk(node)}
        for node in nodes:
            if isinstance(node, ast.Try) and any(isinstance(call, ast.Call) and getattr(call.func, 'attr', '') == 'close' and getattr(call.func.value, 'id', '') in opened
                                                 for last in node.finalbody for call in ast.walk(last)):
                safe |= {id(inner) for part in (node.body, node.handlers, node.orelse) for statement in part for inner in ast.walk(statement)}
        for node in nodes:
            if isinstance(node, ast.Call) and id(node) not in safe:
                name = getattr(node.func, 'attr', '')
                if name == 'commit' or (name.startswith('execute') and node.args and _WRITES.match(_text(node.args[0], constants))):
                    found.append((node.lineno, function.name))
    return sorted(set(found))


def test_whoever_writes_closes_the_connection_in_any_case():
    files = [path for path in sorted(ROOT.rglob('*.py')) if path.relative_to(ROOT).parts[0] not in ('tests', 'data') and not path.relative_to(ROOT).parts[0].startswith('.')]
    assert len(files) > 100 and {'auth.py', 'main.py', 'core.py', 'handlers.py'} <= {path.name for path in files}
    found = [f'{path.relative_to(ROOT)}:{line} {name}' for path in files for line, name in unprotected_writes(ast.parse(path.read_text(encoding='utf-8')))]
    assert found == [], 'mit self.transaction() schreiben, oder in with closing(…) bzw. try/finally – sonst bleibt nach einem Fehler die Datenbank gesperrt'


@pytest.mark.parametrize('body, lines', [
    ("conn = self._get_connection()\nconn.execute('INSERT INTO t VALUES (1)')\nconn.commit()\nconn.close()", [2, 3]),
    ("conn = self._get_connection()\ncur = conn.cursor()\nsql = 'UPDATE t SET a = 1'\ncur.execute(sql)\ntry:\n    conn.commit()\nfinally:\n    conn.close()", [4]),
    ("conn = tx.conn if tx else self._get_connection()\nconn.execute(f'DELETE FROM {t}')\nif not tx:\n    conn.commit()\n    conn.close()", [2, 4]),
    ("conn = self._get_connection()\ntry:\n    conn.commit()\nexcept ValueError:\n    conn.close()", [3]),                    # nur bei einem bestimmten Fehler
    ("conn = self._get_connection()\ntry:\n    conn.commit()\nfinally:\n    other.close()", [3]),
    ("con = sqlite3.connect(p)\ncon.executemany('INSERT INTO t VALUES (?)', rows)", [2]),
    ("con = _conn(p)\ncon.execute('DELETE ' + 'FROM t')", [2]),
    ("with self._get_connection() as conn:\n    conn.execute('INSERT INTO t VALUES (1)')", [2]),                                   # schreibt fest, schließt aber nicht
    ("conn: object = self._get_connection()\nconn.commit()", [2]),
    ("if (conn := self._get_connection()):\n    conn.commit()", [2]),
    ("conn = self._get_connection()\ntry:\n    conn.execute('INSERT INTO t VALUES (1)')\n    conn.commit()\nfinally:\n    if not tx:\n        conn.close()", []),
    ("with closing(self._get_connection()) as conn:\n    conn.execute('INSERT INTO t VALUES (1)')\n    conn.commit()", []),
    ("with self.transaction() as tx:\n    tx.conn.execute('INSERT INTO t VALUES (1)')", []),
    ("conn = self._get_connection()\ntry:\n    row = read(conn)\nfinally:\n    conn.close()\nwith self.transaction() as tx:\n    tx.conn.execute('BEGIN IMMEDIATE')", []),
    ("conn = self._get_connection()\nrows = conn.execute('SELECT 1').fetchall()\nconn.close()\nreturn rows", []),                 # nur gelesen: sperrt niemanden
    ("def insert(con):\n    con.execute('INSERT INTO t VALUES (1)')\n    con.commit()\nreturn run(insert)", []),                   # die Verbindung gehört dem Aufrufer
])
def test_the_check_sees_what_it_shall_see(body, lines):
    indented = '\n'.join('    ' + line for line in body.splitlines())
    assert [line - 1 for line, _name in unprotected_writes(ast.parse('def f(self, tx=None):\n' + indented))] == lines


# ── Jede Methode einmal mit einem Fehler ─────────────────────────────────────

class _Recorded(sqlite3.Connection):
    """Eine Verbindung, die sich merken lässt und auf Wunsch jedes Schreiben (``statement``) oder das Festschreiben (``commit``) ablehnt."""
    seen, statements, failure, refused = [], [], None, 0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _Recorded.seen.append(self)
        self.set_trace_callback(_Recorded.statements.append)
        if _Recorded.failure == 'statement':
            self.set_authorizer(self._allow)

    @staticmethod
    def _allow(action, *_rest):
        if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE) and _rest[0] != 'sqlite_master':
            _Recorded.refused += 1
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def commit(self):
        if _Recorded.failure == 'commit':
            _Recorded.refused += 1
            raise sqlite3.OperationalError('database is locked')
        super().commit()


def _is_open(conn):
    try:
        conn.total_changes
    except sqlite3.ProgrammingError:
        return False
    return True


@pytest.fixture
def recorded(monkeypatch):
    """Ab hier entsteht jede Verbindung als ``_Recorded``; der Test wählt den Fehler über ``failure``."""
    monkeypatch.setattr(_Recorded, 'seen', [])
    monkeypatch.setattr(_Recorded, 'statements', [])
    monkeypatch.setattr(_Recorded, 'failure', None)
    monkeypatch.setattr(_Recorded, 'refused', 0)

    def connect(db):
        conn = sqlite3.connect(db.db_name, factory=_Recorded)
        conn.execute('PRAGMA foreign_keys = ON')
        return conn
    monkeypatch.setattr(Database, '_get_connection', connect)
    monkeypatch.setattr(auth, '_conn', lambda db_path=None: sqlite3.connect(db_path, factory=_Recorded))
    return _Recorded


@pytest.fixture
def stock(tmp_db):
    db = tmp_db
    booking = db.insert_booking('2026-03-01', -10, text='alt')
    db.insert_asset_category('Technik', 3)
    category = db.fetch_asset_categories()[0][0]
    return SimpleNamespace(db=db, booking=booking, category=category, asset=db.insert_asset('Rechner', '2026-01-05', 900, 3))


def _without_cash(stock):
    execute(stock.db, "UPDATE Accounts SET IsCash = 0, Name = 'Bank ' || ID")
    return stock.db.ensure_kasse_exists


def _emptied(stock, table, method):
    if table == 'AssetCategories':
        execute(stock.db, 'UPDATE Assets SET AssetCategory_ID = NULL')
    execute(stock.db, f'DELETE FROM {table}')
    return getattr(stock.db, method)


_ROW = CSV_HEADER + '1;01.03.2026;6815;1800;Papier;26F001;10,00;;\n'
_TABLE = 'Buchungsdatum;Empf./Auft.;Verwendungszweck;Kategorie;opt. Beleg Nr.;Betrag\n01.03.2026;Laden;Papier;;;-10,00\n'
_NEW_ACCOUNT = SimpleNamespace(chart={}, assets=[], bookings=[SimpleNamespace(future_depreciation=False, account=6999, counter_account=None)])

WRITERS = {
    'Buchung anlegen': lambda s: lambda: s.db.insert_booking('2026-03-02', -5),
    'Buchung nachtragen': lambda s: lambda: s.db.backfill_booking_fields(s.booking, document_number='26F001'),
    'Buchungstext': lambda s: lambda: s.db.update_booking_text(s.booking, 'neu'),
    'Buchung ändern': lambda s: lambda: s.db.update_booking(s.booking, '2026-03-02', -11),
    'Steuerdatum': lambda s: lambda: s.db.update_bookings_date_tax_batch([s.booking], '2026-03-31'),
    'Kategorie anlegen': lambda s: lambda: s.db.insert_asset_category('Möbel', 13),
    'Kategorie ändern': lambda s: lambda: s.db.update_asset_category(s.category, 'Technik', 4, 'linear', None, ''),
    'Anlage anlegen': lambda s: lambda: s.db.insert_asset('Tisch', '2026-02-01', 300, 13),
    'Anlage ändern': lambda s: lambda: s.db.update_asset(s.asset, 'Rechner', '2026-01-05', 950, 3),
    'Abgang': lambda s: lambda: s.db.sell_asset(s.asset, '2026-06-30', 100),
    'Nummer ziehen': lambda s: lambda: s.db.get_next_number('invoice', 2026, 'R'),
    'Kasse': _without_cash,
    'Steuerschlüssel': lambda s: _emptied(s, 'TaxKeys', '_seed_tax_keys'),
    'AfA-Kategorien': lambda s: _emptied(s, 'AssetCategories', '_seed_asset_categories'),
    'Konten der Quelle': lambda s: lambda: s.db._create_missing_coa(_NEW_ACCOUNT),
    'Textimport, Sätze': lambda s: lambda: s.db.import_wiso_csv(_ROW.encode()),
    'Textimport, Tabelle': lambda s: lambda: s.db.import_wiso_csv(_TABLE.encode()),
}


@pytest.mark.parametrize('failure', ['statement', 'commit'])
@pytest.mark.parametrize('writer', WRITERS)
def test_a_failed_write_leaves_no_connection_open(stock, recorded, writer, failure):
    call = WRITERS[writer](stock)
    before = query(stock.db, 'SELECT * FROM Bookings'), query(stock.db, 'SELECT * FROM Assets')
    recorded.failure = failure

    with contextlib.suppress(sqlite3.Error):
        call()

    recorded.failure = None
    assert recorded.refused and [conn for conn in recorded.seen if _is_open(conn)] == []
    assert (query(stock.db, 'SELECT * FROM Bookings'), query(stock.db, 'SELECT * FROM Assets')) == before


@pytest.mark.parametrize('writer, table', [('Buchung nachtragen', 'Bookings'), ('Buchungstext', 'Bookings'), ('Buchung ändern', 'Bookings'), ('Anlage anlegen', 'Assets'),
                                           ('Textimport, Sätze', 'Bookings'), ('Textimport, Tabelle', 'Bookings')])
def test_what_decides_about_the_writing_is_read_behind_the_lock(stock, recorded, writer, table):
    """Gelesen und geschrieben wird derselbe Stand: Dazwischen kommt kein anderer Schreiber. Derselbe Textimport zweimal zugleich legte sonst eine Zeile doppelt an."""
    WRITERS[writer](stock)()
    statements = [' '.join(statement.split()) for statement in recorded.statements]
    lock, first = statements.index('BEGIN IMMEDIATE'), next(i for i, statement in enumerate(statements) if f'FROM {table}' in statement or f'UPDATE {table}' in statement)
    assert lock < first and statements[first].startswith('SELECT')
    assert [conn for conn in recorded.seen if _is_open(conn)] == []


def test_a_busy_database_refuses_the_text_import_as_a_whole(stock, recorded, monkeypatch):
    """Ohne die Sperre am Anfang wartete jede Zeile für sich, und die Meldung nannte Zeilen, die nichts dafür können."""
    connect = Database._get_connection
    def impatient(db):
        conn = connect(db)
        conn.execute('PRAGMA busy_timeout = 20')
        return conn
    monkeypatch.setattr(Database, '_get_connection', impatient)
    before = query(stock.db, 'SELECT * FROM Bookings')
    with contextlib.closing(sqlite3.connect(stock.db.db_name, isolation_level=None)) as other:
        other.execute('BEGIN IMMEDIATE')
        with pytest.raises(sqlite3.OperationalError, match='locked'):
            stock.db.import_wiso_csv(_ROW.encode())
        other.execute('ROLLBACK')
    assert query(stock.db, 'SELECT * FROM Bookings') == before and stock.db.import_wiso_csv(_ROW.encode())['imported'] == 1


def test_a_database_that_cannot_be_set_up_is_left_closed(tmp_path, recorded):
    recorded.failure = 'commit'
    with pytest.raises(sqlite3.OperationalError):
        Database(str(tmp_path / 'neu.db'))
    assert recorded.refused and [conn for conn in recorded.seen if _is_open(conn)] == []


def test_a_database_of_a_newer_version_is_left_closed(tmp_path, recorded):
    path = str(tmp_path / 'neuer.db')
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute('PRAGMA user_version = 99999')
    with pytest.raises(SchemaTooNewError):
        Database(path)
    assert recorded.seen and [conn for conn in recorded.seen if _is_open(conn)] == []


@pytest.mark.parametrize('failure', ['statement', 'commit'])
@pytest.mark.parametrize('call', [
    lambda path: auth.delete_user('berta', path), lambda path: auth.set_admin('berta', True, path), lambda path: auth.delete_session('t-neu', path),
    lambda path: auth.get_session_user('t-alt', path), lambda path: auth.init_auth_db(path),
], ids=['Benutzer löschen', 'Rechte', 'Abmelden', 'abgelaufene Sitzung', 'Tabellen anlegen'])
def test_a_failed_write_never_locks_the_users_out(tmp_path, recorded, call, failure):
    """Die Benutzer-Datenbank gehört allen: Bliebe sie gesperrt, könnte sich niemand mehr anmelden."""
    path = str(tmp_path / 'auth.db')
    auth.init_auth_db(path)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("INSERT INTO Users (Username, PwHash, Salt) VALUES ('berta', x'00', x'00')")
        conn.executemany("INSERT INTO Sessions (Token, Username, ExpiresAt) VALUES (?, 'berta', ?)", [('t-alt', 1), ('t-neu', 9999999999)])
        conn.commit()
    recorded.failure = failure
    with contextlib.suppress(sqlite3.Error):
        call(path)
    assert [conn for conn in recorded.seen if _is_open(conn)] == []
    with contextlib.closing(sqlite3.connect(path)) as conn:
        assert conn.execute('SELECT Username, IsAdmin FROM Users').fetchall() == [('berta', 0)]
        assert conn.execute('SELECT COUNT(*) FROM Sessions').fetchone()[0] == 2
