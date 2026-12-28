# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Grenzen des Firebird-Lesers (``importers/wiso_fdb/ods.py``).

Die WISO-Datenbank kommt als Upload und wird nicht als vertrauenswürdig gelesen. Ohne Grenzen ließe sich aus einer kleinen Datei beliebig
viel Speicher machen: ein Lauf der Satzkompression (RLE) über 128 Wiederholungen je zwei Byte, eine Fragmentkette, die auf sich zurückführt,
ein Differenzstrom aus lauter Sprüngen, ein Blob, dessen Seitenverzeichnis dieselbe Seite beliebig oft nennt, oder eine Seitengröße, mit der
sich negativ rechnen lässt. Geprüft wird:

* jede Grenze an einer kleinen Datei oder einem Satz, den die Prüfung selbst baut (die Grenzen sind Modulkonstanten, die bei jedem Aufruf
  gelesen werden – die Tests verkleinern sie): ``OdsLimit`` mit festem Text, sonst bleibt das Ergebnis, wie es war;
* dass beide echten Firebird-Dateien (``tests/fixtures/firebird/``) ohne Ablehnung lesbar bleiben und ihr größter Satz weit unter der
  Grenze liegt;
* der Weg bis zur Seite: Der Import meldet die Grenze mit einem festen Satz, liest und schreibt nichts, und weder eine Standarddatei noch die
  Nebentabelle der DATEV-Nummern außerhalb der Grenzen wird still übergangen.

