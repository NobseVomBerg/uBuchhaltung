# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Arbeitszeit speichern in EINER Transaktion (``docs/regeln/zeiten-fahrten.md``, „Arbeitszeit“): ``Database.save_worktime`` und die Handler.

* ``save_worktime(fields, conflicts, person_id, worktime_id)`` prüft und schreibt unter ``BEGIN IMMEDIATE``. ``conflicts`` bekommt die
  ÜBRIGEN Einträge der Person am Tag des Eintrags; Ergebnisse: ``saved`` (mit ID), ``overlap``, ``missing``, ``failed`` – bei allem außer
  ``saved`` ist nichts geschrieben. Beim Ändern zählt die Person des Eintrags.
* Zwei gleichzeitige Anfragen mit demselben Eintrag legen nie zwei überschneidende Einträge an.
* Die Handler leiten bei einer Ablehnung mit ``?error=<Satz>`` nach ``/worktime`` zurück (303); ``_wt_refusal`` prüft Datum, Uhrzeit, Art, Notiz.

Alle Namen, Daten und Zeiten sind erfundene, feste Testwerte.
"""
import contextlib
import sqlite3
import threading
import urllib.parse

import pytest

from db import Database
from server import handlers
from server.pages_mobile import WORKTIME_NO_PERSON
from tests.http_client import get, own_origin, post

DAY = '2026-06-15'
OTHER_DAY = '2026-06-16'
PERIOD = ('2026-06-01', '2026-06-30')
COLUMNS = ('ID', 'PersonID', 'Date', 'Kind', 'CustomerID', 'StartTime', 'EndTime', 'PauseMinutes', 'LocationMode', 'LocationCity', 'Note',
           'PauseText')
OVERLAP = handlers._wt_overlap_text(DAY)


# ── Hilfen ───────────────────────────────────────────────────────────────────
def _contact(db, **kw):
    db.insert_contact(**kw)
    conn = db._get_connection()
    try:
        return conn.execute('SELECT MAX(ID) FROM Contacts').fetchone()[0]
    finally:
        conn.close()


def _person(db, first='Erika', last='Muster'):
    return _contact(db, contact_type='employee', entity_type='person', first_name=first, last_name=last)


def _all(db):
    """Alle Zeilen von WorkTimes, über eine eigene Verbindung gelesen."""
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute('SELECT * FROM WorkTimes ORDER BY ID').fetchall()


def _fields(**over):
    base = {'date': DAY, 'kind': 'work', 'customer_id': None, 'start_time': '08:00', 'end_time': '09:00', 'pause_minutes': 0,
            'location_mode': 'other', 'location_city': 'Kiel', 'note': '', 'pause_text': ''}
    base.update(over)
    return base


def _never(rows):
    return False


def _form(person, **over):
    form = {'person_id': str(person), 'date': DAY, 'kind': 'work', 'start_time': '08:00', 'end_time': '09:00',
            'location_mode': 'other', 'location_city': 'Kiel', 'from': PERIOD[0], 'to': PERIOD[1], 'note': ''}
    form.update({key: str(value) for key, value in over.items()})
    return {key: [value] for key, value in form.items()}


def _query(location):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)


def _error(location):
    return _query(location).get('error')


@pytest.fixture
def world(tmp_db):
    """Zwei Personen; ``tmp_db`` ist eine Datei, damit eine zweite Verbindung sie öffnen kann."""
    return type('World', (), {'db': tmp_db, 'a': _person(tmp_db, 'Erika', 'Muster'), 'b': _person(tmp_db, 'Hans', 'Beispiel')})


# ── save_worktime: Anlegen und Ändern ────────────────────────────────────────
def test_saving_a_new_entry_returns_saved_and_stores_all_ten_fields(world):
    customer = _contact(world.db, contact_type='customer', entity_type='company', company_name='Kunde GmbH', city='Kundenstadt')
    fields = _fields(customer_id=customer, pause_minutes=30, location_mode='customer', location_city='Kundenstadt', note='Tag 1',
                     pause_text='12:00-12:30')
    outcome, saved_id = world.db.save_worktime(fields, _never, person_id=world.a)
    assert outcome == 'saved' and isinstance(saved_id, int)
    rows = _all(world.db)
    assert rows == [(saved_id, world.a, DAY, 'work', customer, '08:00', '09:00', 30, 'customer', 'Kundenstadt', 'Tag 1', '12:00-12:30')]


def test_missing_optional_keys_take_the_defaults(world):
    outcome, saved_id = world.db.save_worktime({'date': DAY}, _never, person_id=world.a)
    assert outcome == 'saved'
    assert _all(world.db) == [(saved_id, world.a, DAY, 'work', None, '', '', 0, 'customer', '', '', '')]


def test_changing_an_entry_returns_the_same_id_and_keeps_the_person(world):
    _, entry = world.db.save_worktime(_fields(), _never, person_id=world.a)
    changed = _fields(kind='sick', start_time='10:00', end_time='12:30', pause_minutes=15, location_city='Bonn', note='neu',
                      pause_text='11:00-11:15')
    # die Person im Aufruf zählt beim Ändern nicht
    assert world.db.save_worktime(changed, _never, person_id=world.b, worktime_id=entry) == ('saved', entry)
    assert _all(world.db) == [(entry, world.a, DAY, 'sick', None, '10:00', '12:30', 15, 'other', 'Bonn', 'neu', '11:00-11:15')]


# ── save_worktime: Überschneidung ────────────────────────────────────────────
def test_a_conflict_on_new_gives_overlap_and_writes_nothing(world):
    assert world.db.save_worktime(_fields(), lambda rows: True, person_id=world.a) == ('overlap', None)
    assert _all(world.db) == []


def test_a_conflict_on_change_gives_overlap_and_leaves_the_entry(world):
    _, entry = world.db.save_worktime(_fields(), _never, person_id=world.a)
    before = _all(world.db)
    assert world.db.save_worktime(_fields(start_time='10:00', note='x'), lambda rows: True, worktime_id=entry) == ('overlap', None)
    assert _all(world.db) == before


def _seed_for_conflicts(world):
    ids = {}
    for key, person, day, start in (('a1', world.a, DAY, '08:00'), ('a2', world.a, DAY, '10:00'), ('a_other_day', world.a, OTHER_DAY, '08:00'),
                                    ('b1', world.b, DAY, '08:00')):
        ids[key] = world.db.save_worktime(_fields(date=day, start_time=start, end_time='09:00'), _never, person_id=person)[1]
    return ids


def _ids_seen(world, **kwargs):
    seen = []
    world.db.save_worktime(kwargs.pop('fields'), lambda rows: seen.append([row[0] for row in rows]) or False, **kwargs)
    return seen


def test_conflicts_gets_only_the_entries_of_the_same_person_and_day_when_creating(world):
    ids = _seed_for_conflicts(world)
    assert _ids_seen(world, fields=_fields(start_time='12:00', end_time='13:00'), person_id=world.a) == [[ids['a1'], ids['a2']]]


def test_conflicts_gets_the_other_persons_entries_of_their_own_day(world):
    ids = _seed_for_conflicts(world)
    assert _ids_seen(world, fields=_fields(start_time='12:00', end_time='13:00'), person_id=world.b) == [[ids['b1']]]
    assert _ids_seen(world, fields=_fields(date=OTHER_DAY), person_id=world.a) == [[ids['a_other_day']]]


def test_conflicts_on_change_leaves_out_the_entry_itself_but_not_the_others(world):
    ids = _seed_for_conflicts(world)
    assert _ids_seen(world, fields=_fields(start_time='10:30', end_time='11:00'), worktime_id=ids['a2']) == [[ids['a1']]]


def test_conflicts_on_change_to_a_new_date_gets_the_entries_of_the_new_day(world):
    ids = _seed_for_conflicts(world)
    assert _ids_seen(world, fields=_fields(date=OTHER_DAY), worktime_id=ids['a1']) == [[ids['a_other_day']]]
    assert [row[2] for row in _all(world.db) if row[0] == ids['a1']] == [OTHER_DAY]


def test_conflicts_gets_full_rows_of_the_table(world):
    ids = _seed_for_conflicts(world)
    got = []
    world.db.save_worktime(_fields(start_time='12:00', end_time='13:00'), lambda rows: got.extend(rows) or False, person_id=world.a)
    assert [row[0] for row in got] == [ids['a1'], ids['a2']] and all(len(row) == len(COLUMNS) for row in got)


# ── save_worktime: missing, failed, Ausnahme ─────────────────────────────────
def test_changing_a_missing_entry_gives_missing_and_never_asks_conflicts(world):
    calls = []
    assert world.db.save_worktime(_fields(), lambda rows: calls.append(rows) or False, worktime_id=424242) == ('missing', None)
    assert calls == [] and _all(world.db) == []


def test_creating_for_an_unknown_person_gives_failed_and_writes_nothing(world):
    assert world.db.save_worktime(_fields(), _never, person_id=999999) == ('failed', None)
    assert _all(world.db) == []


def test_an_exception_of_conflicts_comes_out_and_leaves_the_database_writable(world):
    def broken(rows):
        raise RuntimeError('Prüfung kaputt')

    with pytest.raises(RuntimeError, match='Prüfung kaputt'):
        world.db.save_worktime(_fields(), broken, person_id=world.a)
    assert _all(world.db) == []
    outcome, saved_id = world.db.save_worktime(_fields(), _never, person_id=world.a)    # kein hängender Schreibsperre-Zustand
    assert outcome == 'saved' and len(_all(world.db)) == 1
    with contextlib.closing(sqlite3.connect(world.db.db_name, timeout=0.1)) as con:        # auch eine zweite Verbindung kann schreiben
        con.execute("INSERT INTO WorkTimes (PersonID, Date) VALUES (?, ?)", (world.a, OTHER_DAY))
        con.commit()


def test_the_check_runs_inside_the_write_transaction(world):
    seen = {}

    def conflicts(rows):
        with contextlib.closing(sqlite3.connect(world.db.db_name, timeout=0.1)) as other:
            try:
                other.execute("INSERT INTO WorkTimes (PersonID, Date) VALUES (?, ?)", (world.a, OTHER_DAY))
                other.commit()
                seen['error'] = None
            except sqlite3.OperationalError as e:
                seen['error'] = str(e)
        return False

    assert world.db.save_worktime(_fields(), conflicts, person_id=world.a)[0] == 'saved'
    assert seen['error'] is not None and 'locked' in seen['error']
    assert [row[2] for row in _all(world.db)] == [DAY]


# ── save_worktime: gleichzeitige Anfragen ────────────────────────────────────
def test_two_simultaneous_identical_requests_store_exactly_one_entry(world):
    barrier = threading.Barrier(2, timeout=30)
    answers = [None, None]
    errors = []

    def request(index):
        try:
            db = Database(db_name=world.db.db_name)
            barrier.wait()
            answers[index] = handlers.handle_add_worktime(db, _form(world.a))
        except BaseException as e:           # der Test meldet es unten, der Thread soll nie hängen
            errors.append(e)

    threads = [threading.Thread(target=request, args=(i,), daemon=True) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads) and errors == []
    assert all(answer and answer[0] == 303 for answer in answers)
    assert len(_all(world.db)) == 1
    errors_shown = [_error(answer[1]) for answer in answers]
    assert sorted(map(bool, errors_shown)) == [False, True]
    assert [OVERLAP] in errors_shown


# ── Handler ──────────────────────────────────────────────────────────────────
def test_adding_the_same_times_twice_stores_one_entry_and_refuses_the_second(world):
    status, location = handlers.handle_add_worktime(world.db, _form(world.a))
    assert status == 303 and _error(location) is None
    status, location = handlers.handle_add_worktime(world.db, _form(world.a))
    assert status == 303 and _error(location) == [OVERLAP]
    assert len(_all(world.db)) == 1


def test_a_refused_redirect_keeps_person_period_and_filter(world):
    handlers.handle_add_worktime(world.db, _form(world.a))
    _, location = handlers.handle_add_worktime(world.db, _form(world.a))
    query = _query(location)
    assert urllib.parse.urlsplit(location).path == '/worktime'
    assert query['person'] == [str(world.a)] and query['from'] == [PERIOD[0]] and query['to'] == [PERIOD[1]]


def _entry(db, person, start='08:00', end='09:00', day=DAY, **over):
    outcome, saved_id = db.save_worktime(_fields(date=day, start_time=start, end_time=end, **over), _never, person_id=person)
    assert outcome == 'saved'
    return saved_id


def test_changing_into_another_entry_is_refused_and_leaves_the_entry(world):
    _entry(world.db, world.a, '08:00', '09:00')
    second = _entry(world.db, world.a, '10:00', '11:00', note='alt')
    before = _all(world.db)
    status, location = handlers.handle_update_worktime(world.db, _form(world.a, id=second, start_time='08:30', end_time='09:30', note='neu'))
    assert status == 303 and _error(location) == [OVERLAP]
    assert _all(world.db) == before


def test_changing_without_a_time_change_is_saved_the_entry_does_not_overlap_itself(world):
    entry = _entry(world.db, world.a, '08:00', '09:00')
    status, location = handlers.handle_update_worktime(world.db, _form(world.a, id=entry, note='nur die Notiz'))
    assert status == 303 and _error(location) is None
    assert [(row[5], row[6], row[10]) for row in _all(world.db)] == [('08:00', '09:00', 'nur die Notiz')]


@pytest.mark.parametrize('free', ['vacation', 'holiday'])
def test_vacation_and_holiday_do_not_block_a_work_entry(world, free):
    _entry(world.db, world.a, '08:00', '16:00', kind=free)
    status, location = handlers.handle_add_worktime(world.db, _form(world.a, start_time='09:00', end_time='10:00'))
    assert status == 303 and _error(location) is None
    assert [row[3] for row in _all(world.db)] == [free, 'work']


@pytest.mark.parametrize('free', ['vacation', 'holiday'])
def test_vacation_and_holiday_are_not_blocked_by_a_work_entry(world, free):
    _entry(world.db, world.a, '08:00', '16:00')
    status, location = handlers.handle_add_worktime(world.db, _form(world.a, kind=free, start_time='09:00', end_time='10:00'))
    assert status == 303 and _error(location) is None
    assert [row[3] for row in _all(world.db)] == ['work', free]


def test_changing_a_deleted_entry_is_refused_with_the_missing_sentence(world):
    entry = _entry(world.db, world.a)
    world.db.delete_worktime(entry)
    status, location = handlers.handle_update_worktime(world.db, _form(world.a, id=entry))
    assert status == 303 and _error(location) == [handlers._WT_MISSING]
    assert _all(world.db) == []


def test_adding_for_a_person_that_does_not_exist_is_refused(world):
    status, location = handlers.handle_add_worktime(world.db, _form(999999))
    assert status == 303 and _error(location) == [handlers._WT_SAVE_FAILED]
    assert _all(world.db) == []


BAD_DATES = ['2026-02-30', '30.06.2026', 'heute', '2026-6-1']


@pytest.mark.parametrize('bad', BAD_DATES)
def test_an_invalid_date_on_add_is_refused_and_nothing_is_stored(world, bad):
    status, location = handlers.handle_add_worktime(world.db, _form(world.a, date=bad))
    assert status == 303 and _error(location) == [handlers._WT_DATE_ERROR]
    assert _all(world.db) == []


@pytest.mark.parametrize('bad', BAD_DATES)
def test_an_invalid_date_on_change_is_refused_and_the_entry_stays(world, bad):
    entry = _entry(world.db, world.a)
    before = _all(world.db)
    status, location = handlers.handle_update_worktime(world.db, _form(world.a, id=entry, date=bad, note='neu'))
    assert status == 303 and _error(location) == [handlers._WT_DATE_ERROR]
    assert _all(world.db) == before


def test_an_empty_date_is_refused_like_an_invalid_one_never_dropped_silently(world):
    status, location = handlers.handle_add_worktime(world.db, _form(world.a, date=''))
    assert status == 303 and _error(location) == [handlers._WT_DATE_ERROR] and _all(world.db) == []
    entry = _entry(world.db, world.a)
    before = _all(world.db)
    status, location = handlers.handle_update_worktime(world.db, _form(world.a, id=entry, date='', note='neu'))
    assert status == 303 and _error(location) == [handlers._WT_DATE_ERROR] and _all(world.db) == before


def test_without_a_person_nothing_is_added_and_without_an_entry_nothing_is_changed(world):
    """Nichts gewählt (``0`` oder leer): nichts geschrieben, und die Meldung sagt es."""
    for person in ('0', ''):
        status, location = handlers.handle_add_worktime(world.db, _form(person))
        assert status == 303 and _error(location) == [WORKTIME_NO_PERSON] and _all(world.db) == []
    entry = _entry(world.db, world.a)
    before = _all(world.db)
    status, location = handlers.handle_update_worktime(world.db, _form(world.a, id='0', note='neu'))
    assert status == 303 and _error(location) == [handlers._WT_MISSING] and _all(world.db) == before and entry


@pytest.mark.parametrize('pause', ['-1', '1441', '99999999999999999999999'], ids=['negativ', 'mehr-als-ein-Tag', 'riesig'])
def test_a_pause_outside_a_day_is_refused_and_nothing_is_stored(world, pause):
    status, location = handlers.handle_add_worktime(world.db, _form(world.a, pause_minutes=pause))
    assert status == 303 and _error(location) == [handlers._WT_PAUSE_ERROR] and _all(world.db) == []


@pytest.mark.parametrize('pause', ['0', '45', '1440'])
def test_a_pause_within_a_day_is_stored(world, pause):
    status, location = handlers.handle_add_worktime(world.db, _form(world.a, pause_minutes=pause))
    assert status == 303 and _error(location) is None
    assert [row[7] for row in _all(world.db)] == [int(pause)]


@pytest.mark.parametrize('mode', ['x" onmouseover="alert(1)', '', 'OWN', 'customer '], ids=['Markup', 'leer', 'gross', 'Leerraum'])
def test_a_location_mode_the_form_does_not_know_is_refused(world, mode):
    status, location = handlers.handle_add_worktime(world.db, _form(world.a, location_mode=mode))
    assert status == 303 and _error(location) == [handlers._WT_LOCATION_ERROR] and _all(world.db) == []
    entry = _entry(world.db, world.a)
    before = _all(world.db)
    status, location = handlers.handle_update_worktime(world.db, _form(world.a, id=entry, location_mode=mode))
    assert status == 303 and _error(location) == [handlers._WT_LOCATION_ERROR] and _all(world.db) == before


@pytest.mark.parametrize('mode', handlers._WT_LOCATION_MODES)
def test_the_three_location_modes_of_the_form_are_stored(world, mode):
    status, location = handlers.handle_add_worktime(world.db, _form(world.a, location_mode=mode))
    assert status == 303 and _error(location) is None
    assert [row[8] for row in _all(world.db)] == [mode]


def test_a_location_mode_from_the_stock_stands_escaped_on_the_page(world):
    """Ein Wert, der schon in der Datenbank steht (älterer Stand), kommt nie unmaskiert in ein Attribut der Liste."""
    from server.pages_worktime import PageWorkTimes
    bad = 'x" onmouseover="alert(1)'
    world.db.insert_worktime(world.a, DAY, start_time='08:00', end_time='09:00', location_mode=bad)
    page = PageWorkTimes(world.db, world.a, PERIOD[0], PERIOD[1])
    assert bad not in page
    assert 'data-locmode="x&quot; onmouseover=&quot;alert(1)"' in page


def test_save_worktime_refuses_a_field_the_table_does_not_know(world):
    with pytest.raises(ValueError):
        world.db.save_worktime(_fields(pause=30), _never, person_id=world.a)
    assert _all(world.db) == []


# ── Fremde person_id beim Ändern ─────────────────────────────────────────────
def test_changing_checks_against_the_person_of_the_entry_not_the_one_of_the_form(world):
    _entry(world.db, world.a, '08:00', '09:00')
    mine = _entry(world.db, world.a, '12:00', '13:00')
    _entry(world.db, world.b, '10:00', '11:00')
    # überschneidet nur den Eintrag der Formular-Person B: gespeichert, die Person des Eintrags bleibt A
    status, location = handlers.handle_update_worktime(world.db, _form(world.b, id=mine, start_time='10:00', end_time='11:00'))
    assert status == 303 and _error(location) is None
    row = next(row for row in _all(world.db) if row[0] == mine)
    assert row[1] == world.a and (row[5], row[6]) == ('10:00', '11:00')
    # überschneidet einen Eintrag der Eintrags-Person A: Meldung, Eintrag bleibt
    before = _all(world.db)
    status, location = handlers.handle_update_worktime(world.db, _form(world.b, id=mine, start_time='08:30', end_time='09:30'))
    assert status == 303 and _error(location) == [OVERLAP]
    assert _all(world.db) == before


# ── Reihenfolge der Ablehnung ────────────────────────────────────────────────
def test_the_refusal_goes_date_then_time_then_kind_then_pause_then_location_then_note():
    broken = _fields(date='2026-02-30', start_time='25:99', kind='gibt-es-nicht', pause_minutes=5000, location_mode='x',
                     note='x' * 301)
    assert handlers._wt_refusal(broken) == handlers._WT_DATE_ERROR
    broken['date'] = DAY
    assert handlers._wt_refusal(broken) == handlers._WT_TIME_ERROR
    broken['start_time'] = '08:00'
    assert handlers._wt_refusal(broken) == handlers._WT_KIND_ERROR
    broken['kind'] = 'work'
    assert handlers._wt_refusal(broken) == handlers._WT_PAUSE_ERROR
    broken['pause_minutes'] = 30
    assert handlers._wt_refusal(broken) == handlers._WT_LOCATION_ERROR
    broken['location_mode'] = 'own'
    assert handlers._wt_refusal(broken) == handlers._WT_NOTE_ERROR
    broken['note'] = 'kurz'
    assert handlers._wt_refusal(broken) is None


def test_the_overlap_check_comes_after_the_refusal(world):
    _entry(world.db, world.a, '08:00', '09:00')
    status, location = handlers.handle_add_worktime(world.db, _form(world.a, note='x' * 301))
    assert _error(location) == [handlers._WT_NOTE_ERROR]
    assert len(_all(world.db)) == 1


# ── Über HTTP ────────────────────────────────────────────────────────────────
def test_posting_the_same_times_twice_over_http_refuses_the_second(server_port, auto_login):
    person = _person(auto_login.db)
    headers = {'Origin': own_origin(server_port)}
    form = {key: value[0] for key, value in _form(person).items()}
    first = post(server_port, '/worktime/add', headers=headers, form=form, csrf=auto_login.csrf)
    assert first.status == 303 and 'error=' not in first.headers['Location']
    second = post(server_port, '/worktime/add', headers=headers, form=form, csrf=auto_login.csrf)
    assert second.status == 303 and _error(second.headers['Location']) == [OVERLAP]
    assert len(_all(auto_login.db)) == 1
    page = get(server_port, second.headers['Location'])
    assert page.status == 200
