# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""SQL-Protokoll (``DocumentParser.log_sql``): das lesbare Protokoll und das zum Nachspielen.

``sql_operations.log`` ist zum Lesen: Der Befehl steht mit zusammengefasstem Leerraum da (eine mehrzeilige, eingerückte Vorlage in einer Zeile),
ein Eintrag belegt genau die Zeilen des Formats, kein Wert täuscht einen Kopf oder einen anderen Eintrag vor – Zeilenumbrüche und andere
Steuerzeichen in Beschreibung, Befehl und Parametern stehen sichtbar maskiert da, ein Umbruch im Wert bleibt, wo er ist.

``sql_operations.sql`` ist zum Nachspielen: ein Befehl samt ``;`` je Eintrag. Leerraum außerhalb von Zeichenketten, Bezeichnern in
Anführungszeichen und Kommentaren wird zu einem Leerzeichen; deren Inhalt bleibt Byte für Byte, sodass das Nachspielen dieselben Werte
schreibt – auch bei mehrzeiligen Formularwerten (``Database._log_sql``) und bei Tabulatoren. Ein Wert mit Zeilenumbruch verteilt seinen
Eintrag auf mehrere Zeilen.

Wer die beiden Dateien liest: Rotation und Komprimierung arbeiten auf Bytes (tests/test_log_rotation.py), ``stock_reset`` löscht nach dem
Dateinamen (tests/test_stock_reset.py), die Tests der Schreibwege lesen die Datei mit ``splitlines`` und suchen ihre einzeiligen Befehle
(sie enthalten keinen Zeilenumbruch in einem Wert). Das SQL-Protokoll der SQL-Konsole steht in tests/test_sql_console_modes.py. Alle Namen
und Werte sind erfunden.
"""
import contextlib
import os
import random
import re
import sqlite3

import pytest

import userctx
from db import Database
from document_parser import DocumentParser, _mask_log_text, _readable_text, _replay_text, sql_pieces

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
    assert lines[4].startswith("SQL: INSERT INTO Articles (Name, Unit, UnitPrice, TaxRate, Description, Active) VALUES ('Beratung', 'Std.', 900000, 19, '")
    assert "Rechnung RE-1 storniert" in lines[4] and "Erste Zeile\\n\\tZweite  Zeile" in lines[4]
