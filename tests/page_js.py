# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Eine ausgelieferte Seite bedienen, ohne Browser: ihr HTML als kleines DOM (``tests/js_dom.py``) in Node, ihre Skripte unverändert, ihre Anfragen
an den echten Server.

``use_page(tmp_path, port, path, program)`` holt die Seite, holt ihre Skripte und führt sie aus, meldet ``DOMContentLoaded`` und lässt dann ``program`` laufen – den
Rumpf einer ``async``-Funktion, die die Seite bedient und in ``out`` ablegt, was geprüft wird. Zurück kommt ``out``. Das Programm kennt neben allem, was die
Skripte der Seite global anlegen:

* ``$(id)`` – ein Element; ``named(name)`` – das erste Feld mit diesem Namen;
* ``set(feld, …werte)`` – der Nutzer trägt nacheinander diese Werte ein (``feld``: Element oder ID); nach jedem kommen ``input`` und ``change``, wie sie ein
  Datumsfeld schon während des Tippens meldet;
* ``type(feld, …werte)`` – wie ``set``, aber getippt: vor jedem Wert kommt ein Tastendruck; ``enter(feld)`` – die Eingabetaste darin; ``press(ziel)`` – der Zeiger
  drückt auf dieses Element; ``leave(feld, nächstes)`` – das Feld verliert den Fokus (an ``nächstes``, sonst an nichts);
* ``traverse(adresse)`` – „Zurück“ oder „Vor“ zu einem Eintrag, den die Seite selbst in den Verlauf geschrieben hat;
* ``pick(name, wert)`` – der Nutzer wählt einen Knopf einer Gruppe;
* ``fields(formular)`` – was das Formular schickte: ``{Name: Wert}`` aller Felder, die ihm gehören und nicht gesperrt sind;
* ``await submit(formular, knopf)`` – abschicken (mit diesem Knopf) und warten, bis alle Anfragen beantwortet sind. Schickt die Seite nicht selbst, wird sie
  verlassen: ``out.left`` ist dann die Adresse, bei der ein Browser ankäme (``out.native``, wenn ihr Skript das Formular selbst so abschickt). Verlässt ihr Skript die
  Seite, steht das Ziel in ``out.went``; lädt es sie neu, zählt ``out.reloaded``;
* ``asked()`` – der Text der offenen Rückfrage, ``null`` ohne eine; ``agree()`` – ihr „OK“;
* ``message()`` – der Text der Meldung am Seitenrand; ``out.posts`` – die abgeschickten Anfragen (Adresse, Felder);
* ``beforeScript`` – eine Funktion, die das Programm setzen kann: Sie läuft vor jedem Skript, das ein Skript nachlädt, mit dessen Adresse. Wirft sie, ließ es sich nicht laden;
* ``click(ziel, tasten)`` – ein Klick auf dieses Element (etwa mit ``{ctrlKey: true}``); ``fetched()`` – die Adressen, die ihre Skripte bis dahin geholt haben; ``out.sent`` –
  wohin ein Formular ging, das ein Skript selbst gebaut hat (``appPost``).

Markup setzt ein Skript nie direkt ein (``innerHTML = …`` wirft, ``tests/js_dom.py``). Fertiges HTML des Servers – eine Antwort oder ein Datenblock der Seite (``<script type="text/html">``)
– liest es mit ``DOMParser`` und holt die Knoten mit ``document.importNode`` herüber. Skripte darin laufen nicht; eines, das mit ``createElement`` entsteht und eingesetzt wird, läuft,
sobald es geladen ist. Skript im Quelltext der Seite oder in einem Attribut ist ein Fehler: Es steht in Dateien (``static/js``), und was ein Element tut, nennt ``pages.on``.

