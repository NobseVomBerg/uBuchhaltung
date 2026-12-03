# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""SQL-Konsole: Grenzen je Anfrage (``handle_execute_sql``).

Eine endlose rekursive CTE hielte sonst die Sperre auf der Datenbank und einen Thread bis zum
Neustart; ein riesiger Wert oder eine riesige Ausgabe könnte den Prozess per Speichermangel
beenden. Deshalb gelten je Anfrage:

  1. ein Zeitlimit für alle Befehle zusammen, auch beim Lesen der Ergebnisse: Fortschrittshandler
     alle 1000 Schritte plus Prüfung vor jedem Befehl, dazu ein Wächter (ein Timer mit
     ``Connection.interrupt``), der auch eine Anfrage beendet, in der eine teure Funktion je Zeile den
     Handler nicht zum Zug kommen lässt. Bei Überschreitung ist die Anfrage beendet
     (``success_count`` 0, ein Fehler, keine Ausgabe); im Schreibmodus ist alles zurückgerollt, auch
     Strukturbefehle (``rolled_back``, dazu der Satz „Nichts wurde geändert …“), nichts ist protokolliert,
     danach hält nichts mehr eine Sperre und kein verspäteter Aufruf trifft die Verbindung. Ein Fehlertext
     mit „interrupted“ gilt nur bei wirklich abgelaufener Frist als Abbruch,
  2. Größengrenzen für einzelne Werte (``SQLITE_LIMIT_LENGTH``) und Spalten
     (``SQLITE_LIMIT_COLUMN``), beide nur mit ``Connection.setlimit`` (ab Python 3.11),
  3. Ausgabegrenzen für Zeilen (Kopfzeilen zählen mit) und Bytes über alle Ergebnisse der Anfrage – gezählt
     wird, was die JSON-Antwort trägt (ein Steuerzeichen als ``\\u00XX``, der Zeilenumbruch als ``\\n``);
     danach wird nicht weiter gelesen und eine Hinweiszeile angehängt, die Befehle laufen und
     werden festgeschrieben. Die Fehlertexte gehören dazu: Jeder Eintrag der Fehlerliste ist auf
     ``_CONSOLE_MAX_ERROR_CHARS`` Zeichen gekürzt (mit „…“ am Ende), und seine Bytes – in der JSON-Form, mit den
     Anführungszeichen und dem Komma der Liste – zählen in dieselbe Grenze wie die Ausgabe.

Befehle, die schreiben, laufen mit ``write=True`` (Schreibmodus); alles andere im Lesemodus, dem Standard.

