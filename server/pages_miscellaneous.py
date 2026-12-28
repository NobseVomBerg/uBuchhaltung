# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Seite „Daten“ (Adresse ``/miscellaneous``) – Datensicherung, vorhandene Sicherungen, Wiederherstellung, Bestand leeren (nur Administratoren,
nicht im Demo-Modus), DATEV-Export, WISO-Importe und die Prüfung der Zahlungszuordnungen; ganz oben, nur bei Funden, die Kästen „Werte, die keine Zahlen sind“ (``_numbers_box``) und „Trigger und Sichten, die nicht von der App stammen“ (``_foreign_objects_box``). Die Datenbank-Übersicht, die SQL-Konsole und der DB-Export stehen auf der About-Seite (``pages.PageAbout``).

In einer Sitzung mit „Angemeldet bleiben“ (``auth.remembered_request``) zeigen die Kästen der Sicherungen – Datensicherung samt Liste, Wiederherstellung, Reste, Bestand
leeren – statt der Formulare und Verweise den festen Satz ``pages.FUNCTION_REMEMBERED_TEXT``; die Kästen mit Befunden bleiben, wie sie sind.
"""
import html as _html
import re
from datetime import datetime as _datetime
from urllib.parse import quote as _quote
import auth as _auth
import demo as _demo
import userctx as _userctx
from db import Database
from db import datev_keys as _datev_keys
from db.settings import SETTING_DATEV_EXPORTED_BY
from db.tax_rates import FIXED_TAX_BPS
from db.wiso_fdb_import import CLEARING_ACCOUNT_NUMBERS, MAX_ADOPTED_ROWS, MAX_LIQUID_SUBACCOUNTS
from money import fmt_eur
from . import stock_reset as _stock_reset
from . import wiso_upload as _wiso_upload
from .handlers import LEFTOVERS_CONFIRM_WORD, MAX_UPLOAD_BODY, WISO_TEXT_DEMO_REFUSED
from .period import parse_iso_date


def Header1(active_page=None):
    from server.pages import Header1 as _H
    return _H(active_page)

def Header2(content=""):
    from server.pages import Header2 as _H
    return _H(content)

def Header3(content=""):
    from server.pages import Header3 as _H
    return _H(content)

def Footer():
    from server.pages import Footer as _F
    return _F()


#: Längste Meldung (``?msg=``), die die Seite anzeigt – die längste Meldung des Programms (der Hinweis des DATEV-Exports mit allen
#: drei Hinweisen) hat gut 1500 Zeichen; was darüber liegt, kann nur eine von Hand gebaute Adresse sein.
MSG_MAX_LENGTH = 2000


def _size_label(size):
    """Dateigröße für die Liste der Sicherungen: KB, MB oder GB mit Dezimalkomma (unter 1 MB mindestens 1 KB)."""
    if size < 1024 ** 2:
        return f'{max(1, round(size / 1024))} KB'
    if size < 1024 ** 3:
        return f'{size / 1024 ** 2:.1f} MB'.replace('.', ',')
    return f'{size / 1024 ** 3:.1f} GB'.replace('.', ',')


def _date_label(timestamp):
    """Zeitpunkt einer Datei als ``TT.MM.JJJJ HH:MM`` in Ortszeit; ``–``, wo sich der Zeitstempel nicht darstellen lässt
    (eine Datei mit absurdem Datum darf die Seite nicht kosten)."""
    try:
        return _datetime.fromtimestamp(timestamp).strftime('%d.%m.%Y %H:%M')
    except (OverflowError, OSError, ValueError):
        return '–'


def _fdb_result_rows(rows):
    """Zeilen einer gespeicherten Ergebnisliste (``adopted_rows``, ``possible_duplicates``).

    Die Ergebnisdatei liegt im Datenordner und kann von Hand verändert sein: Was keine
    Liste ist, gilt als leer, Einträge, die kein Objekt sind, übergeht die Seite –
    statt mit einem Fehler abzubrechen (samt SQL-Konsole).
    """
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _fdb_texts(value):
    """Die Sätze einer gespeicherten Ergebnisliste (``payment_warnings``, ``payments_added``): Was keine Liste ist, gilt als leer, und Einträge, die kein
    Text sind, übergeht die Seite (die Datei kann von Hand verändert sein)."""
    return [text for text in value if isinstance(text, str)] if isinstance(value, list) else []


def _text_list(texts, limit=40):
    """Sätze als Aufzählung, höchstens ``limit``, der Rest als Zahl – alles maskiert."""
    s = '<ul>' + ''.join(f'<li>{_html.escape(str(text))}</li>' for text in texts[:limit])
    if len(texts) > limit:
        s += f'<li>… und {len(texts) - limit} weitere</li>'
    return s + '</ul>'


#: Listen aus dem Ergebnis des Datenbank-Imports, die nur aus fertigen Sätzen bestehen: Schlüssel, Art, Überschrift, Erklärung (leer: keine)
_FDB_LISTS = (
    ('errors', 'warn', 'Nicht gelungen', ''),
    ('invoices_refused', 'warn', 'Nicht übernommene Rechnungen', 'Die App führt eine Rechnung nur mit einer eigenen Nummer und einem Datum. Bitte bei Bedarf von '
                                                                 'Hand anlegen:'),
    ('invoices_differ', 'warn', 'Rechnungen, die in der App anders stehen', 'Unter diesen Nummern führt die App schon eine Rechnung. Sie bleibt, wie sie ist:'),
    ('customers_refused', 'warn', 'Nicht übernommene Kunden', 'Ihre Rechnungen sind übernommen, hängen aber an keinem Kontakt:'),
    ('customers_differ', 'info', 'Kunden, die in der App anders heißen', 'Die Kontakte der App bleiben, wie sie sind; die Rechnungen hängen an ihnen:'),
    ('countries_unknown', 'warn', 'Länder, die die App nicht kennt', 'So übernommen, wie sie in der Datenbank stehen. Bitte im Kontakt das richtige Land wählen:'),
)


def _fdb_list_items(result):
    """Die Punkte aus :data:`_FDB_LISTS` als Liste aus ``(Art, HTML)``, jeder nur, wenn seine Liste nicht leer ist."""
    items = []
    for key, kind, title, text in _FDB_LISTS:
        lines = _fdb_texts(result.get(key))
        if lines:
            sign, text = '\u26a0\ufe0f' if kind == 'warn' else '\u2139\ufe0f', f'<p>{text}</p>' if text else ''
            items.append((kind, f'<h3>{sign} {title} &ndash; {len(lines)}</h3>{text}{_text_list(lines)}'))
    return items


def _booking_link(row_id):
    """Die ID einer Buchung als Link zu ihr – nur, wenn sie eine ganze Zahl ist (die Ergebnisdatei kann von Hand verändert sein), sonst maskiert als Text."""
    if isinstance(row_id, int) and not isinstance(row_id, bool):
        return f'<a href="/transactions/edit?id={row_id}">{row_id}</a>'
    return _html.escape(str(row_id or ''))


def _fdb_rows_table(rows, more=None, link=False):
    """Datum, Betrag, Text und Buchungs-ID (``link``: als Link zu ihr) der Zeilen aus :func:`_fdb_result_rows` als Tabelle, dazu die Spalten ``more``:
    Überschrift -> Funktion, die zur Zeile den Inhalt der Zelle liefert (fertiges HTML)."""
    more = more or {}
    s = '<table><tr><th>Datum</th><th>Betrag</th><th>Text</th><th>Buchungs-ID</th>' + ''.join(f'<th>{title}</th>' for title in more) + '</tr>'
    for row in rows:
        try:
            amount = fmt_eur(row.get('amount'))
        except Exception:                       # Ergebnisdatei von Hand verändert
            amount = str(row.get('amount'))
        s += (f'<tr><td>{_html.escape(str(row.get("date") or ""))}</td>'
              f'<td>{_html.escape(amount)}</td>'
              f'<td>{_html.escape(str(row.get("text") or ""))}</td>'
              f'<td>{_booking_link(row.get("id")) if link else _html.escape(str(row.get("id") or ""))}</td>'
              + ''.join(f'<td>{cell(row)}</td>' for cell in more.values()) + '</tr>')
    return s + '</table>'


def _first_ones(rows):
    """Der Satz unter einer Liste, die ihre Grenze (``MAX_ADOPTED_ROWS``) erreicht, sonst leer."""
    return f'<p>Genannt werden die ersten {MAX_ADOPTED_ROWS}.</p>' if len(rows) >= MAX_ADOPTED_ROWS else ''


def _possible_items(result):
    """Die Buchungen, die einer anderen gleichen (``possible_duplicates``), als Punkt für :func:`_notice_groups`; ohne Einträge leer."""
    rows = _fdb_result_rows(result.get('possible_duplicates'))
    if not rows:
        return []
    count = result.get('possible_duplicates_count', len(rows))
    return [('warn', '<p>Diese Buchungen gleichen einer anderen in Datum und Betrag, aber nicht in Beleg-Nr., Konto, Gegenkonto oder Text. '
                     'Bitte prüfen und eine von beiden löschen, falls es derselbe Vorgang ist.</p>'
                     f'<details><summary>Möglicherweise doppelt ({_html.escape(str(count))})</summary>{_fdb_rows_table(rows)}{_first_ones(rows)}</details>')]


def _conflict_items(result):
    """Die schon importierten Sätze, die der Import heute anders schriebe (``form_conflicts``), als Punkt für :func:`_notice_groups`; ohne Einträge leer."""
    rows = _fdb_result_rows(result.get('form_conflicts'))
    if not rows:
        return []
    count = _result_count(result.get('form_conflicts_count')) or len(rows)
    return [('warn', '<p>Diese schon importierten Sätze sind anders gespeichert, als dieser Import sie '
                     'schreiben würde (z.&nbsp;B. weil ein Konto inzwischen ein Geldkonto ist oder nicht '
                     'mehr). Sie wurden <strong>nicht</strong> geändert &ndash; bitte prüfen.</p>'
                     f'<details><summary>Abweichende Form ({count})</summary>'
                     + _fdb_rows_table(rows, {'Gespeichert': lambda row: _html.escape(str(row.get('stored') or '')),
                                              'Neu': lambda row: _html.escape(str(row.get('fresh') or ''))}) + f'{_first_ones(rows)}</details>')]


def _unclear_items(result):
    """Die schon importierten Buchungen, denen ein Konto fehlt, ohne dass feststeht, welches (``unclear_rows`` des Textimports), und die Zeilen, die darum noch
    nicht gebucht sind (``held``), als Punkt für :func:`_notice_groups`; ohne Einträge leer."""
    rows, held = _fdb_result_rows(result.get('unclear_rows')), _result_count(result.get('held'))
    if not rows:
        return []

    def cell(key, between, limit=None):
        def values(row):
            entries = [str(entry) for entry in row.get(key)] if isinstance(row.get(key), list) else []
            return _html.escape(between.join(entries[:limit]) + (' …' if limit and len(entries) > limit else ''))
        return values
    waiting = '' if not held else (' Eine Zeile der Datei könnte auch dazugehören und ist' if held == 1 else f' {held} Zeilen der Datei könnten auch dazugehören und '
                                   'sind') + ' darum <strong>noch nicht gebucht</strong>: Danach dieselbe Datei noch einmal importieren.'
    return [('warn', '<h3>\u26a0\ufe0f Buchungen, deren Konto nicht feststeht</h3><p>Diesen schon importierten Buchungen fehlt ein Konto, und die Datei sagt nicht '
                     f'eindeutig, welches. Bitte dort zuweisen.{waiting}</p>'
                     f'<details><summary>Ohne Konto ({_result_count(result.get("unclear_count")) or len(rows)})</summary>'
                     + _fdb_rows_table(rows, {'Konto laut Datei': cell('konten', ' oder ', 10), 'CSV-Zeile': cell('zeilen', ', ')}, link=True)
                     + f'{_first_ones(rows)}</details>')]


def _text_import_table(rows, columns):
    """Zeilen eines Textexports (``skipped_rows``, ``not_found``) als Tabelle, höchstens ``MAX_ADOPTED_ROWS``; ``columns``: Überschrift -> Schlüssel. Die
    Werte stammen aus der importierten Datei und werden darum alle maskiert – auch die, die sonst nur Zahlen sind."""
    rows = rows[:MAX_ADOPTED_ROWS]
    return ('<table><tr>' + ''.join(f'<th>{title}</th>' for title in columns) + '</tr>'
            + ''.join('<tr>' + ''.join(f'<td>{_html.escape(str(row.get(key, "")))}</td>' for key in columns.values()) + '</tr>' for row in rows)
            + f'</table>{_first_ones(rows)}')


def _text_import_items(result):
    """Was der Import eines Textexports zu melden hat, als Liste aus ``(Art, HTML)`` wie :func:`_import_notice_items`. Die Ergebnisdatei kann von Hand
    verändert sein: Was nicht passt, gilt als leer."""
    items = []
    errors = _fdb_texts(result.get('errors'))
    if errors:
        items.append(('warn', f'<h3>\u26a0\ufe0f Nicht gelesene Zeilen &ndash; {len(errors)}</h3>{_text_list(errors)}'))
    missing = [(title, _account_numbers(result.get(key), MAX_ADOPTED_ROWS)) for title, key in (('KONTO', 'missing_coa'), ('GEGENKONTO', 'missing_counter_coa'))]
    if any(numbers for _title, numbers in missing):
        items.append(('warn', '<h3>\u26a0\ufe0f Konten, die der Kontenrahmen nicht kennt</h3>'
                              '<p>Ihre Buchungen sind importiert, auf dieser Seite aber ohne Konto. Bitte die Konten <a href="/masterdata/skr">im Kontenrahmen</a> '
                              'ergänzen und dieselbe Datei noch einmal importieren: Der Import trägt sie an den vorhandenen Buchungen nach. Ein eigenes Bank- '
                              'oder Kassenkonto zuerst in der <a href="/masterdata/bankaccounts">Kontenverwaltung</a> anlegen und die schon importierten '
                              'Buchungen darauf löschen.</p>'
                      + ''.join(f'<p>{title}: {numbers}</p>' for title, numbers in missing if numbers)))
    items += _unclear_items(result)
    columns, empty = _fdb_texts(result.get('columns_missing')), _result_count(result.get('accounts_empty'))
    if columns:
        names = f'fehlt die Spalte {_html.escape(columns[0])}' if len(columns) == 1 else f'fehlen die Spalten {_html.escape(", ".join(columns))}'
        items.append(('warn', f'<p class="warnColor">\u26a0\ufe0f Der Datei {names}. Ihre Buchungen sind ohne diese Angabe importiert.</p>'))
    if empty:
        lines = 'Eine neue Buchung steht ohne Konto da: Ihre Zeile nennt' if empty == 1 else f'{empty} neue Buchungen stehen ohne Konto da: Ihre Zeilen nennen'
        items.append(('warn', f'<p class="warnColor">\u26a0\ufe0f {lines} kein KONTO oder kein GEGENKONTO &ndash; bitte zuweisen.</p>'))
    skipped = _fdb_result_rows(result.get('skipped_rows'))
    columns = {'CSV-Zeile': 'zeile', 'Datum': 'datum', 'Referenz': 'ref', 'KONTO': 'konto', 'Betrag': 'betrag', 'Text': 'text'}
    moved, known = [row for row in skipped if 'konto_app' in row], [row for row in skipped if 'konto_app' not in row]
    if moved:
        items.append(('warn', '<p>Diese Zeilen stehen in der App mit einem anderen Bankkonto und gelten als dieselbe Buchung. Ist eine davon eine eigene '
                              f'Zahlung, bitte von Hand buchen.</p><details><summary>Anderes Bankkonto ({len(moved)})</summary>'
                              f'{_text_import_table(moved, {**columns, "Konto in der App": "konto_app"})}</details>'))
    items += _possible_items(result) + _conflict_items(result)
    open_rows = _fdb_result_rows(result.get('not_found'))
    if open_rows:
        items.append(('warn', '<p>Diese Zeilen ließen sich keiner Buchung eindeutig zuordnen. Geändert wurde nichts.</p>'
                              f'<details><summary>Nicht zugeordnete Zeilen ({len(open_rows)})</summary>'
                              + _text_import_table(open_rows, {'CSV-Zeile': 'zeile', 'Datum': 'datum', 'Beleg-Nr.': 'beleg', 'Betrag': 'betrag', 'Text': 'text',
                                                               'Grund': 'grund'}) + '</details>'))
    items += _import_notice_items(result)
    kept = _result_count(result.get('recipients_kept'))
    if kept:
        lines = '1 Zeile' if kept == 1 else f'{kept} Zeilen'
        items.append(('info', f'<p>\u2139\ufe0f Bei {lines} steht an der Buchung schon ein anderer Empfänger oder eine andere IBAN; beides bleibt, wie es '
                              'ist.</p>'))
    if known:
        items.append(('info', f'<details><summary>Übersprungene Zeilen (Duplikate) ({len(known)})</summary>{_text_import_table(known, columns)}</details>'))
    return items


def _import_notices(result):
    """Was der Import eines Textexports zu melden hat (:func:`_text_import_items`), hintereinander als HTML: Dieser Kasten klappt seine Punkte nicht ein."""
    return ''.join(html for _kind, html in _text_import_items(result))


def _account_numbers(value, limit=30):
    """Kontonummern aus dem Ergebnis des Imports als Text („6805, 6815“, höchstens ``limit``); alles, was keine Liste ganzer Zahlen ist, bleibt leer."""
    if not isinstance(value, (list, tuple)):
        return ''
    numbers = [str(number) for number in value if isinstance(number, int) and not isinstance(number, bool)]
    return ', '.join(numbers[:limit]) + (', …' if len(numbers) > limit else '')


def _result_count(value):
    """Zähler aus einer gespeicherten Ergebnisdatei: eine ganze Zahl ab 1, sonst 0 (die Datei
    liegt im Datenordner und kann von Hand verändert sein)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _entry_rows_table(rows, with_id=True):
    """Buchungssätze aus dem Ergebnis eines WISO-Imports (``date``, ``amount``, ``account``, ``counter_account``, ``text``) als Tabelle – die
    verwaisten Zeilen (``orphaned_rows``) mit ihrer ``id``, die zur Buchung führt; Sätze, die der Import nicht angelegt hat
    (``bank_booked_in_app_rows``), haben keine (``with_id=False``). Alles maskiert: Die ID wird nur dann ein Link, wenn sie eine ganze Zahl ist."""
    s = ('<table><tr><th>Datum</th><th>Betrag</th><th>Konto</th><th>Gegenkonto</th><th>Text</th>'
         f'{"<th>Buchungs-ID</th>" if with_id else ""}</tr>')
    for row in rows:
        try:
            amount = fmt_eur(row.get('amount'))
        except Exception:                       # Ergebnisdatei von Hand verändert
            amount = str(row.get('amount'))
        s += (f'<tr><td>{_html.escape(str(row.get("date") or ""))}</td>'
              f'<td>{_html.escape(amount)}</td>'
              f'<td>{_html.escape(str(row.get("account") if row.get("account") is not None else ""))}</td>'
              f'<td>{_html.escape(str(row.get("counter_account") if row.get("counter_account") is not None else ""))}</td>'
              f'<td>{_html.escape(str(row.get("text") or ""))}</td>'
              f'{f"<td>{_booking_link(row.get("id"))}</td>" if with_id else ""}</tr>')
    return s + '</table>'


