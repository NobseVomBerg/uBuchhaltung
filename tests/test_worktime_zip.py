# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Stundenzettel „je Kunde ein PDF, zusammen als ZIP“ (``GET /worktime/zip``).

Der Wunsch: Wer je Kunde abrechnet, will die Zettel nicht einzeln holen – ein Knopf, ein ZIP, darin der Zettel jedes Kunden.

* Einen Zettel bekommt jeder Kunde mit mindestens einem Arbeitseintrag im Zeitraum, dazu „ohne Kunde“, wenn es Arbeit ohne Kunden
  gibt – keine Arbeitsstunde fehlt: Die Arbeitsminuten aller Zettel ergeben genau die der Person. Ein Kunde nur mit Urlaub oder Krank
  bekommt keinen; eine Art, die leer oder NULL ist, gilt als Arbeit, eine unbekannte Art ergibt keinen Zettel. Jeder Zettel ist genau
  der, den ``/worktime/pdf?customer=<ID>`` mit denselben Schaltern liefert; eine Kunden-ID ohne Kontakt bekommt ihren Zettel („ID n“),
  die PDF-Route lehnt sie ab.
* Trägt ein Arbeitseintrag einen Kundenwert, der weder leer noch eine positive Ganzzahl ist (nur über die SQL-Konsole möglich), gibt es
  kein ZIP: 409 mit festem Satz, nie mit dem Wert – seine Stunden fehlten sonst still.
* Reihenfolge: Kunden nach Name (ohne Groß- und Kleinschreibung), bei gleichem Namen nach ID, „ohne Kunde“ zuletzt. Im ZIP trägt jeder
  Zettel den Dateinamen, den er einzeln trägt, am Stamm auf höchstens 200 Bytes (UTF-8) gekürzt, nie mitten in einem Zeichen; ein
  zweiter mit demselben bekommt ``(2)``, ein dritter ``(3)`` – nie überschreibt ein Zettel einen anderen. Das ZIP heißt wie der Zettel
  ohne Kundenfilter, mit ``.zip``.
* Ohne Arbeit im Zeitraum: 404 mit festem Satz, kein leeres ZIP. Scheitert ein Zettel: 500 mit festem Satz und nie ein ZIP, dem ein
  Kunde fehlt.
* Die Route liest nur (GET, nichts auf der Platte) und liest nie einen Kundenwert der Adresse: Das ZIP ist immer „je Kunde“.
* Die Seite hat neben „PDF“ den Knopf „ZIP je Kunde“; er nimmt Person und Zeitraum, nie den Kundenfilter der Seite.

Ein PDF trägt die Zeit seiner Erstellung (Erstelldatum und Kennung) und im Unterschriftsfeld den heutigen Tag: Die Tests setzen beides
fest, damit „derselbe Zettel“ Byte für Byte derselbe ist.

