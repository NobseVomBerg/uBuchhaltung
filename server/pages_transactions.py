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
from .pages import Header1, Header2, Header3, Footer, script_json
from .pages_invoice import SKONTO_JS, revenue_coa_choice, skonto_check_html
from .period import period_filter_widget
from .receipt_links import LINK_WIDGET_JS, SEARCH_MAX_LENGTH, linked_documents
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


def _delete_icon(booking, invoice_numbers, rows=(), before=''):
    """Der Papierkorb einer Buchung der Liste. Die Rückfrage nennt, was mit ihr geht (``Database.delete_transaction``): mehrere Sätze einer Bankbewegung (``rows``) und die
    Zuordnung zu Rechnungen (``Database.invoice_numbers_by_booking``) – die der Bewegung und ihrer Sätze; an einem Satz der Zahlung (Marke) die ganze zu seiner Rechnung.
    ``before``: was der Klick zuerst tut."""
    payment_row = booking[19] == PAYMENT_MARK and booking[18] is not None               # 19 = Status, 18 = ParentBooking_ID
    if payment_row:
        numbers = [number for number in invoice_numbers.get(booking[18], ()) if number == booking[16]]                  # 16 = DocumentNumber
    else:
        numbers = list(dict.fromkeys(number for row in (booking, *rows) for number in invoice_numbers.get(row[0], ())))
    question = f'Buchung #{booking[0]}' + (f' mit {len(rows)} Buchungssätzen' if len(rows) > 1 else '') + ' wirklich löschen?'
    text = script_json(question)
    if numbers:                                                                         # freier Text: als JSON und noch einmal für das Attribut maskiert
        question += (f" Die {'ganze ' if payment_row else ''}Zuordnung {'zur Rechnung' if len(numbers) == 1 else 'zu den Rechnungen'} {', '.join(numbers)} entfällt.")
        text = _attr(script_json(question))
    return (f" <a href='javascript:void(0);' class='action-icon delete-icon' title='Löschen'"
            f" onclick='{before}appConfirmPost(\"/transactions/delete?id={booking[0]}\", {text})'>&#128465;</a>")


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


# Das Skript des Abschnitts „Belege“ der Maske (nach ``receipt_links.LINK_WIDGET_JS`` und den Daten ``TX_LINK_BOOKING_ID``/
# ``TX_RECEIPTS``). Werte aus der Datenbank nur über textContent/createElement, nie als Markup. ``txTakeNumber`` setzt die Nummer des
# Belegs in das Feld Beleg-Nr. der Maske – aber nur in ein leeres. **Eine Antwort gehört zur geöffneten Buchung:** Die Maske wird beim
# Öffnen einer anderen (oder neuen) Buchung ausgetauscht, ``#txReceipts`` trägt ``data-booking``; ``txStill(<ID beim Aufruf>)`` fragt, ob
# die Maske noch dieselbe ist – sonst fasst die Antwort weder die Liste noch das Feld Beleg-Nr. noch die Meldung an.
# ``TX_PROPOSE`` (Daten vor dem Skript: ``null`` oder die festen Texte des Knopfs, ``PROPOSE_TEXTS``) gibt es nur in der Maske einer Bankbewegung: Dort steht an
# jedem Beleg der Art ``receipt`` der Knopf „Als Buchungssatz“. ``txPropose`` fragt ``/transactions/receipt-proposal`` und trägt die Antwort in eine NEUE Zeile
# des leeren Editors ein (``suggestAppendRow``, aus dem Skript des Vorschlags) – nie in einen Editor mit Zeilen (vor der Anfrage und nach der Antwort geprüft), nie
# als Speichern; Text und Beleg-Nr. der Zeile sind, was gerade oben in der Maske steht (``splitTop``, ``splitNumbers``).
TX_LINK_JS = r'''function txReceiptIds() { return TX_RECEIPTS.map(function (d) { return d.id; }); }
function txStill(bookingId) {
    var box = document.getElementById('txReceipts');
    return !!box && box.dataset.booking === String(bookingId);
}
function txReceiptsRender(docs) {
    TX_RECEIPTS = docs;
    linkTable(document.getElementById('txReceipts'), ['Nr.', 'Datum', 'Dateiname', 'Verknüpfung', ''],
        docs.map(function (d) {
            var actions = linkFileActions(d);
            actions.push(linkAnchor('Beleg', '/receipts/edit?id=' + encodeURIComponent(String(d.id)), true));
            if (TX_PROPOSE && d.relation === 'receipt') {
                var b = linkButton(TX_PROPOSE.button, 'bg-blue', function () { txPropose(d.id); });
                b.title = TX_PROPOSE.title;
                actions.push(b);
            }
            actions.push(linkButton('Lösen', 'bg-gray', function () { txDetach(d.id); }));
            return linkRow([d.number, d.date, d.filename, d.relationLabel, linkActions(actions)]);
        }), 'Keine verknüpften Belege.');
}
function txReceiptSearch() {
    var bookingId = TX_LINK_BOOKING_ID;
    linkSearch('/receipts/search', document.getElementById('txReceiptQuery').value,
        document.getElementById('txReceiptResults'), ['Nr.', 'Datum', 'Dateiname', 'Info', ''],
        function (d) {
            return linkRow([d.number, d.date, d.filename, d.info, txReceiptIds().indexOf(d.id) >= 0
                ? linkEl('span', 'zugeordnet', 'muted') : linkButton('Zuordnen', 'bg-green', function () { txAttach(d.id); })]);
        }, function () { return txStill(bookingId); });
}
function txTakeNumber(number) {
    /* Die Buchung trägt jetzt die Nummer des Belegs: Das leere Feld der Maske zieht mit – sonst leerte das nächste Speichern
       sie wieder. Ein eingetipptes, noch nicht gespeichertes Feld bleibt, wie es ist. */
    var form = document.querySelector('form[action="/transactions/add"]');
    var field = form ? form.elements['document_nr'] : null;
    if (field && !field.value.trim()) field.value = number;
    if (typeof splitNumbers === 'function') splitNumbers();                /* neue Zeilen des Editors tragen sie mit */
}
function txKeepState(data) {
    /* Das Zuordnen kann die Buchung ändern (Beleg-Nr.): Der Änderungsstand der Maske zieht mit – sonst hielte das nächste Speichern sie für veraltet. Nur, wenn sie
       vorher den gespeicherten Stand zeigte: Was ein anderes Fenster geändert hat, fällt weiter auf. */
    var form = document.querySelector('form[action="/transactions/add"]');
    var field = form ? form.elements['loaded_state'] : null;
    if (field && field.value === data.stateBefore) field.value = data.stateAfter;
}
function txAttach(documentId) {
    var bookingId = TX_LINK_BOOKING_ID;
    linkPost('/bookings/link-document', bookingId, documentId).then(function (data) {
        if (!txStill(bookingId)) return;
        txKeepState(data);
        if (linkStale(data)) return;
        txReceiptsRender(data.documents);
        if (data.numberTaken) txTakeNumber(data.documentNumber);
        appMsg(linkDoneText(data), data.numberInUse ? 'info' : (data.created ? 'success' : 'info'));
        txReceiptSearch();
    }).catch(linkFail);
}
function txDetach(documentId) {
    var bookingId = TX_LINK_BOOKING_ID;
    appConfirm('Verknüpfung lösen? Die Beleg-Nr. der Buchung bleibt.', function () {
        linkPost('/bookings/unlink-document', bookingId, documentId).then(function (data) {
            if (!txStill(bookingId)) return;
            if (linkStale(data)) return;
            txReceiptsRender(data.documents);
            appMsg(linkUndoneText(data), data.removed ? 'success' : 'info');
        }).catch(linkFail);
    });
}
function txPropose(documentId) {
    var bookingId = TX_LINK_BOOKING_ID;
    if (!TX_PROPOSE || typeof suggestAppendRow !== 'function' || !document.getElementById('splitTable')) return;
    if (splitRows().length) { suggestNote(TX_PROPOSE.hasRows, 'warnColor'); return; }
    suggestNote(TX_PROPOSE.busy);
    fetch('/transactions/receipt-proposal?id=' + encodeURIComponent(String(bookingId))
          + '&document=' + encodeURIComponent(String(documentId)))
        .then(linkAnswer)
        .then(function (data) {
            if (!txStill(bookingId)) return;
            if (!data.ok || !data.row) { suggestNote(data.message, 'warnColor'); return; }
            if (splitRows().length) { suggestNote(TX_PROPOSE.hasRows, 'warnColor'); return; }
            var row = data.row;
            row.text = splitTop('text');
            var tr = suggestAppendRow(row);
            var hints = (data.hints || []).slice();
            var sel = tr.querySelector('[name=split_coa]');
            if (row.coa_id && sel.value !== String(row.coa_id)) { sel.value = ''; hints.push(TX_PROPOSE.hidden); }
            if (sel.selectedOptions && sel.selectedOptions[0]) sel.title = sel.selectedOptions[0].text;
            splitRecalc();
            suggestNote([data.message].concat(data.reasons || [], hints).join(' · '), hints.length ? 'warnColor' : 'successColor');
        })
        .catch(function (error) {
            if (!txStill(bookingId)) return;
            suggestNote('');
            linkFail(error);
        });
}
txReceiptsRender(TX_RECEIPTS);
'''

# Die festen Texte des Knopfs „Als Buchungssatz“ (``TX_PROPOSE``); ein Wert aus der Datenbank steht nie darin.
PROPOSE_TEXTS = {
    'hasRows': REFUSE_HAS_ROWS, 'hidden': HINT_ACCOUNT_HIDDEN, 'busy': 'Vorschlag wird gelesen …', 'button': 'Als Buchungssatz',
    'title': 'Aus der Lesung eine Zeile im Buchungssatz-Editor vorbefüllen (speichert nicht)',
}


def _receipt_links_block(db, booking_id, propose=False):
    """Der Abschnitt „Belege“ der Maske einer vorhandenen Buchung: die verknüpften Belege (Ansehen, Herunterladen, Lösen), eine Suche
    nach Belegen zum Zuordnen. Er steht NACH dem Formular – kein Feld darin hat einen Namen, das Speichern der Maske schreibt ihn
    nie mit; die Daten kommen als JSON in den Skriptblock (``script_json``), das Skript baut die Tabellen nur über ``textContent``.

    ``propose``: die Maske einer Bankbewegung (nur sie hat den Editor). Dann trägt der Skriptblock die festen Texte des Knopfs „Als Buchungssatz“
    (``TX_PROPOSE``, ``PROPOSE_TEXTS``), sonst ``null`` – und es gibt keinen Knopf."""
    return (
        f'<h3>Belege</h3><div id="txReceipts" data-booking="{int(booking_id)}"></div>'
        '<div class="rowWithObjects">'
        f'<input type="search" id="txReceiptQuery" maxlength="{SEARCH_MAX_LENGTH}" placeholder="Nummer, Dateiname oder Info" '
        'onkeydown="if (event.key === \'Enter\') { event.preventDefault(); txReceiptSearch(); }">'
        '<button type="button" class="coloredButton btn-sm bg-blue" onclick="txReceiptSearch()">Beleg suchen</button>'
        '</div>'
        '<div id="txReceiptResults"></div>'
        '<script>' + LINK_WIDGET_JS
        + f'var TX_LINK_BOOKING_ID = {int(booking_id)};\n'
        + f'var TX_RECEIPTS = {script_json(linked_documents(db, booking_id))};\n'
        + f'var TX_PROPOSE = {script_json(PROPOSE_TEXTS if propose else None)};\n'
        + TX_LINK_JS + '</script>')


def invoice_option_label(number, name, due):
    """Der Text einer offenen Rechnung in der Auswahl „Rechnung“ der Maske: Nummer, Kunde, offener Betrag (Euro). Roh – wer ihn ausgibt, maskiert ihn."""
    return f"{number} — {name} — offen {fmt_eur(due)}"


