# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
DATEV Buchungsstapel – Import/Export-Modul

Vorlauf: EXTF, Versionsnummer 510, Kategorie 21 (Buchungsstapel), Formatversion 12
Encoding: Windows-1252 (CP1252) – Standard für DATEV-Dateien
Zeilenumbruch: CRLF

Der Stapel ist dem nachgebildet, den WISO Mein Büro schreibt – gemessen an einem Datenbestand, keine Vorgabe von
DATEV und keine Zusicherung, dass die Kanzlei ihn so annimmt (siehe ``db/datev_keys.py``). Das gilt Zeichen für Zeichen:
Welche leeren Felder in Anführungszeichen stehen und welche Felder eine ``0`` tragen, folgt dem gemessenen Stapel
(``_TEXT_COLS``, ``_ROW_DEFAULTS``), ebenso die Versionsnummer im Vorlauf.
Das Vorlauf-Feld 9 „Exportiert von“ trägt den Text der Einstellung ``datev_exported_by`` (streng geprüft, ``datev_keys.exported_by``), ohne sie ``uBuchhaltung``.

Spaltenbelegung (0-basiert, 124 Spalten gesamt):
  0  Umsatz (ohne S/H)        – Betrag als dt. Dezimalzahl, kein Vorzeichen
  1  Soll/Haben-Kennzeichen   – "S" oder "H"
  2  WKZ Umsatz               – Währungscode, z.B. "EUR"
  3  Kurs                     – Wechselkurs (leer = 1,00)
  4  Basis-Umsatz             – dt. Dezimalzahl
  5  WKZ Basis-Umsatz         – Währungscode Basis
  6  Konto                    – SKR-Kontonummer (4-stellig, ohne Anführungszeichen)
  7  Gegenkonto               – Gegenkonto-SKR-Nummer
  8  BU-Schlüssel             – der an der Buchung gespeicherte Schlüssel (``Bookings.DatevKey``), sonst nach der
                                Art des Zweckkontos abgeleitet, "0" ohne Schlüssel
  9  Belegdatum               – DDMM (4 Stellen, Jahr aus Kopfzeile)
 10  Belegfeld 1              – Belegnummer ohne Leerzeichen (höchstens 36 Zeichen)
 11  Belegfeld 2              – (leer)
 12  Skonto                   – dt. Dezimalzahl
 13  Buchungstext             – max. 60 Zeichen; Zeilenumbrüche, Tabulatoren und andere Steuerzeichen werden zu Leerzeichen
 14  Postensperre             – 0
 18  Zinssperre               – 0
 40  EU-Steuersatz            – der Steuersatz ("19,00") an einer Umsatzsteuer-Zeile, sonst leer
100  Erlöskonto (Anzahlungen) – 0
105  Skontosperre             – leer
113  Festschreibung           – 0
114  Leistungsdatum           – DDMMYYYY, nur an der Forderung einer Rechnung (Leistungsdatum der Rechnung, bei einem
                                Leistungszeitraum dessen Ende, sonst Buchungsdatum)
115  Datum Zuord. Steuerperiode – leer (WISO belegt sie nicht)
119  Land                     – ISO-Code, nur an der Rechnungskette

Soll/Haben (Spalte 1) bezieht sich auf das Feld „Konto“ und folgt der Form des
Buchungssatzes, die er beim Schreiben bekommen hat (``Bookings.EntryForm``, Spalte 22 von
``SELECT * FROM Bookings``; ``db.matching.ledger_form``, dieselbe Lesart wie die Summen- und
Saldenliste): Steht bei positivem Betrag das Feld „Konto“ im Soll, ist das Kennzeichen S bei
positivem Betrag, sonst H. Nur eine Zeile ohne Form (per Roh-SQL angelegt) wird mit den
Zahlungskonten ``liquid_coa_ids`` eingeordnet; ohne sie gilt allein das Vorzeichen.

Der BU-Schlüssel (Spalte 8) steht als Daten am Satz (``Bookings.DatevKey``, Spalte 23), wenn die Quelle der Buchung
ihn mitgebracht hat (Import); der Export gibt ihn unverändert aus. Sonst leitet ``db.datev_keys`` ihn ab: nach der
Art des Zweckkontos (Erlöskonto Umsatzsteuer, jedes andere Vorsteuer – auch bei einer Erstattung), nach dem exakten
Steuersatz (19, 7, 16, 5 %; in den befristeten Sätzen von Juli bis Dezember 2020 tauschen die Plätze) und nur mit
einem Satz. Die Rechnungskette (Forderung, „Wartekonto an Erlöskonto“, Gegenbuchung einer Stornorechnung) trägt
keinen Schlüssel, aber in Spalte 40 den Satz; ein Spiegel trägt keinen. Die Umbuchung „Aufwand an Anlagekonto“ (AfA) ist
von der Art Vorsteuer und trägt nur deshalb keinen Schlüssel, weil sie keinen Steuersatz hat.