Alle Namen und Werte sind erfunden; die Einträge liegen an festen Tagen im März 2026.
"""
import contextlib
import datetime
import io
import os
import re
import sqlite3
import zipfile
from decimal import Decimal
from types import SimpleNamespace

import pytest

import demo
from export import pdf_worktime, pdfa
from export.pdf_worktime import (COL_X, CUSTOMER_LINE_Y, WorktimeZipRefused, generate_worktime_pdf, generate_worktime_zip,
                                 worktime_filename)
from server import handlers
from server.pages import on
from server.pages_worktime import (CUSTOMER_ALL, CUSTOMER_NONE, PageWorkTimes, compute_minutes,
                                   entry_matches_customer)
from tests import installation
from tests.document_helpers import document_files, user_dir
from tests.dom_helpers import call, data_block, Dom, script_file
from tests.http_client import get
from tests.test_copy_as_new import function_body
from tests.test_demo_http import _add_demo
from tests.test_worktime_pdf_info import _info_cells
from tests.test_worktime_pdf_pages import MARCH, YEAR, _cells, _data_rows, _streams, _sum_cells, _world

_WORKTIME_JS = script_file('worktime')

Y_PDF = 'Stundenzettel_Erika_Probe_albrecht_Bau_2026-03.pdf'
X_PDF = 'Stundenzettel_Erika_Probe_Kunde_GmbH_2026-03.pdf'
NONE_PDF = 'Stundenzettel_Erika_Probe_ohne-Kunde_2026-03.pdf'
ZIP_NAME = 'Stundenzettel_Erika_Probe_2026-03.zip'
EMPTY_SENTENCE = 'Keine Arbeitszeiten im Zeitraum.'
UNREADABLE_SENTENCE = 'Ein Arbeitseintrag trägt einen Kundenwert, der sich nicht lesen lässt – kein ZIP.'
FAILED_SENTENCE = 'Fehler beim Erstellen des ZIP.'
APRIL = ('2026-04-01', '2026-04-30')                 # kein Eintrag, nirgends
FOUR_BYTES = chr(0x20000)                            # ein Buchstabe außerhalb der BMP (CJK-Erweiterung B): 4 Bytes in UTF-8
THREE_BYTES = chr(0x6F22)                            # „漢“: 3 Bytes


# ── Die feste Uhr ─────────────────────────────────────────────────────────────
class _Moment(datetime.datetime):
    """Immer derselbe Zeitpunkt: ``pdfa`` stempelt Erstelldatum und Kennung jedes PDF mit ``datetime.now``."""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 4, 1, 12, 0, 0, tzinfo=tz)


class _Day(datetime.date):
    """Immer derselbe Tag: Der Unterschriftsblock des Zettels nennt „heute“."""

    @classmethod
    def today(cls):
        return cls(2026, 4, 1)


@pytest.fixture
def frozen_clock(monkeypatch):
    monkeypatch.setattr(pdfa, 'datetime', _Moment)
    monkeypatch.setattr(pdf_worktime, 'datetime', SimpleNamespace(date=_Day))


# ── Aufbau der Welt ───────────────────────────────────────────────────────────
def _scenario(db):
    """Person „Erika Probe“ im März 2026 mit drei Kunden:

    * 02.03. Arbeit bei „Kunde GmbH“ (Notiz „Aufbau Regal“, Arbeitsort Kiel)
    * 03.03. Arbeit bei „albrecht Bau“ (klein geschrieben: Die Reihenfolge ignoriert die Schreibweise)
    * 04.03. Urlaub, ohne Kunden
    * 05.03. Arbeit ohne Kunden
    * 11.03. Urlaub bei „Nur Urlaub AG“ – dieser Kunde hat im Zeitraum keine Arbeit und bekommt keinen Zettel"""
    world = _world(db)
    other = db.insert_contact(contact_type='customer', entity_type='company', display_name='albrecht Bau',
                              company_name='albrecht Bau', city='Beispielhausen')
    absent = db.insert_contact(contact_type='customer', entity_type='company', display_name='Nur Urlaub AG',
                               company_name='Nur Urlaub AG', city='Nirgendwo')
    x_work = db.insert_worktime(world.person, '2026-03-02', customer_id=world.customer, start_time='08:00', end_time='16:00',
                                location_mode='other', location_city='Kiel', note='Aufbau Regal')
    y_work = db.insert_worktime(world.person, '2026-03-03', customer_id=other, start_time='08:00', end_time='12:00')
    db.insert_worktime(world.person, '2026-03-04', kind='vacation')
    free_work = db.insert_worktime(world.person, '2026-03-05', start_time='09:00', end_time='10:00')
    db.insert_worktime(world.person, '2026-03-11', kind='vacation', customer_id=absent)
    return SimpleNamespace(person=world.person, x=world.customer, y=other, w=absent, x_work=x_work, y_work=y_work,
                           free_work=free_work)


def _busy_scenario(db):
    """Die Welt von ``_scenario`` mit mehr Arbeit, alles Vielfache von drei Minuten (die Stundensumme eines Zettels hat dann keinen Rest):

    * Kunde GmbH: 02.03. 480 Minuten, 09.03. 465 (45 Minuten Pause), 10.03. 360 über Mitternacht (20:00 bis 02:00) – zusammen 1305
    * albrecht Bau: 03.03. 240 und 150 am selben Tag – zusammen 390
    * ohne Kunde: 05.03. 60 und 12.03. 45 – zusammen 105
    * Krank bei Kunde GmbH am 13.03. und Urlaub ohne Kunden am 16.03., beide mit Uhrzeiten: Eine Abwesenheit zählt nie als Arbeit"""
    s = _scenario(db)
    db.insert_worktime(s.person, '2026-03-09', customer_id=s.x, start_time='07:30', end_time='16:00', pause_minutes=45)
    db.insert_worktime(s.person, '2026-03-10', customer_id=s.x, start_time='20:00', end_time='02:00')
    db.insert_worktime(s.person, '2026-03-03', customer_id=s.y, start_time='13:00', end_time='15:30')
    db.insert_worktime(s.person, '2026-03-12', start_time='10:00', end_time='10:45')
    db.insert_worktime(s.person, '2026-03-13', kind='sick', customer_id=s.x, start_time='08:00', end_time='16:00')
    db.insert_worktime(s.person, '2026-03-16', kind='vacation', start_time='08:00', end_time='16:00')
    return s


def _customer(db, name):
    return db.insert_contact(contact_type='customer', entity_type='company', display_name=name, company_name=name)


def _work(db, s, customer, day):
    return db.insert_worktime(s.person, day, customer_id=customer, start_time='08:00', end_time='09:00')


def _set_raw_customer(db, entry_id, value):
    """Den Kundenwert eines Eintrags setzen, wie nur die SQL-Konsole es kann: ohne Fremdschlüsselprüfung und mit jeder Art von Wert."""
    with contextlib.closing(sqlite3.connect(db.db_name)) as connection:
        connection.execute('UPDATE WorkTimes SET CustomerID = ? WHERE ID = ?', (value, entry_id))
        connection.commit()


def _members(data):
    """Das ZIP gelesen: ``[(Name, Bytes)]`` in der Reihenfolge des Archivs; es muss ganz lesbar sein."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.testzip() is None
        return [(info.filename, archive.read(info)) for info in archive.infolist()]


def _sheet(db, s, customer, period=MARCH, **flags):
    """Der Zettel, wie ``/worktime/pdf?customer=…`` ihn liefert."""
    return generate_worktime_pdf(db, s.person, *period, store=False, customer=customer, **flags)[0]


def _printed_minutes(pdf):
    """Die Summe, die ein Zettel unter der Tabelle druckt („Summe (n Arbeitstage): 21,75“), in Minuten – Stunden mit zwei Nachkommastellen,
    in diesen Tests ohne Rest."""
    cells = _cells(_streams(pdf)[-1])
    [label_y] = [y for _, y, _ in _sum_cells(cells)]
    [value] = [text for _, y, text in cells if y == label_y and re.fullmatch(r'\d+,\d\d', text)]
    minutes = Decimal(value.replace(',', '.')) * 60
    assert minutes == int(minutes), value
    return int(minutes)