Alle Dateien und Werte sind erfunden.
"""
import gzip
import json
import os
import pathlib
import shutil
import struct
from urllib.parse import parse_qs, urlsplit

import pytest

import userctx
from importers.wiso_fdb import WisoDatabase
from importers.wiso_fdb import ods as ods_module
from importers.wiso_fdb.catalog import Catalog
from importers.wiso_fdb.ods import (
    HEAD, HEAD_F, P_BLOB, R_BLOB, R_INCOMPLETE, OdsError, OdsFile, OdsLimit, apply_diff)
from server import handlers, wiso_upload
from tests.entry_form_helpers import bank_account, query, wiso_database, wiso_row
from tests.fdb_builder import TEXT, Column, FdbBuilder
from tests.wiso_upload_helpers import uploaded

FIXTURES = pathlib.Path(__file__).resolve().parent / 'fixtures' / 'firebird'
REAL_FILES = {'4k': 'firebird3_open_tx_4k', '8k': 'firebird3_open_tx_8k'}
LIMIT_TEXT = 'Die Datei enthält Daten außerhalb der Grenzen einer WISO-Datenbank.'


# ── Hilfen: Bytes, die ein Test selbst baut ──────────────────────────────────
def literal(data):
    """Ein RLE-Lauf, der ``data`` (höchstens 127 Byte) wörtlich kopiert."""
    assert 0 < len(data) < 128
    return bytes([len(data)]) + data


def repeated(count, byte=b'A'):
    """Ein RLE-Lauf, der ``byte`` ``count``-mal wiederholt (2 bis 128)."""
    assert 2 <= count <= 128
    return bytes([256 - count]) + byte


def fragment(flags, next_page=0, next_line=0, payload=b''):
    """Ein Slot, wie ``_assemble`` ihn liest: Satzkopf (mit Verweis auf das nächste Fragment, wenn ``R_INCOMPLETE``) und RLE-Daten."""
    head = bytearray(HEAD_F if flags & R_INCOMPLETE else HEAD)
    struct.pack_into('<IIHHB', head, 0, 0, 0, 0, flags, 0)
    if flags & R_INCOMPLETE:
        struct.pack_into('<I', head, ods_module.F_PAGE_OFF, next_page)
        struct.pack_into('<H', head, ods_module.F_LINE_OFF, next_line)
    return bytes(head) + payload


def assembler(slots):
    """Ein ``OdsFile`` ohne Datei, dessen ``slot`` die Slots aus ``slots`` (``{(Seite, Zeile): Bytes}``) liefert."""
    fake = object.__new__(OdsFile)
    fake.slot = lambda page_no, line: slots.get((page_no, line))
    return fake


def following(slots, reads):
    """Wie ``assembler``, aber jeder Zugriff auf einen Slot steht in ``reads`` – und eine Kette, die nach 50 Zugriffen noch nicht abgelehnt ist, bricht den
    Test ab, statt weiterzulaufen."""
    def slot(page_no, line):
        reads.append((page_no, line))
        assert len(reads) <= 50, 'die Kette wird über ihre erste Wiederholung hinaus verfolgt'
        return slots.get((page_no, line))
    fake = object.__new__(OdsFile)
    fake.slot = slot
    return fake


def segment(data):
    return struct.pack('<H', len(data)) + data


def blob_page(payload, page_size=1024, place=0, lead=0):
    """Eine Blobseite: Typ bei 0, die erste Seite ihres Blobs bei 16, ihr Platz darin bei 20, Länge der Nutzdaten bei 24, Nutzdaten ab 28."""
    page = bytearray(page_size)
    page[0] = P_BLOB
    struct.pack_into('<IIH', page, 16, lead, place, len(payload))
    page[28:28 + len(payload)] = payload
    return bytes(page)


def blob_record(level, length, vector):
    """Der Slot eines Blobs: Flag ``R_BLOB``, Stufe bei 12, Länge bei 20, Seitenverzeichnis ab 28."""
    record = bytearray(28 + 4 * len(vector))
    struct.pack_into('<H', record, 10, R_BLOB)
    record[12] = level
    struct.pack_into('<I', record, 20, length)
    for index, number in enumerate(vector):
        struct.pack_into('<I', record, 28 + 4 * index, number)
    return bytes(record)


def blob_file(record, pages, page_size=1024, forbidden=False):
    """Ein ``OdsFile`` ohne Datei, das für Relation 1, Satz 0 den Slot ``record`` hat und die Blobseiten aus ``pages`` (``{Nummer: Bytes}``)."""
    fake = object.__new__(OdsFile)
    fake.page_size, fake.max_records = page_size, 100
    fake.data_pages = lambda relation: [7]
    fake.slot = lambda page_no, line: record if (page_no, line) == (7, 0) else None

    def page(number):
        assert not forbidden, 'es wurde eine Seite gelesen'
        return pages.get(number, b'')
    fake.page = page
    return fake


def unpack(tmp_path, key):
    """Die echte Datei ``key`` entpackt nach ``tmp_path``."""
    target = tmp_path / f'{REAL_FILES[key]}.fdb'
    with gzip.open(FIXTURES / f'{REAL_FILES[key]}.fdb.gz', 'rb') as source, open(target, 'wb') as handle:
        shutil.copyfileobj(source, handle)
    return target


# ── OdsLimit ─────────────────────────────────────────────────────────────────
def test_the_refusal_has_a_fixed_text_and_is_an_ods_error():
    assert issubclass(OdsLimit, OdsError)
    assert str(OdsLimit()) == LIMIT_TEXT == 'Die Datei enthält Daten außerhalb der Grenzen einer WISO-Datenbank.'


def test_the_limits_are_the_documented_ones():
    assert ods_module.MAX_RECORD_BYTES == 1024 * 1024 and ods_module.MAX_FRAGMENTS == 4096
    assert ods_module.MAX_BLOB_BYTES == 256 * 1024 ** 2
    assert ods_module.PAGE_SIZES == {1024, 2048, 4096, 8192, 16384, 32768}


# ── RLE ──────────────────────────────────────────────────────────────────────
def test_an_rle_run_beyond_the_record_limit_is_refused(monkeypatch):
    monkeypatch.setattr(ods_module, 'MAX_RECORD_BYTES', 100)
    assert OdsFile.decompress(repeated(30) + repeated(70)) == b'A' * 100                          # genau die Grenze
    assert OdsFile.decompress(literal(b'x' * 100)) == b'x' * 100
    for data in (repeated(128), repeated(70) + repeated(70), literal(b'x' * 101)):
        with pytest.raises(OdsLimit):
            OdsFile.decompress(data)
    with pytest.raises(OdsLimit):
        OdsFile.decompress(literal(b'y' * 60) + literal(b'z' * 60))                              # wörtlich, über zwei Läufe


def test_the_limit_of_a_call_wins_over_the_default_and_zero_is_a_limit_too():
    assert OdsFile.decompress(repeated(10), 10) == b'A' * 10
    with pytest.raises(OdsLimit):
        OdsFile.decompress(repeated(10), 9)
    with pytest.raises(OdsLimit):
        OdsFile.decompress(literal(b'a'), 0)                                                     # 0 heißt: nichts mehr, nicht: keine Grenze
    assert OdsFile.decompress(b'', 0) == b''


def test_a_small_input_beyond_the_real_limit_is_refused_and_one_megabyte_is_still_read():
    one_mib = ods_module.MAX_RECORD_BYTES
    assert OdsFile.decompress(repeated(128) * (one_mib // 128)) == b'A' * one_mib
    with pytest.raises(OdsLimit):
        OdsFile.decompress(repeated(128) * (one_mib // 128 + 1))                                  # 16 KB Eingabe, ein Byte zu viel


def test_the_rle_answers_as_usual_below_the_limit():
    assert OdsFile.decompress(bytes([3, 65, 66, 67, 0])) == b'ABC'
    assert OdsFile.decompress(bytes([2, 65, 66, 254, 90, 0])) == b'ABZZ'
    assert OdsFile.decompress(bytes([10, 65, 66])) == b'AB'                                      # ein abgeschnittener Lauf liefert, was da ist
    assert OdsFile.decompress(bytes([200])) == b''


# ── Fragmente ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize('slots, visited', [
    pytest.param({(1, 0): fragment(R_INCOMPLETE, 1, 1), (1, 1): fragment(R_INCOMPLETE, 1, 0, literal(b'ab'))},
                 [(1, 0), (1, 1), (1, 1)], id='zurueck-zum-Anfang'),
    pytest.param({(1, 0): fragment(R_INCOMPLETE, 1, 0)}, [(1, 0)], id='ein-Fragment-zeigt-auf-sich'),
    pytest.param({(1, 0): fragment(R_INCOMPLETE, 1, 1), (1, 1): fragment(R_INCOMPLETE, 1, 2, literal(b'ab')),
                  (1, 2): fragment(R_INCOMPLETE, 1, 1, literal(b'cd'))},
                 [(1, 0), (1, 1), (1, 1), (1, 2), (1, 2)], id='die-Schleife-beginnt-im-zweiten-Glied'),
])
def test_a_fragment_chain_that_returns_to_itself_is_refused(monkeypatch, slots, visited):
    """Weder die Länge der Kette noch die des Satzes kann hier ablehnen – beide Grenzen liegen weit über dem, was die Kette je liest: Es ist allein die
    Prüfung auf ein Fragment, das schon in der Kette steht, und sie greift an der ersten Wiederholung. Ohne sie kreiste die Kette, bis eine der beiden
    Grenzen sie beendete (``visited``: jeder Slot, den die Kette bis dahin liest)."""
    monkeypatch.setattr(ods_module, 'MAX_FRAGMENTS', 10 ** 9)
    monkeypatch.setattr(ods_module, 'MAX_RECORD_BYTES', 10 ** 9)
    reads = []
    with pytest.raises(OdsLimit):
        following(slots, reads)._assemble(1, 0, R_INCOMPLETE, literal(b'xy'))
    assert reads == visited


def test_a_chain_of_distinct_fragments_is_assembled():
    chain = assembler({(1, 0): fragment(R_INCOMPLETE, 2, 5), (2, 5): fragment(R_INCOMPLETE, 3, 0, literal(b'-mitte-')),
                       (3, 0): fragment(0, 0, 0, literal(b'-ende'))})
    assert chain._assemble(1, 0, R_INCOMPLETE, literal(b'anfang')) == b'anfang-mitte--ende'
    assert assembler({})._assemble(1, 0, 0, literal(b'ganz')) == b'ganz'                          # kein Fragment: nichts zu verfolgen


def test_a_record_whose_continuation_is_missing_is_no_record():
    """Der Anfang allein sähe aus wie ein Satz mit leeren Feldern: ein Betrag, der fehlt, ein Konto, das fehlt."""
    chain = assembler({(1, 0): fragment(R_INCOMPLETE, 9, 9)})                                      # das nächste Fragment fehlt
    assert chain._assemble(1, 0, R_INCOMPLETE, literal(b'xy')) is None
    assert assembler({(1, 0): fragment(R_INCOMPLETE, 0, 0)})._assemble(1, 0, R_INCOMPLETE, literal(b'xy')) is None
    for second in (b'kurz', bytes(10) + bytes([R_INCOMPLETE, 0]) + bytes(3)):                       # kein Satzkopf; einer, der weitergeht, aber nicht sagt, wo
        short = {(1, 0): fragment(R_INCOMPLETE, 2, 0), (2, 0): second}
        assert assembler(short)._assemble(1, 0, R_INCOMPLETE, literal(b'xy')) is None


def test_a_chain_longer_than_the_limit_is_refused_and_one_of_exactly_that_length_is_not(monkeypatch):
    monkeypatch.setattr(ods_module, 'MAX_FRAGMENTS', 3)
    slots = {(1, 0): fragment(R_INCOMPLETE, 1, 1), (1, 1): fragment(R_INCOMPLETE, 1, 2, literal(b'1')),
             (1, 2): fragment(R_INCOMPLETE, 1, 3, literal(b'2')), (1, 3): fragment(0, 0, 0, literal(b'3'))}
    assert assembler(slots)._assemble(1, 0, R_INCOMPLETE, literal(b'0')) == b'0123'               # drei Fortsetzungen
    slots[(1, 3)] = fragment(R_INCOMPLETE, 1, 4, literal(b'3'))
    slots[(1, 4)] = fragment(0, 0, 0, literal(b'4'))
    with pytest.raises(OdsLimit):
        assembler(slots)._assemble(1, 0, R_INCOMPLETE, literal(b'0'))                              # vier: nicht mehr still gekürzt


def test_the_limit_counts_over_all_fragments_of_a_record(monkeypatch):
    monkeypatch.setattr(ods_module, 'MAX_RECORD_BYTES', 10)
    slots = {(1, 0): fragment(R_INCOMPLETE, 1, 1), (1, 1): fragment(R_INCOMPLETE, 1, 2, literal(b'abcd')),
             (1, 2): fragment(0, 0, 0, literal(b'efgh'))}
    with pytest.raises(OdsLimit):                                                                   # 4 + 4 + 4 = 12 > 10, jedes Stück für sich passt
        assembler(slots)._assemble(1, 0, R_INCOMPLETE, literal(b'wxyz'))
    slots[(1, 2)] = fragment(0, 0, 0, literal(b'ef'))
    assert assembler(slots)._assemble(1, 0, R_INCOMPLETE, literal(b'wxyz')) == b'wxyzabcdef'        # genau zehn


# ── Differenzstrom ───────────────────────────────────────────────────────────
def test_a_diff_stream_that_jumps_beyond_the_limit_is_refused(monkeypatch):
    monkeypatch.setattr(ods_module, 'MAX_RECORD_BYTES', 100)
    with pytest.raises(OdsLimit):
        apply_diff(bytes([128]), b'')                                                              # ein Sprung um 128
    with pytest.raises(OdsLimit):
        apply_diff(bytes([255]) * 101, b'a' * 10)                                                  # lauter kleine Sprünge
    with pytest.raises(OdsLimit):
        apply_diff(bytes([256 - 60, 127]) + b'x' * 127, b'a' * 10)                                  # ein wörtlicher Lauf über die Grenze
    with pytest.raises(OdsLimit):
        apply_diff(bytes([256 - 50, 256 - 50, 3]) + b'xyz', b'a' * 10)                              # zwei Sprünge, dann ein Lauf
    assert apply_diff(bytes([256 - 50, 3]) + b'xyz', b'a' * 60) == b'a' * 50 + b'xyz'               # darunter gilt der Strom
    assert apply_diff(bytes([256 - 100]), b'a' * 100) == b'a' * 100                                 # genau die Grenze


def test_a_diff_stream_of_jumps_beyond_the_real_limit_is_refused():
    jumps = ods_module.MAX_RECORD_BYTES // 128
    assert apply_diff(bytes([128]) * jumps, b'a' * ods_module.MAX_RECORD_BYTES) == b'a' * ods_module.MAX_RECORD_BYTES
    with pytest.raises(OdsLimit):
        apply_diff(bytes([128]) * (jumps + 1), b'a' * ods_module.MAX_RECORD_BYTES)                 # 8 KB Strom, über eine Million Byte Weg


def test_the_diff_answers_as_usual_below_the_limit():
    assert apply_diff(bytes([3]) + b'xyz', b'ab') == b'xyz'
    assert apply_diff(bytes([5]) + b'ab', b'abcdef') is None
    assert apply_diff(bytes([256 - 10]), b'abc') is None


# ── Blobs ────────────────────────────────────────────────────────────────────
def test_a_blob_that_names_a_page_twice_is_refused():
    pages = {20: blob_page(segment(b'abc')), 21: blob_page(segment(b'def'), place=1), 30: blob_page(struct.pack('<2I', 40, 40)),
             31: blob_page(struct.pack('<2I', 40, 41)), 40: blob_page(segment(b'abc')), 41: blob_page(segment(b'def'), place=1)}
    assert blob_file(blob_record(1, 6, [20, 21]), pages).blob(1, 0) == b'abcdef'                    # jede Seite einmal: gelesen
    assert blob_file(blob_record(2, 6, [31]), pages).blob(1, 0) == b'abcdef'
    for record in (blob_record(1, 6, [20, 20]),                                                     # Stufe 1: dieselbe Datenseite zweimal
                   blob_record(2, 6, [30]),                                                         # Stufe 2: dieselbe Datenseite zweimal im Zeigerblatt
                   blob_record(2, 6, [31, 31]),                                                     # Stufe 2: dasselbe Zeigerblatt zweimal
                   blob_record(2, 6, [31, 30])):                                                    # Stufe 2: eine Datenseite in zwei Zeigerblättern
        with pytest.raises(OdsLimit):
            blob_file(record, pages).blob(1, 0)


def test_a_directory_that_repeats_a_page_over_two_levels_is_refused_at_the_second_mention():
    """Das Zeigerblatt nennt viele Male dieselbe Seite, das Verzeichnis des Blobs viele Male dasselbe Blatt: Gelesen würde (Seite/4)² Mal."""
    reads = []
    pages = {30: blob_page(struct.pack('<I', 41) * 240), 41: blob_page(segment(b'x'))}
    blob = blob_file(blob_record(2, 1, [30] * 200), pages)
    real = blob.page
    blob.page = lambda number: reads.append(number) or real(number)
    with pytest.raises(OdsLimit):
        blob.blob(1, 0)
    assert reads == [30, 41]                                                                        # jede Seite einmal, dann Schluss


def test_a_blob_longer_than_the_limit_is_refused(monkeypatch):
    monkeypatch.setattr(ods_module, 'MAX_BLOB_BYTES', 100)
    pages = {20: blob_page(segment(b'q' * 100))}
    assert blob_file(blob_record(1, 100, [20]), pages).blob(1, 0) == b'q' * 100                    # genau die Grenze (der Strom hat zwei Byte mehr)
    with pytest.raises(OdsLimit):
        blob_file(blob_record(1, 101, [20]), pages, forbidden=True).blob(1, 0)                      # gar keine Seite wird gelesen
    with pytest.raises(OdsLimit):
        blob_file(blob_record(0, 2 ** 32 - 1, []), {}, forbidden=True).blob(1, 0)                   # auch ein Blob im Satz selbst


def test_a_stream_much_longer_than_the_blob_says_is_refused(monkeypatch):
    """Die Länge im Kopf ist 10, das Verzeichnis nennt aber genug verschiedene Seiten für Kilobytes: Mehr als Länge plus eine Seite wird nie gelesen."""
    pages = {20 + place: blob_page(segment(b'z' * 900), place=place) for place in range(3)}
    with pytest.raises(OdsLimit):
        blob_file(blob_record(1, 10, [20, 21, 22]), pages).blob(1, 0)
    assert blob_file(blob_record(1, 900, [20]), pages).blob(1, 0) == b'z' * 900                      # eine Seite Spielraum: die Längenpräfixe passen


def test_a_blob_in_several_segments_is_read_whole():
    first, second = b'a' * 40, b'b' * 60
    pages = {20: blob_page(segment(first) + segment(second))}
    assert blob_file(blob_record(1, 100, [20]), pages).blob(1, 0) == first + second


def test_a_blob_inside_the_record_and_a_missing_page_are_read_as_usual():
    inline = blob_record(0, 3, []) + segment(b'xyz')
    assert blob_file(inline, {}).blob(1, 0) == b'xyz'
    assert blob_file(blob_record(1, 3, [99]), {}).blob(1, 0) == b''                                 # eine Seite, die es nicht gibt: leer


# ── Seitengröße ──────────────────────────────────────────────────────────────
def header_with(tmp_path, page_size):
    builder = FdbBuilder()
    builder.table('T', [Column('A', TEXT, 5)]).add(A='x')
    data = bytearray(builder.build())
    struct.pack_into('<H', data, 16, page_size)
    path = tmp_path / f'seite_{page_size}.fdb'
    path.write_bytes(bytes(data))
    return str(path)


@pytest.mark.parametrize('page_size', [0, 1, 512, 1000, 1023, 3000, 4097, 65535, 65536 - 1024])
def test_an_impossible_page_size_is_no_firebird_file(tmp_path, page_size):
    with pytest.raises(OdsError, match='keine Firebird-Datei') as raised:
        OdsFile(header_with(tmp_path, page_size))
    assert not isinstance(raised.value, OdsLimit)


@pytest.mark.parametrize('page_size', sorted(ods_module.PAGE_SIZES))
def test_every_page_size_firebird_knows_is_accepted(tmp_path, page_size):
    builder = FdbBuilder(page_size=page_size)
    builder.table('T', [Column('A', TEXT, 5)]).add(A='x')
    path = builder.write(str(tmp_path / f'ok_{page_size}.fdb'))
    with OdsFile(path) as ods:
        assert ods.page_size == page_size
    with Catalog(path) as catalog:
        assert [row['A'] for row in catalog.rows('T')] == ['x']


# ── eine Datei, ein Satz über der Grenze ─────────────────────────────────────
def test_a_record_over_the_limit_in_a_real_file_is_refused_not_cut(tmp_path, monkeypatch):
    builder = FdbBuilder(page_size=16384)
    table = builder.table('WEIT', [Column('TXT', TEXT, 5000)])
    table.add(TXT='x' * 5000)
    path = builder.write(str(tmp_path / 'weit.fdb'))
    with OdsFile(path) as ods:
        relation = next(iter(ods.relations - {0}))
        assert max(len(raw) for _fmt, raw in ods.rows(relation)) >= 5000
        monkeypatch.setattr(ods_module, 'MAX_RECORD_BYTES', 4000)
        with pytest.raises(OdsLimit):
            list(ods.rows(relation))


# ── die echten Dateien ───────────────────────────────────────────────────────
@pytest.mark.parametrize('key', list(REAL_FILES))
def test_the_real_fixtures_read_without_refusal(tmp_path, key):
    """Zwei echte Firebird-3-Dateien (4 KB und 8 KB Seiten, der Satz mit 12 000 Zeichen über mehrere Fragmente, ein Blob): Keine Grenze greift,
    und der größte Satz liegt weit unter der Grenze von 1 MiB – schon unter den 64 KB, die Firebird selbst einem Satz erlaubt."""
    path = unpack(tmp_path, key)
    largest = 0
    with OdsFile(str(path)) as ods:
        assert ods.page_size == {'4k': 4096, '8k': 8192}[key]
        for relation in sorted(ods.relations):
            for _fmt, raw in ods.rows(relation):
                largest = max(largest, len(raw))
    assert 0 < largest < 64 * 1024
    with Catalog(str(path)) as catalog:
        rows = list(catalog.rows('T', blobs=True))
    assert rows and all('ID' in row for row in rows)


# ── der Weg bis zur Seite ────────────────────────────────────────────────────
@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Upload-Bank', 1800)
    return tmp_db


def good_file(tmp_path, name='a.fdb'):
    return wiso_database(tmp_path / name, [wiso_row(4980, 1200, 119.0, 'U-1'), wiso_row(1200, 8400, 500.0, 'U-2')])


def stored_result():
    with open(os.path.join(userctx.user_data_dir(), 'wiso_fdb_result.json'), encoding='utf-8') as handle:
        return json.load(handle)


def query_of(location):
    return {key: values[0] for key, values in parse_qs(urlsplit(location).query).items()}


def refusing_rows(monkeypatch, when):
    """``OdsFile.rows`` wirft ``OdsLimit``, wo ``when(Datei, Relation)`` es sagt."""
    real = OdsFile.rows

    def rows(self, relation_id):
        if when(self, relation_id):
            raise OdsLimit()
        yield from real(self, relation_id)
    monkeypatch.setattr(OdsFile, 'rows', rows)


@pytest.mark.parametrize('when', [
    pytest.param(lambda ods, relation: True, id='schon-beim-Oeffnen'),
    pytest.param(lambda ods, relation: relation >= 128, id='beim-Lesen-der-Tabellen'),
])
def test_the_import_reports_the_limit_and_writes_nothing(db, tmp_path, monkeypatch, when):
    fields = uploaded(good_file(tmp_path))
    refusing_rows(monkeypatch, when)
    status, location = handlers.handle_wiso_fdb_import(db, fields)
    assert status == 303
    assert query_of(location) == {'wiso_fdb': 'error', 'msg': handlers.WISO_FDB_LIMIT}
    assert handlers.WISO_FDB_LIMIT == ('Die hochgeladene Datei enthält Daten außerhalb der Grenzen einer WISO-Datenbank und wird nicht gelesen. '
                                       'Es wurde nichts importiert.')
    for table in ('Bookings', 'Assets', 'Contacts', 'Invoices'):
        assert query(db, f'SELECT COUNT(*) FROM {table}') == [(0,)], table
    assert stored_result()['unreadable'] is True and stored_result()['too_large'] is True
    assert stored_result()['errors'] == [] and stored_result()['imported'] == 0
    for text in (location, json.dumps(stored_result())):
        assert 'upload_tmp' not in text and str(tmp_path) not in text and wiso_upload.upload_root() not in text
    assert not os.path.isdir(wiso_upload.upload_root()) or os.listdir(wiso_upload.upload_root()) == []      # der Zwischenordner ist weg


def test_a_file_that_is_no_firebird_file_is_still_just_unreadable(db, tmp_path):
    garbage = tmp_path / 'kaputt.fdb'
    garbage.write_bytes(b'kein Firebird, nur Text' * 200)
    fields = uploaded(garbage)
    status, location = handlers.handle_wiso_fdb_import(db, fields)
    assert query_of(location)['msg'] == handlers.WISO_FDB_UNREADABLE
    assert stored_result()['unreadable'] is True and 'too_large' not in stored_result()


def test_a_standard_file_beyond_the_limits_is_never_skipped(db, tmp_path, monkeypatch):
    """Auch ein Standard-Kontenrahmen außerhalb der Grenzen hält den Import an, mit demselben Satz wie die Mandantendatei: Er liefe sonst mit anderen
    Konten, als die Datei meint."""
    fields = uploaded(good_file(tmp_path), standard=good_file(tmp_path, 'b.fdb'))
    refusing_rows(monkeypatch, lambda ods, relation: os.path.basename(ods.path) == wiso_upload.WISO_STANDARD_DB)
    status, location = handlers.handle_wiso_fdb_import(db, fields)
    assert query_of(location) == {'wiso_fdb': 'error', 'msg': handlers.WISO_FDB_LIMIT}
    assert query(db, 'SELECT COUNT(*) FROM Bookings') == [(0,)]


DATEV_FORMAT_ROW = {'NAME': 'Datev-Format', 'CONSULTANT_NO': '4711', 'CLIENT_NO': '12', 'USERPASSWORD': ''}


def file_with_datev_numbers(tmp_path):
    """Eine Mandantendatei mit der Nebentabelle ``SYS_FINACCSYSTEMS``; geliefert wird ihr Pfad und die Nummer ihrer Relation."""
    path = wiso_database(tmp_path / 'a.fdb', [wiso_row(4980, 1200, 119.0, 'U-1')], systems=[DATEV_FORMAT_ROW])
    with Catalog(str(path)) as catalog:
        return path, catalog.relation_id['SYS_FINACCSYSTEMS']


def test_a_side_table_beyond_the_limits_stops_the_import_like_any_other(db, tmp_path, monkeypatch):
    """Berater- und Mandantennummer stehen in der Nebentabelle ``SYS_FINACCSYSTEMS``: Ein Lesefehler dort hält den Import nie auf
    (``datev_numbers_unreadable``). Eine Grenze des Lesers ist kein Lesefehler – liegt die Tabelle außerhalb der Grenzen, endet der Import mit demselben
    festen Satz wie bei jeder anderen Tabelle, und nichts ist geschrieben."""
    path, side_table = file_with_datev_numbers(tmp_path)
    fields = uploaded(path)
    refusing_rows(monkeypatch, lambda ods, relation: relation == side_table)
    status, location = handlers.handle_wiso_fdb_import(db, fields)
    assert status == 303
    assert query_of(location) == {'wiso_fdb': 'error', 'msg': handlers.WISO_FDB_LIMIT}
    for table in ('Bookings', 'Assets', 'Contacts', 'Invoices'):
        assert query(db, f'SELECT COUNT(*) FROM {table}') == [(0,)], table
    assert stored_result()['unreadable'] is True and stored_result()['too_large'] is True
    assert stored_result()['errors'] == [] and stored_result()['imported'] == 0 and stored_result()['datev_numbers_set'] == 0
    assert not os.path.isdir(wiso_upload.upload_root()) or os.listdir(wiso_upload.upload_root()) == []      # der Zwischenordner ist weg


def test_the_reader_of_the_datev_numbers_passes_a_limit_on(tmp_path, monkeypatch):
    path, side_table = file_with_datev_numbers(tmp_path)
    with WisoDatabase(str(path)) as wiso:
        assert wiso.datev_numbers() == ('4711', '12')                                              # ohne Grenze liest er die Nummern
        refusing_rows(monkeypatch, lambda ods, relation: relation == side_table)
        with pytest.raises(OdsLimit):
            wiso.datev_numbers()
        with pytest.raises(OdsLimit):
            wiso.read()
        assert wiso._datev_numbers_unreadable is False                                             # eine Grenze ist kein „nicht lesbar“


def test_the_database_class_gives_the_refusal_on_and_closes_the_first_file(tmp_path, monkeypatch):
    client, standard = str(good_file(tmp_path)), str(good_file(tmp_path, 'b.fdb'))
    closed = []
    real_close = Catalog.close
    monkeypatch.setattr(Catalog, 'close', lambda self: closed.append(os.path.basename(self.ods.path)) or real_close(self))
    refusing_rows(monkeypatch, lambda ods, relation: os.path.basename(ods.path) == 'b.fdb')
    with pytest.raises(OdsLimit):
        WisoDatabase(client, standard)
    assert closed == ['a.fdb']                                                                      # die Mandantendatei bleibt nicht offen


def test_the_refusal_names_no_path_and_no_value():
    text = str(OdsLimit())
    assert '/' not in text and '\\' not in text and not any(char.isdigit() for char in text)
