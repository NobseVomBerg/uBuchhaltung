# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Hilfen, um erzeugte Seiten so zu lesen, wie ein Browser sie liest.

``Dom`` zerlegt HTML in Starttags mit Attributen (HTML-Entitäten aufgelöst) und den Text der
<script>-Elemente – ein ``</script>`` im Text beendet dort das Element, genau wie im Browser.
So lässt sich prüfen, ob ein Wert aus Adresse oder Datenbank den Aufbau einer Seite verändert
(zusätzliche Elemente, ein vorzeitig geschlossener Datenblock), statt nur nach Zeichenketten zu
suchen.

Die Skripte einer Seite stehen in Dateien (``static/js``), ihre Daten in einem JSON-Block davor (``pages.script``). ``inlined`` setzt beides so zusammen, wie der Browser es ausführt:
Danach lässt sich ein Skript samt Daten lesen oder in Node starten. ``script_file`` ist der Text einer Datei.
"""
import json
import pathlib
import re
from html.parser import HTMLParser

from server.pages import script_json

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / 'static' / 'js'
EVENTS_JS = (SCRIPTS / 'events.js').read_text(encoding='utf-8')
#: Was das HTML einer Seite aufrufen darf, und die Ereignisse dazu (``static/js/events.js``)
ACTIONS = re.findall(r"'(\w+)'", re.search(r'(?s)var APP_ACTIONS = \[(.*?)\n\];', EVENTS_JS)[1])
EVENTS = re.findall(r"'(\w+)'", re.search(r"\['click'.*?\]", EVENTS_JS)[0])


def script_file(name, section=None, **data):
    """Der Text eines Skripts der App: ``static/js/<name>.js``. ``data`` steht dort, wo das Skript seine Daten liest; mit ``section`` nur der Abschnitt unter ``// ── <section> ──``."""
    code = _with_data(name, script_json(data) if data else None)
    return code if section is None else re.split(r'(?m)^// ── ', code[code.index(f'// ── {section} ──'):], maxsplit=2)[1].split('\n', 1)[1]


def _with_data(name, data):
    code, reader = (SCRIPTS / f'{name}.js').read_text(encoding='utf-8'), f"JSON.parse(document.getElementById('{name}_data').textContent)"
    if data is None:
        return code
    assert code.count(reader) == 1, f'{name} liest keine Daten'
    return code.replace(reader, data)


def call(attrs, event='click'):
    """Was ein Element bei einem Ereignis tut (``pages.on``), lesbar wie ein Aufruf – ``linkPayment(12, this)``, ``appGo('/quote')`` –, oder ``None``."""
    if f'data-{event}' not in attrs:
        return None
    name, *values = json.loads(attrs[f'data-{event}'])
    marks = {'this': 'this', 'value': 'this.value', 'event': 'event'}

    def shown(value):
        if isinstance(value, dict) and '$' in value:
            return marks[value['$']]
        return f"'{value}'" if isinstance(value, str) and "'" not in value else json.dumps(value, ensure_ascii=False)
    return f"{name}({', '.join(map(shown, values))})"


def calls(page, event='click'):
    """Alle Aufrufe einer Seite bei diesem Ereignis, in ihrer Reihenfolge (``call``)."""
    return [call(attrs, event) for _tag, attrs in Dom(page).tags if f'data-{event}' in attrs]


def script_names(page):
    """Die Skriptdateien, die eine Seite einbindet, in ihrer Reihenfolge – ohne ``events.js``, das im Kopf jeder Seite für den PC steht."""
    return [name for name in re.findall(r'<script src="/js/(\w+)\.js\?v=[^"]*"></script>', page) if name != 'events']


def inlined(page):
    """Die Seite mit dem Text ihrer Skripte an der Stelle, an der sie eingebunden sind; die Daten aus dem Block davor stehen dort, wo das Skript sie liest."""
    def text(found):
        block, data, name = found.groups()
        assert block in (None, name), f'{name}: Daten für {block}'
        return '<script>\n' + _with_data(name, data) + '</script>'
    return re.sub(r'(?:<script type="application/json" id="(\w+)_data">([^<]*)</script>\n)?<script src="/js/(\w+)\.js\?v=[^"]*"></script>', text, page)