def _fitted(stem, suffix='', extension='.pdf'):
    """Die Vorgabe für einen Namen im ZIP, Zeichen für Zeichen gerechnet (nicht über Bytes wie die Funktion): so viele Zeichen vom Ende des
    Stamms weg, bis der Name samt Nummer und Endung in 200 Bytes (UTF-8) passt."""
    while len((stem + suffix + extension).encode('utf-8')) > 200:
        stem = stem[:-1]
    return stem + suffix + extension


# ── Welche Zettel, in welcher Reihenfolge ─────────────────────────────────────
@pytest.mark.parametrize('flags', [
    pytest.param({}, id='Standard'),
    pytest.param({'with_notes': True}, id='mit-Notiz'),
    pytest.param({'with_location': True}, id='mit-Arbeitsort'),
    pytest.param({'with_empty_days': False}, id='ohne-leere-Tage'),
    pytest.param({'with_notes': True, 'with_location': True, 'with_empty_days': False}, id='alle-Schalter')])
def test_the_zip_holds_the_sheet_of_every_customer_with_work_and_the_one_without_a_customer(tmp_db, frozen_clock, flags):
    s = _scenario(tmp_db)
    data, name = generate_worktime_zip(tmp_db, s.person, *MARCH, **flags)
    assert name == ZIP_NAME
    members = _members(data)
    assert [member for member, _ in members] == [Y_PDF, X_PDF, NONE_PDF]         # „albrecht“ vor „Kunde“, „ohne Kunde“ zuletzt
    for (member, content), customer in zip(members, (s.y, s.x, CUSTOMER_NONE)):
        assert content == _sheet(tmp_db, s, customer, **flags), member               # Byte für Byte der einzelne Zettel
    assert len({content for _, content in members}) == 3


def test_every_sheet_names_its_own_customer_in_the_head(tmp_db):
    s = _scenario(tmp_db)
    heads = [[text for _, y, text in _cells(_streams(content)[0]) if y == CUSTOMER_LINE_Y]
             for _, content in _members(generate_worktime_zip(tmp_db, s.person, *MARCH)[0])]
    assert heads == [['Kunde: albrecht Bau'], ['Kunde: Kunde GmbH'], ['Kunde: ohne Kunde']]


def test_the_zip_is_compressed_and_every_name_is_a_plain_file_name(tmp_db):
    s = _scenario(tmp_db)
    with zipfile.ZipFile(io.BytesIO(generate_worktime_zip(tmp_db, s.person, *MARCH)[0])) as archive:
        assert {info.compress_type for info in archive.infolist()} == {zipfile.ZIP_DEFLATED}
        assert all(os.path.basename(info.filename) == info.filename and not info.is_dir() for info in archive.infolist())


def test_the_frozen_clock_fixes_the_stamp_and_the_day_of_a_sheet(tmp_db, frozen_clock):
    """Wächter der Tests unten: Ohne feste Uhr wäre „Byte für Byte“ vom Zufall der Sekunde abhängig."""
    s = _scenario(tmp_db)
    pdf = _sheet(tmp_db, s, s.x)
    assert b"D:20260401120000+00'00'" in pdf
    assert 'Kundenstadt, den 01.04.2026' in [text for _, _, text in _cells(_streams(pdf)[0])]
    assert pdf == _sheet(tmp_db, s, s.x)


def test_a_customer_with_only_an_absence_gets_no_sheet_of_its_own(tmp_db):
    s = _scenario(tmp_db)
    names = [name for name, _ in _members(generate_worktime_zip(tmp_db, s.person, *MARCH)[0])]
    assert len(names) == 3 and not [name for name in names if 'Nur_Urlaub' in name]


def test_without_work_without_a_customer_there_is_no_sheet_for_no_customer(tmp_db):
    """Der Urlaub ohne Kunden vom 04.03. bleibt – er allein ergibt keinen Zettel „ohne Kunde“ (er steht auf dem jedes Kunden)."""
    s = _scenario(tmp_db)
    tmp_db.delete_worktime(s.free_work)
    assert [name for name, _ in _members(generate_worktime_zip(tmp_db, s.person, *MARCH)[0])] == [Y_PDF, X_PDF]


def test_the_sheet_of_a_period_over_several_months_is_named_by_the_period(tmp_db):
    s = _scenario(tmp_db)
    data, name = generate_worktime_zip(tmp_db, s.person, *YEAR)
    tail = '2026-01-01_2026-12-31'
    assert name == f'Stundenzettel_Erika_Probe_{tail}.zip'
    assert [member for member, _ in _members(data)] == [f'Stundenzettel_Erika_Probe_albrecht_Bau_{tail}.pdf',
                                                          f'Stundenzettel_Erika_Probe_Kunde_GmbH_{tail}.pdf',
                                                          f'Stundenzettel_Erika_Probe_ohne-Kunde_{tail}.pdf']


@pytest.mark.parametrize('period', [APRIL, ('2026-03-04', '2026-03-04'), ('2026-03-11', '2026-03-11')],
                         ids=['Monat-ohne-Eintrag', 'nur-Urlaub-ohne-Kunde', 'nur-Urlaub-bei-Kunde'])
def test_without_work_in_the_period_there_is_no_zip_instead_of_an_empty_one(tmp_db, period):
    s = _scenario(tmp_db)
    assert generate_worktime_zip(tmp_db, s.person, *period) == (None, None)


