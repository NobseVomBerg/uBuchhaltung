# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Startbildschirm der mobilen Seiten, Stufe 6 (``docs/regeln/mobil.md``, Abschnitt „Startbildschirm“).

* Vier feste Dateien im Projektordner – ``/manifest.webmanifest``, ``/icon-192.png``, ``/icon-512.png``, ``/apple-touch-icon.png`` – sind
  wie ``/mobil.css`` ohne Anmeldung lesbar (nur GET), liegen außerhalb der Lesesperre der Wiederherstellung, antworten vor der
  Ersteinrichtung, tragen nie ein Sitzungs-Cookie und genau einen Kopf ``Cache-Control: public, max-age=86400`` samt ``Last-Modified``/304.
* Jede mobile Seite nennt im Kopf Manifest, Symbol für den Startbildschirm und Themenfarbe; die Seiten für den PC nicht.
* Das Manifest, die drei Symbole (Größen aus den Kopfbytes), die zwei Werkzeuge, die sie und die Bilder erzeugen, und die Verweise in
  README und DEPLOYMENT.md stimmen miteinander überein.

Echter Server (Fixture ``server_port``); nichts davon schreibt ins echte ``data/``. Namen und Passwörter sind erfundene Testwerte.
"""
import contextlib
import importlib.util
import json
import os
import re
import sqlite3
import struct
import threading
from types import SimpleNamespace

import pytest

import auth
import demo
import userctx
from server import app as server_app
from server import dirlock, pages_mobile
from tests import installation
from tests.entry_form_helpers import bank_account
from tests.http_client import get, own_origin, post

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = 'public, max-age=86400'
PNG_SIGNATURE = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])
PNG_TYPE, MANIFEST_TYPE = 'image/png', 'application/manifest+json'
STATIC = os.path.join(ROOT, 'static')
# Adresse → (Datei in ``static/``, Content-Type)
FILES = {
    '/manifest.webmanifest': ('manifest.webmanifest', MANIFEST_TYPE),
    '/icon-192.png': ('icon-192.png', PNG_TYPE),
    '/icon-512.png': ('icon-512.png', PNG_TYPE),
    '/apple-touch-icon.png': ('apple-touch-icon.png', PNG_TYPE),
}
PATHS = list(FILES)
JOIN = 10                                    # Sekunden, die ein Test auf einen Thread wartet
BASE = 1_700_000_000                         # ein fester Zeitpunkt (Sekunden), unabhängig von der echten Uhr
DAY = 24 * 3600


# ── Hilfen ───────────────────────────────────────────────────────────────────
def file_bytes(name):
    """Die Bytes einer festen Datei der App (``static/``)."""
    with open(os.path.join(STATIC, name), 'rb') as handle:
        return handle.read()


def text_of(name):
    with open(os.path.join(ROOT, name), encoding='utf-8') as handle:
        return handle.read()


def cache_headers(resp):
    return resp.headers.get_all('Cache-Control') or []


def cookie(token):
    return {'Cookie': f'session={token}'}


def load_tool(name):
    """Ein Werkzeug aus ``tools/`` als Modul einlesen – ohne ``main`` zu rufen."""
    spec = importlib.util.spec_from_file_location(f'{name}_tool', os.path.join(ROOT, 'tools', f'{name}.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def png_head(name):
    """(Signatur, Breite, Höhe, Bittiefe, Farbtyp) aus den Kopfbytes einer PNG-Datei."""
    head = file_bytes(name)[:26]
    width, height = struct.unpack('>II', head[16:24])
    return head[:8], width, height, head[24], head[25]


@pytest.fixture
def locked(server_port):
    """Installation mit Passwort, keine automatische Anmeldung; geliefert wird der Port (Anfragen ohne Sitzung)."""
    installation.set_up(auto_login=False)
    return server_port


@pytest.fixture
def site():
    """Installation mit Passwort, ein Bankkonto (sonst gilt sie als frisch) und eine Sitzung des Administrators."""
    installation.set_up(auto_login=False)
    bank_account(installation.open_db(installation.ADMIN), 'Giro-Eins', 1800)
    token = auth.create_session(installation.ADMIN)
    return SimpleNamespace(token=token, csrf=auth.csrf_for(token), headers=cookie(token))


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(now=BASE)
    monkeypatch.setattr(auth, '_now', lambda: state.now)
    return state


@pytest.fixture
def demo_site(monkeypatch):
    """Nur Demodaten (kein Administrator), Variable gesetzt."""
    monkeypatch.setenv(demo.ENV_VAR, '1')
    userctx.set_mode('multi')
    auth.create_user('demo', installation.PASSWORD, is_admin=False, allow_reserved=True)
    installation.open_db('demo')
    with open(os.path.join(userctx.DATA_ROOT, 'users', 'demo', demo.MARKER_FILE), 'w', encoding='utf-8') as handle:
        handle.write('x')


def hold_exclusive(path):
    """Die Schreibsperre des Datenverzeichnisses in einem eigenen Thread halten (wie eine laufende Wiederherstellung)."""
    entered, release = threading.Event(), threading.Event()

    def run():
        with dirlock.exclusive(path):
            entered.set()
            release.wait(3 * JOIN)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert entered.wait(JOIN), 'die Sperre wurde nicht gehalten'
    return thread, release


# ── 1.–3. Die vier Dateien ohne Sitzung ──────────────────────────────────────
@pytest.mark.parametrize('path', PATHS)
def test_a_home_screen_file_is_served_without_a_session_as_the_file(locked, path):
    name, content_type = FILES[path]
    resp = get(locked, path)
    assert resp.status == 200
    assert resp.headers['Content-Type'] == content_type
    assert resp.body == file_bytes(name) and resp.body
    assert resp.headers['Last-Modified']
    assert resp.headers.get_all('Set-Cookie') is None


@pytest.mark.parametrize('path', PATHS)
def test_a_home_screen_file_carries_exactly_one_one_day_cache_header(locked, path):
    assert cache_headers(get(locked, path)) == [CACHE]


@pytest.mark.parametrize('path', PATHS)
def test_a_home_screen_file_answers_not_modified_with_the_same_one_header(locked, path):
    first = get(locked, path)
    again = get(locked, path, {'If-Modified-Since': first.headers['Last-Modified']})
    assert again.status == 304 and again.body == b''
    assert cache_headers(again) == [CACHE]
    assert again.headers.get_all('Set-Cookie') is None


@pytest.mark.parametrize('path', PATHS)
@pytest.mark.parametrize('query', ['?v=1', '?x=.css', '?v=2&w=3'])
def test_a_query_does_not_change_the_answer_for_a_home_screen_file(locked, path, query):
    plain, with_query = get(locked, path), get(locked, path + query)
    assert with_query.status == 200 and with_query.body == plain.body
    for header in ('Content-Type', 'Last-Modified'):
        assert with_query.headers[header] == plain.headers[header]
    assert cache_headers(with_query) == [CACHE]
    assert with_query.headers.get_all('Set-Cookie') is None


# ── 4. Nur lesend offen ──────────────────────────────────────────────────────
@pytest.mark.parametrize('path', PATHS)
def test_a_post_to_a_home_screen_file_without_a_session_leads_to_the_login(locked, path):
    """Wie bei ``/mobil.css``: Die Ausnahme gilt nur lesend, ein POST läuft in die Anmeldung."""
    resp = post(locked, path, headers={'Origin': own_origin(locked)}, form={'x': '1'})
    assert resp.status == 303 and resp.headers['Location'] == '/login'
    assert resp.body != file_bytes(FILES[path][0])


@pytest.mark.parametrize('path', PATHS)
def test_a_post_to_a_home_screen_file_with_a_session_never_gives_the_file(server_port, site, path):
    resp = post(server_port, path, headers={**site.headers, 'Origin': own_origin(server_port)}, csrf=site.csrf, form={'x': '1'})
    assert resp.status == 404
    assert resp.body != file_bytes(FILES[path][0])


# ── 5. Ähnliche Adressen bleiben zu ──────────────────────────────────────────
@pytest.mark.parametrize('path, target', [
    ('/manifest.webmanifest/x', '/login'), ('/icon-193.png', '/login'), ('/icon-192.png.bak', '/login'),
    ('/apple-touch-icon.png/', '/login'), ('/Manifest.webmanifest', '/login'), ('/ICON-192.PNG', '/login'),
    ('/icon-512.png/x', '/login'), ('/m/manifest.webmanifest', '/login?m=1'), ('/m/icon-192.png', '/login?m=1')])
def test_a_similar_address_is_not_open_without_a_session(locked, path, target):
    resp = get(locked, path)
    assert resp.status == 303 and resp.headers['Location'] == target
    assert resp.body == b'' or resp.body not in [file_bytes(name) for name, _type in FILES.values()]


# ── 6. Die Tabellen im Server ────────────────────────────────────────────────
def test_the_four_addresses_are_open_and_free_of_the_lock():
    assert set(PATHS) <= server_app._OPEN_STATIC_ROUTES
    assert set(PATHS) <= server_app._LOCK_FREE_ROUTES


def test_the_open_routes_are_exactly_the_stylesheets_the_scripts_the_icon_and_the_four_addresses():
    scripts = {f'/js/{name}' for name in os.listdir(os.path.join(STATIC, 'js'))}
    assert len(scripts) > 30 and all(re.fullmatch(r'/js/[a-z_]+\.js', address) for address in scripts)
    assert server_app._OPEN_STATIC_ROUTES == frozenset({'/buch.css', '/mobil.css', '/favicon.ico'} | scripts | set(PATHS))


def test_the_routes_free_of_the_lock_are_the_open_ones_the_backup_download_and_the_file_of_a_receipt():
    assert server_app._SELF_LOCKING_ROUTES == {'/receipts/file'}                     # nimmt die Lesesperre selbst, nur zum Nachschlagen und Öffnen
    assert server_app._LOCK_FREE_ROUTES == server_app._OPEN_STATIC_ROUTES | {'/backup/download'} | server_app._SELF_LOCKING_ROUTES
    assert not server_app._SELF_LOCKING_ROUTES & server_app._OPEN_STATIC_ROUTES      # nie ohne Anmeldung erreichbar


def test_the_table_of_the_server_is_the_one_of_these_tests():
    assert dict(server_app._HOME_SCREEN_FILES) == FILES


@pytest.mark.parametrize('path', PATHS)
def test_a_home_screen_file_lies_in_the_static_folder_under_a_plain_name(path):
    name, _type = server_app._HOME_SCREEN_FILES[path]
    assert '/' not in name and '\\' not in name and '..' not in name and name
    assert os.path.isfile(os.path.join(STATIC, name))
    assert path == '/' + name


# ── 7. Wiederherstellung ─────────────────────────────────────────────────────
def test_the_home_screen_files_are_served_during_a_restore(server_port, auto_login):
    thread, release = hold_exclusive(os.path.join(userctx.DATA_ROOT, 'users', installation.ADMIN))
    try:
        answers = {path: get(server_port, path) for path in PATHS}
        page = get(server_port, '/about')
    finally:
        release.set()
        thread.join(JOIN)
    assert page.status == 503                                       # die Sperre hielt wirklich
    for path, resp in answers.items():
        assert resp.status == 200 and resp.body == file_bytes(FILES[path][0]), path


# ── 8. Ersteinrichtung ───────────────────────────────────────────────────────
@pytest.mark.parametrize('path', PATHS)
def test_before_setup_a_home_screen_file_is_served_and_does_not_lead_to_the_setup(server_port, path):
    resp = get(server_port, path)
    assert resp.status == 200 and 'Location' not in resp.headers
    assert resp.body == file_bytes(FILES[path][0])


def test_browsing_the_home_screen_files_before_setup_creates_nothing(server_port):
    for path in PATHS:
        get(server_port, path)
    assert not os.path.exists(userctx.DATA_ROOT)


# ── 9. Automatische Anmeldung und Demo ───────────────────────────────────────
@pytest.mark.parametrize('path', PATHS)
def test_a_home_screen_file_is_served_with_the_automatic_login(server_port, auto_login, path):
    resp = get(server_port, path)
    assert resp.status == 200 and resp.headers['Content-Type'] == FILES[path][1]
    assert resp.body == file_bytes(FILES[path][0])


@pytest.mark.parametrize('path', PATHS)
def test_a_home_screen_file_is_served_in_the_demo_mode(server_port, demo_site, path):
    resp = get(server_port, path)
    assert resp.status == 200 and resp.headers['Content-Type'] == FILES[path][1]
    assert resp.body == file_bytes(FILES[path][0])


# ── 10. Gemerkte Sitzung ─────────────────────────────────────────────────────
@pytest.mark.parametrize('path', ['/manifest.webmanifest', '/icon-192.png'])
def test_a_home_screen_file_gets_no_session_cookie_and_does_not_renew(server_port, site, clock, path):
    clock.now = BASE
    token = auth.create_session(installation.ADMIN, remember=True)
    clock.now = BASE + 2 * DAY                                      # die Verlängerung wäre fällig
    resp = get(server_port, path, headers=cookie(token))
    assert resp.status == 200
    assert resp.headers.get_all('Set-Cookie') is None
    with contextlib.closing(sqlite3.connect(auth.AUTH_DB)) as con:
        expires = con.execute('SELECT ExpiresAt FROM Sessions WHERE Token = ?', (auth._stored_token(token),)).fetchone()[0]
    assert expires == BASE + auth.REMEMBER_TTL


# ── 11. Das Manifest ─────────────────────────────────────────────────────────
def manifest():
    return json.loads(text_of('static/manifest.webmanifest'))


def test_the_manifest_is_valid_json_with_the_fixed_values():
    data = manifest()
    assert data['start_url'] == '/m' and data['scope'] == '/m'
    assert data['display'] == 'standalone'
    assert data['name'] == 'uBuchhaltung' and data['short_name'] == 'uBuchhaltung'
    assert data['lang'] == 'de'
    assert data['background_color']
    assert data['theme_color'] == pages_mobile.THEME_COLOUR


def test_the_served_manifest_is_the_same_json_as_the_file(locked):
    assert json.loads(get(locked, '/manifest.webmanifest').text) == manifest()


def test_the_manifest_names_exactly_the_two_icons_of_the_server():
    icons = manifest()['icons']
    assert [(i['src'], i['sizes'], i['type']) for i in icons] == [('/icon-192.png', '192x192', PNG_TYPE),
                                                                 ('/icon-512.png', '512x512', PNG_TYPE)]
    for icon in icons:
        assert set(icon) == {'src', 'sizes', 'type'}
        assert icon['src'] in server_app._HOME_SCREEN_FILES


def addresses(value):
    """Alle Zeichenketten eines JSON-Werts, die mit ``/`` beginnen (also Adressen)."""
    if isinstance(value, str):
        return [value] if value.startswith('/') else []
    if isinstance(value, list):
        return [a for item in value for a in addresses(item)]
    if isinstance(value, dict):
        return [a for item in value.values() for a in addresses(item)]
    return []


def test_the_manifest_leads_nowhere_outside_of_the_mobile_pages_and_the_icons():
    for address in addresses(manifest()):
        assert address == '/m' or address.startswith('/m/') or address in server_app._HOME_SCREEN_FILES, address


# ── 12. Die Symbole ──────────────────────────────────────────────────────────
@pytest.mark.parametrize('name, size', [('icon-192.png', 192), ('icon-512.png', 512), ('apple-touch-icon.png', 180)])
def test_an_icon_is_a_png_of_its_size(name, size):
    signature, width, height, _depth, _colour = png_head(name)
    assert signature == PNG_SIGNATURE
    assert (width, height) == (size, size)


def test_the_touch_icon_has_no_alpha_channel():
    """Ein durchsichtiges Symbol bekäme auf dem Startbildschirm eines iPhones einen schwarzen Hintergrund."""
    colour = png_head('apple-touch-icon.png')[4]
    assert colour in (2, 3), colour                                 # 2 RGB, 3 Palette – nicht 4 oder 6


def test_the_sizes_of_the_manifest_match_the_files():
    for icon in manifest()['icons']:
        name = server_app._HOME_SCREEN_FILES[icon['src']][0]
        _signature, width, height, _depth, _colour = png_head(name)
        assert icon['sizes'] == f'{width}x{height}'


# ── 13. Der Kopf der Seiten ──────────────────────────────────────────────────
def head_lines(html):
    return (re.findall(r"<link rel='manifest' href='([^']*)'>", html),
            re.findall(r"<link rel='apple-touch-icon' href='([^']*)'>", html),
            re.findall(r"<meta name='theme-color' content='([^']*)'>", html))


def test_the_constants_of_the_head_are_the_ones_of_the_files():
    assert pages_mobile.MANIFEST == '/manifest.webmanifest' and pages_mobile.TOUCH_ICON == '/apple-touch-icon.png'
    assert pages_mobile.THEME_COLOUR == '#1565C0'


def test_the_mobile_login_names_manifest_icon_and_colour_once(locked):
    resp = get(locked, '/login?m=1')
    assert resp.status == 200
    assert head_lines(resp.text) == ([pages_mobile.MANIFEST], [pages_mobile.TOUCH_ICON], [pages_mobile.THEME_COLOUR])
    assert resp.text.count('rel=\'manifest\'') == 1 and resp.text.count('rel=\'apple-touch-icon\'') == 1
    assert resp.text.count('name=\'theme-color\'') == 1


@pytest.mark.parametrize('path', ['/m', '/m/receipt', '/m/worktime', '/m/trip'])
def test_a_mobile_page_names_manifest_icon_and_colour_once(server_port, site, path):
    resp = get(server_port, path, site.headers)
    assert resp.status == 200
    assert head_lines(resp.text) == ([pages_mobile.MANIFEST], [pages_mobile.TOUCH_ICON], [pages_mobile.THEME_COLOUR])
    assert resp.text.count('rel=\'manifest\'') == 1 and resp.text.count('rel=\'apple-touch-icon\'') == 1
    assert resp.text.count('name=\'theme-color\'') == 1


def test_the_desktop_login_names_none_of_them(locked):
    resp = get(locked, '/login')
    assert resp.status == 200
    assert head_lines(resp.text) == ([], [], [])
    for word in ('manifest', 'apple-touch-icon', 'theme-color'):
        assert word not in resp.text


def test_the_dashboard_names_none_of_them(server_port, site):
    resp = get(server_port, '/dashboard', site.headers)
    assert resp.status == 200
    assert head_lines(resp.text) == ([], [], [])
    for word in ('manifest', 'apple-touch-icon', 'theme-color'):
        assert word not in resp.text


# ── 14. tools/make_mobile_icons.py ───────────────────────────────────────────
def test_the_icon_tool_reads_without_writing_anything():
    before = sorted(os.listdir(ROOT)), sorted(os.listdir(STATIC))
    tool = load_tool('make_mobile_icons')
    assert (sorted(os.listdir(ROOT)), sorted(os.listdir(STATIC))) == before
    assert os.path.normpath(tool.SOURCE) == os.path.normpath(os.path.join(ROOT, 'docs', 'icon.png'))
    assert os.path.isfile(tool.SOURCE)
    assert tuple(tool.MANIFEST_SIZES) == (192, 512)
    assert tool.TOUCH_SIZE == 180


def test_the_icon_tool_writes_the_names_the_server_serves():
    tool = load_tool('make_mobile_icons')
    names = {f'icon-{size}.png' for size in tool.MANIFEST_SIZES} | {tool.TOUCH_NAME}
    assert names == {name for name, _type in FILES.values() if name.endswith('.png')}


# ── 15. tools/screenshots_mobile.py ──────────────────────────────────────────
def test_the_screenshot_tool_reads_without_starting_anything():
    tool = load_tool('screenshots_mobile')
    assert tool.SHOTS
    for _name, path in tool.SHOTS:
        assert path == '/m' or path.startswith('/m/'), path
    assert len({name for name, _path in tool.SHOTS}) == len(tool.SHOTS)


def test_every_mobile_page_has_its_light_and_its_dark_picture_and_nothing_else_lies_there():
    tool = load_tool('screenshots_mobile')
    expected = {f'{name}{suffix}.png' for name, _path in tool.SHOTS for suffix in ('', '-dark')}
    assert sorted(os.listdir(os.path.join(ROOT, 'docs', 'mobil'))) == sorted(expected)


def test_the_app_finds_its_static_files_without_the_working_directory(tmp_path, monkeypatch):
    """Die Werkzeuge für Bildschirmfotos starten die App in einem leeren Ordner (``./data`` entsteht dort) und kopieren nichts mehr
    hinein: Die festen Dateien liegen in ``static/`` neben dem Paket ``server`` – gefunden über den Ort des Moduls."""
    monkeypatch.chdir(tmp_path)
    assert os.path.isabs(server_app.STATIC_DIR) and os.path.samefile(server_app.STATIC_DIR, STATIC)
    for name in ['buch.css', 'mobil.css', 'favicon.ico'] + [name for name, _type in FILES.values()]:
        assert os.path.isfile(os.path.join(server_app.STATIC_DIR, name)), name
    assert not hasattr(load_tool('screenshots_mobile'), 'STATIC_FILES')


# ── 16. README und DEPLOYMENT.md ─────────────────────────────────────────────
def test_the_readme_shows_every_picture_of_docs_mobil_and_no_missing_one():
    pictures = set(os.listdir(os.path.join(ROOT, 'docs', 'mobil')))
    named = set(re.findall(r'docs/mobil/([^\s"\'<>()\]]+)', text_of('README.md')))
    assert named == pictures
    for file_name in named:
        assert os.path.isfile(os.path.join(ROOT, 'docs', 'mobil', file_name)), file_name


def anchor_of(heading):
    return re.sub(r'[^\w\- ]', '', heading.strip().lower()).replace(' ', '-')


def test_the_readme_anchor_matches_the_heading_in_the_deployment_guide():
    headings = [line[3:].strip() for line in text_of('DEPLOYMENT.md').splitlines() if line.startswith('## ')]
    assert 'Handy im LAN' in headings
    assert anchor_of('Handy im LAN') == 'handy-im-lan'
    assert 'DEPLOYMENT.md#handy-im-lan' in text_of('README.md')


# ── 17. Kein Verweis auf den entfernten Plan ─────────────────────────────────
def test_nothing_refers_to_the_removed_mobile_plan_any_more():
    old = 'plan-' + 'mobil' + r'\.md'
    skipped = {'data', '.git', '.claude', 'node_modules', '__pycache__', '.venv', 'venv', '.pytest_cache'}
    hits = []
    for folder, dirs, names in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in skipped]
        for name in names:
            if name.endswith(('.md', '.py')):
                path = os.path.join(folder, name)
                with open(path, encoding='utf-8', errors='replace') as handle:
                    if re.search(old, handle.read()):
                        hits.append(os.path.relpath(path, ROOT))
    assert hits == []
    assert not os.path.exists(os.path.join(ROOT, 'docs', 'plan-' + 'mobil.md'))
