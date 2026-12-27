# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Fahrtenseite beim Eintragen: Was die App selbst einsetzt (End-Datum, Kilometer der Strecke), folgt der Berichtigung – was der Nutzer eingetragen hat, bleibt.

Dazu das Fahrtenbuch einer Datenbank, in der Tachostände und Beleg hinter dem Zeitstempel stehen, die Eingaben nach einer Ablehnung und die Meldung, wenn die
gespeicherte Fahrt nicht in der Liste steht. Die Abläufe laufen mit den echten Skripten der Seite gegen den echten Server (``tests/page_js.py``). Alle Namen,
Orte und Kennzeichen sind erfunden.
"""
import contextlib
import json
import os
import re
import sqlite3
import urllib.parse

import pytest

from db import _CoreMixin
from server import handlers
from server.pages_trips import PageTrips
from tests import http_client
from tests.dom_helpers import Dom
from tests.page_js import NO_NODE, use_page

MAY = {'from': '2026-05-01', 'to': '2026-05-31'}
COLUMNS = ['ID', 'DriverID', 'StartDate', 'StartTime', 'EndDate', 'EndTime', 'StartPoint', 'Destination', 'Vehicle', 'Reason', 'DistanceKm', 'StartKm', 'EndKm',
           'DocumentID', 'CreatedAt']


def add_person(db, name='Erika Probe', contact_type='own'):
    first, last = name.split()
    return db.insert_contact(contact_type=contact_type, entity_type='person', display_name=name, first_name=first, last_name=last,
                             **({} if contact_type == 'own' else {'type_keys': [contact_type]}))


def add_receipt(db):
    db.insert_receipt('B-1', '2026-05-04', 'tanken.pdf', '', '')
    return db.fetch_receipts()[-1][0]


@pytest.fixture
def site(server_port, auto_login, tmp_path):
    class Site:
        port, csrf, db = server_port, auto_login.csrf, auto_login.db
        driver = add_person(auto_login.db)

        def path(self, person=None, **period):
            return '/trips?' + urllib.parse.urlencode({'person': person or self.driver, **MAY, **period})

        def use(self, program, path=None):
            return use_page(tmp_path, self.port, path or self.path(), program)

        def trips(self):
            return self.db.fetch_trips(self.driver)

    return Site()


# ── Tachostände und Beleg hinter dem Zeitstempel ─────────────────────────────

@pytest.fixture
def old_columns(site):
    """Die Tabelle ``Trips``, wie sie eine Datenbank aus Stand 1 nach der Umstellung hat: Tacho Start, Tacho Ende und Beleg sind angehängt, stehen also hinter
    ``CreatedAt``."""
    path = os.path.abspath(site.db.db_name)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute('DROP TABLE Trips')
        conn.execute('CREATE TABLE Trips (ID INTEGER PRIMARY KEY AUTOINCREMENT, DriverID INTEGER NOT NULL, StartDate DATE NOT NULL, StartTime TEXT, EndDate DATE, EndTime TEXT, '
                     'StartPoint TEXT, Destination TEXT NOT NULL, Vehicle TEXT, Reason TEXT, DistanceKm INTEGER, CreatedAt DATETIME DEFAULT CURRENT_TIMESTAMP, '
                     'FOREIGN KEY (DriverID) REFERENCES Contacts(ID) ON DELETE CASCADE)')
        conn.execute('PRAGMA user_version = 1')
        conn.commit()
    _CoreMixin._initialized_dbs.discard(path)
    http_client.get(site.port, site.path())                              # der erste Zugriff stellt die Datenbank um
    with contextlib.closing(sqlite3.connect(path)) as conn:
        names = [row[1] for row in conn.execute('PRAGMA table_info(Trips)')]
    assert sorted(names) == sorted(COLUMNS) and names.index('CreatedAt') < names.index('StartKm')
    return site


def test_every_reader_of_a_trip_names_its_columns(old_columns):
    db = old_columns.db
    receipt = add_receipt(db)
    trip = db.insert_trip(old_columns.driver, '2026-05-04', destination='Berlin', vehicle='XX-MU 100', distance_km=50, start_km=1000, end_km=1050, document_id=receipt)
    for row in (db.fetch_trips(old_columns.driver)[0], db.get_trip_by_id(trip), db.get_last_trip(old_columns.driver)):
        assert tuple(row)[:14] == (trip, old_columns.driver, '2026-05-04', '', '', '', '', 'Berlin', 'XX-MU 100', '', 50, 1000, 1050, receipt)
        assert str(row[14]).startswith('20') and len(row) == len(COLUMNS)                 # der Zeitstempel steht zuletzt


@NO_NODE
def test_changing_the_reason_of_such_a_trip_keeps_odometer_and_receipt(old_columns):
    db = old_columns.db
    receipt = add_receipt(db)
    trip = db.insert_trip(old_columns.driver, '2026-05-04', destination='Berlin', distance_km=50, start_km=1000, end_km=1050, document_id=receipt)

    out = old_columns.use("trEditFromRow(document.querySelector('tr[data-id] a')); set('trReason', 'Besprechung'); await submit('trForm');")

    assert out['posts'][0][0] == '/trips/update'
    assert tuple(db.get_trip_by_id(trip))[9:14] == ('Besprechung', 50, 1000, 1050, receipt)


# ── Das End-Datum folgt dem Start ────────────────────────────────────────────

ENTER = "set('trDestination', 'Berlin'); await submit('trForm');"


@NO_NODE
@pytest.mark.parametrize('program, dates', [
    # der Start berichtigt: Es bleibt eine Fahrt an einem Tag
    ("set('trStartDate', '2026-05-05'); set('trStartDate', '2026-05-04');", ('2026-05-04', '2026-05-04')),
    # getippt: Der Browser meldet jedes Jahr, das unterwegs dasteht
    ("set('trStartDate', '0002-05-05', '0020-05-05', '0202-05-05', '2026-05-05');", ('2026-05-05', '2026-05-05')),
    # beim Berichtigen ist das Feld einen Augenblick leer
    ("set('trStartDate', '2026-05-05'); set('trStartDate', '', '2026-05-04');", ('2026-05-04', '2026-05-04')),
    # das Ende selbst gewählt: Es bleibt
    ("set('trStartDate', '2026-05-05'); set('trEndDate', '2026-05-06'); set('trStartDate', '2026-05-04');", ('2026-05-04', '2026-05-06')),
    ("set('trEndDate', '2026-05-06'); set('trStartDate', '2026-05-04');", ('2026-05-04', '2026-05-06')),
    # das Ende selbst auf den Starttag gelegt oder geleert: wieder derselbe Tag
    ("set('trStartDate', '2026-05-05'); set('trEndDate', '2026-05-06'); set('trEndDate', '2026-05-05'); set('trStartDate', '2026-05-04');", ('2026-05-04', '2026-05-04')),
    ("set('trStartDate', '2026-05-05'); set('trEndDate', '2026-05-06'); set('trEndDate', ''); set('trStartDate', '2026-05-04');", ('2026-05-04', '2026-05-04')),
], ids=['berichtigt', 'getippt', 'dazwischen-leer', 'Ende-gewählt', 'Ende-zuerst', 'Ende-zurück-auf-den-Start', 'Ende-geleert'])
def test_the_end_follows_the_start_until_the_user_chooses_it(site, program, dates):
    site.use(program + ENTER)
    assert [(row[2], row[4]) for row in site.trips()] == [dates]


@NO_NODE
def test_a_chosen_end_belongs_to_its_trip_only(site):
    """Abgebrochen und neu begonnen: Das Ende folgt wieder. Ein geleerter Start nimmt das Ende nicht mit."""
    out = site.use("""
        set('trStartDate', '2026-05-05'); set('trEndDate', '2026-05-09'); trCancel();
        set('trStartDate', '2026-05-06'); out.followed = $('trEndDate').value; set('trStartDate', ''); out.cleared = $('trEndDate').value;
    """)
    assert (out['followed'], out['cleared']) == ('2026-05-06', '2026-05-06')


@NO_NODE
@pytest.mark.parametrize('stored, dates', [
    (('2026-05-05', '2026-05-05'), ('2026-05-04', '2026-05-04')),        # eine Fahrt an einem Tag bleibt eine
    (('2026-05-05', ''), ('2026-05-04', '2026-05-04')),                  # ein leeres Ende heißt: derselbe Tag
    (('2026-05-05', '2026-05-07'), ('2026-05-04', '2026-05-07')),        # über mehrere Tage: Das Ende steht in den Büchern und bleibt
], ids=['ein-Tag', 'ohne-Ende', 'mehrere-Tage'])
def test_correcting_the_start_of_a_stored_trip(site, stored, dates):
    site.db.insert_trip(site.driver, stored[0], end_date=stored[1], destination='Berlin')

    site.use("trEditFromRow(document.querySelector('tr[data-id] a')); set('trStartDate', '2026-05-04'); await submit('trForm');")

    assert [(row[2], row[4]) for row in site.trips()] == [dates]


@NO_NODE
def test_a_stored_trip_without_an_end_stays_so_when_only_the_reason_changes(site):
    site.db.insert_trip(site.driver, '2026-05-05', destination='Berlin')

    site.use("trEditFromRow(document.querySelector('tr[data-id] a')); set('trReason', 'Besprechung'); await submit('trForm');")

    assert [(row[2], row[4], row[9]) for row in site.trips()] == [('2026-05-05', '', 'Besprechung')]


@NO_NODE
@pytest.mark.parametrize('stored, dates', [
    (('2026-05-05', '2026-05-05'), ('2026-05-20', '2026-05-20')),
    (('2026-05-05', '2026-05-07'), ('2026-05-20', '2026-05-22')),        # so viele Tage wie die Vorlage
    (('2026-05-05', ''), ('2026-05-20', '2026-05-20')),
], ids=['ein-Tag', 'mehrere-Tage', 'ohne-Ende'])
def test_a_copy_keeps_its_length_when_its_start_is_corrected(site, stored, dates):
    """Die Kopie beginnt heute; wer den Start auf den wirklichen Tag setzt, verlängert die Fahrt nicht."""
    first = site.db.insert_trip(site.driver, stored[0], end_date=stored[1], destination='Berlin')

    site.use("trEditFromRow(document.querySelector('tr[data-id] a')); trCopyAsNew(); set('trStartDate', '0002-05-20', '2026-05-20'); await submit('trForm');")

    assert [(row[2], row[4]) for row in site.trips() if row[0] != first] == [dates]


# ── Kilometer gehören zur Strecke ────────────────────────────────────────────

@pytest.fixture
def routes(site):
    site.db.insert_trip(site.driver, '2026-04-01', destination='Berlin', distance_km=290)
    site.db.insert_trip(site.driver, '2026-04-02', destination='Potsdam', distance_km=310)
    return site


def distances(site):
    return [(row[7], row[10]) for row in site.trips() if row[2] >= '2026-05-01']


@NO_NODE
@pytest.mark.parametrize('program, stored', [
    ("set('trDestination', 'Berlin');", ('Berlin', 290)),
    ("set('trDestination', 'Berlin'); set('trDestination', 'Potsdam');", ('Potsdam', 310)),
    ("set('trDestination', 'Berlin'); set('trDestination', 'Bernau');", ('Bernau', None)),                    # keine bekannte Strecke: nicht die Kilometer der alten
    ("set('trDestination', 'Berlin'); set('trStartPoint', 'Musterstadt');", ('Berlin', None)),                # ein anderer Start ist eine andere Strecke
    ("set('trDestination', 'Berlin'); set('trDestination', ''); set('trDestination', 'Bernau');", ('Bernau', None)),
    ("set('trDestination', 'Berlin'); set('trDestination', 'Bernau'); set('trDestination', 'Berlin');", ('Berlin', 290)),
    # selbst eingetragen: bleibt, auch wenn es dieselbe Zahl ist
    ("set('trDistance', '295'); set('trDestination', 'Berlin'); set('trDestination', 'Bernau');", ('Bernau', 295)),
    ("set('trDestination', 'Berlin'); set('trDistance', '295'); set('trDestination', 'Bernau');", ('Bernau', 295)),
    ("set('trDestination', 'Berlin'); set('trDistance', '290'); set('trDestination', 'Bernau');", ('Bernau', 290)),
    # die Tachostände gehen vor
    ("set('trDestination', 'Berlin'); set('trStartKm', '100'); set('trEndKm', '150'); set('trDestination', 'Bernau');", ('Bernau', 50)),
], ids=['bekannt', 'andere-bekannte', 'unbekannte', 'anderer-Start', 'Ziel-geleert', 'hin-und-zurück', 'vorher-eingetragen', 'danach-eingetragen', 'gleiche-Zahl', 'Tacho'])
def test_the_known_distance_goes_with_the_route_and_an_entered_one_stays(routes, program, stored):
    routes.use("set('trStartDate', '2026-05-06');" + program + "await submit('trForm');")
    assert distances(routes) == [stored]


@NO_NODE
def test_without_a_destination_there_is_no_known_distance(routes):
    out = routes.use("set('trDestination', 'Berlin'); out.known = $('trDistance').value; set('trDestination', ' '); out.none = $('trDistance').value;")
    assert (out['known'], out['none']) == ('290', '')


@NO_NODE
@pytest.mark.parametrize('destination, stored', [('Potsdam', 310), ('Bernau', None), ('Berlin', 295)])
def test_the_kilometres_of_a_copy_belong_to_its_route(routes, destination, stored):
    """Eine Kopie bringt die Kilometer ihrer Vorlage mit – für ein anderes Ziel gelten sie nicht."""
    routes.db.insert_trip(routes.driver, '2026-05-05', destination='Berlin', distance_km=295)

    routes.use("trEditFromRow(document.querySelector('tr[data-id] a')); trCopyAsNew(); set('trStartDate', '2026-05-06');"
               f"set('trDestination', '{destination}'); await submit('trForm');")

    assert distances(routes)[1:] == [(destination, stored)]


@NO_NODE
def test_the_kilometres_of_a_stored_trip_stay_when_its_destination_is_corrected(routes):
    routes.db.insert_trip(routes.driver, '2026-05-05', destination='Berlim', distance_km=295)

    routes.use("trEditFromRow(document.querySelector('tr[data-id] a')); set('trDestination', 'Berlin'); await submit('trForm');")

    assert distances(routes) == [('Berlin', 295)]


# ── Nach dem Speichern ───────────────────────────────────────────────────────

@NO_NODE
def test_a_saved_trip_leads_back_to_the_list(site):
    out = site.use("set('trStartDate', '2026-05-06'); set('trDestination', 'Berlin'); await submit('trForm');")
    assert out['went'] == [site.path()] and 'left' not in out and len(site.trips()) == 1


@NO_NODE
def test_a_refused_trip_keeps_what_was_entered(site):
    """Die Fahrt ist inzwischen gelöscht (in einem anderen Fenster): Die Meldung steht da, die Eingaben auch."""
    trip = site.db.insert_trip(site.driver, '2026-05-05', destination='Berlin')

    out = site.use(f"""
        trEditFromRow(document.querySelector('tr[data-id] a')); set('trReason', 'Lange Begründung');
        await fetch('/trips/delete?id={trip}&person={site.driver}&from=2026-05-01&to=2026-05-31', {{method: 'POST'}});
        await submit('trForm');
        out.message = message(); out.form = fields('trForm');
    """)

    assert out['message'] == handlers._TRIP_GONE and out['went'] == [] and 'left' not in out
    assert out['form']['reason'] == 'Lange Begründung' and out['form']['id'] == str(trip)


@NO_NODE
def test_a_second_click_while_saving_sends_nothing(site):
    """Eine Fahrt hält nichts auf, wenn sie zweimal kommt (kein Abgleich mit der Vorfahrt) – darum schickt die Seite sie nur einmal."""
    out = site.use("set('trStartDate', '2026-05-06'); set('trDestination', 'Berlin'); submit('trForm'); await submit('trForm');")
    assert len(out['posts']) == 1 and len(site.trips()) == 1


@NO_NODE
def test_a_page_brought_back_by_the_browser_asks_before_it_adds_another_trip(site):
    """„Zurück“ nach dem Speichern: Die Seite kommt so wieder, wie sie verlassen wurde. Der Server erkennt ihre Maske; ob aus ihr noch eine Fahrt wird, sagt der Nutzer."""
    out = site.use("""
        set('trStartDate', '2026-05-06'); set('trDestination', 'Berlin'); await submit('trForm');
        await submit('trForm'); out.before = out.posts.length;
        fireWindow('pageshow'); set('trStartDate', '2026-05-07'); await submit('trForm'); out.asked = asked(); out.left = out.went.length;
        agree(); await settled();
    """)
    assert out['before'] == 1 and out['asked'].endswith('Noch einen Eintrag daraus anlegen?') and (out['left'], len(out['went'])) == (1, 2)
    assert [row[2] for row in site.trips()] == ['2026-05-06', '2026-05-07']


UNCLEAR = 'Der Server hat unerwartet geantwortet (Status {}) – die Eingaben stehen noch hier. Vor dem nächsten Versuch bitte prüfen, ob sie schon angekommen sind.'


@NO_NODE
@pytest.mark.parametrize('status, message', [
    (400, 'Der Server hat die Eingaben nicht angenommen (Status 400).'), (413, 'Der Server hat die Eingaben nicht angenommen (Status 413).'),
    # hier kann die Fahrt schon gespeichert sein (etwa hinter einem Proxy, der nicht länger wartet): „nicht angenommen“ wäre falsch
    (500, UNCLEAR.format(500)), (504, UNCLEAR.format(504)), (200, UNCLEAR.format(200)),
])
def test_an_unexpected_answer_keeps_the_page_and_names_its_status(site, status, message):
    """Nur eine Weiterleitung ohne Meldung heißt „gespeichert“."""
    out = site.use(f"""
        set('trStartDate', '2026-05-06'); set('trDestination', 'Berlin');
        fetch = () => Promise.resolve(Object.defineProperty(new Response('Text', {{status: {status}}}), 'url', {{value: scenario.base + '/trips/add'}}));
        await submit('trForm'); out.message = message(); out.form = fields('trForm');
    """)
    assert out['message'] == message and out['went'] == [] and out['form']['destination'] == 'Berlin'


@NO_NODE
def test_an_error_nobody_can_read_never_says_that_nothing_was_saved(site):
    out = site.use("""
        set('trStartDate', '2026-05-06'); set('trDestination', 'Berlin');
        fetch = () => Promise.reject(new TypeError('technisch')); await submit('trForm'); out.first = message();
        fetch = () => Promise.resolve({url: 'kaputt'}); await submit('trForm'); out.second = message(); out.form = fields('trForm');
    """)
    assert out['first'] == out['second'] == ('Das Speichern ließ sich nicht abschließen – die Eingaben stehen noch hier. '
                                             'Vor dem nächsten Versuch bitte prüfen, ob sie schon angekommen sind.')
    assert out['form']['destination'] == 'Berlin' and out['went'] == []


@NO_NODE
def test_when_only_the_list_fails_after_saving_the_browser_shows_that(site):
    """Der Server hat gespeichert und weitergeleitet, erst die Liste scheitert: „nicht angenommen“ wäre falsch, und ein zweiter Versuch legte die Fahrt doppelt an."""
    out = site.use("""
        set('trStartDate', '2026-05-06'); set('trDestination', 'Berlin');
        const answer = Object.defineProperties(new Response('Fehler', {status: 500}), {url: {value: scenario.base + '/trips?person=1'}, redirected: {value: true}});
        fetch = () => Promise.resolve(answer);
        await submit('trForm'); out.message = message();
    """)
    assert out['went'] == ['/trips?person=1'] and out['message'] == ''


@pytest.mark.parametrize('day, hint', [                                      # die Grenzen des Zeitraums gehören dazu
    ('2026-05-01', None), ('2026-05-31', None),
    ('2026-06-04', 'Gespeichert für den 04.06.2026. Der Tag liegt außerhalb des angezeigten Zeitraums.'),
    ('2062-05-04', 'Gespeichert für den 04.05.2062. Der Tag liegt außerhalb des angezeigten Zeitraums.'),
], ids=['erster-Tag', 'letzter-Tag', 'danach', 'vertipptes-Jahr'])
def test_a_trip_saved_outside_the_shown_period_says_so(site, day, hint):
    form = {'person_id': str(site.driver), **MAY, 'start_date': day, 'destination': 'Berlin'}
    added = http_client.post(site.port, '/trips/add', form=form, csrf=site.csrf)
    trip = site.trips()[0][0]
    changed = http_client.post(site.port, '/trips/update', form={**form, 'id': str(trip), 'reason': 'neu'}, csrf=site.csrf)
    for answer in (added, changed):
        assert answer.status == 303
        page = http_client.get(site.port, answer.headers['Location']).text
        assert shown_hint(page) == hint


def shown_hint(page):
    """Der Hinweis, den die Seite nach dem Laden zeigt (``appMsg`` mit fester Art und Dauer), oder ``None``."""
    found = re.search(r'function\(\)\{appMsg\((".*?"),"info",true\);\}', page)
    return json.loads(found.group(1)) if found else None


@pytest.mark.parametrize('value', ['', 'morgen', '2026-13-40', '<script>alert(1)</script>', '2026-05-04', '2026-05-01', '2026-05-31'],
                         ids=['leer', 'Text', 'kein-Tag', 'Skript', 'im-Zeitraum', 'erster-Tag', 'letzter-Tag'])
def test_the_hint_shows_nothing_for_a_day_it_cannot_read_or_that_is_in_the_period(site, value):
    page = http_client.get(site.port, site.path() + '&saved=' + urllib.parse.quote(value, safe='')).text
    assert shown_hint(page) is None and 'alert(1)' not in page


# ── Fahrer ───────────────────────────────────────────────────────────────────

def test_without_a_person_the_page_says_what_is_missing(server_port, auto_login):
    page = http_client.get(server_port, '/trips').text
    assert 'Es gibt noch keine Person als Fahrer. Bitte unter Stammdaten anlegen.' in page
    assert Dom(page).one('input', name='person_id')['value'] == ''


def test_with_a_person_there_is_no_such_note(site):
    assert 'noch keine Person' not in http_client.get(site.port, site.path()).text


def test_a_former_employee_with_trips_stays_reachable_and_is_never_the_first_choice(site):
    """Wer keine wählbare Person mehr ist, aber Fahrten hat, steht hinter den anderen in der Auswahl – ohne Fahrten nicht."""
    db = site.db
    former = add_person(db, 'Anton Ehemals', 'freelancer')
    other = add_person(db, 'Berta Extern', 'freelancer')
    db.insert_trip(former, '2026-05-04', destination='Berlin')

    page = PageTrips(db, person_id=former, date_from=MAY['from'], date_to=MAY['to'])
    assert page.count('data-id=') == 1 and f'<option value="{former}" selected>Anton Ehemals</option>' in page
    assert f'<option value="{other}"' not in page
    assert f'<option value="{site.driver}" selected>' in PageTrips(db, date_from=MAY['from'], date_to=MAY['to'])
