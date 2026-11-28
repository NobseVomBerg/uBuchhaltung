# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Erzeugt die Screenshots für das README (``docs/screenshots/*.png``) ohne Node – mit einem installierten Firefox.

Dasselbe Ergebnis wie ``tools/screenshots.mjs`` (dieselben Seiten und Dateinamen, ``SHOTS``; ein Test hält beide Listen gleich):
je Seite ein Bild hell und eines dunkel (``*-dark.png``), Fenster 1440×900 bei doppelter Auflösung (2880×1800 Bildpunkte), auf
256 Farben verkleinert.

Die App wird im Demo-Modus (``UBUCHHALTUNG_DEMO=1``) in einem temporären Ordner gestartet (dort entsteht ``./data`` mit den
Demodaten), fotografiert und wieder beendet – die eigenen Daten werden nie berührt. Firefox läuft ohne Fenster mit einem
Wegwerf-Profil je Farbschema und wird über seine eingebaute Fernsteuerung (Marionette, nur auf 127.0.0.1) bedient; das eigene
Firefox-Profil bleibt unberührt.

Ein echtes 1440×900 großes Fenster mit Gerätepixel-Verhältnis 2 – kein Zoom der Seite: Nur so greifen die Regeln der App, die
von der Fensterbreite abhängen (Rechnungsseite), wie auf einem Bildschirm dieser Größe. Die Schriften sind auf die
Liberation-Schriften gestellt (maßgleich mit den üblichen Standardschriften): Die App legt keine Schrift fest, und mit einer
breiteren Standardschrift würden Spalten gekürzt. Fehlen sie, nimmt Firefox seine eigenen Standardschriften.

Die Seiten in ``WIDE`` (Rechnungen) bekommen ein 1920×1200 großes Fenster bei Verhältnis 1,5: Erst über 1440 Pixel Breite steht
das Rechnungsformular neben der Liste. Das Bild bleibt dabei 2880×1800 Bildpunkte groß.

Aufruf (im Projektordner)::

    python tools/screenshots_firefox.py                  # alle Seiten
    python tools/screenshots_firefox.py invoice-list     # nur die genannten (Dateinamen aus SHOTS)

Optional: ``UBUCHHALTUNG_SCREENSHOT_PORT`` (Standard 8097), ``UBUCHHALTUNG_FIREFOX`` (Pfad zu Firefox, Standard ``firefox``),
``UBUCHHALTUNG_MARIONETTE_PORT`` (Standard 2839). Voraussetzungen: Python mit den Abhängigkeiten aus ``requirements.txt``
(Pillow kommt mit pdfplumber) und ein Firefox, der ``--headless`` kennt.
"""
import base64
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'docs', 'screenshots')

# Seiten: Dateiname, Pfad – wie in tools/screenshots.mjs. Ohne ?from=&to= zeigt die App das laufende Jahr (die Demodaten sind
# relativ zum Startdatum datiert); die Monatsauswertungen zeigen ohne gewählten Zeitraum den laufenden Monat.
SHOTS = [
    ('dashboard', '/dashboard'),
    ('bwa', '/bwa'),
    ('susa', '/susa'),
    ('liquiditaet', '/liquiditaet'),
    ('transactions', '/transactions'),
    ('invoice-list', '/invoice'),
    ('assets', '/assets'),
    ('trips', '/trips'),
    ('worktime', '/worktime'),
]
WIDTH, HEIGHT, RATIO = 1440, 900, 2
# Die Rechnungsseite stellt das Formular erst über 1440 Pixel Fensterbreite neben die Liste und zeigt erst über 1700 Pixel alle
# Spalten der Liste (docs/regeln/oberflaeche.md). Diese Seiten bekommen deshalb ein breiteres Fenster bei kleinerem Maßstab –
# das Bild bleibt 2880×1800 Bildpunkte groß wie alle anderen.
WIDE = ('invoice-list',)
WIDE_WIDTH, WIDE_HEIGHT, WIDE_RATIO = 1920, 1200, 1.5      # 1,5 kann Firefox genau (1,6 nicht)
OUT_SIZE = (WIDTH * RATIO, HEIGHT * RATIO)
SCHEMES = (('light', '', 1), ('dark', '-dark', 0))      # Name, Anhang des Dateinamens, Wert der Firefox-Einstellung
_MEASURE = 'return [window.innerWidth, window.innerHeight, window.outerWidth, window.outerHeight, window.devicePixelRatio]'
_LOCALE = {'LANG': 'de_DE.UTF-8', 'LANGUAGE': 'de_DE:de', 'LC_ALL': 'de_DE.UTF-8', 'TZ': 'Europe/Berlin'}


class Marionette:
    """Kleinster Client für Firefox' Fernsteuerung: je Nachricht ``Länge:JSON``."""

    def __init__(self, port: int):
        for _ in range(120):
            try:
                self.sock = socket.create_connection(('127.0.0.1', port), timeout=60)
                break
            except OSError:
                time.sleep(0.5)
        else:
            raise SystemExit('Firefox-Fernsteuerung nicht erreichbar')
        self.count = 0
        self._read()                                    # Begrüßung

    def _read(self):
        length = b''
        while not length.endswith(b':'):
            chunk = self.sock.recv(1)
            if not chunk:
                raise SystemExit('Verbindung zu Firefox beendet')
            length += chunk
        size, data = int(length[:-1]), b''
        while len(data) < size:
            chunk = self.sock.recv(size - len(data))
            if not chunk:
                raise SystemExit('Verbindung zu Firefox beendet')
            data += chunk
        return json.loads(data)

    def call(self, name: str, **params):
        self.count += 1
        payload = json.dumps([0, self.count, name, params]).encode('utf-8')
        self.sock.sendall(str(len(payload)).encode() + b':' + payload)
        _kind, _number, error, result = self._read()
        if error:
            raise SystemExit(f'{name}: {error}')
        return result.get('value', result) if isinstance(result, dict) else result


