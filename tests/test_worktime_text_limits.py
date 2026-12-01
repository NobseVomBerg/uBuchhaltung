# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Pausentext und frei eingegebener Arbeitsort eines Arbeitszeit-Eintrags sind begrenzt (``docs/regeln/zeiten-fahrten.md``, „Notiz und Art“).

* Pausentext höchstens ``PAUSE_TEXT_MAX_LENGTH`` = 300 Zeichen, Arbeitsort höchstens ``LOCATION_MAX_LENGTH`` = 200 – ``len()`` des Textes ohne
  Leerraum am Rand. Beide Grenzen stehen an EINER Stelle (``pages_worktime``); die Formularfelder tragen daraus ``maxlength``.
* Der Server lehnt Längeres beim Anlegen UND Ändern ab (``handlers._wt_refusal``), am PC wie am Handy: nichts gespeichert, 303 mit ``?error=`` und
  dem festen Satz, nie still gekürzt. Der Arbeitsort wird nur gemessen, wenn er frei eingegeben ist (``other``); bei ``own`` und ``customer``
  stammt er aus dem Kontakt.
* Beide Texte sind ohne Zeilenumbruch und ohne Steuerzeichen (Unicode-Kategorie ``Cc``, dazu U+2028 und U+2029); Formatzeichen (``Cf``, etwa U+200D in
  einem Emoji oder das weiche Trennzeichen) sind erlaubt. Jeder Text hat seinen eigenen festen Satz.
* Die Pause in Minuten liest nur ASCII-Ziffern von 0 bis 1440 (leer: 0); alles andere ist ``_WT_PAUSE_ERROR``.
* Die Reihenfolge der Prüfungen: Datum, Uhrzeit, Art, Pause, Pausentext, Arbeitsort, Notiz, Überschneidung.
* Der Bestand bleibt, wie er ist: Längere Texte in der Datenbank werden weder gekürzt noch migriert; beim Ändern greift die Prüfung.

