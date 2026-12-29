# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Kein toter Code: Was die App definiert, benutzt sie auch – nicht nur ein Test.

Ein Test an einer Funktion, die die App nie aufruft, prüft nichts, was jemand erlebt, und wer den Code liest, hält den Weg für einen benutzten. Braucht nur ein Test einen
Handgriff, steht er unter ``tests/`` (``tests/shortcuts.py``) und ruft dort den Baustein, den auch die App nimmt.

Gesucht wird nach Namen, nicht nach Aufrufen: Ein Name gilt als benutzt, sobald ihn der Code der App irgendwo außer an seiner Definition nennt (Kommentare und Zeichenketten zählen
nicht). Trägt eine zweite, benutzte Funktion denselben Namen, fällt die unbenutzte hier also nicht auf.

Umgekehrt nimmt auch niemand etwas, das es nicht (mehr) gibt.
"""
import ast
import collections
import io
import pathlib
import re
import tokenize

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP = [path for path in sorted(ROOT.rglob('*.py')) if (top := path.relative_to(ROOT).parts[0]) not in ('tests', 'tools', 'data') and not top.startswith('.')]
SOURCE = {path.relative_to(ROOT).as_posix(): path.read_text(encoding='utf-8') for path in APP}
TREE = {name: ast.parse(source) for name, source in SOURCE.items()}
STATIC = {path.name: path.read_text(encoding='utf-8') for path in sorted((ROOT / 'static').iterdir()) if path.suffix == '.css'}
#: Die Skripte ohne Kommentare und ohne die Liste der Funktionen, die ein Element rufen darf (``events.js``): Was nur dort steht, benutzt niemand
SCRIPTS = {path.name: re.sub(r'(?m)^\s*//.*$|\s//\s.*$|/\*(?s:.*?)\*/|(?<=var APP_ACTIONS = \[)[^\]]*', '', path.read_text(encoding='utf-8')) for path in sorted((ROOT / 'static' / 'js').glob('*.js'))}

#: Namen, die der Code der App nie nennt und die trotzdem bleiben, mit dem Grund
KEPT = {
    r'do_GET|do_POST|version_string': 'ruft http.server auf',
    r'handle_starttag|handle_data': 'ruft html.parser auf',
    r'_on_\w+': 'demo/seed.py setzt den Namen aus dem Schritt zusammen',
    r'[A-Z_]+_SCHEMA': 'eine Zahl je Umstellung (db/schema.py), an der ihr Test hängt',
    r'TABLES': 'die Tabellen, die „Bestand leeren“ kennt (db/reset.py); der Test vergleicht sie mit dem Schema',
    r'read_wiso_database|relations': 'der Leser einer WISO-Datei ohne die App, für Messungen an einer Datei',
}
#: Module, deren Konstanten ein fremdes Dateiformat vollständig beschreiben
FORMATS = ('importers/wiso_fdb/ods.py', 'importers/wiso_fdb/catalog.py')


def definitions(tree):
    """``(Name, Zeile, ist eine Konstante)`` der Funktionen, Klassen und Konstanten eines Moduls und der Methoden seiner Klassen."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.name, node.lineno, False
            if isinstance(node, ast.ClassDef):
                yield from ((method.name, method.lineno, False) for method in node.body if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            yield from ((name.id, node.lineno, True) for target in targets for name in ast.walk(target) if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store))


def unused_names(trees, sources):
    named = collections.Counter(token.string for source in sources.values() for token in tokenize.generate_tokens(io.StringIO(source).readline) if token.type == tokenize.NAME)
    defined = collections.defaultdict(list)
    for module, tree in trees.items():
        for name, line, constant in definitions(tree):
            defined[name].append((module, line, constant))
    return [f'{places[0][0]}:{places[0][1]} {name}' for name, places in sorted(defined.items())
            if named[name] <= len(places) and not re.fullmatch(r'__\w+__', name) and not any(re.fullmatch(kept, name) for kept in KEPT)
            and not all(constant and module in FORMATS for module, _line, constant in places)]