#: Der Satz der Seite, wenn die Datei des Textexports größer ist als ``MAX_UPLOAD_BODY``: Das Formular ist ein gewöhnliches Formular, und
#: eine Ablehnung des Servers (413, ohne den Body zu lesen) käme im Browser nicht an – darum prüft die Seite die Größe vor dem Absenden.
WISO_TEXT_TOO_BIG = f'Die Datei ist zu groß (höchstens {MAX_UPLOAD_BODY // (1024 * 1024)} MB).'


#: Hinweise über dem Absenden des Imports aus der WISO-Datenbank, wenn der Bestand nicht leer ist (``{n}``: die Zahl der
#: Buchungen bzw. der aus einem früheren Import stammenden), und die Beschriftung des Pflicht-Kästchens.
STOCK_NOTICE_BOOKINGS = ('Es gibt bereits {n} Buchungen. Der Import ist für einen leeren Bestand gedacht: Buchungen, die '
                         'schon erfasst sind (von Hand, aus Kontoauszügen oder einem Textimport), können danach doppelt '
                         'vorhanden sein.')
STOCK_NOTICE_WISO_ROWS = ('Es gibt bereits {n} Buchungen aus einem Import der WISO-Datenbank. Ein weiterer Import erkennt '
                          'sie wieder – auch Sätze, die WISO inzwischen neu angelegt hat (etwa nach einem '
                          'DATEV-Export). Buchungen, die es in WISO nicht mehr gibt, stehen danach in einer Liste und '
                          'müssen von Hand bereinigt werden; in WISO nachträglich geänderte Beträge übernimmt der Import '
                          'nicht. In der App gelöschte Buchungen kann er wieder anlegen.')
STOCK_CONFIRM_LABEL = 'Trotzdem in den vorhandenen Bestand importieren'


def _wiso_stock_confirmation(stock):
    """Hinweis und Pflicht-Kästchen (``confirm_existing``) für das Formular „Import aus der Datenbank“, wenn der Bestand nicht
    leer ist – ``stock`` ist ``Database.wiso_import_stock()``: ``bookings`` (alle Zeilen) und ``wiso_rows`` (aus einem Import der
    WISO-Datenbank). Gibt es Zeilen aus einem solchen Import, nennt der Hinweis deren Zahl, sonst die aller Buchungen. Bei
    leerem Bestand kommt nichts (leerer Text)."""
    if not stock['bookings']:
        return ''
    if stock['wiso_rows']:
        notice = STOCK_NOTICE_WISO_ROWS.format(n=stock['wiso_rows'])
    else:
        notice = STOCK_NOTICE_BOOKINGS.format(n=stock['bookings'])
    return (f'<p class="warnColor">\u26a0\ufe0f {_html.escape(notice)}</p>'
            '<div class="rowWithObjects"><label><input type="checkbox" name="confirm_existing" value="1" required>'
            f'&nbsp;{_html.escape(STOCK_CONFIRM_LABEL)}</label></div>')


#: Hinweise im DATEV-Formular: ``DATEV_TRANSFER_NOTE`` steht dauernd dort (der Export liefert eine Datei, kein Skript sieht
#: seine Antwort); ``DATEV_CONFIRM_NOTICE`` (``{von}``/``{bis}``: der Zeitraum, für den der Hinweis kam) und das Pflicht-Kästchen
#: kommen über das Absenden, nachdem der Export Hinweise zum Stapel gemeldet hat (Meldung darunter).
DATEV_TRANSFER_NOTE = ('Überträge zwischen eigenen Konten, die auf beiden Bankbewegungen kontiert sind, stehen nur einmal im '
                       'Stapel (Ausgangsseite). Wo das nicht sicher zu erkennen ist, bleibt jede Zeile stehen und der Export '
                       'weist darauf hin.')
DATEV_CONFIRM_NOTICE = 'Für den Zeitraum {von} bis {bis} gibt es Hinweise zum Stapel (Meldung unten).'
DATEV_CONFIRM_LABEL = 'Trotzdem exportieren'

#: Hinweis unter dem DATEV-Formular, solange an der eigenen Firma Soll-Versteuerung eingetragen ist (seit 2.4.0): Die Angabe
#: wird nur gespeichert, der Stapel bleibt, wie er ist. Bei Ist-Versteuerung oder ohne Angabe steht dort nichts.
#: Der Hinweis unter dem DATEV-Formular, sobald die Stammdaten einen Steuersatz führen, für den der Export keinen BU-Schlüssel ableitet (jeder Satz über 0
#: außerhalb der Sätze mit festen Steuerkonten, ``db.tax_rates.FIXED_TAX_BPS``): fest, ohne Zahlen des Bestands. Wie viele Buchungssätze eines Stapels es
#: betrifft, zählt der Export (``handlers.DatevStack.hint``)
DATEV_RATE_NOTE = ('Die Stammdaten führen einen Steuersatz, für den der Export keinen BU-Schlüssel ableitet: Buchungssätze mit einem solchen Satz '
                   'tragen ihn nur in der Spalte ‚EU-Steuersatz‘ bzw. gar nicht im Stapel. Bitte mit dem Steuerbüro klären.')

#: Der Stapel ließ sich nicht holen (Netz, Ablehnung ohne Weiterleitung): ein fester Satz, nie der Text der Antwort
DATEV_FETCH_FAILED = 'Der DATEV-Export ist nicht angekommen – bitte erneut versuchen.'
#: Der Server hat ohne Weiterleitung abgelehnt (403: etwa eine Seite, die seit einer neuen Anmeldung offen steht) – ein neuer Versuch gelingt erst nach dem Laden
DATEV_FETCH_REFUSED = 'Der Server hat den Export abgelehnt – bitte die Seite neu laden und erneut versuchen.'

DATEV_VAT_SOLL_NOTE = ('Für die eigene Firma ist Soll-Versteuerung eingetragen. Die App weist Erlös und Umsatzsteuer '
                       'weiterhin mit dem Zahlungseingang aus – auch im DATEV-Stapel.')

#: Die Prüfsumme des Hinweises (``handlers._datev_check``): 16 Kleinbuchstaben und Ziffern, sonst gilt sie nicht
_DATEV_CHECK = re.compile(r'[0-9a-f]{16}')


def _datev_confirmation(date_from, date_to, check):
    """Hinweis, Pflicht-Kästchen (``confirm_export``) und das versteckte Feld ``confirmed_check`` im DATEV-Formular, nachdem der
    Export Hinweise zum Stapel gemeldet hat. Die Bestätigung gilt nur für genau diesen Hinweis: Ändert sich der Zeitraum oder
    der Bestand, passt die Prüfsumme nicht mehr, und der Hinweis kommt neu. Alle Werte sind geprüft (ISO-Daten, 16 Zeichen
    Prüfsumme) und maskiert."""
    return (f'<input type="hidden" name="confirmed_check" value="{_html.escape(check, quote=True)}">'
            f'<p class="warnColor">\u26a0\ufe0f {_html.escape(DATEV_CONFIRM_NOTICE.format(von=date_from, bis=date_to))}</p>'
            '<div class="rowWithObjects"><label><input type="checkbox" name="confirm_export" value="1" required>'
            f'&nbsp;{_html.escape(DATEV_CONFIRM_LABEL)}</label></div>')