def expanded(page):
    """Die Seite, als wäre in der Buchungsliste jede Zeile aufgeklappt: Alle Teilbuchungen stehen als Text am Ende der Tabelle (``pages_transactions.CHILD_ROWS``), und das
    Skript stellt beim Aufklappen die einer Zeile unter sie. Was für eine Seite gilt – maskiert, heil im Aufbau –, gilt so auch für sie."""
    found = re.search(r"<script type='text/html'>(.*?)</script>", page, re.S)
    if found is None:
        return page
    below = {}
    for child, group in re.findall(r"(<tr class='child-row' data-parent-group='([^']*)'>.*?</tr>)", found[1], re.S):
        below[group] = below.get(group, '') + child
    assert sum(map(len, below.values())) == len(found[1]), 'der Text enthält mehr als Teilbuchungen'
    page = re.sub(r"<tr class='transaction-row[^>]* data-group-id='([^']*)'.*?</tr>", lambda row: row[0] + below.pop(row[1]), page[:found.start()] + page[found.end():], flags=re.S)
    assert not below and "<script type='text/html'>" not in page, 'eine Teilbuchung ohne Zeile oder ein zweiter Text'
    return page


class Dom(HTMLParser):
    """Starttags mit Attributen und der Text der <script>-Elemente im Rumpf einer Seite (die Zeilen der Buchungsliste aufgeklappt, ``expanded``, die Skripte an ihrer Stelle, ``inlined``)."""

    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.tags, self.scripts, self._in_script, self._in_head = [], [], False, False
        self.feed(expanded(inlined(text)))
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self._in_head = tag == 'head' or self._in_head
        if tag == 'script' and not self._in_head:
            self._in_script = True
            self.scripts.append('')

    def handle_endtag(self, tag):
        self._in_head = self._in_head and tag != 'head'
        if tag == 'script':
            self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self.scripts[-1] += data

    @property
    def names(self):
        return [tag for tag, _ in self.tags]

    def one(self, tag, **attrs):
        """Attribute des einzigen Elements ``tag`` mit diesen Attributwerten."""
        found = [a for t, a in self.tags if t == tag and all(a.get(k) == v for k, v in attrs.items())]
        assert len(found) == 1, f'{tag} {attrs}: {len(found)} Treffer'
        return found[0]

    def all(self, tag):
        return [a for t, a in self.tags if t == tag]


class _Forms(HTMLParser):
    """Die Formulare einer Seite als ``[Adresse, Felder, heil]``. ``Felder``: ``[(Name, Wert)]``, wie der Browser sie abschickt – nur, was im Element des Formulars
    steht. Schließt ein ``</div>`` den Kasten, in dem das Formular beginnt, endet es dort (``heil`` ist dann falsch): Spätestens wenn der Stift die Seite
    einsetzt (``innerHTML``), gehören die Felder dahinter nicht mehr dazu."""

    BLOCKS = ('div', 'form', 'table', 'section', 'fieldset', 'details')

    def __init__(self, page):
        super().__init__(convert_charrefs=True)
        self.forms, self._open, self._form, self._select, self._option, self._area = [], [], None, None, None, None
        self.feed(page)
        self.close()

    def _add(self, name, value):
        if self._form is not None and name:
            self._form[1].append((name, value))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in self.BLOCKS:
            self._open.append(tag)
        if tag == 'form':
            self._form = [attrs.get('action'), [], True]
            self.forms.append(self._form)
        elif tag == 'select':
            self._select = (attrs.get('name') if 'disabled' not in attrs else None, [])
        elif tag == 'option' and self._select:
            self._option = [attrs.get('value'), 'selected' in attrs, '']
        elif tag == 'textarea':
            self._area = [attrs.get('name') if 'disabled' not in attrs else None, '']
        elif tag == 'input' and 'disabled' not in attrs:
            kind = (attrs.get('type') or 'text').lower()
            if kind not in ('submit', 'button', 'reset', 'image', 'file') and (kind not in ('checkbox', 'radio') or 'checked' in attrs):
                self._add(attrs.get('name'), attrs.get('value') or ('on' if kind in ('checkbox', 'radio') else ''))

    def handle_data(self, data):
        if self._option:
            self._option[2] += data
        elif self._area:
            self._area[1] += data

    def handle_endtag(self, tag):
        if tag == 'option' and self._option:
            value, chosen, text = self._option
            self._select[1].append((' '.join(text.split()) if value is None else value, chosen))
            self._option = None
        elif tag == 'select' and self._select:
            (name, options), self._select = self._select, None
            if options:
                self._add(name, ([value for value, chosen in options if chosen] or [options[0][0]])[-1])
        elif tag == 'textarea' and self._area:
            (name, text), self._area = self._area, None
            self._add(name, text)
        elif tag in self._open:
            while (closed := self._open.pop()) != tag:
                if closed == 'form' and self._form:
                    self._form[2], self._form = False, None
            if tag == 'form':
                self._form = None


def form_fields(page, action):
    """Die Felder des einen Formulars mit dieser Adresse, wie der Browser sie nach dem Einsetzen durch den Stift abschickte: ``{Name: [Werte]}``."""
    (fields,) = [fields for address, fields, _whole in _Forms(page).forms if address == action]
    return {name: [value for other, value in fields if other == name] for name, _value in fields}


