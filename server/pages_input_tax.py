# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Die Seite für das Vorsteuer-Datum (``GET /ustva/input-tax``); geschrieben wird nur über ``POST /ustva/input-tax/set`` (``handlers.handle_input_tax_date_set``).

Die Umsatzsteuer-Voranmeldung (``pages_ustva``) zählt die Vorsteuer eines Satzes nach seinem Vorsteuer-Datum – dem gesetzten Datum, sonst dem Datum der Belege, sonst dem Datum des Satzes –, nicht nach der
Zahlung. Diese Seite zeigt zu einem Monat oder Quartal die Sätze mit Vorsteuer, die die Voranmeldung dieses Zeitraums liest (``Database.get_input_tax_review``): je Satz die Zahlung, das Vorsteuer-Datum mit
seiner Herkunft, den Anmeldezeitraum, in dem es zählt, und – wenn ein vorhandenes Belegdatum nicht galt – den Grund; daneben ein Datumsfeld, mit dem sich das Vorsteuer-Datum setzen oder zurücksetzen lässt. Ohne
``alle=1`` stehen nur die Sätze da, die zu prüfen sind (Zahlung und Vorsteuer-Datum in verschiedenen Zeiträumen, ein gesetztes Datum, ein Belegdatum, das nicht galt). Ein eigener Abschnitt nennt – über alle
Zeiträume – jeden Satz, dem ein Datum gesetzt ist, das die Voranmeldung derzeit in keinem Zeitraum anwendet (``db.ustva.idle_reason``: kein Vorsteuer-Satz, ``resolved``, Bankbewegung ohne eigenes Konto, ohne Bankbewegung
und ohne Kasse), mit dem Grund; ein gesetztes Datum ist nie unsichtbar. Es lässt sich zurücksetzen.

Der Zeitraum steht ausdrücklich in der Adresse (``year``, ``month``, ``art`` wie beim PDF der Voranmeldung, streng gelesen: ``read_input_tax_query``); die Seite liest und setzt weder das Cookie des gemeinsamen
Zeitraums noch schreibt sie etwas – sie ist ein GET. Nach dem Speichern lädt sie sich neu (derselbe Zeitraum, dieselbe Ansicht). Sie hat keinen eigenen Menüpunkt: Sie ist über den Link der Voranmeldung
erreichbar und trägt dieselbe Markierung im Menü wie diese. Zahlen zeigt sie nur bei Ist-Versteuerung (``Database.get_vat_method``); sonst steht der feste Satz der Voranmeldung da.