def unused_imports(tree):
    """``(Zeile, Name)`` der Importe, die ihr Geltungsbereich (das Modul oder die Funktion) nicht benutzt; was ``__all__`` nennt, ist benutzt."""
    exported = {item.value for node in tree.body if isinstance(node, ast.Assign) and any(getattr(target, 'id', '') == '__all__' for target in node.targets)
                for item in ast.walk(node.value) if isinstance(item, ast.Constant)}

    def imports(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.Import, ast.ImportFrom)):
                yield from ((child.lineno, alias.asname or alias.name.split('.')[0]) for alias in child.names if getattr(child, 'module', '') != '__future__')
            elif not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                yield from imports(child)

    for scope in [tree, *(node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))]:
        used = {node.id for node in ast.walk(scope) if isinstance(node, ast.Name)}
        yield from ((line, name) for line, name in imports(scope) if name not in used | exported)


def namespace(tree):
    """Die Namen, die ein Modul nach dem Laden kennt: was es außerhalb von Funktionen und Klassen anlegt oder holt, dazu, was eine Funktion als ``global`` setzt."""
    names, todo = {name for node in ast.walk(tree) if isinstance(node, ast.Global) for name in node.names}, list(tree.body)
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(alias.asname or alias.name.split('.')[0] for alias in node.names)
        else:
            names.update([node.id] if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) else [])
            todo.extend(ast.iter_child_nodes(node))
    return names


def missing_names(trees):
    """Was ein Modul bei einem anderen der App holt (``from db.core import X``, ``receipt_links.X``) und dieses nicht kennt. Python merkt es erst, wenn die Zeile läuft."""
    modules = {re.sub(r'(/__init__)?\.py$', '', path).replace('/', '.'): (path, tree) for path, tree in trees.items()}
    known = {module: namespace(tree) for module, (_path, tree) in modules.items()}
    has = lambda module, name: name in known[module] or f'{module}.{name}' in modules or name == '__file__'
    for module, (path, tree) in modules.items():
        package = module.split('.') if path.endswith('/__init__.py') else module.split('.')[:-1]
        taken = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                taken.update({alias.asname or alias.name.split('.')[0]: alias.name if alias.asname else alias.name.split('.')[0] for alias in node.names})
            elif isinstance(node, ast.ImportFrom):
                source = '.'.join([*package[:len(package) - node.level + 1], *filter(None, [node.module])]) if node.level else node.module
                taken.update({alias.asname or alias.name: f'{source}.{alias.name}' for alias in node.names})
                yield from (f'{path}:{node.lineno} {source}.{alias.name}' for alias in node.names if source in modules and not has(source, alias.name))
        yield from (f'{path}:{node.lineno} {taken[node.value.id]}.{node.attr}' for node in ast.walk(tree)
                    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and taken.get(node.value.id) in modules and not has(taken[node.value.id], node.attr))


def test_every_name_is_used_by_the_app():
    assert unused_names(TREE, SOURCE) == []


def test_every_import_is_used():
    """Was ein anderes Modul der App von hier holt (``from export.einvoice_model import unit_display``), ist benutzt."""
    passed_on = {((node.module or '').split('.')[-1], alias.name) for tree in TREE.values() for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names}
    assert [f'{module}:{line} {name}' for module, tree in TREE.items() for line, name in unused_imports(tree) if (pathlib.PurePosixPath(module).stem, name) not in passed_on] == []


def test_every_name_taken_from_another_module_is_there():
    assert sorted(missing_names(TREE)) == []


def test_the_search_finds_a_name_that_is_not_there():
    trees = {name: ast.parse(source) for name, source in {
        'pack/__init__.py': 'from .low import KEPT', 'pack/low.py': 'KEPT = 1\ndef load():\n    global LATE\n    LATE = 2',
        'pack/high.py': 'from . import low\nfrom .low import KEPT, GONE\nlow.KEPT, low.LATE, low.AWAY, len.x',
        'main.py': 'import pack, pack.low as deep\npack.KEPT, pack.low, pack.none, deep.KEPT, deep.nothing'}.items()}
    assert sorted(missing_names(trees)) == ['main.py:2 pack.low.nothing', 'main.py:2 pack.none', 'pack/high.py:2 pack.low.GONE', 'pack/high.py:3 pack.low.AWAY']