# Skonto in der Buchungsmaske (seit 2.9.0): Der Haken ``skontoBox`` (Formularfeld ``skonto``) in der versteckten Zeile ``skontoRow``. ``skoMask`` liest die gewählte Option der Auswahl
# ``invoice_id`` (``data-skonto-open``, ``data-skonto-limit``), das Betragsfeld ``amount`` und ``data-used`` der Zeile; ``skoRest`` (``SKONTO_JS``) ist die eine Regel. Die Bausteine
# ``skoCents``, ``skoEuro``, ``skoRest``, ``skoShow`` stehen in ``pages_invoice.SKONTO_JS`` (dieselben wie auf der Rechnungsseite).
SKONTO_MASK_JS = """function skoMask() {
  var select = document.querySelector('select[name="invoice_id"]'), row = document.getElementById('skontoRow');
  var box = document.getElementById('skontoBox'), amount = document.getElementById('amount'), label = document.getElementById('skontoRest');
  if (!select || !row || !box || !amount || !label) { return; }
  var option = select.options[select.selectedIndex], rest = 0;
  if (option && option.hasAttribute('data-skonto-limit')) {
    rest = skoRest(skoCents(option.getAttribute('data-skonto-open')), skoCents(option.getAttribute('data-skonto-limit')),
                   skoCents(amount.value) - skoCents(row.getAttribute('data-used')));
  }
  skoShow(row, box, label, rest);
}
function skoMaskInit() {
  var select = document.querySelector('select[name="invoice_id"]'), amount = document.getElementById('amount');
  var take = document.querySelector('#invoiceSuggestion button');
  if (select) { select.addEventListener('change', skoMask); }
  if (amount) { amount.addEventListener('input', skoMask); }
  if (take) { take.addEventListener('click', skoMask); }       // „Übernehmen“ setzt den Wert der Auswahl ohne Änderungsereignis (sein onclick läuft zuerst)
  skoMask();
}
"""


# ── Zahlungseingänge zu offenen Rechnungen (der Kasten über der Buchungsliste, seit 2.8.1) ───────────────────────────────────────────
PAY_SUGGEST_LIMIT = 20          # so viele Zeilen zeigt der Kasten höchstens; darunter „… und n weitere“
PAY_BADGE_LIMIT = 500           # so viele Paare liest die Übersicht je Seite höchstens – EINMAL, für den Kasten (davon die ersten ``PAY_SUGGEST_LIMIT``) und für die Abzeichen der Liste
PAY_FAILED = 'Die Zahlung konnte nicht zugeordnet werden.'
PAY_CERTAIN_MIN = 2             # ab so vielen eindeutigen Zeilen im Kasten steht der Knopf „Alle eindeutigen zuordnen“
PAY_PURPOSE_LIMIT = 300         # so viele Zeichen des Verwendungszwecks stehen höchstens als ``title`` an der Zelle des Auftraggebers