def _import_notice_items(result):
    """Hinweise zu Vorzeichen, Konten 1000–1099, unbekannten Steuerschlüsseln, älteren
    Überträgen, Unterkonten und AfA aus dem Ergebnis eines WISO-Imports (Text- und Datenbank-Import
    melden beide ``negative_gross``, ``stock_range_accounts``, ``legacy_stock_rows`` und
    ``legacy_mirrors``; ``unknown_tax_keys`` – eine Liste von ``{'schluessel', 'anzahl'}`` – kommt
    nur vom Textimport, vom Datenbank-Import kommen ``subaccount_rows``,
    ``future_depreciations_skipped`` (mit ``depreciations_planned``), ``future_depreciations_kept``,
    ``depreciation_conflicts`` mit der Liste ``depreciation_conflict_rows`` aus ``{'anlage', 'jahr'}``, die Liste
    ``liquid_subaccounts`` aus ``{'nummer', 'basis', 'anzahl'}``, ``regrouped_rows`` (mit ``regrouped_text_differs``) und
    ``orphaned_rows_count`` mit der Liste ``orphaned_rows`` aus ``{'id', 'date', 'amount', 'account', 'counter_account',
    'text'}``; ebenfalls nur vom Datenbank-Import: ``uncommitted_records``, ``unreadable_versions`` und ``unknown_tx_state`` –
    die Sätze der WISO-Datei, die nicht abgeschlossene Vorgänge betreffen) als HTML. Die Ergebnisdatei kann
    von Hand verändert sein: Was nicht passt, gilt als leer bzw. 0, und jeder Wert aus ihr wird
    maskiert.

    Ergebnis: eine Liste aus ``(Art, HTML)`` in der Reihenfolge der Seite – ``'warn'`` für alles, was nachzusehen ist, ``'info'`` für das, was der
    Import nur mitteilt. Die Seite klappt beide Gruppen ein (``_notice_groups``)."""
    items = []
    uncommitted = _result_count(result.get('uncommitted_records'))
    if uncommitted:
        s = ''
        records = ('1 Satz aus einem nicht abgeschlossenen Vorgang' if uncommitted == 1
                   else f'{uncommitted} Sätze aus nicht abgeschlossenen Vorgängen')
        s += (f'<p>\u2139\ufe0f Die WISO-Datenbank enthielt {records} (WISO war beim Kopieren geöffnet oder wurde nicht '
              'sauber beendet). Übernommen wurde jeweils der letzte abgeschlossene Stand.</p>')
        items.append(('info', s))
    unreadable = _result_count(result.get('unreadable_versions'))
    if unreadable:
        s = ''
        records = ('1 Satz ließ sich nicht auf einen abgeschlossenen Stand zurückführen und fehlt' if unreadable == 1
                   else f'{unreadable} Sätze ließen sich nicht auf einen abgeschlossenen Stand zurückführen und fehlen')
        s += (f'<p class="warnColor">\u26a0\ufe0f {records} im Import – bitte WISO schließen, die Datei neu kopieren '
              'und den Import wiederholen.</p>')
        items.append(('warn', s))
    unknown = _result_count(result.get('unknown_tx_state'))
    if unknown:
        s = ''
        text = ('Bei 1 Satz ließ sich nicht feststellen, ob sein Vorgang abgeschlossen ist; er wurde übernommen, wie er '
                'in der Datei steht.' if unknown == 1 else
                f'Bei {unknown} Sätzen ließ sich nicht feststellen, ob ihr Vorgang abgeschlossen ist; sie wurden '
                'übernommen, wie sie in der Datei stehen.')
        s += f'<p class="warnColor">\u26a0\ufe0f {text}</p>'
        items.append(('warn', s))
    cut = _result_count(result.get('cut_texts'))
    if cut:
        texts = '1 Text ließ sich' if cut == 1 else f'{cut} Texte ließen sich'
        items.append(('warn', f'<p class="warnColor">\u26a0\ufe0f {texts} nicht vollständig aus der WISO-Datenbank lesen (Rechnungstexte, Positionen oder '
                              'Notizen) &ndash; bitte dort nachsehen.</p>'))
    unresolved = _result_count(result.get('unresolved_accounts'))
    if unresolved:
        sides = '1 Kontoseite neuer Buchungssätze blieb' if unresolved == 1 else f'{unresolved} Kontoseiten neuer Buchungssätze blieben'
        items.append(('warn', f'<p class="warnColor">\u26a0\ufe0f {sides} leer: Das Konto ließ sich im Kontenrahmen nicht anlegen &ndash; bitte in der Buchungsliste '
                              'zuweisen.</p>'))
    unclear = _result_count(result.get('accounts_unclear'))
    if unclear:
        rows = '1 schon importierte Buchung hat' if unclear == 1 else f'{unclear} schon importierte Buchungen haben'
        items.append(('warn', f'<p class="warnColor">\u26a0\ufe0f {rows} auf einer Seite kein Konto, und es ist nicht sicher, welches dort fehlt &ndash; bitte in '
                              'der Buchungsliste zuweisen.</p>'))
    negative = _result_count(result.get('negative_gross'))
    if negative:
        s = ''
        s += (f'<h3>\u26a0\ufe0f Negative Bruttobeträge &ndash; {negative} Sätze</h3>'
              '<p>Bei diesen Sätzen steht genau ein Zahlungskonto (Bank, Kasse oder '
              'Verrechnungskonto) auf einer Seite. Das Vorzeichen richtet sich dann nach der '
              'Geldbewegung, nicht nach dem negativen Bruttobetrag. WISO schreibt Bruttobeträge '
              'üblicherweise nicht negativ &ndash; Stornos und Erstattungen stehen dort mit '
              'vertauschten Konten. Diese Sätze fallen aus dem Muster (bearbeitete Datei, andere '
              'Programmversion) &ndash; bitte nachsehen.</p>')
        items.append(('warn', s))
    accounts = [row for row in (result.get('stock_range_accounts') or []) if isinstance(row, dict)]
    if accounts:
        s = ''
        s += (f'<h3>\u26a0\ufe0f Konten 1000&ndash;1099 &ndash; {len(accounts)}</h3>'
              '<p>Konten 1000&ndash;1099 sind im SKR04 Vorräte; ältere Versionen haben sie als '
              'Kasse gelesen &ndash; bitte prüfen, ob hier eine Kasse gemeint ist. Buchungen gegen '
              'diese Konten werden als Umbuchung gelesen und erscheinen nicht in der EÜR.</p>'
              '<table><tr><th>Konto</th><th>Bezeichnung</th><th>Buchungen</th></tr>')
        for row in accounts:
            s += (f'<tr><td>{_html.escape(str(row.get("nummer", "")))}</td>'
                  f'<td>{_html.escape(str(row.get("bezeichnung", "")))}</td>'
                  f'<td>{_html.escape(str(row.get("anzahl", "")))}</td></tr>')
        s += '</table>'
        items.append(('warn', s))
    tax_keys = _fdb_result_rows(result.get('unknown_tax_keys'))
    if tax_keys:
        s = ''
        total = _result_count(result.get('unknown_tax_key_rows')) or sum(_result_count(row.get('anzahl')) for row in tax_keys)
        s += (f'<h3>\u26a0\ufe0f Unbekannte Steuerschlüssel &ndash; {total} Zeilen</h3>'
              '<p>Diese Zeilen tragen einen Steuerschlüssel, den die App nicht kennt. Sie wurden '
              'ohne Steuersatz importiert &ndash; bitte prüfen, ob dort Steuer zu buchen ist.</p>'
              '<table><tr><th>Schlüssel</th><th>Zeilen</th></tr>')
        for row in tax_keys:
            s += (f'<tr><td>{_html.escape(str(row.get("schluessel", "")), quote=True)}</td>'
                  f'<td>{_html.escape(str(_result_count(row.get("anzahl"))), quote=True)}</td></tr>')
        s += '</table>'
        items.append(('warn', s))
    liquid = _fdb_result_rows(result.get('liquid_subaccounts'))
    if liquid:
        s = ''
        s += (f'<h3>\u26a0\ufe0f Unterkonten von Zahlungskonten &ndash; {len(liquid)}</h3>'
              '<p>Diese Konten sind in WISO Unterkonten eines Bank-, Kassen- oder Verrechnungskontos, '
              'in der App aber kein Zahlungskonto. Buchungen darauf werden als Umbuchung gelesen und '
              'erscheinen nicht in der EÜR. Bitte das Konto vor dem Import als Bank- oder Kassenkonto '
              'anlegen und neu importieren.</p>'
              '<table><tr><th>Konto</th><th>Unterkonto von</th><th>Buchungen</th></tr>')
        for row in liquid:
            s += (f'<tr><td>{_html.escape(str(row.get("nummer", "")), quote=True)}</td>'
                  f'<td>{_html.escape(str(row.get("basis", "")), quote=True)}</td>'
                  f'<td>{_html.escape(str(row.get("anzahl", "")), quote=True)}</td></tr>')
        s += '</table>'
        if len(liquid) >= MAX_LIQUID_SUBACCOUNTS:
            s += f'<p>Genannt werden die ersten {MAX_LIQUID_SUBACCOUNTS}.</p>'
        items.append(('warn', s))
    conflicts = _fdb_result_rows(result.get('depreciation_conflict_rows'))
    conflict_count = _result_count(result.get('depreciation_conflicts')) or len(conflicts)
    if conflict_count:
        s = ''
        s += (f'<h3>\u26a0\ufe0f AfA schon in der App gebucht &ndash; {conflict_count}</h3>'
              '<p>Für diese Jahre ist die AfA schon in der App gebucht; der AfA-Satz aus der '
              'WISO-Datenbank wurde nicht übernommen.</p>')
        if conflicts:
            s += '<table><tr><th>Anlage</th><th>Jahr</th></tr>'
            for row in conflicts:
                s += (f'<tr><td>{_html.escape(str(row.get("anlage", "")), quote=True)}</td>'
                      f'<td>{_html.escape(str(row.get("jahr", "")), quote=True)}</td></tr>')
            s += '</table>'
            if conflict_count > len(conflicts):
                s += f'<p>Genannt werden die ersten {len(conflicts)}.</p>'
        items.append(('warn', s))
    orphans = _fdb_result_rows(result.get('orphaned_rows'))
    orphan_count = _result_count(result.get('orphaned_rows_count')) or len(orphans)
    if orphan_count:
        s = ''
        s += (f'<h3>\u26a0\ufe0f Nicht mehr in WISO vorhandene Buchungen &ndash; {orphan_count}</h3>'
              f'<p>{orphan_count} Buchungen aus einem früheren Import stehen so nicht mehr in der WISO-Datenbank '
              '(dort gelöscht, geändert oder neu angelegt). Sie zählen in den Auswertungen weiter mit '
              '&ndash; bitte prüfen und löschen, was doppelt ist.</p>')
        if orphans:
            s += _entry_rows_table(orphans)
            if orphan_count > len(orphans):
                s += f'<p>Genannt werden die ersten {len(orphans)}.</p>'
        items.append(('warn', s))
    regrouped = _result_count(result.get('regrouped_rows'))
    if regrouped:
        s = ''
        s += (f'<p>\u2139\ufe0f {regrouped} neu angelegte WISO-Buchungen wurden wiedererkannt und nicht doppelt '
              'angelegt')
        regrouped_text = _result_count(result.get('regrouped_text_differs'))
        if regrouped_text:
            s += f', davon {regrouped_text} mit geändertem Text (der Text der App bleibt)'
        s += '.</p>'
        items.append(('info', s))
    stock_legacy = _result_count(result.get('legacy_stock_rows'))
    if stock_legacy:
        s = ''
        s += (f'<p>\u2139\ufe0f {stock_legacy} Buchungen auf Konten 1000&ndash;1099 stammen aus einer '
              'älteren Version und sind nach deren Lesart gespeichert; ihre Form und ihr Betrag '
              'wurden nicht verändert, und sie wurden nicht erneut angelegt.</p>')
        items.append(('info', s))
    legacy = _result_count(result.get('legacy_mirrors'))
    if legacy:
        s = ''
        s += (f'<p>\u2139\ufe0f {legacy} ältere Überträge sind noch nach der alten Lesart '
              'gespeichert; ihre Form und ihr Betrag wurden nicht verändert.</p>')
        items.append(('info', s))
    subaccounts = _result_count(result.get('subaccount_rows'))
    if subaccounts:
        s = ''
        s += (f'<p>\u2139\ufe0f {subaccounts} Buchungen stehen aus einem älteren Import noch auf dem '
              'Basiskonto statt auf dem eigenen Unterkonto. Sie bleiben unverändert &ndash; für die '
              'getrennten Konten die Daten in eine frische Datenbank importieren.</p>')
        items.append(('info', s))
    future = _result_count(result.get('future_depreciations_skipped'))
    if future:
        s = ''
        s += (f'<p>\u2139\ufe0f {future} vorausgeplante AfA-Sätze mit einem Datum nach dem Importtag '
              'wurden nicht als Buchung übernommen.')
        planned = _result_count(result.get('depreciations_planned'))
        if planned:
            s += (f' {planned} Jahre stehen als geplant im AfA-Plan der Anlagen; die AfA ist im '
                  'jeweiligen Jahr in der App zu buchen.')
        s += '</p>'
        items.append(('info', s))
    filled = _result_count(result.get('accounts_filled'))
    if filled:
        rows = '1 schon importierte Buchung hatte' if filled == 1 else f'{filled} schon importierte Buchungen hatten'
        items.append(('info', f'<p>\u2139\ufe0f {rows} auf einer Seite kein Konto; der Import hat es nachgetragen.</p>'))
    kept = _result_count(result.get('future_depreciations_kept'))
    if kept:
        s = ''
        s += (f'<p>\u2139\ufe0f {kept} AfA-Buchungen mit einem Datum nach dem Importtag stammen aus einem '
              'früheren Import. Sie bleiben unverändert in den Büchern; ihre Jahre gelten als gebucht.</p>')
        items.append(('info', s))
    keys_filled = _result_count(result.get('datev_keys_filled'))
    if keys_filled:
        s = ''
        s += (f'<p>\u2139\ufe0f {keys_filled} schon importierte Buchungen haben den BU-Schlüssel aus der '
              'WISO-Datenbank bekommen (für den DATEV-Export); sonst blieb an ihnen nichts geändert.</p>')
        items.append(('info', s))
    mismatches = _result_count(result.get('datev_key_rate_mismatches'))
    if mismatches:
        s = ''
        s += (f'<p>\u2139\ufe0f {mismatches} Buchungen tragen in der App einen anderen Steuersatz als in WISO &ndash; '
              'ihr DATEV-Schlüssel wurde nicht übernommen, der Export leitet ihn aus dem Satz der App ab.</p>')
        items.append(('info', s))
    no_key = _result_count(result.get('datev_no_key_marked'))
    if no_key:
        s = ''
        s += f'<p>\u2139\ufe0f {no_key} Sätze ohne BU-Schlüssel der Quelle gekennzeichnet.</p>'
        items.append(('info', s))
    shares_set = _result_count(result.get('private_shares_set'))
    if shares_set:
        s = ''
        s += (f'<p>\u2139\ufe0f Privatanteil an {shares_set} Konten übernommen '
              f'({_html.escape(_account_numbers(result.get("private_share_accounts")))}).</p>')
        items.append(('info', s))
    share_conflicts = _result_count(result.get('private_share_conflicts'))
    if share_conflicts:
        s = ''
        s += (f'<p>\u2139\ufe0f Privatanteil an {share_conflicts} Konten weicht von der Quelle ab und bleibt '
              f'({_html.escape(_account_numbers(result.get("private_share_conflict_accounts")))}).</p>')
        items.append(('info', s))
    if _result_count(result.get('datev_numbers_set')):
        s = ''
        s += ('<p>\u2139\ufe0f Berater- und Mandantennummer für den DATEV-Export stehen jetzt in den Stammdaten der '
              'eigenen Firma (aus der WISO-Datenbank).</p>')
        items.append(('info', s))
    return items + _fdb_bank_items(result)