def test_only_the_work_of_the_person_counts(tmp_db):
    s = _scenario(tmp_db)
    colleague = tmp_db.insert_contact(contact_type='employee', entity_type='person', display_name='Anton Beispiel',
                                      first_name='Anton', last_name='Beispiel')
    assert generate_worktime_zip(tmp_db, colleague, *MARCH) == (None, None)
    tmp_db.insert_worktime(colleague, '2026-03-02', customer_id=s.x, start_time='08:00', end_time='09:00')
    data, name = generate_worktime_zip(tmp_db, colleague, *MARCH)
    assert name == 'Stundenzettel_Anton_Beispiel_2026-03.zip'
    assert [member for member, _ in _members(data)] == ['Stundenzettel_Anton_Beispiel_Kunde_GmbH_2026-03.pdf']


@pytest.mark.parametrize('person', [0, None])
def test_no_person_gives_no_zip(tmp_db, person):
    _scenario(tmp_db)
    assert generate_worktime_zip(tmp_db, person, *MARCH) == (None, None)


@pytest.mark.parametrize('period', [MARCH, YEAR], ids=['Monat', 'Jahr'])
def test_the_sheets_of_the_zip_hold_every_working_minute_of_the_person_exactly_once(tmp_db, period):
    s = _busy_scenario(tmp_db)
    entries = tmp_db.fetch_worktimes(s.person, *period)

    def minutes(sheet):
        return sum(compute_minutes(e[5], e[6], e[7]) for e in entries
                   if (e[3] or 'work') == 'work' and entry_matches_customer(e, sheet))

    total = sum(compute_minutes(e[5], e[6], e[7]) for e in entries if (e[3] or 'work') == 'work')
    members = _members(generate_worktime_zip(tmp_db, s.person, *period)[0])
    assert total == 1800 and len(members) == 3                                       # die Daten sind, was der Test sagt
    assert [minutes(sheet) for sheet in (s.y, s.x, CUSTOMER_NONE)] == [390, 1305, 105]     # die Einträge je Zettel (entry_matches_customer)
    assert [_printed_minutes(content) for _, content in members] == [390, 1305, 105]        # und was die Zettel drucken
    assert sum(_printed_minutes(content) for _, content in members) == total


@pytest.mark.parametrize('kind', ['', None], ids=['leer', 'NULL'])
def test_an_entry_without_a_kind_counts_as_work(tmp_db, monkeypatch, kind):
    """``kind or 'work'`` gilt in jedem Leser dieser Zeilen: Der Eintrag ergibt seinen Zettel und zählt in dessen Summe."""
    world = _world(tmp_db)
    other = _customer(tmp_db, 'albrecht Bau')
    tmp_db.insert_worktime(world.person, '2026-03-02', kind='', customer_id=other, start_time='08:00', end_time='11:00')
    tmp_db.insert_worktime(world.person, '2026-03-03', kind='', start_time='09:00', end_time='10:00')
    if kind is None:                       # die Spalte ist NOT NULL: Der Leser liefert hier NULL, wo die Datenbank '' hält
        rows = [(*tuple(row)[:3], None, *tuple(row)[4:]) for row in tmp_db.fetch_worktimes(world.person, *MARCH)]
        monkeypatch.setattr(tmp_db, 'fetch_worktimes', lambda *args, **kwargs: rows)
    members = _members(generate_worktime_zip(tmp_db, world.person, *MARCH)[0])
    assert [name for name, _ in members] == [Y_PDF, NONE_PDF]
    assert [_printed_minutes(content) for _, content in members] == [180, 60]


def test_an_entry_of_an_unknown_kind_stands_on_no_sheet_and_makes_none(tmp_db):
    """Die Art kommt nur über die SQL-Konsole oder aus Altbestand: Sie ist keine Arbeit, also ergibt sie weder den Zettel ihres Kunden noch
    den „ohne Kunde“ – und ohne Kunden steht sie auf keinem Zettel eines Kunden (``entry_matches_customer``)."""
    s = _scenario(tmp_db)
    tmp_db.delete_worktime(s.free_work)                    # sonst gäbe es den Zettel „ohne Kunde“
    tmp_db.insert_worktime(s.person, '2026-03-12', kind='training', start_time='08:00', end_time='12:00')
    tmp_db.insert_worktime(s.person, '2026-03-13', kind='training', customer_id=s.w, start_time='08:00', end_time='12:00')
    members = _members(generate_worktime_zip(tmp_db, s.person, *MARCH)[0])
    assert [name for name, _ in members] == [Y_PDF, X_PDF]                    # keiner für „ohne Kunde“, keiner für „Nur Urlaub AG“
    for _, content in members:
        cells = _cells(_streams(content)[0])
        for day in ('12.03.', '13.03.'):
            [row] = [y for x, y, text in cells if x == COL_X['date'] and text == day]
            assert len([cell for cell in cells if cell[1] == row]) == 2         # nur Wochentag und Datum: ein Tag ohne Eintrag


