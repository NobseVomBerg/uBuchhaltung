# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die mobile Fahrt, Stufe 5 (``docs/regeln/mobil.md``, Abschnitt „Fahrt (/m/trip)“): ``GET /m/trip`` und ``POST /m/trip/add``.

* Die Seite (``PageMobileTrip``, mit festem ``today``) zeigt ein Formular zum Anlegen (Fahrzeug aus der letzten Fahrt, Start-Platzhalter =
  eigene Adresse) und die letzten fünf Fahrten des Fahrers.
* Die Aktion nutzt denselben Kern wie am PC (``handlers._trip_add``: ``_trip_fields`` + ``insert_trip``) und leitet immer nach ``/m/trip``.
* „Bleibt locker“: kein Anschluss an die Vorfahrt; auch eine doppelt abgeschickte Fahrt wird zweimal gespeichert.

Echter Server (Fixture ``server_port``); Namen, Kennzeichen und Datumswerte sind erfundene, feste Testwerte. Wo die Route ``date.today()`` nimmt,
wird nur geprüft, was nicht vom Tag abhängt, oder das Datum im Formular mitgeschickt.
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
from server.pages_mobile import TRIP, TRIP_ADD, TRIPS_SHOWN, PageMobileTrip, _german_day
from tests import installation
from tests.entry_form_helpers import bank_account
from tests.http_client import get, own_origin, post
from version import APP_VERSION

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TODAY = date(2026, 6, 17)
DAY = TODAY.isoformat()
HOSTILE = '<b>&"\'x'
CAR = 'XX-MU 100'
TRIP_COLUMNS = ('DriverID, StartDate, StartTime, EndDate, EndTime, StartPoint, Destination, Vehicle, Reason, DistanceKm, StartKm, '
                'EndKm, DocumentID')
OWN_ADDRESS = 'Hauptweg 7, 12345 Musterort'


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


def firm(db, name='Kunde GmbH'):
    return contact(db, contact_type='customer', entity_type='company', company_name=name, city='Kundenstadt')


def own(db, street='Hauptweg 7', postal='12345', city='Musterort'):
    return contact(db, contact_type='own', entity_type='company', display_name='Eigene Firma', company_name='Eigene Firma',
                   street=street, postal_code=postal, city=city)


def display_name(db, contact_id):
    return db.get_contact_by_id(contact_id)[3]


def trip(db, driver, day=DAY, destination='Zielort', **kw):
    trip_id = db.insert_trip(driver, day, destination=destination, **kw)
    assert trip_id
    return trip_id


def rows(db, columns=TRIP_COLUMNS):
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute(f'SELECT {columns} FROM Trips ORDER BY ID').fetchall()


def query_of(location):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)


def error_of(location):
    return query_of(location)['error'][0]


def cookie(token):
    return {'Cookie': f'session={token}'}


def page(db, person_id, **kw):
    return PageMobileTrip(db, person_id, TODAY, **kw)


def form_tag(text):
    return re.search(r"<form method='POST' action='/m/trip/add'[^>]*>.*?</form>", text, re.S).group(0)


def hidden(text, name):
    return re.search(rf"<input type='hidden' name='{name}' value='([^']*)'>", form_tag(text)).group(1)


def input_tag(text, name):
    return re.search(rf"<input[^>]*name='{name}'[^>]*>", form_tag(text)).group(0)


def value_of(text, name):
    found = re.search(r"value='([^']*)'", input_tag(text, name))
    return html_lib.unescape(found.group(1)) if found else None


def placeholder_of(text, name):
    return html_lib.unescape(re.search(r"placeholder='([^']*)'", input_tag(text, name)).group(1))


def datalist(text):
    block = re.search(r"<datalist id='mVehicles'>(.*?)</datalist>", form_tag(text), re.S).group(1)
    return [html_lib.unescape(v) for v in re.findall(r"<option value='([^']*)'>", block)]


def listed(text):
    """Die Zeilen unter „Letzte Fahrten“ als ``(links, rechts)``, entmaskiert."""
    section = text.split('<h2>Letzte Fahrten</h2>')[1]
    return [(html_lib.unescape(a), html_lib.unescape(b)) for a, b in re.findall(r"<li><span>(.*?)</span><span>(.*?)</span></li>", section)]