def _fdb_bank_items(result):
    """Was der Import aus den Kontoumsätzen der Datenbank gemacht hat (``bank_…`` im Ergebnis): nur Zählungen und Kontonummern, jede Zeile nur,
    wenn ihr Zähler über 0 liegt – als Liste aus ``(Art, HTML)`` wie :func:`_import_notice_items`."""
    items = []
    created = _account_numbers(result.get('bank_accounts_created'))
    if created:
        s = ''
        s += f'<p>ℹ️ Zahlungskonto aus der Datenbank angelegt: {_html.escape(created)}.</p>'
        items.append(('info', s))
    movements = _result_count(result.get('bank_movements'))
    if movements:
        s = ''
        s += (f'<p>ℹ️ {movements} Bankbewegungen aus den Kontoumsätzen der Datenbank angelegt, '
              f'{_result_count(result.get("bank_entries_linked"))} Buchungssätze daran gehängt')
        opened = _result_count(result.get('bank_movements_open'))
        if opened:
            s += f'; {opened} Bewegungen haben in der Datenbank keinen Buchungssatz und sind offen'
        s += '.</p>'
        items.append(('info', s))
    unassigned = _result_count(result.get('bank_lines_unassigned'))
    if unassigned:
        s = ''
        numbers = _account_numbers(result.get('bank_accounts_unassigned'))
        s += (f'<p>⚠️ {unassigned} Kontoumsätze nicht übernommen: Ihr Konto'
              f'{" (" + _html.escape(numbers) + ")" if numbers else ""} ist in der App kein eindeutiges Zahlungskonto. '
              'Die Buchungssätze dazu bleiben ohne Bankbewegung.</p>')
        items.append(('warn', s))
    all_declined = result.get('bank_accounts_declined')
    all_declined = [number for number in (all_declined if isinstance(all_declined, (list, tuple)) else [])
                    if isinstance(number, int) and not isinstance(number, bool)]
    declined = _account_numbers([number for number in all_declined if number not in CLEARING_ACCOUNT_NUMBERS])
    if declined:
        s = ''
        s += (f'<p>⚠️ Konto der Datenbank nicht als Zahlungskonto angelegt ({_html.escape(declined)}): Die App führt schon ein '
              'Bankkonto, das dasselbe sein kann, oder Buchungssätze aus einem früheren Import. Ist es dasselbe Bankkonto, beim vorhandenen '
              'Zahlungskonto diese Kontonummer eintragen &ndash; sonst in einen leeren Bestand importieren.</p>')
        items.append(('warn', s))
    # Das Verrechnungskonto für sich: Seine Nummer lässt sich in den Stammdaten bei keinem Konto eintragen
    clearing = _account_numbers([number for number in all_declined if number in CLEARING_ACCOUNT_NUMBERS])
    if clearing:
        s = ''
        s += (f'<p>⚠️ Verrechnungskonto der Datenbank nicht als Zahlungskonto angelegt ({_html.escape(clearing)}): Der Bestand führt schon '
              'Buchungssätze auf diesem Konto oder aus einem früheren Import. Seine Kontoumsätze bleiben ohne Bewegung &ndash; dafür in '
              'einen leeren Bestand importieren. Ein Verrechnungskonto, das in der Datenbank eine IBAN trägt, legt der Import nicht an.</p>')
        items.append(('warn', s))
    blocked = _result_count(result.get('bank_lines_blocked'))
    if blocked:
        s = ''
        numbers = _account_numbers(result.get('bank_accounts_blocked'))
        s += (f'<p>⚠️ {blocked} Kontoumsätze nicht übernommen: Auf dem Konto'
              f'{" (" + _html.escape(numbers) + ")" if numbers else ""} stehen schon Bewegungen anderer Herkunft '
              '(Kontoauszüge oder von Hand gebucht) &ndash; dieselben Umsätze stünden sonst doppelt in den Büchern.</p>')
        items.append(('warn', s))
    unusable = _result_count(result.get('bank_lines_unusable'))
    if unusable:
        s = ''
        s += (f'<p>⚠️ {unusable} Kontoumsätze ohne Buchungstag, ohne Betrag oder in einer anderen Währung als Euro '
              'nicht übernommen.</p>')
        items.append(('warn', s))
    booked = _result_count(result.get('bank_lines_booked'))
    if booked:
        s = ''
        s += (f'<p>ℹ️ {booked} Kontoumsätze nicht übernommen: Ihre Buchungssätze hängen schon an einer Bankbewegung.</p>')
        items.append(('info', s))
    in_app_rows = _fdb_result_rows(result.get('bank_booked_in_app_rows'))
    in_app = _result_count(result.get('bank_booked_in_app')) or len(in_app_rows)
    if in_app:
        s = ''
        s += (f'<p>⚠️ {in_app} Buchungssätze der Datenbank nicht angelegt: Ihr Kontoumsatz oder ein anderer desselben Vorgangs ist in der App schon '
              'gebucht. Soll die Buchung der Datenbank gelten, die der App löschen und den Import wiederholen.</p>')
        if in_app_rows:
            s += '<details><summary>Welche Buchungssätze das sind</summary>' + _entry_rows_table(in_app_rows, with_id=False)
            if in_app > len(in_app_rows):
                s += f'<p>Genannt werden die ersten {len(in_app_rows)}.</p>'
            s += '</details>'
        items.append(('warn', s))
    differ = _result_count(result.get('bank_movements_differ'))
    if differ:
        s = ''
        s += (f'<p>⚠️ {differ} Kontoumsätze treffen auf eine früher angelegte Bankbewegung mit anderem Konto oder Betrag '
              '&ndash; sie blieb unverändert, der Umsatz wurde nicht übernommen.</p>')
        items.append(('warn', s))
    missing = _result_count(result.get('bank_entries_missing'))
    if missing:
        s = ''
        s += (f'<p>⚠️ {missing} Buchungssätze ließen sich nicht an ihre neue Bankbewegung hängen (in den Büchern nicht '
              'wiedergefunden oder schon zugeordnet) &ndash; bitte in der Buchungsliste prüfen.</p>')
        items.append(('warn', s))
    unbalanced = _result_count(result.get('bank_unbalanced'))
    if unbalanced:
        s = ''
        s += (f'<p>⚠️ Bei {unbalanced} Bankbewegungen dieses Imports ergeben die Buchungssätze nicht den Betrag der Bewegung '
              '&ndash; bitte in der Buchungsliste prüfen.</p>')
        items.append(('warn', s))
    return items


def _fdb_bank_lines(result):
    """Die Zeilen aus :func:`_fdb_bank_items` hintereinander als HTML."""
    return ''.join(html for _kind, html in _fdb_bank_items(result))


def _fdb_bank_summary(result):
    """Die eine Zeile zu den Bankbewegungen, die im Ergebnis des Imports immer zu sehen ist: nur die Zählungen; leer ohne neue Bewegungen."""
    movements = _result_count(result.get('bank_movements'))
    if not movements:
        return ''
    parts = [f'{movements} Bankbewegungen', f'{_result_count(result.get("bank_entries_linked"))} Buchungssätze daran']
    opened = _result_count(result.get('bank_movements_open'))
    if opened:
        parts.append(f'{opened} offen')
    return f'<p>{", ".join(parts)}.</p>'


def _notice_groups(items):
    """Die Hinweise eines Imports (Liste aus ``(Art, HTML)``) als zwei eingeklappte Gruppen: zuerst, was nachzusehen ist (``'warn'``, Überschrift in
    Warnfarbe), dann, was der Import nur mitteilt (``'info'``). Die Überschrift nennt die Zahl der Punkte; eine leere Gruppe entfällt."""
    s = ''
    for kind, label, css in (('warn', '\u26a0\ufe0f Bitte prüfen', ' class="warnColor"'), ('info', '\u2139\ufe0f Hinweise', '')):
        group = [html for item_kind, html in items if item_kind == kind]
        if group:
            s += f'<details><summary{css}>{label} ({len(group)})</summary>' + ''.join(group) + '</details>'
    return s


def _message_script(msg):
    """Der Skriptblock mit der Meldung einer Weiterleitung (``?msg=``): Die Skripte der Kästen zeigen ``miscMsg`` nur als Text."""
    from server.pages import script_json
    return '<script>var miscMsg = ' + script_json(msg[:MSG_MAX_LENGTH] if isinstance(msg, str) else '') + ';</script>'


def _backup_table(can_delete):
    """Die vorhandenen Sicherungen zum Herunterladen und (``can_delete``) Löschen: Archive, Kopien vor einer Programm-Umstellung und beim Zurückspielen ersetzte
    Datenbanken (Positivliste in ``backup.downloadable_backups``, dieselbe für beide Wege). Jeder Wert aus dem Dateisystem wird maskiert; der Link trägt den Namen
    prozentkodiert, der Knopf „Löschen“ den Namen als JSON (``appConfirmPost`` schickt ihn im Formularfeld ``file``). Im Demo-Modus teilen alle Besucher ein
    Verzeichnis: Dort gibt es den Knopf nicht (``POST /backup/delete`` ist 403)."""
    from server.backup import DAMAGED_MARK, downloadable_backups
    from server.pages import script_json
    entries = downloadable_backups(_userctx.user_data_dir())
    if not entries:
        return '<p class="muted">Noch keine Sicherungen vorhanden.</p>'
    s = ('<h3>Vorhandene Sicherungen</h3><table class="backupTable"><tr><th>Datei</th><th>Art</th><th>Angelegt</th>'
         '<th class="num">Größe</th><th></th></tr>')
    for entry in entries:
        kind = {'migration': f'vor Umstellung auf {entry.version} (nur Datenbank)', 'former': 'beim Zurückspielen ersetzte Datenbank'}.get(
            entry.kind, 'Sicherung, Datenbank beschädigt' if DAMAGED_MARK in entry.name else 'Sicherung')
        link = _html.escape('/backup/download?file=' + _quote(entry.name, safe=''), quote=True)
        delete = ''
        if can_delete:
            note = ' Über sie führt der Weg zurück auf die Version vor der Umstellung.' if entry.kind == 'migration' else ''
            question = _html.escape(script_json(f'Sicherung {entry.name} wirklich löschen?{note}'), quote=True)
            file = _html.escape(script_json(entry.name), quote=True)
            delete = (' <button type="button" class="coloredButton btn-sm bg-red" '
                      f'onclick="appConfirmPost(\'/backup/delete\', {question}, {{file: {file}}})">Löschen</button>')
        s += (f'<tr><td>{_html.escape(entry.name)}</td><td>{_html.escape(kind)}</td>'
              f'<td>{_html.escape(_date_label(entry.mtime))}</td>'
              f'<td class="num">{_html.escape(_size_label(entry.size))}</td>'
              f'<td><a href="{link}">Herunterladen</a>{delete}</td></tr>')
    s += '</table>'
    if any(entry.kind == 'migration' for entry in entries):
        s += ('<p class="hint">Sicherungen vor einer Programm-Umstellung stehen nicht im Formular der Wiederherstellung; '
              'zurückspielen wie im README beschrieben.</p>')
    return s


def _restore_form():
    """Der Inhalt des Kastens „Wiederherstellung“: das Formular und das Skript, das sein Ergebnis meldet; in einer Sitzung mit „Angemeldet bleiben“ der feste Satz."""
    from server.backup import restorable_backups
    from server.pages import FUNCTION_REMEMBERED_TEXT
    s = '<h2>&#x267B;&#xFE0F; Wiederherstellung</h2>'
    if _auth.remembered_request():
        return s + f'<p class="hint">{_html.escape(FUNCTION_REMEMBERED_TEXT, quote=True)}</p>'
    backups = restorable_backups(_userctx.user_data_dir())
    if backups:
        options = ''.join(f'<option value="{_html.escape(entry.name)}">{_html.escape(entry.name)} '
                          f'({_html.escape(_date_label(entry.mtime))}, {_html.escape(_size_label(entry.size))})</option>' for entry in backups)
        s += f'''
        <p>Stellt ein Archiv aus <code>backup/</code> im Benutzerverzeichnis wieder her.
        Sicherungen mit „nur DB“ lassen sich nur ohne „vorher löschen“ zurückspielen.</p>
        <form method="POST" action="/backup/restore"
              onsubmit="return confirm('Backup wirklich wiederherstellen? Aktuelle Daten werden ersetzt!')">
            <div class="rowWithObjects">Archiv:&nbsp;<select name="archive">{options}</select></div>
            <div class="rowWithObjects">
                <label><input type="radio" name="mode" value="wipe"> vorhandene Daten vorher löschen</label>
                <label><input type="radio" name="mode" value="overwrite" checked> vorhandene Daten überschreiben</label>
            </div>
            <br>
            <button type="submit" class="coloredButton bg-red">&#x267B;&#xFE0F; Wiederherstellen</button>
        </form>
        '''
    else:
        s += '<p class="muted">Noch keine Backups vorhanden.</p>'
    return s + '''
        <script>
        (function() {
            const p = new URLSearchParams(window.location.search);
            const status = p.get('restore');
            if (!status) return;
            // files: Das Archiv enthielt keine Datenbank. Steht ein Hinweis dabei, bleibt die Meldung stehen
            const types = {ok: 'success', files: 'warn'};
            const text = types[status] ? 'Backup wiederhergestellt: ' + p.get('file') + (miscMsg ? '. ' + miscMsg : '') : 'Wiederherstellung fehlgeschlagen: ' + miscMsg;
            document.addEventListener('DOMContentLoaded', () => appMsg(text, types[status] || 'error', !!(types[status] && miscMsg)));
        })();
        (function() {
            // Entfernen der Reste (Kasten darunter): Die Meldung steht hier, weil der Kasten nach dem Entfernen fehlen kann
            const status = new URLSearchParams(window.location.search).get('leftovers');
            if (!status || !miscMsg) return;
            document.addEventListener('DOMContentLoaded', () => appMsg(miscMsg, status === 'ok' ? 'success' : 'error'));
        })();
        </script>
        '''


def PageDatabaseUnusable(title, text, msg=None):
    """Statt jeder Seite, wenn die Datenbank beschädigt oder neuer als das Programm ist: der Grund und der Weg zurück – die Wiederherstellung und die vorhandenen
    Sicherungen zum Herunterladen. Gelesen wird nur ``backup/``, nie die Datenbank. ``title`` und ``text`` sind feste Sätze, ``msg`` wie bei ``PageMiscellaneous``."""
    s = Header1() + Header2() + Header3() + _message_script(msg)
    # Untereinander: Die Seite erscheint auch statt einer mobilen
    s += f'<div class="grid1Col gridMain"><div class="rectRounded"><h1>{_html.escape(title)}</h1><p>{_html.escape(text)}</p></div>'
    s += '<div class="rectRounded">' + _restore_form() + '</div>'
    if not _auth.remembered_request():
        s += '<div class="rectRounded">' + _backup_table(can_delete=False) + '</div>'             # auch das Löschen ginge über die Datenbank
    return s + '</div>' + Footer()


