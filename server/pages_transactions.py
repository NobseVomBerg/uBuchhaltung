# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Transactions page (Buchungen: Bankbewegungen + Buchungssätze)
"""
import html as _html
import traceback
from decimal import Decimal
import demo
from db import Database
from money import fmt_eur, format_plain, from_minor, round_minor, to_minor
from db.matching import (FORM_LIQUID_FIRST, FORM_TRANSFER, bank_effect, candidate_state, coa_in_soll, is_bank_effective, is_mirror_row, lacks_purpose, ledger_form,
                         purpose_in_counter, read_entry_form, settled_transit_coa_ids)
from db.euer import german_date
from db.invoices import RECEIVABLE_LOCKED, RECEIVABLE_WRONG, InvoiceCol
from db.invoice_payments import PAYABLE_STATUSES, PAYMENT_MARK, has_mixed_rates
from db.payment_matching import is_certain, reason_text
from db.receipt_proposal import HINT_ACCOUNT_HIDDEN, REFUSE_HAS_ROWS
from . import masks
from .handlers import NO_ACCOUNT, PAYMENT_ROW_READONLY, split_amount_text, split_line_text, split_rate_text, split_step, split_tax_text
from .pages import THIS, EVENT, Header1, Header2, Header3, Footer, message, on, script
from .pages_invoice import revenue_coa_choice, skonto_check_html
from .period import period_filter_widget
from .receipt_links import SEARCH_MAX_LENGTH, linked_documents
from .upload_handler import STATEMENTS_DEMO_REFUSED

def _attr(s):
    """Für HTML-Attribute escapen – auch einfach-quotierte (data-*, title):
    html.escape lässt Apostrophe durch, die hier Attribute sprengen würden."""
    return _html.escape(str(s or ''), quote=True).replace("'", '&#39;')


# Wie der Buchungssatz-Editor Betrag, Steuersatz und Steuerbetrag zeigt, steht bei ``handlers.split_amount_text``: Der Planer
# (``_plan_split_rows``) erkennt am selben Text, dass ein Feld unverändert zurückkommt.
_rate_text = split_rate_text
_tax_text = split_tax_text


# Hinweistext am Abzeichen „Forderung“ in der Liste: Die Forderung bucht die App beim Versenden einer Rechnung selbst – ein grüner Haken
# „Buchung vollständig gebucht“ und ein grün gefärbter Betrag läsen sich wie ein Geldeingang. Fester Text, wird beim Ausgeben maskiert.
RECEIVABLE_HINT = ('Forderung an einen Kunden: kein Geldeingang und noch keine Einnahme. Bei einer Rechnung entsteht sie mit dem Versenden; '
                   'der Zahlungseingang wird später an der Rechnung zugeordnet.')


# Hinweistext am Abzeichen „Storno“ in der Liste: die Buchung einer Rechnung mit negativem Brutto (Stornorechnung, Gutschrift) in der Schreibweise
# „Wartekonto an Debitoren“ (``Database.receivable_reversal_ids``). Gebucht ist ein positiver Betrag (bei Umbuchungen heißt positiv: Konto im Soll) –
# grün und mit Haken läse er sich wie ein Geldeingang. Die Liste zeigt ihn deshalb wie die Forderung ohne Haken und Farbe und mit Minuszeichen;
# gespeichert bleibt er, wie er ist: Die Maske zeigt den gebuchten Betrag, und der Betragsfilter der Liste rechnet mit ihm (``data-amount``).
# Fester Text, wird beim Ausgeben maskiert.
REVERSAL_HINT = ('Stornorechnung oder Gutschrift: Sie nimmt die Forderung an den Kunden zurück – kein Geldabgang und keine Ausgabe. Gebucht ist die '
                 'Umbuchung mit positivem Betrag; die Liste zeigt ihn mit Minuszeichen.')


# Die Zeile eines Zahlungssatzes (Marke ``invoice_payment``) im Buchungssatz-Editor: Der Hinweis unter dem Text und der Titel des ✕ (feste Sätze, werden beim Ausgeben maskiert).
# Der Editor schreibt so einen Satz nie (``handlers._plan_split_rows``); das ✕ entfernt die ganze Zuordnung.
SPLIT_LOCKED_HINT = 'Rechnungszahlung – hier nicht änderbar'
SPLIT_LOCKED_REMOVE_TITLE = 'Zuordnung der Zahlung entfernen – alle Sätze dieser Zahlung gehen mit'
# Die Rückfrage, die das ✕ einer gesperrten Zeile stellt (``appConfirm``): Erst nach der Bestätigung verschwindet die Zeile. Sie steht als JSON im Skript des Editors (``SPLIT_LOCKED_CONFIRM``).
SPLIT_LOCKED_REMOVE_CONFIRM = 'Beim Speichern wird die ganze Zuordnung dieser Zahlung entfernt.'


# Hinweistext am Abzeichen einer Bankbewegung über 0,00 € ohne Buchungssatz (seit 2.8.4): Es gibt nichts zu verbuchen, sie gilt nicht als offen.
ZERO_MOVEMENT_HINT = 'Bankbewegung über 0,00 €: Es gibt nichts zu verbuchen.'


def is_zero_movement(amount):
    """Ob der Betrag einer Bankbewegung genau 0 ist – eine solche Bewegung ohne Buchungssatz gilt nicht als offen. Kein Betrag (``None``) und Text
    sind keine 0 (wie in der Zählung des Dashboards: ``Amount IS NOT 0``)."""
    return amount is not None and not isinstance(amount, (str, bytes)) and amount == 0


def _zero_movement_badge():
    """Das graue Abzeichen einer Bankbewegung über 0,00 € ohne Buchungssatz (fester Text, maskiert)."""
    return f"<span class='badge bg-gray' title='{_attr(ZERO_MOVEMENT_HINT)}'>0,00</span>"


# Hinweistexte zu „wartet“ (ein eigenständiger Satz, den EÜR und Dashboard erst unter seiner Bankbewegung zählen, ``StandalonePayment.waits``; in der Liste und unter dem
# Feld der Maske) und „Konto fehlt“ (eine Bankbewegung ohne Bankkonto). Sie nennen den Weg; feste Texte, werden beim Ausgeben maskiert.
WAITING_HINT = 'Zählt erst mit Bankkonto in EÜR und Dashboard.'
WAITING_FOR_MOVEMENT_HINT = 'Zählt erst unter ihrer Bankbewegung in EÜR und Dashboard: dort „vorhandene Buchung zuordnen“ wählen.'
MISSING_ACCOUNT_HINT = 'Zählt nicht in EÜR und Dashboard: Dieser Bankbewegung fehlt das Bankkonto.'
# „Konto fehlt“ an einem Buchungssatz (``matching.lacks_purpose``), und der Hinweis unter dem Gegenkonto einer Umbuchung in der Maske.
INCOMPLETE_ENTRY_HINT = 'Dieser Buchung fehlt ein Konto: bitte öffnen und wählen.'
TRANSFER_SIDES_HINT = 'Umbuchung: Bei positivem Betrag steht das SKR-Konto im Soll, das Gegenkonto im Haben.'


#: Der grüne Haken eines vollständigen Buchungssatzes
BOOKED_BADGE = "<span class='badge bg-green' title='Buchung vollständig gebucht'>✓</span>"


def _waiting_hint(payment):
    """Was einem Satz aus ``Database.standalone_payments`` fehlt, der noch nicht zählt."""
    return WAITING_HINT if payment.money_coa_id is None else WAITING_FOR_MOVEMENT_HINT


def _waiting_badge(payment):
    """Das orange Abzeichen „wartet“ (fester Text, maskiert)."""
    return f"<span class='badge bg-orange' title='{_attr(_waiting_hint(payment))}'>wartet</span>"


def _missing_account_badge(hint=MISSING_ACCOUNT_HINT):
    """Das orange Abzeichen „Konto fehlt“ einer Bankbewegung ohne Bankkonto, mit ``INCOMPLETE_ENTRY_HINT`` das eines Buchungssatzes (fester Text, maskiert)."""
    return f"<span class='badge bg-orange' title='{_attr(hint)}'>Konto fehlt</span>"


def _account_cell(db, booking, accounts, coa_labels, prefill):
    """Die Zelle „Bankkonto“ der Buchungsmaske – ``None``, wenn die Buchung kein Bankkonto hat und keines braucht (Umbuchung, Forderung, AfA …): Dann zeigt die
    Maske die Zeile nicht, und der Server lässt alles, wie es ist (``handle_add_transaction``).

    Nichts ist still vorgewählt, was nicht gespeichert ist: Eine neue Buchung verlangt die Wahl – auch die, dass sie noch kein Konto hat (``NO_ACCOUNT``) –, eine
    Bankbewegung ohne Konto ebenso. ``booking``: die Zeile der Buchung oder ``None`` für eine neue."""
    def select(selected, *first, required=True):
        """Die Auswahl: ``first`` – ``(Wert, Text)`` vor den Konten –, gewählt ist ``selected``, sonst wie immer der erste Eintrag."""
        choices = [*first, *((row[0], str(row[1] or '')) for row in accounts)]
        options = ''.join(f'<option value="{_attr(value)}"{" selected" if value == selected else ""}>{_html.escape(label)}</option>' for value, label in choices)
        return f'<select name="account"{" required" if required else ""}>{options}</select>'

    names = {row[0]: str(row[1] or '') for row in accounts}
    please = ('', '-- bitte wählen --')
    without = (NO_ACCOUNT, 'ohne Bankkonto – zählt noch nicht')
    if booking is None:
        return select(prefill.get('account_id'), please) if prefill else select(None, please, without)
    if booking[17] == 'bank':                                                       # 17 = BookingType, 4 = Account_ID
        return select(booking[4]) if booking[4] in names else select(None, please)
    if booking[18] is not None:                                                     # 18 = ParentBooking_ID: Es gilt das Konto der Bankbewegung
        movement = db.get_booking_by_id(booking[18])
        link = f'<a href="/transactions/edit?id={int(booking[18])}">Bankbewegung vom {_html.escape(german_date(str(movement[1])))}</a>' if movement else ''
        return ' – '.join(filter(None, (_html.escape(names.get(movement[4], '') if movement else ''), link)))
    payment = db.standalone_payments([booking[0]]).get(booking[0])
    if payment is None:
        return None
    if payment.account_id is not None:
        cell = select(payment.account_id)
    elif payment.money_coa_id is not None:                                          # etwa das Verrechnungskonto 1460
        cell = select('', ('', f'{coa_labels.get(payment.money_coa_id, "")} (kein eigenes Bankkonto)'), required=False)
    else:
        cell = select(NO_ACCOUNT, without)
    return cell + (f'<div class="hint">{_html.escape(_waiting_hint(payment))}</div>' if payment.waits else '')


def _reversal_badge():
    """Das graue Abzeichen „Storno“ – für die Rücknahme einer Forderung als Einzelzeile, als Gruppe und als Kindzeile (fester Text, maskiert)."""
    return f"<span class='badge bg-gray' title='{_attr(REVERSAL_HINT)}'>Storno</span>"


def sides_title(stored_form, coa_id, counter_coa_id, amount, labels, liquid_coa_ids) -> str:
    """Der Hinweistext der Zelle „SKR“ in der Liste: beide Konten eines Satzes als „Soll an Haben“ – die Zelle selbst zeigt nur das Feld „Konto“.

    Gelesen wie im Export des Buchungsstapels und in der Summen- und Saldenliste (``matching.ledger_form``, ``matching.coa_in_soll``): keine eigene
    Lesart. ``labels``: ``{COA-ID: 'Nummer Name'}``, roh – maskiert wird beim Ausgeben; ``liquid_coa_ids``: die Zahlungskonten
    (``Database.get_payment_coa_ids``), nur für eine Zeile ohne gespeicherte Form. Leer, wenn eine Seite fehlt, ein Konto unbekannt ist oder der
    Betrag keine Zahl ist: Dann steht kein Hinweis da – nichts wird geraten."""
    if not coa_id or not counter_coa_id or coa_id not in labels or counter_coa_id not in labels:
        return ''
    if isinstance(amount, bool) or not isinstance(amount, (int, float, Decimal)) or amount != amount:
        return ''
    _form, side = ledger_form(stored_form, coa_id, counter_coa_id, liquid_coa_ids)
    soll, haben = (coa_id, counter_coa_id) if coa_in_soll(amount >= 0, side) else (counter_coa_id, coa_id)
    return f'{labels[soll]} an {labels[haben]}'


def _skr_cell(number, title) -> str:
    """Die Zelle „SKR“: die (schon maskierte) Kontonummer, mit dem Hinweistext „Soll an Haben“, wenn es einen gibt (wird hier maskiert)."""
    return f"<td title='{_attr(title)}'>{number}</td>" if title else f"<td>{number}</td>"


def _search_text(own, bookings, column):
    """Was die Suche der Liste zu einer Zeile liest: den Wert der Bewegung (``own``) und die ihrer Sätze (``bookings``, Spalte ``column``; hier maskiert). Der eine Satz
    einer Bewegung trägt meist denselben – dann steht er nur einmal da."""
    values = [value for value in (own, *(booking[column] for booking in bookings)) if value]
    return _attr(' '.join(dict.fromkeys(values) if len(bookings) == 1 else values))


def _delete_icon(booking, invoice_numbers, rows=()):
    """Der Papierkorb einer Buchung der Liste. Die Rückfrage (``data-ask``) nennt, was mit ihr geht (``Database.delete_transaction``): mehrere Sätze einer Bankbewegung (``rows``)
    und die Zuordnung zu Rechnungen (``Database.invoice_numbers_by_booking``) – die der Bewegung und ihrer Sätze; an einem Satz der Zahlung (Marke) die ganze zu seiner Rechnung."""
    payment_row = booking[19] == PAYMENT_MARK and booking[18] is not None               # 19 = Status, 18 = ParentBooking_ID
    if payment_row:
        numbers = [number for number in invoice_numbers.get(booking[18], ()) if number == booking[16]]                  # 16 = DocumentNumber
    else:
        numbers = list(dict.fromkeys(number for row in (booking, *rows) for number in invoice_numbers.get(row[0], ())))
    question = f'Buchung #{booking[0]}' + (f' mit {len(rows)} Buchungssätzen' if len(rows) > 1 else '') + ' wirklich löschen?'
    if numbers:                                                                         # freier Text
        question += (f" Die {'ganze ' if payment_row else ''}Zuordnung {'zur Rechnung' if len(numbers) == 1 else 'zu den Rechnungen'} {', '.join(numbers)} entfällt.")
    return f" <a href='#' class='action-icon delete-icon' title='Löschen' data-id='{booking[0]}' data-ask='{_attr(question)}'>&#128465;</a>"


def _edit_icon(booking_id, title='Bearbeiten'):
    """Der Stift einer Zeile: ein Verweis auf die Maske. Das Skript der Liste tauscht nur den rechten Bereich (``openEditForm``)."""
    return f" <a href='/transactions/edit?id={booking_id}' class='action-icon' title='{title}'>&#9998;</a>"


# ── Die Zeilen der Liste ─────────────────────────────────────────────────────
# Eine Liste hat schnell tausend Zeilen. Eine Zeile trägt darum nur, was ihre Zellen nicht schon zeigen: Die Suche liest die Zellen, und Klick und Hinweistext einer gekürzten
# Zelle übernimmt EIN Hörer an der Tabelle (das Skript am Ende der Seite).

#: Vor den Teilbuchungen aller Zeilen am Ende der Tabelle, danach steht ``</script>``. Sie sind fertiges HTML, für den Browser aber nur Text: Erst beim Aufklappen werden Zeilen
#: daraus (``toggleGroup``). Kein Wert kann den Text beenden – in jedem ist ``<`` maskiert. Ein Text je Zeile bremste: An jedem ``</script>`` hält der Browser beim Lesen an.
CHILD_ROWS = "<script type='text/html'>"

#: Das Zeichen, an dem eine Zeile auf- und zuklappt
_TOGGLE = "<span class='split-toggle-icon'>▶</span>"


def _row_start(row_class, account_id, amount, search, shown, group_id=None, title=''):
    """Der Anfang einer Zeile mit dem, was Filter und Suche über sie wissen müssen (``filterTransactions``). ``search``: Empfänger und Text, wie die Suche sie liest, ``shown``: wie
    die Zellen sie zeigen (beide maskiert) – ein Attribut gibt es nur, wo sie sich unterscheiden. ``group_id``: Die Zeile hat Teilbuchungen."""
    group = f" data-group-id='{group_id}'" if group_id is not None else ''
    more = ''.join(f" data-{name}='{text}'" for name, text, cell in zip(('recipient', 'text'), search, shown) if text != cell)
    return f"<tr class='{row_class}'{group} data-account-id='{_attr(account_id)}' data-amount='{amount}'{more}" + (f" title='{title}'>" if title else '>')


def _cells(date, recipient, text, amount, currency, rate, account, skr, docnr, actions, amount_style='', date_class=''):
    """Die zehn Zellen einer Zeile und ihr Ende. Alles ist schon maskiert; ``skr`` ist die ganze Zelle (``_skr_cell``)."""
    return (f"<td{date_class}>{date}</td><td>{recipient}</td><td>{text}</td><td{amount_style}>{amount}</td><td>{currency}</td><td>{rate}</td><td>{account}</td>{skr}"
            f"<td>{docnr}</td><td>{actions}</td></tr>")


def attach_reversals(bookings, reversal_ids):
    """Die Rücknahmen einer Forderung (``reversal_ids``) in der Liste unter die Bankbewegung stellen, zu der sie gehören – NUR Anzeige.

    ``bookings`` ist die flache Liste von ``Database.fetch_bookings_grouped`` (eine Bewegung, gleich danach ihre Kindzeilen). Eine Rücknahme – als
    Einzelzeile oder als Gruppe aus lauter Rücknahmen – wandert unter die Bankbewegung, die einen Satz mit derselben Beleg-Nr. trägt, wenn es in der
    Liste GENAU EINE solche Bewegung gibt: Sie steht dann als weitere Kindzeile dort (``group_id`` der Bewegung) und nicht mehr für sich. Gibt es
    keine oder mehrere, bleibt sie, wo sie ist – nichts wird geraten.

    Gespeichert ändert sich nichts (kein ``ParentBooking_ID``). Die Bewegung führt die angehängten Zeilen getrennt von ihren Kindern
    (``item['attached']``): Ihr Status und ihre Summe rechnen ohne sie. Liefert eine neue Liste; die Einträge der Bewegungen werden kopiert."""
    if not reversal_ids:
        return bookings

    def number_of(booking):
        return str(booking[16] or '').strip() if len(booking) > 16 else ''

    movements = {}                                   # Beleg-Nr. -> IDs der Bankbewegungen, die einen Satz mit ihr tragen
    for item in bookings:
        if item['type'] == 'bank':
            for child in item.get('children', ()):
                number = number_of(child['booking'])
                if number:
                    movements.setdefault(number, set()).add(item['booking'][0])

    attached = {}                                    # ID der Bankbewegung -> angehängte Sätze, in der Reihenfolge der Liste
    moved = set()                                    # die Einträge (``id``), die nicht mehr für sich stehen: Einzelzeile, Gruppe und ihre Kindzeilen
    for item in bookings:
        if item['type'] == 'normal' and item['booking'][0] in reversal_ids:
            members = [item['booking']]
        elif item['type'] == 'group' and item.get('children') and all(child['booking'][0] in reversal_ids for child in item['children']):
            members = [child['booking'] for child in item['children']]
        else:
            continue
        numbers = {number_of(booking) for booking in members}
        targets = movements.get(next(iter(numbers)), ()) if len(numbers) == 1 else ()
        if len(targets) != 1:
            continue
        attached.setdefault(next(iter(targets)), []).extend(members)
        moved.add(id(item))
        moved.update(id(child) for child in item.get('children', ()))

    if not attached:
        return bookings
    result = []
    for item in bookings:
        if id(item) in moved:
            continue
        extra = attached.get(item['booking'][0]) if item['type'] == 'bank' else None
        if not extra:
            result.append(item)
            continue
        children = item.get('children', [])
        result.append({**item, 'attached': extra})
        # Die Kindzeilen der Bewegung folgen ihr in der flachen Liste unmittelbar: Sie werden hier übersprungen und mit den angehängten neu eingereiht
        moved.update(id(child) for child in children)
        result.extend(children)
        result.extend({'type': 'child', 'group_id': f"b{item['booking'][0]}", 'date': booking[1] or '', 'booking': booking} for booking in extra)
    return result


def _receivable_badge():
    """Das graue Abzeichen „Forderung“ – für die Einzelzeile, die Gruppe von Forderungen und ihre Kindzeilen EIN Element mit EINEM Hinweistext (maskiert)."""
    return f"<span class='badge bg-gray' title='{_attr(RECEIVABLE_HINT)}'>Forderung</span>"


# Die festen Texte des Knopfs „Als Buchungssatz“ (``TX_PROPOSE``); ein Wert aus der Datenbank steht nie darin.
PROPOSE_TEXTS = {
    'hasRows': REFUSE_HAS_ROWS, 'hidden': HINT_ACCOUNT_HIDDEN, 'busy': 'Vorschlag wird gelesen …', 'button': 'Als Buchungssatz',
    'title': 'Aus der Lesung eine Zeile im Buchungssatz-Editor vorbefüllen (speichert nicht)',
}


def _receipt_links_block(db, booking_id, propose=False):
    """Der Abschnitt „Belege“ der Maske einer vorhandenen Buchung: die verknüpften Belege (Ansehen, Herunterladen, Lösen), eine Suche
    nach Belegen zum Zuordnen. Er steht NACH dem Formular – kein Feld darin hat einen Namen, das Speichern der Maske schreibt ihn
    nie mit; die Tabellen baut das Skript (``static/js/booking_receipts.js``).

    ``propose``: die Maske einer Bankbewegung (nur sie hat den Editor). Dann bekommt das Skript die festen Texte des Knopfs „Als Buchungssatz“
    (``PROPOSE_TEXTS``), sonst gibt es keinen Knopf."""
    return (
        f'<h3>Belege</h3><div id="txReceipts" data-booking="{int(booking_id)}"></div>'
        '<div class="rowWithObjects">'
        f'<input type="search" id="txReceiptQuery" maxlength="{SEARCH_MAX_LENGTH}" placeholder="Nummer, Dateiname oder Info" '
        f'{on("keydown", "txReceiptKey", EVENT)}>'
        f'<button type="button" class="coloredButton btn-sm bg-blue" {on("click", "txReceiptSearch")}>Beleg suchen</button>'
        '</div>'
        '<div id="txReceiptResults"></div>'
        + script('links') + script('booking_receipts', id=int(booking_id), receipts=linked_documents(db, booking_id), propose=PROPOSE_TEXTS if propose else None))


def invoice_option_label(number, name, due):
    """Der Text einer offenen Rechnung in der Auswahl „Rechnung“ der Maske: Nummer, Kunde, offener Betrag (Euro). Roh – wer ihn ausgibt, maskiert ihn."""
    return f"{number} — {name} — offen {fmt_eur(due)}"


# ── Zahlungseingänge zu offenen Rechnungen (der Kasten über der Buchungsliste, seit 2.8.1) ───────────────────────────────────────────
PAY_SUGGEST_LIMIT = 20          # so viele Zeilen zeigt der Kasten höchstens; darunter „… und n weitere“
PAY_BADGE_LIMIT = 500           # so viele Paare liest die Übersicht je Seite höchstens – EINMAL, für den Kasten (davon die ersten ``PAY_SUGGEST_LIMIT``) und für die Abzeichen der Liste
PAY_FAILED = 'Die Zahlung konnte nicht zugeordnet werden.'
PAY_CERTAIN_MIN = 2             # ab so vielen eindeutigen Zeilen im Kasten steht der Knopf „Alle eindeutigen zuordnen“
PAY_PURPOSE_LIMIT = 300         # so viele Zeichen des Verwendungszwecks stehen höchstens als ``title`` an der Zelle des Auftraggebers

# Der Knopf „Mit Skonto zuordnen“ und seine Erklärung: ein fester Satz (``title``), nichts davon kommt aus der Datenbank
PAY_SKONTO_BUTTON = 'Mit Skonto zuordnen'
PAY_SKONTO_TITLE = 'Ordnet den Zahlungseingang zu und bucht den Rest der Rechnung als Skonto aus'
PAY_SKONTO_HINT = ' „Mit Skonto zuordnen“ bucht den Rest der Rechnung als Skonto aus.'
# Der Sammelknopf (ab ``PAY_CERTAIN_MIN`` eindeutigen Zeilen im Kasten, ``db.payment_matching.is_certain``) und sein Satz im Hinweis – feste Sätze
PAY_CERTAIN_BUTTON = 'Alle eindeutigen zuordnen'
PAY_CERTAIN_HINT = ' Eindeutig: Rechnungsnummer im Verwendungszweck und Betrag stimmt.'
# Das Abzeichen „Rechnung?“ an einer offenen Bankbewegung der Liste, zu der die Übersicht eine Rechnung vorschlägt: der Titel nennt ihre Nummer (maskiert)
PAY_BADGE_TEXT = 'Rechnung?'
PAY_BADGE_TITLE = 'Passt zur offenen Rechnung '


def _payment_overview(db):
    """Die Übersicht der Zahlungsvorschläge für die Seite *Buchungen* (``Database.suggest_invoice_payments``): EINMAL je Seite gelesen und von zwei Stellen gebraucht – dem Kasten
    (``_payment_suggestions_html``) und den Abzeichen der Liste –, höchstens ``PAY_BADGE_LIMIT`` Paare. ``None``, wenn die Abfrage scheitert: Dann gibt es weder Kasten noch Abzeichen, und die
    Seite steht (der volle Fehler nur im Server-Log)."""
    try:
        return db.suggest_invoice_payments(PAY_BADGE_LIMIT)
    except Exception:                               # die Seite hängt nicht an den Vorschlägen
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log
        return None


def _invoice_hint_badge(invoice):
    """Das blaue Abzeichen „Rechnung?“ an einer offenen Bankbewegung, zu der die Übersicht die offene Rechnung ``invoice`` (``dict`` der Übersicht) vorschlägt – nur ein Hinweis; zugeordnet wird allein
    auf Klick (im Kasten oder in der Maske). Die Nummer im Titel ist maskiert."""
    return f"<span class='badge bg-blue' title='{_attr(PAY_BADGE_TITLE + str(invoice['number'] or invoice['id']))}'>{_html.escape(PAY_BADGE_TEXT)}</span>"


def _payment_suggestions_html(overview):
    """Der Inhalt des Kastens „Zahlungseingänge zu offenen Rechnungen“ aus der Übersicht (``_payment_overview``): je Vorschlag eine Zeile – Datum und Auftraggeber
    der Bewegung, ihr freier Betrag, die Rechnung (die Nummer als Link), ihr Kunde und offener Betrag, die Begründung, „Zuordnen“ –, höchstens
    ``PAY_SUGGEST_LIMIT`` Zeilen, darunter „… und n weitere“. Leer, wenn es keine Vorschläge gibt oder die Abfrage scheiterte (``None``; dann gibt es auch keinen Kasten). Jeder Wert aus der
    Datenbank ist maskiert, die IDs stehen nur als Zahl. Es wird nur vorgeschlagen; zugeordnet wird erst mit dem Klick.

    Jede Zeile trägt ``data-invoice`` und ``data-booking`` (die IDs als Zahl) und ``data-amount`` (der freie Betrag der Bewegung, ``format_plain``: der Wert, den ``POST /invoice/link-payment`` als ``amount_paid`` liest),
    eine eindeutige (``db.payment_matching.is_certain``) zusätzlich ``data-certain="1"``. Stehen mindestens
    ``PAY_CERTAIN_MIN`` eindeutige Zeilen im Kasten, steht über der Tabelle der Knopf „Alle eindeutigen zuordnen (n)“ (``payAssignAll``) und im Hinweis ein Satz dazu."""
    if overview is None or not overview.items:
        return ''

    def esc(value):
        return _html.escape(str(value), quote=True)

    shown = overview.items[:PAY_SUGGEST_LIMIT]
    rows, with_skonto, certain_rows = '', False, 0
    for suggestion, movement, invoice in shown:
        # Bei einem Betrag nach Abzug des Skontos daneben der Knopf, der das Skonto ausbucht – der Klick darauf ist die Entscheidung, „Zuordnen“ bleibt die Teilzahlung wie bisher
        skonto_button = ''
        if suggestion.skonto:
            with_skonto = True
            skonto_button = (f' <button type="button" class="coloredButton btn-sm bg-blue" title="{esc(PAY_SKONTO_TITLE)}" '
                             f'{on("click", "payAssign", int(invoice["id"]), int(movement["id"]), THIS, True)}>{esc(PAY_SKONTO_BUTTON)}</button>')
        certain = is_certain(suggestion)
        certain_rows += certain
        certain_attribute = ' data-certain="1"' if certain else ''
        # Der Verwendungszweck der Bewegung steht als ``title`` an der Zelle des Auftraggebers (maskiert, höchstens ``PAY_PURPOSE_LIMIT`` Zeichen); ohne Text gibt es keinen ``title``
        purpose = str(movement.get('text') or '')[:PAY_PURPOSE_LIMIT]
        purpose_attribute = f' title="{esc(purpose)}"' if purpose.strip() else ''
        rows += (
            f'<tr data-invoice="{int(invoice["id"])}" data-booking="{int(movement["id"])}" data-amount="{format_plain(movement["amount_minor"])}"{certain_attribute}>'
            f'<td>{esc(movement["date"] or "–")}</td><td{purpose_attribute}>{esc(movement["recipient"] or "")}</td>'
            f'<td class="num">{esc(fmt_eur(from_minor(movement["amount_minor"])))}</td>'
            f'<td><a href="/invoice/edit?id={int(invoice["id"])}">{esc(invoice["number"] or invoice["id"])}</a></td>'
            f'<td>{esc(invoice["label"])}</td><td class="num">{esc(fmt_eur(from_minor(invoice["open_minor"])))}</td>'
            f'<td>{esc(reason_text(suggestion))}</td>'
            f'<td><button type="button" class="coloredButton btn-sm bg-green" title="Ordnet den Zahlungseingang dieser Rechnung zu" '
            f'{on("click", "payAssign", int(invoice["id"]), int(movement["id"]), THIS)}>Zuordnen</button>{skonto_button}</td></tr>\n')
    more = len(overview.items) - len(shown) + overview.more
    more = f'<p class="hint">… und {int(more)} weitere</p>\n' if more else ''
    with_all = certain_rows >= PAY_CERTAIN_MIN
    all_button = (f'<p><button type="button" class="coloredButton btn-sm bg-green" {on("click", "payAssignAll", THIS)}>{esc(PAY_CERTAIN_BUTTON)} ({certain_rows})</button></p>\n'
                  if with_all else '')
    return ('<div class="rectRounded">\n'
            '<h3>Zahlungseingänge zu offenen Rechnungen</h3>\n'
            '<p class="hint">Vorschläge aus allen Zeiträumen, nicht nur aus dem gewählten. Zugeordnet wird erst mit „Zuordnen“.'
            f'{esc(PAY_SKONTO_HINT) if with_skonto else ""}{esc(PAY_CERTAIN_HINT) if with_all else ""}</p>\n'
            f'{all_button}'
            '<table class="refundTable">\n'
            '<tr><th>Datum</th><th>Auftraggeber</th><th class="num">Betrag (frei)</th><th>Rechnung</th><th>Kunde</th>'
            '<th class="num">offen</th><th>Begründung</th><th></th></tr>\n'
            f'{rows}</table>\n{more}</div>\n')


# Spaltenindizes in Bookings (SELECT *):
# [0]  ID            [1]  DateBooking   [2]  DateTax       [3]  (unbenutzt)
# [4]  Account_ID    [5]  ForeignBankAccount               [6]  RecipientClient
# [7]  Contact_ID    [8]  COA_ID        [9]  CounterCOA_ID [10] Category_ID
# [11] Amount        [12] Currency      [13] TaxRate        [14] TaxAmount
# [15] Text          [16] DocumentNumber


def PageTransactions(db: Database, edit_transaction_id=None, date_from=None, date_to=None,
                     from_invoice=None, revenue_coa_id=None, err=None, form_only=False):
    """Generate transactions page with edit functionality.

    from_invoice: Rechnungs-ID – belegt die Eingabemaske als Zahlungs-Buchung
    zu dieser Rechnung vor (todo #2); Nutzer ergänzt nur Datum + Bankkonto – und, wenn für den
    Steuersatz der Rechnung kein Erlöskonto hinterlegt ist, das Erlöskonto (``revenue_coa_id``
    ist dann die Vorwahl, z. B. von der Rechnungsseite).
    err: Grund, warum eine Aktion der Liste abgelehnt wurde (Löschen einer Buchung, ``/transactions/delete``), oder was nach dem Speichern noch offen ist
    (``msg=``, ``handlers.PAYMENT_NOT_ASSIGNED``); Klartext aus der Adresse, nur als JSON im Skriptblock und per ``appMsg`` angezeigt.
    form_only: Die Seite endet nach dem rechten Bereich – der Stift tauscht nur ihn (``pages.form_part``), und die Liste ist das Teure an ihr.
    """
    # Header2: Konten als kompaktes Dropdown (treibt weiter die clientseitige
    # filterTransactions-Logik) + Such-/Waehrungs-/Betrags-Filter daneben.
    accounts = db.fetch_accounts()
    account_checkboxes = (
        '<div><label><input type="checkbox" id="account_all" checked '
        f'{on("change", "toggleAllAccounts")}> <strong>Alle</strong></label></div>'
        '<hr style="margin:5px 0;border:none;border-top:1px solid #888;">'
    )
    for account in accounts:
        account_id = account[0]
        account_name = _html.escape(str(account[1] or ''))
        account_iban = _html.escape(str(account[3] or ''))  # fuer Filterung
        account_checkboxes += (
            f'<div><label><input type="checkbox" id="account_{account_id}" '
            f'name="account_{account_id}" data-iban="{account_iban}" checked '
            f'{on("change", "syncAllAccountsAndFilter")}> {account_name}</label></div>'
        )

    # Panel als Overlay per Inline-Style (cache-unabhängig: erscheint über dem
    # Seiteninhalt, statt eine 2. Header-Zeile zu erzeugen). Hintergrund/Padding
    # kommen aus der bereits vorhandenen Klasse rectRounded.
    header2_content = f'''<div class="rowWithObjects">
        <div style="position:relative; display:inline-block;">
            <button type="button" id="acctMenuBtn" {on('click', 'toggleAcctMenu', EVENT)}>🏦 Konten <span id="acctMenuLabel">(alle)</span> ▾</button>
            <div class="rectRounded" id="acctMenuPanel" style="display:none; position:absolute; top:100%; left:0; z-index:50; min-width:220px; max-height:340px; overflow-y:auto; white-space:nowrap; box-shadow:0 2px 8px rgba(0,0,0,.25);">{account_checkboxes}</div>
        </div>
        <div>🔍 <input type="text" id="txSearch" placeholder="Empfänger / Verwendungszweck" {on('input', 'filterTransactions')} style="width: 240px;"></div>
        <div><button type="button" id="rowModeBtn" {on('click', 'toggleRowMode')} title="Textanzeige umschalten: Kompakt (eine Zeile mit …) oder Voll (Text bricht um)">▤ Kompakt</button></div>
        <div>
            <label>Währung:</label>
            <select id="currencyFilter" {on('change', 'filterTransactions')}>
                <option value="" selected>Alle</option>
                <option value="EUR">EUR</option>
                <option value="USD">USD</option>
                <option value="GBP">GBP</option>
                <option value="CHF">CHF</option>
            </select>
        </div>
        <div>
            <label>Min. Betrag:</label> <input type="number" step="0.01" class="noButtons" id="minAmount" {on('change', 'filterTransactions')} style="width: 80px;">
            <label>Max. Betrag:</label> <input type="number" step="0.01" class="noButtons" id="maxAmount" {on('change', 'filterTransactions')} style="width: 80px;">
        </div>
    </div>'''

    s = Header1('transactions')
    s+= Header2(header2_content)

    # Header3: zentraler Zeitraum-Filter (Von/Bis + Jahr + Monat)
    s+= Header3(period_filter_widget(date_from, date_to, '/transactions'))

    # Load transaction for editing if ID provided
    edit_trans = None
    edit_recipient = ""
    edit_text = ""
    # Eine neue Maske legt einmal an, die einer vorhandenen Buchung nennt den Stand, den sie zeigt – gelesen vor allem, was sie anzeigt (``masks.state_field``)
    mask_field = masks.id_field()
    if edit_transaction_id:
        booking_state = db.booking_state(edit_transaction_id)
        edit_trans = db.get_booking_by_id(edit_transaction_id)
        if edit_trans:
            mask_field = masks.state_field(booking_state)
            edit_recipient = _html.escape(split_line_text(edit_trans[6]))  # RecipientClient
            edit_text = _html.escape(edit_trans[15] or "")      # Text

            # Für Bank-Buchungen: verknüpfte Entry-Daten laden.
            # Kontierung, Steuer und Beleg-Nr. werden NICHT mehr aus dem Kind
            # übernommen – sie stehen im Buchungssatz-Editor bzw. gehören der
            # Bankbewegung selbst (sonst erbte die Bank-Beleg-Nr. das Suffix
            # einer Teilbuchung und der nächste Vorschlag hieße _A_B).
            if edit_trans[17] == 'bank':  # BookingType
                entry_data = db.get_linked_entry_for_bank(edit_transaction_id)
                if entry_data:
                    edit_trans = list(edit_trans)
                    if not edit_trans[7]:   edit_trans[7]  = entry_data[5]  # Contact_ID
                    if not edit_trans[10]:  edit_trans[10] = entry_data[6]  # Category_ID
                    edit_trans = tuple(edit_trans)

    # Vorbelegung aus einer Rechnung (todo #2): "Zahlung verbuchen" öffnet
    # /transactions?from_invoice=<id>. Nur für zahlbare Rechnungen (versendet, kein Angebot,
    # nicht bezahlt/storniert) mit Restbetrag > 0. Erlöskonto und Steuer bietet die Maske nicht
    # an: Die Kontierung ergibt sich aus der Rechnung (Database.assign_invoice_payment).
    prefill = {}
    if from_invoice and not edit_trans:
        inv = db.get_document(from_invoice, 'invoice')
        if inv and inv[InvoiceCol.STATUS] in PAYABLE_STATUSES:
            due = inv[39] if inv[39] is not None else (inv[38] or 0)
            if due > 0:
                prefill = {
                    'invoice_id': inv[0],
                    'invoice_number': inv[1] or '',
                    'recipient': inv[15] or inv[14] or '',
                    'contact_id': inv[13],
                    'amount': f"{due:.2f}",
                    'account_id': inv[30],          # BankAccountId
                    'document_nr': inv[1] or '',
                    'text': f"Zahlung Rechnung {inv[1] or ''}".strip(),
                    'revenue_choice': revenue_coa_choice(db, inv[35], selected=revenue_coa_id,
                                                         mixed=has_mixed_rates(inv[InvoiceCol.MIXED_TAX_RATES]),
                                                         entry=db.invoice_entry_accounts(inv[0])),
                }
                edit_recipient = _html.escape(prefill['recipient'])
                edit_text = _html.escape(prefill['text'])

    # Buchungssatz-Editor: Bankbewegungen kontieren ihre Sätze in einer eigenen
    # Tabelle (Split anlegen/auflösen), nicht mehr über die Felder oben.
    is_bank_form = bool(edit_trans and edit_trans[17] == 'bank')
    bank_coa_ids = db.get_bank_coa_ids()
    account_coas = db.get_account_coa_sets()
    split_rows = []
    adopt_candidates = []
    hidden_effect = 0.0            # Wirkung der im Editor ausgeblendeten Spiegel-Sätze auf das Konto der Bewegung (Euro)
    if is_bank_form:
        # Bestehende, noch keiner Bankbewegung zugeordnete Buchungen: können
        # per ID zugeordnet werden (Sammelüberweisung mehrerer Rechnungen mit
        # je eigener Beleg-Nr. – dafür taugt keine Beleg-Klammer).
        adopt_candidates = db.get_unlinked_entry_bookings(
            around_date=edit_trans[1], limit=50, account_id=edit_trans[4], amount=edit_trans[11] or 0)
        parent_coas = account_coas.get(edit_trans[4])      # SKR-Konto der Bankbewegung
        children = db.get_child_bookings_for_bank(edit_trans[0])
        # Importierte Sätze und AfA-Buchungen löst das Entfernen nur von der Bankbewegung
        detachable = db.detachable_split_rows([c[0] for c in children])
        # Die Sätze einer Rechnungszahlung (Marke) zeigt der Editor schreibgeschützt
        payment_rows = db.payment_row_ids([c[0] for c in children])
        # Geldtransit: Konten, auf die die Bewegung ihr Geld über einen Spiegel weiterreicht – ein Satz darüber zählt nicht noch einmal
        transit = settled_transit_coa_ids(((c[9], c[4], c[1], c[2]) for c in children), parent_coas, bank_coa_ids)
        for c in children:
            # Reine Doppik-Spiegel (beide Seiten eigene Bank-/Kassenkonten) gehören nicht in den
            # Editor – ein Spiegel mit 1460 schon. Was der ausgeblendete Spiegel auf dem Konto der Bewegung bewegt, zieht die
            # Summenzeile vom Betrag ab: Sonst stünde sein Betrag dort als Rest, obwohl die Prüfung die Bewegung aufgehen sieht.
            if is_mirror_row(c[9], c[1], c[2], bank_coa_ids):
                hidden_effect += float(bank_effect(c[9], c[4] or 0, c[1], c[2], parent_coas, bank_coa_ids))
                continue
            # Geldkonto vorne („Bank an 1460“, Form liquid_first): das Zweckkonto steht auf der
            # Gegenseite und gehört ins Kontofeld des Editors.
            purpose_coa = c[2] if purpose_in_counter(c[9], c[1], c[2], bank_coa_ids) else c[1]
            # Umbuchungen (4405→4400, Privatanteil 6805→2100) gehören zum
            # Beleg, bewegen aber kein Geld – sie zählen nicht in die Summe.
            nobank = not is_bank_effective(c[1], c[2], bank_coa_ids)
            split_rows.append({
                'id': c[0], 'coa_id': purpose_coa, 'amount': c[4],
                'tax_rate': c[5], 'tax_amount': c[6],
                'docnr': c[7] or '', 'text': c[8] or '',
                'detach': c[0] in detachable, 'locked': c[0] in payment_rows,
                'nobank': nobank, 'counter_coa_id': c[2] if nobank else None,
                # Was der Satz auf dem Konto der Bankbewegung bewegt, im Vergleich zum Betrag
                # (1, -1 oder 0): so rechnet der Editor wie die Prüfung auf dem Server
                'sign': bank_effect(c[9], 1, c[1], c[2], parent_coas, bank_coa_ids, transit),
            })

    # Rechnungs-Zuordnung: offene Rechnungen fürs Dropdown, bestehende
    # Zuordnungen der bearbeiteten Buchung für die Anzeige
    open_invoices = db.get_open_invoices()
    allocations = db.get_booking_allocations(edit_trans[0]) if edit_trans else []
    booking_free = db.get_booking_unallocated_amount(edit_trans[0]) if edit_trans else None

    # Get dropdown data (einmalig laden – Maps für Tabelle gleich mitbauen)
    customers    = db.fetch_contacts(contact_type='customer')
    coa_accounts = db.fetch_chart_of_accounts()
    coa_map      = {c[0]: _html.escape(str(c[2])) for c in coa_accounts}
    # Für den Hinweistext der Zelle „SKR“ („Soll an Haben“, ``sides_title``): Nummer und Name je Konto, roh, und die Zahlungskonten
    coa_labels   = {c[0]: f'{c[2]} {c[3] or ""}'.strip() for c in coa_accounts}
    liquid_coa_ids = db.get_payment_coa_ids()
    private_coa_ids = {c[0] for c in coa_accounts if 2100 <= c[2] < 2200}

    # Determine form title and button text
    form_title  = "Transaktion bearbeiten" if edit_trans else "Neue Transaktion"
    transaction_id = edit_trans[0] if edit_trans else 0

    # Ein Satz einer Rechnungszahlung (Marke) lässt sich in der Maske eines einzelnen Satzes nicht ändern (``handlers.PAYMENT_ROW_READONLY``, der Server lehnt ab): Die Seite zeigt den Satz als
    # Hinweis und lässt „Aktualisieren“ samt Vorschlag weg – „Abbrechen“ bleibt, das Löschen in der Liste auch.
    payment_row = bool(edit_trans and edit_trans[19] == PAYMENT_MARK)                    # 19 = Status
    row_note = f'<p class="warnColor">{_html.escape(PAYMENT_ROW_READONLY)}</p>' if payment_row else ''
    # Ebenso die Forderung, die die App zu einer Rechnung gebucht hat (``Database.check_receivable_change``). Passt sie nicht mehr zur Rechnung, nennt der Hinweis die richtigen
    # Werte, und „Aktualisieren“ bleibt: Genau die nimmt der Server an.
    receivable = db.receivable_of(edit_trans[0]) if edit_trans and not payment_row else None
    if receivable:
        note = (RECEIVABLE_WRONG.format(what=receivable.what, values=', '.join(receivable.wrong)) if receivable.wrong
                else RECEIVABLE_LOCKED.format(what=receivable.what, source=receivable.source))
        row_note = (f'<p class="warnColor">{_html.escape(note)}</p>'
                    f'<p><a href="/invoice/edit?id={int(receivable.invoice_id)}">Zur Rechnung</a></p>')
    read_only = payment_row or bool(receivable and not receivable.wrong)

    prefill_note = ''
    if prefill:
        prefill_note = (
            '<p class="successColor"><strong>Zahlung zu Rechnung '
            f'{_html.escape(str(prefill["invoice_number"]))}</strong> – wird beim '
            'Speichern automatisch verknüpft; bitte Buchungsdatum und '
            'Bankkonto/Kasse ergänzen. Die Kontierung (Erlöskonto, Umsatzsteuer) entsteht '
            'aus der Rechnung.</p>')

    # Formularzeile "Rechnung": Dropdown offener Rechnungen (todo #2). Eine bestehende
    # Buchung bekommt es nur als Bankbewegung mit Betrag > 0 und freiem Rest (nur
    # Zahlungseingänge lassen sich zuordnen); bestehende Zuordnungen werden angezeigt und nur
    # über die Rechnungsseite gelöst.
    allocated_ids = {a[1] for a in allocations}
    show_invoice_select = (not edit_trans) or (
        is_bank_form and (edit_trans[11] or 0) > 0 and booking_free is not None
        and booking_free > 0)
    # Vorschläge (Rechnungsnummer im Verwendungszweck, Betrag, Kunde) gibt es nur für eine vorhandene Bankbewegung mit freiem Rest: Für eine
    # neue Buchung und die Vorbelegung aus einer Rechnung (from_invoice) ändert sich nichts. Sie stehen in der Auswahl zuerst, danach die übrigen
    # wie bisher; gewählt bleibt „-- Keine Rechnung --“ – zugeordnet wird erst mit „Aktualisieren“.
    suggestions = []
    if edit_trans and show_invoice_select:
        try:
            suggestions = [(pair, sinv) for pair, sinv in db.suggest_invoices_for_booking(edit_trans[0])
                           if sinv['id'] not in allocated_ids]
        except Exception:                           # die Maske hängt nicht an den Vorschlägen
            traceback.print_exc()                   # der volle Fehler nur ins Server-Log
    suggested_ids = {sinv['id'] for _pair, sinv in suggestions}
    # Skonto (2.9.0): Das Skonto, das jede offene Rechnung vorsieht – wo sie eines zulässt, trägt ihre Option den offenen Betrag und das Skonto (``data-skonto-open``, ``data-skonto-limit``:
    # Euro im Punkt-Format), und das Skript der Maske zeigt den Haken „Rest … als Skonto ausbuchen“, sobald der Rest nach dem Betrag ins Skonto passt. Die Maske hängt nicht daran.
    skonto_limits = {}
    if show_invoice_select:
        try:
            skonto_limits = db.skonto_limits()
        except Exception:
            traceback.print_exc()                   # der volle Fehler nur ins Server-Log

    def skonto_attrs(invoice_id, open_minor):
        limit = skonto_limits.get(invoice_id)
        return f' data-skonto-open="{format_plain(open_minor)}" data-skonto-limit="{format_plain(limit)}"' if limit else ''
    invoice_options = ''
    for pair, sinv in suggestions:
        slabel = invoice_option_label(sinv['number'] or sinv['id'], sinv['label'], from_minor(sinv['open_minor']))
        invoice_options += (f'<option value="{int(sinv["id"])}"{skonto_attrs(sinv["id"], sinv["open_minor"])}>'
                            f'{_html.escape(f"{slabel} — Vorschlag: {reason_text(pair)}")}</option>')
    for oinv in open_invoices:
        if oinv[0] in allocated_ids or oinv[0] in suggested_ids:
            continue
        oinv_due = oinv[39] if oinv[39] is not None else (oinv[38] or 0)
        sel = ' selected' if prefill.get('invoice_id') == oinv[0] else ''
        olabel = invoice_option_label(oinv[1] or oinv[0], oinv[15] or oinv[14] or '', oinv_due)
        invoice_options += f'<option value="{oinv[0]}"{sel}{skonto_attrs(oinv[0], round_minor(to_minor(oinv_due), 2))}>{_html.escape(olabel)}</option>'
    invoice_field = ''
    if show_invoice_select:
        invoice_field = ('<select name="invoice_id">'
                         '<option value="">-- Keine Rechnung --</option>'
                         f'{invoice_options}</select>')
    suggestion_line = ''
    if suggestions:
        best_pair, best_invoice = suggestions[0]
        # „Übernehmen“ setzt nur den Wert der Auswahl (kein Speichern, kein Absenden); die ID steht als Zahl im Attribut
        suggestion_line = ('<div class="hint" id="invoiceSuggestion">Vorschlag: Rechnung '
                           f'{_html.escape(str(best_invoice["number"] or best_invoice["id"]))} ({_html.escape(reason_text(best_pair))}) '
                           '<button type="button" class="coloredButton btn-sm bg-blue" '
                           f'{on("click", "suggestInvoice", THIS, int(best_invoice["id"]))}>Übernehmen</button></div>')
    # Der Haken „Rest … als Skonto ausbuchen“ (Formularfeld ``skonto``, Wert ``1``): versteckt und nie angehakt; er steht nur da, wenn eine Option der Auswahl ein Skonto kennt. ``data-used``:
    # der Teil der Bewegung, den schon andere Zuordnungen und Sätze verbrauchen (Betrag minus freier Rest, Euro) – eine neue Bewegung hat keinen; so rechnet das Skript wie das Zuordnen mit dem
    # freien Rest. Ein Vorschlag („Übernehmen“) setzt ihn nie.
    skonto_line = ''
    if skonto_limits and show_invoice_select:
        used = 0
        if edit_trans:
            used = max(0, round_minor(to_minor(edit_trans[11] or 0), 2) - round_minor(to_minor(booking_free or 0), 2))
        skonto_line = skonto_check_html('skontoRow', 'skontoBox', 'skontoRest', name='skonto', data=f' data-used="{format_plain(used)}"')
    alloc_note = ''
    if allocations:
        parts = ', '.join(
            f'<a href="/invoice/edit?id={a[1]}">{_html.escape(str(a[2] or a[1]))}</a>'
            f' ({fmt_eur(a[3])})' for a in allocations)
        alloc_note = (f'<div><small>Bereits zugeordnet: {parts} – '
                      'Lösen über die Rechnungsseite.</small></div>')
    invoice_row = ''
    if invoice_field or alloc_note:
        invoice_row = f'<tr><td>Rechnung:</td><td>{invoice_field}{suggestion_line}{skonto_line}{alloc_note}</td></tr>'

    account_cell = _account_cell(db, edit_trans, accounts, coa_labels, prefill)
    account_row = f'<tr><td>Bankkonto:</td><td>{account_cell}</td></tr>' if account_cell is not None else ''
    id_display = (f'<tr><td>ID:</td><td style="color: #666;">{transaction_id}'
                  f'<input type="hidden" name="transaction_id" value="{transaction_id}"></td></tr>'
                  if edit_trans else '')
    # Zusatzfelder einer Bankbewegung aus CAMT: nur zum Lesen (kein Eingabefeld, das Speichern fasst sie nicht an), nur die mit einem Wert
    bank_details = db.get_bank_details(transaction_id) if is_bank_form else None
    detail_rows = ''.join(
        f'<tr><td>{label}</td><td class="muted">{_html.escape(value, quote=True)}</td></tr>'
        for label, value in (('Valuta:', bank_details.value_date), ('Bankreferenz:', bank_details.bank_ref),
                             ('End-to-End-Referenz:', bank_details.end_to_end_id), ('Mandatsreferenz:', bank_details.mandate_ref),
                             ('Gläubiger-ID:', bank_details.creditor_id)) if value) if bank_details else ''

    s+= f'''
    <div class="grid2Cols gridMain">
    <div class="gridRightCol gridMiddle" style="order:2">
        <div class="rectRounded" style="order:2">
        <h2>{form_title}</h2>
        {prefill_note}{row_note}
        <form method="POST" action="/transactions/add" data-once>
                {mask_field}
                <table class="form-table">
                    {id_display}{detail_rows}
                    <tr><td>Buchungsdatum:</td><td><input type="date" name="date" value="{_html.escape(str(edit_trans[1]), quote=True) if edit_trans else ""}" required></td></tr>
                    <tr><td>Steuerdatum:</td><td><input type="date" name="date_tax" value="{_html.escape(str(edit_trans[2]), quote=True) if edit_trans and edit_trans[2] else ""}"></td></tr>
                    <tr><td>Empfänger/Auftragg.:</td><td><input type="text" name="recipient" value="{edit_recipient}" size="40"></td></tr>
                    <tr><td>Verwendungszweck:</td><td><textarea name="text" rows="3" cols="42">{edit_text}</textarea></td></tr>
                    {account_row}
                    <tr><td>Fremdes Konto/IBAN:</td><td><input type="text" name="foreign_account" value="{_html.escape(str(edit_trans[5])) if edit_trans and edit_trans[5] else ""}" size="40"></td></tr>

                    <tr><td>Kunde:</td><td><select name="contact_id">
                        <option value="">-- Kein Kunde --</option>
    '''
    selected_contact_id = edit_trans[7] if edit_trans else prefill.get('contact_id')
    contact_choices = list(customers)
    if selected_contact_id and all(c[0] != selected_contact_id for c in customers):
        # Kein Kunde (z. B. ein Lieferant aus dem WISO-Import): Er würde sonst nicht
        # vorgewählt und beim Speichern aus der Buchung gelöscht.
        other_contact = db.get_contact_by_id(selected_contact_id)
        if other_contact:
            contact_choices.append(other_contact)
    for contact in contact_choices:
        selected = 'selected' if selected_contact_id and contact[0] == selected_contact_id else ''
        contact_display = f"{contact[2]} ({contact[3] or 'Privat'})" if contact[2] else contact[3] or f"ID {contact[0]}"
        s+= f'<option value="{contact[0]}" {selected}>{_html.escape(str(contact_display))}</option>'

    s+= '</select></td></tr>'

    # ── Kontierungsfelder ────────────────────────────────────────────────────
    # Bei Bankbewegungen werden Konto, Steuer und Beleg-Nr. je Buchungssatz im
    # Editor unterhalb gepflegt – hier oben würden sie doppelt geführt.
    def coa_options(selected_coa_id):
        options = ''
        for coa in coa_accounts:
            is_selected = bool(selected_coa_id and coa[0] == selected_coa_id)
            # Ausgeblendete Konten (ShowInMenu=0) nicht anzeigen – außer es ist das aktuell gesetzte
            if not (coa[7] if len(coa) > 7 else 1) and not is_selected:
                continue
            selected = 'selected' if is_selected else ''
            coa_display = f"{coa[2]} - {coa[3]}" if coa[3] else f"{coa[2]}"
            options += f'<option value="{coa[0]}" {selected}>{_html.escape(str(coa_display))}</option>'
        return options

    accounting_rows = ''
    if not is_bank_form and not prefill:
        entry_form = read_entry_form(edit_trans[22], edit_trans[8], edit_trans[9], liquid_coa_ids) if edit_trans else None
        # Geldkonto vorn, das Zweckkonto fehlt: Hier wählt es der Nutzer (``handle_add_transaction``) – das Geldkonto sähe aus, als wäre schon gewählt
        purpose_missing = entry_form == FORM_LIQUID_FIRST and edit_trans[9] is None
        accounting_rows = ('<tr><td>SKR-Konto:</td><td><select name="coa_id"><option value="">-- Kein SKR-Konto --</option>'
                           f'{coa_options(edit_trans[8] if edit_trans and not purpose_missing else None)}</select></td></tr>')
        if entry_form == FORM_TRANSFER:
            please = '' if edit_trans[9] else '<option value="">-- bitte wählen --</option>'
            # Das Anlagekonto einer AfA-Buchung hängt am Plan: nur zu sehen, nicht zu ändern
            fixed = ' disabled' if None not in edit_trans[8:10] and db.is_depreciation_entry(transaction_id) else ''
            accounting_rows += (f'<tr><td>Gegenkonto:</td><td><select name="counter_coa_id"{fixed}>{please}{coa_options(edit_trans[9])}</select>'
                                f'<div class="hint">{_html.escape(TRANSFER_SIDES_HINT)}</div></td></tr>')
    elif prefill.get('revenue_choice'):
        # Für den Steuersatz der Rechnung ist kein Erlöskonto hinterlegt: der Nutzer wählt es
        select_html, hint_html = prefill['revenue_choice']
        accounting_rows = (f'<tr><td>Erlöskonto:</td><td>{select_html}'
                           f'<div class="hint">{hint_html}</div></td></tr>')

    # Steuer gehört bei Bankbewegungen zur einzelnen Teilbuchung; die Beleg-Nr.
    # bleibt oben – sie beschreibt die Bankbewegung und liefert die Basis für
    # die Suffixe der Teilbuchungen (26F123 → _A, _B).
    tax_rows = ''
    tax_text = _tax_text(edit_trans[14]) if edit_trans and edit_trans[14] else ''
    amount_text = split_amount_text(edit_trans[11]) if edit_trans else str(prefill.get('amount', ''))
    if not is_bank_form and not prefill:
        tax_rows = (
            f'<tr><td>Steuersatz (%):</td><td><input type="number" step="0.01"'
            f' class="noButtons" name="tax_rate" id="tax_rate"'
            f' value="{_html.escape(_rate_text(edit_trans[13]), quote=True) if edit_trans and isinstance(edit_trans[13], (int, float)) else ""}"'
            f' placeholder="z.B. 19 für 19%"></td></tr>'
            f'<tr><td>Steuerbetrag:</td><td><input type="number" step="{split_step(tax_text)}"'
            f' class="noButtons" name="tax_amount" id="tax_amount"'
            f' value="{_html.escape(tax_text, quote=True)}"></td></tr>')
    follow = ' ' + on('input', 'splitNumbers') if is_bank_form else ''              # neue Zeilen des Editors tragen sie mit
    tax_rows += (
        f'<tr><td>Beleg-Nr.:</td><td><input type="text" name="document_nr"{follow}'
        f' value="{_html.escape(split_line_text(edit_trans[16])) if edit_trans and edit_trans[16] else _html.escape(str(prefill.get("document_nr", "")))}"></td></tr>')

    s+= f'''
                    {accounting_rows}
                    <tr><td>Betrag:</td><td><input type="number" step="{split_step(amount_text)}" class="noButtons" name="amount" id="amount" value="{_html.escape(amount_text, quote=True)}" required></td></tr>
                    <tr><td>Währung:</td><td><input type="text" name="currency" value="{_html.escape(str(edit_trans[12])) if edit_trans and edit_trans[12] else "EUR"}" size="5"></td></tr>
                    {tax_rows}
                    {invoice_row}
    '''

    # Vorschlag (todo #1): kontiert aus der Historie desselben Empf\u00e4ngers und
    # schl\u00e4gt die n\u00e4chste Beleg-Nr. vor \u2013 gespeichert wird dabei nichts.
    suggest_button = (
        f'<button type="button" {on("click", "applySuggestion")}'
        ' class="coloredButton btn-sm bg-blue"'
        ' title="SKR-Konto und Steuersatz der letzten Buchung dieses Empf\u00e4ngers'
        ' \u00fcbernehmen, n\u00e4chste Beleg-Nr. eintragen (speichert nicht)">'
        '\U0001FA84 Vorschlag</button>'
        '<input type="hidden" name="suggest_range_id" id="suggestRangeId" value="">')
    if read_only:
        form_buttons = f'<button type="button" {on("click", "appGo", "/transactions")} class="coloredButton btn-sm bg-gray">Abbrechen</button>'
    elif edit_trans:
        form_buttons = ('<input type="submit" value="Aktualisieren" class="coloredButton btn-sm bg-green">'
                        f'{suggest_button}'
                        f'<button type="button" {on("click", "appGo", "/transactions")} class="coloredButton btn-sm bg-gray">Abbrechen</button>')
    else:
        form_buttons = ('<input type="submit" value="Transaktion hinzuf\u00fcgen" class="coloredButton btn-sm bg-green">'
                        f'{suggest_button}')

    # Buttons bei Bankbewegungen erst UNTER den Buchungssatz-Editor
    button_row = '' if is_bank_form else f'<tr><td></td><td>{form_buttons}</td></tr>'
    s+= f'''
                    {button_row}
                </table>
    '''

    # ── Buchungssatz-Editor (nur Bankbewegungen) ─────────────────────────────
    if is_bank_form:
        def _split_row(row=None, template=False):
            rid = '' if template or not row else row['id']
            amount = '' if template or not row else split_amount_text(row['amount'])
            rate = '' if template or not row else _rate_text(row['tax_rate'])
            tax = '' if template or not row else _tax_text(row['tax_amount'])
            docnr = '' if template or not row else _attr(split_line_text(row['docnr']))
            text = '' if template or not row else _attr(split_line_text(row['text']))
            sel_coa = row['coa_id'] if row and not template else None
            # Der Satz einer Rechnungszahlung (Marke): Die Zeile ist schreibgeschützt, siehe handlers._plan_split_rows
            locked = bool(row and not template and row.get('locked'))
            opts = '<option value="">-- Kein Konto --</option>'
            sel_label = ''
            for coa in coa_accounts:
                is_sel = bool(sel_coa and coa[0] == sel_coa)
                if not (coa[7] if len(coa) > 7 else 1) and not is_sel:
                    continue
                if locked and not is_sel:                    # die gesperrte Auswahl zeigt nur das Konto des Satzes
                    continue
                lbl = f"{coa[2]} - {coa[3]}" if coa[3] else f"{coa[2]}"
                if is_sel:
                    sel_label = str(lbl)
                opts += (f'<option value="{coa[0]}"{" selected" if is_sel else ""}>'
                         f'{_html.escape(str(lbl))}</option>')
            style = ' style="display:none"' if template else ''
            cls = 'splitTemplate' if template else ('splitRow splitLocked' if locked else 'splitRow')
            # Umbuchungen zählen nicht in die Summe; der Hinweis nennt das
            # Gegenkonto, das sonst nirgends im Editor sichtbar wäre.
            nobank = bool(row and not template and row.get('nobank'))
            nobank_attr = ' data-nobank="1"' if nobank else ''
            # Ein Übertrag mit einem Konto der Bank auf der anderen Seite zählt gegenläufig
            if row and not template and not nobank and row.get('sign', 1) != 1:
                nobank_attr += f' data-sign="{row["sign"]}"'
            hint = ''
            counter = row.get('counter_coa_id') if nobank else None
            if nobank:
                target = coa_map.get(counter, '')
                hint = ('<div class="splitHint" title="Umbuchung ohne Geldfluss'
                        ' – zählt nicht in die Summe der Bankbewegung">'
                        'Umbuchung' + (f' &rarr; {target}' if target else '')
                        + '</div>')
            if locked:
                hint += f'<div class="splitHint">{_html.escape(SPLIT_LOCKED_HINT)}</div>'
            # Gegenkonto als Feld: nur Umbuchungen haben eines, das nicht das
            # Bankkonto ist. Ohne dieses Feld könnte eine per Vorschlag
            # kopierte Umbuchung ihr Ziel nicht mitbringen.
            hint = (f'<input type="hidden" autocomplete="off" name="split_counter_coa"'
                    f' value="{_attr(counter)}">') + hint
            # Was das ✕ beim Speichern tut (Database._remove_split_row_in): Eine importierte Buchung und
            # eine AfA-Buchung bleiben bestehen und werden nur gelöst, jede andere wird gelöscht.
            if template:
                remove_title = 'Teilbuchung entfernen'
            elif locked:
                remove_title = _attr(SPLIT_LOCKED_REMOVE_TITLE)
            elif row and row.get('detach'):
                remove_title = 'Von der Bankbewegung lösen – die Buchung bleibt bestehen'
            else:
                remove_title = 'Teilbuchung entfernen – die Buchung wird beim Speichern gelöscht'
            # Spaltenfolge: Verwendungszweck zuerst – er benennt die Zeile.
            # Die Feldnamen bleiben; gelesen wird zeilenweise über den Index,
            # die Reihenfolge INNERHALB einer Zeile spielt dafür keine Rolle.
            # Eine gesperrte Zeile führt alle Felder wie jede andere (gelesen wird über den Index): die Eingaben ``readonly`` (gesendet, ohne Skript), das Konto als
            # ``disabled``-Auswahl (nur zur Anzeige, nie gesendet) plus verstecktes Feld ``split_coa`` mit dem Wert
            readonly = ' readonly' if locked else ''
            on_amount = '' if locked else ' ' + on('input', 'splitAmount', THIS)
            on_rate = '' if locked else ' ' + on('input', 'splitTax', THIS)
            if locked:
                coa_cell = (f'<select title="{_attr(sel_label)}" disabled>{opts}</select>'
                            f'<input type="hidden" autocomplete="off" name="split_coa" value="{_attr(sel_coa)}">')
            else:
                # title zeigt den vollen Kontonamen – in der schmalen Spalte
                # schneidet das Auswahlfeld lange SKR-Bezeichnungen ab.
                coa_cell = (f'<select name="split_coa" autocomplete="off" title="{_attr(sel_label)}"'
                            f' {on("change", "splitTitle", THIS)}>'
                            f'{opts}</select>')
            # Die Zeile eines vorhandenen Satzes zeigt seine Steuer; die Vorlage zeigt keine – erst ``splitAdopt`` setzt die Marke,
            # wenn es die Steuer einer zugeordneten Buchung in die Zeile schreibt (``handlers._plan_split_rows``).
            tax_shown = '' if template else '1'
            return (
                f'<tr class="{cls}"{style}{nobank_attr}>'
                f'<td><input type="hidden" autocomplete="off" name="split_id" value="{rid}">'
                f'<input type="hidden" autocomplete="off" name="split_tax_shown" value="{tax_shown}">'
                f'<input type="hidden" autocomplete="off" name="split_state" value="">'                   # erst ``splitAdopt`` füllt ihn (``candidate_state``)
                f'<input type="text" autocomplete="off" name="split_text" value="{text}"'
                f' title="{text}"{readonly}>{hint}</td>'
                f'<td><input type="number" autocomplete="off" step="{split_step(amount)}" class="noButtons splitAmount"'
                f' name="split_amount" value="{amount}"{readonly}{on_amount}></td>'
                f'<td>{coa_cell}</td>'
                f'<td><input type="number" autocomplete="off" step="0.01" class="noButtons splitRate"'
                f' name="split_tax_rate" value="{rate}"{readonly}{on_rate}></td>'
                f'<td><input type="number" autocomplete="off" step="{split_step(tax)}" class="noButtons splitTax"'
                f' name="split_tax_amount" value="{tax}"{readonly}></td>'
                f'<td><input type="text" autocomplete="off" name="split_docnr" value="{docnr}"{readonly}></td>'
                f'<td><a href="#" class="action-icon delete-icon"'
                f' title="{remove_title}" {on("click", "splitRemove", THIS)}>&#10005;</a></td>'
                f'</tr>')

        rows_html = ''.join(_split_row(r) for r in split_rows)
        # Die Sätze, die diese Maske gezeigt hat (``split_loaded``, die IDs mit Komma getrennt): Steht beim Speichern ein anderer unter der
        # Bewegung, lehnt der Server ab (``handlers._plan_split_rows``) – sonst gälte er als „entfernt“ und würde gelöscht
        loaded_ids = ','.join(str(int(r['id'])) for r in split_rows)
        bank_amount = round(float(edit_trans[11] or 0) - hidden_effect, 4)     # ohne das, was ausgeblendete Spiegel schon bewegen
        hidden_amount = round(hidden_effect, 4)

        # Auswahl bestehender Buchungen (Zuordnung läuft über die ID)
        adopt_widget = ''
        shown_ids = {r['id'] for r in split_rows}
        adopt_opts = ''
        for c in adopt_candidates:
            if c[0] in shown_ids:
                continue
            label = f"{c[1]} · {fmt_eur(c[2])}"
            if c[3]:
                label += f" · {c[3]}"
            info = c[5] or c[4] or ''
            if info:
                label += f" · {str(info)[:40]}"
            # Geldkonto vorne: Das Kontofeld des Editors nimmt das Zweckkonto (sonst hieße „1460 an
            # 4400“ nach dem Zuordnen „1460 an 1460“)
            purpose = c[7] if purpose_in_counter(c[8], c[6], c[7], bank_coa_ids) else c[6]
            # Steuersatz und -betrag kommen mit in die Zeile (splitAdopt): Die Buchung behält ihre Steuer
            adopt_opts += (f'<option value="{c[0]}" data-amount="{split_amount_text(c[2])}"'
                           f' data-docnr="{_attr(split_line_text(c[3]))}" data-text="{_attr(split_line_text(c[4]))}"'
                           f' data-coa="{_attr(purpose)}" data-rate="{_attr(_rate_text(c[9]))}"'
                           f' data-tax="{_attr(_tax_text(c[10]))}" data-state="{candidate_state(c)}">{_html.escape(label)}</option>')
        if adopt_opts:
            adopt_widget = (
                '<select id="adoptSelect" style="max-width:340px;">'
                '<option value="">-- vorhandene Buchung zuordnen --</option>'
                f'{adopt_opts}</select>'
                f'<button type="button" {on("click", "splitAdopt")}'
                ' class="coloredButton btn-sm bg-gray"'
                ' title="Bereits erfasste Buchung dieser Bankbewegung zuordnen">'
                '&#8631; Zuordnen</button>')
        s+= f'''
            <h3 style="margin-top:18px;">Buchungssätze zu dieser Bankbewegung</h3>
            <input type="hidden" name="split_loaded" value="{loaded_ids}">
            <div class="splitScroll">
            <table id="splitTable">
                <colgroup><col><col class="colSplitAmount"><col class="colSplitCoa">
                    <col class="colSplitRate"><col class="colSplitTax">
                    <col class="colSplitDocnr"><col class="colSplitAction"></colgroup>
                <tr><th>Verwendungszweck</th><th>Betrag</th><th>SKR-Konto</th>
                    <th title="Steuersatz in Prozent">St.%</th>
                    <th title="Enthaltener Steuerbetrag">St.-Betrag</th>
                    <th>Beleg-Nr.</th><th></th></tr>
                {rows_html}
                {_split_row(template=True)}
            </table>
            </div>
            <div class="rowWithObjects" style="margin-top:6px;">
                <button type="button" {on('click', 'splitAdd')} class="coloredButton btn-sm bg-blue">+ Teilbuchung</button>
                {adopt_widget}
                <span id="splitSummary"></span>
            </div>
''' + script('split_editor', bankAmount=bank_amount, hiddenEffect=hidden_amount, lockedConfirm=SPLIT_LOCKED_REMOVE_CONFIRM)

    if is_bank_form:
        s+= f'''
            <div class="rowWithObjects" style="margin-top:12px;">{form_buttons}</div>
    '''
    s+= '''
            <div id="suggestNote" class="muted" style="margin-top:6px;"></div>
            </form>
    '''
    # ── Skonto (2.9.0): der Haken „Rest … als Skonto ausbuchen“ ────────────────
    if skonto_line:
        s += script('skonto') + script('skonto_mask') + '\n'
    # ── Vorschlagsfunktion (todo #1) ─────────────────────────────────────────
    s+= script('suggest', isBank=bool(is_bank_form), id=transaction_id or 0)
    if not is_bank_form and not prefill:
        s+= script('tax_amount')

    # Belege der Buchung (suchen, zuordnen, ansehen, herunterladen, lösen): nach dem Formular, kein Feld darin. Eine neue Buchung
    # hat noch keine ID, der Hinweis ersetzt den Abschnitt.
    if edit_trans:
        s += _receipt_links_block(db, edit_trans[0], propose=is_bank_form)
    else:
        s += '<h3>Belege</h3><p class="muted">Belege lassen sich zuordnen, sobald die Buchung gespeichert ist.</p>'

    s+= '''
        </div><!-- Ende rectRounded Formular -->
        <div class="rectRounded" style="order:1">
            <h2>Kontoauszüge hochladen</h2>
'''
    if demo.is_active():
        # Im Demo-Modus legt der Server keine Dateien eines Besuchers ab (``POST /upload_receipts`` ist 403): statt der Ablage steht dort der Satz
        s+= f'            <p>{_html.escape(STATEMENTS_DEMO_REFUSED)}</p>\n'
    else:
        s+= '''            <div id="dropZone">
                <p>Dateien hier ablegen (Drag & Drop) – PDF, CAMT.053 oder CAMT.052 (XML/ZIP) oder CSV (Umsatzliste der DKB)</p>
                <input type="file" id="fileInput" multiple accept=".pdf,.xml,.zip,.csv,application/pdf,text/xml,application/zip,text/csv">
                <button ''' + on('click', 'appClick', 'fileInput') + '''>Oder Dateien auswählen</button>
            </div>
'''
    s+= '''            <div id="uploadStatus"></div>
        </div><!-- Ende rectRounded Upload -->
    </div><!-- Ende gridRightCol -->
'''
    if form_only:
        return s

    s+= script('statement_upload')
    s+= '<div class="gridLeftCol" style="order:1">'    # ── Buchungstabelle ───────────────────────────────────────────────────
    s+= '<div id="importPreview"></div>'              # Inline-Import-Vorschau (per Beleg)
    # Der Kasten „Zahlungseingänge zu offenen Rechnungen“ steht links über der Liste – nicht im rechten Bereich, den openEditForm austauscht, und
    # nicht in der Menüzeile. Der Container ist immer da (leer, wenn es keine Vorschläge gibt): refreshTable füllt ihn nach einem Import neu.
    # Die Übersicht der Vorschläge wird EINMAL je Seite gelesen: für den Kasten und für die Abzeichen „Rechnung?“ in der Liste darunter (``pay_hints``).
    pay_overview = _payment_overview(db)
    pay_hints = {movement['id']: invoice for _suggestion, movement, invoice in pay_overview.items} if pay_overview is not None else {}
    s+= '<div id="paySuggest">' + _payment_suggestions_html(pay_overview) + '</div>'
    s+= script('pay_suggest', failed=PAY_FAILED)
    # Feste Spaltenbreiten via colgroup (table-layout: fixed in buch.css):
    # Empfänger bekommt 20 %, Text den gesamten Rest – auf großen Bildschirmen
    # wächst so automatisch die Textspalte. Kürzung übernimmt CSS (Ellipsis),
    # nicht mehr Python-Slicing (todo Buchungstabelle).
    s+= "<table id='transactionsTable'>"
    s+= ("<colgroup><col class='colDate'><col class='colRecipient'><col>"
         "<col class='colAmount'><col class='colCur'><col class='colTax'>"
         "<col class='colAcct'><col class='colSkr'><col class='colDocnr'>"
         "<col class='colActions'></colgroup>")
    s+= ("<tr><th>Datum</th><th>Empfänger/Auftragg.</th><th>Text</th>"
         "<th>Betrag</th><th title='Währung'>Whg.</th>"
         "<th title='Steuersatz in Prozent'>St.</th><th>Konto</th>"
         "<th>SKR</th><th title='Belegnummer'>BelegNr.</th><th>Aktionen</th></tr>")

    bookings = db.fetch_bookings_grouped(date_from, date_to)
    # Welche eigenständigen Sätze sind die Forderung einer Rechnung – die Einzelzeilen und die Mitglieder einer Gruppe (Beleg ohne Bankbewegung, etwa die
    # Forderungen einer Rechnung mit mehreren Steuersätzen)? EINE Abfrage für die ganze Liste, nicht je Zeile. Die Sätze unter einer Bankbewegung gehören
    # nicht dazu: Eine Forderung ist nie ihr Kind.
    standalone = [item['booking'] for item in bookings if item['type'] == 'normal']
    standalone += [member['booking'] for item in bookings if item['type'] == 'group' for member in item.get('children', [])]
    receivable_ids = db.receivable_entry_ids(booking[0] for booking in standalone)
    # Und welche nehmen eine Forderung zurück, ohne selbst eine zu sein (die Buchung einer Stornorechnung als „Wartekonto an Debitoren“)? Nur Anzeige.
    reversal_ids = db.receivable_reversal_ids(booking[0] for booking in standalone) - receivable_ids

    def account_missing(booking):
        return lacks_purpose(booking[22], booking[8], booking[9], liquid_coa_ids)           # 22 = EntryForm, 8 = COA_ID, 9 = CounterCOA_ID

    def missing_badge(incomplete):
        """„Konto fehlt“, wenn einer dieser Sätze nur eines seiner Konten trägt. Ein Satz ganz ohne Konto hat kein Abzeichen: Er ist noch nicht kontiert."""
        return _missing_account_badge(INCOMPLETE_ENTRY_HINT) if any((booking[8], booking[9]) != (None, None) for booking in incomplete) else ''

    # Und welche kontierten Sätze zählen EÜR und Dashboard noch nicht, weil ihnen die Bankbewegung fehlt? Statt des Hakens steht bei ihnen „wartet“.
    waiting = {booking_id: payment for booking_id, payment in db.standalone_payments(
        (booking[0] for booking in standalone if not account_missing(booking)), receivables=receivable_ids | reversal_ids).items() if payment.waits}

    def entry_badge(booking):
        """Das Abzeichen eines Buchungssatzes – als Einzelzeile wie als Teilbuchung – und ob sein Betrag Grün oder Rot trägt. Die Forderung entsteht mit dem Versenden der
        Rechnung, ihre Rücknahme mit der Stornorechnung: beides weder gebucht noch Geld, also kein Haken und keine Farbe. Die Sätze unter einer Bankbewegung stehen nie in
        ``receivable_ids`` (nach ihnen fragt die Liste nicht): Sie bleiben, wie sie sind."""
        if booking[0] in receivable_ids:
            return _receivable_badge(), False
        if booking[0] in reversal_ids:
            return _reversal_badge(), False
        if account_missing(booking):
            return missing_badge([booking]), True
        if booking[0] in waiting:
            return _waiting_badge(waiting[booking[0]]), True
        return BOOKED_BADGE, True

    # Eine Rücknahme gehört zum Vorgang ihrer Stornorechnung: Sie steht unter der Bankbewegung mit derselben Beleg-Nr., wenn es genau eine gibt
    bookings = attach_reversals(bookings, reversal_ids)

    # Für die Rückfrage am Papierkorb: die Zuordnungen, und was unter einer Bewegung ihr Löschen übersteht
    invoice_numbers, staying = db.invoice_numbers_by_booking(), db.attached_receivable_ids()
    # ROHE Namen: escaped wird erst bei der Ausgabe (die Zellen escapen selbst;
    # doppeltes Escaping machte aus '&' sichtbares '&amp;')
    account_map = {a[0]: str(a[1] or '') for a in accounts}

    # Reverse-Map: COA_ID → (Account_ID, Account_Name)
    # Damit Einträge ohne Account_ID über COA/CounterCOA dem Konto zugeordnet werden.
    _skr_to_acct = {}
    for a in accounts:
        if a[7]:  # SKRAccount
            _skr_to_acct[a[7]] = (a[0], a[1])
    coa_id_to_account = {}
    for c in coa_accounts:
        if c[2] in _skr_to_acct:
            coa_id_to_account[c[0]] = _skr_to_acct[c[2]]

    def _derive_account(account_id, coa_id, counter_coa_id):
        """Account-ID und -Name ableiten: direkt oder über COA/CounterCOA."""
        if account_id:
            return account_id, account_map.get(account_id, '')
        derived = coa_id_to_account.get(coa_id) or coa_id_to_account.get(counter_coa_id)
        if derived:
            return derived  # (account_id, account_name)
        return None, ''

    def _fmt_rate(r):
        """TaxRate (0.19) → '19%', (0.055) → '5,5%' (ganze Prozent ohne Nachkommastellen, sonst bis zu zwei mit Komma); None/'' → ''."""
        if r is None or r == '':
            return ''
        try:
            pct = round(float(r) * 100, 2)
            if pct == int(pct):
                return f"{int(pct)}%"
            return f"{pct:.2f}".rstrip('0').replace('.', ',') + '%'
        except (ValueError, TypeError, OverflowError):
            return ''


    rows, below = [], []                                        # ``below``: die Teilbuchungen
    for item in bookings:
        row_type = item['type']

        if row_type == 'group':
            # ── Split-Gruppen-Kopfzeile ───────────────────────────────────
            amount       = item['amount'] or 0
            # Konto ableiten: direkt oder über COA/CounterCOA des ersten Kindes
            account_id, account_name = _derive_account(item['account_id'], item.get('first_coa_id'), item.get('first_ccoa_id'))
            recipient    = _attr(item.get('first_recipient'))
            text         = _attr(item.get('first_text'))
            # ✓-Badge: alle Kinder vollständig gebucht? Dieselbe Frage wie bei Einzelbuchungen (``entry_badge``)
            children     = item.get('children', [])
            incomplete   = [ch['booking'] for ch in children if account_missing(ch['booking'])]
            all_booked   = bool(children) and not incomplete
            all_receivables = bool(children) and all(ch['booking'][0] in receivable_ids for ch in children)
            # Die Suche liest ALLE Kinder (nicht nur das erste), damit Begriffe aus Kind 2+ die Gruppe finden
            search       = (_attr(' '.join(ch['booking'][6] or '' for ch in children)) or recipient, _attr(' '.join(ch['booking'][15] or '' for ch in children)) or text)
            status_badge = BOOKED_BADGE if all_booked else missing_badge(incomplete)
            row_class    = 'transaction-row group-row split-row'
            row_ok       = ' row-ok' if all_booked else ''
            amount_style = f" style='color:{'green' if amount > 0 else 'red'}'"
            shown_amount = amount
            waiting_child = next((waiting[ch['booking'][0]] for ch in children if ch['booking'][0] in waiting), None)
            if all_booked and waiting_child is not None:
                # Mindestens ein Satz wartet auf seine Bankbewegung: kein Haken über der ganzen Gruppe
                status_badge = _waiting_badge(waiting_child)
                row_ok       = ''
            elif all_receivables:
                # Lauter Forderungen (eine Rechnung mit mehreren Steuersätzen bucht je Satz eine): wie die einzelne Forderung weder gebucht noch Geld –
                # kein Haken, kein grüner Hintergrund, kein Grün/Rot am Betrag. Eine gemischte Gruppe bleibt, wie sie ist.
                status_badge = _receivable_badge()
                row_ok       = ''
                amount_style = ''
            elif bool(children) and all(ch['booking'][0] in reversal_ids for ch in children):
                # Lauter Rücknahmen (eine Stornorechnung mit mehreren Steuersätzen): wie die einzelne – ohne Haken und Farbe, die Summe mit Minuszeichen.
                # Eine gemischte Gruppe bleibt in der Kopfzeile, wie sie ist (die Summe der gebuchten Beträge); nur ihre Kindzeilen zeigen das Minuszeichen.
                status_badge = _reversal_badge()
                row_ok       = ''
                amount_style = ''
                shown_amount = -amount
            rows.append(_row_start(row_class + row_ok, account_id, amount, search, (recipient, text), group_id=item['group_id'], title='Split-Buchung aufklappen/zuklappen')
                        + _cells(_attr(item['date']), recipient, text, fmt_eur(shown_amount, symbol=False), _html.escape(str(item['currency'] or '')), '',
                                 _html.escape(str(account_name)), f"<td><span class='badge bg-indigo'>Split {item['count']}×</span></td>", _attr(item['description']),
                                 f'{status_badge}{_TOGGLE}', amount_style))

        elif row_type == 'bank':
            # ── Bank-Buchung (merged mit Entry-Daten wenn verknüpft) ──────
            booking      = item['booking']
            bank_id      = booking[0]
            date_booking = _attr(booking[1])
            account_id   = booking[4]
            recipient    = _attr(booking[6])
            amount       = booking[11]
            shown_amount = fmt_eur(amount or 0, symbol=False)
            currency     = _html.escape(booking[12] or 'EUR')
            bank_text    = _attr(booking[15])
            is_linked    = item.get('linked', False)
            children     = item.get('children', [])
            attached     = item.get('attached', [])       # Rücknahmen einer Forderung, nur in der Anzeige hier (``attach_reversals``)
            count        = len(children) + len(attached)
            below_rows   = [child['booking'] for child in children] + attached
            going        = [child['booking'] for child in children if child['booking'][0] not in staying]
            search       = (_search_text(booking[6], below_rows, 6), _search_text(booking[15], below_rows, 15))
            bid          = f'b{bank_id}'
            account_text = _html.escape(str(account_map.get(account_id, '') if account_id else ''))
            amount_color = 'green' if (amount or 0) > 0 else 'red'

            # Merged: Entry-Daten übernehmen (aus fetch_bookings_grouped)
            entry_text    = _attr(item.get('entry_text')) if item.get('entry_text') else bank_text
            entry_coa_id  = item.get('entry_coa_id')
            entry_docnr   = _html.escape(item.get('entry_docnr') or '')
            entry_coa_nr  = coa_map.get(entry_coa_id, '') if entry_coa_id else ''

            # Privatbuchungen markieren (COA 2100-2199)
            entry_counter_coa_id = item.get('entry_counter_coa_id')
            is_private = bool(
                (entry_coa_id and entry_coa_id in private_coa_ids)
                or (entry_counter_coa_id and entry_counter_coa_id in private_coa_ids))
            if is_private:
                entry_docnr = 'privat'

            # Für Split-Zeilen: alle Beleg-Nrn der Kinder zusammenführen
            if count > 1:
                seen_dns = set()
                parts = []
                for child_item in children:
                    cb = child_item['booking']
                    dn = _html.escape(cb[16] or '')
                    cb_coa = cb[8]
                    cb_ccoa = cb[9]
                    if (cb_coa and cb_coa in private_coa_ids) or (cb_ccoa and cb_ccoa in private_coa_ids):
                        dn = 'privat'
                    if dn and dn not in seen_dns:
                        seen_dns.add(dn)
                        parts.append(dn)
                if parts:
                    entry_docnr = ', '.join(parts)

            # Text/Beleg-Nr. der Bankbewegung haben Vorrang – sie werden dort
            # gepflegt; die Kind-Werte dienen nur als Rückfallebene.
            if booking[15]:
                entry_text = bank_text
            if booking[16] and not is_private:
                entry_docnr = _html.escape(str(booking[16]))

            if is_linked:
                # Status dreistufig: ✓ nur, wenn die Buchungssätze den Betrag
                # der Bankbewegung vollständig abbilden. Teilerfassung ist
                # erlaubt (Speichern wird nie blockiert) und zeigt "offen".
                # Umbuchungen (4405→4400, Privatanteil) gehören zum Beleg,
                # bewegen aber kein Geld und zählen deshalb nicht mit.
                parent_coas = account_coas.get(account_id)
                transit = settled_transit_coa_ids(((ch['booking'][22], ch['booking'][11], ch['booking'][8], ch['booking'][9])
                                                   for ch in children), parent_coas, bank_coa_ids)
                child_sum = sum(bank_effect(ch['booking'][22], ch['booking'][11],
                                            ch['booking'][8], ch['booking'][9],
                                            parent_coas, bank_coa_ids, transit)
                                for ch in children)
                rest = (amount or 0) - child_sum
                all_coded = not any(account_missing(ch['booking']) for ch in children)
                complete = abs(rest) < Decimal('0.005') and all_coded
                if complete:
                    status_badge = ("<span class='badge bg-green' "
                                    "title='Bank + Buchungssätze vollständig'>✓</span>")
                else:
                    _hint = ('es fehlt ein Konto' if not all_coded
                             else f'offener Rest {fmt_eur(rest, symbol=False)}')
                    status_badge = (f"<span class='badge bg-orange' "
                                    f"title='Buchungssätze unvollständig: {_hint}'>"
                                    "offen</span>")
                row_class = 'transaction-row row-ok' if complete else 'transaction-row row-open'
                if account_id not in account_map:             # ohne Bankkonto zählt auch eine vollständig kontierte Bewegung nicht
                    status_badge, row_class = _missing_account_badge(), 'transaction-row row-open'
                if count > 1:
                    # Split: Ein Klick irgendwo auf die Zeile klappt sie auf
                    rows.append(_row_start(f'{row_class} split-row', account_id, amount, search, (recipient, entry_text), group_id=bid, title='Verknüpfte Split-Buchung aufklappen')
                                + _cells(date_booking, recipient, entry_text, shown_amount, currency, '', account_text,
                                         f"<td><span class='badge bg-indigo'>Split {count}×</span></td>", entry_docnr,
                                         f"{status_badge}{_edit_icon(bank_id, 'Bankbewegung und Buchungssätze bearbeiten')}{_delete_icon(booking, invoice_numbers, going)} {_TOGGLE}",
                                         f" style='color:{amount_color}'"))
                else:
                    # Einzelne verknüpfte Buchung: Merged-Darstellung, aber
                    # ebenfalls aufklappbar – sonst käme man an den
                    # Buchungssatz gar nicht heran (er ist die Quelle für
                    # Übersicht und EÜR und muss einzeln bearbeitbar sein).
                    entry_src = next((ch['booking'] for ch in children
                                      if ch['booking'][8] == entry_coa_id and ch['booking'][9] == entry_counter_coa_id), None)
                    sides = sides_title(entry_src[22], entry_src[8], entry_src[9], entry_src[11], coa_labels, liquid_coa_ids) if entry_src is not None else ''
                    rows.append(_row_start(row_class, account_id, amount, search, (recipient, entry_text), group_id=bid)
                                + _cells(date_booking, recipient, entry_text, shown_amount, currency, _fmt_rate(item.get('entry_tax_rate')), account_text,
                                         _skr_cell(entry_coa_nr, sides), entry_docnr,
                                         f"{status_badge}{_edit_icon(bank_id)}{_delete_icon(booking, invoice_numbers, going)}"
                                         " <span class='split-toggle-icon' title='Buchungssatz ein-/ausblenden'>▶</span>",
                                         f" style='color:{amount_color}'"))
            else:
                # Nicht verknüpft: als offene Bank-Buchung anzeigen – außer bei 0,00 €: Dort gibt es nichts zu verbuchen
                if is_zero_movement(amount):
                    status_badge, row_class, amount_color = _zero_movement_badge(), 'transaction-row', 'inherit'
                else:
                    status_badge, row_class = "<span class='badge bg-orange' title='Noch nicht verbucht'>offen</span>", 'transaction-row row-open'
                    if account_id not in account_map:
                        status_badge += _missing_account_badge()
                    if bank_id in pay_hints:
                        status_badge += _invoice_hint_badge(pay_hints[bank_id])
                rows.append(_row_start(row_class, account_id, amount, (recipient, bank_text), (recipient, bank_text))
                            + _cells(date_booking, recipient, bank_text, shown_amount, currency, '', account_text, '<td></td>', '',
                                     f'{status_badge}{_edit_icon(bank_id)}{_delete_icon(booking, invoice_numbers)}', f" style='color:{amount_color}'"))

        else:
            # ── Ein Buchungssatz: Einzelbuchung oder Teilbuchung unter einer Zeile ('child') ──
            booking      = item['booking']
            booking_id   = booking[0]
            recipient    = _attr(booking[6])
            coa_id       = booking[8]
            counter_coa_id = booking[9]
            amount       = booking[11]
            text         = _attr(booking[15])
            doc_number   = _html.escape(booking[16] or '') if len(booking) > 16 else ''
            account_id, account_name = _derive_account(booking[4], coa_id, counter_coa_id)
            # Privatbuchungen markieren
            if (coa_id and coa_id in private_coa_ids) or (counter_coa_id and counter_coa_id in private_coa_ids):
                doc_number = 'privat'
            status_badge, coloured = entry_badge(booking)
            shown_amount = -(amount or 0) if booking_id in reversal_ids else (amount or 0)
            is_child     = row_type == 'child'
            start        = (f"<tr class='child-row' data-parent-group='{item['group_id']}'>" if is_child             # genau so sucht ``childRows`` sie im Text
                            else _row_start('transaction-row', account_id, amount, (recipient, text), (recipient, text)))
            (below if is_child else rows).append(
                start + _cells(_attr(booking[1]), recipient, text, fmt_eur(shown_amount, symbol=False), _html.escape(booking[12] or 'EUR'), _fmt_rate(booking[13]),
                               _html.escape(str(account_name)),
                               _skr_cell(coa_map.get(coa_id, '') if coa_id else '', sides_title(booking[22], coa_id, counter_coa_id, amount, coa_labels, liquid_coa_ids)), doc_number,
                               f'{status_badge}{_edit_icon(booking_id)}{_delete_icon(booking, invoice_numbers)}',
                               f" style='color:{'green' if (amount or 0) > 0 else 'red'}'" if coloured else '', " class='child-indent'" if is_child else ''))
    s += ''.join(rows)
    if below:
        s += CHILD_ROWS + ''.join(below) + '</script>'

    s+= "</table>"
    s+= '</div><!-- Ende gridLeftCol --></div><!-- Ende grid2Cols -->'

    s+= script('transactions')

    s += message(err)
    s+= Footer()
    return s
