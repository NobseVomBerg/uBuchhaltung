# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die USt-IdNr. je Land: für die E-Rechnung (``einvoice_model.tax_id_kind``) und die Belegerkennung (``receipt_reading.text_rules``).

Ein eigenes Modul ohne weitere Importe: Die Belegerkennung ist ein reines Lesepaket in einem Kindprozess und zieht damit weder ``db`` noch die E-Rechnung nach.
"""
import re
from typing import Optional

# Das Länderkürzel der E-Rechnung (BR-CO-09: ISO 3166-1, Griechenland ``EL``, Nordirland ``XI``) und der Rest als Muster (``fullmatch``, ASCII).
# ``CHE`` (Schweiz) und ``NO`` (Norwegen) tragen ihr Suffix (MWST/TVA/IVA, MVA) hinten.
VAT_ID_RULES = {
    'AT': r'U\d{8}', 'BE': r'\d{9,10}', 'BG': r'\d{9,10}', 'CY': r'\d{8}[A-Z]', 'CZ': r'\d{8,10}', 'DE': r'\d{9}',
    'DK': r'\d{8}', 'EE': r'\d{9}', 'EL': r'\d{9}', 'ES': r'[A-Z0-9]\d{7}[A-Z0-9]', 'FI': r'\d{8}',
    'FR': r'[A-HJ-NP-Z0-9]{2}\d{9}', 'HR': r'\d{11}', 'HU': r'\d{8}', 'IE': r'\d{7}[A-Z]{1,2}|\d[A-Z0-9+*]\d{5}[A-Z]',
    'IT': r'\d{11}', 'LT': r'\d{9}|\d{12}', 'LU': r'\d{8}', 'LV': r'\d{11}', 'MT': r'\d{8}', 'NL': r'\d{9}B\d{2}',
    'PL': r'\d{10}', 'PT': r'\d{9}', 'RO': r'\d{2,10}', 'SE': r'\d{12}', 'SI': r'\d{8}', 'SK': r'\d{10}',
    'XI': r'\d{9}|\d{12}|GD\d{3}|HA\d{3}', 'GB': r'\d{9}|\d{12}|GD\d{3}|HA\d{3}',
    'CHE': r'\d{9}(?:MWST|TVA|IVA)?', 'NO': r'\d{9}(?:MVA)?',
}
_PATTERNS = {prefix: re.compile(rest, re.ASCII) for prefix, rest in VAT_ID_RULES.items()}
SEPARATORS = re.compile(r'[\s.\-]')


def vat_id_value(text) -> Optional[str]:
    """Die USt-IdNr., die ``text`` ist – ohne Leerzeichen, Punkte und Bindestriche, in Großschreibung –, sonst ``None``: das
    Länderkürzel eines Landes und der Rest nach dem Muster dieses Landes."""
    compact = SEPARATORS.sub('', str(text)).upper()
    prefix = 'CHE' if compact.startswith('CHE') else compact[:2]
    rule = _PATTERNS.get(prefix)
    return compact if rule is not None and rule.fullmatch(compact[len(prefix):]) else None