Alle Namen, Daten und Texte sind erfunden, die Daten fest.
"""
import contextlib
import inspect
import sqlite3
import urllib.parse
from types import SimpleNamespace

import pytest

from server import handlers, pages_worktime
from server.pages_worktime import LOCATION_MAX_LENGTH, PAUSE_TEXT_MAX_LENGTH, PageWorkTimes
from tests.dom_helpers import Dom, app_msg_arguments
from tests.entry_form_helpers import bank_account
from tests.http_client import get, post

DAY = '2026-06-10'
PERIOD = ('2026-06-01', '2026-06-30')
PAUSE_SENTENCE = 'Der Pausentext ist zu lang (höchstens 300 Zeichen).'
LOCATION_SENTENCE = 'Der Arbeitsort ist zu lang (höchstens 200 Zeichen).'
PAUSE_FORM_SENTENCE = 'Den Pausentext bitte ohne Zeilenumbrüche und Steuerzeichen angeben.'
LOCATION_FORM_SENTENCE = 'Den Arbeitsort bitte ohne Zeilenumbrüche und Steuerzeichen angeben.'
COLUMNS = 'ID, PersonID, Date, Kind, CustomerID, StartTime, EndTime, PauseMinutes, LocationMode, LocationCity, Note, PauseText'
LONG_CITY = 'Hauptstraße-' * 21                                                  # 252 Zeichen

# Die beiden Wege, einen Eintrag anzulegen: am PC (``/worktime/add``) und am Handy (``/m/worktime/add``); beide nutzen dieselbe Prüfstelle
ADD = {'pc': handlers.handle_add_worktime, 'mobil': handlers.handle_mobile_add_worktime}


@pytest.fixture
def world(tmp_db):
    tmp_db.insert_contact(contact_type='own', entity_type='company', display_name='Eigene Firma GmbH', company_name='Eigene Firma GmbH',
                          city=LONG_CITY)
    person = tmp_db.insert_contact(contact_type='employee', entity_type='person', display_name='Erika Probe', first_name='Erika',
                                   last_name='Probe')
    customer = tmp_db.insert_contact(contact_type='customer', entity_type='company', display_name='Kunde GmbH', company_name='Kunde GmbH',
                                     city=LONG_CITY)
    return SimpleNamespace(db=tmp_db, person=person, customer=customer)


def _form(world, **fields):
    form = {'person_id': [str(world.person)], 'date': [DAY], 'kind': ['work'], 'start_time': ['08:00'], 'end_time': ['09:00'],
            'pause_minutes': ['0'], 'pause_text': [''], 'location_mode': ['other'], 'location_city': ['Kiel'], 'note': [''],
            'from': [PERIOD[0]], 'to': [PERIOD[1]]}
    form.update({key: [str(value)] for key, value in fields.items()})
    return form


def _query(location):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)


def _rows(db):
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute(f'SELECT {COLUMNS} FROM WorkTimes ORDER BY ID').fetchall()


def _add(way, world, **fields):
    """Einen Eintrag über den Weg ``way`` anlegen: (Status, Meldung oder ``None``)."""
    status, location = ADD[way](world.db, _form(world, **fields))
    assert status == 303
    return _query(location).get('error', [None])[0]


# ── Die Grenzen und das Formular ─────────────────────────────────────────────
def test_the_limits_are_300_and_200_and_the_sentences_are_built_from_the_constants():
    assert (PAUSE_TEXT_MAX_LENGTH, LOCATION_MAX_LENGTH) == (300, 200)
    assert handlers._WT_PAUSE_TEXT_ERROR == PAUSE_SENTENCE == f'Der Pausentext ist zu lang (höchstens {PAUSE_TEXT_MAX_LENGTH} Zeichen).'
    assert handlers._WT_LOCATION_TEXT_ERROR == LOCATION_SENTENCE == f'Der Arbeitsort ist zu lang (höchstens {LOCATION_MAX_LENGTH} Zeichen).'
    assert handlers._WT_PAUSE_TEXT_FORM_ERROR == PAUSE_FORM_SENTENCE
    assert handlers._WT_LOCATION_FORM_ERROR == LOCATION_FORM_SENTENCE


def test_the_numbers_stand_in_one_place():
    page_source = inspect.getsource(pages_worktime)
    assert page_source.count('PAUSE_TEXT_MAX_LENGTH = 300') == 1 and page_source.count('LOCATION_MAX_LENGTH = 200') == 1
    assert 'maxlength="300"' not in page_source and 'maxlength="200"' not in page_source
    handler_source = inspect.getsource(handlers._wt_texts_refusal) + inspect.getsource(handlers._wt_parse)
    assert 'PAUSE_TEXT_MAX_LENGTH' in handler_source and 'LOCATION_MAX_LENGTH' in handler_source
    assert '300' not in handler_source and '200' not in handler_source


def test_form_fields_carry_the_maxlength_of_the_constants(world):
    html = PageWorkTimes(world.db, person_id=world.person, date_from=PERIOD[0], date_to=PERIOD[1])
    dom = Dom(html)
    assert dom.one('input', id='wtPauseText')['maxlength'] == '300' == str(PAUSE_TEXT_MAX_LENGTH)
    assert dom.one('input', id='wtLocCity')['maxlength'] == '200' == str(LOCATION_MAX_LENGTH)
    assert dom.one('input', id='wtNote')['maxlength'] == '300'


# ── Pausentext ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize('way', sorted(ADD))
@pytest.mark.parametrize('text, accepted', [
    ('', True), ('x' * 299, True), ('x' * 300, True), ('x' * 301, False), ('x' * 100_000, False),
    ('ä' * 300, True), ('ä' * 301, False), ('😀' * 300, True), ('😀' * 301, False),
    ('  ' + 'x' * 300 + ' \t ', True), (' ' + 'x' * 301 + ' ', False),           # Leerraum am Rand zählt nicht mit
    ('12:00-12:30 ' + 'x' * 288, True), ('12:00-12:30 ' + 'x' * 289, False),
])
def test_pause_text_up_to_the_limit_is_saved_and_one_more_is_refused(world, way, text, accepted):
    error = _add(way, world, pause_text=text)
    rows = _rows(world.db)
    if accepted:
        assert error is None and len(rows) == 1 and rows[0][11] == text.strip()           # gespeichert wird ohne Leerraum am Rand
    else:
        assert error == PAUSE_SENTENCE and rows == []                                       # nichts gespeichert, nichts gekürzt


def test_a_pause_text_with_minutes_still_sets_the_pause(world):
    assert _add('pc', world, pause_text='12:00-12:30, 15-15:10', pause_minutes='5') is None
    assert [(row[7], row[11]) for row in _rows(world.db)] == [(40, '12:00-12:30, 15-15:10')]


def test_a_too_long_pause_text_is_never_scanned_for_minutes(world, monkeypatch):
    def scanned(text):
        raise AssertionError('der Pausentext wurde gelesen')

    monkeypatch.setattr(handlers, '_wt_pause_minutes_from_text', scanned)
    fields = handlers._wt_parse(world.db, _form(world, pause_text='12:00-12:30 ' + 'x' * 400, pause_minutes='15'))
    assert fields['pause_minutes'] == 15 and len(fields['pause_text']) > PAUSE_TEXT_MAX_LENGTH
    assert handlers._wt_refusal(fields) == PAUSE_SENTENCE


# ── Arbeitsort ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize('way', sorted(ADD))
@pytest.mark.parametrize('city, accepted', [
    ('', True), ('Kiel', True), ('x' * 199, True), ('x' * 200, True), ('x' * 201, False), ('x' * 100_000, False),
    ('ä' * 200, True), ('ä' * 201, False), ('😀' * 200, True), ('😀' * 201, False),
    ('  ' + 'x' * 200 + ' \t ', True), (' ' + 'x' * 201 + ' ', False),
])
def test_free_location_up_to_the_limit_is_saved_and_one_more_is_refused(world, way, city, accepted):
    error = _add(way, world, location_mode='other', location_city=city)
    rows = _rows(world.db)
    if accepted:
        assert error is None and len(rows) == 1 and rows[0][9] == city.strip()
    else:
        assert error == LOCATION_SENTENCE and rows == []


@pytest.mark.parametrize('way', sorted(ADD))
@pytest.mark.parametrize('mode', ['own', 'customer'])
def test_location_from_a_contact_is_never_measured(world, way, mode):
    """Der Ort stammt aus dem Kontakt (hier 252 Zeichen); was das Formularfeld dazu trägt, wird nicht gelesen."""
    assert len(LONG_CITY) > LOCATION_MAX_LENGTH
    error = _add(way, world, location_mode=mode, customer_id=world.customer, location_city='y' * 500)
    assert error is None
    (row,) = _rows(world.db)
    assert row[8] == mode and row[9] == LONG_CITY


@pytest.mark.parametrize('mode', ['own', 'customer'])
def test_a_line_break_in_the_unused_location_field_is_not_looked_at_when_the_place_comes_from_a_contact(world, mode):
    assert _add('pc', world, location_mode=mode, customer_id=world.customer, location_city='a\nb') is None
    assert [row[9] for row in _rows(world.db)] == [LONG_CITY]


# ── Zeilenumbrüche und Steuerzeichen ─────────────────────────────────────────
# Abgelehnt: Steuerzeichen (Kategorie Cc: Zeilenumbruch, Wagenrücklauf, Tabulator, NUL, ESC, DEL, NEL) sowie U+2028 und U+2029 (Zeilen- und Absatztrenner)
BAD = ['a\nb', 'a\r\nb', 'a\tb', 'a\x00b', 'a\x1bb', 'a\x7fb', 'a\x85b', 'a\u2028b', 'a\u2029b']
# Angenommen: Formatzeichen (Kategorie Cf) – U+200D verbindet die Teile eines Emoji, U+00AD ist das weiche Trennzeichen
ORDINARY = ['12:00–12:30', 'Mittagspause (30 min)', 'Köln/Bonn · Ü', '😀 Pause', 'a b', '👩\u200d💻 Pause', 'Kaffee\u00adpause']


@pytest.mark.parametrize('way', sorted(ADD))
@pytest.mark.parametrize('text', BAD, ids=[ascii(text) for text in BAD])
def test_line_breaks_in_pause_text_or_location_are_refused(world, way, text):
    assert _add(way, world, pause_text=text) == PAUSE_FORM_SENTENCE
    assert _add(way, world, location_mode='other', location_city=text) == LOCATION_FORM_SENTENCE
    assert _rows(world.db) == []


@pytest.mark.parametrize('text', ORDINARY, ids=[ascii(text) for text in ORDINARY])
def test_ordinary_texts_pass_the_form_check(world, text):
    assert _add('pc', world, pause_text=text, location_city=text) is None
    assert [(row[9], row[11]) for row in _rows(world.db)] == [(text, text)]


def test_the_sentences_name_no_part_of_the_text(world):
    secret = 'Vertraulich-Geheimnis'
    for fields in ({'pause_text': secret * 40}, {'location_city': secret * 20}, {'pause_text': secret + '\n' + secret}):
        error = _add('pc', world, **fields)
        assert error and 'Vertraulich' not in error and 'Geheimnis' not in error


# ── Pause in Minuten ─────────────────────────────────────────────────────────
@pytest.mark.parametrize('way', sorted(ADD))
@pytest.mark.parametrize('pause', ['١٢', '１２', '1_0', 'abc', '1.5', '1,5', '-1', '+5', '1e1', '0x10', '²', '1441', '9' * 30, 'nan'])
def test_pause_minutes_take_only_ascii_digits(world, way, pause):
    assert _add(way, world, pause_minutes=pause) == handlers._WT_PAUSE_ERROR
    assert _rows(world.db) == []


@pytest.mark.parametrize('pause, stored', [('', 0), ('0', 0), ('45', 45), (' 12 ', 12), ('007', 7), ('1440', 1440)])
def test_pause_minutes_from_ascii_digits_are_stored_and_an_empty_field_means_zero(world, pause, stored):
    assert _add('pc', world, pause_minutes=pause) is None
    assert [row[7] for row in _rows(world.db)] == [stored]


def test_a_form_without_the_pause_field_means_zero(world):
    form = _form(world)
    del form['pause_minutes']
    status, location = handlers.handle_add_worktime(world.db, form)
    assert status == 303 and 'error' not in _query(location)
    assert [row[7] for row in _rows(world.db)] == [0]


# ── Ändern ───────────────────────────────────────────────────────────────────
def test_changing_an_entry_checks_both_texts_and_leaves_the_entry_as_it_was(world):
    entry = world.db.insert_worktime(world.person, DAY, start_time='08:00', end_time='09:00', location_mode='other',
                                     location_city='Kiel', pause_text='12:00-12:10', pause_minutes=10)
    before = _rows(world.db)
    for fields, sentence in (({'pause_text': 'x' * 301}, PAUSE_SENTENCE), ({'location_city': 'x' * 201}, LOCATION_SENTENCE),
                             ({'pause_text': 'a\nb'}, PAUSE_FORM_SENTENCE), ({'location_city': 'a\nb'}, LOCATION_FORM_SENTENCE),
                             ({'pause_minutes': 'abc'}, handlers._WT_PAUSE_ERROR)):
        status, location = handlers.handle_update_worktime(world.db, _form(world, id=entry, **fields))
        assert status == 303 and _query(location)['error'] == [sentence]
        assert _rows(world.db) == before
    status, location = handlers.handle_update_worktime(
        world.db, _form(world, id=entry, pause_text='x' * 300, location_city='y' * 200, pause_minutes='0'))
    assert status == 303 and 'error' not in _query(location)
    row = _rows(world.db)[0]
    assert row[11] == 'x' * 300 and row[9] == 'y' * 200


# ── Bestand ──────────────────────────────────────────────────────────────────
def test_longer_stored_texts_still_show(world):
    """Eine längere Angabe, die schon in der Datenbank steht, bleibt: Die Seite zeigt sie, nichts wird gekürzt oder migriert; geändert wird
    erst, wenn der Eintrag geändert wird – dann greift die Prüfung."""
    pause_text, city = 'p' * 500, 'o' * 400
    entry = world.db.insert_worktime(world.person, DAY, start_time='08:00', end_time='09:00', location_mode='other', location_city=city,
                                     pause_text=pause_text)
    assert _rows(world.db)[0][9:12:2] == (city, pause_text)
    page = PageWorkTimes(world.db, person_id=world.person, date_from=PERIOD[0], date_to=PERIOD[1])
    row = [attrs for attrs in Dom(page).all('tr') if attrs.get('data-id') == str(entry)]
    assert len(row) == 1 and row[0]['data-pausetext'] == pause_text and row[0]['data-loccity'] == city
    edit = PageWorkTimes(world.db, person_id=world.person, date_from=PERIOD[0], date_to=PERIOD[1], edit_id=entry)
    assert pause_text in edit and city in edit
    status, location = handlers.handle_update_worktime(world.db, _form(world, id=entry, pause_text=pause_text, location_city=city))
    assert status == 303 and _query(location)['error'] == [PAUSE_SENTENCE]
    assert _rows(world.db)[0][9:12:2] == (city, pause_text)


# ── Reihenfolge ──────────────────────────────────────────────────────────────
def test_refusal_order_is_date_time_kind_pause_pausetext_location_note():
    """Zeilenumbrüche am Rand fallen mit dem Leerraum weg; der Umbruch steht deshalb in der Mitte."""
    broken = {'date': '2026-02-30', 'kind': 'gibt-es-nicht', 'start_time': '25:99', 'end_time': '08:00', 'pause_minutes': None,
              'pause_text': 'x' * 150 + '\n' + 'x' * 151, 'location_mode': 'x', 'location_city': 'y' * 100 + '\n' + 'y' * 101,
              'note': 'z' * 301}
    expected = [(handlers._WT_DATE_ERROR, {'date': DAY}), (handlers._WT_TIME_ERROR, {'start_time': '08:00'}),
                (handlers._WT_KIND_ERROR, {'kind': 'work'}), (handlers._WT_PAUSE_ERROR, {'pause_minutes': 0}),
                (PAUSE_SENTENCE, {'pause_text': 'x' * 150 + '\n' + 'x' * 149}), (PAUSE_FORM_SENTENCE, {'pause_text': ''}),
                (handlers._WT_LOCATION_ERROR, {'location_mode': 'other'}),
                (LOCATION_SENTENCE, {'location_city': 'y' * 100 + '\n' + 'y' * 99}), (LOCATION_FORM_SENTENCE, {'location_city': 'Kiel'}),
                (handlers._WT_NOTE_ERROR, {'note': 'kurz'}), (None, {})]
    for sentence, repair in expected:
        assert handlers._wt_refusal(broken) == sentence
        broken.update(repair)


def test_the_overlap_check_comes_after_the_text_checks(world):
    world.db.insert_worktime(world.person, DAY, start_time='08:00', end_time='12:00')
    assert _add('pc', world, start_time='09:00', end_time='10:00', pause_text='x' * 301) == PAUSE_SENTENCE
    assert _add('pc', world, start_time='09:00', end_time='10:00').startswith('Überschneidung am')
    assert len(_rows(world.db)) == 1


# ── Über den Server ──────────────────────────────────────────────────────────
@pytest.mark.parametrize('route, field, value, sentence', [
    ('/worktime/add', 'pause_text', 'x' * 301, PAUSE_SENTENCE), ('/worktime/add', 'location_city', 'x' * 201, LOCATION_SENTENCE),
    ('/m/worktime/add', 'pause_text', 'x' * 301, PAUSE_SENTENCE), ('/m/worktime/add', 'location_city', 'x' * 201, LOCATION_SENTENCE),
    ('/worktime/add', 'pause_text', 'a\nb', PAUSE_FORM_SENTENCE), ('/m/worktime/add', 'location_city', 'a\nb', LOCATION_FORM_SENTENCE),
])
def test_the_server_refuses_over_both_routes_and_shows_the_sentence(server_port, auto_login, route, field, value, sentence):
    bank_account(auto_login.db, 'Giro-Eins', 1800)                 # ohne Bankkonto gilt der Bestand als leer: Die mobile Seite führt zur Einrichtung
    person = auto_login.db.insert_contact(contact_type='employee', entity_type='person', display_name='Erika Probe', first_name='Erika',
                                          last_name='Probe')
    form = {'csrf': auto_login.csrf, 'person_id': str(person), 'date': DAY, 'kind': 'work', 'start_time': '08:00', 'end_time': '09:00',
            'location_mode': 'other', 'location_city': 'Kiel', 'from': PERIOD[0], 'to': PERIOD[1], field: value}
    refused = post(server_port, route, form=form)
    assert refused.status == 303 and _query(refused.headers['Location'])['error'] == [sentence]
    assert _rows(auto_login.db) == []
    page = get(server_port, refused.headers['Location'])
    assert page.status == 200
    if route.startswith('/worktime'):
        assert app_msg_arguments(Dom(page.text)) == [sentence, 'error']
    else:
        assert sentence in page.text.replace('&#x27;', "'")
    accepted = post(server_port, route, form={**form, field: 'x' * (300 if field == 'pause_text' else 200)})
    assert accepted.status == 303 and 'error' not in _query(accepted.headers['Location'])
    assert len(_rows(auto_login.db)) == 1