def _profile(folder: str, override: int, control_port: int, ratio: float) -> None:
    """Die Einstellungen des Wegwerf-Profils: Auflösung, Farbschema, Schriften, Sprache – und nichts, was nach Hause telefoniert."""
    with open(os.path.join(folder, 'user.js'), 'w', encoding='utf-8') as prefs:
        prefs.write(f'user_pref("layout.css.devPixelsPerPx", "{float(ratio)}");\n'
                    f'user_pref("layout.css.prefers-color-scheme.content-override", {override});\n'
                    f'user_pref("ui.systemUsesDarkTheme", {1 - override});\n'
                    f'user_pref("marionette.port", {control_port});\n'
                    'user_pref("font.name.serif.x-western", "Liberation Serif");\n'
                    'user_pref("font.name.sans-serif.x-western", "Liberation Sans");\n'
                    'user_pref("font.name.monospace.x-western", "Liberation Mono");\n'
                    'user_pref("intl.accept_languages", "de-DE,de");\n'
                    'user_pref("intl.locale.requested", "de");\n'
                    'user_pref("browser.shell.checkDefaultBrowser", false);\n'
                    'user_pref("datareporting.policy.dataSubmissionEnabled", false);\n'
                    'user_pref("toolkit.telemetry.enabled", false);\n'
                    'user_pref("app.update.enabled", false);\n')


def _wait_for_server(url: str) -> None:
    for _ in range(120):
        try:
            if urllib.request.urlopen(url, timeout=2).status == 200:
                return
        except OSError:
            time.sleep(0.5)
    raise SystemExit('Server nicht erreichbar: ' + url)


def _size_window(client: Marionette, width: int, height: int, wanted_ratio: float) -> None:
    """Das Fenster so groß stellen, dass der Inhalt genau ``width``×``height`` CSS-Pixel misst (Rahmen und Leisten ausgeglichen;
    die Leisten ändern ihre Höhe mit der Breite, deshalb in ein paar Schritten)."""
    for _ in range(5):
        inner_w, inner_h, outer_w, outer_h, ratio = client.call('WebDriver:ExecuteScript', script=_MEASURE, args=[])
        if (inner_w, inner_h) == (width, height):
            break
        client.call('WebDriver:SetWindowRect', width=outer_w + width - inner_w, height=outer_h + height - inner_h)
        time.sleep(0.3)
    if (inner_w, inner_h) != (width, height) or abs(ratio - wanted_ratio) > 0.001:
        raise SystemExit(f'Fenster hat nicht die gewünschte Größe: {inner_w}×{inner_h} bei Verhältnis {ratio}')


