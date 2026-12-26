# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Arbeitszeiten-Seite beim Eintragen: Gespeichert wird, was dasteht.

Die Vorlage des letzten Eintrags füllt nur, was der Nutzer nicht selbst angefasst hat; Urlaub, Krank und Feiertag übernehmen von der letzten Arbeit nichts; von Hand
geänderte Pausenminuten gelten; ein gespeicherter Eintrag behält Ort und Kunde; nach einer Ablehnung stehen die Eingaben noch da; und wer oder was nicht in der
Liste steht, wird gesagt. Die Abläufe laufen mit den echten Skripten der Seite gegen den echten Server (``tests/page_js.py``). Alle Namen und Orte sind erfunden.
"""
import io
import json
import random
import re
import urllib.parse

import pytest

from server import handlers
from server.pages_mobile import WORKTIME_NO_PERSON, PageMobileWorktime
from server.pages_worktime import CUSTOMER_NONE, PageWorkTimes
from tests import http_client
from tests.dom_helpers import Dom
from tests.page_js import NO_NODE, use_page
from tests.test_worktime_pdf_info import _info_cells

AUGUST = {'from': '2026-08-01', 'to': '2026-08-31'}
DAY = '2026-08-05'


@pytest.fixture
def site(server_port, auto_login, tmp_path):
    """Eine Person und zwei Kunden; der letzte Arbeitstag (04.08.) war bei Anton, mit Pausentext."""
    class Site:
        port, csrf, db = server_port, auto_login.csrf, auto_login.db
        person = auto_login.db.insert_contact(contact_type='own', entity_type='person', display_name='Erika Probe', first_name='Erika', last_name='Probe', city='Musterstadt')
        anton = auto_login.db.insert_contact(contact_type='customer', entity_type='company', company_name='Kunde Anton', city='Altstadt', type_keys=['customer'])
        berta = auto_login.db.insert_contact(contact_type='customer', entity_type='company', company_name='Kunde Berta', city='Neustadt', type_keys=['customer'])

        def path(self, person=None, **more):
            return '/worktime?' + urllib.parse.urlencode({'person': person or self.person, **AUGUST, **more})

        def use(self, program, path=None):
            return use_page(tmp_path, self.port, path or self.path(), program)

        def entry(self, day='2026-08-04', **values):
            """Ein Eintrag, wie ihn die Seite speichert (Vorgabe: Arbeit bei Anton, 8 bis 16 Uhr, eine halbe Stunde Pause)."""
            return self.db.insert_worktime(self.person, day, **{**dict(customer_id=self.anton, start_time='08:00', end_time='16:00', pause_minutes=30,
                                                                       pause_text='12:00-12:30', location_mode='customer', location_city='Altstadt'), **values})

        def rows(self, day=DAY):
            """Die Einträge eines Tages: Art, Kunde, Beginn, Ende, Pause, Pausentext, Arbeitsort (Auswahl und Ort)."""
            return [(r[3], r[4], r[5], r[6], r[7], r[11], r[8], r[9]) for r in self.db.fetch_worktimes(self.person, day, day)]

        def sql(self, statement, *values):
            conn = self.db._get_connection()
            try:
                conn.execute(statement, values)
                conn.commit()
            finally:
                conn.close()

    return Site()


@pytest.fixture
def after_anton(site):
    site.last = site.entry()
    return site


NEW = f"wtNewForDay('{DAY}');"
EDIT = "wtEditFromRow(document.querySelector('tr[data-id] a'));"
SAVE = "await submit('wtForm');"


def pauses(site, day=DAY):
    return [(row[4], row[5]) for row in site.rows(day)]


# ── Pause: Minuten und Text ──────────────────────────────────────────────────

@NO_NODE
@pytest.mark.parametrize('program, stored', [
    ("", (30, '12:00-12:30')),
    ("set('wtPause', '90');", (90, '')),                                                     # die Minuten von Hand gelten, der alte Text passt nicht mehr dazu
    ("set('wtPause', '0');", (0, '')),
    ("set('wtPause', '');", (0, '')),
    ("set('wtPause', '30');", (30, '12:00-12:30')),                                          # dieselbe Zahl: Der Text sagt nichts anderes
    ("set('wtPauseText', 'mittags'); set('wtPause', '45');", (45, 'mittags')),               # ein Text ohne Uhrzeiten nennt keine Minuten
    ("set('wtPause', '90'); set('wtPauseText', '11:00-11:15');", (15, '11:00-11:15')),       # zuletzt der Text: Er gilt
    ("set('wtPauseText', '11:00-11:15, 15.00-15.10');", (25, '11:00-11:15, 15.00-15.10')),
], ids=['Vorlage', 'Minuten', 'keine-Pause', 'Feld-geleert', 'gleiche-Minuten', 'Text-ohne-Zeiten', 'zuletzt-der-Text', 'Punkt-statt-Doppelpunkt'])
def test_what_was_entered_last_is_the_pause_that_is_saved(after_anton, program, stored):
    out = after_anton.use(NEW + program + "out.preview = $('wtHoursPreview').textContent;" + SAVE)

    assert pauses(after_anton) == [stored]
    assert out['preview'] == f'{(480 - stored[0]) / 60:.2f}'.replace('.', ',')               # die Vorschau rechnet mit dem, was gespeichert wird


@NO_NODE
def test_the_page_says_that_the_pause_times_went_away(after_anton):
    out = after_anton.use(NEW + "set('wtPause', '30'); out.same = message(); set('wtPause', '90'); out.changed = message(); out.text = fields('wtForm').pause_text;")
    assert out == {**out, 'same': '', 'changed': 'Das Feld „Pausen“ ist geleert: Es gelten die Minuten.', 'text': ''}


@NO_NODE
@pytest.mark.parametrize('program, stored', [
    ("set('wtPause', '45');", (45, '')),
    ("set('wtPauseText', '11:00-11:15');", (15, '11:00-11:15')),
    ("set('wtPauseText', 'mittags');", (0, 'mittags')),
], ids=['Minuten', 'Text', 'Text-ohne-Zeiten'])
def test_the_template_never_mixes_its_pause_with_an_entered_one(after_anton, program, stored):
    """Pause vor dem Datum eingetragen: Die Vorlage füllt danach Beginn und Ende, aber nicht die andere Hälfte der Pause."""
    after_anton.use(program + f"set('wtDate', '{DAY}');" + SAVE)
    assert pauses(after_anton) == [stored] and after_anton.rows()[0][2:4] == ('08:00', '16:00')


@NO_NODE
def test_changing_the_minutes_of_a_stored_entry(after_anton):
    after_anton.use(EDIT + "set('wtPause', '0');" + SAVE)
    assert pauses(after_anton, '2026-08-04') == [(0, '')]


@NO_NODE
@pytest.mark.parametrize('pair', [(0, '12.15-12.45'), (45, '12.30-13.00'), (20, '12:00-12:30')], ids=['keine-Minuten', 'andere-Minuten', 'mit-Doppelpunkt'])
@pytest.mark.parametrize('program, stored', [
    ("set('wtNote', 'berichtigt');", None),                                                  # an der Pause ändert der Nutzer nichts: Sie bleibt, wie sie steht
    ("set('wtEnd', '17:00');", None),
    ("set('wtPause', '60');", (60, '')),
    ("set('wtPauseText', '11:00-11:15');", (15, '11:00-11:15')),
    ("set('wtPauseText', '11:00-11:15'); set('wtPauseText', '{text}');", (30, '{text}')),    # den alten Text neu eingetragen: Er nennt die Minuten
], ids=['nur-die-Notiz', 'nur-die-Endzeit', 'Minuten', 'Text', 'Text-neu-eingetragen'])
def test_a_stored_pause_whose_minutes_do_not_match_its_text_only_changes_with_it(site, pair, program, stored):
    site.entry(DAY, pause_minutes=pair[0], pause_text=pair[1])
    site.use(EDIT + program.replace('{text}', pair[1]) + SAVE)
    assert pauses(site) == [pair if stored is None else (stored[0], stored[1].replace('{text}', pair[1]))]


@pytest.mark.parametrize('minutes, text, stored', [
    ('0', '12.15-12.45', (0, '12.15-12.45')),              # nichts geändert
    ('45', '12.15-12.45', (30, '12.15-12.45')),            # eine der beiden Angaben geändert: Dann gilt der Text, wie beim Anlegen
    ('0', '11:00-11:15', (15, '11:00-11:15')), ('45', '', (45, '')), ('0', ' 12.15-12.45 ', (0, '12.15-12.45')),
], ids=['unverändert', 'Minuten', 'Text', 'ohne-Text', 'Leerraum'])
def test_the_server_reads_the_text_again_only_when_the_pause_changed(site, minutes, text, stored):
    entry = site.entry(DAY, pause_minutes=0, pause_text='12.15-12.45')
    form = {'id': entry, 'person_id': site.person, 'date': DAY, 'kind': 'work', 'start_time': '08:00', 'end_time': '16:00', 'pause_minutes': minutes, 'pause_text': text}
    handlers.handle_update_worktime(site.db, {key: [str(value)] for key, value in form.items()})
    assert pauses(site) == [stored]


@NO_NODE
@pytest.mark.parametrize('program', [NEW, EDIT + f"wtCopyAsNew(); set('wtDate', '{DAY}');"], ids=['Vorlage', 'Kopie'])
def test_a_new_entry_shows_the_minutes_that_the_text_of_its_template_gives(site, program):
    """Der Server rechnet einen neuen Eintrag aus dem Text; stünden die alten Minuten da, zeigte die Seite andere Stunden, als sie speichert."""
    site.entry(pause_minutes=0, pause_text='12.15-12.45')
    out = site.use(program + "out.shown = [fields('wtForm').pause_minutes, $('wtHoursPreview').textContent];" + SAVE)
    assert out['shown'] == ['30', '7,50'] and pauses(site) == [(30, '12.15-12.45')]


@NO_NODE
def test_the_page_reads_the_minutes_of_a_pause_text_like_the_server(site):
    rng = random.Random(194)
    parts = ['12:00', '12.30', '9', '09:15', '15:10', '23:50', '00:10', '7:5', '-', ' - ', '–', ' bis ', ', ', ' ', 'Kaffee ', '12:00-12:30', '10-10:15', '12.00-12.30', '.']
    texts = ['', 'mittags', '12:00-12:30', '12.00-12.30', '9-9.15', '12:30-12:00', '10-10:15, 12:00-12:30', '٠٨:٠٠-٠٩:٠٠',
             *(''.join(rng.choice(parts) for _ in range(rng.randint(2, 7))) for _ in range(400))]

    out = site.use('out.minutes = ' + json.dumps(texts) + '.map(wtPauseMinutesFromText);')

    assert out['minutes'] == [handlers._wt_pause_minutes_from_text(text) for text in texts]
    assert out['minutes'][:8] == [0, 0, 30, 30, 15, 0, 45, 0]


# ── Urlaub, Krank, Feiertag ──────────────────────────────────────────────────

NOTHING = ('', '', 0, '', 'customer', '')                    # keine Zeiten, keine Pause, kein Ort


@NO_NODE
@pytest.mark.parametrize('kind', ['vacation', 'sick', 'holiday'])
def test_an_absence_takes_nothing_over_from_the_last_work(after_anton, kind):
    out = after_anton.use(NEW + f"set('wtKind', '{kind}'); out.preview = $('wtHoursPreview').textContent;" + SAVE)
    assert after_anton.rows() == [(kind, None, *NOTHING)] and out['preview'] == '0,00'
    for customer in (after_anton.anton, after_anton.berta):                                  # sie steht auf dem Zettel jedes Kunden
        assert f'data-date="{DAY}"' in http_client.get(after_anton.port, after_anton.path(customer=customer)).text


@NO_NODE
def test_an_absence_does_not_belong_to_the_customer_of_the_filter(after_anton):
    after_anton.use(NEW + "set('wtKind', 'vacation');" + SAVE, after_anton.path(customer=after_anton.berta))
    assert after_anton.rows() == [('vacation', None, *NOTHING)]


@NO_NODE
@pytest.mark.parametrize('program', ["set('wtKind', 'vacation'); set('wtCustomer', '{berta}');", "set('wtCustomer', '{berta}'); set('wtKind', 'vacation');",
                                     "set('wtKind', 'vacation'); set('wtCustomer', '{berta}'); set('wtKind', 'sick'); set('wtKind', 'vacation');"],
                         ids=['nach-der-Art', 'vor-der-Art', 'Art-gewechselt'])
def test_a_customer_the_user_chose_stays_with_an_absence(after_anton, program):
    after_anton.use(NEW + program.format(berta=after_anton.berta) + SAVE)
    assert after_anton.rows() == [('vacation', after_anton.berta, '', '', 0, '', 'customer', 'Neustadt')]


@NO_NODE
@pytest.mark.parametrize('program', [NEW + "set('wtKind', 'vacation'); set('wtKind', 'work');", NEW + "set('wtKind', 'vacation'); set('wtKind', 'sick'); set('wtKind', 'work');",
                                     f"set('wtKind', 'vacation'); set('wtDate', '{DAY}'); set('wtKind', 'work');"], ids=['zurück', 'über-krank-zurück', 'Art-vor-dem-Datum'])
def test_back_to_work_everything_is_there_again(after_anton, program):
    after_anton.use(program + SAVE)
    assert after_anton.rows() == [('work', after_anton.anton, '08:00', '16:00', 30, '12:00-12:30', 'customer', 'Altstadt')]


@NO_NODE
def test_a_stored_work_day_is_unchanged_after_a_detour(after_anton):
    """Hier füllt keine Vorlage etwas auf: Der Kunde muss gemerkt sein, auch über zwei Arten hinweg."""
    before = after_anton.rows('2026-08-04')
    out = after_anton.use(EDIT + "set('wtKind', 'vacation'); set('wtKind', 'sick'); out.absent = $('wtCustomer').value; set('wtKind', 'work');" + SAVE)
    assert before[0][:2] == ('work', after_anton.anton) and out['absent'] == '' and after_anton.rows('2026-08-04') == before


@NO_NODE
def test_the_customer_of_the_filter_comes_back_with_the_work(after_anton):
    """Und nicht der aus der Vorlage."""
    after_anton.use(NEW + "set('wtKind', 'sick'); set('wtKind', 'work');" + SAVE, after_anton.path(customer=after_anton.berta))
    assert [row[:2] for row in after_anton.rows()] == [('work', after_anton.berta)]


@NO_NODE
def test_the_kind_chosen_before_the_date_brings_no_template(after_anton):
    after_anton.use(f"set('wtKind', 'holiday'); set('wtDate', '{DAY}');" + SAVE)
    assert after_anton.rows() == [('holiday', None, *NOTHING)]


@NO_NODE
def test_a_work_day_that_becomes_an_absence_leaves_its_customer(after_anton):
    out = after_anton.use(EDIT + "set('wtKind', 'sick');" + SAVE)
    assert after_anton.rows('2026-08-04') == [('sick', None, *NOTHING)]
    assert out['posts'][0][0] == '/worktime/update' and not {'start_time', 'end_time', 'pause_text', 'pause_minutes', 'location_mode', 'location_city'} & set(out['posts'][0][1])


@NO_NODE
@pytest.mark.parametrize('program, kind', [("set('wtNote', 'neu');", 'vacation'), ("set('wtKind', 'sick');", 'sick'), ("set('wtKind', 'work'); set('wtKind', 'vacation');", 'vacation')],
                         ids=['nur-die-Notiz', 'andere-Abwesenheit', 'über-Arbeit-zurück'])
def test_a_stored_absence_keeps_its_customer(site, program, kind):
    site.entry(DAY, kind='vacation', customer_id=site.berta, start_time='', end_time='', pause_minutes=0, pause_text='', location_city='')
    site.use(EDIT + program + SAVE)
    assert [row[:2] for row in site.rows()] == [(kind, site.berta)]


@NO_NODE
def test_a_copy_of_a_work_day_that_becomes_an_absence_leaves_the_customer_too(after_anton):
    after_anton.use(EDIT + f"wtCopyAsNew(); set('wtDate', '{DAY}'); set('wtKind', 'vacation');" + SAVE)
    assert after_anton.rows() == [('vacation', None, *NOTHING)] and after_anton.rows('2026-08-04')[0][:2] == ('work', after_anton.anton)


@NO_NODE
def test_a_stored_absence_with_times_shows_no_hours(site):
    site.entry(DAY, kind='sick', customer_id=None, pause_minutes=0, pause_text='')
    out = site.use(EDIT + "out.loaded = [$('wtHoursPreview').textContent, $('wtStart').disabled]; wtCopyAsNew(); out.copied = $('wtHoursPreview').textContent;")
    assert out['loaded'] == ['0,00', True] and out['copied'] == '0,00'


def test_the_list_names_the_customer_of_an_absence(site):
    """Er entscheidet, auf welchem Stundenzettel sie steht – ohne Kunden auf jedem."""
    site.entry(DAY, kind='vacation', customer_id=site.berta, start_time='', end_time='')
    site.entry('2026-08-06', kind='sick', customer_id=None, start_time='', end_time='')
    page = PageWorkTimes(site.db, person_id=site.person, date_from=AUGUST['from'], date_to=AUGUST['to'])
    assert '<td>Urlaub (nur für Kunde Berta)</td>' in page and '<td>Krank</td>' in page


def test_the_timesheet_prints_no_pause_for_an_absence(site):
    from export.pdf_worktime import generate_worktime_pdf
    from tests.test_worktime_pdf_info import _streams
    site.entry('2026-08-04')
    site.entry(DAY, kind='vacation', start_time='', end_time='')                             # so steht er im Bestand, wenn die Vorlage ihn gefüllt hatte
    pdf, _name = generate_worktime_pdf(site.db, site.person, AUGUST['from'], AUGUST['to'], store=False)
    assert [text for _y, text in _info_cells(_streams(pdf)[0])] == ['Pause 12:00-12:30', 'Urlaub']


# ── Die Vorlage und die eigenen Eingaben ─────────────────────────────────────

@NO_NODE
@pytest.mark.parametrize('program, stored', [
    ("set('wtCustomer', '');", ('work', None, '08:00', '16:00', 30, '12:00-12:30', 'customer', '')),
    ("pick('location_mode', 'own');", ('work', 'anton', '08:00', '16:00', 30, '12:00-12:30', 'own', 'Musterstadt')),
    ("set('wtPause', '0');", ('work', 'anton', '08:00', '16:00', 0, '', 'customer', 'Altstadt')),
    ("set('wtStart', ''); set('wtEnd', '');", ('work', 'anton', '', '', 30, '12:00-12:30', 'customer', 'Altstadt')),
], ids=['ohne-Kunden', 'eigener-Ort', 'keine-Pause', 'ohne-Zeiten'])
def test_a_corrected_date_does_not_bring_back_what_the_user_changed(after_anton, program, stored):
    after_anton.use("set('wtDate', '2026-08-06');" + program + f"set('wtDate', '0002-08-05', '{DAY}');" + SAVE)
    assert after_anton.rows() == [tuple(after_anton.anton if value == 'anton' else value for value in stored)]


@NO_NODE
@pytest.mark.parametrize('program, stored', [
    ("pick('location_mode', 'own');", ('own', 'Musterstadt')),
    ("pick('location_mode', 'other'); set('wtLocCity', 'Kiel');", ('other', 'Kiel')),
    ("set('wtCustomer', '{berta}');", ('customer', 'Neustadt')),
], ids=['eigener-Ort', 'sonstiger', 'anderer-Kunde'])
def test_what_was_chosen_before_the_date_stays(after_anton, program, stored):
    after_anton.use(program.format(berta=after_anton.berta) + f"set('wtDate', '{DAY}');" + SAVE)
    assert after_anton.rows()[0][6:] == stored


@NO_NODE
@pytest.mark.parametrize('program, stored', [
    ("", ('other', 'Baustelle Nord')),
    ("set('wtLocCity', 'Kiel'); set('wtDate', '2026-08-06'); set('wtDate', '{day}');", ('other', 'Kiel')),          # selbst eingetragen: Ein berichtigtes Datum ändert das nicht
    ("set('wtLocCity', 'Kiel'); set('wtKind', 'vacation'); set('wtKind', 'work');", ('other', 'Kiel')),
    ("set('wtLocCity', 'Kiel'); pick('location_mode', 'own'); pick('location_mode', 'other');", ('other', 'Kiel')),
    ("pick('location_mode', 'own'); pick('location_mode', 'other');", ('other', 'Baustelle Nord')),
    ("set('wtCustomer', '{berta}');", ('customer', 'Neustadt')),                                                   # der freie Ort gehört zum Kunden der Vorlage
    ("set('wtCustomer', '{berta}'); set('wtCustomer', '{anton}');", ('other', 'Baustelle Nord')),
    ("set('wtLocCity', 'Kiel'); set('wtCustomer', '{berta}');", ('other', 'Kiel')),
], ids=['Vorlage', 'eigener-und-Datum', 'eigener-und-Art', 'eigener-hin-und-her', 'hin-und-her', 'anderer-Kunde', 'Kunde-hin-und-her', 'eigener-und-Kunde'])
def test_a_free_place_of_the_last_entry_comes_with_its_name_for_the_same_customer(site, program, stored):
    site.entry(location_mode='other', location_city='Baustelle Nord')
    site.use(NEW + program.format(day=DAY, anton=site.anton, berta=site.berta) + SAVE)
    assert site.rows()[0][6:] == stored


@NO_NODE
def test_a_free_place_does_not_come_to_the_customer_of_the_filter(site):
    site.entry(location_mode='other', location_city='Baustelle Nord')
    site.use(NEW + SAVE, site.path(customer=site.berta))
    assert site.rows()[0][1:2] + site.rows()[0][6:] == (site.berta, 'customer', 'Neustadt')


@NO_NODE
def test_a_stored_free_place_comes_back_when_it_is_chosen_again(site):
    site.entry(DAY, location_mode='other', location_city='Kiel')
    site.use(EDIT + "pick('location_mode', 'own'); pick('location_mode', 'other');" + SAVE)
    assert site.rows()[0][6:] == ('other', 'Kiel')


@NO_NODE
def test_a_note_of_several_lines_keeps_its_words_apart(site):
    """Am Handy hat die Notiz mehrere Zeilen, hier ein Feld mit einer: Der Browser striche den Umbruch und klebte die Wörter zusammen."""
    site.entry(DAY, note='Zeile eins\r\nZeile zwei \n dritte')
    site.use(EDIT + "set('wtEnd', '17:00');" + SAVE)
    assert [row[10] for row in site.db.fetch_worktimes(site.person)] == ['Zeile eins Zeile zwei dritte']


@NO_NODE
def test_in_the_list_without_customers_a_new_entry_gets_none(after_anton):
    """Mit dem Kunden der Vorlage verschwände er nach dem Speichern aus der Liste."""
    after_anton.use(NEW + SAVE, after_anton.path(customer=CUSTOMER_NONE))
    assert after_anton.rows() == [('work', None, '08:00', '16:00', 30, '12:00-12:30', 'customer', '')]


@NO_NODE
@pytest.mark.parametrize('before', ["set('wtCustomer', '{berta}');", "set('wtKind', 'vacation');"], ids=['Kunde-gewählt', 'Art-gewechselt'])
def test_a_choice_in_one_entry_does_not_count_for_the_next(after_anton, before):
    after_anton.use(NEW + before.format(berta=after_anton.berta) + EDIT + "set('wtKind', 'vacation');" + SAVE)
    assert after_anton.rows('2026-08-04') == [('vacation', None, *NOTHING)]


@NO_NODE
def test_the_free_place_of_one_entry_does_not_come_to_the_next(after_anton):
    after_anton.entry('2026-08-03', location_mode='other', location_city='Kiel')             # der erste der Liste, nicht die Vorlage (04.08.)
    out = after_anton.use(EDIT + "out.loaded = $('wtLocCity').value; wtCancel(); pick('location_mode', 'other'); out.empty = $('wtLocCity').value;"
                          + NEW + "pick('location_mode', 'other'); out.next = $('wtLocCity').value;")
    assert (out['loaded'], out['empty'], out['next']) == ('Kiel', '', 'Altstadt')


@NO_NODE
def test_the_next_new_entry_gets_the_template_again(after_anton):
    after_anton.use(NEW + "set('wtCustomer', ''); set('wtPause', '0'); wtCancel();" + NEW + SAVE)
    assert after_anton.rows() == [('work', after_anton.anton, '08:00', '16:00', 30, '12:00-12:30', 'customer', 'Altstadt')]


# ── Ort und Kunde eines gespeicherten Eintrags ───────────────────────────────

@pytest.fixture
def moved(after_anton):
    """Anton und die eigene Firma sind umgezogen; der Eintrag vom 04.08. trägt noch Altstadt."""
    after_anton.sql("UPDATE ContactAddresses SET City = 'Seestadt' WHERE ContactID = ?", after_anton.anton)
    after_anton.sql("UPDATE ContactAddresses SET City = 'Bergstadt' WHERE ContactID = ?", after_anton.person)
    assert after_anton.db.get_contact_by_id(after_anton.anton)[7] == 'Seestadt'
    return after_anton


def place(site, day='2026-08-04'):
    return site.rows(day)[0][6:]


@NO_NODE
@pytest.mark.parametrize('program, shown, stored', [
    ("set('wtNote', 'berichtigt');", 'Altstadt', ('customer', 'Altstadt')),
    ("set('wtStart', '09:00');", 'Altstadt', ('customer', 'Altstadt')),
    ("set('wtCustomer', '{berta}');", 'Neustadt', ('customer', 'Neustadt')),
    ("set('wtCustomer', '{berta}'); set('wtCustomer', '{anton}');", 'Altstadt', ('customer', 'Altstadt')),
    ("pick('location_mode', 'own');", 'Bergstadt', ('own', 'Bergstadt')),
    ("pick('location_mode', 'own'); pick('location_mode', 'customer');", 'Altstadt', ('customer', 'Altstadt')),
    ("wtCopyAsNew();", 'Seestadt', ('customer', 'Seestadt')),                                # ein neuer Eintrag bekommt den Ort von heute
], ids=['Notiz', 'Uhrzeit', 'anderer-Kunde', 'hin-und-zurück', 'eigener-Ort', 'Auswahl-hin-und-zurück', 'Kopie'])
def test_an_entry_keeps_the_place_it_was_saved_with(moved, program, shown, stored):
    """Die Seite zeigt vor dem Speichern den Ort, den der Server danach speichert."""
    moved.sql('UPDATE WorkTimes SET Date = ? WHERE ID = ?', '2026-08-03', moved.last)
    out = moved.use(EDIT + program.format(anton=moved.anton, berta=moved.berta) + f"set('wtDate', '{DAY}'); out.city = $('wtLocCity').value;" + SAVE)
    assert out['city'] == shown and place(moved, DAY) == stored


@pytest.mark.parametrize('over, stored', [
    ({}, ('customer', 'Altstadt')), ({'location_mode': 'own'}, ('own', 'Bergstadt')), ({'customer_id': ''}, ('customer', '')),
    ({'location_mode': 'other', 'location_city': 'Kiel'}, ('other', 'Kiel')), ({'location_mode': 'customer', 'location_city': 'Kiel'}, ('customer', 'Altstadt')),
], ids=['unverändert', 'eigener-Ort', 'ohne-Kunden', 'sonstiger', 'Text-zählt-nicht'])
def test_the_server_keeps_the_place_of_an_unchanged_choice(moved, over, stored):
    form = {'id': moved.last, 'person_id': moved.person, 'date': '2026-08-04', 'kind': 'work', 'customer_id': moved.anton, 'location_mode': 'customer', **over}
    status, _location = handlers.handle_update_worktime(moved.db, {key: [str(value)] for key, value in form.items()})
    assert status == 303 and place(moved) == stored


def test_the_own_place_of_an_entry_stays_and_a_missing_one_is_filled_in(moved):
    own = moved.entry('2026-08-10', location_mode='own', location_city='Musterstadt')
    empty = moved.entry('2026-08-11', location_city='')                                      # der Kunde hatte damals keinen Ort
    old = moved.entry('2026-08-12', location_mode=None)                                      # ein Eintrag aus der Zeit vor der Auswahl gilt als „Ort des Kunden“
    free = moved.entry('2026-08-13', location_mode='other', location_city='Kiel')            # ein frei eingetragener Ort ist, was dasteht
    for entry, day, mode in ((own, '2026-08-10', 'own'), (empty, '2026-08-11', 'customer'), (old, '2026-08-12', 'customer'), (free, '2026-08-13', 'other')):
        form = {'id': entry, 'person_id': moved.person, 'date': day, 'kind': 'work', 'customer_id': moved.anton, 'location_mode': mode, 'location_city': 'Bremen'}
        handlers.handle_update_worktime(moved.db, {key: [str(value)] for key, value in form.items()})
    assert [place(moved, day)[1] for day in ('2026-08-10', '2026-08-11', '2026-08-12', '2026-08-13')] == ['Musterstadt', 'Seestadt', 'Altstadt', 'Bremen']


@NO_NODE
def test_an_entry_keeps_a_customer_that_is_no_customer_any_more(after_anton):
    """Fehlte er in der Auswahl, verlöre ihn der Eintrag bei jeder Änderung."""
    after_anton.sql("DELETE FROM ContactTypeLinks WHERE ContactID = ?", after_anton.anton)
    assert after_anton.anton not in [row[0] for row in after_anton.db.fetch_contacts(contact_type='customer')]

    out = after_anton.use(EDIT + "out.customer = $('wtCustomer').shown(); set('wtNote', 'neu');" + SAVE)

    assert out['customer'] == 'Kunde Anton' and after_anton.rows('2026-08-04')[0][1] == after_anton.anton


@NO_NODE
def test_a_new_entry_belongs_to_a_filtered_customer_that_is_no_customer_any_more(after_anton):
    after_anton.sql("DELETE FROM ContactTypeLinks WHERE ContactID = ?", after_anton.berta)
    after_anton.use(NEW + SAVE, after_anton.path(customer=after_anton.berta))
    assert [row[1] for row in after_anton.rows()] == [after_anton.berta]


# ── Nach dem Speichern ───────────────────────────────────────────────────────

@NO_NODE
def test_a_refused_entry_keeps_what_was_entered_and_can_be_corrected(after_anton):
    out = after_anton.use("""
        wtNewForDay('2026-08-04'); set('wtStart', '10:00'); set('wtEnd', '11:00'); set('wtNote', 'lange Notiz');
        await submit('wtForm');
        out.message = message(); out.form = fields('wtForm'); out.wentThen = out.went.length;
        set('wtDate', '2026-08-05'); await submit('wtForm');
    """)
    assert out['message'] == handlers._wt_overlap_text('2026-08-04') and out['wentThen'] == 0 and 'left' not in out
    assert [out['form'][name] for name in ('date', 'start_time', 'end_time', 'note')] == ['2026-08-04', '10:00', '11:00', 'lange Notiz']
    assert out['went'] == [after_anton.path()] and [row[2:4] for row in after_anton.rows()] == [('10:00', '11:00')]


@NO_NODE
def test_a_refused_change_keeps_the_entry_in_the_form(after_anton):
    after_anton.entry('2026-08-10', note='alt')
    out = after_anton.use("""
        wtEditFromRow(document.querySelectorAll('tr[data-id] a')[2]); set('wtNote', 'neu'); set('wtDate', '2026-08-04'); await submit('wtForm');
        out.message = message(); out.form = fields('wtForm'); out.title = $('wtFormTitle').textContent;
    """)
    assert out['message'] == handlers._wt_overlap_text('2026-08-04') and out['went'] == []
    assert out['form']['id'] and out['form']['note'] == 'neu' and out['title'] == 'Eintrag bearbeiten'


def shown_hint(page):
    found = re.search(r'function\(\)\{appMsg\((".*?"),"info",true\);\}', page)
    return json.loads(found.group(1)) if found else None


OUTSIDE = 'Gespeichert für den 04.09.2026. Der Tag liegt außerhalb des angezeigten Zeitraums.'
FILTERED = 'Gespeichert für den 05.08.2026. Der Eintrag passt nicht zur Auswahl „Kunde“ und fehlt darum in der Liste.'


@pytest.mark.parametrize('day, customer, shown, hint', [
    (DAY, 'anton', '', None), ('2026-08-01', 'anton', '', None), ('2026-08-31', 'anton', '', None), ('2026-09-04', 'anton', '', OUTSIDE), ('2026-09-04', 'anton', 'berta', OUTSIDE),
    (DAY, 'anton', 'anton', None), (DAY, 'anton', 'berta', FILTERED), (DAY, '', 'berta', FILTERED), (DAY, '', CUSTOMER_NONE, None), (DAY, 'anton', CUSTOMER_NONE, FILTERED),
], ids=['in-der-Liste', 'erster-Tag', 'letzter-Tag', 'anderer-Monat', 'anderer-Monat-und-Kunde', 'gefiltert', 'anderer-Kunde', 'ohne-Kunden', 'Auswahl-ohne-Kunden', 'mit-Kunden'])
def test_an_entry_that_is_not_in_the_list_after_saving_is_named(site, day, customer, shown, hint):
    ids = {'anton': site.anton, 'berta': site.berta}
    form = {'person_id': site.person, **AUGUST, 'customer': ids.get(shown, shown), 'date': day, 'kind': 'work', 'customer_id': ids.get(customer, ''), 'start_time': '08:00', 'end_time': '12:00'}
    added = http_client.post(site.port, '/worktime/add', form=form, csrf=site.csrf)
    entry = site.db.fetch_worktimes(site.person)[0][0]
    changed = http_client.post(site.port, '/worktime/update', form={**form, 'id': entry, 'note': 'neu'}, csrf=site.csrf)
    for answer in (added, changed):
        page = http_client.get(site.port, answer.headers['Location']).text
        assert shown_hint(page) == hint and (f'data-id="{entry}"' in page) == (hint is None)


def test_an_absence_without_a_customer_is_in_every_list(site):
    form = {'person_id': site.person, **AUGUST, 'customer': site.berta, 'date': DAY, 'kind': 'vacation'}
    page = http_client.get(site.port, http_client.post(site.port, '/worktime/add', form=form, csrf=site.csrf).headers['Location']).text
    assert shown_hint(page) is None and page.count('data-id=') == 1


# ── Personen ─────────────────────────────────────────────────────────────────

def test_without_a_person_the_page_says_what_is_missing_and_saves_nothing(server_port, auto_login):
    page = http_client.get(server_port, '/worktime').text
    assert 'Es gibt noch keine Person für die Arbeitszeit. Bitte unter Stammdaten anlegen.' in page
    assert Dom(page).one('input', name='person_id')['value'] == ''

    answer = http_client.post(server_port, '/worktime/add', form={'person_id': '', 'date': DAY, 'kind': 'work'}, csrf=auto_login.csrf)
    assert answer.status == 303 and urllib.parse.parse_qs(urllib.parse.urlsplit(answer.headers['Location']).query)['error'] == [WORKTIME_NO_PERSON]


def test_a_former_employee_with_entries_stays_reachable_and_is_never_the_first_choice(site):
    db = site.db
    former, other = (db.insert_contact(contact_type='freelancer', entity_type='person', first_name=first, last_name=last, type_keys=['freelancer'])
                     for first, last in (('Anton', 'Ehemals'), ('Berta', 'Extern')))
    db.insert_worktime(former, DAY, start_time='08:00', end_time='12:00')

    page = PageWorkTimes(db, person_id=former, date_from=AUGUST['from'], date_to=AUGUST['to'])
    assert page.count('data-id=') == 1 and f'<option value="{former}" selected>Anton Ehemals</option>' in page
    assert f'<option value="{other}"' not in page
    assert f'<option value="{site.person}" selected>' in PageWorkTimes(db, date_from=AUGUST['from'], date_to=AUGUST['to'])


def test_the_phone_offers_only_the_choosable_persons(site):
    """Dort lässt sich nur anlegen – wer keine wählbare Person mehr ist, bekommt keine neuen Einträge."""
    import datetime
    former = site.db.insert_contact(contact_type='freelancer', entity_type='person', first_name='Anton', last_name='Ehemals', type_keys=['freelancer'])
    site.db.insert_worktime(former, DAY, start_time='08:00', end_time='12:00')
    assert 'Ehemals' not in PageMobileWorktime(site.db, former, datetime.date(2026, 8, 5))
