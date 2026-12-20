# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Logo mit Transparenz im PDF: ``load_image_xobject`` legt es auf Weiß.

Ein transparenter Bildpunkt wird weiß (nie schwarz), ein deckender bleibt, wie er ist, ein halbtransparenter wird
auf Weiß gemischt – für Alphakanal (RGBA, LA, WEBP), transparente Palettenfarbe (GIF, PNG) und Farbschlüssel (L und
RGB mit ``transparency``; bei 16 Bit bleibt der Schlüssel unbeachtet). Ein großes Bild mit Farbschlüssel wird erst nach RGBA gewandelt und dann verkleinert: Der
Schlüssel mischt sich nicht dunkel in die Ränder. Ein Bild ohne Transparenz bleibt unverändert (schwarz bleibt
schwarz). Das Ergebnis bleibt ein flaches RGB-Bild ohne SMask (PDF/A-3).

Alle Bilder sind erfundene Testwerte.
"""
import struct
import zlib

import pytest
from PIL import Image, features

import demo
from export.pdf_core import load_image_xobject

WHITE = (255, 255, 255)
SKIP_WEBP = pytest.mark.skipif(not features.check('webp'), reason='dieses Pillow kann kein WEBP')


def rgb_pixels(image):
    """Die RGB-Bildpunkte des XObjects, zeilenweise."""
    data = zlib.decompress(image['data'])
    assert len(data) == image['width'] * image['height'] * 3          # flaches RGB, kein Alphakanal
    return [tuple(data[i:i + 3]) for i in range(0, len(data), 3)]


def on_white(color, alpha):
    """Farbe mit Deckkraft ``alpha`` (0–255) auf Weiß gemischt."""
    return tuple(c * alpha / 255 + 255 * (255 - alpha) / 255 for c in color)


def assert_close(actual, expected):
    assert all(abs(a - e) <= 1 for a, e in zip(actual, expected)), (actual, expected)


def load(tmp_path, img, name, **save_args):
    path = tmp_path / name
    img.save(path, **save_args)
    image = load_image_xobject(str(path))
    assert image and image['filter'] == '/FlateDecode' and 'smask' not in image
    assert (image['width'], image['height']) == img.size
    return rgb_pixels(image)


def row(mode, values):
    img = Image.new(mode, (len(values), 1))
    img.putdata(values)
    return img


@pytest.mark.parametrize('extension', ['.png', pytest.param('.webp', marks=SKIP_WEBP)])
def test_rgba_transparent_becomes_white_opaque_stays_half_is_mixed(tmp_path, extension):
    img = row('RGBA', [(0, 0, 0, 0), (10, 20, 30, 0), (200, 30, 40, 255), (0, 0, 255, 128)])
    save_args = {'lossless': True} if extension == '.webp' else {}
    pixels = load(tmp_path, img, f'logo{extension}', **save_args)
    assert pixels[0] == WHITE and pixels[1] == WHITE
    assert pixels[2] == (200, 30, 40)
    assert_close(pixels[3], on_white((0, 0, 255), 128))


def test_gray_with_alpha(tmp_path):
    pixels = load(tmp_path, row('LA', [(0, 0), (80, 255), (0, 128)]), 'logo.png')
    assert pixels[0] == WHITE
    assert pixels[1] == (80, 80, 80)
    assert_close(pixels[2], on_white((0, 0, 0), 128))


def palette_row():
    img = row('P', [0, 1, 2])
    img.putpalette([0, 0, 0, 200, 30, 40, 0, 0, 255] + [0] * (256 * 3 - 9))
    return img


def test_gif_with_transparent_palette_color(tmp_path):
    pixels = load(tmp_path, palette_row(), 'logo.gif', transparency=0)
    assert pixels[0] == WHITE
    assert pixels[1] == (200, 30, 40) and pixels[2] == (0, 0, 255)


def test_png_palette_with_alpha_per_color(tmp_path):
    pixels = load(tmp_path, palette_row(), 'logo.png', transparency=bytes([0, 255, 128]))
    assert pixels[0] == WHITE
    assert pixels[1] == (200, 30, 40)
    assert_close(pixels[2], on_white((0, 0, 255), 128))


@pytest.mark.parametrize('mode, key, other', [
    ('L', 0, 200),
    ('RGB', (0, 0, 0), (200, 30, 40)),
])
def test_color_key_becomes_white(tmp_path, mode, key, other):
    pixels = load(tmp_path, row(mode, [key, other]), 'logo.png', transparency=key)
    assert pixels[0] == WHITE
    assert pixels[1] == ((other,) * 3 if mode == 'L' else other)


def rgb16_png(pixels, key):
    """Ein PNG mit 16 Bit je Kanal und Farbschlüssel (tRNS), von Hand – eine Zeile aus ``pixels``."""
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    raw = b'\0' + b''.join(struct.pack('>HHH', *p) for p in pixels)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', len(pixels), 1, 16, 2, 0, 0, 0))
            + chunk(b'tRNS', struct.pack('>HHH', *key)) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


def test_color_key_with_16_bits_is_ignored_and_no_wrong_pixel_turns_white(tmp_path):
    """Pillow vergliche den 16-Bit-Schlüssel mit dem falschen Byte: Schwarz würde weiß. Der Schlüssel bleibt unbeachtet."""
    path = tmp_path / 'logo.png'
    path.write_bytes(rgb16_png([(0, 0, 0), (0x8000, 0x8000, 0x8000)], key=(0x8000, 0x8000, 0x8000)))
    assert rgb_pixels(load_image_xobject(str(path))) == [(0, 0, 0), (128, 128, 128)]
    gray = Image.new('I;16', (2, 1))
    gray.putdata([0, 0x8000])
    gray.save(path, transparency=0x8000)
    assert rgb_pixels(load_image_xobject(str(path)))[0] == (0, 0, 0)


def test_large_logo_with_color_key_has_no_dark_edges_after_scaling(tmp_path):
    """Verkleinert wird nach dem Wandeln: Sonst mischte LANCZOS den schwarzen Schlüssel in die Ränder der Fläche."""
    img = Image.new('RGB', (1200, 640), (0, 0, 0))
    for x in range(100, 1100, 50):                                     # helle Streifen auf transparentem Grund
        img.paste((220, 220, 220), (x, 100, x + 23, 540))
    path = tmp_path / 'logo.png'
    img.save(path, transparency=(0, 0, 0))
    image = load_image_xobject(str(path))
    assert (image['width'], image['height']) == (600, 320)
    pixels = rgb_pixels(image)
    assert pixels[0] == WHITE
    assert min(min(p) for p in pixels) >= 200


def test_opaque_image_keeps_its_colors(tmp_path):
    """Gegenprobe: ohne Transparenz bleibt Schwarz schwarz."""
    pixels = load(tmp_path, row('RGB', [(0, 0, 0), (200, 30, 40)]), 'logo.png')
    assert pixels == [(0, 0, 0), (200, 30, 40)]


def test_demo_logo_background_is_white():
    image = load_image_xobject(demo.DEMO_LOGO)
    assert (image['width'], image['height']) == (600, 320)
    assert rgb_pixels(image)[0] == WHITE                              # Ecke: im Original (0, 0, 0, 0)
