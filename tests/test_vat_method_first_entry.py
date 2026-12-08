# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Besteuerungsart gleich beim ersten Eintrag: in der Ersteinrichtung und bei einem neuen Kontakt.

* Die Ersteinrichtung (``PageSetup``) fragt sie ab: eine Auswahl nach der USt-ID, „nicht festgelegt“ vorgewählt, mit dem festen
  Hinweis des Kontaktformulars. ``handle_setup_save`` liest sie über dieselbe Stelle wie die Kontakt-Handler (``_vat_method_arg``):
  ``ist``/``soll`` setzen sie an der eigenen Firma, ein fehlendes oder leeres Feld lässt sie leer, ein ungültiger Wert zeigt die
  Seite mit ``VAT_METHOD_ERROR`` und legt nichts an. Die Seite gibt keine Eingaben zurück (auch die übrigen Felder nicht): Nach
  einem Fehler steht die Auswahl wieder auf „nicht festgelegt“.
* Das Kontaktformular führt die Zeile immer. Bei einem eigenen Kontakt ist sie sichtbar und die Auswahl aktiv (der gespeicherte
  Wert gewählt); bei jedem anderen Typ, auch beim neuen Kontakt, ist die Zeile versteckt und die Auswahl deaktiviert – ein
  deaktiviertes Feld geht nicht mit, der Handler lässt die Angabe dann, wie sie ist. Das Skript der Seite schaltet beides um, wenn
  das Kästchen „Eigen“ des Kontakttyps wechselt, und gleicht beim Laden mit dem Kästchen ab. Es läuft in Node gegen einen
  DOM-Ersatz, der aus dem echten Markup der Seite gebaut ist; ohne Node entfallen nur diese Läufe.
* Beim ersten Speichern trägt ein neuer eigener Kontakt die gewählte Angabe; jeder andere neue Kontakt bekommt NULL, auch wenn ein
  Client den Wert mitschickt.