def PageMiscellaneous(db: Database, check_payments: bool = False, datev_confirm: bool = False,
                      datev_from=None, datev_to=None, datev_check=None, msg=None):
    """Generate the Daten page (backup and restore, DATEV export, WISO imports, check of the payment assignments).

    ``check_payments``: die Prüfliste der Zahlungszuordnungen mit anzeigen. Sie läuft nur auf
    Klick (``?check_payments=1``), nicht bei jedem Laden der Seite – bei einem großen Bestand
    braucht sie einen Moment.

    ``datev_confirm``, ``datev_from``, ``datev_to``, ``datev_check``: Der DATEV-Export hat Hinweise zum Stapel gemeldet
    (``?datev_export=confirm&datev_from=…&datev_to=…&datev_check=…``). Sind beide Daten ISO-Daten im selben Jahr und die
    Prüfsumme 16 Kleinbuchstaben oder Ziffern, trägt das Formular den Zeitraum und verlangt die ausdrückliche Bestätigung
    (Pflicht-Kästchen); sonst bleibt es bei der Vorgabe des laufenden Jahres und ohne Kästchen. Die Seite schreibt dabei nichts.

    ``msg``: die Meldung einer Weiterleitung (``?msg=``, vom Server schon einmal dekodiert; höchstens ``MSG_MAX_LENGTH`` Zeichen).
    Sie steht nur als JSON im Skriptblock ``miscMsg`` (``script_json``), die Skripte der Kästen zeigen sie über ``textContent``
    bzw. ``appMsg`` – nie als HTML."""
    import urllib.parse
    from urllib.parse import parse_qs, urlparse
    from server.pages import script_json as _script_json
    s = Header1('miscellaneous')
    s += Header2()
    s += Header3()
    s += _message_script(msg)

    s += '<div class="grid3Cols gridMain">'
    # Zwei Kästen in einem DIV: DATEV-Export und Zahlungszuordnungen (die Datenbank-Übersicht, die SQL-Konsole und der
    # DB-Export stehen auf der About-Seite, siehe ``pages.PageAbout``); darüber, nur bei Funden, der Kasten der Zahlenspalten
    s += '\t<div class="grid1Col gridMiddle">'
    s += _numbers_box(db)
    s += _foreign_objects_box(db)
    # ── DATEV Export ──────────────────────────────────────────────────────────
    s += '\t\t<div class="rectRounded">'
    import datetime
    cur_year = datetime.date.today().year
    datev_hint = ''
    if db.get_datev_numbers() == (None, None):
        datev_hint = ('<p class="hint warnColor">'
                      + _html.escape('Berater- und Mandantennummer fehlen – in den Stammdaten der eigenen Firma '
                                     'eintragen. Der Stapel trägt bis dahin Platzhalter.', quote=True)
                      + '</p>')
    vat_hint = ''
    if db.get_vat_method() == 'soll':
        vat_hint = f'<p class="hint warnColor">{_html.escape(DATEV_VAT_SOLL_NOTE, quote=True)}</p>'
    rate_hint = ''
    if any(entry.valid and entry.bp and entry.bp not in FIXED_TAX_BPS for entry in db.fetch_tax_rates()):
        rate_hint = f'<p class="hint warnColor">{_html.escape(DATEV_RATE_NOTE, quote=True)}</p>'
    # Nach den Hinweisen zum Stapel trägt das Formular den Zeitraum, für den sie kamen, und verlangt die Bestätigung – nur bei
    # zwei ISO-Daten im selben Jahr und einer Prüfsumme in der erwarteten Form; alles andere (auch ein untergeschobener Wert)
    # bleibt unbeachtet.
    form_from, form_to, confirmation = f'{cur_year}-01-01', f'{cur_year}-12-31', ''
    asked_from, asked_to = parse_iso_date(datev_from), parse_iso_date(datev_to)
    if (datev_confirm and asked_from and asked_to and asked_from[:4] == asked_to[:4]
            and isinstance(datev_check, str) and _DATEV_CHECK.fullmatch(datev_check)):
        form_from, form_to = asked_from, asked_to
        confirmation = _datev_confirmation(asked_from, asked_to, datev_check)
    transfer_note = _html.escape(DATEV_TRANSFER_NOTE, quote=True)
    exported_by = _html.escape(_datev_keys.exported_by(db.get_setting(SETTING_DATEV_EXPORTED_BY)) or '', quote=True)
    s += f'''
        <h2>DATEV Export</h2>
        <p>Exportiert Buchungen als <strong>DATEV Buchungsstapel-CSV</strong> (EXTF 510, Encoding CP1252).<br>
        Das <em>Steuerdatum</em> der exportierten Buchungen wird auf das <strong>heutige Datum</strong> gesetzt.</p>
        <p class="hint">{transfer_note}</p>
        <form method="POST" action="/datev/export">
            <div class="rowWithObjects">
                <label>Von:&nbsp;<input type="date" name="date_from" value="{_html.escape(form_from, quote=True)}" required></label>
                <label>Bis:&nbsp;<input type="date" name="date_to" value="{_html.escape(form_to, quote=True)}" required></label>
            </div>
            <div class="rowWithObjects">
                <label>Exportiert von (Vorlauf):&nbsp;<input type="text" name="exported_by" value="{exported_by}" maxlength="25" placeholder="uBuchhaltung"></label>
            </div>
            {confirmation}
            <br>
            <button type="submit" class="coloredButton bg-blue">&#x1F4E5; DATEV-CSV exportieren</button>
        </form>
        <p class="hint warnColor" id="datevStackHint" hidden></p>
        {datev_hint}
        {vat_hint}
        {rate_hint}
        <script>
        /* Der Stapel wird geholt und gespeichert, damit die Seite die Hinweise zum Stapel zeigen kann, die keine Rückfrage auslösen
           (Kopf X-Datev-Hint). Eine Weiterleitung (Ablehnung, Rückfrage, Anmeldung) wird befolgt. Ohne Skript sendet das Formular wie immer. */
        (function() {{
            const form = document.querySelector('form[action="/datev/export"]');
            const note = document.getElementById('datevStackHint');
            if (!form || !note || !window.fetch) return;
            const failed = {_script_json(DATEV_FETCH_FAILED)};
            const denied = {_script_json(DATEV_FETCH_REFUSED)};
            /* Wert eines Antwortkopfs, den der Server prozentkodiert hat – leer, wenn er sich nicht lesen lässt */
            function plain(value) {{
                try {{ return value ? decodeURIComponent(value) : ''; }} catch (e) {{ return ''; }}
            }}
            form.addEventListener('submit', function(e) {{
                e.preventDefault();
                const button = form.querySelector('button[type="submit"]');
                button.disabled = true;
                note.hidden = true;
                note.textContent = '';
                fetch(form.action, {{method: 'POST', body: new URLSearchParams(new FormData(form))}}).then(function(r) {{
                    if (r.redirected) {{ window.location.href = r.url; return null; }}
                    if (r.status === 403) {{ appMsg(denied, 'error'); return null; }}
                    if (!r.ok) throw new Error('status');
                    const hint = plain(r.headers.get('X-Datev-Hint'));
                    const name = plain(r.headers.get('X-Filename'));
                    return r.blob().then(function(blob) {{
                        const objUrl = URL.createObjectURL(blob);
                        const a = document.createElement('a');
                        a.href = objUrl;
                        a.download = name || 'EXTF_Buchungsstapel.csv';
                        document.body.appendChild(a);
                        a.click();
                        a.remove();
                        setTimeout(function() {{ URL.revokeObjectURL(objUrl); }}, 60000);
                        if (hint) {{
                            note.textContent = hint;
                            note.hidden = false;
                        }}
                    }});
                }}).catch(function(error) {{
                    appMsg(appErrorText(error, failed), 'error');
                }}).then(function() {{
                    button.disabled = false;
                }});
            }});
        }})();
        (function() {{
            const p = new URLSearchParams(window.location.search);
            const status = p.get('datev_export');
            if (status === 'error') {{
                const div = document.createElement('div');
                div.style = 'margin-top:10px; padding:8px 14px; background:#f8d7da; color:#721c24; border-radius:4px; display:inline-block;';
                div.textContent = '❌ DATEV-Export Fehler: ' + miscMsg;
                document.currentScript.parentNode.insertBefore(div, document.currentScript);
            }} else if (status === 'confirm') {{
                const div = document.createElement('div');
                div.style = 'margin-top:10px; padding:8px 14px; background:#fff3cd; color:#856404; border-radius:4px; display:inline-block;';
                div.textContent = '⚠️ DATEV-Export: ' + miscMsg;
                document.currentScript.parentNode.insertBefore(div, document.currentScript);
            }}
        }})();
        </script>
        '''
    s += '\t\t</div>'
    # ── Zahlungszuordnungen prüfen (nur Anzeige) ──────────────────────────────
    s += '\t\t<div class="rectRounded">'
    s += '<h2>Zahlungszuordnungen</h2>'
    s += ('<p>Prüft, ob Zuordnungen, Buchungssätze und offener Rest der Rechnungen '
          'zusammenpassen. Die Prüfung ändert nichts.</p>'
          '<form method="GET" action="/miscellaneous">'
          '<input type="hidden" name="check_payments" value="1">'
          '<button type="submit" class="coloredButton bg-blue">Zahlungszuordnungen prüfen</button>'
          '</form>')
    if check_payments:
        findings = _payment_findings(db)
        if findings is None:
            s += f'<p class="errorColor">{_html.escape(PAYMENT_CHECK_FAILED)}</p>'
        elif not findings:
            s += '<p class="successColor">Keine Unstimmigkeiten gefunden.</p>'
        else:
            shown = findings[:50]
            s += ('<p>Bei diesen Rechnungen passen Zuordnung, Buchungssätze oder offener Rest '
                  'nicht zusammen. Die Liste ändert nichts &ndash; auf der Seite der Rechnung lässt sich die '
                  'Zuordnung prüfen und, wo das sicher geht, nach einem Probelauf neu aufbauen.</p>'
                  '<table><tr><th>Rechnung</th><th>Befund</th></tr>')
            for finding in shown:
                number = _html.escape(finding['invoice_number'] or '–')
                if finding['invoice_id'] is not None:
                    number = f'<a href="/invoice/edit?id={int(finding["invoice_id"])}">{number}</a>'
                s += f'<tr><td>{number}</td><td>{_html.escape(finding["text"])}</td></tr>'
            s += '</table>'
            if len(findings) > len(shown):
                s += f'<p>und {len(findings) - len(shown)} weitere</p>'
    s += '\t\t</div>'
    s += '\t</div>'

    s += '\t<div class="rectRounded">'
    # ── WISO Mein Büro Import ─────────────────────────────────────────────────
    import json as _json, os as _os
    from urllib.parse import parse_qs as _parse_qs, urlparse as _urlparse

    # Letztes Import-Ergebnis einlesen (falls vorhanden)
    _result_path = _os.path.join(_userctx.user_data_dir(), 'wiso_import_result.json')
    _last_result = None
    if _os.path.exists(_result_path):
        try:
            with open(_result_path, encoding='utf-8') as _f:
                _last_result = _json.load(_f)
        except Exception:
            _last_result = None
        if not isinstance(_last_result, dict):                  # von Hand verändert
            _last_result = None

    s += '''
        <h2>WISO Mein Büro Import</h2>
        <p>Importiert Buchungen aus <strong>WISO Mein Büro</strong>.<br>
        1. Bewegungsdaten-Export
        (Datei &rarr; Export &rarr; &bdquo;Buchungsdaten als CSV&ldquo;).<br>
        2. Tabellen-Export (nur ergänzend, direkt aus der Tabellenansicht exportieren)<br>
        Voraussetzung: Jedes Konto in der <strong>Kontenverwaltung</strong>
        muss ein <em>SKR-Gegenkonto</em> hinterlegt haben (z.B. 1810 für 2. Bankkonto, 1600 für Kasse;
        das Verrechnungskonto 1460 gilt als Geldtransit).<br>
        Duplikate (gleiche Referenznummer + Datum + Konto + Betrag) werden übersprungen &ndash;
        auch, wenn die Buchungen schon aus dem Datenbank-Import stammen.</p>
'''
    if _demo.is_active():
        # Wie die Route (``POST /wiso/import`` ist 403): Im Demo-Modus gibt es den Import nicht (keine Dateien eines Besuchers auf dem Server)
        s += f'        <p class="hint">{_html.escape(WISO_TEXT_DEMO_REFUSED)}</p>\n'
    else:
        s += '''        <form method="POST" action="/wiso/import" enctype="multipart/form-data">
            <div class="rowWithObjects">CSV-Datei:&nbsp;<input type="file" name="csvfile" accept=".txt,.csv" required></div>
            <br>
            <button type="submit" class="coloredButton bg-green">&#x1F4C2; WISO Import starten</button>
        </form>
'''
        # Eine Datei über der Grenze lehnt der Server ab, ohne den Body zu lesen – die Antwort käme im Browser nicht an. Darum prüft die
        # Seite die Größe vor dem Absenden; das Formular bleibt ein gewöhnliches Formular (kein Skript sendet es)
        s += '''        <script>
        (function() {
            const MAX_BYTES = __MAX_BYTES__;
            const TOO_BIG = __TOO_BIG__;
            const form = document.querySelector('form[action="/wiso/import"]');
            const picker = form ? form.querySelector('input[name="csvfile"]') : null;
            if (!form || !picker) return;
            form.addEventListener('submit', function(event) {
                const file = picker.files && picker.files[0];
                if (!file || file.size <= MAX_BYTES) return;
                event.preventDefault();
                appMsg(TOO_BIG, 'error');
            });
        })();
        </script>
'''.replace('__MAX_BYTES__', _script_json(MAX_UPLOAD_BODY)).replace('__TOO_BIG__', _script_json(WISO_TEXT_TOO_BIG))
    s += '''        <script>
        (function() {
            const p = new URLSearchParams(window.location.search);
            const status = p.get('wiso_import');
            if (!status) return;
            const file = p.get('file');
            const div = document.createElement('div');
            div.style = 'margin-top:10px; padding:8px 14px; border-radius:4px; display:inline-block;';
            let msg;
            if (status === 'ok') {
                let warn = false;
                msg = '\u2705 Import abgeschlossen: '
                        + p.get('imported') + ' importiert, '
                        + p.get('updated')  + ' aktualisiert, '
                        + p.get('skipped')  + ' \u00fcbersprungen';
                const lk = parseInt(p.get('linked') || '0');
                const rv = parseInt(p.get('resolved') || '0');
                if (lk > 0) msg += ', ' + lk + ' verkn\u00fcpft';
                if (rv > 0) msg += ', ' + rv + ' Debitoren aufgel\u00f6st';
                for (const [name, text, one] of [['not_found', ' nicht zugeordnet'], ['missing', ' Konten fehlen im Kontenrahmen', ' Konto fehlt im Kontenrahmen'],
                                                 ['unclear', ' ohne sicheres Konto'], ['held', ' noch nicht gebucht'], ['possible', ' m\u00f6glicherweise doppelt'],
                                                 ['conflicts', ' in abweichender Form'], ['err_count', ' nicht gelesen']]) {
                    const count = parseInt(p.get(name) || '0');
                    if (count > 0) { msg += ', ' + count + (count === 1 && one || text); warn = true; }
                }
                msg += '. Siehe Details unten.';
                div.style.background = warn ? '#fff3cd' : '#d4edda';
                div.style.color      = warn ? '#856404' : '#155724';
            } else {
                div.style.background = '#f8d7da';
                div.style.color = '#721c24';
                msg = '\u274c Fehler: ' + miscMsg;
            }
            // Dateiname als erste Zeile in derselben Box (append = Textknoten, kein HTML)
            if (file) {
                div.append('\U0001F4C4 Verarbeitete Datei: ' + file);
                div.appendChild(document.createElement('br'));
            }
            div.append(msg);
            document.currentScript.parentNode.insertBefore(div, document.currentScript);
        })();
        </script>
        '''

    # Detail-Tabellen aus letztem Ergebnis rendern (Dateiname steht in der
    # Import-abgeschlossen-Box; hier nicht erneut anzeigen)
    if _last_result:
        if isinstance(_last_result.get('failed'), str) and _last_result['failed']:
            s += f'<p class="errorColor">\u274c {_html.escape(_last_result["failed"])}</p>'
        s += _import_notices(_last_result)
    s += '\t</div>'

    # ── WISO-Datenbank (Firebird) ─────────────────────────────────────────────
    _fdb_path = _os.path.join(_userctx.user_data_dir(), 'wiso_fdb_result.json')
    _fdb = None
    if _os.path.exists(_fdb_path):
        try:
            with open(_fdb_path, encoding='utf-8') as _f:
                _fdb = _json.load(_f)
        except Exception:
            _fdb = None
        if not isinstance(_fdb, dict):                          # von Hand verändert
            _fdb = None

    s += '\t<div class="rectRounded">'
    s += '''
        <h2>WISO Mein Büro &ndash; Import aus der Datenbank</h2>
        <p>Genauer als die Textexporte: die Datenbank nennt mit einer eigenen
        Kennung, <strong>welche Teilbuchungen zusammengehören</strong>, bringt das
        <strong>Anlagenverzeichnis samt AfA-Plan</strong> mit und umfasst alle Jahre.
        Gelesen wird nur &ndash; an der WISO-Datenbank ändert sich nichts.</p>
        <p>Beide Dateien liegen im <strong>DB-Verzeichnis</strong> von WISO Mein Büro: die
        Mandantendatei <code>DB1.FDB</code> und, optional, der Standard-Kontenrahmen
        <code>DB0.FDB</code>. Sie werden hochgeladen, gelesen und danach vom Server wieder
        gelöscht. WISO sollte dabei geschlossen sein.<br>
        Voraussetzung wie beim CSV-Import: jedes Konto in der
        <strong>Kontenverwaltung</strong> braucht ein hinterlegtes
        <em>SKR-Gegenkonto</em>. Ein zweiter Lauf verdoppelt nichts. Buchungen, die schon
        über den CSV-Import kamen, ergänzt der Import, statt sie neu anzulegen;
        wiedererkannt wird ein Satz nur, wenn Beleg-Nr., Datum, Konto, Betrag und Text übereinstimmen (und das Gegenkonto nicht widerspricht); alles andere wird neu angelegt und, wo eine ähnliche Buchung schon da ist, als möglicherweise doppelt gemeldet.</p>
        '''
    if _demo.is_active():
        # Wie die Route: Im Demo-Modus gibt es den Import nicht (keine Dateien auf dem Server eines Besuchers)
        s += f'<p class="hint">{_html.escape(_wiso_upload.DEMO_REFUSED)}</p>'
    else:
        s += '''
        <form method="POST" action="/wiso/fdb-import" id="wisoFdbForm">
            <div class="rowWithObjects">
                <label>Mandantendatei (<code>DB1.FDB</code>):&nbsp;
                <input type="file" id="wisoFdbClient" accept=".fdb" required></label>
            </div>
            <div class="rowWithObjects">
                <label>Standard-Kontenrahmen (<code>DB0.FDB</code>, optional):&nbsp;
                <input type="file" id="wisoFdbStandard" accept=".fdb"></label>
            </div>
            <input type="hidden" name="upload" id="wisoFdbUpload" value="" autocomplete="off">
            <div class="rowWithObjects">
                <label><input type="checkbox" name="with_assets" value="1" checked>
                &nbsp;Anlagenverzeichnis und AfA-Plan mitnehmen</label>
            </div>
            <div class="rowWithObjects">
                <label><input type="checkbox" name="with_invoices" value="1" checked>
                &nbsp;Kunden und Rechnungen mitnehmen (Kundennummern bleiben erhalten)</label>
            </div>
        '''
        # Der Import ist für einen leeren Bestand gedacht: Ist er nicht leer, steht über dem Absenden ein Hinweis mit Pflicht-Kästchen
        s += _wiso_stock_confirmation(db.wiso_import_stock())
        s += '''
            <br>
            <button type="submit" id="wisoFdbButton" class="coloredButton bg-green">&#x1F5C4;&#xFE0F; Aus WISO-Datenbank importieren</button>
            <p id="wisoFdbStatus" role="status" hidden></p>
        </form>
        <script>
        (function() {
            // Erst die Dateien hochladen (roh, je eine Anfrage; die Antwort nennt die Kennung des Zwischenordners), dann
            // das Formular mit dieser Kennung absenden. Der Dateiname des Browsers geht nie an den Server.
            const MAX_BYTES = __MAX_BYTES__;
            const form = document.getElementById('wisoFdbForm');
            const client = document.getElementById('wisoFdbClient');
            const standard = document.getElementById('wisoFdbStandard');
            const hidden = document.getElementById('wisoFdbUpload');
            const button = document.getElementById('wisoFdbButton');
            const status = document.getElementById('wisoFdbStatus');
            const meta = document.querySelector('meta[name="csrf-token"]');
            let busy = false;        // ein Upload läuft
            let sending = false;     // zweiter submit-Durchlauf: Das Formular geht jetzt wirklich ab

            function show(text, isError) {
                status.hidden = false;
                status.className = isError ? 'errorColor' : 'hint';
                status.textContent = text;
            }
            function fail(text) {
                busy = false;
                button.disabled = false;
                show(text, true);
            }
            // Lehnt der Server ab, während der Browser noch sendet, schließt er die Verbindung – seine Antwort kommt hier dann nicht an,
            // nur der Abbruch. Jede Anfrage trägt darum eine gewürfelte Kennung (kein Geheimnis), unter der der Server den Satz
            // seiner Ablehnung merkt; nach einem Abbruch fragt die Seite ihn auf einer eigenen Verbindung ab.
            const LOST = 'Die Verbindung zum Server brach beim Upload ab. Einzelheiten stehen im Server-Log; '
                         + 'hinter einem Proxy kann auch dessen Größengrenze der Grund sein.';
            function newAttempt() {
                let id = '';
                for (let i = 0; i < 32; i++) id += Math.floor(Math.random() * 16).toString(16);
                return id;
            }
            function explain(attempt) {
                const ask = new XMLHttpRequest();
                let told = false;
                function tell(text) {
                    if (told) return;
                    told = true;
                    fail(text || LOST);
                }
                function unknown() { tell(''); }
                ask.open('POST', '/wiso/fdb-upload-result');
                ask.setRequestHeader('Content-Type', 'application/json');
                if (meta && meta.content) ask.setRequestHeader('X-CSRF-Token', meta.content);
                ask.timeout = 5000;
                ask.addEventListener('load', function() {
                    let answer = null;
                    try { answer = JSON.parse(ask.responseText); } catch (e) { answer = null; }
                    tell(ask.status === 200 && answer && typeof answer.reason === 'string' ? answer.reason : '');
                });
                ask.addEventListener('error', unknown);
                ask.addEventListener('abort', unknown);
                ask.addEventListener('timeout', unknown);
                ask.send(JSON.stringify({attempt: attempt}));
            }
            function upload(file, slot, token, onDone) {
                const name = slot === 'client' ? 'DB1.FDB' : 'DB0.FDB';
                const attempt = newAttempt();
                const xhr = new XMLHttpRequest();
                xhr.open('POST', '/wiso/fdb-upload?slot=' + slot + (token ? '&upload=' + encodeURIComponent(token) : '')
                                 + '&attempt=' + attempt);
                xhr.setRequestHeader('Content-Type', 'application/octet-stream');
                if (meta && meta.content) xhr.setRequestHeader('X-CSRF-Token', meta.content);
                xhr.upload.addEventListener('progress', function(event) {
                    if (event.lengthComputable && event.total > 0) {
                        show(name + ' wird hochgeladen … ' + Math.floor(100 * event.loaded / event.total) + ' %', false);
                    }
                });
                function cancelled() { explain(attempt); }
                xhr.addEventListener('error', cancelled);
                xhr.addEventListener('abort', cancelled);
                xhr.addEventListener('load', function() {
                    let answer = null;
                    try { answer = JSON.parse(xhr.responseText); } catch (e) { answer = null; }
                    if (xhr.status === 200 && answer && answer.success === true && typeof answer.upload === 'string') {
                        onDone(answer.upload);
                    } else {
                        fail(answer && typeof answer.error === 'string' && answer.error
                             ? answer.error : 'Der Upload ist fehlgeschlagen (Status ' + xhr.status + ').');
                    }
                });
                xhr.send(file);
            }
            function send(token) {
                hidden.value = token;
                show('Import läuft …', false);
                if (meta && meta.content) {
                    let field = form.querySelector('input[name="csrf"]');
                    if (!field) {
                        field = document.createElement('input');
                        field.type = 'hidden';
                        field.name = 'csrf';
                        form.appendChild(field);
                    }
                    field.value = meta.content;
                }
                if (form.checkValidity && !form.checkValidity()) {
                    // Während des Uploads geändert (z. B. das Pflicht-Kästchen): nichts absenden, neu versuchen lassen
                    fail('Bitte die Angaben im Formular prüfen und erneut absenden.');
                    if (form.reportValidity) form.reportValidity();
                    return;
                }
                sending = true;
                if (form.requestSubmit) form.requestSubmit(); else form.submit();
            }
            form.addEventListener('submit', function(event) {
                if (sending) return;
                event.preventDefault();
                if (busy) return;
                const first = client.files && client.files[0];
                const second = standard.files && standard.files[0];
                if (!first) {
                    show('Bitte die Mandantendatei DB1.FDB wählen.', true);
                    return;
                }
                const limit = Math.floor(MAX_BYTES / 1073741824) + ' GB';
                if (first.size > MAX_BYTES || (second && second.size > MAX_BYTES)) {
                    show((first.size > MAX_BYTES ? 'DB1.FDB' : 'DB0.FDB') + ' ist größer als ' + limit
                         + ' und lässt sich nicht hochladen.', true);
                    return;
                }
                busy = true;
                button.disabled = true;
                upload(first, 'client', '', function(token) {
                    if (second) upload(second, 'standard', token, function() { send(token); });
                    else send(token);
                });
            });
        })();
        </script>
        '''.replace('__MAX_BYTES__', _script_json(_wiso_upload.MAX_WISO_DB_BODY))
    s += '''
        <p class="hint">Der Import ist auf den Stand abgestimmt, den WISO Mein Büro
        derzeit schreibt (Firebird ODS&nbsp;12). Weicht Ihre Version davon ab, meldet
        die Prüfung vor dem Schreiben, welche Tabellen oder Spalten fehlen &ndash; es
        wird dann <strong>nichts</strong> importiert. In dem Fall lässt sich das
        Importmodul unter <code>importers/wiso_fdb/</code> mit KI-Unterstützung an
        Ihre Version anpassen; die Meldung nennt genau die betroffenen Stellen.</p>
        <script>
        (function() {
            const p = new URLSearchParams(window.location.search);
            const status = p.get('wiso_fdb');
            if (!status) return;
            const div = document.createElement('div');
            div.style = 'margin-top:10px; padding:8px 14px; border-radius:4px; display:inline-block;';
            let msg;
            if (status === 'ok') {
                const missing = parseInt(p.get('missing_coa') || '0');
                const hints   = parseInt(p.get('hints') || '0');
                msg = '\\u2705 Import abgeschlossen: ' + p.get('imported')
                    + ' Buchungss\\u00e4tze, ' + p.get('skipped') + ' \\u00fcbersprungen, '
                    + p.get('assets') + ' Anlagen mit ' + p.get('afa') + ' AfA-Zeilen';
                const lk = parseInt(p.get('linked') || '0');
                const cc = parseInt(p.get('created_coa') || '0');
                const rn = parseInt(p.get('invoices') || '0');
                const kd = parseInt(p.get('customers') || '0');
                const zl = parseInt(p.get('payments') || '0');
                const ad = parseInt(p.get('adopted') || '0');
                const pd = parseInt(p.get('possible') || '0');
                const rg = parseInt(p.get('regrouped') || '0');
                const op = parseInt(p.get('orphans') || '0');
                const nr = parseInt(p.get('refused') || '0');
                if (ad > 0) msg += ', ' + ad + ' aus dem CSV-Import wiedererkannt';
                if (pd > 0) msg += ', ' + pd + ' vorhandene Buchungen m\\u00f6glicherweise doppelt \\u2013 siehe Liste unten';
                if (rg > 0) msg += ', ' + rg + ' neu angelegte Buchungen wiedererkannt';
                if (op > 0) msg += ', ' + op + ' Buchungen nicht mehr in WISO vorhanden \\u2013 siehe Liste unten';
                if (rn > 0) msg += ', ' + rn + ' Rechnungen mit '
                    + p.get('items') + ' Positionen';
                if (kd > 0) msg += ', ' + kd + ' Kunden';
                if (zl > 0) msg += ', ' + zl + ' Zahlungen zugeordnet';
                if (lk > 0) msg += ', ' + lk + ' Bankbewegungen verkn\\u00fcpft';
                if (cc > 0) msg += ', ' + cc + ' SKR-Konten angelegt';
                if (missing > 0) msg += ', ' + missing + ' Konten ohne Zuordnung';
                if (nr > 0) msg += ', ' + nr + (nr === 1 ? ' Punkt' : ' Punkte') + ' nicht \\u00fcbernommen \\u2013 siehe unten';
                div.style.background = (missing || hints || op || nr) ? '#fff3cd' : '#d4edda';
                div.style.color      = (missing || hints || op || nr) ? '#856404' : '#155724';
            } else if (status === 'incompatible') {
                div.style.background = '#fff3cd';
                div.style.color = '#856404';
                msg = '\\u26a0\\ufe0f Diese WISO-Datenbank passt nicht zum Importmodul: '
                    + miscMsg
                    + '. Es wurde nichts importiert.';
            } else {
                div.style.background = '#f8d7da';
                div.style.color = '#721c24';
                msg = '\\u274c Fehler: ' + miscMsg;
            }
            div.append(msg);
            document.currentScript.parentNode.insertBefore(div, document.currentScript);
        })();
        </script>
        '''

    if _fdb:
        _blocker = _fdb.get('blocker') or []
        _hints = _fdb.get('hints') or []
        _missing = _fdb.get('missing_coa') or {}
        _created = _fdb.get('created_coa') or {}
        # Was der Import zu melden hat, steht eingeklappt in zwei Gruppen (``_notice_groups``): Zu sehen sind die Datei, die Zeile zu den
        # Bankbewegungen und – weil dann nichts importiert ist – eine unpassende Datenbank
        _items = []
        if _fdb.get('file'):
            s += (f'<p>\U0001F4C4 Zuletzt gelesen: '
                  f'<code>{_html.escape(str(_fdb["file"]))}</code></p>')
        if isinstance(_fdb.get('failed'), str) and _fdb['failed']:
            s += f'<p class="errorColor">\u274c {_html.escape(_fdb["failed"])}</p>'
        s += _fdb_bank_summary(_fdb)
        if _fdb.get('adopted'):
            h = ''
            h += (f'<p>✅ {_html.escape(str(_fdb["adopted"]))} Buchungssätze waren '
                  'schon aus dem CSV-Import da: Sie haben jetzt die WISO-Kennung; '
                  'leere Konten, Steuer und Empfänger wurden ergänzt, sie wurden aber nicht '
                  'doppelt angelegt.</p>')
            _adopted_rows = _fdb_result_rows(_fdb.get('adopted_rows'))
            if _adopted_rows:
                h += ('<details><summary>Welche Buchungen das waren</summary>'
                      + _fdb_rows_table(_adopted_rows))
                if len(_adopted_rows) >= MAX_ADOPTED_ROWS:
                    h += f'<p>Genannt werden die ersten {MAX_ADOPTED_ROWS}.</p>'
                h += '</details>'
            _items.append(('info', h))
        _items += _possible_items(_fdb) + _fdb_list_items(_fdb) + _import_notice_items(_fdb) + _conflict_items(_fdb)
        if _blocker:
            s += ('<h3>\u26a0\ufe0f Diese Datenbank passt nicht zum Importmodul</h3>'
                  '<p>Es wurde <strong>nichts</strong> importiert. Die folgenden '
                  'Tabellen oder Spalten erwartet <code>importers/wiso_fdb/</code>, '
                  'Ihre WISO-Version liefert sie aber nicht. Mit dieser Liste lässt '
                  'sich das Modul per KI anpassen:</p><ul>')
            for _b in _blocker:
                s += f'<li>{_html.escape(str(_b))}</li>'
            s += '</ul>'
        if _hints:
            h = ''
            h += (f'<h3>\u2139\ufe0f Teilweise übersprungen &ndash; {len(_hints)} Hinweise</h3>'
                  '<p>Diese Teile fehlen in Ihrer WISO-Datenbank; der Rest wurde '
                  'importiert.</p><ul>')
            for _h in _hints:
                h += f'<li>{_html.escape(str(_h))}</li>'
            h += '</ul>'
            _items.append(('info', h))
        _invoice_warnings = _fdb.get('invoice_warnings') or []
        if _invoice_warnings:
            _items.append(('warn', f'<h3>⚠️ Auffälligkeiten bei Rechnungen &ndash; {len(_invoice_warnings)}</h3>'
                           '<p>Die Rechnungen sind übernommen; diese Punkte lohnen einen Blick:</p>' + _text_list(_invoice_warnings)))
        _payment_warnings = _fdb_texts(_fdb.get('payment_warnings'))
        if _payment_warnings:
            _items.append(('warn', f'<h3>⚠️ Zahlungen zu Rechnungen &ndash; {len(_payment_warnings)}</h3>'
                           '<p>Vorhandene Zuordnungen ändert der Import nicht. Bei diesen Rechnungen ist etwas zu prüfen:</p>'
                           + _text_list(_payment_warnings)))
        _payments_added = _fdb_texts(_fdb.get('payments_added'))
        if _payments_added:
            _items.append(('info', f'<h3>ℹ️ Zahlungen an schon vorhandenen Rechnungen zugeordnet &ndash; {len(_payments_added)}</h3>'
                           '<p>Auch eine in der App entfernte Zuordnung ist wieder da, wenn die Datenbank die Zahlung führt:</p>'
                           + _text_list(_payments_added)))
        _asset_warnings = _fdb.get('asset_warnings') or []
        if _asset_warnings:
            h = ''
            h += (f'<h3>⚠️ Auffälligkeiten im Anlagenverzeichnis &ndash; {len(_asset_warnings)}</h3>'
                  '<p>Diese Anlagegüter sind in WISO in sich nicht stimmig, stehen in der App anders oder lassen sich nicht mit dem AfA-Plan der '
                  'App abgleichen. Wo ein Wert gerechnet werden musste, wurde der gerechnete übernommen; nachsehen lohnt sich trotzdem:</p><ul>')
            for _w in _asset_warnings:
                h += f'<li>{_html.escape(str(_w))}</li>'
            h += '</ul>'
            _items.append(('warn', h))
        if _missing:
            h = ''
            h += (f'<h3>\u26a0\ufe0f Konten ohne SKR04-Zuordnung &ndash; {len(_missing)}</h3>'
                  '<p>WISO führt diese Konten intern in SKR03, nennt dafür aber keine '
                  'SKR04-Entsprechung. Die Buchungen sind importiert, aber auf dieser '
                  'Seite unkontiert. ')
            if not _fdb.get('standard_chart'):
                h += ('Nennt der Standard-Kontenrahmen (<code>DB0.FDB</code>) sie, trägt ein weiterer Import mit beiden Dateien sie nach. Sonst bitte ')
            else:
                h += 'Bitte '
            h += '<a href="/masterdata/skr">im Kontenrahmen</a> anlegen und den Buchungen zuweisen:</p>'
            h += '<table><tr><th>SKR03</th><th>Bezeichnung in WISO</th><th>Buchungen</th></tr>'
            for _nr, _info in _missing.items():
                if isinstance(_info, dict):
                    _anz, _bez = _info.get('anzahl', ''), _info.get('bezeichnung', '')
                else:
                    _anz, _bez = _info, ''
                h += (f'<tr><td>{_html.escape(str(_nr))}</td>'
                      f'<td>{_html.escape(str(_bez))}</td>'
                      f'<td>{_html.escape(str(_anz))}</td></tr>')
            h += '</table>'
            _items.append(('warn', h))
        if _created:
            h = ''
            h += (f'<h3>\u2705 Neu angelegte SKR-Konten &ndash; {len(_created)}</h3>'
                  '<p>Nummer und Bezeichnung stammen aus WISOs eigener '
                  'Umschlüsselung.</p><table><tr><th>SKR04</th><th>Bezeichnung</th></tr>')
            for _nr, _name in _created.items():
                h += (f'<tr><td>{_html.escape(str(_nr))}</td>'
                      f'<td>{_html.escape(str(_name))}</td></tr>')
            h += '</table>'
            _items.append(('info', h))
        s += _notice_groups(_items)
    s += '\t</div>'

    # ── Datensicherung ────────────────────────────────────────────────────────
    from server.pages import FUNCTION_REMEMBERED_TEXT as _REMEMBERED_TEXT
    # In einer Sitzung mit „Angemeldet bleiben“ sind die Wege der Sicherungen zu (``auth.remembered_request``: ``POST /backup/…`` und der Download): Statt der
    # Formulare, Verweise und Skripte der Kästen „Datensicherung“ und „Wiederherstellung“ steht dort der feste Satz; der Ordner ``backup/`` wird nicht gelesen
    _remembered = _auth.remembered_request()

    # Zwei Spalten breit: Die Liste der Sicherungen (Name, Art, Datum, Größe, Herunterladen, Löschen) bricht in einer einzelnen Spalte
    # jeden Dateinamen mitten im Wort um; mit der Wiederherstellung daneben ist die letzte Zeile des Rasters voll
    s += '\t<div class="rectRounded box2">'
    if _remembered:
        s += f'<h2>&#x1F4BE; Datensicherung</h2><p class="hint">{_html.escape(_REMEMBERED_TEXT, quote=True)}</p>'
    else:
        s += '''
        <h2>&#x1F4BE; Datensicherung</h2>
        <p>Sichert die Daten des angemeldeten Benutzers als Archiv in den Ordner <code>backup/</code> des Datenordners
        (7-Zip, ohne 7-Zip als <code>.zip</code>). Die Datenbank wird dabei als konsistenter Snapshot gesichert.
        Vorhandene Sicherungen stehen unten in der Liste.</p>
        <form method="POST" action="/backup/create">
            <div class="rowWithObjects">
                <label><input type="radio" name="scope" value="db"> nur DB</label>
                <label><input type="radio" name="scope" value="all" checked> alle Daten</label>
                <button type="submit" class="coloredButton bg-blue">&#x1F4BE; Backup erstellen</button>
            </div>
        </form>
        '''
        s += _backup_table(can_delete=not _demo.is_active())
        s += '''
        <script>
        (function() {
            const p = new URLSearchParams(window.location.search);
            const status = p.get('backup');
            if (!status) return;
            // Beschädigte Datenbank oder fehlende Datei: Die Sicherung liegt da, die Meldung sagt, was an ihr fehlt, und bleibt stehen
            const types = {ok: 'success', incomplete: 'warn', refused: 'error'};
            const type = types[status] || 'error', stay = status === 'incomplete' || status === 'refused';
            let text = 'Backup fehlgeschlagen: ' + miscMsg;
            if (types[status]) {
                const kb = Math.round(parseInt(p.get('size') || '0') / 1024);
                text = 'Backup erstellt: ' + p.get('file') + ' (' + kb + ' KB)' + (stay && miscMsg ? '. ' + miscMsg : '');
            }
            document.addEventListener('DOMContentLoaded', () => appMsg(text, type, stay));
        })();
        (function() {
            // Löschen einer Sicherung: Der Vorspann steht fest, vom Server kommt nur der Name bzw. der Grund der Ablehnung
            const status = new URLSearchParams(window.location.search).get('backup_delete');
            if (!status || !miscMsg) return;
            const ok = status === 'ok';
            const text = (ok ? 'Sicherung gelöscht: ' : 'Sicherung nicht gelöscht: ') + miscMsg;
            document.addEventListener('DOMContentLoaded', () => appMsg(text, ok ? 'success' : 'error'));
        })();
        </script>
        '''
    s += '\t</div>'

    # ── Wiederherstellung und Bestand leeren (gestapelt in der letzten Zelle des Rasters) ─────────────────────
    s += '\t<div class="grid1Col gridMiddle">'
    s += '\t<div class="rectRounded">'
    s += _restore_form()
    s += '\t</div>'
    s += _leftovers_box(_userctx.user_data_dir(), db)
    s += _reset_box(db)
    s += '\t</div>'
    s += '</div>'

    s += Footer()
    return s