# „Zuordnen“ ruft den bestehenden Weg (POST /invoice/link-payment, ohne Betrag: so viel wie möglich); das Skript der Fußzeile hängt das CSRF-Token
# an. Erfolg: die Seite unter derselben Adresse neu laden – der Vorschlag ist dann weg. Fehler: der Klartext der Antwort über appMsg (textContent),
# die Zeile bleibt. Nur var und function; die IDs stehen als Zahl im Aufruf. **Mit Skonto (seit 2.9.0):** Bei einem Vorschlag mit dem Betrag nach Abzug des Skontos steht neben
# „Zuordnen“ der Knopf „Mit Skonto zuordnen“ – er ruft ``payAssign(…, true)`` und schickt ``skonto: true``, sonst nie; der Klick ist die Entscheidung. Beide Knöpfe der Zeile sind
# gesperrt, solange die Anfrage läuft (ein Doppelklick ordnet nicht doppelt zu, auch nicht über den anderen Knopf).
# **„Alle eindeutigen zuordnen“ (seit 2.9.2):** ``payAssignAll`` fragt über ``appConfirm`` nach und ordnet dann die Zeilen mit ``data-certain="1"`` NACHEINANDER über denselben Weg zu
# (``payLink``, nie mit Skonto, mit dem gezeigten Betrag ``data-amount`` als ``amount_paid`` und ``exact: true``: Hat sich der Stand inzwischen geändert, lehnt der Server die Zeile ab, statt weniger
# zuzuordnen); solange es läuft, sind alle Knöpfe des Kastens gesperrt. Gelingt alles, lädt die Seite neu wie bei ``payAssign``; sonst verschwinden die gelungenen Zeilen, die Knöpfe sind wieder frei
# (der Sammelknopf zählt die übrigen Zeilen neu und entfällt unter zwei), ``appMsg`` nennt, wie viele zugeordnet wurden, wie viele nicht und den ersten Grund (nur als Text), und ``refreshTable()`` – wo die
# Seite es kennt – holt Liste, Abzeichen und Kasten neu.
PAY_SUGGEST_JS = r'''function payReload() {
    // ohne eine alte Meldung in der Adresse neu laden (``err`` eines früheren, gescheiterten Speicherns)
    var query = new URLSearchParams(window.location.search);
    query.delete('err');
    var rest = query.toString();
    window.location.href = window.location.pathname + (rest ? '?' + rest : '');
}
function payLock(buttons, locked) {
    var i;
    for (i = 0; i < buttons.length; i++) { buttons[i].disabled = locked; }
}
function payLink(invoiceId, bookingId, skonto, exactAmount) {
    // ordnet zu und liefert den Grund einer Ablehnung als Text, bei Erfolg ''; scheitert nie. Mit exactAmount nur genau dieser Betrag (der gezeigte): Hat sich der Stand geändert, lehnt der Server ab
    var request = {invoice_id: invoiceId, transaction_id: bookingId};
    if (skonto === true) { request.skonto = true; }
    if (exactAmount !== undefined) { request.amount_paid = exactAmount; request.exact = true; }
    return fetch('/invoice/link-payment', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(request)
    }).then(function (r) { return r.json(); }).then(function (data) {
        return data.success ? '' : (data.error || PAY_FAILED);
    }).catch(function (error) { return appErrorText(error, PAY_FAILED); });
}
function payAssign(invoiceId, bookingId, button, skonto) {
    var cell = button.parentNode, buttons = cell && cell.querySelectorAll ? cell.querySelectorAll('button') : [button];
    payLock(buttons, true);      // ein Doppelklick ordnet nicht doppelt zu
    payLink(invoiceId, bookingId, skonto).then(function (problem) {
        if (!problem) { payReload(); return; }
        payLock(buttons, false);
        appMsg(problem, 'error');
    });
}
function payAssignRows(rows, index, outcome) {
    if (index >= rows.length) { return Promise.resolve(outcome); }
    var row = rows[index];
    return payLink(parseInt(row.getAttribute('data-invoice'), 10), parseInt(row.getAttribute('data-booking'), 10), false,
                   parseFloat(row.getAttribute('data-amount'))).then(function (problem) {
        if (problem) { outcome.failed += 1; outcome.first = outcome.first || problem; } else { outcome.done.push(row); }
        return payAssignRows(rows, index + 1, outcome);
    });
}
function payAssignAll(button) {
    var box = document.getElementById('paySuggest'), rows = box ? box.querySelectorAll('tr[data-certain="1"]') : [];
    if (!rows.length) { return; }
    appConfirm(rows.length + ' Zahlungseingänge den genannten Rechnungen zuordnen?', function () {
        var buttons = box.querySelectorAll('button');
        payLock(buttons, true);
        payAssignRows(rows, 0, {done: [], failed: 0, first: ''}).then(function (outcome) {
            var i;
            if (!outcome.failed) { payReload(); return; }
            for (i = 0; i < outcome.done.length; i++) { outcome.done[i].parentNode.removeChild(outcome.done[i]); }
            // übrig sind die Zeilen, die nicht gingen: Der Sammelknopf zählt sie neu und entfällt unter zwei (ein einzelner Rest hat seinen eigenen Knopf)
            if (outcome.failed < 2) { button.parentNode.removeChild(button); } else { button.textContent = button.textContent.replace(/\d+/, String(outcome.failed)); }
            payLock(buttons, false);
            appMsg(outcome.done.length + ' zugeordnet, ' + outcome.failed + ' nicht: ' + outcome.first, 'error');
            if (typeof refreshTable === 'function') { refreshTable(); }      // die Liste und die Abzeichen (und dieser Kasten) sind danach frisch
        });
    });
}
'''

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
                             f'onclick="payAssign({int(invoice["id"])}, {int(movement["id"])}, this, true)">{esc(PAY_SKONTO_BUTTON)}</button>')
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
            f'onclick="payAssign({int(invoice["id"])}, {int(movement["id"])}, this)">Zuordnen</button>{skonto_button}</td></tr>\n')
    more = len(overview.items) - len(shown) + overview.more
    more = f'<p class="hint">… und {int(more)} weitere</p>\n' if more else ''
    with_all = certain_rows >= PAY_CERTAIN_MIN
    all_button = (f'<p><button type="button" class="coloredButton btn-sm bg-green" onclick="payAssignAll(this)">{esc(PAY_CERTAIN_BUTTON)} ({certain_rows})</button></p>\n'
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
                     from_invoice=None, revenue_coa_id=None, err=None):
    """Generate transactions page with edit functionality.

    from_invoice: Rechnungs-ID – belegt die Eingabemaske als Zahlungs-Buchung
    zu dieser Rechnung vor (todo #2); Nutzer ergänzt nur Datum + Bankkonto – und, wenn für den
    Steuersatz der Rechnung kein Erlöskonto hinterlegt ist, das Erlöskonto (``revenue_coa_id``
    ist dann die Vorwahl, z. B. von der Rechnungsseite).
    err: Grund, warum eine Aktion der Liste abgelehnt wurde (Löschen einer Buchung, ``/transactions/delete``);
    Klartext aus der Adresse, nur als JSON im Skriptblock und per ``appMsg`` angezeigt.
    """
    # Header2: Konten als kompaktes Dropdown (treibt weiter die clientseitige
    # filterTransactions-Logik) + Such-/Waehrungs-/Betrags-Filter daneben.
    accounts = db.fetch_accounts()
    account_checkboxes = (
        '<div><label><input type="checkbox" id="account_all" checked '
        'onchange="toggleAllAccounts()"> <strong>Alle</strong></label></div>'
        '<hr style="margin:5px 0;border:none;border-top:1px solid #888;">'
    )
    for account in accounts:
        account_id = account[0]
        account_name = _html.escape(str(account[1] or ''))
        account_iban = _html.escape(str(account[3] or ''))  # fuer Filterung
        account_checkboxes += (
            f'<div><label><input type="checkbox" id="account_{account_id}" '
            f'name="account_{account_id}" data-iban="{account_iban}" checked '
            f'onchange="syncAllAccountsAndFilter()"> {account_name}</label></div>'
        )

    # Panel als Overlay per Inline-Style (cache-unabhängig: erscheint über dem
    # Seiteninhalt, statt eine 2. Header-Zeile zu erzeugen). Hintergrund/Padding
    # kommen aus der bereits vorhandenen Klasse rectRounded.
    header2_content = f'''<div class="rowWithObjects">
        <div style="position:relative; display:inline-block;">
            <button type="button" id="acctMenuBtn" onclick="toggleAcctMenu(event)">🏦 Konten <span id="acctMenuLabel">(alle)</span> ▾</button>
            <div class="rectRounded" id="acctMenuPanel" style="display:none; position:absolute; top:100%; left:0; z-index:50; min-width:220px; max-height:340px; overflow-y:auto; white-space:nowrap; box-shadow:0 2px 8px rgba(0,0,0,.25);">{account_checkboxes}</div>
        </div>
        <div>🔍 <input type="text" id="txSearch" placeholder="Empfänger / Verwendungszweck" oninput="filterTransactions()" style="width: 240px;"></div>
        <div><button type="button" id="rowModeBtn" onclick="toggleRowMode()" title="Textanzeige umschalten: Kompakt (eine Zeile mit …) oder Voll (Text bricht um)">▤ Kompakt</button></div>
        <div>
            <label>Währung:</label>
            <select id="currencyFilter" onchange="filterTransactions()">
                <option value="" selected>Alle</option>
                <option value="EUR">EUR</option>
                <option value="USD">USD</option>
                <option value="GBP">GBP</option>
                <option value="CHF">CHF</option>
            </select>
        </div>
        <div>
            <label>Min. Betrag:</label> <input type="number" step="0.01" class="noButtons" id="minAmount" onchange="filterTransactions()" style="width: 80px;">
            <label>Max. Betrag:</label> <input type="number" step="0.01" class="noButtons" id="maxAmount" onchange="filterTransactions()" style="width: 80px;">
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
    customer_map = {c[0]: _html.escape(str(c[2] or c[3] or '')) for c in customers}
    coa_accounts = db.fetch_chart_of_accounts()
    coa_map      = {c[0]: _html.escape(str(c[2])) for c in coa_accounts}
    # Für den Hinweistext der Zelle „SKR“ („Soll an Haben“, ``sides_title``): Nummer und Name je Konto, roh, und die Zahlungskonten
    coa_labels   = {c[0]: f'{c[2]} {c[3] or ""}'.strip() for c in coa_accounts}
    liquid_coa_ids = db.get_payment_coa_ids()
    private_coa_ids = {c[0] for c in coa_accounts if 2100 <= c[2] < 2200}

    # Determine form title and button text
    form_title  = "Transaktion bearbeiten" if edit_trans else "Neue Transaktion"
    submit_text = "Transaktion aktualisieren" if edit_trans else "Transaktion hinzufügen"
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
                           f'onclick="this.form.elements[\'invoice_id\'].value = \'{int(best_invoice["id"])}\'">Übernehmen</button></div>')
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
    follow = ' oninput="splitNumbers()"' if is_bank_form else ''              # neue Zeilen des Editors tragen sie mit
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
        '<button type="button" onclick="applySuggestion()"'
        ' class="coloredButton btn-sm bg-blue"'
        ' title="SKR-Konto und Steuersatz der letzten Buchung dieses Empf\u00e4ngers'
        ' \u00fcbernehmen, n\u00e4chste Beleg-Nr. eintragen (speichert nicht)">'
        '\U0001FA84 Vorschlag</button>'
        '<input type="hidden" name="suggest_range_id" id="suggestRangeId" value="">')
    if read_only:
        form_buttons = '<button type="button" onclick="window.location.href=\'/transactions\'" class="coloredButton btn-sm bg-gray">Abbrechen</button>'
    elif edit_trans:
        form_buttons = ('<input type="submit" value="Aktualisieren" class="coloredButton btn-sm bg-green">'
                        f'{suggest_button}'
                        '<button type="button" onclick="window.location.href=\'/transactions\'" class="coloredButton btn-sm bg-gray">Abbrechen</button>')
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
            # Was das ✕ beim Speichern tut (Database.remove_split_row): Eine importierte Buchung und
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
            on_amount = '' if locked else ' oninput="splitAmount(this)"'
            on_rate = '' if locked else ' oninput="splitTax(this)"'
            if locked:
                coa_cell = (f'<select title="{_attr(sel_label)}" disabled>{opts}</select>'
                            f'<input type="hidden" autocomplete="off" name="split_coa" value="{_attr(sel_coa)}">')
            else:
                # title zeigt den vollen Kontonamen – in der schmalen Spalte
                # schneidet das Auswahlfeld lange SKR-Bezeichnungen ab.
                coa_cell = (f'<select name="split_coa" autocomplete="off" title="{_attr(sel_label)}"'
                            f' onchange="this.title = this.selectedOptions[0].text">'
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
                f'<td><a href="javascript:void(0)" class="action-icon delete-icon"'
                f' title="{remove_title}" onclick="splitRemove(this)">&#10005;</a></td>'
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
                '<button type="button" onclick="splitAdopt()"'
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
                <button type="button" onclick="splitAdd()" class="coloredButton btn-sm bg-blue">+ Teilbuchung</button>
                {adopt_widget}
                <span id="splitSummary"></span>
            </div>
            <script>
                // var statt const: openEditForm spielt dieses Skript bei jeder
                // geöffneten Maske erneut ein. Ein zweites const im selben
                // globalen Scope wirft und riss den ganzen Block mit sich.
                var SPLIT_BANK_AMOUNT = {bank_amount};
                var SPLIT_HIDDEN_EFFECT = {hidden_amount};
                var SPLIT_LOCKED_CONFIRM = {script_json(SPLIT_LOCKED_REMOVE_CONFIRM)};

                function splitTop(name) {{
                    // Was oben in der Maske steht – jetzt, nicht beim Öffnen –, in EINER Zeile: Das Feld einer Zeile nimmt keinen Umbruch an
                    const lines = document.querySelector('form[action="/transactions/add"]').elements[name].value.split(/[\\r\\n]+/);
                    return lines.length < 2 ? lines[0] : lines.map(line => line.trim()).filter(Boolean).join(' ');
                }}
                function splitRows() {{
                    return [...document.querySelectorAll('#splitTable tr.splitRow')];
                }}
                function splitBankRows() {{
                    // Umbuchungen (data-nobank) bewegen kein Geld auf dem
                    // Bankkonto und bleiben deshalb aus der Summe heraus.
                    return splitRows().filter(r => !r.dataset.nobank);
                }}
                function splitEffect(r) {{
                    // data-sign: Übertrag mit dem Konto der Bank auf der anderen Seite zählt gegenläufig
                    const sign = r.dataset.sign === undefined ? 1 : parseFloat(r.dataset.sign);
                    return sign * (parseFloat(r.querySelector('.splitAmount').value) || 0);
                }}
                function splitSum(without) {{
                    return splitBankRows().filter(r => !(without || []).includes(r)).reduce((sum, r) => sum + splitEffect(r), 0);
                }}
                function splitRestText(without) {{
                    // Der offene Betrag für eine neue Zeile: in ganzen Cent, leer ohne Rest. ``without``: Zeilen, die ihr weichen
                    const rest = Math.round((SPLIT_BANK_AMOUNT - splitSum(without)) * 100) / 100;
                    return rest !== 0 ? rest.toFixed(2) : '';
                }}
                function splitRecalc() {{
                    const sum = splitSum();
                    const rest = Math.round((SPLIT_BANK_AMOUNT - sum) * 10000) / 10000;
                    const el = document.getElementById('splitSummary');
                    if (!splitRows().length) {{ el.textContent = ''; return; }}
                    // Kein Speicher-Block: ein offener Rest ist erlaubt und
                    // wird in der Übersicht als "Rest" statt Haken angezeigt.
                    var de = {{minimumFractionDigits: 2, maximumFractionDigits: 4}};
                    el.textContent = 'Summe ' + sum.toLocaleString('de-DE', de) + ' von '
                        + SPLIT_BANK_AMOUNT.toLocaleString('de-DE', de) + (rest === 0 ? ' ✓' : ' — Rest ' + rest.toLocaleString('de-DE', de))
                        // der Übertrag zwischen eigenen Konten steht nicht im Editor: sagen, warum „von“ nicht der Betrag der Bewegung ist
                        + (SPLIT_HIDDEN_EFFECT !== 0 ? ' (ohne den Übertrag von ' + SPLIT_HIDDEN_EFFECT.toLocaleString('de-DE', de) + ')' : '');
                    el.className = rest === 0 ? 'successColor' : 'warnColor';
                }}
                function splitTax(input) {{
                    const row = input.closest('tr');
                    const amount = parseFloat(row.querySelector('.splitAmount').value) || 0;
                    const rate = parseFloat(input.value) || 0;
                    row.querySelector('.splitTax').value = amount !== 0 && rate !== 0 ? (amount * rate / (100 + rate)).toFixed(2) : '';
                }}
                function splitAmount(input) {{
                    // Der Betrag ist brutto: Mit ihm ändert sich die enthaltene Steuer.
                    // Ohne Steuersatz bleibt ein eingetragener Steuerbetrag stehen.
                    const rate = input.closest('tr').querySelector('.splitRate');
                    if (parseFloat(rate.value)) splitTax(rate);
                    splitRecalc();
                }}
                function splitLetters(index) {{
                    // A … Z, AA, AB …
                    const last = String.fromCharCode(65 + index % 26);
                    return index < 26 ? last : splitLetters(Math.floor(index / 26) - 1) + last;
                }}
                function splitNumbers(only) {{
                    // Eine neue Zeile (data-docnr: was das Skript zuletzt eintrug) trägt die Beleg-Nr. von oben, bis jemand ihre ändert – mit data-letter
                    // samt dem Buchstaben ihres Platzes oder, ist er vergeben, dem nächsten freien. ``only``: nur diese Zeile
                    const base = splitTop('document_nr').trim(), rows = splitRows(), fields = rows.map(r => r.querySelector('[name=split_docnr]'));
                    rows.forEach((row, index) => {{
                        if ((only && row !== only) || row.dataset.docnr !== fields[index].value) return;
                        const taken = fields.filter((_, i) => i !== index).map(field => field.value.trim());
                        let place = index;
                        while (taken.includes(base + '_' + splitLetters(place))) place++;
                        fields[index].value = base && row.dataset.letter ? base + '_' + splitLetters(place) : base;
                        row.dataset.docnr = fields[index].value;
                    }});
                }}
                function splitAdd() {{
                    const tpl = document.querySelector('#splitTable tr.splitTemplate');
                    const row = tpl.cloneNode(true);
                    row.className = 'splitRow';
                    row.style.display = '';
                    // Vorbefüllen mit Restbetrag und dem, was oben steht –
                    // danach ist die Teilbuchung eigenständig, nur ihre Beleg-Nr. folgt noch (splitNumbers).
                    row.querySelector('.splitAmount').value = splitRestText();
                    row.querySelector('[name=split_text]').value = splitTop('text');
                    row.dataset.docnr = '';
                    row.dataset.letter = '1';
                    tpl.parentNode.insertBefore(row, tpl);
                    splitNumbers(row);
                    splitRecalc();
                }}
                function splitRemove(link) {{
                    const row = link.closest('tr');
                    const drop = () => {{ row.remove(); splitRecalc(); }};
                    // Das Speichern entfernt mit einer gesperrten Zeile (Zahlungssatz) die ganze Zuordnung: erst nach der Rückfrage verschwindet die Zeile
                    if (row.classList.contains('splitLocked')) {{ appConfirm(SPLIT_LOCKED_CONFIRM, drop); }}
                    else {{ drop(); }}
                }}
                function splitAdopt() {{
                    // Bestehende Buchung per ID zuordnen: Zeile mit ihrer ID
                    // anlegen; das Speichern setzt ParentBooking_ID. Auch Steuersatz
                    // und -betrag kommen in die Zeile – sonst bliebe sie leer und die
                    // Buchung verlöre ihre Steuer.
                    const sel = document.getElementById('adoptSelect');
                    const opt = sel.options[sel.selectedIndex];
                    if (!opt || !opt.value) return;
                    const tpl = document.querySelector('#splitTable tr.splitTemplate');
                    const row = tpl.cloneNode(true);
                    row.className = 'splitRow';
                    row.style.display = '';
                    row.querySelector('[name=split_id]').value = opt.value;
                    row.querySelector('[name=split_state]').value = opt.dataset.state;
                    row.querySelector('.splitAmount').value = opt.dataset.amount;
                    row.querySelector('[name=split_docnr]').value = opt.dataset.docnr || '';
                    row.querySelector('[name=split_text]').value = opt.dataset.text || '';
                    row.querySelector('[name=split_tax_rate]').value = opt.dataset.rate || '';
                    row.querySelector('[name=split_tax_amount]').value = opt.dataset.tax || '';
                    // Die Zeile zeigt jetzt die Steuer der Buchung: Leert der Nutzer beide Felder, ist das gewollt.
                    // Ohne Steuer in der Option gibt es nichts zu leeren – die Marke bleibt leer.
                    if (opt.dataset.rate || opt.dataset.tax) row.querySelector('[name=split_tax_shown]').value = '1';
                    // Ein Wert mit Bruchteilen eines Cents steht mit vier Stellen da: Das Zahlenfeld muss ihn annehmen
                    row.querySelectorAll('.splitAmount, .splitTax').forEach(function (input) {{
                        input.step = /[.][0-9]{{3,}}$/.test(input.value) ? '0.0001' : '0.01';
                    }});
                    const coaSel = row.querySelector('[name=split_coa]');
                    if (opt.dataset.coa) coaSel.value = opt.dataset.coa;
                    tpl.parentNode.insertBefore(row, tpl);
                    opt.remove();
                    splitRecalc();
                }}
                splitRecalc();
            </script>
    '''

    if is_bank_form:
        s+= f'''
            <div class="rowWithObjects" style="margin-top:12px;">{form_buttons}</div>
    '''
    s+= '''
            <div id="suggestNote" class="muted" style="margin-top:6px;"></div>
            </form>
    '''
    # ── Skonto (2.9.0): der Haken „Rest … als Skonto ausbuchen“ ────────────────
    # Das Skript steht im rechten Bereich, den ``openEditForm`` austauscht (es läuft dort neu); es hängt sich an die Auswahl „Rechnung“ und an das Betragsfeld, zeigt den Haken nur, wo
    # der Rest nach dem Betrag ins Skonto der gewählten Rechnung passt, und nimmt ihn beim Verstecken zurück. Nur var und function (Präfix sko), gesetzt wird nur über textContent.
    if skonto_line:
        s += ('<script>\n' + SKONTO_JS + SKONTO_MASK_JS + 'skoMaskInit();\n</script>\n')
    # ── Vorschlagsfunktion (todo #1) ─────────────────────────────────────────
    # Füllt die Maske aus der Historie, speichert aber nichts – der Nutzer
    # bleibt im Formular und kann alles überschreiben.
    s+= f'''
            <script>
                var SUGGEST_IS_BANK = {str(bool(is_bank_form)).lower()};
                var SUGGEST_TX_ID = {transaction_id or 0};

                function suggestNote(msg, cls) {{
                    const el = document.getElementById('suggestNote');
                    el.textContent = msg || '';
                    el.className = cls || 'muted';
                }}

                function applySuggestion() {{
                    const form = document.querySelector('form[action="/transactions/add"]');
                    const recipient = (form.elements['recipient'] || {{}}).value || '';
                    suggestNote('Suche in der Historie …');
                    fetch('/transactions/suggest?id=' + SUGGEST_TX_ID
                          + '&recipient=' + encodeURIComponent(recipient)
                          + '&date=' + encodeURIComponent(form.elements['date'].value))
                        .then(r => r.json())
                        .then(d => {{
                            // Inzwischen steht eine andere Maske da: Die Antwort gehört nicht zu ihr
                            if (form !== document.querySelector('form[action="/transactions/add"]')) return;
                            if (!d.ok) {{ suggestNote(d.message || 'Kein Vorschlag möglich.', 'warnColor'); return; }}
                            // Eine vorhandene Beleg-Nr. bleibt: Sie ist die des Belegs
                            const numbered = !!d.document_nr && !form.elements['document_nr'].value.trim();
                            if (numbered) {{
                                form.elements['document_nr'].value = d.document_nr;
                                if (SUGGEST_IS_BANK) splitNumbers();
                                document.getElementById('suggestRangeId').value = d.range_id || '';
                            }}
                            const onlyNumber = numbered ? ' Nur die Beleg-Nr. ist eingetragen.' : '';
                            const rows = d.rows || [];
                            if (!rows.length) {{ suggestNote((d.message || 'Keine Buchung zum Übernehmen.') + onlyNumber, 'warnColor'); return; }}
                            if (SUGGEST_IS_BANK && !splitRestText(suggestFreeRows())) {{
                                suggestNote('Die Bewegung ist schon ganz zugeordnet.' + onlyNumber, 'warnColor');
                                return;
                            }}
                            if (SUGGEST_IS_BANK && rows.length > 1) {{
                                if (!confirm(
                                        'Die letzte Buchung von "' + d.source_recipient + '" war ein Split mit '
                                        + rows.length + ' Teilbuchungen.\\n\\nAufteilung übernehmen? '
                                        + 'Beträge müssen anschließend angepasst werden.')) {{
                                    suggestNote('Aufteilung nicht übernommen.' + onlyNumber);
                                    return;
                                }}
                            }} else if (d.similar && !confirm(
                                    'Von diesem Empfänger gibt es keine Buchung, nur eine von "' + d.source_recipient
                                    + '".\\n\\nKonto und Steuersatz trotzdem übernehmen?')) {{
                                suggestNote('Nichts übernommen.' + onlyNumber);
                                return;
                            }}
                            if (SUGGEST_IS_BANK) suggestFillSplit(rows);
                            else suggestFillForm(rows.find(r => !r.nobank) || rows[0]);
                            suggestNote('Übernommen aus der Buchung vom ' + d.source_date
                                        + ' (' + d.source_recipient + ') – nichts gespeichert.'
                                        + (!SUGGEST_IS_BANK && rows.length > 1 ? ' Sie war eine Aufteilung – hier steht nur ihre erste Zahlung.' : ''),
                                        'successColor');
                        }})
                        .catch(error => suggestNote(appErrorText(error, 'Vorschlag konnte nicht geladen werden.'), 'errorColor'));
                }}

                function suggestFillForm(row) {{
                    const form = document.querySelector('form[action="/transactions/add"]');
                    if (row.coa_id && form.elements['coa_id']) form.elements['coa_id'].value = row.coa_id;
                    const rateEl = document.getElementById('tax_rate');
                    if (rateEl) {{ rateEl.value = row.tax_rate || ''; calculateTax(); }}
                }}

                // Die Zeilen, die einer Vorlage weichen. Eine gesperrte (Zahlungssatz) bleibt: Fiele sie aus dem Formular, entfernte das Speichern
                // die ganze Zuordnung.
                function suggestFreeRows() {{
                    return [...document.querySelectorAll('#splitTable tr.splitRow:not(.splitLocked)')];
                }}

                function suggestFillSplit(rows) {{
                    // Ein Vorschlag ersetzt die Kontierung, er ergänzt sie nicht – aber nur, wenn die Bewegung ohne die vorhandenen Zeilen etwas
                    // offen hat: Sonst fielen sie weg, und nichts käme an ihre Stelle (das Speichern löschte ihre Sätze).
                    const free = suggestFreeRows();
                    const open = splitRestText(free);
                    if (!open) return;
                    free.forEach(r => r.remove());
                    if (rows.length === 1) {{
                        // Konto und Steuersatz kommen aus der Vorlage, Betrag, Steuer und Verwendungszweck aus DIESER Bewegung
                        const row = suggestAppendRow(Object.assign({{}}, rows[0], {{amount: open, text: splitTop('text')}}));
                        splitTax(row.querySelector('.splitRate'));
                    }} else {{
                        // Eine Aufteilung behält ihre Beträge samt Steuer: Die Rückfrage sagt, dass sie anzupassen sind
                        rows.forEach(row => suggestAppendRow(row, true));
                    }}
                    splitRecalc();
                }}

                // Eine neue Zeile des Editors aus der Vorlage: für den Vorschlag aus der Historie (suggestFillSplit) und für den Buchungsvorschlag aus
                // einem Beleg (txPropose). Sie trägt die Beleg-Nr. der Maske, mit ``letter`` samt Buchstabe (splitNumbers). Sie steht als letzte Funktion dieses
                // Blocks – der Lauf in tests/test_split_editor_payment_rows_locked.py nimmt den Block ab suggestFillSplit bis zum Ende.
                function suggestAppendRow(row, letter) {{
                    var tpl = document.querySelector('#splitTable tr.splitTemplate');
                    var tr = tpl.cloneNode(true);
                    tr.className = 'splitRow';
                    tr.style.display = '';
                    tr.querySelector('.splitAmount').value = row.amount || '';
                    if (row.coa_id) tr.querySelector('[name=split_coa]').value = row.coa_id;
                    // Umbuchung: Gegenkonto und Markierung mitnehmen, sonst
                    // würde aus dem Privatanteil eine Bankbewegung.
                    tr.querySelector('[name=split_counter_coa]').value = row.counter_coa_id || '';
                    if (row.nobank) tr.dataset.nobank = '1';
                    tr.querySelector('[name=split_tax_rate]').value = row.tax_rate || '';
                    tr.querySelector('[name=split_tax_amount]').value = row.tax_amount || '';
                    tr.querySelector('[name=split_text]').value = row.text || '';
                    tr.dataset.docnr = '';
                    if (letter) tr.dataset.letter = '1';
                    tpl.parentNode.insertBefore(tr, tpl);
                    splitNumbers(tr);
                    return tr;
                }}
            </script>
    '''
    if not is_bank_form and not prefill:
        s+= '''
            <script>
                // Automatische Berechnung des Steuerbetrags.
                // amount ist der BRUTTO-Betrag; berechnet wird die darin
                // enthaltene USt: tax = brutto * satz / (100 + satz).
                // Das Feld bleibt manuell überschreibbar (Skonto, Mischsätze).
                function calculateTax() {
                    const amount = parseFloat(document.getElementById('amount').value) || 0;
                    const rateField = document.getElementById('tax_rate').value;
                    const taxRate = parseFloat(rateField) || 0;
                    if (amount !== 0 && taxRate !== 0) {
                        const taxAmount = amount * taxRate / (100 + taxRate);
                        document.getElementById('tax_amount').value = taxAmount.toFixed(2);
                    } else if (rateField.trim() === '' || taxRate === 0) {
                        // Steuersatz geleert/0: alten Steuerbetrag mit entfernen –
                        // sonst rechnet die EÜR (Netto = Betrag − Steuer) mit
                        // einem Betrag, zu dem es keinen Satz mehr gibt.
                        document.getElementById('tax_amount').value = '';
                    }
                }
                document.getElementById('amount').addEventListener('input', calculateTax);
                document.getElementById('tax_rate').addEventListener('input', calculateTax);
            </script>
    '''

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
                <button onclick="document.getElementById('fileInput').click()">Oder Dateien auswählen</button>
            </div>
