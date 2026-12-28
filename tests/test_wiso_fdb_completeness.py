# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Eine unvollständige Datei der WISO-Datenbank wird erkannt und nie halb importiert.

* **Der Leser** merkt sich jede Seite, auf die die Datei verweist und die nicht da ist (``missing_pages``): die Kopie brach ab, eine Seite ist genullt oder
  gehört zu einer anderen Tabelle. Gemessen an echten Firebird-Dateien: In einer ganzen Datei fehlt nie eine, und was fehlt, bleibt nie ungesagt.
* **Texte** (Blobs) liest er in jeder Form, die Firebird schreibt: in vielen Segmenten, als Strom, in einer Tabelle mit mehreren Zeigerseiten.
* **Der Import** lehnt so eine Datei ab, bevor er etwas schreibt – auch, wenn sie der Standard-Kontenrahmen ist. Eine zweite Datei, die gar keiner ist,
  übergeht er nicht.

Die echten Dateien liegen unter ``tests/fixtures/firebird/`` (Inhalt erfunden), alle anderen baut ``tests/fdb_builder.py``.
"""
import gzip
import json
import os
import pathlib
import random
import struct

import pytest

import userctx
from importers.wiso_fdb import OdsLimit, StandardChartError, WisoDatabase
from importers.wiso_fdb import ods as ods_module
from importers.wiso_fdb.catalog import Catalog
from importers.wiso_fdb.ods import P_BLOB, P_DATA, P_POINTER, OdsFile
from server import handlers
from server.pages_miscellaneous import PageMiscellaneous
from tests.entry_form_helpers import bank_account, query, wiso_database, wiso_row
from tests.fdb_builder import BLOB, LONG, TEXT, Column, FdbBuilder
from tests.test_wiso_fdb_limits import blob_file, blob_page, blob_record, query_of, segment, stored_result
from tests.wiso_file_helpers import WisoFile
from tests.wiso_upload_helpers import uploaded

FIXTURES = pathlib.Path(__file__).resolve().parent / 'fixtures' / 'firebird'
REAL_FILES = ('firebird3_open_tx_4k', 'firebird3_open_tx_8k', 'firebird3_blobs_4k')
TABLES = ('Bookings', 'Assets', 'Contacts', 'Invoices', 'InvoiceItems', 'BookingSources', 'Accounts', 'ChartOfAccounts')


@pytest.fixture(scope='module')
def real():
    """Die echten Dateien, ausgepackt: ``{Name: Bytes}``."""
    return {name: gzip.decompress((FIXTURES / f'{name}.fdb.gz').read_bytes()) for name in REAL_FILES}


@pytest.fixture
def db(tmp_db):
    os.makedirs(userctx.user_data_dir(), exist_ok=True)
    bank_account(tmp_db, 'Giro', 1800)
    return tmp_db


def saved(tmp_path, data, name='kopie.fdb'):
    path = tmp_path / name
    path.write_bytes(bytes(data))
    return str(path)


def whole(path):
    """Alle Sätze aller eigenen Tabellen (mit Texten) und was dem Leser dabei auffiel: ``({Tabelle: Sätze}, fehlende Seiten, zu kurze Texte, unlesbare
    Sätze, Sätze ohne bekannten Vorgang)``."""
    with Catalog(path) as catalog:
        rows = {name: sorted((repr(sorted(row.items())) for row in catalog.rows(name, blobs=True))) for name in catalog.table_names()}
        stats = catalog.version_stats()
        return rows, catalog.missing_pages(), catalog.cut_blobs(), stats['unreadable'], stats['unknown']


# ── Echte Dateien ────────────────────────────────────────────────────────────
@pytest.mark.parametrize('name', REAL_FILES)
def test_nothing_is_missing_in_a_whole_file(tmp_path, real, name):
    """Auch nicht in den Systemtabellen und in Tabellen mit leeren, freigegebenen und wieder belegten Seiten."""
    path = saved(tmp_path, real[name])
    rows, *findings = whole(path)
    assert rows and findings == [0, 0, 0, 0]
    with OdsFile(path) as ods:
        for relation in ods.relations:
            for _row in ods.rows(relation):
                pass
        assert ods.missing_pages() == 0 and len(ods.relations) > 30


def damaged(raw, size, how, chance, used):
    """Eine beschädigte Kopie: am Ende abgeschnitten, mit genullten Seiten oder mit Seiten, an deren Stelle eine andere steht (``used``: die gelesenen)."""
    if how == 'cut':
        return raw[:chance.randrange(size, len(raw))]
    data = bytearray(raw)
    for page in chance.sample(used, chance.randrange(1, 4)):
        other = chance.choice(used)
        data[page * size:(page + 1) * size] = bytes(size) if how == 'zeroed' else raw[other * size:(other + 1) * size]
    return bytes(data)


@pytest.mark.parametrize('how', ['cut', 'zeroed', 'swapped'])
@pytest.mark.parametrize('name', REAL_FILES)
def test_whatever_a_damaged_file_loses_is_never_lost_in_silence(tmp_path, monkeypatch, real, name, how):
    """Sind die Sätze andere als in der ganzen Datei, dann weiß es der Leser."""
    raw, used, original = real[name], set(), OdsFile.page
    with monkeypatch.context() as patch:
        patch.setattr(OdsFile, 'page', lambda self, number: used.add(number) or original(self, number))
        complete, *_ = whole(saved(tmp_path, raw))
    size, chance, noticed = struct.unpack_from('<H', raw, 16)[0], random.Random(f'{name} {how}'), 0
    for _ in range(12):
        rows, *findings = whole(saved(tmp_path, damaged(raw, size, how, chance, sorted(used))))
        if rows != complete:
            assert any(findings)
            noticed += 1
    assert noticed


def test_the_texts_of_a_table_behind_a_shortened_pointer_page_are_the_right_ones(tmp_path, real):
    """Nach Löschungen nennt die erste Zeigerseite der Tabelle weniger Seiten, als sie Plätze hat; die Nummern der Sätze auf der zweiten zählen trotzdem
    ab dem vollen Blatt."""
    path = saved(tmp_path, real['firebird3_blobs_4k'])
    with Catalog(path) as catalog:
        ods = catalog.ods
        relation = catalog.relation_id['A']
        first = ods.page(ods._heads[relation])
        assert struct.unpack_from('<H', first, 24)[0] < ods.pages_per_pointer == 808 < len(ods.data_pages(relation))
        rows = {row['ID']: row['MEMO'] for row in catalog.rows('A', blobs=True)}
    assert sorted(rows) == [number for number in range(1, 861) if not 740 <= number <= 800]
    assert rows == {number: f'Memo {number}' + 'xyz' * 300 if number >= 700 else None for number in rows}


def test_a_text_is_read_in_every_form_the_source_writes(tmp_path, real):
    """Achttausend Segmente (das sprengte einmal die Grenze der Länge), ein Segment, und zwei Ströme: Die haben keine Längenpräfixe."""
    with Catalog(saved(tmp_path, real['firebird3_blobs_4k'])) as catalog:
        texts = {row['ID']: row['MEMO'] for row in catalog.rows('B', blobs=True)}
        assert catalog.cut_blobs() == 0
    assert texts == {1001: 'xb' * 4000, 1002: 'ein Segment', 2001: 'kurzer Strom', 2002: 'Gruesse aus dem Strom, ' * 1000}


# ── Einzelne Schäden, gebaut ─────────────────────────────────────────────────
PAGE = 2048


def built(rows=300):
    """Eine Datei mit einer Tabelle über mehrere Datenseiten: ``(Bytes, Relation)``."""
    builder = FdbBuilder(page_size=PAGE)
    table = builder.table('T', [Column('ID', LONG, 4), Column('TXT', TEXT, 40), Column('MEMO', BLOB, 8, sub_type=1)])
    for number in range(rows):
        table.add(ID=number, TXT=f'Satz {number}', MEMO='kurz' if number < 5 else None)
    return bytearray(builder.build()), table.relation_id


def pages_of(data, relation):
    """``(Nummer der Zeigerseite, [Nummern ihrer Datenseiten])``."""
    for number in range(len(data) // PAGE):
        if data[number * PAGE] == P_POINTER and struct.unpack_from('<H', data, number * PAGE + 26)[0] == relation:
            count = struct.unpack_from('<H', data, number * PAGE + 24)[0]
            return number, list(struct.unpack_from(f'<{count}I', data, number * PAGE + 32))
    raise AssertionError('keine Zeigerseite')


def read(tmp_path, data):
    """``(Zahl der Sätze, fehlende Seiten)``."""
    with Catalog(saved(tmp_path, data)) as catalog:
        return catalog.count('T'), catalog.missing_pages()


@pytest.mark.parametrize('damage', ['zeroed', 'other-type', 'other-table', 'other-place', 'cut-in-the-page', 'cut-before-the-page'])
def test_a_data_page_that_is_not_what_the_file_calls_it_is_missing(tmp_path, damage):
    data, relation = built()
    _pointer, numbers = pages_of(data, relation)
    last = max(numbers)
    at = last * PAGE
    if damage == 'zeroed':
        data[at:at + PAGE] = bytes(PAGE)
    elif damage == 'other-type':
        data[at] = P_BLOB
    elif damage == 'other-table':
        struct.pack_into('<H', data, at + 20, relation + 1)
    elif damage == 'other-place':
        struct.pack_into('<I', data, at + 16, 0)
    else:
        # Die Seite ans Ende der Datei legen und dort abschneiden
        end = len(data) // PAGE
        struct.pack_into('<I', data, _pointer * PAGE + 32 + numbers.index(last) * 4, end)
        data += data[at:at + PAGE]
        del data[end * PAGE + (PAGE - 1 if damage == 'cut-in-the-page' else 0):]
    count, missing = read(tmp_path, data)
    assert count < 300 and missing == 1


def test_the_whole_built_file_misses_nothing(tmp_path):
    data, _relation = built()
    assert read(tmp_path, data) == (300, 0)


@pytest.mark.parametrize('damage', ['gone', 'other-table', 'other-place', 'next-is-gone', 'next-is-itself'])
def test_a_pointer_page_that_is_not_what_the_file_calls_it_is_missing(tmp_path, damage):
    data, relation = built()
    pointer, _numbers = pages_of(data, relation)
    at = pointer * PAGE
    if damage == 'gone':
        data[at:at + PAGE] = bytes(PAGE)
    elif damage == 'other-table':
        struct.pack_into('<H', data, at + 26, relation + 1)
    elif damage == 'other-place':
        struct.pack_into('<I', data, at + 16, 3)
    else:
        struct.pack_into('<I', data, at + 20, pointer if damage == 'next-is-itself' else 999_999)
    count, missing = read(tmp_path, data)
    assert missing == 1 and count == (300 if damage.startswith('next') else 0)


def test_a_place_without_a_page_is_no_damage(tmp_path):
    """Eine leere Seite gibt die Quelle frei; auf ihrem Platz steht dann 0."""
    data, relation = built()
    pointer, _numbers = pages_of(data, relation)
    struct.pack_into('<I', data, pointer * PAGE + 32 + 4, 0)
    count, missing = read(tmp_path, data)
    assert 0 < count < 300 and missing == 0


def test_a_missing_page_counts_once_however_often_the_table_is_read(tmp_path):
    data, relation = built()
    _pointer, numbers = pages_of(data, relation)
    data[numbers[2] * PAGE] = 0
    with Catalog(saved(tmp_path, data)) as catalog:
        for _ in range(3):
            catalog.count('T')
        assert catalog.missing_pages() == 1


def test_a_record_whose_format_the_file_does_not_know_counts_as_unreadable(tmp_path):
    data, relation = built(rows=3)
    _pointer, numbers = pages_of(data, relation)
    at = numbers[0] * PAGE
    offset = struct.unpack_from('<H', data, at + 24 + 5 * 4)[0]                                     # vorn stehen die drei Texte, dann die drei Sätze
    data[at + offset + 12] = 7
    with Catalog(saved(tmp_path, data)) as catalog:
        assert catalog.count('T') == catalog.count('T') == 2
        assert catalog.version_stats() == {'uncommitted': 0, 'unreadable': 1, 'unknown': 0} and catalog.missing_pages() == 0


def test_a_record_whose_rest_is_missing_counts_as_unreadable(tmp_path):
    """Der Satz verspricht eine Fortsetzung und nennt keine Seite dafür."""
    data, relation = built(rows=3)
    _pointer, numbers = pages_of(data, relation)
    at = numbers[0] * PAGE
    offset = at + struct.unpack_from('<H', data, at + 24 + 5 * 4)[0]
    data[offset + 10] |= ods_module.R_INCOMPLETE
    data[offset + 16:offset + 22] = bytes(6)
    with Catalog(saved(tmp_path, data)) as catalog:
        assert sorted(row['ID'] for row in catalog.rows('T')) == [0, 1] and catalog.version_stats()['unreadable'] == 1


# ── Texte ────────────────────────────────────────────────────────────────────
def counted(record, segments):
    record = bytearray(record)
    struct.pack_into('<I', record, 16, segments)
    return bytes(record)


def test_many_segments_do_not_make_a_text_too_long():
    """Jedes Segment trägt zwei Bytes Länge: Bei 500 Segmenten zu einem Byte ist der Strom dreimal so lang wie der Text."""
    parts = [segment(b'a') * 300, segment(b'b') * 300]
    pages = {20: blob_page(parts[0]), 21: blob_page(parts[1], place=1)}
    blob = blob_file(counted(blob_record(1, 600, [20, 21]), 600), pages)
    assert blob.blob(1, 0) == b'a' * 300 + b'b' * 300 and blob.cut_blobs() == 0


def test_segments_count_towards_the_limit(monkeypatch):
    monkeypatch.setattr(ods_module, 'MAX_BLOB_BYTES', 100)
    with pytest.raises(OdsLimit):
        blob_file(counted(blob_record(1, 40, [20]), 31), {}, forbidden=True).blob(1, 0)               # 40 + 2 · 31 > 100


def test_a_stream_has_no_segments():
    record = bytearray(blob_record(1, 300, [20]))
    struct.pack_into('<H', record, 10, ods_module.R_BLOB | ods_module.R_STREAM)
    assert blob_file(bytes(record), {20: blob_page(b'x' * 300)}).blob(1, 0) == b'x' * 300
    inline = bytearray(blob_record(0, 5, []) + b'Strom und Rest')
    struct.pack_into('<H', inline, 10, ods_module.R_BLOB | ods_module.R_STREAM)
    assert blob_file(bytes(inline), {}).blob(1, 0) == b'Strom'


def test_a_text_that_is_not_all_there_is_counted_and_a_missing_page_as_well():
    short = blob_file(blob_record(1, 9, [20]), {20: blob_page(segment(b'abc'))})
    assert short.blob(1, 0) == b'abc' and (short.cut_blobs(), short.missing_pages()) == (1, 0)
    gone = blob_file(blob_record(1, 3, [99]), {})
    assert gone.blob(1, 0) == b'' and (gone.cut_blobs(), gone.missing_pages()) == (1, 1)
    nowhere = blob_file(blob_record(1, 3, [99]), {})
    assert nowhere.blob(1, 5) == b'' == nowhere.blob(1, 5) and (nowhere.cut_blobs(), nowhere.missing_pages()) == (1, 0)
    assert nowhere.blob(0, 0) == b'' and nowhere.cut_blobs() == 1                                    # der leere Verweis ist kein Text


def test_a_directory_page_that_names_more_than_it_holds_is_read_to_its_end():
    page = bytearray(blob_page(struct.pack('<I', 41)))
    struct.pack_into('<H', page, 24, 65_535)
    assert blob_file(blob_record(2, 1, [30]), {30: bytes(page), 41: blob_page(segment(b'x'))}).blob(1, 0) == b'x'


@pytest.mark.parametrize('level', [1, 2])
@pytest.mark.parametrize('what, value', [('lead', 5), ('place', 5)])
def test_a_page_of_another_text_or_place_is_missing(level, what, value):
    """Jede Blobseite nennt die erste Seite ihres Blobs und ihren Platz darin: Eine vertauschte ergäbe sonst still den Text eines anderen Satzes."""
    record = blob_record(level, 6, [40, 41] if level == 1 else [30])
    pages = {30: blob_page(struct.pack('<2I', 40, 41)), 40: blob_page(segment(b'abc')), 41: blob_page(segment(b'def'), place=1)}
    assert blob_file(record, pages).blob(1, 0) == b'abcdef'
    blob = blob_file(record, {**pages, 41: blob_page(segment(b'def'), **{'place': 1, what: value})})
    assert blob.blob(1, 0) == b'abc' and (blob.missing_pages(), blob.cut_blobs()) == (1, 1)


@pytest.mark.parametrize('one, other', [(0, 1), (0, -1)], ids=['ein Text', 'zwei Texte'])
def test_swapped_text_pages_of_a_real_file_are_noticed(tmp_path, monkeypatch, real, one, other):
    data, size, used, original = bytearray(real['firebird3_blobs_4k']), 4096, set(), OdsFile._named_page
    with monkeypatch.context() as patch:
        patch.setattr(OdsFile, '_named_page', lambda self, number, kind: (kind == P_BLOB and used.add(number)) or original(self, number, kind))
        whole(saved(tmp_path, data))
    first, second = sorted(used)[one], sorted(used)[other]
    data[first * size:(first + 1) * size], data[second * size:(second + 1) * size] = (
        data[second * size:(second + 1) * size], data[first * size:(first + 1) * size])
    _rows, missing, *_ = whole(saved(tmp_path, data))
    assert missing == 2


def test_texts_that_many_records_share_are_refused(tmp_path):
    """In einer echten Datei gehört jeder Text zu einem Satz; zusammen sind sie nie größer als die Datei. Dreihundert Sätze auf denselben Text wären es."""
    builder = FdbBuilder(page_size=16384)
    table = builder.table('T', [Column('ID', LONG, 4), Column('MEMO', BLOB, 8, sub_type=1)])
    for number in range(300):
        table.add(ID=number, MEMO='x' * 2500 if number == 0 else 'kurz')
    with Catalog(builder.write(str(tmp_path / 'a.fdb'))) as catalog:
        assert sum(len(row['MEMO']) for row in catalog.rows('T', blobs=True)) == 2500 + 299 * 4
        first, original = next(row['MEMO'] for row in catalog.rows('T')), OdsFile.blob
        assert catalog.ods.size < 300 * 2500
        with pytest.MonkeyPatch.context() as patch, pytest.raises(OdsLimit):
            patch.setattr(OdsFile, 'blob', lambda self, _relation, _number: original(self, *first))
            list(catalog.rows('T', blobs=True))


@pytest.mark.parametrize('offset, length', [(PAGE - 10, 40), (100, 5)])
def test_a_place_that_is_no_whole_record_counts_as_unreadable(tmp_path, offset, length):
    """Der Platz weist über die Seite hinaus oder ist kürzer als der Kopf eines Satzes."""
    data, relation = built(rows=3)
    _pointer, numbers = pages_of(data, relation)
    struct.pack_into('<HH', data, numbers[0] * PAGE + 24 + 5 * 4, offset, length)
    with Catalog(saved(tmp_path, data)) as catalog:
        assert sorted(row['ID'] for row in catalog.rows('T')) == [0, 1] and catalog.version_stats()['unreadable'] == 1


# ── Der Import ───────────────────────────────────────────────────────────────
def stock(db):
    return {table: query(db, f'SELECT COUNT(*) FROM {table}')[0][0] for table in TABLES}


def big_file(tmp_path, name='gross.fdb', count=600):
    """Eine Mandantendatei, deren Buchungen über mehrere Seiten gehen."""
    file = WisoFile()
    for number in range(count):
        file.booking(4980, 1200, 10.0 + number, text=f'Posten {number}', ref=f'B-{number}')
    return pathlib.Path(file.invoice(1, '2026001').write(tmp_path / name))


def without_last_booking_page(path, tmp_path):
    """Dieselbe Datei, aber eine Datenseite der Buchungen ist genullt."""
    data = bytearray(path.read_bytes())
    with Catalog(str(path)) as catalog:
        page, size = catalog.ods.data_pages(catalog.relation_id['MOV_FINACC_ACCRECORDS'])[-1], catalog.ods.page_size
    assert data[page * size] == P_DATA
    data[page * size:(page + 1) * size] = bytes(size)
    return saved(tmp_path, data, 'loch.fdb')


def test_an_incomplete_file_is_refused_before_anything_is_written(db, tmp_path):
    path = big_file(tmp_path)
    before = stock(db)
    status, location = handlers.handle_wiso_fdb_import(db, uploaded(without_last_booking_page(path, tmp_path)))

    assert status == 303 and query_of(location) == {'wiso_fdb': 'error', 'msg': handlers.WISO_FDB_INCOMPLETE}
    assert stock(db) == before
    stored = stored_result()
    assert (stored['unreadable'], stored['incomplete'], stored['imported'], stored['failed']) == (True, True, 0, handlers.WISO_FDB_INCOMPLETE)
    assert str(tmp_path) not in json.dumps(stored) + location and 'upload_tmp' not in json.dumps(stored) + location

    status, location = handlers.handle_wiso_fdb_import(db, uploaded(path))                           # die ganze Datei danach
    assert query_of(location)['wiso_fdb'] == 'ok' and query_of(location)['imported'] == '600'


def test_every_cut_of_the_file_is_refused_or_changes_nothing(db, tmp_path):
    """Die Datei endet irgendwo: Entweder steht danach derselbe Bestand da wie aus der ganzen Datei, oder gar nichts."""
    data = big_file(tmp_path, count=150).read_bytes()
    chance, before, refused = random.Random(7), stock(db), 0
    for _ in range(12):
        result = db.import_wiso_fdb(saved(tmp_path, data[:chance.randrange(16384, len(data))]))
        assert result['unreadable'] is True and result['incomplete'] is True
        refused += stock(db) == before
    assert refused == 12
    assert db.import_wiso_fdb(saved(tmp_path, data))['imported'] == 150


def test_missing_system_pages_are_named_as_such_and_not_as_missing_tables(db, tmp_path):
    path = big_file(tmp_path)
    data = bytearray(path.read_bytes())
    with Catalog(str(path)) as catalog:
        page, size = catalog.ods.data_pages(6)[0], catalog.ods.page_size                               # RDB$RELATIONS: die Namen der Tabellen
    data[page * size] = 0
    result = db.import_wiso_fdb(saved(tmp_path, data))
    assert result['incomplete'] is True and result['blocker'] == [] == result['errors']


def test_an_error_while_reading_a_damaged_file_is_the_same_refusal(db, tmp_path, monkeypatch, capsys):
    """Was auf den übrigen Seiten steht, ergibt vielleicht keinen Sinn mehr. Ohne fehlende Seite bleibt ein Fehler ein Fehler."""
    path = big_file(tmp_path)

    def failing(self, *args, **kwargs):
        list(self.catalog.rows('MOV_FINACC_ACCRECORDS'))
        raise ValueError('Unsinn')

    monkeypatch.setattr(WisoDatabase, 'read', failing)
    assert db.import_wiso_fdb(without_last_booking_page(path, tmp_path))['incomplete'] is True
    assert 'Unsinn' in capsys.readouterr().err
    with pytest.raises(ValueError, match='Unsinn'):
        db.import_wiso_fdb(str(path))


def test_a_text_that_is_not_all_there_does_not_stop_the_import_but_is_named(db, tmp_path):
    path = WisoFile().booking(4980, 1200, 10.0).invoice(1, '2026001', text='Beratung').write(tmp_path / 'a.fdb')
    data = bytearray(pathlib.Path(path).read_bytes())
    at = data.index(b'\x08\x00Beratung')
    struct.pack_into('<I', data, at - 8, 200)                                                         # die Länge des Texts: 200 statt 8 Zeichen
    status, location = handlers.handle_wiso_fdb_import(db, {**uploaded(saved(tmp_path, data)), 'with_invoices': ['1']})
    assert query_of(location)['wiso_fdb'] == 'ok' and stored_result()['cut_texts'] == 1
    assert query(db, 'SELECT Description FROM InvoiceItems') == [('Beratung',)]
    page = PageMiscellaneous(db)
    assert '1 Text ließ sich nicht vollständig aus der WISO-Datenbank lesen' in page and 'class="errorColor">❌' not in page


# ── Der Standard-Kontenrahmen ────────────────────────────────────────────────
def standard_chart(path, *accounts):
    builder = FdbBuilder(page_size=PAGE)
    chart = builder.table('BAS_FINACC_PLAN', [Column('ID', LONG, 4), Column('SKR04', LONG, 4), Column('ACCOUNTTEXT', TEXT, 40)])
    for skr03, skr04, text in accounts:
        chart.add(ID=skr03, SKR04=skr04, ACCOUNTTEXT=text)
    return builder.write(str(path))


def no_database(path):
    path.write_bytes(b'kein Firebird, nur Text' * 200)
    return str(path)


def other_database(path):
    """Eine lesbare Firebird-Datei ohne Kontenplan."""
    builder = FdbBuilder(page_size=PAGE)
    builder.table('ANDERE', [Column('ID', LONG, 4)]).add(ID=1)
    return builder.write(str(path))


@pytest.mark.parametrize('make', [no_database, other_database])
def test_a_second_file_that_is_no_standard_chart_is_refused_and_not_skipped(db, tmp_path, make):
    """Der Nutzer hat sie ausgewählt: Übergangen blieben die Konten, die nur sie nennt, still leer."""
    client = wiso_database(tmp_path / 'a.fdb', [wiso_row(4980, 1200, 119.0, 'U-1')])
    before = stock(db)
    status, location = handlers.handle_wiso_fdb_import(db, uploaded(client, standard=make(tmp_path / 'b.fdb')))
    assert query_of(location) == {'wiso_fdb': 'error', 'msg': handlers.WISO_FDB_STANDARD_UNREADABLE}
    assert stock(db) == before and stored_result()['errors'] == ['DB0.FDB: kein Standard-Kontenrahmen einer WISO-Datenbank']
    page = PageMiscellaneous(db)
    assert f'<p class="errorColor">❌ {handlers.WISO_FDB_STANDARD_UNREADABLE}</p>' in page
    assert 'Nicht gelungen &ndash; 1</h3><ul><li>DB0.FDB: kein Standard-Kontenrahmen' in page
    assert query_of(handlers.handle_wiso_fdb_import(db, uploaded(client))[1])['wiso_fdb'] == 'ok'     # ohne die zweite Datei


def test_an_incomplete_standard_chart_is_an_incomplete_file(db, tmp_path):
    client = wiso_database(tmp_path / 'a.fdb', [wiso_row(4980, 1200, 119.0, 'U-1')])
    data = bytearray(pathlib.Path(standard_chart(tmp_path / 'b.fdb', (4711, 6815, 'Bürobedarf'))).read_bytes())
    with Catalog(str(tmp_path / 'b.fdb')) as catalog:
        chart, tables = (catalog.ods.data_pages(relation)[0] for relation in (catalog.relation_id['BAS_FINACC_PLAN'], 6))
    for page in (chart, tables):
        broken = bytearray(data)
        broken[page * PAGE] = 0
        status, location = handlers.handle_wiso_fdb_import(db, uploaded(client, standard=saved(tmp_path, broken)))
        assert query_of(location)['msg'] == handlers.WISO_FDB_INCOMPLETE and query(db, 'SELECT COUNT(*) FROM Bookings') == [(0,)]


def test_the_database_class_closes_the_first_file_when_the_second_is_none(tmp_path, monkeypatch):
    client = wiso_database(tmp_path / 'a.fdb', [wiso_row(4980, 1200, 119.0, 'U-1')])
    closed = []
    real_close = Catalog.close
    monkeypatch.setattr(Catalog, 'close', lambda self: closed.append(os.path.basename(self.ods.path)) or real_close(self))
    with pytest.raises(StandardChartError):
        WisoDatabase(client, no_database(tmp_path / 'b.fdb'))
    assert closed == ['a.fdb']
    with pytest.raises(StandardChartError):
        WisoDatabase(client, other_database(tmp_path / 'c.fdb'))
    assert closed == ['a.fdb', 'a.fdb', 'c.fdb']


def test_a_standard_file_with_only_the_stored_numbers_is_one(tmp_path):
    """Die gespeicherten SKR04-Nummern (``FINT_EXTERNDEFS``) genügen: Auch sie ergänzen Konten."""
    client = wiso_database(tmp_path / 'a.fdb', [wiso_row(4980, 1200, 119.0, 'U-1')])
    builder = FdbBuilder(page_size=PAGE)
    builder.table('FINT_EXTERNDEFS', [Column('ACCOUNTNO', LONG, 4), Column('FINTABLEID', LONG, 4), Column('EXTERNKIND', LONG, 4), Column('EXTERNVALUE', LONG, 4)]).add(
        ACCOUNTNO=4711, FINTABLEID=1, EXTERNKIND=82, EXTERNVALUE=6815)
    with WisoDatabase(client, builder.write(str(tmp_path / 'b.fdb'))) as wiso:
        assert wiso.chart()[4711].skr04 == 6815 and wiso.missing_pages() == 0
