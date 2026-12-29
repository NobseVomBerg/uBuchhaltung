# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Was ein Element bei einem Ereignis tut: ``pages.on`` nennt im HTML eine Funktion und ihre Werte, ``static/js/events.js`` ruft sie im Browser.

Der Kopf jeder Antwort verbietet Skript im Quelltext und in Attributen (``tests/test_security_headers.py``); dass keine Seite welches trägt und jede hat, was sie ruft, prüft der
Durchlauf über alle Seiten (``tests/test_output_sweep.py``). Hier steht, wie der Aufruf im HTML aussieht, dass die Liste der Funktionen stimmt und wie der Verteiler arbeitet.
"""
import ast
import json
import re

import pytest

import auth
import userctx
from server.pages import EVENT, THIS, VALUE, on
from server.stock_reset import CONFIRM_WORD
from tests import installation
from tests.dom_helpers import ACTIONS, EVENTS, SCRIPTS, Dom, call, form_fields, markup_problems, script_file
from tests.http_client import get, own_origin, post
from tests.page_js import NO_NODE, use_page

ROOT = SCRIPTS.parent.parent
HOSTILE = '\'"></script><img src=x onerror=alert(1)> & \u2028\\u0027\\'
INCOMPLETE = 'Die Seite ist nicht vollständig geladen. Bitte neu laden, bevor etwas gespeichert wird.'


# ── Im HTML ──────────────────────────────────────────────────────────────────

def test_a_call_is_data_whatever_its_values_are():
    values = ['deleteQuote', 12, HOSTILE, None, True, 1.5, [HOSTILE], {'file': HOSTILE}, THIS, VALUE, EVENT]
    attribute = on('click', *values)
    assert attribute.startswith("data-click='[") and attribute.count("'") == 2 and not set('<>&\u2028') & set(attribute)
    html = f'<b {attribute} title="danach">x</b>'
    (_tag, attrs), = Dom(html).tags
    assert list(attrs) == ['data-click', 'title'] and json.loads(attrs['data-click']) == values


def test_the_marks_stand_for_the_element_its_value_and_the_event():
    assert on('change', 'f', THIS, VALUE, EVENT) == """data-change='["f", {"$": "this"}, {"$": "value"}, {"$": "event"}]'"""
    assert call({'data-change': '["f", {"$": "this"}, {"$": "value"}, "a", 1]'}, 'change') == "f(this, this.value, 'a', 1)" and call({}) is None


# ── Die Liste ────────────────────────────────────────────────────────────────

def named_calls():
    """``{(Ereignis, Funktion)}``, die der Code der Seiten mit ``on(…)`` nennt; beides steht dort im Wortlaut."""
    trees = [ast.parse(path.read_text(encoding='utf-8')) for path in (ROOT / 'server').glob('*.py')]
    found = [node.args[:2] for tree in trees for node in ast.walk(tree) if isinstance(node, ast.Call) and getattr(node.func, 'id', getattr(node.func, 'attr', '')) == 'on']
    assert all(isinstance(value, ast.Constant) for pair in found for value in pair), 'on(…) mit einem Ereignis oder Namen, der nicht im Wortlaut dasteht'
    return {(event.value, name.value) for event, name in found}


def test_the_list_holds_exactly_what_the_pages_call_and_names_the_script_of_each():
    named = named_calls()
    assert {event for event, _name in named} <= set(EVENTS) and len(named) > 100
    assert sorted({name for _event, name in named}) == sorted(ACTIONS)                                    # keine fehlt, keine steht umsonst da, keine zweimal
    listed, script = [], None
    for line in re.search(r'var APP_ACTIONS = \[\n(.*?)\n\];', script_file('events'), re.S)[1].split('\n'):              # eine Zeile ohne Skript setzt die vorige fort
        names, _, comment = line.partition('//')
        script = comment.strip().removesuffix('.js') or script
        listed += [(name, script) for name in re.findall(r"'(\w+)'", names)]
    assert [name for name, script in listed if not re.search(rf'(?m)^(?:async )?function {name}\(', script_file(script))] == [] and len(listed) == len(ACTIONS)


def test_a_page_that_calls_something_has_the_script_that_does_it():
    page = f'<html><body><b {on("click", "appGo", "/")}>x</b></body></html>'
    assert markup_problems(page) == ['events.js fehlt'] and markup_problems('<html><body><b>x</b></body></html>') == []


# ── Im Browser ───────────────────────────────────────────────────────────────

BUILD = """
APP_ACTIONS.push('probe', 'halt', 'refuse', 'gone', 'taken');
const log = out.log = [];
window.probe = function (...values) { log.push([this.id, ...values.map(value => (value && value.localName ? '<' + value.id + '>' : value && value.type ? 'Ereignis ' + value.type : value))]); };
window.halt = function (event) { log.push(['halt']); event.stopPropagation(); };
window.refuse = function () { return false; };
function put(tag, id, attributes, parent = document.body) {
  const element = document.createElement(tag);
  element.setAttribute('id', id);
  Object.entries(attributes).forEach(([name, value]) => element.setAttribute(name, typeof value === 'string' ? value : JSON.stringify(value)));
  parent.append(element);
  return element;
}
const self = {$: 'this'}, value = {$: 'value'}, event = {$: 'event'};
"""


@pytest.fixture
def play(tmp_path, server_port, auto_login):
    """Ein Programm auf einer ausgelieferten Seite, neben eigenen Elementen (``put``) und Funktionen, die mitschreiben (``out.log``)."""
    return lambda program: use_page(tmp_path, server_port, '/masterdata/articles', BUILD + program)


@NO_NODE
def test_the_call_gets_the_element_and_its_values_before_anything_else_listens(play):
    out = play("""
        const outer = put('div', 'outer', {'data-click': ['probe', 'außen']}), field = put('input', 'field', {'data-click': ['probe', 7, null, false, {file: 'a'}, self, value, event]}, outer);
        field.value = 'getippt';
        field.addEventListener('click', () => log.push('Hörer am Feld')); document.addEventListener('click', () => log.push('Hörer am Dokument'));
        out.prevented = click(field).defaultPrevented;""")
    assert out['log'] == [['field', 7, None, False, {'file': 'a'}, '<field>', 'getippt', 'Ereignis click'], ['outer', 'außen'], 'Hörer am Feld', 'Hörer am Dokument']
    assert out['prevented'] is False


@NO_NODE
@pytest.mark.parametrize('event', EVENTS)
def test_every_event_reaches_its_call_and_no_other(play, event):
    assert play(f"""
        put('input', 'field', Object.fromEntries({json.dumps(EVENTS)}.map(name => ['data-' + name, ['probe', name]])));
        fire('{event}', $('field'));""")['log'] == [['field', event]]


@NO_NODE
def test_an_element_added_later_is_heard_too(play):
    assert play("""
        const table = put('div', 'table', {});
        click(table); put('b', 'late', {'data-click': ['probe']}, table); click('late');""")['log'] == [['late']]


@NO_NODE
def test_a_call_can_end_the_round_and_hold_the_browser_back(play):
    out = play("""
        const outer = put('div', 'outer', {'data-click': ['probe']}), inner = put('b', 'inner', {'data-click': ['halt', event]}, outer);
        document.addEventListener('click', () => log.push('Hörer am Dokument'));
        out.halted = click(inner).defaultPrevented;
        const refused = put('b', 'refused', {'data-click': ['refuse']}, outer);
        out.refused = click(refused).defaultPrevented;""")
    assert out['log'] == [['halt'], ['outer'], 'Hörer am Dokument'] and (out['halted'], out['refused']) == (False, True)


@NO_NODE
def test_a_link_on_the_hash_leads_nowhere_and_another_one_does(play):
    out = play("""
        out.prevented = ['#', '/quote', null].map((href, index) => click(put('a', 'link' + index, {'data-click': ['probe'], ...(href ? {href} : {})})).defaultPrevented);
        out.plain = click(put('a', 'bare', {href: '#'})).defaultPrevented;""")
    assert out['prevented'] == [True, False, False] and out['plain'] is False and [name for name, in out['log']] == ['link0', 'link1', 'link2']


@NO_NODE
def test_a_locked_element_does_nothing(play):
    assert play("""
        const outer = put('div', 'outer', {'data-click': ['probe']}), button = put('button', 'button', {'data-click': ['probe'], disabled: ''}, outer);
        click(button); button.removeAttribute('disabled'); button.disabled = false; click(button);""")['log'] == [['outer'], ['button'], ['outer']]


@NO_NODE
def test_what_a_browser_does_by_itself_calls_nothing(play):
    """Den Fokus setzt ein Browser auch beim Laden einer Seite (``autofocus``): Rufen lässt sich nur durch etwas, das jemand selbst tut."""
    assert play("""
        const field = put('input', 'field', {'data-focus': ['probe'], 'data-blur': ['probe'], 'data-load': ['probe']});
        ['focus', 'blur', 'focusin', 'focusout', 'load', 'error'].forEach(type => fire(type, field));""")['log'] == []


@NO_NODE
def test_what_stands_in_a_text_to_edit_does_nothing(play):
    """Eingefügtes bringt sein HTML mit – auch eines, das sich als „nicht bearbeitbar“ ausgibt. Getippt wird darin wie sonst, und der Knopf daneben tut, was er soll."""
    out = play("""
        const text = put('div', 'text', {contenteditable: 'true'}), called = {'data-click': ['probe'], 'data-keydown': ['probe'], 'data-submit': ['probe']};
        const word = put('b', 'word', called, text), fixed = put('b', 'fixed', called, put('div', 'shell', {contenteditable: 'false', ...called}, text));
        const link = put('a', 'link', {href: '/about'}, text), label = put('label', 'label', {for: 'beside'}, text), form = put('form', 'form', {method: 'post', ...called}, text);
        const outside = put('form', 'outside', {method: 'post', 'data-submit': ['probe']}), beside = put('button', 'beside', {'data-click': ['probe']});
        out.clicks = [word, fixed, link, label].map(element => click(element).defaultPrevented);
        out.typed = fire('keydown', word, {key: 'a'}).defaultPrevented;
        out.sent = [fire('submit', form), fire('submit', outside, {submitter: put('button', 'foreign', {form: 'outside'}, text)})].map(event => event.defaultPrevented);
        out.silent = log.splice(0);
        click(beside); fire('submit', outside, {submitter: beside});""")
    assert out['silent'] == [] and out['clicks'] == [True] * 4 and out['typed'] is False and out['sent'] == [True, True]
    assert out['log'] == [['beside'], ['outside']]


@NO_NODE
@pytest.mark.parametrize('name', ['eval', 'alert', 'gone', 'taken', 'gibtEsNicht'], ids=['nicht-in-der-Liste', 'Funktion-des-Browsers', 'ohne-Skript', 'Element-mit-dem-Namen', 'unbekannt'])
def test_what_is_not_there_is_said_and_never_called(play, name):
    """``eval`` und ``alert`` gibt es im Browser, gerufen werden sie nicht: Es zählt die Liste. Was in ihr steht und fehlt (``gone``), hat ein Skript nicht mitgebracht – unter dem Namen
    findet der Browser dann höchstens das Element mit dieser ``id`` (``taken``). Ein Formular geht so nicht hinaus."""
    out = play(f"""
        window.alert = text => log.push(text); window.eval = text => log.push(text);
        const form = window.taken = put('form', 'taken', {{'data-submit': ['{name}', '1 + 1']}}), sent = {{}};
        document.addEventListener('submit', event => log.push('abgeschickt'));
        try {{ fire('submit', form, {{preventDefault() {{ out.held = true; }}}}); }} catch (error) {{ out.error = error.message; }}
        out.shown = message();""")
    assert out['log'] == [] and out['held'] and out['error'] == f'Keine Funktion {name}' and out['shown'] == INCOMPLETE


@NO_NODE
def test_a_script_that_does_not_load_is_said_once_the_page_stands(play):
    out = play("""
        const script = document.createElement('script'), picture = document.createElement('img');
        document.body.append(script, picture);
        document.readyState = 'complete';
        fire('error', picture); out.picture = message();
        document.readyState = 'interactive';
        fire('error', script); out.loading = message();
        appMsg('Gespeichert.', 'success'); fireWindow('load'); out.loaded = message();                    // die Meldung aus der Adresse kommt vorher
        $('app_msg').textContent = ''; document.readyState = 'complete';
        fire('error', script); out.later = message();
        const shown = []; window.appMsg = undefined; window.alert = text => shown.push(text);
        fire('error', script); out.alone = shown;""")
    assert (out['picture'], out['loading'], out['loaded'], out['later'], out['alone']) == ('', '', INCOMPLETE, INCOMPLETE, [INCOMPLETE])


@NO_NODE
@pytest.mark.parametrize('there', [True, False], ids=['mit', 'ohne'])
def test_without_events_js_no_form_leaves(tmp_path, server_port, auto_login, there):
    """„Bestand leeren“, einmal so, als hätte sich ``events.js`` nicht laden lassen: Niemand fragt, also schickt ``app.js`` auch nichts hinaus."""
    out = use_page(tmp_path, server_port, '/miscellaneous', f"""
        const form = document.querySelectorAll('form').find(form => form.getAttribute('action') === '/data/reset');
        named('confirm_word').value = 'falsches Wort';
        if (!{json.dumps(there)}) {{ window.APP_ACTIONS = undefined; form.removeAttribute('data-submit'); }}
        await submit(form); out.shown = message();""")
    if there:
        assert out['left'].startswith('/miscellaneous?') and len(out['confirmed']) == 1
    else:
        assert 'left' not in out and 'confirmed' not in out and out['shown'] == 'Die Seite ist nicht vollständig geladen. Bitte neu laden.'


@NO_NODE
@pytest.mark.parametrize('action, question, users, automatic', [
    ('/users/delete', 'Benutzer bob wirklich löschen? Die Buchungsdaten bleiben auf der Festplatte erhalten.', {'admin'}, None),
    ('/users/auto-login', 'Automatische Anmeldung für admin einschalten? Wer diese Adresse erreicht, arbeitet dann ohne Passwort als Administrator.', {'admin', 'bob'}, 'admin'),
], ids=['Benutzer löschen', 'automatische Anmeldung'])
@pytest.mark.parametrize('agreed', [True, False], ids=['ja', 'nein'])
def test_a_form_without_a_token_of_its_own_gets_it_after_the_question(tmp_path, server_port, agreed, action, question, users, automatic):
    installation.set_up(auto_login=False, users=[('bob', False)])
    cookie = {'Cookie': f'session={auth.create_session("admin")}'}
    page = get(server_port, '/users', cookie).text
    assert markup_problems(page) == [] and 'csrf' not in form_fields(page, action)

    out = use_page(tmp_path, server_port, '/users', f"""
        await submit(document.querySelectorAll('form').find(form => form.getAttribute('action') === '{action}'));""", headers=cookie, confirm=agreed)

    assert out['confirmed'] == [question] and ('left' in out) == agreed
    assert {name for name, *_rest in auth.list_users()} == (users if agreed else {'admin', 'bob'}) and userctx.get_auto_login() == (automatic if agreed else None)


def test_without_any_script_the_server_refuses_a_form_that_should_have_asked(server_port, auto_login):
    """Das Token dafür kommt aus ``app.js``; dass kein solches Formular ein eigenes trägt, prüft ``markup_problems`` auf jeder Seite."""
    page = get(server_port, '/miscellaneous').text
    form = form_fields(page, '/data/reset')
    assert list(form) == ['confirm_word']
    assert post(server_port, '/data/reset', headers={'Origin': own_origin(server_port)}, form={'confirm_word': CONFIRM_WORD}).status == 403