def css_classes(css):
    css = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
    selectors = re.sub(r'\{[^{}]*\}', ';', css)
    return set(re.findall(r'\.([A-Za-z_][\w-]*)', selectors))


def read_css():
    with open(os.path.join(PROJECT_ROOT, 'static', 'mobil.css'), encoding='utf-8') as handle:
        return handle.read()


def page_script(text):
    return re.findall(r'<script>.*?</script>', text, re.S)[-1]


def form_of(site, **over):
    form = {'person_id': str(site.a), 'start_date': DAY, 'start_point': '', 'destination': 'Zielort', 'reason': '', 'vehicle': '',
            'distance_km': '', 'start_km': '', 'end_km': ''}
    form.update({key: str(value) for key, value in over.items()})
    return form


def save(port, site, csrf=True, **over):
    headers = {**site.headers, 'Origin': own_origin(port)}
    return post(port, TRIP_ADD, headers=headers, form=form_of(site, **over), csrf=site.csrf if csrf else None)


def refusal(**over):
    """Der feste Satz aus ``handlers._trip_fields`` für dieselben Daten."""
    form = {'person_id': '1', 'start_date': DAY, 'destination': 'Zielort'}
    form.update({key: str(value) for key, value in over.items()})
    fields, error = handlers._trip_fields({key: [value] for key, value in form.items()})
    assert fields is None and error
    return error


@pytest.fixture
def world(tmp_db):
    return SimpleNamespace(db=tmp_db, a=person(tmp_db))


@pytest.fixture
def site():
    """Installation mit Passwort (keine automatische Anmeldung), Sitzung des Administrators, ein Bankkonto, eine Person."""
    installation.set_up(auto_login=False)
    db = installation.open_db(installation.ADMIN)
    bank_account(db, 'Giro-Eins', 1800)
    token = auth.create_session(installation.ADMIN)
    return SimpleNamespace(db=db, token=token, csrf=auth.csrf_for(token), headers=cookie(token), a=person(db))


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


# ── 1. Gerüst und Formular ───────────────────────────────────────────────────
def test_the_page_is_the_mobile_shell_with_the_form_and_the_token_of_the_session(server_port, site):
    resp = get(server_port, TRIP, site.headers)
    text = resp.text
    assert resp.status == 200
    assert f'/mobil.css?v={APP_VERSION}' in text and 'buch.css' not in text
    assert '<title>uBuchhaltung – Fahrt</title>' in text and '<h1>Fahrt</h1>' in text
    assert "<form method='POST' action='/m/trip/add'" in text
    assert hidden(text, 'csrf') == site.csrf
    assert hidden(text, 'person_id') == str(site.a)
    assert re.fullmatch(r'\d{4}-\d{2}-\d{2}', value_of(text, 'start_date'))


def test_the_form_fields_are_filled_and_required_as_described(world):
    text = page(world.db, world.a)
    assert hidden(text, 'person_id') == str(world.a)
    assert value_of(text, 'start_date') == DAY and 'required' in input_tag(text, 'start_date')
    assert value_of(text, 'start_point') is None and 'required' not in input_tag(text, 'start_point')
    assert 'required' in input_tag(text, 'destination')
    for name in ('destination', 'reason', 'distance_km', 'start_km', 'end_km'):
        assert value_of(text, name) is None
    assert "method='POST'" in text and 'data-once' in form_tag(text)


# ── 2. Start-Platzhalter ─────────────────────────────────────────────────────
def test_the_start_placeholder_is_the_own_address(world):
    own(world.db)
    text = page(world.db, world.a)
    assert placeholder_of(text, 'start_point') == OWN_ADDRESS
    assert value_of(text, 'start_point') is None


def test_without_an_own_address_the_placeholder_says_so(world):
    text = page(world.db, world.a)
    assert placeholder_of(text, 'start_point') == 'eigene Adresse'
    assert value_of(text, 'start_point') is None


# ── 3. Fahrzeug ──────────────────────────────────────────────────────────────
def test_without_an_earlier_trip_the_vehicle_is_empty_and_the_list_too(world):
    text = page(world.db, world.a)
    assert value_of(text, 'vehicle') == '' and datalist(text) == []


