# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die beiden Werkzeuge für die README-Bilder (``tools/screenshots.mjs`` mit Node, ``tools/screenshots_firefox.py`` ohne) nehmen
dieselben Seiten unter denselben Dateinamen auf, in derselben Größe – sonst hinge der Inhalt von ``docs/screenshots`` davon ab,
welches gerade lief.

* Die Seitenlisten sind gleich, und zu jedem Namen liegt ein helles und ein dunkles Bild im Ordner (und kein weiteres).
* Fenster und Auflösung sind gleich; das Werkzeug ohne Node vergrößert nie die Seite (ein Zoom ließe die Regeln, die von der
  Fensterbreite abhängen, an der falschen Breite greifen).
* Das Modul lässt sich einlesen, ohne etwas zu starten.
"""
import importlib.util
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE_TOOL = os.path.join(ROOT, 'tools', 'screenshots.mjs')
FIREFOX_TOOL = os.path.join(ROOT, 'tools', 'screenshots_firefox.py')


def load_tool():
    spec = importlib.util.spec_from_file_location('screenshots_firefox_tool', FIREFOX_TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def node_source():
    with open(NODE_TOOL, encoding='utf-8') as handle:
        return handle.read()


def test_both_tools_take_the_same_pages_under_the_same_names():
    tool = load_tool()
    node_shots = re.findall(r"\{\s*file:\s*'([^']+)',\s*path:\s*'([^']+)'\s*\}", node_source())

    assert node_shots and tool.SHOTS == node_shots
    assert len({name for name, _path in tool.SHOTS}) == len(tool.SHOTS)


def test_every_page_has_its_light_and_its_dark_picture_and_nothing_else_lies_there():
    tool = load_tool()
    expected = {f'{name}{suffix}.png' for name, _path in tool.SHOTS for _scheme, suffix, _value in tool.SCHEMES}

    assert sorted(os.listdir(tool.OUT)) == sorted(expected)
    assert [suffix for _scheme, suffix, _value in tool.SCHEMES] == ['', '-dark']


def test_both_tools_use_the_same_window_and_the_same_resolution():
    tool = load_tool()
    width, height, ratio = re.search(
        r'viewport:\s*\{\s*width:\s*(\d+),\s*height:\s*(\d+)\s*\},\s*deviceScaleFactor:\s*(\d+)', node_source()).groups()

    assert (tool.WIDTH, tool.HEIGHT, tool.RATIO) == (int(width), int(height), int(ratio))


def test_the_tool_without_node_never_zooms_the_page():
    with open(FIREFOX_TOOL, encoding='utf-8') as handle:
        code = '\n'.join(line for line in handle.read().split('"""', 2)[2].splitlines() if not line.lstrip().startswith('#'))

    assert 'zoom:' not in code and 'userContent.css' not in code
    assert 'layout.css.devPixelsPerPx' in code and 'WebDriver:SetWindowRect' in code
