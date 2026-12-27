# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die beiden Formulare am Handy (Arbeitszeit, Fahrt) mit ihren Skripten: Urlaub, Krank und Feiertag übernehmen von der letzten Arbeit nichts, und nach einer
Ablehnung stehen die Eingaben noch da.

Die Abläufe laufen mit den echten Skripten der Seite gegen den echten Server (``tests/page_js.py``). Alle Namen und Orte sind erfunden.
"""
from types import SimpleNamespace

import pytest

import auth
from server import handlers
from tests import installation
from tests.page_js import NO_NODE, use_page

DAY = '2026-08-05'
SAVE = "await submit(document.querySelector('form[data-once]'));"
DAY_SET = f"set(named('date'), '{DAY}');"

pytestmark = NO_NODE


@pytest.fixture
def site(server_port, tmp_path):
    """Angemeldet mit Passwort; der letzte Arbeitstag war beim Kunden Anton."""
    installation.set_up(auto_login=False)
    db = installation.open_db(installation.ADMIN)
    token = auth.create_session(installation.ADMIN)
    person = db.insert_contact(contact_type='own', entity_type='person', display_name='Erika Probe', first_name='Erika', last_name='Probe', city='Musterstadt')
    anton, berta = (db.insert_contact(contact_type='customer', entity_type='company', company_name=name, city=city, type_keys=['customer'])
                    for name, city in (('Kunde Anton', 'Altstadt'), ('Kunde Berta', 'Neustadt')))
    db.insert_worktime(person, '2026-08-04', customer_id=anton, start_time='08:00', end_time='16:00', pause_minutes=30, location_mode='other', location_city='Baustelle Nord')
    return SimpleNamespace(
        db=db, token=token, person=person, anton=anton, berta=berta,
        use=lambda program, path='/m/worktime', **kwargs: use_page(tmp_path, server_port, path, program, headers={'Cookie': f'session={token}'}, **kwargs),
        rows=lambda: [(r[3], r[4], r[5], r[6], r[7], r[8], r[9]) for r in db.fetch_worktimes(person, DAY, DAY)])


def test_work_is_saved_with_everything_the_form_shows(site):
    out = site.use(DAY_SET + SAVE)
    assert site.rows() == [('work', site.anton, '08:00', '16:00', 30, 'other', 'Baustelle Nord')]
    assert out['went'] == [f'/m/worktime?person={site.person}&saved=1'] and 'native' not in out


@pytest.mark.parametrize('kind', ['vacation', 'sick', 'holiday'])
def test_an_absence_takes_nothing_over_from_the_last_work(site, kind):
    out = site.use(DAY_SET + f"set(named('kind'), '{kind}'); out.place = $('mPlace').hidden;" + SAVE)
    assert site.rows() == [(kind, None, '', '', 0, 'customer', '')] and out['place'] is True


@pytest.mark.parametrize('program', ["set(named('kind'), 'vacation'); set(named('customer_id'), '{berta}');", "set(named('customer_id'), '{berta}'); set(named('kind'), 'vacation');"],
                         ids=['nach-der-Art', 'vor-der-Art'])
def test_a_customer_the_user_chose_stays_with_an_absence(site, program):
    site.use(DAY_SET + program.format(berta=site.berta) + SAVE)
    assert [row[:2] for row in site.rows()] == [('vacation', site.berta)]


def test_back_to_work_everything_is_there_again(site):
    out = site.use(DAY_SET + "set(named('kind'), 'vacation'); set(named('kind'), 'sick'); set(named('kind'), 'work'); out.place = $('mPlace').hidden;" + SAVE)
    assert site.rows() == [('work', site.anton, '08:00', '16:00', 30, 'other', 'Baustelle Nord')] and out['place'] is False


def test_a_form_the_browser_brings_back_stays_as_it_was_and_locks_its_fields(site):
    """„Zurück“ setzt die Felder wieder ein, ohne dass die Art noch einmal gewählt wird."""
    out = site.use(DAY_SET + f"named('kind').value = 'vacation'; named('customer_id').value = '{site.berta}'; fireWindow('pageshow'); out.form = fields(document.querySelector('form[data-once]'));")
    assert out['form']['customer_id'] == str(site.berta) and not {'start_time', 'end_time', 'pause_minutes', 'location_mode', 'location_city'} & set(out['form'])


@pytest.mark.parametrize('persisted', ['true', 'false'], ids=['aufgehoben', 'neu-geladen'])
@pytest.mark.parametrize('kind, customer, program, stored', [
    ('vacation', 'berta', "set(named('kind'), 'work'); set(named('kind'), 'vacation');", ('vacation', 'berta')),
    ('work', 'berta', "set(named('kind'), 'vacation');", ('vacation', 'berta')),
    ('work', 'anton', "set(named('kind'), 'vacation');", ('vacation', 'nobody')),                 # der vom letzten Eintrag, nicht gewählt
    ('vacation', 'nobody', "set(named('kind'), 'work');", ('work', 'anton')),                     # mit der Art weggefallen: Er kommt wieder
], ids=['Urlaub-bei-Berta', 'Arbeit-bei-Berta', 'Arbeit-bei-Anton', 'Urlaub-ohne-Kunden'])
def test_a_form_the_browser_brings_back_knows_which_customer_was_chosen(site, persisted, kind, customer, program, stored):
    site.nobody = None
    site.use(DAY_SET + f"named('kind').value = '{kind}'; named('customer_id').value = '{getattr(site, customer) or ''}'; fireWindow('pageshow', {persisted});" + program + SAVE)
    assert [row[:2] for row in site.rows()] == [(stored[0], getattr(site, stored[1]))]


# ── Arbeitsort ───────────────────────────────────────────────────────────────

NORTH = ('other', 'Baustelle Nord', 'Sonstiger: Baustelle Nord (wie beim letzten Eintrag)')


@pytest.mark.parametrize('program, customer, place', [
    ("", 'anton', NORTH),
    ("set(named('customer_id'), '{berta}');", 'berta', ('customer', 'Neustadt', 'Ort des Kunden')),
    ("set(named('customer_id'), '');", 'nobody', ('customer', '', 'Ort des Kunden')),
    ("set(named('customer_id'), '{berta}'); set(named('customer_id'), '{anton}');", 'anton', NORTH),
    ("set(named('customer_id'), '{berta}'); set(named('kind'), 'sick'); set(named('kind'), 'work');", 'berta', ('customer', 'Neustadt', 'Ort des Kunden')),
    ("named('customer_id').value = '{berta}'; fireWindow('pageshow');", 'berta', ('customer', 'Neustadt', 'Ort des Kunden')),
], ids=['Vorlage', 'anderer-Kunde', 'kein-Kunde', 'Kunde-hin-und-her', 'Art-hin-und-her', 'vom-Browser-eingesetzt'])
def test_a_free_place_belongs_to_the_customer_of_the_last_entry(site, program, customer, place):
    """Wie am PC – hier ließe er sich nicht einmal ändern."""
    out = site.use(DAY_SET + program.format(anton=site.anton, berta=site.berta) + "out.place = $('mPlace').textContent;" + SAVE)
    assert [(row[1], *row[5:]) for row in site.rows()] == [(getattr(site, customer, None), *place[:2])]
    assert out['place'] == f'Arbeitsort: {place[2]}. Ändern am PC.'


@pytest.mark.parametrize('mode, city, shown', [('own', 'Musterstadt', 'eigener Ort'), ('customer', 'Neustadt', 'Ort des Kunden')])
def test_the_other_places_come_along_for_every_customer(site, mode, city, shown):
    site.db.insert_worktime(site.person, '2026-08-04', customer_id=site.anton, start_time='17:00', end_time='18:00', location_mode=mode, location_city='Altstadt')
    out = site.use(DAY_SET + f"set(named('customer_id'), '{site.berta}'); out.place = $('mPlace').textContent;" + SAVE)
    assert [row[5:] for row in site.rows()] == [(mode, city)] and out['place'] == f'Arbeitsort: {shown} (wie beim letzten Eintrag). Ändern am PC.'


# ── Abgelehnt ────────────────────────────────────────────────────────────────

STATE = "out.form = fields(document.querySelector('form[data-once]')); out.note = document.querySelectorAll('.mError').map(node => node.textContent); out.locked = document.querySelector('button.mPrimary').disabled;"


def test_a_refused_entry_keeps_what_was_entered_and_can_be_corrected(site):
    out = site.use("""
        set(named('date'), '2026-08-04'); set(named('start_time'), '10:00'); set(named('note'), 'lange Notiz');
        for (let i = 0; i < 2; i++) await submit(document.querySelector('form[data-once]'));
    """ + STATE + DAY_SET + SAVE)
    assert out['note'] == [handlers._wt_overlap_text('2026-08-04')] and out['locked'] is False                # EINE Meldung, auch nach zwei Versuchen
    assert out['form']['note'] == 'lange Notiz' and out['form']['start_time'] == '10:00'
    assert len(out['went']) == 1 and [row[2] for row in site.rows()] == ['10:00']


def test_a_refused_trip_keeps_what_was_entered(site):
    out = site.use("set(named('destination'), 'Berlin'); set(named('reason'), 'Kundentermin'); set(named('start_km'), '200'); set(named('end_km'), '100');" + SAVE + STATE, '/m/trip')
    assert out['note'] == ['Tacho Ende liegt unter Tacho Start.'] and out['went'] == [] and site.db.fetch_trips(site.person) == []
    assert (out['form']['destination'], out['form']['reason'], out['form']['start_km']) == ('Berlin', 'Kundentermin', '200')


def test_the_note_of_the_last_save_goes_away_when_the_next_one_is_refused(site):
    out = site.use("set(named('date'), '2026-08-04');" + SAVE + "out.saved = document.querySelectorAll('.mOk').length;", '/m/worktime?saved=1')
    assert out['saved'] == 0


def test_a_second_tap_while_saving_sends_nothing(site):
    out = site.use("set(named('destination'), 'Berlin'); const form = document.querySelector('form[data-once]'); submit(form); await submit(form);", '/m/trip')
    assert len(out['posts']) == 1 and len(site.db.fetch_trips(site.person)) == 1


ASKED = 'Diese Maske ist schon gespeichert – es wurde nichts noch einmal angelegt. Noch einen Eintrag daraus anlegen?'


@pytest.mark.parametrize('confirm, sent, stored', [(True, 3, ['2026-08-04', '2026-08-05', '2026-08-06']), (False, 2, ['2026-08-04', '2026-08-05'])], ids=['ja', 'nein'])
def test_a_page_brought_back_by_the_browser_asks_before_it_adds_another_entry(site, confirm, sent, stored):
    """„Zurück“ nach dem Speichern und noch einmal „Speichern“: Der Server erkennt die Maske, und der Nutzer entscheidet."""
    out = site.use(DAY_SET + SAVE + SAVE + "out.before = out.posts.length; fireWindow('pageshow'); set(named('date'), '2026-08-06');" + SAVE
                   + "out.locked = document.querySelector('button.mPrimary').disabled;", confirm=confirm)
    assert out['before'] == 1 and out['confirmed'] == [ASKED] and len(out['posts']) == sent
    assert sorted(row[2] for row in site.db.fetch_worktimes(site.person)) == stored and out['locked'] is confirm


def test_the_end_of_loading_does_not_free_the_button_while_an_answer_is_due(site):
    """``pageshow`` kommt auch, wenn die Seite fertig geladen ist – da kann schon jemand getippt haben."""
    out = site.use("set(named('destination'), 'Berlin'); const form = document.querySelector('form[data-once]');"
                   "const first = submit(form); fireWindow('pageshow', false); out.locked = document.querySelector('button.mPrimary').disabled; await submit(form); await first;", '/m/trip')
    assert out['locked'] is True and len(out['posts']) == 1 and [trip[7] for trip in site.db.fetch_trips(site.person)] == ['Berlin']


def test_a_button_the_browser_brings_back_locked_is_free_again(site):
    """Manche Browser setzen beim Neuladen auch die Sperre wieder ein."""
    out = site.use("document.querySelector('button.mPrimary').disabled = true; fireWindow('pageshow', false); out.locked = document.querySelector('button.mPrimary').disabled;" + DAY_SET + SAVE)
    assert out['locked'] is False and len(site.rows()) == 1


def test_an_expired_session_goes_the_plain_way_to_the_login(site):
    """Abgelehnt hat der Server, bevor er etwas getan hat; das Formular geht dann ohne Skript ab, und der Browser zeigt die Anmeldung."""
    auth_deleted = "await fetch('/logout', {method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body: 'm=1&csrf=' + encodeURIComponent(named('csrf').value)});"
    out = site.use(DAY_SET + auth_deleted + SAVE)
    assert out['native'] is True and out['went'] == [] and site.rows() == []


@pytest.mark.parametrize('status, native', [(403, True), (400, False), (500, False), (504, False), (200, False)])
def test_only_what_the_server_refused_beforehand_is_sent_again(site, status, native):
    """403: Das Token gilt nicht mehr, nichts ist geschehen – der Browser geht den gewöhnlichen Weg. Bei jeder anderen unerwarteten Antwort kann die Fahrt schon gespeichert
    sein (etwa hinter einem Proxy, der nicht länger wartet): Ein zweites Abschicken legte sie doppelt an."""
    out = site.use(f"""
        set(named('destination'), 'Berlin');
        fetch = () => Promise.resolve(Object.defineProperty(new Response('Text', {{status: {status}}}), 'url', {{value: scenario.base + '/m/trip/add'}}));
    """ + SAVE + STATE, '/m/trip')
    assert out.get('native', False) is native and out['went'] == [] and out['form']['destination'] == 'Berlin'
    assert out['note'] == ([] if native else [f'Der Server hat unerwartet geantwortet (Status {status}) – die Eingaben stehen noch hier. '
                                              'Vor dem nächsten Versuch bitte prüfen, ob sie schon angekommen sind.'])


def test_without_an_answer_the_form_stays_and_says_what_to_check(site):
    out = site.use(DAY_SET + "const real = fetch; window.fetch = () => Promise.reject(new TypeError('kein Netz'));" + SAVE + STATE)
    assert out['note'] == ['Keine Antwort vom Server – die Eingaben stehen noch hier. Vor dem nächsten Versuch bitte prüfen, ob sie schon angekommen sind.']
    assert out['locked'] is False and out['form']['date'] == DAY and site.rows() == []