def test_the_vehicle_is_the_one_of_the_latest_trip_by_date_then_id(world):
    trip(world.db, world.a, '2026-06-10', vehicle='XX-MU 300')
    trip(world.db, world.a, '2026-06-12', vehicle='XX-MU 200')
    trip(world.db, world.a, '2026-06-01', vehicle='XX-MU 400')
    assert value_of(page(world.db, world.a), 'vehicle') == 'XX-MU 200'
    trip(world.db, world.a, '2026-06-12', vehicle='XX-MU 500')              # gleicher Tag, höhere ID
    assert value_of(page(world.db, world.a), 'vehicle') == 'XX-MU 500'


def test_the_datalist_names_the_vehicles_of_this_driver_only(tmp_db):
    mine, other = person(tmp_db, 'Anna', 'Alpha'), person(tmp_db, 'Berta', 'Beta')
    trip(tmp_db, mine, '2026-06-10', vehicle='XX-MU 100')
    trip(tmp_db, mine, '2026-06-11', vehicle='XX-MU 200')
    trip(tmp_db, mine, '2026-06-12', vehicle='XX-MU 100')
    trip(tmp_db, other, '2026-06-13', vehicle='XX-MU 999')
    text = page(tmp_db, mine)
    assert datalist(text) == ['XX-MU 100', 'XX-MU 200']
    assert 'XX-MU 999' not in text
    assert datalist(page(tmp_db, other)) == ['XX-MU 999']
    assert "list='mVehicles'" in input_tag(text, 'vehicle')


# ── 4. Letzte Fahrten ────────────────────────────────────────────────────────
def test_seven_trips_show_the_latest_five_newest_first(world):
    for day in range(1, 8):
        trip(world.db, world.a, f'2026-06-{day:02d}', destination=f'Ziel{day}')
    shown = listed(page(world.db, world.a))
    assert TRIPS_SHOWN == 5 and len(shown) == 5
    assert [left.split(' → ')[1] for left, _ in shown] == ['Ziel7', 'Ziel6', 'Ziel5', 'Ziel4', 'Ziel3']
    assert 'Ziel1' not in page(world.db, world.a) and 'Ziel2' not in page(world.db, world.a)


def test_the_date_is_german_and_an_empty_start_shows_the_own_address(world):
    own(world.db)
    trip(world.db, world.a, '2026-06-05', destination='Zielort')
    trip(world.db, world.a, '2026-06-06', destination='Zweitort', start_point='Startort')
    left = [row[0] for row in listed(page(world.db, world.a))]
    assert left == [f'06.06.2026 · Startort → Zweitort', f'05.06.2026 · {OWN_ADDRESS} → Zielort']


def test_an_empty_start_without_an_own_address_shows_a_dash(world):
    trip(world.db, world.a, '2026-06-05', destination='Zielort')
    assert listed(page(world.db, world.a))[0][0] == '05.06.2026 · – → Zielort'


def test_the_distance_stands_as_km_and_is_empty_without_one(world):
    trip(world.db, world.a, '2026-06-05', destination='Eins', distance_km=42)
    trip(world.db, world.a, '2026-06-06', destination='Zwei')
    trip(world.db, world.a, '2026-06-07', destination='Drei', distance_km=0)
    right = [row[1] for row in listed(page(world.db, world.a))]
    assert right == ['0 km', '', '42 km']


def test_trips_of_other_drivers_are_missing(tmp_db):
    mine, other = person(tmp_db, 'Anna', 'Alpha'), person(tmp_db, 'Berta', 'Beta')
    trip(tmp_db, mine, destination='Meinort')
    trip(tmp_db, other, destination='Fremdort')
    text = page(tmp_db, mine)
    assert 'Meinort' in text and 'Fremdort' not in text


def test_without_trips_the_page_says_so(world):
    text = page(world.db, world.a)
    assert 'Noch keine Fahrt.' in text and '<li>' not in text
    trip(world.db, world.a)
    assert 'Noch keine Fahrt.' not in page(world.db, world.a)