Ein Feld gehört wie im Browser dem Formular, das beim Lesen offen war – auch außerhalb seines Teilbaums. Zahl-, Datums- und Uhrzeitfelder verwerfen, was sie
nicht lesen; eine Auswahl ohne passenden Eintrag ist leer und wird nicht mitgeschickt. Ohne Node überspringt ``NO_NODE`` den Test.
"""
import json
import shutil
import subprocess
from html.parser import HTMLParser

import pytest

from tests.http_client import get, own_origin
from tests.js_dom import MINI_DOM_JS

NODE = shutil.which('node')
NO_NODE = pytest.mark.skipif(NODE is None, reason='Node.js nicht installiert – die Prüfungen am Server laufen trotzdem')

_VOID = {'area', 'br', 'col', 'hr', 'img', 'input', 'link', 'meta'}
_CONTROLS = {'input', 'select', 'textarea', 'button'}

_HARNESS = r"""
const vm = require('vm');
const scenario = JSON.parse(require('fs').readFileSync(process.argv[2], 'utf8'));
const out = {posts: [], went: [], errors: []}, fetched = [];
const document = new MiniDocument(), scripts = [], captured = {}, windowListeners = {}, open = new Set();
const plainListen = document.addEventListener.bind(document);
document.addEventListener = (type, listener, capture) => (capture ? (captured[type] = captured[type] || []).push(listener) : plainListen(type, listener));

const READABLE = {number: /^-?\d+(\.\d+)?$/, date: /^\d{4,6}-\d\d-\d\d$/, time: /^\d\d:\d\d(:\d\d)?$/};
const forms = [], owners = new Map();                         // die Formulare der Seite; Feld -> Nummer des Formulars, dem es gehört
const allControls = () => [...document.body.descendants()].filter(node => ['input', 'select', 'textarea', 'button'].includes(node.localName));
const ownerOf = control => forms[owners.get(control)] || control.closest('form');
const attribute = (element, name) => Object.defineProperty(element, name, {configurable: true, get: () => element.getAttribute(name) || '', set: value => element.setAttribute(name, value)});

function asControl(element) {
  attribute(element, 'name');
  if (element.localName === 'button') Object.defineProperty(element, 'type', {get: () => element.getAttribute('type') || 'submit'});
  Object.defineProperty(element, 'formAction', {get: () => new URL(element.getAttribute('formaction') || '', scenario.base).href});
  element.readOnly = element.hasAttribute('readonly');
  if (element.localName === 'select') {
    const options = () => [...element.descendants()].filter(node => node.localName === 'option');
    const valueOf = option => (option.hasAttribute('value') ? option.getAttribute('value') : option.textContent);
    let chosen = options().findLastIndex(option => option.hasAttribute('selected'));
    if (chosen < 0) chosen = options().length ? 0 : -1;
    Object.defineProperty(element, 'value', {configurable: true, get: () => (chosen < 0 ? '' : valueOf(options()[chosen])),
                                             set: value => { chosen = options().findIndex(option => valueOf(option) === String(value)); }});
    element.shown = () => (chosen < 0 ? null : options()[chosen].textContent);
    options().forEach(option => {
      Object.defineProperty(option, 'defaultSelected', {get: () => option.hasAttribute('selected')});
      Object.defineProperty(option, 'selected', {get: () => options()[chosen] === option, set: on => { if (on) chosen = options().indexOf(option); else if (options()[chosen] === option) chosen = 0; }});
      Object.defineProperty(option, 'value', {get: () => valueOf(option)});
      Object.defineProperty(option, 'text', {get: () => option.textContent.trim()});
    });
    Object.defineProperty(element, 'options', {get: options});
    Object.defineProperty(element, 'selectedIndex', {get: () => chosen});
    Object.defineProperty(element, 'selectedOptions', {get: () => options().slice(chosen, chosen + 1)});
    return;
  }
  const readable = READABLE[element.type];
  const lines = text => (element.localName === 'textarea' ? text.replace(/\r\n?/g, '\n') : text.replace(/[\r\n]/g, ''));        // ein einzeiliges Feld verliert jeden Umbruch
  let value = lines(element.localName === 'textarea' ? element.textContent : element.getAttribute('value') || '');
  Object.defineProperty(element, 'value', {configurable: true, get: () => value, set: next => { value = next === null ? '' : lines(String(next)); if (readable && !readable.test(value)) value = ''; }});
  Object.defineProperty(element, 'defaultValue', {get: () => (element.localName === 'textarea' ? element.textContent : element.getAttribute('value') || '')});
  Object.defineProperty(element, 'defaultChecked', {get: () => element.hasAttribute('checked')});
  // Pflicht, Grenzen und Schrittweite (vom Vorgabewert aus gezählt) wie im Browser; seine Sprechblase steht in out.reported
  element.checkValidity = () => {
    const limit = name => element.getAttribute(name), decimals = text => (text.split('.')[1] || '').length;
    if (value === '') return !element.hasAttribute('required');
    if ((limit('min') && value < limit('min') && element.type === 'date') || (limit('max') && value > limit('max') && element.type === 'date')) return false;
    if (element.type !== 'number' || limit('step') === 'any') return true;
    const digits = Math.max(decimals(value), decimals(element.defaultValue), decimals(limit('step') || '1')), whole = text => Math.round(Number(text) * 10 ** digits);
    return (whole(value) - whole(element.defaultValue || '0')) % whole(limit('step') || '1') === 0;
  };
  element.reportValidity = () => { const fine = element.checkValidity(); if (!fine) out.reported = [...(out.reported || []), element.id || element.name]; return fine; };
  let checked = element.hasAttribute('checked');
  Object.defineProperty(element, 'checked', {configurable: true, get: () => checked, set: on => {
    checked = !!on;
    if (checked && element.type === 'radio') allControls().forEach(other => { if (other !== element && other.type === 'radio' && other.name === element.name) other.checked = false; });
  }});
}