def test_a_customer_id_without_a_contact_gets_its_sheet_named_id_n(tmp_db, frozen_clock):
    s = _scenario(tmp_db)
    orphan = 77777
    _set_raw_customer(tmp_db, _work(tmp_db, s, s.x, '2026-03-06'), orphan)          # der Kunde ist längst gelöscht
    assert tmp_db.get_contact_by_id(orphan) is None
    members = _members(generate_worktime_zip(tmp_db, s.person, *MARCH)[0])
    assert [name for name, _ in members] == [Y_PDF, 'Stundenzettel_Erika_Probe_ID_77777_2026-03.pdf', X_PDF, NONE_PDF]
    assert members[1][1] == _sheet(tmp_db, s, orphan)
    assert 'Kunde: ID 77777' in [text for _, _, text in _cells(_streams(members[1][1])[0])]


# ── Ein Kundenwert, der sich nicht lesen lässt ────────────────────────────────
@pytest.mark.parametrize('value', ['abc', '7x', -5, 1.5, b'\x01\x02'], ids=['Text', 'Zahl-mit-Rest', 'negativ', 'Kommazahl', 'Blob'])
def test_a_work_entry_with_an_unreadable_customer_value_gives_no_zip(tmp_db, value):
    """Nur über die SQL-Konsole möglich: Der Eintrag trifft keinen Kundenfilter (``entry_matches_customer``) und stünde auf keinem Zettel –
    seine Stunden fehlten still. Die Meldung nennt den Eintrag, nie den Wert."""
    s = _scenario(tmp_db)
    _set_raw_customer(tmp_db, s.y_work, value)
    with pytest.raises(WorktimeZipRefused) as refused:
        generate_worktime_zip(tmp_db, s.person, *MARCH)
    message = str(refused.value)
    assert str(s.y_work) in message and str(value) not in message and repr(value) not in message


def test_an_unreadable_customer_value_is_refused_even_when_it_is_the_only_work(tmp_db):
    """Sonst käme „Keine Arbeitszeiten im Zeitraum“ (404): Der Eintrag ist Arbeit, nur sein Kunde lässt sich nicht lesen."""
    world = _world(tmp_db)
    _set_raw_customer(tmp_db, tmp_db.insert_worktime(world.person, '2026-03-02', start_time='08:00', end_time='09:00'), 'abc')
    with pytest.raises(WorktimeZipRefused):
        generate_worktime_zip(tmp_db, world.person, *MARCH)


@pytest.mark.parametrize('value', [None, '', 0, '0'], ids=['NULL', 'leer', 'null', 'Text-null'])
def test_an_empty_customer_value_is_no_customer_and_no_refusal(tmp_db, value):
    s = _scenario(tmp_db)
    _set_raw_customer(tmp_db, s.y_work, value)
    assert [name for name, _ in _members(generate_worktime_zip(tmp_db, s.person, *MARCH)[0])] == [X_PDF, NONE_PDF]


def test_an_absence_with_an_unreadable_customer_value_does_not_stop_the_zip(tmp_db):
    """Nur Arbeit zählt: Eine Abwesenheit hat keine Stunden, die fehlen könnten."""
    s = _scenario(tmp_db)
    [vacation] = [e[0] for e in tmp_db.fetch_worktimes(s.person, *MARCH) if e[3] == 'vacation' and not e[4]]
    _set_raw_customer(tmp_db, vacation, 'abc')
    assert [name for name, _ in _members(generate_worktime_zip(tmp_db, s.person, *MARCH)[0])] == [Y_PDF, X_PDF, NONE_PDF]


# ── Namen im ZIP ──────────────────────────────────────────────────────────────
def test_customers_with_the_same_name_get_different_names_in_the_order_of_their_ids(tmp_db, frozen_clock):
    s = _scenario(tmp_db)
    twins = [_customer(tmp_db, 'Doppelt GmbH') for _ in range(3)]
    for number, twin in enumerate(twins):
        _work(tmp_db, s, twin, f'2026-03-{20 + number}')
    members = _members(generate_worktime_zip(tmp_db, s.person, *MARCH)[0])
    first = 'Stundenzettel_Erika_Probe_Doppelt_GmbH_2026-03'
    assert [member for member, _ in members] == [Y_PDF, f'{first}.pdf', f'{first} (2).pdf', f'{first} (3).pdf', X_PDF, NONE_PDF]
    for (member, content), customer in zip(members[1:4], twins):
        assert content == _sheet(tmp_db, s, customer), member                       # jeder trägt den Zettel seines Kunden


def test_names_that_differ_only_in_case_count_as_the_same_name(tmp_db, frozen_clock):
    """Ein Dateisystem ohne Unterscheidung von Groß- und Kleinschreibung (Windows) legte sie beim Entpacken übereinander."""
    s = _scenario(tmp_db)
    loud = _customer(tmp_db, 'KUNDE GMBH')
    _work(tmp_db, s, loud, '2026-03-20')
    members = _members(generate_worktime_zip(tmp_db, s.person, *MARCH)[0])
    assert [member for member, _ in members] == [Y_PDF, X_PDF, 'Stundenzettel_Erika_Probe_KUNDE_GMBH_2026-03 (2).pdf', NONE_PDF]
    assert members[2][1] == _sheet(tmp_db, s, loud)


def test_a_customer_named_like_the_sheet_without_a_customer_does_not_hide_it(tmp_db, frozen_clock):
    s = _scenario(tmp_db)
    odd = _customer(tmp_db, 'ohne-Kunde')
    _work(tmp_db, s, odd, '2026-03-20')
    members = _members(generate_worktime_zip(tmp_db, s.person, *MARCH)[0])
    assert [member for member, _ in members] == [Y_PDF, X_PDF, NONE_PDF, 'Stundenzettel_Erika_Probe_ohne-Kunde_2026-03 (2).pdf']
    assert members[2][1] == _sheet(tmp_db, s, odd) and members[3][1] == _sheet(tmp_db, s, CUSTOMER_NONE)


