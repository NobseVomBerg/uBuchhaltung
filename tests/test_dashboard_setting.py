# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Ansicht des Dashboards wählt der Benutzer in den Stammdaten (Kasten „Dashboard“, ``POST /masterdata/dashboard-view``).

* Gespeichert wird nur die Nummer einer vorhandenen Ansicht; das Dashboard zeigt sie danach, auch nach einem neuen Öffnen der
  Datenbank. Wer nichts gewählt hat, sieht die Standardansicht.
* Alles andere im Feld ``view`` schreibt nichts und führt mit einer festen Meldung zurück; die Meldung ist ein fester Satz zum
  Schlüssel der Adresse, nie ein Text aus der Anfrage.
* Ohne CSRF-Token keine Änderung; per GET gibt es die Adresse nicht.
* Ein Wert, der an der Anwendung vorbei in die Tabelle kam (Text, eine fremde Nummer, eine Zahl statt Text), ist die
  Standardansicht – das Dashboard und die Stammdaten bleiben erreichbar.

Alle Werte sind erfunden.
"""
import sqlite3
from contextlib import closing

import pytest

from db.settings import SETTING_DASHBOARD_VIEW
from server.handlers import handle_set_dashboard_view
from server.pages_dashboard import (
    DEFAULT_VIEW, VIEW_FAILED, VIEW_INVALID, VIEW_MESSAGES, VIEW_SAVED, VIEWS, PageDashboard, stored_view,
)
from server.pages_masterdata import PageMasterData
from tests.document_helpers import make_books
from tests.entry_form_helpers import execute
from tests.http_client import get, post

PATH = '/masterdata/dashboard-view'
HOSTILE = '<img src=x onerror=alert(1)>'
OTHER = next(number for number in VIEWS if number != DEFAULT_VIEW)
INVALID = ['0', '5', '-1', 'x', '', ' ', '2x', '2.0', '１', '٢', '2' * 30, HOSTILE]


def dump(db):
    with closing(sqlite3.connect(db.db_name)) as conn:
        return list(conn.iterdump())


def selected(html):
    """Die in der Auswahl der Stammdaten vorbelegte Nummer."""
    box = html[html.index('<select name="view"'):]
    box = box[:box.index('</select>')]
    assert box.count(' selected>') == 1
    return int(box[:box.index(' selected>')].rsplit('<option value="', 1)[1].split('"', 1)[0])


# ── Handler und Seiten ohne HTTP ─────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('view', sorted(VIEWS))
def test_a_view_is_stored_and_shown_as_the_selected_one(tmp_db, view):
    assert stored_view(tmp_db) == DEFAULT_VIEW and tmp_db.get_setting(SETTING_DASHBOARD_VIEW) is None

    assert handle_set_dashboard_view(tmp_db, {'view': [str(view)]}) == (303, f'/masterdata?msg={VIEW_SAVED}')

    assert tmp_db.get_setting(SETTING_DASHBOARD_VIEW) == str(view) and stored_view(tmp_db) == view
    assert selected(PageMasterData(tmp_db)) == view


@pytest.mark.parametrize('value', INVALID)
def test_anything_but_the_number_of_a_view_writes_nothing(tmp_db, value):
    handle_set_dashboard_view(tmp_db, {'view': [str(OTHER)]})
    before = dump(tmp_db)

    assert handle_set_dashboard_view(tmp_db, {'view': [value]}) == (303, f'/masterdata?msg={VIEW_INVALID}')
    assert handle_set_dashboard_view(tmp_db, {}) == (303, f'/masterdata?msg={VIEW_INVALID}')

    assert dump(tmp_db) == before and stored_view(tmp_db) == OTHER


@pytest.mark.parametrize('stored', [HOSTILE, '9', '0', '', 'x' * 500, 7, 2.5, b'2', None])
def test_a_value_that_came_past_the_application_is_the_default_view(tmp_db, stored):
    if stored is not None:
        execute(tmp_db, 'INSERT OR REPLACE INTO Settings (Name, Value) VALUES (?, ?)', (SETTING_DASHBOARD_VIEW, stored))

    page = PageMasterData(tmp_db)

    assert stored_view(tmp_db) == DEFAULT_VIEW and selected(page) == DEFAULT_VIEW
    assert HOSTILE not in page


def test_the_box_lists_every_view_with_its_name_escaped(tmp_db, monkeypatch):
    import server.pages_dashboard as dashboard
    monkeypatch.setitem(dashboard.VIEWS, 1, (HOSTILE, HOSTILE))

    page = PageMasterData(tmp_db)
    box = page[page.index('<select name="view"'):]
    box = box[:box.index('</select>')]

    assert box.count('<option value="') == len(VIEWS) and HOSTILE not in page
    assert '<form method="post" action="/masterdata/dashboard-view"' in page


@pytest.mark.parametrize('code, shown', [(VIEW_SAVED, True), (VIEW_INVALID, True), ('', False), ('unbekannt', False),
                                         (HOSTILE, False)])
def test_the_message_is_a_fixed_sentence_for_a_known_key_only(tmp_db, code, shown):
    page = PageMasterData(tmp_db, {'msg': [code]})

    assert HOSTILE not in page
    assert sum(text in page for text, _css in VIEW_MESSAGES.values()) == (1 if shown else 0)
    if shown:
        text, css = VIEW_MESSAGES[code]
        assert f'<p class="{css}">{text}</p>' in page
    assert PageMasterData(tmp_db, {}) == PageMasterData(tmp_db) == PageMasterData(tmp_db, None)


@pytest.mark.parametrize('damage', ['DROP TABLE Settings', 'ALTER TABLE Settings RENAME COLUMN Value TO Wert',
                                    'ALTER TABLE Settings RENAME TO Einstellungen'])
def test_a_table_that_cannot_be_read_locks_neither_the_dashboard_nor_the_master_data(tmp_db, damage, capsys):
    """Die Tabelle fehlt oder trägt andere Spalten (etwa über die SQL-Konsole): Standardansicht, beide Seiten bleiben erreichbar,
    das Speichern meldet sich mit einem festen Satz – der Fehlertext steht nur im Server-Log, nie in einer Seite."""
    execute(tmp_db, damage)

    assert stored_view(tmp_db) == DEFAULT_VIEW
    dashboard, masterdata = PageDashboard(tmp_db, '2026-01-01', '2026-12-31'), PageMasterData(tmp_db, {'msg': [VIEW_FAILED]})
    result = handle_set_dashboard_view(tmp_db, {'view': [str(OTHER)]})

    assert f'dashView{DEFAULT_VIEW}"' in dashboard and selected(masterdata) == DEFAULT_VIEW
    assert result == (303, f'/masterdata?msg={VIEW_FAILED}')
    text, css = VIEW_MESSAGES[VIEW_FAILED]
    assert f'<p class="{css}">{text}</p>' in masterdata
    for page in (dashboard, masterdata):
        assert 'no such' not in page and 'OperationalError' not in page and 'Traceback' not in page
    assert 'Settings' in capsys.readouterr().err                      # der volle Fehler steht im Server-Log


# ── über HTTP ────────────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def books(auto_login):
    return make_books(auto_login)


def test_the_choice_reaches_the_dashboard(server_port, books):
    assert f'dashView{DEFAULT_VIEW}"' in get(server_port, '/dashboard').text

    response = post(server_port, PATH, form={'view': str(OTHER)}, csrf=books.csrf)

    assert response.status == 303 and response.headers['Location'] == f'/masterdata?msg={VIEW_SAVED}'
    for path in ('/dashboard', '/', '/dashboard?from=2025-01-01&to=2025-12-31'):
        assert f'dashView{OTHER}"' in get(server_port, path).text, path
    masterdata = get(server_port, f'/masterdata?msg={VIEW_SAVED}')
    assert masterdata.status == 200 and selected(masterdata.text) == OTHER and VIEW_MESSAGES[VIEW_SAVED][0] in masterdata.text
    assert books.db.get_setting(SETTING_DASHBOARD_VIEW) == str(OTHER)


@pytest.mark.parametrize('value', INVALID)
def test_an_invalid_choice_changes_nothing_over_http(server_port, books, value):
    before = dump(books.db)

    response = post(server_port, PATH, form={'view': value}, csrf=books.csrf)

    assert response.status == 303 and response.headers['Location'] == f'/masterdata?msg={VIEW_INVALID}'
    assert HOSTILE not in response.headers['Location']
    assert dump(books.db) == before and f'dashView{DEFAULT_VIEW}"' in get(server_port, '/dashboard').text


def test_without_a_token_nothing_is_stored(server_port, books):
    before = dump(books.db)

    response = post(server_port, PATH, form={'view': str(OTHER)})

    assert response.status == 403 and dump(books.db) == before


def test_a_get_never_stores_a_view(server_port, books):
    before = dump(books.db)

    response = get(server_port, f'{PATH}?view={OTHER}')

    assert response.status in (404, 405) and dump(books.db) == before
    assert f'dashView{DEFAULT_VIEW}"' in get(server_port, '/dashboard').text


def test_a_hostile_key_in_the_address_is_never_echoed(server_port, books):
    response = get(server_port, '/masterdata?msg=%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E')

    assert response.status == 200 and HOSTILE not in response.text and 'onerror' not in response.text
