# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Datenbankschicht (zuvor monolithisches db.py).

Die Database-Klasse wird aus Domaenen-Mixins komponiert; das oeffentliche
Interface (from db import Database / coa_id) bleibt unveraendert.
"""
from .core import _CoreMixin, DeleteRefused, coa_id
from .schema import DatabaseNotWritableError, MigrationBackupError, SchemaMixin, SchemaTooNewError
from .seed import SeedMixin
from .receipts import ReceiptsMixin
from .document_readings import DocumentReadingsMixin
from .worktimes import WorkTimesMixin
from .trips import TripsMixin
from .bookings import BookingsMixin
from .matching import MatchingMixin
from .accounts import AccountsMixin
from .assets import AssetsMixin
from .wiso_import import WisoImportMixin
from .wiso_fdb_import import WisoFdbImportMixin
from .contacts import ContactsMixin
from .articles import ArticlesMixin
from .numbering import NumberRangeMixin
from .tax_rates import TaxRateRefused, TaxRatesMixin
from .invoice_payments import InvoicePaymentsMixin
from .invoices import InvoicesMixin
from .invoice_lock import InvoiceLockMixin
from .invoice_versions import InvoiceVersionsMixin
from .invoice_storno import InvoiceStornoMixin
from .invoice_repair import InvoiceRepairMixin
from .payment_suggestions import PaymentSuggestionsMixin
from .settings import SettingsMixin
from .input_tax_dates import InputTaxDatesMixin
from .year_end import YearEndMixin
from .reset import StockResetMixin
from .reporting import ReportingMixin


class Database(SchemaMixin, SeedMixin, ReceiptsMixin, DocumentReadingsMixin, WorkTimesMixin, TripsMixin, BookingsMixin, MatchingMixin, AccountsMixin, AssetsMixin, WisoImportMixin, WisoFdbImportMixin, ContactsMixin, ArticlesMixin, NumberRangeMixin, TaxRatesMixin, InvoicePaymentsMixin, InvoicesMixin, InvoiceLockMixin, InvoiceVersionsMixin, InvoiceStornoMixin, InvoiceRepairMixin, PaymentSuggestionsMixin, SettingsMixin, InputTaxDatesMixin, YearEndMixin, StockResetMixin, ReportingMixin, _CoreMixin):
    """Komposition aller Domaenen-Mixins. Siehe db/<domaene>.py."""
    pass


__all__ = ["Database", "DatabaseNotWritableError", "DeleteRefused", "MigrationBackupError", "SchemaTooNewError", "TaxRateRefused", "coa_id"]
