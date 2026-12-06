# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Erzeugt die Symbole der mobilen Seiten für den Startbildschirm aus dem Symbol der App (``docs/icon.png``).

* ``icon-192.png`` und ``icon-512.png`` – die beiden Größen des Manifests (``manifest.webmanifest``), durchsichtiger Hintergrund
  wie die Vorlage.
* ``apple-touch-icon.png`` (180×180) – deckender weißer Hintergrund mit Rand: Ein durchsichtiges Symbol bekäme auf dem
  Startbildschirm eines iPhones einen schwarzen Hintergrund.

Die Vorlage misst 256×256 Bildpunkte: Das Symbol mit 512 Bildpunkten ist deshalb vergrößert und etwas weich. Liegt eine größere
Vorlage vor, ``docs/icon.png`` ersetzen (quadratisch) und dieses Werkzeug noch einmal laufen lassen.

Aufruf (im Projektordner)::

    python tools/make_mobile_icons.py

Braucht Pillow (kommt mit pdfplumber aus ``requirements.txt``). Die Dateien liegen in ``static/`` neben ``favicon.ico``; die
App liefert sie von dort aus.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(ROOT, 'docs', 'icon.png')
MANIFEST_SIZES = (192, 512)             # Dateien icon-<Größe>.png
TOUCH_NAME, TOUCH_SIZE = 'apple-touch-icon.png', 180
TOUCH_MARGIN = 18                       # Rand des Symbols auf der weißen Fläche, je Seite
TOUCH_BACKGROUND = (255, 255, 255)


def main() -> int:
    from PIL import Image

    source = Image.open(SOURCE).convert('RGBA')
    if source.width != source.height:
        raise SystemExit('Die Vorlage muss quadratisch sein: ' + SOURCE)
    for size in MANIFEST_SIZES:
        target = os.path.join(ROOT, 'static', f'icon-{size}.png')
        source.resize((size, size), Image.Resampling.LANCZOS).save(target, optimize=True)
        print('geschrieben:', target)
    inner = TOUCH_SIZE - 2 * TOUCH_MARGIN
    touch = Image.new('RGB', (TOUCH_SIZE, TOUCH_SIZE), TOUCH_BACKGROUND)
    small = source.resize((inner, inner), Image.Resampling.LANCZOS)
    touch.paste(small, (TOUCH_MARGIN, TOUCH_MARGIN), small)
    target = os.path.join(ROOT, 'static', TOUCH_NAME)
    touch.save(target, optimize=True)
    print('geschrieben:', target)
    return 0


if __name__ == '__main__':
    sys.exit(main())