#: Meldung unter „Zahlungszuordnungen“, wenn sich die Prüfung nicht ausführen lässt (``_payment_findings``)
PAYMENT_CHECK_FAILED = 'Die Prüfung ließ sich nicht ausführen – Einzelheiten stehen im Server-Log.'


def _payment_findings(db):
    """Die Befunde der Prüfung der Zahlungszuordnungen (``Database.find_payment_inconsistencies``) oder ``None``, wenn sie scheitert: Steht in einer
    Zahlenspalte Text, rechnet die Prüfung nicht mehr – die Seite *Daten* bleibt dann erreichbar (der Kasten „Werte, die keine Zahlen sind“ nennt die
    Spalte, der volle Fehler steht im Server-Log), statt mit einem Fehler abzubrechen."""
    try:
        return db.find_payment_inconsistencies()
    except Exception:
        import traceback
        traceback.print_exc()
        return None


#: Der Kasten „Werte, die keine Zahlen sind“ (``_numbers_box``, nur bei Funden) und die feste Seite, wenn eine Anfrage daran scheitert
#: (``PageNonNumeric``, ``NUMBERS_ERROR_JSON`` für die JSON-Routen; ``server/app.py``): Titel, Zeile je Fund (``numbers_line``) und Hinweis stehen nur
#: hier. Genannt werden Namen von Tabellen und Spalten und Zahlen – nie ein Wert aus dem Bestand.
NUMBERS_TITLE = 'Werte, die keine Zahlen sind'
NUMBERS_HINT = ('In diesen Spalten steht Text, wo die App Zahlen erwartet. Auswertungen können dadurch falsch sein. Solche Werte entstehen nicht '
                'über die Masken, sondern etwa über die SQL-Konsole oder eine zurückgespielte Sicherung. Berichtigen lässt sich das über die '
                'SQL-Konsole (Administrator) oder durch Zurückspielen einer früheren Sicherung.')