Zahlung mit Privatanteil (``private_share``, nur der Stapel – der Bestand bleibt, wie die Quelle ihn führt): Eine aus der
WISO-Datenbank übernommene Gruppe (``Bookings.SourceGroup``) aus genau zwei Sätzen – „Aufwand an Zahlungskonto“ über die
ganze Zahlung Z auf einem Konto mit 50 % Privatanteil und „Privatkonto an Wertabgabe“ über die Hälfte – steht im Stapel
in drei Zeilen: der Aufwand mit Z/2 (kaufmännisch gerundet), die Wertabgabe mit der Hälfte ihres Betrags (kaufmännisch
gerundet) und eine dritte Zeile „Privatkonto an Zahlungskonto“ über den Rest von Z, ohne Schlüssel, mit Text und Belegfeld
des Aufwands. Gemessen an 41 Zahlungen aus fünf Jahren, nur für 50 % und nur mit dem Privatkonto 2100 und der Wertabgabe 4640;
jede andere Gestalt und jeder andere Anteil bleibt ungeteilt und wird gezählt (``private_unsplit``). Wann WISO selbst aufteilt, ist nicht bestimmt (``_private_share_plan``).
"""
import datetime
import re
import unicodedata

from db import datev_keys
from db.matching import FORM_PURPOSE_FIRST, FORM_TRANSFER, coa_in_soll, ledger_form
from money import FACTOR, round_to_cent, to_minor

# ─── Spaltenindizes ───────────────────────────────────────────────────────────
_C_AMOUNT      = 0
_C_SH          = 1
_C_WKZ         = 2
_C_KURS        = 3
_C_BASIS       = 4
_C_WKZ_BASIS   = 5
_C_KONTO       = 6
_C_GEGENKONTO  = 7
_C_BU          = 8
_C_BELEGDATUM  = 9
_C_BELEGFELD1  = 10
_C_BELEGFELD2  = 11
_C_SKONTO      = 12
_C_TEXT        = 13
_C_EU_RATE     = 40
_C_LEISTUNG    = 114
_C_STEUERDATUM = 115
_C_STEUERSATZ  = 118
_C_LAND        = 119

#: Spalten der Buchungszeile (``SELECT * FROM Bookings``), die der Export über die Pflichtspalten hinaus liest
_ROW_SOURCE_GROUP = 21
_ROW_ENTRY_FORM = 22
_ROW_DATEV_KEY = 23

#: Der einzige Privatanteil am Konto (``ChartOfAccounts.PrivateSharePercent``), für den die Aufteilung im Stapel belegt ist
PRIVATE_SHARE_SPLIT_PERCENT = 50
#: Privatkonten und Konten der unentgeltlichen Wertabgaben (SKR04), an denen der Export den zweiten Satz der Gruppe erkennt
PRIVATE_ACCOUNT_RANGE = (2100, 2199)
LEVY_ACCOUNT_RANGE = (4600, 4699)

#: Berater- und Mandantennummer im Vorlauf, solange die eigene Firma keine hinterlegt hat
PLACEHOLDER_CONSULTANT_NO = '70000'
PLACEHOLDER_CLIENT_NO = '99999'

TOTAL_COLS = 124

# Spalten mit Text-Typ: gequotet wenn leer → ""; gequotet wenn gefüllt → "Wert"
# Alle übrigen Spalten: numerisch/roh – leer bleibt leer (kein Anführungszeichen)
# Die Menge folgt dem gemessenen Stapel: Geschäftspartnerbank (16), Sachverhalt (17), Sachverhalt und Funktionsergänzung L+L
# (42, 43), BU 49 Funktionsergänzung (46), Sachverhalt L+L Anzahlungen (98), KOST-Datum (103), Beteiligtennummer (107),
# Postensperre bis (110) und BVV-Position (121) stehen leer OHNE Anführungszeichen; Forderungsart (90), Fälligkeit (116) und
# Generalumkehr (117) leer MIT.
_TEXT_COLS = frozenset([
    1, 2, 5, 8, 10, 11, 13,
    15, 19,
    *range(20, 36),   # Beleginfo Art/Inhalt 1-8
    36, 37,           # KOST1, KOST2
    39, 41,
    *range(47, 87),   # Zusatzinformation Art/Inhalt 1-20
    90,
    94, 95, 97,
    101, 102, 104,
    106, 108, 109, 111,
    116, 117,
    119, 120, 122,
])

# Standardwerte (unverändert für alle exportierten Zeilen)
_ROW_DEFAULTS = {
    4:   '0,00',  # Basis-Umsatz
    12:  '0,00',  # Skonto
    14:  '0',     # Postensperre
    18:  '0',     # Zinssperre
    100: '0',     # Erlöskonto (Anzahlungen)
    113: '0',     # Festschreibung
}


def _fmt_amount(value) -> str:
    """Betrag → deutsches Dezimalformat ohne Vorzeichen, z.B. '27,20' – einmal und kaufmännisch auf den Cent gerundet
    (``money.round_to_cent``: 0,125 ist 0,13), nie über ``float``-Formatierung (die rundet auf die nächste gerade Binärzahl: 0,12)."""
    return f"{abs(round_to_cent(value or 0)):.2f}".replace('.', ',')


def _cents(amount):
    """Betrag ohne Vorzeichen in ganzen Cent – oder ``None``, wenn er kein Geldwert ist oder Bruchteile eines Cents trägt."""
    try:
        minor = abs(to_minor(amount))
    except (TypeError, ValueError, ArithmeticError):
        return None
    step = FACTOR // 100
    return minor // step if minor % step == 0 else None


def _fmt_cents(cents: int) -> str:
    """Ganze Cent → deutsches Dezimalformat, z.B. 2720 → '27,20' (dieselbe Schreibweise wie ``_fmt_amount``)."""
    return f'{cents // 100},{cents % 100:02d}'


def _account_in(number, bounds) -> bool:
    """Liegt die Kontonummer (Zahl oder Ziffernfolge) im Bereich ``bounds`` (beide Grenzen eingeschlossen)?"""
    try:
        return bounds[0] <= int(str(number)) <= bounds[1]
    except (TypeError, ValueError):
        return False


def _source_group(row) -> str:
    """Die Gruppe der Quelle eines Satzes ohne Rand (wie ``db/bookings.py`` sie liest) – leer, wenn es keine gibt."""
    group = row[_ROW_SOURCE_GROUP] if len(row) > _ROW_SOURCE_GROUP else None
    return str(group).strip() if group is not None else ''


def _private_share_plan(bookings, coa_id_to_number, private_share, liquid_coa_ids, unsplit=None, group_sizes=None):
    """Welche Sätze der Stapel als Zahlung mit Privatanteil aufteilt: ``{Satz-ID: (Betrag der Zeile in Cent, ID des anderen Satzes,
    Rest)}`` – ``Rest`` ist am Aufwand der Betrag der dritten Zeile in Cent, an der Wertabgabe ``None``.

    Aufgeteilt wird nur die gemessene Gestalt (Modul-Docstring): eine Gruppe der Quelle (``SourceGroup``) aus genau zwei
    Sätzen, am selben Tag und mit derselben Beleg-Nr. Gezählt wird die Gruppe im Stapel und, wenn ``group_sizes`` sie nennt
    (``{Gruppe: Sätze im ganzen Bestand}``, ``db.get_source_group_sizes``), auch dort: Hat die Gruppe im Bestand einen dritten
    Satz, der im Stapel fehlt (anderer Zeitraum, weggelassener Übertrag), bleibt sie ungeteilt. Die zwei Sätze –

    * der Aufwand: Form ``purpose_first``, Ausgabe, im Feld „Konto“ ein Konto mit genau ``PRIVATE_SHARE_SPLIT_PERCENT`` Privatanteil,
      im Gegenkonto ein Zahlungskonto, Betrag Z in ganzen Cent und mindestens 0,02 (sonst bliebe für die dritte Zeile nichts);
    * die Wertabgabe: Form ``transfer``, positiv, „Privatkonto an Wertabgabe“ (``PRIVATE_ACCOUNT_RANGE``, ``LEVY_ACCOUNT_RANGE``),
      Betrag in ganzen Cent und die Hälfte von Z (auf- oder abgerundet).

    Der Aufwand steht dann mit Z/2 kaufmännisch gerundet im Stapel, die Wertabgabe mit der Hälfte ihres Betrags kaufmännisch
    gerundet; den Rest von Z trägt die dritte Zeile, die ``export_to_datev`` anfügt. Jeder andere Satz, der ein Konto mit
    Privatanteil berührt, bleibt, wie er ist; seine ID kommt nach ``unsplit``. Der Bestand wird nie geändert.

    Grenze: WISO teilt nicht jede solche Zahlung auf (in seinen Textexporten fehlt die Aufteilung in einzelnen Monaten); woran
    es das festmacht, steht nicht an den Buchungssätzen. Der Export teilt jede Gruppe dieser Gestalt auf.
    """
    plan = {}
    shares = {coa_id: percent for coa_id, percent in (private_share or {}).items() if percent}
    if not shares:
        return plan
    liquid = set(liquid_coa_ids or ())
    groups = {}
    touching = []
    for row in bookings:
        if row[11] is None:
            continue
        if row[8] in shares or row[9] in shares:
            touching.append(row[0])
        group = _source_group(row)
        if group and len(row) > _ROW_ENTRY_FORM:
            groups.setdefault(group, []).append(row)
    for group, rows in groups.items():
        if len(rows) != 2 or (group_sizes is not None and group_sizes.get(group) != 2):
            continue
        for cost, levy in ((rows[0], rows[1]), (rows[1], rows[0])):
            total, half = _cents(cost[11]), _cents(levy[11])
            if (shares.get(cost[8]) == PRIVATE_SHARE_SPLIT_PERCENT
                    and cost[_ROW_ENTRY_FORM] == FORM_PURPOSE_FIRST and levy[_ROW_ENTRY_FORM] == FORM_TRANSFER
                    and cost[9] in liquid and cost[1] == levy[1] and (cost[16] or '') == (levy[16] or '')
                    and total is not None and half is not None and total >= 2
                    and float(cost[11]) < 0 < float(levy[11]) and abs(2 * half - total) <= 1
                    and _account_in(coa_id_to_number.get(levy[8]), PRIVATE_ACCOUNT_RANGE)
                    and _account_in(coa_id_to_number.get(levy[9]), LEVY_ACCOUNT_RANGE)):
                plan[cost[0]] = ((total + 1) // 2, levy[0], total - (total + 1) // 2)
                plan[levy[0]] = ((half + 1) // 2, cost[0], None)
                break
    if unsplit is not None:
        unsplit.extend(booking_id for booking_id in touching if booking_id not in plan)
    return plan


def _fmt_ddmm(date_str: str) -> str:
    """'YYYY-MM-DD' → 'DDMM' (4-stellig, kein Trennzeichen)."""
    if not date_str:
        return ''
    try:
        d = datetime.date.fromisoformat(str(date_str)[:10])
        return d.strftime('%d%m')
    except (ValueError, TypeError):
        return ''


def _fmt_ddmmyyyy(date_str: str) -> str:
    """'YYYY-MM-DD' → 'DDMMYYYY' (8-stellig, kein Trennzeichen)."""
    if not date_str:
        return ''
    try:
        d = datetime.date.fromisoformat(str(date_str)[:10])
        return d.strftime('%d%m%Y')
    except (ValueError, TypeError):
        return ''


def _text_field(text) -> str:
    """Buchungstext für Spalte 13: Zeilenumbrüche, Tabulatoren und andere Steuerzeichen (auch die Zeilen- und Absatztrenner
    von Unicode) werden je Zeichen zu einem Leerzeichen – ein Umbruch im Text bräche sonst die Zeile des Stapels –, danach
    höchstens 60 Zeichen."""
    return ''.join(' ' if unicodedata.category(char) in ('Cc', 'Zl', 'Zp') else char
                   for char in str(text or ''))[:60]


def _fmt_percent(rate) -> str:
    """Steuersatz → Prozent mit zwei Nachkommastellen und Komma, z.B. '19,00' (Spalte 40)."""
    return f"{datev_keys.percent(rate):.2f}".replace('.', ',')


def _country_field(country) -> str:
    """Land der Rechnung für Spalte 119: zwei Buchstaben als ISO-Code in Großbuchstaben; leer, „D“ und
    „Deutschland“ sind „DE“; alles andere (längere oder unlesbare Angaben) bleibt leer – nie ein roher Wert im
    Stapel."""
    text = str(country or '').strip()
    if text.casefold() in ('', 'd', 'deutschland'):
        return 'DE'
    return text.upper() if len(text) == 2 and text.isascii() and text.isalpha() else ''


def _invoice_info(invoices, number):
    """``(Leistungsdatum, Land)`` der Rechnung mit dieser Beleg-Nr. aus ``invoices`` – oder ``None``."""
    info = invoices.get(number) if number else None
    return info if isinstance(info, (tuple, list)) and len(info) == 2 else None


def _build_row(cols: list) -> str:
    """124 Spaltenwerte → DATEV-Zeile (Semikolon-getrennt, korrekte Anführungszeichen)."""
    parts = []
    for i, v in enumerate(cols):
        if v is None or v == '':
            parts.append('""' if i in _TEXT_COLS else '')
        else:
            sv = str(v)
            if i in _TEXT_COLS:
                parts.append('"' + sv.replace('"', '""') + '"')
            else:
                parts.append(sv)
    return ';'.join(parts)


# ─── Kopfzeile (Zeile 1) ──────────────────────────────────────────────────────
def _make_meta_row(date_from: str, date_to: str, consultant_no=None, client_no=None, exported_by=None) -> str:
    """DATEV-Metadatenzeile (erste Zeile der Datei).

    Berater- und Mandantennummer stammen aus den Stammdaten der eigenen Firma; sie gelten nur beide und nur als
    Ziffernfolgen (Berater 4–7, Mandant 1–5 Stellen), sonst stehen die Platzhalter da.

    Der Stapel gilt für genau ein Kalenderjahr: Das Wirtschaftsjahr beginnt am 1. Januar des Jahres von ``date_from``, und das
    Belegdatum (Spalte 9) trägt nur Tag und Monat. Ein abweichendes Wirtschaftsjahr wird nicht unterstützt; deshalb lehnt
    ``handlers.handle_datev_export`` einen Zeitraum über den Jahreswechsel ab."""
    consultant, client = datev_keys.consultant_no(consultant_no), datev_keys.client_no(client_no)
    if not (consultant and client):
        consultant, client = PLACEHOLDER_CONSULTANT_NO, PLACEHOLDER_CLIENT_NO
    ts = datetime.datetime.now().strftime('%Y%m%d%H%M%S000')
    wj_start = date_from[:4] + '0101'         # Wirtschaftsjahresbeginn
    d_from = date_from.replace('-', '')        # YYYYMMDD
    d_to   = date_to.replace('-', '')
    parts = [
        '"EXTF"', '510', '21', '"Buchungsstapel"', '12',
        ts, '', '""', '"' + (datev_keys.exported_by(exported_by) or datev_keys.EXPORTED_BY_DEFAULT) + '"', '""',
        consultant, client, wj_start, '4',
        d_from, d_to, '""', '""', '1', '0', '0', '"EUR"',
        '', '""', '', '', '""', '0', '', '', '""',
    ]
    return ';'.join(parts)


# ─── Spaltenüberschriften (Zeile 2) ───────────────────────────────────────────
DATEV_COL_HEADER = (
    '"Umsatz (ohne Soll/Haben-Kz)";"Soll/Haben-Kennzeichen";"WKZ Umsatz";"Kurs";'
    '"Basis-Umsatz";"WKZ Basis-Umsatz";"Konto";"Gegenkonto (ohne BU-Schlüssel)";'
    '"BU-Schlüssel";"Belegdatum";"Belegfeld 1";"Belegfeld 2";"Skonto";"Buchungstext";'
    '"Postensperre";"Diverse Adressnummer";"Geschäftspartnerbank";"Sachverhalt";"Zinssperre";'
    '"Beleglink";"Beleginfo - Art 1";"Beleginfo - Inhalt 1";"Beleginfo - Art 2";'
    '"Beleginfo - Inhalt 2";"Beleginfo - Art 3";"Beleginfo - Inhalt 3";"Beleginfo - Art 4";'
    '"Beleginfo - Inhalt 4";"Beleginfo - Art 5";"Beleginfo - Inhalt 5";"Beleginfo - Art 6";'
    '"Beleginfo - Inhalt 6";"Beleginfo - Art 7";"Beleginfo - Inhalt 7";"Beleginfo - Art 8";'
    '"Beleginfo - Inhalt 8";"KOST1 - Kostenstelle";"KOST2 - Kostenstelle";"Kost-Menge";'
    '"EU-Land u. UStID";"EU-Steuersatz";"Abw. Versteuerungsart";"Sachverhalt L+L";'
    '"Funktionsergänzung L+L";"BU 49 Hauptfunktionstyp";"BU 49 Hauptfunktionsnummer";'
    '"BU 49 Funktionsergänzung";"Zusatzinformation - Art 1";"Zusatzinformation- Inhalt 1";'
    '"Zusatzinformation - Art 2";"Zusatzinformation- Inhalt 2";"Zusatzinformation - Art 3";'
    '"Zusatzinformation- Inhalt 3";"Zusatzinformation - Art 4";"Zusatzinformation- Inhalt 4";'
    '"Zusatzinformation - Art 5";"Zusatzinformation- Inhalt 5";"Zusatzinformation - Art 6";'
    '"Zusatzinformation- Inhalt 6";"Zusatzinformation - Art 7";"Zusatzinformation- Inhalt 7";'
    '"Zusatzinformation - Art 8";"Zusatzinformation- Inhalt 8";"Zusatzinformation - Art 9";'
    '"Zusatzinformation- Inhalt 9";"Zusatzinformation - Art 10";"Zusatzinformation- Inhalt 10";'
    '"Zusatzinformation - Art 11";"Zusatzinformation- Inhalt 11";"Zusatzinformation - Art 12";'
    '"Zusatzinformation- Inhalt 12";"Zusatzinformation - Art 13";"Zusatzinformation- Inhalt 13";'
    '"Zusatzinformation - Art 14";"Zusatzinformation- Inhalt 14";"Zusatzinformation - Art 15";'
    '"Zusatzinformation- Inhalt 15";"Zusatzinformation - Art 16";"Zusatzinformation- Inhalt 16";'
    '"Zusatzinformation - Art 17";"Zusatzinformation- Inhalt 17";"Zusatzinformation - Art 18";'
    '"Zusatzinformation- Inhalt 18";"Zusatzinformation - Art 19";"Zusatzinformation- Inhalt 19";'
    '"Zusatzinformation - Art 20";"Zusatzinformation- Inhalt 20";"Stück";"Gewicht";'
    '"Zahlweise";"Forderungsart";"Veranlagungsjahr";"Zugeordnete Fälligkeit";"Skontotyp";'
    '"Auftragsnummer";"Buchungstyp";"Ust-Schlüssel (Anzahlungen)";"EU-Land (Anzahlungen)";'
    '"Sachverhalt L+L (Anzahlungen)";"EU-Steuersatz (Anzahlungen)";"Erlöskonto (Anzahlungen)";'
    '"Herkunft-Kz";"Leerfeld";"KOST-Datum";"Mandatsreferenz";"Skontosperre";'
    '"Gesellschaftername";"Beteiligtennummer";"Identifikationsnummer";"Zeichnernummer";'
    '"Postensperre bis";"Bezeichnung SoBil-Sachverhalt";"Kennzeichen SoBil-Buchung";'
    '"Festschreibung";"Leistungsdatum";"Datum Zuord. Steuerperiode";"Fälligkeit";'
    '"Generalumkehr";"Steuersatz";"Land";"Abrechnungsreferenz";'
    '"BVV-Position (Betriebsvermögensvergleich)";"EU-Mitgliedstaat u. UStID (Ursprung)";'
    '"EU-Steuersatz (Ursprung)"'
)


# ─── Export ───────────────────────────────────────────────────────────────────
_STAMP_FORM = re.compile(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}')


def sort_for_stack(bookings, sources) -> list:
    """Die Sätze in der Reihenfolge des Stapels der Quelle: stabil nach ``(Datum, Zeitpunkt, Rang, Gruppe, Satznummer)``. Hat ein Satz eine
    Quelle (``sources``, ``db.get_booking_sources()``) mit einem ``Stamp`` ``JJJJ-MM-TT hh:mm:ss``, dessen Tag das Buchungsdatum des Satzes
    ist (sonst hat jemand das Datum geändert, die Angabe gilt nicht), gilt ``Zeitpunkt = Stamp``, ``Rang = 0``, die Gruppe der Quelle
    (``Bookings.SourceGroup`` als Zahl, sonst 0) und die Satznummer der Quelle; sonst ``Datum 00:00:00``, Rang 1, Gruppe und Satznummer 0.
    Die Gruppe steht vor der Satznummer, damit die Sätze eines Vorgangs beieinander stehen (am gemessenen Stapel ordnen beide Fassungen
    gleich). Grenze: Wo die Quelle die drei Zeilen einer aufgeteilten Zahlung innerhalb des Tages einordnet, ist nicht bestimmt – sie
    stehen hier an der Stelle ihrer Sätze. Ohne ``sources`` bleibt die Reihenfolge der Eingabe."""
    bookings = list(bookings)
    if not sources:
        return bookings

    def order(row):
        day = str(row[1] or '')[:10]
        source = sources.get(row[0])
        stamp = source[0] if source else None
        if isinstance(stamp, str) and _STAMP_FORM.fullmatch(stamp) and stamp[:10] == day:
            row_id = source[1] if len(source) > 1 else None
            group = _source_group(row)
            return (day, stamp, 0, int(group) if group.isascii() and group.isdigit() and len(group) <= 18 else 0,
                    row_id if isinstance(row_id, int) and not isinstance(row_id, bool) else 0)
        return (day, day + ' 00:00:00', 1, 0, 0)
    return sorted(bookings, key=order)


def export_to_datev(bookings, coa_id_to_number: dict,
                    date_from: str, date_to: str,
                    liquid_coa_ids=None, *,
                    waiting_numbers=(), invoices=None,
                    consultant_no=None, client_no=None,
                    rates_without_key=None,
                    private_share=None, private_unsplit=None, source_group_sizes=None, sources=None, exported_by=None) -> tuple:
    """
    Buchungen nach DATEV Buchungsstapel-Format exportieren.

    :param bookings:          Iterable von Bookings-Tupeln (SELECT * FROM Bookings):
                              0=ID, 1=DateBooking, 2=DateTax, 3=BookingGroup_ID,
                              4=Account_ID, 5=ForeignBankAccount, 6=RecipientClient,
                              7=Contact_ID, 8=COA_ID, 9=CounterCOA_ID, 10=Category_ID,
                              11=Amount, 12=Currency, 13=TaxRate, 14=TaxAmount,
                              15=Text, 16=DocumentNumber, 21=SourceGroup (optional),
                              22=EntryForm (optional), 23=DatevKey (optional)
    :param coa_id_to_number:  Dict {coa_id (int): account_number (int/str)}
    :param date_from:         'YYYY-MM-DD' – Anfang des Buchungszeitraums
    :param date_to:           'YYYY-MM-DD' – Ende des Buchungszeitraums
    :param liquid_coa_ids:    COA-IDs der Zahlungskonten (``db.get_payment_coa_ids()``);
                              nur für Zeilen ohne gespeicherte Form: daran erkennt der Export,
                              auf welcher Seite des Satzes das Geldkonto steht. Ohne sie (None)
                              gilt für solche Zeilen allein das Vorzeichen.
    :param waiting_numbers:   Kontonummern der Wartekonten (``db.get_waiting_account_numbers()``):
                              Daran erkennt der Export die Rechnungskette. Ohne sie gibt es keine.
    :param invoices:          ``{Beleg-Nr.: (Leistungsdatum, Land)}`` der Rechnungen
                              (``db.get_datev_invoice_data()``) für Spalte 114 und 119. Ohne Rechnung zur
                              Beleg-Nr. gilt für die Forderung das Buchungsdatum und für die Kette das Land „DE“.
    :param consultant_no:     Berater- und Mandantennummer der eigenen Firma (``db.get_datev_numbers()``),
    :param client_no:         beide gültig oder beide Platzhalter im Vorlauf.
    :param rates_without_key: eine Liste, in die der Export die IDs der Buchungen legt, die einen Steuersatz über 0 tragen, für den er keinen BU-Schlüssel
                              ableitet: Art Umsatz- oder Vorsteuer (nicht die Rechnungskette, die nie einen Schlüssel trägt), kein gespeicherter Schlüssel
                              (``Bookings.DatevKey``; auch das Kennzeichen 0 „die Quelle nennt keinen“) und der Export schreibt 0 – ein Satz außerhalb der vier mit Schlüssel
                              (19, 7, 16, 5 %; 5,5 % etwa) oder ein Satz mit dem Kennzeichen 0. Der Satz steht dann nur
                              in Spalte 40 (Umsatzsteuer) oder gar nicht im Stapel (Vorsteuer). Die Zahl entsteht hier, weil nur diese Schleife Art, Schlüssel
                              und Satz jeder Zeile kennt – eine zweite Lesart im Aufrufer könnte von ihr abweichen. Ohne die Liste (``None``, der Standard) und mit
                              ihr ist der Stapel Byte für Byte derselbe: Sie wird nur gefüllt.
    :param private_share:     ``{coa_id: Privatanteil in Prozent}`` der Konten mit Privatanteil (``db.get_private_share_percents()``).
                              Nur damit teilt der Stapel die Zahlung mit Privatanteil in drei Zeilen (Modul-Docstring,
                              ``_private_share_plan``); die dritte Zeile hat keinen eigenen Satz – jede ID steht einmal in der
                              Rückgabe. Ohne die Angabe (``None``, der Standard) gibt es keine Aufteilung.
    :param private_unsplit:   eine Liste, in die der Export die IDs der Sätze legt, die ein Konto mit Privatanteil berühren und
                              ungeteilt im Stapel stehen. Sie wird nur gefüllt.
    :param source_group_sizes: ``{Gruppe der Quelle: Zahl ihrer Sätze im ganzen Bestand}`` (``db.get_source_group_sizes()``): Nur
                              eine Gruppe, die auch dort genau zwei Sätze hat, wird aufgeteilt. Ohne die Angabe zählt allein der Stapel.
    :param sources:           ``{Satz-ID: (Stamp, SourceRow, StackText)}`` (``db.get_booking_sources()``): Hat ein Satz einen ``StackText``, für den
                              ``StackText.rstrip()`` gleich dem Text des Satzes ist (sonst hat jemand den Text geändert, die Angabe gilt nicht), steht
                              er in Spalte 13 – so schreibt ihn die Quelle (Leerraum zu einem Leerzeichen, rechts mit Rand). Die Reihenfolge ordnet
                              ``sort_for_stack``, nicht diese Funktion.
    :param exported_by:       der Text für das Vorlauf-Feld „Exportiert von“ (Einstellung ``datev_exported_by``): streng geprüft
                               (``datev_keys.exported_by``), jeder andere Wert gilt als nicht gesetzt (``uBuchhaltung``), nie roh im Stapel.
    :returns:                 (csv_bytes in CP1252, list_of_exported_booking_ids)
    """
    bookings = list(bookings)
    lines = [_make_meta_row(date_from, date_to, consultant_no, client_no, exported_by), DATEV_COL_HEADER]
    exported_ids = []
    waiting = tuple(waiting_numbers or ())
    invoices = invoices or {}
    sources = sources or {}
    split = _private_share_plan(bookings, coa_id_to_number, private_share, liquid_coa_ids, private_unsplit, source_group_sizes)
    split_rows = {}      # Satz-ID → (Spalten der Zeile, Feld „Konto“) der schon geschriebenen Hälfte einer aufgeteilten Zahlung

    for row in bookings:
        booking_id      = row[0]
        date_booking    = row[1]
        coa_id          = row[8]
        counter_coa_id  = row[9]   # CounterCOA_ID → Gegenkonto
        amount          = row[11]
        currency        = row[12] or 'EUR'
        tax_rate        = row[13]
        text            = row[15] or ''
        doc_number      = row[16] or ''

        if amount is None:
            continue

        amount_f = float(amount)
        is_inflow = amount_f >= 0
        stored_form = row[_ROW_ENTRY_FORM] if len(row) > _ROW_ENTRY_FORM else None
        # Form und Soll-Seite liest ``ledger_form`` – dieselbe Stelle wie die Summen- und Saldenliste. Keine Form und keine
        # Geldkonten: allein das Vorzeichen.
        form, side = ledger_form(stored_form, coa_id, counter_coa_id, liquid_coa_ids)
        # S/H-Kennzeichen gehört zum Feld „Konto“ und hängt daran, ob dieses Konto bei positivem
        # Betrag im Soll steht (Geldkonto vorne, Umbuchung, Spiegel mit Betrag auf dem Konto) oder
        # im Haben (Zweckkonto vorne: Einnahme = Konto im Haben, Ausgabe = Konto im Soll).
        sh = 'S' if coa_in_soll(is_inflow, side) else 'H'
        konto_number    = coa_id_to_number.get(coa_id) if coa_id else None
        gegen_number    = coa_id_to_number.get(counter_coa_id) if counter_coa_id else None
        konto      = str(coa_id_to_number.get(coa_id, '')) if coa_id else ''
        gegenkonto = str(coa_id_to_number.get(counter_coa_id, '')) if counter_coa_id else ''

        # BU-Schlüssel: der an der Buchung gespeicherte (1 bis 9999; 0 = die Quelle nennt keinen, dann 0 ohne Ableitung), sonst
        # nach der Art des Zweckkontos, dem Steuersatz und dem Buchungsdatum abgeleitet – nicht nach der
        # Richtung der Geldbewegung (db.datev_keys).
        stored_key = (datev_keys.parse_key(row[_ROW_DATEV_KEY]) if len(row) > _ROW_DATEV_KEY else None)
        kind = datev_keys.booking_kind(form, konto_number, gegen_number, is_inflow, waiting)
        no_key = len(row) > _ROW_DATEV_KEY and datev_keys.is_no_key(row[_ROW_DATEV_KEY])   # die Quelle nennt ausdrücklich keinen: 0, nicht ableiten
        key = stored_key if stored_key is not None else (0 if no_key else datev_keys.derive_key(kind, tax_rate, date_booking))
        if (rates_without_key is not None and stored_key is None and key == 0 and datev_keys.percent(tax_rate) > 0
                and kind in (datev_keys.KIND_VAT, datev_keys.KIND_INPUT)):
            rates_without_key.append(booking_id)
        invoice = _invoice_info(invoices, doc_number)

        cols = [None] * TOTAL_COLS
        # Standardwerte setzen
        for k, v in _ROW_DEFAULTS.items():
            cols[k] = v

        part = split.get(booking_id)
        cols[_C_AMOUNT]      = _fmt_cents(part[0]) if part else _fmt_amount(amount)
        cols[_C_SH]          = sh
        cols[_C_WKZ]         = currency
        cols[_C_KONTO]       = konto
        cols[_C_GEGENKONTO]  = gegenkonto
        cols[_C_BU]          = str(key)
        cols[_C_BELEGDATUM]  = _fmt_ddmm(date_booking)
        cols[_C_BELEGFELD1]  = datev_keys.beleg_field(doc_number)
        source = sources.get(booking_id)
        stack_text = source[2] if source and len(source) > 2 else None
        cols[_C_TEXT]        = _text_field(stack_text if isinstance(stack_text, str) and stack_text.rstrip() == text else text)
        # Spalte 40: der Satz an einer Umsatzsteuer-Zeile – auch ohne Schlüssel (Rechnungskette)
        if datev_keys.is_vat_row(key, kind, tax_rate):
            cols[_C_EU_RATE] = _fmt_percent(tax_rate)
        # Spalte 114: das Leistungsdatum nur an der Forderung (sonst leer)
        if datev_keys.is_receivable_row(form, konto_number, gegen_number, waiting):
            cols[_C_LEISTUNG] = (_fmt_ddmmyyyy(invoice[0]) if invoice else '') or _fmt_ddmmyyyy(date_booking)
        # Spalte 115 (Datum Zuord. Steuerperiode) bleibt leer, Spalte 119 trägt das Land nur in der Rechnungskette
        if kind == datev_keys.KIND_INVOICE_CHAIN:
            cols[_C_LAND] = _country_field(invoice[1]) if invoice else 'DE'

        lines.append(_build_row(cols))
        exported_ids.append(booking_id)

        # Zahlung mit Privatanteil: Stehen Aufwand und Wertabgabe im Stapel, folgt die dritte Zeile „Privatkonto an Zahlungskonto“
        # über den Rest der Zahlung – die Zeile des Aufwands mit anderem Betrag und Konto, ohne Schlüssel und ohne Steuersatz.
        if part:
            split_rows[booking_id] = (cols, konto)
            partner = split_rows.get(part[1])
            if partner:
                is_cost = part[2] is not None
                (cost_cols, _konto), (_cols, private_konto) = ((cols, konto), partner) if is_cost else (partner, (cols, konto))
                rest = list(cost_cols)
                rest[_C_AMOUNT] = _fmt_cents(part[2] if is_cost else split[part[1]][2])
                rest[_C_KONTO] = private_konto
                rest[_C_BU] = '0'
                rest[_C_EU_RATE] = rest[_C_LEISTUNG] = rest[_C_LAND] = None
                lines.append(_build_row(rest))

    csv_text = '\r\n'.join(lines) + '\r\n'
    return csv_text.encode('cp1252', errors='replace'), exported_ids