Alle Namen sind erfunden.
"""
import html
import json
import re
import shutil
import subprocess
from html.parser import HTMLParser

import pytest

from db.contacts import VAT_METHOD_ERROR
from server.handlers import handle_add_contact, handle_setup_save, handle_update_contact
from server.pages_contacts import VAT_METHOD_HINT, PageContacts
from server.pages_setup import PageSetup
from tests.dom_helpers import Dom
from tests.entry_form_helpers import execute, query
from tests.http_client import get, own_origin, post

NODE = shutil.which('node')
NO_NODE = pytest.mark.skipif(NODE is None, reason='Node.js nicht installiert – die Textprüfungen derselben Datei decken das '
                                                  'Wichtigste ab')

OPTIONS = [('', 'nicht festgelegt'), ('ist', 'Ist-Versteuerung (vereinnahmte Entgelte)'),
           ('soll', 'Soll-Versteuerung (vereinbarte Entgelte)')]
HINT = html.escape(VAT_METHOD_HINT, quote=True)
IBAN = 'DE89370400440532013000'
HIDDEN = {'hidden': True, 'disabled': True}               # Zeile versteckt, Auswahl deaktiviert
SHOWN = {'hidden': False, 'disabled': False}


# ── Hilfen ───────────────────────────────────────────────────────────────────

def _vat_select(page):
    """Die Auswahl ``vat_method`` einer Seite: ``(Attribute, Optionen, vorgewählte Werte)`` – ``None``, wenn die Seite sie nicht führt."""
    found = re.search(r'<select\b([^>]*\bname="vat_method"[^>]*)>(.*?)</select>', page, re.S)
    if found is None:
        return None
    options = re.findall(r'<option value="([^"]*)"\s*(selected)?\s*>([^<]*)</option>', found.group(2))
    return (Dom(f'<select {found.group(1)}>').one('select'), [(value, html.unescape(label)) for value, _flag, label in options],
            [value for value, flag, _label in options if flag])


def _vat_row(page):
    """Die Attribute der Zeile ``<tr id="vat_method_row">``: ``hidden`` steht dort, solange sie versteckt ist."""
    return Dom(page).one('tr', id='vat_method_row')


def assert_contact_row(page, shown, chosen):
    """Die Zeile steht im Formular, mit Beschriftung, Hinweis und den drei Optionen; sichtbar und aktiv (``shown``) oder versteckt und
    deaktiviert, ``chosen`` ist der vorgewählte Wert."""
    attrs, options, selected = _vat_select(page)
    assert ('hidden' not in _vat_row(page)) is shown and ('disabled' not in attrs) is shown
    assert options == OPTIONS and selected == [chosen]
    assert 'Besteuerungsart (Umsatzsteuer):' in page and f'<small class="muted">{HINT}</small>' in page
    assert page.count('name="vat_method"') == 1                                 # genau eine Auswahl, auch nicht im Skript
    row_start = page.index('<tr id="vat_method_row"')
    assert (page.index('id="contact_form"') < row_start < page.index('name="vat_method"') < page.index(HINT)
            < page.index('</tr>', row_start) < page.index('</form>'))           # Auswahl und Hinweis stehen in der Zeile im Formular


def _own(db, kind='company', **fields):
    if kind == 'company':
        return db.insert_contact(contact_type='own', entity_type='company', display_name='Eigene Probe GmbH',
                                 company_name='Eigene Probe GmbH', **fields)
    return db.insert_contact(contact_type='own', entity_type='person', display_name='Erika Probe',
                             first_name='Erika', last_name='Probe', **fields)


def _stored(db):
    """``(ContactType, VatMethod)`` aller Kontakte nach ID."""
    return [tuple(row) for row in query(db, 'SELECT ContactType, VatMethod FROM Contacts ORDER BY ID')]


def _setup_form(**values):
    """Die Felder der Ersteinrichtung, wie ``parse_form`` sie liefert (je Feld eine Liste)."""
    return {name: [value] for name, value in {'company_name': 'Probe Einrichtung GmbH', **values}.items()}


def _contact_post(entity='company', **fields):
    """Das Formular eines neuen Kontakts (Firma oder Person), je Feld eine Liste; ``fields`` überschreibt."""
    base = {'entity_type': [entity], 'type_keys': ['own'], 'display_name': [''], 'customer_number': [''], 'abbreviation': [''],
            'country': ['DE']}
    base.update(dict(company_name=['Probe Eigen GmbH']) if entity == 'company'
                else dict(first_name=['Erika'], last_name=['Probe'], company_name=['']))
    base.update({name: value if isinstance(value, list) else [value] for name, value in fields.items()})
    return base


# ── Ersteinrichtung: die Seite ───────────────────────────────────────────────

def test_the_setup_page_asks_for_the_method_with_not_set_preselected(tmp_db):
    page = PageSetup(tmp_db)
    attrs, options, chosen = _vat_select(page)
    assert options == OPTIONS and chosen == [''] and 'disabled' not in attrs
    assert 'Besteuerungsart (Umsatzsteuer):' in page and f'<small class="muted">{HINT}</small>' in page
    Dom(page).one('label', **{'for': 'vat_method'})                                    # die Beschriftung gehört zur Auswahl
    assert page.count('name="vat_method"') == 1


def test_the_setup_page_puts_the_row_in_the_company_data_after_the_vat_id(tmp_db):
    page = PageSetup(tmp_db)
    form_start, form_end = page.index('<form method="POST" action="/setup/save">'), page.index('</form>')
    assert (form_start < page.index('name="tax_id"') < page.index('name="vat_method"') < page.index(HINT)
            < page.index('name="email"') < page.index('<h3>Bankkonto') < form_end)


def test_after_an_error_the_setup_page_starts_over_for_the_choice_like_for_every_other_field(tmp_db):
    """Die Seite gibt keine Eingabe zurück, auch nicht den Firmennamen: Die Auswahl steht wieder auf „nicht festgelegt“."""
    status, page = handle_setup_save(tmp_db, _setup_form(company_name='', vat_method='soll'))
    assert status == 200 and 'Bitte gib mindestens den Firmennamen ein.' in page
    assert _vat_select(page)[2] == ['']
    assert 'Probe Einrichtung' not in page


# ── Ersteinrichtung: das Speichern ───────────────────────────────────────────

@pytest.mark.parametrize('value', ['ist', 'soll'])
def test_the_first_setup_stores_the_chosen_method_on_the_own_company(tmp_db, value):
    accounts = len(tmp_db.fetch_accounts())
    status, target = handle_setup_save(tmp_db, _setup_form(vat_method=value, iban=IBAN))
    assert (status, target) == (303, '/')
    assert _stored(tmp_db) == [('own', value)] and tmp_db.get_vat_method() == value
    assert len(tmp_db.fetch_accounts()) == accounts + 1                                # das Bankkonto entsteht wie bisher


@pytest.mark.parametrize('fields', [{}, {'vat_method': ''}], ids=['Feld-fehlt', 'leerer-Wert'])
def test_the_first_setup_without_a_choice_leaves_the_method_not_set(tmp_db, fields):
    status, target = handle_setup_save(tmp_db, _setup_form(**fields))
    assert (status, target) == (303, '/')
    assert _stored(tmp_db) == [('own', None)] and tmp_db.get_vat_method() is None


@pytest.mark.parametrize('bad', ['IST', 'beides', ' ist', 'soll\n', 'ist;', '1', pytest.param('"><script>alert(1)</script>', id='Skript')])
def test_an_invalid_method_shows_the_setup_page_with_the_message_and_creates_nothing(tmp_db, bad):
    accounts = tmp_db.fetch_accounts()
    status, page = handle_setup_save(tmp_db, _setup_form(vat_method=bad, iban=IBAN))
    assert status == 200
    box = re.search(r'<p class="error-box">(.*?)</p>', page, re.S)
    assert box and html.unescape(box.group(1)) == VAT_METHOD_ERROR
    assert 'alert(1)' not in page                                                      # der Wert wird nie zurückgegeben
    assert _stored(tmp_db) == [] and tmp_db.fetch_accounts() == accounts               # weder Firma noch Bankkonto


def test_the_first_setup_through_the_real_routes(server_port, auto_login):
    """Seite öffnen, einen ungültigen Wert schicken (Seite mit Meldung, nichts angelegt), dann speichern."""
    db = auto_login.db
    headers = {'Origin': own_origin(server_port)}
    assert _vat_select(get(server_port, '/setup').text)[2] == ['']

    refused = post(server_port, '/setup/save', headers=headers, csrf=auto_login.csrf,
                   form={'company_name': 'Probe Einrichtung GmbH', 'vat_method': 'beides'})
    assert refused.status == 200 and VAT_METHOD_ERROR in html.unescape(refused.text)
    assert _stored(db) == []

    saved = post(server_port, '/setup/save', headers=headers, csrf=auto_login.csrf,
                 form={'company_name': 'Probe Einrichtung GmbH', 'vat_method': 'soll'})
    assert saved.status == 303 and saved.headers['Location'] == '/'
    assert _stored(db) == [('own', 'soll')] and db.get_vat_method() == 'soll'


# ── Kontaktformular: die Zeile ───────────────────────────────────────────────

@pytest.mark.parametrize('entity', ['company', 'person'])
def test_the_form_for_a_new_contact_has_the_row_hidden_and_the_select_disabled(tmp_db, entity):
    assert_contact_row(PageContacts(tmp_db, new_entity_type=entity), shown=False, chosen='')


@pytest.mark.parametrize('kind', ['customer', 'supplier', 'other'])
def test_the_form_of_another_contact_has_the_row_hidden_and_the_select_disabled(tmp_db, kind):
    contact = tmp_db.insert_contact(contact_type=kind, entity_type='company', display_name='Anderer', company_name='Anderer')
    execute(tmp_db, "UPDATE Contacts SET VatMethod = 'soll' WHERE ID = ?", (contact,))   # ein Wert, den die App nie schreibt
    assert_contact_row(PageContacts(tmp_db, edit_contact_id=contact), shown=False, chosen='')   # er wird nicht vorgewählt


@pytest.mark.parametrize('entity', ['company', 'person'])
@pytest.mark.parametrize('stored', [None, 'ist', 'soll'])
def test_the_form_of_an_own_contact_shows_the_row_with_the_stored_value(tmp_db, entity, stored):
    page = PageContacts(tmp_db, edit_contact_id=_own(tmp_db, entity, vat_method=stored))
    assert_contact_row(page, shown=True, chosen=stored or '')


def test_the_page_script_switches_the_row_and_the_select_on_the_own_box_and_builds_no_markup(tmp_db):
    page = PageContacts(tmp_db)
    (script,) = [text for text in Dom(page).scripts if 'initVatMethodRow' in text]
    part = script[script.index('function initVatMethodRow()'):]
    assert "getElementById('vat_method_row')" in part and 'input[name="type_keys"][value="own"]' in part
    assert "addEventListener('change', syncVatMethodRow)" in part
    assert 'row.hidden = !ownBox.checked' in part and 'select.disabled = !ownBox.checked' in part
    assert part.rindex('syncVatMethodRow();') > part.index("addEventListener('change'")      # beim Laden einmal abgleichen
    for forbidden in ('innerHTML', 'outerHTML', 'document.write'):
        assert forbidden not in part, forbidden


# ── Kontaktformular: das Skript in Node ──────────────────────────────────────

class Tree(HTMLParser):
    """Starttags mit Attributen und dem Elternelement (Index in ``nodes``): genug, um ein Element in seinem Elternelement zu suchen. Der
    Inhalt von <script> ist kein Markup und fehlt."""
    VOID = {'input', 'br', 'img', 'meta', 'link', 'hr', 'col', 'area', 'base', 'embed', 'source', 'track', 'wbr'}

    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.nodes, self._open = [], []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.nodes.append({'tag': tag, 'attrs': dict(attrs), 'parent': self._open[-1] if self._open else None})
        if tag not in self.VOID:
            self._open.append(len(self.nodes) - 1)

    def handle_endtag(self, tag):
        for position in range(len(self._open) - 1, -1, -1):
            if self.nodes[self._open[position]]['tag'] == tag:
                del self._open[position:]
                break


HARNESS = r"""
const vm = require('vm');
const fs = require('fs');
const [, , sourceFile, scenarioFile] = process.argv;
const scenario = JSON.parse(fs.readFileSync(scenarioFile, 'utf8'));