def _single_name(db, s, customer):
    """Der Dateiname, den der einzelne Zettel trägt."""
    return os.path.basename(generate_worktime_pdf(db, s.person, *MARCH, store=False, customer=customer)[1])


@pytest.mark.parametrize('letter, count', [(FOUR_BYTES, 100), (THREE_BYTES, 80)], ids=['100-mal-vier-Bytes', '80-mal-CJK'])
def test_a_long_name_is_cut_at_the_stem_to_200_bytes_and_never_inside_a_character(tmp_db, frozen_clock, letter, count):
    s = _scenario(tmp_db)
    long_one = _customer(tmp_db, letter * count)
    _work(tmp_db, s, long_one, '2026-03-20')
    single = _single_name(tmp_db, s, long_one)
    assert len(single.encode('utf-8')) > 200                           # der Name des einzelnen PDF bleibt, wie er ist
    members = _members(generate_worktime_zip(tmp_db, s.person, *MARCH)[0])
    [(member, content)] = [pair for pair in members if letter in pair[0]]
    used = len(member.encode('utf-8'))
    assert member == _fitted(os.path.splitext(single)[0]) and member.endswith('.pdf')
    assert 200 - len(letter.encode('utf-8')) < used <= 200               # höchstens 200, und nicht mehr als ein Zeichen zu viel weg
    assert single.startswith(member[:-4]) and content == _sheet(tmp_db, s, long_one)      # ein Anfang des Namens, derselbe Zettel


@pytest.mark.parametrize('letter', [FOUR_BYTES, THREE_BYTES], ids=['vier-Bytes', 'CJK'])
def test_long_names_that_differ_only_behind_the_cut_stay_different(tmp_db, frozen_clock, letter):
    s = _scenario(tmp_db)
    customers = [_customer(tmp_db, letter * 79 + last) for last in 'AB']
    for number, customer in enumerate(customers):
        _work(tmp_db, s, customer, f'2026-03-{20 + number}')
    stems = [os.path.splitext(_single_name(tmp_db, s, customer))[0] for customer in customers]
    assert stems[0] != stems[1]                                             # einzeln heißen sie verschieden, nur ganz hinten
    members = _members(generate_worktime_zip(tmp_db, s.person, *MARCH)[0])
    long_members = [pair for pair in members if letter in pair[0]]
    names = [name for name, _ in long_members]
    assert names == [_fitted(stems[0]), _fitted(stems[1], ' (2)')]
    assert len(set(names)) == 2 and all(len(name.encode('utf-8')) <= 200 for name in names)
    for (_, content), customer in zip(long_members, customers):
        assert content == _sheet(tmp_db, s, customer)                    # jeder trägt den Zettel seines Kunden


def test_the_file_name_is_built_in_one_place_for_the_sheet_and_the_zip(tmp_db):
    s = _scenario(tmp_db)
    for period in (MARCH, YEAR):
        for customer, name in ((CUSTOMER_ALL, None), (CUSTOMER_NONE, 'ohne Kunde'), (s.x, 'Kunde GmbH')):
            path = generate_worktime_pdf(tmp_db, s.person, *period, store=False, customer=customer)[1]
            assert os.path.basename(path) == worktime_filename('Erika Probe', *period, customer, name)
        zip_name = generate_worktime_zip(tmp_db, s.person, *period)[1]
        unfiltered = os.path.basename(generate_worktime_pdf(tmp_db, s.person, *period, store=False)[1])
        assert zip_name == os.path.splitext(unfiltered)[0] + '.zip'


# ── Ein Zettel scheitert ──────────────────────────────────────────────────────
@pytest.mark.parametrize('failure, error', [('kein-Ergebnis', RuntimeError), ('Ausnahme', OSError)])
def test_one_failing_sheet_fails_the_whole_zip(tmp_db, monkeypatch, failure, error):
    s = _scenario(tmp_db)
    real = pdf_worktime.generate_worktime_pdf

    def second_fails(*args, **kwargs):
        if kwargs.get('customer') == s.x:
            if failure == 'Ausnahme':
                raise OSError('Schrift nicht lesbar')
            return None, None
        return real(*args, **kwargs)

    monkeypatch.setattr(pdf_worktime, 'generate_worktime_pdf', second_fails)
    with pytest.raises(error):
        generate_worktime_zip(tmp_db, s.person, *MARCH)


# ── Der Handler ───────────────────────────────────────────────────────────────
def test_the_handler_tells_a_missing_sheet_from_a_failure(tmp_db, monkeypatch, capsys):
    s = _scenario(tmp_db)
    status, body, name = handlers.handle_worktime_zip(tmp_db, s.person, *MARCH)
    assert (status, name) == (200, ZIP_NAME) and [member for member, _ in _members(body)] == [Y_PDF, X_PDF, NONE_PDF]
    assert handlers.handle_worktime_zip(tmp_db, s.person, *APRIL) == (404, EMPTY_SENTENCE, None)
    monkeypatch.setattr(pdf_worktime, 'generate_worktime_pdf', lambda *args, **kwargs: (None, None))
    assert handlers.handle_worktime_zip(tmp_db, s.person, *MARCH) == (500, FAILED_SENTENCE, None)
    assert 'Error generating worktime ZIP' in capsys.readouterr().out             # der volle Fehler steht im Log