# ── 5. Maskierung ────────────────────────────────────────────────────────────
def test_all_texts_stand_escaped_never_raw(tmp_db):
    driver = person(tmp_db, 'Erika', HOSTILE)
    person(tmp_db, 'Hans', 'Beispiel')
    own(tmp_db, street='Weg ' + HOSTILE, city='Ort' + HOSTILE)
    trip(tmp_db, driver, '2026-06-10', destination='Ziel' + HOSTILE, start_point='Start' + HOSTILE, vehicle='Auto' + HOSTILE,
         distance_km=3)
    trip(tmp_db, driver, '2026-06-09', destination='Leer' + HOSTILE)
    text = page(tmp_db, driver)
    for value in ('Ziel' + HOSTILE, 'Start' + HOSTILE, 'Auto' + HOSTILE, display_name(tmp_db, driver)):
        assert html_lib.escape(value, quote=True) in text
    own_address = f'Weg {HOSTILE}, 12345 Ort{HOSTILE}'
    assert html_lib.escape(own_address, quote=True) in text
    assert HOSTILE not in text and '<b>' not in text
    assert value_of(text, 'vehicle') == 'Auto' + HOSTILE and placeholder_of(text, 'start_point') == own_address


# ── 6. Personen ──────────────────────────────────────────────────────────────
def test_several_persons_give_a_get_switch_with_the_chosen_one_selected(tmp_db):
    first, second = person(tmp_db, 'Anna', 'Alpha'), person(tmp_db, 'Berta', 'Beta')
    text = page(tmp_db, second)
    switch = re.search(r"<form method='GET' action='/m/trip'[^>]*>.*?</form>", text, re.S).group(0)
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
    assert hidden(page(tmp_db, firm(tmp_db)), 'person_id') == str(first)


def test_the_list_shows_the_trips_of_the_chosen_person(tmp_db):
    first, second = person(tmp_db, 'Anna', 'Alpha'), person(tmp_db, 'Berta', 'Beta')
    trip(tmp_db, first, destination='Erstort')
    trip(tmp_db, second, destination='Zweitort')
    assert [r[0].split(' → ')[1] for r in listed(page(tmp_db, second))] == ['Zweitort']
    assert [r[0].split(' → ')[1] for r in listed(page(tmp_db, first))] == ['Erstort']


def test_without_a_person_there_is_a_note_and_no_form(tmp_db):
    text = page(tmp_db, None)
    assert 'Es gibt noch keine Person als Fahrer.' in text
    assert '<form' not in text and 'Letzte Fahrten' not in text


# ── 7. Meldungen, Stil, Klassen ──────────────────────────────────────────────
def test_saved_shows_the_note_and_otherwise_nothing(world):
    assert "<p class='mBox mOk' role='status'>Gespeichert.</p>" in page(world.db, world.a, saved=True)
    assert 'Gespeichert.' not in page(world.db, world.a)


def test_an_error_message_stands_escaped_in_its_box(world):
    text = page(world.db, world.a, error_msg='<script>alert(1)</script> "x"')
    assert "<p class='mError' role='alert'>&lt;script&gt;alert(1)&lt;/script&gt; &quot;x&quot;</p>" in text
    assert '<script>alert(1)' not in text
    assert "class='mError'" not in page(world.db, world.a)


def test_the_page_has_no_style_attribute_and_every_class_is_in_the_stylesheet(tmp_db):
    mine = person(tmp_db, 'Anna', 'Alpha')
    person(tmp_db, 'Berta', 'Beta')
    trip(tmp_db, mine, distance_km=5)
    text = page(tmp_db, mine, saved=True, error_msg='Meldung')
    assert 'style=' not in text
    used = {name for value in re.findall(r"class='([^']*)'", text) for name in value.split()}
    assert {'mField', 'mPair', 'mSwitch', 'mOk', 'mError', 'mRows', 'mMuted'} <= used
    assert used - css_classes(read_css()) == set()


def test_the_page_without_a_person_uses_only_known_classes(tmp_db):
    used = {name for value in re.findall(r"class='([^']*)'", page(tmp_db, None)) for name in value.split()}
    assert used and used - css_classes(read_css()) == set()


def test_the_served_page_carries_the_fixed_script_after_the_shell_script(server_port, site):
    text = get(server_port, TRIP, site.headers).text
    assert page_script(text) == pages_mobile._SUBMIT_ONCE_JS
    assert text.count('<script>') == 2


# ── 8. _german_day ───────────────────────────────────────────────────────────
def test_german_day_turns_an_iso_date_around():
    assert _german_day('2026-06-17') == '17.06.2026'


