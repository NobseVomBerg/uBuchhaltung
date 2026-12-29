# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Belege und Buchungen verknüpfen (seit 2.5.12): Suchbegriffe lesen, Treffer und verknüpfte Listen als JSON-Daten, das gemeinsame
Skript der Seite eines Belegs und der Buchungsmaske – seit 2.6.0 dazu die Vorschläge zu einem gelesenen Beleg als JSON-Daten
(``suggestions_payload``), seit 2.10.1 der Buchungsvorschlag aus einem Beleg (``proposal_payload``). Die Routen stehen in ``server/handlers.py``."""
import re
from money import fmt_eur, format_plain, from_minor, parse_amount, to_minor
from db.bookings import RELATION_LABELS
from db.receipt_proposal import rate_percent_text
from . import receipt_files

SEARCH_MAX_LENGTH = 100
SEARCH_LIMIT_DEFAULT = 20
TEXT_PREVIEW = 120
SEARCH_TOO_LONG = f'Der Suchbegriff ist zu lang (höchstens {SEARCH_MAX_LENGTH} Zeichen).'
SEARCH_FAILED = 'Die Suche ist fehlgeschlagen – Einzelheiten stehen im Server-Log.'
SEARCH_FOREIGN = 'Die Suche ist nur über die Seiten der App erreichbar.'
SUGGEST_FAILED = 'Die Vorschläge konnten nicht gelesen werden – Einzelheiten stehen im Server-Log.'
SUGGEST_FOREIGN = 'Die Vorschläge sind nur über die Seiten der App erreichbar.'
PROPOSAL_NO_BANK = 'Die Bankbewegung wurde nicht gefunden.'
PROPOSAL_NOT_LINKED = 'Dieser Beleg ist nicht mit dieser Bankbewegung verknüpft.'
PROPOSAL_FAILED = 'Der Vorschlag konnte nicht gelesen werden – Einzelheiten stehen im Server-Log.'
LINK_FAILED = 'Die Verknüpfung konnte nicht gespeichert werden. Einzelheiten stehen im Server-Log.'
UNLINK_FAILED = 'Die Verknüpfung konnte nicht gelöst werden. Einzelheiten stehen im Server-Log.'
KIND_LABELS = {'bank': 'Bankbewegung', 'child': 'Satz einer Bankbewegung', 'entry': 'Buchungssatz'}
_DATE_PREFIX = re.compile(r'[0-9]{4}(-[0-9]{2}(-[0-9]{2})?)?')
_DATE_GERMAN = re.compile(r'(?:([0-9]{1,2})\.)?([0-9]{1,2})[./]([0-9]{4})|([0-9]{1,2})\.([0-9]{1,2})\.([0-9]{2})')
_CURRENCY_MARK = re.compile(r'\A(?:€|EUR) ?|(?<=[0-9]) ?(?:€|EUR)\Z', re.IGNORECASE)      # vor oder hinter der Zahl


def _text(value):
    return '' if value is None else str(value)


def _date_prefix(q):
    """Der Suchbegriff als Datum oder dessen Anfang, so wie es gespeichert ist (``JJJJ``, ``JJJJ-MM``, ``JJJJ-MM-TT``): Er steht schon so da oder deutsch
    (``5.3.2026``, ``05.03.26``, ``03.2026``, ``03/2026``). ``None``, wenn er keines ist. Ob es den Tag gibt, ist gleich: Ein falscher findet nichts."""
    if _DATE_PREFIX.fullmatch(q):
        return q
    german = _DATE_GERMAN.fullmatch(q)
    if german is None:
        return None
    day, month, year, short_day, short_month, short_year = german.groups()
    if short_year:
        day, month, year = short_day, short_month, '20' + short_year
    return '-'.join([year, month.zfill(2)] + ([day.zfill(2)] if day else []))


def search_terms(q):
    """Was die Suche aus dem Suchbegriff liest: ``(text, date_prefix, amount_minor)``.

    ``text`` ist der Begriff ohne Rücksicht auf die Schreibweise (``casefold``); ``date_prefix`` das Datum oder dessen Anfang, wenn er eines ist
    (``_date_prefix``), sonst ``None``; ``amount_minor`` der Betrag in Minor Units ohne Vorzeichen, wenn der Begriff eine Ziffer enthält und als
    Betrag lesbar ist (``money.parse_amount``: ``12,50``, ``-12.50``, ``12.5``) – ein ``€`` oder ``EUR`` davor oder dahinter zählt nicht mit –,
    sonst ``None``."""
    text = q.casefold()
    amount_minor = None
    if any('0' <= char <= '9' for char in q):
        try:
            amount_minor = to_minor(abs(parse_amount(_CURRENCY_MARK.sub('', q, count=1))))
        except ValueError:
            amount_minor = None
    return text, _date_prefix(q), amount_minor


def file_state(stored):
    """Was zur Datei eines Belegs zu sagen ist, ohne den Pfad zu nennen: ``(Zustand, anzeigbar)`` – ``('none', False)``: kein Pfad
    gespeichert, ``('outside', False)``: ein Pfad, der nicht gilt oder dessen Datei fehlt, ``('ok', inline)``: es gibt die Datei
    (``inline``: der Browser darf sie anzeigen, ``receipt_files.inline_type``)."""
    info = receipt_files.file_info(stored)
    if info is None:
        return 'none', False
    if info is False:
        return 'outside', False
    return 'ok', bool(info.inline)


def receipt_payload(row):
    """Ein Beleg als JSON-Daten. ``row``: ``(ID, Number, Date, Filename, Path, Info)``, bei einem verknüpften Beleg mit der Art
    der Verknüpfung als siebter Spalte. Der Pfad steht nie in der Ausgabe – nur ``file`` (``none``/``outside``/``ok``) und
    ``inline``."""
    state, inline = file_state(row[4])
    payload = {'id': row[0], 'number': _text(row[1]), 'date': _text(row[2]), 'filename': _text(row[3]), 'info': _text(row[5]),
               'file': state, 'inline': inline}
    if len(row) > 6:
        payload['relation'] = _text(row[6])
        payload['relationLabel'] = RELATION_LABELS.get(row[6]) or _text(row[6]) or '–'
    return payload


def booking_payload(row):
    """Eine Buchung als JSON-Daten. ``row``: eine Zeile aus ``search_bookings`` (``ID, DateBooking, Amount, Currency,
    RecipientClient, Text, DocumentNumber, BookingType, ParentBooking_ID``) oder aus ``get_bookings_for_document`` (mit der Art der
    Verknüpfung als zehnter Spalte). Der Betrag steht als Anzeigetext (``12,50``) – nur, wenn er als ganze Zahl gespeichert ist,
    sonst leer; der Text ist auf ``TEXT_PREVIEW`` Zeichen gekürzt."""
    amount = row[2]
    amount_text = fmt_eur(from_minor(amount), symbol=False) if isinstance(amount, int) and not isinstance(amount, bool) else ''
    kind = 'bank' if row[7] == 'bank' else 'child' if row[8] else 'entry'
    text = _text(row[5])
    if len(text) > TEXT_PREVIEW:
        text = text[:TEXT_PREVIEW - 1] + '…'
    payload = {'id': row[0], 'date': _text(row[1]), 'amount': amount_text, 'currency': _text(row[3]) or 'EUR',
               'recipient': _text(row[4]), 'text': text, 'documentNumber': _text(row[6]), 'kind': kind,
               'kindLabel': KIND_LABELS[kind]}
    if len(row) > 9:
        payload['relation'] = _text(row[9])
        payload['relationLabel'] = RELATION_LABELS.get(row[9]) or _text(row[9]) or '–'
    return payload


def suggestions_payload(found):
    """Die Vorschläge zu einem Beleg als JSON-Daten, in der Rangfolge. ``found``: ``Database.suggest_bookings_for_receipt`` – ``[(Suggestion,
    Kandidat), …]``. Je Vorschlag ``booking`` (``booking_payload`` der Zeile des Kandidaten, also dieselbe Form wie ein Suchtreffer),
    ``reasons`` (die festen Sätze der Rangfolge, der Betrag zuerst) und ``linked`` (die Buchung trägt schon einen Beleg). Weder ein Pfad
    noch Text des Belegs steht darin. Dieselbe Form liefern die Route und die Seite des Belegs."""
    return [{'booking': booking_payload(candidate['row']), 'reasons': list(suggestion.reasons), 'linked': suggestion.linked}
            for suggestion, candidate in found]


def proposal_payload(proposal):
    """Der Buchungsvorschlag aus einem Beleg (``receipt_proposal.Proposal``) als JSON-Daten: ``ok``, ``message``, ``reasons`` und ``hints`` (feste Sätze) und ``row`` – ohne
    Vorschlag ``None``, sonst die Felder der neuen Zeile des Editors als Text mit denselben Schlüsseln wie ``/transactions/suggest`` (``amount``, ``coa_id``, ``tax_rate``,
    ``tax_amount``; was nicht vorgeschlagen wird, ist ``''``), damit dasselbe Skript sie nimmt. Der Betrag ist der der Bankbewegung, die Steuer hat das Vorzeichen des Betrags;
    der Satz steht mit Punkt (``5.5``). Weder ein Wert des Belegs noch ein Pfad steht darin."""
    row = None
    if proposal.ok:
        row = {'amount': format_plain(proposal.amount_minor), 'coa_id': proposal.coa_id or '', 'tax_rate': rate_percent_text(proposal.tax_rate),
               'tax_amount': '' if proposal.tax_minor is None else format_plain(proposal.tax_minor)}
    return {'ok': proposal.ok, 'message': proposal.message, 'reasons': list(proposal.reasons), 'hints': list(proposal.hints), 'row': row}


def linked_documents(db, booking_id):
    """Die Belege einer Buchung als JSON-Daten (``receipt_payload`` mit der Art der Verknüpfung)."""
    return [receipt_payload(row) for row in db.get_documents_for_booking(booking_id)]


def linked_bookings(db, document_id):
    """Die Buchungen eines Belegs als JSON-Daten (``booking_payload`` mit der Art der Verknüpfung)."""
    return [booking_payload(row) for row in db.get_bookings_for_document(document_id)]


