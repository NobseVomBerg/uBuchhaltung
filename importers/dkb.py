# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Importmodul: Deutsche Kreditbank (DKB), Kontoauszug als PDF.

Die eigentliche Seitenauswertung liegt weiterhin in ``document_parser`` und
wird hier nur eingehängt: Sie ist umfangreich, arbeitet mit
pdfplumber-Wortkoordinaten und hat – anders als der VBR-Parser – nur wenig
Testabdeckung. Ein Verschieben wäre ein Umbau ohne Netz; die Abstraktion
gewinnt dadurch nichts, was sie nicht schon durch dieses Modul hat.

Was der Leser nicht sicher lesen konnte, meldet er als Befund am Auszug
(``no_year``, ``parse_error``, ``unparsed``) oder an der Buchung (leeres Datum → ``date``, leerer Betrag → ``amount``);
dieses Modul reicht die Befunde weiter.
"""
from typing import Optional

from . import pdftext
from .base import BankStatement, StatementImporter, StatementTransaction
from .plausibility import check_balance


class DkbImporter(StatementImporter):
    """Deutsche Kreditbank, Kontoauszug als PDF."""

    bank_code = 'DKB'
    name = 'DKB (PDF)'

    @classmethod
    def detect(cls, filename: str, text: str) -> bool:
        lowered = (text or '').lower()
        return ('deutsche kreditbank' in lowered or 'dkb' in lowered
                or 'kontoauszug_' in (filename or '').lower())

    def parse(self, filepath: str, text: Optional[str] = None) -> BankStatement:
        from importers.document_parser import DocumentParser
        raw = DocumentParser.__new__(DocumentParser).parse_bank_statement_dkb(filepath)
        statement = BankStatement(
            bank_code=raw.get('bank_code') or self.bank_code,
            iban=raw.get('iban'),
            document_date=raw.get('document_date'),
        )
        for row in raw.get('transactions') or []:
            statement.transactions.append(StatementTransaction.from_dict(row))
        for key in raw.get('warnings') or []:                 # ``no_year``, ``parse_error``, ``unparsed``: was der Leser nicht sicher lesen konnte
            if key not in statement.warnings:
                statement.warnings.append(key)
        if text is None:
            text = pdftext.extract_text(filepath)
        check_balance(statement, *pdftext.find_balances(text))
        return statement