@pytest.mark.parametrize('value', ['17.06.2026', 'kaputt', '2026-6-17', ' 2026-06-17', '2026-06-17x', '2026-06-17\n'])
def test_german_day_leaves_anything_else_unchanged(value):
    assert _german_day(value) == value


@pytest.mark.parametrize('value', [None, ''])
def test_german_day_gives_empty_for_nothing(value):
    assert _german_day(value) == ''


# ── 9. Anlegen über HTTP ─────────────────────────────────────────────────────
def test_posting_saves_the_trip_and_redirects_with_saved(server_port, site):
    resp = save(server_port, site, start_point='Startort', destination='Zielort', reason='Besuch', vehicle=CAR, distance_km=30)
    assert resp.status == 303 and resp.headers['Location'] == f'/m/trip?person={site.a}&saved=1'
    assert rows(site.db) == [(site.a, DAY, '', '', '', 'Startort', 'Zielort', CAR, 'Besuch', 30, None, None, None)]


def test_an_empty_start_stays_empty_and_there_are_no_times_and_no_document(server_port, site):
    assert save(server_port, site).status == 303
    (row,) = rows(site.db)
    assert row[5] == '' and row[2] == '' and row[3] == '' and row[4] == '' and row[12] is None


def test_the_saved_trip_shows_on_the_page_afterwards(server_port, site):
    save(server_port, site, destination='Zielort', distance_km=12)
    text = get(server_port, f'/m/trip?person={site.a}&saved=1', site.headers).text
    assert 'Gespeichert.' in text
    assert listed(text)[0][0].endswith(' → Zielort') and listed(text)[0][1] == '12 km'


# ── 10. Strecke ──────────────────────────────────────────────────────────────
def test_both_odometer_values_give_the_difference_even_if_the_distance_says_otherwise(server_port, site):
    assert save(server_port, site, start_km=1000, end_km=1042, distance_km=7).status == 303
    assert rows(site.db, 'DistanceKm, StartKm, EndKm') == [(42, 1000, 1042)]


def test_only_a_distance_is_taken_over(server_port, site):
    save(server_port, site, distance_km=25)
    assert rows(site.db, 'DistanceKm, StartKm, EndKm') == [(25, None, None)]


def test_nothing_of_it_leaves_the_distance_empty(server_port, site):
    save(server_port, site)
    assert rows(site.db, 'DistanceKm, StartKm, EndKm') == [(None, None, None)]


# ── 11. Ablehnungen ──────────────────────────────────────────────────────────
REFUSALS = [
    pytest.param({'destination': ''}, id='no-destination'),
    pytest.param({'start_date': ''}, id='no-date'),
    pytest.param({'start_date': '2026-02-30'}, id='invalid-date'),
    pytest.param({'start_km': 2000, 'end_km': 1999}, id='end-below-start'),
    pytest.param({'distance_km': '12,5'}, id='distance-decimal'),
    pytest.param({'distance_km': '-3'}, id='distance-negative'),
    pytest.param({'distance_km': 'abc'}, id='distance-text'),
    pytest.param({'start_km': '12,5'}, id='start-km-decimal'),
    pytest.param({'end_km': 'abc'}, id='end-km-text'),
    pytest.param({'destination': 'x' * 501}, id='destination-too-long'),
    pytest.param({'reason': 'x' * 501}, id='reason-too-long'),
    pytest.param({'vehicle': 'x' * 501}, id='vehicle-too-long'),
    pytest.param({'start_point': 'x' * 501}, id='start-too-long'),
]


@pytest.mark.parametrize('over', REFUSALS)
def test_a_refusal_gives_the_fixed_sentence_and_stores_nothing(server_port, site, over):
    resp = save(server_port, site, **over)
    expected = refusal(**over)
    assert resp.status == 303
    assert resp.headers['Location'].startswith(f'/m/trip?person={site.a}&error=')
    assert error_of(resp.headers['Location']) == expected
    assert 'saved' not in query_of(resp.headers['Location'])
    assert rows(site.db) == []


def test_a_text_of_exactly_500_characters_is_fine(server_port, site):
    assert save(server_port, site, destination='x' * 500).headers['Location'].endswith('saved=1')
    assert len(rows(site.db)) == 1


