# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""DATEV-Export: Die Hinweise zum Stapel, die keine Rückfrage auslösen, kommen bei der Seite an.

Der Export liefert die Datei. Der Hinweis (``DatevStack.hint``: Sätze mit einem Steuersatz ohne BU-Schlüssel, ungeteilte Sätze auf einem
Konto mit Privatanteil) ist nicht Teil der Datei – er reist prozentkodiert im Kopf ``X-Datev-Hint``, daneben der Dateiname in
``X-Filename``. Das Skript der Seite *Daten* holt den Stapel, speichert ihn und zeigt den Hinweis als Text unter dem Formular; einer
Weiterleitung (Ablehnung, Rückfrage) folgt es. Geprüft werden die Köpfe über den echten Server, dass die Bytes der Datei die des Handlers
sind, und die Stellen des Skripts. Alle Werte sind erfundene Testdaten.
"""
from urllib.parse import unquote

from server import handlers
from server.pages_miscellaneous import DATEV_FETCH_FAILED, PageMiscellaneous
from tests.entry_form_helpers import execute
from tests.http_client import own_origin, post
from tests.invoice_world import build_world

DAY = '2026-03-10'
FORM = {'date_from': '2026-01-01', 'date_to': '2026-12-31'}
NAME = 'DATEV_Buchungsstapel_2026_20260101-20261231.csv'


def _coa(db, number):
    coa = db.get_coa_id_by_account_number(number)
    assert coa is not None, number
    return coa


def _plain_expense(db):
    """Eine Ausgabe mit 19 % – der Stapel hat dazu nichts anzumerken."""
    return db.insert_booking(DAY, -11.90, coa_id=_coa(db, 6815), counter_coa_id=_coa(db, 1800), tax_rate=0.19, text='Papier',
                             document_number='A-1', entry_form='purpose_first')


def _unsplit_payment(db):
    """Eine Zahlung auf einem Konto mit 30 % Privatanteil samt Wertabgabe: Der Stapel teilt sie nicht auf und zählt sie."""
    cost = db.insert_booking(DAY, -40.37, coa_id=_coa(db, 6805), counter_coa_id=_coa(db, 1800), tax_rate=0.19, text='Zahlung',
                             document_number='P-1', entry_form='purpose_first')
    levy = db.insert_booking(DAY, 20.18, coa_id=_coa(db, 2100), counter_coa_id=_coa(db, 4640), tax_rate=0.19, text='Wertabgabe',
                             document_number='P-1', entry_form='transfer')
    execute(db, 'UPDATE Bookings SET SourceGroup = ? WHERE ID IN (?, ?)', ('G1', cost, levy))
    execute(db, 'UPDATE ChartOfAccounts SET PrivateSharePercent = 30 WHERE ID = ?', (_coa(db, 6805),))


def _export(server_port, auto_login):
    return post(server_port, '/datev/export', headers={'Origin': own_origin(server_port)}, csrf=auto_login.csrf, form=FORM)


def test_over_http_the_hint_travels_in_a_header_next_to_the_unchanged_file(server_port, auto_login):
    build_world(auto_login.db)
    _unsplit_payment(auto_login.db)

    answer = _export(server_port, auto_login)

    assert answer.status == 200
    assert unquote(answer.headers['X-Datev-Hint']) == handlers.DATEV_UNSPLIT_HINT_ONE
    assert answer.headers['X-Datev-Hint'].isascii() and ' ' not in answer.headers['X-Datev-Hint']
    assert unquote(answer.headers['X-Filename']) == NAME
    assert answer.headers['Content-Disposition'] == f'attachment; filename="{NAME}"'
    assert answer.body.decode('cp1252').startswith('"EXTF"')
    assert handlers.DATEV_UNSPLIT_HINT_ONE.encode('cp1252') not in answer.body          # der Hinweis steht nicht in der Datei


def test_over_http_a_stack_without_a_hint_carries_no_hint_header(server_port, auto_login):
    build_world(auto_login.db)
    _plain_expense(auto_login.db)

    answer = _export(server_port, auto_login)

    assert answer.status == 200 and 'X-Datev-Hint' not in answer.headers
    assert unquote(answer.headers['X-Filename']) == NAME


def test_over_http_a_refusal_is_still_a_redirect_without_the_headers(server_port, auto_login):
    build_world(auto_login.db)
    answer = post(server_port, '/datev/export', headers={'Origin': own_origin(server_port)}, csrf=auto_login.csrf,
                  form={'date_from': '2026-12-01', 'date_to': '2027-01-31'})
    assert answer.status == 303 and 'datev_export=error' in answer.headers['Location']
    assert 'X-Datev-Hint' not in answer.headers and 'X-Filename' not in answer.headers


def _block(db):
    page = PageMiscellaneous(db)
    return page.split('<h2>DATEV Export</h2>')[1].split('<h2>Zahlungszuordnungen</h2>')[0]


def test_the_page_has_an_empty_hidden_place_for_the_hint_below_the_form(tmp_db):
    block = _block(tmp_db)
    assert block.count('<p class="hint warnColor" id="datevStackHint" hidden></p>') == 1
    assert block.index('</form>') < block.index('id="datevStackHint"')
    assert '<form method="POST" action="/datev/export">' in block                       # ohne Skript sendet das Formular wie immer


def test_the_script_fetches_the_stack_follows_a_redirect_and_shows_the_hint_as_text(tmp_db):
    block = _block(tmp_db)
    script = block.split("form[action=\"/datev/export\"]")[1].split('</script>')[0]
    assert "fetch(form.action, {method: 'POST', body: new URLSearchParams(new FormData(form))})" in script
    assert 'if (r.redirected) { window.location.href = r.url; return null; }' in script
    assert "const hint = plain(r.headers.get('X-Datev-Hint'));" in script and 'note.textContent = hint;' in script
    assert "const name = plain(r.headers.get('X-Filename'));" in script and "a.download = name || 'datev.csv';" in script
    assert "try { return value ? decodeURIComponent(value) : ''; } catch (e) { return ''; }" in script     # ein unlesbarer Kopf ist kein Fehler
    assert 'innerHTML' not in block
    assert DATEV_FETCH_FAILED == 'Der DATEV-Export ist nicht angekommen – bitte erneut versuchen.'
    assert "appMsg(failed, 'error');" in script and 'r.text()' not in script             # nie der Text der Antwort
