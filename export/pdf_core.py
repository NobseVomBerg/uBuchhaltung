# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Gemeinsame PDF-Primitive (abhängigkeitsarm, ohne externe PDF-Bibliothek).

Wird von den spezifischen Generatoren genutzt:
  - export/pdf_invoice.py   – Rechnungs-PDF
  - export/pdf_worktime.py  – Arbeitszeit-/Monatsstundenzettel

Bereitgestellt werden:
  - escape_pdf_string(s)              – String-Literale für ``(…)``-Syntax escapen
  - LOGO_CONTENT_TYPES, logo_extension, logo_content_matches
                                      – Positivliste der Logo-Dateien (Endung, Kennbytes)
  - resolve_logo_path(logo)           – gespeicherten Logo-Wert in eine ladbare Datei auflösen
  - logo_xobject(file)                – Bild (Logo) als komprimiertes RGB-XObject (Transparenz auf Weiß) oder ``LogoError``
  - load_image_xobject(path, hints)   – dasselbe für ein Dokument: Kommt das Bild nicht hinein, entsteht es ohne Logo
  - logo_problem(path)                – warum ein Logo nicht ins PDF kommt, als Satz
  - build_multi_page_pdf(pages, ...)  – A4-PDF/A aus Content-Operatoren je Seite bauen

