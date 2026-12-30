# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Das Formular und die Seite einer Anlage.

* **Öffnen und unverändert speichern** lässt jede Anlage, wie sie ist – auch mit einem Lieferanten, den die Auswahl sonst nicht anbietet, einer langen Nutzungsdauer oder der
  Buchung ihres Kaufs. Ein älteres Fenster wird abgelehnt.
* **Der Satz der degressiven AfA** steht an der Anlage, vorbelegt mit dem Höchstsatz für Kauftag und Nutzungsdauer. Einen höheren Satz und einen Kauftag ohne degressive AfA nennt
  die Seite, gesperrt wird nichts.
* **Die Vorschau** rechnet der Server (``GET /assets/plan``): bei einer vorhandenen Anlage der Plan, wie er nach dem Speichern wäre – mit gebuchten Jahren und Erweiterungen.
* Löschen, Abgang, Kategorie und Summen in der Liste.

Alle Namen und Beträge sind erfunden.
"""
import json
import subprocess
import urllib.parse
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest

from db import Database
from money import to_minor
from server import handlers
from server.pages import on
from server.pages_assets import plan_rows, rate_note
from tests.document_helpers import table_rows
from tests.dom_helpers import Dom, form_fields
from tests.entry_form_helpers import coa, execute, query
from tests.http_client import get, post
from tests.page_js import NO_NODE, NODE, use_page

FORM = {'name': 'Fräse', 'purchase_date': '2026-02-10', 'purchase_price': '20000', 'useful_life_years': '5', 'depreciation_method': 'degressive', 'degressive_rate': ''}
ASSET_CHANGED = 'Diese Anlage wurde inzwischen geändert (zum Beispiel in einem zweiten Fenster). Bitte die Seite neu laden – nichts wurde gespeichert.'
OLD_FORM = {name: value for name, value in FORM.items() if name != 'degressive_rate'}               # die Maske von vor der Umstellung kennt keinen Satz


@pytest.fixture
def site(server_port, auto_login, tmp_path):
    db = auto_login.db
    return SimpleNamespace(db=db, port=server_port, page=lambda path: get(server_port, path).text, send=lambda path, form: post(server_port, path, form=form, csrf=auto_login.csrf),
                           use=lambda path, program: use_page(tmp_path, server_port, path, program))


def contact(db, name, *types):
    return db.insert_contact(contact_type=types[0], entity_type='company', company_name=name, type_keys=list(types))


def machine(db, **kw):
    values = {'name': 'Fräse', 'purchase_date': '2026-02-10', 'purchase_price': 20000.0, 'useful_life_years': 5, 'depreciation_method': 'degressive', 'coa_id': coa(db, 520), **kw}
    return db.insert_asset(**values)


def row_of(db, asset):
    return dict(zip([name for _, name, *_ in query(db, 'PRAGMA table_info(Assets)')], query(db, 'SELECT * FROM Assets WHERE ID = ?', (asset,))[0]))


def edited(site, asset, **changes):
    """Das Formular der Anlage, wie der Browser es mit diesen Änderungen abschickte."""
    return site.send('/assets/update', {**mask(site, asset), **changes})


def refusal(answer):
    """Der Satz einer Ablehnung – im Body (400) oder in der Adresse –, ``None`` ohne eine."""
    if answer.status == 400:
        return answer.text
    assert answer.status == 303
    return urllib.parse.parse_qs(urllib.parse.urlsplit(answer.headers['Location']).query).get('err', [None])[0]


# ── Öffnen und unverändert speichern ─────────────────────────────────────────
def _world(db):
    main = machine(db, name='Hauptanlage')
    db.insert_asset('Zubehör', '2026-03-01', 500.0, 1, parent_id=main)
    booking = db.insert_booking('2026-02-10', -23800.0, booking_type='bank', text='Kauf')
    db.insert_receipt('26B001', '2026-02-10', 'rechnung.pdf', '', '')
    sold = machine(db, name='verkauft', depreciation_method='linear')
    db.sell_asset(sold, '2026-05-10', 9000.0)
    scrapped = machine(db, name='verschrottet', depreciation_method='linear')
    db.sell_asset(scrapped, '2026-05-10', 0)
    hidden = coa(db, 560)
    execute(db, 'UPDATE ChartOfAccounts SET ShowInMenu = 0 WHERE ID = ?', (hidden,))
    return {
        'linear': machine(db, name='linear', depreciation_method='linear', description='rot', serial_number='S-1', location='Halle', notes='x\r\ny', asset_category_id=db.fetch_asset_categories()[3][0]),
        'degressiv von früher': machine(db, name='früher'), 'eigener Satz': machine(db, name='Satz', degressive_rate_bp=1234),
        'Dienstleister': machine(db, name='Dienst', supplier_id=contact(db, 'Dienst Muster', 'service_provider')),
        'zwei Arten': machine(db, name='zwei', supplier_id=contact(db, 'Laden Muster', 'supplier', 'other')),
        'Kauf und Beleg': machine(db, name='Kauf', booking_id=booking, document_id=query(db, 'SELECT MAX(ID) FROM Documents')[0][0]),
        'verstecktes Konto': machine(db, name='Konto', coa_id=hidden), 'lange Nutzungsdauer': machine(db, name='lang', useful_life_years=100, depreciation_method='linear'),
        'vier Nachkommastellen': machine(db, name='genau', purchase_price=1234.5678, depreciation_method='linear'),
        'Hauptanlage': main, 'Erweiterung': query(db, "SELECT ID FROM Assets WHERE Name = 'Zubehör'")[0][0], 'verkauft': sold, 'verschrottet': scrapped}


@pytest.mark.parametrize('kind', ['linear', 'degressiv von früher', 'eigener Satz', 'Dienstleister', 'zwei Arten', 'Kauf und Beleg', 'verstecktes Konto', 'lange Nutzungsdauer',
                                  'vier Nachkommastellen', 'Hauptanlage', 'Erweiterung', 'verkauft', 'verschrottet'])
def test_saving_an_asset_unchanged_changes_nothing(site, kind):
    asset = _world(site.db)[kind]
    before = row_of(site.db, asset)
    assert refusal(edited(site, asset)) is None and row_of(site.db, asset) == before
    assert refusal(edited(site, asset, location='Lager')) is None and row_of(site.db, asset) == {**before, 'Location': 'Lager'}


def mask(site, asset):
    """Die Felder des Formulars, wie die Seite der Anlage sie jetzt zeigt."""
    return {name: values[0] for name, values in form_fields(site.page(f'/assets/edit?id={asset}'), '/assets/update').items()}


def test_an_older_window_does_not_take_a_disposal_back(site):
    """Es zeigt die Anlage noch als aktiv, und „aktiv“ hieße „kein Abgang“. Was die Maske nicht zeigt (die Buchung des Kaufs, die AfA), hält sie nicht auf."""
    db = site.db
    asset = machine(db, depreciation_method='linear')
    older = mask(site, asset)
    db.book_depreciation(asset, 2026, coa_id_expense=coa(db, 6220))
    execute(db, 'UPDATE Assets SET Booking_ID = (SELECT MAX(ID) FROM Bookings)')
    assert refusal(site.send('/assets/update', older)) is None
    site.send('/assets/sell', {'asset_id': asset, 'sale_date': '2026-05-10', 'sale_price': '1500'})
    before = row_of(db, asset)
    assert refusal(site.send('/assets/update', {**older, 'notes': 'neu'})) == ASSET_CHANGED and row_of(db, asset) == before and before['Status'] == 'sold'
    assert refusal(edited(site, asset, notes='neu')) is None and row_of(db, asset) == {**before, 'Notes': 'neu'}


def test_a_mask_without_a_state_does_not_take_a_disposal_back(site):
    """Eine Seite von vor der Umstellung nennt keinen. Alles andere speichert sie wie bisher."""
    db = site.db
    asset = machine(db, depreciation_method='linear')
    older = {name: value for name, value in mask(site, asset).items() if name != 'loaded_state'}
    assert refusal(site.send('/assets/update', {**older, 'notes': 'eins'})) is None
    db.sell_asset(asset, '2026-05-10', 1500)
    before = row_of(db, asset)
    assert refusal(site.send('/assets/update', {**older, 'notes': 'zwei'})) == ASSET_CHANGED and row_of(db, asset) == before
    assert refusal(site.send('/assets/update', {**older, 'notes': 'zwei', 'status': 'sold'})) is None and row_of(db, asset) == {**before, 'Notes': 'zwei'}


def test_an_older_window_does_not_replace_a_disposal(site):
    asset = machine(site.db, depreciation_method='linear')
    older = {name: values[0] for name, values in form_fields(site.page(f'/assets/view?id={asset}'), '/assets/sell').items()}
    assert refusal(site.send('/assets/sell', {**older, 'sale_date': '2026-05-10', 'sale_price': '1500'})) is None
    before = row_of(site.db, asset)
    assert refusal(site.send('/assets/sell', {**older, 'sale_date': '2026-03-10', 'sale_price': '0'})) == ASSET_CHANGED and row_of(site.db, asset) == before


@NO_NODE
def test_a_refused_disposal_keeps_what_was_entered(site):
    asset = machine(site.db, depreciation_method='linear')
    out = site.use(f'/assets/view?id={asset}', """
        const form = $('sell_form').querySelector('form');
        await fetch('/assets/update', {method: 'POST', body: new URLSearchParams({...fields('asset_form'), name: 'Drehbank'})});
        form.elements['sale_date'].value = '2026-05-10'; form.elements['sale_price'].value = '1500'; await submit(form); out.message = message(); out.form = fields(form);
    """)
    assert (out['message'], out['form']['sale_price'], out['went']) == (ASSET_CHANGED, '1500', []) and row_of(site.db, asset)['Status'] == 'active'


def test_a_page_never_shows_older_values_than_its_state(site, monkeypatch):
    asset = machine(site.db)
    read, seen = Database.record_state, []

    def reading(self, *args):                                                                 # unmittelbar bevor die Seite den Stand liest, speichert ein anderes Fenster
        if not seen:
            seen.append(execute(site.db, "UPDATE Assets SET Name = 'Drehbank'"))
        return read(self, *args)
    monkeypatch.setattr(Database, 'record_state', reading)
    shown = mask(site, asset)
    assert (shown['name'], shown['loaded_state']) == ('Drehbank', site.db.record_state('Assets', asset))


@NO_NODE
def test_a_refused_older_window_keeps_what_was_entered(site):
    asset = machine(site.db)
    out = site.use(f'/assets/edit?id={asset}', """
        const form = $('asset_form');
        await fetch('/assets/update', {method: 'POST', body: new URLSearchParams({...fields(form), name: 'Drehbank'})});
        form.elements['notes'].value = 'viel Text'; await submit(form); out.message = message(); out.notes = fields(form).notes;
    """)
    assert (out['message'], out['notes'], out['went']) == (ASSET_CHANGED, 'viel Text', []) and row_of(site.db, asset)['Name'] == 'Drehbank'


def test_the_browser_lets_every_stored_value_pass(site):
    """Grenzen und Schrittweite der Felder passen zu dem, was gespeichert ist: Sonst ließe sich die Anlage nicht mehr speichern."""
    world = _world(site.db)
    for kind, step, value in (('linear', '0.01', '20000.00'), ('vier Nachkommastellen', 'any', '1234.5678')):
        (price,) = [field for field in Dom(site.page(f'/assets/edit?id={world[kind]}')).all('input') if field.get('name') == 'purchase_price']
        assert (price['step'], price['value']) == (step, value)
    (life,) = [field for field in Dom(site.page(f'/assets/edit?id={world["lange Nutzungsdauer"]}')).all('input') if field.get('name') == 'useful_life_years']
    assert (life['min'], life['max']) == ('1', '100')


def _options(page, name):
    """Die Einträge einer Auswahl: ``[(Wert, Text)]``."""
    select = page[page.index(f'<select name="{name}"'):]
    return [(part.split('"')[1], part.split('>', 1)[1].split('<')[0]) for part in select[:select.index('</select>')].split('<option value=')[1:]]


def test_the_list_of_suppliers_names_each_once_and_the_stored_one_always(site):
    db = site.db
    both, former, customer = contact(db, 'Laden Muster', 'supplier', 'other'), contact(db, 'Dienst Muster', 'service_provider'), contact(db, 'Kunde Muster', 'customer')
    assert _options(site.page('/assets/new'), 'supplier_id') == [('', '-- keiner --'), (str(both), 'Laden Muster')]
    page = site.page(f'/assets/edit?id={machine(db, supplier_id=former)}')
    assert _options(page, 'supplier_id') == [('', '-- keiner --'), (str(both), 'Laden Muster'), (str(former), 'Dienst Muster')]
    assert str(customer) not in dict(_options(page, 'supplier_id'))


# ── Der Satz der degressiven AfA ─────────────────────────────────────────────
def stored(db):
    return query(db, 'SELECT DepreciationMethod, DegressiveRateBp FROM Assets ORDER BY ID')[-1]


@pytest.mark.parametrize('form, saved', [
    (dict(degressive_rate='30'), ('degressive', 3000)), (dict(degressive_rate='23,07'), ('degressive', 2307)), (dict(degressive_rate=' 12.5 '), ('degressive', 1250)),
    (dict(degressive_rate='45'), ('degressive', 4500)),                                             # über dem Höchstsatz: ein Hinweis, keine Sperre
    (dict(degressive_rate=''), ('degressive', 3000)), (dict(degressive_rate='', useful_life_years='13'), ('degressive', 2307)),       # leer: der Höchstsatz für diesen Kauf
    (dict(purchase_date='2024-05-02', degressive_rate=''), ('degressive', 2000)),
    (dict(depreciation_method='linear', degressive_rate='30'), ('linear', None)),
])
def test_a_new_asset_is_saved_with_its_rate(site, form, saved):
    assert refusal(site.send('/assets/add', {**FORM, **form})) is None and stored(site.db) == saved


@pytest.mark.parametrize('form', [
    dict(degressive_rate='0'), dict(degressive_rate='100,01'), dict(degressive_rate='-5'), dict(degressive_rate='viel'), dict(degressive_rate='5,555'),
    dict(purchase_date='2025-03-01', degressive_rate=''), dict(purchase_date='2019-03-01', degressive_rate='')])      # kein Höchstsatz, den die App vorschlagen könnte
def test_without_a_valid_rate_nothing_is_saved(site, form):
    assert refusal(site.send('/assets/add', {**FORM, **form})) == handlers.DEGRESSIVE_RATE_ERROR and query(site.db, 'SELECT COUNT(*) FROM Assets') == [(0,)]
    asset = machine(site.db)
    before = row_of(site.db, asset)
    assert refusal(site.send('/assets/update', {**FORM, 'asset_id': asset, 'name': 'neu', **form})) == handlers.DEGRESSIVE_RATE_ERROR and row_of(site.db, asset) == before


def test_a_mask_without_the_field_keeps_the_stored_rate(site):
    asset = machine(site.db, degressive_rate_bp=1234)
    assert refusal(site.send('/assets/update', {**OLD_FORM, 'asset_id': asset})) is None and stored(site.db) == ('degressive', 1234)
    execute(site.db, 'UPDATE Assets SET DegressiveRateBp = NULL')
    assert refusal(site.send('/assets/update', {**OLD_FORM, 'asset_id': asset})) is None and stored(site.db) == ('degressive', None)


def test_a_mask_without_the_field_chooses_no_rate_nobody_has_seen(site):
    """Sie nannte „Degressiv (25%)“: Der Höchstsatz wäre ein anderer."""
    sentence = f'{handlers.DEGRESSIVE_RATE_ERROR} {handlers.RELOAD_PAGE}'
    assert refusal(site.send('/assets/add', OLD_FORM)) == sentence and query(site.db, 'SELECT COUNT(*) FROM Assets') == [(0,)]
    asset = machine(site.db, depreciation_method='linear')
    assert refusal(site.send('/assets/update', {**OLD_FORM, 'asset_id': asset})) == sentence and stored(site.db) == ('linear', None)
    assert refusal(site.send('/assets/update', {**OLD_FORM, 'asset_id': asset, 'depreciation_method': 'linear', 'name': 'neu'})) is None


def test_from_linear_to_degressive_takes_the_rate_and_back_drops_it(site):
    asset = machine(site.db, depreciation_method='linear')
    assert refusal(edited(site, asset, depreciation_method='degressive', degressive_rate='25')) is None and stored(site.db) == ('degressive', 2500)
    assert refusal(edited(site, asset, depreciation_method='linear')) is None and stored(site.db) == ('linear', None)


@pytest.mark.parametrize('field, value', [('depreciation_method', 'both'), ('depreciation_method', '<b>'), ('depreciation_method', '')])
def test_an_unknown_method_is_refused(site, field, value):
    assert site.send('/assets/add', {**FORM, field: value}).status == 400 and query(site.db, 'SELECT COUNT(*) FROM Assets') == [(0,)]
    asset = machine(site.db)
    before = row_of(site.db, asset)
    assert site.send('/assets/update', {**FORM, 'asset_id': asset, field: value}).status == 400 and row_of(site.db, asset) == before


def test_an_unknown_status_and_an_unknown_method_of_a_category_are_refused(site):
    asset = machine(site.db)
    before = row_of(site.db, asset)
    assert edited(site, asset, status='verliehen').status == 400 and row_of(site.db, asset) == before
    categories = query(site.db, 'SELECT * FROM AssetCategories')
    form = {'name': 'Probe', 'useful_life_years': '5', 'depreciation_method': 'progressiv'}
    assert site.send('/asset_categories/add', form).status == site.send('/asset_categories/update', {**form, 'category_id': categories[0][0]}).status == 400
    assert query(site.db, 'SELECT * FROM AssetCategories') == categories
    assert site.send('/asset_categories/add', {**form, 'depreciation_method': 'both'}).status == 303


@pytest.mark.parametrize('date, years, rate, text, warns', [
    ('2026-02-10', 5, 3000, 'höchstens 30 % für diesen Kauf', False), ('2026-02-10', 13, 2307, 'höchstens 23,07 % für diesen Kauf', False), ('2026-02-10', 13, None, None, False),
    ('2026-02-10', 13, 2308, 'Über dem Höchstsatz von 23,07 % für diesen Kauf – bitte prüfen.', True), ('2024-05-02', 5, 2500, 'Über dem Höchstsatz von 20 % für diesen Kauf – bitte prüfen.', True),
    ('2025-03-01', 5, 2500, 'Für dieses Anschaffungsdatum ist keine degressive AfA vorgesehen – bitte prüfen.', True),
    ('2028-01-01', 5, 2500, 'Für dieses Anschaffungsdatum ist keine degressive AfA vorgesehen – bitte prüfen.', True),
    ('2019-03-01', 5, 2500, 'Den Höchstsatz für Käufe vor 2020 kennt die App nicht – bitte prüfen.', True),
    ('', 5, 2500, 'Der Höchstsatz richtet sich nach Anschaffungsdatum und Nutzungsdauer.', False), ('2026-02-10', None, 2500, 'Der Höchstsatz richtet sich nach Anschaffungsdatum und Nutzungsdauer.', False),
])
def test_the_note_beside_the_rate(date, years, rate, text, warns):
    assert rate_note(date, years, rate) == (text or 'höchstens 23,07 % für diesen Kauf', warns)


def test_the_page_of_an_asset_names_a_rate_that_is_too_high(site):
    """Auch bei Anlagen von früher: 25 % für einen Kauf von 2024."""
    db = site.db
    asked = 'Über dem Höchstsatz von 20 % für diesen Kauf – bitte prüfen.'
    page = site.page(f'/assets/edit?id={machine(db, purchase_date="2024-05-02")}')
    assert page.count(asked) == 2 and '<input type="text" name="degressive_rate" id="degressive_rate" value="25"' in page        # am Feld und über dem Plan
    assert site.page(f'/assets/edit?id={machine(db, purchase_date="2024-05-02", purchase_price=500.0)}').count(asked) == 1             # ein GWG: nur am Feld
    for quiet in (machine(db), machine(db, purchase_date='2024-05-02', depreciation_method='linear'), machine(db, purchase_date='2024-05-02', degressive_rate_bp=2000)):
        page = site.page(f'/assets/edit?id={quiet}')
        assert 'Über dem Höchstsatz' not in page and 'vorgesehen' not in page


# ── Die Vorschau ─────────────────────────────────────────────────────────────
def preview(site, **query_values):
    answer = get(site.port, '/assets/plan?' + urllib.parse.urlencode(query_values), headers={'Sec-Fetch-Site': 'same-origin'})
    assert answer.status == 200 and answer.headers['Content-Type'] == 'application/json', answer.text
    return json.loads(answer.text)


VALUES = dict(price='20000', date='2026-02-10', years='5', method='degressive')


def test_the_preview_comes_from_the_same_formula_as_the_plan(site):
    answer = preview(site, **VALUES)
    assert (answer['rate'], answer['note'], answer['warn'], answer['possible']) == ('30', 'höchstens 30 % für diesen Kauf', False, True)
    assert answer['rows'][0] == ['2026', '20.000,00 €', '5.500,00 €', '14.500,00 €', 'Degressiv']
    assert [row[0] for row in answer['rows']] == ['2026', '2027', '2028', '2029', '2030', '2031'] and answer['rows'][-1][3:] == ['0,00 €', 'Linear']
    assert preview(site, **VALUES, rate='25')['rows'][0][2] == '4.583,33 €' and preview(site, **VALUES, rate='25')['rate'] == '30'
    assert preview(site, **{**VALUES, 'method': 'linear'})['rows'][0][2:] == ['3.666,67 €', '16.333,33 €', 'Linear']
    assert preview(site, **{**VALUES, 'price': '700'})['rows'] == [['2026', '700,00 €', '700,00 €', '0,00 €', 'GWG (Sofort)']]


@pytest.mark.parametrize('values, rate, possible', [
    (dict(date='2025-03-01'), '', False), (dict(date='2019-03-01'), '', False), (dict(date=''), '', None), (dict(years=''), '', None), (dict(years='0'), '', None), (dict(date='gestern'), '', None)])
def test_without_a_limit_there_is_no_proposal_and_no_plan(site, values, rate, possible):
    answer = preview(site, **{**VALUES, **values})
    assert (answer['rate'], answer['possible'], answer['rows']) == (rate, possible, [])


@pytest.mark.parametrize('values', [dict(price=''), dict(price='abc'), dict(price='-5'), dict(price='nan'), dict(rate='viel'), dict(rate='0'), dict(method='progressiv'), dict(years='101')])
def test_what_could_not_be_saved_has_no_preview(site, values):
    assert preview(site, **{**VALUES, 'rate': '25', **values})['rows'] == []


def test_the_preview_of_a_stored_asset_is_its_plan_after_saving(site):
    """Ein gebuchtes Jahr, eine Erweiterung und ein Abgang zählen mit – und die Vorschau schreibt nichts."""
    db = site.db
    asset = machine(db, purchase_date='2025-02-10', depreciation_method='linear')
    db.book_depreciation(asset, 2025, coa_id_expense=coa(db, 6220))
    db.insert_asset('Zubehör', '2026-03-01', 500.0, 1, parent_id=asset)
    db.sell_asset(asset, '2028-06-30', 100)
    before = query(db, 'SELECT * FROM Assets'), query(db, 'SELECT * FROM AssetDepreciations')
    change = dict(asset=asset, price='30000', date='2025-02-10', years='8', method='linear')
    shown = preview(site, **change)['rows']
    assert (query(db, 'SELECT * FROM Assets'), query(db, 'SELECT * FROM AssetDepreciations')) == before
    assert [row[0] for row in shown] == ['2025', '2026', '2027', '2028'] and shown[0][2] == '3.666,67 €' and shown[0][4] == 'Wie gebucht'
    assert preview(site, **{**change, 'price': '-5'})['rows'] == []                            # auch das gebuchte Jahr nicht: So ließe sie sich nicht speichern

    assert refusal(edited(site, asset, purchase_price='30000', useful_life_years='8')) is None
    assert plan_rows(db.depreciation_plan(asset)) == shown


def test_the_preview_follows_the_status(site):
    """Wieder „Aktiv“ gewählt, gibt es den Abgang nach dem Speichern nicht mehr."""
    asset = machine(site.db, purchase_date='2025-02-10', depreciation_method='linear')
    site.db.sell_asset(asset, '2026-06-30', 100)
    values = dict(asset=asset, price='20000', date='2025-02-10', years='5', method='linear')
    assert [row[0] for row in preview(site, **values, status='sold')['rows']] == ['2025', '2026'] == [row[0] for row in preview(site, **values)['rows']]
    shown = preview(site, **values, status='active')['rows']
    assert [row[0] for row in shown] == ['2025', '2026', '2027', '2028', '2029', '2030']
    assert refusal(edited(site, asset, status='active')) is None and plan_rows(site.db.depreciation_plan(asset)) == shown


def test_an_extension_has_no_plan_of_its_own_and_an_unknown_asset_none(site):
    main = machine(site.db)
    extension = site.db.insert_asset('Zubehör', '2026-03-01', 500.0, 1, parent_id=main)
    assert preview(site, asset=extension, **VALUES)['rows'] == [] == preview(site, asset=99999, **VALUES)['rows']
    assert preview(site, asset='abc', **VALUES)['rows'] == []


def test_the_preview_answers_only_the_pages_of_the_app(site):
    foreign = get(site.port, '/assets/plan?price=1', headers={'Sec-Fetch-Site': 'cross-site'})
    assert foreign.status == 403 and json.loads(foreign.text) == {'success': False, 'error': handlers.ASSET_PLAN_FOREIGN}
    assert post(site.port, '/assets/plan', form={}).status in (403, 404, 405)


NEW = "const f = $('asset_form').elements, rows = () => [...$('afa_table').descendants()].filter(n => n.localName === 'td').map(n => n.textContent);"


@NO_NODE
def test_the_page_proposes_the_rate_and_keeps_the_one_the_user_typed(site):
    out = site.use('/assets/new', NEW + """
        out.first = $('degressive_row').hidden;
        set(f['purchase_price'], '20000'); set(f['purchase_date'], '2026-02-10'); set(f['useful_life_years'], '5'); await settled(); out.linear = rows().slice(0, 5);
        set(f['depreciation_method'], 'degressive'); await settled();
        out.proposed = [$('degressive_row').hidden, f['degressive_rate'].disabled, f['degressive_rate'].value, $('degressive_note').textContent, rows()[2], $('afa_preview').style.display];
        set(f['useful_life_years'], '13'); await settled(); out.longer = f['degressive_rate'].value;
        set(f['degressive_rate'], '10'); await settled(); set(f['useful_life_years'], '5'); await settled(); out.own = [f['degressive_rate'].value, rows()[2]];
        set(f['degressive_rate'], ''); await settled(); out.again = f['degressive_rate'].value;
        set(f['purchase_date'], '2025-03-01'); await settled(); out.gap = [f['degressive_rate'].value, $('degressive_note').textContent, $('degressive_note').className, $('afa_preview').style.display];
        set(f['depreciation_method'], 'linear'); await settled(); out.back = [$('degressive_row').hidden, f['degressive_rate'].disabled, rows().length > 0, fields('asset_form').degressive_rate === undefined];
    """)
    assert out['first'] is True and out['linear'] == ['2026', '20.000,00 €', '3.666,67 €', '16.333,33 €', 'Linear']
    assert out['proposed'] == [False, False, '30', 'höchstens 30 % für diesen Kauf', '5.500,00 €', 'block'] and out['longer'] == '23,07'
    assert out['own'] == ['10', '3.666,67 €'] and out['again'] == '30'
    assert out['gap'] == ['', 'Für dieses Anschaffungsdatum ist keine degressive AfA vorgesehen – bitte prüfen.', 'warnColor', 'none']
    assert out['back'] == [True, True, True, True]


@NO_NODE
def test_a_category_for_both_methods_proposes_degressive_only_where_it_is_possible(site):
    db = site.db
    both, linear = [next(str(row[0]) for row in db.fetch_asset_categories() if row[3] == method) for method in ('both', 'linear')]
    out = site.use('/assets/new', NEW + f"""
        const method = () => f['depreciation_method'].value;
        set(f['purchase_price'], '20000'); set(f['asset_category_id'], '{both}'); await settled(); out.none = [method(), f['useful_life_years'].value !== ''];
        set(f['purchase_date'], '2025-03-01'); await settled(); out.gap = [method(), $('degressive_row').hidden, rows().length > 0];
        set(f['purchase_date'], '2025-08-01'); await settled(); out.possible = [method(), $('degressive_row').hidden];
        set(f['depreciation_method'], 'degressive'); set(f['purchase_date'], '2025-03-01'); await settled(); out.chosen = method();
        set(f['asset_category_id'], '{linear}'); await settled(); out.linear = method();
    """)
    assert out['none'] == ['degressive', True] and out['gap'] == ['linear', True, True] and out['possible'] == ['degressive', False]
    assert out['chosen'] == 'degressive' and out['linear'] == 'linear'                  # wer die Methode selbst wählt, behält sie


@NO_NODE
def test_a_stored_asset_shows_the_preview_with_the_first_change(site):
    """Darunter steht ja schon ihr Plan. Ihr Satz bleibt, bis der Nutzer ihn ändert."""
    asset = machine(site.db, degressive_rate_bp=3000)
    out = site.use(f'/assets/edit?id={asset}', NEW + """
        out.before = [$('afa_preview').getAttribute('style'), f['degressive_rate'].value, $('degressive_note').textContent];
        set(f['useful_life_years'], '13'); await settled(); out.after = [$('afa_preview').style.display, f['degressive_rate'].value, $('degressive_note').textContent, rows()[0]];
    """)
    assert out['before'] == ['display:none;', '30', 'höchstens 30 % für diesen Kauf']
    assert out['after'] == ['block', '30', 'Über dem Höchstsatz von 23,07 % für diesen Kauf – bitte prüfen.', '2026']


@NO_NODE
def test_the_status_changes_the_preview(site):
    asset = machine(site.db, depreciation_method='linear')
    site.db.sell_asset(asset, '2027-06-30', 100)
    out = site.use(f'/assets/edit?id={asset}', NEW + """
        set(f['status'], 'active'); await settled(); out.active = rows().filter((_, i) => i % 5 === 0); set(f['status'], 'sold'); await settled(); out.sold = rows().filter((_, i) => i % 5 === 0);
    """)
    assert out['active'] == ['2026', '2027', '2028', '2029', '2030', '2031'] and out['sold'] == ['2026', '2027']


@NO_NODE
def test_the_proposal_for_another_purchase_is_never_sent(site):
    """Wer Datum oder Nutzungsdauer ändert und sofort speichert, schickt nicht den Satz mit, der für die alten Angaben vorgeschlagen war. Ein eigener bleibt stehen."""
    out = site.use('/assets/new', NEW + """
        set(f['purchase_price'], '20000'); set(f['purchase_date'], '2026-02-10'); set(f['useful_life_years'], '5'); set(f['depreciation_method'], 'degressive'); await settled();
        const real = fetch, waiting = [];
        fetch = url => new Promise(done => waiting.push(() => real(url).then(done)));
        out.before = f['degressive_rate'].value; set(f['purchase_date'], '2024-05-02'); out.meanwhile = f['degressive_rate'].value;
        waiting[0](); await settled(); out.after = f['degressive_rate'].value;
        set(f['useful_life_years'], '8'); f['degressive_rate'].value = '15'; waiting[1](); await settled(); out.typed = f['degressive_rate'].value;
        set(f['useful_life_years'], '5'); out.own = f['degressive_rate'].value;
    """)
    assert [out[key] for key in ('before', 'meanwhile', 'after', 'typed', 'own')] == ['30', '', '20', '15', '15']


@NO_NODE
def test_a_late_answer_does_not_replace_the_newer_one(site):
    out = site.use('/assets/new', NEW + """
        set(f['purchase_date'], '2026-02-10'); set(f['useful_life_years'], '5'); await settled();
        const real = fetch, waiting = [];
        fetch = url => new Promise(done => waiting.push(() => real(url).then(done)));
        set(f['purchase_price'], '10000'); set(f['purchase_price'], '20000');
        waiting[1](); await settled(); waiting[0](); await settled(); out.rows = rows().slice(0, 2);
        fetch = () => Promise.reject(new Error('weg')); set(f['purchase_price'], '30000'); await settled(); out.failed = $('afa_preview').style.display;
    """)
    assert out['rows'] == ['2026', '20.000,00 €'] and out['failed'] == 'none'


# ── Erweiterungen ────────────────────────────────────────────────────────────
def test_the_form_of_an_extension_asks_only_what_counts(site):
    """Nutzungsdauer, Methode und Satz der Hauptanlage gelten: Das Formular fragt nicht danach und zeigt keine eigene Vorschau."""
    main = machine(site.db, degressive_rate_bp=3000)
    page = site.page(f'/assets/new?parent_id={main}')
    kinds = {field.get('name'): field.get('type') for field in Dom(page).all('input')}
    assert [kinds[name] for name in ('useful_life_years', 'depreciation_method', 'degressive_rate')] == ['hidden'] * 3
    assert 'id="afa_preview"' not in page and 'AfA-Methode' not in page
    fields = {name: values[0] for name, values in form_fields(page, '/assets/add').items()}
    assert refusal(site.send('/assets/add', {**fields, 'name': 'Futter', 'purchase_date': '2026-04-01', 'purchase_price': '700'})) is None
    extension = query(site.db, "SELECT ID, UsefulLifeYears, DepreciationMethod, DegressiveRateBp FROM Assets WHERE Name = 'Futter'")[0]
    assert extension[1:] == (5, 'degressive', 3000) and 'id="afa_preview"' not in site.page(f'/assets/edit?id={extension[0]}')


def test_an_extension_that_does_not_count_keeps_all_fields(site):
    """Eine Unter-Anlage mit eigener AfA ist eine eigene Anlage."""
    main = machine(site.db)
    own = site.db.insert_asset('Zubehör', '2026-03-01', 5000.0, 4, parent_id=main)
    execute(site.db, "INSERT INTO AssetDepreciations (Asset_ID, Year, DepreciationAmount, BookValue) VALUES (?, 2026, 1, 1)", (own,))
    page = site.page(f'/assets/edit?id={own}')
    assert 'AfA-Methode' in page and 'id="afa_preview"' in page


# ── Abgang ───────────────────────────────────────────────────────────────────
def test_the_page_shows_a_disposal_and_corrects_it(site):
    asset = machine(site.db, depreciation_method='linear')
    page = site.page(f'/assets/view?id={asset}')
    assert 'Anlage verkaufen / Abgang buchen' in page
    assert form_fields(page, '/assets/sell') == {'asset_id': [str(asset)], 'loaded_state': [site.db.record_state('Assets', asset)], 'sale_date': [''], 'sale_price': ['0.00']}

    assert refusal(site.send('/assets/sell', {'asset_id': asset, 'sale_date': '2026-05-10', 'sale_price': '9000.5'})) is None
    page = site.page(f'/assets/view?id={asset}')
    assert 'Verkauft am 10.05.2026 für 9.000,50 €, Restbuchwert 18.666,67 €.' in page              # Februar bis Mai: 4 × 333,33 €
    assert form_fields(page, '/assets/sell') == {'asset_id': [str(asset)], 'loaded_state': [site.db.record_state('Assets', asset)], 'sale_date': ['2026-05-10'], 'sale_price': ['9000.50']}

    assert refusal(site.send('/assets/sell', {'asset_id': asset, 'sale_date': '2026-06-10', 'sale_price': '0'})) is None
    assert 'Abgang am 10.06.2026 ohne Erlös, Restbuchwert 18.333,33 €.' in site.page(f'/assets/view?id={asset}')
    rows = {row[1]: row for row in table_rows(site.page('/assets')) if len(row) == 9}
    assert rows['Fräse'][7] == 'Abgang 10.06.2026'


def test_a_date_from_elsewhere_is_shown_as_it_is(site):
    """Ein älterer Eintrag in anderer Schreibweise – und einer mit Markup – bricht weder die Liste noch die Seite."""
    asset = machine(site.db, depreciation_method='linear')
    for text, shown in (('Juni 2027', 'Juni 2027'), ('<b>x', '&lt;b&gt;x')):
        execute(site.db, "UPDATE Assets SET SaleDate = ?, SalePrice = 0, Status = 'sold' WHERE ID = ?", (text, asset))
        assert f'Verkauft am {shown} ohne Erlös.' in site.page(f'/assets/view?id={asset}') and f'Verkauft {shown}</td>' in site.page('/assets')        # ohne Jahr kein Restbuchwert


def test_the_book_value_of_a_disposal_is_what_the_plan_leaves(site):
    """Auch ohne eine Zeile im Plan (der Abgang liegt vor dem Kauf: eine Altlast) und mit einem Jahr, das nach dem Abgang gebucht ist."""
    asset = machine(site.db, depreciation_method='linear')
    site.db.insert_asset('Zubehör', '2026-03-01', 1000.0, 1, parent_id=asset)
    execute(site.db, "UPDATE Assets SET SaleDate = '2026-01-05', SalePrice = 0, Status = 'scrapped' WHERE ID = ?", (asset,))
    assert site.db.depreciation_plan(asset) == [] and 'ohne Erlös, Restbuchwert 21.000,00 €.' in site.page(f'/assets/view?id={asset}')

    asset = machine(site.db, purchase_date='2023-01-10', purchase_price=6000.0, depreciation_method='linear')
    for year in (2023, 2025):
        site.db.book_depreciation(asset, year, coa_id_expense=coa(site.db, 6220))
    site.db.sell_asset(asset, '2024-06-30', 0)
    assert 'ohne Erlös, Restbuchwert 3.000,00 €.' in site.page(f'/assets/view?id={asset}')


def test_a_sale_with_unknown_proceeds_is_shown_as_such(site):
    """So kommt er aus dem Import. Wer nur das Datum berichtigt, macht aus ihm keine Verschrottung."""
    asset = machine(site.db, depreciation_method='linear')
    execute(site.db, "UPDATE Assets SET SaleDate = '2026-05-10', Status = 'sold'")
    page = site.page(f'/assets/view?id={asset}')
    assert 'Verkauft am 10.05.2026, Erlös nicht bekannt, Restbuchwert 18.666,67 €.' in page
    form = {name: values[0] for name, values in form_fields(page, '/assets/sell').items()}
    assert form == {'asset_id': str(asset), 'loaded_state': site.db.record_state('Assets', asset), 'sale_date': '2026-05-10', 'sale_price': ''}
    assert refusal(site.send('/assets/sell', {**form, 'sale_date': '2026-06-10'})) is None
    assert [row_of(site.db, asset)[name] for name in ('Status', 'SaleDate', 'SalePrice')] == ['sold', '2026-06-10', None]


def test_an_active_asset_with_a_disposal_is_named(site):
    """Eine Altlast: Früher blieb der Abgang stehen, wenn der Status wieder „Aktiv“ hieß. Der Plan endet mit ihm, also sagt es die Seite."""
    asset = machine(site.db, depreciation_method='linear')
    execute(site.db, "UPDATE Assets SET SaleDate = '2026-05-10', SalePrice = 1000000")
    page = site.page(f'/assets/view?id={asset}')
    sentence = 'Am 10.05.2026 ist ein Abgang eingetragen, obwohl der Status „Aktiv“ ist: Der AfA-Plan endet damit. Wer die Anlage so speichert, entfernt den Abgang.'
    assert f'<p class=warnColor>{sentence}</p>' in page and 'Abgang ändern' in page and form_fields(page, '/assets/sell')['sale_price'] == ['100.00']
    assert refusal(edited(site, asset)) is None
    assert (row_of(site.db, asset)['SaleDate'], row_of(site.db, asset)['SalePrice'], len(site.db.depreciation_plan(asset))) == (None, None, 6)
    assert 'ist ein Abgang eingetragen' not in site.page(f'/assets/view?id={asset}')


def test_a_status_without_a_date_says_that_the_depreciation_goes_on(site):
    asset = machine(site.db, depreciation_method='linear')
    assert refusal(edited(site, asset, status='sold')) is None
    page = site.page(f'/assets/view?id={asset}')
    assert 'Ohne Datum läuft die AfA weiter.' in page and form_fields(page, '/assets/sell')['sale_date'] == ['']


@pytest.mark.parametrize('form, sentence', [
    (dict(sale_date='2026-02-09'), 'Der Abgang liegt vor dem Anschaffungsdatum.'), (dict(sale_price='-1'), handlers.AMOUNT_ERROR), (dict(sale_price='nan'), handlers.AMOUNT_ERROR)])
def test_a_disposal_that_cannot_be_is_refused(site, form, sentence):
    asset = machine(site.db)
    before = row_of(site.db, asset)
    assert refusal(site.send('/assets/sell', {'asset_id': asset, 'sale_date': '2026-05-10', 'sale_price': '5', **form})) == sentence and row_of(site.db, asset) == before


def test_a_mask_without_the_status_leaves_the_disposal(site):
    asset = machine(site.db, depreciation_method='linear')
    site.db.sell_asset(asset, '2026-05-10', 100)
    before = row_of(site.db, asset)
    form = mask(site, asset)
    del form['status']
    assert refusal(site.send('/assets/update', {**form, 'location': 'Lager'})) is None and row_of(site.db, asset) == {**before, 'Location': 'Lager'}


def test_the_purchase_cannot_move_behind_the_disposal(site):
    asset = machine(site.db, depreciation_method='linear')
    site.db.sell_asset(asset, '2026-05-10', 100)
    before = row_of(site.db, asset)
    assert refusal(edited(site, asset, purchase_date='2026-05-11')) == 'Der Abgang liegt vor dem Anschaffungsdatum.' and row_of(site.db, asset) == before
    assert refusal(edited(site, asset, purchase_date='2026-05-11', status='active')) is None                # der Abgang ist damit weg
    assert (row_of(site.db, asset)['SaleDate'], row_of(site.db, asset)['PurchaseDate']) == (None, '2026-05-11')


def test_a_main_asset_that_is_gone_gets_no_later_extension(site):
    main = machine(site.db)
    site.db.sell_asset(main, '2026-05-10', 100)
    form = {**FORM, 'name': 'Futter', 'parent_id': main, 'purchase_price': '500'}
    assert refusal(site.send('/assets/add', {**form, 'purchase_date': '2026-05-11'})) == handlers.EXTENSION_AFTER_DISPOSAL
    assert query(site.db, 'SELECT COUNT(*) FROM Assets') == [(1,)]
    assert refusal(site.send('/assets/add', {**form, 'purchase_date': '2026-05-10'})) is None
    (extension,), = query(site.db, 'SELECT ID FROM Assets WHERE Parent_ID IS NOT NULL')
    assert refusal(edited(site, extension, purchase_date='2026-05-11')) == handlers.EXTENSION_AFTER_DISPOSAL
    assert row_of(site.db, extension)['PurchaseDate'] == '2026-05-10'


def test_a_negative_price_is_refused(site):
    assert refusal(site.send('/assets/add', {**FORM, 'purchase_price': '-1'})) == handlers.AMOUNT_ERROR and query(site.db, 'SELECT COUNT(*) FROM Assets') == [(0,)]


# ── Die Liste ────────────────────────────────────────────────────────────────
def test_the_list_shows_the_category_and_not_the_supplier(site):
    db = site.db
    category = db.fetch_asset_categories()[0]
    machine(db, supplier_id=contact(db, 'Laden Muster', 'supplier'), asset_category_id=category[0])
    machine(db, name='Säge', supplier_id=contact(db, 'Laden Zwei', 'supplier'))
    rows = {row[1]: row[2] for row in table_rows(site.page('/assets')) if len(row) == 9}
    assert (rows['Fräse'], rows['Säge']) == (category[1], '')


def test_the_sums_count_the_depreciation_of_an_asset_that_goes_this_year(site, monkeypatch):
    """Anschaffungskosten und Restbuchwert nennen die aktiven Anlagen, die AfA des Jahres alle: Was gebucht ist, steht in den Büchern."""
    import datetime
    year = datetime.date.today().year
    db = site.db
    gone, kept = (machine(db, name=name, purchase_date=f'{year - 1}-01-10', purchase_price=5000.0, depreciation_method='linear') for name in ('weg', 'da'))
    db.sell_asset(gone, f'{year}-12-31', 10)
    db.book_depreciation(gone, year, coa_id_expense=coa(db, 6220))
    page = site.page('/assets')
    assert f'Anschaffungskosten (aktiv): 5.000,00 € | Gesamtrestbuchwert: 3.000,00 € | AfA {year} gebucht: 1.000,00 € | AfA {year} geplant: 1.000,00 €' in page


def test_an_asset_can_be_deleted_from_the_list_and_an_extension_from_its_main_asset(site):
    db = site.db
    main = machine(db)
    extension = db.insert_asset('Zubehör', '2026-03-01', 500.0, 1, parent_id=main)
    icon = f"<a href='#' {on('click', 'appConfirmPost', '/assets/delete?id=ID', 'Anlage wirklich löschen?')} class='action-icon delete-icon' title='Löschen'>&#128465;</a>".replace('ID', '{}').replace('{"', '{{"')
    assert icon.format(main) in site.page('/assets') and icon.format(extension) in site.page(f'/assets/edit?id={main}')

    assert refusal(site.send(f'/assets/delete?id={main}', {})) == 'Die Anlage hat Erweiterungen (Unteranlagen) – erst diese löschen.'
    assert site.send(f'/assets/delete?id={extension}', {}).headers['Location'] == f'/assets/edit?id={main}'
    assert site.send(f'/assets/delete?id={main}', {}).headers['Location'] == '/assets'
    assert query(db, 'SELECT COUNT(*) FROM Assets') == [(0,)]


# ── Masken, die der Stift einsetzt ───────────────────────────────────────────
class _RightColumn(HTMLParser):
    """Die Skripte im rechten Bereich einer Seite, den der Stift austauscht (``.gridRightCol``)."""

    def __init__(self, page):
        super().__init__(convert_charrefs=True)
        self.scripts, self._depth, self._script = [], 0, False
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        if tag == 'div' and (self._depth or 'gridRightCol' in (dict(attrs).get('class') or '').split()):
            self._depth += 1
        self._script = tag == 'script' and self._depth > 0
        if self._script:
            self.scripts.append('')

    def handle_endtag(self, tag):
        self._depth -= tag == 'div' and self._depth > 0
        self._script = False

    def handle_data(self, data):
        if self._script:
            self.scripts[-1] += data


@NO_NODE
@pytest.mark.parametrize('path', ['/assets', '/asset_categories', '/masterdata/contacts', '/masterdata/articles', '/masterdata/skr', '/masterdata/bankaccounts', '/masterdata/numberranges',
                                  '/transactions'])
def test_the_script_of_a_mask_can_run_again(site, path):
    """Der Stift setzt die Maske ein und lässt ihr Skript noch einmal laufen: Ein ``const`` oder ``let`` auf oberster Ebene bräche dabei ab, und die Maske bliebe ohne Skript."""
    scripts = _RightColumn(site.page(path)).scripts
    program = """const vm = require('vm'), context = vm.createContext({}), out = [];
        for (const script of JSON.parse(require('fs').readFileSync(0, 'utf8'))) for (let i = 0; i < 2; i++) { try { vm.runInContext(script, context); } catch (error) { out.push(error.message); } }
        console.log(JSON.stringify(out.filter(text => text.includes('already been declared'))));"""
    done = subprocess.run([NODE, '-e', program], input=json.dumps(scripts), capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert done.returncode == 0 and json.loads(done.stdout) == [], done.stderr or done.stdout
    assert scripts or path not in ('/assets', '/masterdata/contacts')                                 # beide führen eines, sonst prüfte der Test nichts