def torn_forms(page):
    """Die Adressen der Formulare, die in einem anderen Element enden, als sie beginnen."""
    return [address for address, _fields, whole in _Forms(page).forms if not whole]


class _Markup(HTMLParser):
    """Was am Aufbau einer Seite nicht stimmt (``problems``): ein Endtag ohne Anfang, eines, das ein noch offenes Element mitschließt, ein Element, das niemand schließt, eine
    ``id``, die zweimal vorkommt, Skript im Quelltext, in einem Attribut (``onclick``) oder in einer Adresse (``javascript:``) statt in einer Datei der App (``pages.script``; Daten
    stehen als JSON in der Seite), ein Aufruf (``pages.on``), den ``events.js`` nicht kennt oder dessen Funktion auf der Seite fehlt, und ein Formular, das erst fragt, mit einem eigenen Token (es kommt
    aus ``app.js``: Lädt kein Skript, fragt niemand, und der Server lehnt das Formular ab). Wo HTML das Endtag freistellt
    (``OPTIONAL``) und bei Elementen ohne Inhalt (``VOID``) fehlt nichts."""

    VOID = ('area', 'base', 'br', 'col', 'hr', 'img', 'input', 'link', 'meta', 'source', 'wbr')
    OPTIONAL = ('html', 'head', 'body', 'li', 'p', 'option', 'tr', 'td', 'th', 'thead', 'tbody', 'tfoot', 'dt', 'dd', 'colgroup', 'optgroup')

    def __init__(self, page):
        super().__init__(convert_charrefs=True)
        self.problems, self._open, self._ids, self._calls, self._asks = [], [], set(), set(), False
        self.feed(expanded(page))
        self.close()
        self.problems += [f'{name} steht nicht in events.js' for name in sorted(self._calls - set(ACTIONS))]
        if self._calls and '<html' in page and '/js/events.js' not in page:
            self.problems.append('events.js fehlt')
        if '/js/events.js' in page:                                                          # eine ganze Seite: Ihre Skripte müssen haben, was sie ruft
            there = set(re.findall(r'(?m)^(?:async )?function (\w+)\(', '\n'.join(map(script_file, script_names(page)))))
            self.problems += [f'{name} fehlt in den Skripten der Seite' for name in sorted(self._calls & set(ACTIONS) - there)]
        self.problems += [f'<{tag}> bleibt offen' for tag in self._open if tag not in self.OPTIONAL]

    def handle_startendtag(self, tag, attrs):
        self._note(tag, attrs)

    def handle_starttag(self, tag, attrs):
        self._note(tag, attrs)
        if tag == 'script':
            self._note_script(dict(attrs))
        if tag not in self.VOID:
            self._open.append(tag)

    def _note_script(self, attrs):
        if 'src' in attrs:
            name = re.fullmatch(r'/js/(\w+)\.js\?v=[\d.]+', attrs['src'])
            if not (name and (SCRIPTS / f'{name[1]}.js').is_file()):
                self.problems.append(f'Skript {attrs["src"]} gehört nicht zur App')
        elif attrs.get('type') != 'application/json':
            self.problems.append('Skript im Quelltext')

    def _note(self, tag, attrs):
        if tag == 'form':
            self._asks = 'data-submit' in dict(attrs)
        elif self._asks and dict(attrs).get('name') == 'csrf':
            self.problems.append('Formular mit Rückfrage trägt sein Token selbst')
        for name, value in attrs:
            if name.startswith('on') or (value or '').strip().lower().startswith('javascript:'):
                self.problems.append(f'Skript im Attribut {name}')
            elif name.removeprefix('data-') in EVENTS and name.startswith('data-'):
                self._calls.add(json.loads(value)[0])
        name = dict(attrs).get('id')
        if name and name in self._ids:
            self.problems.append(f'id {name} steht zweimal da')
        self._ids.add(name)

    def handle_endtag(self, tag):
        if tag not in self._open:
            self.problems.append(f'</{tag}> ohne Anfang')
            return
        while (closed := self._open.pop()) != tag:
            if closed not in self.OPTIONAL:
                self.problems.append(f'</{tag}> schließt <{closed}> mit')


def markup_problems(page):
    """Was am Aufbau einer Seite nicht stimmt, jede Art einmal (``_Markup``)."""
    return list(dict.fromkeys(_Markup(page).problems))


def footer_function(name):
    """Der Quelltext einer Funktion aus dem Grundskript jeder Seite (``app.js``) – für Prüfstände, die nur das Skript eines Bereichs ausführen."""
    script = script_file('app')
    start = script.index(f'function {name}(')
    return script[start:script.index('\n}\n', start) + 3]