NUMBERS_ERROR_TITLE = 'Der Bestand enthält Werte, die keine Zahlen sind'
NUMBERS_ERROR_SENTENCE = 'Diese Seite lässt sich deshalb nicht anzeigen.'
NUMBERS_ERROR_JSON = 'Der Bestand enthält Werte, die keine Zahlen sind – Einzelheiten zeigt die Seite Daten.'
NUMBERS_ERROR_LINK = 'Zur Seite Daten'


def numbers_line(table, column, count, blank=0):
    """Die Zeile eines Funds: ``Tabelle <Tabelle>, Spalte <Spalte>: <n> Zeile(n)``, bei leerem Text dazu ``, davon <m> mit leerem Text``
    (``Database.non_numeric_values``: ``count`` zählt auch den leeren Text, ``blank`` ist sein Teil)."""
    line = f'Tabelle {table}, Spalte {column}: {count} {"Zeile" if count == 1 else "Zeilen"}'
    return f'{line}, davon {blank} mit leerem Text' if blank else line


def _numbers_list(findings):
    """Die Funde als Liste, je Fund eine Zeile. Tabellen und Spalten können aus der SQL-Konsole stammen: jeder Name steht maskiert da."""
    items = ''.join(f'<li>{_html.escape(numbers_line(table, column, int(count), int(blank)), quote=True)}</li>'
                    for table, column, count, blank in findings)
    return f'<ul>{items}</ul>'


