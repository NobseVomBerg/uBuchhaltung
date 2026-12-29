# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""„Zurück“ im Browser: Auswahl, Liste und Maske passen zu dem, was die Seite zeigt.

Der Browser setzt nach „Zurück“ die zuletzt gewählten Felder wieder ein – mit der aufgehobenen Seite (``pageshow`` mit ``persisted``) oder nach dem erneuten Laden, vor
``pageshow`` (``restored``). Eine Auswahl, mit der der Server die Seite gerechnet hat, zeigt dann wieder diesen Wert (``data-shown``); ein Suchfeld, das nur die Liste im Browser
filtert, filtert sie wieder. Und der Stift schreibt die Adresse der Maske in den Verlauf, ohne die Seite zu laden: „Zurück“ lädt, was dort steht. Alle Namen sind erfunden.
"""
import pathlib

import pytest

import server
from tests.dom_helpers import Dom, unmarked_choices
from tests.http_client import get
from tests.invoice_world import build_world
from tests.page_js import NO_NODE, use_page
from server.pages import on, script

YEAR = 'from=2026-01-01&to=2026-12-31'


@pytest.fixture
def site(server_port, auto_login, tmp_path):
    db = auto_login.db
    build_world(db)
    db.insert_contact(contact_type='own', entity_type='company', company_name='Dritte Firma', type_keys=['own'], vat_method='ist')
    account = db.fetch_accounts()[0][0]
    for text, currency in (('Miete Januar', 'EUR'), ('Hosting', 'USD')):
        db.insert_booking('2026-01-05', -100, account_id=account, booking_type='bank', text=text, recipient_client='Firma Muster', currency=currency)
    db.insert_receipt('26B001', '2026-01-05', 'Mietvertrag', None, '')
    db.insert_receipt('26B002', '2026-01-06', 'Quittung', None, '')
    db.insert_article('Beratung', 'Std.', 100, 19)
    db.insert_article('Schraube', 'Stk.', 1, 19)
    return lambda path, program='', **options: use_page(tmp_path, server_port, path, program, **options)


# Seite, Feld, gewählter Wert – und was die Seite zeigt
CHOICES = [
    (f'/euer?{YEAR}', 'dateTo', '2026-06-30', '2026-12-31'),
    (f'/dashboard?{YEAR}', 'account_all', False, True),
    (f'/invoice?{YEAR}', 'statusFilter', 'paid', 'all'),
    (f'/invoice?{YEAR}&search=RE', 'searchQuery', 'anders', 'RE'),
    ('/quote', 'statusFilter', 'sent', 'all'),
    ('/quote?status=sent', 'statusFilter', 'draft', 'sent'),
]
NAMED = [(f'/bwa?{YEAR}', 'variant', 'jahr', 'vorjahr'), (f'/bwa?{YEAR}&variant=jahr', 'variant', 'vorjahr', 'jahr'), (f'/liquiditaet?{YEAR}', 'variant', 'jahr', 'vorjahr'),
         (f'/ustva?{YEAR}', 'art', 'quartal', 'monat')]


@NO_NODE
@pytest.mark.parametrize('path, field, chosen, shown', CHOICES, ids=[f'{path.split("?")[0]} {field} {shown}' for path, field, _, shown in CHOICES])
@pytest.mark.parametrize('kept', [True, False], ids=['aus dem Speicher', 'neu geladen'])
def test_a_choice_shows_what_the_numbers_belong_to(site, path, field, chosen, shown, kept):
    read = f"$('{field}').{'checked' if isinstance(shown, bool) else 'value'}"
    if kept:
        out = site(path, f"{read} = {str(chosen).lower() if isinstance(chosen, bool) else repr(chosen)}; fireWindow('pageshow'); out.value = {read};")
    else:
        out = site(path, f'out.value = {read};', restored={field: chosen})
    assert out['value'] == shown and out['went'] == []


@NO_NODE
@pytest.mark.parametrize('path, name, chosen, shown', NAMED, ids=[f'{path.split("?")[0]} {shown}' for path, _, _, shown in NAMED])
def test_a_named_choice_does_too(site, path, name, chosen, shown):
    assert site(path, f"named('{name}').value = '{chosen}'; fireWindow('pageshow'); out.value = named('{name}').value;")['value'] == shown


@NO_NODE
def test_the_end_of_loading_changes_no_field(site):
    """``pageshow`` kommt auch am Ende des Ladens – da kann schon jemand tippen."""
    assert site(f'/euer?{YEAR}', "$('dateTo').value = '2026-06-30'; fireWindow('pageshow', false); out.value = $('dateTo').value;")['value'] == '2026-06-30'


@pytest.mark.parametrize('path', ['/dashboard', '/invoice', '/quote', '/worktime', '/trips', '/bwa', '/liquiditaet', '/ustva'])
def test_every_choice_that_loads_the_page_carries_the_mark(site, server_port, path):
    page = get(server_port, f'{path}?{YEAR}').text
    assert unmarked_choices(page) == [] and any('data-shown' in tag for tag in (*Dom(page).all('select'), *Dom(page).all('input')))


def test_the_check_finds_a_choice_without_the_mark():
    code = "<script>function other() { x(); }\nfunction load() { window.location.href = '/a'; }</script>"
    load, other, send, go = (on('change', name) for name in ('load', 'other', 'appSend', 'appGo'))
    assert unmarked_choices(f'<select id="a" {load}></select><select id="b" {load} data-shown></select><select id="c" {other}></select>'
                            f'<select name="d" {send}></select><input id="e" {go}>{code}{script("app")}') == ['a', 'd', 'e']


# ── Listen, die der Browser filtert ──────────────────────────────────────────

@NO_NODE
@pytest.mark.parametrize('path, field, value, rows, found', [
    (f'/transactions?{YEAR}', 'txSearch', 'miete', '.transaction-row', 'Miete Januar'), (f'/transactions?{YEAR}', 'currencyFilter', 'USD', '.transaction-row', 'Hosting'),
    (f'/receipts?{YEAR}', 'receiptSearch', 'miet', '.receipt-row', 'Mietvertrag'), ('/masterdata/articles', 'articleSearch', 'schraube', '.article-row', 'Schraube')],
    ids=['Buchungen: Suche', 'Buchungen: Währung', 'Belege', 'Artikel'])
def test_a_restored_search_filters_the_list_again(site, path, field, value, rows, found):
    program = f"out.rows = document.querySelectorAll('{rows}').filter(row => row.style.display !== 'none').map(row => row.textContent);"
    everything, (row,) = site(path, program)['rows'], site(path, program, restored={field: value})['rows']
    assert len(everything) > 1 and found in row


@NO_NODE
def test_the_label_of_the_accounts_follows_the_restored_choice(site):
    program = "out.label = $('acctMenuLabel').textContent; out.rows = document.querySelectorAll('.transaction-row').filter(row => row.style.display !== 'none').length;"
    boxes = "out.boxes = document.querySelectorAll('input[type=\"checkbox\"][id^=\"account_\"]').map(box => box.id);"
    none = {box: False for box in site(f'/transactions?{YEAR}', boxes)['boxes']}
    out = site(f'/transactions?{YEAR}', program, restored=none)
    assert len(none) > 1 and (out['label'], out['rows']) == ('(keine)', 0)


# ── Der Stift und der Verlauf ────────────────────────────────────────────────

@NO_NODE
def test_back_from_an_opened_mask_loads_the_page_of_that_address(site):
    program = """
        appOpened('/transactions/edit?id=1'); appOpened('/transactions/edit?id=2'); out.address = location.href;
        traverse('/transactions/edit?id=1'); out.first = out.replaced;
    """
    out = site('/transactions', program)
    assert out['address'].endswith('/transactions/edit?id=2') and out['first'] == '/transactions/edit?id=1' and out['reloaded'] == 1
    assert site('/transactions', "appOpened('/transactions/edit?id=1'); traverse('/transactions');")['replaced'] == '/transactions'


@NO_NODE
def test_the_same_address_is_not_loaded_again(site):
    """Ein Sprung innerhalb der Seite meldet sich wie ein „Zurück“; auch dieselbe Maske zweimal geöffnet ist kein Grund, sie zu laden."""
    assert 'reloaded' not in site('/transactions', "traverse('/transactions#oben'); appOpened('/transactions/edit?id=1'); traverse('/transactions/edit?id=1');")


def test_only_one_place_writes_the_history():
    root = pathlib.Path(server.__file__).parent.parent
    texts = {path.name: path.read_text(encoding='utf-8') for path in [*(root / 'server').glob('*.py'), *(root / 'static' / 'js').iterdir()]}
    assert [name for name, text in texts.items() if 'pushState' in text] == ['app.js']
    assert [name for name, text in texts.items() if 'appOpened(' in text or 'function openEditForm(' in text] == ['app.js']          # der Stift: eine Funktion für alle Seiten
