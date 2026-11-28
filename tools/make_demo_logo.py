# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Zeichnet das Logo der erfundenen Demo-Firma (``seed_data/test/demo_logo.png``).

Ein schlichtes Zeichen – ein abgerundetes Quadrat mit dem Anfangsbuchstaben – und daneben der Firmenname der Testdaten. Frei
erfunden; es ahmt kein vorhandenes Logo nach. Der Demo-Modus legt die Datei beim Anlegen der Demodaten als Logo der eigenen
Firma ab (``demo._install_logo``).

Das Bild hat das Seitenverhältnis des Logo-Platzes der Rechnungsmaske (150×80) in vierfacher Größe und einen durchsichtigen
Hintergrund: Das Rechnungsblatt ist in beiden Farbschemata weiß.

Aufruf (im Projektordner)::

    python tools/make_demo_logo.py

Braucht Pillow (kommt mit pdfplumber aus ``requirements.txt``) und die Schriften Liberation Sans Bold und Regular;
``UBUCHHALTUNG_LOGO_FONT_BOLD``/``UBUCHHALTUNG_LOGO_FONT_REGULAR`` nennen andere Schriftdateien.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(ROOT, 'seed_data', 'test', 'demo_logo.png')
SIZE = (600, 320)                       # 150×80 in vierfacher Größe
NAME, FORM = 'Muster', 'GmbH'           # die eigene Firma der Testdaten (seed_data/test/test_contacts.json)
MARK_COLOUR = (31, 95, 139, 255)        # ruhiges Blau
INK = (36, 52, 71, 255)                 # dunkles Schiefer für den Namen
MUTED = (104, 118, 135, 255)            # gedämpft für die Rechtsform
FONT_BOLD = '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf'
FONT_REGULAR = '/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf'


def main() -> int:
    from PIL import Image, ImageDraw, ImageFont

    bold = os.environ.get('UBUCHHALTUNG_LOGO_FONT_BOLD', FONT_BOLD)
    regular = os.environ.get('UBUCHHALTUNG_LOGO_FONT_REGULAR', FONT_REGULAR)
    for path in (bold, regular):
        if not os.path.isfile(path):
            print('Schriftdatei fehlt: ' + path)
            return 1

    image = Image.new('RGBA', SIZE, (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    # Das Zeichen: abgerundetes Quadrat mit dem Anfangsbuchstaben, darunter ein schmaler Strich wie eine Summenlinie
    left, top, edge = 24, 60, 200
    draw.rounded_rectangle((left, top, left + edge, top + edge), radius=36, fill=MARK_COLOUR)
    letter = ImageFont.truetype(bold, 150)
    box = draw.textbbox((0, 0), NAME[0], font=letter)
    draw.text((left + (edge - (box[2] - box[0])) / 2 - box[0], top + 14 - box[1]), NAME[0], font=letter, fill=(255, 255, 255, 255))
    draw.rounded_rectangle((left + 44, top + edge - 38, left + edge - 44, top + edge - 28), radius=5, fill=(255, 255, 255, 230))

    # Der Name daneben, die Rechtsform gedämpft darunter
    text_left = left + edge + 34
    name_font, form_font = ImageFont.truetype(bold, 92), ImageFont.truetype(regular, 58)
    name_box = draw.textbbox((0, 0), NAME, font=name_font)
    draw.text((text_left - name_box[0], top + 26 - name_box[1]), NAME, font=name_font, fill=INK)
    form_box = draw.textbbox((0, 0), FORM, font=form_font)
    draw.text((text_left - form_box[0], top + 126 - form_box[1]), FORM, font=form_font, fill=MUTED)

    os.makedirs(os.path.dirname(TARGET), exist_ok=True)
    image.save(TARGET, optimize=True)
    print('✓', TARGET, image.size, os.path.getsize(TARGET), 'Bytes')
    return 0


if __name__ == '__main__':
    sys.exit(main())