def test_the_search_finds_what_nobody_uses():
    source = '''import os, sys
from money import fmt_eur, to_minor
USED, DEAD = 1, 2
def helper(): return USED + to_minor(os.sep)
class Mask:
    def shown(self): import json
    def hidden(self): "helper und shown stehen im Text, hidden auch"
helper(), Mask().shown
'''
    tree = ast.parse(source)
    assert unused_names({'m.py': tree}, {'m.py': source}) == ['m.py:3 DEAD', 'm.py:7 hidden']
    assert sorted(unused_imports(tree)) == [(1, 'sys'), (2, 'fmt_eur'), (6, 'json')]


def test_every_browser_function_is_called():
    """Eine Funktion eines Skripts ruft jemand auf – ein Knopf, eine andere Funktion –, oder sie ruft sich gleich selbst: ``(function name() {…})()``."""
    code = '\n'.join([*SOURCE.values(), *SCRIPTS.values()])
    functions, words = collections.Counter(re.findall(r'(?<!\()\bfunction\s+([A-Za-z_$][\w$]*)\s*\(', code)), collections.Counter(re.findall(r'[A-Za-z_$][\w$]*', code))
    assert len(functions) > 100 and 'deleteQuote' not in SCRIPTS['events.js']                         # die Liste dort benutzt nichts
    assert [name for name, count in sorted(functions.items()) if words[name] <= count] == []


def test_every_script_belongs_to_a_page():
    """Jede Datei in ``static/js`` bindet eine Seite ein (``script('name', …)``; am Handy ``shell(…, scripts=('name',))``) – und keine Seite eine, die es nicht gibt."""
    taken = {node.args[0].value for tree in TREE.values() for node in ast.walk(tree)
             if isinstance(node, ast.Call) and getattr(node.func, 'id', getattr(node.func, 'attr', '')) == 'script' and node.args and isinstance(node.args[0], ast.Constant)}
    taken |= {item.value for tree in TREE.values() for node in ast.walk(tree) if isinstance(node, ast.keyword) and node.arg == 'scripts' for item in ast.walk(node.value)
              if isinstance(item, ast.Constant)}
    assert {f'{name}.js' for name in taken} == set(SCRIPTS)


def test_every_css_class_is_used():
    composed = {'dashKey-line', 'dashKey-thin', 'dashPrivPrev', 'dashView4'}          # server/pages_dashboard.py setzt sie zusammen: ``dashKey-{shape}``, ``{css}Prev``, ``dashView{view}``
    words = {word for source in [*SOURCE.values(), *SCRIPTS.values()] for word in re.findall(r'[A-Za-z_][\w-]*', source)}
    for name, css in STATIC.items():
        selectors = ' '.join(re.findall(r'([^{}]+)\{', re.sub(r'/\*.*?\*/', '', css, flags=re.DOTALL)))
        classes = set(re.findall(r'\.([A-Za-z_][\w-]*)', selectors))
        assert sorted(classes - composed - words) == [], name


def test_every_posted_address_has_a_sender():
    """Jede Adresse, die ``do_POST`` einzeln vergleicht, nennt auch eine Seite oder ein Skript."""
    without = {'/setup-admin': 'das Formular schickt an die eigene Adresse', '/invoice/send-email': 'ohne Knopf (docs/aufgaben.md)'}
    server = SOURCE['server/app.py']
    addresses = set(re.findall(r'self\.path == "(/[\w/-]+)"', server[server.index('def do_POST'):]))
    named = {address for name, source in [*SOURCE.items(), *SCRIPTS.items()] if name != 'server/app.py' for address in re.findall(r'(?<![\w/])/[\w/-]+', source)}
    assert len(addresses) > 40
    assert sorted(addresses - named - set(without)) == []