def test_the_refusal_shows_on_the_page_as_a_message(server_port, site):
    resp = save(server_port, site, destination='')
    text = get(server_port, resp.headers['Location'], site.headers).text
    assert f"<p class='mError' role='alert'>{html_lib.escape(error_of(resp.headers['Location']), quote=True)}</p>" in text


# ── 12. Fahrer ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize('wanted', ['', '0', 'abc'])
def test_a_missing_or_invalid_driver_goes_back_without_a_person(server_port, site, wanted):
    resp = save(server_port, site, person_id=wanted)
    assert resp.status == 303 and resp.headers['Location'].startswith('/m/trip?error=')
    assert 'person=' not in resp.headers['Location'] and rows(site.db) == []
    assert error_of(resp.headers['Location']) == refusal(person_id=wanted)


def test_a_driver_that_does_not_exist_gives_the_not_saved_sentence(server_port, site):
    resp = save(server_port, site, person_id=999999)
    assert resp.status == 303 and error_of(resp.headers['Location']) == handlers._TRIP_NOT_SAVED
    assert resp.headers['Location'].startswith('/m/trip?person=999999&error=')
    assert rows(site.db) == []


# ── 13. Das Ziel ist fest ────────────────────────────────────────────────────
@pytest.mark.parametrize('over', [
    {},
    {'destination': ''},
    {'start_date': 'kaputt'},
    {'next': 'http://fremd.example/', 'redirect': '//fremd.example', 'from': '/trips', 'to': 'https://fremd.example/x'},
    {'person_id': '0', 'next': '/trips', 'redirect': 'http://fremd.example/'},
    {'person_id': '999999', 'from': '2026-01-01', 'to': '2026-12-31'},
])
def test_the_redirect_always_goes_to_the_mobile_page(server_port, site, over):
    resp = save(server_port, site, **over)
    location = resp.headers['Location']
    assert resp.status == 303 and location.startswith('/m/trip?')
    assert 'fremd' not in location and not location.startswith('/trips') and 'from=' not in location and 'to=' not in location


# ── 14. Bleibt locker ────────────────────────────────────────────────────────
@pytest.mark.parametrize('second_start', [1200, 1050, 1100, 900])
def test_a_second_trip_that_does_not_join_the_first_is_saved_without_a_message(server_port, site, second_start):
    assert save(server_port, site, vehicle=CAR, start_km=1000, end_km=1100).headers['Location'].endswith('saved=1')
    resp = save(server_port, site, vehicle=CAR, start_km=second_start, end_km=second_start + 10, destination='Zweitort')
    assert resp.status == 303 and resp.headers['Location'] == f'/m/trip?person={site.a}&saved=1'
    assert 'error' not in query_of(resp.headers['Location'])
    assert len(rows(site.db)) == 2


# ── 15. Doppelt abgeschickt ──────────────────────────────────────────────────
def test_the_same_trip_sent_twice_is_stored_twice(server_port, site):
    first = save(server_port, site, destination='Zielort', vehicle=CAR, distance_km=10)
    second = save(server_port, site, destination='Zielort', vehicle=CAR, distance_km=10)
    assert first.headers['Location'] == second.headers['Location'] == f'/m/trip?person={site.a}&saved=1'
    stored = rows(site.db)
    assert len(stored) == 2 and stored[0] == stored[1]


# ── 16. Token, Sitzung, GET ──────────────────────────────────────────────────
def test_without_a_token_the_post_is_forbidden_and_stores_nothing(server_port, site):
    assert save(server_port, site, csrf=False).status == 403
    assert rows(site.db) == []


def test_without_a_session_the_post_is_turned_away_and_stores_nothing(server_port, site):
    resp = post(server_port, TRIP_ADD, headers={'Origin': own_origin(server_port)}, form=form_of(site), csrf=site.csrf)
    assert resp.status == 303 and resp.headers['Location'] == '/login?m=1'
    assert rows(site.db) == []


def test_a_get_on_the_action_gives_no_page_and_no_trip(server_port, site):
    resp = get(server_port, TRIP_ADD, site.headers)
    assert resp.status == 404
    assert rows(site.db) == []


