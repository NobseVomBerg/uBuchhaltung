# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Erzeugt die Bilder der mobilen Seiten für das README (``docs/mobil/*.png``) – mit einem installierten Firefox.

Wie ``tools/screenshots_firefox.py`` (von dort kommen die Fernsteuerung und das Wegwerf-Profil): Die App läuft im Demo-Modus
(``UBUCHHALTUNG_DEMO=1``) in einem temporären Ordner, Firefox ohne Fenster. Je Seite ein Bild hell und eines dunkel
(``*-dark.png``), Fenster 500×1000 bei doppelter Auflösung (1000×2000 Bildpunkte), auf 256 Farben verkleinert. Es erscheinen nur
erfundene Beispieldaten.

Schmaler als 500 Pixel wird ein Firefox-Fenster nicht. Die mobilen Seiten sind bis 520 Pixel einspaltig (``mobil.css``): Das Bild
zeigt dieselbe Anordnung wie ein Handy, nur etwas breiter.

Die Seite „Beleg“ fehlt: Im Demo-Modus ist das Hochladen abgeschaltet, sie zeigt dort nur den Hinweis.

Aufruf (im Projektordner)::

    python tools/screenshots_mobile.py

Optional wie dort: ``UBUCHHALTUNG_SCREENSHOT_PORT``, ``UBUCHHALTUNG_FIREFOX``, ``UBUCHHALTUNG_MARIONETTE_PORT``.
"""
import base64
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'docs', 'mobil')
SHOTS = [
    ('kennzahlen', '/m'),
    ('arbeitszeit', '/m/worktime'),
    ('fahrt', '/m/trip'),
]
WIDTH, HEIGHT, RATIO = 500, 1000, 2
OUT_SIZE = (WIDTH * RATIO, HEIGHT * RATIO)
# Was die App relativ zum Arbeitsverzeichnis ausliefert
STATIC_FILES = ('buch.css', 'mobil.css', 'favicon.ico', 'manifest.webmanifest', 'icon-192.png', 'icon-512.png',
                'apple-touch-icon.png')


def _desktop_tool():
    """``tools/screenshots_firefox.py`` als Modul: Fernsteuerung, Profil und Fenstergröße stehen dort."""
    spec = importlib.util.spec_from_file_location('screenshots_firefox_tool', os.path.join(ROOT, 'tools', 'screenshots_firefox.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _quit(client) -> None:
    try:
        client.call('Marionette:Quit')
    except (SystemExit, OSError):
        pass                                                 # Firefox beendet die Verbindung beim Schließen


def main() -> int:
    from PIL import Image

    tool = _desktop_tool()
    app_port = os.environ.get('UBUCHHALTUNG_SCREENSHOT_PORT', '8097')
    control_port = int(os.environ.get('UBUCHHALTUNG_MARIONETTE_PORT', '2839'))
    firefox = os.environ.get('UBUCHHALTUNG_FIREFOX', 'firefox')
    base = f'http://127.0.0.1:{app_port}'

    work = tempfile.mkdtemp(prefix='ubuch-mobil-')
    data_dir = os.path.join(work, 'app')
    os.mkdir(data_dir)
    for name in STATIC_FILES:                                # kopiert statt verknüpft: Verknüpfungen brauchen unter Windows Rechte
        shutil.copy(os.path.join(ROOT, name), os.path.join(data_dir, name))
    server = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, 'main.py')], cwd=data_dir,       # ./data entsteht dort
        env={**os.environ, 'UBUCHHALTUNG_DEMO': '1', 'UBUCHHALTUNG_PORT': app_port, 'UBUCHHALTUNG_HOST': '127.0.0.1',
             'PYTHONPATH': ROOT})
    browser = client = None
    try:
        tool._wait_for_server(base + '/')
        os.makedirs(OUT, exist_ok=True)
        for scheme, suffix, override in tool.SCHEMES:
            profile = os.path.join(work, f'profil-{scheme}')
            os.mkdir(profile)
            tool._profile(profile, override, control_port, RATIO)
            browser = subprocess.Popen(
                [firefox, '--headless', '--no-remote', '--profile', profile, '--marionette',
                 f'--window-size={OUT_SIZE[0]},{OUT_SIZE[1] + 400}'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**os.environ, **tool._LOCALE})
            client = tool.Marionette(control_port)
            client.call('WebDriver:NewSession', capabilities={})
            client.call('WebDriver:Navigate', url=base + '/m')
            tool._size_window(client, WIDTH, HEIGHT, RATIO)
            for file_name, path in SHOTS:
                client.call('WebDriver:Navigate', url=base + path)
                time.sleep(0.4)
                shot = client.call('WebDriver:TakeScreenshot', full=False, hash=False)
                image = Image.open(io.BytesIO(base64.b64decode(shot))).convert('RGB')
                if image.size != OUT_SIZE:
                    raise SystemExit(f'Unerwartete Bildgröße {image.size} bei {file_name}{suffix}')
                target = os.path.join(OUT, f'{file_name}{suffix}.png')
                image.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(target, optimize=True)
                print('geschrieben:', target, flush=True)
            _quit(client)
            client = None
            browser.wait(timeout=30)
            browser = None
    finally:
        if client is not None:
            _quit(client)                                    # auch nach einem Fehler: Unter Windows beendet ``kill`` nur den Starter
        if browser is not None:
            browser.kill()
        server.terminate()
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