['focus', 'blur', 'scrollIntoView'].forEach(name => { MiniElement.prototype[name] = () => {}; });
function grow(parent, node) {
  if (typeof node === 'string') { parent.append(document.createTextNode(node)); return; }
  const element = document.createElement(node.tag);
  for (const [name, value] of node.attrs) element.setAttribute(name, value === null ? '' : value);
  element.cloneNode = () => { const holder = document.createElement('div'); grow(holder, node); const copy = holder.children[0]; copy.remove(); return copy; };
  Object.defineProperty(element, 'hidden', {get: () => element.hasAttribute('hidden'), set: on => (on ? element.setAttribute('hidden', '') : element.removeAttribute('hidden'))});
  parent.append(element);
  if (node.tag === 'script') {
    element.append(...node.children);
    if (element.hasAttribute('src')) scripts.push(element.getAttribute('src'));
    else if (!element.getAttribute('type')) throw new Error('Skript im Quelltext der Seite: ' + element.textContent.slice(0, 80));         // sonst Daten
    return;
  }
  if (node.tag === 'meta') attribute(element, 'content');
  if (node.tag === 'form') {
    forms.push(element);
    attribute(element, 'action'); attribute(element, 'method');
    Object.defineProperty(element, 'elements', {get: () => {
      const own = allControls().filter(control => ownerOf(control) === element);
      own.forEach(control => { if (control.name && !(control.name in own)) own[control.name] = control; });
      return own;
    }});
    element.submit = () => { out.native = true; };             // das Skript schickt das Formular ohne sich selbst ab: Der Browser verlässt die Seite
  }
  node.children.forEach(child => grow(element, child));
  if (node.owner !== null) owners.set(element, node.owner);
  if (['input', 'select', 'textarea', 'button'].includes(node.tag)) asControl(element);
  for (const [name, value] of node.attrs) if (name.startsWith('on') || (value || '').startsWith('javascript:')) throw new Error('Skript im Attribut ' + name + ': ' + value);
}

