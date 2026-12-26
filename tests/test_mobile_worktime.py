# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die mobile Arbeitszeit, Stufe 4 (``docs/regeln/mobil.md``, Abschnitt „Arbeitszeit (/m/worktime)“): ``GET /m/worktime`` und ``POST /m/worktime/add``.

* Die Seite (``PageMobileWorktime``, mit festem ``today``) zeigt ein Formular zum Anlegen, vorbelegt aus dem letzten ARBEITS-Eintrag der Person,
  den Arbeitsort als Text und unsichtbar, die Einträge von heute und die Summe der Woche (Montag bis Sonntag, nur Arbeit, aus Minuten).
* ``read_message`` liefert die Meldung aus der Adresse: genau ein Wert, nicht leer, höchstens 300 Zeichen.
* Die Aktion nutzt dieselbe Prüfstelle wie am PC (``_wt_parse``, ``_wt_store``) und leitet immer nach ``/m/worktime`` zurück.
* Im Demo-Modus bleibt die Seite möglich (Arbeitszeit ist kein Datei-Upload).

Echter Server (Fixture ``server_port``); Namen, Zeiten und Datumswerte sind erfundene, feste Testwerte. Wo die Route ``date.today()`` nimmt, wird
nur geprüft, was nicht vom Tag abhängt, oder das Datum im Formular mitgeschickt.
"""
import contextlib
import html as html_lib
import os
import re
import sqlite3
import urllib.parse
from datetime import date
from types import SimpleNamespace

import pytest

import auth
import demo
import userctx
from server import handlers, pages_mobile
from server.pages_mobile import (WORKTIME, WORKTIME_ADD, WORKTIME_NO_PERSON, PageMobileWorktime, read_message)
from server.pages_worktime import KIND_LABELS, KINDS
from tests import installation
from tests.entry_form_helpers import bank_account
from tests.http_client import get, own_origin, post
from version import APP_VERSION

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TODAY = date(2026, 6, 17)                       # ein Mittwoch; die Woche geht von Mo 15.06. bis So 21.06.2026
DAY = TODAY.isoformat()
HOSTILE = '<b>&"\'x'
ROW_COLUMNS = 'ID, PersonID, Date, Kind, CustomerID, StartTime, EndTime, PauseMinutes, LocationMode, LocationCity, Note, PauseText'


# ── Hilfen ───────────────────────────────────────────────────────────────────
def contact(db, **kw):
    db.insert_contact(**kw)
    conn = db._get_connection()
    try:
        return conn.execute('SELECT MAX(ID) FROM Contacts').fetchone()[0]
    finally:
        conn.close()


def person(db, first='Erika', last='Muster'):
    return contact(db, contact_type='employee', entity_type='person', first_name=first, last_name=last)


def customer(db, name='Kunde GmbH', city='Kundenstadt'):
    return contact(db, contact_type='customer', entity_type='company', company_name=name, city=city)


def display_name(db, contact_id):
    return db.get_contact_by_id(contact_id)[3]


def add(db, person_id, day=DAY, **kw):
    kw.setdefault('start_time', '08:00')
    kw.setdefault('end_time', '09:00')
    entry = db.insert_worktime(person_id, day, **kw)
    assert entry
    return entry


def rows(db, columns=ROW_COLUMNS):
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute(f'SELECT {columns} FROM WorkTimes ORDER BY ID').fetchall()


def query_of(location):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)


def error_of(location):
    return query_of(location)['error'][0]


def cookie(token):
    return {'Cookie': f'session={token}'}


def form_tag(text):
    return re.search(r"<form method='POST' action='/m/worktime/add'[^>]*>.*?</form>", text, re.S).group(0)


def hidden(text, name):
    return re.search(rf"<input type='hidden' name='{name}' value='([^']*)'>", form_tag(text)).group(1)


def field_value(text, name):
    return re.search(rf"name='{name}'[^>]*value='([^']*)'", form_tag(text)).group(1)


def selected(text, name):
    select = re.search(rf"<select name='{name}'>(.*?)</select>", form_tag(text), re.S).group(1)
    return re.findall(r"<option value='([^']*)' selected>", select)


def page(db, person_id, **kw):
    return PageMobileWorktime(db, person_id, TODAY, **kw)


def css_classes(css):
    """Die Klassen aus den Auswahlen von ``mobil.css`` (ohne Kommentare und ohne Inhalt der Blöcke)."""
    css = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
    selectors = re.sub(r'\{[^{}]*\}', ';', css)
    return set(re.findall(r'\.([A-Za-z_][\w-]*)', selectors))


def read_css():
    with open(os.path.join(PROJECT_ROOT, 'static', 'mobil.css'), encoding='utf-8') as handle:
        return handle.read()


def page_script(text):
    return re.findall(r'<script>.*?</script>', text, re.S)[-1]


@pytest.fixture
def world(tmp_db):
    """Eine Datenbank (Datei) mit einer Person und einem Kunden."""
    return SimpleNamespace(db=tmp_db, a=person(tmp_db), customer=customer(tmp_db))


@pytest.fixture
def site():
    """Installation mit Passwort (keine automatische Anmeldung), Sitzung des Administrators, ein Bankkonto, eine Person, ein Kunde."""
    installation.set_up(auto_login=False)
    db = installation.open_db(installation.ADMIN)
    bank_account(db, 'Giro-Eins', 1800)
    token = auth.create_session(installation.ADMIN)
    return SimpleNamespace(db=db, token=token, csrf=auth.csrf_for(token), headers=cookie(token), a=person(db),
                           customer=customer(db))


@pytest.fixture
def demo_site(monkeypatch):
    monkeypatch.setenv(demo.ENV_VAR, '1')
    userctx.set_mode('multi')
    auth.create_user('demo', installation.PASSWORD, is_admin=False, allow_reserved=True)
    db = installation.open_db('demo')
    bank_account(db, 'Giro-Eins', 1800)
    with open(os.path.join(userctx.DATA_ROOT, 'users', 'demo', demo.MARKER_FILE), 'w', encoding='utf-8') as handle:
        handle.write('x')
    return SimpleNamespace(db=db, a=person(db))


def form_of(site, **over):
    form = {'person_id': str(site.a), 'date': DAY, 'kind': 'work', 'start_time': '08:00', 'end_time': '09:00', 'pause_minutes': '0',
            'customer_id': '', 'location_mode': 'other', 'location_city': 'Kiel', 'note': ''}
    form.update({key: str(value) for key, value in over.items()})
    return form


def save(port, site, csrf=True, **over):
    headers = {**site.headers, 'Origin': own_origin(port)}
    return post(port, WORKTIME_ADD, headers=headers, form=form_of(site, **over), csrf=site.csrf if csrf else None)


# ── 1. Das Gerüst und das Formular ───────────────────────────────────────────
def test_the_page_is_the_mobile_shell_with_the_form_and_the_token_of_the_session(server_port, site):
    resp = get(server_port, WORKTIME, site.headers)
    text = resp.text
    assert resp.status == 200
    assert f'/mobil.css?v={APP_VERSION}' in text and 'buch.css' not in text
    assert '<title>uBuchhaltung – Arbeitszeit</title>' in text and '<h1>Arbeitszeit</h1>' in text
    assert "<form method='POST' action='/m/worktime/add'" in text
    assert hidden(text, 'csrf') == site.csrf
    assert hidden(text, 'person_id') == str(site.a)


def test_the_form_of_the_page_function_has_post_action_and_person(world):
    text = page(world.db, world.a)
    assert '<h1>Arbeitszeit</h1>' in text and 'mobil.css' in text and 'buch.css' not in text
    assert f"<form method='POST' action='{WORKTIME_ADD}'" in text and WORKTIME_ADD == '/m/worktime/add'
    assert hidden(text, 'person_id') == str(world.a)


# ── 2./3. Voreinstellungen ───────────────────────────────────────────────────
def test_the_date_is_today_and_the_kind_list_has_all_kinds_with_work_chosen(world):
    text = page(world.db, world.a)
    assert field_value(text, 'date') == DAY
    kinds = re.search(r"<select name='kind'>(.*?)</select>", text, re.S).group(1)
    assert re.findall(r"<option value='([^']*)'", kinds) == [value for value, _ in KINDS]
    assert selected(text, 'kind') == ['work']


def test_without_an_earlier_entry_the_form_is_empty_and_the_place_is_the_customers(world):
    text = page(world.db, world.a)
    assert field_value(text, 'start_time') == '' and field_value(text, 'end_time') == ''
    assert field_value(text, 'pause_minutes') == '0'
    assert selected(text, 'customer_id') == ['']
    assert hidden(text, 'location_mode') == 'customer' and hidden(text, 'location_city') == ''
    assert 'Arbeitsort: Ort des Kunden.' in text and 'wie beim letzten Eintrag' not in text


def test_the_note_field_is_empty_and_limited_to_300_characters(world):
    add(world.db, world.a, '2026-06-10', note='alte Notiz')
    text = page(world.db, world.a)
    assert re.search(r"<textarea name='note'[^>]*maxlength='300'></textarea>", text)


# ── 4. Vorlage aus dem letzten Arbeitseintrag ────────────────────────────────
def test_the_last_work_entry_fills_the_form(world):
    add(world.db, world.a, '2026-06-10', customer_id=world.customer, start_time='08:15', end_time='16:45', pause_minutes=45,
        location_mode='own')
    text = page(world.db, world.a)
    assert field_value(text, 'start_time') == '08:15' and field_value(text, 'end_time') == '16:45'
    assert field_value(text, 'pause_minutes') == '45'
    assert selected(text, 'customer_id') == [str(world.customer)]
    assert hidden(text, 'location_mode') == 'own' and hidden(text, 'location_city') == ''
    assert 'Arbeitsort: eigener Ort (wie beim letzten Eintrag).' in text


def test_a_free_place_names_the_city_and_carries_it(world):
    add(world.db, world.a, '2026-06-10', location_mode='other', location_city='Kiel')
    text = page(world.db, world.a)
    assert 'Arbeitsort: Sonstiger: Kiel (wie beim letzten Eintrag).' in text
    assert hidden(text, 'location_mode') == 'other' and hidden(text, 'location_city') == 'Kiel'


@pytest.mark.parametrize('mode', ['own', 'customer'])
def test_the_city_is_empty_unless_the_place_is_free(world, mode):
    add(world.db, world.a, '2026-06-10', location_mode=mode, location_city='Kiel')
    assert hidden(page(world.db, world.a), 'location_city') == ''


def test_a_vacation_entry_is_no_template(world):
    add(world.db, world.a, '2026-06-09', start_time='07:00', end_time='15:00', pause_minutes=20, location_mode='own')
    add(world.db, world.a, '2026-06-12', kind='vacation', start_time='', end_time='', customer_id=world.customer, location_mode='other',
        location_city='Bonn')
    text = page(world.db, world.a)
    assert field_value(text, 'start_time') == '07:00' and field_value(text, 'pause_minutes') == '20'
    assert hidden(text, 'location_mode') == 'own' and 'Bonn' not in text


# ── 5. Ein unbekannter Arbeitsort aus altem Bestand ──────────────────────────
def test_an_unknown_place_mode_from_old_data_falls_back_and_stays_off_the_page(world):
    foreign = 'x" y'
    add(world.db, world.a, '2026-06-10', location_mode=foreign, location_city='Altstadt')
    text = page(world.db, world.a)
    assert hidden(text, 'location_mode') == 'customer' and hidden(text, 'location_city') == ''
    assert foreign not in text and 'x&quot; y' not in text and 'Altstadt' not in text
    assert 'Arbeitsort: Ort des Kunden (wie beim letzten Eintrag).' in text


# ── 6. Maskierung ────────────────────────────────────────────────────────────
def test_names_and_cities_stand_escaped_never_raw(tmp_db):
    hostile_person = person(tmp_db, 'Erika', HOSTILE)
    other_person = person(tmp_db, 'Hans', 'Beispiel')
    hostile_customer = customer(tmp_db, 'Firma ' + HOSTILE, 'Stadt' + HOSTILE)
    add(tmp_db, hostile_person, '2026-06-10', customer_id=hostile_customer, location_mode='other', location_city='Ort' + HOSTILE)
    add(tmp_db, hostile_person, DAY, customer_id=hostile_customer, start_time='10:00', end_time='11:00', location_mode='other',
        location_city='Ort' + HOSTILE)
    text = page(tmp_db, hostile_person)
    for value in (display_name(tmp_db, hostile_person), display_name(tmp_db, hostile_customer), 'Ort' + HOSTILE):
        assert HOSTILE in value
        assert html_lib.escape(value, quote=True) in text
    assert HOSTILE not in text and '<b>' not in text
    assert other_person                                                 # Gegenprobe: zweite Person, also Auswahl mit Namen da
    assert "<select name='person'>" in text


# ── 7. Personen ──────────────────────────────────────────────────────────────
def test_several_persons_give_a_get_switch_with_the_chosen_one_selected(tmp_db):
    first, second = person(tmp_db, 'Anna', 'Alpha'), person(tmp_db, 'Berta', 'Beta')
    text = page(tmp_db, second)
    switch = re.search(r"<form method='GET' action='/m/worktime'[^>]*>.*?</form>", text, re.S).group(0)
    assert 'Wechseln' in switch and "<select name='person'>" in switch
    assert re.findall(r"<option value='(\d+)'", switch) == [str(first), str(second)]
    assert re.findall(r"<option value='(\d+)' selected>", switch) == [str(second)]
    assert hidden(text, 'person_id') == str(second)


def test_one_person_gives_no_switch(world):
    text = page(world.db, world.a)
    assert "<form method='GET'" not in text and 'Wechseln' not in text


@pytest.mark.parametrize('wanted', [None, 99999, 'abc'])
def test_an_unknown_or_missing_person_becomes_the_first(tmp_db, wanted):
    first = person(tmp_db, 'Anna', 'Alpha')
    person(tmp_db, 'Berta', 'Beta')
    assert hidden(page(tmp_db, wanted), 'person_id') == str(first)


def test_a_contact_that_is_no_choosable_person_becomes_the_first(tmp_db):
    first = person(tmp_db, 'Anna', 'Alpha')
    firm = customer(tmp_db)
    assert hidden(page(tmp_db, firm), 'person_id') == str(first)


def test_without_a_person_there_is_a_note_and_no_form(tmp_db):
    text = page(tmp_db, None)
    assert 'Es gibt noch keine Person für die Arbeitszeit.' in text
    assert "<form method='POST'" not in text and '<form' not in text


# ── 8. Heute ─────────────────────────────────────────────────────────────────
def test_today_lists_only_todays_entries_of_the_person_with_hours(tmp_db):
    mine, other = person(tmp_db, 'Anna', 'Alpha'), person(tmp_db, 'Berta', 'Beta')
    firm = customer(tmp_db, 'Kunde GmbH')
    add(tmp_db, mine, DAY, customer_id=firm, start_time='08:00', end_time='12:00', pause_minutes=30)
    add(tmp_db, mine, '2026-06-16', start_time='05:00', end_time='06:00')
    add(tmp_db, other, DAY, start_time='13:13', end_time='14:14')
    text = page(tmp_db, mine)
    today = text.split('<h2>Heute</h2>')[1].split('Diese Woche')[0]
    assert '08:00–12:00 · Arbeit · Kunde GmbH' in today and '3,50 h' in today
    assert '05:00' not in today and '13:13' not in today and 'Noch kein Eintrag.' not in today


def test_a_vacation_entry_without_times_says_so_and_shows_no_hours(world):
    add(world.db, world.a, DAY, kind='vacation', start_time='', end_time='')
    today = page(world.db, world.a).split('<h2>Heute</h2>')[1].split('Diese Woche')[0]
    assert 'ohne Uhrzeit · Urlaub' in today
    assert re.search(r'\d h', today) is None


def test_without_entries_today_says_there_is_none(world):
    add(world.db, world.a, '2026-06-16')
    assert 'Noch kein Eintrag.' in page(world.db, world.a)


# ── 9. Wochensumme ───────────────────────────────────────────────────────────
def week_text(db, person_id):
    return re.search(r"<p class='mSum'><span>Diese Woche</span><span>([^<]*)</span></p>", page(db, person_id)).group(1)


def test_the_week_counts_monday_to_sunday_only(tmp_db):
    mine = person(tmp_db)
    for day in ('2026-06-14', '2026-06-22'):                              # Sonntag davor, Montag danach: zählen nicht
        add(tmp_db, mine, day, start_time='08:00', end_time='10:00')
    assert week_text(tmp_db, mine) == '0,00 h'
    add(tmp_db, mine, '2026-06-15', start_time='08:00', end_time='09:00')
    add(tmp_db, mine, '2026-06-21', start_time='08:00', end_time='09:30')
    assert week_text(tmp_db, mine) == '2,50 h'


def test_vacation_and_sick_entries_do_not_count(tmp_db):
    mine = person(tmp_db)
    add(tmp_db, mine, '2026-06-16', start_time='08:00', end_time='09:00')
    add(tmp_db, mine, '2026-06-17', kind='vacation', start_time='08:00', end_time='16:00')
    add(tmp_db, mine, '2026-06-18', kind='sick', start_time='08:00', end_time='16:00')
    assert week_text(tmp_db, mine) == '1,00 h'


def test_the_sum_comes_from_minutes_not_from_rounded_hours(tmp_db):
    mine = person(tmp_db)
    for day in ('2026-06-15', '2026-06-16', '2026-06-17'):
        add(tmp_db, mine, day, start_time='08:00', end_time='08:20')
    assert week_text(tmp_db, mine) == '1,00 h'


def test_entries_of_other_persons_do_not_count(tmp_db):
    mine, other = person(tmp_db, 'Anna', 'Alpha'), person(tmp_db, 'Berta', 'Beta')
    add(tmp_db, other, DAY, start_time='08:00', end_time='12:00')
    add(tmp_db, mine, DAY, start_time='08:00', end_time='09:00')
    assert week_text(tmp_db, mine) == '1,00 h'


# ── 10. Meldungen ────────────────────────────────────────────────────────────
def test_saved_shows_the_note_and_otherwise_nothing(world):
    assert "<p class='mBox mOk' role='status'>Gespeichert.</p>" in page(world.db, world.a, saved=True)
    assert 'Gespeichert.' not in page(world.db, world.a)


def test_an_error_message_stands_escaped_in_its_box(world):
    text = page(world.db, world.a, error_msg='<script>alert(1)</script> "x"')
    assert "<p class='mError' role='alert'>&lt;script&gt;alert(1)&lt;/script&gt; &quot;x&quot;</p>" in text
    assert '<script>alert(1)' not in text
    assert "class='mError'" not in page(world.db, world.a)


# ── 11. read_message ─────────────────────────────────────────────────────────
def test_read_message_takes_exactly_one_value():
    assert read_message({'error': ['Ein Satz.']}) == 'Ein Satz.'
    assert read_message({'error': ['a', 'b']}) is None


@pytest.mark.parametrize('query', [{}, {'error': []}, {'error': ['']}, {'error': ['   ']}, {'other': ['x']}])
def test_read_message_without_text_is_none(query):
    assert read_message(query) is None


def test_read_message_cuts_at_300_characters():
    assert read_message({'error': ['x' * 500]}) == 'x' * 300
    assert read_message({'error': ['y' * 300]}) == 'y' * 300


# ── 12. Keine Stilangaben, Klassen, Skript ───────────────────────────────────
def test_the_page_has_no_style_attribute_and_every_class_is_in_the_stylesheet(tmp_db):
    mine = person(tmp_db, 'Anna', 'Alpha')
    person(tmp_db, 'Berta', 'Beta')
    add(tmp_db, mine, DAY)
    text = page(tmp_db, mine, saved=True, error_msg='Meldung')
    assert 'style=' not in text
    used = {name for value in re.findall(r"class='([^']*)'", text) for name in value.split()}
    assert {'mField', 'mPair', 'mSwitch', 'mOk', 'mError', 'mSum', 'mRows'} <= used           # Gegenprobe: die Seite nutzt sie
    assert used - css_classes(read_css()) == set()


def test_the_page_without_a_person_uses_only_known_classes(tmp_db):
    used = {name for value in re.findall(r"class='([^']*)'", page(tmp_db, None)) for name in value.split()}
    assert used and used - css_classes(read_css()) == set()


@pytest.mark.parametrize('word', ['innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval(', '=>', 'let ', 'const '])
def test_the_scripts_of_the_page_have_none_of_the_forbidden_words(word):
    assert word not in pages_mobile._SUBMIT_ONCE_JS
    assert word not in pages_mobile._WORKTIME_KIND_JS


def test_the_served_page_carries_its_two_fixed_scripts_after_the_shell_script(server_port, site):
    text = get(server_port, WORKTIME, site.headers).text
    scripts = re.findall(r'<script>.*?</script>', text, re.S)
    assert scripts[1:] == [pages_mobile._SUBMIT_ONCE_JS, pages_mobile._WORKTIME_KIND_JS]
    assert page_script(text) == pages_mobile._WORKTIME_KIND_JS


def test_times_pause_and_place_belong_to_work_only_the_script_locks_exactly_these_five_fields():
    """Wie am PC: Bei jeder Art außer Arbeit sind Beginn, Ende, Pause und Arbeitsort gesperrt und werden nicht mitgeschickt. Das Skript nennt
    genau diese fünf Felder und richtet sich nach dem Wert ``work`` der Auswahl ``kind`` (die Abläufe: ``tests/test_mobile_form_script.py``)."""
    script = pages_mobile._WORKTIME_KIND_JS
    assert re.findall(r"\[((?:'[a-z_]+'(?:, )?)+)\]", script) == ["'start_time', 'end_time', 'pause_minutes', 'location_mode', 'location_city'"]
    assert "wasWork = kind.value === 'work'" in script and '.disabled = !wasWork' in script
    assert "kind.addEventListener('change'" in script and script.rstrip().endswith('</script>')
    assert re.search(r'\n  lock\(\);\n', script)                    # gilt auch gleich beim Laden der Seite


def test_an_entry_without_times_as_the_locked_form_sends_it_is_stored_without_them(world):
    """Was die gesperrten Felder bewirken: Ein Urlaubstag ohne ``start_time``, ``end_time`` und ``pause_minutes`` im Formular hat
    keine Zeiten und keine Pause – und überschneidet sich mit nichts."""
    add(world.db, world.a, DAY, start_time='08:00', end_time='16:00')
    form = {'person_id': [str(world.a)], 'date': [DAY], 'kind': ['vacation'], 'location_mode': ['customer'], 'note': ['']}
    status, location = handlers.handle_mobile_add_worktime(world.db, form)
    assert status == 303 and location.endswith('&saved=1')
    row = [entry for entry in world.db.fetch_worktimes(world.a, DAY, DAY) if entry[3] == 'vacation'][0]
    assert (row[5], row[6], row[7]) == ('', '', 0)


# ── 13. Anlegen über HTTP ────────────────────────────────────────────────────
def test_posting_saves_the_entry_and_redirects_with_saved(server_port, site):
    resp = save(server_port, site, kind='work', start_time='08:15', end_time='16:45', pause_minutes=45, location_mode='other',
                location_city='Kiel', note='Tag 1')
    assert resp.status == 303 and resp.headers['Location'] == f'/m/worktime?person={site.a}&saved=1'
    assert rows(site.db) == [(1, site.a, DAY, 'work', None, '08:15', '16:45', 45, 'other', 'Kiel', 'Tag 1', '')]


def test_the_city_of_a_customer_place_is_resolved_on_the_server(server_port, site):
    resp = save(server_port, site, customer_id=site.customer, location_mode='customer', location_city='Gefälscht')
    assert resp.status == 303 and 'saved=1' in resp.headers['Location']
    stored = rows(site.db)[0]
    assert stored[4] == site.customer and stored[8] == 'customer' and stored[9] == 'Kundenstadt'


# ── 14. Doppelt ──────────────────────────────────────────────────────────────
def test_the_same_entry_twice_is_an_overlap_and_stored_once(server_port, site):
    assert 'saved=1' in save(server_port, site).headers['Location']
    resp = save(server_port, site)
    location = resp.headers['Location']
    assert resp.status == 303 and location.startswith(f'/m/worktime?person={site.a}&error=')
    assert error_of(location) == handlers._wt_overlap_text(DAY) and 'Überschneidung' in error_of(location)
    assert len(rows(site.db)) == 1


# ── 15. Prüfungen ────────────────────────────────────────────────────────────
@pytest.mark.parametrize('over, sentence', [
    ({'date': '2026-13-45'}, handlers._WT_DATE_ERROR),
    ({'date': ''}, handlers._WT_DATE_ERROR),
    ({'start_time': '25:99'}, handlers._WT_TIME_ERROR),
    ({'end_time': 'abc'}, handlers._WT_TIME_ERROR),
    ({'kind': 'party'}, handlers._WT_KIND_ERROR),
    ({'pause_minutes': '5000'}, handlers._WT_PAUSE_ERROR),
    ({'note': 'n' * 301}, handlers._WT_NOTE_ERROR),
])
def test_a_refused_entry_redirects_with_the_fixed_sentence_and_stores_nothing(server_port, site, over, sentence):
    resp = save(server_port, site, **over)
    assert resp.status == 303 and resp.headers['Location'].startswith(f'/m/worktime?person={site.a}&error=')
    assert error_of(resp.headers['Location']) == sentence
    assert rows(site.db) == []


def test_a_note_of_exactly_300_characters_is_saved(server_port, site):
    assert 'saved=1' in save(server_port, site, note='n' * 300).headers['Location']
    assert len(rows(site.db)) == 1


# ── 16. Person ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize('value', ['', '0'])
def test_no_person_leads_back_with_the_fixed_sentence_and_no_person(server_port, site, value):
    resp = save(server_port, site, person_id=value)
    assert resp.status == 303 and resp.headers['Location'] == '/m/worktime?error=' + urllib.parse.quote(WORKTIME_NO_PERSON)
    assert 'person=' not in resp.headers['Location'] and rows(site.db) == []


def test_a_person_that_is_no_number_is_a_bad_request(server_port, site):
    assert save(server_port, site, person_id='abc').status == 400
    assert rows(site.db) == []


def test_a_person_that_does_not_exist_gives_the_save_failed_sentence(server_port, site):
    resp = save(server_port, site, person_id=99999)
    assert resp.status == 303 and error_of(resp.headers['Location']) == handlers._WT_SAVE_FAILED
    assert rows(site.db) == []


# ── 17. Das Ziel ist fest ────────────────────────────────────────────────────
@pytest.mark.parametrize('over', [
    {},
    {'date': 'kaputt'},
    {'next': 'http://fremd.example/', 'redirect': '//fremd.example', 'from': '/worktime', 'to': 'https://fremd.example/x'},
    {'person_id': '0', 'next': '/worktime', 'redirect': 'http://fremd.example/'},
])
def test_the_redirect_always_goes_to_the_mobile_page(server_port, site, over):
    resp = save(server_port, site, **over)
    assert resp.status == 303 and resp.headers['Location'].startswith('/m/worktime?')
    assert 'fremd' not in resp.headers['Location'] and not resp.headers['Location'].startswith('/worktime')


# ── 18. Token, Sitzung, GET ──────────────────────────────────────────────────
def test_without_a_token_the_post_is_forbidden_and_stores_nothing(server_port, site):
    assert save(server_port, site, csrf=False).status == 403
    assert rows(site.db) == []


def test_without_a_session_the_post_is_turned_away_and_stores_nothing(server_port, site):
    resp = post(server_port, WORKTIME_ADD, headers={'Origin': own_origin(server_port)}, form=form_of(site), csrf=site.csrf)
    assert resp.status == 303 and resp.headers['Location'] == '/login?m=1'
    assert rows(site.db) == []


def test_a_get_on_the_action_gives_no_page_and_no_entry(server_port, site):
    resp = get(server_port, WORKTIME_ADD, site.headers)
    assert resp.status == 404
    assert rows(site.db) == []


# ── 19. Eine Prüfstelle ──────────────────────────────────────────────────────
def test_the_mobile_action_stores_the_same_values_as_the_desktop_action(server_port, site):
    other = person(site.db, 'Hans', 'Beispiel')
    over = dict(start_time='08:15', end_time='16:45', pause_minutes=45, customer_id=site.customer, location_mode='customer', note='Tag 1')
    headers = {**site.headers, 'Origin': own_origin(server_port)}
    assert save(server_port, site, **over).status == 303
    desktop = {**form_of(site, **over), 'person_id': str(other), 'from': '2026-06-01', 'to': '2026-06-30'}
    assert post(server_port, '/worktime/add', headers=headers, form=desktop, csrf=site.csrf).status == 303
    mobile_row, desktop_row = rows(site.db, ROW_COLUMNS.replace('ID, PersonID, ', ''))
    assert mobile_row == desktop_row
    assert mobile_row[2] == site.customer and mobile_row[7] == 'Kundenstadt'


# ── 20. Zugang ───────────────────────────────────────────────────────────────
def test_without_a_session_the_page_leads_to_the_mobile_login(server_port):
    installation.set_up(auto_login=False)
    bank_account(installation.open_db(installation.ADMIN), 'Giro-Eins', 1800)
    resp = get(server_port, WORKTIME)
    assert resp.status == 303 and resp.headers['Location'] == '/login?m=1'


def test_a_fresh_installation_leads_to_the_setup(server_port):
    installation.set_up(auto_login=False)
    token = auth.create_session(installation.ADMIN)
    installation.open_db(installation.ADMIN)                              # ohne Konto
    resp = get(server_port, WORKTIME, cookie(token))
    assert resp.status == 303 and resp.headers['Location'] == '/setup'


def test_with_the_automatic_login_the_page_is_there(server_port, auto_login):
    bank_account(auto_login.db, 'Giro-Eins', 1800)
    person(auto_login.db)
    resp = get(server_port, WORKTIME)
    assert resp.status == 200 and '<h1>Arbeitszeit</h1>' in resp.text
    assert hidden(resp.text, 'csrf') == auto_login.csrf


def test_in_the_demo_mode_the_page_is_there_with_the_banner_and_the_form(server_port, demo_site):
    resp = get(server_port, WORKTIME)
    assert resp.status == 200
    assert f"<div class='mBanner'>{pages_mobile._esc(demo.BANNER_TEXT)}</div>" in resp.text
    assert "<form method='POST' action='/m/worktime/add'" in resp.text


# ── 21. Knopfleiste ──────────────────────────────────────────────────────────
@pytest.mark.parametrize('path', ['/m', '/m/receipt', WORKTIME])
def test_the_button_bar_shows_all_three_links(server_port, site, path):
    resp = get(server_port, path, site.headers)
    assert resp.status == 200
    for href, label in (('/m', 'Kennzahlen'), ('/m/receipt', 'Beleg'), ('/m/worktime', 'Arbeitszeit')):
        assert f"<a class='mButton mPrimary' href='{href}'>{label}</a>" in resp.text
    assert pages_mobile.NAV[:3] == (('/m', 'Kennzahlen'), ('/m/receipt', 'Beleg'), ('/m/worktime', 'Arbeitszeit'))