def test_the_handler_refuses_with_409_and_a_fixed_sentence_and_logs_the_entry_never_the_value(tmp_db, capsys):
    s = _scenario(tmp_db)
    _set_raw_customer(tmp_db, s.y_work, 'geheimer Wert')
    assert handlers.handle_worktime_zip(tmp_db, s.person, *MARCH) == (409, UNREADABLE_SENTENCE, None)
    assert handlers.WORKTIME_ZIP_UNREADABLE == UNREADABLE_SENTENCE
    log = capsys.readouterr()
    assert f'Arbeitseintrag {s.y_work} ' in log.out and 'geheimer' not in log.out + log.err


# ── Die Route ─────────────────────────────────────────────────────────────────
@pytest.fixture
def zeiten(auto_login):
    s = _scenario(auto_login.db)
    s.db = auto_login.db
    return s


def _address(s, path='/worktime/zip', period=MARCH, query=''):
    return f'{path}?person={s.person}&from={period[0]}&to={period[1]}{query}'


def test_the_route_answers_a_zip_with_one_sheet_per_customer_exactly_as_the_pdf_route_prints_them(server_port, zeiten, frozen_clock):
    s = zeiten
    response = get(server_port, _address(s))
    assert response.status == 200 and response.headers['Content-Type'] == 'application/zip'
    disposition = response.headers['Content-Disposition']
    assert disposition.startswith('attachment; ') and f'filename="{ZIP_NAME}"' in disposition and f"filename*=UTF-8''{ZIP_NAME}" in disposition
    assert response.headers['Content-Length'] == str(len(response.body))
    members = _members(response.body)
    assert [member for member, _ in members] == [Y_PDF, X_PDF, NONE_PDF]
    for (member, content), customer in zip(members, (f'&customer={s.y}', f'&customer={s.x}', '&customer=none')):
        assert content.startswith(b'%PDF') and content == get(server_port, _address(s, '/worktime/pdf', query=customer)).body, member


@pytest.mark.parametrize('switches', ['', '&notes=1', '&notes=on', '&location=1', '&empty=0', '&empty=false',
                                      '&notes=1&location=1&empty=0', '&notes=0&location=0&empty=1'])
def test_the_switches_of_the_address_work_as_they_do_for_the_pdf(server_port, zeiten, frozen_clock, switches):
    s = zeiten
    members = _members(get(server_port, _address(s, query=switches)).body)
    assert len(members) == 3
    for (member, content), customer in zip(members, (f'&customer={s.y}', f'&customer={s.x}', '&customer=none')):
        assert content == get(server_port, _address(s, '/worktime/pdf', query=customer + switches)).body, member


def test_the_switches_change_what_the_sheets_print(server_port, zeiten):
    s = zeiten

    def sheet_of_x(switches):
        return _streams(_members(get(server_port, _address(s, query=switches)).body)[1][1])[0]

    assert 'Aufbau Regal' not in ' '.join(text for _, text in _info_cells(sheet_of_x('')))                      # beide sind aus
    assert [text for _, text in _info_cells(sheet_of_x('&notes=1'))] == ['Aufbau Regal', 'Urlaub']
    assert [text for _, text in _info_cells(sheet_of_x('&location=1'))] == ['Kiel', 'Urlaub']
    assert len(_data_rows(_cells(sheet_of_x('')))) == 31 and len(_data_rows(_cells(sheet_of_x('&empty=0')))) == 2


@pytest.mark.parametrize('customer', ['', '&customer=', '&customer={x}', '&customer={y}', '&customer=none', '&customer=abc',
                                      '&customer=99999', '&customer=%20', '&customer={x}&customer=none'])
def test_the_zip_never_takes_a_customer_of_the_address(server_port, zeiten, frozen_clock, customer):
    s = zeiten
    plain = _members(get(server_port, _address(s)).body)
    response = get(server_port, _address(s, query=customer.format(x=s.x, y=s.y)))
    assert response.status == 200 and _members(response.body) == plain


@pytest.mark.parametrize('query', ['', '?id=abc', '?person=abc', '?person=', '?person=1.5', '?from=2026-03-01&to=2026-03-31',
                                   '?person=99999999999999999999999999&from=2026-03-01&to=2026-03-31'])
def test_the_zip_without_a_valid_person_is_400(server_port, zeiten, query):
    response = get(server_port, '/worktime/zip' + query)
    assert response.status == 400 and response.text == 'Ungültige oder fehlende Person.'
    assert response.headers['Content-Type'] == 'text/plain; charset=utf-8'


@pytest.mark.parametrize('known, period', [(True, APRIL), (True, ('2026-03-04', '2026-03-04')), (False, MARCH)],
                         ids=['Monat-ohne-Eintrag', 'nur-Urlaub', 'unbekannte-Person'])
def test_without_work_the_route_answers_404_with_the_fixed_sentence_and_no_file(server_port, zeiten, known, period):
    s = zeiten
    response = get(server_port, f'/worktime/zip?person={s.person if known else 99999}&from={period[0]}&to={period[1]}')
    assert response.status == 404 and response.text == EMPTY_SENTENCE
    assert response.headers['Content-Type'] == 'text/plain; charset=utf-8'
    assert 'Content-Disposition' not in response.headers and not response.body.startswith(b'PK')