# ── 17. Ein Kern ─────────────────────────────────────────────────────────────
def test_the_mobile_action_stores_the_same_values_as_the_desktop_action(server_port, site):
    other = person(site.db, 'Hans', 'Beispiel')
    over = dict(start_point='Startort', destination='Zielort', reason='Besuch', vehicle=CAR, start_km=500, end_km=540, distance_km=1)
    headers = {**site.headers, 'Origin': own_origin(server_port)}
    assert save(server_port, site, **over).status == 303
    desktop = {**form_of(site, **over), 'person_id': str(other), 'from': '2026-06-01', 'to': '2026-06-30'}
    assert post(server_port, '/trips/add', headers=headers, form=desktop, csrf=site.csrf).status == 303
    mobile_row, desktop_row = rows(site.db, TRIP_COLUMNS.replace('DriverID, ', ''))
    assert mobile_row == desktop_row
    assert mobile_row[8] == 40


def test_the_desktop_action_still_leads_to_the_desktop_page_also_with_an_error(world):
    ok = {'person_id': [str(world.a)], 'start_date': [DAY], 'destination': ['Zielort'], 'from': ['2026-06-01'], 'to': ['2026-06-30']}
    status, location = handlers.handle_add_trip(world.db, ok)
    assert status == 303 and location.startswith('/trips?') and 'error=' not in location and len(rows(world.db)) == 1
    bad = {**ok, 'destination': ['']}
    status, location = handlers.handle_add_trip(world.db, bad)
    assert status == 303 and location.startswith('/trips?') and 'error=' in location and len(rows(world.db)) == 1
    assert '/m/trip' not in location


def test_the_mobile_handler_gives_the_same_refusals_as_the_core(world):
    bad = {'person_id': [str(world.a)], 'start_date': [DAY], 'destination': ['']}
    status, location = handlers.handle_mobile_add_trip(world.db, bad)
    assert status == 303 and error_of(location) == handlers._trip_fields(bad)[1]


# ── 18. Zugang ───────────────────────────────────────────────────────────────
def test_without_a_session_the_page_leads_to_the_mobile_login(server_port):
    installation.set_up(auto_login=False)
    bank_account(installation.open_db(installation.ADMIN), 'Giro-Eins', 1800)
    resp = get(server_port, TRIP)
    assert resp.status == 303 and resp.headers['Location'] == '/login?m=1'


def test_a_fresh_installation_leads_to_the_setup(server_port):
    installation.set_up(auto_login=False)
    token = auth.create_session(installation.ADMIN)
    installation.open_db(installation.ADMIN)
    resp = get(server_port, TRIP, cookie(token))
    assert resp.status == 303 and resp.headers['Location'] == '/setup'


def test_with_the_automatic_login_the_page_is_there(server_port, auto_login):
    bank_account(auto_login.db, 'Giro-Eins', 1800)
    person(auto_login.db)
    resp = get(server_port, TRIP)
    assert resp.status == 200 and '<h1>Fahrt</h1>' in resp.text
    assert hidden(resp.text, 'csrf') == auto_login.csrf


def test_in_the_demo_mode_the_page_is_there_with_the_banner_and_the_form(server_port, demo_site):
    resp = get(server_port, TRIP)
    assert resp.status == 200
    assert f"<div class='mBanner'>{pages_mobile._esc(demo.BANNER_TEXT)}</div>" in resp.text
    assert "<form method='POST' action='/m/trip/add'" in resp.text


# ── 19. Knopfleiste ──────────────────────────────────────────────────────────
NAV = (('/m', 'Kennzahlen'), ('/m/receipt', 'Beleg'), ('/m/worktime', 'Arbeitszeit'), ('/m/trip', 'Fahrt'))


@pytest.mark.parametrize('path', ['/m', '/m/receipt', '/m/worktime', '/m/trip'])
def test_the_button_bar_shows_all_four_links(server_port, site, path):
    resp = get(server_port, path, site.headers)
    assert resp.status == 200
    for href, label in NAV:
        assert f"<a class='mButton mPrimary' href='{href}'>{label}</a>" in resp.text
    assert pages_mobile.NAV == NAV


def test_the_mobile_login_page_shows_no_button_bar(server_port):
    installation.set_up(auto_login=False)
    bank_account(installation.open_db(installation.ADMIN), 'Giro-Eins', 1800)
    resp = get(server_port, '/login?m=1')
    assert resp.status == 200
    assert "class='mButton mPrimary' href=" not in resp.text and "href='/m/trip'" not in resp.text
