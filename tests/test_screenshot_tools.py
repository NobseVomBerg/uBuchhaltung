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


def node_window(name):
    """Breite, Höhe und Maßstab der Konstante ``name`` aus dem Node-Werkzeug."""
    width, height, scale = re.search(
        rf'const {name} = \{{ width: (\d+), height: (\d+), scale: ([\d.]+) \}};', node_source()).groups()
    return int(width), int(height), float(scale)


def test_both_tools_use_the_same_windows_and_the_same_resolution():
    tool = load_tool()

    assert (tool.WIDTH, tool.HEIGHT, tool.RATIO) == node_window('WINDOW')
    assert (tool.WIDE_WIDTH, tool.WIDE_HEIGHT, tool.WIDE_RATIO) == node_window('WIDE_WINDOW')
    assert list(tool.WIDE) == re.search(r"const WIDE = \[([^\]]*)\];", node_source()).group(1).replace("'", '').split(', ')
    assert 'viewport: { width: win.width, height: win.height }, deviceScaleFactor: win.scale' in node_source()


def test_every_picture_has_the_same_size_whatever_its_window():
    """Das breite Fenster der Rechnungsseite (das Formular steht erst über 1440 Pixel neben der Liste, alle Spalten gibt es erst
    über 1700) ergibt mit seinem kleineren Maßstab dasselbe Bild wie das normale: 2880×1800 Bildpunkte."""
    tool = load_tool()

    assert tool.OUT_SIZE == (2880, 1800)
    assert (tool.WIDE_WIDTH * tool.WIDE_RATIO, tool.WIDE_HEIGHT * tool.WIDE_RATIO) == tool.OUT_SIZE
    assert tool.WIDTH <= 1440 < 1700 < tool.WIDE_WIDTH and set(tool.WIDE) <= {name for name, _path in tool.SHOTS}
    assert (60 / tool.WIDE_RATIO).is_integer() and (60 / tool.RATIO).is_integer()      # nur solche Maßstäbe trifft Firefox genau


def test_the_tool_without_node_never_zooms_the_page():
    with open(FIREFOX_TOOL, encoding='utf-8') as handle:
        code = '\n'.join(line for line in handle.read().split('"""', 2)[2].splitlines() if not line.lstrip().startswith('#'))

    assert 'zoom:' not in code and 'userContent.css' not in code
    assert 'layout.css.devPixelsPerPx' in code and 'WebDriver:SetWindowRect' in code
