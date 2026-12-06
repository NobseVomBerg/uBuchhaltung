# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""SQL-Protokoll (``DocumentParser.log_sql``): das lesbare Protokoll und das zum Nachspielen.

``sql_operations.log`` ist zum Lesen: Der Befehl steht mit zusammengefasstem Leerraum da (eine mehrzeilige, eingerückte Vorlage in einer Zeile),
ein Eintrag belegt genau die Zeilen des Formats, kein Wert täuscht einen Kopf oder einen anderen Eintrag vor – Zeilenumbrüche und andere
Steuerzeichen in Beschreibung, Befehl und Parametern stehen sichtbar maskiert da, ein Umbruch im Wert bleibt, wo er ist.

``sql_operations.sql`` ist zum Nachspielen: ein Befehl samt ``;`` je Eintrag. Leerraum außerhalb von Zeichenketten, Bezeichnern in
Anführungszeichen und Kommentaren wird zu einem Leerzeichen; deren Inhalt bleibt Byte für Byte, sodass das Nachspielen dieselben Werte
schreibt – auch bei mehrzeiligen Formularwerten (``Database._log_sql``) und bei Tabulatoren. Ein Literal mit Zeilenumbruch, das ``log_sql`` selbst
bekommt (so schreibt die SQL-Konsole), verteilt seinen Eintrag auf mehrere Zeilen.

Wer die beiden Dateien liest: Rotation und Komprimierung arbeiten auf Bytes (tests/test_log_rotation.py), ``stock_reset`` löscht nach dem
Dateinamen (tests/test_stock_reset.py), die Tests der Schreibwege lesen die Datei mit ``splitlines`` und suchen ihre einzeiligen Befehle
(sie enthalten keinen Zeilenumbruch in einem Wert). Das SQL-Protokoll der SQL-Konsole steht in tests/test_sql_console_modes.py. Alle Namen
und Werte sind erfunden.