Die Grenzen sind Modulkonstanten, die ``handle_execute_sql`` bei jedem Aufruf liest – die Tests
setzen sie klein. Zeitabläufe laufen über künstliche Uhren (``handlers.time`` wird durch ein
Objekt mit ``monotonic()`` ersetzt); nur der Durchlauf mit echter Uhr und der HTTP-Test warten
ein Limit von einer Sekunde ab, die Tests des Wächters ein Limit von Bruchteilen einer Sekunde (der
Timer des Wächters läuft immer mit echter Zeit). „Endlos“ heißt hier 100 Millionen Zeilen: Ohne Zeitlimit liefe
das rund zehn Sekunden – ein kaputtes Limit lässt einen Test scheitern, statt die Suite aufzuhalten.
"""
import contextlib
import json
import os
import sqlite3
import threading
import time
import tracemalloc
from types import SimpleNamespace

import pytest

import userctx
from server import handlers
from server.pages import PageAbout
from tests.http_client import get
from tests.test_sql_console import (CONSOLE_DENIED, INTERNAL_ERROR, NOTHING_CHANGED, _post_sql, _query, _run,  # noqa: F401
                                    denied, probe_db)                 # (probe_db: Fixture)

NOTE_START = "… Ausgabe gekürzt (mehr als "
requires_setlimit = pytest.mark.skipif(
    not hasattr(sqlite3.Connection, "setlimit"),
    reason="sqlite3.Connection.setlimit gibt es erst ab Python 3.11")


# ── Hilfen ───────────────────────────────────────────────────────────────────
def _numbers(n):
    """Die Zahlen 1..n als Unterabfrage (rekursive CTE)."""
    return f"(WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c LIMIT {n}) SELECT x FROM c)"


ENDLESS = 100_000_000
ENDLESS_CTE = (f"WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c LIMIT {ENDLESS}) "
               "SELECT count(*) FROM c")
# Ein Ergebnis, das nur eine Grenze beenden kann – aber begrenzt: Wer es ganz einliest (Fehler in der
# Ausgabegrenze), braucht dafür einige hundert MB, nicht Gigabytes wie bei 100 Millionen Zeilen.
MANY_ROWS = 5_000_000


def _timeout_error(i, limit):
    return f"Befehl {i}: abgebrochen – Zeitlimit von {limit} s überschritten."


def _timeout_result(i, total, limit, write=False):
    """Die Antwort auf eine Anfrage, die das Zeitlimit überschreitet: im Schreibmodus ist alles zurückgenommen –
    ``rolled_back`` und der Satz „Nichts wurde geändert …“ hinter dem Fehler."""
    if write:
        return {"success_count": 0, "total": total, "output": "", "rolled_back": True,
                "errors": [_timeout_error(i, limit), NOTHING_CHANGED]}
    return {"success_count": 0, "total": total, "errors": [_timeout_error(i, limit)], "output": ""}


class ScriptedClock:
    """Ersatz für ``handlers.time``: ``monotonic()`` liefert nacheinander die vorgegebenen Werte,
    danach immer den letzten. Reihenfolge der Aufrufe in ``handle_execute_sql``: Start (Frist =
    Wert + Limit), vor jedem Befehl, dann je Fortschrittshandler-Aufruf."""

    def __init__(self, *ticks):
        self.ticks = ticks
        self.calls = 0

    def monotonic(self):
        tick = self.ticks[min(self.calls, len(self.ticks) - 1)]
        self.calls += 1
        return tick


class StepClock:
    """Ersatz für ``handlers.time``: jeder Aufruf von ``monotonic()`` liegt eine Sekunde nach dem
    vorigen (0, 1, 2 …). Mit Limit 20 bricht der Fortschrittshandler nach rund 20 Aufrufen ab –
    das sind ein paar hunderttausend Schritte, nicht 20 echte Sekunden."""

    def __init__(self):
        self.calls = 0

    def monotonic(self):
        tick = float(self.calls)
        self.calls += 1
        return tick


@pytest.fixture
def step_clock(monkeypatch):
    """StepClock mit Zeitlimit 20 (reicht für einige Befehle, bevor der Fortschrittshandler zuschlägt)."""
    clock = StepClock()
    monkeypatch.setattr(handlers, "time", clock)
    monkeypatch.setattr(handlers, "_CONSOLE_TIME_LIMIT_S", 20)
    return clock


def _assert_not_locked(db):
    """Nichts hält mehr eine Sperre: Ein zweiter Zugriff bekommt sofort die Exklusivsperre
    (ein Leser, ein offener Schreibvorgang oder eine liegengebliebene Anweisung ließen sie scheitern)."""
    with contextlib.closing(sqlite3.connect(db.db_name, timeout=0.2, isolation_level=None)) as con:
        con.execute("BEGIN EXCLUSIVE")
        con.execute("ROLLBACK")


PROBE_ROWS = [("x", 1), ("y", 2)]


def _probe(db):
    return _query(db, "SELECT A, B FROM Probe ORDER BY B")


@pytest.fixture
def plain_db(tmp_path):
    """Eine schlichte SQLite-Datei mit der Tabelle Probe statt der App-Datenbank. Die Wert- und die
    Spaltengrenze gelten auch beim Einlesen des Schemas: Mit klein gesetzter Grenze ließe sich das
    Schema der App (Invoices: 50 Spalten, 3 kB CREATE-Anweisung) nicht mehr laden, und jeder Befehl
    scheiterte schon daran – der Test bewiese dann nichts über den einzelnen Wert."""
    path = str(tmp_path / "schlicht.db")
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute("CREATE TABLE Probe (A TEXT, B INTEGER)")
        con.execute("INSERT INTO Probe VALUES ('x', 1), ('y', 2)")
        con.commit()
    return SimpleNamespace(db_name=path)


# ── Teil 1: Zeitlimit ────────────────────────────────────────────────────────
def test_endless_cte_after_an_insert_is_aborted_in_time_and_rolled_back(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_TIME_LIMIT_S", 1)
    start = time.perf_counter()
    result = _run(probe_db, f"INSERT INTO Probe VALUES ('z', 3); {ENDLESS_CTE}", write=True)
    elapsed = time.perf_counter() - start

    assert result == _timeout_result(2, 2, 1, write=True)
    assert elapsed < 3
    assert _probe(probe_db) == PROBE_ROWS                  # das INSERT ist nicht gespeichert
    with contextlib.closing(sqlite3.connect(probe_db.db_name, timeout=0.2)) as con:
        con.execute("INSERT INTO Probe VALUES ('n', 4)")   # eine zweite Verbindung schreibt sofort
        con.commit()
    assert _probe(probe_db) == PROBE_ROWS + [("n", 4)]


def test_endless_cte_while_reading_is_aborted_in_time(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_TIME_LIMIT_S", 1)
    start = time.perf_counter()
    result = _run(probe_db, f"SELECT 1; {ENDLESS_CTE}")
    assert time.perf_counter() - start < 3
    assert result == _timeout_result(2, 2, 1)              # lesend: nichts zurückzunehmen, nur der Abbruch
    _assert_not_locked(probe_db)


ENDLESS_STATEMENTS = {
    "CTE": ENDLESS_CTE,
    "Unterabfrage": f"SELECT (SELECT count(*) FROM {_numbers(ENDLESS)}) AS n",
    "Unterabfrage-in-WHERE": f"SELECT A FROM Probe WHERE B < (SELECT count(*) FROM {_numbers(ENDLESS)})",
    "UPDATE": f"UPDATE Probe SET B = (SELECT count(*) FROM {_numbers(ENDLESS)})",
    "DELETE": f"DELETE FROM Probe WHERE B < (SELECT count(*) FROM {_numbers(ENDLESS)})",
    # begrenzt, damit ein kaputtes Limit hier nicht eine riesige Tabelle schreibt
    "INSERT-SELECT": f"INSERT INTO Probe SELECT 'q', x FROM {_numbers(3_000_000)}",
    "Lesen-des-Ergebnisses": f"SELECT x FROM {_numbers(3_000_000)}",
}
READING_ONLY = ("CTE", "Unterabfrage", "Unterabfrage-in-WHERE", "Lesen-des-Ergebnisses")


@pytest.mark.parametrize("endless", ENDLESS_STATEMENTS.values(), ids=ENDLESS_STATEMENTS.keys())
def test_endless_statement_is_aborted_by_the_time_limit(probe_db, monkeypatch, step_clock, endless):
    # Ausgabegrenzen aus dem Weg: Hier kann nur das Zeitlimit die Anfrage beenden
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_ROWS", 10**9)
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", 10**12)
    result = _run(probe_db, f"INSERT INTO Probe VALUES ('z', 3); {endless}", write=True)
    assert result == _timeout_result(2, 2, 20, write=True)
    assert _probe(probe_db) == PROBE_ROWS
    _assert_not_locked(probe_db)


@pytest.mark.parametrize("name", READING_ONLY)
def test_endless_reading_statement_is_aborted_by_the_time_limit(probe_db, monkeypatch, step_clock, name):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_ROWS", 10**9)
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", 10**12)
    assert _run(probe_db, f"SELECT 1; {ENDLESS_STATEMENTS[name]}") == _timeout_result(2, 2, 20)
    _assert_not_locked(probe_db)


def test_the_abort_can_hit_while_the_result_is_being_read(probe_db, monkeypatch, step_clock):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_ROWS", 10**9)
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", 10**12)
    cells = []
    real_cell = handlers._console_cell
    monkeypatch.setattr(handlers, "_console_cell", lambda value: cells.append(value) or real_cell(value))

    result = _run(probe_db, f"SELECT x FROM {_numbers(3_000_000)}")
    assert result == _timeout_result(1, 1, 20)
    assert 0 < len(cells) < 3_000_000          # Zeilen wurden gelesen, aber nicht alle
    _assert_not_locked(probe_db)


def test_deadline_passed_before_the_next_command_stops_before_running_it(probe_db, monkeypatch):
    # Uhr: Start, vor Befehl 1, vor Befehl 2 – dort ist die Frist (0 + 60) vorbei
    monkeypatch.setattr(handlers, "time", ScriptedClock(0, 0, 100))
    result = _run(probe_db, "CREATE TABLE Eins (X TEXT); CREATE TABLE Zwei (X TEXT); "
                            "CREATE TABLE Drei (X TEXT)", write=True)
    assert result == _timeout_result(2, 3, 60, write=True)
    names = _query(probe_db, "SELECT name FROM sqlite_master WHERE name IN ('Eins', 'Zwei', 'Drei')")
    assert names == []                         # auch Befehl 1 ist zurückgenommen: eine Transaktion für alle


def test_deadline_passed_before_the_next_reading_command_stops_before_running_it(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "time", ScriptedClock(0, 0, 100))
    assert _run(probe_db, "SELECT 1; SELECT 2; SELECT 3") == _timeout_result(2, 3, 60)


def test_deadline_passed_between_two_commands_rolls_back_the_first(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "time", ScriptedClock(0, 0, 100))
    result = _run(probe_db, "INSERT INTO Probe VALUES ('z', 3); INSERT INTO Probe VALUES ('q', 4)", write=True)
    assert result == _timeout_result(2, 2, 60, write=True)
    assert _probe(probe_db) == PROBE_ROWS


def test_deadline_passed_before_the_first_command_runs_nothing(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "time", ScriptedClock(0, 100))
    result = _run(probe_db, "CREATE TABLE Eins (X TEXT); INSERT INTO Probe VALUES ('z', 3)", write=True)
    assert result == _timeout_result(1, 2, 60, write=True)
    assert _query(probe_db, "SELECT name FROM sqlite_master WHERE name = 'Eins'") == []
    assert _probe(probe_db) == PROBE_ROWS


def test_reaching_the_deadline_exactly_is_not_exceeding_it(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "time", ScriptedClock(0, 0, 60))
    result = _run(probe_db, "INSERT INTO Probe VALUES ('z', 3); INSERT INTO Probe VALUES ('q', 4)", write=True)
    assert result == {"success_count": 2, "total": 2, "errors": [], "output": "", "rolled_back": False}
    assert _probe(probe_db) == PROBE_ROWS + [("z", 3), ("q", 4)]


def test_the_message_names_the_limit_in_force(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "time", ScriptedClock(0, 100))
    monkeypatch.setattr(handlers, "_CONSOLE_TIME_LIMIT_S", 7)
    assert _run(probe_db, "SELECT 1")["errors"] == [_timeout_error(1, 7)]


# Seit 2.3.11 liegt jeder Befehl des Schreibmodus in EINER Transaktion – auch Strukturbefehle (CREATE, ALTER, DROP).
# Bis 2.3.10 blieb vor dem Abbruch stehen, was Python nicht in seiner Transaktion hielt (DDL vor der ersten
# Datenänderung, Befehle vor einem COMMIT); die Meldung nannte das. Jetzt gibt es nichts mehr, was bleibt.
def test_structure_commands_before_the_abort_are_rolled_back_too(probe_db, step_clock):
    result = _run(probe_db, f"CREATE TABLE Neu (X TEXT); {ENDLESS_CTE}", write=True)
    assert result == _timeout_result(2, 2, 20, write=True)
    assert _query(probe_db, "SELECT name FROM sqlite_master WHERE name = 'Neu'") == []


def test_structure_commands_after_a_data_change_are_rolled_back_with_it(probe_db, step_clock):
    result = _run(probe_db, "CREATE TABLE zz1 (x); INSERT INTO zz1 VALUES (1); CREATE TABLE zz2 (x); "
                            f"{ENDLESS_CTE}", write=True)
    assert result == _timeout_result(4, 4, 20, write=True)
    assert _query(probe_db, "SELECT name FROM sqlite_master WHERE name IN ('zz1', 'zz2')") == []


@pytest.mark.parametrize("command", ["COMMIT", "BEGIN", "BEGIN IMMEDIATE", "SAVEPOINT a", "RELEASE a", "ROLLBACK"])
def test_the_user_cannot_keep_changes_before_the_abort_with_transaction_commands(probe_db, step_clock, command):
    """Bis 2.3.10 ließ ein COMMIT vor dem Abbruch die Änderungen davor stehen. Jetzt ist es gesperrt: Die Anfrage endet
    dort, und nichts steht."""
    result = _run(probe_db, f"INSERT INTO Probe VALUES ('z', 3); {command}; "
                            f"INSERT INTO Probe VALUES ('q', 4); {ENDLESS_CTE}", write=True)
    assert result == denied(True, number=2, total=4)
    assert _probe(probe_db) == PROBE_ROWS
    _assert_not_locked(probe_db)


def test_commands_after_the_abort_do_not_run(probe_db, step_clock):
    result = _run(probe_db, f"{ENDLESS_CTE}; CREATE TABLE Danach (X TEXT); INSERT INTO Probe VALUES ('z', 3)",
                  write=True)
    assert result == _timeout_result(1, 3, 20, write=True)
    assert _query(probe_db, "SELECT name FROM sqlite_master WHERE name = 'Danach'") == []
    assert _probe(probe_db) == PROBE_ROWS


# ── Teil 1: der Wächter ──────────────────────────────────────────────────────
# Eine teure Funktion je Zeile: 40 Zeilen zu je rund 50 ms in einer eingebauten Funktion (``instr`` sucht 50001 Zeichen in 100000; das ``x - x``
# hindert SQLite, den Ausdruck einmal vorab zu rechnen). Ohne Wächter liefe das rund zwei Sekunden durch – in so wenigen VM-Schritten
# (rund 500), dass auch der Fortschrittshandler (alle 1000) nie zum Zug kommt.
SLOW_ROWS = ("SELECT count(instr(printf('%.*c', 100000 + x - x, 'a'), printf('%.*c', 50000, 'a') || 'b')) "
             f"FROM {_numbers(40)}")
WATCHDOG_LIMIT = 0.3


@pytest.fixture
def seen(monkeypatch):
    """Was die Konsole mit ihrer Verbindung tut: ``interrupts`` (Zeitpunkt jedes ``Connection.interrupt``) und ``steps`` (die Schrittzahl jedes
    ``set_progress_handler``)."""
    record = SimpleNamespace(interrupts=[], steps=[])

    class Recording(sqlite3.Connection):
        def interrupt(self):
            record.interrupts.append(time.perf_counter())
            super().interrupt()

        def set_progress_handler(self, handler, n):
            record.steps.append(n)
            super().set_progress_handler(handler, n)

    real_connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: real_connect(*args, factory=Recording, **kwargs))
    return record


def _running_timers():
    """Die Timer der Wächter, die noch laufen (nur ihre: andere Timer des Prozesses, auch die der Tests selbst, zählen nicht)."""
    return [thread for thread in threading.enumerate()
            if isinstance(thread, threading.Timer) and isinstance(getattr(thread.function, "__self__", None), handlers._ConsoleWatchdog)]


def _assert_nothing_logged():
    folder = userctx.user_data_dir()
    assert not any(os.path.exists(os.path.join(folder, name)) for name in ("sql_operations.log", "sql_operations.sql"))


@pytest.mark.parametrize("write", [False, True], ids=["lesend", "schreibend"])
def test_a_slow_function_per_row_is_cut_off_by_the_watchdog_near_the_limit(probe_db, monkeypatch, seen, write):
    monkeypatch.setattr(handlers, "_CONSOLE_TIME_LIMIT_S", WATCHDOG_LIMIT)
    first = "INSERT INTO Probe VALUES ('z', 3)" if write else "SELECT 1"
    start = time.perf_counter()
    result = _run(probe_db, f"{first}; {SLOW_ROWS}", write)
    elapsed = time.perf_counter() - start

    assert result == _timeout_result(2, 2, WATCHDOG_LIMIT, write)           # derselbe feste Satz und dasselbe Verhalten wie beim Handler
    assert WATCHDOG_LIMIT - 0.05 <= elapsed < 1.5                          # nahe am Limit, nicht erst nach allen 40 Zeilen
    assert len(seen.interrupts) == 1                                       # der Wächter war es, nicht der Handler
    assert _probe(probe_db) == PROBE_ROWS                                  # im Schreibmodus ist nichts geschrieben …
    _assert_nothing_logged()                                               # … und nichts protokolliert
    _assert_not_locked(probe_db)


def test_the_next_request_runs_normally_after_the_watchdog_cut_one_off(probe_db, monkeypatch, seen):
    monkeypatch.setattr(handlers, "_CONSOLE_TIME_LIMIT_S", WATCHDOG_LIMIT)
    assert _run(probe_db, SLOW_ROWS, write=True) == _timeout_result(1, 1, WATCHDOG_LIMIT, write=True)
    assert len(seen.interrupts) == 1 and not _running_timers()

    monkeypatch.setattr(handlers, "_CONSOLE_TIME_LIMIT_S", 60)
    done = _run(probe_db, "INSERT INTO Probe VALUES ('n', 4); SELECT A FROM Probe ORDER BY B", write=True)
    assert done == {"success_count": 2, "total": 2, "errors": [], "output": "A\nx\ny\nn", "rolled_back": False}
    time.sleep(WATCHDOG_LIMIT + 0.1)                                       # länger als das Limit der ersten Anfrage
    assert len(seen.interrupts) == 1                                       # kein verspäteter Aufruf
    _assert_not_locked(probe_db)


@pytest.mark.parametrize("write", [False, True], ids=["lesend", "schreibend"])
def test_a_request_that_ends_in_time_leaves_no_timer_and_no_late_interrupt(probe_db, monkeypatch, seen, write):
    monkeypatch.setattr(handlers, "_CONSOLE_TIME_LIMIT_S", 0.2)
    assert _run(probe_db, "SELECT 1", write)["errors"] == []
    assert _run(probe_db, "SELECT A FROM Probe; SELEKT 1", write)["success_count"] == (0 if write else 1)     # ein Fehler im Befehl lässt ihn auch nicht stehen
    assert not _running_timers()
    time.sleep(0.4)                                                        # länger als das Limit: ein vergessener Timer träfe jetzt eine geschlossene Verbindung
    assert seen.interrupts == []


@pytest.mark.parametrize("write", [False, True], ids=["lesend", "schreibend"])
def test_the_watchdog_is_stopped_after_an_unexpected_error_too(probe_db, monkeypatch, seen, write):
    def boom(cursor):
        raise RuntimeError("kaputt")

    monkeypatch.setattr(handlers, "_CONSOLE_TIME_LIMIT_S", 0.2)
    monkeypatch.setattr(handlers, "_console_result_lines", boom)
    assert _run(probe_db, "SELECT 1", write)["errors"][0] == INTERNAL_ERROR
    assert not _running_timers()
    time.sleep(0.4)
    assert seen.interrupts == []


def test_the_watchdog_is_stopped_when_the_deadline_check_ends_the_request_first(probe_db, monkeypatch, seen):
    monkeypatch.setattr(handlers, "time", ScriptedClock(0, 0, 100))
    assert _run(probe_db, "SELECT 1; SELECT 2") == _timeout_result(2, 2, 60)
    assert not _running_timers() and seen.interrupts == []


def test_the_progress_handler_runs_every_thousand_steps_and_goes_when_the_request_ends(probe_db, seen):
    assert handlers._CONSOLE_PROGRESS_STEPS == 1000
    _run(probe_db, "SELECT 1")
    _run(probe_db, "INSERT INTO Probe VALUES ('z', 3)", write=True)
    assert seen.steps == [1000, 1000, 0]                                   # lesend: nur gesetzt (die Verbindung schließt); schreibend: gesetzt, vor dem COMMIT abgelegt


class _FakeConnection:
    def __init__(self):
        self.interrupted = threading.Event()
        self.calls = 0

    def interrupt(self):
        self.calls += 1
        self.interrupted.set()


def test_the_watchdog_interrupts_after_the_time_and_names_the_reason_first():
    connection, state = _FakeConnection(), {"abort": None}
    with handlers._ConsoleWatchdog(connection, 0.05, state):
        assert connection.interrupted.wait(5)
        assert state["abort"] == "time"
    assert connection.calls == 1


def test_the_watchdog_never_interrupts_after_its_block():
    connection, state = _FakeConnection(), {"abort": None}
    with handlers._ConsoleWatchdog(connection, 0.05, state):
        pass
    time.sleep(0.2)
    assert connection.calls == 0 and state["abort"] is None
    assert not _running_timers()


def test_leaving_the_block_waits_for_an_interrupt_in_progress_and_none_follows():
    """Der Timer läuft gerade ab, der Block endet im selben Augenblick: ``__exit__`` wartet, bis der Aufruf fertig ist – danach kommt keiner mehr."""
    inside, release, trace = threading.Event(), threading.Event(), []

    class Slow:
        def interrupt(self):
            trace.append("start")
            inside.set()
            release.wait(5)
            trace.append("ende")

    watchdog = handlers._ConsoleWatchdog(Slow(), 0.01, {"abort": None})
    watchdog.__enter__()
    assert inside.wait(5)                                                  # abgelaufen und mitten im Aufruf
    threading.Timer(0.1, release.set).start()
    watchdog.__exit__(None, None, None)
    assert trace == ["start", "ende"]                                      # ``__exit__`` hat auf den Aufruf gewartet
    assert not _running_timers()


# ── Teil 1: ohne Überschreitung bleibt alles wie vorher ──────────────────────
def test_without_overrun_reading_commands_run_and_errors_are_per_command(probe_db):
    result = _run(probe_db, "SELECT 1 AS a; SELEKT 1; SELECT A FROM Probe WHERE B > 1 ORDER BY B; SELECT 2 AS b")
    assert result == {"success_count": 3, "total": 4, "output": "a\n1\nA\ny\nb\n2",
                      "errors": ['Befehl 2: near "SELEKT": syntax error']}


def test_without_overrun_writing_commands_run_and_commit_and_an_error_undoes_them(probe_db):
    done = _run(probe_db, "INSERT INTO Probe VALUES ('z', 3); INSERT INTO Probe VALUES ('q', 4); "
                          "SELECT A FROM Probe WHERE B > 2 ORDER BY B", write=True)
    assert done == {"success_count": 3, "total": 3, "output": "A\nz\nq", "errors": [], "rolled_back": False}
    assert _probe(probe_db) == PROBE_ROWS + [("z", 3), ("q", 4)]

    failed = _run(probe_db, "INSERT INTO Probe VALUES ('w', 5); SELEKT 1; INSERT INTO Probe VALUES ('v', 6)",
                  write=True)
    assert failed == {"success_count": 0, "total": 3, "output": "", "rolled_back": True,
                      "errors": ['Befehl 2: near "SELEKT": syntax error', NOTHING_CHANGED]}
    assert _probe(probe_db) == PROBE_ROWS + [("z", 3), ("q", 4)]


def test_an_error_raised_while_reading_a_row_is_a_normal_error_not_a_timeout(probe_db):
    result = _run(probe_db, "SELECT 1 AS a; "
                            "SELECT abs(x) FROM (SELECT 1 AS x UNION ALL SELECT -9223372036854775808); "
                            "SELECT 2 AS b")
    assert result["errors"] == ["Befehl 2: integer overflow"]
    assert result["success_count"] == 2                     # der Befehl mit dem Lesefehler zählt nicht als Erfolg
    assert result["output"].endswith("b\n2")


def test_an_error_raised_while_reading_a_row_undoes_the_request_while_writing(probe_db):
    result = _run(probe_db, "INSERT INTO Probe VALUES ('z', 3); "
                            "SELECT abs(x) FROM (SELECT 1 AS x UNION ALL SELECT -9223372036854775808); "
                            "INSERT INTO Probe VALUES ('q', 4)", write=True)
    assert result["errors"] == ["Befehl 2: integer overflow", NOTHING_CHANGED]
    assert (result["success_count"], result["rolled_back"]) == (0, True)
    assert _probe(probe_db) == PROBE_ROWS


FAILING_WITH_INTERRUPTED = [
    pytest.param("SELECT * FROM interrupted", id="Tabelle"),
    pytest.param("SELECT interrupted FROM Probe", id="Spalte"),
    pytest.param("SELECT interrupted(1)", id="Funktion"),
]


@pytest.mark.parametrize("failing", FAILING_WITH_INTERRUPTED)
def test_an_error_text_with_interrupted_is_no_timeout_while_the_deadline_has_not_passed(probe_db, failing):
    result = _run(probe_db, f"SELECT 1; SELECT 3 AS c; {failing}; SELECT 2")
    assert result["success_count"] == 3
    assert result["total"] == 4
    assert len(result["errors"]) == 1
    assert result["errors"][0].startswith("Befehl 3: ")
    assert "interrupted" in result["errors"][0] and "Zeitlimit" not in result["errors"][0]
    assert result["output"] == "1\n1\nc\n3\n2\n2"


@pytest.mark.parametrize("failing", FAILING_WITH_INTERRUPTED)
def test_an_error_text_with_interrupted_ends_the_request_while_writing_but_is_no_timeout(probe_db, failing):
    result = _run(probe_db, f"CREATE TABLE zz3 (x); INSERT INTO zz3 VALUES (1); {failing}; SELECT 2", write=True)
    assert (result["success_count"], result["total"], result["rolled_back"]) == (0, 4, True)
    assert len(result["errors"]) == 2 and result["errors"][1] == NOTHING_CHANGED
    assert result["errors"][0].startswith("Befehl 3: ")
    assert "interrupted" in result["errors"][0] and "Zeitlimit" not in result["errors"][0]
    assert _query(probe_db, "SELECT name FROM sqlite_master WHERE name = 'zz3'") == []        # alles zurückgenommen


def test_the_table_called_interrupted_is_simply_missing(probe_db):
    assert _run(probe_db, "SELECT * FROM interrupted")["errors"] == ["Befehl 1: no such table: interrupted"]


def test_the_console_page_names_the_time_limit_in_force(probe_db):
    """Der Hinweis über dem Eingabefeld darf nicht von der Grenze abweichen, die tatsächlich gilt."""
    html = PageAbout(probe_db)
    assert 'id="sql_input"' in html
    assert f"Zeitgrenze je Anfrage: {handlers._CONSOLE_TIME_LIMIT_S} Sekunden" in html


# ── Teil 1: HTTP ─────────────────────────────────────────────────────────────
def test_http_endless_cte_returns_the_error_and_the_server_keeps_answering(server_port, auto_login,
                                                                           monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_TIME_LIMIT_S", 1)
    db = auto_login.db
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        con.execute("CREATE TABLE Probe (A TEXT, B INTEGER)")
        con.commit()

    start = time.perf_counter()
    resp = _post_sql(server_port, f"INSERT INTO Probe VALUES ('z', 3); {ENDLESS_CTE}", auto_login, write=True)
    assert time.perf_counter() - start < 5
    assert resp.status == 200
    assert resp.headers["Content-Type"].startswith("application/json")
    assert json.loads(resp.text) == _timeout_result(2, 2, 1, write=True)
    assert _query(db, "SELECT COUNT(*) FROM Probe") == [(0,)]

    resp = _post_sql(server_port, "INSERT INTO Probe VALUES ('n', 4); SELECT A FROM Probe", auto_login,
                     write=True)
    assert resp.status == 200                                # zweite Anfrage: keine Sperre, normale Antwort
    assert json.loads(resp.text) == {"success_count": 2, "total": 2, "errors": [], "output": "A\nn",
                                     "rolled_back": False}
    assert get(server_port, "/miscellaneous").status == 200


# ── Teil 2: Größe einzelner Werte ────────────────────────────────────────────
@requires_setlimit
@pytest.mark.parametrize("sql", [
    pytest.param("SELECT zeroblob(2000)", id="zeroblob"),
    pytest.param("SELECT length(zeroblob(2000))", id="length-zeroblob"),
    pytest.param("SELECT length(randomblob(2000))", id="randomblob"),
    pytest.param("SELECT hex(randomblob(600))", id="hex-randomblob"),
    pytest.param("SELECT length(hex(zeroblob(600)))", id="hex-zeroblob"),
    pytest.param(f"SELECT group_concat(hex(zeroblob(300)), ',') FROM {_numbers(3)}", id="group_concat"),
])
def test_value_over_the_limit_is_an_error_for_that_command(plain_db, monkeypatch, sql):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_VALUE_BYTES", 1000)
    result = _run(plain_db, f"{sql}; SELECT 1")
    assert result == {"success_count": 1, "total": 2, "output": "1\n1",     # nur das SELECT 1
                      "errors": ["Befehl 1: string or blob too big"]}
    assert _probe(plain_db) == PROBE_ROWS

    monkeypatch.setattr(handlers, "_CONSOLE_MAX_VALUE_BYTES", 100_000)  # Kontrolle: mit mehr Platz läuft es
    assert _run(plain_db, sql)["errors"] == []


@requires_setlimit
def test_insert_of_a_value_over_the_limit_ends_the_request_while_writing(plain_db, monkeypatch):
    sql = "INSERT INTO Probe VALUES (hex(randomblob(600)), 9)"
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_VALUE_BYTES", 1000)
    result = _run(plain_db, f"{sql}; SELECT 1", write=True)
    assert result == {"success_count": 0, "total": 2, "output": "", "rolled_back": True,
                      "errors": ["Befehl 1: string or blob too big", NOTHING_CHANGED]}
    assert _probe(plain_db) == PROBE_ROWS

    monkeypatch.setattr(handlers, "_CONSOLE_MAX_VALUE_BYTES", 100_000)  # Kontrolle: mit mehr Platz läuft es
    assert _run(plain_db, sql, write=True)["errors"] == []


@requires_setlimit
@pytest.mark.parametrize("sql, length", [
    pytest.param("SELECT length(zeroblob(1000))", 1000, id="zeroblob-genau-an-der-Grenze"),
    pytest.param("SELECT length(randomblob(1000))", 1000, id="randomblob-genau-an-der-Grenze"),
    pytest.param("SELECT length(hex(randomblob(400)))", 800, id="hex-knapp-darunter"),
    pytest.param("SELECT length(group_concat(hex(zeroblob(100)), ',')) "
                 f"FROM {_numbers(4)}", 4 * 200 + 3, id="group_concat-knapp-darunter"),
])
def test_value_up_to_the_limit_still_works(plain_db, monkeypatch, sql, length):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_VALUE_BYTES", 1000)
    result = _run(plain_db, sql)
    assert result["errors"] == []
    assert result["output"].split("\n")[1] == str(length)


@requires_setlimit
def test_one_byte_over_the_limit_fails(plain_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_VALUE_BYTES", 1000)
    for sql in ("SELECT length(zeroblob(1001))", "SELECT length(randomblob(1001))"):
        result = _run(plain_db, sql)
        assert (result["success_count"], result["errors"]) == (0, ["Befehl 1: string or blob too big"]), sql


@requires_setlimit
def test_stored_value_over_the_limit_cannot_be_read_but_does_not_stop_the_others(plain_db, monkeypatch):
    with contextlib.closing(sqlite3.connect(plain_db.db_name)) as con:
        con.execute("INSERT INTO Probe VALUES (?, 3)", ("g" * 5000,))
        con.commit()
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_VALUE_BYTES", 1000)
    result = _run(plain_db, "SELECT A FROM Probe WHERE B = 3; SELECT A FROM Probe WHERE B < 3 ORDER BY B; "
                            "SELECT B FROM Probe WHERE B = 3")
    # die kleine Spalte derselben Zeile (Befehl 3) lässt sich lesen
    assert result == {"success_count": 2, "total": 3, "output": "A\nx\ny\nB\n3",
                      "errors": ["Befehl 1: string or blob too big"]}


@requires_setlimit
def test_the_production_value_limit_stops_a_gigabyte_blob_quickly(probe_db):
    limit = handlers._CONSOLE_MAX_VALUE_BYTES
    start = time.perf_counter()
    for sql in ("SELECT zeroblob(1000000000)", "SELECT length(zeroblob(1000000000))",
                f"SELECT length(zeroblob({limit + 1}))", f"SELECT hex(randomblob({limit}))"):
        result = _run(probe_db, sql)
        assert result["success_count"] == 0 and "too big" in result["errors"][0], sql
        assert result["output"] == "", sql
    assert time.perf_counter() - start < 3

    fits = _run(probe_db, f"SELECT length(zeroblob({limit})) AS n")        # genau an der Grenze geht
    assert (fits["errors"], fits["output"]) == ([], f"n\n{limit}")


# ── Teil 2: Spalten ──────────────────────────────────────────────────────────
def _select_columns(n):
    return "SELECT " + ", ".join(f"{i} AS c{i}" for i in range(n))


def _create_table_columns(name, n):
    return f"CREATE TABLE {name} (" + ", ".join(f"c{i} INTEGER" for i in range(n)) + ")"


@requires_setlimit
@pytest.mark.parametrize("limit", [None, 8], ids=["Grenze-der-App", "klein-gesetzt"])
def test_result_with_more_columns_than_the_limit_is_an_error(plain_db, monkeypatch, limit):
    if limit is not None:
        monkeypatch.setattr(handlers, "_CONSOLE_MAX_COLUMNS", limit)
    limit = handlers._CONSOLE_MAX_COLUMNS

    fits = _run(plain_db, _select_columns(limit))
    assert fits["errors"] == []
    assert fits["output"].split("\n")[0].split(";") == [f"c{i}" for i in range(limit)]

    result = _run(plain_db, f"{_select_columns(limit + 1)}; SELECT 1")
    assert result == {"success_count": 1, "total": 2, "output": "1\n1",
                      "errors": ["Befehl 1: too many columns in result set"]}


@requires_setlimit
@pytest.mark.parametrize("limit", [None, 8], ids=["Grenze-der-App", "klein-gesetzt"])
def test_table_with_more_columns_than_the_limit_cannot_be_created_or_extended(plain_db, monkeypatch, limit):
    if limit is not None:
        monkeypatch.setattr(handlers, "_CONSOLE_MAX_COLUMNS", limit)
    limit = handlers._CONSOLE_MAX_COLUMNS

    assert _run(plain_db, f"{_create_table_columns('Breit', limit)}", write=True)["errors"] == []
    too_wide = _run(plain_db, f"{_create_table_columns('Zubreit', limit + 1)}", write=True)
    assert too_wide["errors"] == ["Befehl 1: too many columns on Zubreit", NOTHING_CHANGED]
    extended = _run(plain_db, "ALTER TABLE Breit ADD COLUMN extra INTEGER", write=True)
    assert extended["errors"][0].startswith("Befehl 1: too many columns on ")
    assert extended["errors"][1:] == [NOTHING_CHANGED]
    names = _query(plain_db, "SELECT name FROM sqlite_master WHERE name IN ('Breit', 'Zubreit')")
    assert names == [("Breit",)]
    assert len(_query(plain_db, "PRAGMA table_info(Breit)")) == limit


@requires_setlimit
def test_a_row_holds_at_most_value_limit_times_column_limit(plain_db, monkeypatch):
    """Python holt eine Ergebniszeile ganz, bevor die Ausgabegrenze prüfen kann: Erst Wert- ×
    Spaltengrenze begrenzt, was eine einzelne Zeile an Speicher belegt."""
    # Mindestens 5 Spalten: so breit ist sqlite_master, dessen Zeilen SQLite beim Einlesen des
    # Schemas gegen dieselbe Grenze prüft.
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_VALUE_BYTES", 2001)
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_COLUMNS", 6)
    cell = "hex(zeroblob(1000))"                           # 2000 Zeichen, die Zuordnung braucht 2001

    widest = _run(plain_db, "SELECT " + ", ".join([cell] * 6))
    assert widest["errors"] == []
    assert len(widest["output"].split("\n")[1]) == 6 * 2000 + 5        # sechs Werte, fünf Semikolons

    too_many = _run(plain_db, "SELECT " + ", ".join([cell] * 7))
    assert too_many["errors"] == ["Befehl 1: too many columns in result set"]
    too_big = _run(plain_db, "SELECT " + ", ".join(["hex(zeroblob(1001))"] + [cell] * 5))
    assert too_big["errors"] == ["Befehl 1: string or blob too big"]


def test_every_table_of_the_app_can_be_read_in_full_width(probe_db):
    """Die Grenzen dürfen die Konsole für die App-Tabellen nicht unbrauchbar machen."""
    tables = [name for (name,) in _query(probe_db, "SELECT name FROM sqlite_master WHERE type = 'table'")]
    assert "Bookings" in tables and "Invoices" in tables
    failed = {}
    for table in tables:
        result = _run(probe_db, f'SELECT * FROM "{table}" LIMIT 1')
        if result["errors"]:
            failed[table] = result["errors"]
    assert failed == {}


def test_the_limits_are_not_loosened():
    assert 0 < handlers._CONSOLE_TIME_LIMIT_S <= 60
    assert 0 < handlers._CONSOLE_PROGRESS_STEPS <= 1000
    assert 0 < handlers._CONSOLE_MAX_VALUE_BYTES <= 2_000_000
    assert 0 < handlers._CONSOLE_MAX_COLUMNS <= 250
    assert 0 < handlers._CONSOLE_MAX_OUTPUT_ROWS <= 200_000
    assert 0 < handlers._CONSOLE_MAX_OUTPUT_BYTES <= 20_000_000
    assert 0 < handlers._CONSOLE_MAX_ERROR_CHARS <= 2000


# ── Teil 3: Ausgabegrenzen ───────────────────────────────────────────────────
def test_exactly_the_row_limit_is_not_truncated_one_more_row_is(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_ROWS", 5)
    full = _run(probe_db, f"SELECT x FROM {_numbers(4)}")           # Kopf + 4 Zeilen = 5 Zeilen
    assert full["output"] == "x\n1\n2\n3\n4"
    assert full["output"].count(NOTE_START) == 0

    cut = _run(probe_db, f"SELECT x FROM {_numbers(5)}")            # Kopf + 5 Zeilen = 6 Zeilen
    lines = cut["output"].split("\n")
    assert lines[:5] == ["x", "1", "2", "3", "4"]
    assert lines[5] == "… Ausgabe gekürzt (mehr als 5 Zeilen bzw. 20 MB) – bitte mit WHERE oder LIMIT eingrenzen"
    assert len(lines) == 6
    assert (cut["success_count"], cut["total"], cut["errors"]) == (1, 1, [])


def test_the_row_limit_counts_headers_and_spans_several_selects(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_ROWS", 5)
    result = _run(probe_db, "SELECT 1; SELECT 2; SELECT 3")
    lines = result["output"].split("\n")
    assert lines[:5] == ["1", "1", "2", "2", "3"]     # Kopf des dritten passt, seine Zeile nicht mehr
    assert lines[5].startswith(NOTE_START) and len(lines) == 6
    assert (result["success_count"], result["total"]) == (3, 3)


# Zeilen 'x' (Kopf), 'ä' (2 Bytes), '€' (3), '😀' (4) – dazu je ein Zeilenumbruch, in der JSON-Antwort ``\\n`` (2 Bytes): 3, 4, 5, 6 Bytes
MULTIBYTE = "SELECT x FROM (SELECT 'ä' AS x UNION ALL SELECT '€' UNION ALL SELECT '😀')"


@pytest.mark.parametrize("limit, kept", [
    pytest.param(18, ["x", "ä", "€", "😀"], id="genau-die-Summe"),
    pytest.param(17, ["x", "ä", "€"], id="ein-Byte-zu-wenig"),
    pytest.param(12, ["x", "ä", "€"], id="bis-zum-Euro-Zeichen"),
    pytest.param(11, ["x", "ä"], id="ein-Byte-weniger-als-bis-zum-Euro-Zeichen"),
    pytest.param(3, ["x"], id="nur-der-Kopf"),
    pytest.param(2, [], id="nicht-mal-der-Kopf"),
])
def test_the_byte_limit_counts_utf8_bytes_and_the_json_newline_exactly(probe_db, monkeypatch, limit, kept):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", limit)
    result = _run(probe_db, MULTIBYTE)
    lines = result["output"].split("\n") if result["output"] else []
    if kept == ["x", "ä", "€", "😀"]:
        assert lines == kept                                        # nichts gekürzt, keine Hinweiszeile
    else:
        assert lines[:-1] == kept
        assert lines[-1] == (f"… Ausgabe gekürzt (mehr als 200000 Zeilen bzw. {limit} Bytes) "
                             "– bitte mit WHERE oder LIMIT eingrenzen")
    assert (result["success_count"], result["errors"]) == (1, [])


# Was die JSON-Antwort für ein Zeichen trägt: ein Steuerzeichen sechs Bytes (``\\u0001``), ``"``, ``\\`` und der Tabulator zwei – nicht eines
ESCAPED = "SELECT x FROM (SELECT char(1) AS x UNION ALL SELECT '\"' UNION ALL SELECT '\\' UNION ALL SELECT char(9))"
# Länge in der Antwort plus der Zeilenumbruch (2): Kopf „x“ 3, dann 8, 4, 4, 4 – zusammen 3, 11, 15, 19, 23


@pytest.mark.parametrize("limit, kept", [
    pytest.param(23, ["x", "\x01", '"', "\\", "\t"], id="genau-die-Summe"),
    pytest.param(22, ["x", "\x01", '"', "\\"], id="ein-Byte-zu-wenig"),
    pytest.param(19, ["x", "\x01", '"', "\\"], id="bis-zum-Rueckstrich"),
    pytest.param(18, ["x", "\x01", '"'], id="ein-Byte-weniger-als-bis-zum-Rueckstrich"),
    pytest.param(11, ["x", "\x01"], id="bis-zum-Steuerzeichen"),
    pytest.param(10, ["x"], id="ein-Byte-weniger-als-bis-zum-Steuerzeichen"),
    pytest.param(2, [], id="nicht-mal-der-Kopf"),
])
def test_the_byte_limit_counts_what_the_json_answer_carries_for_control_characters_and_quotes(probe_db, monkeypatch, limit, kept):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", limit)
    result = _run(probe_db, ESCAPED)
    lines = result["output"].split("\n") if result["output"] else []
    if len(kept) == 5:
        assert lines == kept                                        # nichts gekürzt, keine Hinweiszeile
    else:
        assert lines[:-1] == kept and lines[-1].startswith(NOTE_START)
    assert (result["success_count"], result["errors"]) == (1, [])


def test_a_response_of_control_characters_stays_within_the_byte_limit(probe_db, monkeypatch):
    """Zehn Steuerzeichen je Zeile: roh 10 Bytes, in der Antwort 60. Gezählt wird das, was gesendet wird – die Ausgabe in der Antwort bleibt
    unter der Grenze."""
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", 1000)
    result = _run(probe_db, f"SELECT printf('%.*c', 10, char(1)) AS v FROM {_numbers(200)}")
    lines = result["output"].split("\n")
    assert lines[-1].startswith(NOTE_START)
    assert len(lines) == 1 + 16 + 1                                 # Kopf (3 Bytes) und 16 Zeilen zu 62 Bytes = 995; die 17. brächte 1057
    sent = json.dumps("\n".join(lines[:-1]), ensure_ascii=False).encode("utf-8")
    assert len(sent) - 2 <= 1000                                    # ohne die Anführungszeichen des JSON-Textes


@pytest.mark.parametrize("text", [
    pytest.param("", id="leer"),
    pytest.param("abc;def", id="ASCII"),
    pytest.param("Käse für 5 € – 😀", id="Umlaute-und-mehr-als-ein-Byte"),
    pytest.param("".join(chr(code) for code in range(0x20)), id="alle-Steuerzeichen"),
    pytest.param("a\"b\\c\nd\te\rf\x08g\x0ch", id="Anfuehrungszeichen-Rueckstrich-und-Kurzformen"),
    pytest.param("\x7f\x80\x85\u2028\u2029\ufeff", id="nicht-maskiert-in-JSON"),
    pytest.param("x" * 2_500_000, id="ueber-mehrere-Stuecke"),
    pytest.param("\x01" * 1_000_001, id="Steuerzeichen-ueber-die-Stueckgrenze"),
    pytest.param("ä" * 1_000_000 + "\"", id="Zeichen-am-Ende-des-Stuecks"),
])
def test_json_size_is_what_the_answer_carries(text):
    """``_console_json_size`` ist die Länge des Wertes, wie ``json.dumps`` mit den Einstellungen der Antwort ihn schreibt (UTF-8, ohne die zwei
    Anführungszeichen) – nie weniger als roh."""
    answer = json.dumps({"output": text}, ensure_ascii=False).encode("utf-8")
    assert handlers._console_json_size(text) == len(answer) - len(b'{"output": ""}')
    assert handlers._console_json_size(text) >= len(text.encode("utf-8"))


# ── Teil 3b: Fehlertexte zählen zur Grenze der Antwort ───────────────────────
def _no_such_table(length):
    """Ein Befehl, dessen Fehlertext den ganzen Namen nennt – so lang wie der Name: ``Befehl 1: no such table: aaa…``."""
    return f'SELECT * FROM "{"a" * length}"'


ERROR_START = "Befehl 1: no such table: "                       # 25 Zeichen


def test_an_error_text_is_cut_to_the_limit_and_ends_with_an_ellipsis(plain_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_ERROR_CHARS", 40)
    result = _run(plain_db, _no_such_table(200))
    assert result["errors"] == [ERROR_START + "a" * 14 + "…"] and len(result["errors"][0]) == 40
    assert (result["success_count"], result["total"], result["output"]) == (0, 1, "")


@pytest.mark.parametrize("name_length, kept", [
    pytest.param(14, True, id="ein-Zeichen-unter-der-Grenze"),
    pytest.param(15, True, id="genau-die-Grenze"),
    pytest.param(16, False, id="ein-Zeichen-darueber"),
])
def test_an_error_text_of_exactly_the_limit_stays_and_one_more_character_is_cut(plain_db, monkeypatch, name_length, kept):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_ERROR_CHARS", 40)
    (entry,) = _run(plain_db, _no_such_table(name_length))["errors"]
    assert (entry == ERROR_START + "a" * name_length) is kept
    assert len(entry) <= 40 and (kept or entry == ERROR_START + "a" * 14 + "…")


def test_every_entry_of_the_error_list_is_cut_not_only_the_first(plain_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_ERROR_CHARS", 40)
    result = _run(plain_db, "; ".join(_no_such_table(300) for _ in range(5)))
    assert len(result["errors"]) == 5 and all(len(entry) == 40 and entry.endswith("a…") for entry in result["errors"])


def test_the_limit_of_the_app_is_2000_characters(plain_db):
    assert handlers._CONSOLE_MAX_ERROR_CHARS == 2000
    (entry,) = _run(plain_db, _no_such_table(5000))["errors"]
    assert len(entry) == 2000 and entry.startswith(ERROR_START + "aaa") and entry.endswith("a…")
    (kept,) = _run(plain_db, _no_such_table(2000 - len(ERROR_START)))["errors"]             # genau 2000 Zeichen: unverändert
    assert len(kept) == 2000 and not kept.endswith("…")


def test_a_failure_while_writing_is_cut_as_well(plain_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_ERROR_CHARS", 120)                 # der feste Satz „Nichts wurde geändert …“ (95 Zeichen) bleibt ganz
    result = _run(plain_db, f"INSERT INTO Probe VALUES ('z', 3); {_no_such_table(300)}", write=True)
    assert result["errors"] == ["Befehl 2: no such table: " + "a" * 94 + "…", NOTHING_CHANGED] and result["rolled_back"] is True
    assert len(result["errors"][0]) == 120 and len(NOTHING_CHANGED) == 95
    assert _probe(plain_db) == PROBE_ROWS                                                    # nichts blieb


def test_the_answer_cuts_every_error_whatever_its_source(monkeypatch):
    """Auch ein Fehler, der nicht aus einem Befehl kommt (Fehlschlag beim Festschreiben, beim Starten des Schreibmodus), steht höchstens so lang in der Antwort."""
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_ERROR_CHARS", 40)
    result = handlers._console_result(0, 1, ["x" * 500, "kurz"], "", rolled_back=True)
    assert result["errors"] == ["x" * 39 + "…", "kurz"] and result["rolled_back"] is True


def _error_size(entry):
    """Die Bytes, die ein Eintrag der Fehlerliste in der JSON-Antwort belegt: sein Text, die zwei Anführungszeichen und das ``, `` der Liste."""
    return handlers._console_json_size(entry) + 4


def test_the_size_of_an_error_entry_is_what_the_json_answer_carries():
    entries = ["Befehl 1: kurz", "Befehl 2: Käse für 5 € 😀", "Befehl 3: \x01\"\\\n"]
    assert sum(_error_size(entry) for entry in entries) == len(json.dumps(entries, ensure_ascii=False).encode("utf-8"))


@pytest.mark.parametrize("spare, kept", [
    pytest.param(0, 3, id="genau-die-Summe"),
    pytest.param(-1, 2, id="ein-Byte-zu-wenig"),
    pytest.param(45, 3, id="fast-Platz-fuer-einen-weiteren"),
])
def test_the_bytes_of_the_errors_count_into_the_limit_of_the_output(plain_db, monkeypatch, spare, kept):
    """Zehn Fehler zu je 42 Bytes (39 Zeichen und „…“ zu 3 Bytes) plus 4 für die Liste: Die Grenze der Antwort lässt so viele zu, wie hineinpassen – der Rest steht
    in der Zeile „… n weitere Fehler“."""
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_ERROR_CHARS", 40)
    sizes = [_error_size(ERROR_START.replace("1", str(i)) + "a" * 14 + "…") for i in range(1, 11)]
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", sum(sizes[:3]) + spare)
    result = _run(plain_db, "; ".join(_no_such_table(200) for _ in range(10)))
    assert len(result["errors"]) == kept + 1 and result["errors"][-1] == f"… {10 - kept} weitere Fehler"
    assert result["errors"][0].startswith("Befehl 1: ") and (result["success_count"], result["total"]) == (0, 10)
    assert len(json.dumps(result["errors"][:kept], ensure_ascii=False).encode("utf-8")) <= sum(sizes[:3]) + spare


@pytest.mark.parametrize("limit, listed", [
    pytest.param(89, True, id="genau-die-Groesse-in-der-Antwort"),
    pytest.param(88, False, id="ein-Byte-weniger"),
])
def test_control_characters_in_an_error_count_with_their_six_bytes_in_the_json_answer(plain_db, monkeypatch, limit, listed):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", limit)
    result = _run(plain_db, 'SELECT * FROM "' + "\x01" * 10 + '"')                       # 25 Zeichen + 10 × ``\u0001`` = 85, dazu 4
    assert result["errors"] == ([f"{ERROR_START}{chr(1) * 10}"] if listed else ["… 1 weitere Fehler"])


def test_errors_and_output_share_one_budget_in_either_order(plain_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_ERROR_CHARS", 40)
    error = ERROR_START + "a" * 14 + "…"
    table = _no_such_table(200)
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", _error_size(error) + 3 + 22)       # ein Fehler, der Kopf „h“ (3) und die Zeile (20 Zeichen + 2)
    both = _run(plain_db, f"{table}; SELECT 'aaaaaaaaaaaaaaaaaaaa' AS h")
    assert both["errors"] == [error] and both["output"] == "h\naaaaaaaaaaaaaaaaaaaa"
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", _error_size(error) + 3 + 21)       # ein Byte zu wenig: Die Zeile fällt weg
    cut = _run(plain_db, f"{table}; SELECT 'aaaaaaaaaaaaaaaaaaaa' AS h")
    assert cut["errors"] == [error] and cut["output"].startswith("h\n" + NOTE_START)
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", _error_size(error) + 3 + 22)
    first = _run(plain_db, f"SELECT 'aaaaaaaaaaaaaaaaaaaa' AS h; {table}")                                  # erst die Ausgabe (25), dann der Fehler
    assert first["output"] == "h\naaaaaaaaaaaaaaaaaaaa" and first["errors"] == [error.replace("Befehl 1", "Befehl 2")]
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", _error_size(error) + 3 + 21)
    dropped = _run(plain_db, f"SELECT 'aaaaaaaaaaaaaaaaaaaa' AS h; {table}")
    assert dropped["output"] == "h\naaaaaaaaaaaaaaaaaaaa" and dropped["errors"] == ["… 1 weitere Fehler"]


@pytest.mark.skipif(not hasattr(sqlite3.Connection, "setlimit"), reason="ohne setlimit gibt es die Wertgrenze nicht")
def test_a_big_error_text_from_sqlite_itself_stays_small_in_the_answer(probe_db):
    """Ein Fehler, der einen Wert von fast 2 MB nennt (der Spaltenfilter von fts5): hundert davon in einer Anfrage ergäben ohne die Grenze an die 200 MB Antwort."""
    if _run(probe_db, "CREATE VIRTUAL TABLE Volltext USING fts5(Inhalt)", write=True)["errors"]:
        pytest.skip("diese SQLite-Bauart hat kein fts5")
    command = "SELECT * FROM Volltext WHERE Volltext MATCH printf('%.*c', 1900000, 'a') || ':x'"
    (single,) = _run(probe_db, command)["errors"]
    assert len(single) == 2000 and single.endswith("…")
    result = _run(probe_db, "; ".join([command] * 100))
    assert len(result["errors"]) == 100 and all(len(entry) <= 2000 for entry in result["errors"])
    assert len(json.dumps(result, ensure_ascii=False).encode("utf-8")) < 400_000


def test_the_byte_limit_spans_several_selects(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", 9)    # „1“, „1“, „2“ zu je 1 + 2 Bytes
    result = _run(probe_db, "SELECT 1; SELECT 2; SELECT 3")
    lines = result["output"].split("\n")
    assert lines[:3] == ["1", "1", "2"]
    assert lines[3].startswith(NOTE_START) and len(lines) == 4


@pytest.mark.parametrize("max_bytes, size_text", [
    pytest.param(20_000_000, "20 MB", id="Vorgabe"),
    pytest.param(3_000_000, "3 MB", id="volle-Megabyte"),
    pytest.param(1_500_000, "1500000 Bytes", id="kein-Vielfaches"),
    pytest.param(2000, "2000 Bytes", id="klein"),
])
def test_the_note_names_the_byte_limit_as_mb_or_bytes(probe_db, monkeypatch, max_bytes, size_text):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_ROWS", 3)
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", max_bytes)
    result = _run(probe_db, f"SELECT x FROM {_numbers(10)}")
    assert result["output"].split("\n")[-1] == (f"… Ausgabe gekürzt (mehr als 3 Zeilen bzw. {size_text}) "
                                                "– bitte mit WHERE oder LIMIT eingrenzen")


def test_the_note_comes_exactly_once_and_last(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_ROWS", 4)
    result = _run(probe_db, f"SELECT x FROM {_numbers(10)}; SELECT x FROM {_numbers(10)}; SELECT 7")
    lines = result["output"].split("\n")
    assert result["output"].count("Ausgabe gekürzt") == 1
    assert lines[-1].startswith(NOTE_START)
    assert sum(line.startswith(NOTE_START) for line in lines) == 1
    assert lines[:-1] == ["x", "1", "2", "3"]                       # das zweite SELECT liefert nichts mehr


def test_commands_after_the_truncation_still_run_and_are_committed(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_ROWS", 5)
    result = _run(probe_db, f"SELECT x FROM {_numbers(100)}; INSERT INTO Probe VALUES ('n', 9); "
                            "SELECT 'spaet' AS s; DELETE FROM Probe WHERE A = 'x'", write=True)
    assert (result["success_count"], result["total"], result["errors"]) == (4, 4, [])
    assert result["rolled_back"] is False
    assert "spaet" not in result["output"]                          # später Ausgabe wird nicht mehr gelesen
    assert result["output"].split("\n")[-1].startswith(NOTE_START)
    assert _probe(probe_db) == [("y", 2), ("n", 9)]


def test_reading_commands_after_the_truncation_still_run_and_errors_are_per_command(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_ROWS", 5)
    result = _run(probe_db, f"SELECT x FROM {_numbers(100)}; SELECT 'spaet' AS s; SELEKT 1; "
                            "SELECT COUNT(*) FROM Probe")
    assert (result["success_count"], result["total"]) == (3, 4)
    assert result["errors"] == ['Befehl 3: near "SELEKT": syntax error']
    assert "spaet" not in result["output"] and result["output"].split("\n")[-1].startswith(NOTE_START)


def test_a_later_select_that_would_still_fit_adds_nothing_after_the_cut(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", 10)
    result = _run(probe_db, "SELECT 'aaaaaaaaaaaaaaaaaaaa' AS h; SELECT 7 AS n")
    lines = result["output"].split("\n")
    assert lines[0] == "h"                           # der Kopf passt (2 Bytes), die Zeile (21) nicht
    assert lines[1].startswith(NOTE_START) and len(lines) == 2      # „n“ und „7“ hätten noch hineingepasst
    assert (result["success_count"], result["errors"]) == (2, [])


def test_the_header_alone_is_cut_when_nothing_fits(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_ROWS", 0)
    result = _run(probe_db, "SELECT 1 AS a; INSERT INTO Probe VALUES ('n', 9)", write=True)
    assert result["output"].startswith(NOTE_START) and "\n" not in result["output"]
    assert (result["success_count"], result["errors"]) == (2, [])
    assert ("n", 9) in _probe(probe_db)


def test_a_huge_select_is_ended_by_the_row_limit_without_a_timeout(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_ROWS", 1000)
    start = time.perf_counter()
    result = _run(probe_db, f"SELECT x FROM {_numbers(MANY_ROWS)}")
    assert time.perf_counter() - start < 3
    lines = result["output"].split("\n")
    assert (result["success_count"], result["errors"]) == (1, [])
    assert len(lines) == 1001                                       # 1000 Zeilen (Kopf + 999) + Hinweiszeile
    assert lines[0] == "x" and lines[999] == "999" and lines[-1].startswith(NOTE_START)
    _assert_not_locked(probe_db)


def test_a_huge_select_as_the_last_command_leaves_no_lock_and_commits(probe_db, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_ROWS", 10)
    result = _run(probe_db, f"INSERT INTO Probe VALUES ('n', 9); SELECT x FROM {_numbers(MANY_ROWS)}", write=True)
    assert (result["success_count"], result["errors"]) == (2, [])
    assert ("n", 9) in _probe(probe_db)
    _assert_not_locked(probe_db)


def test_http_truncated_output_arrives_as_json_with_the_note(server_port, auto_login, monkeypatch):
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_ROWS", 3)
    resp = _post_sql(server_port, f"SELECT x FROM {_numbers(10)}", auto_login)
    assert resp.status == 200
    body = json.loads(resp.text)
    assert body["output"].split("\n")[:3] == ["x", "1", "2"]
    assert body["output"].split("\n")[3].startswith(NOTE_START)
    assert (body["success_count"], body["errors"]) == (1, [])


def test_the_output_is_read_row_by_row_and_stops_at_the_limit(probe_db, monkeypatch):
    """2000 Zeilen à 100 kB (200 MB) bei einer Bytegrenze von 1 MB: Die Konsole liest nur die
    paar Zeilen, die hineinpassen – nicht erst alles und kürzt dann."""
    monkeypatch.setattr(handlers, "_CONSOLE_MAX_OUTPUT_BYTES", 1_000_000)
    cells = []
    real_cell = handlers._console_cell
    monkeypatch.setattr(handlers, "_console_cell", lambda value: cells.append(1) or real_cell(value))

    was_tracing = tracemalloc.is_tracing()
    if not was_tracing:
        tracemalloc.start()
    tracemalloc.reset_peak()
    try:
        result = _run(probe_db, f"SELECT hex(zeroblob(50000)) AS h FROM {_numbers(2000)}")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        if not was_tracing:
            tracemalloc.stop()

    lines = result["output"].split("\n")
    assert lines[0] == "h" and lines[-1].startswith(NOTE_START)
    assert len(lines) == 11                                         # Kopf, 9 Zeilen à 100001 Bytes, Hinweis
    assert len(cells) <= 20                                         # nicht alle 2000 Zeilen angefasst
    assert peak < 20_000_000                                        # statt der 200 MB des ganzen Ergebnisses


# ── Teil 3: Zellen ───────────────────────────────────────────────────────────
def test_blob_null_numbers_and_text_in_the_output(probe_db):
    result = _run(probe_db, "SELECT NULL AS n, 1 AS i, 2.5 AS f, 'text' AS t, x'0102' AS b, zeroblob(3) AS z")
    assert result["errors"] == []
    assert result["output"] == "n;i;f;t;b;z\n;1;2.5;text;<BLOB 2 Bytes>;<BLOB 3 Bytes>"


def test_blob_output_shows_the_size_not_the_content(probe_db):
    with contextlib.closing(sqlite3.connect(probe_db.db_name)) as con:
        con.execute("CREATE TABLE Datei (Name TEXT, Inhalt BLOB)")
        con.execute("INSERT INTO Datei VALUES ('a.bin', ?)", (bytes(range(256)) * 40,))
        con.commit()
    result = _run(probe_db, "SELECT Name, Inhalt FROM Datei")
    assert result["output"] == "Name;Inhalt\na.bin;<BLOB 10240 Bytes>"


@pytest.mark.parametrize("value, text", [
    pytest.param(None, "", id="NULL"),
    pytest.param(b"\x00\x01", "<BLOB 2 Bytes>", id="bytes"),
    pytest.param(bytearray(b"abc"), "<BLOB 3 Bytes>", id="bytearray"),
    pytest.param(memoryview(b"abcd"), "<BLOB 4 Bytes>", id="memoryview"),
    pytest.param(b"", "<BLOB 0 Bytes>", id="leerer-BLOB"),
    pytest.param("text", "text", id="Text"),
    pytest.param("", "", id="leerer-Text"),
    pytest.param(7, "7", id="Ganzzahl"),
    pytest.param(2.5, "2.5", id="Kommazahl"),
    pytest.param(0, "0", id="Null"),
])
def test_console_cell(value, text):
    assert handlers._console_cell(value) == text


def test_select_output_stays_semicolon_separated_with_a_header(probe_db):
    result = _run(probe_db, "SELECT A, B, A || B AS ab FROM Probe ORDER BY B")
    assert result["output"] == "A;B;ab\nx;1;x1\ny;2;y2"