'''
    s+= '''            <div id="uploadStatus"></div>
        </div><!-- Ende rectRounded Upload -->
    </div><!-- Ende gridRightCol -->

    <script>
        ['dragenter', 'dragover', 'dragleave', 'drop'].forEach(eventName => {
            document.body.addEventListener(eventName, (e) => {
                e.preventDefault();
                e.stopPropagation();
            }, false);
        });

        // Die Ablage (#dropZone, #fileInput, #uploadStatus) steht im rechten Bereich, den openEditForm per innerHTML austauscht – danach sind es
        // neue Elemente. Darum hängen die Hörer am body (nicht an document: die Schleife oben stoppt die Ereignisse dort) und suchen die Ablage
        // bei jedem Ereignis neu; ein Hörer an einem Element ginge mit dem Austausch verloren. Im Demo-Modus fehlen Ablage und Dateiauswahl:
        // Die Hörer finden dann nichts und tun nichts.
        const dropZoneOf = (e) => {
            const target = e.target && e.target.nodeType === 3 ? e.target.parentElement : e.target;   // ein Textknoten als Ziel: sein Element
            return target && target.closest ? target.closest('#dropZone') : null;
        };
        document.body.addEventListener('dragenter', (e) => { const zone = dropZoneOf(e); if (zone) zone.classList.add('hover'); });
        document.body.addEventListener('dragleave', (e) => { const zone = dropZoneOf(e); if (zone) zone.classList.remove('hover'); });
        document.body.addEventListener('drop', (e) => {
            const zone = dropZoneOf(e);
            if (!zone) return;
            zone.classList.remove('hover');
            uploadFiles(e.dataTransfer.files);
        });
        document.body.addEventListener('change', (e) => {
            if (e.target && e.target.id === 'fileInput') uploadFiles(e.target.files);
        });

        let currentImportId = null;

        // Die Vorschau besteht aus Knoten, nie aus Markup: Was aus Datei oder Datenbank kommt (Dateiname, Empfänger, Zweck, Befund-Schlüssel),
        // geht nur über textContent oder dataset in die Seite.
        function str(v) { return (v === null || v === undefined) ? '' : String(v); }
        function el(tag, cls, text) {
            const node = document.createElement(tag);
            if (cls) node.className = cls;
            if (text !== undefined) node.textContent = str(text);
            return node;
        }
        function button(cls, text) {
            const node = el('button', 'coloredButton btn-sm ' + cls, text);
            node.type = 'button';
            return node;
        }
        function clip(v, n) { v = str(v); return v.length > n ? v.substring(0, n) : v; }
        function fmtAmount(a) {
            if (a === null || a === undefined || a === '') return '';
            var n = Number(a);
            if (isNaN(n)) return String(a);
            if (n === 0) n = 0;                             // −0 (ein Auszug schreibt „0,00 S“) steht als 0,00 da, nicht als −0,00
            return n.toLocaleString('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 2}) + ' €';
        }
        // Betrag als Suchtext der Auswahl: deutsch formatiert („1.234,56 €“) und als Zahl („1234.56“) – kein HTML
        function amountSearchText(a) {
            if (a === null || a === undefined || a === '') return '';
            var n = Number(a);
            if (isNaN(n)) return String(a);
            return n.toLocaleString('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 2}) + ' € ' + String(n);
        }

        // Doppel-Uploads verhindern: während Upload/Analyse läuft, weitere
        // Datei-Auswahl bzw. Drops ignorieren und den Auswahl-Button sperren.
        let uploadBusy = false;
        // Knopf, Statusbereich und Dateifeld der Ablage werden bei jedem Gebrauch neu gesucht (siehe oben): Die Maske kann auch während des
        // Hochladens wechseln. Fehlt ein Element (Demo-Modus, Maske gerade getauscht), entfällt der Schritt.
        function dropZoneButton() {
            const zone = document.getElementById('dropZone');
            return zone ? zone.querySelector('button') : null;
        }
        function clearUploadStatus() {
            const box = document.getElementById('uploadStatus');
            if (box) box.replaceChildren();
        }
        function clearPicker() {
            const picker = document.getElementById('fileInput');
            if (picker) picker.value = '';   // gleiche Datei erneut wählbar
        }
        // Die Karten der Vorschau, die noch niemand importiert hat (eine importierte verschwindet)
        function openCards() { return Array.from(document.querySelectorAll('#importPreview [id^="beleg-"]')); }
        function uploadFiles(files) {
            if (files.length === 0) return;
            if (uploadBusy) { appMsg('Upload läuft bereits – bitte warten.', 'warn'); return; }
            // Eine neue Vorschau ersetzt die alte: nie unter einem laufenden Import weg, und eine noch nicht importierte nur auf Nachfrage
            if (importBusy) { clearPicker(); appMsg('Ein Import läuft noch – bitte die Datei danach noch einmal hochladen.', 'warn'); return; }
            const open = openCards().length;
            if (open && !confirm((open === 1 ? 'Ein Kontoauszug in der Vorschau ist' : open + ' Kontoauszüge in der Vorschau sind')
                                 + ' noch nicht importiert. Der neue Upload ersetzt die Vorschau. Trotzdem hochladen?')) { clearPicker(); return; }
            uploadBusy = true;
            lockPreview();
            const startButton = dropZoneButton();
            if (startButton) startButton.disabled = true;
            const waitBox = document.getElementById('uploadStatus');
            if (waitBox) waitBox.replaceChildren(el('p', '', 'Lade hoch & analysiere ...'));
            const formData = new FormData();
            for (let i = 0; i < files.length; i++) { formData.append('files', files[i]); }
            // Lehnt der Server ab, während der Browser noch sendet, kommt seine Antwort nicht an: Die Kennung im Kopf lässt den Satz
            // seiner Ablehnung nachfragen (appUploadReason). Ohne Satz bleibt es bei der Meldung des Browsers. Gesperrt bleibt die Ablage
            // bis nach der Nachfrage (finally).
            const attempt = appUploadAttempt();
            fetch('/upload_receipts', { method: 'POST', headers: { 'X-Upload-Attempt': attempt }, body: formData })
                .then(r => r.json())
                .then(data => {
                    clearUploadStatus();
                    if (data.error) { appMsg('Fehler: ' + data.error, 'error'); return; }
                    renderPreview(data);
                })
                .catch(err => appUploadReason(attempt).then(reason => {
                    clearUploadStatus();
                    appMsg('Fehler beim Hochladen: ' + (reason || err), 'error');
                }))
                .finally(() => {
                    uploadBusy = false;
                    lockPreview();
                    const endButton = dropZoneButton();
                    if (endButton) endButton.disabled = false;
                    clearPicker();
                });
        }

        // Befund-Schlüssel der Plausibilitätsprüfung (importers/plausibility.py);
        // incomplete und ref_differs kommen aus der Vorschau (server/import_preview.py)
        var WARN_LABELS = {
            amount: 'Betrag?', date: 'Datum?', daterange: 'Datum weit weg?',
            empty: 'leer', boiler: 'Kopf-/Fußzeile?', huge: 'Betrag zu groß?',
            incomplete: 'ohne Datum/Betrag – wird nicht importiert',
            ref_differs: 'gleiches Datum und gleicher Betrag, aber andere Bankreferenz als die vorhandene Bewegung'
        };

        // Befunde, die den ganzen Beleg betreffen (BankStatement.warnings)
        var FILE_WARN_LABELS = {
            balance: 'Saldo stimmt nicht: Anfangssaldo + Umsätze ≠ Schlusssaldo – Datei prüfen!',
            split_mismatch: 'Einzelbeträge einer Sammelbuchung ergeben nicht den Gesamtbetrag.',
            skipped_status: 'Nicht gebuchte Umsätze wurden übergangen.',
            bad_entry: 'Mindestens ein Umsatz war nicht lesbar und fehlt.',
            no_iban: 'Keine IBAN im Beleg erkannt.',
            no_transactions: 'Keine Umsätze erkannt.',
            foreign_currency: 'Der Auszug lautet nicht auf Euro – seine Umsätze werden nicht importiert.',
            no_balance: 'Anfangs- oder Schlusssaldo nicht gefunden – die Vollständigkeit des Auszugs ist nicht geprüft.',
            unparsed: 'Mindestens eine Zeile des Auszugs ließ sich nicht lesen – Umsätze können fehlen.',
            no_year: 'Das Jahr des Auszugs wurde nicht erkannt – bitte die Buchungsdaten prüfen.',
            parse_error: 'Der Auszug ließ sich nicht vollständig lesen – Umsätze können fehlen.'
        };

        function statusBadge(status) {
            if (status === 'error') return el('span', 'badge bg-red', 'Konto nicht gefunden');
            if (status === 'warn')  return el('span', 'badge bg-orange', 'Hinweise');
            return el('span', 'badge bg-green', 'OK');
        }

        // Das Ergebnis eines Uploads zeigen. Kam ein Kontoauszug mit Umsätzen dazu, ersetzt seine Vorschau die alte (deren Datei auf dem Server
        // entfällt); sonst bleiben die offenen Karten stehen, darüber steht nur, was mit den Dateien war.
        function renderPreview(data) {
            const host = document.getElementById('importPreview');
            const files = data.files || [];
            const others = data.other_files || [];
            const parts = [];

            if (others.length) {
                const box = el('div', 'rectRounded');
                box.id = 'uploadNotes';
                others.forEach(o => {
                    if (o.status === 'error' || o.status === 'warning')
                        box.append(el('div', 'errorColor', '⚠ ' + str(o.filename) + ': ' + str(o.error)));
                    else if (o.status === 'organized')
                        box.append(el('div', '', str(o.filename) + ': kein Kontoauszug erkannt, keine Umsätze importiert – abgelegt (' + str(o.path) + ')'));
                    else
                        box.append(el('div', '', str(o.filename) + ': kein unterstütztes Format, keine Umsätze importiert – abgelegt'));
                });
                parts.push(box);
            }

            if (!files.length) {
                if (others.length) appMsg('Kein Kontoauszug mit Umsätzen erkannt – es wurde nichts importiert.', 'warn');
                if (openCards().length) Array.from(host.childNodes).forEach(node => { if (node.id !== 'uploadNotes') parts.push(node); });
                else discardImport();
                host.replaceChildren(...parts);
                return;
            }
            discardImport();
            currentImportId = data.import_id;

            const importable = files.filter(f => f.status !== 'error').length;
            const head = el('div', 'rectRounded rowWithObjects');
            head.append(el('strong', '', files.length + ' Kontoauszug/-auszüge erkannt'), ' ');
            if (importable > 1) head.append(button('bg-green btnImportAll', 'Alle importieren'), ' ');
            head.append(button('bg-gray btnDismiss', 'Verwerfen'));
            parts.push(head);

            files.forEach(f => { parts.push(renderCard(f)); });
            host.replaceChildren(...parts);
        }

        function renderCard(f) {
            const fileNo = Number(f.file_index);
            const detId = 'det-' + fileNo;
            const card = el('div', 'rectRounded');
            card.id = 'beleg-' + fileNo;

            const title = el('div');
            title.append(el('strong', '', f.filename), ' ', statusBadge(f.status));
            card.append(title);

            const account = el('div', 'muted');
            account.append((f.bank_code || '') + ' · ' + (f.iban || 'IBAN?') + ' · ' + clip(f.document_date, 10) + ' · Konto: ',
                           f.account_name ? str(f.account_name) : el('span', 'errorColor', 'nicht gefunden'));
            card.append(account);

            card.append(el('div', 'muted', Number(f.total) + ' erkannt · ' + Number(f.new_count) + ' neu · ' +
                 Number(f.dup_count) + ' mögliche Duplikate' +
                 (f.dup_upload_count ? ' (davon ' + Number(f.dup_upload_count) + ' bereits in anderer Datei dieses Uploads' +
                      (f.dup_upload_differs_count ? ', davon ' + Number(f.dup_upload_differs_count) + ' mit abweichendem Text' : '') + ')' : '')));

            (f.warnings || []).forEach(w => {
                card.append(el('div', 'errorColor', '⚠ ' + str(FILE_WARN_LABELS[w] || w)));
            });

            // Befunde der Plausibilitätsprüfung (importers/plausibility.py)
            if (f.problems && f.problems.length) {
                const note = el('div', 'muted');
                note.append(el('em', '', 'Auffällige Buchungen:'));
                card.append(note);
                const problems = el('table');
                f.problems.forEach(p => {
                    let tags = [];
                    if (p.dup) tags.push(p.dup_source === 'upload'
                        ? 'in anderer Datei dieses Uploads' + (p.text_differs ? ' – Text weicht ab, bitte prüfen' : '')
                        : 'Duplikat');
                    (p.warn || []).forEach(w => tags.push(WARN_LABELS[w] || w));
                    const row = el('tr', 'row-open');
                    [clip(p.date, 10), clip(p.recipient, 30), clip(p.reference, 40), fmtAmount(p.amount), tags.join(', ')]
                        .forEach(text => row.append(el('td', '', text)));
                    problems.append(row);
                });
                card.append(problems);
            }

            // Einzelne Umsätze lassen sich nur bei einem gemischt genutzten Konto auswählen (f.selectable, vom Server); sonst gibt es keine Kästchen.
            // Mit Auswahl steht die Liste beim Anzeigen offen – zugeklappt fände man die Kästchen nicht, obwohl der Import-Knopf
            // schon „n ausgewählt“ sagt; der Knopf klappt sie weiter zu und auf.
            const rows = f.transactions || [];
            const chosenAtStart = rows.filter(t => t.importable).length;
            // Verdächtige Duplikate (andere Bankreferenz, ``forceable``) lassen sich doch importieren: ein Kästchen je Zeile, nie vorab angehakt – mit ihnen steht die Liste offen, auch ohne Auswahl.
            const hasForce = rows.some(t => t.forceable);
            const toggle = button('bg-gray btnToggleDet', f.selectable ? 'Umsätze auswählen' : 'Alle Einzelbuchungen');
            toggle.dataset.target = detId;
            card.append(toggle);
            const det = el('div');
            det.id = detId;
            if (!hasForce && !f.selectable) det.style.display = 'none';
            card.append(det);
            if (f.selectable) {
                const tools = el('div', 'rowWithObjects');
                const search = el('input', 'selSearch');
                search.type = 'search';
                search.dataset.idx = fileNo;
                search.setAttribute('placeholder', 'Suchen in Datum, Empfänger, Zweck, Betrag');
                search.setAttribute('aria-label', 'Umsätze durchsuchen');
                const selAll = button('bg-gray btnSelAll', 'Alle');
                selAll.dataset.idx = fileNo;
                const selNone = button('bg-gray btnSelNone', 'Keine');
                selNone.dataset.idx = fileNo;
                const count = el('span', 'muted', chosenAtStart + ' von ' + chosenAtStart + ' ausgewählt');
                count.id = 'selcount-' + fileNo;
                tools.append(search, selAll, selNone, count);
                det.append(tools);
            } else if (f.status !== 'error') {
                det.append(el('div', 'muted hint', 'Einzelne Umsätze auswählen: in den Stammdaten des Bankkontos den Haken „Reines Geschäftskonto“ entfernen.'));
            }
            const table = el('table', f.selectable ? 'selTable' : '');
            const header = el('tr');
            if (f.selectable) header.append(el('th', 'selCell'));
            ['Datum', 'Empfänger', 'Zweck', 'Betrag'].forEach(name => header.append(el('th', '', name)));
            if (hasForce) header.append(el('th'));
            table.append(header);
            rows.forEach(t => {
                const row = el('tr');
                if (f.selectable) {
                    row.className = 'selRow' + (t.importable ? '' : ' row-open');
                    row.dataset.hay = [t.date, t.recipient, t.reference, amountSearchText(t.amount)].join(' ').toLowerCase();
                    const box = el('input', 'selBox');
                    box.type = 'checkbox';
                    box.dataset.idx = fileNo;
                    box.dataset.i = Number(t.index);
                    if (t.importable) box.checked = true; else box.disabled = true;
                    const boxCell = el('td', 'selCell');
                    boxCell.append(box);
                    row.append(boxCell, el('td', '', t.date), el('td', '', t.recipient), el('td', '', t.reference), el('td', '', fmtAmount(t.amount)));
                } else {
                    if (t.dup) row.className = 'row-open';
                    row.append(el('td', '', clip(t.date, 10)), el('td', '', clip(t.recipient, 30)), el('td', '', clip(t.reference, 40)),
                               el('td', '', fmtAmount(t.amount)));
                }
                if (hasForce) {
                    const forceCell = el('td');
                    if (t.forceable) {
                        const force = el('input', 'forceBox');
                        force.type = 'checkbox';
                        force.dataset.idx = fileNo;
                        force.dataset.i = Number(t.index);
                        const label = el('label');
                        label.append(force, ' trotzdem importieren');
                        forceCell.append(label);
                    }
                    row.append(forceCell);
                }
                table.append(row);
            });
            det.append(table);

            if (f.status === 'error') {
                card.append(el('div', 'errorColor', 'Import nicht möglich – Bankkonto zu dieser IBAN anlegen.'));
            } else {
                const importButton = button('bg-green btnImportBeleg', 'Importieren (' +
                    (f.selectable ? chosenAtStart + ' ausgewählt' : Number(f.new_count) + ' neu') + ')');
                importButton.id = 'btnimp-' + fileNo;
                importButton.dataset.idx = fileNo;
                if (hasForce && !f.selectable) importButton.dataset.new = Number(f.new_count);
                const importRow = el('div');
                importRow.append(importButton);
                card.append(importRow);
            }
            return card;
        }

        document.addEventListener('click', function(e) {
            const tgl = e.target.closest('.btnToggleDet');
            if (tgl) { const d = document.getElementById(tgl.dataset.target); if (d) d.style.display = (d.style.display === 'none' ? 'block' : 'none'); return; }
            const imp = e.target.closest('.btnImportBeleg');
            if (imp) { importBeleg(imp.dataset.idx); return; }
            if (e.target.closest('.btnImportAll')) { importAll(); return; }
            if (e.target.closest('.btnDismiss')) { dismissPreview(); return; }
            const selAll = e.target.closest('.btnSelAll');
            if (selAll) { setSelection(selAll.dataset.idx, true); return; }
            const selNone = e.target.closest('.btnSelNone');
            if (selNone) { setSelection(selNone.dataset.idx, false); return; }
        });
        document.addEventListener('change', function(e) {
            const box = e.target.closest ? e.target.closest('.selBox') : null;
            if (box) updateSelection(box.dataset.idx);
            const forceBox = e.target.closest ? e.target.closest('.forceBox') : null;
            if (forceBox) updateForce(forceBox.dataset.idx);
        });
        document.addEventListener('input', function(e) {
            const search = e.target.closest ? e.target.closest('.selSearch') : null;
            if (search) filterRows(search.dataset.idx, search.value);
        });

        // Auswahl einzelner Umsätze (nur Karten mit Kästchen = gemischt genutztes Konto): Der Stand liegt in den Kästchen.
        // Alle/Keine wirken auf die sichtbaren (nicht weggefilterten), auswählbaren Zeilen.
        function selectionOf(idx) {
            const boxes = document.querySelectorAll('#det-' + idx + ' .selBox');
            if (!boxes.length) return null;       // Karte ohne Auswahl: der Beleg wird ganz importiert
            const chosen = [];
            boxes.forEach(b => { if (b.checked) chosen.push(Number(b.dataset.i)); });
            return chosen;
        }
        function updateSelection(idx) {
            const boxes = document.querySelectorAll('#det-' + idx + ' .selBox');
            if (!boxes.length) return;
            let n = 0, m = 0;
            boxes.forEach(b => { if (!b.disabled) { m++; if (b.checked) n++; } });
            const forced = forceOf(idx).length;
            const count = document.getElementById('selcount-' + idx);
            if (count) count.textContent = n + ' von ' + m + ' ausgewählt';
            const btn = document.getElementById('btnimp-' + idx);
            if (btn) { btn.textContent = 'Importieren (' + n + ' ausgewählt' + (forced ? ', ' + forced + ' trotzdem' : '') + ')'; btn.disabled = importBusy || uploadBusy || n + forced === 0; }
        }
        // Verdächtige Duplikate (andere Bankreferenz): die Positionen, deren Kästchen „trotzdem importieren“ angehakt ist – das Feld ``force`` des Imports
        function forceOf(idx) {
            const chosen = [];
            document.querySelectorAll('#det-' + idx + ' .forceBox').forEach(b => { if (b.checked) chosen.push(Number(b.dataset.i)); });
            return chosen;
        }
        // Eine Karte ohne Auswahl, aber mit verdächtigen Zeilen: Der Knopf nennt die angehakten (die Zahl der neuen steht am Knopf)
        function updateForce(idx) {
            if (document.querySelectorAll('#det-' + idx + ' .selBox').length) { updateSelection(idx); return; }
            const btn = document.getElementById('btnimp-' + idx);
            if (!btn || btn.dataset.new === undefined) return;
            const forced = forceOf(idx).length;
            btn.textContent = 'Importieren (' + btn.dataset.new + ' neu' + (forced ? ', ' + forced + ' trotzdem' : '') + ')';
        }
        function setSelection(idx, checked) {
            document.querySelectorAll('#det-' + idx + ' .selRow:not(.selHidden) .selBox:not(:disabled)')
                .forEach(b => { b.checked = checked; });
            updateSelection(idx);
        }
        function filterRows(idx, query) {
            const words = String(query).toLowerCase().split(' ').filter(w => w);
            document.querySelectorAll('#det-' + idx + ' .selRow').forEach(r => {
                const hay = r.dataset.hay || '';
                r.classList.toggle('selHidden', !words.every(w => hay.includes(w)));
            });
        }

        // Während ein Import oder ein Upload läuft, alle Import-/Verwerfen-Buttons sperren – Doppelklicks lösen sonst parallele Requests und
        // Fehlermeldungen aus, und ein Upload tauscht die Vorschau aus.
        let importBusy = false;
        function lockPreview() {
            const busy = importBusy || uploadBusy;
            document.querySelectorAll('.btnImportBeleg, .btnImportAll, .btnDismiss')
                .forEach(b => { b.disabled = busy; });
            if (!busy) document.querySelectorAll('.btnImportBeleg').forEach(b => updateSelection(b.dataset.idx));
        }
        function setImportBusy(busy) {
            importBusy = busy;
            lockPreview();
        }

        function postImport(params) {
            const body = new URLSearchParams();
            body.append('import_id', currentImportId);
            if (params.file_index !== undefined) body.append('file_index', params.file_index);
            if (params.selection && Object.keys(params.selection).length) body.append('selection', JSON.stringify(params.selection));
            if (params.force && Object.keys(params.force).length) body.append('force', JSON.stringify(params.force));
            return fetch('/confirm_transactions', { method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body: body }).then(r => r.json());
        }

        function importBeleg(idx) {
            if (importBusy || uploadBusy) return;
            setImportBusy(true);
            const chosen = selectionOf(idx);
            const forced = forceOf(idx);
            postImport({ file_index: idx, selection: chosen === null ? null : { [idx]: chosen }, force: forced.length ? { [idx]: forced } : null }).then(data => {
                if (!data.ok) { appMsg('Fehler: ' + (data.error || 'Import fehlgeschlagen'), 'error'); return; }
                const res = (data.results || [])[0] || {};
                if (res.account_found === false) { appMsg(res.error || 'Konto nicht gefunden', 'error'); return; }
                appMsg(res.inserted + ' neu importiert'
                       + (res.forced ? ' (davon ' + res.forced + ' trotzdem importiert)' : '')
                       + (res.skipped ? ', ' + res.skipped + ' Duplikate übersprungen'
                            + (res.skipped_upload ? ' (davon ' + res.skipped_upload + ' aus anderer Datei dieses Uploads)' : '') : '')
                       + (res.text_updated ? ', ' + res.text_updated + ' Texte vervollständigt' : '')
                       + (res.skipped_invalid ? ', ' + res.skipped_invalid + ' ohne Datum/Betrag nicht importiert' : '')
                       + (res.skipped_unselected ? ', ' + res.skipped_unselected + ' nicht ausgewählt' : ''), 'success');
                const card = document.getElementById('beleg-' + idx);
                if (card) card.remove();
                refreshTable();
            }).catch(err => appMsg('Fehler beim Import: ' + err, 'error'))
              .finally(() => setImportBusy(false));
        }

        function importAll() {
            if (importBusy || uploadBusy) return;
            setImportBusy(true);
            const selection = {};
            const force = {};
            document.querySelectorAll('.btnImportBeleg').forEach(b => {
                const chosen = selectionOf(b.dataset.idx);
                if (chosen !== null) selection[b.dataset.idx] = chosen;
                const forced = forceOf(b.dataset.idx);
                if (forced.length) force[b.dataset.idx] = forced;
            });
            postImport({ selection: selection, force: force }).then(data => {
                if (!data.ok) { appMsg('Fehler: ' + (data.error || 'Import fehlgeschlagen'), 'error'); return; }
                let ins = 0, skip = 0, skipUp = 0, invalid = 0, failed = 0, txtUpd = 0, unsel = 0, forcedCount = 0;
                (data.results || []).forEach(r => { ins += r.inserted || 0; skip += r.skipped || 0; skipUp += r.skipped_upload || 0; invalid += r.skipped_invalid || 0; unsel += r.skipped_unselected || 0; txtUpd += r.text_updated || 0; forcedCount += r.forced || 0; if (r.account_found === false) failed++; });
                appMsg(ins + ' neu importiert' + (forcedCount ? ' (davon ' + forcedCount + ' trotzdem importiert)' : '') + (skip ? ', ' + skip + ' Duplikate'
                            + (skipUp ? ' (davon ' + skipUp + ' aus anderer Datei dieses Uploads)' : '') : '')
                       + (txtUpd ? ', ' + txtUpd + ' Texte vervollständigt' : '')
                       + (invalid ? ', ' + invalid + ' ohne Datum/Betrag nicht importiert' : '')
                       + (unsel ? ', ' + unsel + ' nicht ausgewählt' : '')
                       + (failed ? ', ' + failed + ' ohne Konto' : ''), failed ? 'warn' : 'success');
                dismissPreview();
                refreshTable();
            }).catch(err => appMsg('Fehler beim Import: ' + err, 'error'))
              .finally(() => setImportBusy(false));
        }

        // Die Datei der Vorschau auf dem Server entfernen (die Antwort ist gleichgültig: Fehlt sie, ist sie schon weg)
        function discardImport() {
            if (currentImportId) {
                fetch('/import/discard', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                          body: JSON.stringify({importId: currentImportId})}).catch(() => {});
            }
            currentImportId = null;
        }
        function dismissPreview() {
            discardImport();
            document.getElementById('importPreview').replaceChildren();
        }

        function refreshTable() {
            fetch(window.location.href).then(r => r.text()).then(html => {
                const doc = new DOMParser().parseFromString(html, 'text/html');
                const fresh = doc.getElementById('transactionsTable');
                const cur = document.getElementById('transactionsTable');
                if (fresh && cur) cur.innerHTML = fresh.innerHTML;
                filterTransactions();
                // Nach einem Import stehen auch die Vorschläge „Zahlungseingänge zu offenen Rechnungen“ neu da (der Kasten steht außerhalb der Tabelle)
                const freshSuggest = doc.getElementById('paySuggest');
                const curSuggest = document.getElementById('paySuggest');
                if (freshSuggest && curSuggest) curSuggest.innerHTML = freshSuggest.innerHTML;
            });
        }

        function openEditForm(id) {
            fetch('/transactions/edit?id=' + id)
                .then(r => {
                    if (!r.ok) throw new Error('status ' + r.status);
                    return r.text();
                })
                .then(html => {
                    const doc = new DOMParser().parseFromString(html, 'text/html');
                    const newForm = doc.querySelector('.gridRightCol');
                    const curForm = document.querySelector('.gridRightCol');
                    if (newForm && curForm) {
                        curForm.innerHTML = newForm.innerHTML;
                        curForm.querySelectorAll('script').forEach(s => {
                            const ns = document.createElement('script');
                            ns.textContent = s.textContent;
                            s.replaceWith(ns);
                        });
                        appOpened('/transactions/edit?id=' + id);
                    } else {
                        window.location.href = '/transactions/edit?id=' + id;
                    }
                })
                .catch(() => { window.location.href = '/transactions/edit?id=' + id; });
        }
    </script>
    '''
    s+= '<div class="gridLeftCol" style="order:1">'    # ── Buchungstabelle ───────────────────────────────────────────────────
    s+= '<div id="importPreview"></div>'              # Inline-Import-Vorschau (per Beleg)
    # Der Kasten „Zahlungseingänge zu offenen Rechnungen“ steht links über der Liste – nicht im rechten Bereich, den openEditForm austauscht, und
    # nicht in der Menüzeile. Der Container ist immer da (leer, wenn es keine Vorschläge gibt): refreshTable füllt ihn nach einem Import neu.
    # Die Übersicht der Vorschläge wird EINMAL je Seite gelesen: für den Kasten und für die Abzeichen „Rechnung?“ in der Liste darunter (``pay_hints``).
    pay_overview = _payment_overview(db)
    pay_hints = {movement['id']: invoice for _suggestion, movement, invoice in pay_overview.items} if pay_overview is not None else {}
    s+= '<div id="paySuggest">' + _payment_suggestions_html(pay_overview) + '</div>'
    s+= '<script>var PAY_FAILED = ' + script_json(PAY_FAILED) + ';\n' + PAY_SUGGEST_JS + '</script>'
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


    for item in bookings:
        row_type = item['type']

        if row_type == 'group':
            # ── Split-Gruppen-Kopfzeile ───────────────────────────────────
            gid          = item['group_id']
            date_booking = _attr(item['date'])
            amount       = item['amount'] or 0
            currency     = _html.escape(str(item['currency'] or ''))
            description  = _attr(item['description'])
            count        = item['count']
            account_id   = item['account_id']
            contact_id   = item['contact_id']
            # Konto ableiten: direkt oder über COA/CounterCOA des ersten Kindes
            first_coa    = item.get('first_coa_id')
            first_ccoa   = item.get('first_ccoa_id')
            account_id, account_name = _derive_account(account_id, first_coa, first_ccoa)
            contact_name = customer_map.get(contact_id, '') if contact_id else ''
            first_recip  = _attr(item.get('first_recipient'))
            first_text   = _attr(item.get('first_text'))
            amount_color = 'green' if amount > 0 else 'red'
            # ✓-Badge: alle Kinder vollständig gebucht? Dieselbe Frage wie bei Einzelbuchungen (``entry_badge``)
            children     = item.get('children', [])
            incomplete   = [ch['booking'] for ch in children if account_missing(ch['booking'])]
            all_booked   = bool(children) and not incomplete
            all_receivables = bool(children) and all(ch['booking'][0] in receivable_ids for ch in children)
            # Suche über ALLE Kinder (nicht nur das erste): aggregierte
            # data-Attribute, damit Begriffe aus Kind 2+ die Gruppe finden
            search_recip = _attr(' '.join(ch['booking'][6] or ''
                                          for ch in children)) or first_recip
            search_text  = _attr(' '.join(ch['booking'][15] or ''
                                          for ch in children)) or first_text
            status_badge = BOOKED_BADGE if all_booked else missing_badge(incomplete)
            row_class    = 'transaction-row group-row row-ok' if all_booked else 'transaction-row group-row'
            amount_style = f" style='color:{amount_color}'"
            shown_amount = amount
            waiting_child = next((waiting[ch['booking'][0]] for ch in children if ch['booking'][0] in waiting), None)
            if all_booked and waiting_child is not None:
                # Mindestens ein Satz wartet auf seine Bankbewegung: kein Haken über der ganzen Gruppe
                status_badge = _waiting_badge(waiting_child)
                row_class    = 'transaction-row group-row'
            elif all_receivables:
                # Lauter Forderungen (eine Rechnung mit mehreren Steuersätzen bucht je Satz eine): wie die einzelne Forderung weder gebucht noch Geld –
                # kein Haken, kein grüner Hintergrund, kein Grün/Rot am Betrag. Eine gemischte Gruppe bleibt, wie sie ist.
                status_badge = _receivable_badge()
                row_class    = 'transaction-row group-row'
                amount_style = ''
            elif bool(children) and all(ch['booking'][0] in reversal_ids for ch in children):
                # Lauter Rücknahmen (eine Stornorechnung mit mehreren Steuersätzen): wie die einzelne – ohne Haken und Farbe, die Summe mit Minuszeichen.
                # Eine gemischte Gruppe bleibt in der Kopfzeile, wie sie ist (die Summe der gebuchten Beträge); nur ihre Kindzeilen zeigen das Minuszeichen.
                status_badge = _reversal_badge()
                row_class    = 'transaction-row group-row'
                amount_style = ''
                shown_amount = -amount
            s+= (f"<tr class='{row_class}' "
                 f"data-group-id='{gid}' "
                 f"data-account-id='{_attr(account_id)}' "
                 f"data-date='{date_booking}' "
                 f"data-contact-id='{_attr(contact_id)}' "
                 f"data-currency='{currency}' "
                 f"data-amount='{amount}' "
                 f"data-recipient='{search_recip}' "
                 f"data-text='{search_text}' "
                 f"onclick='toggleGroup(\"{gid}\")' "
                 f"title='Split-Buchung aufklappen/zuklappen'>")
            s+= f"<td>{date_booking}</td>"
            s+= f"<td title='{first_recip}'>{first_recip}</td>"
            s+= f"<td title='{first_text}'>{first_text}</td>"
            s+= f"<td{amount_style}>{fmt_eur(shown_amount, symbol=False)}</td>"
            s+= f"<td>{currency}</td>"
            s+= f"<td></td>"
            s+= f"<td title='{_attr(account_name)}'>{_html.escape(str(account_name))}</td>"
            s+= f"<td><span class='badge bg-indigo'>Split {count}×</span></td>"
            s+= f"<td title='{description}'>{description}</td>"
            s+= f"<td>{status_badge}<span class='split-toggle-icon' id='toggle-icon-{gid}'>▶</span></td>"
            s+= f"</tr>"

        elif row_type == 'bank':
            # ── Bank-Buchung (merged mit Entry-Daten wenn verknüpft) ──────
            booking      = item['booking']
            bank_id      = booking[0]
            date_booking = _attr(booking[1])
            account_id   = booking[4]
            recipient    = _attr(booking[6])
            amount       = booking[11]
            currency     = _html.escape(booking[12] or 'EUR')
            bank_text    = _attr(booking[15])
            is_linked    = item.get('linked', False)
            children     = item.get('children', [])
            attached     = item.get('attached', [])       # Rücknahmen einer Forderung, nur in der Anzeige hier (``attach_reversals``)
            count        = len(children) + len(attached)
            below        = [child['booking'] for child in children] + attached
            going        = [child['booking'] for child in children if child['booking'][0] not in staying]
            search_recip, search_text = _search_text(booking[6], below, 6), _search_text(booking[15], below, 15)
            bid          = f'b{bank_id}'
            account_name = account_map.get(account_id, '') if account_id else ''
            amount_color = 'green' if (amount or 0) > 0 else 'red'

            # Merged: Entry-Daten übernehmen (aus fetch_bookings_grouped)
            entry_text    = _attr(item.get('entry_text')) if item.get('entry_text') else bank_text
            entry_coa_id  = item.get('entry_coa_id')
            entry_docnr   = _html.escape(item.get('entry_docnr') or '')
            entry_contact = item.get('entry_contact_id')
            entry_coa_nr  = coa_map.get(entry_coa_id, '') if entry_coa_id else ''
            entry_contact_name = customer_map.get(entry_contact, '') if entry_contact else ''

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
                    # Split: aufklappbar
                    s+= (f"<tr class='{row_class}' "
                         f"data-group-id='{bid}' "
                         f"data-account-id='{_attr(account_id)}' "
                         f"data-date='{date_booking}' "
                         f"data-contact-id='{_attr(entry_contact)}' "
                         f"data-currency='{currency}' "
                         f"data-amount='{amount}' "
                         f"data-recipient='{search_recip}' "
                         f"data-text='{search_text}' "
                         f"onclick='toggleGroup(\"{bid}\")' "
                         f"title='Verknüpfte Split-Buchung aufklappen'>")
                    s+= f"<td>{date_booking}</td>"
                    s+= f"<td title='{recipient}'>{recipient}</td>"
                    s+= f"<td title='{entry_text}'>{entry_text}</td>"
                    s+= f"<td style='color:{amount_color}'>{fmt_eur(amount or 0, symbol=False)}</td>"
                    s+= f"<td>{currency}</td>"
                    s+= f"<td></td>"
                    s+= f"<td title='{_attr(account_name)}'>{_html.escape(str(account_name))}</td>"
                    s+= f"<td><span class='badge bg-indigo'>Split {count}×</span></td>"
                    s+= f"<td title='{entry_docnr}'>{entry_docnr}</td>"
                    s+= (f"<td>{status_badge}"
                         f" <a href='javascript:void(0)' class='action-icon' title='Bankbewegung und Buchungssätze bearbeiten'"
                         f" onclick='event.stopPropagation(); openEditForm({bank_id})'>&#9998;</a>"
                         f"{_delete_icon(booking, invoice_numbers, going, before='event.stopPropagation(); ')}"
                         f" <span class='split-toggle-icon' id='toggle-icon-{bid}'>▶</span></td>")
                    s+= f"</tr>"
                else:
                    # Einzelne verknüpfte Buchung: Merged-Darstellung, aber
                    # ebenfalls aufklappbar – sonst käme man an den
                    # Buchungssatz gar nicht heran (er ist die Quelle für
                    # Übersicht und EÜR und muss einzeln bearbeitbar sein).
                    s+= (f"<tr class='{row_class}' "
                         f"data-group-id='{bid}' "
                         f"data-account-id='{_attr(account_id)}' "
                         f"data-date='{date_booking}' "
                         f"data-contact-id='{_attr(entry_contact)}' "
                         f"data-currency='{currency}' "
                         f"data-amount='{amount}' "
                         f"data-recipient='{search_recip}' "
                         f"data-text='{search_text}'>")
                    s+= f"<td>{date_booking}</td>"
                    s+= f"<td title='{recipient}'>{recipient}</td>"
                    s+= f"<td title='{entry_text}'>{entry_text}</td>"
                    s+= f"<td style='color:{amount_color}'>{fmt_eur(amount or 0, symbol=False)}</td>"
                    s+= f"<td>{currency}</td>"
                    s+= f"<td>{_fmt_rate(item.get('entry_tax_rate'))}</td>"
                    s+= f"<td title='{_attr(account_name)}'>{_html.escape(str(account_name))}</td>"
                    entry_src = next((ch['booking'] for ch in children
                                      if ch['booking'][8] == entry_coa_id and ch['booking'][9] == entry_counter_coa_id), None)
                    s+= _skr_cell(entry_coa_nr, sides_title(entry_src[22], entry_src[8], entry_src[9], entry_src[11], coa_labels, liquid_coa_ids)
                                  if entry_src is not None else '')
                    s+= f"<td>{entry_docnr}</td>"
                    s+= (f"<td>{status_badge}"
                         f" <a href='javascript:void(0)' onclick='openEditForm({bank_id})' class='action-icon' title='Bearbeiten'>&#9998;</a>"
                         f"{_delete_icon(booking, invoice_numbers, going)}"
                         f" <span class='split-toggle-icon' id='toggle-icon-{bid}'"
                         f" onclick='toggleGroup(\"{bid}\")'"
                         f" title='Buchungssatz ein-/ausblenden'>&#9654;</span></td>")
                    s+= f"</tr>"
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
                s+= (f"<tr class='{row_class}' "
                     f"data-account-id='{_attr(account_id)}' "
                     f"data-date='{date_booking}' "
                     f"data-currency='{currency}' "
                     f"data-amount='{amount}' "
                     f"data-recipient='{recipient}' "
                     f"data-text='{bank_text}'>")
                s+= f"<td>{date_booking}</td>"
                s+= f"<td title='{recipient}'>{recipient}</td>"
                s+= f"<td title='{bank_text}'>{bank_text}</td>"
                s+= f"<td style='color:{amount_color}'>{fmt_eur(amount or 0, symbol=False)}</td>"
                s+= f"<td>{currency}</td>"
                s+= f"<td></td>"
                s+= f"<td title='{_attr(account_name)}'>{_html.escape(str(account_name))}</td>"
                s+= f"<td></td>"
                s+= f"<td></td>"
                s+= (f"<td>{status_badge}"
                     f" <a href='javascript:void(0)' onclick='openEditForm({bank_id})' class='action-icon' title='Bearbeiten'>&#9998;</a>"
                     f"{_delete_icon(booking, invoice_numbers)}</td>")
                s+= f"</tr>"

        elif row_type == 'child':
            # ── Teilbuchung einer Split-Gruppe ────────────────────────────
            gid     = item['group_id']
            booking = item['booking']
            booking_id   = booking[0]
            date_booking = _attr(booking[1])
            account_id   = booking[4]
            recipient    = _attr(booking[6])
            contact_id   = booking[7]
            coa_id       = booking[8]
            amount       = booking[11]
            currency     = _html.escape(booking[12] or 'EUR')
            text         = _attr(booking[15])
            doc_number   = _html.escape(booking[16] or '') if len(booking) > 16 else ''
            counter_coa_id = booking[9]
            account_id, account_name = _derive_account(account_id, coa_id, counter_coa_id)
            contact_name = customer_map.get(contact_id, '') if contact_id else ''
            coa_number   = coa_map.get(coa_id, '') if coa_id else ''
            # Privatbuchungen markieren
            if (coa_id and coa_id in private_coa_ids) or (counter_coa_id and counter_coa_id in private_coa_ids):
                doc_number = 'privat'
            status_badge, coloured = entry_badge(booking)
            amount_style = f" style='color:{'green' if (amount or 0) > 0 else 'red'}'" if coloured else ''
            shown_amount = -(amount or 0) if booking_id in reversal_ids else (amount or 0)
            s+= (f"<tr class='child-row' data-parent-group='{gid}' style='display:none'>")
            s+= f"<td class='child-indent'>{date_booking}</td>"
            s+= f"<td title='{recipient}'>{recipient}</td>"
            s+= f"<td title='{text}'>{text}</td>"
            s+= f"<td{amount_style}>{fmt_eur(shown_amount, symbol=False)}</td>"
            s+= f"<td>{currency}</td>"
            s+= f"<td>{_fmt_rate(booking[13])}</td>"
            s+= f"<td title='{_attr(account_name)}'>{_html.escape(str(account_name))}</td>"
            s+= _skr_cell(coa_number, sides_title(booking[22], coa_id, counter_coa_id, amount, coa_labels, liquid_coa_ids))
            s+= f"<td>{doc_number}</td>"
            s+= (f"<td>{status_badge}"
                 f" <a href='javascript:void(0)' onclick='openEditForm({booking_id})' class='action-icon' title='Bearbeiten'>&#9998;</a>"
                 f"{_delete_icon(booking, invoice_numbers)}</td>")
            s+= f"</tr>"

        else:
            # ── Normale Einzelbuchung ─────────────────────────────────────
            booking      = item['booking']
            booking_id   = booking[0]
            date_booking = _attr(booking[1])
            account_id   = booking[4]
            recipient    = _attr(booking[6])
            contact_id   = booking[7]
            coa_id       = booking[8]
            amount       = booking[11]
            currency     = _html.escape(booking[12] or 'EUR')
            text         = _attr(booking[15])
            doc_number   = _html.escape(booking[16] or '') if len(booking) > 16 else ''
            counter_coa_id = booking[9]
            account_id, account_name = _derive_account(account_id, coa_id, counter_coa_id)
            contact_name = customer_map.get(contact_id, '') if contact_id else ''
            coa_number   = coa_map.get(coa_id, '') if coa_id else ''
            # Privatbuchungen markieren
            if (coa_id and coa_id in private_coa_ids) or (counter_coa_id and counter_coa_id in private_coa_ids):
                doc_number = 'privat'
            status_badge, coloured = entry_badge(booking)
            amount_style = f" style='color:{'green' if (amount or 0) > 0 else 'red'}'" if coloured else ''
            s+= (f"<tr class='transaction-row' "
                 f"data-account-id='{_attr(account_id)}' "
                 f"data-date='{date_booking}' "
                 f"data-contact-id='{_attr(contact_id)}' "
                 f"data-currency='{currency}' "
                 f"data-amount='{amount}' "
                 f"data-recipient='{recipient}' "
                 f"data-text='{text}'>")
            shown_amount = -(amount or 0) if booking_id in reversal_ids else (amount or 0)
            s+= f"<td>{date_booking}</td>"
            s+= f"<td title='{recipient}'>{recipient}</td>"
            s+= f"<td title='{text}'>{text}</td>"
            s+= f"<td{amount_style}>{fmt_eur(shown_amount, symbol=False)}</td>"
            s+= f"<td>{currency}</td>"
            s+= f"<td>{_fmt_rate(booking[13])}</td>"
            s+= f"<td title='{_attr(account_name)}'>{_html.escape(str(account_name))}</td>"
            s+= _skr_cell(coa_number, sides_title(booking[22], coa_id, counter_coa_id, amount, coa_labels, liquid_coa_ids))
            s+= f"<td>{doc_number}</td>"
            s+= (f"<td>{status_badge}"
                 f" <a href='javascript:void(0)' onclick='openEditForm({booking_id})' class='action-icon' title='Bearbeiten'>&#9998;</a>"
                 f"{_delete_icon(booking, invoice_numbers)}</td>")
            s+= f"</tr>"

    s+= "</table>"
    s+= '</div><!-- Ende gridLeftCol --></div><!-- Ende grid2Cols -->'

    s+= '''
    <script>
        function toggleGroup(groupId) {
            const children = document.querySelectorAll(`.child-row[data-parent-group='${groupId}']`);
            const icon = document.getElementById(`toggle-icon-${groupId}`);
            const isOpen = icon && icon.textContent === '▼';
            children.forEach(row => { row.style.display = isOpen ? 'none' : ''; });
            if (icon) icon.textContent = isOpen ? '▶' : '▼';
        }

        // Kompakt/Voll-Umschalter: Kompakt = einzeilig mit Ellipsis (CSS),
        // Voll = Verwendungszweck bricht mehrzeilig um. Wahl bleibt im
        // localStorage erhalten.
        function applyRowMode(full) {
            const tbl = document.getElementById('transactionsTable');
            if (!tbl) return;
            tbl.classList.toggle('rows-full', full);
            const btn = document.getElementById('rowModeBtn');
            if (btn) btn.textContent = full ? '▤ Voll' : '▤ Kompakt';
        }
        function toggleRowMode() {
            const tbl = document.getElementById('transactionsTable');
            const full = tbl && !tbl.classList.contains('rows-full');
            try { localStorage.setItem('txRowMode', full ? 'full' : 'compact'); } catch (e) {}
            applyRowMode(full);
        }
        try { applyRowMode(localStorage.getItem('txRowMode') === 'full'); } catch (e) {}

        function filterTransactions() {
            const txSearch       = (document.getElementById('txSearch').value || '').toLowerCase();
            const currencyFilter = document.getElementById('currencyFilter').value;
            const amountOf       = id => { const value = parseFloat(document.getElementById(id).value); return isNaN(value) ? null : value; };
            const minAmount      = amountOf('minAmount');
            const maxAmount      = amountOf('maxAmount');

            const allCb = document.getElementById('account_all');
            const showAllAccounts = allCb && allCb.checked;

            const checkedAccounts = new Set();
            if (!showAllAccounts) {
                document.querySelectorAll('input[type="checkbox"][id^="account_"]:not(#account_all):checked').forEach(cb => {
                    checkedAccounts.add(cb.id.replace('account_', ''));
                });
            }

            document.querySelectorAll('.transaction-row').forEach(row => {
                const rowCurrency = row.getAttribute('data-currency');
                const rowAmount   = parseFloat(row.getAttribute('data-amount'));
                const rowAccount  = row.getAttribute('data-account-id');

                let show = true;
                if (txSearch) {
                    const rowRecipient = (row.getAttribute('data-recipient') || '').toLowerCase();
                    const rowText = (row.getAttribute('data-text') || '').toLowerCase();
                    if (!rowRecipient.includes(txSearch) && !rowText.includes(txSearch)) show = false;
                }
                if (currencyFilter && rowCurrency !== currencyFilter) show = false;
                if (minAmount !== null && rowAmount < minAmount) show = false;
                if (maxAmount !== null && rowAmount > maxAmount) show = false;
                // Kontofilter: "Alle" = kein Filter; sonst nur gewählte Konten
                if (!showAllAccounts && !checkedAccounts.has(rowAccount)) show = false;

                row.style.display = show ? '' : 'none';

                const groupId = row.getAttribute('data-group-id');
                if (groupId && !show) {
                    document.querySelectorAll(`.child-row[data-parent-group='${groupId}']`)
                             .forEach(c => c.style.display = 'none');
                    const icon = document.getElementById(`toggle-icon-${groupId}`);
                    if (icon) icon.textContent = '▶';
                }
            });
        }

        function toggleAllAccounts() {
            const allCb = document.getElementById('account_all');
            const checked = allCb ? allCb.checked : true;
            document.querySelectorAll('input[type="checkbox"][id^="account_"]:not(#account_all)')
                .forEach(cb => { cb.checked = checked; });
            updateAcctMenuLabel();
            filterTransactions();
        }

        function syncAllAccountsAndFilter() {
            const accountCbs = document.querySelectorAll('input[type="checkbox"][id^="account_"]:not(#account_all)');
            const allCb = document.getElementById('account_all');
            if (allCb) {
                allCb.checked = Array.from(accountCbs).every(cb => cb.checked);
            }
            updateAcctMenuLabel();
            filterTransactions();
        }

        window.addEventListener('pageshow', () => { updateAcctMenuLabel(); filterTransactions(); });         // nach „Zurück“ stehen Suchtext und Auswahl noch da

        // ── Konten-Dropdown (kompaktes Overlay statt langer Checkbox-Leiste) ──
        function toggleAcctMenu(ev) {
            ev.stopPropagation();
            const p = document.getElementById('acctMenuPanel');
            p.style.display = (p.style.display === 'block') ? 'none' : 'block';
        }
        function updateAcctMenuLabel() {
            const all = document.getElementById('account_all');
            const cbs = document.querySelectorAll('input[type="checkbox"][id^="account_"]:not(#account_all)');
            const checked = Array.from(cbs).filter(cb => cb.checked).length;
            const label = document.getElementById('acctMenuLabel');
            if (!label) return;
            if (all && all.checked || checked === cbs.length) label.textContent = '(alle)';
            else if (checked === 0) label.textContent = '(keine)';
            else label.textContent = '(' + checked + '/' + cbs.length + ')';
        }
        // Panel schließen, wenn außerhalb des Buttons/Panels geklickt wird
        document.addEventListener('click', function(ev) {
            const btn = document.getElementById('acctMenuBtn');
            const panel = document.getElementById('acctMenuPanel');
            if (!panel) return;
            if (panel.contains(ev.target) || (btn && btn.contains(ev.target))) return;
            panel.style.display = 'none';
        });
        document.addEventListener('DOMContentLoaded', updateAcctMenuLabel);
    </script>
    '''

    if err:
        s += ('<script>document.addEventListener("DOMContentLoaded",function(){'
              'appMsg(' + script_json(err) + ',"error");});</script>')
    s+= Footer()
    return s