def _numbers_box(db):
    """Der Kasten „Werte, die keine Zahlen sind“: nur, wenn die Bestandsprüfung (``Database.non_numeric_values``) etwas findet – auch im Demo-Modus
    (sie ändert nichts). Er nennt die Zahlenspalten mit Text und den Hinweis; ein Knopf oder eine Aktion gehört nicht dazu: Berichtigt wird über die
    SQL-Konsole oder die Wiederherstellung."""
    findings = db.non_numeric_values()
    if not findings:
        return ''
    return f'''
    <div class="rectRounded">
        <h2>{_html.escape(NUMBERS_TITLE)}</h2>
        {_numbers_list(findings)}
        <p class="hint">{_html.escape(NUMBERS_HINT)}</p>
    </div>
    '''


#: Der Kasten „Trigger und Sichten, die nicht von der App stammen“ (``_foreign_objects_box``, nur bei Funden): Titel, Zeile je Objekt (``foreign_line``) und Hinweis stehen
#: nur hier. Genannt werden Art und Namen – nie der SQL-Text eines Objekts.
FOREIGN_TITLE = 'Trigger und Sichten, die nicht von der App stammen'
FOREIGN_HINT = ('Diese Objekte wurden außerhalb der Masken angelegt, etwa über die SQL-Konsole oder mit einer zurückgespielten Sicherung. Ein Trigger kann '
                'jede spätere Buchung verändern. Prüfen und entfernen lässt sich das über die SQL-Konsole (Administrator).')


def foreign_line(kind, name, table):
    """Die Zeile eines Objekts (``Database.foreign_schema_objects``): ``Trigger <Name> an Tabelle <Tabelle>`` bzw. ``Sicht <Name>``."""
    return f'Trigger {name} an Tabelle {table}' if kind == 'trigger' else f'Sicht {name}'


def _foreign_objects_box(db):
    """Der Kasten „Trigger und Sichten, die nicht von der App stammen“: nur, wenn ``Database.foreign_schema_objects`` etwas findet – auch im Demo-Modus (die Prüfung
    ändert nichts). Er nennt Art und Namen und den Hinweis; ein Knopf oder eine Aktion gehört nicht dazu: Geprüft und entfernt wird über die SQL-Konsole. Die Namen sind
    frei wählbar und stehen maskiert da."""
    found = db.foreign_schema_objects()
    if not found:
        return ''
    items = ''.join(f'<li>{_html.escape(foreign_line(kind, name, table), quote=True)}</li>' for kind, name, table in found)
    return f'''
    <div class="rectRounded">
        <h2>{_html.escape(FOREIGN_TITLE)}</h2>
        <ul>{items}</ul>
        <p class="hint">{_html.escape(FOREIGN_HINT)}</p>
    </div>
    '''


def PageNonNumeric(findings):
    """Die feste Seite, wenn eine Anfrage scheitert und der Bestand Werte enthält, die keine Zahlen sind (``server/app.py``, nur auf dem Fehlerweg):
    Überschrift, ein Satz, die Funde wie im Kasten der Seite *Daten* (``findings`` aus ``Database.non_numeric_values``), derselbe Hinweis und ein
    Verweis auf diese Seite. Kein Ausnahmetext, kein Pfad, kein Wert aus dem Bestand. Wie die anderen festen Fehlerseiten ohne Gerüst, Stylesheet und
    Datenbankzugriff: Sie braucht nur die Funde und gilt für jede Adresse, auch unter ``/m`` (dort laden die Seiten nur ``mobil.css``)."""
    return ("<!DOCTYPE html>\n<html><head><meta charset='UTF-8'><title>uBuchhaltung</title></head><body>"
            f'<h1>{_html.escape(NUMBERS_ERROR_TITLE)}</h1><p>{_html.escape(NUMBERS_ERROR_SENTENCE)}</p>'
            f'{_numbers_list(findings)}<p>{_html.escape(NUMBERS_HINT)}</p>'
            f'<p><a href="/miscellaneous">{_html.escape(NUMBERS_ERROR_LINK)}</a></p></body></html>')


LEFTOVERS_HINT = ('In einem Ordner „replaced_…“ liegt der Stand vor einer Wiederherstellung, die nicht zu Ende kam – er kann der einzige '
                  'vollständige Stand sein. Erst prüfen oder zurückkopieren, dann entfernen. Dateien „….restore_tmp“ sind Kopien.')
LEFTOVERS_QUESTION = 'Die angehakten Reste wirklich entfernen? Das lässt sich nicht rückgängig machen.'


def _leftovers_box(user_dir, db):
    """Der Kasten „Reste abgebrochener Wiederherstellungen“ (``POST /backup/leftovers/remove``, ``backup.restore_leftovers``): nur, wenn es
    Reste gibt, und nie im Demo-Modus. Je Ordner ``replaced_*`` stehen Name, Datum, Größe und ein Kästchen da, dazu die Zahl der Kopien
    ``*.restore_tmp`` mit einem Kästchen und – als verstecktes Feld ``temp_count`` – dieser Zahl: Weicht sie beim Entfernen von der frisch gebildeten
    Liste ab, wird nichts entfernt. Entfernt wird nur Angehaktes, mit dem Bestätigungswort und einer Rückfrage. Gezeigt werden nur
    Ordnernamen und Zahlen – nie ein Pfad; jeder Wert ist maskiert. Die Meldung der Weiterleitung steht im Skript der Wiederherstellung.

    Einzige Ausnahme: In einer Sitzung mit „Angemeldet bleiben“ (``auth.remembered_request``) zeigt der Kasten, was da liegt (Ordner, Datum, Größe, die Zahl der
    Kopien), aber ohne Kästchen, Formular, Feld und Knopf – statt ihrer steht der feste Satz ``pages.FUNCTION_REMEMBERED_TEXT``; die Route ist zu."""
    from server import backup as _backup
    from server.pages import FUNCTION_REMEMBERED_TEXT, script_json
    if _demo.is_active():
        return ''
    found = _backup.restore_leftovers(user_dir, lambda: _backup.referenced_paths(user_dir, db.stored_file_paths()))
    if not found.folders and not found.temp_files:
        return ''
    remembered = _auth.remembered_request()
    table = ''
    if found.folders:
        rows = ''.join(
            f'<tr><td>{_html.escape(entry.name)}</td><td>{_html.escape(_date_label(entry.mtime))}</td>'
            f'<td class="num">{_html.escape(_size_label(entry.size))}</td>'
            + ('' if remembered else f'<td><input type="checkbox" name="folder" value="{_html.escape(entry.name, quote=True)}"></td>') + '</tr>'
            for entry in found.folders)
        table = (f'<table class="backupTable"><tr><th>Ordner</th><th>Angelegt</th><th class="num">Größe</th>{"" if remembered else "<th></th>"}</tr>'
                 f'{rows}</table>')
    copies = ''
    if found.temp_files:
        count = len(found.temp_files)
        label = f'{count} {"Zwischendatei" if count == 1 else "Zwischendateien"} (<code>….restore_tmp</code>)'
        copies = (f'<p>{label}</p>' if remembered else
                  f'<div class="rowWithObjects"><label><input type="checkbox" name="temp_files" value="1">&nbsp;{label}</label>'
                  f'<input type="hidden" name="temp_count" value="{count}"></div>')
    if remembered:
        return f'''
    <div class="rectRounded">
        <h2>Reste abgebrochener Wiederherstellungen</h2>
        <p class="hint">{_html.escape(LEFTOVERS_HINT)}</p>
        {table}
        {copies}
        <p class="hint">{_html.escape(FUNCTION_REMEMBERED_TEXT, quote=True)}</p>
    </div>
    '''
    question = _html.escape(script_json(LEFTOVERS_QUESTION), quote=True)
    word = _html.escape(LEFTOVERS_CONFIRM_WORD)
    return f'''
    <div class="rectRounded">
        <h2>Reste abgebrochener Wiederherstellungen</h2>
        <p class="hint">{_html.escape(LEFTOVERS_HINT)}</p>
        <form method="POST" action="/backup/leftovers/remove" onsubmit="return confirm({question})">
            {table}
            {copies}
            <div class="rowWithObjects"><label>Zur Bestätigung <strong>{word}</strong> eintippen:&nbsp;
                <input type="text" name="confirm_word" required autocomplete="off" spellcheck="false"></label></div>
            <br>
            <button type="submit" class="coloredButton bg-red">Angehakte entfernen</button>
        </form>
    </div>
    '''


#: Was der Kasten „Bestand leeren“ als gelöscht nennt: Beschriftung und Schlüssel der Vorschau (``db.reset.COUNT_KEYS``)
RESET_GOES = (
    ('Buchungssätze', 'entries'), ('Bank- und Kassenbewegungen', 'bank'), ('Anlagen samt AfA-Plan', 'assets'),
    ('Rechnungen', 'invoices'), ('Angebote', 'quotes'), ('Belege', 'receipts'), ('Kontakte außer der eigenen Firma', 'contacts'),
    ('Arbeitszeiten', 'worktimes'), ('Fahrten', 'trips'),
)
RESET_INTRO = ('Für die Anfangszeit, wenn man mit Importen und Sicherungen probiert: leert den Bestand des angemeldeten Benutzers, um '
               'ihn neu aufzubauen – etwa aus der WISO-Datenbank. Vorher entsteht automatisch eine Datensicherung (alle Daten); '
               'scheitert sie, wird nichts gelöscht.')
RESET_FILES = ('Dazu alle Dateien im Datenordner: Belege samt Kontoauszügen, Rechnungs- und Angebotsdokumente samt Fassungen, die '
               'Zwischenablage der Importe, das SQL-Protokoll und die Importergebnisse. Die Zähler der Nummernkreise gehen auf 0 – auch die '
               'Nummer einer schon versendeten Rechnung wird danach wieder vergeben.')
RESET_KEEPS = ('Bleiben: eigene Firma mit Logo und DATEV-Nummern, Zahlungskonten, Kontenrahmen, Steuersätze, Artikel, Kategorien, '
               'Anlagenkategorien, Einstellungen, das Format der Nummernkreise, Benutzer und die Sicherungen.')
RESET_NEXT = ('Danach neu aufbauen: oben aus der WISO-Datenbank importieren – ohne Rückfrage, der Bestand ist leer. Kontoauszüge oder '
              'CSV-Exporte (Seite „Buchungen“) nur für Zeiträume einlesen, die die WISO-Datenbank nicht enthält. Zuletzt die AfA des '
              'laufenden Jahres buchen.')
RESET_QUESTION = 'Bestand wirklich leeren? Vorher entsteht eine Datensicherung, danach ist alles außer der Einrichtung gelöscht.'


def _reset_box(db):
    """Der Kasten „Bestand leeren“ (``POST /data/reset``, ``server/stock_reset.py``): nur für Administratoren
    (``auth.admin_tools_allowed``) und nie im Demo-Modus – sonst nichts, auch kein Hinweis und kein Skript. Nennt, was geht (Zahlen
    aus ``Database.reset_stock_preview``, maskiert) und was bleibt; Bestätigungswort Pflicht, Rückfrage vor dem Absenden. Die Meldung
    der Weiterleitung (``?reset=ok|error``) kommt nur über ``miscMsg`` und ``appMsg``.

    Einzige Ausnahme: Ein Administrator in einer Sitzung mit „Angemeldet bleiben“ (``auth.admin_tools_remembered``) sieht statt des Formulars den Titel
    und den festen Satz ``pages.FUNCTION_REMEMBERED_TEXT`` als Hinweis – ohne Formular, Feld, Knopf und Skript."""
    import auth
    from server.pages import FUNCTION_REMEMBERED_TEXT, script_json
    if _demo.is_active():
        return ''
    if not auth.admin_tools_allowed():
        if not auth.admin_tools_remembered():
            return ''
        return ('\n    <div class="rectRounded">\n        <h2>&#x1F9F9; Bestand leeren</h2>\n'
                f'        <p class="hint">{_html.escape(FUNCTION_REMEMBERED_TEXT, quote=True)}</p>\n    </div>\n    ')
    counts = db.reset_stock_preview()
    goes = ', '.join(f'{_html.escape(label)} ({_html.escape(str(int(counts[key])))})' for label, key in RESET_GOES)
    question = _html.escape(script_json(RESET_QUESTION), quote=True)
    word = _html.escape(_stock_reset.CONFIRM_WORD)
    return f'''
    <div class="rectRounded">
        <h2>&#x1F9F9; Bestand leeren</h2>
        <p>{_html.escape(RESET_INTRO)}</p>
        <p>Gelöscht werden: {goes}. {_html.escape(RESET_FILES)}</p>
        <p class="hint">{_html.escape(RESET_KEEPS)}</p>
        <form method="POST" action="/data/reset" onsubmit="return confirm({question})">
            <div class="rowWithObjects"><label>Zur Bestätigung <strong>{word}</strong> eintippen:&nbsp;
                <input type="text" name="confirm_word" required autocomplete="off" spellcheck="false"></label></div>
            <br>
            <button type="submit" class="coloredButton bg-red">&#x1F9F9; Bestand leeren</button>
        </form>
        <p class="hint">{_html.escape(RESET_NEXT)}</p>
        <script>
        (function() {{
            // Die Meldung kommt vom Server nur als JSON im Skriptblock oben; der Vorspann steht fest im Skript
            const status = new URLSearchParams(window.location.search).get('reset');
            if (!status || !miscMsg) return;
            const ok = status === 'ok';
            const text = (ok ? 'Bestand geleert: ' : 'Bestand nicht geleert: ') + miscMsg;
            document.addEventListener('DOMContentLoaded', () => appMsg(text, ok ? 'success' : 'error'));
        }})();
        </script>
    </div>
    '''
