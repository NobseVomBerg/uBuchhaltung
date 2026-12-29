# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Stift einer Liste (``openEditForm`` im Fuß jeder Seite): Er tauscht nur die Maske im rechten Bereich.

* **Server:** Mit ``part=form`` schickt die Seite einer Maske nur ihren rechten Bereich (``pages.form_part``) – Zeichen für Zeichen den der ganzen Seite. Bei den Buchungen
  entsteht die Liste dann gar nicht erst: Sie ist das Teure an der Seite.
* **Browser:** Die Liste bleibt stehen, die Skripte der Maske laufen, ihre Ereignis-Attribute wirken, und die Adresse der Maske steht im Verlauf (ohne ``part``). Ein Fehler
  oder eine Antwort ohne Maske öffnet die Adresse, statt still nichts zu tun. Nach zwei schnellen Klicks gilt der letzte, gleich welche Antwort zuerst da ist.

Die Seiten laufen mit ihrem Skript (``tests/page_js.py``). Alle Namen sind erfunden.
"""
import re
from itertools import accumulate

import pytest

from db import Database
from server import app as server_app
from server.pages import FORM_END, form_part
from tests.entry_form_helpers import bank_account, coa
from tests.http_client import get
from tests.page_js import NO_NODE, use_page

#: Liste, Maske (ohne ID) und das Feld, das den Eintrag nennt
PAGES = {
    'Buchungen': ('/transactions?from=2026-01-01&to=2026-12-31', '/transactions/edit?id=', 'recipient'),
    'Anlagen': ('/assets', '/assets/edit?id=', 'name'),
    'AfA-Kategorien': ('/asset_categories', '/asset_categories/edit?id=', 'name'),
    'Kontakte': ('/masterdata/contacts', '/masterdata/contacts/edit?id=', 'company_name'),
    'Artikel': ('/masterdata/articles', '/masterdata/articles/edit?id=', 'name'),
    'Kontenrahmen': ('/masterdata/skr', '/masterdata/skr/edit?id=', 'name'),
    'Bankkonten': ('/masterdata/bankaccounts', '/masterdata/bankaccounts/edit?id=', 'name'),
    'Nummernkreise': ('/masterdata/numberranges', '/masterdata/numberranges/edit?id=', 'letter'),
    'Steuersätze': ('/masterdata/taxrates', '/masterdata/taxrates/edit?id=', 'label'),
}
EVERY_PAGE = pytest.mark.parametrize('page', list(PAGES))


@pytest.fixture
def db(auto_login):
    db = auto_login.db
    account = bank_account(db, 'Stift-Bank', 1800)
    for name, amount in (('Erste Firma', -50), ('Zweite Firma', -60)):
        bank = db.insert_booking('2026-03-04', amount, account_id=account, booking_type='bank', text=f'Zahlung {name}', recipient_client=name)
        db.insert_booking('2026-03-04', amount, booking_type='entry', parent_booking_id=bank, coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800), text='Satz')
        db.insert_contact(contact_type='customer', entity_type='company', company_name=name)
        db.insert_article(name)
        db.insert_asset(name, '2026-01-02', 1200.0, 3)
    db.insert_number_range('receipt_company', 2026, 'B')
    db.insert_number_range('receipt_company', 2026, 'C')
    return db


@pytest.fixture
def ids(db, server_port):
    """Die ersten beiden Einträge einer Liste, wie ihre Stifte sie nennen (ohne die Teilbuchungen, die erst beim Aufklappen entstehen)."""
    def of(page):
        listing, mask, _field = PAGES[page]
        shown = re.sub(r"<script type='text/html'>.*?</script>", '', get(server_port, listing).text, flags=re.S)
        return list(dict.fromkeys(re.findall(re.escape(mask) + r'(\d+)', shown)))[:2]
    return of


@pytest.fixture
def use(server_port, tmp_path, ids):
    """Eine Liste bedienen; das Programm kennt ``pencil(n)``, ``shown()`` (was die Maske zeigt) und ``mask(n)`` (ihre Adresse)."""
    def run(page, program):
        listing, mask, field = PAGES[page]
        first, second = ids(page)
        head = (f"const ids = ['{first}', '{second}'], mask = n => '{mask}' + ids[n], shown = () => named('{field}').value;"
                "const pencil = n => document.querySelectorAll('a').find(a => a.textContent.includes('\\u270e') && [a.getAttribute('href'), a.getAttribute('data-click')].join().match(/id=(\\d+)/)[1] === ids[n]);")
        return use_page(tmp_path, server_port, listing, head + program)
    return run


# ── Der Server ───────────────────────────────────────────────────────────────

@EVERY_PAGE
def test_the_answer_for_the_pencil_is_the_right_side_of_the_page(ids, server_port, page):
    mask = PAGES[page][1] + ids(page)[0]
    whole, part = get(server_port, mask), get(server_port, mask + '&part=form')
    assert (part.status, part.headers['Content-Type']) == (200, whole.headers['Content-Type'])
    without_ticket = [re.sub(r"name=(['\"])mask_id\1 value=(['\"])[0-9a-f]+\2", '', text) for text in (form_part(whole.text), part.text)]        # die Kennung einer neuen Maske ist jedes Mal neu
    assert without_ticket[0] == without_ticket[1] and len(part.text) < len(whole.text) - 2000
    assert part.text.startswith('<div class="gridRightCol') and part.text.endswith(FORM_END) and part.text.count('gridRightCol') == 2
    depth = list(accumulate(-1 if tag == '</div' else 1 for tag in re.findall(r'</?div\b', re.sub(r'<script\b.*?</script>', '', part.text, flags=re.S))))
    assert depth[-1] == 0 and 0 not in depth[:-1]                                    # genau dieser Bereich: Er schließt am Ende und nicht vorher


def test_the_mask_of_a_booking_comes_without_reading_the_list(ids, server_port, monkeypatch):
    mask = PAGES['Buchungen'][1] + ids('Buchungen')[0]
    calls, original = [], Database.fetch_bookings_grouped
    monkeypatch.setattr(Database, 'fetch_bookings_grouped', lambda self, *args: calls.append(args) or original(self, *args))
    assert get(server_port, mask + '&part=form').status == 200 and calls == []
    assert get(server_port, mask).status == 200 and len(calls) == 1


def test_a_page_without_a_mask_stays_whole():
    assert form_part('<p>nicht gefunden</p>') == '<p>nicht gefunden</p>' and form_part(f'<p>{FORM_END}<div class="gridRightCol">') == f'<p>{FORM_END}<div class="gridRightCol">'


@pytest.mark.parametrize('query', ['&part=', '&part=x', '&part=form&part=form', '&PART=form', ''])
def test_any_other_part_is_the_whole_page(ids, server_port, query):
    assert '<html' in get(server_port, PAGES['Artikel'][1] + ids('Artikel')[0] + query).text


def test_every_mask_of_a_list_answers_the_pencil():
    """Eine neue Seite mit Stift gehört in ``PAGES``: Ihre Route antwortet über ``_respond_mask``."""
    source = open(server_app.__file__, encoding='utf-8').read()
    assert source.count('self._respond_mask(') == len(PAGES)


# ── Der Browser ──────────────────────────────────────────────────────────────

@NO_NODE
@EVERY_PAGE
def test_the_pencil_changes_only_the_mask(use, page):
    out = use(page, """
        const list = document.querySelectorAll('table').find(table => table.contains(pencil(1))), rows = list.children.length;
        click(pencil(1)); await settled(); out.first = shown(); out.fetched = fetched(); out.wanted = [mask(1) + '&part=form'];
        out.stays = document.body.contains(list) && list.children.length === rows; out.address = location.pathname + location.search === mask(1);
        click(pencil(0)); await settled(); out.second = shown();
    """)
    assert out['fetched'] == out['wanted'] and out['stays'] and out['address'] and out['went'] == [] and out['first'] and out['second'] and out['first'] != out['second']


@NO_NODE
def test_the_scripts_and_the_attributes_of_the_new_mask_work(use):
    out = use('Buchungen', """
        click(pencil(0)); await settled(); out.sum = $('splitSummary').textContent;
        const amount = document.querySelector('#splitTable tr.splitRow .splitAmount'); amount.value = '-10'; fire('input', amount); out.changed = $('splitSummary').textContent;
    """)
    assert out['sum'] and out['changed'] and out['sum'] != out['changed']


@NO_NODE
def test_the_new_mask_takes_no_input_until_its_scripts_have_run(use):
    """Bis dahin gelten noch die Daten der vorigen Maske: Eine Zeile bekäme den Betrag der falschen Buchung."""
    out = use('Buchungen', """
        const area = document.querySelector('.gridRightCol'); out.during = [];
        beforeScript = () => out.during.push(area.inert); click(pencil(0)); await settled(); out.after = area.inert;
    """)
    assert len(out['during']) > 3 and set(out['during']) == {True} and out['after'] is False


@NO_NODE
def test_a_second_pencil_waits_for_the_scripts_of_the_first_mask(use):
    out = use('Buchungen', """
        out.seen = [];
        beforeScript = src => { out.seen.push([location.search, src]); if (out.seen.length === 1) click(pencil(1)); };
        click(pencil(0)); await settled(); out.last = '?id=' + ids[1];
    """)
    first, second = ([src for search, src in out['seen'] if (search == out['last']) is last] for last in (False, True))
    assert first == second and len(first) > 3 and [search for search, _src in out['seen']] == [out['seen'][0][0]] * len(first) + [out['last']] * len(second)


@NO_NODE
@pytest.mark.parametrize('missing', ['split_editor', 'booking_receipts'])
def test_a_script_that_does_not_load_opens_the_address(use, missing):
    out = use('Buchungen', f"beforeScript = src => {{ if (src.includes('{missing}')) throw new Error('weg'); }}; click(pencil(0)); await settled(); out.wanted = [mask(0)];")
    assert out['went'] == out['wanted']


ANSWER = "const answer = (text, status = 200) => ({ok: status < 400, status: status, text: () => Promise.resolve(text)});"


@NO_NODE
@EVERY_PAGE
@pytest.mark.parametrize('reply', ["Promise.resolve(answer('Interner Fehler', 500))", "Promise.resolve(answer('<div class=\"gridRightCol\"><form></form></div>', 500))",
                                   "Promise.resolve(answer('<form><input name=username></form>'))", "Promise.reject(new Error('weg'))"],
                         ids=['Fehler', 'Fehler mit Maske', 'keine Maske', 'keine Antwort'])
def test_anything_else_opens_the_address(use, page, reply):
    out = use(page, ANSWER + f"const before = shown(); fetch = () => {reply}; click(pencil(0)); await settled(); out.wanted = [mask(0)]; out.same = shown() === before;")
    assert out['went'] == out['wanted'] and out['same']


@NO_NODE
def test_after_two_quick_clicks_the_last_one_counts(use):
    """Die Antwort auf den ersten Klick kommt zuletzt – sie gehört zu einer Maske, die niemand mehr will. Scheitert sie, geht auch die Seite nicht weg."""
    program = ANSWER + """
        const real = fetch, waiting = []; let hold = true;
        fetch = url => (hold ? new Promise((done, fail) => waiting.push([done, fail, url])) : real(url));
        const before = shown(); click(pencil(0)); hold = false; click(pencil(1)); await settled(); out.second = shown(); out.last = location.search === '?id=' + ids[1] && shown() !== before;
        %s
        await settled(); out.after = shown(); out.still = location.search === '?id=' + ids[1];
    """
    for late in ("waiting[0][0](await real(waiting[0][2]));", "waiting[0][1](new Error('weg'));"):
        out = use('Artikel', program % late)
        assert out['last'] and out['still'] and out['second'] == out['after'] and out['went'] == []


@NO_NODE
def test_a_double_click_writes_one_entry_into_the_history(use):
    out = use('Artikel', "const push = history.pushState.bind(history); out.entries = 0; history.pushState = (...all) => { out.entries++; push(...all); }; click(pencil(0)); click(pencil(0)); await settled();")
    assert out['entries'] == 1 and out['went'] == []