Jeder Wert aus Datenbank oder Adresse steht maskiert im HTML (``html.escape``); das Skript trägt keine Werte – die ID des Satzes steht als ``data-``-Attribut an der Zeile, geschickt wird sie als JSON.
"""
import datetime
import html as _html
from dataclasses import dataclass
from urllib.parse import quote

from db import Database
from db.bwa import format_amount
from db.euer import german_date
from db.ustva import (DOCUMENT_AFTER_PAYMENT, DOCUMENT_TOO_OLD, DOCUMENT_UNREADABLE, DOCUMENTS_DIFFER, IDLE_NOT_AN_ENTRY, IDLE_NOT_INPUT_TAX, IDLE_PARENT_WITHOUT_ACCOUNT, IDLE_RESOLVED, IDLE_STANDALONE,
                      INPUT_OTHER_PERIOD, KZ_66, ORIGIN_DOCUMENT, ORIGIN_OWN, ORIGIN_SET, PAYMENT_UNREADABLE, UNASSIGNED_REASONS, USTVA_OPEN_PERIOD_TEXT, USTVA_SOLL_TEXT, USTVA_TITLE,
                      USTVA_UNSET_TEXT, InputTaxRow, SetDateRow, account_text, period_label, ustva_period)
from .pages import Footer, Header1, Header2, Header3, script_json
from .pages_bwa import _single, reports_submenu
from .pages_ustva import INPUT_TAX_PATH, INVALID_PERIOD_ERROR, read_ustva_pdf_query

INPUT_TAX_SET_PATH = INPUT_TAX_PATH + '/set'          # die Route, die das Datum setzt (JSON, POST)
TEXT_MAX = 60                                         # so viele Zeichen von Buchungstext und Beleg-Nr. stehen in der Tabelle

INPUT_TAX_HEADING = 'Vorsteuer-Datum'
INPUT_TAX_INTRO = ('Das Vorsteuer-Datum ist der Tag, an dem die Leistung erbracht ist und die Rechnung vorliegt; die Voranmeldung zählt die Vorsteuer eines Satzes in dem Zeitraum, in den dieser Tag fällt. '
                   'Ist keines gesetzt, gilt das Datum des Belegs, sonst das Datum des Satzes; die EÜR bleibt bei der Zahlung. '
                   'Bei einer Zahlung vor der Leistung (Anzahlung) gilt der Tag, an dem Rechnung und Zahlung vorliegen – bitte das Datum dann setzen. '
                   'Ein gesetztes Datum, ein nachträglich verknüpfter oder umdatierter Beleg ändert auch die Zahlen früherer Zeiträume der Voranmeldung.')
INPUT_TAX_BACK_LABEL = 'Zurück zur Voranmeldung'
INPUT_TAX_ALL_LABEL = 'Alle Sätze mit Vorsteuer zeigen'
INPUT_TAX_REVIEW_LABEL = 'Nur Sätze zum Prüfen zeigen'
INPUT_TAX_SHOWN_TEXT = 'Gezeigt: {shown} von {total} Sätzen mit Vorsteuer in diesem Zeitraum.'
INPUT_TAX_NONE_REVIEW_TEXT = 'Keine Sätze zu prüfen.'
INPUT_TAX_NONE_ALL_TEXT = 'Keine Sätze mit Vorsteuer in diesem Zeitraum.'
INPUT_TAX_COLUMNS = ('Zahlung', 'Datum des Satzes', 'Buchungstext', 'Beleg-Nr.', 'Konto', 'Betrag €', 'Steuer €', 'Belegdatum', 'Vorsteuer-Datum', 'Zählt für', 'Vermerk', 'Datum setzen')
INPUT_TAX_NUMERIC_COLUMNS = ('Betrag €', 'Steuer €')
INPUT_TAX_ORIGIN_LABELS = {ORIGIN_SET: 'gesetzt', ORIGIN_DOCUMENT: 'Belegdatum', ORIGIN_OWN: 'Datum des Satzes'}
INPUT_TAX_UNREADABLE_DATE = 'nicht lesbar'           # steht in der Spalte „Belegdatum“ für einen Beleg, dessen Datum sich nicht lesen lässt
INPUT_TAX_REFUSED_NOTES = {DOCUMENT_UNREADABLE: 'Belegdatum nicht lesbar – nicht übernommen',
                           DOCUMENT_AFTER_PAYMENT: 'Belegdatum nach der Zahlung – nicht übernommen', DOCUMENTS_DIFFER: 'Belege mit verschiedenen Daten – nicht übernommen',
                           DOCUMENT_TOO_OLD: 'Belegdatum mehr als ein Jahr vor der Zahlung – nicht übernommen', PAYMENT_UNREADABLE: 'Zahlungsdatum nicht lesbar – Belegdatum nicht übernommen'}
INPUT_TAX_UNASSIGNED_NOTE = 'Steht unter „Nicht zugeordnet“: {reason}'
INPUT_TAX_DATE_LABEL = 'Vorsteuer-Datum'
INPUT_TAX_SAVE_LABEL = 'Speichern'
INPUT_TAX_RESET_LABEL = 'Zurücksetzen'
SET_ROWS_HEADING = 'Gesetztes Datum, das derzeit nicht wirkt'
SET_ROWS_TEXT = ('Zu diesen Sätzen ist ein Vorsteuer-Datum gesetzt, das die Voranmeldung in keinem Zeitraum anwendet – die Spalte „Grund“ sagt, warum. '
                 '„Zurücksetzen“ entfernt das Datum; ändert sich der Satz oder wird er einer Bankbewegung oder Kasse zugeordnet, kann es wieder wirken.')
SET_ROWS_COLUMNS = ('Datum des Satzes', 'Buchungstext', 'Beleg-Nr.', 'Konto', 'Betrag €', 'Gesetztes Datum', 'Grund', '')
SET_ROWS_REASONS = {
    IDLE_NOT_AN_ENTRY: 'Bankbewegung, kein Buchungssatz (nur in der SQL-Konsole zu entfernen)',
    IDLE_NOT_INPUT_TAX: 'Der Satz trägt keine Vorsteuer (ohne Steuer, kein Aufwands- oder Anlagekonto, Umbuchung oder Spiegel)',
    IDLE_RESOLVED: 'Der Satz ist erledigt und geht in keine Auswertung ein',
    IDLE_PARENT_WITHOUT_ACCOUNT: 'Der Satz hängt an einer Bankbewegung ohne eigenes Konto',
    IDLE_STANDALONE: 'Der Satz steht ohne Bankbewegung und ohne Kasse da',
}
SET_ROWS_MORE_TEXT = 'und {count} weitere'


@dataclass(frozen=True)
class InputTaxQuery:
    """Was angezeigt wird: Jahr, Monat und Anmeldezeitraum (bei ``quartal`` ist der Monat immer 3, 6, 9 oder 12) und ob alle Sätze mit Vorsteuer stehen (``alle=1``) oder nur die zu prüfenden."""
    year: int
    month: int
    kind: str
    all_rows: bool = False


def read_input_tax_query(qs: dict) -> tuple[InputTaxQuery | None, str | None]:
    """Die Adresse der Seite lesen: ``(Abfrage, None)`` oder ``(None, Fehlertext)``. ``year``, ``month`` und ``art`` streng wie beim PDF der Voranmeldung (``read_ustva_pdf_query``: ein Schlüssel,
    der doppelt vorkommt, ist ungültig, ein Quartal braucht den Monat 3, 6, 9 oder 12); dazu ``alle``: fehlt es, stehen nur die Sätze zum Prüfen da, sonst muss es genau einmal und genau ``1`` sein – jeder
    andere Wert ist ungültig. Nichts wird getauscht oder korrigiert."""
    query, error = read_ustva_pdf_query(qs)
    if error:
        return None, error
    given, text = _single(qs, 'alle')
    if given and text != '1':
        return None, INVALID_PERIOD_ERROR
    return InputTaxQuery(query.year, query.month, query.kind, given), None


def _esc(value) -> str:
    """Wert aus Datenbank oder Adresse für HTML-Text und -Attribute maskieren (NULL = leer)."""
    return _html.escape(str(value if value is not None else ''), quote=True)


def review_address(query: InputTaxQuery, all_rows: bool = False) -> str:
    """Die Adresse dieser Seite zu einem Monat oder Quartal, mit ``alle=1`` für die Ansicht mit allen Sätzen – jeder Wert kodiert (in einem HTML-Attribut zusätzlich zu maskieren)."""
    address = f'{INPUT_TAX_PATH}?year={quote(str(query.year), safe="")}&month={quote(str(query.month), safe="")}&art={quote(str(query.kind), safe="")}'
    return address + '&alle=1' if all_rows else address


def _back_address(period_from: str, period_to: str, kind: str) -> str:
    """Die Voranmeldung desselben Zeitraums: der gemeinsame Zeitraum der Adresse (``from``/``to``) und die Art – wie die Auswahl des Anmeldezeitraums sie schickt."""
    return f'/ustva?from={quote(period_from, safe="")}&to={quote(period_to, safe="")}&art={quote(kind, safe="")}'


def _short(text: str) -> str:
    """Ein Text für die Tabelle: Leerraum zusammengefasst, höchstens ``TEXT_MAX`` Zeichen (ein längerer endet auf „…“)."""
    flat = ' '.join(str(text).split())
    return flat if len(flat) <= TEXT_MAX else flat[:TEXT_MAX - 1] + '…'


def _day(value) -> str:
    """Ein Datum für die Anzeige: ``TT.MM.JJJJ``; was kein Kalendertag ist, steht, wie es ist; leer ist ein Gedankenstrich."""
    return german_date(value) if value else '–'


def _amount(minor) -> str:
    return '–' if minor is None else format_amount(minor)


def _num(text) -> str:
    return f'<td class="num">{_esc(text)}</td>'


def _save_button() -> str:
    return f'<button type="button" class="coloredButton bg-green btn-sm" onclick="ustvaInputSet(this, false)">{_esc(INPUT_TAX_SAVE_LABEL)}</button>'


def _reset_button() -> str:
    return f'<button type="button" class="coloredButton bg-gray btn-sm" onclick="ustvaInputSet(this, true)">{_esc(INPUT_TAX_RESET_LABEL)}</button>'


def _notes(row: InputTaxRow) -> str:
    """Der Vermerk einer Zeile: warum ein vorhandenes Belegdatum nicht galt, und – steht der Satz unter „Nicht zugeordnet“ (Vorsteuer zu einem anderen Satz …) – der Grund."""
    notes = []
    if row.refused in INPUT_TAX_REFUSED_NOTES:
        notes.append(INPUT_TAX_REFUSED_NOTES[row.refused])
    if row.target not in (KZ_66, INPUT_OTHER_PERIOD):
        notes.append(INPUT_TAX_UNASSIGNED_NOTE.format(reason=UNASSIGNED_REASONS.get(row.target, row.target)))
    return ''.join(f'<div class="hint">{_esc(note)}</div>' for note in notes)


def _review_row(row: InputTaxRow) -> str:
    """Eine Zeile der Tabelle: die ID des Satzes steht als ``data-ustva-id`` an ihr, das Skript liest sie von dort."""
    documents = ', '.join(INPUT_TAX_UNREADABLE_DATE if day is None else _day(day) for day in row.document_dates) or '–'
    origin = INPUT_TAX_ORIGIN_LABELS.get(row.origin, '')
    counted = f'{_day(row.input_date)} ({origin})' if origin else _day(row.input_date)
    value = f' value="{_esc(row.set_date)}"' if row.set_date else ''
    controls = (f'<input type="date" min="1900-01-01" max="2200-12-31" aria-label="{_esc(INPUT_TAX_DATE_LABEL)}"{value}>'
                f'{_save_button()}{_reset_button() if row.set_date else ""}')
    return (f'<tr data-ustva-id="{_esc(row.booking_id)}"><td>{_esc(_day(row.payment_date))}</td><td>{_esc(_day(row.entry_date))}</td>'
            f'<td>{_esc(_short(row.text))}</td><td>{_esc(_short(row.document_number))}</td><td>{_esc(account_text(row.account, row.account_name))}</td>'
            f'{_num(_amount(row.amount))}{_num(_amount(row.tax))}<td>{_esc(documents)}</td><td>{_esc(counted)}</td><td>{_esc(row.counts_in or "–")}</td>'
            f'<td>{_notes(row)}</td><td><div class="rowWithObjects">{controls}</div></td></tr>')


def _review_table(rows: tuple[InputTaxRow, ...]) -> str:
    heads = ''.join(f'<th class="num">{_esc(label)}</th>' if label in INPUT_TAX_NUMERIC_COLUMNS else f'<th>{_esc(label)}</th>' for label in INPUT_TAX_COLUMNS)
    return (f'<table class="reportTable"><thead><tr>{heads}</tr></thead><tbody>{"".join(_review_row(row) for row in rows)}</tbody></table>')


def _set_row(row: SetDateRow) -> str:
    """Eine Zeile des Abschnitts: Eine Zeile an einer Bankbewegung (``IDLE_NOT_AN_ENTRY``) hat keinen Knopf – ``set_input_tax_date`` setzt dort nichts zurück."""
    reason = SET_ROWS_REASONS.get(row.reason, row.reason)
    button = '' if row.reason == IDLE_NOT_AN_ENTRY else _reset_button()
    return (f'<tr data-ustva-id="{_esc(row.booking_id)}"><td>{_esc(_day(row.entry_date))}</td><td>{_esc(_short(row.text))}</td><td>{_esc(_short(row.document_number))}</td>'
            f'<td>{_esc(account_text(row.account, row.account_name))}</td>{_num(_amount(row.amount))}<td>{_esc(_day(row.set_date))}</td><td>{_esc(reason)}</td><td>{button}</td></tr>')


def _set_rows_table(rows: tuple[SetDateRow, ...]) -> str:
    heads = ''.join(f'<th class="num">{_esc(label)}</th>' if label in INPUT_TAX_NUMERIC_COLUMNS else f'<th>{_esc(label)}</th>' for label in SET_ROWS_COLUMNS)
    return f'<table class="reportTable"><thead><tr>{heads}</tr></thead><tbody>{"".join(_set_row(row) for row in rows)}</tbody></table>'


# Setzen und Zurücksetzen: ein POST mit JSON an die Route (das Token hängt das Skript der Fußzeile an jeden fetch); bei Erfolg lädt die Seite neu (derselbe Zeitraum, dieselbe Ansicht), sonst steht die
# Meldung des Servers – nur über appMsg (textContent) – am Rand, und die Knöpfe der Zeile sind wieder frei. Die ID des Satzes steht als data-ustva-id an der Zeile, die Adresse der Route in
# USTVA_INPUT_DATA (script_json). Nur var und function.
INPUT_TAX_JS = r'''
function ustvaInputBusy(row, busy) {
  var buttons = row.querySelectorAll('button');
  for (var i = 0; i < buttons.length; i++) { buttons[i].disabled = busy; }
}
function ustvaInputSet(button, clear) {
  var row = button.closest('tr');
  var field = row.querySelector('input');
  var date = null;
  if (!clear) {
    date = field ? field.value : '';
    if (!date) { appMsg('Bitte ein Datum eintragen.', 'error'); return; }
  }
  ustvaInputBusy(row, true);
  fetch(USTVA_INPUT_DATA.set, {method: 'POST', headers: {'Content-Type': 'application/json'},
                               body: JSON.stringify({bookingId: Number(row.dataset.ustvaId), date: date})})
    .then(function (response) {
      return response.text().then(function (text) {
        var data = null;
        try { data = JSON.parse(text); } catch (e) { data = null; }
        if (data && typeof data === 'object' && data.success === true) { location.reload(); return; }
        ustvaInputBusy(row, false);
        appMsg(data && data.error ? data.error : 'Der Server hat die Anfrage abgelehnt (Status ' + response.status + ').', 'error');
      });
    })
    .catch(function (error) {
      ustvaInputBusy(row, false);
      appMsg(appErrorText(error, 'Die Verbindung zum Server ist fehlgeschlagen.'), 'error');
    });
}
'''


def PageInputTax(db: Database, query: InputTaxQuery, today: datetime.date | None = None) -> str:
    """Die Seite zu einem Monat oder Quartal (``query``); ``today`` bestimmt, ob der Zeitraum noch läuft. Nur bei Ist-Versteuerung stehen Sätze da (sonst der feste Satz der Voranmeldung, ohne
    ``get_input_tax_review``). Die Seite liest nur; sie hat dieselbe Markierung im Menü wie die Voranmeldung."""
    period_from, period_to = ustva_period(query.year, query.month, query.kind)
    s = Header1('bwa')
    s += Header2(reports_submenu('ustva'))
    s += Header3()
    s += '<div class="rectRounded">'
    s += (f'<h3>{_esc(USTVA_TITLE)} – {_esc(INPUT_TAX_HEADING)} – {_esc(period_label(query.year, query.month, query.kind))} '
          f'({_esc(german_date(period_from))} – {_esc(german_date(period_to))})</h3>')
    back = f'<a href="{_esc(_back_address(period_from, period_to, query.kind))}">{_esc(INPUT_TAX_BACK_LABEL)}</a>'
    method = db.get_vat_method()
    if method != 'ist':
        s += f'<p class="hint warnColor">{_esc(USTVA_SOLL_TEXT if method == "soll" else USTVA_UNSET_TEXT)}</p><p>{back}</p>'
        return s + '</div>' + Footer()
    review = db.get_input_tax_review(query.year, query.month, query.kind, query.all_rows)
    s += f'<p class="hint">{_esc(INPUT_TAX_INTRO)}</p>'
    if period_to > (today or datetime.date.today()).isoformat():
        s += f'<p class="hint warnColor">{_esc(USTVA_OPEN_PERIOD_TEXT)}</p>'
    switch = (f'<a href="{_esc(review_address(query, False))}">{_esc(INPUT_TAX_REVIEW_LABEL)}</a>' if query.all_rows
              else f'<a href="{_esc(review_address(query, True))}">{_esc(INPUT_TAX_ALL_LABEL)}</a>')
    s += f'<div class="rowWithObjects">{back}{switch}</div>'
    if review.rows:
        s += f'<p class="hint">{_esc(INPUT_TAX_SHOWN_TEXT.format(shown=len(review.rows), total=review.total))}</p>'
        s += f'<div class="splitScroll">{_review_table(review.rows)}</div>'
    else:
        s += f'<p>{_esc(INPUT_TAX_NONE_ALL_TEXT if query.all_rows or review.total == 0 else INPUT_TAX_NONE_REVIEW_TEXT)}</p>'
    if review.set_rows:
        s += f'<h4>{_esc(SET_ROWS_HEADING)}</h4><p class="hint">{_esc(SET_ROWS_TEXT)}</p>'
        s += f'<div class="splitScroll">{_set_rows_table(review.set_rows)}</div>'
        if review.set_more:
            s += f'<p class="hint">{_esc(SET_ROWS_MORE_TEXT.format(count=review.set_more))}</p>'
    s += '</div>'
    s += f'<script>\nvar USTVA_INPUT_DATA = {script_json({"set": INPUT_TAX_SET_PATH})};{INPUT_TAX_JS}</script>'
    s += Footer()
    return s