Schriften im erzeugten PDF (eingebettet, PDF/A-3b):  /F1 Liberation Sans ·
/F2 Liberation Sans Bold · /F3 Liberation Sans Italic (metrisch = Helvetica)
Ein Zeichen, das WinAnsi nicht hat (``pdf_text``), steht in ``/F1U``–``/F3U``: derselben Schrift, nach Unicode kodiert. Wer eine Seite
aufbaut, merkt davon nichts: Er schreibt ``(…) Tj`` wie immer.
Ein optionales Bild ist als  /Logo  in den Page-Resources referenzierbar.
"""
import contextlib
import io
import os
import re
import threading
import zlib

from .pdf_text import WINANSI, accent_shifts, printed_text


def safe_filename_component(text) -> str:
    """Text als Bestandteil eines Dateinamens bereinigen.

    Entfernt unter Windows/Linux unzulässige Zeichen (``<>:"/\\|?*``) und
    Steuerzeichen, normalisiert Whitespace. Umlaute bleiben erhalten.
    Dient der Namenskonvention "[Nummer] [Kundenname]" (todo #1).
    """
    cleaned = ''.join(c for c in str(text or '')
                      if c not in '<>:"/\\|?*' and ord(c) >= 32)
    return ' '.join(cleaned.split())


def cut_bytes(text, limit) -> str:
    """``text`` auf höchstens ``limit`` Bytes in UTF-8 gekürzt (so zählen Dateisysteme die Länge eines Namens) – nie mitten in einem Zeichen; ein gekürzter
    Rest, der mit Punkt oder Leerzeichen endet, verliert sie. Was ohnehin passt, bleibt, wie es ist."""
    encoded = text.encode('utf-8')
    if len(encoded) <= limit:
        return text
    return encoded[:limit].decode('utf-8', 'ignore').rstrip('. ')


def escape_pdf_string(s: str) -> str:
    """Sonderzeichen für ein PDF-String-Literal (``(…)``-Syntax) maskieren.

    Innerhalb eines ``(…)``-Literals müssen Backslash, ``(`` und ``)`` mit einem
    vorangestellten Backslash geschützt werden.
    """
    s = s.replace('\\', '\\\\')
    s = s.replace('(', '\\(')
    s = s.replace(')', '\\)')
    return s


def logo_display_size(image, max_width_pt, max_height_pt):
    """Anzeigegröße (in pt) für ein Logo-XObject berechnen.

    Entkoppelt die *Pixel*-Auflösung des Bildes von seiner *Darstellungsgröße* auf
    der Seite: das Bild wird (seitenverhältnis-erhaltend) in eine Box aus
    ``max_width_pt`` × ``max_height_pt`` Punkten eingepasst. Weil das Bild deutlich
    mehr Pixel als Punkte hat, wird es dadurch gestochen scharf statt verpixelt.
    """
    pw, ph = image.get('width', 0), image.get('height', 0)
    if pw <= 0 or ph <= 0:
        return float(max_width_pt), float(max_height_pt)
    scale = min(max_width_pt / pw, max_height_pt / ph)
    return pw * scale, ph * scale


# Logo-Dateien: Positivliste der Endungen mit ihrem Content-Type. Es sind die Formate, die
# ``logo_xobject`` über Pillow lädt (PNG, JPEG, GIF und – mit dem libwebp des Pillow-Pakets –
# WEBP). Upload (``server/handlers.py``), Auslieferung (``server/app.py``, ``server/pages.py``) und
# ``resolve_logo_path`` nehmen dieselbe Liste. SVG und HTML gehören bewusst nicht dazu: Eine so
# ausgelieferte Datei wäre ein Skript im Ursprung der App.
LOGO_CONTENT_TYPES = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.gif': 'image/gif',
    '.webp': 'image/webp',
}

# Die Pillow-Formatnamen dazu, aus derselben Liste abgeleitet: Sie heißen wie der Teil des Content-Types hinter dem
# „/“, groß geschrieben (PNG, JPEG, GIF, WEBP). ``_open_logo`` öffnet nur diese Formate – eine Datei mit der
# Endung ``.png`` und anderem Inhalt (TIFF, EPS, PSD …; Altbestand, zurückgespielte Sicherung) ginge sonst an einen
# anderen Decoder von Pillow.
LOGO_PILLOW_FORMATS = tuple(sorted({content_type.split('/')[1].upper() for content_type in LOGO_CONTENT_TYPES.values()}))

# Was ein Logo kosten darf, gleich wie klein die Datei ist: Ein Bildpunkt belegt beim Dekodieren bis zu 16 Bytes (WEBP). In einem JPEG rechnet jeder Durchgang über das ganze
# Bild (üblich ist höchstens ein Dutzend), und schon beim Öffnen kopiert Pillow für jeden Exif-Block alle vorigen (üblich ist einer). ``_open_logo`` prüft das vorher.
# Ein Upload hat höchstens 5 MB (``handlers.MAX_LOGO_BYTES``), eine ältere oder zurückgespielte Datei darf größer sein
MAX_LOGO_PIXELS = 25_000_000
MAX_JPEG_PARTS = 100
MAX_LOGO_FILE = 20 * 1024 * 1024
_ONE_LOGO = threading.Lock()             # eines nach dem anderen: Viele Anfragen zugleich brauchen nicht mehr Speicher als eine

# Darauf wird ein größeres Bild verkleinert (Bildpunkte): bewusst mehr, als es im PDF an Punkten misst, damit es scharf bleibt (``logo_display_size``)
_LOGO_SIZE = (600, 320)

# Feste Sätze für die Oberfläche
LOGO_PIXELS_ERROR = 'Das Bild hat zu viele Bildpunkte (höchstens 25 Megapixel, z. B. 5000 × 5000). Bitte verkleinern und erneut hochladen.'
LOGO_UNREADABLE_ERROR = 'Das Bild lässt sich nicht lesen. Bitte als PNG speichern und erneut hochladen.'


class LogoError(ValueError):
    """Dieses Bild kommt nicht ins PDF. Der Text ist einer der festen Sätze, die Ursache steht in ``__cause__`` (nur fürs Server-Log)."""


# Kennbytes am Dateianfang je Endung (WEBP: ``RIFF`` + 4 Bytes + ``WEBP``, siehe ``logo_content_matches``)
_LOGO_SIGNATURES = {
    '.png': (b'\x89PNG\r\n\x1a\n',),
    '.jpg': (b'\xff\xd8\xff',),
    '.jpeg': (b'\xff\xd8\xff',),
    '.gif': (b'GIF87a', b'GIF89a'),
}


def logo_extension(filename):
    """Endung (klein, mit Punkt), wenn sie zur Positivliste der Logo-Dateien gehört, sonst ``None``."""
    extension = os.path.splitext(str(filename or ''))[1].lower()
    return extension if extension in LOGO_CONTENT_TYPES else None


def logo_content_matches(extension, data):
    """Passen die ersten Bytes der Datei zur Endung (``.png`` → PNG, ``.jpg``/``.jpeg`` → JPEG usw.)?"""
    if extension == '.webp':
        return len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP'
    return data.startswith(_LOGO_SIGNATURES.get(extension, ()))


def resolve_logo_path(logo):
    """Gespeicherten Logo-Wert in einen physischen Dateipfad für die PDF-
    Einbettung auflösen. Liefert ``None``, wenn es dafür keine Datei gibt.

    In der DB steht der *logische* Pfad ``data/logos/<datei>`` (bzw. ein
    ``/seed_data/private/…``-Pfad); im Mehrbenutzer-Modus liegt die Datei physisch
    unter ``data/users/<user>/logos/<datei>``. Gültig ist nur der **Dateiname**:
    - im ``logos``-Verzeichnis des aktuellen Nutzers oder
    - unter ``seed_data/private``, wenn der gespeicherte Wert diesen Ordner nennt,
    und nur mit einer Endung der Positivliste (``LOGO_CONTENT_TYPES``). Das Ergebnis
    muss nach ``realpath`` im Ordner liegen (kein Link nach außen). Jeder andere Wert –
    ein beliebiger Dateipfad, ``../``, das Verzeichnis eines anderen Nutzers – ergibt
    ``None``: kein Logo im PDF, kein Fehler. Sonst ließe sich über das Logo-Feld jede
    lesbare Bilddatei des Servers in ein PDF einbetten.
    """
    if not logo:
        return None
    s = str(logo).strip().replace('\\', '/')
    if s.startswith(('http://', 'https://')):
        return None                      # Remote-URLs koennen wir nicht einbetten
    name = os.path.basename(s)
    if not logo_extension(name):
        return None
    folders = []
    try:
        import userctx
        folders.append(userctx.user_subdir('logos', create=False))
    except Exception:
        pass
    # Geteiltes Privat-Seed-Logo (Eigentuemer-Setup)
    if 'seed_data/private' in s:
        folders.append(os.path.join('seed_data', 'private'))
    for folder in folders:
        try:
            base = os.path.realpath(folder)
            target = os.path.realpath(os.path.join(base, name))
        except (OSError, ValueError):
            continue
        if target.startswith(base + os.sep) and logo_extension(target) and os.path.isfile(target):
            return target
    return None


@contextlib.contextmanager
def _logo_errors():
    """Was beim Öffnen oder Dekodieren scheitert, gleich mit welcher Ausnahme (auch ohne Pillow), wird ``LogoError``."""
    try:
        yield
    except LogoError:
        raise
    except Exception as error:
        raise LogoError(LOGO_UNREADABLE_ERROR) from error


def _open_logo(file):
    """Ein Bild öffnen, ohne es zu dekodieren. ``LogoError``, wenn es mehr Bildpunkte hat, als ein Logo haben darf, oder ein JPEG zu viele Teile.

    Es werden nur die Formate der Logo-Positivliste geöffnet (``LOGO_PILLOW_FORMATS``: PNG, JPEG, GIF, WEBP), gleich wie die Datei heißt."""
    from PIL import Image
    data = file.read(MAX_LOGO_FILE + 1)
    jpeg_parts = max(data.count(b'\xff\xda'), data.count(b'Exif\0\0')) if data.startswith(b'\xff\xd8') else 0       # die Marken, mit denen ein Durchgang und ein Exif-Block beginnen
    if len(data) > MAX_LOGO_FILE or jpeg_parts > MAX_JPEG_PARTS:
        raise LogoError(LOGO_UNREADABLE_ERROR)
    try:
        img = Image.open(io.BytesIO(data), formats=LOGO_PILLOW_FORMATS)
    except Image.DecompressionBombError as error:                # Pillows eigene Grenze, sie liegt höher
        raise LogoError(LOGO_PIXELS_ERROR) from error
    if img.width * img.height > MAX_LOGO_PIXELS:
        raise LogoError(LOGO_PIXELS_ERROR)
    return img


def _flat_rgb(img):
    """Ein geöffnetes Bild dekodieren, auf ``_LOGO_SIZE`` verkleinern und als flaches RGB-Bild liefern.

    Ein Bild mit Transparenz (Alphakanal, transparente Palettenfarbe, Farbschlüssel bis 8 Bit)
    wird auf Weiß gelegt – vor dem Verkleinern nach RGBA, damit der Farbschlüssel nicht in die
    Ränder gemischt wird. Keine SMask: Das Rechnungs-PDF ist PDF/A-3, ein flaches RGB-Bild genügt.
    """
    from PIL import Image
    # Ein Farbschlüssel bei 16 Bit je Kanal (PNG) bleibt unbeachtet: Pillow vergliche ihn mit dem falschen
    # Byte und machte falsche Bildpunkte weiß.
    tile_mode = img.tile[0][3] if img.tile else None
    sixteen_bit = img.mode.startswith('I') or (isinstance(tile_mode, str) and ';16' in tile_mode)
    transparent = img.mode in ('RGBA', 'LA', 'PA') or ('transparency' in img.info and not sixteen_bit)
    if transparent:
        img = img.convert('RGBA')
    elif img.mode.startswith('I'):                               # Graustufen mit 16 Bit: Pillow kappte sie bei 255, fast alles würde weiß
        img = img.point(lambda value: value / 256).convert('L')
    elif img.mode in ('1', 'P'):                                 # ohne Mischfarben bekämen die Kanten beim Verkleinern Treppen
        img = img.convert('RGB')
    img.thumbnail(_LOGO_SIZE, Image.Resampling.LANCZOS)
    if transparent:
        flat = Image.new('RGB', img.size, (255, 255, 255))
        flat.paste(img, mask=img.getchannel('A'))
        return flat
    return img if img.mode == 'RGB' else img.convert('RGB')


def logo_xobject(file):
    """Ein Bild (offene Datei) als komprimiertes DeviceRGB-XObject: ein dict mit ``data`` (zlib-komprimierte RGB-Bytes), ``width``, ``height`` und ``filter``
    ('/FlateDecode'). ``LogoError``, wenn es nicht ins PDF kommt – der Upload fragt hier vorher, das Dokument danach: Was er annimmt, steht auch im PDF."""
    with _logo_errors(), _ONE_LOGO:
        img = _flat_rgb(_open_logo(file))                        # ohne eigenen Namen: Sonst bliebe das große Bild neben dem kleinen im Speicher
        return {'data': zlib.compress(img.tobytes()), 'width': img.width, 'height': img.height, 'filter': '/FlateDecode'}


def _missing_logo(error):
    return f'Das Logo fehlt im PDF. {error}'


def logo_problem(path):
    """Warum die Logo-Datei ``path`` nicht ins PDF kommt, als Satz – ``None``, wenn es keine gibt oder nichts dagegen spricht. Dekodiert wird hier nichts: Eine Datei, die
    erst mitten im Bild abbricht, fällt nicht auf."""
    if not path:
        return None
    try:
        with _logo_errors(), _ONE_LOGO, open(path, 'rb') as file:
            _open_logo(file)
    except LogoError as error:
        return _missing_logo(error)
    return None


def load_image_xobject(path, hints=None):
    """Das Logo eines Dokuments (:func:`logo_xobject`) oder ``None``: keine Datei, oder das Bild kommt nicht hinein. Dann entsteht das Dokument ohne Logo, ``hints`` (Liste)
    nimmt den Satz dazu auf, die Ursache steht im Server-Log."""
    if not path or not os.path.exists(path):
        return None
    try:
        with _logo_errors(), open(path, 'rb') as file:
            return logo_xobject(file)
    except LogoError as error:
        print(f"Error loading image '{path}': {error.__cause__ or error}")
        if hints is not None:
            hints.append(_missing_logo(error))
        return None


# Schriftwahl oder ein gezeigter Text in einem Content-Operator; der Text ist maskiert (``escape_pdf_string``)
_FONT_OR_TEXT = re.compile(r'/(F\d) (\S+) Tf|\(((?:[^()\\]|\\.)*)\) Tj', re.DOTALL)
_MASKED = re.compile(r'\\(.)', re.DOTALL)
# Ein Zeichen mit Akzenten dahinter: kombinierende Zeichen, die nach ``laid_text`` noch für sich stehen
_ACCENTS = '\u0300-\u036f\u0483-\u0489\u1dc0-\u1dff\u20d0-\u20ff\ufe20-\ufe2f'
_ACCENTED = re.compile(f'(.)([{_ACCENTS}]+)', re.DOTALL)
_SAME_FONT = re.compile('[' + re.escape(''.join(sorted(WINANSI))) + ']+|[^' + re.escape(''.join(sorted(WINANSI))) + ']+')


def _encode_page(ops, extended, missing) -> bytes:
    """Der Content-Stream einer Seite: jeder gezeigte Text, wie er gedruckt wird (``printed_text``), die Zeichen außerhalb von WinAnsi in der Unicode-Kodierung der
    gerade gewählten Schrift (``/F1U 9 Tf <0141> Tj``, danach wieder ``/F1 9 Tf`` – ``Tj`` rückt die Schreibposition selbst weiter). ``extended`` sammelt sie je Schrift
    (``{'/F1': {'Ł'}}``), ``missing`` die Zeichen, die nur als „?“ dastehen. Eine Seite ohne solche Zeichen bleibt Byte für Byte, was die Operatoren sagen."""
    font = size = None

    def unicode_run(operators, chars):
        extended.setdefault(f'/{font}', set()).update(chars)
        return f'/{font}U {size} Tf {operators} /{font} {size} Tf'

    def runs(text):
        return ' '.join(f'({escape_pdf_string(run)}) Tj' if run[0] in WINANSI else unicode_run(f"<{''.join(f'{ord(char):04X}' for char in run)}> Tj", run) for run in _SAME_FONT.findall(text))

    def accented(match):
        """Ein Zeichen mit Akzenten, zu denen es keinen fertigen Buchstaben gibt („x̄“): erst die Akzente, jeder an seine Stelle gerückt (``accent_shifts``) und zurück, dann das
        Zeichen. Wer den Text herausliest, bekommt sie zusammen und ohne Lücke (``ActualText``)."""
        base, accents = match.groups()
        whole = match.group().encode('utf-16-be').hex().upper()
        moved = ' '.join(f'{up * float(size) / 1000:.2f} Ts [{round(-right)} <{ord(accent):04X}> {round(right)}] TJ'
                         for accent, (right, up) in zip(accents, accent_shifts(base, accents, f'/{font}')))
        return f"/Span <</ActualText <FEFF{whole}>>> BDC {unicode_run(f'{moved} 0 Ts', accents)} {runs(base)} EMC"

    def shown(match):
        nonlocal font, size
        if match.group(1):
            font, size = match.group(1), match.group(2)
            return match.group()
        text = printed_text(match.group(3), missing)
        if font is None or all(char in WINANSI for char in text):
            return f'({text}) Tj'
        text = _MASKED.sub(r'\1', text)                      # maskiert wird wieder, was in Klammern hinausgeht: So trennt kein Schnitt einen Rückstrich von seinem Zeichen
        parts, end = [], 0
        for cluster in _ACCENTED.finditer(text):
            parts += [runs(text[end:cluster.start()]), accented(cluster)]
            end = cluster.end()
        return ' '.join(filter(None, [*parts, runs(text[end:])]))

    return _FONT_OR_TEXT.sub(shown, '\n'.join(ops)).encode('cp1252', errors='replace')


def build_multi_page_pdf(pages, image=None, page_size=(595, 842), title='Dokument',
                         author='', subject='', facturx_xml=None, created=None, missing=None) -> bytes:
    """Mehrseitiges PDF/A-3b aus einer Liste von Content-Operator-Listen bauen.

    Args:
        pages: Liste von Content-Streams (je eine Operator-Liste pro Seite, inkl.
               ``BT``/``ET``). Schriften ``/F1``–``/F3`` und – falls vorhanden –
               das Bild ``/Logo`` stehen auf jeder Seite zur Verfügung (das Logo
               erscheint nur dort, wo die Seite den ``Do``-Operator enthält).
        image: optionales dict aus :func:`load_image_xobject` (oder None).
        page_size: (Breite, Höhe) – Default A4 hochkant.
        title / author / subject: Dokument-Metadaten (Info-Dictionary + XMP).
        facturx_xml: CII-XML (``bytes``); wenn gesetzt, wird es als
            ``factur-x.xml`` eingebettet (ZUGFeRD/Factur-X, Profil EN 16931).
        created: Erstellzeitpunkt (UTC); Standard: jetzt.
        missing: Menge, die die Zeichen aufnimmt, die die Schrift nicht kennt
            (im Dokument steht an ihrer Stelle „?“).

    Die Schriften (Liberation Sans) werden als Untermenge eingebettet, die
    Content-Streams bleiben WinAnsi-kodiert (``_encode_page``). Aufbau siehe :mod:`export.pdfa`.
    """
    from .pdfa import assemble_pdf
    extended = {}
    streams = [_encode_page(ops, extended, missing) for ops in (pages or [[]])]
    return assemble_pdf(streams, image=image, page_size=page_size, title=title,
                        author=author, subject=subject, facturx_xml=facturx_xml,
                        created=created, extended=extended)
