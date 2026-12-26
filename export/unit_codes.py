# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Einheit einer Position: was der Nutzer schreibt, der Code der E-Rechnung (BT-130) und die Anzeige.

Das Feld „Einheit“ ist Freitext, die E-Rechnung verlangt einen Code der UN/ECE-Empfehlungen 20 und 21 (Verpackungen, mit ``X`` davor). Zuerst zählt die deutsche
Schreibweise (``_WRITTEN``): „STK“ ist ein Stück, auch wenn es zufällig der Code für „Zigarette“ ist, „GB“ keine Gallone am Tag. Dann ein Code, den die App selbst anzeigt
(``LABELS``, ``_SAME``; Demodaten, Datenbank-Import). Alles andere geht als „Stück“ (``C62``) hinaus, und wer fragt, erfährt es (``unknown``) – auch eine Abkürzung, die
zweierlei heißt (``AMBIGUOUS``), und eine, die nur zufällig ein Code ist: „P10“ für ein Zehnerpack hieße „Coulomb je Meter“.

Der gespeicherte Text bleibt immer, wie er eingegeben wurde; PDF und Masken zeigen ihn (``unit_display``), nur ein gespeicherter Code (Demodaten, Datenbank-Import)
wird zur deutschen Kurzform.
"""
import unicodedata

PIECE = 'C62'                     # „one“: das Stück der E-Rechnung

#: Schreibweisen je Code. Groß- und Kleinschreibung, Leerraum, Punkte und Bindestriche zählen nicht, ein hochgestelltes „²“ gilt als „2“ (``_key``)
_WRITTEN = {
    # Zählbares ist im Standard „one“ – ein Wort dafür ist richtig übersetzt und keinen Hinweis wert
    PIECE: 'x st stk stck stück stücke stueck stuecke mal einheit einheiten seite seiten exemplar exemplare lizenz lizenzen nutzer benutzer '
           'person personen teilnehmer platz plätze termin termine sitzung sitzungen behandlung behandlungen einsatz einsätze unterrichtseinheit '
           'unterrichtseinheiten ue kurs kurse modul module nacht nächte übernachtung übernachtungen portion portionen fahrt fahrten auftrag aufträge '
           'vorgang vorgänge projekt projekte gerät geräte teil teile artikel',
    'HUR': 'h std stunde stunden arbeitsstunde arbeitsstunden',
    'DAY': 'd tg tag tage arbeitstag arbeitstage personentag personentage manntag manntage pt',
    'WEE': 'woche wochen', 'MON': 'mon monat monate', 'QAN': 'quartal quartale vierteljahr vierteljahre', 'SAN': 'halbjahr halbjahre', 'ANN': 'jahr jahre',
    'MIN': 'min minute minuten', 'SEC': 'sek sekunde sekunden',
    'KMT': 'km kilometer', 'MTR': 'm meter mtr', 'DMT': 'dm dezimeter', 'CMT': 'cm zentimeter', 'MMT': 'mm millimeter',
    'LM': 'lfm lfdm lfdmeter laufmeter laufendemeter laufendermeter',
    'MTK': 'm2 qm quadratmeter', 'CMK': 'cm2 qcm quadratzentimeter', 'H18': 'ha hektar', 'MTQ': 'm3 cbm kubikmeter',
    'LTR': 'l ltr liter', 'MLT': 'ml milliliter', 'CLT': 'cl zentiliter', 'HLT': 'hl hektoliter',
    'KGM': 'kg kilo kilogramm', 'GRM': 'g gr gramm', 'MGM': 'mg milligramm', 'TNE': 't to tonne tonnen', 'DTN': 'dt dezitonne dezitonnen',
    'KWT': 'kw kilowatt', 'KWH': 'kwh kilowattstunde kilowattstunden', 'MWH': 'mwh megawattstunde megawattstunden',
    'E34': 'gb gigabyte', 'E35': 'tb terabyte', 'P1': '% prozent', 'D68': 'wort worte wörter',
    'LS': 'pausch pauschal pauschale pauschalen psch pschl', 'E48': 'leistung leistungen leistungseinheit leistungseinheiten', 'SET': 'set sets satz sätze', 'PR': 'paar paare', 'DZN': 'dutzend dtz',
    'XPK': 'pkt pck pkg pack packung packungen paket pakete', 'XPA': 'päckchen', 'XBO': 'fl flasche flaschen', 'XCT': 'karton kartons ktn', 'XBX': 'schachtel schachteln box boxen',
    'XCR': 'kiste kisten kasten kästen', 'XRO': 'rolle rollen', 'XPX': 'palette paletten pal', 'XSA': 'sack säcke', 'XBG': 'beutel tüte tüten', 'XBJ': 'eimer',
    'XCI': 'kanister', 'XTU': 'tube tuben', 'XCX': 'dose dosen', 'XJR': 'glas gläser', 'XBE': 'bund bündel', 'XBA': 'fass fässer', 'XST': 'blatt blätter bogen bögen',
}

#: Die deutsche Kurzform je Code. Jede ist zugleich eine Schreibweise ihres Codes: Wer einen angezeigten Beleg speichert, behält die Einheit
LABELS = {
    PIECE: 'Stk.', 'HUR': 'Std.', 'DAY': 'Tag', 'WEE': 'Woche', 'MON': 'Monat', 'QAN': 'Quartal', 'SAN': 'Halbjahr', 'ANN': 'Jahr', 'MIN': 'Min.', 'SEC': 'Sek.',
    'KMT': 'km', 'MTR': 'm', 'DMT': 'dm', 'CMT': 'cm', 'MMT': 'mm', 'LM': 'lfm', 'MTK': 'm²', 'CMK': 'cm²', 'H18': 'ha', 'MTQ': 'm³',
    'LTR': 'l', 'MLT': 'ml', 'CLT': 'cl', 'HLT': 'hl', 'KGM': 'kg', 'GRM': 'g', 'MGM': 'mg', 'TNE': 't', 'DTN': 'dt', 'KWT': 'kW', 'KWH': 'kWh', 'MWH': 'MWh',
    'E34': 'GB', 'E35': 'TB', 'P1': '%', 'D68': 'Wörter', 'LS': 'pausch.', 'E48': 'Leistung', 'SET': 'Satz', 'PR': 'Paar', 'DZN': 'Dutzend',
    'XPK': 'Pkt.', 'XPA': 'Päckchen', 'XBO': 'Fl.', 'XCT': 'Karton', 'XBX': 'Schachtel', 'XCR': 'Kiste', 'XRO': 'Rolle', 'XPX': 'Palette', 'XSA': 'Sack', 'XBG': 'Beutel', 'XBJ': 'Eimer',
    'XCI': 'Kanister', 'XTU': 'Tube', 'XCX': 'Dose', 'XJR': 'Glas', 'XBE': 'Bund', 'XBA': 'Fass', 'XST': 'Blatt',
}

#: Genau so geschrieben heißt es zweierlei: Mannmonat oder Millimeter, Kalenderwoche oder Kilowatt, Monat oder Meter, Tag oder Tonne
AMBIGUOUS = frozenset({'MM', 'KW', 'M', 'T'})
#: Weitere Codes, die ein Datenbank-Import mitbringen kann, und der Code der Tabelle, der dasselbe meint (``HAR`` steht nicht in der Liste zu BR-CL-23)
_SAME = {'H87': PIECE, 'EA': PIECE, 'NAR': PIECE, 'XPP': PIECE, 'E49': 'DAY', 'HAR': 'H18'}


def _key(text) -> str:
    return ''.join(char for char in unicodedata.normalize('NFKC', text).casefold() if not char.isspace() and char not in '.-')


_CODES = {_key(word): code for code, words in _WRITTEN.items() for word in words.split()} | {_key(code): same for code, same in _SAME.items()}


def unit_code(text, unknown=None) -> str:
    """Die Einheit einer Position als Code der E-Rechnung; leer oder unbekannt ergibt ``C62`` (Stück). ``unknown`` (Liste) sammelt, was unbekannt war."""
    written = str(text or '').strip()
    if not written:
        return PIECE
    code = None if written in AMBIGUOUS else _CODES.get(_key(written)) or (written if written in LABELS else None)
    if code is None:
        if unknown is not None:
            unknown.append(written)
        return PIECE
    return code


def unit_display(text, default='Stk.') -> str:
    """Die Einheit, wie PDF und Masken sie zeigen: der gespeicherte Text unverändert, auch ein leerer (eine Position darf ohne Einheit stehen); ein gespeicherter Code
    als deutsche Kurzform; keine Angabe (``None``) → ``default``."""
    if text is None:
        return default
    written = str(text).strip()
    return LABELS.get(_SAME.get(written, written), written)