def main() -> int:
    from PIL import Image          # erst hier: Das Modul lässt sich ohne Pillow einlesen (Test der Seitenliste)

    only = set(sys.argv[1:])                                 # ohne Angabe alle Seiten
    unknown = only - {name for name, _path in SHOTS}
    if unknown:
        raise SystemExit('Unbekannte Seite: ' + ', '.join(sorted(unknown)))
    app_port = os.environ.get('UBUCHHALTUNG_SCREENSHOT_PORT', '8097')
    control_port = int(os.environ.get('UBUCHHALTUNG_MARIONETTE_PORT', '2839'))
    firefox = os.environ.get('UBUCHHALTUNG_FIREFOX', 'firefox')
    base = f'http://127.0.0.1:{app_port}'

    work = tempfile.mkdtemp(prefix='ubuch-screens-')
    data_dir = os.path.join(work, 'app')
    os.mkdir(data_dir)
    for name in ('buch.css', 'favicon.ico'):                 # die App liefert sie relativ zum Arbeitsverzeichnis aus
        os.symlink(os.path.join(ROOT, name), os.path.join(data_dir, name))
    server = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, 'main.py')], cwd=data_dir,       # ./data entsteht dort
        env={**os.environ, 'UBUCHHALTUNG_DEMO': '1', 'UBUCHHALTUNG_PORT': app_port, 'UBUCHHALTUNG_HOST': '127.0.0.1',
             'PYTHONPATH': ROOT})
    browser = None
    try:
        _wait_for_server(base + '/')
        os.makedirs(OUT, exist_ok=True)
        chosen = [shot for shot in SHOTS if not only or shot[0] in only]
        windows = (('normal', WIDTH, HEIGHT, RATIO, [shot for shot in chosen if shot[0] not in WIDE]),
                   ('breit', WIDE_WIDTH, WIDE_HEIGHT, WIDE_RATIO, [shot for shot in chosen if shot[0] in WIDE]))
        for (scheme, suffix, override), (kind, width, height, ratio, shots) in (
                (scheme, window) for scheme in SCHEMES for window in windows if window[4]):
            profile = os.path.join(work, f'profil-{scheme}-{kind}')          # das Maßstab-Verhältnis ist eine Einstellung des Profils
            os.mkdir(profile)
            _profile(profile, override, control_port, ratio)
            browser = subprocess.Popen(
                [firefox, '--headless', '--no-remote', '--profile', profile, '--marionette',
                 f'--window-size={OUT_SIZE[0]},{OUT_SIZE[1] + 400}'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**os.environ, **_LOCALE})
            client = Marionette(control_port)
            client.call('WebDriver:NewSession', capabilities={})
            client.call('WebDriver:Navigate', url=base + '/about')
            _size_window(client, width, height, ratio)
            for file_name, path in shots:
                client.call('WebDriver:Navigate', url=base + path)
                time.sleep(0.4)                              # Schriften und Bilder der Seite
                shot = client.call('WebDriver:TakeScreenshot', full=False, hash=False)
                image = Image.open(io.BytesIO(base64.b64decode(shot))).convert('RGB')
                if image.size != OUT_SIZE:
                    raise SystemExit(f'Unerwartete Bildgröße {image.size} bei {file_name}{suffix}')
                target = os.path.join(OUT, f'{file_name}{suffix}.png')
                # Auf 256 Farben verkleinern, wie tools/screenshots.mjs
                image.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(target, optimize=True)
                print('✓', target, flush=True)
            try:
                client.call('Marionette:Quit')
            except SystemExit:
                pass                                         # Firefox beendet die Verbindung beim Schließen
            browser.wait(timeout=30)
            browser = None
    finally:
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