def data_block(dom, name):
    """Die Daten eines Skripts (``const <name> = {…};``, ``inlined``) oder ein Wert daraus (``const {<name>, …} = …``, ``var <name> = WT_DATA.<Schlüssel>``) als Python-Wert."""
    for script in dom.scripts:
        blocks = {title: json.loads(data) for title, data in re.findall(r'^(?:const|var) (\w+) = (\{.*\});$', script, re.M) if data.startswith('{"')}
        if name in blocks:
            return blocks[name]
        for title, data in blocks.items():
            if re.search(rf'^const \{{[^}}]*\b{name}\b[^}}]*\}} = {title};$', script, re.M):
                return data[name]
            if found := re.search(rf'^var (?:.*, )?{name} = {title}\.(\w+)[,;]', script, re.M):
                return data[found[1]]
    raise AssertionError(f'keine Daten {name}')


def data_line(script):
    """Die Zeile eines Skripts, die seine Daten liest (``const INVOICE_DATA = {…};``, ``inlined``) – vor einzelnen Funktionen, die ein Prüfstand herauslöst."""
    return re.search(r'^(?:const|var) \w+_DATA = .*\n', script, re.M)[0]


def shown_message(page):
    """Die Meldung, die der Server der Seite mitgibt (``pages.message``): ``[Text, Art]``, dahinter ``True``, wenn sie stehen bleibt; ohne Meldung ``None``."""
    dom = page if isinstance(page, Dom) else Dom(page)
    scripts = dom.all('script')[-len(dom.scripts):] if dom.scripts else []                 # ohne das im Kopf
    notes = [script for attrs, script in zip(scripts, dom.scripts) if 'data-message' in attrs]
    assert len(notes) <= 1, f'{len(notes)} Meldungen in der Seite'
    if not notes:
        return None
    text, kind, stay = json.loads(notes[0])
    return [text, kind, *[True] * stay]


def shown_hint(page):
    """Der Hinweis, den der Server der Seite mitgibt und der stehen bleibt, oder ``None``."""
    text, *rest = shown_message(page) or [None]
    return text if rest == ['info', True] else None


def without_mask_fields(page):
    """Die Seite ohne die Kennung ihrer Maske (bei jedem Aufruf neu) und ohne deren Änderungsstand (``server/masks.py``): So lassen sich zwei sonst gleiche Seiten vergleichen."""
    return re.sub(r'(<input type="hidden" (?:name|id)="(?:mask_id|loaded_state)" value=")[0-9a-f]{32}', r'\1', page)


def assert_same_structure(hostile, benign):
    """Der Aufbau der Seite hängt nicht vom feindlichen Wert ab: dieselben Elemente in
    derselben Reihenfolge, dieselbe Zahl <script>-Blöcke, dieselben Aufrufe (``pages.on``), kein
    Ereignis-Attribut und keine zusätzlichen Elemente, die Code nachladen könnten."""
    a, b = Dom(hostile), Dom(benign)
    assert a.names == b.names, 'durch den Wert sind Elemente hinzugekommen oder weggefallen'
    assert len(a.scripts) == len(b.scripts)
    called = [[json.loads(value)[0] for _tag, attrs in dom.tags for name, value in attrs.items() if name.startswith('data-') and name[5:] in EVENTS] for dom in (a, b)]
    assert called[0] == called[1] and not [(tag, name) for tag, attrs in a.tags for name in attrs if name.startswith('on')]
    dangerous = ('img', 'iframe', 'svg', 'object', 'embed', 'link', 'meta', 'base')
    assert [t for t in a.names if t in dangerous] == [t for t in b.names if t in dangerous]


def unmarked_choices(page):
    """Die Felder einer Seite, deren Wechsel sie neu lädt, ohne die Marke ``data-shown`` – Name oder ID, in der Reihenfolge der Seite. „Lädt neu“ heißt: Die Funktion, die der
    Wechsel ruft, setzt die Adresse, schickt ihr Formular ab oder ruft eine, die das tut."""
    dom = Dom(page)
    bodies = [body for script in dom.scripts for body in re.split(r'(?=\bfunction \w+\()', script)]
    functions = {body.split('(')[0].split()[1]: body for body in bodies if body.startswith('function ')}
    loaders = {name for name, body in functions.items() if 'location.href = ' in body or '.form.submit()' in body}
    loaders |= {name for name, body in functions.items() if set(re.findall(r'(\w+)\(', body)) & loaders}
    return [attrs.get('id') or attrs.get('name') for tag, attrs in dom.tags if tag in ('select', 'input') and 'data-shown' not in attrs
            and 'data-change' in attrs and json.loads(attrs['data-change'])[0] in loaders]