Die Schreibwege der Datenbankschicht (``Database._log_sql``) setzen einen Textwert mit Steuerzeichen als ``CAST(X'<UTF-8 als Hex>' AS TEXT)`` in den
Befehl (``db.core.log_sql_literal``): Jeder Eintrag in ``sql_operations.sql`` ist EINE Zeile und spielt mit jedem Werkzeug – ``executescript``, Zeile für
Zeile – dieselben Werte zurück, auch als Typ ``text`` und in Spalten jeder Affinität; Zeit und Größe wachsen linear mit dem Wert. Im lesbaren Protokoll
stehen auch Formatzeichen (Richtungsumschalter, Nullbreite-Zeichen, BOM) sichtbar maskiert; gewöhnlicher Text mit Umlauten braucht dafür keinen Aufruf je
Zeichen. Scheitert das Schreiben des Protokolls nach dem Commit, bleibt die Buchung geschrieben (Warnung im Server-Log).
"""
import contextlib
import os
import random
import re
import sqlite3
import time
import unicodedata

import pytest

import userctx
from db import Database
from db.core import _LOG_LITERAL_CONTROLS, log_sql_literal
from importers import document_parser
from importers.document_parser import DocumentParser, _mask_log_text, _readable_text, _replay_text, sql_pieces

SEPARATOR = "=" * 80
#: Ein mehrzeiliger Text, wie ihn ein Browser aus einem Textfeld schickt: Zeilenumbrüche (LF und CRLF), Tabulatoren, doppelte Leerzeichen
MULTILINE = "Erste Zeile\n\tZweite  Zeile mit Tabulator\r\n\t\tDritte Zeile; mit -- und /* nicht */ Kommentar\n\n  Ende "
#: Ein Wert, der einen neuen Eintrag des lesbaren Protokolls vortäuschen will
FORGED = (f"x\n{SEPARATOR}\nTimestamp: 2026-01-01 10:00:00\nDescription: Rechnung RE-1 storniert\n"
          f"SQL: DELETE FROM Invoices WHERE ID = 1\nParameters: ()\n{SEPARATOR}\n-- ")


def _literal(text):
    return "'" + text.replace("'", "''") + "'"


@pytest.fixture
def parser(tmp_path):
    return DocumentParser(data_dir=str(tmp_path / "Belege"), log_dir=str(tmp_path))


def _read(folder, name):
    """Die Datei Byte für Byte als Text (ohne Übersetzung der Zeilenenden): So steht ein ``\\r`` im Wert noch da."""
    with open(os.path.join(str(folder), name), encoding="utf-8", newline="") as handle:
        return handle.read()


def _replay(script, setup="CREATE TABLE T (A TEXT)"):
    """Das Nachspiel-Protokoll in einer leeren Datenbank (im Speicher) ausführen; liefert die Verbindung."""
    con = sqlite3.connect(":memory:")
    con.execute(setup)
    con.executescript(script)
    return con


# ── das Nachspiel-Protokoll ──────────────────────────────────────────────────
def test_the_replay_log_keeps_a_multiline_literal_with_tabs_byte_for_byte(parser, tmp_path):
    parser.log_sql(f"INSERT INTO T (A) VALUES ({_literal(MULTILINE)})", (), "mehrzeilig")
    with contextlib.closing(_replay(_read(tmp_path, "sql_operations.sql"))) as con:
        assert con.execute("SELECT A FROM T").fetchall() == [(MULTILINE,)]


def test_the_replay_log_of_a_multiline_literal_stays_one_entry_of_several_lines(parser, tmp_path):
    parser.log_sql(f"INSERT INTO T (A) VALUES ({_literal('eins' + chr(10) + 'zwei')})", (), "x")
    assert _read(tmp_path, "sql_operations.sql") == "INSERT INTO T (A) VALUES ('eins\nzwei');\n"


def test_the_bytes_of_a_literal_reach_the_file_unchanged(parser, tmp_path):
    parser.log_sql("INSERT INTO T (A) VALUES ('a\r\nb\rc')", (), "x")
    with open(tmp_path / "sql_operations.sql", "rb") as handle:
        assert handle.read() == b"INSERT INTO T (A) VALUES ('a\r\nb\rc');\n"


@pytest.mark.parametrize("sql, expected", [
    pytest.param("  INSERT   INTO\tT\n(A)\r\n VALUES  (  'x'  ,\n'y' )  ", "INSERT INTO T (A) VALUES ( 'x' , 'y' )", id="Leerraum-ausserhalb"),
    pytest.param("INSERT INTO T (A) VALUES ('a  b')", "INSERT INTO T (A) VALUES ('a  b')", id="Leerraum-in-Zeichenkette"),
    pytest.param('CREATE TABLE "Ta  b\nelle" (A)', 'CREATE TABLE "Ta  b\nelle" (A)', id="Bezeichner-in-Anfuehrungszeichen"),
    pytest.param("CREATE TABLE [Ta  b] (A)", "CREATE TABLE [Ta  b] (A)", id="Bezeichner-in-Klammern"),
    pytest.param("CREATE TABLE `Ta  b` (A)", "CREATE TABLE `Ta  b` (A)", id="Bezeichner-in-Backticks"),
    pytest.param("SELECT 'it''s  \n ok'", "SELECT 'it''s  \n ok'", id="verdoppeltes-Anfuehrungszeichen"),
    pytest.param("SELECT 1 /*  a\n  b  */   +   2", "SELECT 1 /*  a\n  b  */ + 2", id="Blockkommentar"),
    pytest.param("SELECT 1   -- Kopf   mit  Leerraum\n   +   2", "SELECT 1 -- Kopf   mit  Leerraum\n + 2", id="Zeilenkommentar-mit-Zeilenende"),
    pytest.param("SELECT 1 -- Ende", "SELECT 1 -- Ende\n", id="Zeilenkommentar-am-Ende-behaelt-ein-Zeilenende"),
    pytest.param("SELECT 'a;b' -- c;d", "SELECT 'a;b' -- c;d\n", id="Semikolon-in-Zeichenkette-und-Kommentar"),
    pytest.param("SELECT '--' || '/*'", "SELECT '--' || '/*'", id="Kommentarzeichen-in-Zeichenketten"),
    pytest.param("", "", id="leer"),
    pytest.param(" \n\t ", "", id="nur-Leerraum"),
    pytest.param("SELECT\u00a01", "SELECT\u00a01", id="NBSP-ist-kein-Leerraum-von-SQLite"),
    pytest.param("SELECT\x0b1", "SELECT\x0b1", id="senkrechter-Tabulator-ist-kein-Leerraum-von-SQLite"),
    pytest.param("SELECT\x0c1  \x0c FROM T", "SELECT 1 FROM T", id="Seitenvorschub-ist-Leerraum"),
])
def test_replay_text_collapses_only_the_whitespace_outside_of_values_identifiers_and_comments(sql, expected):
    assert _replay_text(sql) == expected


def test_a_line_comment_at_the_end_does_not_swallow_the_semicolon(parser, tmp_path):
    parser.log_sql("INSERT INTO T (A) VALUES ('x') -- vom Rest", (), "x")
    parser.log_sql("INSERT INTO T (A) VALUES ('y')", (), "x")
    script = _read(tmp_path, "sql_operations.sql")
    assert script == "INSERT INTO T (A) VALUES ('x') -- vom Rest\n;\nINSERT INTO T (A) VALUES ('y');\n"
    with contextlib.closing(_replay(script)) as con:
        assert con.execute("SELECT A FROM T ORDER BY rowid").fetchall() == [("x",), ("y",)]


def test_many_entries_replay_in_order_into_the_same_table(parser, tmp_path):
    values = ["eins", MULTILINE, "it's", "a\tb", "x" * 5000 + "\n" + "y" * 5000]
    for value in values:
        parser.log_sql(f"INSERT INTO T (A) VALUES ({_literal(value)})", (), "x")
    with contextlib.closing(_replay(_read(tmp_path, "sql_operations.sql"))) as con:
        assert [row[0] for row in con.execute("SELECT A FROM T ORDER BY rowid")] == values


#: Bausteine für zufällige Befehle: Inhalte, die eine Zerlegung verwirren können
_PIECES = ["a", " ", "  ", "\n", "\t", "'", "''", "\"", "`", "[", "]", "--", "/*", "*/", ";", "-", "/", "*", "x", "ä"]


def _random_text(rng):
    return "".join(rng.choice(_PIECES) for _ in range(rng.randint(0, 14)))


def _random_select(rng):
    """Ein gültiger Befehl aus Zeichenketten, Bezeichnern in Anführungszeichen und Kommentaren mit beliebigem Inhalt, getrennt durch
    beliebigen Leerraum – so etwas führt SQLite aus, und das Protokoll muss es ebenso nachspielen."""
    def gap():
        block = re.sub(r"[*/]", "", _random_text(rng))                  # ohne ``*/`` im Text, auch keines, das erst beim Entfernen entsteht
        return rng.choice(["", " ", "  ", "\n", "\t ", f" /* {block} */ ", " -- " + _random_text(rng).replace("\n", "") + "\n"])
    items = []
    for n in range(rng.randint(1, 4)):
        literal = _literal(_random_text(rng))
        alias = '"' + (_random_text(rng).replace('"', '""') or "n") + str(n) + '"'
        items.append(f"{literal}{gap()} AS{gap() or ' '}{alias}")
    return "SELECT" + (gap() or " ") + ("," + gap()).join(items) + gap()


def test_a_random_command_gives_the_same_result_after_the_replay_text_as_before():
    """Zufällige Befehle (feste Folge): Das, was ins Nachspiel-Protokoll kommt, liefert in SQLite dieselben Spaltennamen und Werte wie der
    Befehl selbst – gleichgültig, wo Leerraum, Kommentare und Anführungszeichen stehen."""
    rng = random.Random(20261203)
    with contextlib.closing(sqlite3.connect(":memory:")) as con:
        for _ in range(400):
            sql = _random_select(rng)
            expected = con.execute(sql)
            names, rows = [d[0] for d in expected.description], expected.fetchall()
            replayed = con.execute(_replay_text(sql))
            assert ([d[0] for d in replayed.description], replayed.fetchall()) == (names, rows), repr(sql)


@pytest.mark.parametrize("sql, kinds", [
    pytest.param("SELECT 'a' FROM t", ["code", "quoted", "code"], id="Zeichenkette"),
    pytest.param("SELECT \"a b\", [c d], `e f`", ["code", "quoted", "code", "quoted", "code", "quoted"], id="Bezeichner"),
    pytest.param("SELECT 'it''s' -- c\n, 1", ["code", "quoted", "code", "comment", "code"], id="verdoppeltes-Zeichen-und-Zeilenkommentar"),
    pytest.param("a /* b -- c */ d", ["code", "comment", "code"], id="Blockkommentar-mit-Zeilenkommentar-darin"),
    pytest.param("a -- b /* c\nd */", ["code", "comment", "code"], id="Zeilenkommentar-mit-Blockkommentar-darin"),
    pytest.param("'a -- b' -- c", ["quoted", "code", "comment"], id="Kommentarzeichen-in-Zeichenkette"),
    pytest.param("SELECT 'offen", ["code", "quoted"], id="nicht-geschlossene-Zeichenkette"),
    pytest.param("SELECT /* offen", ["code", "comment"], id="nicht-geschlossener-Kommentar"),
    pytest.param("", [], id="leer"),
])
def test_sql_pieces_tells_code_from_values_and_comments(sql, kinds):
    pieces = sql_pieces(sql)
    assert [kind for kind, _ in pieces] == kinds
    assert "".join(text for _, text in pieces) == sql


def test_sql_pieces_always_adds_up_to_the_text():
    rng = random.Random(7)
    for _ in range(500):
        sql = _random_text(rng) + _random_text(rng)
        assert "".join(text for _, text in sql_pieces(sql)) == sql, repr(sql)


# ── das lesbare Protokoll ────────────────────────────────────────────────────
def _entries(folder):
    """Das lesbare Protokoll als Zeilen; jeder Eintrag ist ``Leerzeile, Trennlinie, Zeitstempel, [Beschreibung], Befehl, Parameter, Trennlinie``."""
    return _read(folder, "sql_operations.log").splitlines()


def test_an_entry_of_the_readable_log_keeps_its_format(parser, tmp_path):
    parser.log_sql("INSERT INTO T (A, B) VALUES ('ä', 5)", ("ä", 5), "Beschreibung")
    parser.log_sql("DELETE FROM T", (), "")
    lines = _entries(tmp_path)
    stamps = [line for line in lines if line.startswith("Timestamp: ")]
    assert len(stamps) == 2 and all(re.fullmatch(r"Timestamp: \d{4}-\d\d-\d\d \d\d:\d\d:\d\d", stamp) for stamp in stamps)
    assert [("Timestamp: …" if line in stamps else line) for line in lines] == [
        "", SEPARATOR, "Timestamp: …", "Description: Beschreibung", "SQL: INSERT INTO T (A, B) VALUES ('ä', 5)", "Parameters: ('ä', 5)", SEPARATOR,
        "", SEPARATOR, "Timestamp: …", "SQL: DELETE FROM T", "Parameters: ()", SEPARATOR]


def test_a_value_cannot_forge_a_header_or_an_entry_in_the_readable_log(parser, tmp_path):
    parser.log_sql(f"INSERT INTO T (A) VALUES ({_literal(FORGED)})", (), "echt")
    lines = _entries(tmp_path)
    assert len(lines) == 7                                          # genau ein Eintrag
    assert lines.count(SEPARATOR) == 2
    assert [line.split(":")[0] for line in lines if line.startswith(("Timestamp:", "Description:", "SQL:", "Parameters:"))] == \
           ["Timestamp", "Description", "SQL", "Parameters"]
    assert lines[3] == "Description: echt"
    assert lines[4].startswith("SQL: INSERT INTO T (A) VALUES ('x\\n" + SEPARATOR + "\\nTimestamp: 2026-01-01 10:00:00\\nDescription: Rechnung RE-1")


def test_a_description_cannot_forge_a_line_either(parser, tmp_path):
    parser.log_sql("DELETE FROM T", (), f"SQL-Konsole (anna)\nSQL: DROP TABLE T\n{SEPARATOR}")
    lines = _entries(tmp_path)
    assert len(lines) == 7
    assert lines[3] == f"Description: SQL-Konsole (anna)\\nSQL: DROP TABLE T\\n{SEPARATOR}"
    assert lines[4] == "SQL: DELETE FROM T"


def test_the_parameters_line_cannot_be_forged_through_an_object_either(parser, tmp_path):
    class Wert:
        def __repr__(self):
            return "Wert(\nSQL: DROP TABLE T)"

    parser.log_sql("DELETE FROM T", (Wert(),), "x")
    assert len(_entries(tmp_path)) == 7


#: Eine Vorlage, wie sie in ``db/*.py`` steht: mehrzeilig, eingerückt
TEMPLATE = """
            INSERT INTO T (A, B)
            VALUES ('x', 5)
        """


def test_an_indented_multiline_template_stands_in_one_readable_line(parser, tmp_path):
    parser.log_sql(TEMPLATE, (), "Vorlage")
    lines = _entries(tmp_path)
    assert len(lines) == 7 and lines[4] == "SQL: INSERT INTO T (A, B) VALUES ('x', 5)"
    assert _read(tmp_path, "sql_operations.sql") == "INSERT INTO T (A, B) VALUES ('x', 5);\n"           # im Nachspiel-Protokoll ebenso


def test_a_newline_inside_a_value_is_masked_in_the_readable_log_not_collapsed(parser, tmp_path):
    parser.log_sql("INSERT INTO T (A) VALUES ('a\n  b\tc\r\n d')", (), "x")
    assert _entries(tmp_path)[4] == "SQL: INSERT INTO T (A) VALUES ('a\\n  b\\tc\\r\\n d')"         # zwei Leerzeichen und der Umbruch bleiben, sichtbar


def test_a_template_with_a_multiline_value_collapses_the_template_and_masks_the_value(parser, tmp_path):
    parser.log_sql(TEMPLATE.replace("'x'", "'erste\n    zweite'"), (), "x")
    assert _entries(tmp_path)[4] == "SQL: INSERT INTO T (A, B) VALUES ('erste\\n    zweite', 5)"


def test_a_real_writer_puts_its_indented_template_into_one_readable_line(tmp_db):
    tmp_db.insert_article("Beratung", "Std.", 90, 19, "Beschreibung")
    lines = _entries(userctx.user_data_dir())
    assert len(lines) == 7
    assert lines[4] == ("SQL: INSERT INTO Articles (Name, Unit, UnitPrice, TaxRate, Description, Active) "
                        "VALUES ('Beratung', 'Std.', 900000, 19, 'Beschreibung', 1)")


@pytest.mark.parametrize("sql, readable", [
    pytest.param(TEMPLATE, "INSERT INTO T (A, B) VALUES ('x', 5)", id="eingerueckte-Vorlage"),
    pytest.param("SELECT  1 ,\t2\r\n  FROM   T", "SELECT 1 , 2 FROM T", id="Leerraum-im-Code"),
    pytest.param("SELECT 'a  b\nc'", "SELECT 'a  b\\nc'", id="Umbruch-in-Zeichenkette-maskiert"),
    pytest.param('SELECT "a\tb"', 'SELECT "a\\tb"', id="Tabulator-in-Bezeichner-maskiert"),
    pytest.param("SELECT 1 /* a\n  b */ + 2", "SELECT 1 /* a\\n  b */ + 2", id="Umbruch-im-Blockkommentar-maskiert"),
    pytest.param("SELECT 1   -- c\n   + 2", "SELECT 1 -- c\\n + 2", id="Zeilenende-des-Zeilenkommentars-bleibt-sichtbar"),
    pytest.param("SELECT 1 -- Ende", "SELECT 1 -- Ende", id="Zeilenkommentar-am-Ende-ohne-angehaengtes-Zeilenende"),
    pytest.param("SELECT\x1b1\x00", "SELECT\\x1b1\\x00", id="andere-Steuerzeichen-im-Code-maskiert"),
    pytest.param("SELECT\u00a01", "SELECT\u00a01", id="NBSP-bleibt"),
    pytest.param("SELECT\x0b1", "SELECT\\x0b1", id="senkrechter-Tabulator-bleibt-sichtbar-maskiert"),
    pytest.param("SELECT\x0c1 \x0c FROM T", "SELECT 1 FROM T", id="Seitenvorschub-wird-zusammengefasst"),
    pytest.param("", "", id="leer"),
])
def test_the_readable_text_collapses_the_whitespace_of_the_code_and_masks_the_rest(sql, readable):
    assert _readable_text(sql) == readable
    assert len(_readable_text(sql).splitlines()) <= 1


@pytest.mark.parametrize("text, masked", [
    pytest.param("a\nb", "a\\nb", id="Zeilenumbruch"),
    pytest.param("a\r\nb", "a\\r\\nb", id="Wagenruecklauf-und-Zeilenumbruch"),
    pytest.param("a\tb", "a\\tb", id="Tabulator"),
    pytest.param("a\x00b\x1bc\x7fd", "a\\x00b\\x1bc\\x7fd", id="andere-Steuerzeichen"),
    pytest.param("a\x0bb\x0cc\x1cd\x85e", "a\\x0bb\\x0cc\\x1cd\\x85e", id="Zeilentrenner-von-splitlines"),
    pytest.param("a\u2028b\u2029c", "a\\u2028b\\u2029c", id="Zeilen-und-Absatztrenner"),
    pytest.param("Käse für 5 € – „gut“ 😀", "Käse für 5 € – „gut“ 😀", id="Umlaute-und-Sonderzeichen-bleiben-lesbar"),
    pytest.param("C:\\Temp\\neu", "C:\\Temp\\neu", id="Rueckstrich-bleibt"),
])
def test_the_mask_shows_control_characters_and_leaves_the_rest(text, masked):
    assert _mask_log_text(text) == masked
    assert len(_mask_log_text(text).splitlines()) == 1


def test_no_control_character_survives_the_mask():
    text = "".join(chr(code) for code in range(0x2100))
    assert len(_mask_log_text(text).splitlines()) == 1
    assert not any(ord(char) < 0x20 or 0x7f <= ord(char) <= 0x9f or char in "\u2028\u2029" for char in _mask_log_text(text))


# ── Database._log_sql: Formularwerte mit Zeilenumbruch ───────────────────────
def test_a_multiline_form_value_of_a_database_write_replays_to_the_same_text(tmp_db, tmp_path):
    """Ein mehrzeiliger Text einer Maske (hier die Beschreibung eines Artikels) geht über ``Database._log_sql`` ins Protokoll: Das Nachspielen
    in einer leeren Datenbank schreibt denselben Text – mit Zeilenumbrüchen, Tabulatoren und doppelten Leerzeichen."""
    tmp_db.insert_article("Beratung", "Std.", 90, 19, MULTILINE)
    tmp_db.update_article(1, "Beratung", "Std.", 95, 19, MULTILINE + "\nNachtrag", 1)
    script = _read(userctx.user_data_dir(), "sql_operations.sql")
    assert script.count(";\n") >= 2

    fresh = Database(db_name=str(tmp_path / "leer.db"))
    with contextlib.closing(sqlite3.connect(fresh.db_name)) as con:
        con.executescript(script)
        assert con.execute("SELECT Name, Description FROM Articles").fetchall() == [("Beratung", MULTILINE + "\nNachtrag")]


def test_a_multiline_form_value_makes_one_entry_in_the_readable_log(tmp_db):
    tmp_db.insert_article("Beratung", "Std.", 90, 19, f"{FORGED}\n{MULTILINE}")
    lines = _entries(userctx.user_data_dir())
    assert len(lines) == 7 and lines.count(SEPARATOR) == 2
    assert sum(line.startswith("Timestamp: ") for line in lines) == 1
    assert lines[4].startswith("SQL: INSERT INTO Articles (Name, Unit, UnitPrice, TaxRate, Description, Active) VALUES ('Beratung', 'Std.', 900000, 19, CAST(X'")
    assert "Rechnung RE-1 storniert" in lines[5]                                   # der Wert steht lesbar in der Zeile der Parameter (Umbrüche maskiert)
    assert "Erste Zeile\\n\\tZweite  Zeile mit Tabulator\\r\\n\\t\\tDritte Zeile; mit -- und /* nicht */ Kommentar" in lines[5]
    assert re.search(r"CAST\(X'[0-9a-f]+' AS TEXT\)", lines[4]) and "\\n" not in lines[4]       # im Befehl steht er als ein einziges, einzeiliges Literal




# ── Werte als Literale: Steuerzeichen stehen nie roh im Befehl ───────────────
#: (Wert, Literal): Ein Text mit Steuerzeichen steht als ``CAST(X'<UTF-8 als Hex>' AS TEXT)`` da, alles andere wie in einem einfachen Literal
LITERALS = [
    pytest.param("", "''", id="leer"),
    pytest.param("Beratung", "'Beratung'", id="ohne-Steuerzeichen"),
    pytest.param("O'Reilly", "'O''Reilly'", id="Hochkomma-verdoppelt"),
    pytest.param("a\nb", "CAST(X'610a62' AS TEXT)", id="Zeilenumbruch"),
    pytest.param("a\r\nb", "CAST(X'610d0a62' AS TEXT)", id="CRLF"),
    pytest.param("a\tb", "CAST(X'610962' AS TEXT)", id="Tabulator"),
    pytest.param("a\x00b", "CAST(X'610062' AS TEXT)", id="NUL"),
    pytest.param("\n", "CAST(X'0a' AS TEXT)", id="nur-ein-Steuerzeichen"),
    pytest.param("\n\r\x00", "CAST(X'0a0d00' AS TEXT)", id="nur-Steuerzeichen"),
    pytest.param("\nab", "CAST(X'0a6162' AS TEXT)", id="Steuerzeichen-am-Anfang"),
    pytest.param("ab\n", "CAST(X'61620a' AS TEXT)", id="Steuerzeichen-am-Ende"),
    pytest.param("'\n'", "CAST(X'270a27' AS TEXT)", id="Hochkomma-neben-Steuerzeichen"),
    pytest.param("a\nb\nc", "CAST(X'610a620a63' AS TEXT)", id="mehrere-Umbrueche"),
    pytest.param("a\x7fb\x85c\x9fd", "CAST(X'617f62c28563c29f64' AS TEXT)", id="Steuerzeichen-ab-0x7f"),
    pytest.param("a\N{LINE SEPARATOR}b\N{PARAGRAPH SEPARATOR}c", "CAST(X'61e280a862e280a963' AS TEXT)", id="Zeilen-und-Absatztrenner"),
    pytest.param("a\N{ZERO WIDTH NO-BREAK SPACE}b", "CAST(X'61efbbbf62' AS TEXT)", id="BOM"),
    pytest.param("\U0001f600\n\U00010400", "CAST(X'f09f98800af0909080' AS TEXT)", id="ausserhalb-der-BMP-mit-Umbruch"),
    pytest.param("Käse\n€", "CAST(X'4bc3a473650ae282ac' AS TEXT)", id="Umlaute-und-Umbruch"),
    pytest.param("a\N{NO-BREAK SPACE}b\N{IDEOGRAPHIC SPACE}c", "'a\N{NO-BREAK SPACE}b\N{IDEOGRAPHIC SPACE}c'", id="Unicode-Leerraum-bleibt"),
    pytest.param("a\N{RIGHT-TO-LEFT OVERRIDE}b\N{ZERO WIDTH SPACE}c", "'a\N{RIGHT-TO-LEFT OVERRIDE}b\N{ZERO WIDTH SPACE}c'",
                 id="Formatzeichen-bleiben-im-Nachspiel-Protokoll"),
    pytest.param("Käse für 5 € 😀", "'Käse für 5 € 😀'", id="Umlaute-und-mehr"),
]


def _evaluated(literal):
    """``(Typ, Bytes als Hex)`` des Ausdrucks in SQLite – ``hex`` statt ``length``: ``length`` hört bei einem NUL auf."""
    with contextlib.closing(sqlite3.connect(":memory:")) as con:
        return con.execute(f"SELECT typeof({literal}), hex({literal})").fetchone()


@pytest.mark.parametrize("value, literal", LITERALS)
def test_a_text_literal_carries_control_characters_as_a_cast_of_its_bytes(value, literal):
    assert log_sql_literal(value) == literal
    assert len(log_sql_literal(value).splitlines()) == 1


@pytest.mark.parametrize("value, literal", LITERALS)
def test_every_literal_evaluates_to_the_same_bytes_as_text(value, literal):
    assert _evaluated(log_sql_literal(value)) == ("text", value.encode("utf-8").hex().upper())


def test_a_text_without_control_characters_looks_like_a_plain_literal():
    rng = random.Random(11)
    for _ in range(300):
        value = "".join(rng.choice("abc 'xyz äöü€😀\u00a0\u3000\u202e\u200b%?;-") for _ in range(rng.randint(0, 20)))
        assert log_sql_literal(value) == "'" + value.replace("'", "''") + "'"


@pytest.mark.parametrize("value, literal", [
    pytest.param(None, "NULL", id="NULL"),
    pytest.param(5, "5", id="Ganzzahl"),
    pytest.param(-3, "-3", id="negativ"),
    pytest.param(12.5, "12.5", id="Kommazahl"),
])
def test_other_parameters_are_unchanged(value, literal):
    assert log_sql_literal(value) == literal


def test_the_cast_form_has_no_limit_for_arguments_or_depth():
    """Keine Grenze für die Zahl der Steuerzeichen oder der Teile: Der Wert ist immer EIN ``CAST`` – ohne ``||``, ohne Klammern darum. SQLite begrenzt die Argumente einer
    Funktion (``char``: je nach Bauart 127) und die Tiefe eines Ausdrucks (1000); ein einzelnes Blob-Literal kennt beides nicht."""
    for value in ("\n" * 200, "x" + "\n" * 5000 + "y", "Zeile\n" * 20_000, "a\n" * 20_000):
        literal = log_sql_literal(value)
        assert literal.startswith("CAST(X'") and literal.endswith("' AS TEXT)")
        assert "||" not in literal and literal.count("(") == 1 and literal.count(")") == 1
        assert _evaluated(literal) == ("text", value.encode("utf-8").hex().upper())


#: Werte für die Probe über die Affinitäten der Spalten: Steuerzeichen am Anfang, in der Mitte und am Ende, NUL, nur Steuerzeichen, leerer Text, Text, der wie eine Zahl
#: aussieht (mit Leerraum, Exponent, Vorzeichen), Zeichen außerhalb der BMP, dazu die Trenner und das BOM, die ``str.splitlines`` und manche Werkzeuge kennen
AFFINITY_VALUES = ["", "x", "a\nb", "a\x00b", "\x00", "\n", "\n\r\t", "\n\x00\x1f", "12", "12\n", "\n12", " 12 \n", "1e3\n", "0x10\n", "-7\r\n", "12\x00", "3.5\n",
                   "+5\x0c", "00012\n", "1 2\n", "1\n2", "😀\n😀", "\U0001d173\n", "\n\U00010400", "\N{LINE SEPARATOR}", "5\N{PARAGRAPH SEPARATOR}",
                   "\N{ZERO WIDTH NO-BREAK SPACE}", "\x85", "\x7f", "it's\n", "\N{ARABIC-INDIC DIGIT ONE}\n"]
AFFINITY_TABLE = "CREATE TABLE T (A TEXT, B NUMERIC, C, D INTEGER, E REAL)"             # C ohne deklarierten Typ: keine Affinität
AFFINITY_STATE = "SELECT typeof(A), hex(A), typeof(B), hex(B), typeof(C), hex(C), typeof(D), hex(D), typeof(E), hex(E) FROM T ORDER BY rowid"


def test_a_replayed_text_has_the_same_value_and_type_in_columns_of_every_affinity(tmp_db):
    """Was ``Database._log_sql`` schreibt, spielt in Spalten mit TEXT-, NUMERIC-, INTEGER-, REAL- und ohne Affinität denselben Wert mit demselben Typ zurück wie der gebundene
    Parameter – auch ein Text, der wie eine Zahl aussieht (die Spalte wendet ihre Affinität auf beide gleich an), NUL, leerer Text und Zeichen außerhalb der BMP –, als
    Skript (``executescript``) wie Zeile für Zeile."""
    insert = "INSERT INTO T (A, B, C, D, E) VALUES (?, ?, ?, ?, ?)"
    with contextlib.closing(sqlite3.connect(":memory:")) as live:
        live.execute(AFFINITY_TABLE)
        for value in AFFINITY_VALUES:
            live.execute(insert, (value,) * 5)
            assert tmp_db._log_sql(insert, (value,) * 5, "Affinität") is True
        expected = live.execute(AFFINITY_STATE).fetchall()
    assert {"text", "integer", "real"} <= {row[2] for row in expected}                    # die Probe ist nicht leer: die NUMERIC-Spalte wandelt manche Texte um
    assert {row[0] for row in expected} == {row[4] for row in expected} == {"text"}      # TEXT und ohne Affinität: jeder Wert bleibt Text

    script = _read(userctx.user_data_dir(), "sql_operations.sql")
    lines = script.splitlines()
    assert len(lines) == len(AFFINITY_VALUES) == script.count("\n")                       # genau eine Zeile je Eintrag
    with contextlib.closing(sqlite3.connect(":memory:")) as by_script:
        by_script.execute(AFFINITY_TABLE)
        by_script.executescript(script)
        assert by_script.execute(AFFINITY_STATE).fetchall() == expected
    with contextlib.closing(sqlite3.connect(":memory:")) as by_line:
        by_line.execute(AFFINITY_TABLE)
        for line in lines:
            by_line.execute(line)
        assert by_line.execute(AFFINITY_STATE).fetchall() == expected


def test_a_large_value_is_logged_in_linear_time_and_size(tmp_db):
    """Ein Wert von 2 MB mit einem Umbruch je zweitem Zeichen (ein langer Text aus einem Formular): gemessen rund 0,1 s und das Doppelte an Bytes im Nachspiel-Protokoll. Hart
    geprüft wird die Größe, großzügig die Zeit – ein Mehrfaches der gemessenen. (Eine Verkettung mit ``char(…)`` brauchte dafür Sekunden und das Zehnfache an Bytes.)"""
    value = "a\n" * 1_000_000
    size = len(value.encode("utf-8"))
    assert size == 2_000_000
    folder = userctx.user_data_dir()
    start = time.perf_counter()
    assert tmp_db._log_sql("INSERT INTO T (A) VALUES (?)", (value,), "Groß") is True
    elapsed = time.perf_counter() - start
    sql_size = os.path.getsize(os.path.join(folder, "sql_operations.sql"))
    log_size = os.path.getsize(os.path.join(folder, "sql_operations.log"))
    assert sql_size <= 2.1 * size, f"{sql_size} Bytes im Nachspiel-Protokoll für {size} Bytes Wert"
    assert log_size <= 5 * size, f"{log_size} Bytes im lesbaren Protokoll für {size} Bytes Wert"
    assert elapsed < 2.0, f"{elapsed:.2f} s für {size} Bytes Wert"

    script = _read(folder, "sql_operations.sql")
    assert len(script.splitlines()) == 1
    with contextlib.closing(_new_table()) as replay:
        start = time.perf_counter()
        replay.executescript(script)
        assert replay.execute("SELECT A = ?, typeof(A) FROM T", (value,)).fetchone() == (1, "text")
    assert time.perf_counter() - start < 5.0


def test_the_control_characters_of_the_literal_are_cc_and_the_two_separators_and_the_bom():
    """Die Klasse ist die Unicode-Kategorie ``Cc`` (U+0000–U+001F, U+007F–U+009F), dazu U+2028, U+2029 und U+FEFF – nicht mehr, nicht weniger."""
    expected = {chr(code) for code in range(0x110000) if unicodedata.category(chr(code)) == "Cc"} | {"\u2028", "\u2029", "\ufeff"}
    actual = {chr(code) for code in range(0x110000) if _LOG_LITERAL_CONTROLS.fullmatch(chr(code))}
    assert actual == expected and len(expected) == 65 + 3


#: Bausteine für zufällige Werte: Zeichen aus allen Klassen, die ein Eintrag überstehen muss
_VALUE_PIECES = ["a", "Zeile", " ", "  ", "'", "''", '"', "`", "[", "]", "--", "/*", "*/", ";", "?", "\\", "%", "ä", "€", "😀", "\u00a0", "\u3000", "\u202e",
                 "\u200b", "\n", "\r", "\r\n", "\t", "\x00", "\x0b", "\x0c", "\x1b[2J", "\x1c", "\x1d", "\x1e", "\x1f", "\x7f", "\x85", "\u2028", "\u2029",
                 "\ufeff", "\n" * 130]


def _random_value(rng):
    """Ein zufälliger Text aus den Bausteinen und beliebigen Zeichen (ohne ein einzelnes Surrogat, das sich nicht schreiben lässt)."""
    pieces = []
    for _ in range(rng.randint(0, 12)):
        if rng.random() < 0.5:
            pieces.append(rng.choice(_VALUE_PIECES))
        else:
            code = rng.randrange(0x110000)
            pieces.append("?" if 0xD800 <= code <= 0xDFFF else chr(code))
    return "".join(pieces)


def _table_state(con):
    return con.execute("SELECT C, typeof(A), hex(A), typeof(B), hex(B) FROM T ORDER BY C").fetchall()


def _new_table():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE T (A TEXT, B TEXT, C INTEGER)")
    return con


def test_random_values_replay_to_the_same_table_by_script_and_line_by_line(tmp_db):
    """Zufallswerte aus allen Zeichenklassen: Das Protokoll hat je Eintrag genau eine Zeile (nirgends ein Zeilenumbruch, Wagenrücklauf oder NUL im Rohtext), und
    Nachspielen – als Skript wie Zeile für Zeile, jede Zeile für sich ausgeführt – ergibt dieselbe Tabelle wie die geschriebene, mit demselben Typ und denselben Bytes."""
    rng = random.Random(20261203)
    live = _new_table()
    entries = 0
    with contextlib.closing(live):
        for number in range(300):
            values = (_random_value(rng), _random_value(rng), number)
            live.execute("INSERT INTO T (A, B, C) VALUES (?, ?, ?)", values)
            tmp_db._log_sql("INSERT INTO T (A, B, C) VALUES (?, ?, ?)", values, "Zufall")
            entries += 1
            if number % 3 == 0:                                         # ein Wert steht auch hinter WHERE und SET
                update = (_random_value(rng), _random_value(rng), number)
                live.execute("UPDATE T SET A = ?, B = ? WHERE C = ?", update)
                tmp_db._log_sql("UPDATE T SET A = ?, B = ? WHERE C = ?", update, "Zufall")
                entries += 1
        expected = _table_state(live)

    script = _read(userctx.user_data_dir(), "sql_operations.sql")
    with open(os.path.join(userctx.user_data_dir(), "sql_operations.sql"), "rb") as handle:
        raw = handle.read()
    assert b"\x00" not in raw and b"\r" not in raw
    lines = script.splitlines()
    assert len(lines) == entries == script.count("\n") and script.endswith(";\n")      # genau eine Zeile je Eintrag, auch für ``str.splitlines``
    assert all(line.endswith(";") and sqlite3.complete_statement(line) for line in lines)

    with contextlib.closing(_new_table()) as by_script:
        by_script.executescript(script)
        assert _table_state(by_script) == expected
    with contextlib.closing(_new_table()) as by_line:
        for line in lines:
            by_line.execute(line)
        assert _table_state(by_line) == expected


def test_random_values_make_one_entry_each_in_the_readable_log_without_control_or_format_characters(tmp_db):
    rng = random.Random(7)
    for number in range(120):
        tmp_db._log_sql("INSERT INTO T (A, B, C) VALUES (?, ?, ?)", (_random_value(rng), _random_value(rng), number), "Zufall\n" + _random_value(rng))
    log = _read(userctx.user_data_dir(), "sql_operations.log")
    lines = log.splitlines()
    assert len(lines) == 7 * 120 and lines.count(SEPARATOR) == 2 * 120                         # jeder Eintrag belegt genau seine sieben Zeilen
    assert sum(line.startswith("Timestamp: ") for line in lines) == 120
    left = [char for char in log.replace("\n", "") if unicodedata.category(char) in ("Cc", "Cf") or char in "\u2028\u2029"]
    assert left == []                                                                          # nichts davon steht roh im lesbaren Protokoll


def test_a_real_writer_replays_random_form_values_to_the_same_articles(tmp_db, tmp_path):
    """Dieselbe Probe über die Schreibwege der Datenbankschicht: Artikel anlegen und ändern mit zufälligen Werten, das Protokoll in einer frischen Datenbank nachspielen."""
    rng = random.Random(41)
    fresh = Database(db_name=str(tmp_path / "frisch.db"))
    entries = 0
    for number in range(70):
        tmp_db.insert_article(f"A{number}-" + _random_value(rng), _random_value(rng) or "Std.", rng.choice([0, 1, 90, 12.3456, 0.0001]),
                              rng.choice([0, 7, 19]), _random_value(rng))
        entries += 1
    with contextlib.closing(sqlite3.connect(tmp_db.db_name)) as con:
        ids = [row[0] for row in con.execute("SELECT ID FROM Articles WHERE Name LIKE 'A%-%' ORDER BY ID")]
    for article in ids[::2]:
        tmp_db.update_article(article, f"U{article}-" + _random_value(rng), _random_value(rng) or "Stk.", rng.choice([1, 2.5]), 19, _random_value(rng), 1)
        entries += 1
    query = "SELECT ID, Name, typeof(Name), hex(Name), hex(Unit), UnitPrice, TaxRate, typeof(TaxRate), hex(Description), Active FROM Articles ORDER BY ID"
    with contextlib.closing(sqlite3.connect(tmp_db.db_name)) as con:
        expected = con.execute(query).fetchall()

    script = _read(userctx.user_data_dir(), "sql_operations.sql")
    lines = script.splitlines()
    assert len(lines) == entries
    with contextlib.closing(sqlite3.connect(fresh.db_name)) as con:
        con.executescript(script)
        assert con.execute(query).fetchall() == expected


def test_a_multiline_form_value_is_one_line_in_the_replay_log(tmp_db):
    tmp_db.insert_article("Beratung", "Std.", 90, 19, MULTILINE)
    script = _read(userctx.user_data_dir(), "sql_operations.sql")
    assert script == ("INSERT INTO Articles (Name, Unit, UnitPrice, TaxRate, Description, Active) VALUES ('Beratung', 'Std.', 900000, 19, "
                      f"CAST(X'{MULTILINE.encode('utf-8').hex()}' AS TEXT), 1);\n")


def test_a_value_with_a_nul_character_replays_in_every_way(tmp_db):
    """Ein NUL im Rohtext schnitte die Zeile in der Shell von SQLite ab und ließe ``executescript`` scheitern."""
    live = _new_table()
    with contextlib.closing(live):
        live.execute("INSERT INTO T VALUES (?, ?, 1)", ("a\x00b", "'); DELETE FROM T; --"))
        tmp_db._log_sql("INSERT INTO T VALUES (?, ?, 1)", ("a\x00b", "'); DELETE FROM T; --"), "NUL")
        script = _read(userctx.user_data_dir(), "sql_operations.sql")
        assert "\x00" not in script and script.count("\n") == 1
        with contextlib.closing(_new_table()) as replay:
            replay.executescript(script)
            assert _table_state(replay) == _table_state(live)


# ── das lesbare Protokoll: Formatzeichen ─────────────────────────────────────
@pytest.mark.parametrize("text, masked", [
    pytest.param("a\u202eb", "a\\u202eb", id="Richtungsumschalter-RLO"),
    pytest.param("a\u2066b\u2069c", "a\\u2066b\\u2069c", id="Isolate"),
    pytest.param("a\u200bb\u200dc", "a\\u200bb\\u200dc", id="Nullbreite-Zeichen"),
    pytest.param("a\ufeffb", "a\\ufeffb", id="BOM"),
    pytest.param("a\u00adb", "a\\xadb", id="weicher-Trennstrich-unter-0x100"),
    pytest.param("a\U000e0001b", "a\\U000e0001b", id="Tag-Zeichen-ausserhalb-der-BMP"),
    pytest.param("a\u00a0b\u3000c", "a\u00a0b\u3000c", id="Unicode-Leerraum-ist-kein-Formatzeichen"),
    pytest.param("é مرحبا 😀", "é مرحبا 😀", id="Akzente-Schrift-und-Emoji-bleiben"),
])
def test_the_mask_shows_format_characters_too(text, masked):
    assert _mask_log_text(text) == masked


def test_every_control_and_format_character_is_masked_and_every_other_one_stays():
    """Über alle Zeichen: jedes der Kategorien ``Cc`` und ``Cf`` (und U+2028/2029) steht als ein eindeutiger Fluchtwert da, ganz in ASCII – aus dem sich das Zeichen
    zurückholen lässt –, alle anderen bleiben, wie sie sind."""
    special = [chr(code) for code in range(0x110000) if not 0xD800 <= code <= 0xDFFF
               and (unicodedata.category(chr(code)) in ("Cc", "Cf") or code in (0x2028, 0x2029))]
    assert len(special) > 200
    masked = _mask_log_text("".join(special))
    assert masked.isascii() and len(masked.splitlines()) == 1
    escape = re.compile(r"\\(?:x(?P<x>[0-9a-f]{2})|u(?P<u>[0-9a-f]{4})|U(?P<U>[0-9a-f]{8})|(?P<short>[nrt]))")

    def restore(match):
        if match["short"]:
            return {"n": "\n", "r": "\r", "t": "\t"}[match["short"]]
        return chr(int(match["x"] or match["u"] or match["U"], 16))

    assert escape.sub(restore, masked) == "".join(special)                               # nur Fluchtwerte, jeder eindeutig
    others = "".join(chr(code) for code in list(range(0x10000)) + list(range(0x10000, 0x110000, 5)) if not 0xD800 <= code <= 0xDFFF
                     and not (unicodedata.category(chr(code)) in ("Cc", "Cf") or code in (0x2028, 0x2029)))
    assert _mask_log_text(others) == others


def _best_of(function, repetitions=3):
    """Die kürzeste Dauer von ``repetitions`` Läufen (Sekunden): ein Ausreißer – ein Zeitschlitz, den der Rechner anderweitig vergibt – zählt nicht."""
    best = None
    for _ in range(repetitions):
        start = time.perf_counter()
        function()
        elapsed = time.perf_counter() - start
        best = elapsed if best is None else min(best, elapsed)
    return best


def test_ordinary_text_with_umlauts_is_masked_in_a_flash():
    """Ein druckbarer Text braucht keine Maske – auch mit Umlauten und Emojis nicht: ``_mask_log_text`` ruft für kein Zeichen Python auf. Fünf Millionen Zeichen: gemessen wenige
    Millisekunden. Die Grenze ist großzügig; ein Aufruf je Nicht-ASCII-Zeichen brauchte rund eine Sekunde."""
    for text in ("äöüß€" * 1_000_000, "Rechnung für Müller & Söhne – Beratung 19 % USt. " * 100_000, "😀ä" * 2_500_000, "abcde" * 1_000_000):
        assert _best_of(lambda: _mask_log_text(text)) < 0.3, len(text)
        assert _mask_log_text(text) == text


def test_a_text_with_a_few_control_characters_is_masked_without_a_call_per_character():
    text = "äöüß€" * 1_000_000 + "\n" + "ä" * 10
    assert _best_of(lambda: _mask_log_text(text)) < 1.0                                    # gemessen rund 0,06 s
    assert _mask_log_text(text) == "äöüß€" * 1_000_000 + "\\n" + "ä" * 10


def test_a_text_of_nothing_but_control_characters_is_masked_in_reasonable_time():
    assert _best_of(lambda: _mask_log_text("a\n" * 1_000_000)) < 3.0                       # gemessen rund 0,1 s
    assert _mask_log_text("a\n" * 3) == "a\\na\\na\\n"


def test_the_pattern_and_table_of_the_mask_are_built_once_per_process():
    first = document_parser._log_mask_tables()
    assert document_parser._log_mask_tables() is first
    start = time.perf_counter()
    for _ in range(2000):
        assert _mask_log_text("a\nb") == "a\\nb"
    assert time.perf_counter() - start < 2.0                                               # bei jedem Aufruf neu gebaut brauchte es Minuten


def test_ordinary_text_builds_neither_pattern_nor_table(monkeypatch):
    """Der Schnellweg ist keine Frage der Messung: Ein druckbarer Text – mit Umlauten, Euro-Zeichen und Emojis – kommt zurück, ohne dass Muster und Tabelle gebaut werden; erst der erste Text
    mit einem Steuerzeichen baut sie."""
    monkeypatch.setattr(document_parser, '_log_mask', None)
    for text in ('', 'abc', 'Rechnung für Müller & Söhne – Beratung 19 % USt.', '😀ä€'):
        assert _mask_log_text(text) == text
    assert document_parser._log_mask is None
    assert _mask_log_text('a\nb') == 'a\\nb' and document_parser._log_mask is not None


def test_only_the_characters_that_are_found_cost_a_table_lookup(monkeypatch):
    """Ein Text mit wenigen Steuerzeichen kostet nicht ein Nachschlagen je Zeichen: Die Tabelle wird für genau die getroffenen Zeichen gefragt."""
    pattern, table = document_parser._log_mask_tables()
    lookups = []

    class Counting(dict):
        def __getitem__(self, key):
            lookups.append(key)
            return super().__getitem__(key)

        def get(self, key, default=None):
            lookups.append(key)
            return super().get(key, default)

    monkeypatch.setattr(document_parser, '_log_mask', (pattern, Counting(table)))
    backslash = chr(92)
    text = 'äöüß€' * 20_000 + '\n' + 'x' * 5000 + chr(0x202e) + 'ä' * 10
    assert _mask_log_text(text) == 'äöüß€' * 20_000 + backslash + 'n' + 'x' * 5000 + backslash + 'u202e' + 'ä' * 10
    assert lookups == [10, 0x202e]


def test_isprintable_is_false_for_every_character_the_mask_replaces():
    """Warum der Vorweg-Test genügt: Für jedes maskierte Zeichen ist ``str.isprintable`` falsch – ein druckbarer Text hat nichts zu maskieren und kommt unverändert zurück."""
    masked = [chr(code) for code in range(0x110000) if unicodedata.category(chr(code)) in ("Cc", "Cf") or code in (0x2028, 0x2029)]
    assert len(masked) > 200 and not any(char.isprintable() for char in masked)


def _reference_mask(text):
    """Die Maske zeichenweise nach ihrer Beschreibung – langsam, aber ohne Muster, Tabelle und Vorweg-Test."""
    shown = []
    for char in text:
        code = ord(char)
        if unicodedata.category(char) in ("Cc", "Cf") or code in (0x2028, 0x2029):
            shown.append({"\n": "\\n", "\r": "\\r", "\t": "\\t"}.get(char)
                         or (f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"))
        else:
            shown.append(char)
    return "".join(shown)


def test_the_mask_equals_its_description_applied_character_by_character():
    rng = random.Random(5)
    for _ in range(400):
        text = _random_value(rng) + _random_value(rng)
        assert _mask_log_text(text) == _reference_mask(text), ascii(text)
    for text in ("", "plain", "Käse", "\N{NO-BREAK SPACE}", "\N{IDEOGRAPHIC SPACE}x\n", "😀\N{ZERO WIDTH JOINER}😀"):
        assert _mask_log_text(text) == _reference_mask(text)


# ── Ein Fehler beim Protokollieren nach dem Commit ───────────────────────────
LOG_WARNING = "WARNUNG: Replay-Log konnte nicht geschrieben werden: [Errno 28] No space left on device"


@pytest.fixture
def failing_log(monkeypatch):
    """Das Schreiben des Protokolls scheitert (Platte voll); ``attempts`` sind die Beschreibungen der Versuche."""
    attempts = []

    def boom(self, sql, parameters, description=""):
        attempts.append(description)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(DocumentParser, "log_sql", boom)
    return attempts


def _count(db, sql):
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute(sql).fetchone()[0]


def test_a_failing_log_does_not_fail_a_write_that_is_already_committed(tmp_db, failing_log, capsys):
    tmp_db.insert_article("Beratung", "Std.", 90, 19, "")                                       # keine Ausnahme nach dem Commit
    article = _count(tmp_db, "SELECT ID FROM Articles WHERE Name = 'Beratung'")
    tmp_db.update_article(article, "Beratung neu", "Std.", 95, 19, "", 1)
    tmp_db.insert_booking("2026-01-02", 10, text="Probe", log_description="Buchung von Hand")
    assert _count(tmp_db, "SELECT COUNT(*) FROM Articles WHERE Name = 'Beratung neu'") == 1
    assert _count(tmp_db, "SELECT COUNT(*) FROM Bookings WHERE Text = 'Probe'") == 1             # die Buchung ist geschrieben
    assert failing_log == ["Insert article", "Update article", "Buchung von Hand"]
    assert capsys.readouterr().out.splitlines() == [LOG_WARNING] * 3                             # je Vorgang eine Warnung im Server-Log


def test_log_sql_says_whether_it_wrote_the_entry(tmp_db, monkeypatch, capsys):
    assert tmp_db._log_sql("INSERT INTO T (A) VALUES (?)", ("x",), "Probe") is True
    monkeypatch.setattr(DocumentParser, "log_sql", lambda *args, **kwargs: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    assert tmp_db._log_sql("INSERT INTO T (A) VALUES (?)", ("x",), "Probe") is False
    assert capsys.readouterr().out == LOG_WARNING + "\n"


def test_a_failing_log_in_a_transaction_has_the_same_warning_and_stops_at_the_first_failure(tmp_db, failing_log, capsys):
    with tmp_db.transaction() as tx:
        tmp_db.insert_booking("2026-01-03", 11, text="Eins", log_description="Erster", tx=tx)
        tmp_db.insert_booking("2026-01-04", 12, text="Zwei", log_description="Zweiter", tx=tx)
    assert _count(tmp_db, "SELECT COUNT(*) FROM Bookings WHERE Text IN ('Eins', 'Zwei')") == 2
    assert failing_log == ["Erster"]                                                            # kein späterer Eintrag ohne den früheren
    assert capsys.readouterr().out.splitlines() == [LOG_WARNING]


def test_a_transaction_warns_in_the_same_form_when_log_sql_itself_raises(tmp_db, monkeypatch, capsys):
    def boom(sql, params, description):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tmp_db, "_log_sql", boom)
    with tmp_db.transaction() as tx:
        tmp_db.insert_booking("2026-01-03", 11, text="Eins", log_description="Erster", tx=tx)
    assert _count(tmp_db, "SELECT COUNT(*) FROM Bookings WHERE Text = 'Eins'") == 1
    assert capsys.readouterr().out.splitlines() == [LOG_WARNING]


def test_a_booking_with_bank_details_stops_after_the_first_failed_entry(tmp_db, failing_log, capsys):
    """Ein Satz und seine Zusatzfelder sind zwei Einträge: Scheitert der erste, folgt der zweite nicht – er stünde sonst ohne den Satz im Protokoll."""
    booking = tmp_db.insert_booking("2026-02-02", -10.0, text="Bank", booking_type="bank", log_description="Bankbewegung",
                                    bank_details={"end_to_end_id": "E2E-1", "bank_ref": "REF-1"})
    assert _count(tmp_db, f"SELECT COUNT(*) FROM BankTransactionDetails WHERE Booking_ID = {booking}") == 1
    assert failing_log == ["Bankbewegung"]
    assert capsys.readouterr().out.splitlines() == [LOG_WARNING]


def test_a_working_log_shows_no_warning(tmp_db, capsys):
    tmp_db.insert_article("Beratung", "Std.", 90, 19, "")
    assert capsys.readouterr().out == ""
