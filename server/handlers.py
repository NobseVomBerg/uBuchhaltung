# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
POST request handlers for form submissions
"""
import contextlib
import itertools
import os
import re
import json
import math
import hashlib
import sqlite3
import datetime
import shutil
import tempfile
import threading
import time
import unicodedata
from typing import NamedTuple
from urllib.parse import quote
import auth
import demo
import receipt_reading
import userctx
from . import dirlock
from . import receipt_files
from . import receipt_links
from . import receipt_reader
from . import wiso_upload
from .masks import MASK_USED, is_mask_id, loaded_state, once_per_mask, save_once
from .pages import FUNCTION_REMEMBERED_TEXT, Header1, Header2, Header3, Footer
from .pages_assets import plan_rows, rate_note, rate_text
from .pages_invoice import article_json
from .pages_receipts import suggestions_empty_text
from .import_preview import (UploadClassifier, bank_stock_for, classify_duplicates, duplicate_rows, file_transactions,
                             match_account)
from .period import parse_iso_date, valid_period
from .richtext import sanitize_richtext as _sanitize_richtext
from .upload_handler import RECEIPT_NO_NUMBER_HINT, STATEMENTS_DEMO_REFUSED
from db import Database
from db import datev_keys
from db import receipt_proposal
from importers.base import DETAIL_FIELDS
from importers.pdftext import IBAN_LENGTHS, iban_checks
from db.bookings import RELATION_DEFAULT, RELATION_TYPES, LinkRefused
from db.contacts import VAT_METHOD_ERROR, ContactRefused, document_tax_id, vat_method
from db.core import DeleteRefused, fk_explained, ForeignKeyError, RecordChanged
from db.wiso_fdb_import import STOCK_CHANGED, StockChanged
from db.invoices import (InvoiceCol, InvoiceNotDeletable, PAYMENT_MEANS_DEFAULT, QUOTE_STAYS_CONVERTED_MESSAGE,
                         QUOTE_STAYS_CONVERTED_SQL, QuoteNotConvertible, QuoteStatusLocked, ReceivableLocked, is_credit_note_row, is_storno_row, normalize_service_end, payment_means_code,
                         stored_payment_means)
from db.invoice_lock import (CHANGED_MESSAGE, DocumentNotFound, EDITABLE_STATUSES, InvoiceLocked, STATUS_LABELS,
                             bank_snapshot, buyer_snapshot, seller_snapshot, status_group)
from db.invoice_storno import NO_COUNTER_BOOKING_HINT, STORNO_PAYMENT_TEXT
from db.invoice_versions import CorrectionInvalid
from db.invoice_payments import ENTRY_CHANGED, PAYMENT_MARK, RECEIVABLE_STATUSES, SKONTO_ACCOUNT_NUMBERS, SKONTO_REFUND, AssignmentGone, BankChangeRefused, PaymentRemovalRefused
from db.invoice_repair import REBUILD_WARNING
from db.numbering import (DEFAULT_NUMBER_FORMAT, KEPT_IN_USE, KEPT_NO_COUNTER, KEPT_NOT_LAST, MAX_RUNNING, NEW_RANGE, NumberRangeChanged, NumberRangeError,
                          NumberRangeExists, new_range_year, number_format_error)
from db.matching import (FORM_LIQUID_FIRST, FORM_TRANSFER, as_candidate, candidate_state, is_bank_effective, is_mirror_row, purpose_in_counter, read_entry_form,
                         reform)
from db.accounts import DEFAULT_CASH_ACCOUNT, iban_key
from db.articles import ArticleExists
from db.assets import ASSET_RATE, DEGRESSIVE_DEFAULT_BP, DISPOSAL_BEFORE_PURCHASE, degressive_limit
from db.input_tax_dates import INPUT_TAX_DATE_INVALID, InputTaxDateRefused
from db.tax_rates import FIXED_TAX_BPS, entry_snapshot, legacy_expressible
from money import to_minor, from_minor, multiply, round_minor, round_to_cent, fmt_eur, _to_decimal   # ``_to_decimal``: wie ``multiply`` eine Menge liest
from tax_groups import MIXED_TAX_RATES, STANDARD, bp_pct, group_label, rate_groups
from decimal import Decimal

try:
    from importers.document_parser import PENDING_ID, DocumentParser, pending_import_path, rewrite_pending_import, sql_pieces
    PARSER_AVAILABLE = True
except ImportError:
    PARSER_AVAILABLE = False

def _form_text(post_data, name):
    """Ein Textfeld eines Formulars; fehlt es, ist es leer (kein ``KeyError``)."""
    return post_data.get(name, [''])[0]


RECEIPT_DATE_INVALID = 'Bitte ein gültiges Belegdatum angeben.'
RECEIPT_CHANGED = 'Dieser Beleg wurde inzwischen geändert (zum Beispiel in einem zweiten Fenster). Bitte neu öffnen – nichts wurde gespeichert.'


@once_per_mask
def handle_add_receipt(db, post_data):
    """Einen Beleg ohne Datei anlegen (Papierbeleg; die Dateien lädt die Belege-Seite über ``POST /receipts/upload`` hoch). Ohne gültiges Datum
    ist es 400: Der Beleg stünde in keiner Liste, denn sie zeigt immer einen Zeitraum.

    Die Nummer wird verbraucht (``Database.insert_receipt_entry``). Ist die Nummer des Formulars noch der Vorschlag, den es beim
    Öffnen bekam (verstecktes Feld ``number_suggestion``), zählt sie nicht als eigene: Ein zweites Fenster kann ihn inzwischen
    verbraucht haben, vergeben wird frisch – und ein Beleg aus dem Vorjahr bekommt eine Nummer seines Jahres. Ist die vergebene Nummer
    nicht die, die das Formular zeigte, sagt es die Seite (``receipt_added_message``): Sie steht vielleicht schon auf dem Papier. Einen Pfad
    nimmt der Handler nicht an – ein mitgeschicktes ``path`` wird überhört."""
    day = _form_text(post_data, "date")
    if parse_iso_date(day) is None:
        return 400, RECEIPT_DATE_INVALID
    shown = _form_text(post_data, "number")
    requested = None if shown == _form_text(post_data, "number_suggestion") else shown
    _receipt_id, number = db.insert_receipt_entry(requested, day, _form_text(post_data, "filename"), _form_text(post_data, "info"))
    return 303, _receipts_location(receipt_added_message(db, shown.strip(), number, day), post_data)


def _receipts_location(message, post_data):
    """Die Adresse der Belegliste nach dem Speichern. ``message`` steht als ``msg=`` darin – die Seite zeigt es nur über ``script_json`` und ``appMsg``. Liegt der
    Beleg nicht im Zeitraum, den die Liste zeigte (Felder ``from``/``to``), steht dort auch sein Tag (``saved=``), und die Seite sagt, warum er fehlt
    (``pages_worktime.saved_note``)."""
    period = valid_period(_form_text(post_data, "from"), _form_text(post_data, "to"))
    args = f"&msg={quote(message, safe='')}" if message else ''
    if period is not None:
        args += _saved_args(_form_text(post_data, "date"), *period)
    return "/receipts" + args.replace('&', '?', 1)


# Meldungen zu „Neuer Beleg“ (feste Sätze, eingesetzt werden nur Nummern): Die vergebene Nummer ist nicht die, die das Formular zeigte
RECEIPT_NUMBER_OF_YEAR = 'Der Beleg hat die Nummer {new} bekommen, nicht {shown}: Sein Datum liegt in einem anderen Jahr.'
RECEIPT_NUMBER_NEXT = 'Der Beleg hat die Nummer {new} bekommen, nicht {shown}: Das ist inzwischen die nächste freie.'
RECEIPT_NUMBER_GIVEN = 'Der Beleg hat die Nummer {new} bekommen.'

# Meldungen zu „Beleg ändern“ (feste Sätze, eingesetzt wird nur eine Nummer): Wechselt das Datum eines Belegs mit unveränderter Nummer in ein
# anderes Jahr, bekommt er die nächste Nummer des Kreises dieses Jahres – oder behält seine, und die Seite sagt, warum (``Database.update_receipt``)
RECEIPT_RENUMBERED = 'Der Beleg hat die neue Nummer {new} bekommen: Sein Datum liegt jetzt in einem anderen Jahr.'
RECEIPT_FILE_STAYS = ' Die Datei liegt weiter unter ihrem bisherigen Namen.'
RECEIPT_KEPT_NOT_LAST = 'Die Nummer {old} bleibt: Sie ist nicht die zuletzt vergebene ihres Nummernkreises.'
RECEIPT_KEPT_IN_USE = 'Die Nummer {old} bleibt: Eine Buchung oder ein anderer Beleg trägt sie.'
RECEIPT_KEPT_NO_COUNTER = 'Die Nummer {old} bleibt: Der Nummernkreis des neuen Jahres liefert keine Nummer.'
RECEIPT_NUMBER_SHOWN = 60             # so viele Zeichen einer Nummer stehen höchstens in der Meldung (die Adresse der Weiterleitung bleibt kurz)


def _shown_number(number):
    """Eine Nummer für die Meldung: höchstens ``RECEIPT_NUMBER_SHOWN`` Zeichen, ein längerer Rest wird zu „…“."""
    text = str(number or '')
    return text if len(text) <= RECEIPT_NUMBER_SHOWN else text[:RECEIPT_NUMBER_SHOWN - 1] + '…'


def receipt_added_message(db, shown, number, day):
    """Die Meldung zu einem neuen Beleg, wenn seine Nummer (``number``) nicht die ist, die das Formular zeigte (``shown``, leer: es stand keine da) – sonst ``None``.
    ``day``: sein Datum. Liegt es in einem Jahr mit einem anderen Nummernkreis als das laufende, ist das der Grund."""
    if number == shown:
        return None
    if not number:
        return RECEIPT_NO_NUMBER_HINT
    if not shown:
        return RECEIPT_NUMBER_GIVEN.format(new=_shown_number(number))
    other_year = db.peek_next_number('receipt_company', int(day[:4]))[1] != db.peek_next_number('receipt_company')[1]
    return (RECEIPT_NUMBER_OF_YEAR if other_year else RECEIPT_NUMBER_NEXT).format(new=_shown_number(number), shown=_shown_number(shown))


def receipt_update_message(result):
    """Die Meldung zu dem, was ``Database.update_receipt`` getan hat (``ReceiptUpdate``) – ``None``, wenn es nichts zu melden gibt: eine neue Nummer
    wegen des Jahreswechsels (mit dem Zusatz, dass die Datei ihren Namen behielt, wenn der Beleg eine hat und sie nicht mit umzog) oder der Grund,
    warum die Nummer trotz Jahreswechsel bleibt. Jeder Satz ist fest; eingesetzt wird nur die Nummer."""
    if result.renumbered:
        text = RECEIPT_RENUMBERED.format(new=_shown_number(result.number))
        return text + RECEIPT_FILE_STAYS if result.has_file and not result.moved else text
    if result.kept == KEPT_NOT_LAST:
        return RECEIPT_KEPT_NOT_LAST.format(old=_shown_number(result.old_number))
    if result.kept == KEPT_IN_USE:
        return RECEIPT_KEPT_IN_USE.format(old=_shown_number(result.old_number))
    if result.kept == KEPT_NO_COUNTER:
        return RECEIPT_KEPT_NO_COUNTER.format(old=_shown_number(result.old_number))
    return None


def handle_update_receipt(db, post_data):
    """Handle updating receipt. Ohne gültige ID: 400, nichts geschrieben – ebenso ein neues Datum, das keines ist, und eine Maske, die einen
    älteren Stand zeigt als den gespeicherten (``RECEIPT_CHANGED``). Den gespeicherten Pfad ändert das Formular nie – ein
    mitgeschicktes ``path`` wird überhört; ihn ändert nur ``Database.update_receipt``, wenn die Datei mit einer neuen Nummer umzieht.

    Weiter auf die Belegliste (``_receipts_location``), mit der Meldung, wenn es etwas zu sagen gibt (``receipt_update_message``)."""
    receipt_id = _form_id(post_data.get("id", [""])[0])
    if receipt_id is None:
        return 400, INVALID_REQUEST
    date = _form_text(post_data, "date")
    stored = db.get_receipt_by_id(receipt_id)
    if parse_iso_date(date) is None and stored is not None and date != (stored[2] or ''):
        return 400, RECEIPT_DATE_INVALID
    try:
        result = db.update_receipt(receipt_id, _form_text(post_data, "number"), date,
                                   _form_text(post_data, "filename"), _form_text(post_data, "info"), loaded_state(post_data))
    except RecordChanged:
        return 400, RECEIPT_CHANGED
    return 303, _receipts_location(receipt_update_message(result) if result.found else None, post_data)


def delete_receipt_with_file(db, receipt_id):
    """Einen Beleg löschen (``Database.delete_receipt``) und danach seine Datei (``receipt_files.remove_receipt_file``: nur in
    ``Belege/``, nur wenn kein anderer Beleg auf sie zeigt). Lehnt das Löschen ab (``DeleteRefused``), bleibt auch die Datei."""
    receipt_files.remove_receipt_file(db, db.delete_receipt(receipt_id))

def _normalize_ws(s):
    return ' '.join((s or '').split())


def _backfill_rows(stock, refs):
    """Die Bewegungen aus ``stock`` (``[(ID, Bankreferenz)]``), die ein übersprungener Umsatz mit einer der Referenzen ``refs`` meinen kann: Eine mit
    einer ANDEREN Referenz ist ein anderer Umsatz. Gibt es zu jeder Referenz ihre Bewegung, sind es genau diese, sonst auch die ohne Referenz.
    Ein Umsatz ohne Referenz (``''``: PDF, CSV) kann jede meinen."""
    if '' in refs:
        return {booking_id for booking_id, _ref in stock}
    same = {booking_id for booking_id, ref in stock if ref in refs}
    if refs <= {ref for _booking_id, ref in stock}:
        return same
    return same | {booking_id for booking_id, ref in stock if not ref}


def backfill_import_text(db, trans_date, trans_amount, account_id, new_text, refs, protected=(), tx=None):
    """Text-Backfill für als Duplikat übersprungene Import-Transaktionen.

    Der frühere VBR-Parser schnitt Verwendungszwecke ab; ein Re-Import legt
    wegen der Duplikat-Erkennung nichts neu an. Hier wird der gespeicherte
    Text aktualisiert, wenn er leer oder ein Präfix des neu geparsten,
    längeren Texts ist. Nur bei genau EINEM passenden Kandidaten (mehrere
    gleiche Beträge am selben Tag wären mehrdeutig).

    Bekannte Heuristik-Grenzen: Manuell ABWEICHEND gepflegte Texte bleiben
    unberührt, aber (a) ein manuell auf einen Präfix GEKÜRZTER Text ist von
    Parser-Abschnitt nicht unterscheidbar und wird wieder verlängert;
    (b) ein bewusst GELEERTER Text wird neu befüllt. Beides ist gewollt
    konservativ zugunsten der Reparatur abgeschnittener Import-Texte.

    ``refs``: je übersprungenem Umsatz mit diesem Text seine Bankreferenz (``''`` für einen ohne). Eine Bewegung mit einer anderen
    Referenz behält ihren Text, auch einen leeren (``_backfill_rows``) – so überschreibt ein verdächtiges Duplikat nie eine fremde. Tragen
    schon so viele Bewegungen genau diesen Text, wie es solche Umsätze gibt, sind sie gemeint, und keine weitere bekommt ihn.

    ``protected``: die IDs von Buchungen, deren Text nie überschrieben wird – was dieselbe Datei gerade angelegt hat (ihr Text stammt aus dieser Datei und ist der aktuelle) und was ein ``force`` angelegt
    hat (ein eigener Umsatz, auch wenn sein kurzer Text ein Präfix des langen Textes eines Duplikats ist). Sie zählen wie jede andere Zeile mit: Mehrere passende Zeilen sind mehrdeutig. Was ein früherer
    Beleg desselben Laufs angelegt hat, lässt sich dagegen verlängern (derselbe Umsatz, einmal kurz und einmal lang gelesen).

    ``tx``: die Transaktion des Imports, in der gelesen und geschrieben wird.

    Returns True, wenn ein Text aktualisiert wurde.
    """
    new_norm = _normalize_ws(new_text)
    if not new_norm:
        return False
    conn = tx.conn if tx else None
    possible = _backfill_rows(db.bank_stock(trans_date, trans_amount, account_id, conn), set(refs))
    candidates, complete = [], 0
    for booking_id, old_text in db.get_bookings_by_import_key(
            trans_date, trans_amount, account_id, conn=conn):
        old_norm = _normalize_ws(old_text)
        if booking_id not in possible:
            continue                      # ein anderer Umsatz
        if old_norm == new_norm:
            complete += 1
        elif not old_norm or (new_norm.startswith(old_norm)
                              and len(new_norm) > len(old_norm)):
            candidates.append(booking_id)
    if complete >= len(refs) or len(candidates) != 1 or candidates[0] in protected:
        return False
    db.update_booking_text(candidates[0], new_text, tx=tx)
    return True


INVALID_SELECTION = 'Ungültige Auswahl'
# ``force`` nennt eine Position, die in der frisch gerechneten Einordnung nicht (mehr) verdächtig ist: Der Bestand hat sich seit der Vorschau geändert (oder die Vorschau rechnete mit einem Beleg, der
# nicht zuerst importiert wurde)
STALE_PREVIEW = 'Die Vorschau ist nicht mehr aktuell – bitte verwerfen und die Datei erneut hochladen.'
SELECTION_NEEDS_MIXED_ACCOUNT = ('Für ein reines Geschäftskonto wird der Auszug vollständig importiert. '
                                 'Bitte die Vorschau verwerfen und die Datei erneut hochladen.')


def _distinct_keys(pairs):
    """``object_pairs_hook`` für ``json.loads``: Ein Schlüssel, der zweimal vorkommt, ist ein Fehler (statt dass der letzte gälte)."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('doppelter Schlüssel')
        result[key] = value
    return result


def _import_selection(values, files):
    """Das Formularfeld ``selection`` von ``/confirm_transactions`` lesen: ``{file_index: {Position, …}}`` – für jeden Beleg mit
    Eintrag die Umsätze (Positionen in ``file_transactions``), die angelegt werden sollen. Fehlt das Feld oder ist es leer, ist das
    Ergebnis ``{}`` (alle Belege werden ganz importiert).

    ``None``, wenn die Auswahl ungültig ist – nichts davon wird dann benutzt: kein JSON-Objekt, ein Schlüssel, der kein
    ``file_index`` eines Belegs dieses Imports ist (kanonische ASCII-Ganzzahl, auch nicht doppelt), ein Wert, der keine Liste ganzer
    Zahlen (kein ``bool``, keine Kommazahl) im Bereich der Umsätze des Belegs ist, doppelte Positionen oder das Feld mehrfach."""
    if len(values) > 1:
        return None
    raw = values[0] if values else ''
    if raw == '':
        return {}
    try:
        data = json.loads(raw, object_pairs_hook=_distinct_keys)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    selection = {}
    for key, positions in data.items():
        index = _form_int(key, 0, len(files) - 1)
        if index is None or str(index) != key or not isinstance(positions, list):
            return None
        count = len(file_transactions(files[index]))
        chosen = set()
        for position in positions:
            if type(position) is not int or not 0 <= position < count or position in chosen:
                return None
            chosen.add(position)
        selection[index] = chosen
    return selection


def _import_force(values, files):
    """Das Formularfeld ``force`` von ``/confirm_transactions`` lesen: ``{file_index: {Position, …}}`` – für jeden Beleg die Umsätze, die trotz Duplikatverdacht angelegt werden
    sollen. Form und Strenge sind die von ``selection`` (``_import_selection``: ``None`` bei jedem Formfehler); ein Eintrag mit leerer Liste zählt nicht."""
    forced = _import_selection(values, files)
    return None if forced is None else {index: positions for index, positions in forced.items() if positions}


def _force_refusal(db, files, accounts, target_indices, force):
    """Der Klartext, mit dem ``force`` abgelehnt wird, oder ``None``, wenn es nur nennt, was die Vorschau verdächtig nannte (``ref_differs``). Die Einordnung wird frisch gerechnet – für die Belege dieses
    Laufs in ihrer Reihenfolge, genau wie die Vorschau (``UploadClassifier``, ohne erzwungene Zeilen), bevor etwas geschrieben wird. ``INVALID_SELECTION``: ``force`` nennt einen Beleg, den dieser Lauf nicht
    anlegt (außerhalb der Auswahl, ohne Konto, schon importiert). ``STALE_PREVIEW``: eine Position eines Belegs dieses Laufs ist nicht (mehr) verdächtig. Der Import prüft jede Position beim Schreiben noch
    einmal gegen den Bestand, den er dann liest."""
    classifier = UploadClassifier(db)
    unchecked = set(force)
    stale = False
    for i in target_indices:
        if i < 0 or i >= len(files) or files[i].get('imported'):
            continue
        account_id, _name = match_account(accounts, files[i].get('iban'))
        if account_id is None:
            continue
        _rows, verdicts = classifier.classify(file_transactions(files[i]), account_id)
        stale = stale or any(not verdicts.get(position, (None, False))[1] for position in force.get(i, ()))
        unchecked.discard(i)
    if unchecked:
        return INVALID_SELECTION
    return STALE_PREVIEW if stale else None


IMPORT_NOT_FOUND = 'Diese Vorschau gibt es nicht mehr – sie ist schon importiert oder verworfen.'
# Eine Vorschau wird immer nur von EINER Anfrage gelesen, importiert und zurückgeschrieben: Eine zweite Bestätigung (zweites Fenster) wartet und findet den Stand danach vor
_IMPORT_LOCK = threading.Lock()


def handle_confirm_import(db: Database, post_data):
    """Kontoauszug-Import bestätigen – einzelner Beleg oder alle.

    Erwartet ``import_id`` und optional ``file_index`` (genau ein Beleg);
    ohne ``file_index`` werden alle noch nicht importierten Belege übernommen.
    Das Konto wird pro Beleg über dessen IBAN aufgelöst, damit Auszüge
    verschiedener Konten korrekt zugeordnet werden.

    Optional ``selection`` (JSON-Objekt ``{"<file_index>": [<index>, …]}``, seit 2.5.0): Für einen Beleg MIT Eintrag werden
    nur die genannten Umsätze angelegt (``index`` = Position in ``file_transactions``, wie die Vorschau sie nennt), ein Beleg
    OHNE Eintrag wird ganz importiert. Die Auswahl gilt nur für ein gemischt genutztes Bankkonto
    (``Database.account_allows_selection``); sie wird vor dem ersten Schreiben geprüft – ungültig oder für ein reines Geschäftskonto
    (oder einen Beleg ohne Konto) ist das 400, und nichts ist importiert. Jeder Umsatz wird wie bisher eingeordnet (die
    Duplikat-Zählung rückt für jede Zeile vor, gewählt oder nicht): Duplikat → ``skipped``, ohne Datum oder Betrag →
    ``skipped_invalid``, nicht gewählt → ``skipped_unselected``, sonst angelegt. Der Beleg gilt danach als importiert.

    Optional ``force`` (JSON-Objekt wie ``selection``, genauso streng geprüft): Ein Umsatz, der nur nach der Zählung ein Duplikat ist, aber eine eigene Bankreferenz trägt, die keine Bestandszeile belegt
    (verdächtig, ``ref_differs`` der Vorschau; ``classify_duplicates``), wird auf Wunsch doch angelegt – als ``inserted``, zusätzlich als ``forced`` gezählt (der Schlüssel steht nur im Ergebnis, wenn
    etwas erzwungen wurde). Jede Position muss in der frisch gerechneten Einordnung verdächtig sein (``_force_refusal``): sonst 400, vor dem ersten Schreiben, für alle Belege – ``Ungültige Auswahl`` bei einem
    Formfehler oder einem Beleg, den dieser Lauf nicht anlegt, ``STALE_PREVIEW`` bei einer Position, die nicht (mehr) verdächtig ist. ``force`` gilt auch für ein reines Geschäftskonto und ist von ``selection``
    unabhängig. Die Zahl der Duplikate bleibt die der Zählung (``classify_duplicates``): eine angelegte Zeile zählt für die späteren Belege des Laufs als Bestand, eine erzwungene aber nicht für die Zahl –
    nur für den Treffer mit gleicher Referenz. Den Text einer Zeile, die dieser Beleg angelegt hat oder die ein ``force`` angelegt hat, überschreibt der Text-Backfill nie.

    Je Beleg nennt ``results`` ``inserted``, ``skipped`` (Duplikate) und davon
    ``skipped_upload`` (schon durch einen anderen Beleg desselben Laufs da) sowie
    ``skipped_invalid`` (Umsätze ohne Datum oder Betrag: nicht importiert, keine
    Duplikate und nicht in ``skipped``) und ``skipped_unselected`` (nicht gewählt). ``skipped_upload`` ist beim Einzelimport
    immer 0: jeder Aufruf liest den Bestand neu.

    **Je Beleg EINE Transaktion** (``BEGIN IMMEDIATE``): Einordnen, Anlegen und Nachtragen der Texte sehen denselben Stand. Wird derselbe Auszug zugleich ein zweites Mal
    bestätigt, wartet der zweite und findet lauter Duplikate; scheitert ein Umsatz, entsteht keiner des Belegs. Zwei Bestätigungen derselben Vorschau laufen
    nacheinander (``_IMPORT_LOCK``).

    Im Demo-Modus gilt vor allem anderen 403 (``STATEMENTS_DEMO_REFUSED``): Ein Import aus der Zeit vor der Sperre des Uploads, der
    noch in ``pending_imports/`` liegt, lässt sich dort nicht mehr bestätigen – gelöscht wird nichts.

    Returns (status_code, json_string).
    """
    if demo.is_active():
        return 403, json.dumps({'ok': False, 'error': STATEMENTS_DEMO_REFUSED})
    import_id = post_data.get("import_id", [""])[0]
    if not import_id:
        return 400, json.dumps({'ok': False, 'error': 'Fehlende import_id'})
    with _IMPORT_LOCK:
        # Die Kennung ist genau der Dateiname der Vorschau (32 Hex-Zeichen): ein Teil davon, ein Zusatz oder ein Pfad findet nichts – wie jede unbekannte
        import_file = pending_import_path(userctx.user_data_dir(), import_id)
        if import_file is None:
            return 404, json.dumps({'ok': False, 'error': IMPORT_NOT_FOUND})
        return _confirm_import(db, import_file, post_data)


def _confirm_import(db, import_file, post_data):
    """Die Vorschau ``import_file`` importieren (``handle_confirm_import``, unter ``_IMPORT_LOCK``)."""
    file_index_raw = post_data.get("file_index", [""])[0]
    try:
        with open(import_file, 'r', encoding='utf-8') as f:
            import_data = json.load(f)

        files = import_data.get('files', [])

        # Die Auswahl wird geprüft, bevor irgendetwas geschrieben (oder die Datei des Imports entfernt) wird
        selection = _import_selection(post_data.get('selection', []), files)
        if selection is None:
            return 400, json.dumps({'ok': False, 'error': INVALID_SELECTION})
        accounts = db.fetch_accounts()
        for index in selection:
            selected_account, _name = match_account(accounts, files[index].get('iban'))
            if selected_account is None or not db.account_allows_selection(selected_account):
                return 400, json.dumps({'ok': False, 'error': SELECTION_NEEDS_MIXED_ACCOUNT})
        force = _import_force(post_data.get('force', []), files)
        if force is None:
            return 400, json.dumps({'ok': False, 'error': INVALID_SELECTION})

        if not files:
            os.remove(import_file)
            return 200, json.dumps({'ok': True, 'results': [], 'all_done': True})

        # Zu importierende Belege bestimmen
        if file_index_raw != "":
            try:
                target_indices = [int(file_index_raw)]
            except ValueError:
                return 400, json.dumps({'ok': False, 'error': 'Ungültiger file_index'})
        else:
            target_indices = [i for i, fl in enumerate(files) if not fl.get('imported')]

        refusal = _force_refusal(db, files, accounts, target_indices, force) if force else None
        if refusal:
            return 400, json.dumps({'ok': False, 'error': refusal})

        results = []
        any_inserted = False

        # Zählbasierte Duplikat-Erkennung, JE DATEI (``classify_duplicates``): Der Bestand je
        # Schlüssel (Datum/Betrag/Konto) wird vor dem ersten Schreiben der Datei gelesen und
        # enthält damit auch, was frühere Dateien dieses Laufs angelegt haben;
        # übersprungen werden nur so viele Umsätze, wie der Bestand bereits hat.
        # So bleiben mehrfach identische Umsätze innerhalb EINER Datei erhalten,
        # über mehrere Dateien gilt aber das Maximum statt der Summe (Überlappung
        # oder dieselbe Datei zweimal verdoppelt nichts) – „Alle importieren“
        # verhält sich wie die Einzelimporte nacheinander.
        # inserted_ids hält die Buchungen dieses Laufs: ein Duplikat, das auf eine von ihnen
        # zurückgeht, stammt aus einer anderen Datei dieses Uploads (Quelle „upload“). forced_ids sind
        # die davon, die ``force`` angelegt hat: Sie zählen für spätere Belege nicht zur Zahl der
        # Duplikate, treffen aber bei gleicher Bankreferenz.
        inserted_ids = set()
        forced_ids = set()

        for i in target_indices:
            if i < 0 or i >= len(files):
                continue
            fl = files[i]
            if fl.get('imported'):
                results.append({'file_index': i, 'filename': fl.get('filename'),
                                'inserted': 0, 'skipped': 0,
                                'account_found': True, 'error': 'bereits importiert'})
                continue

            account_id, _name = match_account(accounts, fl.get('iban'))
            if account_id is None:
                results.append({'file_index': i, 'filename': fl.get('filename'),
                                'inserted': 0, 'skipped': 0, 'account_found': False,
                                'error': f"Kein Konto für IBAN {fl.get('iban')}"})
                continue

            bank_code = fl.get('bank_code') or 'unknown'
            inserted = 0
            skipped = 0
            skipped_upload = 0    # davon: schon durch eine andere Datei dieses Laufs da
            skipped_invalid = 0   # ohne Datum oder Betrag: nicht importierbar, kein Duplikat
            skipped_unselected = 0  # nicht gewählt (nur bei einem Beleg mit Eintrag in ``selection``)
            forced = 0            # davon angelegt: trotz Duplikatverdacht (``force``)
            created_here = set()  # die Buchungen, die dieser Beleg angelegt hat
            chosen = selection.get(i)   # None = der Beleg wird ganz importiert
            wanted = force.get(i, ())   # Positionen, die der Nutzer trotz Verdacht angelegt haben will
            text_updated = 0
            # Backfill-Kandidaten je Duplikatschlüssel sammeln und erst NACH
            # der Transaktionsschleife anwenden: enthält die Datei mehrere
            # Duplikate desselben Schlüssels mit VERSCHIEDENEN Texten, ist die
            # Zuordnung mehrdeutig → kein Backfill (sonst könnte dieselbe
            # Buchung mehrfach bzw. mit dem falschen Text aktualisiert werden).
            backfill_texts = {}   # dup_key -> {normalisierte Texte}
            backfill_refs = {}    # dup_key -> [Bankreferenz je Umsatz]
            backfill_raw = {}     # dup_key -> (date, amount, account_id, text)
            transactions = file_transactions(fl)
            amounts = {}
            rows = duplicate_rows(transactions, account_id, amounts)
            dup_keys = {index: (key, ref) for index, key, ref in rows}
            with db.transaction() as tx:
                tx.conn.execute('BEGIN IMMEDIATE')
                verdicts = classify_duplicates(rows, bank_stock_for(db, amounts, inserted_ids, forced_ids, conn=tx.conn))
                for position, trans in enumerate(transactions):
                    recipient = trans.get('recipient', '') or ''
                    text = trans.get('reference', '') or ''
                    foreign_iban = trans.get('foreign_iban', '') or ''
                    trans_date = trans.get('date')
                    trans_amount = trans.get('amount')

                    if not trans_date or trans_amount is None:
                        skipped_invalid += 1
                        continue
                    dup_source, suspect = verdicts[position]
                    if dup_source is not None and not (suspect and position in wanted):
                        # Duplikat: nicht neu anlegen; Text für den späteren
                        # Backfill vormerken (todo Buchungstext)
                        dup_key, bank_ref = dup_keys[position]
                        backfill_texts.setdefault(dup_key, set()).add(_normalize_ws(text))
                        backfill_refs.setdefault(dup_key, []).append(bank_ref)
                        backfill_raw[dup_key] = (trans_date, trans_amount,
                                                 account_id, text)
                        skipped += 1
                        if dup_source == 'upload':
                            skipped_upload += 1
                        continue
                    if dup_source is None and chosen is not None and position not in chosen:
                        skipped_unselected += 1
                        continue

                    booking_id = db.insert_booking(
                        date_booking=trans_date,
                        amount=trans_amount,
                        account_id=account_id,
                        foreign_bank_account=foreign_iban,
                        recipient_client=recipient,
                        text=text,
                        document_number=None,
                        booking_type='bank',
                        log_description=f"{bank_code} bank statement import",
                        bank_details={name: trans.get(name) for name in DETAIL_FIELDS},
                        tx=tx,
                    )
                    inserted_ids.add(booking_id)
                    created_here.add(booking_id)
                    inserted += 1
                    if dup_source is not None:
                        forced += 1
                        forced_ids.add(booking_id)
                    any_inserted = True

                # Text-Backfill: nur für Schlüssel mit genau EINEM eindeutigen
                # Text; pro Schlüssel höchstens ein Update pro Lauf.
                for dup_key, texts in backfill_texts.items():
                    if len(texts) != 1:
                        continue
                    b_date, b_amount, b_account, b_text = backfill_raw[dup_key]
                    if backfill_import_text(db, b_date, b_amount, b_account, b_text, backfill_refs[dup_key], protected=created_here | forced_ids, tx=tx):
                        text_updated += 1

            fl['imported'] = True
            result = {'file_index': i, 'filename': fl.get('filename'),
                      'inserted': inserted, 'skipped': skipped,
                      'skipped_upload': skipped_upload,
                      'skipped_invalid': skipped_invalid,
                      'skipped_unselected': skipped_unselected,
                      'text_updated': text_updated,
                      'account_found': True, 'error': None}
            if forced:
                result['forced'] = forced
            results.append(result)

        # Auto-Linking nur wenn etwas neu angelegt wurde
        linked = repaired = resolved = 0
        if any_inserted:
            link_result = db.link_bank_to_entries()
            linked = link_result.get('linked', 0)
            repaired = link_result.get('repaired', 0)
            resolved = link_result.get('resolved', 0)

        all_done = all(fl.get('imported') for fl in files)
        if all_done:
            os.remove(import_file)
        else:
            rewrite_pending_import(import_file, import_data)

        return 200, json.dumps({
            'ok': True,
            'results': results,
            'linked': linked, 'repaired': repaired, 'resolved': resolved,
            'all_done': all_done,
        })

    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, json.dumps({'ok': False, 'error': 'Der Import ist fehlgeschlagen. Einzelheiten stehen im Server-Log.'})


def handle_import_discard(db: Database, post_body: bytes):
    """Eine Import-Vorschau verwerfen (``POST /import/discard``, JSON ``{"importId": "<32 Hex-Zeichen>"}``): Die Datei in ``pending_imports/`` wird
    entfernt – genau die mit dieser Kennung (``pending_import_path``). Das Verwerfen ist idempotent: Gibt es die Datei nicht (mehr), ist die Antwort
    trotzdem 200. Eine Kennung in anderer Form oder kein JSON-Objekt ist ``InvalidRequest`` (400). Im Demo-Modus gilt vor allem anderen 403
    (``STATEMENTS_DEMO_REFUSED``), wie beim Bestätigen.

    Returns tuple: (status_code, json_body)"""
    if demo.is_active():
        return 403, json.dumps({'success': False, 'error': STATEMENTS_DEMO_REFUSED})
    import_id = _json_request(post_body).get('importId')
    if not isinstance(import_id, str) or PENDING_ID.fullmatch(import_id) is None:
        raise InvalidRequest('importId ist keine gültige Kennung')
    with _IMPORT_LOCK:                              # nicht unter einem Import wegziehen, der gerade läuft
        path = pending_import_path(userctx.user_data_dir(), import_id)
        if path is not None:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
    return 200, json.dumps({'success': True})


def handle_wiso_upload_result(db: Database, post_body: bytes):
    """Nach einem abgebrochenen Upload fragt die Seite, ob der Server ihn abgelehnt hat (``POST /wiso/fdb-upload-result``, JSON
    ``{"attempt": "<32 Hex-Zeichen>"}``): Lehnt er ab, während der Browser noch sendet, kommt seine Antwort dort nicht an. Die Frage gilt für
    alle Uploads – die WISO-Datenbank (Kennung in der Adresse), Belege, Kontoauszüge und Logos (Kennung im Kopf ``X-Upload-Attempt``).
    Antwort 200 mit ``reason`` – dem festen Satz der Ablehnung (``wiso_upload.failure``) oder ``''``, wenn der Server zu diesem Versuch des
    angemeldeten Benutzers nichts gemerkt hat. Liest nur; eine Kennung in anderer Form oder kein JSON-Objekt ist ``InvalidRequest`` (400).

    Returns tuple: (status_code, json_body)"""
    attempt = _json_request(post_body).get('attempt')
    if not wiso_upload.valid_token(attempt):
        raise InvalidRequest('attempt ist keine gültige Kennung')
    return 200, json.dumps({'success': True, 'reason': wiso_upload.failure(attempt)})


SUGGEST_RECIPIENT_MAX = 2000
SUGGEST_RECIPIENT_TOO_LONG = f'Der Empfänger ist zu lang (höchstens {SUGGEST_RECIPIENT_MAX} Zeichen).'
SUGGEST_ONLY_INVOICES = 'Von diesem Empfänger gibt es nur Buchungen zu Rechnungen – eine Zahlung bitte der Rechnung zuordnen.'


def handle_transaction_suggest(db: Database, qs: dict):
    """Kontierungs-Vorschlag für eine offene Buchung (todo #1).

    Liefert SKR-Konto und Steuersatz der zuletzt gleich kontierten Buchung
    desselben Empfängers sowie die nächste freie Beleg-Nr. – als JSON, damit
    die Maske die Felder füllt, ohne zu speichern. Verbraucht wird die Nummer
    erst beim Speichern (siehe consume_number; gibt es den Kreis des Jahres
    noch nicht, ist ``range_id`` ``new:<JJJJ>`` – NEW_RANGE mit dem Jahr – und
    das Speichern legt ihn für dieses Jahr an: consume_receipt_number).

    War die Vorlage ein Split, kommen alle Teilbuchungen mit; die Maske fragt
    dann nach, ob sie übernommen werden sollen – ebenso, wenn der Name der Vorlage
    nur ähnlich ist (``similar``). Gibt es zum Empfänger nur Buchungen
    zu Rechnungen, nennt die Antwort das statt eines Vorschlags (``SUGGEST_ONLY_INVOICES``).

    Das Jahr der Beleg-Nr. ist das des Buchungsdatums in der Maske (``date``, ``JJJJ-MM-TT``),
    sonst das der gespeicherten Buchung, sonst das laufende.

    Der Empfänger aus der Adresse darf höchstens ``SUGGEST_RECIPIENT_MAX`` Zeichen lang
    sein (ohne Leerraum am Rand), sonst 400 mit ``{"ok": false, "message": …}`` – so liest die Maske
    ihre Antwort. Die ID kommt von ``app._id_param`` (``-1``: fehlt oder ungültig).
    """
    try:
        booking_id = int(qs.get('id', ['0'])[0] or 0)
    except (TypeError, ValueError):
        booking_id = 0
    recipient = (qs.get('recipient', [''])[0] or '').strip()
    if len(recipient) > SUGGEST_RECIPIENT_MAX:
        return 400, json.dumps({'ok': False, 'message': SUGGEST_RECIPIENT_TOO_LONG})
    booking = db.get_booking_by_id(booking_id) if booking_id else None
    if not recipient and booking:
        recipient = booking[6] or ''

    booking_date = parse_iso_date(qs.get('date', [''])[0]) or (booking[1] if booking else None)
    year = int(booking_date[:4]) if booking_date else datetime.datetime.now().year
    docnr, range_id = db.peek_next_number('receipt_company', year)

    hit = db.find_history_suggestion(recipient, exclude_booking_id=booking_id)
    if hit and hit['invoices']:
        return 200, json.dumps({'ok': False, 'message': SUGGEST_ONLY_INVOICES})
    if not hit and not docnr:
        return 200, json.dumps({
            'ok': False,
            'message': 'Keine passende Buchung in der Historie und kein '
                       'Nummernkreis "Belegnummern Firma" hinterlegt.'})

    payload = {'ok': True, 'document_nr': docnr, 'range_id': range_id,
               'recipient': recipient}
    if hit:
        payload.update({
            'source_id': hit['source_id'], 'source_date': hit['date'],
            'source_recipient': hit['recipient'], 'is_split': hit['is_split'], 'similar': hit['similar'],
            'rows': [{
                'coa_id': r['coa_id'],
                'counter_coa_id': r['counter_coa_id'] or '',
                'nobank': r['nobank'],
                'amount': f"{r['amount']:.2f}",
                'tax_rate': (f"{round(float(r['tax_rate']) * 100, 2):g}"
                             if r['tax_rate'] else ''),
                'tax_amount': (f"{r['tax_amount']:.2f}"
                               if r['tax_amount'] is not None else ''),
                'text': split_line_text(r['text']),
            } for r in hit['rows']],
        })
    else:
        payload['message'] = 'Keine ähnliche Buchung gefunden.'
        payload['rows'] = []
    return 200, json.dumps(payload)


def _bank_counter_coa(db, account_id):
    """SKR-Konto (COA-ID) eines Bankkontos = liquide Gegenseite der Buchungssätze."""
    if not account_id:
        return None
    acct_row = db.get_account_by_id(account_id)
    if acct_row and acct_row[7]:  # SKRAccount at index 7
        return db.get_coa_id_by_account_number(acct_row[7])
    return None


class _Refused(ValueError):
    """Eine Eingabe, die die Maske nicht schreibt; der Text geht als Klartext an den Nutzer (400)."""


def _refuse_same_account(db, coa_id, counter_coa_id, where=''):
    """Kein Schreibweg der Masken schreibt einen Satz mit demselben Konto auf beiden Seiten – er
    buchte nichts und würde in jeder Auswertung als Spiegel oder Zahlung falsch gelesen."""
    if coa_id is not None and coa_id == counter_coa_id:
        number = db.get_coa_id_to_number_map().get(coa_id, coa_id)
        raise _Refused(f'{where}Konto und Gegenkonto wären dasselbe Konto ({number}) – '
                       'so ein Satz bucht nichts. Bitte ein anderes Konto wählen.')


# So viele Zeilen nimmt der Buchungssatz-Editor in einer Anfrage an. Geplant und geschrieben wird unter der Schreibsperre der
# Datenbank (``Database.save_bank_with_rows``) – eine Anfrage mit Zehntausenden Zeilen hielte sie fest.
MAX_SPLIT_ROWS = 500
# Der Editor nennt mit ``split_loaded`` die Sätze, die er beim Öffnen gezeigt hat (``_loaded_split_ids``): Steht beim Speichern ein anderer unter der
# Bewegung – zugeordnet in einem zweiten Fenster, angehängt vom Import oder vom Abgleich –, lehnt das Speichern ab, statt ihn als „entfernt“ zu löschen.
SPLIT_ROWS_CHANGED = ('Die Buchungssätze dieser Bankbewegung wurden inzwischen geändert (zum Beispiel in einem zweiten Fenster). '
                      'Bitte die Buchung neu öffnen – nichts wurde gespeichert.')
_LOADED_IDS_MAX = 5000
_LOADED_CHARS_MAX = 100_000


def _form_id(text):
    """Eine ID aus einem Formularfeld: eine positive ganze Zahl aus ASCII-Ziffern, die in 64 Bit passt – alles andere (leer,
    Text, 0, negativ, zu groß, Ziffern anderer Schriften) ist ``None``."""
    text = (text or '').strip()
    if not (text.isascii() and text.isdigit()) or len(text) > 19:
        return None
    number = int(text)
    return number if 1 <= number <= 2 ** 63 - 1 else None


def _optional_form_ids(*texts):
    """Optionale IDs aus Formularfeldern, je Feld: ``None`` (leer) oder die ID (``_form_id``). Ist ein Feld ausgefüllt, aber keine
    gültige ID, ist das Ergebnis insgesamt ``None`` statt eines Tupels – der Handler antwortet dann mit 400 und schreibt nichts."""
    ids = []
    for text in texts:
        if not (text or '').strip():
            ids.append(None)
            continue
        number = _form_id(text)
        if number is None:
            return None
        ids.append(number)
    return tuple(ids)


def _form_int(text, minimum, maximum, default=None):
    """Eine ganze Zahl aus einem Formularfeld zwischen ``minimum`` und ``maximum`` (einschließlich): nur ASCII-Ziffern, ein
    führendes ``-`` nur, wenn ``minimum`` unter 0 liegt. Ein leeres Feld ergibt ``default`` (der bisherige Vorgabewert des Feldes,
    sonst ``None``). Alles andere – Text, ``nan``, ``1e9``, eine Dezimalzahl, Ziffern anderer Schriften, eine Zahl außerhalb des
    Bereichs – ist ``None``: Der Handler zeigt dann die Meldung seiner Seite und schreibt nichts.

    Die Bereiche der Felder: Jahr 1900–2999 (``_YEAR_RANGE``), Prozent 0–100, Nutzungsdauer 1–100 Jahre (``_USEFUL_LIFE_RANGE``),
    Zählerstand eines Nummernkreises 0–999 999 999 (``_COUNTER_MAX``), SKR-Konto eines Bankkontos 1–99 999."""
    text = str(text or '').strip()
    if not text:
        return default
    digits = text[1:] if text[0] == '-' and minimum < 0 else text
    # die Länge zuerst: Eine Ziffernfolge von tausenden Stellen soll nicht erst in eine Zahl umgerechnet werden
    if not (digits.isascii() and digits.isdigit()) or len(digits) > 19:
        return None
    number = int(text)
    return number if minimum <= number <= maximum else None


INVALID_REQUEST = 'Ungültige Anfrage.'
#: Das Feld „Bankkonto“ der Buchungsmaske: der Wert der Wahl „ohne Bankkonto“ und die Ablehnung einer Konto-ID, die es nicht gibt
NO_ACCOUNT = 'none'
ACCOUNT_UNKNOWN = 'Dieses Bankkonto gibt es nicht (mehr). Bitte die Seite neu laden.'
RELOAD_PAGE = 'Bitte die Seite neu laden.'
NOTHING_SAVED = 'Es ist nichts gespeichert.'
BOOKING_DATE_INVALID = 'Bitte ein gültiges Buchungsdatum angeben.'
TAX_DATE_INVALID = 'Bitte ein gültiges Steuerdatum angeben oder das Feld leer lassen.'
_YEAR_RANGE = (1900, 2999)
_USEFUL_LIFE_RANGE = (1, 100)
_COUNTER_MAX = MAX_RUNNING
YEAR_ERROR = 'Bitte ein gültiges Jahr angeben.'
USEFUL_LIFE_ERROR = 'Bitte eine Nutzungsdauer von 1 bis 100 Jahren angeben.'
AMOUNT_ERROR = 'Bitte einen gültigen Betrag angeben.'
ASSET_NAME_ERROR = 'Bitte eine Bezeichnung angeben.'
PURCHASE_DATE_ERROR = 'Anschaffungsdatum fehlt oder ist ungültig (JJJJ-MM-TT).'
COUNTER_ERROR = 'Bitte einen gültigen Zählerstand angeben.'
NUMBER_RANGE_GONE = 'Diesen Nummernkreis gibt es nicht mehr. Es ist nichts gespeichert.'
PERCENT_ERROR = 'Bitte einen Privatanteil von 0 bis 100 Prozent angeben.'
SKR_ACCOUNT_ERROR = 'Bitte eine gültige SKR-Kontonummer angeben.'
#: Die Nummern im Kontenrahmen (SKR04), die ein Bankkonto bzw. die Kasse führen darf, ``(von, bis)`` einschließlich. Das Formular Stammdaten →
#: Bankkonten bietet nur Konten daraus an (``pages_masterdata``), ``_skr_account_refusal`` lehnt beim Speichern alles andere ab. Die
#: Datenbankschicht prüft nichts: Importe, Demodaten und der Bestand tragen auch andere Nummern (1460, 1200 …).
BANK_SKR_RANGE = (1700, 1899)
CASH_SKR_RANGE = (1600, 1699)
SKR_NOT_IN_CHART = ('Das Konto {n} steht nicht im Kontenrahmen – bitte eines aus der Liste wählen oder es zuerst unter '
                    'Stammdaten → Kontenrahmen anlegen.')
SKR_OUT_OF_RANGE = (f'Für ein Bankkonto bitte ein Konto von {BANK_SKR_RANGE[0]} bis {BANK_SKR_RANGE[1]} wählen '
                    f'(für die Kasse {CASH_SKR_RANGE[0]} bis {CASH_SKR_RANGE[1]}).')
SKR_IN_USE = 'Das Konto {n} ist schon einem anderen Bank- oder Kassenkonto zugeordnet.'
#: Die Bezeichnung eines Zahlungskontos ist Pflicht und eindeutig (``Accounts.Name`` ist ``UNIQUE``): die festen Sätze von
#: ``_account_name_refusal`` (Stammdaten → Bankkonten); den zweiten nennt auch die Ersteinrichtung. ``NAME_MISSING``: Kontakt und Konto des Kontenrahmens
ACCOUNT_NAME_MISSING = 'Bitte eine Bezeichnung angeben.'
ACCOUNT_NAME_IN_USE = 'Ein anderes Konto heißt schon so.'
NAME_MISSING = 'Bitte einen Namen angeben.'
#: Die IBAN eines Zahlungskontos (``_iban_refusal``): Sie steht auf den Rechnungen, und der Import findet das Konto daran
IBAN_INVALID = 'Diese IBAN stimmt nicht – bitte Zeichen für Zeichen prüfen.'
IBAN_IN_USE = 'Ein anderes Konto trägt diese IBAN schon.'


def _split_money_text(value):
    """Ein Betrag, wie der Buchungssatz-Editor ihn zeigt: zwei Stellen – und alle vier, wenn der gespeicherte Wert Bruchteile eines
    Cents trägt. Die Zeile zeigt damit immer, was gespeichert ist: Passt ein Satz deshalb nicht zur Bankbewegung, sieht man es."""
    minor = to_minor(value)
    text = f"{from_minor(minor):.4f}"
    return text if minor % 100 else text[:-2]


def split_amount_text(amount):
    """Betrag eines Satzes, wie der Buchungssatz-Editor ihn zeigt (``_split_money_text``). Die EINE Stelle für die Seite (Zeile und
    Auswahl „vorhandene Buchung zuordnen“) und für ``_plan_split_rows``: Kommt genau dieser Text zurück, hat der Nutzer den Wert nicht geändert."""
    return _split_money_text(amount)


def split_line_text(text):
    """Ein Text in EINER Zeile, wie ihn die einzeiligen Felder der Maske zeigen (Text und Beleg-Nr. einer Zeile des Editors, Empfänger): Sie nehmen keinen Umbruch an, der
    Browser klebte die Wörter sonst aneinander (siehe ``split_amount_text``)."""
    lines = re.split(r'[\r\n]+', str(text or ''))
    return lines[0] if len(lines) == 1 else ' '.join(line.strip() for line in lines if line.strip())


def split_rate_text(rate):
    """Steuersatz, wie der Editor ihn zeigt (Spalte „St.%“) und die Einzelmaske: ``0.19`` → ``'19'``, keiner → ``''`` (siehe ``split_amount_text``)."""
    return f"{round(float(rate) * 100, 2):g}" if rate else ''


def split_tax_text(tax):
    """Steuerbetrag, wie der Editor ihn zeigt (Spalte „St.-Betrag“, ``_split_money_text``), keiner → ``''`` (siehe ``split_amount_text``)."""
    return '' if tax is None else _split_money_text(tax)


def split_step(text):
    """Die Schrittweite des Zahlenfelds zu einem gezeigten Betrag: Cent – oder Zehntausendstel, wenn der Text mehr als zwei Stellen
    trägt (mit Cent-Schritten nähme das Feld danach keinen Wert in ganzen Cent mehr an – der Nutzer könnte ihn nicht korrigieren)."""
    return '0.0001' if len(text.rpartition('.')[2]) > 2 and '.' in text else '0.01'


def _row_number(text, row, label):
    """Eine Zahl aus einer Zeile des Buchungssatz-Editors (``_finite_number``; leer: ``None``) – ist das Feld ausgefüllt, aber keine
    endliche Zahl, lehnt ``_Refused`` mit der Nummer der Zeile ab."""
    number = _finite_number(text, None)
    if number is None and (text or '').strip():
        raise _Refused(f'Zeile {row}: {label} ist keine gültige Zahl.')
    return number


#: Eine Zeile des Buchungssatz-Editors ohne Betrag: nie mit 0,00 gespeichert und nie weggelassen
SPLIT_AMOUNT_MISSING = 'Zeile {row}: Der Betrag fehlt – bitte eintragen oder die Zeile mit ✕ entfernen.'

#: Ablehnung eines Steuerbetrags, der nicht im Betrag enthalten sein kann (``_tax_fits``) – sonst zöge die EÜR eine Steuer ab, die es nicht gibt
TAX_AMOUNT_REFUSED = 'Der Steuerbetrag braucht dasselbe Vorzeichen wie der Betrag und darf nicht größer sein.'


DEPRECIATION_COUNTER_KEPT = 'Diese Buchung gehört zum AfA-Plan einer Anlage: Ihr Gegenkonto lässt sich hier nicht ändern.'
ASSET_GONE = 'Diese Anlage gibt es nicht (mehr).'


def _gone(db, *, asset=None, contact=None, supplier=None, coa=None, counter_coa=None, category=None, document=None, account=None, article=None):
    """Der Satz zum ersten bearbeiteten oder gewählten Datensatz, den es nicht (mehr) gibt – gelöscht in einem anderen Fenster, während die Maske offen war –, sonst
    ``None``. Geprüft wird vor dem Schreiben: Sonst lehnte erst die Datenbank ab (Fremdschlüssel) und der Nutzer sähe einen Fehler ohne Grund, oder die Änderung
    träfe keine Zeile und die Eingabe wäre still verloren."""
    if asset is not None and db.get_asset_by_id(asset) is None:
        return ASSET_GONE
    if contact is not None and db.get_contact_by_id(contact) is None:
        return 'Diesen Kontakt gibt es nicht (mehr).'
    if supplier is not None and db.get_contact_by_id(supplier) is None:
        return 'Diesen Lieferanten gibt es nicht (mehr).'
    if coa is not None and coa not in db.get_coa_id_to_number_map():
        return 'Dieses Konto gibt es nicht (mehr).'
    if counter_coa is not None and counter_coa not in db.get_coa_id_to_number_map():
        return 'Dieses Gegenkonto gibt es nicht (mehr).'
    if category is not None and db.get_asset_category_by_id(category) is None:
        return 'Diese Kategorie gibt es nicht (mehr).'
    if document is not None and db.get_receipt_by_id(document) is None:
        return 'Diesen Beleg gibt es nicht (mehr).'
    if account is not None and db.get_account_by_id(account) is None:
        return 'Dieses Konto gibt es nicht (mehr).'
    if article is not None and db.get_article_by_id(article) is None:
        return 'Diesen Artikel gibt es nicht (mehr).'
    return None


def _without_margin(sent, stored=None):
    """Ein Feld der Maske ohne Leerraum am Rand – außer es kommt genau so zurück, wie die Maske es zeigt (``split_line_text``): Unverändert gespeichert ändert sich nichts."""
    return (stored or '') if sent in (stored or '', split_line_text(stored)) else sent.strip()


def _line_ends(text):
    """Umbrüche als ``\\n``, wie die Importe sie speichern: Ein mehrzeiliges Feld schickt der Browser mit CR LF."""
    return (text or '').replace('\r\n', '\n').replace('\r', '\n')


def _tax_fits(amount, tax_amount):
    """Kann ``tax_amount`` die im Bruttobetrag ``amount`` enthaltene Steuer sein? Ohne Steuer immer, sonst nur mit demselben Vorzeichen und höchstens so hoch
    wie der Betrag – gleich hoch ist ein Satz, der nur eine Steuer bucht. Ob sie zum Steuersatz passt, prüft das nicht: Ein gemischter Beleg trägt einen
    von Hand eingetragenen Betrag."""
    return not tax_amount or ((tax_amount > 0) == (amount > 0) and abs(tax_amount) <= abs(amount))


ENTRY_IN_ROW_CHANGED = 'Diese Buchung wurde inzwischen geändert.'


def _split_row_bookings(db, bank_id, own_ids, lines, account_id=None):
    """Die Buchung hinter jeder Zeile des Editors, die eine ``split_id`` mitbringt – geprüft, bevor irgendetwas geschrieben wird.

    Die ID kommt aus dem Formular, also vom Browser: Sie beweist nicht, dass der Nutzer die Buchung im Zuordnen-Widget gesehen hat.
    ``lines``: ``[(Zeilennummer, Text der split_id, Text des split_state)]`` der Zeilen, die gespeichert werden; ``own_ids``: die Sätze, die schon unter
    der Bankbewegung hängen – sie dürfen in einer Zeile stehen. Jede andere ID wird der Bankbewegung zugeordnet
    (``ParentBooking_ID``) und muss deshalb ein Buchungssatz sein, den der Editor zuordnen darf (``Database.adoptable_entry_ids``,
    dieselbe Bedingung wie die Kandidaten des Widgets, nur ohne deren Grenze von 50). Abgelehnt werden: eine ID, die keine ganze Zahl
    ist oder die es nicht gibt; dieselbe ID in zwei Zeilen; eine Bankbewegung (auch die eigene); ein Satz, der schon zu einer
    anderen Bankbewegung gehört (auch der markierte Satz einer fremden Zuordnung); eine Forderung, ein Satz mit eigenem Konto
    (``Account_ID``; das Bankkonto der Bewegung selbst ausgenommen), einer, den der Abgleich gelöst hat (``resolved``), und was nie Geld bewegt (die Umbuchung
    zwischen Anlage- und Erfolgskonto, die Rücknahme einer Forderung). ``account_id``: das gespeicherte Bankkonto der Bewegung.

    Die Werte einer zugeordneten Zeile stammen aus der Auswahl, also vom Öffnen der Maske. Die Zeile bringt deshalb den Änderungsstand mit, den die Auswahl
    gezeigt hat (``split_state``, ``matching.candidate_state``): Steht der Satz inzwischen anders da, lehnt das Planen ab; leer wird nichts verglichen.

    Returns ``{Zeilennummer: (ID, Zeile der Buchung)}`` (die Zeile wie ``Database.get_booking_by_id``) in der Reihenfolge der
    Zeilen; sonst ``_Refused`` mit dem Klartext der ersten abgelehnten Zeile."""
    rows, first_seen = {}, set()
    for number, text, _state in lines:
        rid = _form_id(text)
        if rid is None:
            raise _Refused(f'Zeile {number}: unbekannte Buchung.')
        if rid in first_seen:
            raise _Refused(f'Zeile {number}: Diese Buchung steht schon in einer anderen Zeile.')
        first_seen.add(rid)
        rows[number] = (rid, db.get_booking_by_id(rid))
    states = {number: state for number, _text, state in lines}
    adoptable = db.adoptable_entry_ids([rid for rid, _row in rows.values() if rid not in own_ids], account_id)
    for number, (rid, row) in rows.items():
        if rid in adoptable and states[number] and states[number] != candidate_state(as_candidate(row)):
            raise _Refused(f'Zeile {number}: {ENTRY_IN_ROW_CHANGED} {RELOAD_PAGE}')
        if rid in own_ids or rid in adoptable:
            continue
        if row is None:
            raise _Refused(f'Zeile {number}: Diese Buchung gibt es nicht (mehr). Bitte die Seite neu laden.')
        if row[17] != 'entry' or rid == bank_id:           # 17 = BookingType
            raise _Refused(f'Zeile {number}: Das ist eine Bankbewegung und kein Buchungssatz.')
        if row[18] is not None:                            # 18 = ParentBooking_ID
            raise _Refused(f'Zeile {number}: Dieser Buchungssatz gehört schon zu einer anderen Bankbewegung. '
                           'Bitte die Seite neu laden.')
        raise _Refused(f'Zeile {number}: Dieser Buchungssatz lässt sich keiner Bankbewegung zuordnen.')
    return rows


def _loaded_split_ids(post_data):
    """Die Sätze, die die Maske beim Öffnen gezeigt hat (Feld ``split_loaded``), als Menge von IDs – ``None``, wenn das Formular das Feld nicht
    mitbringt (ältere Aufrufer: dann wird nichts verglichen). Das Feld steht genau einmal da; leer heißt „keine Zeile“, sonst sind es IDs mit Komma
    getrennt, jede eine kanonische positive ASCII-Ganzzahl in 64 Bit (kein Vorzeichen, keine führende Null, kein Leerraum), höchstens
    ``_LOADED_IDS_MAX`` Stück in höchstens ``_LOADED_CHARS_MAX`` Zeichen. Alles andere ist ``_Refused(INVALID_REQUEST)``."""
    values = post_data.get('split_loaded')
    if values is None:
        return None
    if len(values) != 1 or len(values[0]) > _LOADED_CHARS_MAX:
        raise _Refused(INVALID_REQUEST)
    if not values[0]:
        return set()
    tokens = values[0].split(',')
    if len(tokens) > _LOADED_IDS_MAX:
        raise _Refused(INVALID_REQUEST)
    ids = set()
    for token in tokens:
        number = _form_id(token)
        if number is None or str(number) != token:          # ``_form_id`` nimmt Leerraum und führende Nullen hin, hier gilt nur die kanonische Schreibweise
            raise _Refused(INVALID_REQUEST)
        ids.add(number)
    return ids


def _follow_bank(fields, old_row, bank_row):
    """Datum, Steuerdatum, Empfänger und Währung eines Satzes unter der Bankbewegung folgen ihrer Änderung nur, wenn er den Wert vorher mit ihr geteilt hat (derselbe Wert wie die
    Bankbewegung bis jetzt trägt; leer = leer, eine leere Währung ist EUR), je Feld für sich: Hat er einen eigenen – eine zugeordnete Bestandsbuchung, ein verknüpfter Beleg –, bleibt
    der, und das Feld fällt aus ``fields``. ``old_row``/``bank_row``: gespeicherte Zeilen (``get_booking_by_id``). Die EINE Stelle dieser Regel."""
    for name, column, empty in (('date_booking', 1, None), ('date_tax', 2, None), ('recipient_client', 6, None), ('currency', 12, 'EUR')):
        if (old_row[column] or empty) != (bank_row[column] or empty):
            fields.pop(name, None)


def _plan_split_rows(db, bank_id, post_data, account_coa_id, date, date_tax,
                     recipient, currency):
    """Buchungssätze einer Bankbewegung aus dem Editor lesen und prüfen (schreibt nichts).

    Liefert die geplanten Zeilen für ``Database._write_split_rows_in``. ``bank_id`` ist
    ``None``, wenn die Bankbewegung selbst erst noch angelegt wird.

    Die Zeilen kommen als gleichnamige Felder (split_id, split_amount, …); ein
    leeres split_id legt eine neue Teilbuchung an, eine ganz leere Zeile zählt nicht, eine ohne Betrag
    wird abgelehnt (``SPLIT_AMOUNT_MISSING``), weggelassene IDs werden
    entfernt (``Database._write_split_rows_in``: gelöscht, ein importierter Satz oder eine
    AfA-Buchung nur abgehängt). Die Summe wird NICHT erzwungen – Teilerfassung
    ist erlaubt und an der dreistufigen Statusanzeige der Übersicht erkennbar.

    Die IDs der Zeilen kommen aus dem Formular und werden geprüft, bevor eine Zeile
    gelesen wird (``_split_row_bookings``): Eine ID, die kein Satz unter der
    Bankbewegung ist, wird dieser zugeordnet – also nur, wenn der Editor die Buchung
    zuordnen darf (``Database.adoptable_entry_ids``), und nie dieselbe ID in zwei
    Zeilen. Das gilt auch für eine Bankbewegung, die erst angelegt wird.

    Neue Zeilen bekommen Datum, Steuerdatum, Empfänger und Währung der
    Bankbewegung; Konto, Steuer, Beleg-Nr. und Text gehören der Teilbuchung. Ein
    bestehender Satz folgt der Bankbewegung in Datum, Steuerdatum und Empfänger
    nur, wenn er den Wert vorher mit ihr geteilt hat (derselbe Wert wie die
    Bankbewegung bis jetzt trägt; leer = leer), je Feld für sich: Ein eigener Wert
    – eine zugeordnete Bestandsbuchung – bleibt über jedes Speichern. Ordnet der
    Editor eine vorhandene Buchung zu, behält sie Datum, Steuerdatum, Empfänger und
    Währung ebenfalls.

    Betrag, Steuersatz und Steuerbetrag eines bestehenden Satzes schreibt der Editor nur, wenn die
    Zeile einen anderen Text schickt als den, den die Maske für den gespeicherten Wert zeigt
    (``split_amount_text``, ``split_rate_text``, ``split_tax_text``): Unverändert Zurückgeschicktes
    ändert nichts, auch einen Satz 0 % nicht.

    Die Steuer eines bestehenden Satzes schreibt der Editor außerdem nur, wenn das Formular
    sie mitbringt: Fehlt das Feld, bleibt der gespeicherte Wert. Beim Zuordnen einer
    vorhandenen Buchung mit zwei leeren Feldern entscheidet die Marke der Zeile
    (``split_tax_shown``, je gelesener Zeile leer oder ``1``, sonst ``INVALID_REQUEST``):
    Hat die Maske die Steuer der Buchung in der Zeile gezeigt (``1``), hat der Nutzer
    sie geleert – sie wird gelöscht; ohne die Marke (ein Skript, das die Steuer nicht
    in die Zeile schreibt) bleibt der gespeicherte Wert. Sonst gilt, was in der Zeile
    steht; leer heißt keine Steuer. Auf dem Server wird sie nie nachgerechnet.

    **Die Sätze einer Rechnungszahlung sind schreibgeschützt:** Ein bestehender Satz unter DIESER Bankbewegung (nicht zugeordnet), der die Marke ``PAYMENT_MARK`` trägt – gelesen
    aus dem gespeicherten Stand, nie aus einem Formularfeld –, bekommt Betrag, Konto, Gegenkonto, Steuersatz, Steuerbetrag, Text, Beleg-Nr. und Währung vom Editor nie geschrieben;
    diese Felder seiner Zeile werden nicht einmal gelesen (ein Unsinn darin lehnt nicht ab, die Prüfung auf dasselbe Konto entfällt). Datum, Steuerdatum und Empfänger folgen der
    Bankbewegung wie bei jedem Satz (``_follow_bank``). Keine Ablehnung: Gespeichert bleibt, was gespeichert ist. Das Entfernen der Zeile gilt wie bei jedem Satz – die ganze
    Zuordnung geht mit (siehe unten).

    Erst werden ALLE Zeilen gelesen und geprüft, dann geschrieben: Eine ungültige
    Zahl in einer späteren Zeile bricht ab, bevor eine frühere gespeichert ist. Das
    gilt auch für die Zeilen, die der Nutzer entfernt hat: Würde dabei die Zahlung einer
    stornierten Rechnung wegfallen, zu der schon erstattet wurde, lehnt das Planen ab
    (``_Refused``) – alle Zeilen zusammen geprüft, bevor irgendetwas geschrieben ist.
    Bestehende Zeilen bekommen nur die Felder des Editors geschrieben
    (``update_booking_fields``) – Kontakt, Kategorie, Konto und fremdes Konto der
    Teilbuchung führt der Editor nicht und bleiben deshalb erhalten.

    Geplant wird in ``Database.save_bank_with_rows``, innerhalb der Schreibsperre und
    vor dem ersten Schreiben: Die Prüfung dort ist die maßgebliche, der Stand ändert
    sich bis zum Schreiben nicht mehr.

    Alle Feldlisten einer Zeile haben so viele Einträge wie ``split_amount`` (eine fehlende oder leere Liste ausgenommen, ``split_id`` ausgenommen: Sie muss dabei sein, sobald es Zeilen gibt):
    Eine andere Länge ist ``_Refused(INVALID_REQUEST)``, bevor eine Zeile gelesen ist.

    Das Feld ``split_loaded`` nennt die Sätze, die die Maske beim Öffnen gezeigt hat (``_loaded_split_ids``): Hängt unter der Bankbewegung
    inzwischen einer, den sie nie gesehen hat (ein zweites Fenster hat eine Zahlung zugeordnet, der Import oder der Abgleich hat einen
    angehängt), lehnt das Planen ab (``SPLIT_ROWS_CHANGED``) – er gälte sonst als vom Nutzer entfernt und würde gelöscht. Ein ungültiges Feld
    wird auch bei einer neuen Bankbewegung abgelehnt; fehlt es ganz, gilt alles wie bisher.
    """
    ids = post_data.get('split_id', [])
    amounts = post_data.get('split_amount', [])
    coas = post_data.get('split_coa', [])
    rates = post_data.get('split_tax_rate', [])
    tax_amounts = post_data.get('split_tax_amount', [])
    docnrs = post_data.get('split_docnr', [])
    texts = post_data.get('split_text', [])
    counters = post_data.get('split_counter_coa', [])
    shown = post_data.get('split_tax_shown', [])          # je Zeile '1': Die Maske hat die Steuer der Buchung in der Zeile gezeigt
    states = post_data.get('split_state', [])             # je zugeordneter Zeile der Änderungsstand, den die Auswahl gezeigt hat

    def _at(seq, i, default=''):
        return seq[i] if i < len(seq) else default

    # Gelesen wird über den Index: Jede mitgeschickte Liste muss so lang sein wie die der Beträge – sonst gehörten Felder zu der falschen Zeile. Eine ganz fehlende oder leere Liste bleibt erlaubt (ältere
    # Aufrufer schicken manche Felder nicht, ``_at`` nimmt dann den Vorgabewert).
    if any(values and len(values) != len(amounts) for values in (ids, coas, texts, docnrs, counters, rates, tax_amounts, shown, states)):
        raise _Refused(INVALID_REQUEST)
    # Die Maske schickt je Zeile ein ``split_id`` (leer = neue Zeile). Fehlte es ganz, gälten alle Zeilen als neu und jeder vorhandene Satz als entfernt.
    if amounts and len(ids) != len(amounts):
        raise _Refused(INVALID_REQUEST)
    loaded = _loaded_split_ids(post_data)         # ein ungültiges Feld lehnt ab, bevor eine Zeile gelesen ist – auch bei einer neuen Bewegung
    bank_coa_ids = db.get_bank_coa_ids()
    payment_coa_ids = db.get_payment_coa_ids()
    known_coas = db.get_coa_id_to_number_map()
    # Orientierung bestehender Sätze merken: liquide-zuerst gebuchte Sätze
    # (COA = Geldkonto, Gegenkonto = Zweckkonto) behalten ihre Richtung – so, wie die
    # gespeicherte Form (Bookings.EntryForm) sie nennt; ein Spiegel und eine Zeile ohne Form
    # lesen sich wie in 2.0.x (purpose_in_counter).
    existing_by_id = {c[0]: (c[1], c[2])
                      for c in (db.get_child_bookings_for_bank(bank_id) if bank_id else [])}
    # Was die Bankbewegung bis jetzt trägt – sie wird erst nach dem Planen geschrieben. Daran zeigt
    # sich, ob ein Satz Datum, Steuerdatum oder Empfänger mit ihr geteilt hat.
    bank_row = db.get_booking_by_id(bank_id) if bank_id else None

    # Schritt 1: alle Zeilen lesen und prüfen (IDs, Zahlen, Bestandsbuchungen) – noch
    # ohne zu schreiben.
    lines = [i for i in range(len(amounts))                            # nur eine ganz leere Zeile entfällt (die Vorlage)
             if any(_at(values, i).strip() for values in (ids, amounts, coas, texts, docnrs, counters, rates, tax_amounts, shown, states))]
    if len(lines) > MAX_SPLIT_ROWS:
        raise _Refused(f'Zu viele Buchungssätze in einer Bankbewegung (höchstens {MAX_SPLIT_ROWS}).')
    booking_rows = _split_row_bookings(db, bank_id, set(existing_by_id),
                                       [(i + 1, _at(ids, i).strip(), _at(states, i)) for i in lines if _at(ids, i).strip()],
                                       bank_row[4] if bank_row else None)              # 4 = Account_ID
    planned = []
    for i in lines:
        rid, old_row = booking_rows.get(i + 1, (None, None))
        if old_row and rid in existing_by_id and old_row[19] == PAYMENT_MARK:       # 19 = Status
            # Satz einer Rechnungszahlung oder Erstattung (die Marke aus dem gespeicherten Stand): Der Editor schreibt von ihm nur Datum, Steuerdatum und Empfänger – nichts von
            # dem, was die Zeile zeigt, und er liest es auch nicht. Keine Ablehnung: Gespeichert bleibt, was gespeichert ist.
            fields = dict(date_booking=date, date_tax=date_tax, recipient_client=recipient)
            _follow_bank(fields, old_row, bank_row)
            planned.append((rid, fields, False))
            continue
        raw_amount = _at(amounts, i).strip()
        if not raw_amount:
            raise _Refused(SPLIT_AMOUNT_MISSING.format(row=i + 1))
        raw_coa = _at(coas, i).strip()
        sent_rate = _at(rates, i, None)   # None: das Formular bringt das Feld gar nicht mit
        sent_tax = _at(tax_amounts, i, None)
        row_rate = (sent_rate or '').strip()
        row_tax = (sent_tax or '').strip()
        purpose_coa = _form_id(raw_coa) if raw_coa else None
        if raw_coa and purpose_coa is None:
            raise _Refused(f'Zeile {i + 1}: Das Konto ist ungültig.')
        new_coa, new_counter = purpose_coa, account_coa_id
        # Mitgeliefertes Gegenkonto (Umbuchung): eine per Vorschlag kopierte
        # Zeile bringt es mit, sonst würde aus dem Privatanteil beim Speichern
        # eine Bankbewegung und die Split-Summe stimmte nicht mehr.
        raw_counter = _at(counters, i).strip()
        counter_coa = _form_id(raw_counter) if raw_counter else None
        if raw_counter and counter_coa is None:
            raise _Refused(f'Zeile {i + 1}: Das Gegenkonto ist ungültig.')
        for picked, name in ((purpose_coa, 'Dieses Konto'), (counter_coa, 'Dieses Gegenkonto')):
            if picked is not None and picked not in known_coas:
                raise _Refused(f'Zeile {i + 1}: {name} gibt es nicht (mehr). {RELOAD_PAGE}')
        if counter_coa is not None and counter_coa not in bank_coa_ids:
            new_counter = counter_coa
        old_coa = old_counter = None
        if old_row:
            old_coa, old_counter = old_row[8], old_row[9]
            if is_mirror_row(old_row[22], old_coa, old_counter, bank_coa_ids):
                # Doppik-Spiegel (beide Seiten eigene Bank-/Kassenkonten): kein Satz des Editors.
                # Ordnet er eine bestehende Buchung zu, bleiben ihre Konten, wie sie sind.
                new_coa, new_counter = old_coa, old_counter
            elif purpose_in_counter(old_row[22], old_coa, old_counter, bank_coa_ids):
                # Geldkonto vorne (z. B. Einnahmen aus dem WISO-Import, „Bank an 1460“): Das
                # Geldkonto bleibt, das Feld „SKR-Konto“ meint das Gegenkonto. Steht dort das
                # Geldkonto selbst (eine Buchung, die der Editor zuordnet, kam mit dem Konto
                # der Zeile), hat der Nutzer nichts gewählt: der Satz bleibt, wie er ist. Eine
                # leere Geldseite („— an 4400“) füllt das Konto der Bank.
                new_coa = old_coa if old_coa is not None else account_coa_id
                new_counter = old_counter if purpose_coa is not None and purpose_coa == old_coa else purpose_coa
            elif (old_row[22] == FORM_TRANSFER
                    or not is_bank_effective(old_coa, old_counter, bank_coa_ids)):
                # Umbuchung (4405→4400, Privatanteil 6805→2100): sie hat kein
                # Bankkonto als Gegenseite. Würde hier account_coa_id gesetzt,
                # machte das Speichern der Bankmaske aus dem Beleg eine
                # Zahlung – das Gegenkonto bleibt deshalb unangetastet.
                new_counter = old_counter
            elif old_counter in payment_coa_ids and old_counter != account_coa_id:
                # Zweckkonto vorne, und die Geldseite hinten ist schon ein ANDERES Zahlungskonto (die
                # Kasse, ein anderes eigenes Bankkonto, das Verrechnungskonto 1460): Der Satz sagt, über
                # welches Konto er bezahlt wurde – das Zuordnen überschreibt das nicht. Konten und Form
                # bleiben, die Split-Summe zählt ihn, wie ``bank_effect`` ihn für diese Bankbewegung
                # zählt; wer das Konto ändern will, tut es ausdrücklich. Ein leeres Gegenkonto füllt
                # weiter das Konto der Bank.
                new_counter = old_counter
        if not (old_row and (new_coa, new_counter) == (old_coa, old_counter)):
            _refuse_same_account(db, new_coa, new_counter, f'Zeile {i + 1}: ')
        # Zeilen können auch bestehende, bisher unverknüpfte Buchungen
        # sein ("vorhandene Buchung zuordnen"): dann wird die Verbindung
        # per ID hergestellt – Belegnummern spielen dabei keine Rolle.
        adopt = rid is not None and rid not in existing_by_id
        fields = dict(
            date_booking=date,
            date_tax=date_tax,
            amount=_row_number(raw_amount, i + 1, 'Der Betrag'),
            recipient_client=recipient,
            coa_id=new_coa,
            counter_coa_id=new_counter,
            currency=currency,
            text=_at(texts, i),
            document_number=_without_margin(_at(docnrs, i), old_row[16] if old_row else None) or None,          # 16 = DocumentNumber
        )
        # Steuer: Ein bestehender Satz behält sie, wenn das Formular sie nicht mitbringt – das Feld fehlt,
        # oder beim Zuordnen sind beide leer, OHNE dass die Maske die Steuer der Buchung in der Zeile gezeigt hat
        # (``split_tax_shown``: so schickt sie ein Browser mit einem Skript, das die Steuer nicht in die Zeile
        # übernimmt). Hat die Zeile die Steuer gezeigt und der Nutzer beide Felder geleert, ist sie gelöscht –
        # beim ersten Speichern. Ein Satz ohne Steuer bleibt dabei in jeder Spalte, wie er war. Sonst gilt, was
        # in der Zeile steht.
        row_shown = _at(shown, i, '').strip()
        if row_shown not in ('', '1'):
            raise _Refused(INVALID_REQUEST)
        cleared_by_user = bool(row_shown) and bool(old_row) and bool(old_row[13] or old_row[14])      # 13 = TaxRate, 14 = TaxAmount
        adopted_without_tax = adopt and not row_rate and not row_tax and not cleared_by_user
        # Was die Zeile unverändert zurückschickt – genau den Text, den die Maske für den gespeicherten Wert zeigt –, schreibt der
        # Editor nicht: Öffnen und unverändert speichern ändert keinen Betrag, und ein Satz 0 % wird nicht zu „kein Satz“.
        rate = _row_number(row_rate, i + 1, 'Der Steuersatz')
        tax_amount = _row_number(row_tax, i + 1, 'Der Steuerbetrag')
        if not (old_row and (sent_rate is None or adopted_without_tax or row_rate == split_rate_text(old_row[13]))):
            fields['tax_rate'] = rate / 100 if rate is not None else None
        if not (old_row and (sent_tax is None or adopted_without_tax or row_tax == split_tax_text(old_row[14]))):
            fields['tax_amount'] = tax_amount
        if old_row and raw_amount == split_amount_text(old_row[11]):
            del fields['amount']                    # 11 = Amount; ``_form_after_accounts_change`` liest das als „nicht geändert“
        # Geprüft wird nur, was die Zeile ändert: Ein übernommener Satz mit einer schiefen Steuer lässt sich weiter umbenennen
        if (('amount' in fields or 'tax_amount' in fields)
                and not _tax_fits(float(fields.get('amount', old_row[11] if old_row else 0) or 0),
                                  float(fields.get('tax_amount', old_row[14] if old_row else 0) or 0))):
            raise _Refused(f'Zeile {i + 1}: {TAX_AMOUNT_REFUSED}')
        if old_row and adopt:
            # Adoption einer bestehenden Buchung: ihre eigenen Stammdaten
            # (Datum, Steuerdatum, Empfänger, Währung) bleiben erhalten –
            # überschrieben würden sonst korrekt erfasste Angaben. Sie werden
            # gar nicht erst geschrieben (auch ein leeres Feld bleibt leer).
            for name in ('date_booking', 'date_tax', 'recipient_client', 'currency'):
                del fields[name]
            if old_row[4] is not None:                  # 4 = Account_ID: Unter der Bankbewegung gilt ihr Konto
                fields['account_id'] = None
        elif old_row:
            # Satz unter dieser Bankbewegung: Datum, Steuerdatum, Empfänger und Währung folgen ihrer Änderung nur, wenn er den Wert mit ihr geteilt hat
            _follow_bank(fields, old_row, bank_row)
        if old_row:
            # Text und Beleg-Nr. schreibt der Editor nur, wenn die Zeile sie geändert hat (leer und NULL sind
            # dasselbe): Ein Satz, den man zuordnet und wieder löst, soll in jeder Spalte so dastehen wie vorher.
            if fields['text'] in (old_row[15] or '', split_line_text(old_row[15])):
                del fields['text']
            if (old_row[16] or None) == fields['document_number']:
                del fields['document_number']
        planned.append((rid, fields, adopt))
    if bank_id:
        kept = {rid for rid, _fields, _adopt in planned if rid is not None}
        # Eine veraltete Maske: Hängt unter der Bewegung ein Satz, der weder in einer Zeile steht noch beim Öffnen gezeigt wurde, kennt der
        # Nutzer ihn nicht – er hat ihn nicht entfernt. Abgelehnt, bevor irgendetwas geschrieben ist.
        if loaded is not None and db.dropped_split_rows(bank_id, kept | loaded):
            raise _Refused(SPLIT_ROWS_CHANGED)
        # Schritt 2: Was der Nutzer entfernt hat, darf keine Zahlung mitnehmen, die das Guthaben einer stornierten Rechnung
        # deckt. Geprüft wird jetzt, vor dem ersten Schreiben – ein Speichern gelingt ganz oder gar nicht.
        dropped = db.dropped_split_rows(bank_id, kept)
        blocker = db.split_removal_blocker(dropped)
        if blocker:
            raise _Refused(blocker)
    return planned


def _write_split_rows(db, bank_id, planned):
    """Geplante Buchungssätze (aus ``_plan_split_rows``) in einer Transaktion schreiben – die Hülle um
    ``Database._write_split_rows_in``, das die Sätze der Zeilen, die der Nutzer entfernt hat, über
    ``_remove_split_row_in`` entfernt: gelöscht, ein Satz aber, der nicht im Editor entstanden ist (Import, AfA-Buchung), nur von
    der Bankbewegung abgehängt. **Nur für Tests:** Die App ruft die Hülle nicht auf – sie schreibt einen vorab geplanten Stand,
    ohne in der Sperre zu planen und ohne die Prüfung der zugeordneten Zahlung. Der Weg der Maske ist
    ``Database.save_bank_with_rows`` (mit der Bankzeile und dem Planen in derselben Transaktion)."""
    with db.transaction() as tx:
        tx.conn.execute('BEGIN IMMEDIATE')
        db._write_split_rows_in(tx, bank_id, planned)


def _save_split_rows(db, bank_id, post_data, account_coa_id, date, date_tax,
                     recipient, currency):
    """Buchungssätze einer Bankbewegung aus dem Editor speichern, die Bankzeile selbst nicht anfassend: in EINER
    Transaktion erst alles lesen und prüfen (``_plan_split_rows``), dann schreiben (``Database.save_bank_with_rows``)."""
    db.save_bank_with_rows(bank_id, None, plan=lambda: _plan_split_rows(
        db, bank_id, post_data, account_coa_id, date, date_tax, recipient, currency))


def _new_payment_problem(db, invoice_id, account_id, amount, revenue_coa_id=None, on=None, skonto=False):
    """Klartext, warum sich eine NEUE Bankbewegung nicht als Zahlung zu dieser Rechnung anlegen
    lässt (kein Zahlungseingang, Rechnung nicht zahlbar, Bankkonto ohne SKR-Nummer, kein
    Erlöskonto, ein Datum, von dem das Erlöskonto abhängt und das keines ist …) – ``None``, wenn sie
    sich zuordnen lässt. Geprüft wird vor dem Anlegen. ``on``: das Datum der neuen Bewegung (das Datumsfeld der Maske).
    ``skonto``: Die Zahlung soll die Rechnung mit Skonto schließen – dann gelten auch dessen Regeln (kein Skonto vorgesehen, ein Satz ohne Skonto-Konto,
    kein Rest, ein Rest über dem Skonto …), mit dem Betrag der neuen Bewegung; abgelehnt wird vor dem Anlegen, es entsteht keine Bewegung."""
    try:
        positive = to_minor(amount) > 0
    except (ValueError, TypeError):
        positive = False
    if not positive:
        return ('Der Betrag muss größer 0 sein – nur Zahlungseingänge lassen sich einer '
                'Rechnung zuordnen.')
    return db.payment_precheck(invoice_id, account_id, revenue_coa_id, on=on, amount=amount, skonto=skonto)


def _skonto_from_form(post_data):
    """Das Feld ``skonto`` der Buchungsmaske, streng: fehlt es, ist es „nein“ (``False``); sonst gilt genau EIN Wert und er ist ``1`` (``True``). Alles andere – leer, ``0``, ``true``,
    ``on``, ``1`` zweimal – ist ungültig (``None``): Die Maske schickt das Feld nur mit dem Haken und mit genau diesem Wert, und ein anderer Wert wird nie als Zustimmung gelesen."""
    values = post_data.get('skonto')
    if values is None:
        return False
    return True if values == ['1'] else None


# Schlägt die Zuordnung zu einer Rechnung NACH dem Speichern der Maske fehl, bleibt der Nutzer bei der (gespeicherten) Buchung: 303 auf
# ``/transactions/edit?id=<ID>&err=<dieser Satz mit dem Grund>`` – der Fehlerweg der Seite (``appMsg``). Platzhalter: der Grund der Zuordnung.
PAYMENT_NOT_ASSIGNED = 'Die Buchung ist gespeichert, die Zahlung wurde aber nicht zugeordnet: {reason}'

# Zu einem Buchungssatz, der ein Bankkonto bekommen hat, steht dort schon eine Bewegung ohne Buchungssatz über denselben Betrag (``Database.save_entry_on_account``): 303 auf deren
# Maske mit diesem Satz, auf demselben Weg wie ``PAYMENT_NOT_ASSIGNED``.
ENTRY_BELONGS_HERE = ('Die Buchung ist gespeichert. Diese Bankbewegung über denselben Betrag hat noch keinen Buchungssatz: Bitte unten über '
                      '„vorhandene Buchung zuordnen“ die Buchung wählen und speichern.')

# Die Maske eines einzelnen Buchungssatzes (``/transactions/edit?id=<Satz>``) schreibt keinen Satz einer Rechnungszahlung oder Erstattung (Marke ``PAYMENT_MARK``): 400 mit diesem Satz, nichts gespeichert. Die Seite zeigt ihn
# als Hinweis und lässt „Aktualisieren“ weg; der Buchungssatz-Editor der Bankbewegung sperrt dieselben Sätze (``_plan_split_rows``). Löschen (``handle_delete_transaction``) bleibt, wie es ist.
PAYMENT_ROW_READONLY = ('Dieser Buchungssatz gehört zu einer Rechnungszahlung und lässt sich hier nicht ändern. '
                        'Bitte die Zuordnung an der Rechnung entfernen und neu zuordnen.')


@once_per_mask(saved=lambda answer: answer[0] == 303)       # auch mit ``err=``: Die Buchung ist dann gespeichert (``PAYMENT_NOT_ASSIGNED``, ``ENTRY_BELONGS_HERE``)
def handle_add_transaction(db: Database, post_data):
    """Handle manual booking entry (insert or update)

    **Zwei Fenster:** Die Maske einer vorhandenen Buchung schickt den Änderungsstand mit, den sie beim Öffnen gezeigt hat (``loaded_state``,
    ``Database.booking_state``: die Buchung und ihre Sätze). Steht sie inzwischen anders da, ist es 400 ``ENTRY_CHANGED`` – geprüft in der Transaktion des
    Speicherns, vor dem ersten Schreiben.

    Eine Bankbewegung speichert die Maske in EINER Transaktion (``Database.save_bank_with_rows``): die Bankzeile und ihre Sätze
    gelingen gemeinsam oder gar nicht, und ins Replay-Log kommt erst etwas, wenn sie festgeschrieben sind. Mit Editor sind es alle
    Sätze – angelegt, geändert, zugeordnet, entfernt –, ohne Editor der automatische Satz der Bankzeile (``mirror``: angleichen,
    anlegen oder nichts, wie ``save_bank_with_rows`` es beschreibt). Eine Bankbewegung, der eine Rechnungszahlung oder Erstattung
    zugeordnet ist, behält Betrag, Bankkonto und Datum (``BankChangeRefused``): erst die Zuordnung an der Rechnung entfernen.

    **Das Bankkonto** (Feld ``account``; fehlt es, bleibt alles, wie es ist): Eine Bankbewegung behält eines, und ihre Sätze folgen einem Wechsel
    (``save_bank_with_rows``). Ein eigenständiger Buchungssatz bekommt nie ein Konto in ``Account_ID``: Wählt der Nutzer ein anderes, als die Maske gezeigt hat
    (``Database.standalone_payments``), entsteht die Bankbewegung dazu oder seine Geldseite folgt (``save_entry_on_account``). Ein Satz unter einer Bankbewegung
    hat ihr Konto, das Feld zählt dort nicht. Eine neue Buchung mit Bankkonto ist eine Bankbewegung; ohne (leer oder ``NO_ACCOUNT``) ist sie ein Buchungssatz, der auf
    seine Bankbewegung wartet.

    **Das Gegenkonto** (Feld ``counter_coa_id``) führt die Maske nur bei einer Umbuchung, auch einer, der es fehlt; fehlt das Feld, bleibt es, wie es ist. Betrag und Steuer gelten,
    wie die Maske sie zeigt – positiv heißt „SKR-Konto im Soll“ –, auch neu eingetragene: Wird die Umbuchung mit einem Zahlungskonto zur Zahlung, drehen sie, und Soll und Haben bleiben.

    **Ein Satz einer Rechnungszahlung** (``Status`` = ``PAYMENT_MARK``) wird hier nie geschrieben: 400 ``PAYMENT_ROW_READONLY``, noch vor jedem Schreiben (der Editor der Bankbewegung sperrt ihn ebenso).
    **Die Forderung einer Rechnung** behält, was die Rechnung vorgibt (``Database.check_receivable_change``: 400, geprüft in der Transaktion des Speicherns).

    **Skonto (seit 2.9.0):** Das Feld ``skonto`` (der Haken „Rest als Skonto ausbuchen“, Wert ``1``) lässt die Zahlung die gewählte Rechnung mit Skonto schließen – streng gelesen
    (``_skonto_from_form``: fehlt = nein, sonst genau ``1``, alles andere 400). Eine NEUE Bewegung wird vor dem Anlegen geprüft (``_new_payment_problem`` → ``payment_precheck`` mit dem
    Betrag der Maske): abgelehnt, entsteht keine Bankbewegung. Eine vorhandene wird zuerst gespeichert; scheitert dann das Zuordnen, bleibt der Nutzer bei der Buchung
    (``PAYMENT_NOT_ASSIGNED``). Ohne gewählte Rechnung hat das Feld keine Wirkung. Der Haken ist nie vorgewählt und wird nie durch einen Vorschlag gesetzt – gebucht wird nur mit ihm."""
    raw_transaction_id = (post_data.get("transaction_id", ["0"])[0] or '').strip()
    if raw_transaction_id in ('', '0'):
        transaction_id = 0                                   # eine neue Buchung
    else:
        transaction_id = _form_id(raw_transaction_id)
        if transaction_id is None:
            return 400, 'Ungültige Buchung.'
    date = post_data.get("date", [""])[0]
    date_tax = post_data.get("date_tax", [""])[0] or None
    recipient = post_data.get("recipient", [""])[0]
    text = _line_ends(post_data.get("text", [""])[0])
    amount = post_data.get("amount", ["0"])[0]
    currency = post_data.get("currency", ["EUR"])[0]
    sent_account = post_data.get("account", [None])[0]       # None: Die Maske zeigt das Feld bei dieser Buchung nicht
    account_id = '' if sent_account in (None, NO_ACCOUNT) else sent_account
    foreign_account = post_data.get("foreign_account", [""])[0]
    contact_id = post_data.get("contact_id", [""])[0]
    coa_id = post_data.get("coa_id", [""])[0]
    sent_counter = post_data.get("counter_coa_id", [None])[0]                       # None: keine Umbuchung, die Maske führt das Feld nicht
    tax_rate = post_data.get("tax_rate", [""])[0]
    tax_amount = post_data.get("tax_amount", [""])[0]
    document_nr = post_data.get("document_nr", [""])[0]
    invoice_id = post_data.get("invoice_id", [""])[0]
    skonto = _skonto_from_form(post_data)
    if skonto is None:
        return 400, INVALID_REQUEST
    # Buchungs- und Steuerdatum gelten nur als Kalendertag ``JJJJ-MM-TT``: Der Browser sorgt über das Datumsfeld dafür, der Server
    # prüft es selbst – eine Zeile mit einem anderen Wert fehlte in jeder Auswertung (EÜR, Summen- und Saldenliste, DATEV-Stapel).
    if parse_iso_date(date) is None:
        return 400, BOOKING_DATE_INVALID
    if date_tax is not None and parse_iso_date(date_tax) is None:
        return 400, TAX_DATE_INVALID
    # Erlöskonto, das der Nutzer wählt, wenn für den Steuersatz der Rechnung keines hinterlegt
    # ist (sonst ohne Wirkung)
    raw_revenue_coa = post_data.get("revenue_coa_id", [""])[0].strip()
    try:
        revenue_coa_id = int(raw_revenue_coa) if raw_revenue_coa else None
    except ValueError:
        revenue_coa_id = -1        # keine Ganzzahl: die Zuordnung lehnt es als „kein Erlöskonto“ ab
    # Buchungssatz-Editor der Bank-Maske aktiv? Dann kommen die Sätze von dort.
    has_split_rows = 'split_amount' in post_data
    loaded = loaded_state(post_data)

    def unchanged():
        if loaded is not None and db.booking_state(transaction_id) != loaded:
            raise _Refused(ENTRY_CHANGED)

    try:
        # Der Betrag muss eine endliche Zahl unter einer Billion sein: nan, inf oder 1e30 ließen
        # sich nicht speichern und kämen sonst als 500 mit dem Namen der Ausnahme zurück.
        if _finite_number(amount, None) is None:
            return 400, 'Der Betrag ist keine gültige Zahl.'

        # Convert IDs to int or None
        ids = _optional_form_ids(account_id, contact_id, coa_id, sent_counter, invoice_id)
        if ids is None or (sent_counter is not None and transaction_id <= 0):
            return 400, INVALID_REQUEST
        account_id, contact_id, coa_id, counter_coa_id, invoice_id = ids
        if account_id and db.get_account_by_id(account_id) is None:
            return 400, ACCOUNT_UNKNOWN

        # Convert tax_rate from percentage to decimal
        rate_pct, tax_amount_value = _finite_number(tax_rate, None), _finite_number(tax_amount, None)
        if (tax_rate.strip() and rate_pct is None) or (tax_amount.strip() and tax_amount_value is None):
            return 400, 'Steuersatz und Steuerbetrag müssen Zahlen sein.'
        sent_rate, tax_rate = tax_rate.strip(), rate_pct / 100 if rate_pct is not None else None
        tax_amount = tax_amount_value

        # Eine neue Bankbewegung als Zahlung zu einer Rechnung: erst prüfen, dann anlegen –
        # sonst bliebe bei einer unzulässigen Zuordnung eine Bewegung ohne Zuordnung zurück.
        # Die Kontierung ergibt sich aus der Rechnung (assign_invoice_payment); ein Erlöskonto
        # aus dem Formular zählt hier nicht.
        if invoice_id and transaction_id <= 0:
            problem = _new_payment_problem(db, invoice_id, account_id, amount, revenue_coa_id, on=date, skonto=skonto)
            if problem:
                return 400, problem
            coa_id = None
        # Mit dem Editor behält eine vorhandene Bankzeile ihr Konto, das Feld der Maske zählt nicht
        gone = _gone(db, contact=contact_id, coa=None if has_split_rows and transaction_id > 0 else coa_id, counter_coa=counter_coa_id)
        if gone:
            return 400, f'{gone} {RELOAD_PAGE}'

        keep_key = False                                     # der mitgebrachte BU-Schlüssel bleibt, obwohl sich ein Konto ändert
        movement_id = None                                   # die vorhandene Bankbewegung, zu der ein gespeicherter Satz gehört
        # Update or insert booking
        if transaction_id > 0:
            # Check if this is an unlinked bank booking being completed
            existing = db.get_booking_by_id(transaction_id)
            if not existing:
                # In einem anderen Fenster gelöscht: Sonst ginge die Eingabe kommentarlos verloren (303, nichts gespeichert)
                return 400, 'Diese Buchung gibt es nicht (mehr). Bitte die Seite neu laden.'
            is_bank = existing[17] == 'bank'
            recipient, document_nr = _without_margin(recipient, existing[6]), _without_margin(document_nr, existing[16])         # 6 = RecipientClient, 16 = DocumentNumber
            if text == _line_ends(existing[15]):             # 15 = Text
                text = existing[15] or ''
            if existing[19] == PAYMENT_MARK:                 # 19 = Status: ein Satz einer Rechnungszahlung – vor jedem Schreiben und vor der Rechnung des Formulars
                return 400, PAYMENT_ROW_READONLY
            # Den Editor gibt es nur zu einer Bankbewegung, das Gegenkonto nur an einem Buchungssatz: Die Angaben fielen sonst still weg
            if (has_split_rows and not is_bank) or (sent_counter is not None and is_bank):
                return 400, INVALID_REQUEST
            # 11 = Amount, 14 = TaxAmount: Geprüft wird nur eine Änderung, wie im Editor
            if (not has_split_rows and not _tax_fits(float(amount), tax_amount)
                    and (float(amount), tax_amount) != (float(existing[11] or 0), float(existing[14] or 0))):
                return 400, TAX_AMOUNT_REFUSED

            if has_split_rows and existing:
                # Kontierung und Steuer der Bankzeile stammen bei aktivem
                # Editor nicht mehr aus dem Formular – bestehende Werte
                # erhalten, statt sie mit leeren Feldern zu überschreiben.
                coa_id = existing[8]
                tax_rate = existing[13]
                tax_amount = float(existing[14]) if existing[14] is not None else None
            elif isinstance(existing[13], (int, float)) and sent_rate == split_rate_text(existing[13]):
                tax_rate = existing[13]                      # der Satz kam zurück, wie die Maske ihn zeigt: nicht geändert, wie im Editor
            if tax_amount is None and existing[14] == 0:     # 0,00 zeigt die Maske als leeres Feld
                tax_amount = 0.0

            # Update the bank booking itself (COA stays on bank row for
            # display; the real accounting entry is the child)
            # Nur schreiben, was die Maske führt. Gegenkonto und Kategorie haben dort
            # kein Feld – mit update_booking (setzt alle Spalten) gingen sie bei jedem
            # Speichern verloren, und die EÜR las den Satz danach falsch.
            fields = dict(
                date_booking=date, date_tax=date_tax, amount=float(amount),
                foreign_bank_account=foreign_account, recipient_client=recipient,
                contact_id=contact_id, coa_id=coa_id, currency=currency,
                tax_rate=tax_rate, tax_amount=tax_amount, text=text,
                document_number=document_nr or None,
            )
            # Ein Buchungssatz trägt selbst kein Account_ID, ob unter einer Bankbewegung oder
            # eigenständig – sonst zählte er in Auswertungen und im Duplikatabgleich wie eine
            # eigene Bankbewegung.
            if is_bank and sent_account is not None:
                fields['account_id'] = account_id
            if existing and not is_bank:
                # Geldkonto vorne (COA = Bank/Kasse/Verrechnungskonto, Gegenkonto =
                # Zweckkonto, v. a. aus dem WISO-Import): Die Maske zeigt dann das Geldkonto
                # als „SKR-Konto“. Wählt der Nutzer dort ein Zweckkonto, meint er das
                # Gegenkonto – die Richtung des Satzes bleibt, wie im Editor der Bankmaske
                # (_plan_split_rows). „Kein SKR-Konto“ nimmt die Kontierung zurück: Das
                # Geldkonto bleibt, das Zweckkonto geht – sonst zählte es unsichtbar weiter.
                # Maßgeblich ist die gespeicherte Form des Satzes (Geldkonto vorne), nicht die
                # Kontenliste von heute; ob die Wahl des Nutzers ein Geldkonto ist, entscheiden
                # die Zahlungskonten (auch 1460), nicht nur die eigenen Bankkonten. Kommt das
                # Konto des Satzes unverändert zurück (verglichen mit dem gespeicherten Stand,
                # nicht mit der Kontenliste: es kann inzwischen kein Zahlungskonto mehr sein),
                # hat der Nutzer nichts gewählt – dann bleibt alles, wie es ist.
                liquid_ids = db.get_payment_coa_ids()
                old_coa, old_counter = existing[8], existing[9]
                old_form = read_entry_form(existing[22], old_coa, old_counter, liquid_ids)
                if (old_form == FORM_LIQUID_FIRST and old_coa is not None
                        and (old_counter is None or (coa_id != old_coa and coa_id not in liquid_ids))):
                    # Fehlt das Zweckkonto, steht das Feld leer da: Dann ist jede Wahl dieses Konto, auch ein Zahlungskonto (ein Übertrag)
                    fields['coa_id'] = old_coa
                    fields['counter_coa_id'] = coa_id
                if sent_counter is not None:
                    if old_form != FORM_TRANSFER:            # keine Umbuchung mehr: in einem anderen Fenster geändert
                        return 400, ENTRY_CHANGED
                    fields['counter_coa_id'] = counter_coa_id
                    if None not in (old_coa, old_counter) and counter_coa_id != old_counter and db.is_depreciation_entry(transaction_id):
                        return 400, DEPRECIATION_COUNTER_KEPT
                    # Nur das fehlende Konto kommt dazu: Der Schlüssel der Quelle gehört weiter zu Konto und Satz, wie wenn der Import es nachträgt
                    named = [(new, old) for new, old in ((coa_id, old_coa), (counter_coa_id, old_counter)) if new != old]
                    keep_key = len(named) == 1 and named[0][1] is None and datev_keys.percent(tax_rate) == datev_keys.percent(existing[13])
                    if (coa_id, counter_coa_id) != (old_coa, old_counter):
                        # Betrag und Steuer gelten in der Lesart der Maske (Umbuchung). Eine Zahlung trägt die Richtung des Geldes: Dann drehen beide, auch neu eingetragen
                        fields['entry_form'], sign = reform(old_form, old_coa, old_counter, coa_id, counter_coa_id, liquid_ids, 1)
                        fields['amount'] *= sign
                        if tax_amount is not None:
                            fields['tax_amount'] = sign * tax_amount
                if (fields['coa_id'], fields.get('counter_coa_id', old_counter)) != (old_coa, old_counter):
                    _refuse_same_account(db, fields['coa_id'],
                                         fields.get('counter_coa_id', old_counter))

            # Legt die Maske für eine Bankzeile ohne Editor einen Satz an, darf er nicht dasselbe
            # Konto auf beiden Seiten haben – bevor irgendetwas geschrieben wird
            if is_bank and not has_split_rows and coa_id and not db.get_child_bookings_for_bank(transaction_id):
                _refuse_same_account(db, coa_id, _bank_counter_coa(
                    db, account_id or (existing[4] if existing else None)))

            if is_bank and has_split_rows:
                # Die Bankzeile und die Buchungssätze aus dem Editor in EINER Transaktion: Gelesen und
                # geprüft wird in ihr, vor dem ersten Schreiben (Zahl, ID, Guthaben einer Stornorechnung),
                # dann geschrieben; Betrag, Bankkonto und Datum einer Bankbewegung mit zugeordneter Zahlung
                # bleiben (``BankChangeRefused``). Jeder Fehler nimmt alles zurück – auch die Bankzeile.
                # Die Sätze werden im Editor direkt gepflegt – der AutoMirror-Abgleich (``mirror``) entfällt.
                eff_acct_id = account_id or (existing[4] if existing else None)
                db.save_bank_with_rows(
                    transaction_id, fields,
                    plan=lambda: _plan_split_rows(db, transaction_id, post_data,
                                                  _bank_counter_coa(db, eff_acct_id),
                                                  date, date_tax, recipient, currency),
                    check=unchanged)
            elif not is_bank:
                # Ein anderes Bankkonto als das, das die Maske zeigt? 18 = ParentBooking_ID: Unter einer Bankbewegung gilt deren Konto
                payment = db.standalone_payments([transaction_id]).get(transaction_id)
                if account_id and existing[18] is None and account_id != (payment.account_id if payment else None):
                    movement_id = db.save_entry_on_account(existing, account_id, fields, dict(
                        date_booking=date, date_tax=date_tax, amount=float(amount), foreign_bank_account=foreign_account,
                        recipient_client=recipient, contact_id=contact_id, currency=currency, tax_rate=tax_rate,
                        tax_amount=tax_amount, text=text, document_number=document_nr or None), check=unchanged)
                else:
                    with db.transaction() as tx:
                        tx.conn.execute('BEGIN IMMEDIATE')
                        unchanged()
                        db.check_receivable_change(tx.conn, transaction_id, fields)
                        db.update_booking_fields(transaction_id, log_description="Manual booking update", tx=tx, keep_datev_key=keep_key, **fields)
            else:
                # Ohne Editor: die Bankzeile und ihr automatischer Satz (Spiegel oder Kind) in EINER Transaktion – ganz
                # oder gar nicht, auch wenn die Prüfung der Zuordnung ablehnt (``BankChangeRefused``). Was mit dem Satz
                # geschieht (angleichen, anlegen, nichts), entscheidet ``save_bank_with_rows``. Das Gegenkonto (liquide
                # Seite) ist das SKR-Konto der Bank; es wird vorab gelesen, nicht in der Transaktion.
                eff_acct_id = account_id or (existing[4] if existing else None)
                account_coa_id = _bank_counter_coa(db, eff_acct_id)
                db.save_bank_with_rows(
                    transaction_id, fields,
                    mirror=dict(date_booking=date, date_tax=date_tax, amount=float(amount),
                                recipient_client=recipient, contact_id=contact_id, coa_id=coa_id,
                                counter_coa_id=account_coa_id, currency=currency, tax_rate=tax_rate,
                                tax_amount=tax_amount, text=text, document_number=document_nr or None),
                    check=unchanged)
        else:
            # Insert new booking.
            # If a bank account is provided the row is a bank movement;
            # otherwise it is a plain accounting entry.
            if not has_split_rows and not _tax_fits(float(amount), tax_amount):
                return 400, TAX_AMOUNT_REFUSED
            recipient, document_nr = _without_margin(recipient), _without_margin(document_nr)
            new_booking_type = 'bank' if account_id else 'entry'
            if has_split_rows and new_booking_type != 'bank':
                return 400, INVALID_REQUEST
            account_coa_id = None
            if new_booking_type == 'bank' and not has_split_rows and coa_id:
                account_coa_id = _bank_counter_coa(db, account_id)
                _refuse_same_account(db, coa_id, account_coa_id)
            new_fields = dict(
                date_booking=date,
                date_tax=date_tax,
                amount=float(amount),
                account_id=account_id,
                foreign_bank_account=foreign_account,
                recipient_client=recipient,
                contact_id=contact_id,
                coa_id=coa_id,
                currency=currency,
                tax_rate=tax_rate,
                tax_amount=tax_amount,
                text=text,
                document_number=document_nr or None,
                booking_type=new_booking_type,
            )
            if new_booking_type == 'bank' and has_split_rows:
                # Die Bankbewegung und ihre Buchungssätze aus dem Editor in EINER Transaktion: Wird
                # eine Zeile abgelehnt oder scheitert sie, entsteht auch die Bankbewegung nicht.
                transaction_id = db.save_bank_with_rows(
                    None, new_fields,
                    plan=lambda: _plan_split_rows(db, None, post_data,
                                                  _bank_counter_coa(db, account_id),
                                                  date, date_tax, recipient, currency))
            elif new_booking_type == 'bank':
                # Ohne Editor: Setzt die Maske gleich ein Konto, bekommt die Bankbewegung ihren automatischen Satz sofort
                # (der grüne Haken erscheint ohne ein zweites Speichern) – in derselben Transaktion; scheitert er, entsteht
                # auch die Bankbewegung nicht. Bei einer Rechnungszahlung legt die Zuordnung die Sätze an: coa_id ist dort None.
                transaction_id = db.save_bank_with_rows(
                    None, new_fields,
                    mirror=dict(date_booking=date, date_tax=date_tax, amount=float(amount),
                                recipient_client=recipient, contact_id=contact_id, coa_id=coa_id,
                                counter_coa_id=account_coa_id, currency=currency, tax_rate=tax_rate,
                                tax_amount=tax_amount, text=text, document_number=document_nr or None)
                    if coa_id else None)
            else:
                transaction_id = db.insert_booking(**new_fields, log_description="Manual booking entry")

        # Vorgeschlagene Beleg-Nr. jetzt verbrauchen (todo #1): der Vorschlag
        # selbst zählt den Kreis nicht weiter, sonst verbrennte jeder Klick
        # eine Nummer. consume_number prüft, ob die Nummer noch die nächste
        # ist – hat der Nutzer sie überschrieben, passiert nichts. Kam der
        # Vorschlag aus einem Kreis, den es für sein Jahr noch nicht gab
        # (``new:<JJJJ>``, NEW_RANGE), legt consume_receipt_number ihn jetzt an –
        # für das Jahr der Kennung, nicht das Datum der Buchung. Eine andere
        # Kennung mit diesem Anfang gilt als ungültig und verbraucht nichts.
        suggest_range_id = post_data.get('suggest_range_id', [''])[0].strip()
        if suggest_range_id and document_nr:
            try:
                if suggest_range_id.startswith(NEW_RANGE):
                    new_year = new_range_year(suggest_range_id)
                    if new_year is not None:
                        db.consume_receipt_number(new_year, document_nr)
                else:
                    db.consume_number(int(suggest_range_id), document_nr)
            except Exception as e:
                print(f"Error consuming number range {suggest_range_id}: {e}")

        # Zahlungs-Zuordnung zur Rechnung (todo #2): idempotent und gekappt;
        # ein Fehler hier darf die bereits gespeicherte Buchung nicht zum 500 machen. Kam die
        # Zuordnung nicht zustande, bleibt der Nutzer bei der Buchung und bekommt den Grund dort
        # (``PAYMENT_NOT_ASSIGNED``); der Erfolgsweg führt auf die Rechnung.
        if invoice_id:
            try:
                ok, message = link_booking_to_invoice_capped(
                    db, invoice_id, transaction_id, revenue_coa_id=revenue_coa_id, skonto=skonto)
            except Exception as e:
                print(f"Error linking booking {transaction_id} to invoice {invoice_id}: {e}")
                ok, message = False, 'Die Zahlung konnte nicht zugeordnet werden.'
            if not ok:
                return 303, (f"/transactions/edit?id={int(transaction_id)}"
                             f"&err={quote(PAYMENT_NOT_ASSIGNED.format(reason=message), safe='')}")
            resolve_receivable_after_assignment(db, invoice_id)
            return 303, f"/invoice/edit?id={invoice_id}"

        if movement_id is not None:
            return 303, f"/transactions/edit?id={movement_id}&err={quote(ENTRY_BELONGS_HERE, safe='')}"
        return 303, "/transactions"
    except (_Refused, PaymentRemovalRefused, BankChangeRefused, ReceivableLocked) as e:
        # abgelehnt – in jedem Fall ist nichts gespeichert: ``save_bank_with_rows`` läuft in EINER Transaktion, die jede dieser
        # Ablehnungen zurückrollt (Bankzeile und Sätze – auch der Weg ohne Editor, dort mit dem automatischen Satz). ``_Refused`` kommt
        # aus dem Planen (vor dem ersten Schreiben), ``PaymentRemovalRefused`` aus dem Entfernen einer Zeile, ``BankChangeRefused``
        # aus der Prüfung am Ende, ``ReceivableLocked`` von der Forderung einer Rechnung – Klartext statt 500
        return 400, str(e)
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, 'Die Buchung konnte nicht gespeichert werden. Einzelheiten stehen im Server-Log.'

def handle_delete_transaction(db: Database, booking_id):
    """Eine Buchung aus der Liste löschen (``POST /transactions/delete``) und zurück auf die Liste. Würde dabei die Zahlung
    einer stornierten Rechnung wegfallen, zu der schon erstattet wurde (``PaymentRemovalRefused``), oder ist es die Forderung einer
    Rechnung mit Zahlungen oder Stornorechnung (``ReceivableLocked``), ist nichts geändert, und die Liste zeigt den Grund.

    Returns tuple: (status_code, location)"""
    try:
        db.delete_transaction(booking_id)
    except (PaymentRemovalRefused, ReceivableLocked) as e:
        return 303, f"/transactions?err={quote(str(e), safe='')}"
    return 303, "/transactions"


def _business_only_from_form(post_data):
    """Das Kennzeichen „reines Geschäftskonto“ aus dem Bankkonto-Formular. ``None``, wenn das Formular es nicht führt (das
    versteckte Feld ``business_only_field`` fehlt: Ein nicht angehaktes Kästchen schickt nichts, ohne dieses Feld ließe sich
    „abgehakt“ nicht von „nicht gefragt“ unterscheiden) – der Wert bleibt dann, wie er ist; sonst ``True`` nur bei genau ``1``
    im Feld ``business_only``."""
    if 'business_only_field' not in post_data:
        return None
    return post_data.get('business_only', [''])[0] == '1'


# Die Nummer eines Bank- oder Kassenkontos prüfen und das Konto anlegen oder ändern gehört zusammen: Ohne diese Sperre bekämen zwei Anfragen zugleich
# dieselbe freie Nummer (beide prüfen, bevor eine schreibt).
_BANK_ACCOUNT_LOCK = threading.Lock()


def _carries_skr_number(stored, number):
    """Trägt ein Konto mit dem gespeicherten Wert ``stored`` (``Accounts.SKRAccount``) die Nummer ``number``? Auch ein als Text gespeicherter
    Wert gilt (SQLite wandelt ihn nicht in eine Zahl um, wenn etwa ein geschütztes Leerzeichen daran hängt); NULL nie."""
    return stored is not None and str(stored).strip() == str(number)


def free_bank_skr_number(db):
    """Die kleinste Kontonummer des Kontenrahmens im Bereich der Bankkonten (``BANK_SKR_RANGE``), die noch kein eigenes Bank- oder
    Kassenkonto trägt – 1800, dann 1810 … –, sonst ``None``. EINE Stelle für die Vorauswahl im Formular und für das Bankkonto der
    Ersteinrichtung: Die App rechnet in SKR04, eine Nummer aus einem anderen Kontenrahmen (1200) stünde nicht im Kontenrahmen, und
    keine Zahlung ließe sich zuordnen."""
    low, high = BANK_SKR_RANGE
    accounts = db.fetch_accounts()
    numbers = {row[2] for row in db.fetch_chart_of_accounts() if type(row[2]) is int and low <= row[2] <= high}
    return next((number for number in sorted(numbers)
                 if not any(_carries_skr_number(row[7], number) for row in accounts)), None)


def _skr_account_refusal(db, number, account_id=None, is_cash=False):
    """Der feste Satz, mit dem ein Bank- oder Kassenkonto die SKR-Nummer ``number`` nicht bekommt – sonst ``None``. ``number`` ist schon mit
    ``_form_int`` gelesen (eine Zahl, nie roher Text). ``account_id``: das Konto, das gespeichert wird (keines beim Anlegen); ``is_cash``: die Kasse.

    Geprüft wird nur ein neuer oder geänderter Wert – wer den gespeicherten zurückschickt, fragt hier nicht (so bleibt auch ein Bestand mit 1200 oder
    1460 speicherbar): (a) das Konto steht im Kontenrahmen, (b) es liegt im Bereich der Art des Kontos (``BANK_SKR_RANGE``, ``CASH_SKR_RANGE``) und
    (c) kein ANDERES eigenes Konto trägt es. Die Kasse auf 1600 legt das Konto beim Speichern selbst an (``ensure_cash_coa``), es gilt dort als
    im Kontenrahmen."""
    if db.get_coa_id_by_account_number(number) is None and not (is_cash and number == DEFAULT_CASH_ACCOUNT):
        return SKR_NOT_IN_CHART.format(n=number)
    low, high = CASH_SKR_RANGE if is_cash else BANK_SKR_RANGE
    if not low <= number <= high:
        return SKR_OUT_OF_RANGE
    if any(row[0] != account_id and _carries_skr_number(row[7], number) for row in db.fetch_accounts()):
        return SKR_IN_USE.format(n=number)
    return None


def _account_name_refusal(db, name, account_id=None):
    """Der feste Satz, mit dem ein Zahlungskonto die Bezeichnung ``name`` nicht bekommt – sonst ``None``: leer (auch nur aus Leerraum) oder
    schon die eines ANDEREN Kontos (``Accounts.Name`` ist ``UNIQUE``; verglichen wird wie in der Datenbank, Zeichen für Zeichen).
    ``account_id``: das Konto, das gespeichert wird (keines beim Anlegen) – wer seine eigene Bezeichnung zurückschickt, verstößt nie.
    Unter ``_BANK_ACCOUNT_LOCK`` aufrufen: Prüfen und Schreiben gehören zusammen."""
    if not name.strip():
        return ACCOUNT_NAME_MISSING
    if any(row[0] != account_id and row[1] == name for row in db.fetch_accounts()):
        return ACCOUNT_NAME_IN_USE
    return None


def _iban_text(value):
    """Eine IBAN, wie sie in die E-Rechnung geht: ohne Leerraum, groß – jedes andere Zeichen bleibt."""
    return ''.join(str(value or '').split()).upper()


def is_iban(value):
    """Ist ``value`` eine vollständige IBAN – die Länge ihres Landes (wo die App sie kennt) und passende Prüfziffern? Leerraum darf darin stehen, sonst nichts."""
    iban = _iban_text(value)
    return iban_checks(iban) and len(iban) == IBAN_LENGTHS.get(iban[:2], len(iban))


def _iban_refusal(db, iban, account_id=None):
    """Der feste Satz, mit dem ein Zahlungskonto die IBAN ``iban`` nicht bekommt – sonst ``None``: Sie beginnt wie eine (zwei Buchstaben, eine Ziffer), ist aber keine
    vollständige, oder ein ANDERES Konto trägt sie. Eine andere Kennung (Karten- oder Kontonummer) bleibt möglich: Mancher Kontoauszug nennt nur sie, und daran findet
    der Import das Konto; die Liste sagt, dass es keine IBAN ist. ``account_id``: das Konto, das gespeichert wird – was es schon trägt, fragt hier niemand.
    Unter ``_BANK_ACCOUNT_LOCK`` aufrufen: Prüfen und Schreiben gehören zusammen."""
    key = iban_key(iban)
    if key[:2].isalpha() and key[2:3].isdigit() and not is_iban(iban):
        return IBAN_INVALID
    if key and any(row[0] != account_id and iban_key(row[3]) == key for row in db.fetch_accounts()):
        return IBAN_IN_USE
    return None


def handle_add_bankaccount(db: Database, post_data):
    """Handle adding new bank account. Ein neues Konto ist ein reines Geschäftskonto, solange das Formular nichts anderes sagt. Die
    Bezeichnung ist Pflicht und eindeutig (``_account_name_refusal``), eine IBAN muss stimmen (``_iban_refusal``)."""
    name = post_data.get("name", [""])[0]
    holder = post_data.get("holder", [""])[0]
    iban = post_data.get("iban", [""])[0]
    bic = post_data.get("bic", [""])[0]
    bank_name = post_data.get("bank_name", [""])[0]
    skr_raw = post_data.get("skr_account", [""])[0]
    skr_account = _form_int(skr_raw, 1, 99999)
    if skr_raw.strip() and skr_account is None:
        return 303, f"/masterdata/bankaccounts?error={quote(SKR_ACCOUNT_ERROR, safe='')}"
    with _BANK_ACCOUNT_LOCK:                        # prüfen und anlegen gehören zusammen
        refusal = _account_name_refusal(db, name)
        if refusal is None and skr_account is not None:
            refusal = _skr_account_refusal(db, skr_account)
        refusal = refusal or _iban_refusal(db, iban)
        if refusal:
            return 303, f"/masterdata/bankaccounts?error={quote(refusal, safe='')}"
        business_only = _business_only_from_form(post_data)
        if not db.insert_account(name, holder, iban, bic, bank_name, skr_account=skr_account,
                                 business_only=True if business_only is None else business_only):
            # Die Datenbank lehnt die Bezeichnung ab, obwohl die Prüfung sie frei fand (ein Import hat inzwischen ein Konto so benannt)
            return 303, f"/masterdata/bankaccounts?error={quote(ACCOUNT_NAME_IN_USE, safe='')}"
    return 303, "/masterdata/bankaccounts"

def handle_update_bankaccount(db: Database, post_data):
    """Handle updating bank account. Die Bezeichnung ist Pflicht und eindeutig (``_account_name_refusal``). Bei einem Konto ohne Bank
    (``IsCash = 1``: Kasse, Verrechnungskonto) ändern sich nur Bezeichnung und Konto im Kontenrahmen: Inhaber, IBAN, BIC und Bank bleiben,
    wie sie gespeichert sind – was das Formular dafür schickt, wird nicht gelesen. Seine Art folgt aus ``IsCash`` und der Nummer, nie aus
    dem Namen."""
    account_id = _form_id(post_data.get("id", [""])[0])
    if account_id is None:
        return 400, INVALID_REQUEST
    name = post_data.get("name", [""])[0]
    holder = post_data.get("holder", [""])[0]
    iban = post_data.get("iban", [""])[0]
    bic = post_data.get("bic", [""])[0]
    bank_name = post_data.get("bank_name", [""])[0]
    skr_raw = post_data.get("skr_account", [""])[0]
    skr_account = _form_int(skr_raw, 1, 99999)
    if skr_raw.strip() and skr_account is None:
        return 303, f"/masterdata/bankaccounts/edit?id={account_id}&error={quote(SKR_ACCOUNT_ERROR, safe='')}"
    with _BANK_ACCOUNT_LOCK:                        # prüfen und ändern gehören zusammen (auch der gespeicherte Stand wird darin gelesen)
        current = db.get_account_by_id(account_id)
        if current is None:
            return 303, f"/masterdata/bankaccounts?error={quote(f'{_gone(db, account=account_id)} {NOTHING_SAVED}', safe='')}"
        is_cash = current[6] == 1
        if is_cash:                                 # ein Konto ohne Bank: seine Bankdaten bleiben, wie sie sind
            holder, iban, bic, bank_name = current[2], current[3], current[4], current[5]
        refusal = _account_name_refusal(db, name, account_id)
        if refusal:
            return 303, f"/masterdata/bankaccounts/edit?id={account_id}&error={quote(refusal, safe='')}"
        old_skr = current[7]
        if skr_account != old_skr:
            if skr_account is not None:
                refusal = _skr_account_refusal(db, skr_account, account_id, is_cash=is_cash)
                if refusal:
                    return 303, f"/masterdata/bankaccounts/edit?id={account_id}&error={quote(refusal, safe='')}"
            # Die Form eines Buchungssatzes (Bookings.EntryForm) steht seit 2.1.0 fest, und EÜR
            # und DATEV-Export lesen sie. Zeilen ohne Form (Roh-SQL), die Zuordnung der Sätze zu
            # Kasse und Dashboard, die Split-Summe und der Abgleich richten sich aber weiter nach
            # den Konten, die gerade Geldkonten sind – das Vorzeichen stammt vom Zeitpunkt der
            # Buchung bzw. des Imports. Hängen schon Sätze am alten oder am neuen Konto, würde die
            # Umstellung sie umdeuten (Ausgabe ↔ Einnahme); die Sperre bleibt.
            affected = db.count_entries_on_account_numbers([old_skr, skr_account])
            if affected:
                msg = (f'SKR-Konto nicht geändert: {affected} Buchungssätze führen das bisherige '
                       f'oder das neue Konto. Die Umstellung würde sie anders lesen als gebucht '
                       f'(Einnahme statt Ausgabe). Das Konto lässt sich nur umstellen, solange '
                       f'keine Buchungen daran hängen – z. B. vor dem ersten Import.')
                return 303, f"/masterdata/bankaccounts/edit?id={account_id}&error={quote(msg)}"
        refusal = _iban_refusal(db, iban, account_id) if _iban_text(iban) != _iban_text(current[3]) else None
        if refusal:
            return 303, f"/masterdata/bankaccounts/edit?id={account_id}&error={quote(refusal, safe='')}"
        if skr_account == DEFAULT_CASH_ACCOUNT:
            # Ältere Datenbanken kennen das Kassenkonto 1600 noch nicht – ohne das Konto im
            # Kontenrahmen bliebe die Umstellung einer Kasse auf 1600 wirkungslos.
            db.ensure_cash_coa()
        if not db.update_account(account_id, name, holder, iban, bic, bank_name, skr_account=skr_account,
                                 business_only=_business_only_from_form(post_data)):
            # wie beim Anlegen: Die Datenbank lehnt die Bezeichnung ab (inzwischen vergeben) – nichts gespeichert
            return 303, f"/masterdata/bankaccounts/edit?id={account_id}&error={quote(ACCOUNT_NAME_IN_USE, safe='')}"
    return 303, "/masterdata/bankaccounts"

def _skr_done(message):
    return 303, f"/masterdata/skr?msg={quote(message)}&type=success"


def _skr_refused(message):
    """Zurück auf den Kontenrahmen mit dem Satz, warum nichts geschehen ist (``error=``: Das Formular behält die Eingaben, ``appSubmit``)."""
    return 303, f"/masterdata/skr?error={quote(message, safe='')}"


def handle_add_skr(db: Database, post_data):
    """Handle adding new SKR entry (ID wird aus Rahmen+Nummer berechnet)."""
    from db.accounts import SKR_FRAMEWORKS
    name, group = _form_text(post_data, "name"), _form_text(post_data, "group")
    psp = _form_int(post_data.get("private_share_percent", ["0"])[0], 0, 100, default=0)
    if psp is None:
        return _skr_refused(PERCENT_ERROR)
    show = 1 if "show_in_menu" in post_data else 0
    is_standard = 1 if "is_standard" in post_data else 0
    if not name.strip():
        return _skr_refused(NAME_MISSING)
    framework_nr = _form_int(post_data.get("framework_nr", [""])[0], -999_999_999, 999_999_999)
    account = _form_int(post_data.get("account", [""])[0], -999_999_999, 999_999_999)
    if framework_nr is None or account is None:
        return _skr_refused("Rahmen-Nr. und Konto müssen Zahlen sein.")
    if framework_nr not in SKR_FRAMEWORKS:
        gueltig = ', '.join(str(n) for n in SKR_FRAMEWORKS)
        return _skr_refused(f"Ungültiger Kontenrahmen {framework_nr} (gültig: {gueltig}).")
    if account <= 0:
        return _skr_refused("Kontonummer muss größer 0 sein.")
    ok = db.insert_chart_of_accounts(framework_nr, account, name, group,
                                     is_standard=is_standard, private_share_percent=psp, show_in_menu=show)
    if not ok:
        return _skr_refused(f"Konto {account} existiert im Rahmen {framework_nr} bereits.")
    return _skr_done("Konto angelegt.")

def handle_update_skr(db: Database, post_data):
    """Handle updating SKR entry. Rahmen/Nummer (und ID) sind fix. Eine Anfrage ohne Name und Gruppe kommt nicht aus dem Formular: 400, nichts geschrieben."""
    id = _form_id(post_data.get("id", [""])[0])
    if id is None or not {"name", "group"} <= post_data.keys():
        return 400, INVALID_REQUEST
    psp = _form_int(post_data.get("private_share_percent", ["0"])[0], 0, 100, default=0)
    if psp is None:
        return _skr_refused(PERCENT_ERROR)
    gone = _gone(db, coa=id)
    if gone:
        return _skr_refused(f'{gone} {NOTHING_SAVED}')
    db.update_chart_of_accounts(id, post_data.get("framework_nr", [""])[0], post_data.get("account", [""])[0], post_data["name"][0], post_data["group"][0],
                                private_share_percent=psp, show_in_menu="show_in_menu" in post_data, is_standard="is_standard" in post_data)
    return 303, "/masterdata/skr"

def handle_delete_skr(db: Database, coa_id_val):
    """SKR-Konto löschen (nur Nicht-Standard, nur wenn nichts darauf verweist)."""
    try:
        deleted = db.delete_chart_of_accounts(coa_id_val)
    except DeleteRefused as refusal:
        return _skr_refused(str(refusal))
    return _skr_done("Konto gelöscht.") if deleted else _skr_refused("Konto konnte nicht gelöscht werden (Standard-Konto?).")

def handle_toggle_skr_menu(db: Database, coa_id_val, visible):
    """Ein SKR-Konto in den Auswahlen zeigen (``visible``) oder ausblenden. Der Stand kommt aus der Anfrage: Ein zweiter Klick oder ein älteres
    Fenster dreht ihn nicht zurück."""
    db.set_coa_show_in_menu(coa_id_val, visible)
    return 303, "/masterdata/skr"

#: Feste Sätze für Sicherung und Wiederherstellung (Seite *Daten*, ``msg=``): Klartext der Meldung kommt nur aus
#: ``backup.BackupRefused``, jeder andere Fehler wird zu diesem Satz, der volle Fehler steht im Server-Log.
BACKUP_FAILED = 'Die Sicherung ist fehlgeschlagen – Einzelheiten stehen im Server-Log.'
RESTORE_FAILED = 'Die Wiederherstellung ist fehlgeschlagen – Einzelheiten stehen im Server-Log.'
RESTORE_NO_ARCHIVE = 'Kein Archiv ausgewählt.'
#: Im Demo-Modus teilen alle Besucher ein Verzeichnis: ``POST /backup/delete`` ist dort 403 (die Seite zeigt den Knopf nicht).
BACKUP_DELETE_DEMO_REFUSED = 'Im Demo-Modus lassen sich Sicherungen nicht löschen.'
#: Der DB-Export hängt an der SQL-Konsole (About-Seite): Wer sie nicht benutzen darf, exportiert nichts – 403, nichts geschrieben.
DB_EXPORT_REFUSED = 'Der DB-Export steht nur Administratoren zur Verfügung.'


def handle_backup_create(db: Database, post_data):
    """Backup des Benutzer-Datenverzeichnisses erstellen ('db' oder 'all'). Ist die Datenbank beschädigt oder fehlt eine Datei, sagt es die
    Meldung (``backup=refused`` bzw. ``incomplete``, ``backup.problem_text``). Eine Ablehnung des Moduls
    (``BackupRefused``) nennt ihren Klartext, jeder andere Fehler ``BACKUP_FAILED`` – nie den Text der Ausnahme. Aus einer Sitzung mit
    „Angemeldet bleiben“ ``(403, FUNCTION_REMEMBERED_TEXT)``, vor allem anderen."""
    import traceback
    from . import backup as backup_mod
    if auth.remembered_request():
        return 403, FUNCTION_REMEMBERED_TEXT
    scope = post_data.get('scope', ['all'])[0]
    if scope not in ('db', 'all'):
        scope = 'all'
    try:
        made = backup_mod.create_backup(userctx.user_data_dir(), db.db_name, scope)
        result = 'refused' if made.refused else 'incomplete' if made.missing else 'ok'
        problem = backup_mod.problem_text(made)
        return 303, (f'/miscellaneous?backup={result}&file={quote(os.path.basename(made.path))}&size={made.size}'
                     + (f"&msg={quote(problem, safe='')}" if problem else ''))
    except backup_mod.BackupRefused as refused:
        if refused.__cause__ is not None:
            traceback.print_exc()                   # worauf die Meldung („Einzelheiten stehen im Server-Log“) verweist
        return 303, f"/miscellaneous?backup=error&msg={quote(str(refused), safe='')}"
    except Exception:
        traceback.print_exc()
        return 303, f"/miscellaneous?backup=error&msg={quote(BACKUP_FAILED, safe='')}"


def handle_backup_restore(db: Database, post_data):
    """Backup wiederherstellen (mode: 'overwrite' Default oder 'wipe'). Meldungen wie bei ``handle_backup_create``; ``restore=files``: Das Archiv
    enthielt keine Datenbank. ``db`` ist hier ``None``: Lässt sie sich nicht öffnen, ist das gerade der Grund, eine Sicherung zurückzuspielen.

    Das Wiederherstellen läuft allein (``dirlock.exclusive``, ``dirlock`` außen und ``backup._exclusive`` innen): Es beginnt erst, wenn
    keine andere Anfrage dieses Benutzers mehr läuft; ist das nach ``RESTORE_WAIT_SECONDS`` nicht der Fall, wird mit dem Klartext der
    Sperre abgelehnt (``DirBusy``, wie eine ``BackupRefused``) und am Datenverzeichnis nichts geändert. Ein unbekanntes Archiv wird
    vor der Sperre abgelehnt; im Demo-Modus gelten die kürzere Wartezeit und die Abkühlzeit aus ``dirlock``. Aus einer Sitzung mit
    „Angemeldet bleiben“ ``(403, FUNCTION_REMEMBERED_TEXT)``, vor allem anderen – auch vor dem Nachsehen, ob es das Archiv gibt."""
    import traceback
    from . import backup as backup_mod
    if auth.remembered_request():
        return 403, FUNCTION_REMEMBERED_TEXT
    archive = post_data.get('archive', [''])[0]
    mode = post_data.get('mode', ['overwrite'])[0]
    if not archive:
        return 303, f"/miscellaneous?restore=error&msg={quote(RESTORE_NO_ARCHIVE, safe='')}"
    user_dir = userctx.user_data_dir()
    if not backup_mod.has_archive(user_dir, archive):
        # Vor der Sperre: Ein Versuch, der nie beginnen kann, hält keine andere Anfrage auf
        return 303, f"/miscellaneous?restore=error&msg={quote(backup_mod.NOT_FOUND, safe='')}"
    # Im Demo-Modus teilen sich alle Besucher das Verzeichnis: kurz warten, nach einer Ablehnung ruhen
    timeout, cooldown = ((dirlock.DEMO_WAIT_SECONDS, dirlock.DEMO_COOLDOWN_SECONDS) if demo.is_active() else (None, 0))
    try:
        with dirlock.exclusive(user_dir, timeout=timeout, cooldown=cooldown):
            restored = backup_mod.restore_backup(user_dir, archive, wipe=(mode == 'wipe'))
        note = (backup_mod.NO_DATABASE_RESTORED if not restored.database else backup_mod.FORMER_LOST if restored.lost else
                f'Die bisherige Datenbank liegt als {restored.former} bei den Sicherungen.' if restored.former else '')
        return 303, (f"/miscellaneous?restore={'ok' if restored.database else 'files'}&file={quote(os.path.basename(archive))}"
                     + (f"&msg={quote(note, safe='')}" if note else ''))
    except (backup_mod.BackupRefused, dirlock.DirBusy) as refused:
        if refused.__cause__ is not None:
            traceback.print_exc()                   # worauf die Meldung („Einzelheiten stehen im Server-Log“) verweist
        return 303, f"/miscellaneous?restore=error&msg={quote(str(refused), safe='')}"
    except Exception:
        traceback.print_exc()
        return 303, f"/miscellaneous?restore=error&msg={quote(RESTORE_FAILED, safe='')}"


def handle_backup_delete(post_data):
    """Eine Sicherung löschen (``POST /backup/delete``, Formularfeld ``file``) – nur, was ``backup.downloadable_backups`` für den
    angemeldeten Benutzer nennt (``backup.delete_backup``). Im Demo-Modus ``(403, BACKUP_DELETE_DEMO_REFUSED)``, aus einer Sitzung mit „Angemeldet
    bleiben“ ``(403, FUNCTION_REMEMBERED_TEXT)`` – vor jedem Nachsehen im Ordner ``backup/``; sonst eine Weiterleitung
    auf die Seite Daten, ``msg=`` nennt bei Erfolg nur den Namen (aus der Liste, nicht aus der Anfrage; die Seite setzt „Sicherung gelöscht: “ davor), sonst
    der Klartext einer ``BackupRefused`` oder ``backup.DELETE_FAILED`` – nie ein Pfad, nie der Text einer Ausnahme."""
    import traceback
    from . import backup as backup_mod
    if demo.is_active():
        return 403, BACKUP_DELETE_DEMO_REFUSED
    if auth.remembered_request():
        return 403, FUNCTION_REMEMBERED_TEXT
    names = post_data.get('file', [])
    try:
        if len(names) != 1:
            raise backup_mod.BackupNotFound(backup_mod.DOWNLOAD_NOT_FOUND)
        entry = backup_mod.delete_backup(userctx.user_data_dir(), names[0])
        return 303, f"/miscellaneous?backup_delete=ok&msg={quote(entry.name, safe='')}"
    except backup_mod.BackupRefused as refused:
        if refused.__cause__ is not None:
            traceback.print_exc()                   # worauf die Meldung („Einzelheiten stehen im Server-Log“) verweist
        return 303, f"/miscellaneous?backup_delete=error&msg={quote(str(refused), safe='')}"
    except Exception:
        traceback.print_exc()
        return 303, f"/miscellaneous?backup_delete=error&msg={quote(backup_mod.DELETE_FAILED, safe='')}"


#: Reste abgebrochener Wiederherstellungen entfernen (``POST /backup/leftovers/remove``): Im Demo-Modus teilen alle Besucher ein
#: Verzeichnis – 403, die Seite zeigt den Kasten nicht. Entfernt wird nur mit dem Bestätigungswort, nur Angehaktes, nie von selbst.
LEFTOVERS_CONFIRM_WORD = 'ENTFERNEN'
LEFTOVERS_DEMO_REFUSED = 'Im Demo-Modus lassen sich keine Reste entfernen.'
LEFTOVERS_WORD_MISSING = 'Zur Bestätigung bitte ENTFERNEN eintippen – es wurde nichts geändert.'
LEFTOVERS_REMOVED = 'Reste entfernt: {folders} Ordner, {files} Zwischendateien.'
LEFTOVERS_FAILED = 'Die Reste ließen sich nicht vollständig entfernen – Einzelheiten stehen im Server-Log.'
_LEFTOVERS_COUNT_MAX = 999_999_999            # so groß darf die Zahl der Zwischendateien im Formular höchstens sein (``temp_count``)


def handle_backup_leftovers(db: Database, post_data):
    """Die angehakten Reste einer abgebrochenen Wiederherstellung entfernen (``POST /backup/leftovers/remove``, ``backup.remove_restore_leftovers``).

    Vor jedem Schreiben, in dieser Reihenfolge: Demo-Modus → ``(403, LEFTOVERS_DEMO_REFUSED)``; Sitzung mit „Angemeldet bleiben“ →
    ``(403, FUNCTION_REMEMBERED_TEXT)``; Feld ``confirm_word`` nicht genau ``ENTFERNEN`` (Leerraum außen zählt nicht) → Weiterleitung mit
    ``LEFTOVERS_WORD_MISSING``. Felder: ``folder`` (mehrfach: Ordnernamen
    ``replaced_*`` aus der Liste der Seite), ``temp_files`` (genau ``1``: die Kopien ``*.restore_tmp``) und ``temp_count`` (die Zahl der Kopien,
    die die Seite zeigte, über ``_form_int``): Mit ``temp_files`` muss die frisch gebildete Liste genau so viele nennen, sonst wird nichts entfernt
    (``backup.LEFTOVERS_CHANGED``). Was sich nicht in der frisch gebildeten Liste findet, wird ignoriert.

    Weiterleitung auf ``/miscellaneous?leftovers=ok|error&msg=…``: bei Erfolg ``LEFTOVERS_REMOVED`` mit den beiden Zahlen, sonst der
    Klartext einer ``BackupRefused`` (läuft gerade eine Sicherung oder Wiederherstellung) oder ``LEFTOVERS_FAILED`` – nie ein Pfad, nie
    der Text einer Ausnahme."""
    import traceback
    from . import backup as backup_mod
    if demo.is_active():
        return 403, LEFTOVERS_DEMO_REFUSED
    if auth.remembered_request():
        return 403, FUNCTION_REMEMBERED_TEXT
    words = post_data.get('confirm_word', [])
    if len(words) != 1 or words[0].strip() != LEFTOVERS_CONFIRM_WORD:
        return 303, f"/miscellaneous?leftovers=error&msg={quote(LEFTOVERS_WORD_MISSING, safe='')}"
    counts = post_data.get('temp_count', [])
    temp_count = _form_int(counts[0], 0, _LEFTOVERS_COUNT_MAX) if len(counts) == 1 else None
    user_dir = userctx.user_data_dir()
    try:
        referenced = backup_mod.referenced_paths(user_dir, db.stored_file_paths())
        folders, files = backup_mod.remove_restore_leftovers(
            user_dir, post_data.get('folder', []), post_data.get('temp_files', []) == ['1'], referenced, temp_count)
    except backup_mod.BackupRefused as refused:
        if refused.__cause__ is not None:
            traceback.print_exc()                   # worauf die Meldung („Einzelheiten stehen im Server-Log“) verweist
        return 303, f"/miscellaneous?leftovers=error&msg={quote(str(refused), safe='')}"
    except Exception:
        traceback.print_exc()
        return 303, f"/miscellaneous?leftovers=error&msg={quote(LEFTOVERS_FAILED, safe='')}"
    return 303, f"/miscellaneous?leftovers=ok&msg={quote(LEFTOVERS_REMOVED.format(folders=folders, files=files), safe='')}"


#: Bestand leeren (``POST /data/reset``): Im Demo-Modus teilen alle Besucher ein Verzeichnis – 403, die Seite zeigt den Kasten nicht.
RESET_DEMO_REFUSED = 'Im Demo-Modus lässt sich der Bestand nicht leeren.'
#: Wie die SQL-Konsole nur für Administratoren (``auth.admin_tools_allowed``) – sonst 403, nichts geändert. Einem Administrator in einer Sitzung mit
#: „Angemeldet bleiben“ antwortet die Route mit ``pages.FUNCTION_REMEMBERED_TEXT`` (``auth.admin_tools_remembered``), ebenfalls 403.
RESET_ADMIN_REFUSED = 'Den Bestand leeren können nur Administratoren.'
RESET_WORD_MISSING = 'Zur Bestätigung bitte LEEREN eintippen – es wurde nichts geändert.'
RESET_FAILED = 'Das Leeren ist fehlgeschlagen – Einzelheiten stehen im Server-Log.'


def handle_data_reset(db: Database, post_data):
    """Den Bestand des angemeldeten Benutzers leeren (``POST /data/reset``, ``server/stock_reset.py``, ``db/reset.py``).

    Vor jedem Schreiben, in dieser Reihenfolge: Demo-Modus → ``(403, RESET_DEMO_REFUSED)``; kein Administrator →
    ``(403, RESET_ADMIN_REFUSED)``, ein Administrator in einer Sitzung mit „Angemeldet bleiben“ → ``(403, FUNCTION_REMEMBERED_TEXT)``; Feld
    ``confirm_word`` nicht genau ``LEEREN`` (Leerraum außen zählt nicht) → Weiterleitung mit
    ``RESET_WORD_MISSING``. Dann sperrt, sichert und leert ``stock_reset.reset`` – alles außer der Einrichtung (``db/reset.py``).

    Weiterleitung auf ``/miscellaneous?reset=ok|error&msg=…``: bei Erfolg die Zusammenfassung (``stock_reset.summary``: Zahlen und der
    Name der Sicherung), sonst der Klartext einer eigenen Ablehnung (``ResetRefused``, Sperre) oder ``RESET_FAILED`` – nie der Text
    einer Ausnahme, nie ein Pfad."""
    import traceback
    from db.reset import ResetRefused
    from . import stock_reset

    if demo.is_active():
        return 403, RESET_DEMO_REFUSED
    if not auth.admin_tools_allowed():
        return 403, (FUNCTION_REMEMBERED_TEXT if auth.admin_tools_remembered() else RESET_ADMIN_REFUSED)
    words = post_data.get('confirm_word', [])
    if len(words) != 1 or words[0].strip() != stock_reset.CONFIRM_WORD:
        return 303, f"/miscellaneous?reset=error&msg={quote(RESET_WORD_MISSING, safe='')}"
    try:
        outcome = stock_reset.reset(db)
    except dirlock.DirBusy as busy:
        return 303, f"/miscellaneous?reset=error&msg={quote(stock_reset.lock_text(busy), safe='')}"
    except ResetRefused as refused:
        if refused.__cause__ is not None:
            traceback.print_exc()                   # worauf die Meldung („Einzelheiten stehen im Server-Log“) verweist
        return 303, f"/miscellaneous?reset=error&msg={quote(str(refused), safe='')}"
    except Exception:
        traceback.print_exc()
        return 303, f"/miscellaneous?reset=error&msg={quote(RESET_FAILED, safe='')}"
    return 303, f"/miscellaneous?reset=ok&msg={quote(stock_reset.summary(outcome), safe='')}"


def handle_db_export(db: Database):
    """Alle Tabellen als INSERT-Statements nach <Datenordner des Benutzers>/db-export.sql schreiben – nur für die, die die Werkzeuge des Administrators
    benutzen dürfen (``auth.admin_tools_allowed``): Sonst ``(403, DB_EXPORT_REFUSED)`` – einem Administrator in einer Sitzung mit „Angemeldet bleiben“
    ``(403, FUNCTION_REMEMBERED_TEXT)`` –, und es wird nichts geschrieben. Das Ergebnis steht
    auf der About-Seite, bei der auch der Kasten des Exports steht: ``/about?export=ok&tables=…&rows=…`` bzw. ``/about?export=error``
    (der volle Fehler steht im Server-Log, nie in der Adresse)."""
    import os
    if not auth.admin_tools_allowed():
        return 403, (FUNCTION_REMEMBERED_TEXT if auth.admin_tools_remembered() else DB_EXPORT_REFUSED)
    filepath = os.path.join(userctx.user_data_dir(), 'db-export.sql')
    try:
        tables, rows = db.export_to_sql(filepath)
        return 303, f"/about?export=ok&tables={tables}&rows={rows}"
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler steht im Server-Log, nicht in der Adresse
        return 303, "/about?export=error"


#: Der Stapel kennt nur Tag und Monat des Belegdatums, und sein Wirtschaftsjahr beginnt am 1. Januar: Ein Zeitraum über den
#: Jahreswechsel würde Buchungen des Folgejahres still auf das Jahr des Vorlaufs legen.
DATEV_YEAR_REFUSED = ('Der Zeitraum geht über den Jahreswechsel – der Stapel kennt nur Tag und Monat. '
                      'Bitte je Kalenderjahr einzeln exportieren.')

#: Jeder unerwartete Fehler des DATEV-Exports: ein fester Satz, der volle Fehler steht im Server-Log (nie der Text der Ausnahme).
DATEV_FAILED = 'Der DATEV-Export ist fehlgeschlagen – Einzelheiten stehen im Server-Log.'

#: Das Feld „Exportiert von“ des Formulars ist ungültig (``datev_keys.exported_by``): nichts wird exportiert oder gespeichert, die Meldung nennt nie den Wert.
DATEV_EXPORTED_BY_INVALID = ('Exportiert von: höchstens 25 Zeichen, ohne Anführungszeichen, Semikolon und Sonderzeichen wie das Eurozeichen, '
                             'nicht mit =, +, - oder @ am Anfang.')

#: Hinweis zum Stapel, der KEINE Rückfrage auslöst und den Stapel nicht ändert (anders als die Hinweise von ``Database.check_transfers``): Buchungssätze mit einem
#: Steuersatz über 0, für den der Export keinen BU-Schlüssel ableitet (``export_to_datev(rates_without_key=…)``: 5,5 % etwa, oder die Quelle nennt für den Satz ausdrücklich keinen). Nur die Zahl – nie Text oder Empfänger.
DATEV_UNKEYED_RATES_HINT = ('{n} Buchungssätze tragen einen Steuersatz ohne BU-Schlüssel – der Satz steht nur in der Spalte ‚EU-Steuersatz‘ bzw. gar nicht im Stapel; '
                            'bitte mit dem Steuerbüro klären.')
DATEV_UNKEYED_RATES_HINT_ONE = ('1 Buchungssatz trägt einen Steuersatz ohne BU-Schlüssel – der Satz steht nur in der Spalte ‚EU-Steuersatz‘ bzw. gar nicht im Stapel; '
                                'bitte mit dem Steuerbüro klären.')


#: Hinweis zum Stapel: Sätze, deren Steuerbetrag nicht der ist, den der Empfänger aus Brutto und BU-Schlüssel rechnet (``export_to_datev(tax_deviations=…)``).
#: Dazu bis zu ``DATEV_TAX_DATES`` Buchungsdaten zum Finden – nie Text oder Empfänger.
DATEV_TAX_HINT = ('Bei {n} Buchungssätzen (z. B. vom {dates}) passt der Steuerbetrag nicht zu Betrag und BU-Schlüssel – beim Einlesen des Stapels entsteht dort '
                  'eine andere Steuer als hier. Bitte prüfen.')
DATEV_TAX_HINT_ONE = ('Bei 1 Buchungssatz (vom {dates}) passt der Steuerbetrag nicht zu Betrag und BU-Schlüssel – beim Einlesen des Stapels entsteht dort '
                      'eine andere Steuer als hier. Bitte prüfen.')
DATEV_TAX_DATES = 3


#: Hinweis zum Stapel, wenn die Jahresbuchung der geringwertigen Wirtschaftsgüter eingeschaltet, aber nicht auf dem Stand ist (der Lauf vor dem
#: Export ist gescheitert oder ein Grund hält ihn an – ``Database.gwg_year_end_status``): Im Stapel kann sie fehlen oder veraltet sein.
DATEV_GWG_HINT = ('Die Jahresbuchung der geringwertigen Wirtschaftsgüter ist nicht auf dem Stand des Bestands (siehe Anlagenverzeichnis) – '
                  'im Stapel kann sie fehlen oder veraltet sein.')


def _datev_gwg_hint(db):
    """``DATEV_GWG_HINT``, wenn ein Grund die Jahresbuchung anhält oder ein Lauf noch etwas zu schreiben hätte – sonst leer. Lässt sich der Stand
    nicht lesen, steht der volle Fehler im Server-Log und der Hinweis gilt."""
    from db.year_end import GWG_BLOCKERS
    try:
        status = db.gwg_year_end_status()
    except Exception:
        import traceback
        traceback.print_exc()
        return DATEV_GWG_HINT
    return DATEV_GWG_HINT if status.state in GWG_BLOCKERS or status.pending else ''


def _datev_unkeyed_hint(count):
    """Der Hinweis zu ``count`` Buchungssätzen mit einem Steuersatz ohne BU-Schlüssel (``DATEV_UNKEYED_RATES_HINT``, Einzahl bei 1) – leer bei 0."""
    if not count:
        return ''
    return DATEV_UNKEYED_RATES_HINT_ONE if count == 1 else DATEV_UNKEYED_RATES_HINT.format(n=count)


def _datev_tax_hint(bookings, booking_ids):
    """Der Hinweis zu den Buchungssätzen ``booking_ids`` mit einem abweichenden Steuerbetrag (``DATEV_TAX_HINT``, Einzahl bei 1) – leer ohne einen."""
    if not booking_ids:
        return ''
    wanted = set(booking_ids)
    days = list(dict.fromkeys(row[1][:10] for row in bookings if row[0] in wanted))[:DATEV_TAX_DATES]
    dates = ', '.join(f'{day[8:10]}.{day[5:7]}.{day[:4]}' for day in days)
    return DATEV_TAX_HINT_ONE.format(dates=dates) if len(booking_ids) == 1 else DATEV_TAX_HINT.format(n=len(booking_ids), dates=dates)


class DatevStack(bytes):
    """Der Buchungsstapel (CP1252), den ``handle_datev_export`` bei Erfolg liefert: die Bytes der Datei wie immer – sie sind Byte für Byte die, die ``export_to_datev``
    schreibt –, dazu ``hint``, die Hinweise zum Stapel, die keine Rückfrage auslösen (``DATEV_UNKEYED_RATES_HINT``, ``DATEV_TAX_HINT``, ``DATEV_GWG_HINT``; ``''``, wenn es keinen gibt). Der Hinweis ist nicht
    Teil der Datei; ``server/app.py`` sendet die Bytes (``isinstance(result[0], bytes)``) und den Hinweis prozentkodiert im Kopf ``X-Datev-Hint``, den das Skript der Seite *Daten* unter dem Formular zeigt."""
    hint = ''

    def __new__(cls, data, hint=''):
        stack = super().__new__(cls, data)
        stack.hint = hint
        return stack


def _datev_entries(rows, limit=5):
    """„Datum Betrag EUR; …; und k weitere“ für die ersten ``limit`` von ``rows`` ``[(Datum, Betrag€)]`` – nie Text oder Empfänger."""
    parts = [f"{day} {fmt_eur(amount, symbol=False)} EUR" for day, amount in rows[:limit]]
    if len(rows) > limit:
        parts.append(f"und {len(rows) - limit} weitere")
    return '; '.join(parts)


def _datev_unbooked_hint(unbooked):
    """Hinweis auf Bankbewegungen ohne Buchungssatz (``Database.check_transfers``): Anzahl, Eingänge und Ausgänge getrennt statt
    einer Summe mit Vorzeichen und die ersten fünf."""
    incoming = sum(to_minor(amount) for _bid, _day, amount in unbooked if amount > 0)
    outgoing = -sum(to_minor(amount) for _bid, _day, amount in unbooked if amount < 0)
    count = ('1 Bankbewegung im Zeitraum hat keinen Buchungssatz und steht'
             if len(unbooked) == 1 else
             f'{len(unbooked)} Bankbewegungen im Zeitraum haben keinen Buchungssatz und stehen')
    return (f"{count} nicht im Stapel (Eingänge {fmt_eur(from_minor(incoming), symbol=False)} EUR, "
            f"Ausgänge {fmt_eur(from_minor(outgoing), symbol=False)} EUR) – "
            + _datev_entries([(day, amount) for _bid, day, amount in unbooked]) + '.')


def _datev_elsewhere_hint(elsewhere, elsewhere_out):
    """Hinweis 2 (``Database.check_transfers``): Überträge, deren Eingangs-Satz dieser Stapel weglässt, weil die Ausgangsseite in
    einem anderen Zeitraum steht – und, in einem eigenen Satz, Überträge mit ihrer Ausgangsseite in diesem Stapel und ihrer
    Eingangsseite außerhalb (wurde der andere Zeitraum schon exportiert, bevor beide Seiten kontiert waren, stehen sie dort auch)."""
    parts = []
    if elsewhere:
        entries = _datev_entries([(day, amount) for _eid, day, amount in elsewhere])
        if len(elsewhere) == 1:
            parts.append('1 Übertrag zwischen eigenen Konten steht mit seiner Ausgangsseite außerhalb des Zeitraums und deshalb '
                         f'nicht in diesem Stapel – {entries}. Er gehört in den Stapel des Zeitraums seiner Ausgangsseite.')
        else:
            parts.append(f'{len(elsewhere)} Überträge zwischen eigenen Konten stehen mit ihrer Ausgangsseite außerhalb des Zeitraums '
                         f'und deshalb nicht in diesem Stapel – {entries}. Sie gehören in den Stapel des Zeitraums ihrer Ausgangsseite.')
    if elsewhere_out:
        entries = _datev_entries([(day, amount) for _eid, day, amount in elsewhere_out])
        if len(elsewhere_out) == 1:
            parts.append('1 Übertrag steht mit seiner Ausgangsseite in diesem Stapel, seine Eingangsseite liegt außerhalb des '
                         'Zeitraums – wurde der andere Zeitraum schon exportiert, bevor beide Seiten kontiert waren, steht er dort '
                         f'ebenfalls: {entries}.')
        else:
            parts.append(f'{len(elsewhere_out)} Überträge stehen mit ihrer Ausgangsseite in diesem Stapel, ihre Eingangsseite liegt '
                         'außerhalb des Zeitraums – wurde der andere Zeitraum schon exportiert, bevor beide Seiten kontiert waren, '
                         f'stehen sie dort ebenfalls: {entries}.')
    return ' '.join(parts)


def _datev_doubtful_hint(doubtful, trigger=None):
    """Hinweis 3 (``Database.check_transfers``): Überträge, die möglicherweise doppelt im Stapel stehen – Eingangs-Sätze, die der
    Stapel behält, obwohl im Umfeld ein Ausgang mit Satz oder anders kontiert liegt, Ausgangs-Sätze neben einem anders kontierten
    Eingang und eigenständige Spiegel neben einer kontierten Bankbewegung. ``trigger`` (Datum, Betrag€) nennt die älteste
    Bewegung, die das Zusammenlegen sperrt oder den Hinweis auslöst – nur Datum und Betrag."""
    entries = _datev_entries([(day, amount) for _eid, day, amount in doubtful])
    cause = ('im Umfeld ist nicht jede Bankbewegung kontiert, die beiden Seiten liegen weit auseinander, oder es gibt zusätzlich '
             'einen eigenständigen Umbuchungssatz')
    if len(doubtful) == 1:
        text = (f'1 Übertrag zwischen eigenen Konten steht möglicherweise doppelt im Stapel – {cause}: {entries}. '
                'Bitte die Bankbewegungen dieses Tages prüfen.')
    else:
        text = (f'{len(doubtful)} Überträge zwischen eigenen Konten stehen möglicherweise doppelt im Stapel – {cause}: {entries}. '
                'Bitte die Bankbewegungen dieser Tage prüfen.')
    if trigger:
        text += f' (Auslöser im Umfeld: {trigger[0]} {fmt_eur(trigger[1], symbol=False)} EUR)'
    return text


def _datev_incomplete_hint(incomplete):
    """Hinweis auf Buchungssätze, die ohne Konto oder ohne Gegenkonto im Stapel stehen (``datev.lacks_account``): Anzahl und die ersten fünf."""
    count = '1 Buchungssatz im Zeitraum hat' if len(incomplete) == 1 else f'{len(incomplete)} Buchungssätze im Zeitraum haben'
    return (f'{count} kein Konto oder kein Gegenkonto, die Nummer fehlt im Stapel – '
            + _datev_entries([(day, amount) for _eid, day, amount in incomplete]) + '.')


def _datev_check(date_from, date_to, check, incomplete=()):
    """Prüfsumme des Hinweises: der Zeitraum und ALLE Einträge aller Hinweise (je Hinweisart: Satz- bzw. Bankbewegungs-ID, Datum und
    Betrag in Minor Units – auch die, die der Wortlaut nicht nennt, und der Auslöser), nicht der Wortlaut. Die Bestätigung gilt nur,
    solange nichts davon sich ändert: Wird eine Bewegung kontiert und kommt eine andere dazu, kommt der Hinweis neu."""
    parts = [date_from, date_to]
    for kind, rows in (('unbooked', check.unbooked), ('elsewhere', check.elsewhere), ('elsewhere_out', check.elsewhere_out),
                       ('doubtful', check.doubtful), *([('incomplete', incomplete)] if incomplete else ())):
        parts.append(kind + ':' + ';'.join(f'{entry_id},{day},{to_minor(amount)}' for entry_id, day, amount in rows))
    parts.append('trigger:' + (f'{check.trigger[0]},{to_minor(check.trigger[1])}' if check.trigger else ''))
    return hashlib.sha256('|'.join(parts).encode()).hexdigest()[:16]


def handle_datev_export(db: Database, post_data: dict):
    """DATEV Buchungsstapel-CSV für einen Datumsbereich erzeugen.

    Setzt dabei für alle exportierten Buchungen das Steuerdatum (DateTax)
    auf das heutige Datum und vermerkt sie als exportiert (``BookingExports``,
    ``Database.mark_datev_export``: nur der erste Export zählt, ein zweiter ändert
    den Zeitpunkt nie).

    Der Zeitraum liegt in einem Kalenderjahr (``DATEV_YEAR_REFUSED``). Unstimmige Splits sperren den Export. Danach
    sammelt ``Database.check_transfers`` Hinweise (null bis drei, in dieser Reihenfolge; dazu die Sätze ohne Konto oder Gegenkonto): Bankbewegungen im Zeitraum ohne
    Buchungssatz, die kein Spiegel der Gegenseite deckt, fehlen im Stapel; Überträge zwischen eigenen Konten, deren
    Eingangs-Satz der Stapel weglässt, weil die Ausgangsseite außerhalb des Zeitraums liegt, fehlen darin ebenfalls (und
    umgekehrt: Steht die Ausgangsseite hier und die Eingangsseite außerhalb, steht der Übertrag vielleicht auch in einem schon
    exportierten anderen Stapel); und Eingangs-Sätze, die der Stapel behält, obwohl im Umfeld ein Ausgang mit Satz oder anders
    kontiert liegt (ebenso Ausgangs-Sätze neben einem anders kontierten Eingang und eigenständige Spiegel neben einer
    kontierten Bankbewegung), stehen möglicherweise doppelt darin. Gibt es Hinweise, läuft der Export nur mit ausdrücklicher
    Bestätigung (``confirm_export`` = ``1`` und ``confirmed_check`` = ``_datev_check`` über Zeitraum und alle Einträge des frisch
    berechneten Hinweises), sonst leitet er mit dem Hinweis zurück (``datev_export=confirm``). Überträge zwischen eigenen Konten, die auf
    beiden Bankbewegungen kontiert sind, stehen nur einmal im Stapel (``Database.check_transfers``: die Eingangsseite fällt
    weg, wo es sicher zu erkennen ist); die weggelassenen Sätze bekommen kein Steuerdatum.

    Dazu gibt es Hinweise, die nie eine Rückfrage auslösen und den Stapel nicht ändern: Wie viele der exportierten Buchungssätze einen Steuersatz über 0 tragen,
    für den der Export keinen BU-Schlüssel ableitet (5,5 % etwa; ``DATEV_UNKEYED_RATES_HINT``), und bei wie vielen der Empfänger eine andere Steuer rechnet, als
    gebucht ist (``DATEV_TAX_HINT``). Gezählt wird dort, wo die Zeilen entstehen (``export_to_datev(rates_without_key=…, tax_deviations=…)``); sie stehen am
    gelieferten Stapel (``DatevStack.hint``).

    Der Stapel teilt keine Zahlung auf (``export/datev.py``): Jeder Satz steht mit seinem Betrag da, und jede ID steht einmal in ``mark_datev_export``.

    Returns:
        (DatevStack, filename) – für einen Datei-Download (der Stapel ist ``bytes``, mit dem Hinweis als ``hint``), oder
        (303, location_str)    – bei Fehler oder fehlender Bestätigung (Redirect)
    """
    import datetime
    import traceback
    from db.settings import SETTING_DATEV_EXPORTED_BY
    from export import datev as datev_module

    # Vor dem Lesen des Stapels: die Jahresbuchungen der App auf den Stand bringen – sonst fehlte dem ersten Export nach dem Jahreswechsel
    # die Buchung zum 31.12. (der Lauf nach der Anfrage käme zu spät)
    sync_year_end_bookings(db)
    try:
        date_from = post_data.get('date_from', [''])[0].strip()
        date_to   = post_data.get('date_to',   [''])[0].strip()
        if not date_from or not date_to:
            return 303, '/miscellaneous?datev_export=error&msg=Datumsbereich+fehlt'

        # Die Daten landen im Dateinamen, in der CSV und in der Antwort: nur ISO-Daten
        date_from, date_to = parse_iso_date(date_from), parse_iso_date(date_to)
        if date_from is None or date_to is None:
            return 303, '/miscellaneous?datev_export=error&msg=' + quote('Ungültiger Datumsbereich')
        if date_from > date_to:
            return 303, '/miscellaneous?datev_export=error&msg=' + quote('Das Datum ‚von‘ liegt nach ‚bis‘')
        if date_from[:4] != date_to[:4]:
            return 303, '/miscellaneous?datev_export=error&msg=' + quote(DATEV_YEAR_REFUSED)

        # Das Vorlauf-Feld „Exportiert von“: fehlt das Formularfeld, bleibt die Einstellung; ein ungültiger Wert bricht ab (nie mit dem Wert in der Meldung)
        if 'exported_by' in post_data:
            wanted = post_data['exported_by'][0].strip() if post_data['exported_by'] else ''
            if not wanted:
                if db.get_setting(SETTING_DATEV_EXPORTED_BY) is not None:
                    db.set_setting(SETTING_DATEV_EXPORTED_BY, None)
            else:
                wanted = datev_keys.exported_by(wanted)
                if wanted is None:
                    return 303, '/miscellaneous?datev_export=error&msg=' + quote(DATEV_EXPORTED_BY_INVALID, safe='')
                if wanted != db.get_setting(SETTING_DATEV_EXPORTED_BY):
                    db.set_setting(SETTING_DATEV_EXPORTED_BY, wanted)

        # Unstimmige Splits blockieren den Export: ein Stapel, in dem die
        # Buchungssätze nicht die Bankbewegung ergeben, ist in sich falsch und
        # beim Steuerbüro nur mit Rückfragen zu klären. Umbuchungen auf die
        # Wartekonten zählen nicht mit – der Rechnungsfall gilt als korrekt.
        unbalanced = db.find_unbalanced_splits(date_from, date_to)
        if unbalanced:
            # Ein Rest mit Bruchteilen eines Cents steht mit vier Stellen da – „Rest 0,00“ sagte nicht, warum der Export abgelehnt ist
            parts = [f"{d} {fmt_eur(a, symbol=False)} EUR (Rest {fmt_eur(r, symbol=False, dp=4 if to_minor(r) % 100 else 2)})"
                     for _bid, d, a, r, _t in unbalanced[:5]]
            if len(unbalanced) > 5:
                parts.append(f"und {len(unbalanced) - 5} weitere")
            msg = ('Export abgelehnt: Buchungssaetze passen nicht zur '
                   'Bankbewegung – ' + '; '.join(parts))
            return 303, f'/miscellaneous?datev_export=error&msg={quote(msg)}'

        # Was im Stapel fehlt oder doppelt stehen könnte, darf nicht still so bleiben – das kann gewollt sein (etwa im
        # Parallelbetrieb mit einer anderen Buchhaltung), also verlangt der Export eine ausdrückliche Bestätigung, und die gilt
        # nur für genau diesen Hinweis (Prüfsumme über Zeitraum und alle Einträge). Die Meldung nennt weder Text noch Empfänger
        # der Bankbewegungen.
        # Ein Übertrag zwischen eigenen Konten, auf beiden Bankbewegungen kontiert, steht nur einmal im Stapel: Die Sätze der
        # Eingangsseite fehlen (gezählt über den ganzen Bestand, nicht nur im Zeitraum) und bekommen kein Steuerdatum.
        check = db.check_transfers(date_from, date_to)
        bookings = [row for row in db.fetch_bookings_range(date_from, date_to) if row[0] not in check.omitted and not datev_module.only_for_reports(row)]
        coa_map = db.get_coa_id_to_number_map()
        incomplete = [(row[0], row[1], row[11]) for row in bookings if datev_module.lacks_account(row, coa_map)]
        hints = []
        if check.unbooked:
            hints.append(_datev_unbooked_hint(check.unbooked))
        if check.elsewhere or check.elsewhere_out:
            hints.append(_datev_elsewhere_hint(check.elsewhere, check.elsewhere_out))
        if check.doubtful:
            hints.append(_datev_doubtful_hint(check.doubtful, check.trigger))
        if incomplete:
            hints.append(_datev_incomplete_hint(incomplete))
        if hints:
            checksum = _datev_check(date_from, date_to, check, incomplete)
            if not (post_data.get('confirm_export', [''])[0] == '1'
                    and post_data.get('confirmed_check', [''])[0] == checksum):
                msg = 'Nicht exportiert: ' + ' '.join(hints) + ' Bitte bestätigen, um trotzdem zu exportieren.'
                return 303, ('/miscellaneous?datev_export=confirm'
                             f'&datev_from={date_from}&datev_to={date_to}&datev_check={checksum}&msg={quote(msg)}')

        if not bookings:
            return 303, f'/miscellaneous?datev_export=error&msg=Keine+Buchungen+im+Zeitraum+{date_from}+bis+{date_to}'
        sources = db.get_booking_sources(date_from, date_to)
        bookings = datev_module.sort_for_stack(bookings, sources)

        consultant_no, client_no = db.get_datev_numbers()
        unkeyed, deviating = [], []
        csv_bytes, exported_ids = datev_module.export_to_datev(
            bookings, coa_map, date_from, date_to,
            liquid_coa_ids=db.get_payment_coa_ids(),
            waiting_numbers=db.get_waiting_account_numbers(),
            invoices=db.get_datev_invoice_data(),
            consultant_no=consultant_no, client_no=client_no,
            rates_without_key=unkeyed, tax_deviations=deviating,
            sources=sources,
            exported_by=db.get_setting(SETTING_DATEV_EXPORTED_BY)
        )

        # Steuerdatum der exportierten Buchungen auf heute setzen und sie als exportiert vermerken – nur die Sätze, die im Stapel stehen
        today_iso = datetime.date.today().isoformat()
        db.mark_datev_export(exported_ids, today_iso)

        year = date_from[:4]
        filename = f"EXTF_Buchungsstapel_{year}_{date_from.replace('-','')}-{date_to.replace('-','')}.csv"
        hints = (_datev_unkeyed_hint(len(unkeyed)), _datev_tax_hint(bookings, deviating), _datev_gwg_hint(db))
        return DatevStack(csv_bytes, ' '.join(filter(None, hints))), filename

    except Exception:
        traceback.print_exc()
        return 303, f"/miscellaneous?datev_export=error&msg={quote(DATEV_FAILED, safe='')}"


#: Größte Anfrage des Logo-Uploads in Bytes (die Datei samt Multipart-Rahmen); die Grenze gilt vor dem Lesen
MAX_LOGO_BYTES = 5 * 1024 * 1024

_LOGO_STEM_MAX = 100             # so viele Zeichen des Namens behält ein Logo: Ein zu langer ließe sich nicht speichern
LOGO_TYPE_ERROR = 'Nur Bilddateien (PNG, JPG, GIF, WEBP) sind als Logo erlaubt.'
LOGO_SIZE_ERROR = f'Das Logo ist zu groß (höchstens {MAX_LOGO_BYTES // (1024 * 1024)} MB).'

#: Im Demo-Modus nimmt die App keine Datei eines Besuchers an (alle teilen ein Verzeichnis): ``POST /masterdata/contacts/upload-logo``
#: ist dort 403, bevor der Body gelesen wird; das Kontaktformular zeigt den Satz statt der Dateiauswahl
LOGO_DEMO_REFUSED = 'Im Demo-Modus ist das Hochladen von Logos abgeschaltet.'


def _logo_refusal(message, request_handler=None):
    """Ablehnung des Logo-Uploads als JSON. Mit ``request_handler`` wurde der Body NICHT gelesen: Die
    Verbindung wird nach der Antwort geschlossen, sonst läse der Server die ungelesenen Bytes als nächste
    Anfrage (Keep-Alive). Dann kommt die Antwort im Browser oft nicht an: Der Satz wird unter der Kennung im Kopf
    ``X-Upload-Attempt`` gemerkt (``wiso_upload.note_failure``), die Seite fragt ihn ab (``POST /wiso/fdb-upload-result``)."""
    if request_handler is not None:
        request_handler.close_connection = True
        wiso_upload.note_failure(request_handler.headers.get('X-Upload-Attempt') or '', message)
    return json.dumps({'success': False, 'error': message}).encode()


def _store_logo(name, content):
    """Ein Bild unter ``name`` im ``logos``-Ordner des Benutzers ablegen – nie über ein anderes: Mehrere Kontakte dürfen „logo.png“ hochladen. Ist der Name vergeben,
    zählt eine Nummer weiter (``logo_2.png``); liegt dort schon dasselbe Bild, gilt es. Liefert den Namen, unter dem das Bild liegt."""
    folder = userctx.user_subdir('logos')
    stem, extension = os.path.splitext(name)
    stem = stem[:_LOGO_STEM_MAX]
    for number in itertools.count(1):
        stored = f"{stem}{'' if number == 1 else f'_{number}'}{extension}"
        path = os.path.join(folder, stored)
        try:
            file = open(path, 'xb')
        except FileExistsError:
            with open(path, 'rb') as file:
                if file.read(len(content) + 1) == content:
                    return stored
            continue
        try:
            with file:
                file.write(content)
        except BaseException:
            with contextlib.suppress(OSError):
                os.remove(path)                    # nichts Halbes liegen lassen
            raise
        return stored


def handle_logo_upload(request_handler):
    """Logo-/Bild-Datei eines Kontakts hochladen (Multipart, Feld 'logofile').

    Browser geben aus Sicherheitsgründen nie den echten Dateipfad preis. Daher wird
    die Datei tatsächlich nach data/logos/ gespeichert (``_store_logo``: nie über eine
    vorhandene) und der serverseitige Pfad zurückgegeben, den das Logo-Feld dann übernimmt.

    Angenommen werden nur Bilddateien (Positivliste ``export.pdf_core.LOGO_CONTENT_TYPES``), deren
    Anfang zur Endung passt, bis ``MAX_LOGO_BYTES``. Die Größe prüft ``Content-Length`` vor dem Lesen: Fehlt
    sie, ist sie keine Zahl, 0 oder zu groß, wird abgelehnt, ohne den Body zu lesen.

    Returns: JSON-bytes {'success': bool, 'path'|'error': str}
    """
    import re as _re_logo
    from export.pdf_core import logo_content_matches, logo_extension
    from .multipart import first_file

    content_type = request_handler.headers.get('Content-Type', '')
    if 'multipart/form-data' not in content_type:
        return _logo_refusal('Kein Multipart-Upload', request_handler)
    declared = (request_handler.headers.get('Content-Length') or '').strip()
    if not (declared.isascii() and declared.isdigit()) or int(declared) == 0:
        return _logo_refusal('Keine Datei empfangen', request_handler)
    length = int(declared)
    if length > MAX_LOGO_BYTES:
        return _logo_refusal(LOGO_SIZE_ERROR, request_handler)
    raw = request_handler.rfile.read(length)
    part = first_file(content_type, raw)
    if not part or not part.content:
        return _logo_refusal('Keine Datei empfangen')

    base = os.path.basename(part.filename or 'logo')
    safe = _re_logo.sub(r'[^A-Za-z0-9._-]', '_', base) or 'logo'
    extension = logo_extension(safe)
    if not extension or not logo_content_matches(extension, part.content):
        return _logo_refusal(LOGO_TYPE_ERROR)
    # Physisch im logos-Verzeichnis des aktuellen Nutzers ablegen; in der DB und
    # nach außen bleibt der logische Pfad 'data/logos/<datei>' (kein Username in
    # der URL – der Static-Handler löst ihn pro Nutzer auf).
    try:
        stored = _store_logo(safe, part.content)
    except Exception:
        import traceback
        traceback.print_exc()                      # Einzelheiten (Pfade) nur ins Server-Log
        return _logo_refusal('Speichern fehlgeschlagen.')
    logical = '/'.join(('data', 'logos', stored))
    return json.dumps({'success': True, 'path': logical}).encode()


#: Jeder unerwartete Fehler der WISO-Importe (Textexport und Datenbank): ein fester Satz, der volle Fehler steht im Server-Log
#: (nie der Text der Ausnahme – Fehlertexte der Importer können Pfade der Datei nennen).
WISO_IMPORT_FAILED = 'Der Import ist fehlgeschlagen – Einzelheiten stehen im Server-Log.'
#: Der Textexport ist übernommen (eine Transaktion), erst der Schritt danach scheiterte
WISO_TEXT_LINK_FAILED = ('Die Datei ist übernommen, aber das Verknüpfen mit den Bankbewegungen ist gescheitert – Einzelheiten stehen im Server-Log. '
                         'Ein weiterer Import derselben Datei holt es nach.')

#: Größte Anfrage der Uploads von Belegen, Kontoauszügen und Textexporten in Bytes (``POST /receipts/upload``, ``/upload_receipts``,
#: ``/wiso/import``): ``server/app.py`` prüft sie vor dem Lesen und kennt sie unter demselben Namen. Hier steht sie, weil die Seite *Daten*
#: sie dem Textexport nennt (``pages_miscellaneous``) und eine Seite ``server.app`` nicht importieren kann.
MAX_UPLOAD_BODY = 200 * 1024 * 1024

#: Im Demo-Modus gibt es den Import der Textexporte nicht (wie den der WISO-Datenbank: keine Datei eines Besuchers auf dem Server):
#: ``POST /wiso/import`` ist dort 403, bevor der Body gelesen wird; die Seite *Daten* zeigt den Satz statt des Formulars
WISO_TEXT_DEMO_REFUSED = 'Im Demo-Modus ist der Import aus Textexporten abgeschaltet.'


def handle_wiso_import(request_handler, db: Database):
    """WISO Mein Büro CSV-Datei importieren (Multipart-Upload).

    Erwartet eine Datei im Formularfeld „csvfile" (enctype=multipart/form-data).

    Im Demo-Modus wird vor allem anderen nichts gelesen und nichts importiert (``WISO_TEXT_DEMO_REFUSED``); die Route lehnt dort
    schon vor diesem Aufruf mit 403 ab – das hier ist die zweite Schicht.

    Ein Lauf, der scheitert, ersetzt das gespeicherte Ergebnis (``failed``: der Satz der Meldung): Der Kasten der Seite zeigte sonst das des vorigen.

    Returns:
        (303, location_str) – immer ein Redirect zu /miscellaneous
    """
    from urllib.parse import quote
    from .multipart import parse_multipart

    if demo.is_active():
        return 303, '/miscellaneous?wiso_import=error&msg=' + quote(WISO_TEXT_DEMO_REFUSED, safe='')

    content_type = request_handler.headers.get('Content-Type', '')
    if 'multipart/form-data' not in content_type:
        return 303, '/miscellaneous?wiso_import=error&msg=Kein+Multipart+Form+Data'

    content_length = int(request_handler.headers['Content-Length'])
    raw = request_handler.rfile.read(content_length)

    parts = parse_multipart(content_type, raw)

    # CSRF: klassisches Multipart-Formular – Token steckt als Feld im Body
    # (das Footer-JS ergänzt es beim Submit). Aktiv, sobald die Installation
    # eingerichtet ist.
    if userctx.auth_enabled():
        csrf_part = next((p for p in parts if p.name == 'csrf' and not p.is_file), None)
        csrf_token = csrf_part.content.decode('utf-8', 'replace').strip() if csrf_part else ''
        if not auth.check_csrf(request_handler._csrf_key(), csrf_token):
            return 303, '/miscellaneous?wiso_import=error&msg=Ung%C3%BCltiges+Sicherheits-Token'

    # Datei-Inhalt aus Multipart-Body extrahieren (robuster email-Parser)
    part = next((p for p in parts if p.is_file), None)
    csv_bytes = part.content if part else None
    if not csv_bytes:
        return 303, '/miscellaneous?wiso_import=error&msg=Keine+Datei+im+Upload'
    filename = os.path.basename(part.filename or '')

    def failed(text, result=None):
        _store_import_result('wiso_import_result.json', {**(result or {}), 'filename': filename, 'failed': text})
        return 303, f"/miscellaneous?wiso_import=error&msg={quote(text, safe='')}"

    result = None
    try:
        result = db.import_wiso_csv(csv_bytes)
        if result['format'] not in ('original', 'table'):
            return failed(result['errors'][0])              # nichts gelesen: ein Fehler, kein „Import abgeschlossen“

        # Nach WISO-Import: Bank↔Entry-Verknüpfung durchführen
        link_result = db.link_bank_to_entries()
        _store_import_result('wiso_import_result.json', {**result, 'filename': filename})
        missing = {*result.get('missing_coa', ()), *result.get('missing_counter_coa', ())}
        return 303, (
            f'/miscellaneous?wiso_import=ok'
            f'&file={quote(filename)}'
            f'&imported={result["imported"]}&updated={result["updated"]}&skipped={result["skipped"]}'
            f'&err_count={len(result["errors"])}'
            f'&not_found={len(result.get("not_found", []))}'
            f'&missing={len(missing)}&unclear={result.get("unclear_count", 0)}&held={result.get("held", 0)}'
            f'&possible={result.get("possible_duplicates_count", 0)}&conflicts={result.get("form_conflicts_count", 0)}'
            f'&linked={link_result.get("linked", 0)}'
            f'&resolved={link_result.get("resolved", 0)}'
        )
    except Exception:
        import traceback
        traceback.print_exc()
        return failed(WISO_TEXT_LINK_FAILED if result else WISO_IMPORT_FAILED, result)


#: Dateinamen, die WISO Mein Büro im DB-Verzeichnis anlegt (unter diesen Namen liegt der Upload, siehe ``wiso_upload``).
WISO_CLIENT_DB = wiso_upload.WISO_CLIENT_DB
WISO_STANDARD_DB = wiso_upload.WISO_STANDARD_DB

#: Der Import aus der WISO-Datenbank ist für einen leeren Bestand gedacht: Ist ``Bookings`` nicht leer, läuft er nur mit
#: ausdrücklicher Bestätigung (Pflicht-Kästchen ``confirm_existing`` im Formular, Wert genau ``1``).
WISO_FDB_STOCK_REFUSED = 'Der Bestand ist nicht leer – bitte den Import ausdrücklich bestätigen.'

#: Zur Kennung des Formulars gibt es keine hochgeladene Mandantendatei (mehr): Jeder Import löscht seinen Zwischenordner.
WISO_FDB_UPLOAD_MISSING = 'Die hochgeladene Datei wurde nicht gefunden – bitte erneut hochladen.'

#: Die hochgeladene Datei trägt Daten außerhalb der Grenzen einer WISO-Datenbank (``importers/wiso_fdb/ods.py``: Satz, Blob, Seitengröße):
#: Es wurde nichts importiert.
WISO_FDB_LIMIT = ('Die hochgeladene Datei enthält Daten außerhalb der Grenzen einer WISO-Datenbank und wird nicht gelesen. '
                  'Es wurde nichts importiert.')

#: Die hochgeladene Datei ist keine lesbare WISO-Datenbank: Es wurde nichts importiert.
WISO_FDB_UNREADABLE = ('Die hochgeladene Datei ließ sich nicht als WISO-Datenbank lesen – bitte DB1.FDB (und DB0.FDB) '
                       'aus dem DB-Verzeichnis von WISO wählen. Es wurde nichts importiert.')

#: Ebenso, wenn nur die zweite Datei keine ist (``importers.wiso_fdb.StandardChartError``).
WISO_FDB_STANDARD_UNREADABLE = ('Die zweite Datei ist kein Standard-Kontenrahmen von WISO – bitte DB0.FDB aus dem DB-Verzeichnis wählen oder das Feld '
                                'leer lassen. Es wurde nichts importiert.')

#: Einer Datei fehlen Teile, auf die sie selbst verweist (``WisoDatabase.missing_pages``): eine abgebrochene Kopie oder eine, während WISO schrieb.
WISO_FDB_INCOMPLETE = ('Die Datenbankdatei ist unvollständig oder beschädigt: Es fehlen Teile, auf die sie verweist. Es wurde nichts importiert. '
                       'Bitte WISO schließen, die Datei neu kopieren und noch einmal hochladen.')

#: Der Import brach ab, nachdem er schon geschrieben hatte. ``{written}``: was dazugekommen ist (:func:`_written_by_import`).
WISO_FDB_ABORTED = ('Der Import ist mittendrin abgebrochen – Einzelheiten stehen im Server-Log. Schon übernommen: {written}. '
                    'Ein weiterer Import ergänzt den Rest.')

#: Ebenso, wenn dabei nichts dazugekommen ist, es aber Buchungen gab: Ob er an ihnen schon etwas nachgetragen hat, sagt kein Zähler.
WISO_FDB_ABORTED_EMPTY = ('Der Import ist abgebrochen – Einzelheiten stehen im Server-Log. Neu angelegt ist nichts, vorhandene Buchungen können aber schon '
                          'ergänzt sein. Ein weiterer Import holt den Rest nach.')


def _without_upload_path(value, token):
    """``value`` – ein Text oder beliebig verschachtelte Listen, Tupel und Wörterbücher aus Texten – ohne den Pfad des
    Zwischenordners zu ``token``, mit und ohne abschließenden Trenner und auch in der aufgelösten und der Schreibweise, in der
    ein ``OSError`` Pfade nennt (Rückstriche doppelt). Fehlertexte der Importer nennen den Pfad der Datei; er gehört nicht in
    die Antwort, die Weiterleitung und ``wiso_fdb_result.json`` – von ``<Ordner>/DB1.FDB`` bleibt ``DB1.FDB``."""
    folder = wiso_upload.folder_path(token)
    if folder is None:
        return value
    bases = {folder, os.path.abspath(folder), os.path.realpath(folder)}
    bases |= {base.replace('\\', '\\\\') for base in bases}
    variants = sorted({base + trailer for base in bases for trailer in ('', '/', '\\', '\\\\')}, key=len, reverse=True)

    def clean(item):
        if isinstance(item, str):
            for variant in variants:
                item = item.replace(variant, '')
            return item
        if isinstance(item, dict):
            return {clean(key): clean(inner) for key, inner in item.items()}
        if isinstance(item, (list, tuple)):
            return [clean(inner) for inner in item]
        return item

    return clean(value)


def _written_by_import(db, before):
    """Was seit der Zählung ``before`` (``Database.wiso_import_counts``) dazugekommen ist: „1.234 Buchungen, 1 Anlage“. Leer ohne Zuwachs und wenn sich der
    Bestand nicht zählen lässt (``before`` ist dann ``None``) – gerufen wird es nach einem Fehler, und der kann die Datenbank selbst betreffen."""
    if before is None:
        return ''
    names = (('Bookings', 'Buchung', 'Buchungen'), ('Assets', 'Anlage', 'Anlagen'), ('Contacts', 'Kontakt', 'Kontakte'), ('Invoices', 'Rechnung', 'Rechnungen'),
             ('Accounts', 'Zahlungskonto', 'Zahlungskonten'), ('ChartOfAccounts', 'Konto im Kontenrahmen', 'Konten im Kontenrahmen'))
    try:
        after = db.wiso_import_counts()
    except Exception:
        import traceback
        traceback.print_exc()
        return ''
    added = [(after[table] - before[table], one, many) for table, one, many in names]
    return ', '.join(f'{f"{count:,}".replace(",", ".")} {one if count == 1 else many}' for count, one, many in added if count > 0)


def handle_wiso_fdb_import(db: Database, post_data):
    """Import direkt aus der WISO-Datenbank (Firebird-Datei).

    Die Mandantendatei (``DB1.FDB``, dazu optional der Standard-Kontenrahmen ``DB0.FDB``) kommt als Upload: Der Browser hat sie
    vorher über ``POST /wiso/fdb-upload`` in einen Zwischenordner des Benutzers gelegt (``server/wiso_upload.py``) und nennt
    im Formular nur dessen Kennung (``upload``). Ein Pfad aus der Anfrage wird nie gelesen. **Der Zwischenordner wird in jedem
    Fall gelöscht** – nach dem Import, bei einem Blocker, einem Fehler und jeder Ablehnung.

    Im Demo-Modus wird nichts importiert. Der Import ist für einen leeren Bestand gedacht: Ist ``Bookings`` nicht leer
    (``Database.wiso_import_stock``) und ``confirm_existing`` nicht ``1``, wird
    **vor** jedem Zugriff auf die Datei nichts importiert und die Seite meldet
    :data:`WISO_FDB_STOCK_REFUSED`. ``Database.import_wiso_fdb`` selbst prüft das nicht.

    Meldungen, Ergebnisdatei und Weiterleitung nennen nie den Pfad des Zwischenordners (``_without_upload_path``);
    ``result['file']`` ist ``DB1.FDB``. Ein unerwarteter Fehler wird zu ``WISO_IMPORT_FAILED`` (der volle Fehler steht im
    Server-Log, nicht in der Weiterleitung) – hatte der Import schon geschrieben, zu ``WISO_FDB_ABORTED`` mit dem, was dazugekommen ist, ohne
    Zuwachs bei vorhandenen Buchungen zu ``WISO_FDB_ABORTED_EMPTY``.
    Jeder Lauf, der scheitert, ersetzt auch das gespeicherte Ergebnis (``failed``: der Satz der Meldung): Der Kasten der Seite zeigte sonst das des
    vorigen Laufs.

    Returns:
        (303, location_str) – immer ein Redirect zu /miscellaneous
    """
    from urllib.parse import quote

    def flag(name):
        return post_data.get(name, ['0'])[0] in ('1', 'on', 'true')

    def failed(text, result=None):
        _store_fdb_result({**(result or {}), 'file': WISO_CLIENT_DB, 'failed': text})
        return 303, f"/miscellaneous?wiso_fdb=error&msg={quote(text, safe='')}"

    token = post_data.get('upload', [''])[0]
    try:
        if demo.is_active():
            return 303, f'/miscellaneous?wiso_fdb=error&msg={quote(wiso_upload.DEMO_REFUSED)}'
        if db.wiso_import_stock()['bookings'] > 0 and post_data.get('confirm_existing', [''])[0] != '1':
            return 303, f'/miscellaneous?wiso_fdb=error&msg={quote(WISO_FDB_STOCK_REFUSED)}'

        with_assets = flag('with_assets')
        with_invoices = flag('with_invoices')
        # Erst markieren, dann die Dateien nennen: Ab dem Marker schreibt kein Upload mehr in den Ordner (``wiso_upload.store`` lehnt
        # ab), der Import liest also genau die Dateien, die ``files`` ihm nennt – beide Schritte (Buchungen, Zahlungen) dieselben.
        wiso_upload.mark_importing(token)
        client, standard = wiso_upload.files(token)
        if client is None:
            return 303, f'/miscellaneous?wiso_fdb=error&msg={quote(WISO_FDB_UPLOAD_MISSING)}'

        result = before = None
        booked = []                     # nicht mehr leer, sobald der Import die Buchungen geschrieben hat
        try:
            before = db.wiso_import_counts()
            result = _without_upload_path(db.import_wiso_fdb(client, standard, with_assets=with_assets, with_invoices=with_invoices,
                                                             on_booked=lambda: booked.append(True)), token)
            result['file'] = WISO_CLIENT_DB
            result['standard_chart'] = WISO_STANDARD_DB if standard else ''
            if result.get('unreadable'):
                # Nichts gelesen, nichts geschrieben: ein Fehler, kein „Import abgeschlossen“
                return failed(WISO_FDB_LIMIT if result.get('too_large') else WISO_FDB_INCOMPLETE if result.get('incomplete')
                              else WISO_FDB_STANDARD_UNREADABLE if result.get('standard_unreadable') else WISO_FDB_UNREADABLE, result)
            if result['blocker']:
                _store_fdb_result(result)
                return 303, ('/miscellaneous?wiso_fdb=incompatible'
                             f'&msg={quote("; ".join(result["blocker"])[:300])}')

            link_result = db.link_bank_to_entries()
            result['linked'] = link_result.get('linked', 0)
            result['resolved'] = link_result.get('resolved', 0)
            if with_invoices:
                # Erst jetzt: die Zahlung soll an der Bankbewegung hängen, und die
                # steht erst nach dem Abgleich an den Buchungssätzen.
                payments = _without_upload_path(db.link_wiso_invoice_payments(client, standard), token)
                for key in ('payments_linked', 'payments_added', 'payment_warnings'):
                    result[key] = payments[key]
                result['errors'] += payments['errors']
            _store_fdb_result(result)

            return 303, (
                f'/miscellaneous?wiso_fdb=ok'
                f'&file={quote(WISO_CLIENT_DB)}'
                f'&imported={result["imported"]}&skipped={result["skipped"]}'
                f'&adopted={result.get("adopted", 0)}'
                f'&possible={result.get("possible_duplicates_count", 0)}'
                f'&regrouped={result.get("regrouped_rows", 0)}&orphans={result.get("orphaned_rows_count", 0)}'
                f'&assets={result["assets"]}&afa={result["depreciations"]}'
                f'&customers={result["customers"]}&invoices={result["invoices"]}'
                f'&items={result["invoice_items"]}'
                f'&payments={result["payments_linked"]}'
                f'&created_coa={len(result["created_coa"])}'
                f'&missing_coa={len(result["missing_coa"])}'
                f'&hints={len(result["hints"])}'
                f'&refused={len(result["invoices_refused"]) + len(result["customers_refused"]) + len(result["errors"])}'
                f'&linked={result["linked"]}&resolved={result["resolved"]}'
            )
        except StockChanged:
            # Vor dem Schreiben der Buchungen abgebrochen: ein fester Satz, nichts aus dem Bestand
            return failed(STOCK_CHANGED)
        except Exception:
            import traceback
            traceback.print_exc()
            written = _written_by_import(db, before)
            return failed(WISO_FDB_ABORTED.format(written=written) if written else WISO_FDB_ABORTED_EMPTY if booked and before['Bookings']
                          else WISO_IMPORT_FAILED, result)
    finally:
        wiso_upload.discard(token)


def _store_fdb_result(result):
    _store_import_result('wiso_fdb_result.json', result)


def _store_import_result(name, result):
    """Detailergebnis eines Imports für die Anzeige auf /miscellaneous ablegen."""
    path = os.path.join(userctx.user_data_dir(), name)
    try:
        with open(path, 'w', encoding='utf-8') as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
    except Exception:
        pass                                    # Anzeige ist nicht kritisch


# ── SQL-Konsole ──────────────────────────────────────────────────────────────
# Zwei Modi; das Formularfeld ``write`` mit genau dem Wert ``1`` schaltet den Schreibmodus ein, alles andere (auch
# fehlend) bleibt im Lesemodus:
#  * Lesemodus (Standard): PRAGMA query_only = ON und ein Authorizer, der nur Abfragen durchlässt. Jeder Befehl läuft für
#    sich, ein Fehler stoppt die folgenden nicht. Der MCP-Server (tools/mcp_ubuchhaltung.py) schickt nie ``write``.
#  * Schreibmodus: Fremdschlüssel an, ein Wachstumslimit für die Datei und EINE Transaktion (BEGIN IMMEDIATE durch den
#    Handler) für alle Befehle: Der erste Fehler, ein Abbruch (Zeit, Platte) oder ein scheiterndes COMMIT nimmt alles
#    zurück; erst danach gehen die schreibenden Befehle ins SQL-Protokoll.
# PRAGMAs laufen in der Konsole nur per Positivliste, alles andere ist gesperrt:
#  * _CONSOLE_PRAGMAS_WITH_ARG: auch mit Argument/Wert erlaubt (Abfragen, Prüfläufe,
#    Verbindungseinstellungen),
#  * _CONSOLE_PRAGMAS_READ: nur OHNE Argument erlaubt, dann fragen sie bloß ab.
# Gesperrt sind damit user_version=…, journal_mode=…, writable_schema usw., die in
# Migration und Datensicherung eingreifen, aber auch Aufrufe ohne Argument, die die
# Datenbank verändern (optimize, incremental_vacuum, wal_checkpoint), und unbekannte
# Namen. Die Tabellenfunktionen pragma_<name> meldet SQLite mit derselben Aktion
# (SQLITE_PRAGMA, Name und Argument wie bei PRAGMA) – sie fallen unter dieselbe Regel.
_CONSOLE_PRAGMAS_WITH_ARG = frozenset({
    'table_info', 'table_xinfo', 'table_list', 'index_list', 'index_info',
    'index_xinfo', 'foreign_key_list', 'foreign_key_check', 'integrity_check',
    'quick_check', 'foreign_keys', 'defer_foreign_keys', 'case_sensitive_like',
})
# database_list fehlt mit Absicht: Es nennt den Serverpfad der Datenbankdatei (auch als Tabellenfunktion pragma_database_list).
_CONSOLE_PRAGMAS_READ = frozenset({
    'user_version', 'schema_version', 'application_id', 'data_version',
    'journal_mode', 'synchronous', 'locking_mode', 'page_size', 'page_count',
    'max_page_count', 'freelist_count', 'encoding', 'auto_vacuum', 'cache_size',
    'busy_timeout', 'secure_delete', 'temp_store', 'recursive_triggers',
    'collation_list', 'compile_options', 'function_list',
    'module_list', 'pragma_list',
})

# Grenzen je Anfrage: Eine endlose rekursive CTE hielte sonst die Sperre auf der
# Datenbank und einen Thread bis zum Neustart; zeroblob(1000000000) oder eine riesige
# Ausgabe könnten den Prozess per Speichermangel beenden. Als Modulkonstanten, damit
# Tests sie klein setzen können (handle_execute_sql liest sie bei jedem Aufruf).
_CONSOLE_TIME_LIMIT_S = 60              # alle Befehle einer Anfrage zusammen, inkl. Lesen der Ergebnisse (Fortschrittshandler und Wächter)
_CONSOLE_PROGRESS_STEPS = 1000          # der Fortschrittshandler läuft alle n VM-Schritte (Zeit- und Plattenprüfung)
_CONSOLE_MAX_VALUE_BYTES = 2_000_000    # größter einzelner Wert (SQLITE_LIMIT_LENGTH, ab Python 3.11)
_CONSOLE_MAX_COLUMNS = 250              # Spalten je Ergebnis/Tabelle (SQLITE_LIMIT_COLUMN, ab Python 3.11)
_CONSOLE_MAX_OUTPUT_ROWS = 200_000      # Zeilen der Ausgabe je Anfrage (Kopfzeilen mitgezählt)
_CONSOLE_MAX_OUTPUT_BYTES = 20_000_000  # Bytes der Ausgabe und der Fehlertexte je Anfrage, wie die JSON-Antwort sie trägt (_console_json_size)
# Seit 2.3.11: Grenzen der Eingabe (_console_statements prüft sie, bevor etwas läuft), der Fehlerliste und der Platte.
_CONSOLE_MAX_SQL_BYTES = 10_000_000     # UTF-8-Bytes der Eingabe (die Anfrage selbst endet ohnehin bei MAX_FORM_BODY)
_CONSOLE_MAX_STATEMENTS = 200_000       # Befehle je Anfrage
_CONSOLE_MAX_SPLIT_TRIES = 2_000        # je Befehl geprüfte Semikolons: sonst würde ein Text voller Semikolons quadratisch
_CONSOLE_MAX_SPLIT_SCAN = 500_000_000   # … und so viele Zeichen darf das Trennen insgesamt erneut lesen (Semikolons in Texten)
_CONSOLE_MAX_ERRORS = 100               # Einträge in "errors"; weitere fasst eine Zeile „… n weitere Fehler“ zusammen
_CONSOLE_MAX_ERROR_CHARS = 2000         # Zeichen je Eintrag in "errors" (ein längerer endet auf „…“); die Bytes zählen in die Grenze der Ausgabe
_CONSOLE_MAX_GROWTH_BYTES = 1_000_000_000   # Schreibmodus: so viel darf die Datenbankdatei wachsen (PRAGMA max_page_count)
_CONSOLE_MIN_FREE_BYTES = 256_000_000   # freier Platz im Datenordner und in den Temp-Ordnern: sinkt er darunter, bricht die Anfrage ab
_CONSOLE_MAX_DISK_BYTES = 1_000_000_000  # … ebenso, wenn der freie Platz seit Beginn der Anfrage um mehr gesunken ist
_CONSOLE_DISK_CHECK_INTERVAL_S = 0.25   # der Platz wird im Fortschrittshandler gemessen, wenn seit der letzten Messung so viele Sekunden vergangen sind

# Meldungen der Konsole. Sie stehen fest hier (nie Pfade oder Daten der Anfrage), Tests prüfen den Wortlaut.
CONSOLE_READONLY = 'nicht erlaubt – die Konsole läuft nur lesend; zum Ändern „Schreiben erlauben“ ankreuzen'
CONSOLE_DENIED = ('nicht erlaubt – ATTACH, DETACH, VACUUM sowie verändernde oder unbekannte PRAGMAs sind in der Konsole '
                  'gesperrt, ebenso die Funktionen fts3_tokenizer und load_extension')
CONSOLE_DENIED_WRITE = (CONSOLE_DENIED + '; im Schreibmodus außerdem BEGIN, COMMIT, ROLLBACK, SAVEPOINT, RELEASE und '
                        'PRAGMA foreign_keys mit Wert (die Befehle laufen dort in einer eigenen Transaktion)')
CONSOLE_NOTHING_CHANGED = ('Nichts wurde geändert – im Schreibmodus laufen alle Befehle einer Anfrage in einer '
                           'Transaktion.')
CONSOLE_BUSY = 'Es läuft bereits eine Anfrage der SQL-Konsole – bitte warten.'
CONSOLE_LOCKED = ('Die Datenbank ist gerade gesperrt (ein anderer Vorgang schreibt) – nichts wurde ausgeführt. '
                  'Bitte gleich noch einmal versuchen.')
CONSOLE_LOG_WARNING = 'Die Änderungen sind gespeichert, ließen sich aber nicht ins SQL-Protokoll schreiben.'
# Jede Ausnahme, die kein sqlite3.Error ist (ein Fehler im Programm): derselbe Satz wie ``server.app.INTERNAL_ERROR_TEXT``, der volle Fehler steht im Server-Log.
CONSOLE_INTERNAL_ERROR = 'Interner Fehler – Einzelheiten stehen im Server-Log.'

# Eine Anfrage der Konsole zur Zeit (je Prozess): Jede läuft bis zu 60 s, hält im Schreibmodus die Schreibsperre der
# Datenbank und belegt eine Verbindung samt Speicher – mehrere übereinander könnten den Server lahmlegen.
_console_lock = threading.Lock()


# SQL-Funktionen, die aus der Datenbank hinausführen. fts3_tokenizer gibt in SQLite-Builds
# mit ENABLE_FTS3_TOKENIZER (Debian/Ubuntu, also auch das Docker-Image) Speicheradressen
# preis und springt eine übergebene Adresse an – damit lässt sich der Server zum Absturz
# bringen und fremder Code ausführen. load_extension lädt beliebige Bibliotheken.
_CONSOLE_FUNCTIONS_DENIED = frozenset({'fts3_tokenizer', 'load_extension'})


def _console_authorizer(action, arg1, arg2, dbname, source):
    """Hält die SQL-Konsole in der eigenen Datenbank.

    ATTACH/DETACH würden andere Dateien öffnen (auth.db, Datenbanken anderer
    Nutzer); VACUUM (auch VACUUM INTO) läuft intern über ATTACH und ist damit
    ebenfalls gesperrt. PRAGMAs: siehe Positivlisten oben; gesperrte Funktionen:
    _CONSOLE_FUNCTIONS_DENIED. Diese Sperren nicht aufweichen.
    """
    import sqlite3
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA:
        name = (arg1 or '').lower()
        if name in _CONSOLE_PRAGMAS_WITH_ARG or (arg2 is None and name in _CONSOLE_PRAGMAS_READ):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or '').lower() in _CONSOLE_FUNCTIONS_DENIED:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


# Was der Authorizer im Lesemodus durchlässt: Abfragen, Lesen, Funktionen, rekursive Abfragen und – nach den Positivlisten
# von _console_authorizer – PRAGMAs. Jede andere Aktion (INSERT, UPDATE, DELETE, CREATE …, Transaktionen, Savepoints,
# ANALYZE, REINDEX …) verlangt etwas Schreibendes.
_CONSOLE_READ_ACTIONS = frozenset({
    sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE,
    sqlite3.SQLITE_PRAGMA,
})


class _ConsoleAuthorizer:
    """Der Authorizer einer Anfrage der SQL-Konsole (``Connection.set_authorizer``).

    Die Sperren von ``_console_authorizer`` gelten in beiden Modi. Im Lesemodus lässt er darüber hinaus nur
    ``_CONSOLE_READ_ACTIONS`` durch. Im Schreibmodus sperrt er zusätzlich BEGIN, COMMIT, ROLLBACK, SAVEPOINT und
    ``PRAGMA foreign_keys`` mit Wert: Alle Befehle laufen dort in der einen Transaktion des Handlers, und das PRAGMA wäre
    in ihr wirkungslos. ``wrote`` merkt sich, ob der zuletzt geprüfte Befehl etwas Schreibendes verlangt hat – der Handler
    setzt es vor jedem Befehl zurück und legt die Verbindung ohne Statement-Cache an, damit SQLite jeden Befehl neu prüft.
    """

    def __init__(self, write):
        self.write = write
        self.wrote = False

    def __call__(self, action, arg1, arg2, dbname, source):
        if _console_authorizer(action, arg1, arg2, dbname, source) != sqlite3.SQLITE_OK:
            return sqlite3.SQLITE_DENY
        if self.write:
            if action in (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT):
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_PRAGMA and (arg1 or '').lower() == 'foreign_keys' and arg2 is not None:
                return sqlite3.SQLITE_DENY
        if action not in _CONSOLE_READ_ACTIONS:
            if not self.write:
                return sqlite3.SQLITE_DENY
            self.wrote = True
        return sqlite3.SQLITE_OK


class _ConsoleRefused(Exception):
    """Die Eingabe überschreitet eine Grenze der Konsole; ``str(…)`` ist der Text für den Nutzer."""


#: Der Leerraum, den SQLite beim Zerlegen eines Befehls kennt (``_console_statements``, ``_console_log_text``): Leerzeichen, Tabulator, Zeilenumbruch,
#: Seitenvorschub, Wagenrücklauf. Anderer Leerraum (ein geschütztes Leerzeichen, U+2028 …) gehört zu einem Bezeichner und darf am Rand nicht wegfallen.
_SQLITE_SPACE = ' \t\n\f\r'


def _console_statements(sql):
    """Die Befehle einer Eingabe der SQL-Konsole als Liste.

    Getrennt wird an einem ``;`` nur dort, wo ``sqlite3.complete_statement`` den Text seit dem letzten Befehl als vollständig
    ansieht: Semikolons in Zeichenketten, Kommentaren und Rümpfen von Triggern (``BEGIN … END;``) trennen nichts. Der Rest
    ohne abschließendes ``;`` ist der letzte Befehl; leere Befehle (nur Leerraum oder ``;``) entfallen. Als Leerraum am Rand eines Befehls zählt nur der von SQLite
    (``_SQLITE_SPACE``), nie Unicode-Leerraum: Ausgeführt wird, was eingegeben wurde. Die Grenzen
    (_CONSOLE_MAX_SQL_BYTES, _CONSOLE_MAX_STATEMENTS, _CONSOLE_MAX_SPLIT_TRIES, _CONSOLE_MAX_SPLIT_SCAN) gelten vor jeder
    Ausführung: Wer sie überschreitet, bekommt ``_ConsoleRefused`` mit Klartext, und nichts läuft.
    """
    if len(sql.encode('utf-8', 'replace')) > _CONSOLE_MAX_SQL_BYTES:
        raise _ConsoleRefused(f'Die Eingabe ist zu groß (höchstens {_CONSOLE_MAX_SQL_BYTES} Bytes) – '
                              'nichts wurde ausgeführt.')
    if '\x00' in sql:
        raise _ConsoleRefused('Die Eingabe enthält ein Nullzeichen – nichts wurde ausgeführt.')
    too_many = (f'Die Eingabe enthält zu viele Befehle (höchstens {_CONSOLE_MAX_STATEMENTS}) – '
                'nichts wurde ausgeführt.')
    commands = []
    start = tries = rescanned = 0
    position = sql.find(';')
    while position != -1:
        piece = sql[start:position + 1]
        try:
            complete = sqlite3.complete_statement(piece)
        except ValueError:                              # ein einzelnes Surrogat-Zeichen lässt sich nicht kodieren
            raise _ConsoleRefused('Die Eingabe enthält ein ungültiges Zeichen – nichts wurde ausgeführt.') from None
        if complete:
            start, tries = position + 1, 0
            if piece.replace(';', '').strip(_SQLITE_SPACE):
                commands.append(piece.strip(_SQLITE_SPACE))
                if len(commands) > _CONSOLE_MAX_STATEMENTS:
                    raise _ConsoleRefused(too_many)
        else:
            tries += 1
            rescanned += len(piece)
            if tries > _CONSOLE_MAX_SPLIT_TRIES or rescanned > _CONSOLE_MAX_SPLIT_SCAN:
                raise _ConsoleRefused(f'Befehl {len(commands) + 1}: zu viele Semikolons in einer Zeichenkette oder einem '
                                      'Kommentar – nichts wurde ausgeführt.')
        position = sql.find(';', position + 1)
    rest = sql[start:].strip(_SQLITE_SPACE)
    if rest:
        commands.append(rest)
        if len(commands) > _CONSOLE_MAX_STATEMENTS:
            raise _ConsoleRefused(too_many)
    return commands


def _console_log_text(command):
    """Der Befehl, wie ihn das SQL-Protokoll ablegt: ohne Kommentare und ohne das abschließende Semikolon.

    Ein Eintrag der Konsole in sql_operations.sql trägt so nur, was der Befehl ausführt – ein Zeilenkommentar vor dem Rest des Befehls
    verschluckte beim Nachspielen sonst Zeilen, die er nicht meint. Zeichenketten und Bezeichner in Anführungszeichen bleiben unberührt
    (Zerlegung: ``document_parser.sql_pieces``, dieselbe wie in ``DocumentParser.log_sql``). Am Rand fällt nur der Leerraum von SQLite weg
    (Leerzeichen, Tabulator, Zeilenumbruch, Seitenvorschub, Wagenrücklauf), nie Unicode-Leerraum: Ein Bezeichner darf auf ein geschütztes
    Leerzeichen enden."""
    kept = []
    for kind, text in sql_pieces(command):
        if kind != 'comment':
            kept.append(text)
        elif text.startswith('--'):
            kept.append('\n' if text.endswith('\n') else '')        # das Zeilenende bleibt, der Kommentar davor geht
        else:
            kept.append(' ')
    return ''.join(kept).strip(_SQLITE_SPACE).rstrip(';').rstrip(_SQLITE_SPACE)


def _console_write_log(commands):
    """Die schreibenden Befehle einer festgeschriebenen Anfrage ins SQL-Protokoll (``DocumentParser.log_sql``, wie überall,
    Beschreibung ``SQL-Konsole (<Benutzer>)``). ``False``, wenn das Protokoll sich nicht schreiben ließ – die Änderung steht
    dann trotzdem in der Datenbank; der Fehler selbst steht nur im Server-Log."""
    user = userctx.get_user()
    description = f'SQL-Konsole ({user})' if user else 'SQL-Konsole'
    try:
        parser = DocumentParser()
        for command in commands:
            parser.log_sql(_console_log_text(command), (), description)
    except Exception as e:
        print(f'WARNUNG: SQL-Konsole: Das SQL-Protokoll konnte nicht geschrieben werden: {e}')
        return False
    return True


#: Was SQLite nach ``SQLITE_TMPDIR`` und ``TMPDIR`` für seine Temp-Dateien probiert, in seiner Reihenfolge (``unixTempFileDir`` in os_unix.c)
_SQLITE_TMP_FALLBACKS = ('/var/tmp', '/usr/tmp', '/tmp', '.')


def _console_sqlite_tmpdir():
    """Der Ordner, in dem SQLite seine Temp-Dateien anlegt (Auslagerung großer Sortierungen und Zwischenergebnisse): der erste vorhandene,
    beschreibbare aus ``SQLITE_TMPDIR``, ``TMPDIR`` und ``_SQLITE_TMP_FALLBACKS`` – in der Reihenfolge von SQLite, nicht der von
    ``tempfile.gettempdir`` (dort geht ``/tmp`` vor ``/var/tmp``). SQLite liest die beiden Variablen beim Start des Prozesses; die App ändert sie
    nie. ``None``, wenn keiner passt – und unter Windows: Dort nimmt SQLite den Temp-Ordner des Systems, den in der Regel ``tempfile.gettempdir``
    nennt."""
    if os.name == 'nt':
        return None
    for folder in (os.environ.get('SQLITE_TMPDIR'), os.environ.get('TMPDIR'), *_SQLITE_TMP_FALLBACKS):
        if folder and os.path.isdir(folder) and os.access(folder, os.W_OK | os.X_OK):
            return os.path.abspath(folder)
    return None


def _console_disk_folders(db):
    """Die Ordner, deren freien Platz die Konsole im Auge behält: der der Datenbank (Journal, Wachstum), der Temp-Ordner von Python und der,
    in dem SQLite seine Temp-Dateien wirklich anlegt (Zwischenergebnisse großer Abfragen) – derselbe Ordner steht nur einmal da."""
    folders = [os.path.dirname(os.path.abspath(db.db_name))]
    try:
        folders.append(tempfile.gettempdir())
    except Exception:                                   # kein brauchbarer Temp-Ordner: ein Fehler beim Messen bricht nichts ab
        pass
    sqlite_tmp = _console_sqlite_tmpdir()
    if sqlite_tmp and sqlite_tmp not in folders:
        folders.append(sqlite_tmp)
    return folders


def _console_free_space(folders):
    """Freier Platz in Bytes je Ordner; ``None`` für einen Ordner, den sich nicht messen lässt."""
    free = []
    for folder in folders:
        try:
            free.append(shutil.disk_usage(folder).free)
        except Exception:
            free.append(None)
    return free


def _console_disk_exceeded(folders, free_at_start):
    """Hat die Anfrage zu viel Platz belegt? Ja, wenn der freie Platz in einem der Ordner seit ihrem Beginn um mehr als
    ``_CONSOLE_MAX_DISK_BYTES`` gesunken ist – oder gesunken ist und nun unter ``_CONSOLE_MIN_FREE_BYTES`` liegt. Ein von
    vornherein kleiner Ordner (ein knapp bemessener Temp-Ordner), in dem sich nichts ändert, bricht nichts ab; ebenso wenig
    ein Ordner, der sich nicht messen lässt."""
    for now, before in zip(_console_free_space(folders), free_at_start):
        if now is None or before is None or now >= before:
            continue
        if now < _CONSOLE_MIN_FREE_BYTES or before - now > _CONSOLE_MAX_DISK_BYTES:
            return True
    return False


def _console_cell(value):
    """Ein Wert als Text für die Ausgabe. BLOBs erscheinen nur mit ihrer Größe – als Text
    wären sie ein Mehrfaches so groß und für niemanden lesbar."""
    if value is None:
        return ''
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f'<BLOB {len(value)} Bytes>'
    return str(value)


def _console_json_size(text):
    """Die Bytes, die ``text`` in der JSON-Antwort belegt (ohne Anführungszeichen) – mit denselben Einstellungen, mit denen ``handle_execute_sql``
    sie schreibt (``ensure_ascii=False``, UTF-8): ein Steuerzeichen als ``\\u00XX`` (6 Bytes), ``"``, ``\\`` und der Zeilenumbruch als zwei. Stück
    für Stück, damit eine sehr breite Zeile (Wertgrenze × Spaltenzahl) nicht noch einmal als Ganzes im Speicher steht."""
    step = 1_000_000
    return sum(len(json.dumps(text[start:start + step], ensure_ascii=False).encode('utf-8')) - 2 for start in range(0, len(text), step))


def _console_result_lines(cursor):
    """Kopfzeile und Zeilen des aktuellen Ergebnisses als `;`-getrennter Text.

    Zeile für Zeile gelesen, nie blockweise: So kann der Aufrufer an den Ausgabegrenzen
    aufhören, bevor weitere (womöglich sehr große) Zeilen im Speicher liegen.
    """
    if cursor.description:
        yield ';'.join(d[0] for d in cursor.description)
    for row in cursor:
        yield ';'.join(_console_cell(v) for v in row)


def _console_error_entry(text):
    """Ein Eintrag der Fehlerliste, höchstens ``_CONSOLE_MAX_ERROR_CHARS`` Zeichen lang: Ein längerer endet auf „…“. SQLite nennt in manchen Fehlern große Teile der
    Eingabe oder eines Wertes (fts5, JSON); bis zu 100 Einträge dieser Größe wären die ganze Antwort."""
    if len(text) <= _CONSOLE_MAX_ERROR_CHARS:
        return text
    return text[:max(_CONSOLE_MAX_ERROR_CHARS - 1, 0)] + '…'


def _console_result(success_count, total, errors, output, **extra):
    """Die Antwort der Konsole als dict (``handle_execute_sql`` macht JSON daraus). Jeder Eintrag der Fehlerliste ist auf ``_CONSOLE_MAX_ERROR_CHARS`` Zeichen gekürzt –
    gleich, woher der Fehler kommt."""
    return {'success_count': success_count, 'total': total, 'errors': [_console_error_entry(text) for text in errors], 'output': output, **extra}


def _console_undone(conn, write, total, errors):
    """Antwort einer Anfrage, die nichts festschreibt: ``success_count`` 0, keine Ausgabe. Im Schreibmodus wird die
    Transaktion zurückgerollt (``rolled_back`` ist wahr, der Satz „Nichts wurde geändert …“ steht hinter den Fehlern).
    Authorizer und Fortschrittshandler fallen vorher weg: ROLLBACK ist dem Nutzer gesperrt, dem Handler nicht."""
    if not write:
        return _console_result(0, total, errors, '')
    try:
        conn.set_authorizer(None)
        conn.set_progress_handler(None, 0)
        conn.rollback()
    except sqlite3.Error:                               # die Verbindung schließt gleich: Auch das nimmt alles zurück
        pass
    return _console_result(0, total, errors + [CONSOLE_NOTHING_CHANGED], '', rolled_back=True)


def _console_error_text(error, write):
    """Der Text zu einem Fehler eines Befehls: Was der Authorizer ablehnt, bekommt die feste Meldung des Modus."""
    text = str(error)
    if 'not authorized' in text or 'authorization denied' in text:
        return CONSOLE_DENIED_WRITE if write else CONSOLE_READONLY
    if not write and 'readonly database' in text:       # die zweite Schicht des Lesemodus: PRAGMA query_only
        return CONSOLE_READONLY
    return text


class _ConsoleWatchdog:
    """Das Zeitlimit einer Anfrage neben dem Fortschrittshandler: Nach ``seconds`` unterbricht ein Timer die Verbindung (``Connection.interrupt``),
    auch mitten in einem Befehl, zu dem der Handler nicht kommt – eine teure Funktion je Zeile gibt ihm zwischen zwei Prüfungen keine Gelegenheit.
    ``state['abort']`` steht dann auf ``'time'``, bevor der Befehl scheitert: Der Abbruch erkennt sich an seinem Grund, nicht am Fehlertext.

    Als Block um die Befehle einer Anfrage (``with``). Beim Verlassen ist der Timer gestoppt (``cancel``) und beendet (``join``): Ein Aufruf, der gerade
    abläuft, ist danach fertig, und keiner folgt. COMMIT, ROLLBACK und das Schließen der Verbindung laufen so ungestört, und kein verspäteter Aufruf
    trifft eine Verbindung, die schon für anderes benutzt wird."""

    def __init__(self, conn, seconds, state):
        self._conn = conn
        self._state = state
        self._timer = threading.Timer(seconds, self._expired)
        self._timer.daemon = True                       # hält einen Prozess, der endet, nicht bis zum Ablauf auf

    def __enter__(self):
        self._timer.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._timer.cancel()
        self._timer.join()
        return False

    def _expired(self):
        self._state['abort'] = 'time'
        self._conn.interrupt()


def _run_console(db, commands, write):
    """Führt die Befehle einer Anfrage aus; liefert ``(Antwort als dict, schreibende Befehle)``.

    Lesemodus: jeder Befehl für sich, ein Fehler stoppt die folgenden nicht. Schreibmodus: alles in EINER Transaktion; der
    erste Fehler, ein Abbruch durch Zeit- oder Plattengrenze und ein scheiterndes COMMIT nehmen alles zurück. Die
    schreibenden Befehle (nach dem Urteil des Authorizers) gibt es nur bei festgeschriebener Transaktion zurück. Eine Ausnahme, die kein
    ``sqlite3.Error`` ist, beendet die Anfrage wie ein Fehler (mit Rollback), die Antwort nennt nur ``CONSOLE_INTERNAL_ERROR``."""
    total = len(commands)
    authorizer = _ConsoleAuthorizer(write)
    output_lines = []
    output_bytes = 0
    output_truncated = False
    errors = []
    error_count = 0
    success_count = 0
    written = []
    aborted = None                       # ('time' oder 'disk', Nummer des Befehls)
    failure = None                       # Schreibmodus: der Fehler, der die Anfrage beendet

    # Ohne Statement-Cache: Sonst prüfte SQLite einen zweiten, gleich lautenden Befehl nicht mehr gegen den Authorizer,
    # und ``wrote`` bliebe falsch.
    conn = sqlite3.connect(db.db_name, isolation_level=None, cached_statements=0)
    try:
        if hasattr(conn, 'setlimit'):                   # ab Python 3.11
            conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _CONSOLE_MAX_VALUE_BYTES)
            # Python holt eine Ergebniszeile ganz, bevor die Ausgabegrenze prüfen kann: Erst
            # Wertgröße × Spaltenzahl begrenzt, was eine einzelne Zeile an Speicher belegt.
            conn.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, _CONSOLE_MAX_COLUMNS)
        if hasattr(conn, 'setconfig') and hasattr(sqlite3, 'SQLITE_DBCONFIG_DEFENSIVE'):      # ab Python 3.12
            # In beiden Modi: Schattentabellen virtueller Tabellen (FTS …) lassen sich nicht beschreiben. Ihr Inhalt gehört dem Modul; ein von
            # Hand verfälschter ließe es später falsch lesen.
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        if write:
            # Vor dem Authorizer, der diese PRAGMAs und BEGIN dem Nutzer sperrt. foreign_keys wirkt nur außerhalb einer
            # Transaktion, also vor BEGIN. PRAGMAs nehmen keine Parameter; der Wert ist eine selbst errechnete ganze Zahl.
            try:
                conn.execute('PRAGMA foreign_keys = ON')
                pages = conn.execute('PRAGMA page_count').fetchall()[0][0]
                page_size = conn.execute('PRAGMA page_size').fetchall()[0][0]
                limit = pages + max(1, _CONSOLE_MAX_GROWTH_BYTES // page_size)
                conn.execute(f'PRAGMA max_page_count = {int(limit)}').fetchall()
                conn.execute('BEGIN IMMEDIATE')
            except sqlite3.Error as e:
                text = str(e).lower()
                if 'locked' in text or 'busy' in text:
                    return _console_result(0, total, [CONSOLE_LOCKED], ''), []
                return _console_result(0, total, [f'Der Schreibmodus ließ sich nicht starten ({e}) – nichts wurde '
                                                  'ausgeführt.'], ''), []
        else:
            conn.execute('PRAGMA query_only = ON')
        conn.set_authorizer(authorizer)

        started = time.monotonic()
        deadline = started + _CONSOLE_TIME_LIMIT_S
        folders = _console_disk_folders(db)
        free_at_start = _console_free_space(folders)
        state = {'abort': None, 'measured': started}

        def progress():
            now = time.monotonic()
            if now > deadline:
                state['abort'] = 'time'
                return 1
            if now - state['measured'] >= _CONSOLE_DISK_CHECK_INTERVAL_S:
                state['measured'] = now
                if _console_disk_exceeded(folders, free_at_start):
                    state['abort'] = 'disk'
                    return 1
            return 0

        conn.set_progress_handler(progress, _CONSOLE_PROGRESS_STEPS)

        with _ConsoleWatchdog(conn, _CONSOLE_TIME_LIMIT_S, state):
            for i, command in enumerate(commands, 1):
                if time.monotonic() > deadline:
                    aborted = ('time', i)
                    break
                authorizer.wrote = False
                cursor = conn.cursor()
                try:
                    cursor.execute(command)
                    # Das Ergebnis jedes Befehls mit Spalten (SELECT, WITH, PRAGMA, EXPLAIN, RETURNING) ausgeben – bis zu den
                    # Ausgabegrenzen, danach nur noch ausführen
                    if cursor.description is not None and not output_truncated:
                        for line in _console_result_lines(cursor):
                            size = _console_json_size(line) + 2     # + Zeilenumbruch (in JSON ``\n``)
                            if (len(output_lines) >= _CONSOLE_MAX_OUTPUT_ROWS
                                    or output_bytes + size > _CONSOLE_MAX_OUTPUT_BYTES):
                                output_truncated = True
                                break
                            output_lines.append(line)
                            output_bytes += size
                    success_count += 1                  # erst nach dem Lesen: ein Fehler in einer späteren Zeile zählt nicht als Erfolg
                except sqlite3.Error as e:
                    if state['abort'] and isinstance(e, sqlite3.OperationalError) and 'interrupted' in str(e):
                        # Vom Fortschrittshandler oder vom Wächter abgebrochen. Dass einer es war, steht in ``state``: Der Text
                        # allein träfe auch „no such table: interrupted“.
                        aborted = (state['abort'], i)
                        break
                    text = _console_error_entry(f'Befehl {i}: {_console_error_text(e, write)}')
                    if write:
                        failure = text
                        break
                    error_count += 1
                    # Die Bytes eines Eintrags zählen wie die der Ausgabe in die Grenze der Antwort: sein Text in der JSON-Form, dazu die zwei Anführungszeichen und das ", " der Liste.
                    size = _console_json_size(text) + 4
                    if len(errors) < _CONSOLE_MAX_ERRORS and output_bytes + size <= _CONSOLE_MAX_OUTPUT_BYTES:
                        errors.append(text)
                        output_bytes += size
                    continue
                finally:
                    cursor.close()                  # beendet auch ein halb gelesenes Ergebnis (RETURNING) vor dem COMMIT
                if authorizer.wrote:
                    written.append(command)

        if aborted:
            reason, number = aborted
            if reason == 'time':
                text = f'Befehl {number}: abgebrochen – Zeitlimit von {_CONSOLE_TIME_LIMIT_S} s überschritten.'
            else:
                text = f'Befehl {number}: abgebrochen – die Anfrage belegte zu viel Plattenplatz.'
            return _console_undone(conn, write, total, [text]), []
        if failure:
            return _console_undone(conn, write, total, [failure]), []
        if write:
            conn.set_authorizer(None)           # COMMIT ist dem Nutzer gesperrt, dem Handler nicht
            conn.set_progress_handler(None, 0)
            try:
                conn.commit()
            except sqlite3.Error as e:          # aufgeschobene Fremdschlüssel-Prüfung (PRAGMA defer_foreign_keys)
                return _console_undone(conn, True, total, [f'Beim Festschreiben (COMMIT): {e}']), []
        if output_truncated:
            max_size = (f'{_CONSOLE_MAX_OUTPUT_BYTES // 1_000_000} MB'
                        if _CONSOLE_MAX_OUTPUT_BYTES % 1_000_000 == 0
                        else f'{_CONSOLE_MAX_OUTPUT_BYTES} Bytes')
            output_lines.append(
                f'… Ausgabe gekürzt (mehr als {_CONSOLE_MAX_OUTPUT_ROWS} Zeilen bzw. {max_size}) '
                f'– bitte mit WHERE oder LIMIT eingrenzen')
        if error_count > len(errors):
            errors.append(f'… {error_count - len(errors)} weitere Fehler')

        result = _console_result(success_count, total, errors, '\n'.join(output_lines))
        if write:
            result['rolled_back'] = False
        return result, written

    except sqlite3.Error as e:                          # die Meldung von SQLite ist die Antwort auf das SQL des Administrators
        return _console_undone(conn, write, total, [str(e)]), []
    except Exception:
        import traceback
        traceback.print_exc()                           # der volle Fehler nur ins Server-Log, nie in die Antwort
        return _console_undone(conn, write, total, [CONSOLE_INTERNAL_ERROR]), []
    finally:
        conn.close()


def handle_execute_sql(db: Database, post_data):
    """Handle SQL command execution – returns JSON with results.

    Lesemodus (Standard) oder Schreibmodus (``write`` = ``1``): siehe oben. Je Anfrage gelten ein Zeitlimit
    (_CONSOLE_TIME_LIMIT_S), Größengrenzen für Eingabe, Werte und Ausgabe (_CONSOLE_MAX_*) und eine Grenze für den
    belegten Plattenplatz; wird eine überschritten, bricht die Anfrage ab (im Schreibmodus mit Rollback). Es läuft
    höchstens eine Anfrage zur Zeit je Prozess. Diese Grenzen nicht aufweichen.

    Die Antwort trägt ``success_count``, ``total``, ``errors`` und ``output``; im Schreibmodus dazu ``rolled_back`` (nur,
    wenn die Transaktion lief) und, wenn die Änderungen sich nicht ins SQL-Protokoll schreiben ließen, ``warnings``.
    """
    write = post_data.get('write', [''])[0] == '1'
    sql = post_data.get('sql_commands', [''])[0]
    if not sql.strip():
        return json.dumps(_console_result(0, 0, ['Keine SQL-Befehle eingegeben.'], ''), ensure_ascii=False)
    try:
        commands = _console_statements(sql)
    except _ConsoleRefused as refused:
        return json.dumps(_console_result(0, 0, [str(refused)], ''), ensure_ascii=False)
    if not commands:
        return json.dumps(_console_result(0, 0, ['Keine SQL-Befehle eingegeben.'], ''), ensure_ascii=False)

    if not _console_lock.acquire(blocking=False):
        return json.dumps(_console_result(0, len(commands), [CONSOLE_BUSY], ''), ensure_ascii=False)
    try:
        result, written = _run_console(db, commands, write)
        if written and not _console_write_log(written):
            result['warnings'] = [CONSOLE_LOG_WARNING]
    finally:
        _console_lock.release()
    return json.dumps(result, ensure_ascii=False)


def _datev_number_args(post_data):
    """Berater- und Mandantennummer aus dem Formular eines Kontakts: ``(Beraternummer, Mandantennummer, Fehler)``.

    Nur das Formular eines eigenen Kontakts führt die beiden Felder (``datev_consultant_no``, ``datev_client_no``); fehlt eines,
    ist der Wert ``None`` – die Datenbank lässt die gespeicherte Nummer dann, wie sie ist. Ein leeres Feld leert sie. Sonst
    zählen nur Ziffern (Berater 4–7, Mandant 1–5 Stellen); alles andere ist ein Klartext als ``Fehler`` und nichts wird
    geschrieben."""
    numbers = []
    for field, valid, error in (('datev_consultant_no', datev_keys.consultant_no, datev_keys.CONSULTANT_NO_ERROR),
                                ('datev_client_no', datev_keys.client_no, datev_keys.CLIENT_NO_ERROR)):
        if field not in post_data:
            numbers.append(None)
            continue
        value = post_data[field][0].strip()
        if value and valid(value) is None:
            return None, None, error
        numbers.append(value)
    return numbers[0], numbers[1], None


def _vat_method_arg(post_data):
    """Besteuerungsart aus dem Formular eines eigenen Kontakts oder der Ersteinrichtung: ``(Wert, Fehler)``.

    Der Browser sendet das Feld ``vat_method`` nur für einen eigenen Kontakt (Firma oder Person) und aus der Ersteinrichtung
    (sonst ist die Auswahl deaktiviert); fehlt es, ist der Wert ``None`` – die Datenbank lässt die gespeicherte Angabe dann,
    wie sie ist. Ein leeres Feld leert sie. Sonst zählen nur genau ``ist`` und ``soll``; alles andere ist ein Klartext als
    ``Fehler`` und nichts wird geschrieben."""
    if 'vat_method' not in post_data:
        return None, None
    value = post_data['vat_method'][0]
    if value != '' and vat_method(value) is None:
        return None, VAT_METHOD_ERROR
    return value, None


#: Ohne Typ fände keine Auswahl den Kontakt (und die eigene Firma wäre keine mehr), ohne Namen stünde er in jeder Liste als leere Zeile
CONTACT_TYPE_MISSING = 'Bitte mindestens einen Kontakttyp wählen.'


def _save_contact(db: Database, post_data, contact_id=None):
    """Einen Kontakt anlegen oder den mit ``contact_id`` ändern. Eine Ablehnung geht als ``error=`` zurück auf die Seite, nichts ist gespeichert: Das Formular
    behält die Eingaben (``appSubmit``)."""
    def field(name, default=''):
        return post_data.get(name, [default])[0]

    def refused(message):
        page = '/masterdata/contacts?' if contact_id is None else f'/masterdata/contacts/edit?id={contact_id}&'
        return 303, f"{page}error={quote(message, safe='')}"

    employer = field('company_contact_id').strip()
    employer_id = _form_id(employer)
    if employer and employer_id is None:
        return 400, INVALID_REQUEST
    stored = db.get_contact_by_id(contact_id) if contact_id is not None else None
    if contact_id is not None and stored is None:
        return 303, f"/masterdata/contacts?error={quote(f'{_gone(db, contact=contact_id)} {NOTHING_SAVED}', safe='')}"
    abbreviation = field('abbreviation').strip().upper() or None
    if abbreviation and not db.check_abbreviation_unique(abbreviation, exclude_id=contact_id)[0]:
        return refused(f'Kürzel bereits vergeben: {abbreviation}')
    consultant_no, client_no, number_error = _datev_number_args(post_data)
    vat, vat_error = _vat_method_arg(post_data)
    # Der Haupttyp (Spalte ContactType): „Eigen“, wo es angehakt ist – auch neben anderen Typen (die eigene Firma als Kunde einer anderen) –, sonst der bisherige,
    # solange er noch angehakt ist, sonst der erste
    types = post_data.get('type_keys', [])
    main_type = next((key for key in ('own', stored[1] if stored else None) if key in types), types[0] if types else field('contact_type'))
    entity = 'person' if field('entity_type') == 'person' else 'company'
    named = any(field(name).strip() for name in (('display_name', 'first_name', 'last_name') if entity == 'person' else ('display_name', 'company_name')))
    refusal = number_error or vat_error or (None if main_type else CONTACT_TYPE_MISSING) or (None if named else NAME_MISSING)
    if refusal:
        return refused(refusal)
    texts = ('email', 'phone', 'notes', 'logo', 'address_line1', 'street', 'postal_code', 'city', 'company_name', 'legal_form', 'tax_id', 'buyer_route_id',
             'salutation', 'title', 'first_name', 'last_name', 'date_of_birth', 'company_name_free', 'job_title', 'department')
    values = dict(
        {name: field(name) for name in texts}, contact_type=main_type, entity_type=entity, type_keys=types, role_keys=post_data.get('role_keys', []),
        display_name=field('display_name') or None, customer_number=field('customer_number'), abbreviation=abbreviation, country=field('country', 'DE'),
        website=field('website', None),                             # fehlt das Feld, bleibt die gespeicherte
        company_contact_id=employer_id, is_primary_contact=1 if field('is_primary_contact') == '1' else 0,
        datev_consultant_no=consultant_no, datev_client_no=client_no, vat_method=vat)
    try:
        if contact_id is None:
            db.insert_contact(**values)
        else:
            db.update_contact(contact_id, **values)
    except ContactRefused as refusal:               # Kundennummer oder Kürzel schon vergeben: Klartext, nichts gespeichert
        return refused(str(refusal))
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, 'Der Kontakt konnte nicht gespeichert werden. Einzelheiten stehen im Server-Log.'
    return 303, '/masterdata/contacts'


@once_per_mask
def handle_add_contact(db: Database, post_data):
    """Einen neuen Kontakt anlegen (``_save_contact``)."""
    return _save_contact(db, post_data)


def handle_update_contact(db: Database, post_data):
    """Einen Kontakt ändern (``_save_contact``). Ohne gültige ID: 400, nichts geschrieben."""
    contact_id = _form_id(post_data.get('contact_id', [''])[0])
    return (400, INVALID_REQUEST) if contact_id is None else _save_contact(db, post_data, contact_id)


ARTICLE_NUMBER_ERROR = 'Preis und Steuersatz müssen endliche Zahlen sein.'


def _finite_number(text, default):
    """Zahl aus einem Formularfeld (leer: ``default``) – ``None``, wenn sie nicht lesbar oder nicht
    endlich ist (``nan``, ``inf``) oder zu groß für einen Betrag: Das ließe sich nicht speichern."""
    text = (text or '').strip()
    if not text:
        return default
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) and abs(value) < 1e12 else None


def _article_error_location(message):
    return f"/masterdata/articles?error={quote(message)}"


@once_per_mask
def handle_add_article(db: Database, post_data):
    """Handle adding a new article"""
    name = post_data.get('name', [''])[0]
    unit = post_data.get('unit', ['Stk.'])[0]
    unit_price = _finite_number(post_data.get('unit_price', ['0'])[0], 0.0)
    tax_rate = _finite_number(post_data.get('tax_rate', ['19'])[0], 19.0)
    if unit_price is None or tax_rate is None:
        return 303, _article_error_location(ARTICLE_NUMBER_ERROR)
    description = post_data.get('description', [''])[0]
    active = 1 if 'active' in post_data else 0
    
    db.insert_article(
        name=name,
        unit=unit,
        unit_price=unit_price,
        tax_rate=tax_rate,
        description=description,
        active=active
    )
    
    return 303, "/masterdata/articles"

def handle_update_article(db: Database, post_data):
    """Handle updating an existing article. Ohne gültige ID: 400, nichts geschrieben."""
    article_id = _form_id(post_data.get('id', [''])[0])
    if article_id is None:
        return 400, INVALID_REQUEST
    gone = _gone(db, article=article_id)
    if gone:
        return 303, _article_error_location(f'{gone} {NOTHING_SAVED}')
    name = post_data.get('name', [''])[0]
    unit = post_data.get('unit', ['Stk.'])[0]
    unit_price = _finite_number(post_data.get('unit_price', ['0'])[0], 0.0)
    tax_rate = _finite_number(post_data.get('tax_rate', ['19'])[0], 19.0)
    if unit_price is None or tax_rate is None:
        return 303, _article_error_location(ARTICLE_NUMBER_ERROR)
    description = post_data.get('description', [''])[0]
    active = 1 if 'active' in post_data else 0
    
    db.update_article(
        article_id=article_id,
        name=name,
        unit=unit,
        unit_price=unit_price,
        tax_rate=tax_rate,
        description=description,
        active=active
    )
    
    return 303, "/masterdata/articles"


# „Als Artikel speichern“ in den Masken von Rechnung und Angebot (``POST /articles/quick-add``): feste Sätze der Ablehnungen – nie der Text einer Ausnahme
ARTICLE_NAME_INVALID = 'Die Bezeichnung des Artikels muss 1 bis 200 Zeichen lang sein, ohne Zeilenumbruch und Richtungszeichen.'
ARTICLE_UNIT_INVALID = 'Die Einheit des Artikels muss 1 bis 20 Zeichen lang sein, ohne Zeilenumbruch und Richtungszeichen.'
ARTICLE_PRICE_INVALID = 'Der Preis des Artikels muss eine Zahl von 0 bis unter 1.000.000.000 sein.'
ARTICLE_RATE_INVALID = 'Der Steuersatz des Artikels muss 0 oder eine Zahl von 1 bis 100 sein.'
ARTICLE_EXISTS = 'Einen Artikel mit dieser Bezeichnung gibt es schon.'
ARTICLE_SAVE_FAILED = 'Der Artikel konnte nicht gespeichert werden. Einzelheiten stehen im Server-Log.'
ARTICLE_NAME_MAX, ARTICLE_UNIT_MAX, ARTICLE_PRICE_LIMIT, ARTICLE_RATE_LIMIT = 200, 20, 10 ** 9, 100

# Zeichen, die in einem Namen täuschen können, und deshalb nie gespeichert werden: Steuerzeichen (Unicode-Kategorie Cc, auch Zeilenumbruch und Tabulator), Ersatzzeichen (Cs), private (Co) und
# nicht zugewiesene Zeichen (Cn), Zeilen- und Absatztrenner (Zl, Zp) und aus den Formatzeichen (Cf) die der Schreibrichtung (U+202A–U+202E, U+2066–U+2069, U+200E, U+200F, U+061C: Sie drehen die
# Anzeige um). Weiche Trennstriche, ZWJ in einem Emoji und geschützte Leerzeichen sind erlaubt.
_ARTICLE_REFUSED_CATEGORIES = frozenset({'Cc', 'Cs', 'Co', 'Cn', 'Zl', 'Zp'})
_ARTICLE_REFUSED_DIRECTION = frozenset(chr(code) for code in (*range(0x202A, 0x202F), *range(0x2066, 0x206A), 0x200E, 0x200F, 0x061C))


def _article_text(value, limit):
    """Ein Text des Artikels aus dem JSON-Body: ein ``str``, außen ohne Leerraum, 1 bis ``limit`` Zeichen, ohne die täuschenden Zeichen oben und mit mindestens einem sichtbaren Zeichen (Buchstabe, Ziffer,
    Satzzeichen oder Symbol – ein Name aus Zeichen ohne Breite wäre leer) – sonst ``None``."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not 1 <= len(text) <= limit:
        return None
    categories = [unicodedata.category(char) for char in text]
    if any(category in _ARTICLE_REFUSED_CATEGORIES for category in categories) or not _ARTICLE_REFUSED_DIRECTION.isdisjoint(text):
        return None
    return text if any(category[0] in 'LNPS' for category in categories) else None


def _article_number(value, limit, inclusive):
    """Eine Zahl des Artikels aus dem JSON-Body: ``int`` oder ``float`` (kein Wahrheitswert), endlich, von 0 bis ``limit`` (``inclusive``: einschließlich) – sonst ``None``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (isinstance(value, float) and not math.isfinite(value)):
        return None
    return value if 0 <= value and (value <= limit if inclusive else value < limit) else None


def _article_rate(value):
    """Der Steuersatz des Artikels (Prozent): 0 oder eine Zahl von 1 bis 100 – sonst ``None``. Ein Satz zwischen 0 und 1 gälte überall als Bruch (``tax_groups.rate_pct``: 0,5 sind 50 Prozent)
    und würde nie als das gelesen, was der Nutzer meinte."""
    rate = _article_number(value, ARTICLE_RATE_LIMIT, True)
    return None if rate is None or 0 < rate < 1 else rate


def handle_article_quick_add(db, post_body: bytes):
    """Aus einer Position einer Maske einen NEUEN Artikel anlegen (``POST /articles/quick-add``, JSON ``{"name", "unit", "price", "taxRate"}``) – ein vorhandener Artikel wird nie
    geändert. ``name``: Text, außen ohne Leerraum 1 bis 200 Zeichen; ``unit``: ebenso 1 bis 20 (beide ohne Steuer- und Richtungszeichen, ``_article_text``); ``price``: Zahl von 0 bis unter eine
    Milliarde, über ``money.round_to_cent`` EINMAL und exakt auf den Cent gerundet (kein Gleitkomma-Rechnen, keine doppelte Rundung: 1,00495 ergibt 1,00); ``taxRate``: 0 oder eine Zahl von 1 bis 100
    (Prozent, ``_article_rate``). Jede andere Form ist 400 mit festem Satz, nichts angelegt; ein Body, der kein JSON-Objekt ist, die 400 „Ungültige Anfrage.“ jeder JSON-Route. Gibt es schon einen
    Artikel, dessen Bezeichnung bis auf Schreibweise und Leerraum gleich ist (aktiv oder nicht): 409 ``ARTICLE_EXISTS``, nichts angelegt – Prüfung und Anlegen laufen in EINER Transaktion
    (``Database.insert_article_unique``). Im Demo-Modus erlaubt (es ist keine Datei im Spiel).

    Erfolg: 200 ``{"success": true, "article": {…}}`` – der Artikel in der Form eines Eintrags von ``articlesData`` (``pages_invoice.article_json``). Ein unerwarteter Fehler: 500 mit
    ``ARTICLE_SAVE_FAILED``, der Ausnahmetext nur im Server-Log.

    Returns tuple: (status_code, json_body)
    """
    data = _json_request(post_body)
    name = _article_text(data.get('name'), ARTICLE_NAME_MAX)
    unit = _article_text(data.get('unit'), ARTICLE_UNIT_MAX)
    price = _article_number(data.get('price'), ARTICLE_PRICE_LIMIT, False)
    unit_price = None if price is None else round_to_cent(price)           # ein Preis, der erst beim Runden die Milliarde erreicht, ist keiner „unter einer Milliarde“
    rate = _article_rate(data.get('taxRate'))
    for invalid, sentence in ((name is None, ARTICLE_NAME_INVALID), (unit is None, ARTICLE_UNIT_INVALID),
                              (unit_price is None or unit_price >= ARTICLE_PRICE_LIMIT, ARTICLE_PRICE_INVALID), (rate is None, ARTICLE_RATE_INVALID)):
        if invalid:
            return 400, json.dumps({'success': False, 'error': sentence})
    try:
        article = db.insert_article_unique(name, unit, unit_price, float(rate))
        return 200, json.dumps({'success': True, 'article': article_json(article)})
    except ArticleExists:
        return 409, json.dumps({'success': False, 'error': ARTICLE_EXISTS})
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, json.dumps({'success': False, 'error': ARTICLE_SAVE_FAILED})


def handle_set_dashboard_view(db: Database, post_data):
    """Die Ansicht des Dashboards speichern (``POST /masterdata/dashboard-view``, Feld ``view``): nur die Nummer einer vorhandenen
    Ansicht (``pages_dashboard.VIEWS``) – und, wenn das Formular sie nennt (Feld ``basis``), die Grundlage der Zahlen: nur der
    Schlüssel einer vorhandenen Grundlage (``pages_dashboard.BASES``). Beide in EINER Transaktion; ist einer der Werte ungültig,
    ist nichts geschrieben. Zurück geht es immer auf die Stammdaten, mit einem festen Schlüssel für die Meldung
    (``pages_dashboard.VIEW_MESSAGES``) – nie mit einem Text aus der Anfrage."""
    from db.settings import SETTING_DASHBOARD_BASIS, SETTING_DASHBOARD_VIEW
    from .pages_dashboard import BASES, VIEW_FAILED, VIEW_INVALID, VIEW_SAVED, VIEWS
    view = _form_int(post_data.get('view', [''])[0], min(VIEWS), max(VIEWS))
    if view not in VIEWS:
        return 303, f'/masterdata?msg={VIEW_INVALID}'
    values = {SETTING_DASHBOARD_VIEW: str(view)}
    if 'basis' in post_data:
        basis = post_data['basis'][0]
        if basis not in BASES:
            return 303, f'/masterdata?msg={VIEW_INVALID}'
        values[SETTING_DASHBOARD_BASIS] = BASES[basis].key
    try:
        db.set_settings(values)
    except sqlite3.Error:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 303, f'/masterdata?msg={VIEW_FAILED}'
    return 303, f'/masterdata?msg={VIEW_SAVED}'


def _number_range_fields(post_data, empty_counter=None):
    """Die Felder des Formulars eines Nummernkreises, wie ``insert_number_range`` und ``update_number_range`` sie nehmen, und die Meldung, wenn Jahr, Zählerstand
    oder Formatvorlage nicht stimmen (sonst ``None``). ``empty_counter``: was ein leerer Zählerstand heißt; ohne Angabe gilt er als ungültig."""
    number_format = post_data.get('number_format', [''])[0].strip() or DEFAULT_NUMBER_FORMAT
    fields = {
        'year': _form_int(post_data.get('year', ['2026'])[0], *_YEAR_RANGE),
        'letter': post_data.get('letter', ['R'])[0].upper(),
        'prefix': post_data.get('prefix', [''])[0].upper(),
        'current_number': _form_int(post_data.get('current_number', [''])[0], 0, _COUNTER_MAX, default=empty_counter),
        'description': post_data.get('description', [''])[0],
        'number_format': number_format,
    }
    return fields, (YEAR_ERROR if fields['year'] is None else COUNTER_ERROR if fields['current_number'] is None
                    else number_format_error(number_format))


def _number_range_page(error=None, range_id=None):
    """Zurück auf die Seite der Nummernkreise – mit ``range_id`` in das Formular dieses Kreises –, mit einer Meldung (``?err=``)."""
    edit = '' if range_id is None else f'/edit?id={range_id}'
    message = f"{'&' if edit else '?'}err={quote(error, safe='')}" if error else ''
    return 303, f'/masterdata/numberranges{edit}{message}'


def _number_range_exists(fields):
    """Die Meldung zu einem Kreis, den es schon gibt."""
    suffix = f", Suffix {fields['prefix']}" if fields['prefix'] else ''
    return f"Diesen Nummernkreis gibt es schon ({fields['year']}, Buchstabe {fields['letter']}{suffix}). Es ist nichts gespeichert."


def handle_add_number_range(db: Database, post_data):
    """Handle adding a new number range. Eine ungültige Zahl (Jahr, Zählerstand) und einen Kreis, den es schon gibt, lehnt die Seite der
    Nummernkreise mit ihrer Meldung ab (``?err=``; der vorhandene Kreis steht dann zum Bearbeiten offen), nichts wird geschrieben. Ohne Zählerstand
    beginnt der Kreis bei 0."""
    fields, error = _number_range_fields(post_data, empty_counter=0)
    if error:
        return _number_range_page(error)
    try:
        db.insert_number_range(post_data.get('type', ['invoice'])[0], **fields)
    except NumberRangeExists as existing:
        return _number_range_page(_number_range_exists(fields), existing.range_id)
    return _number_range_page()


def handle_update_number_range(db: Database, post_data):
    """Handle updating an existing number range. Ohne gültige ID: 400; eine ungültige Zahl (Jahr, Zählerstand), einen Kreis, der schon so
    heißt, und einen Zähler, der seit dem Öffnen des Formulars weitergezählt hat und jetzt geändert werden soll, lehnt die Seite mit ihrer Meldung ab
    (``?err=``). In allen Fällen wird nichts geschrieben. ``loaded_number`` ist der Zähler, den das Formular beim Öffnen zeigte: Blieb das Feld,
    wie es war, bleibt auch der Zähler (``update_number_range``). Ein leeres Feld ist kein Zählerstand: Als 0 gelesen, setzte es ihn still zurück."""
    range_id = _form_id(post_data.get('id', [''])[0])
    if range_id is None:
        return 400, INVALID_REQUEST
    fields, error = _number_range_fields(post_data)
    if error:
        return _number_range_page(error, range_id)
    try:
        found = db.update_number_range(range_id, **fields, loaded_number=_form_int(post_data.get('loaded_number', [''])[0], 0, _COUNTER_MAX))
    except NumberRangeExists:
        return _number_range_page(_number_range_exists(fields), range_id)
    except NumberRangeChanged as changed:
        return _number_range_page(f'{changed} Es ist nichts gespeichert.', range_id)
    return _number_range_page(None if found else NUMBER_RANGE_GONE)


class InvalidRequest(ValueError):
    """Eine JSON-Anfrage lässt sich nicht lesen: kein gültiges JSON-Objekt, fehlende oder
    unlesbare Pflichtfelder. ``server/app.py`` antwortet darauf mit 400 „Ungültige Anfrage.“."""


def _json_request(post_body):
    """Body einer JSON-Route als dict – sonst :class:`InvalidRequest`."""
    try:
        data = json.loads(post_body.decode('utf-8'))
    except (ValueError, RecursionError):        # kaputtes JSON, kaputtes UTF-8, zu tief verschachtelt
        raise InvalidRequest('kein gültiges JSON') from None
    if not isinstance(data, dict):
        raise InvalidRequest('kein JSON-Objekt')
    return data


_REQUIRED = object()


def _json_id(data, key, missing=_REQUIRED):
    """Ganzzahl (ID) aus einem JSON-Objekt. Fehlt das Feld, gilt ``missing`` – ohne Angabe ist es
    eine :class:`InvalidRequest`, ebenso ein Wert, der keine Ganzzahl ist."""
    value = data.get(key)
    if value is None or value == '':
        if missing is _REQUIRED:
            raise InvalidRequest(f'{key} fehlt')
        return missing
    if isinstance(value, bool):
        raise InvalidRequest(f'{key} ist keine Zahl')
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise InvalidRequest(f'{key} ist keine Zahl') from None


def _json_positive_id(data, key):
    """ID aus einem JSON-Objekt, streng: eine ganze Zahl (kein bool, kein Bruch) oder ein Text aus ASCII-Ziffern in Normalform,
    1 bis 2**63-1. Alles andere – fehlt, null, "", 0, -1, 1.5, 1.0, "01", " 1", true, [1] – ist eine InvalidRequest."""
    value = data.get(key)
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 19 and str(int(value)) == value:
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 2 ** 63 - 1:
        raise InvalidRequest(f'{key} ist keine gültige ID')
    return value


def _relation_type(data):
    """Art der Verknüpfung aus der Anfrage: ein Wert der Positivliste, sonst (fehlt, unbekannt, kein Text) der Standard."""
    value = data.get('relationType')
    return value if isinstance(value, str) and value in RELATION_TYPES else RELATION_DEFAULT


def _link_lists(db, booking_id, document_id):
    """Die beiden Listen der Antwort – ``documents`` der Buchung, ``bookings`` des Belegs –, gelesen NACH dem Commit. Scheitert das
    Lesen, ist die Verknüpfung trotzdem gespeichert: Eine 500 wäre falsch. Die Antwort bleibt 200 mit den Ergebnisfeldern, die Listen
    sind leer und ``stale`` ist wahr (die Seite zeichnet dann nichts neu und bittet um ein Neuladen); sonst ist ``stale`` falsch."""
    try:
        return {'documents': receipt_links.linked_documents(db, booking_id),
                'bookings': receipt_links.linked_bookings(db, document_id), 'stale': False}
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return {'documents': [], 'bookings': [], 'stale': True}


def handle_booking_link_document(db, post_body: bytes):
    """Einen Beleg einer Buchung zuordnen (``POST /bookings/link-document``, JSON ``{"bookingId", "documentId"[, "relationType"]}``).

    Die IDs liest die Route streng (``_json_positive_id``), ``relationType`` kommt aus ``RELATION_TYPES``, sonst gilt ``receipt``.
    ``Database.link_receipt_to_booking`` prüft und schreibt in EINER Transaktion; die Buchung übernimmt die Beleg-Nr. des Belegs nur
    unter den dort genannten Bedingungen (``numberTaken``, ``documentNumber``); unterbleibt es allein, weil eine andere Buchung diese
    oder eine ähnliche Nummer trägt, sagt es ``numberInUse``, ``hasEntries`` ist wahr bei einer Bankbewegung mit Buchungssätzen.
    Gibt es die Buchung oder den Beleg nicht (mehr): 404 mit Klartext, nichts geschrieben. Die Antwort nennt dazu beide Listen
    (``documents`` der Buchung, ``bookings`` des Belegs), wie die Seiten sie zeigen – scheitert deren Lesen nach dem Commit, bleibt es
    bei 200 mit leeren Listen und ``stale: true`` (``_link_lists``).

    Returns tuple: (status_code, json_body)
    """
    data = _json_request(post_body)
    booking_id = _json_positive_id(data, 'bookingId')
    document_id = _json_positive_id(data, 'documentId')
    try:
        result = db.link_receipt_to_booking(booking_id, document_id, _relation_type(data), states=True)
    except LinkRefused as refusal:
        return 404, json.dumps({'success': False, 'error': str(refusal)})
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, json.dumps({'success': False, 'error': receipt_links.LINK_FAILED})
    return 200, json.dumps({'success': True, 'created': result.created, 'numberTaken': result.number_taken,
                            'documentNumber': result.document_number, 'numberInUse': result.number_in_use,
                            'hasEntries': result.has_entries, 'stateBefore': result.state_before, 'stateAfter': result.state_after,
                            **_link_lists(db, booking_id, document_id)})


def handle_booking_unlink_document(db, post_body: bytes):
    """Die Verknüpfung einer Buchung mit einem Beleg lösen (``POST /bookings/unlink-document``, JSON ``{"bookingId",
    "documentId"}``). Die Beleg-Nr. der Buchung bleibt (``Database.unlink_receipt_from_booking``). Das Lösen ist idempotent: Gibt
    es die Verknüpfung nicht (auch bei unbekannten IDs), antwortet die Route mit 200 und ``removed: false``. Die Listen der Antwort
    wie beim Verknüpfen (``_link_lists``: scheitert deren Lesen nach dem Commit, 200 mit ``stale: true``).

    Returns tuple: (status_code, json_body)
    """
    data = _json_request(post_body)
    booking_id = _json_positive_id(data, 'bookingId')
    document_id = _json_positive_id(data, 'documentId')
    try:
        removed = db.unlink_receipt_from_booking(booking_id, document_id)
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, json.dumps({'success': False, 'error': receipt_links.UNLINK_FAILED})
    return 200, json.dumps({'success': True, 'removed': removed, **_link_lists(db, booking_id, document_id)})


def handle_receipt_read(db, post_body: bytes):
    """Die Datei EINES Belegs lesen (``POST /receipts/read``, JSON ``{"documentId"}``) und die Lesung in ``DocumentReadings`` ablegen
    (``receipt_reader.read_receipt``); am Beleg selbst ändert sich nichts. Die ID liest die Route streng (``_json_positive_id``):
    fehlt sie oder ist sie ungültig, ist es eine ungültige Anfrage (400), bevor etwas geschieht.

    Die Antwort trägt ``success`` und – bei einer Ablehnung (403 Demo-Modus, 404, 409, 500) – den festen Satz ``error``; ``busy: true``
    heißt: Es läuft schon ein Lesen, die Seite fragt gleich noch einmal. Bei Erfolg steht die gespeicherte Lesung als ``reading``
    da (``receipt_reader.reading_payload``) – auch eine, die nichts fand oder scheiterte: Ihr Status sagt es. Nie ein Pfad, der
    Name der Datei auf der Platte, der ganze Text der Datei (``Text``) oder ein Ausnahmetext; die Zitate der gelesenen Zeilen (je
    höchstens 200 Zeichen) gehören zur Antwort.

    Returns tuple: (status_code, json_body)
    """
    data = _json_request(post_body)
    document_id = _json_positive_id(data, 'documentId')
    status_code, payload = receipt_reader.read_receipt(db, document_id)
    return status_code, json.dumps(payload)


# „Zuordnung neu aufbauen“ (``POST /invoice/rebuild-payments``): der feste Satz für jeden unerwarteten Fehler – nie ein Ausnahmetext
REBUILD_FAILED = ('Die Zuordnung ließ sich nicht prüfen oder neu aufbauen – Einzelheiten stehen im Server-Log. '
                  'Es wurde nichts geändert.')


def _is_rebuild_check(value):
    """Die Prüfsumme eines Probelaufs (``RebuildPlan.check``): ein Text aus genau 64 Hexziffern in Kleinschreibung."""
    return isinstance(value, str) and len(value) == 64 and all(char in '0123456789abcdef' for char in value)


def rebuild_plan_payload(plan):
    """Der Plan einer Neubuchung (``db.invoice_repair.RebuildPlan``) für die Seite: nur Werte zum Anzeigen, Beträge als fertiger Text
    (``fmt_eur``), Status mit seiner Bezeichnung – die Seite setzt alles als Text ein (``textContent``). ``check`` ist die Prüfsumme,
    die die Ausführung zurückschickt. Der Text der Aktion ``recalc`` entsteht hier aus den Feldern des Plans: Die Datenbankschicht
    nennt den Status mit seinem Schlüssel (``sent``), die Bezeichnung („Versendet“) kennt die Oberfläche."""
    def euro(minor):
        return fmt_eur(from_minor(minor or 0))

    def label(status):
        return STATUS_LABELS.get(status, status or '–')

    def account(number):
        return '–' if number is None else str(number)

    actions = []
    for action in plan.actions:
        text = action.text
        if action.kind == 'recalc':
            text = f'Offener Betrag {euro(plan.due_before)} → {euro(plan.due_after)}'
            if plan.status_after != plan.status_before:
                text += f'; Status {label(plan.status_before)} → {label(plan.status_after)}'
        actions.append({'kind': action.kind, 'text': text})
    return {
        'invoiceNumber': plan.invoice_number, 'nothingToDo': not plan.actions, 'check': plan.check, 'actions': actions,
        'rows': [{'date': row.date, 'account': account(row.account), 'counterAccount': account(row.counter_account),
                  'amount': euro(row.amount), 'tax': '–' if row.tax is None else euro(row.tax), 'text': row.text or '',
                  'euer': row.euer_account is not None} for row in plan.rows],
        'euer': [{'date': effect.date, 'account': account(effect.account), 'net': euro(effect.net), 'tax': euro(effect.tax)}
                 for effect in plan.euer],
        'invoice': {'statusBefore': label(plan.status_before), 'statusAfter': label(plan.status_after),
                    'dueBefore': euro(plan.due_before), 'dueAfter': euro(plan.due_after)},
        'skipped': list(plan.skipped), 'remaining': [text for _category, text in plan.findings_after],
        'warning': REBUILD_WARNING}


def handle_invoice_rebuild_payments(db, post_body: bytes):
    """Die Zahlungszuordnung einer Rechnung neu aufbauen (``POST /invoice/rebuild-payments``, JSON ``{"invoiceId"[, "execute",
    "check", "revenueCoaId"]}``): ``Database.rebuild_invoice_payments`` – ohne ``execute`` (Standard) ein Probelauf, der nichts
    schreibt und den Plan samt Prüfsumme (``plan.check``) nennt, mit ``execute: true`` die Ausführung, die genau diese Prüfsumme als
    ``check`` mitbringt (``check`` ohne ``execute`` ist eine ungültige Anfrage). ``revenueCoaId``: das Erlöskonto, das der Nutzer
    wählt, wenn für den Steuersatz keines hinterlegt ist. Auch der Probelauf ist ein POST: Er nimmt kurz die Schreibsperre.

    Die IDs liest die Route streng (``_json_positive_id``), ``execute`` ist ein Wahrheitswert, ``check`` eine SHA-256-Prüfsumme (64
    Hexziffern) – alles andere ist eine ungültige Anfrage (400), bevor etwas geschieht. Die Antwort trägt ``success``, ``executed``,
    ``needsRevenueCoa`` und – bei einer Ablehnung (404, 400, 409) – den Klartext ``error``, bei einer Ausführung ``message``; mit
    ``plan`` (``rebuild_plan_payload``), wo es einen gibt: Hat sich der Bestand seit dem Probelauf geändert (409), steht der frische
    Plan darin. Ein unerwarteter Fehler: 500 mit ``REBUILD_FAILED``, der Ausnahmetext nur im Server-Log; nichts ist dann geändert.

    Returns tuple: (status_code, json_body)
    """
    data = _json_request(post_body)
    invoice_id = _json_positive_id(data, 'invoiceId')
    execute = data.get('execute', False)
    if not isinstance(execute, bool):
        raise InvalidRequest('execute ist kein Wahrheitswert')
    check = data.get('check')
    if execute and not _is_rebuild_check(check):
        raise InvalidRequest('check fehlt oder ist keine Prüfsumme')
    if not execute and check is not None:
        raise InvalidRequest('check gehört nur zur Ausführung')
    revenue_coa_id = None if data.get('revenueCoaId') in (None, '') else _json_positive_id(data, 'revenueCoaId')
    try:
        result = db.rebuild_invoice_payments(invoice_id, dry_run=not execute, confirmed_check=check, revenue_coa_id=revenue_coa_id)
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, json.dumps({'success': False, 'error': REBUILD_FAILED})
    if result.ok and result.executed:
        # Der Neuaufbau löst die Zuordnungen und legt sie neu an – die Forderung steht danach wieder offen da: wie nach jeder Zuordnung auflösen
        resolve_receivable_after_assignment(db, invoice_id)
    body = {'success': result.ok, 'executed': result.executed, 'needsRevenueCoa': result.needs_revenue_coa}
    if result.message:
        body['message' if result.ok else 'error'] = result.message
    if result.plan is not None:
        body['plan'] = rebuild_plan_payload(result.plan)
    return result.code, json.dumps(body)


def _search_query(qs):
    """Suchbegriff und Zahl der Treffer aus der Adresse einer Suche: ``(q, limit)``. ``q`` ohne Leerraum am Rand, höchstens
    ``SEARCH_MAX_LENGTH`` Zeichen – ein längerer Begriff ergibt ``(None, None)``. ``limit`` von 1 bis ``SEARCH_LIMIT_MAX``; fehlt
    er oder ist er ungültig, gilt ``SEARCH_LIMIT_DEFAULT`` (wie ein Filter: ungültig heißt „nicht angegeben“)."""
    q = qs.get('q', [''])[0].strip()
    if len(q) > receipt_links.SEARCH_MAX_LENGTH:
        return None, None
    limit = _form_int(qs.get('limit', [''])[0], 1, receipt_links.SEARCH_LIMIT_MAX) or receipt_links.SEARCH_LIMIT_DEFAULT
    return q, limit


def handle_receipt_search(db, qs):
    """Belege suchen (``GET /receipts/search?q=…[&limit=…]``), rein lesend: Nummer, Dateiname, Info, Datum. Die Antwort nennt je
    Beleg nie einen Pfad (``receipt_links.receipt_payload``). Ein zu langer Begriff: 400 mit Klartext.

    Returns tuple: (status_code, json_body)
    """
    q, limit = _search_query(qs)
    if q is None:
        return 400, json.dumps({'success': False, 'error': receipt_links.SEARCH_TOO_LONG})
    try:
        text, date_prefix, _amount = receipt_links.search_terms(q)
        rows = db.search_receipts(text, date_prefix, limit)
        return 200, json.dumps({'success': True, 'results': [receipt_links.receipt_payload(row) for row in rows]})
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, json.dumps({'success': False, 'error': receipt_links.SEARCH_FAILED})


def handle_booking_search(db, qs):
    """Buchungen suchen (``GET /transactions/search?q=…[&limit=…]``), rein lesend: Empfänger, Verwendungszweck, Beleg-Nr., Betrag,
    Datum. Ein zu langer Begriff: 400 mit Klartext.

    Returns tuple: (status_code, json_body)
    """
    q, limit = _search_query(qs)
    if q is None:
        return 400, json.dumps({'success': False, 'error': receipt_links.SEARCH_TOO_LONG})
    try:
        text, date_prefix, amount_minor = receipt_links.search_terms(q)
        rows = db.search_bookings(text, date_prefix, amount_minor, limit)
        return 200, json.dumps({'success': True, 'results': [receipt_links.booking_payload(row) for row in rows]})
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, json.dumps({'success': False, 'error': receipt_links.SEARCH_FAILED})


def handle_receipt_suggestions(db, document_id):
    """Die vorgeschlagenen Buchungen zu einem Beleg (``GET /receipts/suggestions?id=<n>``), rein lesend – verknüpft wird nichts
    (``Database.suggest_bookings_for_receipt``). ``document_id``: die ID des Belegs aus der Adresse (``_id_param``: fehlt sie oder ist
    sie ungültig, gilt ``-1``, also wie jede unbekannte ID).

    Ein Beleg, den es nicht gibt: 404 mit festem Satz. Sonst 200 ``{"success": true, "suggestions": […], "empty": "…"}``
    (``receipt_links.suggestions_payload``; leer, wenn es nichts zu nennen gibt – auch ohne Lesung, ohne brauchbaren Betrag oder wenn
    der Beleg schon an einer Buchung hängt). ``empty`` ist der Satz für die leere Liste (``pages_receipts.suggestions_empty_text``, derselbe
    wie auf der Seite des Belegs): zugeordnet, ohne gelesenen Betrag oder keine passende Buchung. Nie ein Pfad, ein Text des Belegs oder ein
    Ausnahmetext in der Antwort: ein unerwarteter Fehler ist 500 mit festem Satz, der Text steht nur im Server-Log.

    Returns tuple: (status_code, json_body)
    """
    try:
        if db.get_receipt_by_id(document_id) is None:
            return 404, json.dumps({'success': False, 'error': receipt_files.NOT_FOUND})
        found = db.suggest_bookings_for_receipt(document_id)
        empty = suggestions_empty_text(db.receipt_is_linked(document_id), db.get_document_reading(document_id))
        return 200, json.dumps({'success': True, 'suggestions': receipt_links.suggestions_payload(found), 'empty': empty})
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, json.dumps({'success': False, 'error': receipt_links.SUGGEST_FAILED})


def _proposal_rate_bps(db):
    """Die Sätze der Buchhaltung für den Buchungsvorschlag aus einem Beleg, in Hundertstel Prozent: die festen Sätze mit Steuerkonten (``FIXED_TAX_BPS``: 19, 16, 7 und 5 %)
    und die gültigen Einträge der Stammdaten „Steuersätze“ der Art ``standard`` (``fetch_tax_rates``) – auch ein abgeschalteter: Wie in den Auswertungen nimmt das Abschalten
    einem Satz nicht seine Geltung. Eine Zeile, die die Regeln eines Eintrags nicht erfüllt (``valid``), zählt nicht. Rein lesend."""
    return FIXED_TAX_BPS | frozenset(entry.bp for entry in db.fetch_tax_rates() if entry.valid and entry.kind == STANDARD and type(entry.bp) is int)


def handle_receipt_proposal(db, booking_id, document_id):
    """Der Buchungsvorschlag aus einem gelesenen Beleg (``GET /transactions/receipt-proposal?id=<Bankbewegung>&document=<Beleg>``), rein lesend – die Antwort füllt nur eine NEUE Zeile des
    Buchungssatz-Editors im Browser; gespeichert wird allein mit der Maske. ``booking_id`` und ``document_id``: die IDs aus der Adresse (``_id_param``: fehlt eine oder ist sie
    ungültig, gilt ``-1``, also wie jede unbekannte ID).

    Keine Bankbewegung: 404 ``PROPOSAL_NO_BANK`` (zuerst, damit jede ungültige ``id`` dieselbe Antwort sieht); kein Beleg: 404 ``receipt_files.NOT_FOUND``; der Beleg hängt nicht als ``receipt``
    an dieser Bewegung: 404 ``PROPOSAL_NOT_LINKED``. Sonst 200 ``{"success": true, "ok": …, "message": …, "reasons": […], "hints": […], "row": …}``
    (``receipt_links.proposal_payload``): ``ok: false`` mit dem Satz der Ablehnung und ohne Zeile, wenn es keinen Vorschlag gibt (``receipt_proposal.proposal_refusal``); die Historie, die Sätze
    der Buchhaltung und die eigene Identität werden dann nicht gelesen.

    Die Historie des Absenders (USt-IdNr.) entfällt, wenn die Angabe eine USt-IdNr. der eigenen Firma ist (``Database.own_identity``, bereinigt verglichen): Sie steht auf jeder eigenen
    Ausgangsrechnung und zöge die Konten fremder Kunden heran. Die Steuer wird nur mit einem Satz der Buchhaltung übernommen (``_proposal_rate_bps``). Das Konto prüft
    ``receipt_proposal.check_account``: Es muss ein Aufwands- oder Erlöskonto sein (4000–7999 ohne die Wartekonten ``get_waiting_account_numbers``, die Skonto-Konten
    ``SKONTO_ACCOUNT_NUMBERS`` und die Zahlungskonten ``get_payment_coa_ids``) und im Editor wählbar (nicht ausgeblendet) – sonst bleibt es leer, mit einem festen Hinweis. Nie ein Absender, eine
    Rechnungsnummer, ein Dateiname, ein Pfad oder ein Text des Belegs in der Antwort: ein unerwarteter Fehler ist 500 mit festem Satz, der Text steht nur im Server-Log.

    Returns tuple: (status_code, json_body)
    """
    try:
        inputs = db.receipt_proposal_inputs(booking_id, document_id)
        if inputs['bank'] is None:
            return 404, json.dumps({'success': False, 'error': receipt_links.PROPOSAL_NO_BANK})
        if not inputs['document']:
            return 404, json.dumps({'success': False, 'error': receipt_files.NOT_FOUND})
        if not inputs['linked']:
            return 404, json.dumps({'success': False, 'error': receipt_links.PROPOSAL_NOT_LINKED})
        amount, currency, recipient = inputs['bank']
        reading, has_children, version = inputs['reading'], inputs['has_children'], receipt_reading.READER_VERSION
        recipient_groups, sender_groups, allowed_rates = [], [], frozenset()
        if receipt_proposal.proposal_refusal(reading, version, amount, currency, has_children) is None:
            from export.einvoice_model import tax_id_kind
            recipient_groups = db.recipient_history_groups(recipient, booking_id, receipt_proposal.HISTORY_DEPTH)
            kind, vat_id = tax_id_kind(reading.get('SenderVatId'))
            if kind == 'vat' and vat_id not in db.own_identity()[1]:
                sender_groups = db.vat_history_groups(vat_id, document_id, booking_id, receipt_proposal.HISTORY_DEPTH)
            allowed_rates = _proposal_rate_bps(db)
        proposal = receipt_proposal.build_proposal(reading, version, amount, currency, has_children, recipient_groups, sender_groups, allowed_rates)
        if proposal.coa_id is not None:
            accounts = {account[0]: (account[2], bool(account[7] if len(account) > 7 else 1)) for account in db.fetch_chart_of_accounts()}
            not_result = frozenset(db.get_waiting_account_numbers()) | SKONTO_ACCOUNT_NUMBERS
            proposal = receipt_proposal.check_account(proposal, accounts, db.get_payment_coa_ids(), not_result)
        return 200, json.dumps({'success': True, **receipt_links.proposal_payload(proposal)})
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, json.dumps({'success': False, 'error': receipt_links.PROPOSAL_FAILED})


def handle_update_invoice_status(post_body: bytes):
    """Status einer Rechnung setzen – nach der Übergangstabelle ``db.invoice_lock.TRANSITIONS``.

    Der Wechsel läuft in ``Database.set_invoice_status`` in einer Transaktion: Status, Forderungsbuchung
    (beim Versenden und Reaktivieren gebucht, beim Zurückholen entfernt) und beim
    Zurückholen das Ablegen der versendeten Dokumente in „Fassungen“ gelingen gemeinsam oder gar nicht.
    Auf „storniert“ setzt diese Route nur eine Rechnung ohne positiven Betrag (Gutschrift, 0-€-Rechnung); jede andere
    wird über ``/invoice/cancel`` (``handle_invoice_cancel``) storniert, hier 409.
    Hier folgt danach nur das Erzeugen des Dokuments beim Versenden (Entwurf/abgeschlossen → versendet,
    oder eine stornierte Rechnung ohne Datei). Zwischen versendet und überfällig wird nichts gebucht
    und nichts erzeugt. Versendet die Route eine Ersatzrechnung, ziehen die Zahlungen der stornierten Rechnung um
    (in derselben Transaktion); die Antwort nennt in ``hint``, was geschah.

    ``confirm_exported`` (Wahrheitswert, ohne Angabe ``false``; alles andere ist eine ungültige Anfrage, bevor etwas geschieht): Stand die Forderung einer Rechnung, die auf Entwurf oder
    abgeschlossen zurückgeholt wird, schon in einem DATEV-Export, antwortet die Route ohne Bestätigung mit 409, dem Klartext in ``error`` und ``confirm: "exported"`` – nichts ist geändert;
    mit ``true`` geschieht das Zurückholen wie sonst.

    Returns tuple: (status_code, json_body)
    """
    data = _json_request(post_body)
    invoice_id = _json_id(data, 'invoice_id')
    new_status = data.get('status')
    if not isinstance(new_status, str):
        raise InvalidRequest('status fehlt')
    confirm_exported = data.get('confirm_exported', False)
    if not isinstance(confirm_exported, bool):
        raise InvalidRequest('confirm_exported ist kein Wahrheitswert')

    if not invoice_id or not new_status:
        return 400, '{"success": false, "error": "Fehlende Parameter"}'

    db = Database()

    # Validate status
    if new_status not in STATUS_LABELS:
        return 400, '{"success": false, "error": "Ung\u00fcltiger Status"}'

    # Nur Rechnungen: ein Angebot wird hier nie versendet (und bekommt keine Rechnungs-PDF)
    if not db.get_document(invoice_id, 'invoice'):
        return 404, '{"success": false, "error": "Rechnung nicht gefunden"}'

    change = db.set_invoice_status(invoice_id, new_status, userctx.get_user(), confirm_exported=confirm_exported)
    if not change.ok:
        refusal = {'success': False, 'error': change.message}
        if change.confirm:
            refusal['confirm'] = change.confirm
        return change.code, json.dumps(refusal)
    print(f"Invoice {invoice_id} status updated to: {new_status}")

    result = {'success': True, 'invoice_id': invoice_id}
    if change.archived:
        result['hint'] = ('Die versendeten Dokumente (PDF/XML) liegen jetzt im Ordner „Fassungen“ '
                          'dieser Rechnung und bleiben dort erhalten.')
    if change.payment_hint:             # Versand einer Ersatzrechnung: was mit den Zahlungen der stornierten geschah
        result['hint'] = change.payment_hint
    warning = _ensure_sent_documents(db, invoice_id, change.old, new_status)
    if warning:
        result['warning'] = warning
    return 200, json.dumps(result)


# Der Hinweis der Antwort, wenn das Stornieren das Skonto einer Zahlung zurückgenommen hat (``Database.cancel_invoice`` → ``_reverse_skonto_in``): Das Guthaben des Kunden ist das Geld,
# das geflossen ist, nicht die Rechnungssumme. Ein fester Satz; er steht in ``hint`` (nach dem Satz zur fehlenden Gegenbuchung, wenn es auch den gibt)
SKONTO_TAKEN_BACK_HINT = 'Das Skonto der Zahlung wurde mit dem Storno zurückgenommen – das Guthaben des Kunden ist das gezahlte Geld.'


def handle_invoice_cancel(post_body: bytes):
    """Eine versendete Rechnung stornieren (``POST /invoice/cancel``, JSON ``{"invoiceId", "date"}``).

    ``Database.cancel_invoice`` legt in einer Transaktion die Stornorechnung (eigene Nummer, negative Beträge,
    Status „versendet“) an, setzt die Rechnung auf „storniert“ und bucht – hat die App die Forderung gebucht – die
    Gegenbuchung dazu. Hier folgt danach nur das Dokument der Stornorechnung (PDF, bei E-Rechnungsdaten auch XML);
    scheitert es, bleibt die Stornierung gespeichert und die Antwort trägt eine ``warning`` – „PDF + E-Rechnung“
    erzeugt die fehlende Datei. ``hint`` sagt, dass es keine Gegenbuchung gab – und, hatte eine Zahlung der Rechnung ein Skonto ausgebucht (2.9.0), dass das Stornieren es zurückgenommen hat
    (``SKONTO_TAKEN_BACK_HINT``; gelesen wird es VOR dem Stornieren, danach ist ``SkontoAmount`` leer – ein Skonto, dessen Buchung sich geändert hat, lehnt das Stornieren ab, dann gibt es keinen Hinweis).

    ``invoiceId`` liest die Route streng als Ganzzahl (wie ``/invoice/save``), das Datum prüft die Datenbankschicht.

    ``reissue`` (Wahrheitswert, ohne Angabe ``false``; alles andere ist eine ungültige Anfrage, bevor etwas geschieht):
    Mit ``true`` legt die Route nach der Stornierung und dem Dokument der Stornorechnung den Entwurf der neuen Rechnung
    an (``Database.create_replacement_draft``, „Stornieren und neu ausstellen“) und nennt ihn als ``replacement_id``. Das ist eine
    zweite Transaktion: Scheitert sie, bleibt die Stornierung stehen, und die Antwort trägt dazu eine ``warning``.
    Returns tuple: (status_code, json_body)
    """
    data = _json_request(post_body)
    if data.get('invoiceId') is None:
        raise InvalidRequest('invoiceId fehlt')
    try:
        invoice_id = _invoice_id(data)
    except _SaveRefused as refusal:
        return refusal.status, json.dumps({'success': False, 'error': refusal.text})
    reissue = data.get('reissue', False)
    if not isinstance(reissue, bool):
        raise InvalidRequest('reissue ist kein Wahrheitswert')

    db = Database()
    had_skonto = bool(db.get_invoice_skonto(invoice_id))         # vor dem Stornieren: Danach trägt keine Zuordnung mehr ein Skonto
    storno = db.cancel_invoice(invoice_id, data.get('date'), userctx.get_user())
    if not storno.ok:
        return storno.code, json.dumps({'success': False, 'error': storno.message})
    print(f"Invoice {invoice_id} cancelled by credit note {storno.storno_number}")

    result = {'success': True, 'storno_id': storno.storno_id, 'storno_number': storno.storno_number}
    hints = ([] if storno.counter_booked else [NO_COUNTER_BOOKING_HINT]) + ([SKONTO_TAKEN_BACK_HINT] if had_skonto else [])
    if hints:
        result['hint'] = ' '.join(hints)
    warning = _generate_storno_documents(db, storno.storno_id)
    if warning:
        result['warning'] = warning
    if reissue:
        replacement = db.create_replacement_draft(invoice_id, userctx.get_user())
        if replacement.ok:
            print(f"Invoice {invoice_id} replaced by draft {replacement.invoice_number}")
            result['replacement_id'] = replacement.invoice_id
        else:
            note = (f'Der Entwurf der neuen Rechnung wurde nicht angelegt: {replacement.message} – „Neu ausstellen“ '
                    'auf der Seite der stornierten Rechnung holt es nach.')
            result['warning'] = f"{result['warning']} {note}" if result.get('warning') else note
    return 200, json.dumps(result)


def handle_invoice_reissue(post_body: bytes):
    """Zu einer stornierten Rechnung den Entwurf der neuen Rechnung anlegen (``POST /invoice/reissue``, JSON
    ``{"invoiceId"}``, „Neu ausstellen“): ``Database.create_replacement_draft`` – die Daten der stornierten Rechnung,
    neue Nummer, heutiges Datum, Entwurf. Die Antwort nennt ihn (``replacement_id``, ``replacement_number``); eine
    Ablehnung trägt Statuscode und Klartext (``error``), und nichts wurde geschrieben. ``invoiceId`` liest die Route
    streng als Ganzzahl (wie ``/invoice/cancel``).

    Returns tuple: (status_code, json_body)
    """
    data = _json_request(post_body)
    if data.get('invoiceId') is None:
        raise InvalidRequest('invoiceId fehlt')
    try:
        invoice_id = _invoice_id(data)
    except _SaveRefused as refusal:
        return refusal.status, json.dumps({'success': False, 'error': refusal.text})

    db = Database()
    replacement = db.create_replacement_draft(invoice_id, userctx.get_user())
    if not replacement.ok:
        return replacement.code, json.dumps({'success': False, 'error': replacement.message})
    print(f"Invoice {invoice_id} replaced by draft {replacement.invoice_number}")
    return 200, json.dumps({'success': True, 'replacement_id': replacement.invoice_id,
                            'replacement_number': replacement.invoice_number})


def document_message(result, retry=''):
    """Was zu einem erzeugten Dokument zu sagen ist – ``None``, wenn nichts: was scheiterte oder fehlt (``error``), dann was die E-Rechnung anders nennt als das PDF
    (``hints``). ``retry`` folgt auf einen Fehler beim Erzeugen – fehlen nur Angaben (``incomplete``), hilft ein erneutes Erzeugen nicht. ``result``: das Ergebnis
    von ``generate_invoice_documents``."""
    error = result.get('error')
    if error and retry and not result.get('incomplete'):
        error = f'{error} {retry}'
    return ' '.join(part for part in (error, *result.get('hints', ())) if part) or None


RETRY_DOCUMENTS = 'Bitte „PDF + E-Rechnung“ ausführen.'


def _generate_storno_documents(db, storno_id):
    """Nach dem Stornieren das PDF (+ XML) der Stornorechnung erzeugen. Returns einen Warntext, falls das nicht
    gelang; „PDF + E-Rechnung“ erzeugt die fehlende Datei dann (eine eingefrorene Rechnung ohne abgelegtes PDF
    darf erzeugt werden)."""
    from export.invoice_files import generate_invoice_documents
    try:
        result = generate_invoice_documents(db, storno_id, overwrite_sent=True)
    except Exception as e:
        import traceback
        print(f"Error generating documents for credit note {storno_id}: {e}")
        traceback.print_exc()
        return ('Die Stornorechnung ist gespeichert, aber das Dokument konnte nicht erstellt werden – '
                'bitte „PDF + E-Rechnung“ ausführen.')
    message = document_message(result, RETRY_DOCUMENTS)
    return f'Die Stornorechnung ist gespeichert, aber: {message}' if message else None


def _ensure_sent_documents(db, invoice_id, current_status, new_status):
    """Beim Versenden das PDF (+ XML) erzeugen (todo #2).

    Ab „versendet“ darf die Rechnung nicht mehr geändert werden – ab hier muss also das Dokument
    vorliegen, das der Kunde bekommt. Beim Eintritt aus Entwurf/abgeschlossen wird es neu
    geschrieben. Wird eine stornierte Rechnung wieder versendet, bleibt eine vorhandene Datei
    unangetastet und wird nur erzeugt, wenn sie fehlt. Alle übrigen Wechsel (versendet ↔ überfällig,
    derselbe Status noch einmal, Teilzahlung/bezahlt → versendet) erzeugen nichts.

    Returns:
        str | None: Warntext, falls das Dokument nicht erzeugt werden konnte.
    """
    if new_status != 'sent':
        return None

    from export.invoice_files import generate_invoice_documents, stored_invoice_path

    entering = current_status in EDITABLE_STATUSES
    if not entering and (current_status != 'cancelled' or stored_invoice_path(db, invoice_id, 'pdf')[0]):
        return None
    try:
        result = generate_invoice_documents(db, invoice_id, overwrite_sent=entering)
    except Exception as e:
        import traceback
        print(f"Error generating documents for invoice {invoice_id}: {e}")
        traceback.print_exc()
        return 'PDF konnte nicht automatisch erstellt werden.'
    message = document_message(result)
    return f'Status gesetzt, aber: {message}' if message else None


def _sync_receivable_booking(db, invoice_id, status):
    """Forderungsbuchung (Debitoren an Wartekonto) am Status ausrichten: ab „versendet“ gibt es
    sie, davor und nach dem Storno nicht (``RECEIVABLE_STATUSES``). Nur noch für die Demodaten
    (``demo_seed``) – der Statuswechsel der Oberfläche bucht und entfernt sie selbst in seiner
    Transaktion (``Database.set_invoice_status``). Nimmt eine Zuordnung die letzte Zahlung einer
    Rechnung weg, richtet ``Database._after_payment_removed`` die Forderung nach derselben Regel aus.

    Ein Fehler hier kippt den Aufrufer nicht – die Buchung lässt sich jederzeit nachziehen.
    """
    try:
        if status in RECEIVABLE_STATUSES:
            db.ensure_receivable_booking(invoice_id)
        else:
            db.remove_receivable_booking(invoice_id)
    except Exception as e:
        print(f"Error syncing receivable booking for invoice {invoice_id}: {e}")


def _trace_assignment(db, invoice_id, booking_id, revenue_coa_id=None):
    """Nach einer Zuordnung an der Bankbewegung eintragen, was dort leer ist: Kunde, Beleg-Nr. und Kontierung der Rechnung (``Database.trace_assignment``). Reine Anzeige,
    und die Zuordnung ist dann schon gespeichert: Ein Fehler hier darf sie nicht kippen."""
    try:
        db.trace_assignment(invoice_id, booking_id, revenue_coa_id)
    except Exception as e:
        print(f"Error tracing the assignment at booking {booking_id}: {e}")


def resolve_receivable_after_assignment(db, invoice_id):
    """Nach einer Zuordnung über die Oberfläche (Zahlung, Erstattung oder Auszahlung): Die Forderung der Rechnung gilt sofort als ausgeglichen, wenn die
    Zahlungen sie decken (``Database.resolve_covered_receivables``) – sonst stünde sie bis zum nächsten Auto-Abgleich weiter in der Liste der
    Buchungen. Die Zuordnung ist dann schon gespeichert: Ein Fehler hier darf sie nicht kippen, der nächste Abgleich holt den Schritt nach."""
    try:
        db.resolve_covered_receivables(invoice_id)
    except Exception as e:
        print(f"Error resolving the receivable of invoice {invoice_id}: {e}")


def link_booking_to_invoice_capped(db, invoice_id, booking_id, amount=None, revenue_coa_id=None, skonto=False, exact=False):
    """Buchung einer Rechnung als Zahlung zuordnen (idempotent, gekappt).

    Zuordnungsbetrag = min(gewünschter Betrag, offener Rechnungsrest, freier
    Rest der Buchung) – Rechnungen werden nie überbucht, Überschüsse bleiben
    als freier Buchungsrest dem Kunden zuordenbar (todo #2). amount=None
    bedeutet "so viel wie möglich". Zuordnung und Buchungssätze legt
    ``Database.assign_invoice_payment`` in einer Transaktion an. ``revenue_coa_id``: das
    Erlöskonto, das der Nutzer wählt, wenn für den Steuersatz keines hinterlegt ist (sonst
    ohne Wirkung). ``skonto``: Die Zahlung schließt die Rechnung mit Skonto (der Rest nach
    der Zahlung wird als Skonto ausgebucht, siehe ``assign_invoice_payment``). ``exact``: nur
    genau ``amount`` (nicht gekappt: weniger ergäbe eine Ablehnung, ``PAYMENT_STATE_CHANGED``).

    Returns (True, None) bei Erfolg, sonst (False, Fehlermeldung).
    """
    assignment = db.assign_invoice_payment(invoice_id, booking_id, amount, revenue_coa_id, skonto, exact)
    if not assignment.ok:
        return False, assignment.message
    _trace_assignment(db, invoice_id, booking_id, assignment.revenue_coa_id)
    return True, None


def handle_link_invoice_payment(post_body: bytes):
    """Link invoice to a payment booking via InvoicePayments table.

    Für eine Stornorechnung ist es die Erstattung, für eine Rechnung mit negativem Betrag die Auszahlung: Die ausgehende Bankbewegung wird ihr zugeordnet
    (``Database.assign_storno_refund``, gekappt auf Guthaben und freien Rest der Bewegung, bzw. ``Database.assign_payout``, gekappt auf den offenen Betrag und den freien Rest;
    ``amount_paid`` ist der gewünschte Betrag, positiv). An der Bankzeile bleibt davon nur der Kunde (``Database._movement_traces``).

    **Skonto (seit 2.9.0):** ``skonto`` – ein JSON-Wahrheitswert, fehlt es, ist es ``false`` (wie ``reissue`` und ``execute``); alles andere (``null``, ``"true"``, ``1``) ist 400
    „Ungültige Parameter“, nichts geschieht. Mit ``true`` schließt die Zahlung die Rechnung mit Skonto (``assign_invoice_payment(…, skonto=True)``: der Rest nach der Zahlung wird
    ausgebucht, die Regeln und ihre festen Sätze stehen dort). Erstattung und Auszahlung kennen kein Skonto: ``true`` ist dort 400 ``SKONTO_REFUND``, bevor etwas geschrieben wird.

    **Genau dieser Betrag (``exact``, 2.9.2):** ``exact`` – ebenfalls ein JSON-Wahrheitswert, fehlt es, ist es ``false``, alles andere ist 400 „Ungültige Parameter“ – gilt nur zusammen mit ``amount_paid``
    (ohne Betrag 400 „Ungültige Parameter“) und nie bei Erstattung oder Auszahlung (dort ebenso 400, bevor etwas geschrieben wird). Mit ``true`` ordnet die Zuordnung genau ``amount_paid`` zu oder lehnt ab
    (``PAYMENT_STATE_CHANGED``, 400, nichts geschrieben), wenn Rest der Rechnung oder freier Rest der Bewegung inzwischen kleiner sind: „Alle eindeutigen zuordnen“ auf der Seite *Buchungen* schickt so den
    gezeigten Betrag. Die Zuordnung mit einem Klick auf „Zuordnen“ schickt es nie.

    Returns tuple: (status_code, message_or_path)
    """
    data = _json_request(post_body)
    invoice_id = _json_id(data, 'invoice_id', missing=0)
    transaction_id = _json_id(data, 'transaction_id', missing=0)
    amount_paid = data.get('amount_paid')
    if amount_paid in (None, ''):
        amount_paid = None
    revenue_coa_id = _json_id(data, 'revenue_coa_id', missing=None)   # nur bei Wahl des Nutzers
    skonto = data.get('skonto', False)
    exact = data.get('exact', False)

    if (not invoice_id or not transaction_id or not isinstance(skonto, bool) or not isinstance(exact, bool)
            or (exact and amount_paid is None)):
        return 400, "Ungültige Parameter"

    db = Database()

    try:
        invoice = db.get_document(invoice_id, 'invoice')
        if is_storno_row(invoice) or is_credit_note_row(invoice):
            if skonto:
                return 400, SKONTO_REFUND                  # Geld an den Kunden kennt kein Skonto; vor dem ersten Schreiben
            if exact:
                return 400, "Ungültige Parameter"          # und keinen „genau diesen Betrag“: Das ist der Weg der Übersicht der Zahlungseingänge
            assign = db.assign_storno_refund if is_storno_row(invoice) else db.assign_payout
            assigned = assign(invoice_id, transaction_id, amount_paid, revenue_coa_id)
            ok, err = assigned.ok, assigned.message
            if ok:
                _trace_assignment(db, invoice_id, transaction_id)
        else:
            ok, err = link_booking_to_invoice_capped(db, invoice_id, transaction_id,
                                                     amount_paid, revenue_coa_id, skonto, exact)
        if not ok:
            return 400, err
        resolve_receivable_after_assignment(db, invoice_id)
        return 200, f"/invoice/view?id={invoice_id}"
    except Exception as e:
        print(f"Error linking payment: {e}")
        return 500, "Fehler beim Verknüpfen"


# Die Zuordnung, die der Nutzer entfernen will, ist schon weg: Seine Seite ist veraltet
ASSIGNMENT_GONE = 'Diese Zuordnung gibt es nicht mehr – bitte die Seite neu laden.'


def handle_delete_invoice_payment(post_body: bytes):
    """Remove an InvoicePayments entry.

    Returns tuple: (status_code, message)
    """
    data = _json_request(post_body)
    payment_id = _json_id(data, 'payment_id')

    if not payment_id:
        return 400, "Missing payment_id"

    db = Database()

    try:
        db.unassign_invoice_payment(payment_id)
        return 200, "ok"
    except PaymentRemovalRefused as e:
        return 409, str(e)             # abgelehnt, nichts geändert (Guthaben würde negativ)
    except AssignmentGone:
        return 409, ASSIGNMENT_GONE    # schon entfernt, etwa in einem anderen Fenster
    except Exception as e:
        print(f"Error deleting invoice payment: {e}")
        return 500, "Die Zahlungszuordnung konnte nicht entfernt werden."


def _rate_to_pct(value, default=Decimal('19')):
    """Steuersatz robust als Prozentzahl liefern (z.B. 19, 7, 0).

    Akzeptiert sowohl Bruch-Darstellung (0.19) als auch Prozent (19). Werte
    zwischen 0 und 1 werden als Bruch interpretiert und mit 100 multipliziert.
    Leere/None-Werte ergeben den Default.
    """
    if value is None or value == '':
        return default
    r = Decimal(str(value))
    if 0 < r < 1:
        r *= 100
    return r


def recompute_invoice_totals(items, default_rate_pct, snapshots=None):
    """Berechnet Rechnungs- und Positionssummen serverseitig exakt.

    Den vom Client gelieferten Summen wird NICHT vertraut – sie werden hier aus
    Menge x Einzelpreis je Position neu berechnet (kaufmaennische Rundung auf
    Cent, exakte Integer-Addition in Minor Units). Die Steuer wird je
    Steuersatz-Gruppe gerundet (``tax_groups.rate_groups``).

    Args:
        items: Liste der Positions-Dicts (quantity, unitPrice, taxRate).
        default_rate_pct: Steuersatz (Prozent) als Fallback fuer Positionen
            ohne eigenen taxRate.
        snapshots: je Position die Momentaufnahme eines Steuersatzes aus den Stammdaten (``_tax_fields``: ein Dict mit
            ``tax_rate_bp`` oder ``None``; gleiche Reihenfolge wie items). Eine Position mit Momentaufnahme rechnet mit
            ihrem Satz in Hundertstel Prozent (``tax_groups.bp_pct``) und ihre Gruppe die Steuer EINMAL gerundet
            (EN 16931, BR-CO-17); jede andere – auch ohne diese Angabe – genau wie bisher. Die Momentaufnahme kommt nur
            von hier, nie aus den Positionen des Formulars.

    Returns:
        (sum_net, tax_amount, sum_gross, line_nets) – alle Geldwerte als
        Euro-Decimal; line_nets ist die Liste der Positions-Nettosummen
        (gleiche Reihenfolge wie items).
    """
    line_net_minors = []
    taxed_lines = []                      # je Position: (Satz in Prozent, Netto in Minor) oder mit Momentaufnahme (Satz, Netto, True)
    for number, item in enumerate(items):
        qty = item.get('quantity')
        qty = 1 if qty in (None, '') else qty
        price_minor = to_minor(item.get('unitPrice') or 0)
        line_net = round_minor(multiply(price_minor, qty), 2)
        line_net_minors.append(line_net)
        snapshot = snapshots[number] if snapshots else None
        if snapshot is None or snapshot.get('tax_rate_bp') is None:
            taxed_lines.append((_rate_to_pct(item.get('taxRate'), default_rate_pct), line_net))
        else:
            taxed_lines.append((bp_pct(snapshot['tax_rate_bp']), line_net, True))

    sum_net_minor = sum(line_net_minors)
    tax_minor = sum(group.tax for group in rate_groups(taxed_lines))
    gross_minor = sum_net_minor + tax_minor

    return (from_minor(sum_net_minor), from_minor(tax_minor),
            from_minor(gross_minor), [from_minor(n) for n in line_net_minors])


class JsonBody(bytes):
    """Body einer JSON-Antwort mit ihrem Statuscode (Vorgabe 200): ``handle_invoice_save`` liefert wie
    die übrigen Speichern-Routen den Body, ``app._post_json_route`` liest ``status`` dazu."""
    status = 200


def _json_body(payload, status=200):
    body = JsonBody(json.dumps(payload).encode())
    body.status = status
    return body


class _SaveRefused(Exception):
    """Das Speichern wird abgelehnt: ``text`` geht als Fehlermeldung an die Oberfläche."""

    def __init__(self, text, status=200):
        super().__init__(text)
        self.text = text
        self.status = status


# Die Ablehnungen von ``_tax_fields``; ``{n}``: die Nummer der Position (``_position_number``: die Zeile der Maske, sonst die laufende Nummer), ``{rate}``: der Satz in
# Prozent bzw. – ``TAX_SAME_RATE_TWICE`` – seine Bezeichnung (``tax_groups.group_label``: ``19 %``, ``5,5 %``, ``steuerfrei``)
TAX_MODE_INVALID = 'Ungültige Angabe zum Steuersatz.'
TAX_RATE_INVALID = 'Ungültiger Steuersatz – bitte 0 oder einen Satz von 1 bis 100 Prozent angeben.'
TAX_PER_ITEM_WITHOUT_TAX = 'Ohne Umsatzsteuerausweis gibt es keinen Steuersatz je Position.'
TAX_ITEM_DIFFERS = 'Position {n}: Der Steuersatz weicht vom Steuersatz des Belegs ab.'
TAX_ITEM_MISSING = 'Position {n}: Bitte einen Steuersatz wählen.'
TAX_ITEM_INVALID = 'Position {n}: Ungültiger Steuersatz.'
TAX_ITEM_NOT_ALLOWED = 'Position {n}: Der Steuersatz {rate} % ist in einem Beleg mit Steuersatz je Position nicht wählbar.'
# Ein Steuersatz aus den Stammdaten (``taxRateId``, seit 2.8.0). Die Sätze ``tax_groups.TAX_ENTRY_*`` gehören den Stammdaten selbst (Pflege eines Eintrags), diese dem Speichern.
TAX_CHOICE_WITHOUT_TAX = 'Ohne Umsatzsteuerausweis lässt sich kein Steuersatz aus den Stammdaten wählen.'
TAX_CHOICE_HEAD_GONE = 'Der gewählte Steuersatz ist in den Stammdaten nicht mehr wählbar – bitte neu wählen.'
TAX_CHOICE_GONE = 'Position {n}: Der gewählte Steuersatz ist in den Stammdaten nicht mehr wählbar – bitte neu wählen.'
TAX_CHOICE_RATE_DIFFERS = 'Position {n}: Der Steuersatz passt nicht zum gewählten Eintrag der Stammdaten – bitte die Seite neu laden.'
TAX_SAME_RATE_TWICE = ('Position {n}: Ein Beleg kann je Steuersatz nur einen Eintrag der Stammdaten tragen ({rate}) – '
                       'zum Beispiel nur einen Befreiungsgrund.')
# Nicht von ``_tax_fields``, sondern von der Transaktion des Speicherns (``_refuse_gone_revenue_accounts``): Das Erlöskonto eines gelesenen Eintrags gibt es dort nicht mehr
TAX_CHOICE_CHANGED = 'Ein gewählter Steuersatz wurde inzwischen geändert – bitte die Seite neu laden und den Steuersatz neu wählen.'

# So weit darf der Satz im Kopf (die Maske schickt ihn als Bruch, im Browser durch 100 geteilt) von dem der Positionen abweichen:
# das Rauschen einer Kommazahl, nie ein anderer Satz
_HEAD_RATE_NOISE = Decimal('0.000001')


def _exact_rate(value):
    """Der Satz, wie ``recompute_invoice_totals`` ihn rechnet (``_rate_to_pct``: die Zahl, wie sie dasteht, ungerundet) – oder
    ``None``, wenn der Wert keine endliche Zahl ist (Liste, Wahrheitswert, Text ohne Zahl, NaN, Infinity). Verglichen wird mit
    DIESEM Wert, nie mit einem gerundeten: Sonst gälte 19,004 als 19, gerechnet würde aber mit 19,004."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        rate = _rate_to_pct(value, None)
    except ArithmeticError:
        return None
    return rate if rate is not None and rate.is_finite() else None


def _head_rate(value):
    """Der Satz im Kopf als Prozentzahl, so wie die Buchungen ihn lesen (``_tax_rate_key``: bis 1 ein Bruch – die Maske schickt
    100 % als 1), oder ``None``, wenn er keine endliche Zahl von 0 bis 100 ist."""
    rate = _exact_rate(value)
    if rate is not None and Decimal(str(value)) == 1:
        rate = Decimal(100)
    return rate if rate is not None and 0 <= rate <= 100 else None


def _read_position(value):
    """Die Zeile, die die Maske für eine Position schickt (``item['position']``): eine ganze Zahl von 1 bis 9999 – ein Wahrheitswert, eine Kommazahl und ein Text zählen nicht –,
    sonst ``None``. Die EINE Lesart: für die Meldungen von ``_tax_fields`` (``_position_number``) und für ``InvoiceItems.Position`` (``_stored_position``)."""
    return value if type(value) is int and 1 <= value <= 9999 else None


def _position_number(item, number):
    """Die Nummer einer Position in den Meldungen von ``_tax_fields``: die Zeile, die die Maske schickt (``item['position']``, ``_read_position``), sonst ihre laufende Nummer
    (``number``, ab 1). So nennt die Meldung die Zeile, die der Nutzer sieht."""
    return _read_position(item.get('position')) or number


def _choice_id(value):
    """Die ID eines Eintrags der Steuersätze aus ``taxRateId``, streng wie ``_json_positive_id``: eine ganze Zahl (kein Wahrheitswert, keine Kommazahl) oder ein
    Text aus ASCII-Ziffern in Normalform, 1 bis 2**63-1. Alles andere – ``0`` (der Wert „gespeicherter Stand, Eintrag nicht mehr vorhanden“), eine negative Zahl,
    ``1.0``, ``"01"``, ``" 1"``, ``true``, eine Liste – ergibt 0, und 0 ist nie die ID eines Eintrags: Der Aufrufer lehnt dann mit festem Satz ab."""
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 19 and str(int(value)) == value:
        value = int(value)
    return value if type(value) is int and 1 <= value <= 2 ** 63 - 1 else 0


def _snapshot_to_write(entry):
    """Die Momentaufnahme, die das Speichern für den Eintrag ``entry`` der Stammdaten schreibt – ``None``, wo der bisherige Payload den Eintrag ohne Verlust trägt
    (``db.tax_rates.legacy_expressible``: die Vorbelegung 19 und 7 Prozent ohne Erlöskonto). Die Maske schickt für so einen Eintrag nie eine ID; ein Beleg, der sie
    doch mit einer ID bekäme, trüge sonst eine Momentaufnahme, die „öffnen und unverändert speichern“ wieder auf NULL setzte."""
    return None if legacy_expressible(entry) else entry_snapshot(entry)


def _tax_fields(db, data, items):
    """Die Steuerangaben des Formulars einer Rechnung oder eines Angebots prüfen – die EINE Stelle für beide Speicherwege
    (``_invoice_fields``, ``handle_quote_save``). Returns ``(Satz im Kopf, Kennzeichen, Sätze der Positionen, Momentaufnahmen)``: was
    ``Invoices.TaxRate`` bekommt (−1: ohne Steuerausweis), was ``Invoices.MixedTaxRates`` bekommt (``None`` oder ``1``), je
    Position der Wert für ``InvoiceItems.TaxRate`` – so, wie das Formular ihn schickt (nie ein normalisierter ``Decimal``:
    ``normalize`` schreibt 10 als ``1E+1``; ein Text wird erst beim Schreiben zur Zahl, ``_store_as_numbers``) – und je Position ihre Momentaufnahme eines Steuersatzes aus den Stammdaten
    (``db.tax_rates.entry_snapshot``: die Schlüssel ``tax_category``, ``tax_rate_bp``, ``tax_exempt_reason``, ``revenue_coa_id`` für
    ``insert_invoice_item``) oder ``None`` – eine Position wie bisher, ohne die vier neuen Werte. **Verglichen wird der Satz, mit dem gerechnet
    wird** (``_exact_rate``, ungerundet; 0,19 und 19 sind derselbe Satz) – ein Beleg, dessen Summen nicht zu dem Satz passen, unter dem er geführt
    wird, entsteht so nicht. Abgelehnt wird mit Klartext (:class:`_SaveRefused`), bevor etwas geschrieben ist.

    Ein Steuersatz aus den Stammdaten kommt als ``taxRateId`` (eine ID wie bei ``_choice_id``; fehlt der Schlüssel oder ist er ``null``, gibt es keinen):
    im Kopf – für alle Positionen, nur ohne ``taxMode`` – oder je Position, nur mit ``taxMode`` ``'mixed'``. Der Eintrag gilt, wenn er jetzt, im
    Moment des Speicherns, wählbar ist (``TaxEntry.selectable``: gültig und aktiv); sonst – auch bei einer ID, die keine ist, und bei 0, dem Wert der
    Maske für „gespeicherter Stand, Eintrag nicht mehr vorhanden“ – wird abgelehnt, nie still als „ohne Eintrag“ gelesen. Der Satz des Eintrags muss der
    des Formulars sein (so fängt der Server auch einen Eintrag ab, dessen Satz sich zwischen Laden und Speichern geändert hat). Die Position trägt dann
    eine Momentaufnahme des Eintrags, nie seine ID: Was später in den Stammdaten geschieht, ändert den Beleg nicht. **Ausnahme: ein Eintrag, den der bisherige Payload
    ohne Verlust trägt** (``db.tax_rates.legacy_expressible``, die Vorbelegung 19 und 7 Prozent ohne Erlöskonto, ``_snapshot_to_write``) – er schreibt keine
    Momentaufnahme, der Beleg wird gespeichert, als wäre sein Satz ohne ID gewählt (Kopf wie Position): Die Maske schickt für ihn nie eine ID, und „öffnen und
    unverändert speichern“ soll keine Spalte ändern. Alle Prüfungen der ID gelten trotzdem (wählbar, Satz des Formulars, ``0``), und ``TAX_SAME_RATE_TWICE`` gilt nach
    dem, was gespeichert wird. Die Angaben zum Steuersatz werden vor dem ersten Zugriff auf eine Position geprüft (Modus, Kopfsatz, „je Position ohne Steuerausweis“, wie
    bis 2.7.0): Besteht ``items`` nicht nur aus Objekten (``[1]``, ``{"a": 1}``, ``[[]]``), gibt es keine ID an einer Position zu lesen, und die Eingabe bekommt den Satz,
    den sie schon vor 2.8.0 bekam. Die Regeln, in dieser Reihenfolge:

    0. ``taxMode`` fehlt oder ist leer (die Maske ohne Häkchen „Steuersatz je Position“) oder ``'mixed'``; jeder andere Wert ist ungültig, ebenso eine
       ``taxRateId`` im Kopf zusammen mit ``'mixed'``.
    1. Ohne Steuerausweis (``showTax`` falsch): mit ``taxMode`` ``'mixed'`` abgelehnt, mit einer ``taxRateId`` (Kopf oder Position) ebenso; sonst Kopf −1, jede
       Position bekommt den Satz 0 (der Server nimmt keinen Satz einer Position an, wo es keine Steuer gibt), keine Momentaufnahme, Kennzeichen ``None``.
    2. Mit Steuerausweis, ohne ``taxMode``: Eine ``taxRateId`` an einer Position gibt es hier nicht (ungültig). Der Satz im Kopf ist eine Zahl von 0 bis
       100 Prozent (kein negativer – −1 ist der Platzhalter von Regel 1 und kommt nie vom Formular). Jede Position trägt ihren ``taxRate`` (fehlt er: den
       Satz des Kopfs); alle Positionen tragen GENAU denselben Satz, und er ist der des Kopfs (bis auf das Rauschen der Kommazahl). Ein Satz zwischen 0 und
       1 Prozent lässt sich nicht eindeutig lesen (die Position hieße 50 %, der Kopf 0,5 %) und wird abgelehnt. Kennzeichen ``None``, keine Momentaufnahme –
       auch dann, wenn der Entwurf bisher welche trug: Der Nutzer hat die Vorbelegung gewählt, die Momentaufnahme entfällt mit der Wahl.
       2a. Mit ``taxRateId`` im Kopf: Kopf und jede Position tragen den Satz des Eintrags (``TAX_CHOICE_RATE_DIFFERS``); jede Position bekommt die
           Momentaufnahme des Eintrags (``_snapshot_to_write``: bei der Vorbelegung keine), Kennzeichen ``None``.
    3. ``taxMode`` ``'mixed'``: jede Position braucht einen eigenen Satz. Ohne ``taxRateId`` GENAU einen aus ``tax_groups.MIXED_TAX_RATES``, mit ihr den des
       Eintrags (Momentaufnahme, ``_snapshot_to_write``). **Je Satz höchstens eine Momentaufnahme** (``TAX_SAME_RATE_TWICE``): zwei Positionen mit gleichem Satz tragen
       dieselbe – auch „ohne“ gegen „mit“ ist verschieden (der Eintrag der Vorbelegung zählt als „ohne“: er schreibt keine). Sonst gäbe es in einem Beleg zwei
       0-%-Arten, zwei Befreiungsgründe oder eine Satzgruppe mit gemischter Rundung, und die Dokumente und das Buchen (``group_snapshots``) könnten sie nicht lesen.
       Tragen alle denselben Satz, ist es ein gewöhnlicher Beleg: Kopf = dieser Satz als Bruch, Kennzeichen ``None``. Bei mindestens zwei verschiedenen Sätzen ist der Kopf
       der HÖCHSTE als Bruch – ein Platzhalter, nie negativ; maßgeblich sind die Satzgruppen – und das Kennzeichen ``1``.

    ``{n}`` in den Meldungen ist die Zeile der Maske (``_position_number``). Die Summen rechnet ``recompute_invoice_totals`` aus den hier gelieferten Sätzen und
    Momentaufnahmen; die Stammdaten liest ``db`` nur, wenn eine ``taxRateId`` da ist."""
    mode = data.get('taxMode')
    if mode not in (None, '', 'mixed'):
        raise _SaveRefused(TAX_MODE_INVALID)
    per_item = mode == 'mixed'
    head_choice = data.get('taxRateId') is not None
    if per_item and head_choice:
        raise _SaveRefused(TAX_MODE_INVALID)
    # Nur an einer Liste von Objekten gibt es eine ID zu lesen: Bei allem anderen (``[1]``, ``{"a": 1}``, ``[[]]``) bleibt es bei der Reihenfolge von 2.7.0 – Kopfsatz und
    # „je Position ohne Steuerausweis“ werden vor dem ersten Zugriff auf eine Position geprüft, abgelehnt wird dort, mit dem Satz von damals
    item_choice = (isinstance(items, list) and all(isinstance(item, dict) for item in items)
                   and any(item.get('taxRateId') is not None for item in items))
    if not data.get('showTax', True):
        if per_item:
            raise _SaveRefused(TAX_PER_ITEM_WITHOUT_TAX)
        if head_choice or item_choice:
            raise _SaveRefused(TAX_CHOICE_WITHOUT_TAX)
        return -1, None, [0] * len(items), [None] * len(items)

    entries = {}

    def entry_of(raw):
        """Der Eintrag der Steuersätze zu einer ``taxRateId``, wenn er jetzt wählbar ist, sonst ``None``; jede ID wird einmal gelesen."""
        entry_id = _choice_id(raw)
        if not entry_id:
            return None
        if entry_id not in entries:
            entry = db.get_tax_rate(entry_id)
            entries[entry_id] = entry if entry is not None and entry.selectable else None
        return entries[entry_id]

    if not per_item:
        if item_choice:
            raise _SaveRefused(TAX_MODE_INVALID)               # ein Steuersatz je Position gibt es nur mit dem Häkchen
        head = data.get('taxRate')
        head_rate = _head_rate(head)
        if head_rate is None:
            raise _SaveRefused(TAX_RATE_INVALID)
        rates = [item.get('taxRate', head) for item in items]
        exact = [_exact_rate(rate) for rate in rates]
        if head_choice:
            entry = entry_of(data['taxRateId'])
            if entry is None:
                raise _SaveRefused(TAX_CHOICE_HEAD_GONE)
            chosen = bp_pct(entry.bp)
            for number, rate in enumerate(exact, 1):
                position = _position_number(items[number - 1], number)
                if rate is None:
                    raise _SaveRefused(TAX_ITEM_INVALID.format(n=position))
                if rate != chosen:
                    raise _SaveRefused(TAX_CHOICE_RATE_DIFFERS.format(n=position))
            if exact and abs(chosen - head_rate) > _HEAD_RATE_NOISE:
                raise _SaveRefused(TAX_CHOICE_RATE_DIFFERS.format(n=_position_number(items[0], 1)))
            return head, None, rates, [_snapshot_to_write(entry) for _ in items]
        for number, rate in enumerate(exact, 1):
            position = _position_number(items[number - 1], number)
            if rate is None:
                raise _SaveRefused(TAX_ITEM_INVALID.format(n=position))
            if rate != exact[0]:
                raise _SaveRefused(TAX_ITEM_DIFFERS.format(n=position))
        if exact and abs(exact[0] - head_rate) > _HEAD_RATE_NOISE:
            # alle Positionen gleich, aber nicht der Satz des Kopfs: ein anderer Satz – oder einer zwischen 0 und 1 Prozent
            raise _SaveRefused(TAX_RATE_INVALID if 0 < head_rate < 1 else TAX_ITEM_DIFFERS.format(n=_position_number(items[0], 1)))
        return head, None, rates, [None] * len(items)
    percents, snapshots, seen = [], [], {}
    for number, item in enumerate(items, 1):
        position = _position_number(item, number)
        rate = item.get('taxRate')
        if rate is None or rate == '':
            raise _SaveRefused(TAX_ITEM_MISSING.format(n=position))
        percent = _exact_rate(rate)
        if percent is None:
            raise _SaveRefused(TAX_ITEM_INVALID.format(n=position))
        snapshot = None
        if item.get('taxRateId') is None:
            if percent not in MIXED_TAX_RATES:
                shown = format(percent.normalize(), 'f').replace('.', ',')        # 'f': nie die Schreibweise 1E+1; Komma wie auf der Seite
                raise _SaveRefused(TAX_ITEM_NOT_ALLOWED.format(n=position, rate=shown))
        else:
            entry = entry_of(item['taxRateId'])
            if entry is None:
                raise _SaveRefused(TAX_CHOICE_GONE.format(n=position))
            if percent != bp_pct(entry.bp):
                raise _SaveRefused(TAX_CHOICE_RATE_DIFFERS.format(n=position))
            snapshot = _snapshot_to_write(entry)
        # Je Satz höchstens eine Momentaufnahme: Die erste Position eines Satzes legt sie fest (auch „keine“), jede weitere muss dieselbe tragen
        identity = None if snapshot is None else tuple(snapshot.values())
        exempt = snapshot is not None and snapshot['tax_category'] == 'E'
        first_identity, first_exempt = seen.setdefault(percent, (identity, exempt))
        if identity != first_identity:
            raise _SaveRefused(TAX_SAME_RATE_TWICE.format(n=position, rate=group_label(percent.normalize(), exempt or first_exempt)))
        percents.append(percent)
        snapshots.append(snapshot)
    return float(max(percents) / 100), (1 if len(set(percents)) > 1 else None), [item['taxRate'] for item in items], snapshots


def _refuse_gone_revenue_accounts(db, tx, rows):
    """Das Erlöskonto jeder Momentaufnahme eines Steuersatzes aus den Stammdaten (``rows``: die Positionen oder die Momentaufnahmen, ``None`` und Zeilen ohne
    ``revenue_coa_id`` zählen nicht) in der Transaktion ``tx`` prüfen, die die Positionen schreibt – als Erstes, vor jedem Schreiben. ``_tax_fields`` liest den Eintrag
    davor, ohne Sperre; ``InvoiceItems.RevenueCoaId`` hat keinen Fremdschlüssel, und wer zwischen Lesen und Schreiben das Konto des Eintrags löscht, ließe den Entwurf sonst
    auf ein Konto zeigen, das es nicht mehr gibt. Steht das Konto nicht (mehr) im Kontenrahmen oder ist es kein Erlöskonto, lehnt ``TAX_CHOICE_CHANGED`` ab (``_SaveRefused``:
    die Transaktion rollt zurück, nichts ist gespeichert, keine Nummer verbraucht). Ohne ein Konto in den Zeilen (der Beleg ohne Eintrag, die Vorbelegung) geschieht nichts –
    auch keine Sperre: Der Ablauf bleibt der bisherige."""
    wanted = {row['revenue_coa_id'] for row in rows if row and row.get('revenue_coa_id') is not None}
    if not wanted:
        return
    if not tx.conn.in_transaction:
        tx.conn.execute('BEGIN IMMEDIATE')         # erst die Schreibsperre, dann lesen: Bis zum Commit löscht niemand das Konto
    if db.missing_revenue_coas(tx.conn, wanted):
        raise _SaveRefused(TAX_CHOICE_CHANGED)


def handle_invoice_save(post_body: bytes):
    """Save or update invoice to database

    Returns the JSON response (bytes) with invoice_id. Status und Rest (``AmountDue``) kommen nie vom
    Client: eine neue Rechnung ist ein Entwurf (oder abgeschlossen), jeder andere Status wird über
    ``/invoice/status`` gesetzt. Bei einer versendeten Rechnung lehnt ``Database.correct_invoice`` jede
    Änderung an Finanzangaben ab (``db.invoice_lock``): Antwort mit Statuscode 409; die änderbaren Felder
    schreibt sie als Berichtigung (neue Fassung, Protokoll).
    """
    data = _json_request(post_body)         # kein gültiges Objekt: InvalidRequest → 400 (app.py)
    return _document_once(data, 'invoiceId', _save_invoice, INVOICE_MASK_USED)


INVOICE_MASK_USED = 'Diese Maske ist schon gespeichert: Rechnung {number}. Zum Ändern bitte diese Rechnung öffnen.'
QUOTE_MASK_USED = 'Diese Maske ist schon gespeichert: Angebot {number}. Zum Ändern bitte dieses Angebot öffnen.'
QUOTE_CHANGED = 'Das Angebot wurde inzwischen geändert – bitte die Seite neu laden.'


def _document_once(data, id_key, save, used):
    """Eine Rechnung oder ein Angebot speichern (``save(data)`` liefert ``(ID, Antwort)``) und die Antwort als JSON. Ein NEUER Beleg entsteht je Maske nur einmal
    (``maskId``, ``masks.save_once``): Dieselbe Maske noch einmal ist 409 mit dem Satz ``used`` und der ID des Belegs (``savedId``). Ohne ``maskId`` – ein Skript, ein
    vorhandener Beleg – gibt es nichts wiederzuerkennen."""
    mask_id = data.get('maskId')
    if mask_id is not None and not is_mask_id(mask_id):
        raise InvalidRequest('maskId ist keine gültige Kennung')

    def run():
        document_id, answer = save(data)
        return answer, document_id                      # im Speicher bleibt nur die ID: Eine Nummer ist beliebig langer Text aus der Anfrage
    try:
        if mask_id is None or data.get(id_key) is not None:
            return _json_body(run()[0])
        answer, saved = save_once(mask_id, run)
        if saved:
            document = Database().get_invoice_by_id(saved)
            text = MASK_USED if document is None else used.format(number=document[InvoiceCol.NUMBER])        # ohne Nummer: Der Beleg ist wieder gelöscht
            return _json_body({'success': False, 'error': text, 'savedId': saved}, 409)
        return _json_body(answer)
    except _SaveRefused as refusal:
        return _json_body({'success': False, 'error': refusal.text}, refusal.status)
    except Exception as e:
        return _save_failed(e)


def _refuse_older_mask(db, tx, document_id, data, changed):
    """Die Maske eines vorhandenen Belegs trägt den Änderungsstand, den sie beim Öffnen gezeigt hat (``loadedState``, ``Database.invoice_state``). Steht der Beleg
    inzwischen anders da, lehnt das Speichern ab (409, ``changed``) – in der Transaktion ``tx``, vor dem ersten Schreiben. Ohne die Angabe wird nichts verglichen."""
    loaded = data.get('loadedState')
    if loaded is None:
        return
    if not tx.conn.in_transaction:
        tx.conn.execute('BEGIN IMMEDIATE')
    state = db.invoice_state(document_id, tx.conn)
    if state is not None and state != loaded:
        raise _SaveRefused(changed, 409)


def _state_for_mask(db, tx, document_id, data):
    """Der Änderungsstand nach dem Speichern, für die Antwort: Mit ihm speichert dieselbe Maske weiter, bis sie neu geladen ist. Gelesen in der Transaktion ``tx`` –
    nach ihr könnte er schon die Änderung eines anderen Fensters enthalten. Nur für eine Maske, die mit ihm arbeitet (sie schickt ``maskId`` oder ``loadedState``)."""
    if data.get('maskId') is None and data.get('loadedState') is None:
        return {}
    return {'loadedState': db.invoice_state(document_id, tx.conn)}


def _open_invoice_fields(data):
    """Die Felder einer versendeten oder stornierten Rechnung, die sich noch ändern lassen. Das
    Formular schickt für sie nur, was der Nutzer geändert hat (kein ``items``): Zahlungshinweis,
    Bestellnummer, Leitweg-ID, Leistungsdatum, Ende des Leistungszeitraums. Die Anschrift bleibt, wie sie steht – nur mit
    ``refreshAddress`` wird sie neu aus den Stammdaten desselben Kunden übernommen (das erledigt
    ``Database.correct_invoice``). Ein Entwurf oder eine unbekannte Rechnung wird so nicht gespeichert:
    Dort gilt das komplette Formular."""
    fields = {}
    for key, field in (('paymentTerms', 'payment_terms'), ('orderNumber', 'order_number'),
                       ('deliveryDate', 'delivery_date'), ('serviceDateEnd', 'service_date_end')):
        if key in data and not (key == 'paymentTerms' and data[key] is None):       # ``null`` ist beim Zahlungshinweis keine Angabe: NULL hieße „Standardtext“
            fields[field] = data[key]
    if 'buyerReference' in data:
        fields['buyer_reference'] = fields['buyer_route_id'] = data['buyerReference']
    return fields


BANK_ACCOUNT_INVALID = 'Bitte eine gültige Bankverbindung wählen.'
DUE_DATE_INVALID = 'Bitte ein gültiges Fälligkeitsdatum angeben oder das Feld leer lassen.'
VALID_UNTIL_INVALID = 'Bitte ein gültiges Datum für „gültig bis“ angeben oder das Feld leer lassen.'
INVOICE_DATE_INVALID = 'Bitte ein gültiges Rechnungsdatum angeben.'
DELIVERY_DATE_INVALID = 'Bitte ein gültiges Leistungsdatum angeben.'
QUOTE_DATE_INVALID = 'Bitte ein gültiges Angebotsdatum angeben.'


def _blank(value):
    """Leer im Sinn des Formulars: nichts oder Text nur aus Leerraum."""
    return value is None or (isinstance(value, str) and not value.strip())


def _trimmed(value):
    """Die Nummer eines Belegs ohne Leerraum außen; was kein Text ist, bleibt, wie es kam."""
    return value.strip() if isinstance(value, str) else value


def _check_optional_day(value, refusal):
    """Ein Datum des Formulars, das leer bleiben darf (``dueDate`` der Rechnung, ``validUntil`` des Angebots). Leer (nichts, ``''``, Text nur aus Leerraum) ist „kein Datum“ und geht so durch, wie es kam; sonst gilt nur ein
    Kalendertag als Text in der Form ``JJJJ-MM-TT`` (kein ``2026-02-30``, kein Zeitanteil, kein Leerraum außen, kein anderer Typ – ``fromisoformat`` allein läse auch ``20260607``, darum der Vergleich mit dem Rückweg).
    Alles andere lehnt ab (:class:`_SaveRefused`, 400, ``refusal``), bevor etwas geschrieben ist: Die Spalte nähme in SQLite jeden Wert."""
    if _blank(value):
        return
    try:
        if isinstance(value, str) and datetime.date.fromisoformat(value).isoformat() == value:
            return
    except ValueError:
        pass
    raise _SaveRefused(refusal, 400)


def _check_day(value, refusal):
    """Ein Pflichtdatum des Formulars (``invoiceDate`` und ``deliveryDate`` der Rechnung, ``quoteDate`` des Angebots), das die Anwesenheitsprüfung schon bestanden hat (fehlt es ganz – nichts oder ``''`` –,
    lehnt sie mit ihrem eigenen Satz ab): Es gilt nur, was die App überall als Tag liest (``period.parse_iso_date``, wie das Buchungsdatum: genau ``JJJJ-MM-TT``, ein Kalendertag, Jahr 1900–2200; kein Leerraum, kein
    Zeitanteil, kein anderer Typ – auch ``[]``, ``0`` und ``false`` sind angegeben und kein Tag). Alles andere lehnt ab (:class:`_SaveRefused`, 400, ``refusal``), bevor etwas geschrieben ist: Die Spalte nähme in SQLite
    jeden Wert."""
    if parse_iso_date(value) is None:
        raise _SaveRefused(refusal, 400)


def _bank_account_id(data):
    """``bankAccountId`` des Formulars, wie ``Invoices.BankAccountId`` es bekommt: ``None`` (NULL) für „keine Bankverbindung“ – nichts oder ``''``, so schickt die Maske sie –,
    sonst die ID, streng wie ``_json_positive_id`` (eine ganze Zahl oder Ziffern in Normalform). Alles andere – Text, Wahrheitswert, Bruch, Liste, 0, eine negative oder zu große
    Zahl – lehnt ab (:class:`_SaveRefused`, 400, ``BANK_ACCOUNT_INVALID``), bevor etwas geschrieben ist. Gibt es zu einer gültigen ID kein Konto, sagt es der Fremdschlüssel beim
    Schreiben (``db.core.ForeignKeyError``)."""
    if data.get('bankAccountId') in (None, ''):
        return None
    try:
        return _json_positive_id(data, 'bankAccountId')
    except InvalidRequest:
        raise _SaveRefused(BANK_ACCOUNT_INVALID, 400) from None


def _skonto_columns(days, percent):
    """Was ``Invoices.SkontoDays``/``SkontoPercent`` aus den Angaben des Formulars bekommen – nach ``_check_skonto``, das sie angenommen hat: ein gültiges Skonto als Zahlen (Tage
    ``int``, Prozent ``float``, nie der Text des Formulars), „kein Skonto“ in der Form leer (nichts, ``''``, Text nur aus Leerraum) als ``None`` (NULL), eine 0 als 0 (die Maske
    schickt nie 0, ein anderer Client kann es). ``(Tage, Prozent)``."""
    from export.einvoice_model import parse_skonto
    skonto = parse_skonto(days, percent)
    if skonto is not None:
        return skonto[0], float(skonto[1])
    return tuple(None if _blank(value) else 0 for value in (days, percent))     # beide sind leer oder 0: was nicht leer ist, ist eine 0


POSITION_INVALID = 'Die Positionen ließen sich nicht lesen – bitte die Seite neu laden.'


def _contact_id(data, key):
    """``customerId`` bzw. ``ownCompanyId`` des Formulars, streng wie ``_json_positive_id`` (eine ganze Zahl oder Ziffern in Normalform) – ``None``, wenn es keine ID ist (``true``, ``1.5``,
    ``'01'``, ``' 1'``, eine Liste, eine negative Zahl): Der Aufrufer meldet dann „Kunde nicht gefunden“ bzw. „Eigene Firma nicht gefunden“, bevor etwas geschrieben ist. Die Datenbank
    läse ``true`` als Kontakt 1."""
    try:
        return _json_positive_id(data, key)
    except InvalidRequest:
        return None


def _stored_position(value):
    """``InvoiceItems.Position`` aus ``item['position']``: die Zeile der Maske als ``int`` (``_read_position``). Alles andere – fehlt, Text, Kommazahl, Wahrheitswert, unter 1 oder über
    9999 – lehnt ab (:class:`_SaveRefused`, 400, ``POSITION_INVALID``), bevor etwas geschrieben ist."""
    position = _read_position(value)
    if position is None:
        raise _SaveRefused(POSITION_INVALID, 400)
    return position


def _comma_number(number):
    """``number`` (``Decimal``) als Kommazahl, so wie die Spalte REAL sie speichert – ``None``, wenn das nicht DIESELBE Zahl wäre: ``number`` ist nicht endlich, zu groß für eine Kommazahl (``1e999`` wäre
    ``inf``) oder hat mehr Stellen, als eine Kommazahl trägt (``1.00000000000000001`` wäre ``1.0``, und ``1.0`` liest die App als 100 %). Verglichen wird als Zahl, nicht als Text: ``19.0`` und ``1e2`` sind 19 und 100."""
    if not number.is_finite():
        return None
    stored = float(number)
    return stored if Decimal(repr(stored)) == number else None


# Ab hier trägt ein Beleg keine Menge mehr (Grenze wie ``_finite_number``)
_QUANTITY_LIMIT = Decimal(10) ** 12


def _stored_quantity(value):
    """``InvoiceItems.Quantity`` aus ``item['quantity']``, nachdem ``recompute_invoice_totals`` damit gerechnet hat – gespeichert wird die Zahl, mit der gerechnet wurde: eine JSON-Zahl bleibt, wie sie ist; ein
    Text, den die Rechnung als Zahl gelesen hat (``money._to_decimal``: Leerraum außen, Dezimalkomma, Exponent), steht als diese Zahl da – ``''`` als 1, wie die Rechnung es rechnet –, nie als Text. Fehlt die Menge
    (``None``), bleibt es dabei: Die Datenbank lehnt sie ab (``NOT NULL``). Abgelehnt wird, was sich nicht als dieselbe Zahl speichern lässt – eine Menge, deren Betrag ``_QUANTITY_LIMIT`` erreicht (``1e999`` steht bei
    Preis 0 sonst als ``inf`` da), und ein Text, dessen Kommazahl nicht dieselbe Zahl ist (``_comma_number``) –, mit dem Satz jeder unlesbaren Menge: ``ValueError`` wie bei ``money._to_decimal``, ``_save_error_text`` macht
    den festen Satz daraus (nie ein Wert der Anfrage)."""
    if value is None:
        return None
    number = _to_decimal(1 if value == '' else value)
    if not -_QUANTITY_LIMIT < number < _QUANTITY_LIMIT:      # kein ``abs``: Es rechnet im Kontext und scheitert bei einem riesigen Exponenten mit ``Overflow``
        raise ValueError('Menge zu groß')
    if not isinstance(value, str):
        return value
    stored = _comma_number(number)
    if stored is None:
        raise ValueError('Menge nicht als dieselbe Kommazahl speicherbar')
    return stored


def _stored_rate(value, refusal):
    """Ein Steuersatz des Formulars für ``Invoices.TaxRate`` bzw. ``InvoiceItems.TaxRate``, nachdem ``_tax_fields`` ihn geprüft hat – gespeichert wird die Zahl, mit der gerechnet wurde: eine JSON-Zahl bleibt, wie sie ist; ein
    Text (``_tax_fields`` hat ihn über ``Decimal`` gelesen: Leerraum außen, Exponent) steht als dieselbe Zahl da – 0,19 bleibt 0,19, 19 bleibt 19, nie auf Prozent umgerechnet –, nie als Text. Abgelehnt wird, was sich nicht
    als dieselbe Zahl speichern lässt – ein Satz, der nicht endlich ist, und ein Text, dessen Kommazahl nicht dieselbe Zahl ist (``_comma_number``) –, mit ``refusal`` (:class:`_SaveRefused`): dem festen Satz der Stelle,
    ``TAX_RATE_INVALID`` im Kopf, ``TAX_ITEM_INVALID`` an einer Position."""
    if not isinstance(value, str):
        if isinstance(value, float) and not math.isfinite(value):
            raise _SaveRefused(refusal)
        return value
    stored = _comma_number(Decimal(value))
    if stored is None:
        raise _SaveRefused(refusal)
    return stored


def _store_as_numbers(head, rows):
    """Kopf und Positionen, wie ``_invoice_fields`` und ``handle_quote_save`` sie aus dem Formular gebaut haben, zu dem, was die Spalten bekommen: Zahlen, nie der Text der Anfrage. Das läuft
    NACH der Prüfung und der Rechnung, die mit den Werten des Formulars gelaufen sind (gleiche Annahmen, gleiche Ablehnungen, gleiche Summen). ``head``: der Kopf wie bei ``insert_invoice``
    (``tax_rate``), ``rows``: die Positionen wie bei ``insert_invoice_item`` (``position``, ``quantity``, ``tax_rate``); beide werden verändert. Was sich nicht als die Zahl speichern lässt, mit
    der gerechnet wurde, lehnt ab, bevor etwas geschrieben ist (``_stored_position``, ``_stored_quantity``, ``_stored_rate``). Der Einzelpreis und alle Beträge sind schon Zahlen:
    ``insert_invoice_item`` und ``insert_invoice`` schreiben sie als Minor Units (``to_minor``, das nichts Unendliches annimmt)."""
    head['tax_rate'] = _stored_rate(head['tax_rate'], TAX_RATE_INVALID)
    for row in rows:
        row['position'] = _stored_position(row['position'])
        row['quantity'] = _stored_quantity(row['quantity'])
        row['tax_rate'] = _stored_rate(row['tax_rate'], TAX_ITEM_INVALID.format(n=row['position']))


def _check_skonto(invoice_date, due_date, days, percent, gross):
    """Die Skonto-Angaben des Formulars prüfen (``export.einvoice_model.parse_skonto``); sonst :class:`_SaveRefused` mit dem
    Klartext. Skonto gibt es nur bei einem positiven Rechnungsbetrag (``gross``, Euro) und mit lesbarem Rechnungsdatum, dessen
    Frist sich darstellen lässt (``skonto_until`` rechnet immer, auch ohne Fälligkeit); endet die Frist nach der Fälligkeit, ist
    das ein Widerspruch."""
    from export.einvoice_model import (SKONTO_AFTER_DUE_MESSAGE, SKONTO_DATE_MESSAGE, SKONTO_POSITIVE_MESSAGE,
                                       parse_skonto, skonto_until)
    try:
        skonto = parse_skonto(days, percent)
    except ValueError as invalid:
        raise _SaveRefused(str(invalid)) from None
    if skonto is None:
        return
    if not gross > 0:
        raise _SaveRefused(SKONTO_POSITIVE_MESSAGE)
    try:
        start = datetime.date.fromisoformat(str(invoice_date or '')[:10])
    except ValueError:
        raise _SaveRefused(SKONTO_DATE_MESSAGE) from None
    until = skonto_until(start, skonto[0])
    if until is None:
        raise _SaveRefused(SKONTO_DATE_MESSAGE)
    try:
        due = datetime.date.fromisoformat(str(due_date or '')[:10])
    except ValueError:
        return                                   # ohne lesbare Fälligkeit gibt es nichts zu vergleichen
    if until > due:
        raise _SaveRefused(SKONTO_AFTER_DUE_MESSAGE)


def _invoice_fields(db, data, stored):
    """Kopf und Positionen aus dem Formular: ``(invoice_data, item_rows)``, Summen serverseitig
    exakt neu berechnet. Fehlt etwas, :class:`_SaveRefused`. Skonto-Tage, Skonto-Prozent und Bankverbindung stehen als NULL oder
    als Zahl da (``_skonto_columns``, ``_bank_account_id``), die Kontakte als IDs (``_contact_id``), Position, Menge und Steuersätze
    als Zahlen (``_store_as_numbers``; was sich nicht als die Zahl speichern lässt, mit der gerechnet wurde, lehnt ab), die Fälligkeit ist leer oder ein Kalendertag
    (``_check_optional_day``), Rechnungs- und Leistungsdatum sind ein Kalendertag (``_check_day``) – nur bei einer Rechnung, die sich schreiben lässt (nicht eingefroren)."""
    invoice_number = _trimmed(data.get('invoiceNumber'))
    invoice_date = data.get('invoiceDate')
    customer_id = data.get('customerId')
    own_company_id = data.get('ownCompanyId')
    buyer_reference = data.get('buyerReference')
    payment_terms = data.get('paymentTerms')
    due_date = data.get('dueDate')
    tax_rate = data.get('taxRate')
    show_tax = data.get('showTax', True)   # False = Kleinunternehmer (§19), keine USt
    currency = data.get('currency', 'EUR')
    items = data.get('items', [])

    # XRechnung optional fields
    order_number = data.get('orderNumber')
    delivery_date = data.get('deliveryDate')
    service_end = data.get('serviceDateEnd')
    payment_means = data.get('paymentMeans')
    discount_percentage = data.get('discountPercentage')
    discount_days = data.get('discountDays')

    # Validate required fields – ein Datum fehlt ganz, wenn nichts oder ``''`` kommt; jeder andere Wert ist angegeben, ob er ein Tag ist, prüft ``_check_day``
    if not invoice_number or invoice_date in (None, '') or not customer_id or not own_company_id:
        raise _SaveRefused('Pflichtfelder fehlen')

    if not items or len(items) == 0:
        raise _SaveRefused('Mindestens eine Position erforderlich')

    # Leistungsdatum ist Pflicht (§ 14 UStG). Bereits versendete Rechnungen
    # sind eingefroren und werden nicht nachträglich geprüft.
    frozen = stored is not None and status_group(stored[InvoiceCol.STATUS]) != 'editable'
    if frozen and payment_terms is None:
        payment_terms = stored[InvoiceCol.PAYMENT_TERMS]           # nicht angegeben ist keine Änderung (NULL hieße „Standardtext“)
    if delivery_date in (None, '') and not frozen:
        raise _SaveRefused('Leistungsdatum fehlt – Pflichtangabe nach § 14 UStG '
                           '(Datum der Lieferung/Leistung).')
    # Rechnungs- und Leistungsdatum, das Ende des Leistungszeitraums, die Zahlungsart und die Fälligkeit eines Entwurfs: Die beiden Daten sind ein Kalendertag (``_check_day``, zuerst – alles Weitere rechnet mit ihnen),
    # ungültig oder ein Ende vor dem Beginn wird abgelehnt (400), bevor etwas geschrieben ist; die Überweisung und ein Ende am Beginn stehen als NULL da, die Fälligkeit bleibt leer oder ein Kalendertag
    # (``_check_optional_day``, vor ``_check_skonto``, das sie liest). Bei einer eingefrorenen Rechnung prüft die Berichtigung (Leistungsdatum, Ende) bzw. die Sperre (Rechnungsdatum, Zahlungsart, Fälligkeit) selbst:
    # Die Werte gehen so, wie sie kommen, an ``Database.correct_invoice``
    if not frozen:
        _check_day(invoice_date, INVOICE_DATE_INVALID)
        _check_day(delivery_date, DELIVERY_DATE_INVALID)
        try:
            service_end = normalize_service_end(delivery_date, service_end)
            payment_means = stored_payment_means(payment_means)
        except ValueError as invalid:
            raise _SaveRefused(str(invalid), 400) from None
        _check_optional_day(due_date, DUE_DATE_INVALID)

    # Phase 2: Summen serverseitig exakt neu berechnen – den vom Client
    # gelieferten net/tax/gross-Werten wird bewusst nicht vertraut. Bei
    # Kleinunternehmer (§19) wird ohne Steuer gerechnet (Brutto = Netto).
    # Die Sätze der Positionen prüft ``_tax_fields`` (auch der Kopfsatz, das Kennzeichen „Steuersatz je Position“ und die Momentaufnahmen eines
    # Steuersatzes aus den Stammdaten kommen von dort).
    stored_tax_rate, mixed, item_rates, snapshots = _tax_fields(db, data, items)
    net_amount, tax_amount, gross_amount, line_nets = recompute_invoice_totals(
        [{**item, 'taxRate': rate} for item, rate in zip(items, item_rates)],
        Decimal(0),                           # jede Position trägt ihren Satz aus ``_tax_fields``: Die Vorgabe wird nie gebraucht
        snapshots)

    # Skonto: Prozent und Tage zusammen und brauchbar, nur bei positivem Betrag, die Frist nicht nach der Fälligkeit. Eine
    # eingefrorene Rechnung wird nicht geprüft: Ihr Skonto ist gesperrt, und ein Altwert darf sie nicht an einer Berichtigung
    # hindern – ihre Werte gehen so, wie sie kommen, nur in den Vergleich der Sperre (geschrieben werden sie nie). Was eine bearbeitbare
    # Rechnung speichert, sagt ``_skonto_columns``: NULL oder Zahlen.
    if not frozen:
        _check_skonto(invoice_date, due_date, discount_days, discount_percentage, gross_amount)
        discount_days, discount_percentage = _skonto_columns(discount_days, discount_percentage)

    # Get customer data for invoice – die ID streng (``_contact_id``): ``true`` ist nicht der Kontakt 1
    customer_id = _contact_id(data, 'customerId')
    customer = db.get_contact_by_id(customer_id) if customer_id else None
    if not customer:
        raise _SaveRefused('Kunde nicht gefunden')

    # Get own company for sender line
    own_company_id = _contact_id(data, 'ownCompanyId')
    own_company = db.get_contact_by_id(own_company_id) if own_company_id else None
    if not own_company:
        raise _SaveRefused('Eigene Firma nicht gefunden')

    # Get bank account data
    bank_account_id = _bank_account_id(data)
    account = db.get_account_by_id(bank_account_id) if bank_account_id else None

    invoice_data = {
        'invoice_number': invoice_number,
        'invoice_date': invoice_date,
        'own_company_id': own_company_id,
        **seller_snapshot(own_company),
        'customer_id': customer_id,
        **(buyer_snapshot(customer) if not frozen else {}),
        'buyer_vat_id': document_tax_id(customer),
        'buyer_reference': buyer_reference,
        'buyer_route_id': buyer_reference,  # Same as buyer_reference for XRechnung
        'order_number': order_number,
        'currency': currency,
        'delivery_date': delivery_date,
        'service_date_end': service_end,
        'payment_means': payment_means,
        'payment_terms': payment_terms,
        'payment_due_date': due_date,
        'skonto_days': discount_days,
        'skonto_percent': discount_percentage,
        'bank_account_id': bank_account_id,
        **bank_snapshot(account),
        'tax_category': 'S',  # Standard tax
        'tax_rate': stored_tax_rate,      # Sentinel -1 in TaxRate kennzeichnet "kein USt-Ausweis" (vs. echte 0%)
        'mixed_tax_rates': mixed,
        'sum_net': net_amount,
        'tax_amount': tax_amount,
        'sum_gross': gross_amount,
        'amount_due': gross_amount,   # vor dem Versenden gibt es keine Zahlung; danach rechnet es die Zahlungslogik
    }
    # Positionen (Positionssumme serverseitig berechnet)
    item_rows = [{
        'position': item.get('position'),
        'article_id': None,  # No article linkage for now
        'description': item.get('description'),
        'quantity': item.get('quantity'),
        'unit': item.get('unit', 'C62'),  # C62 = piece
        'price_per_unit': item.get('unitPrice'),
        'total_net': line_nets[idx],
        'tax_category': 'S',
        'tax_rate': item_rates[idx],
        **(snapshots[idx] or {}),             # die Momentaufnahme eines Steuersatzes aus den Stammdaten (überschreibt ``tax_category``); ohne sie nichts
    } for idx, item in enumerate(items)]
    # Eine eingefrorene Rechnung schreibt weder Kopf noch Positionen: Ihre Werte gehen so, wie sie kommen, in den Vergleich der Sperre (wie das Skonto), damit ein Altwert im Bestand sie nicht
    # als geändert erscheinen lässt. Was eine bearbeitbare Rechnung schreibt, sind Zahlen.
    if not frozen:
        _store_as_numbers(invoice_data, item_rows)
    return invoice_data, item_rows


INVOICE_ID_INVALID = 'Ungültige Rechnungs-ID'
QUOTE_ID_INVALID = 'Ungültige Angebots-ID'


def _document_id(data, key, invalid):
    """``key`` des Formulars (``invoiceId``, ``quoteId``) als Ganzzahl; fehlt es (oder ist es ``null``), ist es ein neuer Beleg
    (``None``). Gelesen wird nur eine ganze Zahl – als Zahl, als ganzzahliger Bruch (``1.0``) oder als Text in
    Normalform (``"1"``). Alles andere (``1.5``, ``true``, ``"01"``, ``"1.0"``, ``" 1"``, ``""``) lehnt die Anfrage
    ab (:class:`_SaveRefused`, 400, ``invalid``): Die Datenbank fände den Beleg 1 auch damit, aber den Ordner
    ``Fassungen/1.0`` gibt es nicht – die Nummernsperre eines Bestands aus 2.1.2 griffe nicht –, und die Antwort
    trüge den Wert der Anfrage statt der ID. Zurück kommt ``None`` oder ein ``int``."""
    value = data.get(key)
    if value is None:
        return None
    try:
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        elif isinstance(value, str) and value.isascii() and value.isdigit() and str(int(value)) == value:
            value = int(value)
    except ValueError:                           # mehr Ziffern, als Python in eine Zahl wandelt
        value = None
    if isinstance(value, bool) or not isinstance(value, int):
        raise _SaveRefused(invalid, 400)
    return value


def _invoice_id(data):
    """``invoiceId`` des Formulars (``_document_id``)."""
    return _document_id(data, 'invoiceId', INVOICE_ID_INVALID)


def _save_invoice(data):
    """Die Rechnung aus dem Formular speichern: ``(ID, Antwort)``."""
    from export.invoice_files import DOCUMENT_REMOVED, document_state, drop_outdated_documents

    # Check if this is an update (invoiceId present) or new invoice
    invoice_id = _invoice_id(data)
    is_update = invoice_id is not None
    db = Database()
    # Der Stand vor dem Speichern bestimmt nur, welche Angaben das Formular mitbringen muss; ob
    # etwas gesperrt ist, entscheidet ``update_invoice_fields`` in der Transaktion des Schreibens
    stored = db.get_document(invoice_id, 'invoice') if is_update else None
    sent = stored is not None and status_group(stored[InvoiceCol.STATUS]) != 'editable'
    if sent and 'items' not in data:
        invoice_data, item_rows = _open_invoice_fields(data), None
    else:
        invoice_data, item_rows = _invoice_fields(db, data, stored)
    if sent:
        return _correct_invoice(db, invoice_id, invoice_data, item_rows, data)
    before = document_state(db, invoice_id) if stored is not None else None

    # Kopf und Positionen in EINER Transaktion: scheitert ein Schritt, bleibt
    # nichts halb gespeichert zurück – kein Kopf ohne Positionen (der nächste
    # Versuch scheiterte sonst an der schon vergebenen Rechnungs-Nr.), keine gelöschten
    # Positionen hinter einem gescheiterten Update und keine verbrauchte Rechnungsnummer.
    try:
        with db.transaction() as tx:
            _refuse_gone_revenue_accounts(db, tx, item_rows)       # als Erstes: ein Konto, das es nicht mehr gibt, lehnt ab, bevor etwas geschrieben oder vergeben ist
            if is_update:
                _refuse_older_mask(db, tx, invoice_id, data, CHANGED_MESSAGE)
                db.update_invoice_fields(tx, invoice_id, invoice_data, item_rows)
            else:
                # Die Nummer wird beim ersten Speichern vergeben – auch als Entwurf. Ist die Nummer des
                # Formulars noch der Vorschlag, den es beim Öffnen bekam (``numberSuggestion``), zählt sie
                # nicht als eigene: Ein zweites Fenster kann ihn inzwischen verbraucht haben, vergeben wird
                # frisch, und die Antwort nennt die Nummer, die gilt.
                requested = invoice_data['invoice_number']
                if requested == data.get('numberSuggestion'):
                    requested = None
                invoice_data['invoice_number'] = db.allocate_invoice_number(
                    tx.conn, invoice_data['invoice_date'], requested)
                invoice_data['status'] = 'finalized' if data.get('status') == 'finalized' else 'draft'
                invoice_id = db.insert_invoice(invoice_data, tx=tx)
                for item in item_rows:
                    db.insert_invoice_item({**item, 'invoice_id': invoice_id}, tx=tx)
            state = _state_for_mask(db, tx, invoice_id, data)
    except InvoiceLocked as locked:
        raise _SaveRefused(str(locked), 409) from None
    except (DocumentNotFound, NumberRangeError) as refusal:
        raise _SaveRefused(str(refusal)) from None
    result = {'success': True, 'invoice_id': invoice_id, **state}
    if not is_update:
        result['invoice_number'] = invoice_data['invoice_number']
    warning = drop_outdated_documents(db, before) if before else None
    if warning:
        result['warning'] = warning
        if warning == DOCUMENT_REMOVED:
            result['documentRemoved'] = True
    return invoice_id, result


def _correct_invoice(db, invoice_id, invoice_data, item_rows, data):
    """Das Speichern einer versendeten (oder stornierten) Rechnung ist eine Berichtigung
    (``Database.correct_invoice``): Ohne Abweichung vom Gespeicherten geschieht nichts; sonst legt sie in
    einer Transaktion die neue Fassung und das Protokoll an. ``documentVersion`` ist die Fassung, die die Maske
    geladen hat – fehlt sie oder ist sie veraltet, wird abgelehnt (409). Danach erzeugt dieser Weg das
    Dokument der neuen Fassung, wenn es eines abgelegt gab; scheitert das, bleibt die Berichtigung gespeichert
    und die Antwort trägt eine Warnung."""
    try:
        correction = db.correct_invoice(
            invoice_id, invoice_data, data.get('documentVersion'), userctx.get_user(),
            refresh_address=data.get('refreshAddress') is True, items=item_rows)
    except InvoiceLocked as locked:
        raise _SaveRefused(str(locked), 409) from None
    except CorrectionInvalid as invalid:                # vor jedem allgemeinen ValueError: eine ungültige Angabe, 400
        raise _SaveRefused(str(invalid), 400) from None
    except DocumentNotFound as refusal:
        raise _SaveRefused(str(refusal)) from None
    result = {'success': True, 'invoice_id': invoice_id}
    if correction.corrected:
        result['documentVersion'] = correction.version
        if correction.archived:
            warning = _generate_corrected_documents(db, invoice_id)
            if warning:
                result['warning'] = warning
    return invoice_id, result


def _generate_corrected_documents(db, invoice_id):
    """Nach einer Berichtigung das PDF (+ XML) der neuen Fassung erzeugen – die bisherigen liegen in
    „Fassungen“. Returns einen Warntext, falls das nicht gelang; „PDF + E-Rechnung“ erzeugt die fehlende Datei
    dann (eine eingefrorene Rechnung ohne abgelegtes PDF darf erzeugt werden)."""
    from export.invoice_files import generate_invoice_documents
    try:
        result = generate_invoice_documents(db, invoice_id, overwrite_sent=True)
    except Exception as e:
        import traceback
        print(f"Error generating documents for corrected invoice {invoice_id}: {e}")
        traceback.print_exc()
        return ('Die Berichtigung ist gespeichert, aber das neue Dokument konnte nicht erstellt werden – '
                'bitte „PDF + E-Rechnung“ ausführen.')
    message = document_message(result, RETRY_DOCUMENTS)
    return f'Die Berichtigung ist gespeichert, aber: {message}' if message else None


_NOT_NULL_FIELDS = {
    'InvoiceItems.Position': 'die Positionsnummer',
    'InvoiceItems.Description': 'die Bezeichnung',
    'InvoiceItems.Quantity': 'die Menge',
    'InvoiceItems.PricePerUnit': 'der Einzelpreis',
    'InvoiceItems.TotalNet': 'die Positionssumme',
    'InvoiceItems.TaxRate': 'der Steuersatz',
}


NUMBER_TAKEN = 'Diese Nummer ist bereits vergeben.'


def _save_failed(exc):
    """Die Antwort auf eine Ausnahme beim Speichern einer Rechnung oder eines Angebots: der Klartext, der volle Fehler steht im Server-Log – außer bei einer
    Nummer, die es schon gibt (eine Ablehnung, kein Fehler)."""
    text = _save_error_text(exc)
    if text != NUMBER_TAKEN:
        import traceback
        traceback.print_exc()
    return _json_body({'success': False, 'error': text})


def _save_error_text(exc):
    """Fehlermeldung zum Speichern einer Rechnung oder eines Angebots im Klartext – ohne
    SQL-Details und Python-Meldungen (die stehen im Server-Log, ``_save_failed`` druckt sie)."""
    if isinstance(exc, DocumentNotFound):
        return str(exc)
    if isinstance(exc, ForeignKeyError):
        return f'{exc} – es wurde nichts gespeichert.'
    if isinstance(exc, sqlite3.IntegrityError):
        detail = str(exc)
        if detail.startswith('UNIQUE') and 'InvoiceNumber' in detail:
            return NUMBER_TAKEN
        if detail.startswith('NOT NULL') and detail.rsplit(': ', 1)[-1] in _NOT_NULL_FIELDS:
            reason = f'In einer Position fehlt {_NOT_NULL_FIELDS[detail.rsplit(": ", 1)[-1]]}'
        else:
            reason = 'Eine Pflichtangabe fehlt oder ist ungültig'
    elif isinstance(exc, sqlite3.Error):
        reason = 'Die Datenbank hat den Vorgang abgelehnt'
    elif isinstance(exc, (ArithmeticError, ValueError, TypeError, AttributeError, KeyError)):
        reason = 'Beträge, Mengen oder Positionen sind ungültig'
    else:
        reason = 'Unerwarteter Fehler (Einzelheiten im Server-Log)'
    return f'Speichern fehlgeschlagen: {reason} – es wurde nichts gespeichert.'


MAIL_PAID_NOTE = 'Der Rechnungsbetrag ist bereits beglichen.'


def _mail_payment_note(invoice):
    """Der Satz zur Zahlung im Standardtext der Mail zu einer Rechnung, '' für keinen. Um Geld bittet er nur, wo per Überweisung noch etwas zu zahlen ist – ist ein Teil schon bezahlt, um
    den Rest. Eine Gutschrift und eine Stornorechnung fordern nichts, eine stornierte, bar oder mit Karte bezahlte Rechnung auch nicht."""
    gross, due, status = (invoice[column] for column in (InvoiceCol.SUM_GROSS, InvoiceCol.AMOUNT_DUE, InvoiceCol.STATUS))
    if is_storno_row(invoice) or is_credit_note_row(invoice):
        return STORNO_PAYMENT_TEXT
    if status == 'cancelled' or not gross:
        return ''
    if status == 'paid' or due <= 0:
        return MAIL_PAID_NOTE
    if payment_means_code(invoice[InvoiceCol.PAYMENT_MEANS]) != PAYMENT_MEANS_DEFAULT:
        return ''
    what = 'den Rechnungsbetrag' if due >= gross else f"den offenen Betrag von {fmt_eur(due, symbol=False)} {invoice[InvoiceCol.CURRENCY] or 'EUR'}"
    deadline = '' if status == 'overdue' else ' innerhalb der angegebenen Zahlungsfrist'                              # bei „überfällig“ ist sie schon vorbei
    return f'Bitte überweisen Sie {what} unter Angabe der Rechnungsnummer{deadline}.'


def handle_send_invoice_email(post_body: bytes):
    """Send invoice via email
    
    Returns JSON response with success status
    """
    data = _json_request(post_body)
    invoice_id = _json_id(data, 'invoice_id')
    recipient_email = data.get('recipient_email')
    recipient_name = data.get('recipient_name', '')
    message_text = data.get('message_text')
    
    if not invoice_id or not recipient_email:
        return json.dumps({'success': False, 'error': 'Fehlende Parameter'}).encode()
    
    db = Database()
    invoice = db.get_document(invoice_id, 'invoice')   # nur Rechnungen, kein Angebot
    
    if not invoice:
        return json.dumps({'success': False, 'error': 'Rechnung nicht gefunden'}).encode()
    
    # Anhang ist die abgelegte PDF der Rechnung; ihr Pfad gilt nur im Dokumentordner des
    # Nutzers (export.invoice_files.stored_invoice_path). Ohne Datei geht nichts raus.
    from export.invoice_files import stored_invoice_path
    pdf_path, _ = stored_invoice_path(db, invoice_id, 'pdf')
    if not pdf_path:
        return json.dumps({'success': False,
                           'error': 'Kein PDF vorhanden – bitte zuerst erzeugen.'}).encode()

    invoice_number = invoice[InvoiceCol.NUMBER]
    
    # Absender ist die eigene Firma der Rechnung; nennt sie keine (ein Import), die eigene Firma der App
    own_company_id = invoice[InvoiceCol.OWN_COMPANY_ID]
    own_contact = (db.get_contact_by_id(own_company_id) if own_company_id else None) or db.get_own_contact()
    if not own_contact:
        return json.dumps({'success': False, 'error': 'Keine Absender-Kontaktdaten gefunden'}).encode()
    
    sender_name = own_contact[4] or own_contact[3] or 'Ihre Firma'
    sender_email = own_contact[9] or ''  # Email
    
    # Send email
    try:
        from server.email_sender import EmailSender
        email_sender = EmailSender()
        success, error = email_sender.send_invoice_email(
            recipient_email=recipient_email,
            recipient_name=recipient_name,
            invoice_number=invoice_number,
            pdf_path=pdf_path,
            sender_name=sender_name,
            sender_email=sender_email,
            message_text=message_text,
            storno=is_storno_row(invoice),
            payment_note=_mail_payment_note(invoice)
        )
        
        if success:
            return json.dumps({'success': True}).encode()
        else:
            return json.dumps({'success': False, 'error': error}).encode()
            
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return json.dumps({'success': False, 'error': 'Fehler beim E-Mail-Versand.'}).encode()


# ─── Asset-Handler ───────────────────────────────────────────────────────────

_ASSET_METHODS = ('linear', 'degressive')
_CATEGORY_METHODS = (*_ASSET_METHODS, 'both')
DEGRESSIVE_RATE_ERROR = 'Bitte den Satz der degressiven AfA angeben (über 0 bis 100 %, höchstens zwei Nachkommastellen).'
EXTENSION_AFTER_DISPOSAL = 'Die Hauptanlage ist an diesem Tag schon abgegangen.'
ASSET_PLAN_FOREIGN = 'Die Vorschau ist nur über die Seiten der App erreichbar.'
ASSET_CHANGED = 'Diese Anlage wurde inzwischen geändert (zum Beispiel in einem zweiten Fenster). Bitte neu öffnen – nichts wurde gespeichert.'


def _asset_rate(post_data, method, purchase_date, useful_life, asset=None):
    """Der Satz der degressiven AfA aus dem Formular: ``(Basispunkte, Satz der Ablehnung)``, je ``None`` ohne. Ein leeres Feld gilt als der Höchstsatz für diesen Kauf
    (``db.assets.degressive_limit``) – gibt es keinen, muss ein Satz dastehen. Hat die Maske kein Feld dafür (eine Seite von vor der Umstellung), behält eine schon degressive
    Anlage (``asset``) ihren gespeicherten, jede andere bekommt keinen, den niemand gesehen hat. Unverändert gespeichert bleibt auch „keiner“ (25 %) keiner."""
    if method == 'linear':
        return None, None
    kept = asset is not None and asset[9] != 'linear'                              # 9 = DepreciationMethod
    if 'degressive_rate' not in post_data:
        return (asset[ASSET_RATE], None) if kept else (None, f'{DEGRESSIVE_RATE_ERROR} {RELOAD_PAGE}')
    text = post_data.get('degressive_rate', [''])[0].strip()
    rate_bp = parse_rate_bp(text) if text else degressive_limit(purchase_date, useful_life)
    if not rate_bp:
        return None, DEGRESSIVE_RATE_ERROR
    return (None if kept and asset[ASSET_RATE] is None and rate_bp == DEGRESSIVE_DEFAULT_BP else rate_bp), None


@once_per_mask
def handle_add_asset(db: Database, post_data: dict):
    """Neue Anlage anlegen. Eine fehlende Bezeichnung, ein ungültiges Datum, eine ungültige Zahl oder ID und ein gewählter Datensatz, den es nicht (mehr) gibt,
    lehnt die Anfrage mit 400 und Klartext ab (die Seite einer neuen Anlage hat keinen Meldungsweg), nichts wird geschrieben."""
    name              = post_data.get('name', [''])[0].strip()
    description       = post_data.get('description', [''])[0].strip()
    purchase_date     = post_data.get('purchase_date', [''])[0].strip()
    purchase_price    = _finite_number(post_data.get('purchase_price', ['0'])[0], 0.0)
    useful_life       = _form_int(post_data.get('useful_life_years', ['1'])[0], *_USEFUL_LIFE_RANGE, default=1)
    method            = post_data.get('depreciation_method', ['linear'])[0]
    serial            = post_data.get('serial_number', [''])[0].strip()
    location          = post_data.get('location', [''])[0].strip()
    notes             = post_data.get('notes', [''])[0].strip()
    ids = _optional_form_ids(*(post_data.get(key, [''])[0] for key in
                               ('asset_category_id', 'coa_id', 'supplier_id', 'document_id', 'parent_id')))
    if ids is None:
        return 400, INVALID_REQUEST
    if method not in _ASSET_METHODS:
        return 400, INVALID_REQUEST
    cat_id, coa_id, supplier_id, document_id, parent_id = ids
    rate_bp, rate_problem = _asset_rate(post_data, method, purchase_date, useful_life)
    problem = _asset_problem(name, purchase_date, purchase_price, useful_life) or rate_problem
    if problem:
        return 400, problem
    gone = _gone(db, category=cat_id, coa=coa_id, supplier=supplier_id, document=document_id)
    if gone:
        return 400, f'{gone} {RELOAD_PAGE}'

    if parent_id:
        # Eine Erweiterung gehört zu einer vorhandenen Hauptanlage, nicht zu einer anderen Erweiterung –
        # sonst fehlte ihr Betrag im Plan (``Database.counts_toward_parent``). Die Meldung geht wie bei jeder
        # abgelehnten Aktion der Anlagenseite als ``err`` an die Seite der Anlage (``/assets/view``)
        parent = db.get_asset_by_id(parent_id)
        refusal = ('Die Hauptanlage gibt es nicht.' if parent is None
                   else 'Eine Erweiterung kann keine eigene Erweiterung bekommen.' if parent[19]  # Parent_ID
                   else EXTENSION_AFTER_DISPOSAL if _is_gone_on(parent, purchase_date) else None)
        if refusal:
            return 303, f'/assets/view?id={parent_id}&err={quote(refusal, safe="")}'

    db.insert_asset(
        name=name,
        description=description,
        asset_category_id=cat_id,
        coa_id=coa_id,
        purchase_date=purchase_date,
        purchase_price=purchase_price,
        useful_life_years=useful_life,
        depreciation_method=method,
        degressive_rate_bp=rate_bp,
        serial_number=serial,
        location=location,
        supplier_id=supplier_id,
        document_id=document_id,
        notes=notes,
        parent_id=parent_id,
    )
    return 303, '/assets'


def _is_gone_on(asset, day):
    """Ist die Anlage vor diesem Tag (ISO-Datum) abgegangen? Ihr AfA-Plan ist dann zu Ende: Der Betrag einer späteren Erweiterung stünde in keinem Jahr."""
    sold = parse_iso_date(asset[15])                                               # 15 = SaleDate
    return sold is not None and day > sold


def _asset_problem(name, purchase_date, purchase_price, useful_life):
    """Der Satz zur ersten fehlenden oder ungültigen Angabe einer Anlage, sonst ``None``. Der Browser verlangt sie ebenso; ohne Datum gäbe es keinen AfA-Plan."""
    if not name:
        return ASSET_NAME_ERROR
    if parse_iso_date(purchase_date) is None:
        return PURCHASE_DATE_ERROR
    if purchase_price is None or purchase_price < 0:
        return AMOUNT_ERROR
    if useful_life is None:
        return USEFUL_LIFE_ERROR
    return None


def _asset_error_location(asset_id, message):
    """Zurück auf die Seite der Anlage, die ``message`` über ``?err=`` als Meldung zeigt; nichts ist gespeichert."""
    return f'/assets/view?id={asset_id}&err={quote(message, safe="")}'


def handle_update_asset(db: Database, post_data: dict):
    """Bestehende Anlage aktualisieren. Ohne gültige ID: 400, ebenso eine Maske, die einen älteren Stand zeigt als den gespeicherten (``ASSET_CHANGED``); eine fehlende oder
    ungültige Angabe (``_asset_problem``) und einen gewählten Datensatz, den es nicht (mehr) gibt, lehnt die Seite der Anlage mit ihrer Meldung ab (``?err=``). In allen Fällen
    wird nichts geschrieben."""
    asset_id          = _form_id(post_data.get('asset_id', [''])[0])
    if asset_id is None:
        return 400, INVALID_REQUEST
    name              = post_data.get('name', [''])[0].strip()
    description       = post_data.get('description', [''])[0].strip()
    purchase_date     = post_data.get('purchase_date', [''])[0].strip()
    purchase_price    = _finite_number(post_data.get('purchase_price', ['0'])[0], 0.0)
    useful_life       = _form_int(post_data.get('useful_life_years', ['1'])[0], *_USEFUL_LIFE_RANGE, default=1)
    method            = post_data.get('depreciation_method', ['linear'])[0]
    serial            = post_data.get('serial_number', [''])[0].strip()
    location          = post_data.get('location', [''])[0].strip()
    notes             = post_data.get('notes', [''])[0].strip()
    ids = _optional_form_ids(*(post_data.get(key, [''])[0] for key in
                               ('asset_category_id', 'coa_id', 'supplier_id', 'document_id')))
    if ids is None:
        return 400, INVALID_REQUEST
    if method not in _ASSET_METHODS:
        return 400, INVALID_REQUEST
    cat_id, coa_id, supplier_id, document_id = ids
    asset = db.get_asset_by_id(asset_id)
    rate_bp, rate_problem = _asset_rate(post_data, method, purchase_date, useful_life, asset)
    problem = _asset_problem(name, purchase_date, purchase_price, useful_life) or rate_problem
    if problem:
        return 303, _asset_error_location(asset_id, problem)
    gone = ASSET_GONE if asset is None else _gone(db, category=cat_id, coa=coa_id, supplier=supplier_id, document=document_id)
    if gone:
        return 303, _asset_error_location(asset_id, f'{gone} {NOTHING_SAVED}')

    extension = db.counts_toward_parent(asset_id)
    status = post_data.get('status', [asset[17]])[0]                               # 17 = Status: Als „aktiv“ gespeichert, verlöre sie ihren Abgang
    if status != 'active' and extension:
        # Eine Erweiterung hat keinen eigenen Abgang (``Database.sell_asset``) und damit auch keinen eigenen
        # Status: nichts wird geschrieben, die Meldung geht wie bei jeder abgelehnten Aktion als ``err`` an die Seite
        return 303, (f'/assets/view?id={asset_id}&err='
                     + quote('Eine Erweiterung behält den Status der Hauptanlage.', safe=''))
    if status not in ('active', 'sold', 'scrapped'):
        return 400, INVALID_REQUEST
    if status == 'active' and asset[15] and loaded_state(post_data) is None:       # 15 = SaleDate: Eine Maske ohne Stand (von vor der Umstellung) hat den Abgang nicht gezeigt
        return 400, ASSET_CHANGED
    if purchase_date != asset[6]:                          # nur ein geändertes Datum: Ein Bestand, in dem es schon so steht, bleibt bearbeitbar
        parent = db.get_asset_by_id(asset[19]) if extension else None
        if parent and _is_gone_on(parent, purchase_date):
            return 303, _asset_error_location(asset_id, EXTENSION_AFTER_DISPOSAL)
        if status != 'active' and _is_gone_on(asset, purchase_date):
            return 303, _asset_error_location(asset_id, DISPOSAL_BEFORE_PURCHASE)

    try:
        db.update_asset(
            asset_id=asset_id,
            name=name,
            description=description,
            asset_category_id=cat_id,
            coa_id=coa_id,
            purchase_date=purchase_date,
            purchase_price=purchase_price,
            useful_life_years=useful_life,
            depreciation_method=method,
            degressive_rate_bp=rate_bp,
            serial_number=serial,
            location=location,
            supplier_id=supplier_id,
            document_id=document_id,
            notes=notes,
            status=status,
            loaded_state=loaded_state(post_data),
        )
    except RecordChanged:
        return 400, ASSET_CHANGED
    return 303, f'/assets/edit?id={asset_id}'


def handle_delete_asset(db: Database, asset_id: int):
    """Eine Anlage löschen (``Database.delete_asset``) und zurück auf die Liste, bei einer Erweiterung auf die Seite ihrer Hauptanlage. Lehnt die Datenbank ab (gebuchte AfA,
    Erweiterungen), steht der Grund auf der Seite der Anlage."""
    asset = db.get_asset_by_id(asset_id)
    try:
        db.delete_asset(asset_id)
    except ValueError as exc:
        return 303, _asset_error_location(asset_id, str(exc))
    parent_id = asset[19] if asset else None                                       # 19 = Parent_ID
    return 303, f'/assets/edit?id={parent_id}' if isinstance(parent_id, int) else '/assets'


def handle_asset_plan(db: Database, qs: dict):
    """Die AfA-Vorschau des Formulars (``GET /assets/plan``, rein lesend): JSON mit den Zeilen des Plans als Text (``pages_assets.plan_rows``), dem vorgeschlagenen Satz der
    degressiven AfA (dem Höchstsatz für diesen Kauf, leer ohne einen), dem Satz daneben und ob degressive AfA für diesen Kauf möglich ist (``None``: Datum oder Nutzungsdauer
    fehlt noch). Mit ``asset`` ist es der Plan, wie er nach dem Speichern wäre: mit gebuchten Jahren, Erweiterungen und Abgang (``Database.depreciation_plan``, ``draft``) – der
    entfällt mit dem Status „aktiv“.
    Was sich so nicht speichern ließe, hat keine Zeilen."""
    value = lambda name: qs.get(name, [''])[0].strip()
    date, years = parse_iso_date(value('date')), _form_int(value('years'), *_USEFUL_LIFE_RANGE)
    price, method, typed = _finite_number(value('price'), 0.0), value('method'), value('rate')
    limit, own = degressive_limit(date, years), parse_rate_bp(typed)
    rate_bp = own if typed else limit
    note, warn = rate_note(date, years, own)
    plan = []
    if date and years and price and price > 0 and method in _ASSET_METHODS and (method == 'linear' or rate_bp):
        if value('asset'):
            asset_id = _form_id(value('asset'))
            plan = db.depreciation_plan(asset_id, (price, date, years, method, rate_bp, value('status') == 'active')) if asset_id else []
        else:
            plan = db.calculate_depreciation_plan(price, date, years, method, rate_bp)
    return 200, json.dumps({'success': True, 'rate': rate_text(limit) if limit else '', 'note': note, 'warn': warn,
                            'possible': bool(limit) if date and years else None, 'rows': plan_rows(plan)})


def handle_book_depreciation(db: Database, post_data: dict):
    """AfA für ein Jahr buchen: Umbuchung „Aufwand an Anlagekonto“ (kein Bankkonto).

    ``coa_id`` ist das Aufwandskonto, ``asset_coa_id`` (optional) das Anlagekonto – ohne
    Angabe gilt das der Anlage bzw. ihrer Kategorie. Lehnt die Datenbank ab (Jahr schon
    gebucht, kein Anlagekonto), geht die Meldung als ``err`` an die Anlagenseite zurück. Ohne gültige ID: 400; ein ungültiges Jahr
    lehnt die Anlagenseite ebenfalls mit ihrer Meldung ab. In beiden Fällen wird nichts geschrieben."""
    asset_id    = _form_id(post_data.get('asset_id', [''])[0])
    # Fehlt das Aufwandskonto (leer, 0), lehnt die Datenbank-Schicht mit Klartext ab („Aufwandskonto fehlt“): Der Weg bleibt
    coa_id      = _form_int(post_data.get('coa_id', ['0'])[0], 0, 2 ** 63 - 1, default=0)
    ids = _optional_form_ids(post_data.get('asset_coa_id', [''])[0])
    if asset_id is None or coa_id is None or ids is None:
        return 400, INVALID_REQUEST
    (asset_coa_id,) = ids
    year        = _form_int(post_data.get('year', [''])[0], *_YEAR_RANGE)
    if year is None:
        return 303, _asset_error_location(asset_id, YEAR_ERROR)
    description = post_data.get('description', [''])[0].strip() or None

    try:
        db.book_depreciation(
            asset_id=asset_id,
            year=year,
            coa_id_expense=coa_id,
            coa_id_asset=asset_coa_id,
            description=description,
        )
    except ValueError as exc:
        return 303, f'/assets/view?id={asset_id}&err={quote(str(exc), safe="")}'
    return 303, f'/assets/view?id={asset_id}'


GWG_YEAR_END_FAILED = 'Die Einstellung konnte nicht gespeichert werden.'


def handle_set_gwg_year_end(db: Database, post_data: dict):
    """Die Jahresbuchung der geringwertigen Wirtschaftsgüter ein- oder ausschalten (``POST /assets/gwg-year-end``, Feld ``enabled``: genau ``1`` =
    ein; das Kästchen schickt sonst nichts). Eingeschaltet läuft sie gleich, damit die Seite danach den Stand zeigt (``sync_year_end_bookings``);
    ausgeschaltet bleiben vorhandene Jahresbuchungen stehen. Zurück geht es auf das Anlagenverzeichnis; scheitert das Speichern, steht der volle
    Fehler im Server-Log und die Antwort ist ein fester Satz. Scheitert nur der Lauf, ist die Einstellung gespeichert und die Antwort dieselbe wie
    sonst – die nächste schreibende Anfrage holt ihn nach."""
    from db.settings import SETTING_GWG_YEAR_END
    from db.year_end import GWG_YEAR_END_ON
    wanted = post_data.get('enabled', [''])[0] == '1'
    try:
        if wanted != db.gwg_year_end_enabled():
            db.set_setting(SETTING_GWG_YEAR_END, GWG_YEAR_END_ON if wanted else None)
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, GWG_YEAR_END_FAILED
    if wanted:
        sync_year_end_bookings(db)                  # gespeichert ist die Einstellung schon: Ein Fehler des Laufs ändert die Antwort nicht
    return 303, '/assets'


def sync_year_end_bookings(db: Database):
    """Die Jahresbuchungen der App auf den Stand des Bestands bringen (``Database.sync_gwg_year_end``) – nach jeder schreibenden Anfrage, gleich
    welche Buchung sie geändert hat (``server.app._dispatch_post``). Ohne die Einstellung liest der Lauf nur sie. Er ändert nie die Antwort der
    Anfrage: Sie ist schon gesendet, und ein Fehler steht mit vollem Text nur im Server-Log."""
    try:
        db.sync_gwg_year_end()
    except Exception:
        import traceback
        traceback.print_exc()


def handle_asset_sale(db: Database, post_data: dict):
    """Anlage verkaufen oder abgehen. Ohne gültige ID: 400, ebenso eine Maske, die einen älteren Stand zeigt als den gespeicherten (``ASSET_CHANGED``); ein ungültiges Datum oder
    ein ungültiger Erlös lehnt die Anlagenseite mit ihrer Meldung ab (``?err=``). In allen Fällen wird nichts geschrieben. Ein leerer Erlös ist keiner – außer bei einem Verkauf,
    dessen Erlös niemand kennt (``sell_asset``)."""
    asset_id   = _form_id(post_data.get('asset_id', [''])[0])
    if asset_id is None:
        return 400, INVALID_REQUEST
    sale_date  = post_data.get('sale_date', [''])[0].strip()
    proceeds   = post_data.get('sale_price', [''])[0].strip()
    sale_price = _finite_number(proceeds, 0.0)
    if parse_iso_date(sale_date) is None:
        # Das Datum steuert, bis wann AfA gebucht werden darf – nur ein ISO-Datum taugt dafür
        return 303, f'/assets/view?id={asset_id}&err=' + quote('Abgangsdatum fehlt oder ist ungültig (JJJJ-MM-TT).')
    if sale_price is None or sale_price < 0:
        return 303, _asset_error_location(asset_id, AMOUNT_ERROR)
    gone = _gone(db, asset=asset_id)
    if gone:
        return 303, _asset_error_location(asset_id, f'{gone} {NOTHING_SAVED}')

    try:
        db.sell_asset(asset_id, sale_date, sale_price if proceeds else None, loaded_state(post_data))
    except RecordChanged:
        return 400, ASSET_CHANGED
    except ValueError as exc:                     # eine Erweiterung bucht keinen eigenen Abgang, und vor dem Kauf (auch einer Erweiterung) gibt es keinen
        return 303, _asset_error_location(asset_id, str(exc))
    return 303, f'/assets/view?id={asset_id}'


@once_per_mask
def handle_add_asset_category(db: Database, post_data: dict):
    """Neue AfA-Kategorie anlegen. Eine ungültige ID lehnt die Anfrage mit 400 ab; eine ungültige Nutzungsdauer und ein Konto, das es nicht (mehr) gibt,
    lehnt die Seite der AfA-Kategorien mit ihrer Meldung ab (``?err=``). In allen Fällen wird nichts geschrieben."""
    name        = post_data.get('name', [''])[0].strip()
    years       = _form_int(post_data.get('useful_life_years', ['1'])[0], *_USEFUL_LIFE_RANGE, default=1)
    method      = post_data.get('depreciation_method', ['linear'])[0]
    ids         = _optional_form_ids(post_data.get('coa_id', [''])[0])
    notes       = post_data.get('notes', [''])[0].strip()
    if ids is None or method not in _CATEGORY_METHODS:
        return 400, INVALID_REQUEST
    (coa_id,) = ids
    gone = _gone(db, coa=coa_id)
    if years is None or gone:
        return 303, _category_error_location(USEFUL_LIFE_ERROR if years is None else f'{gone} {NOTHING_SAVED}')

    db.insert_asset_category(
        name=name,
        useful_life_years=years,
        depreciation_method=method,
        coa_id=coa_id,
        notes=notes,
    )
    return 303, '/asset_categories'


def _category_error_location(message):
    """Zurück auf die Seite der AfA-Kategorien, die ``message`` über ``?err=`` als Meldung zeigt; nichts ist gespeichert."""
    return f'/asset_categories?err={quote(message, safe="")}'


def handle_update_asset_category(db: Database, post_data: dict):
    """Bestehende AfA-Kategorie aktualisieren. Ohne gültige ID: 400; eine ungültige Nutzungsdauer und eine Kategorie oder ein Konto, die es nicht (mehr) gibt, lehnt
    die Seite der AfA-Kategorien mit ihrer Meldung ab (``?err=``). In allen Fällen wird nichts geschrieben."""
    cat_id  = _form_id(post_data.get('category_id', [''])[0])
    name    = post_data.get('name', [''])[0].strip()
    years   = _form_int(post_data.get('useful_life_years', ['1'])[0], *_USEFUL_LIFE_RANGE, default=1)
    method  = post_data.get('depreciation_method', ['linear'])[0]
    ids     = _optional_form_ids(post_data.get('coa_id', [''])[0])
    notes   = post_data.get('notes', [''])[0].strip()
    if cat_id is None or ids is None or method not in _CATEGORY_METHODS:
        return 400, INVALID_REQUEST
    (coa_id,) = ids
    gone = _gone(db, category=cat_id, coa=coa_id)
    if years is None or gone:
        return 303, _category_error_location(USEFUL_LIFE_ERROR if years is None else f'{gone} {NOTHING_SAVED}')

    db.update_asset_category(
        category_id=cat_id,
        name=name,
        useful_life_years=years,
        depreciation_method=method,
        coa_id=coa_id,
        notes=notes,
    )
    return 303, '/asset_categories'


# ─── (end of Asset-Handler) ───────────────────────────────────────────────────

def handle_invoice_document_download(invoice_id: int, kind: str = 'pdf', doc_type: str = 'invoice'):
    """Abgelegtes Rechnungsdokument (PDF oder XRechnung) zum Download laden.

    Es wird ausschließlich die *gespeicherte* Datei ausgeliefert – nie neu
    erzeugt (todo #3): ab „versendet“ muss der Kunde genau das Dokument
    bekommen, das im Haus liegt. Gilt auch für Angebote (``kind='pdf'``).

    Args:
        invoice_id: ID der Rechnung bzw. des Angebots.
        kind: ``'pdf'`` oder ``'xml'``.
        doc_type: Belegtyp der Route (``'invoice'`` oder ``'quote'``); die ID eines Belegs
            der anderen Art liefert nichts aus.

    Returns:
        tuple: ``(bytes, dateiname, fehlertext)``; bei Erfolg ist der
        Fehlertext ``None``.
    """
    from export.invoice_files import stored_invoice_document

    db = Database()
    try:
        if db.get_document(invoice_id, doc_type) is None:
            return None, None, ('Angebot nicht gefunden.' if doc_type == 'quote'
                                else 'Rechnung nicht gefunden.')
        return stored_invoice_document(db, invoice_id, kind)
    except Exception as e:
        import traceback
        print(f"Error reading {kind} for invoice {invoice_id}: {e}")
        traceback.print_exc()
        return None, None, 'Dokument konnte nicht gelesen werden.'


def handle_invoice_version_download(invoice_id: int, filename, year=None):
    """Eine abgelegte Fassung (PDF/XML aus ``Fassungen/<ID>``) zum Download laden – rein lesend.

    ``filename`` ist der Dateiname aus der Anfrage; er muss eine Datei im Fassungen-Ordner genau dieser
    Rechnung sein (``export.invoice_files.version_file_path``), die ID eines Angebots oder einer anderen
    Rechnung liefert nichts. ``year`` (der Jahresordner) trennt gleiche Namen in zwei Jahresordnern: Ist er
    angegeben, muss die Datei in genau diesem Ordner liegen, sonst gilt der erste Treffer.

    Returns:
        tuple: ``(bytes, dateiname, fehlertext)``; bei Erfolg ist der Fehlertext ``None``.
    """
    from export.invoice_files import version_file_path

    db = Database()
    try:
        if db.get_document(invoice_id, 'invoice') is None:
            return None, None, 'Rechnung nicht gefunden.'
        path = version_file_path(invoice_id, filename, year)
        if not path:
            return None, None, 'Diese Fassung gibt es nicht.'
        with open(path, 'rb') as f:
            return f.read(), os.path.basename(path), None
    except Exception as e:
        import traceback
        print(f"Error reading version {filename!r} of invoice {invoice_id}: {e}")
        traceback.print_exc()
        return None, None, 'Dokument konnte nicht gelesen werden.'


def handle_invoice_pdf_generate(invoice_id: int):
    """PDF (und bei E-Rechnungsdaten das XML) einer Rechnung neu erzeugen.

    Returns:
        dict: Ergebnis von :func:`export.invoice_files.generate_invoice_documents`.
    """
    from export.invoice_files import generate_invoice_documents

    db = Database()
    try:
        return generate_invoice_documents(db, invoice_id)
    except Exception as e:
        import traceback
        print(f"Error generating documents for invoice {invoice_id}: {e}")
        traceback.print_exc()
        return {'pdf_path': None, 'pdf_filename': None, 'xml_path': None,
                'xml_filename': None, 'error': 'Fehler beim Erstellen der PDF'}


# ── Angebote (Quotes) ─────────────────────────────────────────────────────────

_QUOTE_STATUSES = {'draft', 'sent', 'accepted', 'rejected', 'converted'}


def handle_quote_save(post_body: bytes):
    """Angebot speichern/aktualisieren. Returns JSON (success, quote_id; quote_number, wenn eine andere Nummer vergeben wurde als die geschickte).

    Kopf und Positionen werden in EINER Transaktion geschrieben: scheitert ein Schritt (auch
    eine unvollständige Position), bleibt nichts halb gespeichert zurück – auch keine verbrauchte
    Angebotsnummer (``allocate_document_number``). Eine Aktualisierung trifft nur ein Angebot – die ID
    einer Rechnung wird abgewiesen und nichts verändert – und fasst nie einen Zähler an. ``quoteId`` liest sie streng wie die Rechnung ihre ID (``_document_id``) und antwortet mit der ID als Zahl,
    ``quoteDate`` ist ein Kalendertag (``_check_day``), ``validUntil`` leer oder ein Kalendertag (``_check_optional_day``), ``deliveryDate`` (geplantes Leistungsdatum) leer – dann NULL – oder ein Kalendertag
    (``_check_day``), ``serviceDateEnd`` leer oder ein Ende nach dem Beginn (``normalize_service_end``: ein Ende am Beginn wird NULL, ein Ende ohne Beginn lehnt ab). Position, Menge und Steuersätze stehen als
    Zahlen da, die Kontakte als IDs (``_store_as_numbers``, ``_contact_id``, wie bei der Rechnung); eine ID und ein Datum, die sich nicht lesen lassen, eine Position, die sich nicht lesen
    lässt, und eine Menge oder ein Satz, die sich nicht als die Zahl speichern lassen, mit der gerechnet wurde, lehnen ab, bevor etwas geschrieben ist."""
    data = _json_request(post_body)         # kein gültiges Objekt: InvalidRequest → 400 (app.py)
    return _document_once(data, 'quoteId', _save_quote, QUOTE_MASK_USED)


def _save_quote(data):
    """Das Angebot aus dem Formular speichern: ``(ID, Antwort)``."""
    from export.invoice_files import document_state, drop_outdated_documents

    quote_id = _document_id(data, 'quoteId', QUOTE_ID_INVALID)
    is_update = quote_id is not None

    quote_number = _trimmed(data.get('quoteNumber'))
    quote_date = data.get('quoteDate')
    customer_id = data.get('customerId')
    own_company_id = data.get('ownCompanyId')
    valid_until = data.get('validUntil')
    delivery_date = data.get('deliveryDate')
    service_end = data.get('serviceDateEnd')
    intro_text = _sanitize_richtext(data.get('introText'))
    closing_text = _sanitize_richtext(data.get('closingText'))
    tax_rate = data.get('taxRate')
    show_tax = data.get('showTax', True)   # False = Kleinunternehmer (§19), keine USt
    status = data.get('status', 'draft')
    if status not in _QUOTE_STATUSES or (status == 'converted' and not is_update):      # „Umgewandelt“ ist ein Angebot erst durch eine Rechnung
        status = 'draft'
    items = data.get('items', [])

    if not quote_number or quote_date in (None, '') or not customer_id or not own_company_id:
        raise _SaveRefused('Pflichtfelder fehlen')
    if not items:
        raise _SaveRefused('Mindestens eine Position erforderlich')
    _check_day(quote_date, QUOTE_DATE_INVALID)
    _check_optional_day(valid_until, VALID_UNTIL_INVALID)
    # Das geplante Leistungsdatum und das Ende des Leistungszeitraums sind freiwillig: leer ist NULL, sonst ein Kalendertag und ein Ende nach dem Beginn
    # (wie bei der Rechnung, ``normalize_service_end``: ein Ende am Beginn wird NULL, ein Ende ohne Beginn lehnt ab)
    if _blank(delivery_date):
        delivery_date = None
    else:
        _check_day(delivery_date, DELIVERY_DATE_INVALID)
    try:
        service_end = normalize_service_end(delivery_date, service_end)
    except ValueError as invalid:
        raise _SaveRefused(str(invalid), 400) from None

    # Summen serverseitig exakt (bei §19 ohne Steuer: Brutto = Netto); die Sätze – und die Momentaufnahmen eines Steuersatzes aus den Stammdaten – prüft
    # ``_tax_fields``, wie bei der Rechnung (es liest die Stammdaten nur, wenn eine ``taxRateId`` da ist)
    db = Database()
    stored_tax_rate, mixed, item_rates, snapshots = _tax_fields(db, data, items)
    net_amount, tax_amount, gross_amount, line_nets = recompute_invoice_totals(
        [{**item, 'taxRate': rate} for item, rate in zip(items, item_rates)],
        Decimal(0),                           # jede Position trägt ihren Satz aus ``_tax_fields``: Die Vorgabe wird nie gebraucht
        snapshots)

    customer_id = _contact_id(data, 'customerId')              # streng, wie bei der Rechnung: ``true`` ist nicht der Kontakt 1
    customer = db.get_contact_by_id(customer_id) if customer_id else None
    if not customer:
        raise _SaveRefused('Kunde nicht gefunden')
    own_company_id = _contact_id(data, 'ownCompanyId')
    own_company = db.get_contact_by_id(own_company_id) if own_company_id else None
    if not own_company:
        raise _SaveRefused('Eigene Firma nicht gefunden')

    doc = {
        'invoice_number': quote_number,
        'invoice_date': quote_date,
        'own_company_id': own_company_id,
        **seller_snapshot(own_company),
        'customer_id': customer_id,
        **buyer_snapshot(customer),
        'buyer_vat_id': document_tax_id(customer),
        'currency': 'EUR',
        'tax_category': 'S',
        'tax_rate': stored_tax_rate,         # Sentinel -1 in TaxRate kennzeichnet "kein USt-Ausweis" (vs. echte 0%)
        'mixed_tax_rates': mixed,
        'sum_net': net_amount,
        'tax_amount': tax_amount,
        'sum_gross': gross_amount,
        'amount_due': gross_amount,
        'status': status,
        'document_type': 'quote',
        'valid_until': valid_until,
        'delivery_date': delivery_date,
        'service_date_end': service_end,
        'intro_text': intro_text,
        'closing_text': closing_text,
    }
    item_rows = [{
        'position': item.get('position'),
        'article_id': None,
        'description': item.get('description'),
        'quantity': item.get('quantity'),
        'unit': item.get('unit', 'C62'),
        'price_per_unit': item.get('unitPrice'),
        'total_net': line_nets[idx],
        'tax_category': 'S',
        'tax_rate': item_rates[idx],
        **(snapshots[idx] or {}),     # die Momentaufnahme eines Steuersatzes aus den Stammdaten (überschreibt ``tax_category``); ohne sie nichts
    } for idx, item in enumerate(items)]
    _store_as_numbers(doc, item_rows)          # Position, Menge und Sätze als Zahlen, wie bei der Rechnung – was sich nicht lesen oder als dieselbe Zahl speichern lässt, lehnt ab, bevor etwas geschrieben ist

    before = document_state(db, quote_id) if is_update else None
    try:
        with db.transaction() as tx:
            _refuse_gone_revenue_accounts(db, tx, snapshots)      # als Erstes, wie bei der Rechnung
            if is_update:
                _refuse_older_mask(db, tx, quote_id, data, QUOTE_CHANGED)
                _save_quote_update(tx, quote_id, doc)
            else:
                # Die Nummer wird beim ersten Speichern vergeben, wie bei der Rechnung: Ist die Nummer des Formulars noch der
                # Vorschlag, den es beim Öffnen bekam (``numberSuggestion``), zählt sie nicht als eigene – ein zweites Fenster
                # kann ihn inzwischen verbraucht haben, vergeben wird frisch; die Maske lädt das Angebot danach neu und zeigt die Nummer, die gilt.
                requested = str(doc['invoice_number']).strip()
                if requested == data.get('numberSuggestion'):
                    requested = None
                doc['invoice_number'] = db.allocate_document_number(tx.conn, 'quote', quote_date, requested)
                quote_id = db.insert_invoice(doc, tx=tx)

            for row in item_rows:
                db.insert_invoice_item({**row, 'invoice_id': quote_id}, tx=tx)
            state = _state_for_mask(db, tx, quote_id, data)
    except (DocumentNotFound, QuoteStatusLocked, NumberRangeError) as e:
        raise _SaveRefused(str(e)) from None

    warning = drop_outdated_documents(db, before) if before else None
    result = {'success': True, 'quote_id': quote_id, **state}
    if warning:
        result['warning'] = warning
    if not is_update and doc['invoice_number'] != str(quote_number):
        result['quote_number'] = doc['invoice_number']          # der Vorschlag der Maske war inzwischen verbraucht: die Nummer, die gilt
    return quote_id, result


def _save_quote_update(tx, quote_id, doc):
    """Kopf eines bestehenden Angebots überschreiben und seine Positionen entfernen – die neuen
    schreibt der Aufrufer in derselben Transaktion. Trifft die ID kein Angebot (es gibt sie nicht
    oder es ist eine Rechnung), wird :class:`DocumentNotFound` ausgelöst und zurückgerollt.

    Der Status bleibt, wie er gespeichert ist: Ihn ändern nur „Status setzen“ und die Umwandlung – die Maske schickt den Stand mit, mit dem sie geladen wurde,
    und ein altes Fenster machte aus einem versendeten Angebot sonst wieder einen Entwurf."""
    cursor = tx.conn.cursor()
    cursor.execute('DELETE FROM InvoiceItems WHERE InvoiceId = ?', (quote_id,))
    refs = {'OwnCompanyId': doc['own_company_id'], 'CustomerId': doc['customer_id']}
    with fk_explained(tx.conn, 'Invoices', refs):
        cursor.execute('''
            UPDATE Invoices SET
                InvoiceNumber=?, InvoiceDate=?, OwnCompanyId=?,
                SellerName=?, SellerCompany=?, SellerStreet=?, SellerPostalCode=?, SellerCity=?, SellerCountry=?,
                SellerVATID=?, SellerEmail=?, SellerPhone=?, SellerWebsite=?,
                CustomerId=?, BuyerName=?, BuyerCompany=?, BuyerStreet=?, BuyerPostalCode=?, BuyerCity=?, BuyerCountry=?, BuyerVATID=?,
                Currency=?, TaxCategory=?, TaxRate=?, SumNet=?, TaxAmount=?, SumGross=?, AmountDue=?,
                ValidUntil=?, DeliveryDate=?, ServiceDateEnd=?, IntroText=?, ClosingText=?, MixedTaxRates=?
            WHERE ID=? AND DocumentType='quote' AND ''' + QUOTE_STAYS_CONVERTED_SQL + '''
        ''', (
            doc['invoice_number'], doc['invoice_date'], doc['own_company_id'],
            doc['seller_name'], doc['seller_company'], doc['seller_street'], doc['seller_postal_code'], doc['seller_city'], doc['seller_country'],
            doc['seller_vat_id'], doc['seller_email'], doc['seller_phone'], doc.get('seller_website'),
            doc['customer_id'], doc['buyer_name'], doc['buyer_company'], doc['buyer_street'], doc['buyer_postal_code'], doc['buyer_city'], doc['buyer_country'], doc['buyer_vat_id'],
            doc['currency'], doc['tax_category'], doc['tax_rate'],
            to_minor(doc['sum_net'] or 0), to_minor(doc['tax_amount'] or 0),
            to_minor(doc['sum_gross'] or 0), to_minor(doc['amount_due'] or 0),
            doc['valid_until'], doc['delivery_date'], doc['service_date_end'], doc['intro_text'], doc['closing_text'], doc['mixed_tax_rates'],
            quote_id, doc['status'],
        ))
    if cursor.rowcount == 0:
        # Es gibt das Angebot, aber die Maske kennt es noch nicht als „umgewandelt“, obwohl eine Rechnung daraus besteht
        if tx.conn.execute("SELECT 1 FROM Invoices WHERE ID = ? AND DocumentType = 'quote'",
                           (quote_id,)).fetchone():
            raise QuoteStatusLocked(QUOTE_STAYS_CONVERTED_MESSAGE)
        raise DocumentNotFound('Angebot nicht gefunden.')


def handle_update_quote_status(post_body: bytes):
    """Angebots-Status setzen. Returns (status_code, json_body). Nur für Angebote: die ID
    einer Rechnung ändert nichts (404)."""
    data = _json_request(post_body)
    quote_id = _json_id(data, 'quote_id')
    new_status = data.get('status')
    if not isinstance(new_status, str):
        raise InvalidRequest('status fehlt')
    if not quote_id or new_status not in _QUOTE_STATUSES:
        return 400, '{"success": false, "error": "Ungültiger Status"}'
    db = Database()
    quote = db.get_document(quote_id, 'quote')
    if not quote:
        return 404, '{"success": false, "error": "Angebot nicht gefunden"}'
    try:
        db.set_quote_status(quote_id, new_status)
    except DocumentNotFound:
        return 404, '{"success": false, "error": "Angebot nicht gefunden"}'
    except QuoteStatusLocked as refusal:
        return 409, json.dumps({'success': False, 'error': str(refusal)})
    return 200, f'{{"success": true, "quote_id": {quote_id}}}'


def handle_convert_quote_to_invoice(post_data):
    """Angebot in Rechnung umwandeln. Returns (303, redirect_path).

    Ein Angebot wird nur einmal umgewandelt; versucht es jemand ein zweites Mal (oder ist es
    abgelehnt), geht die Weiterleitung mit dem Grund als ``err`` zurück auf das Angebot."""
    raw = post_data.get('quote_id', [None])
    quote_id = raw[0] if isinstance(raw, list) else raw
    if not quote_id:
        return 303, "/quote"
    db = Database()
    try:
        new_invoice_id = db.convert_quote_to_invoice(int(quote_id))
        if new_invoice_id:
            return 303, f"/invoice?id={new_invoice_id}"
        return 303, f"/quote?id={quote_id}"
    except (QuoteNotConvertible, NumberRangeError) as refusal:
        return 303, f"/quote?id={int(quote_id)}&err={quote(str(refusal), safe='')}"
    except Exception as e:
        print(f"Error converting quote {quote_id}: {e}")
        return 303, f"/quote?id={quote_id}"


def handle_delete_invoice(db: Database, invoice_id):
    """Entwurf löschen (``POST /invoice/delete``). Returns (status_code, Weiterleitung bzw. Text).

    Gelöscht wird nur ein Entwurf ohne Zahlung und Forderung (``Database.delete_draft_invoice``);
    sonst geht die Weiterleitung mit dem Grund als ``err`` zurück auf die Rechnung. Die abgelegten
    Dokumente des Entwurfs räumt erst der erfolgreiche Löschvorgang weg – nur im Dokumentordner und
    nur, wenn kein anderer Beleg auf sie verweist. Die ID eines Angebots ergibt 404."""
    from export.invoice_files import remove_document_file, stored_invoice_path

    invoice = db.get_document(invoice_id, 'invoice')
    if invoice is None:
        return 404, 'Rechnung nicht gefunden.'
    paths = [stored_invoice_path(db, invoice_id, kind, invoice)[0] for kind in ('pdf', 'xml')]
    try:
        db.delete_draft_invoice(invoice_id)
    except DocumentNotFound:
        return 404, 'Rechnung nicht gefunden.'
    except InvoiceNotDeletable as refusal:
        return 303, f"/invoice?id={invoice_id}&err={quote(str(refusal), safe='')}"
    for path in paths:
        if path:
            remove_document_file(path, db, invoice_id)
    return 303, "/invoice"


def handle_quote_pdf_generate(quote_id: int, missing=None):
    """PDF für ein bestehendes Angebot erzeugen und ablegen (nur per POST aufgerufen). ``missing`` (Menge) nimmt die Zeichen auf, die sich nicht drucken lassen.

    Returns:
        tuple: ``(pdf_bytes, pdf_path)`` oder ``(None, None)``. Heruntergeladen wird
        anschließend die abgelegte Datei (``handle_invoice_document_download``).
    """
    from export.pdf_quote import generate_quote_pdf
    db = Database()
    try:
        return generate_quote_pdf(db, quote_id, missing)
    except Exception as e:
        import traceback
        print(f"Error generating quote PDF {quote_id}: {e}")
        traceback.print_exc()
        return None, None


# ── Arbeitszeiten (WorkTimes) ─────────────────────────────────────────────────

from . import pages_mobile
from .pages_worktime import (CUSTOMER_ALL, DAY_MINUTES, KIND_LABELS, LOCATION_MAX_LENGTH, NOTE_MAX_LENGTH, PAUSE_TEXT_MAX_LENGTH,
                             clock_minutes, customer_filter, customer_query, entry_matches_customer)


def _period_args(date_from, date_to):
    """``&from=…&to=…`` für eine Adresse, prozentkodiert. Der Zeitraum kommt aus dem Formular
    und muss ein gültiges ISO-Datumspaar sein; sonst fehlt er in der Adresse und die Zielseite
    nimmt Cookie oder Standard (statt dass beliebiger Text in der ``Location`` landet)."""
    period = valid_period(date_from, date_to)
    if period is None:
        return ''
    return f"&from={quote(period[0], safe='')}&to={quote(period[1], safe='')}"


def _saved_args(day, date_from, date_to, listed=True):
    """``&saved=<Tag>`` für die Adresse nach dem Speichern, wenn der Eintrag dort nicht in der Liste steht: sein Tag liegt nicht im Zeitraum, oder ein Filter der Seite
    lässt ihn weg (``listed`` falsch). Die Seite sagt es dann (``pages_worktime.saved_note``). Sonst nichts."""
    period = valid_period(date_from, date_to)
    if listed and period is not None and period[0] <= day <= period[1]:
        return ''
    return f"&saved={quote(day, safe='')}"


def _wt_redirect(person_id, date_from, date_to, customer=CUSTOMER_ALL):
    """Redirect-Ziel zurück zur Arbeitszeiten-Seite (Person, Zeitraum und Kundenfilter erhalten). ``customer`` ist der
    gelesene Filter (``customer_filter``; ``''`` = keiner, dann fehlt er in der Adresse)."""
    return (f"/worktime?person={quote(str(person_id), safe='')}{_period_args(date_from, date_to)}"
            f"{customer_query(customer)}")


def _wt_resolve_city(db: Database, mode, customer_id, free_text, stored=None):
    """Arbeitsort-Stadt serverseitig aus dem Modus ableiten (robust, nicht nur JS). ``stored``: der Eintrag, der geändert wird. Er behält seinen Ort, solange
    Auswahl und Kunde dieselben sind – er sagt, wo gearbeitet wurde, auch wenn der Kunde oder die eigene Firma inzwischen umgezogen ist. Trägt er keinen, gilt
    der Ort von heute. Dieselbe Regel zeigt die Seite schon vor dem Speichern (``wtSetLocCity``)."""
    if (stored is not None and stored[9] and mode in ('own', 'customer') and (stored[8] or 'customer') == mode
            and (mode == 'own' or stored[4] == customer_id)):
        return stored[9]
    if mode == 'own':
        own = db.get_own_contact()
        return (own[7] if own else '') or ''
    if mode == 'customer':
        if customer_id:
            c = db.get_contact_by_id(customer_id)
            return (c[7] if c else '') or ''
        return ''
    # 'other'
    return (free_text or '').strip()


import re as _re
_WT_PAUSE_RE = _re.compile(r'([0-9]{1,2})(?:[:.]([0-9]{2}))?\s*(?:-|–|bis)\s*([0-9]{1,2})(?:[:.]([0-9]{2}))?')


def _wt_pause_minutes_from_text(text):
    """Summe aller Zeitbereiche im Pausentext (z.B. '12:00-12:30, 15-15.10') in Minuten. Dieselbe Regel rechnet die Seite (``wtPauseMinutesFromText``)."""
    total = 0
    for m in _WT_PAUSE_RE.finditer(text or ''):
        s = int(m.group(1)) * 60 + (int(m.group(2)) if m.group(2) else 0)
        e = int(m.group(3)) * 60 + (int(m.group(4)) if m.group(4) else 0)
        if e > s:
            total += e - s
    return total


def _wt_parse(db: Database, post_data, stored=None):
    """Gemeinsames Parsen der Arbeitszeit-Felder. Liefert ein dict für insert/update. ``stored`` ist beim Ändern der Eintrag, wie er gespeichert ist: Er behält
    seinen Arbeitsort (``_wt_resolve_city``) und eine Pause, an der niemand etwas geändert hat – auch wenn ihre Minuten nicht zum Text passen."""
    g = lambda k, d='': post_data.get(k, [d])[0]
    # nur ASCII-Ziffern: ``isdigit`` nähme auch „²“ an, und ``int`` scheiterte daran
    customer_raw = g('customer_id', '').strip()
    customer_id = int(customer_raw) if _re.fullmatch(r'[0-9]{1,18}', customer_raw) else None
    mode = g('location_mode', 'customer')
    # leer: 0; alles andere, was keine Ganzzahl von 0 bis 1440 aus ASCII-Ziffern ist, ist ``None`` – ``_wt_refusal`` lehnt es ab
    pause = _form_int(g('pause_minutes', '0'), 0, _WT_PAUSE_MAX, default=0)
    # Pausentext hat Vorrang: Minuten daraus ableiten, falls auswertbar. Ein zu langer Text wird nie gelesen (``_wt_refusal`` lehnt ihn ab)
    pause_text = g('pause_text', '').strip()
    unchanged = stored is not None and (stored[7] or 0, (stored[11] or '').strip()) == (pause, pause_text)
    derived = _wt_pause_minutes_from_text(pause_text) if len(pause_text) <= PAUSE_TEXT_MAX_LENGTH else 0
    if derived > 0 and not unchanged:
        pause = derived
    return {
        'date': g('date', ''),
        'kind': g('kind', 'work'),
        'customer_id': customer_id,
        'start_time': g('start_time', ''),
        'end_time': g('end_time', ''),
        'pause_minutes': pause,
        'location_mode': mode,
        'location_city': _wt_resolve_city(db, mode, customer_id, g('location_city', ''), stored),
        # ohne Leerraum am Rand – so wird sie gemessen (``NOTE_MAX_LENGTH``) und gespeichert
        'note': g('note', '').strip(),
        'pause_text': pause_text,
    }


# Arten ohne Überschneidungssperre (ganztägig, keine Zeiten)
_WT_NO_LOCK_KINDS = {'vacation', 'holiday'}


def _wt_span(start, end):
    """(Beginn, Ende) in Minuten ab Mitternacht des Eintragsdatums, oder None ohne gültige Zeiten.
    Ein Ende vor dem Beginn liegt am Folgetag (wie in ``compute_minutes``)."""
    start_min, end_min = clock_minutes(start), clock_minutes(end)
    if start_min is None or end_min is None:
        return None
    return start_min, (end_min + DAY_MINUTES if end_min < start_min else end_min)


def _wt_overlaps(fields, others):
    """True, wenn der Eintrag zeitlich mit einem der ``others`` kollidiert – den übrigen Einträgen derselben Person am selben
    Tag (Zeilen von ``WorkTimes``, ohne den Eintrag, der geändert wird). Rein: liest nichts; ``Database.save_worktime`` ruft es
    in der Transaktion des Schreibens. Urlaub/Feiertag lösen keine Sperre aus und
    kollidieren auch nicht mit anderen Einträgen. Verglichen wird auf der Zeitachse des
    Eintragsdatums; Einträge der Nachbartage, in die ein Eintrag über Mitternacht hineinreicht,
    prüft das nicht.
    """
    if fields['kind'] in _WT_NO_LOCK_KINDS:
        return False
    new = _wt_span(fields['start_time'], fields['end_time'])
    if new is None:
        return False  # ohne Zeiten keine Überschneidung prüfbar
    for e in others:
        if (e[3] or 'work') in _WT_NO_LOCK_KINDS:
            continue
        other = _wt_span(e[5], e[6])
        if other is None:
            continue
        if new[0] < other[1] and other[0] < new[1]:        # echte Zeitüberschneidung
            return True
    return False


_WT_TIME_ERROR = 'Bitte die Uhrzeit als HH:MM angeben.'


def _wt_times_valid(fields):
    """Start- und Endzeit sind leer oder eine gültige Uhrzeit (``clock_minutes``)."""
    return all(not fields[key] or clock_minutes(fields[key]) is not None
               for key in ('start_time', 'end_time'))


_WT_NOTE_ERROR = f'Die Notiz ist zu lang (höchstens {NOTE_MAX_LENGTH} Zeichen).'
_WT_PAUSE_TEXT_ERROR = f'Der Pausentext ist zu lang (höchstens {PAUSE_TEXT_MAX_LENGTH} Zeichen).'
_WT_LOCATION_TEXT_ERROR = f'Der Arbeitsort ist zu lang (höchstens {LOCATION_MAX_LENGTH} Zeichen).'
_WT_PAUSE_TEXT_FORM_ERROR = 'Den Pausentext bitte ohne Zeilenumbrüche und Steuerzeichen angeben.'
_WT_LOCATION_FORM_ERROR = 'Den Arbeitsort bitte ohne Zeilenumbrüche und Steuerzeichen angeben.'
_WT_DATE_ERROR = 'Bitte ein gültiges Datum angeben.'
_WT_PAUSE_MAX = 24 * 60                       # Minuten: mehr Pause als ein Tag hat, gibt es nicht
_WT_PAUSE_ERROR = f'Bitte die Pause in Minuten angeben (0 bis {_WT_PAUSE_MAX}).'
_WT_LOCATION_MODES = ('own', 'customer', 'other')   # die drei Arbeitsorte des Formulars
_WT_LOCATION_ERROR = 'Bitte einen gültigen Arbeitsort wählen.'
_WT_SAVE_FAILED = 'Der Eintrag konnte nicht gespeichert werden – es wurde nichts geändert.'
_WT_MISSING = 'Der Eintrag existiert nicht mehr – es wurde nichts geändert.'
_WT_KIND_ERROR = 'Bitte eine gültige Art wählen.'


def _wt_kind_valid(fields):
    """Die Art ist eine der Arten des Formulars (``KIND_LABELS``). Eine andere käme nur aus einer selbst gebauten Anfrage –
    und gälte in jeder Auswertung als „keine Arbeit“."""
    return fields['kind'] in KIND_LABELS


def _wt_note_valid(fields):
    """Die Notiz ist – ohne Leerraum am Rand – höchstens ``NOTE_MAX_LENGTH`` Zeichen lang (``len`` des Textes: ein Umlaut oder
    Emoji zählt eins). Die EINE Stelle für Anlegen und Ändern; eine längere Notiz wird abgelehnt, nie still gekürzt. Eine längere
    Notiz, die schon in der Datenbank steht, bleibt, bis der Eintrag geändert wird – dann greift diese Prüfung."""
    return len(fields['note'].strip()) <= NOTE_MAX_LENGTH


def _wt_plain(text):
    """Der Text trägt kein Steuerzeichen (Unicode-Kategorie ``Cc``, auch Zeilenumbruch und Tabulator) und keinen Zeilen- oder Absatztrenner
    (U+2028, U+2029). Formatzeichen (Kategorie ``Cf``, etwa U+200D in einem Emoji oder das weiche Trennzeichen U+00AD) sind erlaubt."""
    return not any(unicodedata.category(char) == 'Cc' or char in '\u2028\u2029' for char in text)


def _wt_texts_refusal(fields):
    """Der Satz, mit dem der Pausentext oder der Arbeitsort abgelehnt wird, oder ``None``: Der Pausentext ist – ohne Leerraum am Rand –
    höchstens ``PAUSE_TEXT_MAX_LENGTH`` Zeichen lang, der Arbeitsort ebenso höchstens ``LOCATION_MAX_LENGTH``, beide ohne Zeilenumbruch und
    Steuerzeichen. Der Arbeitsort wird nur gemessen, wenn er frei eingegeben ist (``other``); bei ``own`` und ``customer`` stammt er aus dem
    Kontakt. Eine zu lange Angabe wird abgelehnt, nie still gekürzt. Was schon in der Datenbank steht, bleibt, bis der Eintrag geändert wird."""
    pause_text = fields['pause_text'].strip()
    if len(pause_text) > PAUSE_TEXT_MAX_LENGTH:
        return _WT_PAUSE_TEXT_ERROR
    if not _wt_plain(pause_text):
        return _WT_PAUSE_TEXT_FORM_ERROR
    if fields['location_mode'] not in _WT_LOCATION_MODES:
        return _WT_LOCATION_ERROR
    if fields['location_mode'] == 'other':
        city = fields['location_city'].strip()
        if len(city) > LOCATION_MAX_LENGTH:
            return _WT_LOCATION_TEXT_ERROR
        if not _wt_plain(city):
            return _WT_LOCATION_FORM_ERROR
    return None


def _wt_refusal(fields):
    """Der Satz, mit dem ein Eintrag abgelehnt wird, oder ``None`` – in fester Reihenfolge: Datum, Uhrzeit, Art, Pause, Pausentext,
    Arbeitsort, Notiz. Die EINE Stelle für Anlegen und Ändern (die Überschneidung prüft ``_wt_store`` danach, sie braucht die
    Datenbank). Ein leeres Datum ist ein ungültiges: Auch dann gibt es eine Meldung, nie ein stilles Weiter."""
    if parse_iso_date(fields['date']) is None:
        return _WT_DATE_ERROR
    if not _wt_times_valid(fields):
        return _WT_TIME_ERROR
    if not _wt_kind_valid(fields):
        return _WT_KIND_ERROR
    if fields['pause_minutes'] is None or not 0 <= fields['pause_minutes'] <= _WT_PAUSE_MAX:
        return _WT_PAUSE_ERROR
    texts = _wt_texts_refusal(fields)
    if texts:
        return texts
    if not _wt_note_valid(fields):
        return _WT_NOTE_ERROR
    return None


def _wt_error_redirect(person_id, date_from, date_to, text, customer=CUSTOMER_ALL):
    """Zurück zur Seite, die ``text`` über ``?error=`` als Meldung zeigt; nichts ist gespeichert."""
    return 303, (f"/worktime?person={quote(str(person_id), safe='')}"
                 f"{_period_args(date_from, date_to)}{customer_query(customer)}&error={quote(text)}")


def _wt_saved_redirect(person_id, date_from, date_to, customer, fields):
    """Zurück zur Seite nach dem Speichern. Steht der Eintrag dort nicht in der Liste (anderer Zeitraum oder anderer Kunde), trägt die Adresse seinen Tag, und
    die Seite sagt es (``_saved_args``)."""
    listed = entry_matches_customer((None, person_id, fields['date'], fields['kind'], fields['customer_id']), customer)
    return 303, _wt_redirect(person_id, date_from, date_to, customer) + _saved_args(fields['date'], date_from, date_to, listed)


def _wt_id(text):
    """Person bzw. Eintrag aus dem Arbeitszeit-Formular: 0 für ein leeres Feld oder ``0`` (nichts gewählt: der Handler speichert nichts und
    sagt es), sonst die ID (``_form_id``) – ``None``, wenn das Feld keine gültige ID nennt."""
    text = (text or '').strip()
    return 0 if text in ('', '0') else _form_id(text)


def _wt_overlap_text(date):
    return f"Überschneidung am {date}: in diesem Zeitraum existiert bereits ein Eintrag."


def _wt_store(db: Database, fields, person_id=None, worktime_id=None):
    """Einen geprüften Eintrag anlegen (``person_id``) oder ändern (``worktime_id``): der Satz der Ablehnung – oder ``None``, wenn
    gespeichert ist. Die EINE Stelle, die Arbeitszeit schreibt: erst ``_wt_refusal``, dann Überschneidungsprüfung und Schreiben in
    EINER Transaktion (``Database.save_worktime``). ``fields`` kommt fertig aus ``_wt_parse`` – der Ort ist dort schon aufgelöst,
    in der Transaktion wird nichts nachgeschlagen. Ein Fehlschlag des Schreibens ist eine Meldung, nie ein stilles Weiter."""
    refusal = _wt_refusal(fields)
    if refusal:
        return refusal
    outcome, _saved_id = db.save_worktime(fields, lambda others: _wt_overlaps(fields, others),
                                          person_id=person_id, worktime_id=worktime_id)
    if outcome == 'saved':
        return None
    if outcome == 'overlap':
        return _wt_overlap_text(fields['date'])
    return _WT_MISSING if outcome == 'missing' else _WT_SAVE_FAILED


@once_per_mask
def handle_add_worktime(db: Database, post_data):
    """Neuen Arbeitszeit-Eintrag anlegen (mit Überschneidungssperre, ``_wt_store``)."""
    g = lambda k, d='': post_data.get(k, [d])[0]
    person_id = _wt_id(g('person_id', '0'))
    if person_id is None:
        return 400, INVALID_REQUEST
    date_from = g('from', '')
    date_to = g('to', '')
    customer = customer_filter(g('customer', '')) or CUSTOMER_ALL      # Kundenfilter der Seite; ungültig = keiner
    fields = _wt_parse(db, post_data)
    # ohne Person (frische Installation) gibt es niemanden, für den sich etwas anlegen ließe
    refusal = _wt_store(db, fields, person_id=person_id) if person_id else pages_mobile.WORKTIME_NO_PERSON
    if refusal:
        return _wt_error_redirect(person_id, date_from, date_to, refusal, customer)
    return _wt_saved_redirect(person_id, date_from, date_to, customer, fields)


def handle_update_worktime(db: Database, post_data):
    """Bestehenden Arbeitszeit-Eintrag aktualisieren (mit Überschneidungssperre, ``_wt_store``). Die Person aus dem Formular
    bestimmt nur das Ziel der Weiterleitung; geprüft wird gegen die Einträge der Person, der der Eintrag gehört."""
    g = lambda k, d='': post_data.get(k, [d])[0]
    person_id = _wt_id(g('person_id', '0'))
    worktime_id = _wt_id(g('id', '0'))
    if person_id is None or worktime_id is None:
        return 400, INVALID_REQUEST
    date_from = g('from', '')
    date_to = g('to', '')
    customer = customer_filter(g('customer', '')) or CUSTOMER_ALL      # Kundenfilter der Seite; ungültig = keiner
    fields = _wt_parse(db, post_data, db.get_worktime_by_id(worktime_id) if worktime_id else None)
    refusal = _wt_store(db, fields, worktime_id=worktime_id) if worktime_id else _WT_MISSING
    if refusal:
        return _wt_error_redirect(person_id, date_from, date_to, refusal, customer)
    return _wt_saved_redirect(person_id, date_from, date_to, customer, fields)


@once_per_mask
def handle_mobile_add_worktime(db: Database, post_data):
    """Arbeitszeit-Eintrag von der mobilen Seite anlegen (``POST /m/worktime/add``): dieselbe Prüfstelle wie am PC
    (``_wt_parse``, ``_wt_store``), nur das Ziel der Weiterleitung ist ein anderes – die feste Adresse ``/m/worktime`` mit der
    Person, dazu ``saved=1`` oder die Meldung als ``error=``. Nur anlegen; ändern und löschen bleiben am PC."""
    person_id = _wt_id(post_data.get('person_id', ['0'])[0])
    if person_id is None:
        return 400, INVALID_REQUEST
    if not person_id:
        return 303, f"{pages_mobile.WORKTIME}?error={quote(pages_mobile.WORKTIME_NO_PERSON)}"
    refusal = _wt_store(db, _wt_parse(db, post_data), person_id=person_id)
    target = f"{pages_mobile.WORKTIME}?person={quote(str(person_id), safe='')}"
    return 303, target + (f"&error={quote(refusal)}" if refusal else "&saved=1")


def handle_worktime_pdf(db: Database, person_id, date_from, date_to, with_notes=False, with_location=False,
                        customer=CUSTOMER_ALL, with_empty_days=True):
    """PDF-Stundenzettel für den Download erzeugen. Returns (pdf_bytes, filename) oder (None, None).

    ``customer`` ist der gelesene Kundenfilter (``customer_filter``, hier nie ungültig: ``app.py`` lehnt das vorher ab),
    ``with_empty_days`` listet im Monatszettel auch die Tage ohne Eintrag.

    Der Download ist ein GET: Er liefert den Stundenzettel aus, legt aber nichts auf der
    Platte ab (``store=False``)."""
    from export.pdf_worktime import generate_worktime_pdf
    try:
        pdf_bytes, pdf_path = generate_worktime_pdf(db, int(person_id), date_from, date_to,
                                                    with_notes=with_notes, store=False,
                                                    with_location=with_location, customer=customer,
                                                    with_empty_days=with_empty_days)
        if pdf_bytes is None:
            return None, None
        filename = os.path.basename(pdf_path) if pdf_path else f"Stundenzettel_{person_id}.pdf"
        return pdf_bytes, filename
    except Exception as e:
        import traceback
        print(f"Error generating worktime PDF: {e}")
        traceback.print_exc()
        return None, None


WORKTIME_ZIP_EMPTY = 'Keine Arbeitszeiten im Zeitraum.'
WORKTIME_ZIP_UNREADABLE = 'Ein Arbeitseintrag trägt einen Kundenwert, der sich nicht lesen lässt – kein ZIP.'
WORKTIME_ZIP_FAILED = 'Fehler beim Erstellen des ZIP.'


def handle_worktime_zip(db: Database, person_id, date_from, date_to, with_notes=False, with_location=False,
                        with_empty_days=True):
    """ZIP mit je einem Stundenzettel je Kunde für den Download erzeugen (``GET /worktime/zip``). Returns ``(status, body, filename)``:
    ``(200, zip_bytes, filename)``; ``(404, WORKTIME_ZIP_EMPTY, None)``, wenn die Person im Zeitraum keine Arbeit hat (kein
    leeres ZIP); ``(409, WORKTIME_ZIP_UNREADABLE, None)``, wenn ein Arbeitseintrag einen Kundenwert trägt, der sich nicht lesen lässt
    (seine Stunden fehlten sonst still – die Antwort nennt nie den Wert, das Server-Log den Eintrag); ``(500, WORKTIME_ZIP_FAILED,
    None)``, wenn ein Zettel scheitert – nie ein ZIP, dem ein Kunde fehlt. Der volle Fehler steht im Server-Log, die Antwort nennt
    nie einen Ausnahmetext.

    Der Download ist ein GET: Er liest nur und legt nichts auf der Platte ab (``store=False``)."""
    from export.pdf_worktime import WorktimeZipRefused, generate_worktime_zip
    try:
        zip_bytes, filename = generate_worktime_zip(db, int(person_id), date_from, date_to, with_notes=with_notes,
                                                    with_location=with_location, with_empty_days=with_empty_days)
    except WorktimeZipRefused as e:
        print(f"Worktime ZIP refused: {e}")
        return 409, WORKTIME_ZIP_UNREADABLE, None
    except Exception as e:
        import traceback
        print(f"Error generating worktime ZIP: {e}")
        traceback.print_exc()
        return 500, WORKTIME_ZIP_FAILED, None
    if zip_bytes is None:
        return 404, WORKTIME_ZIP_EMPTY, None
    return 200, zip_bytes, filename


def _report_company(db: Database) -> str:
    """Der Firmenname im Kopf einer Auswertung als PDF: der Name der eigenen Firma (``Database.get_own_contact``) – '' ohne eigenen Kontakt, die Zeile entfällt dann."""
    own = db.get_own_contact()
    return (own[3] if own else '') or ''


def handle_bwa_pdf(db: Database, query, with_accounts: bool, today: datetime.date):
    """PDF der betriebswirtschaftlichen Auswertung für den Download erzeugen. Returns (pdf_bytes, filename) oder (None, None).

    ``query`` ist die geprüfte Abfrage (``pages_bwa.read_pdf_query``: ``year``, ``month``, ``variant``), ``with_accounts`` druckt die Konten
    unter jeder Zeile, ``today`` steht als „Erstellt am“ im Kopf. Der Download ist ein GET: Er liest nur und legt nichts auf der Platte ab.
    Der Firmenname im Kopf kommt aus ``_report_company``. Ein Fehler steht nur im Server-Log."""
    from db.bwa import bwa_filename
    from export.pdf_bwa import generate_bwa_pdf
    try:
        report = db.get_bwa(query.year, query.month, query.variant)
        pdf_bytes = generate_bwa_pdf(report, with_accounts, _report_company(db), today)
        return pdf_bytes, bwa_filename(query.year, query.month, query.variant)
    except Exception:
        import traceback
        traceback.print_exc()
        return None, None


def handle_bwa_csv(db: Database, query, with_accounts: bool):
    """CSV der betriebswirtschaftlichen Auswertung für den Download erzeugen. Returns (csv_bytes, filename) oder (None, None).

    ``query`` ist die geprüfte Abfrage (``pages_bwa.read_pdf_query``: ``year``, ``month``, ``variant``), ``with_accounts`` fügt unter jeder Zeile ihre Konten
    ein. Die Zahlen sind die der Seite und des PDF (``Database.get_bwa``). Der Download ist ein GET: Er liest nur und legt nichts auf der Platte ab.
    Ein Fehler steht nur im Server-Log."""
    from db.bwa import bwa_filename
    from export.csv_bwa import generate_bwa_csv
    try:
        report = db.get_bwa(query.year, query.month, query.variant)
        return generate_bwa_csv(report, with_accounts), bwa_filename(query.year, query.month, query.variant, 'csv')
    except Exception:
        import traceback
        traceback.print_exc()
        return None, None


def handle_euer_pdf(db: Database, query, today: datetime.date):
    """PDF der Einnahmenüberschussrechnung für den Download erzeugen. Returns (pdf_bytes, filename) oder (None, None).

    ``query`` ist die geprüfte Abfrage (``pages_euer.read_euer_pdf_query``: ``date_from``, ``date_to``), ``today`` steht als „Erstellt am“
    im Kopf. Die Zahlen sind die der Seite und des Kastens im Dashboard (``db.euer.euer_statement``), ohne Kontofilter. Der Download ist
    ein GET: Er liest nur und legt nichts auf der Platte ab. Der Firmenname im Kopf kommt aus ``_report_company``. Ein Fehler steht nur
    im Server-Log."""
    from db.euer import euer_filename, euer_statement
    from db.reporting import bank_skr_numbers
    from export.pdf_euer import generate_euer_pdf
    try:
        statement = euer_statement(db.get_euer_data(query.date_from, query.date_to), bank_skr_numbers(db.fetch_accounts()))
        pdf_bytes = generate_euer_pdf(statement, query.date_from, query.date_to, _report_company(db), today)
        return pdf_bytes, euer_filename(query.date_from, query.date_to)
    except Exception:
        import traceback
        traceback.print_exc()
        return None, None


def handle_susa_pdf(db: Database, query, today: datetime.date):
    """PDF der Summen- und Saldenliste für den Download erzeugen. Returns (pdf_bytes, filename) oder (None, None).

    ``query`` ist die geprüfte Abfrage (``pages_susa.read_susa_pdf_query``: ``year``, ``month``), ``today`` steht als „Erstellt am“ im Kopf. Die
    Zahlen sind die der Seite (``Database.get_susa``). Der Download ist ein GET: Er liest nur – kein Steuerdatum, keine Datei auf der Platte. Der
    Firmenname im Kopf kommt aus ``_report_company``. Ein Fehler steht nur im Server-Log."""
    from db.susa import susa_filename
    from export.pdf_susa import generate_susa_pdf
    try:
        report = db.get_susa(query.year, query.month)
        pdf_bytes = generate_susa_pdf(report, _report_company(db), today)
        return pdf_bytes, susa_filename(query.year, query.month)
    except Exception:
        import traceback
        traceback.print_exc()
        return None, None


def handle_susa_csv(db: Database, query):
    """CSV der Summen- und Saldenliste für den Download erzeugen. Returns (csv_bytes, filename) oder (None, None).

    ``query`` ist die geprüfte Abfrage (``pages_susa.read_susa_pdf_query``: ``year``, ``month``). Die Zahlen sind die der Seite und des PDF
    (``Database.get_susa``); die Hinweise und der Abgleich mit den Bankbewegungen stehen nicht darin. Der Download ist ein GET: Er liest nur – kein
    Steuerdatum, keine Datei auf der Platte. Ein Fehler steht nur im Server-Log."""
    from db.susa import susa_filename
    from export.csv_susa import generate_susa_csv
    try:
        report = db.get_susa(query.year, query.month)
        return generate_susa_csv(report), susa_filename(query.year, query.month, 'csv')
    except Exception:
        import traceback
        traceback.print_exc()
        return None, None


def handle_liquidity_pdf(db: Database, query, with_accounts: bool, today: datetime.date):
    """PDF der Liquiditätsrechnung für den Download erzeugen. Returns (pdf_bytes, filename) oder (None, None).

    ``query`` ist die geprüfte Abfrage (``pages_bwa.read_pdf_query``: ``year``, ``month``, ``variant``), ``with_accounts`` druckt die Konten unter jeder
    Zeile, ``today`` steht als „Erstellt am“ im Kopf. Die Zahlen sind die der Seite (``Database.get_liquidity``). Der Download ist ein GET: Er liest nur
    und legt nichts auf der Platte ab. Der Firmenname im Kopf kommt aus ``_report_company``. Ein Fehler steht nur im Server-Log."""
    from db.liquidity import liquidity_filename
    from export.pdf_liquidity import generate_liquidity_pdf
    try:
        report = db.get_liquidity(query.year, query.month, query.variant)
        pdf_bytes = generate_liquidity_pdf(report, with_accounts, _report_company(db), today)
        return pdf_bytes, liquidity_filename(query.year, query.month, query.variant)
    except Exception:
        import traceback
        traceback.print_exc()
        return None, None


def handle_ustva_pdf(db: Database, query, today: datetime.date):
    """PDF der Umsatzsteuer-Voranmeldung für den Download erzeugen. Returns (pdf_bytes, filename) oder (None, None).

    ``query`` ist die geprüfte Abfrage (``pages_ustva.read_ustva_pdf_query``: ``year``, ``month``, ``kind``), ``today`` steht als „Erstellt am“ im Kopf. Die
    Zahlen sind die der Seite (``Database.get_ustva``). Ob die Besteuerungsart Zahlen zulässt, prüft die Route vorher. Der Download ist ein GET: Er liest nur
    und legt nichts auf der Platte ab. Der Firmenname im Kopf kommt aus ``_report_company``. Ein Fehler steht nur im Server-Log."""
    from db.ustva import ustva_filename
    from export.pdf_ustva import generate_ustva_pdf
    try:
        report = db.get_ustva(query.year, query.month, query.kind)
        pdf_bytes = generate_ustva_pdf(report, _report_company(db), today)
        return pdf_bytes, ustva_filename(query.year, query.month, query.kind)
    except Exception:
        import traceback
        traceback.print_exc()
        return None, None


# Das Vorsteuer-Datum setzen (``POST /ustva/input-tax/set``): der feste Satz für jeden unerwarteten Fehler – nie ein Ausnahmetext
INPUT_TAX_DATE_FAILED = 'Das Vorsteuer-Datum ließ sich nicht speichern.'


def handle_input_tax_date_set(db: Database, post_body: bytes):
    """Das Vorsteuer-Datum eines Buchungssatzes setzen oder zurücksetzen (``POST /ustva/input-tax/set``, JSON ``{"bookingId", "date"}``; ``date`` ist ``"JJJJ-MM-TT"`` oder ``null`` zum Zurücksetzen).

    Die ID liest die Route streng (``_json_positive_id``); ``date`` muss im Body stehen und ``null`` oder ein Text sein – sonst ist es eine ungültige Anfrage (400, ``InvalidRequest``), bevor etwas geschieht.
    ``Database.set_input_tax_date`` prüft das Datum (``INPUT_TAX_DATE_INVALID``, 400) und schreibt in EINER Transaktion; gibt es den Satz nicht (mehr), antwortet die Route mit 404, ist er kein Buchungssatz
    (eine Bankbewegung), mit 409 – jeweils mit dem festen Satz der Datenbankschicht, nichts geschrieben. Jeder andere Fehler ist ein 500 mit festem Satz (``INPUT_TAX_DATE_FAILED``); der Traceback steht im Server-Log.
    Die Besteuerungsart prüft die Route nicht: Sie schreibt nur das Datum. Erfolg: 200 mit ``{"success": true, "changed": …}`` (``changed`` falsch, wenn der Satz schon so stand).

    Returns tuple: (status_code, json_body)
    """
    data = _json_request(post_body)
    booking_id = _json_positive_id(data, 'bookingId')
    if 'date' not in data or not (data['date'] is None or isinstance(data['date'], str)):
        raise InvalidRequest('date fehlt oder ist weder null noch Text')
    try:
        changed = db.set_input_tax_date(booking_id, data['date'])
    except InputTaxDateRefused as refusal:                     # vor ValueError: Sie ist eine Unterklasse davon
        return (404 if refusal.gone else 409), json.dumps({'success': False, 'error': str(refusal)})
    except ValueError:
        return 400, json.dumps({'success': False, 'error': INPUT_TAX_DATE_INVALID})
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, json.dumps({'success': False, 'error': INPUT_TAX_DATE_FAILED})
    return 200, json.dumps({'success': True, 'changed': changed})


# ── Fahrten (Fahrtenbuch) ─────────────────────────────────────────────────────
# Das Fahrtenbuch bleibt locker (einzelne Fahrten, ohne Tachostand, in beliebiger Reihenfolge nachgetragen): Beim
# Speichern wird nie ein fehlender Anschluss an die Vorfahrt geprüft – abgelehnt wird nur, was unmöglich ist.
# Lückenlos muss es nur bei der Fahrtenbuchmethode sein; die Prüfung dafür gibt es auf Wunsch (``trip_logbook_check``).
TRIP_TEXT_MAX = 500
TRIP_KM_MAX = 9_999_999
_TRIP_NOT_SAVED = 'Die Fahrt konnte nicht gespeichert werden (Fahrer oder Beleg gibt es nicht mehr).'
_TRIP_GONE = 'Die Fahrt gibt es nicht mehr.'


def _trip_redirect(person_id, date_from, date_to, error=None, day=None):
    """Zurück zur Fahrtenseite (Person und Zeitraum bleiben); ``error`` zeigt die Seite als Meldung. ``day``: der Start-Tag der gespeicherten Fahrt."""
    location = f"/trips?person={quote(str(person_id or 0), safe='')}{_period_args(date_from, date_to)}"
    return location + (f"&error={quote(error, safe='')}" if error else _saved_args(day, date_from, date_to))


def _trip_id(value):
    """Eine ID aus dem Formular: positive ganze Zahl aus ASCII-Ziffern, die in 64 Bit passt. Alles andere – leer,
    Text, 0, negativ, zu groß – gilt als fehlend (``None``)."""
    text = (value or '').strip()
    if not (text.isascii() and text.isdigit()) or len(text) > 19:
        return None
    number = int(text)
    return number if 1 <= number <= 2 ** 63 - 1 else None


def _trip_km(text):
    """Tachostand oder Kilometer: leer → ``None``, sonst eine ganze Zahl aus ASCII-Ziffern von 0 bis ``TRIP_KM_MAX``
    (``ValueError`` bei allem anderen – auch negativ, Dezimalkomma, Text, zu groß)."""
    if text == '':
        return None
    digits = text.lstrip('0')
    # die Länge zuerst: Eine Ziffernfolge von tausenden Stellen soll nicht erst in eine Zahl umgerechnet werden
    if not (text.isascii() and text.isdigit()) or len(digits) > len(str(TRIP_KM_MAX)):
        raise ValueError(text)
    number = int(digits or '0')
    if number > TRIP_KM_MAX:
        raise ValueError(text)
    return number


def _trip_time_ok(text):
    """``HH:MM`` mit 00–23 und 00–59, nur ASCII-Ziffern."""
    hours, colon, minutes = text[:2], text[2:3], text[3:]
    return (len(text) == 5 and colon == ':' and (hours + minutes).isascii() and (hours + minutes).isdigit()
            and int(hours) < 24 and int(minutes) < 60)


def _trip_fields(post_data):
    """Die Felder einer Fahrt aus dem POST-Body (ohne Fahrer und Zeitraum), geprüft: ``(fields, None)``, oder
    ``(None, Klartext)`` beim ersten Verstoß – dann wird nichts gespeichert. Eine reine Funktion für Anlegen und Ändern.

    Abgelehnt wird nur, was unmöglich ist (kein Datum, Ende vor Start, Tacho Ende unter Tacho Start, Kilometer, die
    keine Zahl sind …). Sind beide Tachostände gesetzt, ist die Differenz die gefahrene Strecke – auch ohne
    mitgesendeten Client-Wert."""
    g = lambda k: post_data.get(k, [''])[0].strip()
    if _trip_id(g('person_id')) is None or not g('start_date') or not g('destination'):
        return None, 'Bitte Fahrer, Start-Datum und Ziel angeben.'
    start_date, end_date = g('start_date'), g('end_date')
    if parse_iso_date(start_date) is None:
        return None, 'Bitte ein gültiges Start-Datum angeben.'
    if end_date and parse_iso_date(end_date) is None:
        return None, 'Bitte ein gültiges End-Datum angeben.'
    start_time, end_time = g('start_time'), g('end_time')
    if not all(t == '' or _trip_time_ok(t) for t in (start_time, end_time)):
        return None, 'Bitte die Uhrzeit als HH:MM angeben.'
    # ISO-Daten und HH:MM sortieren wie Zeitpunkte; ein leeres End-Datum heißt: derselbe Tag
    if ((end_date and end_date < start_date)
            or (end_date in ('', start_date) and start_time and end_time and end_time < start_time)):
        return None, 'Das Ende der Fahrt liegt vor dem Start.'
    try:
        start_km, end_km, distance_km = (_trip_km(g(name)) for name in ('start_km', 'end_km', 'distance_km'))
    except ValueError:
        return None, 'Kilometer bitte als ganze Zahl ab 0 angeben.'
    if start_km is not None and end_km is not None:
        if end_km < start_km:
            return None, 'Tacho Ende liegt unter Tacho Start.'
        distance_km = end_km - start_km
    document_id = _trip_id(g('document_id'))
    if g('document_id') and document_id is None:
        return None, 'Der gewählte Beleg ist ungültig.'
    texts = {name: g(name) for name in ('start_point', 'destination', 'vehicle', 'reason')}
    if any(len(text) > TRIP_TEXT_MAX for text in texts.values()):
        return None, f'Der Text ist zu lang (höchstens {TRIP_TEXT_MAX} Zeichen).'
    return {
        'start_date': start_date, 'start_time': start_time, 'end_date': end_date, 'end_time': end_time,
        **texts, 'distance_km': distance_km, 'start_km': start_km, 'end_km': end_km, 'document_id': document_id,
    }, None


def _trip_add(db: Database, post_data):
    """Der Kern des Anlegens einer Fahrt, für die Seite am PC und die mobile: prüfen (``_trip_fields``) und schreiben
    (``insert_trip``). Returns ``(Fahrer oder None, Meldung oder None)``; mit Meldung ist nichts gespeichert."""
    person_id = _trip_id(post_data.get('person_id', [''])[0])
    fields, error = _trip_fields(post_data)
    if error is None and db.insert_trip(driver_id=person_id, **fields) is None:
        error = _TRIP_NOT_SAVED
    return person_id, error


@once_per_mask
def handle_add_trip(db: Database, post_data):
    """Neue Fahrt anlegen (benötigt Fahrer, Start-Datum und Ziel). Eine unmögliche Angabe oder ein Speicherfehler
    kommt als Meldung (``error``) auf die Fahrtenseite; gespeichert wird dann nichts."""
    g = lambda k: post_data.get(k, [''])[0]
    person_id, error = _trip_add(db, post_data)
    return 303, _trip_redirect(person_id, g('from'), g('to'), error, g('start_date').strip())


@once_per_mask
def handle_mobile_add_trip(db: Database, post_data):
    """Fahrt von der mobilen Seite anlegen (``POST /m/trip/add``): derselbe Kern wie am PC (``_trip_add``), nur das Ziel der
    Weiterleitung ist ein anderes – die feste Adresse ``/m/trip`` mit dem Fahrer, dazu ``saved=1`` oder die Meldung als
    ``error=``. Nur anlegen; ändern und löschen bleiben am PC."""
    person_id, error = _trip_add(db, post_data)
    target = pages_mobile.TRIP + (f"?person={quote(str(person_id), safe='')}&" if person_id else '?')
    return 303, target + (f"error={quote(error, safe='')}" if error else "saved=1")


def handle_update_trip(db: Database, post_data):
    """Bestehende Fahrt aktualisieren; Meldungen wie bei ``handle_add_trip``."""
    g = lambda k: post_data.get(k, [''])[0]
    person_id, trip_id = _trip_id(g('person_id')), _trip_id(g('id'))
    fields, error = _trip_fields(post_data)
    if error is None:
        if trip_id is None:
            error = _TRIP_GONE
        elif not db.update_trip(trip_id, **fields):
            error = _TRIP_GONE if db.get_trip_by_id(trip_id) is None else _TRIP_NOT_SAVED
    return 303, _trip_redirect(person_id, g('from'), g('to'), error, g('start_date').strip())


# ── Authentifizierung (TODO #4) ──────────────────────────────────────────────
def handle_setup_start(post_data):
    """Ersteinrichtung: ersten Administrator anlegen – mit Passwort oder mit
    automatischer Anmeldung. Returns (ok, username, with_login, error_msg);
    ``None`` als erstes Element heißt: Einrichtung ist bereits erfolgt (403).

    Gesperrt ist die Ersteinrichtung, sobald es einen Administrator gibt. Eine vorab
    angelegte config.json mit ``{"mode":"multi"}`` (Headless) oder ein Datenverzeichnis
    nur mit Benutzer ``demo`` lässt sie offen. Die Installation wird hier als
    eingerichtet markiert (``mode: multi``); danach ändert das nichts mehr im Browser
    (sonst könnte ein Nutzer den Login abschalten).
    """
    import secrets
    import demo
    mode = userctx.get_mode()
    if auth.admin_exists():
        # Auch wenn config.json fehlt oder unlesbar ist: Gibt es schon einen
        # Administrator, legt die Ersteinrichtung keinen weiteren an.
        return None, '', False, None
    if demo.active_user():
        # Im laufenden Demo-Modus ist jeder Besucher angemeldet – er darf sich nicht
        # zum ersten Administrator der Installation machen.
        return None, '', False, None
    g = lambda k: post_data.get(k, [''])[0]
    username = g('username').strip()
    with_login = g('login') == 'password'
    if with_login:
        password, password2 = g('password'), g('password2')
        if password != password2:
            return False, username, with_login, 'Die Passwörter stimmen nicht überein.'
    else:
        if g('password') or g('password2'):
            # Die Eingabetaste löst im Browser den ersten Knopf aus („Ohne Anmeldung“) –
            # ein eingetipptes Passwort darf dabei nicht stillschweigend verfallen.
            return False, username, with_login, ('Es ist ein Passwort eingetragen – bitte '
                                                 '„Mit Passwort starten“ wählen oder die Passwortfelder leeren.')
        # Niemand kennt dieses Passwort; es wird beim Ausschalten der automatischen
        # Anmeldung durch ein selbst gewähltes ersetzt.
        password = secrets.token_urlsafe(24)
    try:
        auth.create_user(username, password, is_admin=True)
    except ValueError as e:
        return False, username, with_login, str(e)
    if mode != 'multi':
        userctx.set_mode('multi')
    # Ausdrücklich in beide Richtungen: Eine vorab angelegte config.json kann schon
    # ein auto_login tragen – wer ein Passwort wählt, meldet sich damit an.
    userctx.set_auto_login(None if with_login else username)
    return True, username, with_login, None


class LoginOutcome(NamedTuple):
    """Ergebnis von ``handle_login``. ``status`` ist der HTTP-Status der Antwort (200 bei falschen Angaben,
    429 gesperrt, 503 ausgelastet), ``retry_after`` die Sekunden für den Kopf ``Retry-After`` (0: keiner)."""
    ok: bool
    username: str
    error: str | None
    status: int
    retry_after: int


def _wait_text(seconds):
    """Wartezeit für den Nutzer: bis 59 Sekunden in Sekunden, darüber auf Minuten aufgerundet."""
    if seconds < 60:
        return f"{seconds} Sekunde" if seconds == 1 else f"{seconds} Sekunden"
    minutes = math.ceil(seconds / 60)
    return f"{minutes} Minute" if minutes == 1 else f"{minutes} Minuten"


def handle_login(post_data, client=''):
    """Anmeldedaten prüfen, gedrosselt (``auth.attempt_login``). ``client`` ist die Adresse des Aufrufers,
    nur für die Zeile im Server-Log, wenn eine Sperre beginnt. Returns ``LoginOutcome``."""
    g = lambda k: post_data.get(k, [''])[0]
    username = g('username').strip()
    password = g('password')

    def log_block(seconds):
        # Nie mit dem eingegebenen Namen: Dort steht gelegentlich ein Passwort.
        print(f"Anmeldung gesperrt: {seconds} s nach zu vielen Fehlversuchen (Client {client or 'unbekannt'}).")

    result, wait = auth.attempt_login(username, password, on_block=log_block)
    if result == 'ok':
        return LoginOutcome(True, username, None, 200, 0)
    if result == 'blocked':
        return LoginOutcome(False, username, 'Zu viele fehlgeschlagene Anmeldeversuche. '
                            f'Bitte in {_wait_text(wait)} erneut versuchen.', 429, wait)
    if result == 'busy':
        return LoginOutcome(False, username, 'Der Server ist gerade ausgelastet. '
                            'Bitte gleich noch einmal versuchen.', 503, 5)
    return LoginOutcome(False, username, "Benutzername oder Passwort falsch.", 200, 0)


def _users_redirect(info=None, err=None):
    parts = []
    if info:
        parts.append('info=' + quote(info))
    if err:
        parts.append('err=' + quote(err))
    return '/users' + ('?' + '&'.join(parts) if parts else '')


def handle_user_create(post_data):
    """Neuen Benutzer anlegen (Admin-Aktion). Returns Redirect-Location."""
    g = lambda k: post_data.get(k, [''])[0]
    username = g('username').strip()
    password = g('password')
    is_admin = g('is_admin') in ('1', 'true', 'on')
    try:
        auth.create_user(username, password, is_admin=is_admin)
    except ValueError as e:
        return _users_redirect(err=str(e))
    info = f'Benutzer „{username}" angelegt.'
    try:
        has_data = bool(os.listdir(os.path.join(userctx.DATA_ROOT, userctx.USERS_DIR, username)))
    except OSError:                    # kein Datenverzeichnis (oder nicht lesbar): nichts zu melden
        has_data = False
    if has_data:
        info += (' Für diesen Namen gibt es bereits ein Datenverzeichnis – '
                 'der Benutzer arbeitet mit diesen Daten weiter.')
    return _users_redirect(info=info)


def handle_user_delete(post_data):
    """Benutzer (Login + Sessions) löschen. Die Buchungsdaten bleiben auf der
    Festplatte erhalten. Schützt den letzten Administrator."""
    username = post_data.get('username', [''])[0].strip()
    if not auth.user_exists(username):
        return _users_redirect(err='Benutzer existiert nicht.')
    if username == userctx.get_auto_login():
        return _users_redirect(err='Dieser Benutzer wird automatisch angemeldet – erst die automatische Anmeldung ausschalten.')
    if auth.is_admin(username) and auth.count_admins() <= 1:
        return _users_redirect(err='Der letzte Administrator kann nicht gelöscht werden.')
    auth.delete_user(username)
    return _users_redirect(info=f'Benutzer „{username}" gelöscht (Daten bleiben erhalten).')


def handle_user_reset_password(post_data, session_token=None):
    """Passwort eines Benutzers setzen; seine Sitzungen enden. Nur wer sein eigenes Passwort ändert, behält
    die Sitzung ``session_token`` (die, mit der er gerade angemeldet ist)."""
    g = lambda k: post_data.get(k, [''])[0]
    username = g('username').strip()
    password = g('password')
    if not auth.user_exists(username):
        return _users_redirect(err='Benutzer existiert nicht.')
    keep = session_token if username == userctx.get_user() else None
    try:
        auth.set_password(username, password, keep_session=keep)
    except ValueError as e:
        return _users_redirect(err=str(e))
    return _users_redirect(info=f'Passwort für „{username}" gesetzt.')


def handle_user_toggle_admin(post_data):
    """Einem Benutzer die Administratorrechte geben (``admin`` = ``1``) oder entziehen (``0``). Der Stand kommt aus dem Formular: Ein zweiter Klick oder ein
    älteres Fenster gibt entzogene Rechte nicht zurück."""
    username = post_data.get('username', [''])[0].strip()
    wanted = {'1': True, '0': False}.get(post_data.get('admin', [''])[0])
    if wanted is None:
        return _users_redirect(err=INVALID_REQUEST)
    if not auth.user_exists(username):
        return _users_redirect(err='Benutzer existiert nicht.')
    if username == userctx.get_auto_login():
        return _users_redirect(err='Dieser Benutzer wird automatisch angemeldet – erst die automatische Anmeldung ausschalten.')
    import demo
    if username == demo.USERNAME:
        # Im Demo-Modus arbeitet jeder Besucher als dieser Benutzer.
        return _users_redirect(err='Der Demo-Benutzer kann kein Administrator werden.')
    if not wanted and auth.is_admin(username) and auth.count_admins() <= 1:
        return _users_redirect(err='Der letzte Administrator kann nicht herabgestuft werden.')
    auth.set_admin(username, wanted)
    state = 'Administrator' if wanted else 'normaler Benutzer'
    return _users_redirect(info=f'„{username}" ist jetzt {state}.')


def handle_user_auto_login(post_data, current_user):
    """Automatische Anmeldung ein-/ausschalten. Returns (Redirect-Location, login_as).

    Einschalten kann ein Administrator nur für sich selbst. Beim Ausschalten wird
    ein Passwort gesetzt (niemand sperrt sich aus); ``login_as`` nennt dann den
    Benutzer, für den der Aufrufer eine Sitzung anlegt.
    """
    g = lambda k: post_data.get(k, [''])[0]
    action = g('action')
    active = auth.auto_login_user()
    if action == 'enable':
        if active:
            return _users_redirect(err='Die automatische Anmeldung ist bereits aktiv.'), None
        if not (current_user and auth.is_admin(current_user)):
            return _users_redirect(err='Nur ein Administrator kann sich automatisch anmelden lassen.'), None
        userctx.set_auto_login(current_user)
        auth.delete_all_sessions()
        return _users_redirect(info=f'Automatische Anmeldung für „{current_user}" eingeschaltet.'), None
    if action == 'disable':
        if not active:
            return _users_redirect(err='Die automatische Anmeldung ist nicht aktiv.'), None
        password, password2 = g('password'), g('password2')
        if password != password2:
            return _users_redirect(err='Die Passwörter stimmen nicht überein.'), None
        try:
            auth.set_password(active, password)
        except ValueError as e:
            return _users_redirect(err=str(e)), None
        userctx.set_auto_login(None)
        auth.delete_all_sessions()      # die neue Sitzung von „active“ legt der Aufrufer erst danach an
        return _users_redirect(info=f'Automatische Anmeldung ausgeschaltet. „{active}" meldet sich ab jetzt mit Passwort an.'), active
    return _users_redirect(err='Unbekannte Aktion.'), None


def handle_setup_save(db: Database, post_data: dict):
    """Speichert die Daten aus der Ersteinrichtungs-Seite.

    Erstellt einen 'own'-Kontakt sowie (optional) ein Bankkonto – beides in EINER Transaktion, ganz oder gar nicht, und nur einmal: Gibt es schon einen
    eigenen Kontakt, entsteht nichts, und die Seite sagt es (``PageSetup``); weitere legt der Nutzer in den Stammdaten an.
    Eine Ablehnung ist 400 mit ihrem Satz: Das Formular behält die Eingaben (``appSubmit``).
    """
    # post_data stammt aus parse_qs → Werte sind Listen; ersten Wert ziehen.
    def g(key, default=''):
        v = post_data.get(key, [default])
        return (v[0] if isinstance(v, list) else v) or default

    company_name = g('company_name').strip()
    if not company_name:
        return 400, 'Bitte gib mindestens den Firmennamen ein.'

    vat, vat_error = _vat_method_arg(post_data)
    if vat_error:
        return 400, vat_error

    label, iban, bic, bank_name = (g(name).strip() for name in ('bank_name_label', 'iban', 'bic', 'bank_name'))
    iban = iban.replace(' ', '')
    wanted = any((label, iban, bic, bank_name))     # das Bankkonto ist optional: angelegt wird es, sobald eine Angabe dazu dasteht
    try:
        with _BANK_ACCOUNT_LOCK, db.transaction() as tx:            # die freie Nummer suchen und das Konto anlegen gehören zusammen
            tx.conn.execute('BEGIN IMMEDIATE')
            if db.has_own_contact(tx.conn):
                return 303, '/setup'
            refusal = _iban_refusal(db, iban)
            if refusal:
                raise _Refused(refusal)
            skr_number = free_bank_skr_number(db) if wanted else None       # 1800 im Standard-Kontenrahmen; nie eine feste Nummer. Gelesen vor dem ersten Schreiben
            db.insert_contact(
                contact_type='own',
                entity_type='company',
                display_name=company_name,
                email=g('email').strip(),
                phone=g('phone').strip(),
                street=g('street').strip(),
                postal_code=g('postal_code').strip(),
                city=g('city').strip(),
                country=g('country', 'DE').strip() or 'DE',
                company_name=company_name,
                legal_form=g('legal_form').strip(),
                tax_id=g('tax_id').strip(),
                vat_method=vat,
                tx=tx,
            )
            if wanted and not db.insert_account(
                    name=label or 'Bankkonto',
                    holder=company_name,
                    number=iban,
                    bic=bic,
                    bank_name=bank_name,
                    is_cash=0,
                    skr_account=skr_number,
                    tx=tx):
                raise _Refused(ACCOUNT_NAME_IN_USE)                 # die Bezeichnung trägt schon ein anderes Konto (``Accounts.Name`` ist ``UNIQUE``)
    except _Refused as refusal:
        return 400, f'{NOTHING_SAVED} {refusal}'
    except Exception:
        import traceback
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return 500, 'Die Angaben konnten nicht gespeichert werden. Einzelheiten stehen im Server-Log.'

    return 303, '/'


# ─── Steuersätze der Stammdaten (2.8.0) ───────────────────────────────────────────────────────────────────────────────────────────
# Die Seite ``/masterdata/taxrates`` (``pages_tax_rates.PageTaxRates``) pflegt die Einträge von ``TaxRates``. Ob Bezeichnung, Satz, Art, Grund und Konten zulässig sind, prüft
# allein die Datenbankschicht (``tax_groups.check_tax_entry``, in der Transaktion des Speicherns); der Handler entfernt den Leerraum am Rand, liest den Satz streng
# (``tax_groups.parse_rate_bp``: Text, nie ``float``) und die IDs und die Reihenfolge über die Hilfen oben. Eine Ablehnung (``TaxRateRefused``, nur feste Sätze) kommt als
# Meldung auf die Seite (``?err=``), nichts ist gespeichert; eine ungültige ID ist 400.
from db.tax_rates import TaxRateRefused
from tax_groups import parse_rate_bp

TAX_RATES_PATH = '/masterdata/taxrates'
_TAX_RATE_ORDER_RANGE = (0, 9999)
TAX_RATE_ORDER_ERROR = 'Bitte eine Reihenfolge von 0 bis 9999 angeben.'


def _tax_rate_err(path, message):
    """Die Weiterleitung auf eine Seite der Steuersätze mit der Meldung als Klartext (``quote(…, safe='')``)."""
    return 303, f"{path}{'&' if '?' in path else '?'}err={quote(message, safe='')}"


def _tax_rate_form(post_data):
    """Die Felder eines Formulars der Steuersätze als Argumente für ``insert_tax_rate``/``update_tax_rate`` – ``(Felder, None)`` – oder ``(None, Antwort)``: ``(400, …)`` bei einer
    ungültigen ID (Erlöskonto, Umsatzsteuer- oder Vorsteuerkonto), ``(303, Meldung)`` bei einer ungültigen Reihenfolge. ``sort_order`` ist ``None``, wenn das Feld leer ist
    (der Eintrag kommt ans Ende), ``active`` nur dann nicht ``None``, wenn das Formular das Kennzeichen führt (verstecktes Feld ``active_field`` = ``1``: ein nicht angehaktes
    Kästchen schickt nichts, ein angehaktes genau ``1``)."""
    ids = _optional_form_ids(_form_text(post_data, 'revenue_coa_id'), _form_text(post_data, 'vat_coa_id'), _form_text(post_data, 'input_tax_coa_id'))
    if ids is None:
        return None, (400, INVALID_REQUEST)
    order_text = _form_text(post_data, 'sort_order').strip()
    sort_order = _form_int(order_text, *_TAX_RATE_ORDER_RANGE) if order_text else None
    if order_text and sort_order is None:
        return None, (303, TAX_RATE_ORDER_ERROR)
    revenue_coa_id, vat_coa_id, input_tax_coa_id = ids
    return dict(label=_form_text(post_data, 'label').strip(), bp=parse_rate_bp(_form_text(post_data, 'rate').strip()), kind=_form_text(post_data, 'kind'),
                reason=_form_text(post_data, 'reason').strip(), revenue_coa_id=revenue_coa_id, vat_coa_id=vat_coa_id, input_tax_coa_id=input_tax_coa_id,
                sort_order=sort_order,
                active=(_form_text(post_data, 'active') == '1') if _form_text(post_data, 'active_field') == '1' else None), None


@once_per_mask
def handle_add_tax_rate(db: Database, post_data):
    """Einen Steuersatz anlegen (``POST /masterdata/taxrates/add``). Eine ungültige ID lehnt die Anfrage mit 400 ab; eine ungültige Reihenfolge und jede Regel eines Eintrags
    lehnen die Seite mit ihrer Meldung ab (``?err=``). In allen Fällen wird nichts geschrieben. Ohne das Kennzeichen des Formulars ist der neue Eintrag wählbar."""
    fields, refusal = _tax_rate_form(post_data)
    if fields is None:
        status, text = refusal
        return (status, text) if status == 400 else _tax_rate_err(TAX_RATES_PATH, text)
    if fields['active'] is None:
        fields['active'] = True
    try:
        db.insert_tax_rate(**fields)
    except TaxRateRefused as refused:
        return _tax_rate_err(TAX_RATES_PATH, str(refused))
    return 303, TAX_RATES_PATH


def handle_update_tax_rate(db: Database, post_data):
    """Einen Steuersatz ändern (``POST /masterdata/taxrates/update``). Ohne gültige ID: 400; eine ungültige Reihenfolge und jede Regel eines Eintrags lehnen das Formular mit
    seiner Meldung ab (``?err=``, die Seite bleibt beim Eintrag). Auch das Abschalten des letzten wählbaren Eintrags. In allen Fällen wird nichts geschrieben."""
    entry_id = _form_id(_form_text(post_data, 'id'))
    if entry_id is None:
        return 400, INVALID_REQUEST
    fields, refusal = _tax_rate_form(post_data)
    edit_path = f'{TAX_RATES_PATH}/edit?id={entry_id}'
    if fields is None:
        status, text = refusal
        return (status, text) if status == 400 else _tax_rate_err(edit_path, text)
    try:
        db.update_tax_rate(entry_id, **fields)
    except TaxRateRefused as refused:
        return _tax_rate_err(edit_path, str(refused))
    return 303, TAX_RATES_PATH


def handle_toggle_tax_rate(db: Database, entry_id, active):
    """Einen Steuersatz wählbar machen (``active``) oder abschalten (``POST /masterdata/taxrates/toggle?id=&on=``). Der Stand kommt aus der Anfrage: Ein zweiter Klick oder
    ein älteres Fenster dreht ihn nicht zurück. Den letzten wählbaren Eintrag lässt es nicht abschalten, einen unbekannten nicht anfassen – die Meldung geht als ``?err=`` auf
    die Liste, nichts ist geändert."""
    try:
        db.set_tax_rate_active(entry_id, active)
    except TaxRateRefused as refused:
        return _tax_rate_err(TAX_RATES_PATH, str(refused))
    return 303, TAX_RATES_PATH