@pytest.mark.parametrize('failure', ['kein-Ergebnis', 'Ausnahme'])
def test_a_failing_sheet_answers_500_with_a_fixed_sentence_and_never_a_zip(server_port, zeiten, monkeypatch, capsys, failure):
    s = zeiten
    real = pdf_worktime.generate_worktime_pdf

    def second_fails(*args, **kwargs):
        if kwargs.get('customer') == s.x:
            if failure == 'Ausnahme':
                raise OSError('geheimer Pfad /srv/buch/schrift.ttf')
            return None, None
        return real(*args, **kwargs)

    monkeypatch.setattr(pdf_worktime, 'generate_worktime_pdf', second_fails)
    response = get(server_port, _address(s))
    assert response.status == 500 and response.text == FAILED_SENTENCE
    assert response.headers['Content-Type'] == 'text/plain; charset=utf-8' and 'Content-Disposition' not in response.headers
    assert not response.body.startswith(b'PK') and 'geheim' not in response.text
    log = capsys.readouterr()
    assert ('geheimer Pfad' if failure == 'Ausnahme' else 'nicht erzeugt') in log.out + log.err     # nur im Server-Log


def test_a_work_entry_with_an_unreadable_customer_value_makes_the_route_answer_409_with_a_fixed_sentence(server_port, zeiten):
    _set_raw_customer(zeiten.db, zeiten.y_work, 'geheimer Wert')
    response = get(server_port, _address(zeiten))
    assert response.status == 409 and response.text == UNREADABLE_SENTENCE
    assert response.headers['Content-Type'] == 'text/plain; charset=utf-8' and 'Content-Disposition' not in response.headers
    assert not response.body.startswith(b'PK') and 'geheimer' not in response.text


def test_a_customer_id_without_a_contact_is_in_the_zip_while_the_pdf_route_refuses_it(server_port, zeiten):
    s = zeiten
    _set_raw_customer(s.db, _work(s.db, s, s.x, '2026-03-06'), 77777)
    names = [name for name, _ in _members(get(server_port, _address(s)).body)]
    assert 'Stundenzettel_Erika_Probe_ID_77777_2026-03.pdf' in names
    refused = get(server_port, _address(s, '/worktime/pdf', query='&customer=77777'))
    assert refused.status == 400 and refused.text == 'Ungültiger Kunde.'


def test_the_route_reads_only_and_writes_nothing_to_disk(server_port, zeiten):
    s = zeiten
    root = user_dir()
    files, dump = document_files(root), installation.dump(s.db.db_name)
    for period in (MARCH, APRIL):                                      # mit und ohne Zettel
        get(server_port, _address(s, period=period))
        assert document_files(root) == files and installation.dump(s.db.db_name) == dump
    assert not os.path.exists(os.path.join(root, 'worktime'))


def test_the_zip_is_a_plain_read_in_the_demo_mode_too(server_port, monkeypatch):
    monkeypatch.setenv(demo.ENV_VAR, '1')
    site = _add_demo()
    s = _scenario(site.db)
    root = user_dir('demo')
    files, dump = document_files(root), installation.dump(site.db.db_name)
    response = get(server_port, _address(s))
    assert response.status == 200 and response.headers['Content-Type'] == 'application/zip'
    assert [member for member, _ in _members(response.body)] == [Y_PDF, X_PDF, NONE_PDF]
    assert document_files(root) == files and installation.dump(site.db.db_name) == dump


# ── Die Seite ─────────────────────────────────────────────────────────────────
def _page(db, s, customer=CUSTOMER_ALL):
    return PageWorkTimes(db, person_id=s.person, date_from=MARCH[0], date_to=MARCH[1], customer=customer)


def test_the_page_has_the_zip_button_right_behind_the_pdf_button(tmp_db):
    html = _page(tmp_db, _scenario(tmp_db))
    assert next(a for a in Dom(html).all('button') if call(a) == 'wtOpenZip()') == {
        'type': 'button', 'class': 'coloredButton btn-sm bg-indigo', 'data-click': '["wtOpenZip"]',
        'title': 'Je Kunde ein Stundenzettel für den angezeigten Zeitraum, zusammen als ZIP'}
    assert '>ZIP je Kunde</button>' in html
    assert html.index(on('click', 'wtOpenPdf')) < html.index(on('click', 'wtOpenZip')) < html.index('id="wtPdfNotes"')


def test_the_zip_address_of_the_page_names_person_and_period_but_never_the_customer_filter(tmp_db):
    s = _scenario(tmp_db)
    for chosen in (CUSTOMER_ALL, CUSTOMER_NONE, s.x, s.y):
        data = data_block(Dom(_page(tmp_db, s, chosen)), 'WT_DATA')
        assert data['zipBase'] == f'/worktime/zip?person={s.person}&from={MARCH[0]}&to={MARCH[1]}'
        assert ('customer=' in data['pdfBase']) == (chosen != CUSTOMER_ALL)           # das PDF behält ihn


def test_the_script_downloads_the_zip_with_the_three_switches_and_without_the_filter():
    body = function_body(_WORKTIME_JS, 'wtOpenZip')
    assert 'let url = WT_DATA.zipBase;' in body
    for key, box in (('notes', 'wtPdfNotes'), ('location', 'wtPdfLocation'), ('empty', 'wtPdfEmptyDays')):
        assert f"url += '&{key}=' + (document.getElementById('{box}').checked ? '1' : '0');" in body
    assert 'appDownload(url);' in body and 'window.open' not in body and 'location.href' not in body
    assert 'customer' not in body and 'pdfBase' not in body