// ── Markup vom Server ────────────────────────────────────────────────────────
const NAMED = {amp: '&', lt: '<', gt: '>', quot: '"', nbsp: '\u00a0', rarr: '→', uarr: '↑', darr: '↓', ndash: '–', middot: '·', times: '×'};
const decoded = text => text.replace(/&(?:#(\d+)|#x([0-9a-f]+)|(\w+));/gi, (all, number, hex, name) => {
  if (!number && !hex && !(name in NAMED)) throw new Error('Zeichen unbekannt: ' + all);
  return name ? NAMED[name] : String.fromCodePoint(number ? Number(number) : parseInt(hex, 16));
});
function readMarkup(text) {                                    // derselbe Baum wie ``_Tree``
  const roots = [], stack = [], token = /<!--[\s\S]*?-->|<!doctype[^>]*>|<(\/?)([a-z][a-z0-9]*)((?:\s+[^\s=>\/]+(?:=(?:"[^"]*"|'[^']*'|[^\s"'>]+))?)*)\s*\/?>/gi;
  let at = 0, found, form = null, count = forms.length;
  const add = node => (stack.length ? stack[stack.length - 1].children : roots).push(node);
  const close = tag => { while (stack.some(node => node.tag === tag)) if (stack.pop().tag === tag) break; };
  while ((found = token.exec(text))) {
    if (found.index > at) add(decoded(text.slice(at, found.index)));
    at = token.lastIndex;
    const tag = (found[2] || '').toLowerCase();
    if (!tag) continue;
    if (found[1]) { close(tag); if (tag === 'form') form = null; continue; }
    const attrs = [...(found[3] || '').matchAll(/([^\s=]+)(?:=(?:"([^"]*)"|'([^']*)'|(\S+)))?/g)].map(([, name, a, b, c]) => [name.toLowerCase(), decoded(a ?? b ?? c ?? '')]);
    const node = {tag, attrs, children: [], owner: ['input', 'select', 'textarea', 'button'].includes(tag) ? form : null};
    add(node);
    if (tag === 'form') form = count++;
    if (VOID_TAGS.has(tag)) continue;
    if (['script', 'style', 'textarea', 'title'].includes(tag)) {
      const end = text.toLowerCase().indexOf('</' + tag, at), raw = text.slice(at, end);
      if (raw) node.children.push(['script', 'style'].includes(tag) ? raw : decoded(raw));
      token.lastIndex = at = text.indexOf('>', end) + 1;
    } else stack.push(node);
  }
  if (at < text.length) add(decoded(text.slice(at)));
  return roots;
}
const foreign = new WeakSet();                                 // Knoten aus einem ``DOMParser``: Ihre Ereignis-Attribute wirken erst nach ``importNode``
const append = MiniElement.prototype.append;
MiniElement.prototype.append = function (...nodes) {
  if (!foreign.has(this) && nodes.some(node => foreign.has(node))) throw new Error('Knoten aus einem anderen Dokument: erst importNode');
  append.apply(this, nodes);
};
const everyNode = node => [node, ...(node.childNodes || []).flatMap(everyNode)];
class DOMParser {
  parseFromString(text) {
    const parsed = new MiniDocument();
    foreign.add(parsed.body);
    readMarkup(text).forEach(node => grow(parsed.body, node));
    everyNode(parsed.body).forEach(node => foreign.add(node));
    return parsed;
  }
}
document.importNode = (node, deep) => {                        // im Browser eine Kopie; das andere Dokument braucht hier niemand mehr
  if (!deep) throw new Error('importNode ohne Inhalt');
  node.remove();
  everyNode(node).forEach(each => foreign.delete(each));
  return node;
};
MiniElement.prototype.after = function (...nodes) {
  const holder = this.parentNode, next = holder.childNodes[holder.childNodes.indexOf(this) + 1];
  nodes.forEach(node => holder.insertBefore(node, next));
};
const create = document.createElement.bind(document);
document.createElement = tag => {                              // ein Formular, das ein Skript baut und abschickt (``appPost``): Der Browser verlässt die Seite
  const element = create(tag);
  if (element.localName === 'form') element.submit = () => { out.native = true; out.sent = pathOf(element.action); };
  return element;
};
MiniElement.prototype.replaceWith = function (node) {
  this.parentNode.insertBefore(node, this);
  this.remove();
  if (node.localName === 'script' && node.async !== false) throw new Error('Skript ohne async = false: In welcher Reihenfolge es läuft, wäre Zufall');
  if (node.localName !== 'script') return;
  const run = loading.then(() => { if (sandbox.beforeScript) sandbox.beforeScript(node.src); return execute(node.src); }).then(() => node.onload && node.onload(), error => { if (!node.onerror) throw error; node.onerror(error); });
  loading = run; open.add(run); run.finally(() => open.delete(run));
};
// Skripte kommen vom Server und laufen nacheinander – auch die der Maske, die der Stift einsetzt: erst nach dem Code, der sie einsetzt
let loading = Promise.resolve();
async function execute(src) {
  const answer = await fetch(new URL(src, scenario.base), {headers: scenario.headers});
  if (!answer.ok) throw new Error(src + ': ' + answer.status);
  vm.runInContext(await answer.text(), context, src);
}
Object.defineProperty(MiniElement.prototype, 'nextElementSibling', {get() { const all = this.parentNode.children; return all[all.indexOf(this) + 1] || null; }});
Object.defineProperty(MiniElement.prototype, 'cellIndex', {get() { return this.parentNode.children.indexOf(this); }});
Object.defineProperty(MiniElement.prototype, 'title', {get() { return this.getAttribute('title') || ''; }, set(text) { this.setAttribute('title', text); }});

const successful = form => allControls().filter(control => ownerOf(control) === form && control.name && !control.disabled && !['submit', 'button'].includes(control.type)
  && control.localName !== 'button' && (!['radio', 'checkbox'].includes(control.type) || control.checked) && !(control.localName === 'select' && control.shown() === null));
class FormData {
  constructor(form) { this.pairs = form ? successful(form).map(control => [control.name, control.value]) : []; }
  append(name, value) { this.pairs.push([name, value]); }
  [Symbol.iterator]() { return this.pairs[Symbol.iterator](); }
}

const pathOf = url => { const address = new URL(url, scenario.base); return address.pathname + address.search; };
async function request(url, init = {}) {
  const headers = new Headers(init.headers || {});
  headers.set('Origin', scenario.base);
  for (const [name, value] of Object.entries(scenario.headers)) headers.set(name, value);
  if ((init.method || 'GET').toUpperCase() === 'GET') fetched.push(pathOf(url));
  if ((init.method || 'GET').toUpperCase() === 'POST') out.posts.push([pathOf(url), Object.fromEntries(new URLSearchParams(String(init.body || '')))]);
  const answer = await fetch(new URL(url, scenario.base), Object.assign({}, init, {headers})), body = await answer.arrayBuffer();     // samt Inhalt: settled() wartet darauf
  return Object.defineProperties(new Response(body.byteLength ? body : null, {status: answer.status, headers: answer.headers}),
                                 {url: {value: answer.url}, redirected: {value: answer.redirected}});
}
const tick = async () => { for (let i = 0; i < 6; i++) await new Promise(done => setImmediate(done)); };
async function settled() {
  await tick();
  while (open.size) { await Promise.allSettled([...open]); await tick(); }
}

function fire(type, target, extra = {}) {
  const path = [];
  for (let at = target; at; at = at.parentNode) path.push(at);
  if (path[path.length - 1] !== document) path.push(document);
  const event = Object.assign({type, target, bubbles: !['focus', 'blur'].includes(type), defaultPrevented: false, cancelBubble: false, composedPath: () => [...path],
                               preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.cancelBubble = true; }}, extra);
  (captured[type] || []).forEach(listener => listener(event));
  if (event.cancelBubble) return event;
  for (const holder of path) {
    for (const listener of (holder.listeners && holder.listeners[type]) || []) listener.call(holder, event);
    if (event.cancelBubble) break;
  }
  return event;
}

let here = scenario.path;                                         // die Adresse der Seite; pushState schreibt sie um
const location = {};
['search', 'pathname', 'hash'].forEach(part => Object.defineProperty(location, part, {get: () => new URL(here, scenario.base)[part]}));
Object.defineProperty(location, 'href', {get: () => scenario.base + here, set: url => out.went.push(pathOf(url))});
location.replace = url => { out.reloaded = (out.reloaded || 0) + 1; out.replaced = pathOf(url); };
const history = {state: null, pushState(state, _, url) { this.state = state; here = pathOf(url); }, replaceState(state) { this.state = state; }};
const element = field => (typeof field === 'string' ? document.getElementById(field) : field);
const sandbox = {
  document, location, history, console, Headers, Response, URL, URLSearchParams, FormData, DOMParser, AbortController, Promise, out, scenario, fire, settled,
  setTimeout: () => 0, clearTimeout: () => {},
  performance: {getEntriesByType: () => [{type: scenario.restored ? 'back_forward' : 'navigate'}]},
  confirm: text => { out.confirmed = [...(out.confirmed || []), text]; return scenario.confirm; },
  fetch: (url, init) => { const answer = request(url, init); open.add(answer); answer.finally(() => open.delete(answer)).catch(() => {}); return answer; },
  addEventListener: (type, listener) => (windowListeners[type] = windowListeners[type] || []).push(listener),
  fireWindow: (type, persisted = true) => (windowListeners[type] || []).forEach(listener => listener({type, persisted})),
  traverse: path => { here = path; sandbox.fireWindow('popstate'); },
  press: target => fire('pointerdown', element(target)),
  click: (target, keys = {}) => fire('click', element(target), keys),
  fetched: () => [...fetched],
  leave: (field, next = null) => { document.activeElement = element(next); fire('blur', element(field), {relatedTarget: element(next)}); },
  type: (field, ...values) => values.forEach(value => { fire('keydown', element(field), {key: '1'}); sandbox.set(field, value); }),
  enter: field => fire('keydown', element(field), {key: 'Enter'}),
  $: id => document.getElementById(id),
  named: name => allControls().find(control => control.name === name),
  set: (field, ...values) => values.forEach(value => { const target = element(field); target.value = value; fire('input', target); fire('change', target); }),
  pick: (name, value) => {
    const target = allControls().find(control => control.name === name && control.getAttribute('value') === value);
    target.checked = true; fire('input', target); fire('change', target);
  },
  fields: form => Object.fromEntries(new FormData(element(form))),
  message: () => (document.getElementById('app_msg') || {}).textContent,
  asked: () => (document.getElementById('app_confirm').style.display === 'flex' ? document.getElementById('app_confirm_text').textContent : null),
  agree: () => document.getElementById('app_confirm_ok').onclick(),
  submit: async (form, submitter = null) => {
    const target = element(form);
    if (!fire('submit', target, {submitter}).defaultPrevented) out.left = pathOf((await request(target.action, {method: 'POST', body: new URLSearchParams(new FormData(target))})).url);
    await settled();
  },
};
sandbox.window = sandbox;
const context = vm.createContext(sandbox);
scenario.tree.forEach(node => grow(document.body, node));
(async () => {
  for (const src of scripts) await execute(src);
  (document.listeners.DOMContentLoaded || []).forEach(listener => listener({type: 'DOMContentLoaded'}));
  if (scenario.restored) {
    Object.entries(scenario.restored).forEach(([id, value]) => { document.getElementById(id)[typeof value === 'boolean' ? 'checked' : 'value'] = value; });
    sandbox.fireWindow('pageshow', false);
  }
  await vm.runInContext('(async () => {' + scenario.program + '\n})()', context);
  await settled();
  process.stdout.write(JSON.stringify(out));
  process.exit(0);
})().catch(error => { process.stderr.write(String(error && error.stack)); process.exit(1); });
"""


class _Tree(HTMLParser):
    """HTML als Baum aus Texten und ``{'tag', 'attrs', 'children', 'owner'}``; ``owner`` ist die laufende Nummer des Formulars, dem ein Feld gehört."""

    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.roots, self._open, self._forms, self._form = [], [], 0, None
        self.feed(text)
        self.close()

    def _add(self, node):
        (self._open[-1]['children'] if self._open else self.roots).append(node)

    def handle_starttag(self, tag, attrs):
        node = {'tag': tag, 'attrs': [[name, value] for name, value in attrs], 'children': [], 'owner': self._form if tag in _CONTROLS else None}
        self._add(node)
        if tag == 'form':
            self._form = self._forms
            self._forms += 1
        if tag not in _VOID:
            self._open.append(node)

    def handle_endtag(self, tag):
        if tag == 'form':
            self._form = None
        if any(node['tag'] == tag for node in self._open):
            while self._open.pop()['tag'] != tag:
                pass

    def handle_data(self, data):
        self._add(data)


def use_page(tmp_path, port, path, program, headers=None, confirm=True, restored=None):
    """Die Seite ``path`` holen und mit ``program`` bedienen (siehe oben); ``headers`` begleitet jede Anfrage (die Anmeldung: ``{'Cookie': …}``), ``confirm``: die
    Antwort auf jede Rückfrage des Browsers (``window.confirm``; ihre Texte stehen in ``out.confirmed``); ``restored``: „Zurück“ hat die Seite neu geladen, und der Browser
    setzt nach dem Laden, vor ``pageshow``, diese Werte wieder ein (``{ID: Wert oder Haken}``)."""
    answer = get(port, path, headers=headers)
    assert answer.status == 200, (answer.status, answer.text[:200])
    scenario = {'tree': _Tree(answer.text).roots, 'path': path, 'base': own_origin(port), 'headers': headers or {}, 'program': program, 'confirm': confirm, 'restored': restored}
    harness, data = tmp_path / 'page_js.js', tmp_path / 'page_js.json'
    harness.write_text(MINI_DOM_JS + _HARNESS, encoding='utf-8')
    data.write_text(json.dumps(scenario), encoding='utf-8')
    done = subprocess.run([NODE, str(harness), str(data)], capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout)
