# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Gemeinsame Bausteine für Geschäftsdokument-PDFs (Rechnung & Angebot).

Beide Dokumente teilen denselben Aufbau – Kopf (Logo/Titel/Meta), Absenderzeile,
Empfängeradresse, Positionstabelle mit Summen, Fußzeile – und unterscheiden sich nur
in Titel, Zusatzfeldern (Zahlung/Bank vs. Gültigkeit) und optionalem Fließtext.

Diese Helfer arbeiten auf einer ``ops``-Liste (PDF-Content-Operatoren innerhalb eines
BT/ET-Textobjekts) und positionieren **absolut** über die Text-Matrix (``Tm``). Damit
sind Spalten – anders als bei der früheren Leerzeichen-Ausrichtung in proportionaler
Schrift – sauber ausgerichtet; Geldbeträge stehen rechtsbündig.

Schriften (aus :mod:`export.pdf_core`):  /F1 Helvetica · /F2 Bold · /F3 Oblique.
Ein optionales Logo ist als /Logo zeichenbar.
"""
import re
import html as _htmlmod
from collections import Counter
from dataclasses import dataclass, replace
from typing import NamedTuple, Optional
from decimal import Decimal
from .einvoice_model import log_snapshot_findings, log_unflagged_rates, per_item_rates, seller_tax_id, shown_quantity, snapshot_rate_text, unit_display
from .pdf_core import escape_pdf_string, load_image_xobject, logo_display_size, resolve_logo_path
from .pdf_text import char_width, fitted_lines, fitted_size, info_lines, laid_text, split_wide_word, text_width
from db.invoices import InvoiceCol
from money import fmt_eur, format_de, to_minor
from tax_groups import group_label

# A4 hochkant, Seitenränder
LEFT = 50
RIGHT = 545                       # rechter Rand (rechtsbündige Beträge)

# Positionstabellen-Spalten (X in pt).
# Erste vier Spalten linksbündig (Pos schmal, da max. 3-stellig), die beiden
# Geldspalten rechtsbündig an *_R – Header und Werte am selben rechten Rand.
COL_POS = 50                      # Pos.       linksbündig (schmal)
COL_QTY = 80                      # Menge      linksbündig
COL_UNIT = 120                    # Einheit    linksbündig
COL_DESC = 165                    # Bezeichnung linksbündig
COL_PRICE_R = 470                 # Einzelpreis rechtsbündig
COL_TOTAL_R = RIGHT               # Gesamt      rechtsbündig
# Nur bei einem Beleg mit Steuersatz je Position (``draw_item_table(…, tax_groups=…)``): die Spalte „USt“, rechtsbündig wie die Geldspalten,
# so weit rechts, wie die Bezeichnung sonst reicht (``COL_PRICE_R - _PRICE_ROOM``: so breit darf ein Einzelpreis werden). Die Bezeichnung endet
# ``_RATE_COL_W`` links davon – die Breite fasst den längsten Satz („99,99 %“, 33 pt in 9 pt) mit Abstand. Das ist die Lage für gewöhnliche
# Preise; braucht ein Einzelpreis des Belegs mehr Platz, rückt die Spalte nach links (``_rate_layout``)
_PRICE_ROOM = 65
COL_RATE_R = COL_PRICE_R - _PRICE_ROOM
_RATE_COL_W = 40
_RATE_PRICE_GAP = 3.2             # Abstand, den der Satz zum Einzelpreis einer Zeile mindestens behält: 3 pt, dazu die Rundung der Textlage auf 0,1 pt
_MIN_DESC_W = 120                 # so schmal macht ein breiter Einzelpreis die Bezeichnung höchstens

def _esc(s):
    return escape_pdf_string(str(s if s is not None else ''))


def text(ops, x, y, s, font='/F1', size=10):
    """Linksbündige Textzelle an absoluter Position."""
    ops.append(f"{font} {size} Tf")
    ops.append(f"1 0 0 1 {x:.1f} {y:.1f} Tm ({_esc(s)}) Tj")


def text_right(ops, x_right, y, s, font='/F1', size=10):
    """Rechtsbündige Textzelle (endet exakt bei x_right)."""
    text(ops, x_right - text_width(s, size, font), y, s, font, size)


# ── Briefkopf (wie Eingabeformular: Logo links, Meta rechts, Titel darunter) ──

# Meta-Block rechts: Label-Spalte / Wert-Spalte. Die Label-Spalte fasst die längste Bezeichnung („Rechnungsdatum:“, 81 pt
# in 10 pt) mit Abstand zum Wert
META_LABEL_X = 378
META_VALUE_X = 470
OVERHANG = 10             # so weit darf eine Angabe am rechten Rand über ``RIGHT`` hinausragen, bevor sie kleiner wird
LOGO_TOP = 800            # Oberkante Logo / Meta-Block
LOGO_BOX_W = 180          # Logo-Darstellung: max. Breite/Höhe in pt (Pixel >> pt
LOGO_BOX_H = 85           #   ⇒ scharf, nicht verpixelt)

# Empfängeradresse: gegenüber Absenderzeile etwas tiefer und leicht eingerückt
ADDR_INDENT = 12         # ~2 Zeichen nach rechts
ADDR_TOP = 673           # näher an die eigene Anschrift heran
ADDR_WIDTH = META_LABEL_X - 8 - LEFT - ADDR_INDENT       # bis vor den Titel: Beide stehen auf derselben Höhe
SENDER_GRAY = "0.4 0.4 0.4"   # eigene Anschrift im Adressfeld dunkelgrau


def address_block(company, name, addr_extra, street, postal, city, country=None):
    """Empfänger-Adressblock zusammensetzen (Firmenname nicht doppeln).

    Reihenfolge: Firmenname/Name · (abweichender Personenname) · Zusatzzeile ·
    Straße · PLZ Ort · (Land, nur bei Ausland). Die Zusatzzeile steht – falls
    vorhanden – zwischen Firmenname und Straße.
    """
    first = company or name
    lines = [first]
    if name and name != first:
        lines.append(name)
    if addr_extra:
        lines.append(addr_extra)
    lines.append(street)
    lines.append(f"{postal} {city}".strip())
    # Land nur bei Auslandsadressen mitdrucken (Inland 'DE' weglassen)
    if country and str(country).strip().upper() not in ('', 'DE', 'DEUTSCHLAND', 'GERMANY'):
        lines.append(str(country).strip())
    return [ln for ln in lines if ln]


class Letterhead(NamedTuple):
    """Kopf und Fuß, wie Rechnung und Angebot sie gleich drucken (``letterhead``)."""
    image: Optional[dict]            # das Logo der eigenen Firma
    sender: str                      # Firma oder Name der eigenen Firma
    recipient: str                   # Firma oder Name des Kunden
    sender_line: str                 # die Absenderzeile im Adressfeld
    address_lines: list
    customer_number: str
    footer: list                     # die Fußspalten Anschrift und Kontakt


def letterhead(db, document) -> Letterhead:
    """Kopf und Fuß eines Belegs: aus seiner Zeile (der Momentaufnahme der Beteiligten), dazu Logo, Adress-Zusatzzeilen und Kunden-Nr. aus den Kontakten,
    denn nur dort stehen sie."""
    own, customer = (db.get_contact_by_id(document[i]) if document[i] else None for i in (InvoiceCol.OWN_COMPANY_ID, InvoiceCol.CUSTOMER_ID))
    name, company, street, postal, city = (document[i] or '' for i in range(4, 9))
    town = f'{postal} {city}'.strip()
    # Die Fußspalten: Kontakt als (Bezeichnung, Wert), die Werte einer Spalte stehen bündig untereinander (``draw_footer_columns``)
    address = [company or name]
    if own and own[25]:
        address.append(own[25])
    address += [street, town]
    website = str(document[InvoiceCol.SELLER_WEBSITE] or '').strip()
    kind, number = seller_tax_id(document, own)
    contact = [line for line in (("Tel:", document[12]), ("E-Mail:", document[11]), ("Web:", website, True),
                                 ("USt-IdNr.:" if kind == 'vat' else "Steuer-Nr.:", number)) if line[1]]
    buyer_name, buyer_company, buyer_street, buyer_postal, buyer_city = (document[i] or '' for i in range(14, 19))
    return Letterhead(
        image=load_image_xobject(resolve_logo_path(own[13])) if own and own[13] else None,
        sender=company or name, recipient=buyer_company or buyer_name,
        # ohne die Zusatzzeile (sonst zu lang); sie steht nur im Fuß
        sender_line=" · ".join(part for part in (company or name, street, town) if part),
        address_lines=address_block(buyer_company, buyer_name, (customer[25] if customer else '') or '', buyer_street, buyer_postal, buyer_city, document[19]),
        customer_number=(customer[2] if customer else '') or '', footer=[address, contact])


def draw_letterhead(ops, image, title, meta_rows, sender_line, address_lines, subtitle=None):
    """Briefkopf zeichnen und y unterhalb des Titels zurückgeben.

    Aufbau (wie das Eingabeformular):
      - Logo oben **links**
      - Meta-Block (Datum, Nr., Kunden-Nr.) oben **rechts**, Label/Wert-Spalten
      - kleine Absenderzeile (kursiv) + Empfängeradresse links
      - Titel (fett) rechtsbündig, beginnend an der Meta-Spalte
      - optional ``subtitle`` unter dem Titel (Stornorechnung: „zu Rechnung Nr. … vom …“): eine Zeile, die bis
        zum rechten Rand verkleinert wird – passt sie auch klein nicht, bricht sie an Wortgrenzen um
    """
    # Logo oben links (Bild-XObject; q/cm/Do/Q ist Grafik, hier vor dem Text).
    # Pixelmaße bleiben hochauflösend, die Darstellung wird in eine Punkt-Box
    # eingepasst ⇒ scharf statt verpixelt.
    if image:
        dw, dh = logo_display_size(image, LOGO_BOX_W, LOGO_BOX_H)
        # +10: Logo etwas höher als der Meta-Block (LOGO_TOP bleibt für Meta unverändert)
        ops.append(f"q {dw:.1f} 0 0 {dh:.1f} {LEFT} {LOGO_TOP - dh + 10:.1f} cm /Logo Do Q")

    # Meta-Block oben rechts
    my = LOGO_TOP - 8
    for label, value in meta_rows:
        text(ops, META_LABEL_X, my, label, size=10)
        lines, size = fitted_lines(value, RIGHT + OVERHANG - META_VALUE_X, 10, 7.5, 3)          # eine lange Nummer kleiner, dann in zwei Zeilen
        for line in lines:
            text(ops, META_VALUE_X, my, line, size=size)
            my -= 14

    # Absenderzeile (klein, dunkelgrau) + Empfängeradresse links – beide um
    # ~2 Zeichen eingerückt (eigene Anschrift gleich ausgerichtet wie die
    # Empfängeradresse).
    if sender_line:
        ops.append(f"{SENDER_GRAY} rg")
        (sender,), size = fitted_lines(sender_line, RIGHT - LEFT - ADDR_INDENT, 8, 6, 1, font='/F3')
        text(ops, LEFT + ADDR_INDENT, 700, sender, font='/F3', size=size)
        ops.append("0 0 0 rg")
    y = ADDR_TOP
    for address_line in address_lines:
        for line in fitted_lines(address_line, ADDR_WIDTH, 11, 11, 3)[0] if address_line else ():       # ein langer Name bricht um, statt in den Titel zu laufen
            text(ops, LEFT + ADDR_INDENT, y, line, font='/F1', size=11)
            y -= 15

    # Titel: gleiche X-Position wie der Meta-Block oben rechts, auf Höhe der
    # ersten Empfängeradress-Zeile – tiefer nur, wenn der Meta-Block (Nummern in
    # mehreren Zeilen) bis dorthin reicht; größer als die Tabellen-Header.
    title_y = min(ADDR_TOP, my - 2)
    text(ops, META_LABEL_X, title_y, title, font='/F2', size=13)
    title_y -= 15
    if subtitle:
        size = fitted_size(subtitle, RIGHT - META_LABEL_X, 9, 7)
        for line in fitted_lines(subtitle, RIGHT - META_LABEL_X, size, size, 4)[0]:
            text(ops, META_LABEL_X, title_y, line, size=size)
            title_y -= 11

    # Tabelle beginnt unterhalb von Empfängeradresse UND Meta-Block. Zusätzlicher
    # Abstand (~2 Header-Zeilen), damit die Header-Zeile nicht ins Anschriftfenster
    # von Briefumschlägen rutscht. Unter einem langen Untertitel rückt sie nach.
    return min(min(y, my) - 16 - 26, title_y - 4)


#: Schriftgröße der Fußzeile (Anschrift | Kontakt | Bankverbindung) und Abstand zwischen zwei Spalten (pt). Die Kontaktspalte beginnt bei
#: ``FOOTER_CONTACT_X`` – Platz für lange E-Mail-Adressen samt Bezeichnung – und rückt nach rechts, höchstens bis ``FOOTER_CONTACT_X_MAX`` (dort
#: stand sie bis 2.14.x), wenn eine Zeile der Anschrift den Platz braucht: Kein Firmenname läuft weiter in die Kontaktspalte als bisher. Die
#: Bankspalte bleibt bei ``FOOTER_BANK_X`` – eine IBAN mit Leerzeichen braucht den Platz bis zum rechten Rand.
FOOTER_SIZE = 8
FOOTER_COLUMN_GAP = 8
FOOTER_CONTACT_X = 195
FOOTER_CONTACT_X_MAX = 235
FOOTER_BANK_X = 410
#: Eine Angabe, die nicht in ihre Spalte passt, wird kleiner (bis ``FOOTER_SMALLEST``) und steht auf höchstens zwei Zeilen. ``FOOTER_LINES`` Zeilen haben unter der Trennlinie
#: Platz; für jede weitere rückt sie eine Zeile hoch (höchstens ``FOOTER_LIFT``: Der Text der Seite endet bei ``PageFlow.bottom``), danach die Zeilen zusammen
FOOTER_SMALLEST = 6.5
FOOTER_LINES = 4
FOOTER_LIFT = 3
FOOTER_LEADING = 11


def footer_value_offset(lines, size=FOOTER_SIZE):
    """Wie weit die Werte einer Spalte der Fußzeile vom Spaltenanfang stehen: die breiteste Bezeichnung (Zeilen ``(Bezeichnung, Wert)``) samt dem
    Leerzeichen, mit dem sie gezeichnet wird – so stehen alle Werte der Spalte bündig untereinander, und der Wert hinter der breitesten Bezeichnung
    steht, wo er stand, als Bezeichnung und Wert eine Zeile waren („IBAN: …“). Eine Spalte ohne Bezeichnungen: 0."""
    labels = [line[0] for line in lines if isinstance(line, tuple)]
    return max(text_width(label + ' ', size) for label in labels) if labels else 0


def footer_columns_x(columns, size=FOOTER_SIZE):
    """Wo die drei Spalten der Fußzeile beginnen: die Anschrift am linken Rand, der Kontakt bei ``FOOTER_CONTACT_X`` oder – braucht die breiteste
    Zeile der Anschrift mehr Platz – mit ``FOOTER_COLUMN_GAP`` dahinter, höchstens bei ``FOOTER_CONTACT_X_MAX``; die Bank bei ``FOOTER_BANK_X``."""
    address = [line for line in (columns[0] if columns else []) if isinstance(line, str) and line]
    needed = LEFT + max((text_width(line, size) for line in address), default=0) + FOOTER_COLUMN_GAP
    return (LEFT, min(max(FOOTER_CONTACT_X, needed), FOOTER_CONTACT_X_MAX), FOOTER_BANK_X)


def shorten_link(value, width, size=FOOTER_SIZE):
    """Eine Webadresse, die in ``width`` pt passt: wie gespeichert, wenn sie passt; sonst ohne ``https://``/``http://`` am Anfang und
    Schrägstriche am Ende; reicht das nicht, mit „…“ gekürzt. Die Kürzung wird halbierend gesucht: Auch ein sehr langer Text kostet nur
    log n Messungen (das Speichern lässt höchstens 200 Zeichen zu, die SQL-Konsole mehr)."""
    value = str(value)
    if text_width(value, size) <= width:
        return value
    short = re.sub(r'^https?://', '', value, flags=re.IGNORECASE).rstrip('/')
    if text_width(short, size) <= width:
        return short
    low, high = 0, len(short)                 # die längste Kürzung, die mit „…“ noch passt (die Breite wächst mit der Länge)
    while low < high:
        middle = (low + high + 1) // 2
        if text_width(short[:middle] + '…', size) <= width:
            low = middle
        else:
            high = middle - 1
    return short[:low] + '…'


def draw_footer_columns(ops, line_ops, columns, y_top=66):
    """Dreispaltige Fußzeile am Seitenfuß (Anschrift | Kontakt | Bankverbindung, ``footer_columns_x``).

    columns: Liste von 3 Zeilenlisten. Eine Zeile ist ein Text oder ``(Bezeichnung, Wert)``: Die Bezeichnung steht am Anfang der Spalte, der
    Wert bündig mit den übrigen Werten der Spalte (``footer_value_offset``). ``(Bezeichnung, Wert, True)`` ist eine Webadresse – passt sie nicht
    bis zur nächsten Spalte, wird sie gekürzt (``shorten_link``) statt hineinzulaufen; alles andere wird kleiner und bricht um (``fitted_lines``).
    Wird tief unten auf der Seite verankert, sodass sich die Trennlinie nicht verschiebt – außer mehr als ``FOOTER_LINES`` Zeilen brauchen den Platz. Nicht kursiv.
    """
    xs = footer_columns_x(columns)
    ends = xs[1:] + (RIGHT + OVERHANG + FOOTER_COLUMN_GAP,)
    laid = []                                                       # je Spalte: x, Abstand der Werte, Zeilen (Bezeichnung oder None, Text, Größe)
    for x, end, lines in zip(xs, ends, columns):
        offset, rows = footer_value_offset(lines), []
        for ln in lines:
            label, value = (ln[0], ln[1]) if isinstance(ln, tuple) else (None, ln)
            room = end - FOOTER_COLUMN_GAP - x - (0 if label is None else offset)
            if isinstance(ln, tuple) and len(ln) > 2 and ln[2]:
                parts, size = [shorten_link(value, room)], FOOTER_SIZE
            else:
                parts, size = fitted_lines(value, room, FOOTER_SIZE, FOOTER_SMALLEST, 2)
            rows += [(label if not number else None, x if label is None else x + offset, part, size) for number, part in enumerate(parts)]
        laid.append((x, rows))
    most = max((len(rows) for _x, rows in laid), default=0)
    y_top += FOOTER_LEADING * min(max(0, most - FOOTER_LINES), FOOTER_LIFT)
    leading = min(FOOTER_LEADING, FOOTER_LEADING * (FOOTER_LINES + FOOTER_LIFT) / max(most, 1))
    line_ops.append(f"{LEFT} {y_top + 8:.1f} m {RIGHT} {y_top + 8:.1f} l S")
    for x, rows in laid:
        yy = y_top - 3            # etwas mehr Abstand unter der Trennlinie
        for label, value_x, value, size in rows:
            if label is not None:
                text(ops, x, yy, label + ' ', font='/F1', size=FOOTER_SIZE)        # mit Leerzeichen: Wer den Text liest, trennt Bezeichnung und Wert
            if value or label is not None:
                text(ops, value_x, yy, value, font='/F1', size=size)
            yy -= leading


# ── Positionstabelle ──────────────────────────────────────────────────────────

def _fmt_money(value):
    return fmt_eur(value, symbol=False)


def _fmt_rate(pct):
    """Ein Steuersatz (Prozentzahl) mit Komma und ohne überflüssige Nullen: ``19 %``, ``5,5 %``."""
    return format(Decimal(str(pct)).normalize(), 'f').replace('.', ',') + ' %'


_ROW_LEADING = 13                 # Zeilenabstand innerhalb einer Position
_HEADER_HEIGHT = 31               # die Kopfzeile der Tabelle samt Abstand zur ersten Position (``_table_header``)
_MIN_ROW_PART = 4                 # so viele Zeilen einer Position, die länger ist als eine Seite, stehen mindestens unten auf der ersten


def _wrap_description(desc, max_w, size):
    """Bezeichnung in Zeilen zerlegen: ``;`` und Zeilenumbruch trennen Zeilen, lange Zeilen brechen am Wortrand um, ein Wort, das allein breiter ist als ``max_w``, auf
    eigener Zeile mitten im Wort – sonst liefe es in die Spalten daneben. Liefert immer mindestens eine (ggf. leere) Zeile."""
    lines = []
    for segment in re.split(r'[;\r\n]', str(desc or '')):
        cur = ''
        for word in laid_text(segment).split():
            if text_width(word, size) > max_w:
                if cur:
                    lines.append(cur)
                *whole, cur = split_wide_word(word, max_w, size)
                lines.extend(whole)
                continue
            trial = (cur + ' ' + word).strip()
            if cur and text_width(trial, size) > max_w:
                lines.append(cur)
                cur = word
            else:
                cur = trial
        if cur:
            lines.append(cur)
    return lines or ['']


_TOTALS_HEIGHT = 70               # geschätzte Höhe des Summenblocks (Seitenumbruch)
_TAX_ROW = 14                     # Zeilenabstand der Steuerzeilen im Summenblock; jede Satzgruppe über die erste macht ihn um eine höher
_NOTE_SIZE = 9                    # Hinweis unter dem Summenblock: Schriftgröße, Zeilenabstand und
_NOTE_LEADING = 12                #   Abstand der ersten Zeile unter der Schlusslinie
_NOTE_TOP = 14
# Zeilen, auf die der Hinweis höchstens kommt: Ein Befreiungsgrund hat höchstens ``tax_groups.MAX_REASON_LENGTH`` + 1 Zeichen (``einvoice_model._reason_text``), jedes
# höchstens 1,015 Geviert breit (das „@“; bei 9 pt gut 9 pt): zusammen höchstens 2 750 pt. Zwei aufeinanderfolgende Zeilen sind zusammen breiter als eine (495 pt) – sonst hätte
# das erste Wort der zweiten noch auf die erste gepasst –, also braucht der Text höchstens 1 + 2 × 2 750 / 492 = 12 Zeilen (gemessen an Wörtern aus 27 „@“: 10); ein längeres
# Wort bricht mitten im Wort und füllt die Zeilen. Zwölf Zeilen sind so die Grenze, die ein Grund nie überschreitet; jeder längere Text endet mit „…“ statt unter dem Seitenrand
_NOTE_MAX_LINES = 12


def _note_lines(note, max_w, size):
    """Der Hinweis unter dem Summenblock in Zeilen – gemessen, wie er gedruckt wird: nach den WinAnsi-Ersetzungen (ein Pfeil steht als „->“ da, nicht als ein Zeichen) und mit den
    Breiten der eingebetteten Schrift (``pdf_worktime.info_lines``, dieselben Bausteine wie die Info-Spalte des Stundenzettels). Die Helvetica-Tabelle ``_W_REG`` kennt weder
    „Œ“ noch „—“, „‰“ oder „™“ (sie zählt 556 statt 1000): Ein Grund mit solchen Zeichen liefe über den rechten Rand. Am Wortrand umbrochen, ein Wort, das allein breiter ist als
    die Zeile, mitten im Wort; Leerraum zählt als ein Leerzeichen, ein ``;`` trennt keine Zeile. Höchstens ``_NOTE_MAX_LINES``, die letzte endet dann mit „…“ – nichts fällt weg,
    ohne dass man es sieht. Die Laufzeit hängt nur von den gedruckten Zeilen ab."""
    return info_lines(note, max_w, size, _NOTE_MAX_LINES)


def _table_header(flow, rate_right=None):
    """Tabellen-Kopfzeile an flow.y setzen (Unterstrich-Linie in flow.line_ops). ``rate_right``: der rechte Rand der Spalte „USt“ (``None``: ohne
    die Spalte)."""
    ops = flow.ops
    y = flow.y - 14
    text(ops, COL_POS, y, "Pos.", font='/F2', size=10)
    text(ops, COL_QTY, y, "Menge", font='/F2', size=10)
    text(ops, COL_UNIT, y, "Einheit", font='/F2', size=10)
    text(ops, COL_DESC, y, "Bezeichnung", font='/F2', size=10)
    if rate_right is not None:
        text_right(ops, rate_right, y, "USt", font='/F2', size=10)
    text_right(ops, COL_PRICE_R, y, "Einzelpreis", font='/F2', size=10)
    text_right(ops, COL_TOTAL_R, y, "Gesamt", font='/F2', size=10)
    y -= 4
    flow.line_ops.append(f"{LEFT} {y:.1f} m {RIGHT} {y:.1f} l S")
    flow.y = y - 13


def _price_text(it, currency):
    """Der Einzelpreis einer Position, wie die Tabelle ihn druckt: auf den Cent, mit mehr Stellen (bis zu vier) nur, wenn er sie hat – 0,035 EUR je kWh sind nicht 0,04 EUR."""
    price = it.get('price') or 0
    minor = to_minor(price)
    return f"{_fmt_money(price) if minor % 100 == 0 else format_de(minor, 4).rstrip('0')} {currency}"


def _quantity_text(it):
    """Die Menge einer Position mit zwei Nachkommastellen, mit mehr nur, wenn sie sie hat (``shown_quantity``): 0,125 Stunden sind nicht 0,13."""
    quantity = shown_quantity(it.get('quantity') or 0, to_minor(it.get('price') or 0), to_minor(it.get('total') or 0))
    whole, _, fraction = f'{quantity:f}'.partition('.')
    return f"{whole},{fraction.ljust(2, '0')}"


def _unit_lines(it):
    """``(Zeilen, Schriftgröße)`` der Einheit in ihrer Spalte."""
    return fitted_lines(it.get('unit'), COL_DESC - COL_UNIT - 0.5, 9, 6.5, 3)


def _rate_layout(items, currency):
    """Die Lage der Spalte „USt“ und die Breite der Bezeichnung eines Belegs mit Steuersatz je Position – einmal je Beleg bestimmt, auf jeder Seite
    dieselbe.

    Gemessen wird der breiteste Einzelpreis des Belegs, wie die Tabelle ihn druckt (Schrift und Größe der Zeilen). Passt er samt Abstand in die
    Preisspalte (``_PRICE_ROOM``), bleibt alles, wo es war: die Spalte bei ``COL_RATE_R``. Ist er breiter, rückt die Spalte um das Fehlende nach
    links, und die Bezeichnung wird um dasselbe schmaler – nie unter ``_MIN_DESC_W``: Reicht auch das nicht, bleibt es bei dieser Breite, und die
    Spalte berührt den Einzelpreis.

    Liefert ``(rechter Rand der Spalte, größte Breite der Bezeichnung, ob der Einzelpreis auch so nicht Platz hat)``."""
    widest = max((text_width(_price_text(it, currency), 9) for it in items), default=0.0)
    missing = max(0.0, widest + _RATE_PRICE_GAP - _PRICE_ROOM)
    desc_w = COL_RATE_R - _RATE_COL_W - COL_DESC
    shift = min(missing, desc_w - _MIN_DESC_W)
    return COL_RATE_R - shift, desc_w - shift, missing > shift


def draw_item_table(flow, items, *, tax_rate_pct, sum_net, tax_amount, sum_gross,
                    currency='EUR', show_tax=True, tax_note=None, tax_groups=None, exempt_rates=frozenset(), document_number=''):
    """Positionstabelle mit rechtsbündigen Geldspalten + Summenblock.

    Seitenfähig: passt eine Position nicht mehr auf die Seite, wird umgebrochen
    und die Kopfzeile auf der Folgeseite wiederholt. Eine Position, die länger ist als
    eine Seite, beginnt, wo sie an der Reihe ist, und läuft Zeile für Zeile über so viele
    Seiten, wie sie braucht. Die Kopfzeile steht nie allein am Seitenende. Der Summenblock wird nicht
    von den Positionen getrennt (eigener Umbruch, falls er nicht mehr passt).

    items: Liste von Dicts mit pos, quantity, unit, description, price, total.
    Bezeichnungen dürfen mehrzeilig sein (``;`` trennt Zeilen); die übrigen
    Spalten werden dann oben (top) ausgerichtet. Keine Spalte läuft in die nächste: Eine lange
    Einheit wird kleiner oder bricht um, eine Zahl wird kleiner, vor einem breiten Einzelpreis
    endet die Bezeichnung früher.

    tax_rate_pct: der Satz im Kopf für die Steuerzeile eines Belegs mit EINEM Satz – eine Zahl (``:g``, mit Punkt: ``5.5``) oder ein fertiger Text, den die Aufrufer
    für einen Beleg mit Momentaufnahme eines Steuersatzes übergeben (mit Komma: ``5,5``, ``einvoice_model.snapshot_rate_text``).

    tax_note: optionaler Hinweis unter der Schlusslinie des Summenblocks (Kleinunternehmer:
    § 19 UStG; ein Beleg mit einem steuerfreien Steuersatz der Stammdaten: dessen Befreiungsgrund), ab dem linken
    Seitenrand (``LEFT``) auf die Breite bis ``RIGHT`` umbrochen – der Standardsatz passt in eine Zeile, ein Grund
    mit bis zu 300 Zeichen braucht ein paar (``_note_lines``: gemessen, wie der Text gedruckt wird, mit den Breiten der eingebetteten
    Schrift; höchstens ``_NOTE_MAX_LINES``, dann endet er mit „…“). Der Text steht, wie er ist: Ein Semikolon trennt keine Zeile, ein Wort, das
    breiter ist als die Zeile, bricht mitten im Wort um – nichts läuft über den Rand, nichts fällt weg, ohne dass man es sieht. Er gehört zum Block:
    Passt er nicht mehr auf die Seite, geht er mit dem Summenblock auf die nächste.

    tax_groups: nur für einen Beleg mit Steuersatz je Position (``Invoices.MixedTaxRates``; die Aufrufer übergeben sie nur dann,
    auch wenn es dann nur eine Gruppe ist) – ``tax_groups.RateGroup``, Satz absteigend. ``None`` (jeder andere Beleg): der Druck mit
    EINEM Satz, ``tax_rate_pct`` und die einzelne Steuerzeile, Zeichen für Zeichen wie immer. Mit Gruppen steht in der Tabelle
    zwischen Bezeichnung und Einzelpreis die Spalte „USt“ (je Position ``it['rate']``, die Prozentzahl; die Bezeichnung bricht
    entsprechend früher um, ein Wort, das breiter ist als die Spalte, mitten im Wort), und der Summenblock nennt unter „Summe netto“
    je Gruppe eine Zeile „zzgl. 7 % MwSt. auf 50,00 EUR:“ mit der Steuer der Gruppe (Minor Units, wie sie sind – bei einer
    Stornorechnung negativ), dann den Gesamtbetrag; jede Gruppe über die erste macht den Block um eine Zeile höher (Seitenumbruch).
    Passt der Block auch auf eine eigene Seite nicht (ab 46 Gruppen), brechen die Gruppenzeilen auf die Folgeseite um: Auf einer Seite
    stehen so viele, wie passen, und der Gesamtbetrag nie allein. ``tax_rate_pct`` druckt dann nichts: Der Satz im Kopf ist bei so einem
    Beleg nur ein Platzhalter. Ohne Steuerausweis (``show_tax`` falsch; § 19 UStG – nie bei einem Beleg mit Steuersatz je Position)
    gelten die Gruppen nicht.

    exempt_rates: die Sätze (``RateGroup.pct``) der Gruppen, die steuerfrei sind (die Momentaufnahme eines steuerfreien Steuersatzes der
    Stammdaten, ``einvoice_model.PerItemRates.exempt``): Ihre Zeile heißt „steuerfrei auf 80,00 EUR:“ statt „zzgl. 0 % MwSt. auf 80,00 EUR:“
    (``tax_groups.group_label``); die Spalte „USt“ nennt für ihre Positionen weiter „0 %“. Ohne Gruppen gilt es nicht – ein Beleg mit EINEM Satz druckt
    auch als steuerfreier „zzgl. 0% MwSt.:“ wie jeder Beleg mit 0 %.

    Die Spalte „USt“ steht rechts der Bezeichnung dort, wo ein gewöhnlicher Einzelpreis noch Platz hat (``COL_RATE_R``); ein breiterer
    Einzelpreis des Belegs rückt sie nach links (``_rate_layout``), auf allen Seiten gleich. ``document_number``: die Belegnummer, bereits
    bereinigt, für die eine Zeile im Server-Log, wenn auch das nicht reicht.
    """
    per_item = tax_groups is not None and show_tax
    # Bezeichnung darf nicht in die Einzelpreis-Spalte laufen (mit Steuersatz je Position nicht in die Spalte „USt“).
    if per_item:
        rate_right, desc_max_w, too_wide = _rate_layout(items, currency)
        if too_wide:
            print(f"PDF {document_number}: Ein Einzelpreis ist so breit, dass die Bezeichnung nicht noch schmaler werden kann – "
                  f"die Spalte „USt“ berührt den Einzelpreis")
    else:
        rate_right = None
        widest = max((text_width(_price_text(it, currency), 9) for it in items), default=0.0)
        desc_max_w = max(COL_PRICE_R - max(_PRICE_ROOM, widest + _RATE_PRICE_GAP) - COL_DESC, _MIN_DESC_W)
    rows = [(it, _wrap_description(it.get('description'), desc_max_w, 9), *_unit_lines(it)) for it in items]
    page_lines = int((flow.cont_top - _HEADER_HEIGHT - flow.bottom) // _ROW_LEADING)          # so viele Zeilen hat eine Folgeseite

    def lines_left():
        return int((flow.y - flow.bottom) // _ROW_LEADING)

    def lines_needed(row):
        lines = max(len(row[1]), len(row[2]))
        return lines if lines <= page_lines else _MIN_ROW_PART

    if rows and flow.y - _HEADER_HEIGHT - _ROW_LEADING * lines_needed(rows[0]) < flow.bottom:
        flow.new_page()
    _table_header(flow, rate_right)

    for row in rows:
        it, desc_lines, unit_lines, unit_size = row
        if lines_left() < lines_needed(row):
            flow.new_page()
            _table_header(flow, rate_right)
        ops = flow.ops
        top_y = flow.y
        # Pos/Menge/Einheit linksbündig, Geldspalten rechtsbündig – oben (top) ausgerichtet
        quantity, total = _quantity_text(it), f"{_fmt_money(it.get('total') or 0)} {currency}"
        text(ops, COL_POS, top_y, str(it.get('pos') or ''), size=9)
        text(ops, COL_QTY, top_y, quantity, size=fitted_size(quantity, COL_UNIT - COL_QTY - 1, 9, 6))
        for number, ln in enumerate(unit_lines):
            text(ops, COL_UNIT, top_y - _ROW_LEADING * number, ln, size=unit_size)
        if per_item:
            text_right(ops, rate_right, top_y, _fmt_rate(it['rate']), size=9)
        text_right(ops, COL_PRICE_R, top_y, _price_text(it, currency), size=9)
        text_right(ops, COL_TOTAL_R, top_y, total, size=fitted_size(total, COL_TOTAL_R - COL_PRICE_R - 0.5, 9, 6))
        while True:
            part, desc_lines = desc_lines[:lines_left()], desc_lines[lines_left():]
            for number, ln in enumerate(part):
                text(flow.ops, COL_DESC, flow.y - _ROW_LEADING * number, ln, size=9)
            flow.y -= _ROW_LEADING * max(len(part), len(unit_lines) if flow.ops is ops else 0)
            if not desc_lines:
                break
            flow.new_page()
            _table_header(flow, rate_right)

    # Summenblock samt Hinweis zusammenhalten: passt er nicht mehr, neue Seite (ohne Header).
    note_lines = _note_lines(tax_note, RIGHT - LEFT, _NOTE_SIZE) if tax_note else []
    note_drop = _NOTE_TOP + _NOTE_LEADING * (len(note_lines) - 1) if note_lines else 0
    extra_tax_rows = max(len(tax_groups) - 1, 0) if per_item else 0
    if flow.y - (_TOTALS_HEIGHT + _TAX_ROW * extra_tax_rows + note_drop) < flow.bottom:
        flow.new_page()

    ops = flow.ops
    y = flow.y - 6
    flow.line_ops.append(f"{COL_DESC} {y + 4:.1f} m {RIGHT} {y + 4:.1f} l S")
    y -= 9
    if show_tax:
        # Netto- und MwSt-Zeile nur bei Steuerausweis. Bei Kleinunternehmern
        # (§19 UStG) entfällt jeder Steuerausweis – dann nur der Gesamtbetrag.
        text(ops, COL_DESC, y, "Summe netto:", size=10)
        text_right(ops, COL_TOTAL_R, y, f"{_fmt_money(sum_net)} {currency}", font='/F2', size=10)
        y -= 14
        if per_item:
            # Je Satzgruppe eine Zeile; der Abstand zum Gesamtbetrag bleibt der heutige (14 + 2 = 16). Passt der Block nicht auf eine Seite,
            # geht es auf der nächsten mit der Zeile weiter, die nicht mehr passt; mit der letzten Gruppenzeile müssen der Gesamtbetrag
            # (+ 2), die Schlusslinie (+ 6) und der Hinweis noch auf die Seite – so steht der Gesamtbetrag nie allein
            for index, group in enumerate(tax_groups):
                below = _TAX_ROW + 8 + note_drop if index == len(tax_groups) - 1 else 0
                if y - below < flow.bottom:
                    flow.new_page()
                    ops = flow.ops
                    y = flow.y - 15
                if group.pct in exempt_rates:
                    caption = f"{group_label(group.pct, True)} auf {format_de(group.net)} {currency}:"
                else:
                    caption = f"zzgl. {_fmt_rate(group.pct)} MwSt. auf {format_de(group.net)} {currency}:"
                text(ops, COL_DESC, y, caption, size=10)
                text_right(ops, COL_TOTAL_R, y, f"{format_de(group.tax)} {currency}", font='/F2', size=10)
                y -= _TAX_ROW
            y -= 2
        else:
            tax_pct = (f"{tax_rate_pct:g}" if isinstance(tax_rate_pct, float) else str(tax_rate_pct))
            text(ops, COL_DESC, y, f"zzgl. {tax_pct}% MwSt.:", size=10)
            text_right(ops, COL_TOTAL_R, y, f"{_fmt_money(tax_amount)} {currency}", font='/F2', size=10)
            y -= 16
    text(ops, COL_DESC, y, "Gesamtbetrag:", font='/F2', size=11)
    # Wert in size 10 wie netto/MwSt darüber, damit die Kommas exakt untereinander stehen
    text_right(ops, COL_TOTAL_R, y, f"{_fmt_money(sum_gross)} {currency}", font='/F2', size=10)
    y -= 6
    flow.line_ops.append(f"{COL_DESC} {y:.1f} m {RIGHT} {y:.1f} l S")
    for number, line in enumerate(note_lines):
        text(ops, LEFT, y - _NOTE_TOP - _NOTE_LEADING * number, line, size=_NOTE_SIZE)
    y -= note_drop
    flow.y = y - 16


def head_rate(document):
    """Der Satz im Kopf des Belegs: 0 bleibt 0, ohne Angabe 19 %; negativ (−1) = kein Umsatzsteuerausweis (§ 19 UStG)."""
    return document[35] if document[35] is not None else 0.19


def draw_positions(flow, document, item_rows, tax_note):
    """Die Positionen und der Summenblock eines Belegs, wie Rechnung und Angebot sie gleich drucken; ``tax_note``: der Hinweis unter den Summen.

    Steuersatz je Position (``Invoices.MixedTaxRates``): je Position ihr Satz, im Summenblock eine Zeile je Satzgruppe – nur mit dem Kennzeichen, nie nach
    den Sätzen der Positionen. Der Satz im Kopf ist bei so einem Beleg nur ein Platzhalter und wird nicht gedruckt. Ein Beleg mit EINEM Satz und
    Momentaufnahme (``snapshot_rate_text``) druckt ihn mit Dezimalkomma wie in jeder Satzgruppe."""
    tax_rate = head_rate(document)
    items = [{'pos': it[2], 'quantity': it[5], 'unit': unit_display(it[6]), 'description': it[4], 'price': it[7], 'total': it[8]} for it in item_rows]
    per_item = per_item_rates(document, item_rows, tax_rate)
    if per_item is not None:
        for item, rate in zip(items, per_item.item_rates):
            item['rate'] = rate
    else:
        log_unflagged_rates(document, item_rows, tax_rate)       # nur das Log; gedruckt wird wie immer
    log_snapshot_findings(document, item_rows, tax_rate)         # ebenso: nur das Log
    rate_text = snapshot_rate_text(item_rows, tax_rate)
    if rate_text is None:                                        # die Datenbank speichert teils 0.19, teils 19
        rate_text = tax_rate * 100 if tax_rate <= 1 else tax_rate
    draw_item_table(flow, items, tax_rate_pct=rate_text, sum_net=document[36] or 0, tax_amount=document[37] or 0, sum_gross=document[38] or 0,
                    show_tax=tax_rate >= 0, tax_note=tax_note,
                    tax_groups=None if per_item is None else per_item.groups,
                    exempt_rates=frozenset() if per_item is None else per_item.exempt,
                    document_number='' if per_item is None else per_item.number)


# ── Fließtext (Einleitungs-/Schlusstext, Zahlungshinweis): fett, kursiv, unterstrichen, Listen, Umbruch ──

@dataclass(frozen=True)
class Run:
    """Ein Stück Fließtext in EINER Auszeichnung."""
    text: str
    bold: bool = False
    italic: bool = False
    underline: bool = False

    @property
    def font(self):
        return '/F2' if self.bold else '/F3' if self.italic else '/F1'


_BLANKS = re.compile(r'[ \t\r\n\f]+')         # Leerraum, an dem eine Zeile umbrechen darf; ein geschütztes Leerzeichen gehört nicht dazu
_STYLE_TAGS = {'b': 'bold', 'strong': 'bold', 'i': 'italic', 'em': 'italic', 'u': 'underline'}
_LIST_INDENT = '\xa0' * 4        # je Ebene einer verschachtelten Liste


def _richtext_paragraphs(html_text):
    """contenteditable-HTML in Zeilen aus :class:`Run` zerlegen – dieselben Zeilen, die der Editor zeigt.

    Der Text läuft zuerst durch die Positivliste (``richtext.sanitize_richtext``): Altbestand
    und Importe kommen roh aus der Datenbank, und reiner Text mit einem ``<`` (Zahlungstext
    „<14 Tagen“) bliebe sonst als vermeintliches Tag auf der Strecke.

    Eine Zeile endet an ``<br>`` und an jeder Grenze eines Absatzes, am Anfang wie am Ende: Der Browser legt nach Enter nur die NEUE Zeile in ein ``<div>``, die
    erste steht davor. Die Auszeichnung gilt über Zeilen hinweg; eine Liste nennt Punkte oder Nummern, eine Ebene tiefer eingerückt."""
    from export.richtext import sanitize_richtext
    lines, runs, lists, active, bullet = [], [], [], Counter(), ''

    def end_line():
        nonlocal runs, bullet
        lines.append([Run(bullet)] + runs if bullet else runs)
        runs, bullet = [], ''

    for token in re.split(r'(</?[a-z]+>)', sanitize_richtext(html_text) or ''):
        closing, tag = token.startswith('</'), token.strip('</>') if token.startswith('<') else None
        if tag is None:
            text = _BLANKS.sub(' ', _htmlmod.unescape(token))
            if text and runs or text.strip(' '):                 # Leerraum zwischen zwei Absätzen ist keine Zeile
                run = Run(text, *(active[style] > 0 for style in ('bold', 'italic', 'underline')))
                if bullet and run == Run(text):
                    run = Run(bullet + text)
                elif bullet:                                     # der Punkt selbst trägt keine Auszeichnung
                    runs.append(Run(bullet))
                runs.append(run)
                bullet = ''
        elif tag == 'br':
            end_line()
        elif tag in _STYLE_TAGS:
            active[_STYLE_TAGS[tag]] += -1 if closing else 1
        elif tag != 'span':
            if runs or bullet and tag == 'li' and closing:
                end_line()
            if tag in ('ul', 'ol'):
                lists.pop() if closing else lists.append(0 if tag == 'ol' else None)
            elif tag == 'li' and not closing:
                numbered = lists and lists[-1] is not None
                if numbered:
                    lists[-1] += 1
                bullet = (bullet or _LIST_INDENT * (len(lists) - 1)) + (f'{lists[-1]}. ' if numbered else '• ')     # ein Punkt, der nur eine Liste enthält, steht vor deren erstem
    if runs or bullet:
        end_line()
    return lines


def _words(runs):
    """Die Wörter einer Zeile, je Wort seine Stücke (:class:`Run`): Ein Wort endet am Leerzeichen, nicht an der Auszeichnung – der Punkt hinter einem fetten
    „Freitag“ gehört zum Wort. Ein geschütztes Leerzeichen trennt nicht."""
    words, joined = [], False
    for run in runs:
        for number, part in enumerate(_BLANKS.split(run.text)):
            joined = joined and not number
            if part:
                piece = replace(run, text=part)
                if joined:
                    words[-1].append(piece)
                else:
                    words.append([piece])
                joined = True
    return words


def _width(pieces, size):
    return sum(text_width(piece.text, size, piece.font) for piece in pieces)


def _fitting_words(runs, room, size):
    """Die Wörter einer Zeile; was samt geschützter Leerzeichen breiter ist als die Zeile (kopierter Text trägt sie manchmal zwischen allen Wörtern), trennt sich doch dort."""
    for word in _words(runs):
        if _width(word, size) > room and any('\xa0' in piece.text for piece in word):
            yield from _words([replace(piece, text=piece.text.replace('\xa0', ' ')) for piece in word])
        else:
            yield word


def _split_word(word, room, size):
    """Ein Wort, das allein breiter ist als die Zeile, in Stücke: jedes füllt eine Zeile, auch über einen Wechsel der Auszeichnung hinweg."""
    parts, used = [[]], 0.0
    for piece in word:
        start, chars = 0, laid_text(piece.text)
        for index, char in enumerate(chars):
            step = char_width(char, piece.font) / 1000.0 * size
            if used + step > room and used:
                parts[-1].append(replace(piece, text=chars[start:index]))
                parts.append([])
                start, used = index, 0.0
            used += step
        parts[-1].append(replace(piece, text=chars[start:]))
    return [[piece for piece in part if piece.text] for part in parts]


def richtext_to_lines(html_text, *, x=LEFT, max_x=RIGHT, size=10):
    """Fließtext in fertige Zeilen zerlegen (Grundlage für seitenübergreifenden Satz). Liefert eine Liste von ``(Wörter, ob der Absatz hier endet)``.
    Ein Wort, das allein breiter ist als die Zeile (eine Webadresse), bricht mitten im Wort."""
    room, space = max_x - x, text_width(' ', size)
    out = []
    for runs in _richtext_paragraphs(html_text):
        line, used = [], 0.0
        for word in _fitting_words(runs, room, size):
            width = _width(word, size)
            if line and used + width > room:
                out.append((line, False))
                line, used = [], 0.0
            if width > room:
                *full, word = _split_word(word, room, size)
                out.extend(([part], False) for part in full)
                width = _width(word, size)
            line.append(word)
            used += width + space
        out.append((line, True))
    return out


def draw_text_lines(ops, line_ops, lines, y, *, x=LEFT, size=10, leading=14, para_gap=4, min_y=None):
    """Vorbereitete Zeilen setzen (Unterstreichungen als Linien in ``line_ops``). Bricht ab, sobald die nächste Zeile ``min_y``
    unterschreiten würde (Seitenumbruch). Returns ``(neues_y, restzeilen)``.
    """
    for idx, (line, is_end) in enumerate(lines):
        if min_y is not None and y < min_y:
            return y, lines[idx:]
        _flush_line(ops, line_ops, line, x, y, size)
        y -= leading
        if is_end:
            y -= para_gap
    return y, []


def _flush_line(ops, line_ops, line, x, y, size):
    """Eine Zeile setzen: die Text-Matrix einmal absolut, danach rückt ``Tj`` den Cursor selbst weiter – so kleben die Wörter nicht."""
    ops.append(f"1 0 0 1 {x:.1f} {y:.1f} Tm")
    cur_font, start = None, None                                 # start: wo eine laufende Unterstreichung begann
    for number, word in enumerate(line):
        for index, piece in enumerate(word):
            if piece.font != cur_font:
                ops.append(f"{piece.font} {size} Tf")
                cur_font = piece.font
            last = index == len(word) - 1
            ops.append(f"({_esc(piece.text)} ) Tj" if last else f"({_esc(piece.text)}) Tj")    # hinter dem Wort das Leerzeichen
            end = x + text_width(piece.text, size, piece.font)
            if piece.underline and start is None:
                start = x
            x = end + (text_width(' ', size, piece.font) if last else 0)
            following = word[index + 1] if not last else line[number + 1][0] if number + 1 < len(line) else None
            if start is not None and not (following and following.underline):
                line_ops.append(f"q 0.5 w {start:.1f} {y - 1.5:.1f} m {end:.1f} {y - 1.5:.1f} l S Q")
                start = None


# ── Seitenfluss (mehrseitiger Satz) ───────────────────────────────────────────

class PageFlow:
    """Verwaltet seitenübergreifenden Satz.

    Hält die aktuelle Seite (``ops`` im BT/ET-Textobjekt + ``line_ops`` für Linien
    danach) und die laufende Y-Position (``y``). Bei :meth:`new_page` wird die
    aktuelle Seite mit der dreispaltigen Fußzeile abgeschlossen und eine neue
    begonnen. ``finish`` liefert alle Seiten für :func:`build_multi_page_pdf`.

    Briefkopf/Positionen stehen typischerweise nur auf Seite 1; die Fußzeile
    erscheint auf jeder Seite.
    """

    def __init__(self, footer_cols, *, cont_top=790, bottom=120):
        self.footer_cols = footer_cols
        self.cont_top = cont_top      # Textbeginn auf Folgeseiten
        self.bottom = bottom          # Inhalt endet oberhalb der Fußzeile
        self.pages = []
        self.ops = ["BT"]
        self.line_ops = []
        self.y = None
        self._footer = None           # die gesetzte Fußzeile, einmal je Beleg

    def _close(self):
        if self._footer is None:
            self._footer = [], []
            draw_footer_columns(*self._footer, self.footer_cols)
        self.ops.extend(self._footer[0])
        self.line_ops.extend(self._footer[1])
        self.ops.append("ET")
        self.ops.extend(self.line_ops)
        self.pages.append(self.ops)

    def new_page(self):
        """Aktuelle Seite abschließen (inkl. Fußzeile) und neue beginnen."""
        self._close()
        self.ops, self.line_ops = ["BT"], []
        self.y = self.cont_top
        return self.y

    def finish(self):
        """Letzte Seite abschließen und alle Seiten zurückgeben."""
        self._close()
        return self.pages


def flow_richtext(flow, html_text, *, size=10, leading=14, gap_before=0):
    """Fließtext seitenübergreifend in einen :class:`PageFlow` setzen."""
    if not html_text:
        return
    flow.y -= gap_before
    lines = richtext_to_lines(html_text, size=size)
    flow.y, remaining = draw_text_lines(flow.ops, flow.line_ops, lines, flow.y,
                                        size=size, leading=leading, min_y=flow.bottom)
    while remaining:
        flow.new_page()
        flow.y, remaining = draw_text_lines(flow.ops, flow.line_ops, remaining, flow.y,
                                            size=size, leading=leading, min_y=flow.bottom)
