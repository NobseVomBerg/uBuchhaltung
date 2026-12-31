# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Grenzen für das Logo: Was eine kleine Datei beim Dekodieren kosten darf, und was ins PDF kommt.

* Höchstens ``MAX_LOGO_PIXELS`` Bildpunkte in jedem Format der Positivliste, entschieden, bevor etwas dekodiert ist; in einem JPEG höchstens ``MAX_JPEG_PARTS`` Durchgänge
  und ebenso viele Exif-Blöcke, entschieden, bevor Pillow es öffnet. Ein Bild nach dem anderen.
* Upload und PDF gehen denselben Weg (``pdf_core.logo_xobject``): Was der Upload annimmt, steht im PDF. Liegt dort ein Bild, das nicht hineinkommt (ältere Datei,
  zurückgespielte Sicherung), entsteht das Dokument ohne Logo, und der Nutzer erfährt es beim Erzeugen und beim Kontakt der eigenen Firma.
* Graustufen mit 16 Bit behalten ihre Helligkeit, ein Bild mit Palette oder 1 Bit bekommt beim Verkleinern glatte Kanten.

Alle Bilder und Namen sind erfundene Testwerte.
"""
import io
import json
import os
import struct
import sys
import threading
import time
import zlib

import pytest
from PIL import Image

import server.handlers as handlers
import userctx
from export import pdf_core
from export.pdf_core import LOGO_PIXELS_ERROR, LOGO_UNREADABLE_ERROR, MAX_JPEG_PARTS, MAX_LOGO_PIXELS, load_image_xobject, logo_problem
from export.pdf_worktime import generate_worktime_pdf
from server.pages_contacts import _contact_form
from tests.document_helpers import as_user, make_books, post_action, write_file
from tests.invoice_world import run_sql
from tests.test_logo_rules import SKIP_WEBP, logos_dir, upload
from tests.test_mixed_tax_mask import item, make_doc, world  # noqa: F401  (Fixture)
from tests.test_pdf_logo_transparency import rgb_pixels

MISSING = 'Das Logo fehlt im PDF. '
FORMATS = ['.png', '.gif', '.jpg', pytest.param('.webp', marks=SKIP_WEBP)]


def png(width, height, bits=1, color_type=0, row=None):
    """Ein PNG aus lauter gleichen Zeilen, von Hand gebaut (Vorgabe: schwarz, 1 Bit je Bildpunkt)."""
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    rows = zlib.compress((b'\0' + (row or bytes((width + 7) // 8))) * height)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, bits, color_type, 0, 0, 0)) + chunk(b'IDAT', rows) + chunk(b'IEND', b'')


def saved(image, kind, **options):
    buf = io.BytesIO()
    image.save(buf, kind, **options)
    return bytearray(buf.getvalue())


def small_file(extension, width, height):
    """Eine Datei von wenigen KB, deren Kopf ``width`` × ``height`` Bildpunkte nennt."""
    if extension == '.png':
        return png(width, height)
    if extension == '.gif':
        data = saved(Image.new('P', (8, 6)), 'GIF')
        data[6:10] = struct.pack('<HH', width, height)                    # die Leinwand, das Bild darauf bleibt klein
    elif extension == '.jpg':
        data = saved(Image.new('L', (8, 6)), 'JPEG')
        frame = data.index(b'\xff\xc0')
        data[frame + 5:frame + 9] = struct.pack('>HH', height, width)
    else:
        data = saved(Image.new('RGBA', (8, 6)), 'WEBP', save_all=True, append_images=[Image.new('RGBA', (8, 6), 'red')], lossless=True)
        assert data[12:16] == b'VP8X'
        data[24:30] = (width - 1).to_bytes(3, 'little') + (height - 1).to_bytes(3, 'little')
    return bytes(data)


def progressive_jpeg(scans):
    """Ein graues JPEG von 8 × 8 Bildpunkten in ``scans`` Durchgängen: der erste mit der Helligkeit, jeder weitere leer."""
    def segment(marker, data):
        return b'\xff' + bytes([marker]) + struct.pack('>H', len(data) + 2) + data
    one_symbol = bytes([1] + [0] * 15)
    head = (segment(0xDB, b'\0' + b'\1' * 64) + segment(0xC2, struct.pack('>BHHB', 8, 8, 8, 1) + b'\x01\x11\x00')
            + segment(0xC4, b'\x00' + one_symbol + b'\x00') + segment(0xC4, b'\x10' + one_symbol + b'\x00'))
    return (b'\xff\xd8' + head + segment(0xDA, b'\x01\x01\x00\x00\x00\x00') + b'\x7f'
            + (segment(0xDA, b'\x01\x01\x00\x01\x3f\x10') + b'\x7f') * (scans - 1) + b'\xff\xd9')


@pytest.fixture
def nothing_decoded(monkeypatch):
    """Jeder Versuch, etwas zu dekodieren, macht den Test am Ende rot (ein Fehler an Ort und Stelle hieße nur „lässt sich nicht lesen“)."""
    decoded = []
    monkeypatch.setattr(pdf_core, '_flat_rgb', decoded.append)
    yield
    assert decoded == []


@pytest.fixture
def nothing_opened(monkeypatch):
    """Dasselbe schon für das Öffnen: Auch der Kopf einer Datei kann Rechenzeit kosten."""
    opened = []
    monkeypatch.setattr(Image, 'open', lambda *args, **_kwargs: opened.append(args))
    yield
    assert opened == []


def store_logo(data, name='logo.png'):
    """Ein Bild an der App vorbei in den ``logos``-Ordner legen (ältere Datei, zurückgespielte Sicherung)."""
    return write_file(os.path.join(userctx.user_subdir('logos'), name), data)


def refused_everywhere(data, extension, sentence):
    """Der Upload lehnt ab und schreibt nichts; liegt die Datei schon da, gibt es kein Bild fürs PDF, sondern den Grund."""
    assert upload(f'logo{extension}', data)[0] == {'success': False, 'error': sentence}
    assert not os.path.exists(logos_dir()) or os.listdir(logos_dir()) == []
    hints = []
    assert load_image_xobject(store_logo(data, f'logo{extension}'), hints) is None and hints == [MISSING + sentence]


# ── Bildpunkte ───────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('extension', FORMATS)
@pytest.mark.parametrize('size', [(5001, 5000), (13000, 13000), (14000, 14000)], ids=['knapp', 'viele', 'über Pillows Grenze'])
@pytest.mark.filterwarnings('ignore::PIL.Image.DecompressionBombWarning')
def test_a_small_file_with_too_many_pixels_is_refused_before_anything_is_decoded(extension, size, nothing_decoded):
    data = small_file(extension, *size)
    assert len(data) < 100_000
    refused_everywhere(data, extension, LOGO_PIXELS_ERROR)


@pytest.mark.parametrize('size', [(5000, 5000), (25_000, 1000), (1000, 25_000)])
def test_a_picture_of_exactly_the_limit_is_still_a_logo(size):
    assert size[0] * size[1] == MAX_LOGO_PIXELS
    data = png(*size)
    assert upload('logo.png', data)[0] == {'success': True, 'path': 'data/logos/logo.png'}
    hints = []
    image = load_image_xobject(os.path.join(logos_dir(), 'logo.png'), hints)
    assert image['width'] <= 600 and image['height'] <= 320 and set(rgb_pixels(image)) == {(0, 0, 0)} and hints == []


def test_the_sentence_names_the_limit():
    assert f'höchstens {MAX_LOGO_PIXELS // 1_000_000} Megapixel, z. B. 5000 × 5000' in LOGO_PIXELS_ERROR and 5000 * 5000 == MAX_LOGO_PIXELS


# ── Teile eines JPEG ─────────────────────────────────────────────────────────────────────────

def jpeg_with_exif_blocks(blocks, picture=None):
    """Ein JPEG mit ``blocks`` Exif-Blöcken von je einem Byte hinter dem Anfang."""
    picture = bytes(saved(picture or Image.new('RGB', (8, 6)), 'JPEG'))
    return picture[:2] + b'\xff\xe1\x00\x09Exif\0\0x' * blocks + picture[2:]


@pytest.mark.parametrize('build', [progressive_jpeg, jpeg_with_exif_blocks], ids=['Durchgänge', 'Exif-Blöcke'])
def test_a_jpeg_has_a_limited_number_of_parts(build, nothing_opened):
    """Ein Durchgang rechnet über das ganze Bild, ein Exif-Block kopiert beim Öffnen alle vorigen – und beide brauchen in der Datei nur wenige Bytes."""
    refused_everywhere(build(MAX_JPEG_PARTS + 1), '.jpg', LOGO_UNREADABLE_ERROR)


def test_an_ordinary_jpeg_is_a_logo():
    real = bytes(saved(Image.effect_noise((900, 700), 60).convert('RGB'), 'JPEG', progressive=True, quality=95, exif=Image.Exif()))
    assert 3 < real.count(b'\xff\xda') < MAX_JPEG_PARTS / 5
    for data in (real, progressive_jpeg(MAX_JPEG_PARTS), jpeg_with_exif_blocks(MAX_JPEG_PARTS)):
        assert upload('logo.jpg', data)[0]['success'] is True


def test_a_photo_with_several_pictures_in_one_file_is_counted_too():
    """Handyfotos sind oft MPO: Pillow öffnet sie als JPEG und nennt sie danach anders."""
    photo = bytes(saved(Image.new('RGB', (8, 6)), 'MPO', save_all=True, append_images=[Image.new('RGB', (8, 6), 'red')]))
    assert Image.open(io.BytesIO(photo)).format == 'MPO' and photo.count(b'\xff\xda') == 2
    assert upload('foto.jpg', photo)[0]['success'] is True
    assert upload('foto.jpg', photo + b'\xff\xda' * (MAX_JPEG_PARTS - 1))[0] == {'success': False, 'error': LOGO_UNREADABLE_ERROR}


def test_the_parts_are_only_counted_in_a_jpeg():
    """In einem PNG sind dieselben Bytes ganz gewöhnliche Daten."""
    assert upload('logo.png', png(8, 6) + b'\xff\xdaExif\0\0' * (MAX_JPEG_PARTS + 1))[0]['success'] is True


# ── Größe der Datei ──────────────────────────────────────────────────────────────────────────

def test_a_stored_file_may_be_larger_than_an_upload_but_not_endless(monkeypatch):
    """Eine ältere oder von Hand abgelegte Datei über 5 MB bleibt das Logo. Gelesen wird nie mehr als die Grenze."""
    data = png(40, 30)
    path = store_logo(data + bytes(handlers.MAX_LOGO_BYTES))
    assert load_image_xobject(path) and logo_problem(path) is None
    monkeypatch.setattr(pdf_core, 'MAX_LOGO_FILE', len(data) + 7)
    hints, sizes = [], []
    assert load_image_xobject(store_logo(data + bytes(7)), hints) and hints == []
    assert load_image_xobject(store_logo(data + bytes(8)), hints) is None and hints == [MISSING + LOGO_UNREADABLE_ERROR]

    class Endless(io.RawIOBase):
        def read(self, size=-1):
            sizes.append(size)
            return data + bytes(size - len(data))
    with pytest.raises(pdf_core.LogoError):
        pdf_core.logo_xobject(Endless())
    assert sizes == [len(data) + 8]


# ── Eines nach dem anderen ───────────────────────────────────────────────────────────────────

def test_only_one_picture_is_decoded_at_a_time(monkeypatch):
    path = store_logo(png(40, 30))
    running, most, results, decode = [], [], [], pdf_core._flat_rgb

    def watched(image):
        running.append(1)
        most.append(len(running))
        time.sleep(0.02)
        try:
            return decode(image)
        finally:
            running.pop()
    monkeypatch.setattr(pdf_core, '_flat_rgb', watched)
    threads = [threading.Thread(target=lambda: results.append(load_image_xobject(path))) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert most == [1] * 5 and len(results) == 5 and all(result == results[0] and result for result in results)


def test_the_contact_form_waits_its_turn_too(monkeypatch):
    """Auch das bloße Öffnen kann Speicher kosten (ein GIF, dessen Fläche Pillow gleich füllt)."""
    path, locked = store_logo(png(40, 30)), []
    monkeypatch.setattr(pdf_core, '_open_logo', lambda _file: locked.append(pdf_core._ONE_LOGO.locked()))
    assert logo_problem(path) is None and locked == [True] and not pdf_core._ONE_LOGO.locked()


def test_a_picture_that_breaks_while_decoding_does_not_block_the_next():
    broken = png(400, 300, 8, 0, bytes(range(200)) * 2)[:-60]
    assert upload('logo.png', broken)[0] == {'success': False, 'error': LOGO_UNREADABLE_ERROR}
    assert upload('logo.png', png(40, 30))[0]['success'] is True


# ── Was sich nicht lesen lässt ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize('data', [
    pytest.param(b'\x89PNG\r\n\x1a\n', id='nur der Anfang'),
    pytest.param(png(400, 300, 8, 0, bytes(range(200)) * 2)[:-60], id='abgebrochen'),
    pytest.param(b'\x89PNG\r\n\x1a\n' + b'<script>alert(1)</script>', id='anderer Inhalt')])
def test_a_picture_that_cannot_be_read_is_refused_and_named(data, capsys):
    refused_everywhere(data, '.png', LOGO_UNREADABLE_ERROR)
    assert "logo.png': " in capsys.readouterr().out                          # Datei und Ursache stehen im Server-Log


def test_without_pillow_there_is_a_document_without_a_logo(monkeypatch):
    path = store_logo(png(40, 30))
    monkeypatch.setitem(sys.modules, 'PIL', None)
    hints = []
    assert load_image_xobject(path, hints) is None and hints == [MISSING + LOGO_UNREADABLE_ERROR]
    assert load_image_xobject(None, hints) is None and load_image_xobject(path + '.fehlt', hints) is None and len(hints) == 1


# ── Der Nutzer erfährt es ────────────────────────────────────────────────────────────────────

TOO_MANY = png(5001, 5000)


@pytest.fixture
def own_logo(world):
    """Die eigene Firma trägt ein Logo mit zu vielen Bildpunkten."""
    store_logo(TOO_MANY)
    run_sql(world.db, "UPDATE Contacts SET Logo = 'data/logos/logo.png' WHERE ID = ?", world.own)
    return world


def test_an_invoice_without_its_logo_says_so(own_logo):
    doc_id = make_doc('invoice', own_logo, [item(1, 'Beratung', 100.0, 19)], mixed=False)
    result = handlers.handle_invoice_pdf_generate(doc_id)
    assert result['error'] is None and result['hints'] == [MISSING + LOGO_PIXELS_ERROR]
    with open(result['pdf_path'], 'rb') as file:
        assert b'/Subtype /Image' not in file.read()
    store_logo(png(40, 30))
    result = handlers.handle_invoice_pdf_generate(doc_id)
    assert result['hints'] == []
    with open(result['pdf_path'], 'rb') as file:
        assert b'/Subtype /Image' in file.read()


def test_sending_an_invoice_says_so_too(own_logo):
    doc_id = make_doc('invoice', own_logo, [item(1, 'Beratung', 100.0, 19)], mixed=False)
    assert handlers._ensure_sent_documents(own_logo.db, doc_id, 'draft', 'sent') == f'Status gesetzt, aber: {MISSING}{LOGO_PIXELS_ERROR}'


def test_the_quote_button_names_the_logo_and_the_missing_characters(auto_login, server_port):
    books = make_books(auto_login)
    with as_user():
        store_logo(TOO_MANY)
    run_sql(books.db, "UPDATE Contacts SET Logo = 'data/logos/logo.png' WHERE ID = ?", books.own)
    answer = json.loads(post_action(server_port, f'/quote/pdf_generate?id={books.quote}', books.csrf).text)
    assert answer['success'] is True and answer['warning'] == MISSING + LOGO_PIXELS_ERROR
    run_sql(books.db, "UPDATE InvoiceItems SET Description = '漢字' WHERE InvoiceId = ?", books.quote)
    answer = json.loads(post_action(server_port, f'/quote/pdf_generate?id={books.quote}', books.csrf).text)
    assert answer['warning'] == f'{MISSING}{LOGO_PIXELS_ERROR} Diese Zeichen kann das PDF nicht drucken, dort steht „?“: 字 漢'


def test_the_timesheet_is_printed_without_the_logo(tmp_db):
    store_logo(TOO_MANY)
    tmp_db.insert_contact(contact_type='own', entity_type='company', display_name='Muster GmbH', company_name='Muster GmbH', logo='data/logos/logo.png')
    person = tmp_db.insert_contact(contact_type='employee', entity_type='person', display_name='Erika Probe', first_name='Erika', last_name='Probe')
    pdf = generate_worktime_pdf(tmp_db, person, '2026-03-01', '2026-03-31', store=False)[0]
    assert pdf.startswith(b'%PDF') and b'/Subtype /Image' not in pdf


@pytest.mark.parametrize('contact_type, data, hint', [
    ('own', TOO_MANY, MISSING + LOGO_PIXELS_ERROR),
    ('own', b'\x89PNG\r\n\x1a\n', MISSING + LOGO_UNREADABLE_ERROR),
    ('own', png(40, 30), None),
    ('customer', TOO_MANY, None),                                               # das Logo eines Kunden steht in keinem PDF
], ids=['zu viele Bildpunkte', 'nicht lesbar', 'in Ordnung', 'Kunde'])
def test_the_own_contact_says_why_its_logo_is_not_in_the_pdf(tmp_db, contact_type, data, hint, nothing_decoded):
    store_logo(data)
    tmp_db.insert_contact(contact_type=contact_type, entity_type='company', display_name='Muster GmbH', company_name='Muster GmbH', logo='data/logos/logo.png')
    contact = list(tmp_db.fetch_contacts(contact_type=contact_type))[0]
    page = _contact_form(tmp_db, '/x', entity_type='company', c=contact)
    assert '<img src="/data/logos/logo.png" class="logo-preview">' in page
    assert (f'⚠ {hint}' in page) if hint else (MISSING not in page and '⚠' not in page)


# ── Graustufen mit 16 Bit, Palette und 1 Bit ─────────────────────────────────────────────────

def test_a_gray_picture_with_16_bits_keeps_its_brightness():
    row = struct.pack('>5H', 0, 0x4000, 0x8000, 0xC000, 0xFFFF)
    image = load_image_xobject(store_logo(png(5, 1, 16, 0, row)))
    assert rgb_pixels(image) == [(value,) * 3 for value in (0, 64, 128, 192, 255)]


def test_a_large_gray_picture_with_16_bits_is_scaled_like_any_other():
    row = struct.pack('>1200H', *([0x2000] * 600 + [0xE000] * 600))
    image = load_image_xobject(store_logo(png(1200, 600, 16, 0, row)))
    assert (image['width'], image['height']) == (600, 300)
    pixels = rgb_pixels(image)
    assert pixels[0] == pixels[250] == (32,) * 3 and pixels[350] == pixels[-1] == (224,) * 3


@pytest.mark.parametrize('mode', ['P', '1'])
def test_a_large_picture_with_a_palette_gets_smooth_edges(mode):
    """Eine schräge Kante auf 1200 × 640 Bildpunkten: Verkleinert liegen an ihr Mischfarben, keine Treppe aus zwei Farben."""
    picture = Image.new('L', (1200, 640), 255)
    picture.putdata([0 if x < 300 + y // 3 else 255 for y in range(640) for x in range(1200)])
    picture = picture.convert('1', dither=Image.Dither.NONE) if mode == '1' else picture.quantize(2, dither=Image.Dither.NONE)
    assert picture.mode == mode
    image = load_image_xobject(store_logo(bytes(saved(picture, 'PNG'))))
    assert (image['width'], image['height']) == (600, 320)
    pixels = rgb_pixels(image)
    assert pixels[0] == (0, 0, 0) and pixels[599] == (255, 255, 255)
    assert len([p for p in pixels if 40 < p[0] < 215]) > 200