// Der DOM-Ersatz: ein Element je Starttag der Seite, mit Attributen, Elternelement und den Schaltern, die das Skript liest
const nodes = scenario.nodes.map(({tag, attrs, parent}) => ({
  tag, attrs, parent, id: attrs.id || '', value: attrs.value || '', dataset: {}, style: {}, listeners: {},
  checked: 'checked' in attrs, hidden: 'hidden' in attrs, disabled: 'disabled' in attrs,
  addEventListener(name, handler) { (this.listeners[name] = this.listeners[name] || []).push(handler); },
}));
const matches = (node, selector) => {
  const [, tag, rest] = /^([a-z]+)((?:\[[a-z-]+="[^"]*"\])*)$/.exec(selector) || [];
  return node.tag === tag && [...rest.matchAll(/\[([a-z-]+)="([^"]*)"\]/g)].every(([, name, value]) => node.attrs[name] === value);
};
const inside = (node, ancestor) => {
  for (let p = node.parent; p !== null; p = nodes[p].parent) if (nodes[p] === ancestor) return true;
  return false;
};
const find = (selector, root) => nodes.find(node => matches(node, selector) && (!root || inside(node, root))) || null;
nodes.forEach(node => { node.querySelector = selector => find(selector, node); });

// ein fehlendes Element liefert null, wie im Browser
const sandbox = {document: {getElementById: id => nodes.find(node => node.id === id) || null, querySelector: find},
                 fetch: () => new Promise(() => {}), FormData: class {}, FileReader: class {}, alert() {}};
vm.createContext(sandbox);
const own = find('input[name="type_keys"][value="own"]');
if (scenario.checked_before_load !== null) own.checked = scenario.checked_before_load;   // vom Browser zurückgesetzter Zustand
vm.runInContext(fs.readFileSync(sourceFile, 'utf8'), sandbox);

const row = find('tr[id="vat_method_row"]');
const select = find('select[name="vat_method"]');
const state = () => ({hidden: row.hidden, disabled: select.disabled});
const out = {listeners: (own.listeners.change || []).length, loaded: state(), steps: []};
for (const checked of scenario.steps) {
  own.checked = checked;
  (own.listeners.change || []).forEach(handler => handler.call(own, {target: own}));
  out.steps.push(state());
}
console.log(JSON.stringify(out));
"""


def run_script(tmp_path, page, steps=(), checked_before_load=None):
    """Das Skript des Kontaktformulars in Node ausführen (``vm``, ohne Browser). Liefert die Zahl der Hörer am Kästchen „Eigen“, den Zustand
    von Zeile und Auswahl nach dem Laden und nach jedem Schritt – ein Schritt setzt das Kästchen und löst ``change`` aus."""
    (script,) = [text for text in Dom(page).scripts if 'initVatMethodRow' in text]
    harness, source, data = (tmp_path / name for name in ('harness.js', 'contact.js', 'scenario.json'))
    harness.write_text(HARNESS, encoding='utf-8')
    source.write_text(script, encoding='utf-8')
    data.write_text(json.dumps({'nodes': Tree(page).nodes, 'steps': list(steps), 'checked_before_load': checked_before_load}),
                    encoding='utf-8')
    done = subprocess.run([NODE, str(harness), str(source), str(data)], capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert done.returncode == 0, done.stderr                                          # das ganze Skript läuft ohne Fehler durch
    return json.loads(done.stdout)


@NO_NODE
@pytest.mark.parametrize('entity', ['company', 'person'])
def test_the_script_shows_the_row_when_own_is_checked_and_hides_it_when_it_is_unchecked(tmp_path, tmp_db, entity):
    page = PageContacts(tmp_db, new_entity_type=entity)
    assert run_script(tmp_path, page, steps=[True, False, True]) == {'listeners': 1, 'loaded': HIDDEN,
                                                                     'steps': [SHOWN, HIDDEN, SHOWN]}


@NO_NODE
@pytest.mark.parametrize('entity', ['company', 'person'])
def test_the_script_hides_the_row_of_an_own_contact_that_leaves_the_type(tmp_path, tmp_db, entity):
    page = PageContacts(tmp_db, edit_contact_id=_own(tmp_db, entity, vat_method='soll'))
    assert run_script(tmp_path, page, steps=[False, True]) == {'listeners': 1, 'loaded': SHOWN, 'steps': [HIDDEN, SHOWN]}


@NO_NODE
@pytest.mark.parametrize('kind, box, loaded', [('new', True, SHOWN), ('own', False, HIDDEN)], ids=['neu-Kaestchen-angehakt', 'eigen-Kaestchen-leer'])
def test_on_load_the_script_follows_the_box_the_browser_restored(tmp_path, tmp_db, kind, box, loaded):
    """Nach „Neu laden“ oder „Zurück“ stellt ein Browser den Zustand der Formularfelder wieder her (das Kästchen, bei manchen auch ein
    deaktiviertes Feld): Zeile und Auswahl folgen beim Laden dem Kästchen, nicht dem Markup."""
    page = PageContacts(tmp_db) if kind == 'new' else PageContacts(tmp_db, edit_contact_id=_own(tmp_db))
    assert run_script(tmp_path, page, checked_before_load=box)['loaded'] == loaded


# ── Der erste Speichervorgang eines neuen Kontakts ───────────────────────────

@pytest.mark.parametrize('entity', ['company', 'person'])
@pytest.mark.parametrize('value', ['ist', 'soll'])
def test_a_new_own_contact_gets_the_chosen_method_with_the_first_save(tmp_db, entity, value):
    status, location = handle_add_contact(tmp_db, _contact_post(entity, vat_method=value))
    assert (status, location) == (303, '/masterdata/contacts')
    assert _stored(tmp_db) == [('own', value)] and tmp_db.get_vat_method() == value


@pytest.mark.parametrize('kind', ['customer', 'supplier'])
@pytest.mark.parametrize('sent', [{'vat_method': 'soll'}, {}], ids=['Wert-mitgeschickt', 'Feld-fehlt'])
def test_a_new_contact_that_is_not_own_has_no_method_whether_the_client_sends_one_or_not(tmp_db, kind, sent):
    """Der Browser sendet die deaktivierte Auswahl nicht; ein anderer Client könnte es – der Wert zählt nie."""
    status, _location = handle_add_contact(tmp_db, _contact_post(type_keys=kind, **sent))
    assert status == 303
    assert _stored(tmp_db) == [(kind, None)] and tmp_db.get_vat_method() is None


def test_a_new_own_contact_without_a_choice_has_none_set(tmp_db):
    assert handle_add_contact(tmp_db, _contact_post(vat_method=''))[0] == 303
    assert _stored(tmp_db) == [('own', None)]


def test_a_customer_made_own_in_the_form_takes_the_chosen_method(tmp_db):
    """Das Kästchen „Eigen“ angehakt: Die Auswahl ist nun aktiv und geht mit."""
    customer = tmp_db.insert_contact(contact_type='customer', entity_type='company', display_name='Probe Kunde',
                                     company_name='Probe Kunde')
    status, _location = handle_update_contact(tmp_db, _contact_post(contact_id=str(customer), vat_method='ist',
                                                                    company_name='Probe Kunde'))
    assert status == 303 and _stored(tmp_db) == [('own', 'ist')]


def test_an_own_contact_changed_to_another_type_loses_the_method_even_without_the_field(tmp_db):
    """Das Kästchen „Eigen“ abgewählt: Die Auswahl ist deaktiviert und fehlt im Formular – die Angabe wird trotzdem leer."""
    own = _own(tmp_db, vat_method='soll')
    status, _location = handle_update_contact(tmp_db, _contact_post(contact_id=str(own), type_keys='customer'))
    assert status == 303 and _stored(tmp_db) == [('customer', None)]


def test_the_browser_path_for_a_new_own_contact_through_the_real_routes(server_port, auto_login):
    """Neues Formular (Zeile versteckt), speichern als eigener Kontakt mit Angabe, Formular des gespeicherten Kontakts (Zeile sichtbar,
    Angabe gewählt); ein neuer Kunde ohne das Feld (der Browser sendet die deaktivierte Auswahl nicht) bekommt keine Angabe."""
    db = auto_login.db
    headers = {'Origin': own_origin(server_port)}
    new = get(server_port, '/masterdata/contacts/new')
    assert new.status == 200
    assert_contact_row(new.text, shown=False, chosen='')

    form = {'entity_type': 'company', 'company_name': 'Probe Eigen GmbH', 'display_name': '', 'customer_number': '',
            'abbreviation': '', 'country': 'DE'}
    saved = post(server_port, '/masterdata/contacts/add', headers=headers, csrf=auto_login.csrf,
                 form={**form, 'type_keys': 'own', 'vat_method': 'soll'})
    assert saved.status == 303 and _stored(db) == [('own', 'soll')]
    (own_id,) = [row[0] for row in query(db, "SELECT ID FROM Contacts WHERE ContactType = 'own'")]
    assert_contact_row(get(server_port, f'/masterdata/contacts/edit?id={own_id}').text, shown=True, chosen='soll')

    customer = post(server_port, '/masterdata/contacts/add', headers=headers, csrf=auto_login.csrf,
                    form={**form, 'company_name': 'Probe Kunde', 'type_keys': 'customer'})
    assert customer.status == 303 and _stored(db) == [('own', 'soll'), ('customer', None)]
