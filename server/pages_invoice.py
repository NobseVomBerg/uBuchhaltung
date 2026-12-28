# -*- coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Invoice pages: list and create/edit – extracted from pages.py"""
import datetime
import json
import html as _html
import re
import traceback
from collections import namedtuple
from typing import NamedTuple, Optional
from urllib.parse import quote
from db import Database
from db.contacts import document_tax_id, website_of
from db.invoices import PAYMENT_MEANS, PAYMENT_MEANS_DEFAULT, SERVICE_PERIOD_MESSAGE, InvoiceCol, is_credit_note_row, is_storno_row, payment_means_code
from db.invoice_lock import (CLOSED, EDITABLE, LOCKED_STATUSES, NUMBER_KEPT_MESSAGE, OTHER_BUYER_MESSAGE, STATUS_LABELS,
                             STORNO_LABEL, STORNO_LOCKED_MESSAGE, allowed_targets, as_document_version,
                             buyer_snapshot, canonical_status, other_buyer, outdated_bank, outdated_buyer, outdated_seller, status_group)
from db.invoice_payments import MIXED_REVENUE_MESSAGE, PAYABLE_STATUSES, SKONTO_NO_TERMS, has_mixed_rates, uses_small_business_rule
from db.invoice_versions import DELIVERY_DATE_MESSAGE, PROTOCOL_LABELS, is_iso_date, local_date, local_datetime
from db.payment_matching import reason_text
from db.payment_terms import (DEFAULT_PAYMENT_DAYS, default_bank_account, payment_days, payment_text, payment_text_templates,
                              standard_payment_text)
from db.tax_rates import entry_snapshot, legacy_expressible
from money import fmt_eur, format_plain, from_minor, round_minor, to_minor
import tax_groups
from tax_groups import EXEMPT, bp_pct, group_label, rate_pct
from export.einvoice_model import (IBAN_GAP, SCOPE_EN16931, SCOPE_XRECHNUNG, build_einvoice, einvoice_gaps, gap_texts,
                                   skonto_until, unit_display)
from export.invoice_files import is_quote, stored_invoice_path, version_files, wants_xrechnung
from .pages import (
    Header1, Header2, Header3, Footer, logo_url, script_json,
)
from . import masks
from .period import period_filter_widget


def _json_for_script(obj) -> str:
    """json.dumps, aber sicher zum Einbetten in <script>: neutralisiert
    </script> sowie HTML-Sonderzeichen (json.dumps escaped '<' '>' '&' nicht)."""
    return (json.dumps(obj)
            .replace('<', '\\u003c')
            .replace('>', '\\u003e')
            .replace('&', '\\u0026'))

# Invoice status constants
INVOICE_STATUS_COLORS: dict = {
    'draft':           '#888',
    'finalized':       '#0066cc',
    'sent':            '#ff9900',
    'partial_payment': '#e69500',
    'overdue':         '#b71c1c',
    'paid':            '#00aa00',
    'cancelled':       '#cc0000',
}
INVOICE_STATUS_LABELS: dict = STATUS_LABELS     # eine Quelle: db/invoice_lock.py
STORNO_COLOR = INVOICE_STATUS_COLORS['cancelled']   # eine Stornorechnung trägt statt des Status ihre Kennzeichnung


# Löschen eines Entwurfs: Rückfrage, und – war die Rechnung schon einmal versendet – der Hinweis, was bleibt
DELETE_DRAFT_QUESTION = 'Entwurf wirklich löschen?'
DELETE_SENT_BEFORE_NOTE = ('Diese Rechnung war bereits versendet. Die versendete Fassung bleibt im Ordner '
                           '„Fassungen“ erhalten, die Nummer wird nicht neu vergeben.')

# Versendete Rechnung: was änderbar ist und was eine Änderung bewirkt (Berichtigen, db/invoice_versions.py)
SENT_HINT = ('Diese Rechnung ist versendet. Änderbar sind Zahlungshinweis, Anschrift, Bestellnummer, Leitweg-ID '
             'und Leistungsdatum. Jede Änderung wird protokolliert; die bisherige Fassung bleibt als Datei '
             'erhalten, und es entsteht eine neue Fassung, die dem Kunden erneut zugehen muss.')
CORRECT_QUESTION = ('Rechnung berichtigen? Die bisherige Fassung bleibt als Datei erhalten, die Änderung wird '
                    'protokolliert, und die neue Fassung muss dem Kunden erneut zugehen.')

# Neue Rechnung oder neues Angebot ohne Quelle, dessen Häkchen „Umsatzsteuer ausweisen“ aus der Vorbelegung abgehakt startet
# (Database.last_document_shows_tax): Ein Beleg ohne Steuer entsteht nicht unbemerkt. Feste Zeichenfolge – kein Wert aus der
# Datenbank –, mit der vorhandenen Klasse für Warnhinweise
TAX_PREFILL_NOTE = ('<p class="warnColor" id="tax_prefill_note">Vorbelegt wie die letzte Rechnung: ohne Umsatzsteuer '
                    '(Kleinunternehmer, §&nbsp;19 UStG).</p>')


# ── Steuersatz je Position (seit 2.7.0) und Steuersätze der Stammdaten (seit 2.8.0) ──────────────────────────
# Das Häkchen „Steuersatz je Position“, die Spalte „USt“ der Positionstabelle und das Auswahlfeld „Mehrwertsteuer“ im Kopf – für Rechnung UND Angebot (``pages_quote``
# nimmt dieselben Bausteine). Wählbar sind die Einträge der Stammdaten (``entry_choices``: aktiv und gültig, in ihrer Reihenfolge): Die Auswahlfelder, die der Server schreibt
# (Kopf und Zeilen), und die der neuen Zeilen, die der Browser anlegt (die Liste als JSON im Skriptblock, ``MIXED_TAX_JS``), lesen beide diese eine Liste. Kein Satz, keine
# ID und keine Bezeichnung steht im Quelltext der Maske. Ohne Liste (``choices=None``) gelten die Sätze von ``tax_groups.MIXED_TAX_RATES`` – die Liste vor 2.8.0.
#
# **Was die Maske schickt:** Eine Option trägt nur einen Satz (``Choice.entry_id`` ist ``None``), wenn der bisherige Payload den Eintrag ohne Verlust trägt
# (``db.tax_rates.legacy_expressible``: die Vorbelegung 19 und 7 Prozent ohne Erlöskonto): Dann geht, was die Maske immer schickte – kein ``taxRateId``. Jeder andere Eintrag
# (steuerfrei, mit Erlöskonto, mit Nachkommastellen im Satz) schickt seine ID: im Kopf (ohne Häkchen) als letzter Schlüssel des Kopfs, mit dem Häkchen als letzter Schlüssel
# der Position. Eine Option mit Eintrag trägt ihre Angaben als ``data-``Attribute, eine ohne hat nur ihren Wert – den Satz.

MIXED_RATE_UNSET = '– wählen –'        # die Auswahl einer Zeile, deren gespeicherter Satz sich nicht lesen lässt: nichts wird still umgedeutet
GONE_VALUE = 'e0'                      # die Option „gespeichert …“: eine Position mit Momentaufnahme, deren Eintrag es nicht mehr gibt – sie schickt ``taxRateId: 0``
GONE_TEXT = 'gespeichert, in den Stammdaten nicht mehr vorhanden'

# Die Spalten einer gespeicherten Position (``Database.get_invoice_items``, ``SELECT *``): Art, Satz, Satz in Hundertstel Prozent, Grund der Befreiung, Erlöskonto
ITEM_TAX_CATEGORY, ITEM_TAX_RATE, ITEM_TAX_RATE_BP, ITEM_TAX_EXEMPT_REASON, ITEM_REVENUE_COA = 9, 10, 11, 12, 13


def rate_key(value):
    """Ein Steuersatz als Wert eines Auswahlfelds: die Prozentzahl als Text ('19', '7', '5.5'), oder ``None``, wenn er sich nicht lesen lässt. Gespeichert ist
    er teils als Bruch (0,19), teils als Prozentzahl (19), auch als Text: ``tax_groups.rate_pct`` bringt alles auf dieselbe Form; ``'f'`` schreibt nie ``1E+1``."""
    try:
        percent = rate_pct(value)
    except (ArithmeticError, ValueError, TypeError):
        return None
    return format(percent, 'f') if percent is not None and percent.is_finite() else None


def rate_label(key):
    """Die Beschriftung eines Satzes in Auswahl und Summenzeile, mit Dezimalkomma: '19 %', '5,5 %'."""
    return key.replace('.', ',') + ' %'


def one_line(text):
    """Ein Text für ein einzeiliges Feld: Jeder Zeilenumbruch wird ein Leerzeichen – der Browser ließe ihn weg, und die Zeilen klebten zusammen."""
    text = str(text)
    if '\n' not in text and '\r' not in text:
        return text
    return ' '.join(line.strip() for line in text.splitlines() if line.strip())


def description_attrs(text):
    """Die Attribute des Felds „Bezeichnung“ einer gespeicherten Position, maskiert: der Text in einer Zeile und, wenn er mehrere hat, der gespeicherte in ``data-text`` – ihn
    schickt das Speichern zurück, solange niemand das Feld ändert (``rowText``)."""
    stored = str(text or '')
    shown = one_line(stored)
    raw = '' if shown == stored else ' data-text="' + _html.escape(stored).replace('\r', '&#13;').replace('\n', '&#10;') + '"'
    return f'value="{_html.escape(shown)}"{raw}'


def article_json(article):
    """Ein Artikel (eine Zeile von ``Database.fetch_articles`` bzw. ``get_article_by_id``) als Eintrag von ``articlesData`` – für die Masken von Rechnung und Angebot und für die Antwort von
    ``POST /articles/quick-add``: EINE Form für beide. ``mixRate``: der Auswahlwert für „Steuersatz je Position“ (``rate_key``; ``None``, wenn der Satz sich nicht lesen lässt)."""
    return {
        'id': article[0],
        'name': article[1] or '',
        'unit': unit_display(article[2]),
        'price': float(article[3]) if article[3] is not None else 0,  # Decimal -> JSON-fähig
        'taxRate': article[4] if article[4] is not None else 19,  # 0% nicht zu 19% verfälschen
        'mixRate': rate_key(article[4]),
        'description': one_line(article[5] or '')     # sie kommt in das einzeilige Feld „Bezeichnung“
    }


def mixed_rate_choices():
    """Die wählbaren Sätze als ``(Wert, Beschriftung)`` in der Reihenfolge von ``tax_groups.MIXED_TAX_RATES`` – bei jedem Aufruf frisch aus dem Modul gelesen."""
    keys = (rate_key(rate) for rate in tax_groups.MIXED_TAX_RATES)
    return [(key, rate_label(key)) for key in keys if key is not None]


class Choice(NamedTuple):
    """Eine wählbare Option der Maske. ``value``: ihr Wert – der Satz selbst (``'19'``, ``'5.5'``), wenn sie nur einen Satz trägt, sonst ``'e<ID>'``; ``label``: die
    Beschriftung; ``rate``: der Satz als Prozentzahl (``rate_key``). ``entry_id``: die ID, die das Speichern als ``taxRateId`` mitschickt – ``None`` bei einer Option, die nur
    einen Satz trägt (die Vorbelegung und jeder Satz ohne Eintrag: der Payload von früher); ``0`` bei „gespeichert …“ (der Server lehnt sie immer ab). ``exempt`` und
    ``reason``: steuerfrei und der Grund der Befreiung, der auf der Rechnung steht. ``entry``: der Eintrag der Stammdaten, zu dem die Option gehört (damit sich eine gespeicherte
    Position ihm zuordnen lässt), sonst ``None``."""
    value: str
    label: str
    rate: str
    entry_id: Optional[int] = None
    exempt: bool = False
    reason: str = ''
    entry: Optional[object] = None


def legacy_choices():
    """Die Sätze von ``tax_groups.MIXED_TAX_RATES`` als Optionen ohne Eintrag der Stammdaten – die Liste vor 2.8.0 und die Vorgabe der Funktionen dieses Abschnitts."""
    return [Choice(value, label, value) for value, label in mixed_rate_choices()]


def entry_choices(db):
    """Die wählbaren Steuersätze aus den Stammdaten (``db.fetch_tax_rates(active_only=True)``: aktiv und gültig, in der Reihenfolge der Stammdaten) als Optionen. Ein Eintrag, den
    der bisherige Payload trägt (``legacy_expressible``), bekommt als Wert seinen Satz und schickt keine ID; jeder andere den Wert ``e<ID>`` und seine ID."""
    choices = []
    for entry in db.fetch_tax_rates(active_only=True):
        rate = rate_key(bp_pct(entry.bp))
        if legacy_expressible(entry):
            choices.append(Choice(rate, entry.label, rate, entry=entry))
        else:
            exempt = entry.kind == EXEMPT
            choices.append(Choice(f'e{entry.id}', entry.label, rate, entry.id, exempt, (entry.reason or '') if exempt else '', entry))
    return choices


def choice_json(choice):
    """Die Option für das Skript (``MIX_RATES``): Wert und Beschriftung – bei einer Option mit Eintrag dazu Satz und ID, bei einer steuerfreien auch der Grund."""
    data = {'value': choice.value, 'label': choice.label}
    if choice.entry_id is not None:
        data.update(rate=choice.rate, id=choice.entry_id)
        if choice.exempt:
            data.update(exempt=True, reason=choice.reason)
    return data


def item_snapshot(item):
    """Die Momentaufnahme einer gespeicherten Position – ``(Art, Satz in Hundertstel Prozent, Grund, Erlöskonto)`` – oder ``None``, wenn sie keine trägt (``TaxRateBp`` leer: der
    Bestand und jede Position, die ihr Satz allein beschreibt; ein Wert, der keine ganze Zahl ist, gilt als keine)."""
    if len(item) <= ITEM_REVENUE_COA or type(item[ITEM_TAX_RATE_BP]) is not int:
        return None
    return item[ITEM_TAX_CATEGORY], item[ITEM_TAX_RATE_BP], item[ITEM_TAX_EXEMPT_REASON], item[ITEM_REVENUE_COA]


def _entry_snapshot(entry):
    """Die Momentaufnahme, die ein Speichern mit diesem Eintrag an eine Position schriebe, in der Form von ``item_snapshot``."""
    stored = entry_snapshot(entry)
    return stored['tax_category'], stored['tax_rate_bp'], stored['tax_exempt_reason'], stored['revenue_coa_id']


def _choice_state(choice):
    """Was eine Position speichert, die diese Option gewählt hat: ``(Satz, Momentaufnahme)`` – ohne Momentaufnahme bei einer Option, die nur einen Satz trägt."""
    return (choice.rate, None) if choice.entry_id is None else (choice.rate, _entry_snapshot(choice.entry))


def _attributes(choice):
    """Die Angaben einer Option mit Eintrag als Attribute (maskiert), das Skript liest sie von der gewählten Option; leer bei einer Option, die nur einen Satz trägt."""
    if choice.entry_id is None:
        return ''
    html = f' data-rate="{_html.escape(choice.rate, quote=True)}" data-entry="{int(choice.entry_id)}"'
    if choice.exempt:
        html += f' data-exempt="1" data-reason="{_html.escape(choice.reason, quote=True)}"'
    return html


def entry_options(choices, rate, snapshot=None):
    """Die Optionen eines Auswahlfelds als ``(Wert, Beschriftung, Attribute)`` und der gewählte Wert – zu dem, was eine Position speichert: ``rate`` (ihr Satz, in jeder Schreibweise)
    und ``snapshot`` (ihre Momentaufnahme, ``item_snapshot``; ``None`` ohne). **Nichts wird still umgedeutet:**

    * Mit Momentaufnahme gilt der Eintrag der Liste, der dieselbe Momentaufnahme schriebe (Satz, Art, Grund, Erlöskonto – ``db.tax_rates.entry_snapshot``); gibt es ihn nicht mehr,
      kommt die Option „gespeichert …“ dazu und ist gewählt (Wert ``e0``): Sie schickt ``taxRateId: 0``, der Server lehnt ab, bis der Nutzer neu wählt.
    * Ohne Momentaufnahme gilt die Option, die nur den Satz trägt; kennt die Liste ihn nicht (ein Bestandsbeleg mit 16 %), kommt er als eigene, gewählte Option dazu (der Payload
      von früher, ohne ID); ein Satz, der sich nicht lesen lässt, steht als leere Auswahl da."""
    options = [(choice.value, choice.label, _attributes(choice)) for choice in choices]
    if snapshot is not None:
        for choice in choices:
            if choice.entry is not None and _entry_snapshot(choice.entry) == snapshot:
                return options, choice.value
        category, bp, reason, _coa = snapshot
        exempt = category == 'E'
        gone = Choice(GONE_VALUE, f'{group_label(bp_pct(bp), exempt)} – {GONE_TEXT}', rate_key(bp_pct(bp)) or '', 0, exempt, (reason or '') if exempt else '')
        return options + [(gone.value, gone.label, _attributes(gone))], gone.value
    key = rate_key(rate)
    if key is None:
        return [('', MIXED_RATE_UNSET, '')] + options, ''
    for choice in choices:
        if choice.entry_id is None and choice.rate == key:
            return options, choice.value
    return options + [(key, rate_label(key), '')], key


def default_choice(choices, head):
    """Die Option, die eine neue Zeile (und ein neuer Beleg im Kopf) bekommt: die, die nur den Satz des Belegs (``head``, in jeder Schreibweise) trägt, wenn die Liste sie kennt, sonst die
    erste der Liste (``None`` bei einer leeren Liste)."""
    key = rate_key(head)
    for choice in choices:
        if choice.entry_id is None and choice.rate == key:
            return choice
    return choices[0] if choices else None


def mixed_default_key(head, choices=None):
    """Der Wert, den eine neue Zeile bekommt: die Option für den Satz des Belegs (``head``, in jeder Schreibweise), wenn die Liste ihn kennt, sonst die erste der Liste
    (``choices``: Vorgabe die Sätze von ``tax_groups.MIXED_TAX_RATES``)."""
    found = default_choice(legacy_choices() if choices is None else choices, head)
    return found.value if found is not None else ''


def mixed_select_html(selected, disabled='', choices=None, snapshot=None, opening='<select class="item-tax"'):
    """Das Auswahlfeld „USt“ einer Zeile: die wählbaren Steuersätze (``choices``: die Einträge der Stammdaten, ``entry_choices(db)``; Vorgabe die Sätze von
    ``tax_groups.MIXED_TAX_RATES`` ohne Eintrag), davon gewählt, was die Position speichert – ``selected`` (ihr Satz, in jeder Schreibweise) und ``snapshot`` (ihre Momentaufnahme,
    ``item_snapshot``; ``None`` ohne). Steht der Satz nicht in der Liste, kommt er als eigene, gewählte Option dazu – nichts wird still umgedeutet, der Server lehnt beim Speichern
    ab und sagt es; ein Satz, der sich nicht lesen lässt, steht als leere Auswahl da; zu einer Momentaufnahme, deren Eintrag es nicht mehr gibt, kommt „gespeichert …“
    (``entry_options``). ``disabled``: ``' disabled'`` (gesperrte Rechnung) oder leer; ``opening``: der Anfang des ``<select>``-Tags (das Feld im Kopf nimmt einen anderen)."""
    rendered, key = entry_options(legacy_choices() if choices is None else choices, selected, snapshot)
    chosen = next((i for i, (value, _label, _extra) in enumerate(rendered) if value == key), -1)       # nur die erste mit diesem Wert ist gewählt
    options = ''.join(f'<option value="{_html.escape(value, quote=True)}"{attributes}{" selected" if i == chosen else ""}>'
                      f'{_html.escape(label)}</option>' for i, (value, label, attributes) in enumerate(rendered))
    return f'{opening}{disabled}>{options}</select>'


MIXED_HEAD_CELL = '<th class="mixedTaxCol">USt</th>'
HEAD_SELECT_OPENING = '<select id="tax_choice" class="taxChoice" onchange="mixHeadChange()"'


def mixed_cell_html(selected, disabled='', choices=None, snapshot=None):
    """Die Zelle „USt“ einer Zeile der Positionstabelle (sichtbar nur mit dem Häkchen: ``buch.css``, Klasse ``mixedTaxOn`` an der Tabelle)."""
    return f'<td class="mixedTaxCol">{mixed_select_html(selected, disabled, choices, snapshot)}</td>'


class HeadSelect(NamedTuple):
    """Das Auswahlfeld „Mehrwertsteuer“ im Kopf: ``html`` das Feld, ``rate`` der Satz (Prozent) für das versteckte Feld ``#tax_rate``, ``row_state`` was eine neue Zeile speichert
    (``(Satz, Momentaufnahme)``, wie ``mixed_select_html`` es nimmt)."""
    html: str
    rate: float
    row_state: tuple


def head_select(choices, items, tax_pct, loaded, show_tax, disabled=''):
    """Das Auswahlfeld „Mehrwertsteuer“ im Kopf (``#tax_choice``) von Rechnung und Angebot: Es ersetzt das Zahlenfeld, das versteckte Feld ``#tax_rate`` behält seine ID und trägt den Satz.

    Ein geladener Beleg (``loaded``: Bearbeiten, Kopie, Angebot → Rechnung, Ersatzrechnung) mit Steuerausweis zeigt, was er speichert: Satz ``tax_pct`` (der Satz im Kopf) und die
    Momentaufnahme der ersten Position mit diesem Satz – bei einem Beleg mit einem Satz also die der ersten Position, bei einem mit Satz je Position (der Kopf ist dort der höchste Satz)
    die der ersten Position zu diesem. Ein neuer Beleg und einer ohne Steuerausweis (dort bleibt der Satz im Feld die Vorbelegung) starten mit der Vorgabe (``default_choice``).
    ``items``: die gespeicherten Positionen."""
    if loaded and show_tax:
        probe = next((item for item in items if rate_key(item[ITEM_TAX_RATE]) == rate_key(tax_pct)), None)
        rate, snapshot = (probe[ITEM_TAX_RATE], item_snapshot(probe)) if probe is not None else (tax_pct, None)
        head_rate = tax_pct
    else:
        start = default_choice(choices, tax_pct)
        rate, snapshot = _choice_state(start) if start is not None else (tax_pct, None)
        head_rate = float(start.rate) if start is not None else tax_pct
    _rendered, value = entry_options(choices, rate, snapshot)
    chosen = next((choice for choice in choices if choice.value == value), None)       # „gespeichert …“, ein fremder Satz und die leere Auswahl sind keine Vorgabe für eine neue Zeile
    row = _choice_state(chosen if chosen is not None else default_choice(choices, tax_pct)) if choices else (tax_pct, None)
    return HeadSelect(mixed_select_html(rate, disabled, choices, snapshot, HEAD_SELECT_OPENING), head_rate, row)


def mixed_checkbox_html(checked, disabled):
    """Das Häkchen „Steuersatz je Position“ unter „Umsatzsteuer ausweisen“ – in derselben Zelle, die Zeile ist ``no-pdf``. ``disabled``: ``' disabled'`` oder leer."""
    return ('<br><label><input type="checkbox" id="mixed_tax"' + (' checked' if checked else '') + disabled
            + ' onchange="mixToggle()"> Steuersatz je Position</label>')


# Der Link zu den Stammdaten (hinter dem Häkchen „Steuersatz je Position“, in derselben Zeile) und der Hinweis zum Grund einer Steuerbefreiung (das Skript füllt ihn: ``mixNote``)
# – beide in der Zelle der Häkchen, die Zeile ist ``no-pdf``. Der Link öffnet in einem neuen Tab: Ein Beleg, der noch nicht gespeichert ist, ginge bei einem Wechsel der Seite
# verloren. Feste Zeichenfolgen, kein Wert aus der Datenbank.
TAX_LINK_HTML = '<small class="hint"><a href="/masterdata/taxrates" target="_blank" rel="noopener">Steuersätze verwalten</a></small>'
TAX_NOTE_HTML = '<p class="hint" id="tax_note" hidden></p>'


# Die Bausteine im Browser: Auswahl je Zeile, Häkchen, Summenzeilen je Satz. Nur var und function, Werte nur über .value, .textContent und createElement (nie als
# HTML-Text). Der Block steht VOR dem Skript der Seite; Zeilen, Summen und Beträge (``ROWS_JS``) stehen im selben Block. ``__MIX_RATES__`` ist die
# Liste der wählbaren Steuersätze als JSON (``script_json``).
#
# Zwei Teile in EINEM Block (``mixed_tax_script``): ``MIXED_ENTRY_JS`` liest die Angaben der Einträge der Stammdaten von den Optionen (Satz, ID, steuerfrei, Grund) und
# trägt, was nur mit ihnen zu tun hat – das Feld „Mehrwertsteuer“ im Kopf, den Hinweis zum Befreiungsgrund, die ID für den Payload; ``MIXED_TAX_JS`` ist der Steuersatz je
# Position (2.7.0) und nimmt seine Sätze von den Optionen, nicht mehr von ihrem Wert.
MIXED_ENTRY_JS = r'''
        // Steuersätze aus den Stammdaten (seit 2.8.0). Eine Option der Auswahl trägt, was ihr Eintrag mitbringt, in Attributen: data-rate (der Satz als Prozentzahl), data-entry
        // (die ID des Eintrags; 0: der gespeicherte Stand, dessen Eintrag es nicht mehr gibt – der Server lehnt ihn immer ab), data-exempt und data-reason (steuerfrei und sein
        // Grund). Eine Option ohne diese Attribute trägt nur einen Satz: ihr Wert (so schickt die Maske den Payload von früher, ohne ID).

        // Der Satz einer Option als Text (Prozentzahl).
        function mixOptionRate(option) {
            var rate = option.getAttribute('data-rate');
            return rate === null ? option.value : rate;
        }

        // Die ID des Eintrags einer Option (0: gespeicherter Stand) oder null: Die Option trägt nur einen Satz.
        function mixOptionEntry(option) {
            var entry = option.getAttribute('data-entry');
            return entry === null ? null : parseInt(entry, 10);
        }

        function mixOptionExempt(option) {
            return option.hasAttribute('data-exempt');
        }

        // Die gewählte Option eines Auswahlfelds oder null.
        function mixChosen(select) {
            return select ? (select.options[select.selectedIndex] || null) : null;
        }

        // Gibt es unter den Optionen der Liste eine mit diesem Wert?
        function mixListed(value) {
            for (var i = 0; i < MIX_RATES.length; i++) {
                if (MIX_RATES[i].value === value) return true;
            }
            return false;
        }

        // Das Feld „Mehrwertsteuer“ im Kopf (ohne das Häkchen „Steuersatz je Position“): die gewählte Option, ihre ID für den Payload und der Satz im versteckten Feld.
        function mixHeadChosen() {
            return mixChosen(document.getElementById('tax_choice'));
        }

        // Die ID des Eintrags, den der Kopf gewählt hat, oder null (ein Satz ohne Eintrag): Nur sie geht als taxRateId mit.
        function mixHeadEntry() {
            var option = mixHeadChosen();
            return option ? mixOptionEntry(option) : null;
        }

        // Die ID des Eintrags einer Zeile oder null.
        function mixRowEntry(row) {
            var option = mixChosen(row.querySelector('.item-tax'));
            return option ? mixOptionEntry(option) : null;
        }

        // Wählt der Nutzer im Kopf einen Eintrag, trägt das versteckte Feld seinen Satz, und die Summen ziehen nach.
        function mixHeadChange() {
            var option = mixHeadChosen();
            var field = document.getElementById('tax_rate');
            if (option && field) field.value = mixOptionRate(option);
            calculateTotals();
        }

        // Der Hinweis unter den Auswahlfeldern: der Grund jedes gewählten steuerfreien Eintrags, so wie er auf der Rechnung steht (ohne Umsatzsteuerausweis nichts).
        function mixNote() {
            var note = document.getElementById('tax_note');
            if (!note) return;
            var tax = document.getElementById('show_tax');
            var chosen = [];
            if (tax && tax.checked) {
                if (mixOn()) {
                    var rows = document.querySelectorAll('.invoice-item-row');
                    for (var i = 0; i < rows.length; i++) chosen.push(mixChosen(rows[i].querySelector('.item-tax')));
                } else {
                    chosen.push(mixHeadChosen());
                }
            }
            var reasons = [];
            for (var j = 0; j < chosen.length; j++) {
                var reason = chosen[j] && mixOptionExempt(chosen[j]) ? chosen[j].getAttribute('data-reason') : '';
                if (reason && reasons.indexOf(reason) < 0) reasons.push(reason);
            }
            note.textContent = reasons.length ? 'Grund der Steuerbefreiung (steht so auf der Rechnung): ' + reasons.join(' | ') : '';
            note.hidden = !reasons.length;
        }
'''

MIXED_TAX_JS = r'''
        // Steuersatz je Position: Bausteine für die Masken von Rechnung und Angebot. Die wählbaren Steuersätze kommen vom Server (die Einträge der Stammdaten), hier steht
        // kein Satz im Quelltext: [{value, label}, …] – bei einem Eintrag, den der Satz allein nicht trägt, dazu rate, id und – steuerfrei – exempt und reason
        var MIX_RATES = __MIX_RATES__;

        // Ist „Steuersatz je Position“ eingeschaltet? Das Häkchen gilt nur zusammen mit „Umsatzsteuer ausweisen“.
        function mixOn() {
            var box = document.getElementById('mixed_tax');
            var tax = document.getElementById('show_tax');
            return !!(box && tax && box.checked && tax.checked);
        }

        // Ein Satz als Auswahlwert (die Prozentzahl als Text): dieselbe Regel wie tax_groups.rate_pct (ein Wert zwischen 0 und 1 gilt als Bruch);
        // ohne lesbare Zahl ''.
        function mixKey(value) {
            var number = parseFloat(value);
            if (isNaN(number)) return '';
            if (number > 0 && number < 1) number = number * 100;
            return String(Math.round(number * 100) / 100);
        }

        // Kennt die Liste diesen Satz als Option, die nur einen Satz trägt (ohne ID: die Vorbelegung)? Nur so eine lässt sich über den Satz allein wählen – einen Eintrag mit
        // eigenem Konto oder Grund wählt der Nutzer selbst.
        function mixKnown(key) {
            for (var i = 0; i < MIX_RATES.length; i++) {
                if (MIX_RATES[i].id === undefined && MIX_RATES[i].value === key) return true;
            }
            return false;
        }

        // Der Wert, den eine neue Zeile bekommt: die Option, die das Feld „Mehrwertsteuer“ im Kopf gewählt hat (auch ein Eintrag mit ID), solange das versteckte Feld noch ihren
        // Satz trägt; sonst die Option für den Satz im Feld, wenn die Liste ihn kennt, sonst die erste der Liste.
        function mixDefaultRate() {
            var field = document.getElementById('tax_rate');
            var key = field ? mixKey(field.value) : '';
            var head = mixHeadChosen();
            if (head && mixListed(head.value) && mixKey(mixOptionRate(head)) === key) return head.value;
            if (mixKnown(key)) return key;
            return MIX_RATES.length ? MIX_RATES[0].value : '';
        }

        // Der Wert einer Artikelzeile: Trägt GENAU EINE Option der Liste den Satz des Artikels (vom Server als Satz geliefert) – mit oder ohne ID eines Eintrags der Stammdaten –, ist es
        // diese. Bei keiner oder mehreren die Option, die den Satz allein trägt (die Vorbelegung), sonst wie eine neue Zeile.
        function mixArticleRate(article) {
            var key = article.mixRate;
            var wanted = key ? mixKey(key) : '';
            var found = '';
            var count = 0;
            for (var i = 0; wanted !== '' && i < MIX_RATES.length; i++) {
                var rate = MIX_RATES[i].rate === undefined ? MIX_RATES[i].value : MIX_RATES[i].rate;
                if (mixKey(rate) === wanted) {
                    found = MIX_RATES[i].value;
                    count++;
                }
            }
            if (count === 1) return found;
            return (key && mixKnown(key)) ? key : mixDefaultRate();
        }

        // Die Zelle „USt“ einer neuen Zeile: dieselben Optionen wie die Zeilen, die der Server schreibt, mit denselben Attributen; ``key`` ist der Wert der gewählten.
        function mixAddCell(row, key) {
            var select = document.createElement('select');
            select.className = 'item-tax';
            for (var i = 0; i < MIX_RATES.length; i++) {
                var option = document.createElement('option');
                option.value = MIX_RATES[i].value;
                option.textContent = MIX_RATES[i].label;
                if (MIX_RATES[i].id !== undefined) {
                    option.setAttribute('data-rate', MIX_RATES[i].rate);
                    option.setAttribute('data-entry', String(MIX_RATES[i].id));
                }
                if (MIX_RATES[i].exempt) {
                    option.setAttribute('data-exempt', '1');
                    option.setAttribute('data-reason', MIX_RATES[i].reason);
                }
                select.appendChild(option);
            }
            select.value = key;
            var cell = document.createElement('td');
            cell.className = 'mixedTaxCol';
            cell.appendChild(select);
            row.insertBefore(cell, row.querySelector('.item-price').parentNode);
        }

        // Wählt der Nutzer in einer Zeile einen Satz, hält die Zeile ihn fest (auch wenn das Häkchen später neu gesetzt wird), und die Summen ziehen nach.
        function mixAttach(row) {
            var select = row.querySelector('.item-tax');
            if (!select) return;
            select.addEventListener('change', function () {
                row.setAttribute('data-mix-pinned', '1');
                calculateTotals();
            });
        }

        // Das Häkchen wurde gesetzt oder entfernt. Beim Einschalten bekommt jede Zeile, deren Satz der Nutzer nicht selbst gewählt hat, den Vorgabesatz.
        function mixToggle() {
            var box = document.getElementById('mixed_tax');
            if (box && box.checked) {
                var key = mixDefaultRate();
                var rows = document.querySelectorAll('.invoice-item-row');
                for (var i = 0; i < rows.length; i++) {
                    var select = rows[i].querySelector('.item-tax');
                    if (select && key && !rows[i].hasAttribute('data-mix-pinned')) select.value = key;
                }
            }
            calculateTotals();
        }

        // Hält die Maske in Ordnung: Das Häkchen gibt es nur mit „Umsatzsteuer ausweisen“ (ohne dieses ist es aus und gesperrt, in einer gesperrten Rechnung
        // bleibt es gesperrt), die Spalte „USt“ steht nur mit dem Häkchen da (Klasse an der Tabelle), und die Summenzeilen der Tabelle werden um die Spalte breiter.
        function mixSync() {
            var box = document.getElementById('mixed_tax');
            var tax = document.getElementById('show_tax');
            var table = document.querySelector('.invoice-items');
            if (!box || !tax || !table) return;
            if (!tax.checked) box.checked = false;
            box.disabled = !!(tax.disabled || !tax.checked);
            var on = mixOn();
            if (on) table.classList.add('mixedTaxOn'); else table.classList.remove('mixedTaxOn');
            var cells = table.querySelectorAll('tfoot td[colspan]');
            for (var i = 0; i < cells.length; i++) {
                if (!cells[i].hasAttribute('data-span')) cells[i].setAttribute('data-span', cells[i].getAttribute('colspan'));
                cells[i].setAttribute('colspan', String(Number(cells[i].getAttribute('data-span')) + (on ? 1 : 0)));
            }
        }

        // Die Steuer einer Satzgruppe in Cent: Nettosumme (Cent) mal Satz, kaufmännisch gerundet (halb weg von null) – so, wie der Server es tut (tax_groups.group_tax), und nur mit ganzen
        // Zahlen, nie mit Zwischenwerten als Kommazahl. Zweistufig (money.tax_from_net rundet auf Minor Units, round_minor danach auf den Cent) für eine Gruppe ohne Eintrag der
        // Stammdaten; EINMAL gerundet (``exact``, EN 16931: das Netto mal der Satz, dann auf den Cent) für eine Gruppe, deren Positionen die Momentaufnahme eines Eintrags tragen.
        function mixTax(net, percent, exact) {
            if (isNaN(percent) || !isFinite(net)) return 0;
            var rate = artDecimal(percent);
            var product = BigInt(net) * rate.units;
            var places = rate.places + 2;                      // Nachkommastellen des Produkts in Cent: die des Satzes und zwei für das Prozent
            return Number(exact ? artRound(product, places, 0) : artRound(artRound(product, places, 2), 2, 0));
        }

        // Die Beschriftung des Satzes der gewählten Option in der Summenzeile: „steuerfrei“ für einen steuerfreien Eintrag, sonst der Satz mit Komma (ohne lesbaren Satz der Text
        // der Option, bei der leeren Auswahl „– wählen –“).
        function mixLabel(select) {
            var option = mixChosen(select);
            if (!option) return '';
            if (mixOptionExempt(option)) return 'steuerfrei';
            var rate = mixOptionRate(option);
            return isNaN(parseFloat(rate)) ? option.textContent : rate.replace('.', ',') + ' %';
        }

        // Die Satzgruppen, nach Satz absteigend; Beträge in Cent (ganze Zahlen). Das Netto einer Position ist die Zahl, die ihre Zeile zeigt. Eine Gruppe rechnet einstufig
        // (``exact``), wenn jede ihrer Positionen die Momentaufnahme eines Eintrags trägt (die Option hat eine ID) – wie der Server.
        function mixGroups() {
            var rows = document.querySelectorAll('.invoice-item-row');
            var byKey = {};
            var groups = [];
            for (var i = 0; i < rows.length; i++) {
                var select = rows[i].querySelector('.item-tax');
                if (!select) continue;
                var option = mixChosen(select);
                var key = option ? mixOptionRate(option) : select.value;
                if (!Object.prototype.hasOwnProperty.call(byKey, key)) {
                    byKey[key] = {key: key, percent: parseFloat(key), label: mixLabel(select), net: 0, tax: 0, exact: true};
                    groups.push(byKey[key]);
                }
                if (!option || mixOptionEntry(option) === null) byKey[key].exact = false;
                byKey[key].net += rowCents(rows[i]);
            }
            groups.sort(function (a, b) {
                return (isNaN(b.percent) ? -1e9 : b.percent) - (isNaN(a.percent) ? -1e9 : a.percent);
            });
            for (var j = 0; j < groups.length; j++) groups[j].tax = mixTax(groups[j].net, groups[j].percent, groups[j].exact);
            return groups;
        }

        function mixRateRow(group) {
            var row = document.createElement('tr');
            row.className = 'totals-row mixRateRow';
            var name = document.createElement('td');
            name.setAttribute('colspan', '6');
            name.setAttribute('data-span', '5');
            name.textContent = (group.label === 'steuerfrei' ? group.label.charAt(0).toUpperCase() + group.label.slice(1) : 'Mehrwertsteuer ' + group.label) + ' auf ' + fmtDe(group.net / 100) + ' € netto:';
            var amount = document.createElement('td');
            var strong = document.createElement('strong');
            strong.textContent = fmtDe(group.tax / 100) + ' €';
            amount.appendChild(strong);
            var spare = document.createElement('td');
            spare.className = 'no-pdf';
            row.appendChild(name);
            row.appendChild(amount);
            row.appendChild(spare);
            return row;
        }

        // Der Summenblock, den calculateTotals am Ende ruft: Mit dem Häkchen steht an der Stelle der einen Steuerzeile je Satz eine Zeile; Netto, Steuer und
        // Gesamtbetrag kommen aus den Gruppen (die Steuer je Gruppe auf den Cent gerundet, nie je Position). Das ist nur die Anzeige: Maßgeblich rechnet der Server.
        // Ohne das Häkchen bleibt die Steuerzeile, wie calculateTotals sie rechnet; der Hinweis zum Grund einer Steuerbefreiung (``mixNote``) folgt in beiden Fällen dem Stand.
        function mixTotals() {
            mixSync();
            var table = document.querySelector('.invoice-items');
            if (!table) return;
            var old = table.querySelectorAll('.mixRateRow');
            for (var i = 0; i < old.length; i++) old[i].parentNode.removeChild(old[i]);
            var anchor = document.getElementById('tax_row');
            mixNote();
            var selects = table.querySelectorAll('.item-tax');
            for (var k = 0; k < selects.length; k++) {         // eine lange Bezeichnung zeigt das Feld nur zum Teil: ganz im Tooltip
                var chosen = mixChosen(selects[k]);
                selects[k].title = chosen ? chosen.textContent : '';
            }
            if (!mixOn() || !anchor) return;
            anchor.style.display = 'none';
            var groups = mixGroups();
            var net = 0;
            var tax = 0;
            for (var j = 0; j < groups.length; j++) {
                net += groups[j].net;
                tax += groups[j].tax;
                anchor.parentNode.insertBefore(mixRateRow(groups[j]), anchor);
            }
            showTotals(net, tax);
        }

        // Der Satz einer Zeile als Zahl (Prozent), so, wie das Formular ihn schickt – ohne Wahl NaN (im JSON null: der Server fragt dann nach).
        function mixRowRate(row) {
            var select = row.querySelector('.item-tax');
            var option = mixChosen(select);
            return parseFloat(option ? mixOptionRate(option) : select.value);
        }

        // Beim Laden: Eine Rechnung mit Steuersatz je Position behält die Sätze ihrer Zeilen, auch wenn das Häkchen aus- und wieder eingeschaltet wird.
        function mixInit() {
            if (!mixOn()) return;
            var rows = document.querySelectorAll('.invoice-item-row');
            for (var i = 0; i < rows.length; i++) rows[i].setAttribute('data-mix-pinned', '1');
        }
        mixInit();
'''


# Abweichung vom Artikel (Rechnung und Angebot): Der Block steht im selben Skript wie die Bausteine oben (``mixed_tax_script``) und nutzt sie (``mixOn``, ``mixKey``, ``mixChosen``, ``mixRowRate``).
# Nur die Anzeige: Er liest die Zeilen und schreibt nur Klassen und Tooltips – Payload, Summen und Sperre bleiben, wie sie waren. Nur var und function (Präfix art), Werte nur über .title,
# .textContent und createElement; die Texte kommen vom Server (``ARTICLE_TEXTS`` über ``script_json``, ``__ART_TEXTS__`` wird in der Konstante ersetzt, nie über eine fertige Seite), die
# Artikel stehen in ``articlesData`` im Skript der Seite (die aktiven Artikel; der Block liest sie erst beim Aufruf). Die Seiten rufen ``artMark`` nach dem Laden und nach dem Hinzufügen und
# Entfernen einer Zeile; die Ereignisse der Tabelle (``input``, ``change``) lösen es für alles andere aus: Eingaben in einer Zeile, „Steuersatz je Position“, „Umsatzsteuer ausweisen“ und
# das Feld „Mehrwertsteuer“ im Kopf liegen alle in ihr. Das „+“ (``POST /articles/quick-add``) gibt es nur an einer Zeile OHNE Artikel und legt aus ihr einen NEUEN Artikel an – ein vorhandener
# wird nie geändert, und an einer Zeile, die von ihrem Artikel abweicht, übernähme es den Tippfehler als neuen Artikel und schaltete die Warnung ab.
ARTICLE_TEXTS = {
    'article': 'Artikel: ',                                     # Anfang des Tooltips eines Felds, das vom Artikel abweicht
    'document': ' – Beleg: ',                                   # Satz des Belegs hinter dem Satz des Artikels
    'add': 'Als neuen Artikel speichern',                       # Tooltip des „+“
    'question': 'Als neuen Artikel speichern? ',                # Anfang der Rückfrage
    'saved': 'Artikel gespeichert.',
    'failed': 'Der Artikel konnte nicht gespeichert werden.',   # fester Satz, wenn der Server nichts Lesbares antwortet
}

ARTICLE_MARK_JS = r'''
        // Abweichung vom Artikel: eine Position, die vom gespeicherten Artikel abweicht, fällt auf (nur die Anzeige, siehe pages_invoice.py).
        var ART_TEXTS = __ART_TEXTS__;

        // Die Artikel nach normalisiertem Namen (artNames), einmal aufgebaut und nicht je Zeile und Tastendruck; null: noch nicht aufgebaut. Wer articlesData ändert, setzt es zurück (artSend).
        var artIndex = null;

        // Ein Text zum Vergleich der Namen: Leerraum zusammengefasst und außen entfernt, Kleinbuchstaben (dieselbe Regel wie article_key auf dem Server beim Anlegen).
        function artNorm(text) {
            return String(text === null || text === undefined ? '' : text).replace(/\s+/g, ' ').trim().toLowerCase();
        }

        // Eine Einheit zum Vergleich: außen ohne Leerraum, Kleinbuchstaben.
        function artLow(text) {
            return String(text === null || text === undefined ? '' : text).trim().toLowerCase();
        }

        // Beginnt der Text mit einem Buchstaben, einer Ziffer oder einem Zeichen, das zum Buchstaben gehört (Akzent)? Dann endet ein Name davor nicht an einer Wortgrenze.
        function artWordStart(text) {
            return /^[\p{L}\p{M}\p{N}]/u.test(text);
        }

        // Beginnt der Text (normalisiert) mit diesem Namen (normalisiert), und danach folgt das Ende oder ein Zeichen, das kein Buchstabe und keine Ziffer ist?
        function artStarts(text, name) {
            return name !== '' && text.indexOf(name) === 0 && !artWordStart(text.slice(name.length));
        }

        // Die Artikel nach normalisiertem Namen. Namen unter 3 Zeichen fehlen (sie nehmen an der Namenssuche nicht teil); tragen mehrere Artikel denselben normalisierten Namen, gilt der mit der
        // kleinsten ID (zwei verschiedene Namen derselben Länge können nie beide der Anfang desselben Textes sein: weitere gleich lange Treffer gibt es nicht). Aufgebaut wird beim ersten Gebrauch
        // und neu, wenn articlesData ein anderes Objekt ist (die Tests setzen es neu) oder artSend einen Artikel dazugelegt hat.
        function artNames() {
            if (artIndex !== null && artIndex.source === articlesData) return artIndex.names;
            var names = new Map();
            var keys = Object.keys(articlesData);
            for (var i = 0; i < keys.length; i++) {
                var article = articlesData[keys[i]];
                var name = artNorm(article.name);
                if (Array.from(name).length < 3) continue;
                var known = names.get(name);
                if (known === undefined || Number(article.id) < Number(known.id)) names.set(name, article);
            }
            artIndex = {source: articlesData, names: names};
            return names;
        }

        // Der Artikel einer Zeile oder null. 1. Trägt die Zeile data-article-id (frisch aus der Artikelsuche gewählt), gibt es den Artikel und beginnt die Beschreibung noch mit seinem Namen
        // (artStarts): dieser – wer die Beschreibung auf etwas anderes umschreibt, hat einen anderen Artikel gemeint. 2. Sonst der Artikel mit dem LÄNGSTEN Namen, mit dem die Beschreibung
        // beginnt und nach dem das Ende oder ein Zeichen folgt, das kein Buchstabe und keine Ziffer ist („Beratung“ trifft nicht „Beratungspaket“). Dafür wird nur gefragt, ob ein Anfang der
        // Beschreibung bis zu einer Wortgrenze ein Name ist – der Aufwand hängt an der Länge des Texts, nicht an der Zahl der Artikel. Rein: nichts wird geschrieben.
        function artFind(row) {
            var field = row.querySelector('.item-description');
            var text = artNorm(field ? field.value : '');
            var id = row.getAttribute('data-article-id');
            if (id !== null && Object.prototype.hasOwnProperty.call(articlesData, id) && artStarts(text, artNorm(articlesData[id].name))) return articlesData[id];
            var names = artNames();
            var ends = [];
            var boundary = /[^\p{L}\p{M}\p{N}]/gu;
            var hit;
            while ((hit = boundary.exec(text)) !== null) ends.push(hit.index);
            ends.push(text.length);
            for (var i = ends.length - 1; i >= 0; i--) {
                var article = names.get(text.slice(0, ends[i]));
                if (article !== undefined) return article;
            }
            return null;
        }

        // Eine Dezimalzahl – der Text eines Zahlenfelds oder eine Zahl – als ganze Zahl (BigInt) und Zahl der Nachkommastellen: {units, places}. Der Text wird Ziffer für Ziffer gelesen, nie als
        // Gleitkommazahl gerechnet (1.005 ist 1005 mit 3 Stellen, nicht 1.00499…); auch die Schreibweise mit Exponent (8.5e1). Leer oder keine Zahl: 0, wie die Summenrechnung der Maske es liest.
        function artDecimal(value) {
            var match = /^\s*([+-]?)(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d+))?\s*$/.exec(String(value));
            var fraction = match && match[3] ? match[3] : '';
            if (!match || match[2] + fraction === '') return {units: BigInt(0), places: 0};
            var places = fraction.length - (match[4] ? parseInt(match[4], 10) : 0);
            var units = BigInt(match[2] + fraction);
            if (places < 0) {
                units = units * BigInt('1' + '0'.repeat(Math.min(-places, 400)));
                places = 0;
            } else if (places > 400) {
                units = BigInt(0);
                places = 0;
            }
            return {units: match[1] === '-' ? -units : units, places: places};
        }

        // Eine Dezimalzahl als ganze Zahl mit genau so vielen Nachkommastellen (places ist mindestens ihre eigene Zahl).
        function artScale(decimal, places) {
            return decimal.units * BigInt('1' + '0'.repeat(places - decimal.places));
        }

        // Weicht der Preis der Zeile vom Preis des Artikels ab? Genau dann, wenn der Unterschied mindestens einen halben Cent beträgt – in Dezimalzahlen gerechnet, ohne die Gleitkomma-Falle
        // (85.005 gegen 85.01: als Gleitkomma ist die Differenz 0.00499…, in Dezimalzahlen genau 0.005).
        function artPriceDiffers(rowValue, articleValue) {
            var row = artDecimal(rowValue);
            var article = artDecimal(articleValue);
            var places = Math.max(row.places, article.places, 3);
            var difference = artScale(row, places) - artScale(article, places);
            if (difference < BigInt(0)) difference = -difference;
            return difference * BigInt(2) >= BigInt('1' + '0'.repeat(places - 2));
        }

        // Eine ganze Zahl (BigInt) mit places Nachkommastellen auf target Stellen gerundet, ab der Hälfte weg von null (ROUND_HALF_UP wie in money.py).
        function artRound(units, places, target) {
            if (places <= target) return units * BigInt('1' + '0'.repeat(target - places));
            var unit = BigInt('1' + '0'.repeat(places - target));
            var magnitude = units < BigInt(0) ? -units : units;
            var quotient = magnitude / unit;
            if (magnitude % unit * BigInt(2) >= unit) quotient = quotient + BigInt(1);
            return units < BigInt(0) ? -quotient : quotient;
        }

        // Ein Preis auf zwei Nachkommastellen, ab der Hälfte aufgerundet (wie money.round_to_cent auf dem Server: einmal und exakt), als Zahl; leer oder keine Zahl: 0. Das ist der Wert, den das
        // „+“ schickt – und den die Rückfrage zeigt: EINE Funktion für beides.
        function artPrice(value) {
            var decimal = artDecimal(value);
            return Number(artRound(decimal.units, decimal.places, 2)) / 100;
        }

        // Ein Satz (Prozentzahl als Text, wie mixKey ihn schreibt) für einen Tooltip, mit Dezimalkomma.
        function artRateText(key) {
            return key.replace('.', ',') + ' %';
        }

        // Der Satz des Artikels als Auswahlwert: mixRate vom Server, sonst aus taxRate; '' – er lässt sich nicht lesen, dann gibt es nichts zu vergleichen.
        function artArticleRate(article) {
            return article.mixRate ? mixKey(article.mixRate) : mixKey(article.taxRate);
        }

        // Die Bezeichnung der ersten Option der Auswahl einer Zeile, die diesen Satz trägt – sonst der Satz selbst.
        function artOptionLabel(select, key) {
            var options = select ? select.options : [];
            for (var i = 0; i < options.length; i++) {
                if (mixKey(mixOptionRate(options[i])) === key) return options[i].textContent;
            }
            return artRateText(key);
        }

        // Die Abweichungen einer Zeile vom Artikel als Tooltip-Texte ('' = keine): Einheit, Netto-Einzelpreis, Satz der Auswahl der Zeile (tax, nur mit „Steuersatz je Position“) und
        // Satz des Belegs (head, ohne das Häkchen; markiert wird die Zelle der Positionsnummer). Menge und Beschreibung werden nie verglichen; ohne Steuerausweis gibt es keine Steuer-Markierung.
        function artDeviations(row, article) {
            var found = {unit: '', price: '', tax: '', head: ''};
            var unit = row.querySelector('.item-unit');
            if (unit && artLow(unit.value) !== artLow(article.unit)) found.unit = ART_TEXTS.article + article.unit;
            var price = row.querySelector('.item-price');
            if (price && artPriceDiffers(price.value, article.price)) found.price = ART_TEXTS.article + fmtDe(article.price);
            var tax = document.getElementById('show_tax');
            var wanted = artArticleRate(article);
            if (!tax || !tax.checked || wanted === '') return found;
            if (mixOn()) {
                var select = row.querySelector('.item-tax');
                var option = mixChosen(select);
                if (select && mixKey(option ? mixOptionRate(option) : select.value) !== wanted) found.tax = ART_TEXTS.article + artOptionLabel(select, wanted);
            } else {
                var own = mixKey(document.getElementById('tax_rate').value);
                if (own !== '' && own !== wanted) found.head = ART_TEXTS.article + artRateText(wanted) + ART_TEXTS.document + artRateText(own);
            }
            return found;
        }

        // Ein Feld markieren (text = der Tooltip bei einer Abweichung) oder die Markierung löschen (text = ''). Ohne Abweichung verschwinden Klasse und Tooltip; das Auswahlfeld des Satzes
        // bekommt den Tooltip zurück, den mixTotals ihm gibt (die Bezeichnung der gewählten Option), die übrigen Felder haben keinen. Ein Feld ohne Markierung bleibt unberührt.
        function artSet(field, text) {
            if (!field) return;
            if (text) {
                field.classList.add('itemDeviates');
                field.title = text;
            } else if (field.classList.contains('itemDeviates')) {
                field.classList.remove('itemDeviates');
                var chosen = field.classList.contains('item-tax') ? mixChosen(field) : null;
                field.title = chosen ? chosen.textContent : '';
            }
        }

        // Das „+“ einer Zeile (type=button) in ihrer letzten Zelle hinter dem ✕: angelegt wird es einmal, sichtbar ist es nur an einer Zeile mit itemCanSave (buch.css).
        function artButton(row) {
            var found = row.querySelector('.itemAddArticle');
            if (found) return found;
            var cell = row.querySelector('td.no-pdf');
            if (!cell) return null;
            var button = document.createElement('button');
            button.type = 'button';
            button.className = 'itemAddArticle';
            button.textContent = '+';
            button.title = ART_TEXTS.add;
            button.addEventListener('click', function () { artAdd(row); });
            cell.appendChild(button);
            return button;
        }

        // Eine Zeile markieren: Mit Beschreibung und ohne Artikel trägt sie itemNoArticle (Rand links) und itemCanSave (zeigt das „+“), mit Artikel bekommt jedes Feld, das abweicht, itemDeviates und
        // seinen Tooltip – aber kein „+“: Es übernähme den Tippfehler als neuen Artikel. Eine Zeile ohne Beschreibung bleibt ohne Markierung (das Speichern übergeht sie).
        function artMarkRow(row) {
            var description = row.querySelector('.item-description');
            var named = !!description && artNorm(description.value) !== '';
            var article = named ? artFind(row) : null;
            var found = article ? artDeviations(row, article) : {unit: '', price: '', tax: '', head: ''};
            artSet(row.querySelector('.item-unit'), found.unit);
            artSet(row.querySelector('.item-price'), found.price);
            artSet(row.querySelector('.item-tax'), found.tax);
            artSet(row.querySelector('td:first-child'), found.head);
            var without = named && !article;
            if (without) row.classList.add('itemNoArticle'); else row.classList.remove('itemNoArticle');
            if (without) row.classList.add('itemCanSave'); else row.classList.remove('itemCanSave');
            artButton(row);
        }

        // Alle Zeilen markieren – nicht in einer gesperrten Rechnung (versendet, storniert, Stornorechnung): dort läuft nichts, und es gibt kein „+“.
        function artMark() {
            var locked = document.getElementById('invoice_locked');
            if (locked && locked.value === 'true') return;
            var rows = document.querySelectorAll('.invoice-item-row');
            for (var i = 0; i < rows.length; i++) artMarkRow(rows[i]);
        }

        // Der Satz einer Zeile als Zahl (Prozent), wie das Speichern ihn schickt: ohne Steuerausweis 0, mit „Steuersatz je Position“ der der Auswahl, sonst der Satz des Belegs; ohne lesbaren Satz NaN.
        function artRowRate(row) {
            var tax = document.getElementById('show_tax');
            if (!tax || !tax.checked) return 0;
            return mixOn() ? mixRowRate(row) : parseFloat(document.getElementById('tax_rate').value);
        }

        // Das „+“ wurde geklickt: nach Rückfrage (die Zeile als Text) die Position als neuen Artikel anlegen – nur eine Zeile ohne Artikel (itemCanSave), auch wenn das Stylesheet das „+“ nicht
        // versteckt. Der Name ist die Beschreibung (Leerraum zusammengefasst, höchstens 200 Zeichen), der Preis der auf zwei Stellen gerundete (artPrice), den die Rückfrage zeigt.
        function artAdd(row) {
            if (!row.classList.contains('itemCanSave')) return;
            var name = Array.from(row.querySelector('.item-description').value.replace(/\s+/g, ' ').trim()).slice(0, 200).join('').trim();
            var unit = row.querySelector('.item-unit').value.trim();
            var price = artPrice(row.querySelector('.item-price').value);
            var rate = artRowRate(row);
            var text = ART_TEXTS.question + name + ' · ' + unit + ' · ' + fmtDe(price) + ' € · ' + (isNaN(rate) ? '?' : String(rate).replace('.', ',')) + ' %';
            appConfirm(text, function () { artSend(row, {name: name, unit: unit, price: price, taxRate: rate}); });
        }

        // Den Artikel anlegen lassen (ein JSON-POST, das Token hängt die Fußzeile an). Gelingt es, kennt die Zeile ihn (data-article-id) und artMark läuft neu; sonst steht der Satz des Servers
        // oder der feste Satz in der Meldung – nie der Text einer Ausnahme. Gibt das Versprechen zurück (die Tests warten darauf).
        function artSend(row, article) {
            return fetch('/articles/quick-add', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(article)})
                .then(function (response) { return response.json(); })
                .then(function (data) {
                    if (!data || !data.success || !data.article) {
                        appMsg((data && data.error) || ART_TEXTS.failed, 'error');
                        return;
                    }
                    articlesData[String(data.article.id)] = data.article;
                    artIndex = null;
                    row.setAttribute('data-article-id', String(data.article.id));
                    artMark();
                    appMsg(ART_TEXTS.saved, 'success');
                })
                .catch(function (error) { appMsg(appErrorText(error, ART_TEXTS.failed), 'error'); });
        }

        // Die Tabelle der Positionen hört auf input und change: Jede Eingabe in einer Zeile und jedes Umschalten im Fuß der Tabelle markiert neu (nach den Zuhörern der Felder selbst).
        function artInit() {
            var table = document.querySelector('.invoice-items');
            if (!table) return;
            table.addEventListener('input', artMark);
            table.addEventListener('change', artMark);
        }
        artInit();
'''

# Positionen und Summen (Rechnung und Angebot), im selben Skript wie die Bausteine oben (``mixed_tax_script``): Mengen, Preise, Summen, neue Zeilen und die Artikelsuche – EINMAL für
# beide Masken. Gerechnet wird wie beim Speichern (``server.handlers.recompute_invoice_totals``, ``tax_groups.group_tax``): in ganzen Zahlen und mit denselben Rundungen, nie mit einer
# Kommazahl als Zwischenwert – was die Maske zeigt, wird auf den Cent gespeichert und gedruckt. Nur var und function; neue Zeilen und Treffer der Suche entstehen mit createElement, die
# Angaben eines Artikels stehen als Wert oder Text darin, nie als Markup. ``artDecimal`` und ``artRound`` stehen in ``ARTICLE_MARK_JS``, ``articlesData`` im Skript der Seite.
ROWS_JS = r'''
        // ── Positionen und Summen ──
        // Ein Betrag in Euro, deutsch geschrieben (Tausenderpunkt, Dezimalkomma): nur für die Anzeige, zurückgelesen wird er nie
        function fmtDe(n) { return n.toLocaleString('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 2}); }

        // Die Menge einer Zeile – Anzeige und Speichern lesen sie hier: eine lesbare Zahl bleibt, wie sie ist (auch 0),
        // ein leeres oder unlesbares Feld ist 1 (so rechnet der Server eine leere Menge)
        function rowQuantity(row) {
            var quantity = parseFloat(row.querySelector('.item-quantity').value);
            return isFinite(quantity) ? quantity : 1;
        }

        // Der Einzelpreis einer Zeile – Anzeige und Speichern lesen ihn hier; ohne lesbare Zahl 0
        function rowPrice(row) {
            return parseFloat(row.querySelector('.item-price').value) || 0;
        }

        // Die Bezeichnung einer Zeile, wie das Speichern sie schickt: Das einzeilige Feld zeigt einen mehrzeiligen Text mit Leerzeichen (data-text trägt ihn); solange ihn
        // niemand ändert, geht er so zurück, wie er gespeichert ist
        function rowText(row) {
            var field = row.querySelector('.item-description');
            var stored = field.getAttribute('data-text');
            return stored !== null && field.value === field.defaultValue ? stored : field.value;
        }

        // Das Netto einer Zeile in Cent, mit den Rundungen des Servers: der Preis auf vier Nachkommastellen, mal die Menge wieder auf vier, dann auf den Cent
        function rowCents(row) {
            var price = artDecimal(rowPrice(row));
            var quantity = artDecimal(rowQuantity(row));
            var product = artRound(price.units, price.places, 4) * quantity.units;
            return Number(artRound(artRound(product, quantity.places, 0), 2, 0));
        }

        function calculateRowTotal(row) {
            var cents = rowCents(row);
            row.querySelector('.item-total').textContent = fmtDe(cents / 100) + ' €';
            return cents;
        }

        // Die Summen (Cent) unter der Tabelle; das Speichern einer Rechnung schickt sie in Euro mit, maßgeblich rechnet der Server
        var docTotals = {net: 0, tax: 0, gross: 0};
        function showTotals(net, tax) {
            docTotals = {net: net / 100, tax: tax / 100, gross: (net + tax) / 100};
            document.getElementById('sum_net').textContent = fmtDe(docTotals.net) + ' €';
            document.getElementById('tax_base').textContent = fmtDe(docTotals.net);
            document.getElementById('tax_amount').textContent = fmtDe(docTotals.tax) + ' €';
            var strong = document.createElement('strong');
            strong.textContent = fmtDe(docTotals.gross) + ' €';
            var gross = document.getElementById('sum_gross');
            gross.textContent = '';
            gross.appendChild(strong);
        }

        function calculateTotals() {
            var shown = document.getElementById('show_tax').checked;
            // Der Hinweis „vorbelegt ohne Umsatzsteuer“ gilt nur, solange das Häkchen aus ist
            var note = document.getElementById('tax_prefill_note');
            if (note) note.hidden = shown;
            // USt nur ausweisen, wenn das Häkchen gesetzt ist (Kleinunternehmer §19: keine Zeile)
            var line = document.getElementById('tax_row');
            if (line) line.style.display = shown ? '' : 'none';
            var net = 0;
            var rows = document.querySelectorAll('.invoice-item-row');
            for (var i = 0; i < rows.length; i++) net += calculateRowTotal(rows[i]);
            // Trägt der Kopf einen Eintrag der Stammdaten, gilt dessen Satz, und die Steuer wird EINMAL gerundet (wie die Momentaufnahme, die der Server daraus macht)
            var entry = mixHeadEntry() !== null;
            var rate = entry ? mixOptionRate(mixHeadChosen()) : document.getElementById('tax_rate').value;
            showTotals(net, shown ? mixTax(net, parseFloat(rate), entry) : 0);
            // Steuersatz je Position: eine Steuerzeile je Satz (ohne das Häkchen räumt der Aufruf nur auf)
            mixTotals();
        }

        // Eine Zeile einbinden: Menge und Preis rechnen neu, und ihre Felder bekommen einen Namen, den keine andere Zeile trägt (``docNames``)
        var rowNumber = 0;
        function attachCalculationListeners(row) {
            row.querySelector('.item-quantity').addEventListener('input', calculateTotals);
            row.querySelector('.item-price').addEventListener('input', calculateTotals);
            mixAttach(row);
            rowNumber++;
            ['quantity', 'unit', 'description', 'price', 'tax'].forEach(function (part) {
                row.querySelector('.item-' + part).setAttribute('name', 'row' + rowNumber + '_' + part);
            });
        }

        // Ein Eingabefeld einer neuen Zeile, wie der Server es in die vorhandenen schreibt
        function rowField(part, type, value, width) {
            var field = document.createElement('input');
            field.setAttribute('type', type);
            field.className = 'item-' + part;
            if (type === 'number') {
                field.setAttribute('min', '0');
                field.setAttribute('step', '0.01');
            }
            field.style.width = width;
            field.value = value;
            return field;
        }

        // Eine neue Zeile am Ende der Tabelle; gibt sie zurück
        function addRow(unit, description, price, rate, articleId) {
            var remove = document.createElement('button');
            remove.setAttribute('type', 'button');
            remove.setAttribute('onclick', 'removeRow(this)');
            remove.style.color = 'red';
            remove.textContent = '✕';
            var row = document.createElement('tr');
            row.className = 'invoice-item-row';
            if (articleId !== undefined) row.setAttribute('data-article-id', articleId);
            var contents = [null, rowField('quantity', 'number', '1', '60px'), rowField('unit', 'text', unit, '60px'), rowField('description', 'text', description, '100%'),
                            rowField('price', 'number', price, '80px'), null, remove];
            var cells = contents.map(function (content) {
                var cell = document.createElement('td');
                if (content) cell.appendChild(content);
                row.appendChild(cell);
                return cell;
            });
            cells[4].appendChild(document.createTextNode(' €'));
            cells[5].className = 'item-total';
            cells[5].style.textAlign = 'right';
            cells[6].className = 'no-pdf';
            mixAddCell(row, rate);
            document.querySelector('.invoice-items tbody').appendChild(row);
            attachCalculationListeners(row);
            renumberRows();
            calculateTotals();
            artMark();
            return row;
        }

        // Eine freie Zeile
        function addFreeRow() {
            return addRow('Stk.', '', '0', mixDefaultRate());
        }

        // Eine Zeile aus einem Artikel
        function addArticleRow(articleId) {
            var article = articlesData[articleId];
            if (!article) return null;
            return addRow(article.unit, article.description ? article.name + ' - ' + article.description : article.name, article.price, mixArticleRate(article), articleId);
        }

        function removeRow(button) {
            button.closest('tr').remove();
            renumberRows();
            calculateTotals();
            artMark();
        }

        function renumberRows() {
            var rows = document.querySelectorAll('.invoice-item-row');
            for (var i = 0; i < rows.length; i++) rows[i].querySelector('td:first-child').textContent = i + 1;
        }

        // Die Artikelsuche unter der Tabelle: die Treffer zum getippten Text, zu bedienen mit der Maus oder mit Pfeiltasten, Eingabe und Esc. Der erste Treffer ist
        // vorgewählt, sobald etwas getippt ist – beim bloßen Hineinklicken noch keiner, damit die Eingabetaste nicht irgendeinen Artikel übernimmt
        function filterArticles(query) {
            var dropdown = document.getElementById('articleDropdown');
            var wanted = query.trim().toLowerCase();
            dropdown.textContent = '';
            Object.keys(articlesData).forEach(function (id) {
                var article = articlesData[id];
                if (article.name.toLowerCase().indexOf(wanted) < 0) return;
                var option = document.createElement('div');
                option.className = 'article-option';
                option.setAttribute('data-article-id', id);
                option.addEventListener('mousedown', function () { selectArticle(id); });
                var name = document.createElement('strong');
                name.textContent = article.name;
                var meta = document.createElement('span');
                meta.className = 'article-option-meta';
                meta.textContent = article.unit + ' · ' + fmtDe(article.price) + ' € · ' + String(article.taxRate).replace('.', ',') + ' %';
                option.appendChild(name);
                option.appendChild(meta);
                dropdown.appendChild(option);
            });
            dropdown.style.display = dropdown.querySelector('.article-option') ? 'block' : 'none';
            if (wanted) searchMark(0);
        }

        // Den Treffer an dieser Stelle vorwählen (hinter dem letzten kommt der erste)
        function searchMark(index) {
            var options = document.querySelectorAll('#articleDropdown .article-option');
            if (!options.length) return;
            var wanted = (index + options.length) % options.length;
            for (var i = 0; i < options.length; i++) {
                if (i === wanted) options[i].classList.add('article-option-active'); else options[i].classList.remove('article-option-active');
            }
            options[wanted].scrollIntoView({block: 'nearest'});
        }

        function searchKey(event) {
            var dropdown = document.getElementById('articleDropdown');
            var field = document.getElementById('articleComboInput');
            var options = dropdown.querySelectorAll('.article-option');
            var marked = -1;
            for (var i = 0; i < options.length; i++) if (options[i].classList.contains('article-option-active')) marked = i;
            var open = dropdown.style.display !== 'none';
            if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                event.preventDefault();
                if (!open) {
                    filterArticles(field.value);
                    marked = -1;
                }
                searchMark(event.key === 'ArrowDown' ? marked + 1 : Math.max(marked, 0) - 1);
            } else if (event.key === 'Enter') {
                event.preventDefault();
                if (open && marked >= 0) selectArticle(options[marked].getAttribute('data-article-id'));
            } else if (event.key === 'Escape' && open) {
                event.preventDefault();
                dropdown.style.display = 'none';
            }
        }

        function selectArticle(articleId) {
            addArticleRow(articleId);
            document.getElementById('articleComboInput').value = '';
            document.getElementById('articleDropdown').style.display = 'none';
        }
'''


def add_rows_html(lock_attr=''):
    """Der Knopf für eine freie Position und die Artikelsuche (``ROWS_JS``) unter der Tabelle der Positionen, für beide Masken. ``lock_attr``: ``' disabled'`` oder leer."""
    return ('''<div style="margin: 10px 0;" class="no-pdf">
            <button type="button" onclick="addFreeRow()" style="margin-right: 10px;"''' + lock_attr + '''>+ Position frei editierbar hinzufügen</button>
            <span style="position:relative; display:inline-block;">
                <input type="text" id="articleComboInput" placeholder="Artikel suchen …"
                       style="width:280px; padding:4px 8px;" autocomplete="off"
                       oninput="filterArticles(this.value)" onfocus="filterArticles(this.value)" onkeydown="searchKey(event)"
                       onblur="setTimeout(()=>document.getElementById('articleDropdown').style.display='none',150)"''' + lock_attr + '''>
                <div id="articleDropdown" style="display:none; position:absolute; top:100%; left:0;
                     width:440px; background:#fff; border:1px solid #ccc; border-radius:4px;
                     max-height:280px; overflow-y:auto; z-index:999;
                     box-shadow:0 2px 8px rgba(0,0,0,0.18);"></div>
            </span>
        </div>''')



# ── Maske und gespeicherter Stand ───────────────────────────────────────────
# Dokument, Status, Kopie, Umwandlung und Storno arbeiten mit dem, was gespeichert ist – der Nutzer sieht, was in der Maske steht. Weicht beides ab, warten diese
# Aktionen, bis gespeichert ist (``docBlocked``). Verglichen wird im Browser mit dem Stand der Felder am Ende des Ladens (``docRemember``, ``saved_state_script``);
# was schon beim Laden abweicht, weil die Maske heutige Stammdaten zeigt, nennt der Server (``outdated_parts``).
SAVED_STATE_JS = r'''
        // ── Maske und gespeicherter Stand ──
        function docFields() {
            var fields = [];
            ['.invoice-container', '#xrechnung_fields'].forEach(function (box) {
                ['input', 'select', 'textarea', '[contenteditable]'].forEach(function (kind) {
                    document.querySelectorAll(box + ' ' + kind).forEach(function (field) {
                        if (field.id !== 'articleComboInput') fields.push(field);
                    });
                });
            });
            return fields;
        }
        function docState() {
            return JSON.stringify(docFields().map(function (field) {
                if (field.getAttribute('type') === 'checkbox') return field.checked;
                if (field.getAttribute('type') === 'number') return parseFloat(field.value);       // 100.0 und 100 sind dieselbe Zahl
                return field.hasAttribute('contenteditable') ? field.innerHTML : field.value;
            }));
        }
        // Manche Browser setzen beim Neuladen frühere Eingaben wieder ein, noch bevor ein Skript läuft: Auch die sind nicht gespeichert
        function docRefilled(field) {
            if (field.readOnly || field.disabled || field.getAttribute('type') === 'hidden' || field.hasAttribute('contenteditable')) return false;
            if (field.getAttribute('type') === 'checkbox') return field.checked !== field.hasAttribute('checked');
            if (field.tagName === 'SELECT') {
                var chosen = Array.prototype.findIndex.call(field.options, function (option) { return option.hasAttribute('selected'); });
                return field.options.length > 0 && field.selectedIndex !== Math.max(chosen, 0);
            }
            // ein einzeiliges Feld zeigt den Zeilenumbruch einer Bezeichnung nie, ein Datumsfeld nur einen Kalendertag: kein Unterschied
            var given = field.tagName === 'TEXTAREA' ? field.defaultValue : field.defaultValue.replace(/[\r\n]/g, '');
            if (field.getAttribute('type') === 'date' && !/^\d{4}-\d{2}-\d{2}$/.test(given)) given = '';
            return field.value !== given;
        }
        var docLoaded = null, docTexts = {}, docDirty = docFields().some(docRefilled);
        var docSending = false;                 // „Speichern“ ist unterwegs: Ein zweiter Klick schickt nichts
        // Aus dieser Maske ist schon ein Beleg entstanden („Zurück“ im Browser, eine verlorene Antwort): Der Server nimmt sie nicht noch einmal an und nennt ihn
        // (savedId). Ob trotzdem noch einer entsteht (what), entscheidet der Nutzer – dann mit einer neuen Kennung
        function docAgain(answer, what, save) {
            if (!answer.savedId) return false;
            appConfirm(answer.error + ' Trotzdem noch ' + what + ' anlegen?', function () {
                document.getElementById('mask_id').value = appUploadAttempt();
                save();
            });
            return true;
        }
        function docRemember(texts) {
            docTexts = texts;
            docLoaded = docState();
            docNames();
        }
        // Jedes Feld bekommt einen eigenen Namen: Nach „Zurück“ setzt der Browser frühere Eingaben nach dem Namen wieder ein – ohne einen nach der Reihenfolge, und nach einer neuen
        // oder entfernten Zeile landete der Text einer Position in der Leitweg-ID. Versteckte Felder bleiben ohne: Welcher Beleg das ist, sagt nur der Server
        function docNames() {
            docFields().forEach(function (field) {
                if (field.id && field.getAttribute('type') !== 'hidden') field.setAttribute('name', field.id);
            });
        }
        // Das geschieht erst nach den Skripten: Summen, Anschrift und Hinweise folgen dann den Eingaben, die dastehen (docRefresh gehört der Seite)
        window.addEventListener('pageshow', function () { if (docChanged()) docRefresh(); });
        // Eben gespeichert ist, was beim Absenden dastand (sent: docState() von da). own() setzt danach ein, was der Server vergeben hat (Nummer, ID, Fassung)
        function docSaved(sent, own) {
            docDirty = docState() !== sent;
            own();
            docTexts.outdated = null;
            docLoaded = docState();
        }
        function docChanged() { return docDirty || (docLoaded !== null && docState() !== docLoaded); }
        // true: Die Aktion wartet, der Grund steht in der Meldung. printed: Sie gibt den Beleg aus – dann zählt auch, was der Server als veraltet nennt
        function docBlocked(printed) {
            var reason = docChanged() ? docTexts.unsaved : (printed ? docTexts.outdated : null);
            if (reason) showMessage(reason, 'warn');
            return !!reason;
        }
        // Dasselbe für ein Symbol der Liste: Nur der Beleg in dieser Maske kann ungespeicherte Änderungen haben
        function docOpenBlocked(id, printed) {
            var own = document.getElementById('invoice_id') || document.getElementById('quote_id');
            return own.value === String(id) && docBlocked(printed);
        }
        // Heute als „JJJJ-MM-TT“ nach der Uhr des Nutzers: Der Tag in UTC ist nach Mitternacht noch der von gestern
        function docToday() {
            var now = new Date();
            return now.getFullYear() + '-' + ('0' + (now.getMonth() + 1)).slice(-2) + '-' + ('0' + now.getDate()).slice(-2);
        }
        // Nach dem Speichern die Seite neu laden, mit einem Hinweis (text) erst nach delay – außer jemand schreibt schon weiter: Seine Eingaben gingen verloren
        function docDone(target, text, type, delay) {
            if (docDirty) {
                showMessage((text ? text + ' ' : '') + 'Was seit dem Speichern geändert wurde, ist noch nicht gespeichert.', 'warn');
            } else if (text) {
                showMessage(text, type);
                setTimeout(function () { if (docState() === docLoaded) window.location.href = target; }, delay);
            } else {
                window.location.href = target;
            }
        }
        // Die Meldungszeile über dem Beleg: Ein Fehler bleibt stehen, bis die nächste Meldung kommt
        var docMessageTimer = null;
        function showMessage(text, type) {
            var bar = document.getElementById('invoice_msg') || document.getElementById('quote_msg');
            var styles = {
                success: 'background:#d4edda;color:#155724;border:1px solid #c3e6cb',
                error:   'background:#f8d7da;color:#721c24;border:1px solid #f5c6cb',
                warn:    'background:#fff3cd;color:#856404;border:1px solid #ffc107',
                info:    'background:#d1ecf1;color:#0c5460;border:1px solid #bee5eb'
            };
            bar.setAttribute('style', (styles[type] || styles.success) + ';display:block;padding:10px 16px;border-radius:4px;margin-bottom:10px;font-size:14px;');
            bar.textContent = text;
            clearTimeout(docMessageTimer);                  // die Uhr der vorigen Meldung blendete sonst diese aus
            if (type !== 'error') docMessageTimer = setTimeout(function () { bar.style.display = 'none'; }, 6000);
        }
        // Vor dem Speichern: Eine Position mit Preis, aber ohne Bezeichnung ist unvollständig – Meldung, nichts wird geschickt. Fehlt beides, ist die Zeile leer und
        // verschwindet sichtbar, damit Maske und Beleg dieselben Nummern tragen (eine Zeile bleibt immer stehen)
        function docRowsReady() {
            var rows = Array.prototype.slice.call(document.querySelectorAll('.invoice-item-row'));
            var blank = rows.filter(function (row) { return row.querySelector('.item-description').value.trim() === ''; });
            var priced = blank.filter(function (row) { return parseFloat(row.querySelector('.item-price').value); })[0];
            if (priced) {
                showMessage('Position ' + (rows.indexOf(priced) + 1) + ' hat einen Preis, aber keine Bezeichnung – bitte ergänzen oder die Zeile entfernen.', 'error');
                priced.querySelector('.item-description').focus();
                return false;
            }
            if (blank.length === rows.length) blank.shift();
            blank.forEach(function (row) { row.remove(); });
            if (blank.length) { renumberRows(); calculateTotals(); artMark(); }
            return true;
        }
'''


def mixed_tax_script(choices=None):
    """Der Skriptblock mit den Bausteinen für die Steuersätze der Stammdaten (``MIXED_ENTRY_JS``), für „Steuersatz je Position“ (``MIXED_TAX_JS``), für die Abweichung vom Artikel
    (``ARTICLE_MARK_JS`` mit seinen Texten ``ARTICLE_TEXTS``), für Positionen und Summen (``ROWS_JS``) und für den Abgleich mit dem gespeicherten Stand (``SAVED_STATE_JS``) und der Liste der wählbaren Steuersätze
    (``choices``: ``entry_choices(db)``; Vorgabe die Sätze von ``tax_groups.MIXED_TAX_RATES`` ohne Eintrag), vor dem Skript der Maske."""
    rates = script_json([choice_json(choice) for choice in (legacy_choices() if choices is None else choices)])
    return ('<script>' + MIXED_ENTRY_JS + MIXED_TAX_JS.replace('__MIX_RATES__', rates)
            + ARTICLE_MARK_JS.replace('__ART_TEXTS__', script_json(ARTICLE_TEXTS)) + ROWS_JS + SAVED_STATE_JS + '    </script>\n')


def outdated_parts(document, own_contacts, customers, accounts=()):
    """Welche Angaben eines gespeicherten Belegs die Maske anders zeigt, weil sie aus den heutigen Stammdaten kommen – als Bezeichnungen, leer: keine. ``document``: die Zeile
    einer Rechnung, die sich noch bearbeiten lässt, oder eines Angebots. Die Listen sind die der Auswahlfelder: Was dort nicht mehr steht (ein Kontakt, der kein Kunde mehr
    ist, ein Konto, das zur Kasse wurde), zeigt die Maske nicht. Bei der Rechnung dazu, was die Maske selbst einsetzt (Leistungsdatum, Fälligkeit)."""
    def chosen(rows, column):
        return next((row for row in rows if row[0] == document[column]), None)

    customer = chosen(customers, InvoiceCol.CUSTOMER_ID)
    parts = [('Angaben der eigenen Firma', outdated_seller(document, chosen(own_contacts, InvoiceCol.OWN_COMPANY_ID))),
             ('Angaben des Kunden', outdated_buyer(document, customer))]
    if not is_quote(document):
        account = chosen([account for account in accounts if not account[6]], InvoiceCol.BANK_ACCOUNT_ID)
        parts += [('Bankverbindung', outdated_bank(document, account)),
                  ('Leitweg-ID', bool(customer and customer[14]) and customer[14] != (document[InvoiceCol.BUYER_ROUTE_ID] or '')),
                  ('Leistungsdatum', not is_iso_date(document[InvoiceCol.DELIVERY_DATE])),
                  ('Fälligkeit', not is_iso_date(document[InvoiceCol.DUE_DATE]))]
    return [label for label, differs in parts if differs]


def outdated_text(parts):
    return f"Noch nicht gespeichert: {', '.join(parts)}. Bitte einmal speichern, damit das Dokument zeigt, was hier steht." if parts else None


def saved_state_script(outdated=None, button='Speichern'):
    """Der Aufruf am Ende des Skripts der Maske: Der Stand der Felder gilt jetzt als gespeichert. ``outdated``: der Text zu ``outdated_parts``, wenn ein Dokument darauf warten soll;
    ``button``: die Beschriftung des Knopfs, der hier speichert."""
    return 'docRemember(' + script_json({
        'unsaved': f'Es gibt Änderungen, die noch nicht gespeichert sind. Bitte erst „{button}“ – oder „Abbrechen“, um sie zu verwerfen.', 'outdated': outdated}) + ');'


# Stornieren (db/invoice_storno.py): Rückfrage mit Stornodatum; eine Stornorechnung lässt sich nicht kopieren
STORNO_DATE_ERROR = 'Bitte ein Stornodatum angeben, das weder vor dem Rechnungsdatum noch in der Zukunft liegt.'
STORNO_COPY_MESSAGE = 'Eine Stornorechnung lässt sich nicht kopieren.'


def cancel_question(number):
    return (f'Rechnung {number} stornieren? Es entsteht eine Stornorechnung mit eigener Nummer, die dem Kunden '
            'zugehen muss. Das lässt sich nicht rückgängig machen.')


def reissue_question(number):
    """Rückfrage zu „Stornieren und neu ausstellen“: Stornorechnung und Entwurf der neuen Rechnung."""
    return (f'Rechnung {number} stornieren und neu ausstellen? Es entsteht eine Stornorechnung mit eigener Nummer, '
            'die dem Kunden zugehen muss, und ein Entwurf einer neuen Rechnung mit den Angaben dieser Rechnung. '
            'Das Stornieren lässt sich nicht rückgängig machen.')


def new_draft_question(number):
    """Rückfrage zu „Neu ausstellen“ an einer stornierten Rechnung mit Stornorechnung: der Entwurf der neuen Rechnung."""
    return (f'Zur stornierten Rechnung {number} einen neuen Entwurf anlegen? Er übernimmt Kunde und Positionen, '
            'bekommt eine neue Nummer und das heutige Datum. Beim Versenden gehen die Zahlungen der stornierten '
            'Rechnung auf ihn über.')


def late_cancel_question(number):
    """Rückfrage zur nachträglichen Stornorechnung für eine von Hand stornierte Rechnung (Altbestand)."""
    return (f'Zur stornierten Rechnung {number} eine Stornorechnung erstellen? Sie bekommt eine eigene Nummer und muss '
            'dem Kunden zugehen. Steht die Forderung noch in den Büchern, wird sie ausgeglichen. Das lässt sich nicht '
            'rückgängig machen.')


def _address_text(snapshot, separator):
    """Anschrift aus ``buyer_snapshot``-Feldern als Text (Firma oder Name, Straße, PLZ Ort, Land
    außerhalb Deutschlands), getrennt durch ``separator``."""
    place = f"{snapshot.get('buyer_postal_code') or ''} {snapshot.get('buyer_city') or ''}".strip()
    country = snapshot.get('buyer_country') or 'DE'
    parts = [snapshot.get('buyer_company') or snapshot.get('buyer_name') or '',
             snapshot.get('buyer_street') or '', place, country if country != 'DE' else '']
    return separator.join(part for part in parts if part)


# Stornieren: Rückfrage mit Stornodatum (appConfirm mit Datumsfeld), dann POST /invoice/cancel und weiter auf die
# Seite der Stornorechnung – mit `reissue` („Stornieren und neu ausstellen“) auf die des Entwurfs der neuen Rechnung.
# Die Platzhalter ersetzt `script_json` (Rechnungsnummer und Datum stehen nie als Markup da).
_CANCEL_SCRIPT = """// Stornieren: Es entsteht eine Stornorechnung (eigener Beleg); danach öffnet sich ihre Seite
// (mit reissue: die des Entwurfs der neuen Rechnung)
function cancelInvoice(invId, reissue) {
  if (docBlocked()) return;
  appConfirm(reissue ? __REISSUE_QUESTION__ : __QUESTION__, function(day) {
    var request = reissue ? {invoiceId: invId, date: day, reissue: true} : {invoiceId: invId, date: day};
    fetch('/invoice/cancel', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(request)}).then(r => r.json())
    .then(data => {
      if (!data.success) { showMessage('Fehler: ' + (data.error || '?'), 'error'); return; }
      var target = '/invoice?id=' + (data.replacement_id ? data.replacement_id : data.storno_id);
      var note = [data.warning, data.hint].filter(Boolean).join(' ');
      if (note) { showMessage(note, data.warning ? 'warn' : 'info'); setTimeout(function() { window.location.href = target; }, 3500); }
      else { window.location.href = target; }
    })
    .catch(function(err) { showMessage('Fehler: ' + err.message, 'error'); });
  }, __DATE_FIELD__);
}
"""

# Neu ausstellen: Zur stornierten Rechnung (mit Stornorechnung) entsteht der Entwurf einer neuen Rechnung
# (POST /invoice/reissue); danach öffnet sich seine Seite.
_REISSUE_SCRIPT = """// Neu ausstellen: Es entsteht der Entwurf einer neuen Rechnung; danach öffnet sich seine Seite
function reissueInvoice(invId) {
  appConfirm(__QUESTION__, function() {
    fetch('/invoice/reissue', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({invoiceId: invId})}).then(r => r.json())
    .then(data => {
      if (!data.success) { showMessage('Fehler: ' + (data.error || '?'), 'error'); return; }
      window.location.href = '/invoice?id=' + data.replacement_id;
    })
    .catch(function(err) { showMessage('Fehler: ' + err.message, 'error'); });
  });
}
"""


# ── Skonto beim Zuordnen einer Zahlung (seit 2.9.0) ──────────────────────────
# Das Häkchen „Rest als Skonto ausbuchen“ steht an drei Stellen (Rechnungsseite je Kandidat, Buchungsmaske, und – als Knopf „Mit Skonto zuordnen“ – im Kasten der Seite Buchungen):
# Zugeordnet wird mit Skonto nur auf diesen Klick, nie ohne, und nichts ist vorgewählt (das Häkchen ist beim Laden nie angehakt, ``autocomplete="off"`` hält auch den Browser davon ab,
# einen alten Stand wiederherzustellen). Es erscheint nur, wo der Rest nach der Zahlung (offen − Zahlung) größer 0 und höchstens das Skonto der Rechnung ist; der Server prüft dasselbe
# noch einmal (``Database.assign_invoice_payment(…, skonto=True)``) und bleibt maßgeblich. Die Frist wird gezeigt, nie erzwungen.
SKONTO_EXPIRED = ' (Frist abgelaufen)'
SKONTO_CHECK_TITLE = 'Der Rest der Rechnung nach dieser Zahlung wird als Skonto ausgebucht – nichts geschieht ohne dieses Häkchen.'


def skonto_check_html(row_id, box_id, rest_id, name='', data=''):
    """Das Häkchen „Rest … als Skonto ausbuchen“ als versteckte Zeile (``hidden``: Das Skript zeigt sie, wenn der Rest passt, und nimmt den Haken beim Verstecken zurück). ``row_id``, ``box_id``
    und ``rest_id``: die ``id`` der Zeile, des Kästchens und der Stelle für den Betrag – feste Texte oder mit einer Zahl gebaut, nie ein Wert aus der Datenbank; ``name``: ein Formularfeld
    (``skonto`` mit dem Wert ``1``: die Buchungsmaske), sonst keines (die Rechnungsseite schickt es per ``fetch``); ``data``: fertige ``data-``-Attribute der Zeile."""
    field = ' name="skonto" value="1"' if name else ''
    return (f'<div id="{row_id}"{data} hidden><label class="hint" title="{_html.escape(SKONTO_CHECK_TITLE, quote=True)}">'
            f'<input type="checkbox" id="{box_id}"{field} autocomplete="off"> Rest <span id="{rest_id}"></span> als Skonto ausbuchen</label></div>')


# Die Bausteine der beiden Skripte: Beträge in ganzen Cent (aus den ``data-``-Attributen im Punkt-Format und aus dem Betragsfeld), nur ``var`` und ``function`` (Präfix ``sko``), gesetzt wird
# nur über ``textContent``/``hidden``/``checked``. ``skoRest`` ist die EINE Regel: Rest nach der Zahlung, wenn er größer 0 und höchstens das Skonto ist, sonst 0.
SKONTO_JS = """// Skonto: Beträge in ganzen Cent. skoRest: der Rest nach der Zahlung (offen minus Zahlung), wenn er größer 0 und höchstens das Skonto ist – sonst 0
function skoCents(text) {
  var value = parseFloat(text);
  return isNaN(value) ? 0 : Math.round(value * 100);
}
function skoEuro(cents) {
  var abs = Math.abs(cents), whole = String(Math.floor(abs / 100)), fraction = ('0' + (abs % 100)).slice(-2), grouped = '';
  while (whole.length > 3) { grouped = '.' + whole.slice(-3) + grouped; whole = whole.slice(0, -3); }
  return (cents < 0 ? '-' : '') + whole + grouped + ',' + fraction + ' €';
}
function skoRest(open, limit, amount) {
  var paid = Math.min(open, amount), rest = open - paid;
  return paid > 0 && rest > 0 && rest <= limit ? rest : 0;
}
function skoShow(row, box, label, rest) {
  row.hidden = rest <= 0;
  if (rest <= 0) { box.checked = false; }
  label.textContent = rest > 0 ? skoEuro(rest) : '';
}
"""

# Rechnungsseite: je Kandidat der Zeile „Vorhandene Buchung verknüpfen“ ein Häkchen (``paySkonto_<ID der Bewegung>``). Die Werte stehen als ``data-``-Attribute: am Absatz mit der Frist
# (``paySkontoInfo``: ``data-open`` der offene Betrag, ``data-limit`` das Skonto, Euro im Punkt-Format) und an der Zeile des Häkchens (``data-free``: der freie Rest der Bewegung – der
# Betrag der Zahlung ist höchstens er, wie beim Zuordnen). ``SKO_ROWS``: die IDs der Bewegungen (``script_json``).
SKONTO_INVOICE_JS = """function skoInvoiceRow(id) {
  var info = document.getElementById('paySkontoInfo'), row = document.getElementById('paySkontoRow_' + id);
  var box = document.getElementById('paySkonto_' + id), input = document.getElementById('payAmount_' + id);
  var label = document.getElementById('paySkontoRest_' + id);
  if (!info || !row || !box || !input || !label) { return; }
  var paid = Math.min(skoCents(input.value), skoCents(row.getAttribute('data-free')));
  skoShow(row, box, label, skoRest(skoCents(info.getAttribute('data-open')), skoCents(info.getAttribute('data-limit')), paid));
}
function skoInvoiceInit() {
  for (var i = 0; i < SKO_ROWS.length; i++) { skoInvoiceRow(SKO_ROWS[i]); }
}
"""


def _skonto_info_html(offer, invoice_date, open_due, today_iso):
    """Die Zeile über der Liste „Vorhandene Buchung verknüpfen“: was die Rechnung an Skonto vorsieht – ``Skonto: 2 % = 2,38 € bis 10.03.2025``, nach der Frist mit dem Zusatz „(Frist abgelaufen)“
    (kein Verbot) – oder, wenn sie Bedingungen trägt, aber kein Skonto zulässt (eine Gruppe oder ein Kopfsatz ohne Skonto-Konto, ein Erlöskonto der Stammdaten, das selbst ein Skonto-Konto ist, Positionen, die nicht zu den Summen passen), der feste Satz der Ablehnung. Ohne Bedingungen (oder mit einem
    Skonto von 0,00 €) steht nichts da. ``offer``: ``Database.skonto_offer``; ``invoice_date``: ``Invoices.InvoiceDate`` (ISO-Text); ``open_due``: der offene Betrag (Euro); ``today_iso``: heute.
    Der Absatz einer Rechnung mit Skonto trägt die Werte für das Skript (``paySkontoInfo``, ``data-open``, ``data-limit``: Euro im Punkt-Format). Jeder Wert ist maskiert.
    Returns ``(HTML, buchbar)``: ``buchbar``, wenn der Absatz mit den Werten dasteht – nur dann bekommt jeder Kandidat sein Häkchen."""
    if offer is None or offer.error == SKONTO_NO_TERMS or (offer.error is None and not offer.limit):
        return '', False
    if offer.error is not None:
        return f'        <p class="hint">{_html.escape(offer.error)}</p>\n', False
    percent = f'{offer.percent.normalize():f}'.replace('.', ',')
    text = f'Skonto: {percent} % = {fmt_eur(from_minor(offer.limit))}'
    try:
        until = skonto_until(datetime.date.fromisoformat(str(invoice_date)), offer.days)
    except ValueError:
        until = None
    if until is not None:
        text += f' bis {until.strftime("%d.%m.%Y")}'
        if until.isoformat() < today_iso:
            text += SKONTO_EXPIRED
    return (f'        <p class="hint" id="paySkontoInfo" data-open="{format_plain(round_minor(to_minor(open_due), 2))}" '
            f'data-limit="{format_plain(offer.limit)}">{_html.escape(text)}</p>\n'), True


def delete_question(sent_before):
    return f'{DELETE_DRAFT_QUESTION} {DELETE_SENT_BEFORE_NOTE}' if sent_before else DELETE_DRAFT_QUESTION


def normalize_status(status):
    """Alt-Wert 'partial' (vor todo #2 geschrieben) auf den Kanon abbilden."""
    return 'partial_payment' if status == 'partial' else status


def _revenue_coa_select(db, tax_rate, selected=None, field_id='revenueCoa'):
    """Das Auswahlfeld „Erlöskonto“ (``revenue_coa_id``, Pflichtfeld) mit den wählbaren Erlöskonten
    (``Database.payment_revenue_choices``: ohne die Skonto-Konten). Vorgewählt ist ``selected`` (wenn es ein wählbares Erlöskonto ist), sonst der
    Vorschlag ``Database.suggest_revenue_coa`` – eine Vorauswahl, keine Entscheidung; ohne beides steht „bitte wählen“
    da. Alle Werte sind maskiert. ``field_id``: das ``id`` des Felds – eine Seite trägt mehrere Auswahlen (Zahlung, Neuaufbau
    der Zuordnung), jede mit eigener ID."""
    accounts = db.payment_revenue_choices()
    if selected not in {coa_id for coa_id, _number, _name in accounts}:
        selected = db.suggest_revenue_coa(tax_rate) if tax_rate is not None else None
    options = '<option value="">— bitte wählen —</option>'
    for coa_id, number, name in accounts:
        mark = ' selected' if coa_id == selected else ''
        label = _html.escape(f'{number} {name}')
        options += f'<option value="{int(coa_id)}"{mark}>{label}</option>'
    return f'<select name="revenue_coa_id" id="{_html.escape(field_id, quote=True)}" required>{options}</select>'


def revenue_coa_choice(db, tax_rate, selected=None, teaches=True, mixed=False, entry=False):
    """Pflichtfeld „Erlöskonto“ für eine Rechnungszahlung – nur, wenn für den Steuersatz der
    Rechnung kein Erlöskonto hinterlegt ist (``Database.revenue_coa_choice_needed``, z. B. 5 %
    oder 16 %), sonst ``None``: Dann ergibt sich die Kontierung aus der Rechnung.

    Returns ``(select_html, hint_html)`` (Auswahl: ``_revenue_coa_select``). ``teaches``: Die Wahl einer Zahlung gilt
    künftig als Vorgabe für diesen Steuersatz (so lernt ``resolve_revenue_coa``) – der Hinweis sagt es; die Wahl einer
    Erstattung lehrt nichts (``teaches=False``, die Sätze einer Erstattung zählen nicht). Alle Werte sind maskiert.

    ``mixed``: Die Rechnung trägt einen Steuersatz je Position (``Invoices.MixedTaxRates``). Dann gibt es nie eine Auswahl (immer ``None``): Ihr
    Kopfsatz ist nur ein Platzhalter, und jeder Satz hat sein Erlöskonto – fehlt eines, lehnt die Zahlung mit einem festen Satz ab
    (``MIXED_NO_REVENUE_COA``), ein Konto wählen lässt sich nicht.

    ``entry``: Die Rechnung trägt ein Erlöskonto aus den Stammdaten (``Database.invoice_entry_accounts``, die Momentaufnahme eines Steuersatzes, 2.8.0). Dann
    gilt dieses Konto, und es gibt nie eine Auswahl (immer ``None``): Eine Wahl widerspräche dem Konto, das die Rechnung beim Versenden zugesichert hat."""
    if mixed or entry or tax_rate is None or not db.revenue_coa_choice_needed(tax_rate):
        return None
    percent = tax_rate * 100 if tax_rate <= 1 else tax_rate
    percent_text = f'{percent:g}'.replace('.', ',')
    hint = f'Für {percent_text} % ist kein Erlöskonto hinterlegt.'
    if teaches:
        hint += ' Die Wahl gilt künftig als Vorgabe für diesen Steuersatz.'
    return _revenue_coa_select(db, tax_rate, selected), _html.escape(hint)


# Erstattung auf der Seite der Stornorechnung (Database.assign_storno_refund) und Auszahlung auf der einer Rechnung mit negativem Betrag (Database.assign_payout): Rückfrage beim
# Entfernen und das Skript, das zuordnet und entfernt. Es nutzt die Routen der Zahlungen (/invoice/link-payment, /invoice/delete-payment); die Platzhalter
# ersetzt der Aufrufer (Rechnungs-ID als Ganzzahl, Rückfrage über script_json, das Wort).
REFUND_CONFIRM_QUESTION = ('Erstattung wirklich entfernen? Die von der App dafür angelegten Buchungssätze werden mit '
                           'entfernt; das Guthaben des Kunden steht danach wieder aus.')
PAYOUT_CONFIRM_QUESTION = 'Auszahlung wirklich entfernen? Die von der App dafür angelegten Buchungssätze werden mit entfernt; der Betrag steht danach wieder aus.'
PAYMENT_CONFIRM_QUESTION = ('Zahlungsverknüpfung wirklich entfernen? Die von der App dafür angelegten Buchungssätze werden mit entfernt. Die Bankbewegung bleibt; was sie von dieser '
                            'Rechnung trägt (etwa die Beleg-Nr.), wird wieder leer.')

_REFUND_SCRIPT = """    <script>
        // Das gewählte Erlöskonto ('' = es gibt kein Feld: die Kontierung ergibt sich aus den Zahlungen; null = Feld
        // ohne Wahl, der Nutzer wurde darauf hingewiesen)
        function revenueCoaChoice() {
            const field = document.getElementById('revenueCoa');
            if (!field) return '';
            if (!field.value) {
                showMessage('Bitte ein Erlöskonto wählen.', 'error');
                return null;
            }
            return field.value;
        }
        // Eine ausgehende Bankbewegung diesem Beleg zuordnen
        function linkRefund(bookingId, button) {
            const amount = parseFloat(document.getElementById('refundAmount_' + bookingId).value);
            if (!amount || amount <= 0) {
                showMessage('Betrag muss größer 0 sein.', 'error');
                return;
            }
            const coa = revenueCoaChoice();
            if (coa === null) return;
            const payload = {invoice_id: __INVOICE_ID__, transaction_id: bookingId, amount_paid: amount};
            if (coa) payload.revenue_coa_id = parseInt(coa, 10);
            button.disabled = true;   // ein Doppelklick ordnet nicht doppelt zu
            fetch('/invoice/link-payment', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(payload)
            })
            .then(r => r.json())
            .then(data => {
                if (data.success) { location.reload(); }
                else {
                    button.disabled = false;
                    showMessage('Fehler: ' + (data.error || 'Unbekannt'), 'error');
                }
            })
            .catch(error => {
                button.disabled = false;
                showMessage('Fehler: ' + appErrorText(error, 'Die __WORD__ konnte nicht zugeordnet werden.'), 'error');
            });
        }
        function deleteRefund(paymentId) {
            showConfirm(__CONFIRM__, function() {
                fetch('/invoice/delete-payment', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({payment_id: paymentId})
                })
                .then(r => r.json())
                .then(data => {
                    if (data.success) { location.reload(); }
                    else { showMessage('Fehler: ' + (data.error || 'Unbekannt'), 'error'); }
                })
                .catch(error => { showMessage('Fehler: ' + appErrorText(error, 'Die __WORD__ wurde nicht entfernt.'), 'error'); });
            });
        }
    </script>
"""

# Wie viele freie Bankbewegungen eine Rechnung zum Zuordnen anbietet: gleich, und mit ``&movements=all`` höchstens. Vorn stehen die mit genau dem offenen Betrag, dann die des Kunden,
# dann die jüngsten (``Database.get_unallocated_bank_bookings``, ``get_unallocated_outgoing_bookings``)
MOVEMENTS_SHOWN = 20
MOVEMENTS_ALL = 1000


def _offered_movements(found, linked, all_movements, first=()):
    """Die freien Bewegungen für die Tabelle und ob es weitere gibt: ``first`` (die Vorschläge), dann ``found(limit)`` ohne die schon zugeordneten (``linked``) – zusammen höchstens
    ``MOVEMENTS_SHOWN`` bzw. mit ``all_movements`` ``MOVEMENTS_ALL``."""
    limit = MOVEMENTS_ALL if all_movements else MOVEMENTS_SHOWN
    known = set(linked) | {row[0] for row in first}
    rows = list(first) + [row for row in found(limit + 1 + len(known)) if row[0] not in known]
    return rows[:limit], len(rows) > limit


def _more_movements_html(invoice_id, all_movements):
    """Der Satz unter der Tabelle, wenn sie nicht alle freien Bewegungen zeigt – mit dem Weg zu den übrigen."""
    way = ('Ist der Kunde an der Bankbewegung eingetragen, steht sie hier vorn.' if all_movements
           else f'<a href="/invoice/edit?id={int(invoice_id)}&amp;movements=all#movements">Alle anzeigen</a>')
    return f'        <p class="hint">Es gibt weitere freie Bankbewegungen. {way}</p>\n'


# Die Worte des Kastens „Geld an den Kunden“ (``_outgoing_box_html``): der Name der Zuordnung, die Spalte mit dem Betrag, die Überschrift der zugeordneten und die Rückfrage beim Entfernen
_BoxWords = namedtuple('_BoxWords', 'word verb assigned confirm')
_REFUND_WORDS = _BoxWords('Erstattung', 'Erstatten', 'Zugeordnete Erstattungen', REFUND_CONFIRM_QUESTION)
_PAYOUT_WORDS = _BoxWords('Auszahlung', 'Auszahlen', 'Zugeordnete Auszahlungen', PAYOUT_CONFIRM_QUESTION)


def _refund_box_html(db, invoice_id, invoice, refunds, credit, all_movements=False):
    """Kasten der Stornorechnung zu ihren Zahlungen: Solange das Guthaben des Kunden offen ist (``credit`` > 0) oder es
    Erstattungen gibt, der Kasten „Erstattung“ (``Database.assign_storno_refund``, ``_outgoing_box_html``).
    Sonst nur der Hinweis, dass einer Stornorechnung keine Zahlung zugeordnet wird. ``invoice``: ihre Zeile, ``refunds``:
    ihre Zuordnungen (``Database.get_invoice_payments``), ``credit``: das Guthaben (Euro, ``Database.get_storno_credit``), ``all_movements``: siehe ``_offered_movements``."""
    credit = credit or 0
    if credit <= 0 and not refunds:
        return ('    <div class="rectRounded no-pdf"><h3>Zahlungsverknüpfungen</h3>\n'
                '        <p class="hint">Einer Stornorechnung lässt sich keine Zahlung zuordnen.</p>\n    </div>\n')
    choice = None
    if credit > 0:
        # Erlöskonto zu wählen: für den Steuersatz ist keines hinterlegt (die Wahl lehrt nichts), oder die Zahlungen liegen auf
        # verschiedenen Erlöskonten – dann sagt der Satz, warum. Bei einem Steuersatz je Position (Kennzeichen der Stornorechnung)
        # gibt es nie eine Wahl: Das Erlöskonto je Satz ist das der Zahlungen (``refund_revenue_coas_differ`` ist dort immer falsch)
        choice = _outgoing_revenue_choice(db, invoice_id, invoice)
        if db.refund_revenue_coas_differ(invoice_id):
            choice = (_revenue_coa_select(db, invoice[35]), _html.escape(MIXED_REVENUE_MESSAGE))
    return _outgoing_box_html(db, invoice_id, invoice, _REFUND_WORDS, refunds, credit, choice,
                              '        <p class="hint">Das Guthaben ist vollständig erstattet.</p>\n' if credit == 0 else '', all_movements)


def _payout_box_html(db, invoice_id, invoice, payouts, status, all_movements=False):
    """Kasten „Auszahlung“ einer Rechnung mit negativem Betrag (``Database.assign_payout``, ``_outgoing_box_html``) – statt der Zahlungsverknüpfungen: Eine Zahlung lässt sich ihr nicht
    zuordnen. ``status``: ihr Status; angeboten werden Bewegungen wie bei einer Zahlung ab „versendet“ und solange etwas offen ist. Die übrigen Angaben wie bei ``_refund_box_html``."""
    due = -(invoice[InvoiceCol.AMOUNT_DUE] if invoice[InvoiceCol.AMOUNT_DUE] is not None else invoice[InvoiceCol.SUM_GROSS] or 0)
    open_amount = due if status in PAYABLE_STATUSES and due > 0 else 0
    if open_amount:
        note = f'Noch auszuzahlen: {fmt_eur(due)}'
    elif status in ('draft', 'finalized'):
        note = 'Eine Auszahlung lässt sich erst zuordnen, wenn die Rechnung versendet ist.'
    elif payouts and due <= 0:
        note = 'Vollständig ausgezahlt.'
    else:
        note = '' if payouts else 'Keine Auszahlung zugeordnet.'
    return _outgoing_box_html(db, invoice_id, invoice, _PAYOUT_WORDS, payouts, open_amount, _outgoing_revenue_choice(db, invoice_id, invoice) if open_amount else None,
                              f'        <p class="hint">{_html.escape(note)}</p>\n' if note else '', all_movements)


def _outgoing_revenue_choice(db, invoice_id, invoice):
    """Die Wahl des Erlöskontos (``revenue_coa_choice``), wenn Geld an den Kunden geht: Sie lehrt nichts."""
    return revenue_coa_choice(db, invoice[35], teaches=False, mixed=has_mixed_rates(invoice[InvoiceCol.MIXED_TAX_RATES]), entry=db.invoice_entry_accounts(invoice_id))


def _outgoing_box_html(db, invoice_id, invoice, words, assigned, open_amount, choice, note, all_movements):
    """Der Kasten für Geld an den Kunden – Erstattung oder Auszahlung (``words``): die Befunde der Prüfliste, ``note`` (fertiges HTML), solange etwas offen ist (``open_amount`` > 0, Euro)
    die ausgehenden Bankbewegungen mit freiem Rest zum Zuordnen (Betrag vorbelegt mit dem kleineren von beiden; ``choice``: Auswahl und Hinweis, wenn der Nutzer das Erlöskonto
    wählt, sonst ``None``), darunter die zugeordneten (``assigned``) mit „Entfernen“. Alle Werte aus der Datenbank sind maskiert; die Seite bleibt sonst schreibgeschützt."""
    h = f'    <div class="rectRounded no-pdf" id="refund_box">\n        <h3>{words.word}</h3>\n'
    findings = db.find_payment_inconsistencies(invoice_id)
    if findings:
        h += ('        <div class="warnColor"><strong>Zahlungszuordnung prüfen:</strong><ul>\n'
              + ''.join(f'            <li>{_html.escape(f["text"])}</li>\n' for f in findings)
              + '        </ul>Alle Rechnungen mit Unstimmigkeiten zeigt die Prüfung unter '
              '<a href="/miscellaneous?check_payments=1">Daten</a>.</div>\n')
    h += note
    if open_amount > 0:
        if choice:
            h += (f'        <p class="hint">{choice[1]}</p>\n'
                  f'        <p><label>Erlöskonto: {choice[0]}</label></p>\n')
        linked = {row[2] for row in assigned}
        candidates, more = _offered_movements(lambda limit: db.get_unallocated_outgoing_bookings(invoice[13], limit=limit, amount=open_amount), linked, all_movements)
        if candidates:
            h += (f'        <h4 id="movements">Ausgehende Bankbewegung als {words.word} zuordnen</h4>\n'
                  '        <table class="refundTable">\n'
                  '            <tr><th>Datum</th><th>Empfänger/Auftragg.</th><th class="num">Betrag</th>'
                  f'<th class="num">Frei</th><th class="num">{words.verb}</th><th></th></tr>\n')
            for b_id, b_date, b_recipient, _contact, b_amount, b_free in candidates:
                match_mark = ' ✓' if b_free == open_amount else ''
                h += ('            <tr><td>%s</td><td>%s</td><td class="num">%s</td><td class="num">%s</td>'
                      '<td class="num"><input type="number" step="0.01" min="0.01" class="noButtons" '
                      'id="refundAmount_%d" value="%s"></td>'
                      '<td><button onclick="linkRefund(%d, this)" class="coloredButton btn-sm bg-blue">'
                      'Als %s zuordnen</button></td></tr>\n'
                      % (_html.escape(str(b_date or '–')), _html.escape(str(b_recipient or '')),
                         _html.escape(fmt_eur(b_amount)), _html.escape(fmt_eur(b_free) + match_mark), int(b_id),
                         format_plain(to_minor(min(open_amount, b_free))), int(b_id), words.word))
            h += '        </table>\n' + (_more_movements_html(invoice_id, all_movements) if more else '')
        else:
            h += ('        <p class="hint">Es gibt keine ausgehende Bankbewegung mit freiem Rest, die sich als '
                  f'{words.word} zuordnen ließe.</p>\n')
    if assigned:
        h += (f'        <h4>{words.assigned}</h4>\n'
              '        <table class="refundTable">\n'
              '            <tr><th>Datum</th><th>Buchung</th><th class="num">Betrag</th><th></th></tr>\n')
        for payment_id, _invoice, booking_id, amount, pay_date, _notes, booking_ref in assigned:
            h += ('            <tr><td>%s</td><td><a href="/transactions/edit?id=%d">#%d %s</a></td>'
                  '<td class="num">%s</td><td><a href="javascript:void(0);" onclick="deleteRefund(%d)" '
                  'class="action-icon delete-icon">&#10005; Entfernen</a></td></tr>\n'
                  % (_html.escape(str(pay_date or '–')), int(booking_id), int(booking_id),
                     _html.escape(str(booking_ref or '')), _html.escape(fmt_eur(amount)), int(payment_id)))
        h += '        </table>\n'
    h += '    </div>\n'
    return h + _REFUND_SCRIPT.replace('__INVOICE_ID__', str(int(invoice_id))).replace(
        '__CONFIRM__', script_json(words.confirm)).replace('__WORD__', words.word)


# Zuordnung neu aufbauen (Database.rebuild_invoice_payments, POST /invoice/rebuild-payments): Probelauf, Plan ansehen, bestätigen.
# Die Rückfrage ist fest; das Skript bekommt sie über script_json (Platzhalter __CONFIRM__).
REBUILD_CONFIRM_QUESTION = ('Zuordnung jetzt neu aufbauen? Es geschieht genau das, was der Probelauf zeigt; hat sich der Bestand '
                            'inzwischen geändert, wird abgelehnt.')

# Nur var und function, nie innerHTML: Jeder Wert der Antwort (Texte der Sätze, Befunde) wird als Text eingesetzt (textContent) –
# ein Verwendungszweck mit Markup bleibt Text. Die Prüfsumme des gezeichneten Plans steht am Kasten (data-check) und geht mit der
# Ausführung zurück; jede Zeichnung ersetzt sie, ein Plan ohne Aktionen bekommt keinen Knopf zum Ausführen. Der Hinweis zu EÜR und
# Umsatzsteuer (plan.warning) steht nur, wenn der Plan neue Buchungssätze enthält; der Knopf immer, wenn es Aktionen gibt.
_REBUILD_SCRIPT = """// Zuordnung neu aufbauen: Probelauf (ändert nichts), Plan ansehen, dann bestätigen
function rebuildElement(tag, text, className) {
  var node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}
function rebuildList(texts) {
  var list = rebuildElement('ul');
  texts.forEach(function(text) { list.appendChild(rebuildElement('li', text)); });
  return list;
}
function rebuildTable(titles, lines, numeric) {
  var table = rebuildElement('table', null, 'refundTable');
  var head = rebuildElement('tr');
  titles.forEach(function(title, column) { head.appendChild(rebuildElement('th', title, numeric.indexOf(column) >= 0 ? 'num' : '')); });
  table.appendChild(head);
  lines.forEach(function(cells) {
    var line = rebuildElement('tr');
    cells.forEach(function(cell, column) { line.appendChild(rebuildElement('td', cell, numeric.indexOf(column) >= 0 ? 'num' : '')); });
    table.appendChild(line);
  });
  return table;
}
function renderRebuild(plan, invId) {
  var box = document.getElementById('rebuildPreview');
  box.textContent = '';
  box.setAttribute('data-check', plan.check);
  box.appendChild(rebuildElement('h4', 'Probelauf \\u2013 es wurde nichts ge\\u00e4ndert'));
  if (plan.nothingToDo) box.appendChild(rebuildElement('p', 'Es gibt nichts, was sich automatisch neu aufbauen l\\u00e4sst.'));
  else box.appendChild(rebuildList(plan.actions.map(function(action) { return action.text; })));
  if (plan.rows.length) {
    box.appendChild(rebuildElement('h4', 'Neue Buchungss\\u00e4tze'));
    box.appendChild(rebuildTable(['Datum', 'Konto', 'Gegenkonto', 'Betrag', 'Steuer', 'Text', 'in der E\\u00dcR'],
      plan.rows.map(function(row) { return [row.date, row.account, row.counterAccount, row.amount, row.tax, row.text, row.euer ? 'ja' : '\\u2013']; }), [3, 4]));
  }
  if (plan.euer.length) {
    box.appendChild(rebuildElement('h4', 'Wirkung auf die E\\u00dcR'));
    box.appendChild(rebuildTable(['Datum', 'Erl\\u00f6skonto', 'netto', 'Umsatzsteuer'],
      plan.euer.map(function(effect) { return [effect.date, effect.account, effect.net, effect.tax]; }), [2, 3]));
  }
  var invoice = plan.invoice;
  box.appendChild(rebuildElement('p', 'Offen: ' + invoice.dueBefore + ' \\u2192 ' + invoice.dueAfter + ', Status: ' + invoice.statusBefore
    + (invoice.statusAfter !== invoice.statusBefore ? ' \\u2192 ' + invoice.statusAfter : '')));
  if (plan.skipped.length) {
    box.appendChild(rebuildElement('h4', 'Nicht automatisch'));
    box.appendChild(rebuildList(plan.skipped));
  }
  if (plan.remaining.length) {
    box.appendChild(rebuildElement('h4', 'Danach meldet die Pr\\u00fcfung weiterhin'));
    box.appendChild(rebuildList(plan.remaining));
  }
  if (!plan.nothingToDo) {
    if (plan.rows.length) box.appendChild(rebuildElement('p', plan.warning, 'warnColor'));
    var button = rebuildElement('button', 'Neu aufbauen', 'coloredButton btn-sm bg-green');
    button.setAttribute('type', 'button');
    button.addEventListener('click', function() { appConfirm(__CONFIRM__, function() { rebuildPayments(invId, true); }); });
    box.appendChild(button);
  }
}
function rebuildPayments(invId, execute) {
  var box = document.getElementById('rebuildPreview');
  var request = {invoiceId: invId, execute: !!execute};
  var coa = document.getElementById('rebuildRevenueCoa');
  if (coa && coa.value) request.revenueCoaId = Number(coa.value);
  if (execute) request.check = box.getAttribute('data-check');
  fetch('/invoice/rebuild-payments', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(request)})
    .then(function(response) { return response.json().then(function(data) { return {status: response.status, data: data}; }); })
    .then(function(answer) {
      var data = answer.data;
      if (data.executed) {
        showMessage(data.message, 'info');
        setTimeout(function() { location.reload(); }, 1500);
        return;
      }
      if (data.plan) renderRebuild(data.plan, invId);
      if (data.success) return;
      if (data.needsRevenueCoa) showMessage(data.error, 'error');
      else if (answer.status === 409) showMessage(data.error, 'warn');
      else showMessage('Fehler: ' + (data.error || '?'), 'error');
    })
    .catch(function(err) { showMessage('Fehler: ' + err.message, 'error'); });
}
"""


def _rebuild_box_html(db, invoice_id, tax_rate, mixed=False, entry=False):
    """Der Neuaufbau der Zuordnung unter der Befundliste einer Rechnung (``Database.rebuild_invoice_payments``): der Knopf für den
    Probelauf, der Kasten für den Plan (ihn zeichnet das Skript) und – nur wenn für den Steuersatz kein Erlöskonto hinterlegt ist
    (die Reparatur legt nie eines an) – die Auswahl des Erlöskontos. Das Feld hat eine eigene ID (``rebuildRevenueCoa``): Die
    Zahlung („Verknüpfen“) trägt ihre eigene Auswahl. Die ID der Rechnung steht als Ganzzahl, sonst kein Wert aus der Datenbank.

    ``mixed``: Die Rechnung trägt einen Steuersatz je Position (``Invoices.MixedTaxRates``). Dann gibt es nie eine Auswahl: Ihr Kopfsatz ist nur
    ein Platzhalter, und der Neuaufbau rechnet für sie nur den offenen Betrag neu – er braucht kein Erlöskonto. ``entry``: Die Rechnung trägt ein
    Erlöskonto aus den Stammdaten (``Database.invoice_entry_accounts``): ebenso – der Neuaufbau rechnet nur den offenen Betrag neu (Grund ``tax_entry``).
    Eine Rechnung ohne Steuerausweis (§ 19, ``uses_small_business_rule``) zeigt ebenfalls nie eine Auswahl: Ihr Erlöskonto hängt am Datum der Bankbewegung jeder Zuordnung
    (4185 bis 2025, 4184 ab 2026), eine Wahl hinge vom heutigen Datum ab und bliebe wirkungslos – fehlt ein Konto, bleibt die Zuordnung mit festem Grund liegen."""
    h = ''
    if not mixed and not entry and not uses_small_business_rule(tax_rate) and db.resolve_revenue_coa(tax_rate, create=False) is None:
        h += ('        <p class="hint">Für den Neuaufbau ist kein Erlöskonto hinterlegt – bitte wählen.</p>\n'
              f'        <p><label>Erlöskonto: {_revenue_coa_select(db, tax_rate, field_id="rebuildRevenueCoa")}</label></p>\n')
    return h + ('        <p><button type="button" class="coloredButton btn-sm bg-blue" '
                f'onclick="rebuildPayments({int(invoice_id)}, false)">Zuordnung prüfen und neu aufbauen &hellip;</button></p>\n'
                '        <div id="rebuildPreview" class="no-pdf"></div>\n')


def document_submenu(active):
    """Gemeinsames Header2-Submenü für Rechnung / Angebot / Mahnwesen.

    active: 'invoice' | 'quote' | 'reminders'
    """
    def part(href, label, key):
        if key == active:
            return f'<span class="activePage">{label}</span>'
        return f'<a href="{href}">{label}</a>'
    return ' | '.join([
        part('/invoice', 'Rechnungen', 'invoice'),
        part('/quote', 'Angebote', 'quote'),
        part('/invoice/reminders', 'Mahnwesen', 'reminders'),
    ])


def PageInvoice(db: Database, filters: dict = None, invoice_id=None, copy_from=None, err=None, all_movements=False):
    """Generate invoice list page with search and filter

    copy_from: ID einer Quellrechnung – das Formular öffnet sich dann als
    neue Rechnung mit deren Inhalten (todo #4).
    err: Grund, warum eine Aktion abgelehnt wurde (z. B. das Löschen einer versendeten Rechnung) –
    Klartext, kommt als Meldung auf die Seite.
    all_movements: alle freien Bankbewegungen zum Zuordnen anbieten (``_offered_movements``).
    """
    filters = filters or {}

    # Eine Stornorechnung lässt sich nicht kopieren: Das Formular bleibt leer, mit Hinweis
    if copy_from and not invoice_id and is_storno_row(db.get_document(copy_from, 'invoice')):
        copy_from, err = None, err or STORNO_COPY_MESSAGE

    # Get filter parameters
    status_filter = filters.get('status', '')
    search_query = filters.get('search', '')
    date_from = filters.get('date_from', '')
    date_to = filters.get('date_to', '')
    
    # Fetch invoices with optional status filter
    if status_filter and status_filter != 'all':
        invoices = db.fetch_invoices(status=status_filter)
    else:
        invoices = db.fetch_invoices()
    
    # Apply additional filters in Python
    if search_query:
        search_lower = search_query.lower()
        invoices = [inv for inv in invoices
                   if search_lower in str(inv[InvoiceCol.NUMBER] or '').lower()
                   or search_lower in str(inv[InvoiceCol.BUYER_COMPANY] or '').lower()
                   or search_lower in str(inv[InvoiceCol.BUYER_NAME] or '').lower()]
    
    if date_from:
        invoices = [inv for inv in invoices if inv[2] >= date_from]  # InvoiceDate
    
    if date_to:
        invoices = [inv for inv in invoices if inv[2] <= date_to]
    
    s = Header1('invoice')

    # Status- und Such-Filter wandern nach Header2; der Zeitraum (Von/Bis + Jahr +
    # Monat) wird zentral in Header3 über period_filter_widget angeboten.
    status_options = {
        'all': 'Alle',
        'draft': 'Entwurf',
        'finalized': 'Abgeschlossen',
        'sent': 'Versendet',
        'paid': 'Bezahlt',
        'cancelled': 'Storniert'
    }

    status_dropdown = '<select id="statusFilter" onchange="applyInvoiceFilters()" data-shown>'
    for value, label in status_options.items():
        selected = 'selected' if status_filter == value or (not status_filter and value == 'all') else ''
        status_dropdown += f'<option value="{value}" {selected}>{label}</option>'
    status_dropdown += '</select>'

    header2_content = (
        '<div class="rowWithObjects">'
        f'<div>{document_submenu("invoice")}</div>'
        f'<div><label>🔍 Suche:</label> <input type="text" id="searchQuery" '
        f'value="{_html.escape(search_query)}" placeholder="RNr. oder Kunde" '
        'onchange="applyInvoiceFilters()" data-shown style="width: 200px;"></div>'
        f'<div><label>Status:</label> {status_dropdown}</div>'
        '</div>'
    )
    s += Header2(header2_content)

    # Header3: zentraler Zeitraum-Filter (erhält Status/Suche/ausgewählte Rechnung)
    s += Header3(period_filter_widget(
        date_from, date_to, '/invoice',
        extra_params={'status': status_filter, 'search': search_query,
                      'id': invoice_id if invoice_id else ''}))

    # Statistics summary
    # Spalten laut Invoices-Schema: 38 = SumGross, 39 = AmountDue, 40 = Status
    def _gross(inv):
        return inv[38] or 0

    def _due(inv):
        return inv[39] if inv[39] is not None else _gross(inv)

    # Stornorechnungen zählen in keiner Summe mit (negative Beträge, kein Rest, keine Zahlung); ihre Zahl steht dabei
    counted = [inv for inv in invoices if not is_storno_row(inv)]
    storno_count = len(invoices) - len(counted)
    total_count = len(counted)
    total_sum = sum(_gross(inv) for inv in counted)
    settled = [inv for inv in counted if inv[40] != 'cancelled']
    skonto_of = db.get_skonto_by_invoice()
    skonto_sum = sum(skonto_of.get(inv[0], 0) for inv in settled)
    paid_sum = sum(_gross(inv) - _due(inv) for inv in settled) - skonto_sum           # was geflossen ist: Skonto erledigt die Rechnung, ist aber kein Geld
    skonto_note = f' | Skonto: {fmt_eur(skonto_sum)}' if skonto_sum else ''
    open_sum = sum(_due(inv) for inv in counted if inv[40] not in ('paid', 'cancelled'))
    storno_note = (f' | Stornorechnungen (nicht mitgezählt): {storno_count}' if storno_count else '')

    s+= '<div class="grid2Cols gridDocForm gridMain"><div class="gridLeftCol" style="order:1">'
    s+= f'''
    <div class="rectRounded">
        <strong>Statistik:</strong> 
        {total_count} Rechnung(en) | 
        Gesamtsumme: {fmt_eur(total_sum)} | 
        Bezahlt: {fmt_eur(paid_sum)}{skonto_note} | 
        Offen: {fmt_eur(open_sum)}{storno_note}
    </div>
    '''
    if not invoices:
        s+= "<p><em>Keine Rechnungen gefunden.</em></p>"
    else:
        s+= '<table class="docList">'
        s+= ('<tr><th>RE-Nr.</th><th>Datum</th><th>Kunde</th><th class="num docWide">Netto</th><th class="num">Brutto</th>'
             '<th>Status</th><th>Aktionen</th></tr>')
        storno_credits = db.get_storno_credits()        # eine Abfrage für die ganze Liste

        for invoice in invoices:
            # invoice: ID=0, InvoiceNumber=1, InvoiceDate=2, OwnCompanyId=3, SellerName=4, SellerCompany=5, ..., CustomerId=13, BuyerName=14, BuyerCompany=15, ..., TaxRate=35, SumNet=36, TaxAmount=37, SumGross=38, AmountDue=39, Status=40, PDFPath=41
            inv_id = invoice[0]
            inv_number = _html.escape(str(invoice[1] or ''))
            inv_date = _html.escape(str(invoice[2] or ''))
            buyer_name = _html.escape(str(invoice[14] or '')[:30])  # BuyerName is now at index 14 (was 13)
            buyer_title = _html.escape(str(invoice[14] or ''), quote=True)      # die Spalte kürzt, der Tooltip nennt den Namen
            sum_net = invoice[36]  # SumNet is at index 36 (was 34)
            sum_gross = invoice[38]  # SumGross is at index 38 (was 36)
            status = normalize_status(invoice[InvoiceCol.STATUS])
            
            # Status color and label from shared module constants; eine Stornorechnung trägt statt des Status
            # (versendet) ihre Kennzeichnung – und, solange der Kunde ein Guthaben aus Zahlungen auf die stornierte
            # Rechnung hat, den Betrag, der noch zu erstatten bleibt
            if is_storno_row(invoice):
                credit = storno_credits.get(inv_id)
                status_color = STORNO_COLOR
                status_label = _html.escape(f'Erstattung offen: {fmt_eur(credit)}' if credit and credit > 0
                                            else STORNO_LABEL)
            else:
                status_color = INVOICE_STATUS_COLORS.get(status, '#888')
                status_label = _html.escape(str(INVOICE_STATUS_LABELS.get(status, status)))
            
            s+= f"<tr>"
            s+= f"<td>{inv_number}</td>"
            s+= f"<td>{inv_date}</td>"
            s+= f'<td class="docName" title="{buyer_title}">{buyer_name}</td>'
            s+= f'<td class="num docWide">{fmt_eur(sum_net)}</td>'
            s+= f'<td class="num"><strong>{fmt_eur(sum_gross)}</strong></td>'
            s+= f'<td class="docStatus" style="color: {status_color};"><strong>{status_label}</strong></td>'
            action_icon  = '&#9998;'    if status == 'draft' else '&#128065;'
            action_title = 'Bearbeiten' if status == 'draft' else 'Ansehen'
            s+= f"<td>"
            # PDF-Symbol laedt nur herunter, was abgelegt ist (todo #3) – gefragt wird dasselbe
            # wie beim Download (geprüfter Pfad mit Fallback auf das Namensschema)
            has_pdf = "true" if stored_invoice_path(db, inv_id, 'pdf', invoice)[0] else "false"
            has_xml = "true" if stored_invoice_path(db, inv_id, 'xml', invoice)[0] else "false"
            pdf_title = 'PDF herunterladen' if has_pdf == "true" else 'Kein PDF vorhanden'
            s+= (f'<a href="javascript:void(0);" onclick="downloadInvoiceDocs({inv_id}, '
                 f'{has_pdf}, {has_xml})" class="action-icon" title="{pdf_title}">&#128196;</a> ')
            s+= f"<a href='/invoice?id={inv_id}' class='action-icon' title='{action_title}'>{action_icon}</a>"
            if status == 'draft':
                sent_before = 'true' if db.was_sent_before(inv_id) else 'false'
                s+= (f' <a href="javascript:void(0);" onclick="deleteInvoiceDraft({int(inv_id)}, {sent_before})" '
                     'class="action-icon delete-icon" title="Entwurf löschen">&#128465;</a>')
            s+= f"</td>"
            s+= f"</tr>"
        
        s+= "</table>"
    
    s+= '''
    <script>
        // Vorhandene Dokumente herunterladen - hier wird nichts neu erzeugt
        // (todo #3). Erzeugt wird im Formular bzw. automatisch beim Versenden.
        function downloadInvoiceDocs(invoiceId, hasPdf, hasXml) {
            if (docOpenBlocked(invoiceId, true)) return;
            if (!hasPdf && !hasXml) {
                appMsg('Kein PDF vorhanden - bitte in der Rechnung erzeugen.', 'error');
                return;
            }
            if (hasPdf) appDownload('/invoice/pdf_download?id=' + invoiceId);
            if (hasXml) appDownload('/invoice/xml_download?id=' + invoiceId);
        }
        
        // Löschen gibt es nur für Entwürfe (POST, nach Rückfrage); war die Rechnung schon einmal versendet,
        // sagt die Rückfrage, was bleibt
        function deleteInvoiceDraft(invoiceId, sentBefore) {
            appConfirmPost('/invoice/delete?id=' + invoiceId,
                           sentBefore ? __DELETE_SENT_BEFORE__ : __DELETE_QUESTION__);
        }

        function applyInvoiceFilters() {
            const dateFrom = document.getElementById('dateFrom').value;
            const dateTo = document.getElementById('dateTo').value;
            const status = document.getElementById('statusFilter').value;
            const search = document.getElementById('searchQuery').value;
            
            // Build query string
            const params = new URLSearchParams();
            if (dateFrom) params.append('date_from', dateFrom);
            if (dateTo) params.append('date_to', dateTo);
            if (status && status !== 'all') params.append('status', status);
            if (search) params.append('search', search);
            
            // Preserve currently selected invoice in grid view
            const currentId = new URLSearchParams(window.location.search).get('id');
            if (currentId) params.append('id', currentId);
            // Reload page with filters
            window.location.href = '/invoice' + (params.toString() ? '?' + params.toString() : '');
        }
        
        function resetInvoiceFilters() {
            window.location.href = '/invoice';
        }
    </script>
    '''.replace('__DELETE_QUESTION__', script_json(DELETE_DRAFT_QUESTION)
                ).replace('__DELETE_SENT_BEFORE__', script_json(delete_question(True)))
    s+= '</div><!-- Ende gridLeftCol -->'
    s+= '<div class="gridRightCol" style="order:2">'
    s+= _invoice_form_html(db, invoice_id, copy_from, all_movements)
    s+= '</div><!-- Ende gridRightCol --></div><!-- Ende grid2Cols -->'
    if err:
        s += ('<script>document.addEventListener("DOMContentLoaded",function(){'
              'appMsg(' + script_json(err) + ',"error");});</script>')
    s+= Footer()
    return s

NO_ACCOUNT_TEXT = 'Es ist kein Bankkonto mit IBAN gewählt – das Dokument nennt dem Kunden kein Konto für die Überweisung.'


def _einvoice_notice(db, invoice, invoice_id):
    """Was der E-Rechnung einer Rechnung fehlt, die sich noch ändern lässt: ``(Zeilen, Rückfrage)``.

    Die Zeile („Für die XRechnung fehlt: …“ – nur wenn ein UBL entstehen soll, und nur, was allein ihm fehlt – und/oder „Für
    die E-Rechnung im PDF fehlt: …“, dazu, was die E-Rechnung anders nennt als das PDF: ``EInvoice.warnings``) steht im Statuskasten und
    ist maskiert; sie ist leer, wenn nichts zu nennen ist. Die
    Rückfrage – ein Text oder ``None`` – stellt „Versenden“ vorher: Das Versenden erzeugt das Dokument, danach ist die
    Rechnung eingefroren. Die Prüfung ist dieselbe wie beim Erzeugen (``einvoice_gaps``) und die Aufteilung auch (keine Angabe
    steht doppelt); scheitert sie, lebt die Seite ohne die Zeile weiter.

    Eine eigene Zeile und ein Satz der Rückfrage nennen das fehlende Bankkonto einer Überweisung: Die EN 16931 verlangt es nicht, aber der
    Kunde wüsste nicht, wohin er zahlen soll."""
    try:
        model = build_einvoice(db, invoice, db.get_invoice_items(invoice_id))
        gaps = einvoice_gaps(model)
    except Exception as e:
        print(f"E-Rechnung {invoice_id}: Prüfung nicht möglich: {e}")
        return '', None
    for_xrechnung = gap_texts(gaps, SCOPE_XRECHNUNG) if wants_xrechnung(invoice) else []
    for_pdf = gap_texts(gaps, SCOPE_EN16931)
    row = ' '.join(part for part in (
        f"Für die XRechnung fehlt: {', '.join(for_xrechnung)}." if for_xrechnung else '',
        f"Für die E-Rechnung im PDF fehlt: {', '.join(for_pdf)}." if for_pdf else '', *model.warnings) if part)
    no_account = (model.payment_means == '58' and model.totals.payable > 0 and not model.iban
                  and IBAN_GAP not in for_xrechnung)
    if not row and not no_account:
        return '', None
    question = ' '.join(part for part in (
        f"Die XRechnung wird nicht erstellt – es fehlt: {', '.join(for_xrechnung)}." if for_xrechnung else '',
        f"Die E-Rechnung im PDF ist unvollständig – es fehlt: {', '.join(for_pdf)}." if for_pdf else '',
        *model.warnings,
        NO_ACCOUNT_TEXT if no_account else '',
        'Trotzdem versenden?') if part)
    return ((f'<tr><td>Bankverbindung:</td><td>{NO_ACCOUNT_TEXT}</td></tr>' if no_account else '')
            + (f'<tr><td>E-Rechnung:</td><td>{_html.escape(row)}</td></tr>' if row else '')), question


def _preview_website(contact):
    """Die Zeile „Web“ in der Vorschau des Fußes (maskiert, mit Zeilenumbruch) – nur, wenn die eigene Firma eine Webseite hat, wie im PDF."""
    site = website_of(contact)
    return f'<span class="footer-label">Web</span> {_html.escape(site)}<br>\n' if site else ''


def _invoice_form_html(db: Database, invoice_id=None, copy_from=None, all_movements=False):
    """Generate invoice form HTML block (no page wrapper).

    copy_from: ID einer Quellrechnung. Deren Inhalte füllen das Formular, es
    bleibt aber eine *neue* Rechnung – frisches Datum, frische Nummer, Entwurf
    (todo #4).
    """
    import datetime
    import json
    current_year = datetime.datetime.now().year
    today_iso = datetime.date.today().isoformat()

    cancel_script = ''           # nur eine versendete Rechnung kann storniert werden (Skript steht hinter dem Formular)
    outdated = None              # was die Maske anders zeigt als gespeichert (nur an einer Rechnung, die sich noch bearbeiten lässt)
    rebuild_script = ''          # das Skript zum Neuaufbau der Zuordnung: nur mit Befund (steht ebenfalls hinter dem Formular)
    # Load existing invoice if invoice_id is provided
    existing_invoice = None
    existing_items = []
    existing_payments = []
    is_copy = bool(copy_from) and not invoice_id
    source_id = invoice_id or (copy_from if is_copy else None)
    if source_id:
        # Nur Rechnungen: die ID eines Angebots zeigt hier kein fremdes Dokument im falschen
        # Formular, sondern das leere Formular für eine neue Rechnung
        loaded_state = db.invoice_state(source_id)          # vor allem, was die Maske anzeigt (``masks.state_field``)
        existing_invoice = db.get_document(source_id, 'invoice')
        if existing_invoice:
            existing_items = db.get_invoice_items(source_id)
            # Zahlungen gehören zur Quellrechnung und werden nicht mitkopiert
            existing_payments = [] if is_copy else db.get_invoice_payments(source_id)
        else:
            is_copy = False

    # Storno-Paar: Die Stornorechnung nennt ihre Ursprungsrechnung, die stornierte Rechnung ihre Stornorechnung
    is_storno = bool(existing_invoice) and not is_copy and is_storno_row(existing_invoice)
    storno_original = db.find_cancelled_invoice(invoice_id) if is_storno else None
    storno_invoice = (db.find_storno_invoice(invoice_id)
                      if existing_invoice and not is_copy and not is_storno else None)
    # Neu ausstellen: Die stornierte Rechnung kennt ihre Ersatzrechnung, die Ersatzrechnung die stornierte Rechnung
    replacement_invoice = db.find_replacement_invoice(invoice_id) if storno_invoice else None
    replaced_invoice = (db.find_replaced_invoice(invoice_id)
                        if existing_invoice and not is_copy and not is_storno else None)
    # Guthaben des Kunden aus Zahlungen auf die stornierte Rechnung (beide Belege des Paares zeigen es)
    storno_credit = db.get_storno_credit(invoice_id) if existing_invoice and not is_copy else None
    storno_refunded = db.get_storno_refunded(invoice_id) if existing_invoice and not is_copy else None
    doc_title = STORNO_LABEL if is_storno else 'Rechnung'

    # Get company data (own contact)
    own_contacts = db.fetch_contacts(contact_type='own')
    own_contact = own_contacts[0] if own_contacts else None
    
    # Get customers for selection
    customers = db.fetch_contacts(contact_type='customer')
    
    # Get bank accounts for selection
    accounts = db.fetch_accounts()
    
    # Get only active articles for selection in invoices
    articles = db.fetch_articles(active_only=True)
    
    # Steuersatz der Quelle (Bearbeiten wie Kopieren): gespeichert als Dezimal
    # (0.19) bzw. 0; Sentinel -1 = kein USt-Ausweis (Kleinunternehmer).
    tax_pct = 19
    tax_prefill_note = ''
    if existing_invoice:
        _r = (existing_invoice[35] if len(existing_invoice) > 35
              and existing_invoice[35] is not None else None)
        show_tax = not (_r is not None and float(_r) < 0)
        if _r is not None and float(_r) >= 0:
            tax_pct = float(_r) * 100 if 0 <= float(_r) <= 1 else float(_r)
    else:
        # Neue Rechnung ohne Quelle: das Häkchen übernimmt den Stand der jüngsten gewöhnlichen Rechnung; startet es
        # abgehakt, sagt die Maske es dazu
        show_tax = db.last_document_shows_tax()
        if not show_tax:
            tax_prefill_note = TAX_PREFILL_NOTE

    # Steuersatz je Position: Trägt der Beleg, den die Maske lädt (Bearbeiten, Kopie, Entwurf einer Ersatzrechnung, versendete Rechnung), das Kennzeichen, steht
    # das Häkchen da und jede Zeile zeigt ihren Satz. Ohne Steuerausweis gibt es das Häkchen nie.
    mixed_on = bool(existing_invoice) and show_tax and has_mixed_rates(
        existing_invoice[InvoiceCol.MIXED_TAX_RATES] if len(existing_invoice) > InvoiceCol.MIXED_TAX_RATES else None)

    # Determine invoice number and initial values
    number_hint = False
    if existing_invoice and not is_copy:
        # Editing existing invoice - use existing data
        # existing_invoice structure: ID=0, InvoiceNumber=1, InvoiceDate=2, OwnCompanyId=3, SellerName=4, SellerCompany=5, ..., CustomerId=13, BuyerName=14, BuyerCompany=15, ..., Status=40, PDFPath=41
        invoice_number = str(existing_invoice[1] or '')
        invoice_date = existing_invoice[2]
        selected_own_company_id = existing_invoice[3]
        selected_customer_id = existing_invoice[13]  # CustomerId is now at index 13 (was 12)
        invoice_status = normalize_status(existing_invoice[40])  # Status at index 40
        due_date_value = existing_invoice[27] if len(existing_invoice) > 27 else None
        page_title = (f"Stornorechnung {_html.escape(invoice_number)}" if is_storno
                      else f"Rechnung {_html.escape(invoice_number)} bearbeiten")
        is_edit_mode = True
    else:
        # Creating new invoice - Vorschlag aus dem Nummernkreis (Formatvorlage und Zusatz des Kreises,
        # eine schon belegte Nummer wird übersprungen); verbraucht wird die Nummer erst beim Speichern
        invoice_number = db.peek_next_number('invoice', current_year)[0] or ''
        number_hint = not invoice_number         # der Kreis liefert keine (Formatvorlage ohne Zähler, Zähler am Ende): kein Vorschlag, dafür ein Hinweis

        # Kopie: Datum von heute, alles andere aus der Quelle (todo #4)
        invoice_date = today_iso if is_copy else ''
        selected_own_company_id = (existing_invoice[3] if is_copy
                                   else (own_contact[0] if own_contact else None))
        selected_customer_id = existing_invoice[13] if is_copy else None
        invoice_status = 'draft'
        # Fälligkeitsdatum der Quelle ist verbraucht – wird aus dem neuen
        # Rechnungsdatum und dem Zahlungsziel neu berechnet
        due_date_value = None
        if is_copy:
            page_title = f"Neue Rechnung – Kopie von {_html.escape(str(existing_invoice[1] or ''))}"
        else:
            page_title = "Neue Rechnung erstellen"
        is_edit_mode = False
    
    # Versendet (gesperrt) oder storniert: Die Finanzangaben stehen im Formular nicht mehr offen
    # (db/invoice_lock.py; serverseitig entscheidet check_changes, das Formular zeigt es nur an).
    # Bei einer versendeten Rechnung bleiben Zahlungshinweis, Anschrift, Bestellnummer, Leitweg-ID und
    # Leistungsdatum änderbar (als Berichtigung), bei einer stornierten nichts.
    group = (CLOSED if is_storno else status_group(invoice_status)) if is_edit_mode else EDITABLE
    locked = group != EDITABLE
    closed = group == CLOSED
    lock_attr = ' disabled' if locked else ''
    closed_attr = ' disabled' if closed else ''
    mixed_attr = lock_attr if show_tax else ' disabled'      # das Häkchen „Steuersatz je Position“: ohne Steuerausweis gesperrt, in einer gesperrten Rechnung auch
    # Die wählbaren Steuersätze aus den Stammdaten und das Feld „Mehrwertsteuer“ im Kopf; eine neue Zeile startet wie das Feld
    choices = entry_choices(db)
    head = head_select(choices, existing_items, tax_pct, bool(existing_invoice), show_tax, lock_attr)
    tax_pct = head.rate
    # Eine Rechnung, die schon einmal versendet war, behält ihre Nummer auch als Entwurf (der Kunde kennt sie)
    number_kept = is_edit_mode and group == EDITABLE and db.was_sent_before(invoice_id)
    number_attr = lock_attr or (' readonly' if number_kept else '')
    # Nummer der Fassung, die diese Maske geladen hat: Beim Berichtigen schickt sie sie mit (Schutz davor, eine
    # inzwischen anderweitig berichtigte Rechnung zu überschreiben)
    document_version = (as_document_version(existing_invoice[InvoiceCol.DOCUMENT_VERSION])
                        if is_edit_mode and len(existing_invoice) > InvoiceCol.DOCUMENT_VERSION else '')
    # Leitweg-ID: Im Entwurf gilt die des Kunden (dann schreibgeschützt, ``updateCustomerAddress``); hat er keine, ist das Feld frei und zeigt
    # den gespeicherten Wert. Bei einer versendeten Rechnung steht der gespeicherte Wert da und ist ein normales Eingabefeld
    route_attr = closed_attr
    route_help = ('Gespeicherter Wert; bei einer versendeten Rechnung frei änderbar (nur bei B2G-Rechnungen erforderlich)'
                  if locked else
                  'Kommt vom Kunden; hat er keine, lässt sie sich hier eintragen (nur bei B2G-Rechnungen erforderlich)')

    # Die ID gehört nur in den Bearbeiten-Modus: ein unbekannter oder fremder Beleg (Angebot)
    # ergibt ein leeres Formular, das beim Speichern eine neue Rechnung anlegt
    s = f'<input type="hidden" id="invoice_id" value="{invoice_id if is_edit_mode else ""}">'
    s += f'<input type="hidden" id="is_edit_mode" value="{str(is_edit_mode).lower()}">'
    s += f'<input type="hidden" id="invoice_status_value" value="{_html.escape(str(invoice_status))}">'
    s += f'<input type="hidden" id="invoice_locked" value="{str(locked).lower()}">'
    s += f'<input type="hidden" id="document_version" value="{document_version}">'
    # Eine neue Maske legt einmal an, die einer vorhandenen Rechnung nennt den Stand, den sie zeigt (``server/masks.py``)
    s += f'<input type="hidden" id="mask_id" value="{"" if is_edit_mode else masks.new_id()}">'
    s += f'<input type="hidden" id="loaded_state" value="{loaded_state if is_edit_mode else ""}">'
    # Die Nummer im Feld ist nur ein Vorschlag, solange sie unverändert bleibt: Dann vergibt der Server beim
    # Speichern frisch (ein zweites Fenster kann den Vorschlag inzwischen verbraucht haben)
    s += ('<input type="hidden" id="number_suggestion" value="'
          f'{"" if is_edit_mode else _html.escape(invoice_number)}">')
    # Check if PDF/XML actually exist – dieselbe Frage wie beim Download (geprüfter Pfad mit Fallback)
    pdf_file_exists = bool(is_edit_mode and stored_invoice_path(db, invoice_id, 'pdf', existing_invoice)[0])
    xml_file_exists = bool(is_edit_mode and stored_invoice_path(db, invoice_id, 'xml', existing_invoice)[0])
    s += f'<input type="hidden" id="pdf_exists" value="{str(pdf_file_exists).lower()}">'
    s += f'<input type="hidden" id="xml_exists" value="{str(xml_file_exists).lower()}">'
    s += '<div id="invoice_msg" class="no-pdf" style="display:none; margin-bottom:10px;"></div>'
    if is_edit_mode:
        payment_count = len(existing_payments)
        if is_storno:
            status_color, status_label = STORNO_COLOR, _html.escape(STORNO_LABEL)
        else:
            status_color  = INVOICE_STATUS_COLORS.get(invoice_status, '#888')
            status_label  = _html.escape(str(INVOICE_STATUS_LABELS.get(invoice_status, invoice_status)))
        # Angeboten werden nur die Status, auf die die Rechnung gesetzt werden darf (Übergangstabelle); „storniert“
        # nur für eine Rechnung ohne positiven Betrag (sonst ist Stornieren ein eigener Knopf), und eine Rechnung
        # mit Stornorechnung bleibt storniert
        gross = existing_invoice[InvoiceCol.SUM_GROSS] or 0
        targets = allowed_targets(invoice_status, payment_count, storno_invoice is not None, gross)
        status_options_html = ''.join(
            '<option value="{k}"{sel}>{v}</option>'.format(
                k=_html.escape(k), v=_html.escape(str(INVOICE_STATUS_LABELS.get(k, k))),
                sel=' selected' if k == invoice_status else '')
            for k in [invoice_status, *targets]
        )
        set_status_attr = '' if targets else ' disabled'
        save_button = ('' if closed else
                       '<button onclick="saveInvoice()" class="coloredButton btn-sm bg-green">'
                       + ('✏ Berichtigen' if locked else '💾 Speichern') + '</button>')
        # Löschen gibt es nur für einen Entwurf (POST nach Rückfrage); sonst erst auf Entwurf zurücksetzen
        delete_button = ('' if invoice_status != 'draft' else
                         f'<button onclick="appConfirmPost(\'/invoice/delete?id={int(invoice_id)}\', '
                         + _html.escape(script_json(delete_question(db.was_sent_before(invoice_id))))
                         + ')" class="coloredButton btn-sm bg-red">🗑 Löschen</button>')
        # Stornieren gibt es für eine versendete Rechnung mit positivem Betrag (gesperrt, noch nicht storniert), nie für
        # eine Stornorechnung; eine ohne positiven Betrag wird über den Status storniert. Kopieren lässt sich eine
        # Stornorechnung nicht
        can_cancel = (not is_storno and not closed and canonical_status(invoice_status) in LOCKED_STATUSES
                      and gross > 0)
        # Eine von Hand stornierte Rechnung (Altbestand) mit positivem Betrag bekommt ihre Stornorechnung nachträglich;
        # zu einer stornierten Rechnung mit Stornorechnung und ohne Ersatzrechnung gibt es „Neu ausstellen“
        can_late_cancel = (not is_storno and canonical_status(invoice_status) == 'cancelled' and gross > 0
                           and storno_invoice is None)
        can_reissue = (storno_invoice is not None and canonical_status(invoice_status) == 'cancelled'
                       and replacement_invoice is None)
        cancel_button = ''
        if can_cancel:
            cancel_button = ('<button onclick="cancelInvoice(%d)" class="coloredButton btn-sm bg-red">'
                             '&#10060; Stornieren &hellip;</button>\n'
                             '                    <button onclick="cancelInvoice(%d, true)" '
                             'class="coloredButton btn-sm bg-red">&#10060; Stornieren und neu ausstellen '
                             '&hellip;</button>' % (int(invoice_id), int(invoice_id)))
        elif can_late_cancel:
            cancel_button = ('<button onclick="cancelInvoice(%d)" class="coloredButton btn-sm bg-red">'
                             '&#10060; Stornorechnung nachträglich erstellen &hellip;</button>' % int(invoice_id))
        elif can_reissue:
            cancel_button = ('<button onclick="reissueInvoice(%d)" class="coloredButton btn-sm bg-blue">'
                             '&#8635; Neu ausstellen &hellip;</button>' % int(invoice_id))
        copy_button = ('' if is_storno else
                       f'<button onclick="copyInvoiceAsNew({invoice_id})" class="coloredButton btn-sm bg-gray">📋 Als neu kopieren</button>')
        invoice_number_text = existing_invoice[1] or ''
        if can_cancel or can_late_cancel:
            invoice_day = str(existing_invoice[2])[:10]
            values = {'QUESTION': script_json(cancel_question(invoice_number_text) if can_cancel
                                              else late_cancel_question(invoice_number_text)),
                      'REISSUE_QUESTION': script_json(reissue_question(invoice_number_text)),
                      'DATE_FIELD': script_json({'label': 'Stornodatum:', 'min': invoice_day, 'max': max(today_iso, invoice_day),
                                                 'value': max(today_iso, invoice_day), 'error': STORNO_DATE_ERROR})}
            # in einem Durchgang: Die Rechnungsnummer in der Frage darf kein Platzhalter sein
            cancel_script = re.sub(r'__(QUESTION|REISSUE_QUESTION|DATE_FIELD)__', lambda m: values[m.group(1)],
                                   _CANCEL_SCRIPT)
        elif can_reissue:
            cancel_script = _REISSUE_SCRIPT.replace(
                '__QUESTION__', script_json(new_draft_question(invoice_number_text)))
        # Hinweiszeilen zum Storno-Paar (Link auf den jeweils anderen Beleg), zum Guthaben und zu Ersatzrechnung und
        # ersetzter Rechnung; alles maskiert
        storno_row = ''
        if is_storno and storno_original:
            storno_row = ('<tr><td>Storno:</td><td>Stornorechnung zu Rechnung <a href="/invoice?id=%d">%s</a> vom %s</td></tr>'
                          % (int(storno_original[0]), _html.escape(str(storno_original[1])),
                             _html.escape(_german_date(local_date(storno_original[2])))))
        elif storno_invoice:
            storno_row = ('<tr><td>Storno:</td><td>Storniert durch Stornorechnung <a href="/invoice?id=%d">%s</a> vom %s</td></tr>'
                          % (int(storno_invoice[0]), _html.escape(str(storno_invoice[1])),
                             _html.escape(_german_date(local_date(storno_invoice[2])))))
        if storno_credit is not None and storno_credit > 0:
            storno_row += ('<tr><td>Storno:</td><td>Guthaben des Kunden: %s – Zahlungen auf die stornierte Rechnung</td></tr>'
                           % _html.escape(fmt_eur(storno_credit)))
        elif storno_credit == 0 and storno_refunded:
            storno_row += '<tr><td>Storno:</td><td>Guthaben vollständig erstattet.</td></tr>'
        if replacement_invoice:
            storno_row += ('<tr><td>Neue Rechnung:</td><td><a href="/invoice?id=%d">%s</a></td></tr>'
                           % (int(replacement_invoice[0]), _html.escape(str(replacement_invoice[1]))))
        if replaced_invoice:
            replaced_storno = (' (Stornorechnung <a href="/invoice?id=%d">%s</a>)'
                               % (int(replaced_invoice[2]), _html.escape(str(replaced_invoice[3])))
                               if replaced_invoice[2] is not None else '')
            storno_row += ('<tr><td>Ersetzt:</td><td>stornierte Rechnung <a href="/invoice?id=%d">%s</a>%s</td></tr>'
                           % (int(replaced_invoice[0]), _html.escape(str(replaced_invoice[1])), replaced_storno))
        # Was der E-Rechnung fehlt: eine Zeile im Kasten und die Rückfrage vor dem Versenden – nur, solange sich an der
        # Rechnung etwas ändern lässt (Entwurf, abgeschlossen), also nie bei einer versendeten, stornierten oder Stornorechnung
        einvoice_row, einvoice_question = (_einvoice_notice(db, existing_invoice, invoice_id)
                                           if group == EDITABLE else ('', None))
        # Was die Maske aus den Stammdaten von heute zeigt, der gespeicherte Beleg aber anders trägt: erst speichern, dann ausgeben
        outdated = outdated_text(outdated_parts(existing_invoice, own_contacts, customers, accounts)) if group == EDITABLE else None
        outdated_row = f'<tr><td>Hinweis:</td><td class="warnColor">{_html.escape(outdated)}</td></tr>' if outdated else ''
        status_row = '' if is_storno else f'''
            <tr>
                <td>Neuer Status:</td>
                <td><div class="rowWithObjects">
                    <select id="statusChangeSelect">{status_options_html}</select>
                    <button onclick="setInvoiceStatus({invoice_id})" class="coloredButton btn-sm bg-blue"{set_status_attr}>&#9888; Status setzen</button>
                </div></td>
            </tr>'''
        s += '<div class="rectRounded no-pdf">' #right Column Headline, Status and Buttons
        s += f'<h2>{page_title}</h2>'
        s += f'''
        <table width="100%">
            <tr>
                <td>Status:</td>
                <td><div class="rowWithObjects">
                    '''
        if locked:
            s += '<div class="rectRounded bg-red">'
        s += f'<strong class="coloredButtonNoClick btn-smNoClick bg-back" style="color:{status_color}; hover:none;">{status_label}</strong>'
        if is_storno:
            s += f' &nbsp; &nbsp; &#9888; {_html.escape(STORNO_LOCKED_MESSAGE)}</div>'
        elif closed:
            s += ' &nbsp; &nbsp; &#9888; Storniert: Die Rechnung l&auml;sst sich nicht mehr &auml;ndern.</div>'
        elif locked:
            s += f' &nbsp; &nbsp; &#9888; {_html.escape(SENT_HINT)}</div>'
        s += f'''
                </div></td>
            </tr>{storno_row}{status_row}{outdated_row}{einvoice_row}
            <tr>
                <td>Rechnung:</td>
                <td><div class="rowWithObjects">
                    {save_button}
                    <button onclick="window.location.href='/invoice'" class="coloredButton btn-sm bg-gray">← Abbrechen</button>
                    <button onclick="generatePDF()" class="coloredButton btn-sm bg-blue">📄 PDF + E-Rechnung</button>
                    <button onclick="downloadPDF()" class="coloredButton btn-sm bg-blue">⬇ Herunterladen</button>
                    {copy_button}
                    {cancel_button}
                    {delete_button}
                </div></td>
            </tr>
        </table>
    </div>
<script>
// Fehlt der E-Rechnung etwas (null: nichts, oder das Versenden erzeugt kein Dokument), fragt „Versenden“ vorher nach
const einvoiceSendQuestion = {script_json(einvoice_question)};
function setInvoiceStatus(invId) {{
  var ns = document.getElementById('statusChangeSelect').value;
  if (docBlocked(ns === 'sent')) return;       // „Versendet“ erzeugt das Dokument und sperrt die Rechnung
  var change = function(confirmed) {{
    fetch('/invoice/status', {{method: 'POST', headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{invoice_id: invId, status: ns, confirm_exported: confirmed === true}})}}).then(r => r.json())
    .then(data => {{
      // Das Zurückholen einer Rechnung, deren Forderung schon in einem DATEV-Export stand, ist eine Rückfrage, kein Fehler
      if (!data.success && data.confirm === 'exported') {{ appConfirm(data.error, function() {{ change(true); }}); return; }}
      if (!data.success) {{ showMessage('Fehler: ' + (data.error || '?'), 'error'); return; }}
      // "Versendet" erzeugt das PDF automatisch (todo #2) - Hinweis, falls das
      // nicht geklappt hat; sonst direkt neu laden.
      var note = [data.warning, data.hint].filter(Boolean).join(' ');
      if (note) {{ showMessage(note, data.warning ? 'warn' : 'info'); setTimeout(function() {{ location.reload(); }}, 3500); }}
      else {{ location.reload(); }}
    }});
  }};
  if (ns === 'sent' && einvoiceSendQuestion) appConfirm(einvoiceSendQuestion, change); else change();
}}
// Identische Rechnung als neue Rechnung oeffnen - frisches Datum, neue
// Rechnungsnummer (todo #4)
function copyInvoiceAsNew(invId) {{
  if (docBlocked()) return;
  window.location.href = '/invoice?copy_from=' + invId;
}}
</script>'''
    else:
        s += '<div class="rectRounded no-pdf">'
        s += f'<h2>{page_title}</h2>'
        s += '''
        <table width="100%">
            <tr>
                <td>Rechnung:</td>
                <td><div class="rowWithObjects">
                    <button onclick="saveInvoice()" class="coloredButton btn-sm bg-green">💾 Speichern</button>
                    <button onclick="window.location.href=\'/invoice\'" class="coloredButton btn-sm bg-gray">← Abbrechen</button>
                </div></td>
            </tr>
        </table>
    </div>'''
    s += '''<div class="invoice-container" id="invoice_container">
        <div class="invoice-header">
            <div class="invoice-logo">
                <img id="company_logo" src="" alt="Firmenlogo" style="max-width: 150px; max-height: 80px;" onerror="this.style.display='none';">
            </div>
            <div class="invoice-meta">
                <table class="invoice-meta-table">
                    <tr><td>Rechnungsdatum:</td><td><input type="date" id="invoice_date" value="'''
    s += _html.escape(str(invoice_date)) if invoice_date else ''
    s += '" style="width: 150px;"' + lock_attr + '></td></tr>\n    '
    # Leistungsdatum direkt unter dem Rechnungsdatum: die beiden Daten gehören
    # zusammen und werden zusammen gepflegt
    _dd = existing_invoice[25] if existing_invoice and len(existing_invoice) > 25 and existing_invoice[25] else ''
    s += ('<tr><td title="Datum der Lieferung/Leistung bzw. Leistungszeitraum (Pflichtangabe nach § 14 UStG)">Leistungsdatum:</td>'
          f'<td><input type="date" id="delivery_date" required value="{_html.escape(str(_dd))}" style="width: 150px;"{closed_attr}></td></tr>')
    # Ende des Leistungszeitraums (leer = nur das Leistungsdatum); bei einer versendeten Rechnung wie das Leistungsdatum änderbar (Berichtigung)
    _de = (existing_invoice[InvoiceCol.SERVICE_DATE_END]
           if existing_invoice and len(existing_invoice) > InvoiceCol.SERVICE_DATE_END and existing_invoice[InvoiceCol.SERVICE_DATE_END] else '')
    s += ('<tr><td title="Ende des Leistungszeitraums – leer, wenn die Leistung an einem Tag erbracht wurde">bis:</td>'
          f'<td><input type="date" id="service_date_end" value="{_html.escape(str(_de))}"{closed_attr}></td></tr>')
    s += f'<tr><td>Rechnungs-Nr.:</td><td><input type="text" id="invoice_number" value="{_html.escape(invoice_number)}" style="width: 150px;"{number_attr}></td></tr>'
    if number_kept:
        s += f'<tr class="no-pdf"><td colspan="2" class="hint">{_html.escape(NUMBER_KEPT_MESSAGE)}</td></tr>'
    if number_hint:
        s += ('<tr class="no-pdf"><td colspan="2" class="hint">Der Nummernkreis liefert keine Nummer – bitte '
              'Formatvorlage (genau ein Z&auml;hler: {n}, {nn} oder {nnn}) und Z&auml;hlerstand unter Stammdaten &rarr; '
              'Nummernkreise pr&uuml;fen.</td></tr>')
    s += '''
                    <tr><td>Kunden-Nr.:</td><td><input type="text" id="customer_number" readonly style="width: 150px; background-color: #f0f0f0;"></td></tr>
                </table>
            </div>
        </div>
        
        <div class="invoice-address-block">
            <div class="invoice-customer-address">
                <select id="own_company_select" onchange="updateOwnCompany()" style="margin-bottom: 10px; width: 100%;" class="no-pdf"''' + lock_attr + '''>
                    <option value="">-- Eigene Firma auswählen --</option>
    '''
    
    for own in own_contacts:
        own_name = _html.escape(str(own[3])) if own[3] else f"ID {own[0]}"  # display_name at index 3
        selected = 'selected' if (existing_invoice and own[0] == selected_own_company_id) or (not existing_invoice and own_contact and own[0] == own_contact[0]) else ''
        s += f'<option value="{own[0]}" {selected}>{own_name}</option>'
    
    s += '''
                </select>
            <div class="invoice-sender-line" id="sender_line">
    '''
    
    if own_contact:
        sender_street = _html.escape(str(own_contact[5] or ''))
        sender_postal = _html.escape(str(own_contact[6] or ''))
        sender_city   = _html.escape(str(own_contact[7] or ''))
        sender_name   = _html.escape(str(own_contact[3] or ''))  # display_name
        s += f'{sender_name} · {sender_street} · {sender_postal} {sender_city}'
    else:
        s += 'Eigene Adresse in Kontakte anlegen (Typ: own)'
    
    s += '''            </div>
                <select id="customer_select" onchange="updateCustomerAddress()" style="margin-bottom: 10px; width: 100%;" class="no-pdf"''' + lock_attr + '''>
                    <option value="">-- Kunde auswählen --</option>
    '''
    
    for customer in customers:
        cust_name = _html.escape(str(customer[3])) if customer[3] else f"ID {customer[0]}"  # display_name at index 3
        selected = 'selected' if existing_invoice and customer[0] == selected_customer_id else ''
        s += f'<option value="{customer[0]}" {selected}>{cust_name}</option>'
    
    # Eine versendete Rechnung zeigt ihre gespeicherte Anschrift (Momentaufnahme beim Erstellen), nicht die
    # heutigen Stammdaten; die Stammdaten übernimmt nur ein ausdrücklicher Wunsch (Kästchen unter der Anschrift)
    stored_address, refresh_html = '', ''
    if locked and existing_invoice:
        keys = ('buyer_name', 'buyer_company', 'buyer_street', 'buyer_postal_code', 'buyer_city', 'buyer_country')
        stored_snapshot = dict(zip(keys, existing_invoice[14:20]))
        stored_address = _html.escape(_address_text(stored_snapshot, '\n'))
        master = db.get_contact_by_id(existing_invoice[13]) if existing_invoice[13] and not closed else None
        if master:
            fresh = buyer_snapshot(master)
            if any((stored_snapshot[k] or ('DE' if k == 'buyer_country' else ''))
                   != (fresh[k] or '') for k in keys):
                offer = ('<label><input type="checkbox" id="refresh_address"> Anschrift aus den Stammdaten &uuml;bernehmen</label>'
                         if not other_buyer(existing_invoice[15] or existing_invoice[14], existing_invoice[20], master) else _html.escape(OTHER_BUYER_MESSAGE))
                refresh_html = ('<div class="no-pdf hint">' + offer + '<br>'
                                + _html.escape(_address_text(stored_snapshot, ', ')) + ' &rarr; '
                                + _html.escape(_address_text(fresh, ', ')) + '</div>')
    s += '''                </select>
                <div id="customer_address_display" style="min-height: 80px; white-space: pre-line;">''' + stored_address + '''</div>''' + refresh_html + '''
            </div>
        </div>
        
        <h1 class="invoice-title">''' + doc_title + '''</h1>
        
        <table class="invoice-items''' + (' mixedTaxOn' if mixed_on else '') + '''" id="invoice_table">
            <thead>
                <tr>
                    <th style="width: 40px;">Pos.</th>
                    <th style="width: 70px;">Menge</th>
                    <th style="width: 70px;">Einheit</th>
                    <th>Bezeichnung</th>
                    ''' + MIXED_HEAD_CELL + '''
                    <th style="width: 100px;">Einzelpreis</th>
                    <th style="width: 100px;">Gesamt</th>
                    <th style="width: 30px;" class="no-pdf"></th>
                </tr>
            </thead>
            <tbody id="invoice_items_body">'''
    
    # Add existing items or one empty row
    if existing_items:
        for idx, item in enumerate(existing_items, 1):
            # item: ID=0, InvoiceId=1, Position=2, ArticleId=3, Description=4, Quantity=5, Unit=6, PricePerUnit=7, TotalNet=8, TaxCategory=9, TaxRate=10
            # Alles aus der Datenbank steht maskiert im Attribut: ein " im Text (Monitor 27")
            # schnitte ihn sonst ab, und der Rest ginge beim Speichern verloren
            quantity = _html.escape(str(item[5]))
            unit = _html.escape(str(unit_display(item[6])))
            price = _html.escape(str(item[7]))
            total = item[8]
            s += f'''
                <tr class="invoice-item-row">
                    <td>{idx}</td>
                    <td><input type="number" class="item-quantity" value="{quantity}" min="0" step="0.01" style="width: 60px;"{lock_attr}></td>
                    <td><input type="text" class="item-unit" value="{unit}" style="width: 60px;"{lock_attr}></td>
                    <td><input type="text" class="item-description" {description_attrs(item[4])} style="width: 100%;"{lock_attr}></td>
                    {mixed_cell_html(item[ITEM_TAX_RATE], lock_attr, choices, item_snapshot(item))}
                    <td><input type="number" class="item-price" value="{price}" min="0" step="0.01" style="width: 80px;"{lock_attr}> €</td>
                    <td class="item-total" style="text-align: right;">{fmt_eur(total)}</td>
                    <td class="no-pdf"><button type="button" onclick="removeRow(this)" style="color: red;"{lock_attr}>✕</button></td>
                </tr>'''
    else:
        s += '''
                <tr class="invoice-item-row">
                    <td>1</td>
                    <td><input type="number" class="item-quantity" value="1" min="0" step="0.01" style="width: 60px;"></td>
                    <td><input type="text" class="item-unit" value="Stk." style="width: 60px;"></td>
                    <td><input type="text" class="item-description" style="width: 100%;"></td>
                    ''' + mixed_cell_html(head.row_state[0], '', choices, head.row_state[1]) + '''
                    <td><input type="number" class="item-price" value="0" min="0" step="0.01" style="width: 80px;"> €</td>
                    <td class="item-total" style="text-align: right;">0,00 €</td>
                    <td class="no-pdf"><button type="button" onclick="removeRow(this)" style="color: red;">✕</button></td>
                </tr>'''
    
    s += '''
            </tbody>
            <tfoot>
                <tr><td colspan="7" style="height: 10px; border: none;"></td></tr>
                <tr class="totals-row totals-row-border">
                    <td colspan="5" style="text-align: right; border: none;">Summe netto:</td>
                    <td id="sum_net" style="text-align: right; font-weight: bold;">0,00 €</td>
                    <td class="no-pdf" style="border: none;"></td>
                </tr>
                <tr class="no-pdf">
                    <td colspan="7" style="text-align: right; border: none;">
                        <label><input type="checkbox" id="show_tax" ''' + ('checked' if show_tax else '') + lock_attr + ''' onchange="calculateTotals()"> Umsatzsteuer ausweisen</label>
                        <small style="color:#888;">(aus = Kleinunternehmer §&nbsp;19 UStG; der Hinweis darauf wird automatisch gedruckt)</small>
                        ''' + mixed_checkbox_html(mixed_on, mixed_attr) + ' ' + TAX_LINK_HTML + '''
                        ''' + tax_prefill_note + '''
                        ''' + TAX_NOTE_HTML + '''
                    </td>
                </tr>
                <tr class="totals-row" id="tax_row">
                    <td colspan="4" style="text-align: right; border: none;">Mehrwertsteuer ''' + head.html + '''<input type="hidden" id="tax_rate" value="''' + f'{tax_pct:g}' + '"' + lock_attr + '''></td>
                    <td style="text-align: right; border: none;">auf <span id="tax_base">0,00</span> € netto:</td>
                    <td id="tax_amount" style="text-align: right; font-weight: bold;">0,00 €</td>
                    <td class="no-pdf" style="border: none;"></td>
                </tr>
                <tr class="totals-row totals-row-final">
                    <td colspan="5" style="text-align: right; border: none;"><strong>Gesamtbetrag:</strong></td>
                    <td id="sum_gross" style="text-align: right; font-weight: bold;"><strong>0,00 €</strong></td>
                    <td class="no-pdf" style="border: none;"></td>
                </tr>
            </tfoot>
        </table>
        
        ''' + add_rows_html(lock_attr) + '''
    '''

    s += '''
        
        <div class="invoice-payment-terms">'''
    
    # Payment terms text
    # Der Zahlungshinweis, den auch das Dokument trägt (``payment_text``: gespeichert, sonst der Standardtext zum Zahlungsziel; ein geleerter bleibt leer)
    payment_terms_text = _html.escape(
        payment_text(existing_invoice[InvoiceCol.PAYMENT_TERMS], existing_invoice[InvoiceCol.DATE], existing_invoice[InvoiceCol.DUE_DATE],
                     existing_invoice[InvoiceCol.SUM_GROSS], skonto=bool(existing_invoice[28] and existing_invoice[29]))
        if existing_invoice else standard_payment_text())
    s += f'<textarea id="payment_terms" rows="3" style="width: 100%;"{closed_attr}>{payment_terms_text}</textarea>'
    s += '<div class="no-pdf"><small id="payment_terms_hint" class="warnColor" hidden></small></div>'
    
    s += '''
        </div>
        
        <div class="invoice-footer">
            <hr>
            <table class="footer-table">
                <tr>
                    <td class="footer-col-left">
                        <strong>Anschrift</strong><br>
                        <div id="footer_company_address">
    '''
    
    if own_contact:
        addr_line1_html = f'{_html.escape(str(own_contact[25]))}<br>' if (len(own_contact) > 25 and own_contact[25]) else ''
        s += f'''                        {_html.escape(str(own_contact[3])) if own_contact[3] else 'Firma'}<br>
                        {addr_line1_html}                        {_html.escape(str(own_contact[5])) if own_contact[5] else 'Straße'}<br>
                        {_html.escape(str(own_contact[6])) if own_contact[6] else 'PLZ'} {_html.escape(str(own_contact[7])) if own_contact[7] else 'Ort'}'''
    else:
        s += '                        <em>Eigene Firmendaten in Kontakte anlegen</em>'
    
    s += '''                        </div>
                    </td>
                    <td class="footer-col-center">
                        <strong>Kontakt</strong><br>
                        <div id="footer_company_contact">
    '''
    
    if own_contact:
        s += f'''                        <span class="footer-label">Tel</span> {_html.escape(str(own_contact[10])) if own_contact[10] else '-'}<br>
                        <span class="footer-label">E-Mail</span> {_html.escape(str(own_contact[9])) if own_contact[9] else '-'}<br>
                        {_preview_website(own_contact)}                        <span class="footer-label">UStIdNr</span> {_html.escape(document_tax_id(own_contact)) or '-'}'''
    else:
        s += '                        <em>Kontaktdaten fehlen</em>'
    
    # Zahlungsart: vorgewählt nach der gespeicherten (NULL = Überweisung); ein gespeicherter Wert, der keine Zahlungsart ist, erscheint als eigene gewählte Option
    # mit dem Wert „?“ – nichts wird still zur Überweisung, und der Server lehnt „?“ beim Speichern ab, bis neu gewählt ist
    stored_means = (existing_invoice[InvoiceCol.PAYMENT_MEANS]
                    if existing_invoice and len(existing_invoice) > InvoiceCol.PAYMENT_MEANS else None)
    chosen_means = payment_means_code(stored_means)
    means_options = ''.join(
        f'<option value="{"" if code == PAYMENT_MEANS_DEFAULT else code}"{" selected" if code == chosen_means else ""}>{_html.escape(label)}</option>'
        for code, label in PAYMENT_MEANS.items())
    if chosen_means is None:
        means_options += '<option value="?" selected>(gespeicherter Wert nicht lesbar)</option>'
    means_html = (f'<div class="no-pdf">Zahlungsart: <select id="payment_means" class="no-pdf"{lock_attr}>{means_options}</select></div>')

    s += '''                        </div>
                    </td>
                    <td class="footer-col-right">
                        <strong>Bankverbindung</strong><br>
                        <select id="bank_account_select" onchange="updateBankDetails()" style="width: 100%; margin-top: 5px;" class="no-pdf"''' + lock_attr + '''>
                            <option value="">-- Konto auswählen --</option>
    '''
    
    # Eine neue Rechnung ohne Quelle nimmt das einzige Konto mit IBAN; gibt es mehrere, wählt der Nutzer
    default_account = None if existing_invoice else default_bank_account(accounts)
    selected_bank_id = existing_invoice[InvoiceCol.BANK_ACCOUNT_ID] if existing_invoice else default_account and default_account[0]
    for account in accounts:
        if not account[6]:  # Skip cash accounts (IsCash=1)
            selected = 'selected' if selected_bank_id and account[0] == selected_bank_id else ''
            s += f'<option value="{account[0]}" {selected}>{_html.escape(str(account[1] or ""))}</option>'
    
    s += '''                        </select>
                        <div id="bank_details" style="margin-top: 5px;">
                            
                        </div>
                        ''' + means_html + '''
                    </td>
                </tr>
            </table>
        </div>
    </div>
    
    <!-- XRechnung / E-Rechnung Zusatzdaten (optional) -->
    <div class="rectRounded no-pdf">
        <button type="button" onclick="toggleXRechnungFields()" class="coloredButton bg-gray">⚙️ XRechnung / E-Rechnung Zusatzdaten (optional) <span id="xrechnung_toggle">&#9654;</span></button>
        <div id="xrechnung_fields" style="display: none;">
            <table style="width: 100%; border-collapse: collapse;">
                <tr>
                    <td style="padding: 8px; width: 200px; vertical-align: top;"><strong>Bestellnummer:</strong></td>
                    <td style="padding: 8px;">
                        <input type="text" id="order_number" style="width: 300px;" placeholder="z.B. PO-2026-12345" value="'''
    s += _html.escape(str(existing_invoice[23])) if existing_invoice and len(existing_invoice) > 23 and existing_invoice[23] else ''  # OrderNumber is now at index 23 (was 21)
    s += '"' + closed_attr + '''>
                        <br><small style="color: #666;">Bestellnummer des Kunden (falls vorhanden)</small>
                    </td>
                </tr>
                <tr>
                    <td style="padding: 8px; vertical-align: top;"><strong>Leitweg-ID:</strong></td>
                    <td style="padding: 8px;">
                        <input type="text" id="buyer_route_id" style="width: 300px;" placeholder="z.B. 991-ABCDE-12"''' + route_attr + ''' value="'''
    s += _html.escape(str(existing_invoice[22])) if existing_invoice and len(existing_invoice) > 22 and existing_invoice[22] else ''  # BuyerRouteID is now at index 22 (was 20)
    s += '''">
                        <br><small style="color: #666;">''' + route_help + '''</small>
                    </td>
                </tr>
                <tr>
                    <td style="padding: 8px; vertical-align: top;"><strong>Zahlungsziel (Tage):</strong></td>
                    <td style="padding: 8px;">
                        <input type="number" id="payment_term_days" value="'''
    # Zahlungsziel: die Tage bis zur gespeicherten Fälligkeit; ohne sie die Vorgabe – eine versendete Rechnung zeigt, dass keine da ist
    term_days = payment_days(existing_invoice[InvoiceCol.DATE], existing_invoice[InvoiceCol.DUE_DATE]) if existing_invoice else None
    s += str(DEFAULT_PAYMENT_DAYS if term_days is None and not locked else '' if term_days is None else term_days)
    s += '" min="0" style="width: 100px;"' + lock_attr + '''> Tage
                        <br><small style="color: #666;">Anzahl der Tage bis zur Fälligkeit (Standard: 14 Tage)</small>
                    </td>
                </tr>
                <tr>
                    <td style="padding: 8px; vertical-align: top;"><strong>Fälligkeitsdatum:</strong></td>
                    <td style="padding: 8px;">
                        <input type="date" id="payment_due_date" style="width: 200px;" value="'''
    s += _html.escape(str(due_date_value or ''))  # PaymentDueDate (bei einer Kopie leer)
    s += '"' + lock_attr + '''>
                        <br><small style="color: #666;">Wird automatisch berechnet oder kann manuell festgelegt werden</small>
                    </td>
                </tr>
                <tr>
                    <td style="padding: 8px; vertical-align: top;"><strong>Skonto:</strong></td>
                    <td style="padding: 8px;">
                        <input type="number" id="discount_percentage" min="0" max="100" step="0.1" style="width: 80px;" placeholder="z.B. 2" value="'''
    s += _html.escape(str(existing_invoice[29])) if existing_invoice and len(existing_invoice) > 29 and existing_invoice[29] else ''  # SkontoPercent is now at index 29 (was 27)
    s += '"' + lock_attr + '''> %
                        bei Zahlung innerhalb von
                        <input type="number" id="discount_days" min="0" style="width: 80px;" placeholder="z.B. 7" value="'''
    s += _html.escape(str(existing_invoice[28])) if existing_invoice and len(existing_invoice) > 28 and existing_invoice[28] else ''  # SkontoDays is now at index 28 (was 26)
    s += '"' + lock_attr + '''> Tagen
                        <br><small style="color: #666;">Skonto-Abzug bei frühzeitiger Zahlung (optional)</small>
                        <br><small id="skonto_hint" class="warnColor" hidden></small>
                    </td>
                </tr>
            </table>
        </div>
    </div>
    ''' + mixed_tax_script(choices) + '''
    <script>
        // Own company data from server
        const ownCompaniesData = '''
    
    # Build JavaScript own companies data object
    own_companies_dict = {}
    for own in own_contacts:
        own_companies_dict[str(own[0])] = {
            'id':      own[0],
            'name':    own[3] or '',             # display_name
            'company': own[4] or own[3] or '',   # company_name fallback to display_name
            'address_line1': own[25] if len(own) > 25 and own[25] else '',
            'street':  own[5] or '',
            'postal':  own[6] or '',
            'city':    own[7] or '',
            'email':   own[9] or '',
            'phone':   own[10] or '',
            'website': website_of(own),
            'tax_id':  document_tax_id(own),
            'logo':    logo_url(own[13]) if len(own) > 13 and own[13] else ''
        }
    
    s += _json_for_script(own_companies_dict)
    
    s += ''';
        
        // Customer data from server
        const customersData = '''
    
    # Build JavaScript customer data object
    customers_dict = {}
    for customer in customers:
        customers_dict[str(customer[0])] = {
            'id':             customer[0],
            'customer_number':customer[2] or '',
            'name':           customer[3] or '',   # display_name
            'company':        customer[4] or '',   # company_name
            'address_line1':  customer[25] if len(customer) > 25 and customer[25] else '',
            'street':         customer[5] or '',
            'postal':         customer[6] or '',
            'city':           customer[7] or '',
            'buyer_route_id': customer[14] or ''
        }
    
    s += _json_for_script(customers_dict)
    
    s += ''';
        
        // Bank accounts data from server
        const banksData = '''
    
    # Build JavaScript bank data object
    banks_dict = {}
    for account in accounts:
        if not account[6]:  # Skip cash accounts
            banks_dict[str(account[0])] = {
                'name': account[1],
                'bank_name': account[5] or '',
                'iban': account[3] or '',
                'bic': account[4] or ''
            }
    
    s += _json_for_script(banks_dict)
    
    s += ''';
        
        // Articles data from server
        const articlesData = '''
    
    # Build JavaScript articles data object
    articles_dict = {str(article[0]): article_json(article) for article in articles}

    s += _json_for_script(articles_dict)
    
    s += ''';
        
        // Set today's date only for new invoices
        const invoiceDate = document.getElementById('invoice_date').value;
        if (!invoiceDate) {
            document.getElementById('invoice_date').value = docToday();
        }

        // Leistungsdatum (Pflicht, § 14 UStG): mit dem Rechnungsdatum vorbelegen
        // und mitlaufen lassen, solange der Nutzer es nicht selbst angefasst hat.
        (function () {
            const inv = document.getElementById('invoice_date');
            const del = document.getElementById('delivery_date');
            let touched = !!del.value && del.value !== inv.value;
            // Eine versendete Rechnung ohne Leistungsdatum (Import) bleibt ohne: Vorbelegt nur im Entwurf
            if (!del.value && document.getElementById('invoice_locked').value !== 'true') del.value = inv.value;
            del.addEventListener('input', () => { touched = true; });
            inv.addEventListener('change', () => { if (!touched) del.value = inv.value; });
        })();
        
        // Die gespeicherte Leitweg-ID gehört zu diesem Kunden
        const loadedCustomerId = document.getElementById('customer_select').value;
        const loadedRouteId = document.getElementById('buyer_route_id').value;

        // Vorausgewählte Werte beim Laden übernehmen – in JEDEM Modus: auch eine
        // neue Rechnung hat eine vorausgewählte eigene Firma (bisher fehlte dort
        // das Logo), eine Kopie zusätzlich Kunde und Bankverbindung.
        updateOwnCompany();
        updateCustomerAddress();
        updateBankDetails();
        calculateTotals();

        // Stand beim Laden: Eine versendete Rechnung schickt beim Speichern nur, was der Nutzer davon ändert
        const initialOpenFields = {
            paymentTerms: document.getElementById('payment_terms').value,
            orderNumber: document.getElementById('order_number').value,
            buyerReference: document.getElementById('buyer_route_id').value,
            deliveryDate: document.getElementById('delivery_date').value,
            serviceDateEnd: document.getElementById('service_date_end').value
        };
        
        // Kontakt- und Bankdaten stammen aus den Stammdaten und kommen als DOM-Knoten
        // in die Seite (Text bleibt Text, nie Markup). Eine Zeile ist ein Text oder
        // [Beschriftung, Wert]; zwischen den Zeilen steht je ein <br>-Knoten.
        function setLines(box, lines) {
            box.textContent = '';
            lines.forEach(function(line, i) {
                if (i > 0) box.appendChild(document.createElement('br'));
                if (Array.isArray(line)) {
                    const label = document.createElement('span');
                    label.className = 'footer-label';
                    label.textContent = line[0];
                    box.appendChild(label);
                    box.appendChild(document.createTextNode(' ' + line[1]));
                } else {
                    box.appendChild(document.createTextNode(line));
                }
            });
        }
        // Hinweistext (kursiv) statt Daten, z. B. wenn noch keine eigene Firma angelegt ist
        function setHint(box, text) {
            const hint = document.createElement('em');
            hint.textContent = text;
            box.textContent = '';
            box.appendChild(hint);
        }

        // Update own company data (logo, sender line, footer)
        function updateOwnCompany() {
            const companyId = document.getElementById('own_company_select').value;
            const logoImg = document.getElementById('company_logo');
            const senderLine = document.getElementById('sender_line');
            const footerAddress = document.getElementById('footer_company_address');
            const footerContact = document.getElementById('footer_company_contact');
            
            if (!companyId) {
                // Reset to default
                logoImg.src = '';
                logoImg.style.display = 'none';
                senderLine.textContent = 'Eigene Adresse in Kontakte anlegen (Typ: own)';
                setHint(footerAddress, 'Eigene Firmendaten in Kontakte anlegen');
                setHint(footerContact, 'Kontaktdaten fehlen');
                return;
            }
            
            const company = ownCompaniesData[companyId];
            if (company) {
                // Update logo
                if (company.logo) {
                    logoImg.src = company.logo;
                    logoImg.style.display = '';
                    logoImg.onerror = function() { this.style.display = 'none'; };
                } else {
                    logoImg.src = '';
                    logoImg.style.display = 'none';
                }
                
                // Update sender line (OHNE Zusatzzeile – aus Platzgründen)
                const displayName = company.company || company.name;
                senderLine.textContent = displayName + ' · ' + company.street + ' · ' + company.postal + ' ' + company.city;

                // Update footer address (MIT Zusatzzeile, falls vorhanden)
                const addressLines = [displayName];
                if (company.address_line1) addressLines.push(company.address_line1);
                addressLines.push(company.street);
                addressLines.push(company.postal + ' ' + company.city);
                setLines(footerAddress, addressLines);
                
                // Update footer contact
                // Die Webseite steht wie im PDF nur da, wenn es eine gibt (unter der E-Mail)
                setLines(footerContact, [
                    ['Tel', company.phone || '-'],
                    ['E-Mail', company.email || '-'],
                    ...(company.website ? [['Web', company.website]] : []),
                    ['UStIdNr', company.tax_id || '-']
                ]);
            }
        }
        
        // Update customer address
        function updateCustomerAddress() {
            const customerId = document.getElementById('customer_select').value;
            const addressDisplay = document.getElementById('customer_address_display');
            const customerNumberField = document.getElementById('customer_number');
            const buyerRouteIdField = document.getElementById('buyer_route_id');

            // Eine versendete Rechnung behält ihre gespeicherte Anschrift und Leitweg-ID: Das Formular
            // überschreibt beim Laden nichts aus den Stammdaten (nur die Kundennummer wird angezeigt)
            if (document.getElementById('invoice_locked').value === 'true') {
                const savedCustomer = customersData[customerId];
                customerNumberField.value = savedCustomer ? savedCustomer.customer_number : '';
                return;
            }
            
            const customer = customersData[customerId];
            // Leitweg-ID: Die des Kunden gilt (nicht änderbar). Hat er keine, ist das Feld frei; beim geladenen Kunden steht der gespeicherte Wert darin
            const ownRouteId = customer ? customer.buyer_route_id : '';
            buyerRouteIdField.readOnly = !customer || ownRouteId !== '';
            buyerRouteIdField.value = ownRouteId || (customer && customerId === loadedCustomerId ? loadedRouteId : '');

            if (!customerId) {
                addressDisplay.textContent = '';
                customerNumberField.value = '';
                return;
            }
            
            if (customer) {
                const displayName = customer.company || customer.name;
                let address = displayName + '\\n';
                if (customer.address_line1) address += customer.address_line1 + '\\n';
                if (customer.street) address += customer.street + '\\n';
                if (customer.postal || customer.city) address += (customer.postal + ' ' + customer.city).trim();
                
                addressDisplay.textContent = address;
                customerNumberField.value = customer.customer_number;
            }
        }
        
        // Update bank details
        function updateBankDetails() {
            const bankId = document.getElementById('bank_account_select').value;
            const bankDetails = document.getElementById('bank_details');
            
            if (!bankId) {
                bankDetails.textContent = '';
                return;
            }
            
            const bank = banksData[bankId];
            if (bank) {
                setLines(bankDetails, [
                    ['Bank', bank.bank_name],
                    ['IBAN', bank.iban],
                    ['BIC', bank.bic]
                ]);
            }
        }
        
        // Toggle XRechnung fields visibility
        function toggleXRechnungFields() {
            const fields = document.getElementById('xrechnung_fields');
            const toggle = document.getElementById('xrechnung_toggle');
            if (fields.style.display === 'none') {
                fields.style.display = 'block';
                toggle.textContent = '\u25BC';
            } else {
                fields.style.display = 'none';
                toggle.textContent = '\u25B6';
            }
        }
        
        // Das Zahlungsziel der Maske – Anzeige und Speichern lesen es hier: eine lesbare ganze Zahl bleibt, wie sie ist (auch 0 = sofort fällig),
        // ein leeres oder unlesbares Feld ist 14 (die Vorgabe der Maske)
        function readPaymentTermDays() {
            const days = parseInt(document.getElementById('payment_term_days').value);
            return Number.isNaN(days) ? 14 : days;
        }

        // Rechnungsdatum („JJJJ-MM-TT“) plus Tage als „JJJJ-MM-TT“ – die Anzeige und der Rückfall beim Speichern rechnen die Fälligkeit hier. new Date liest das Datum als
        // Mitternacht UTC, darum wird in UTC gerechnet und gelesen: mit Ortszeit ergäbe Zahlungsziel 0 westlich von UTC den Vortag und ein Ziel über den Beginn der Sommerzeit
        // einen Tag zu früh. Ein Datum, das sich nicht rechnen lässt (absurd großes Ziel), bleibt leer.
        function dueDateAfter(invoiceDate, days) {
            const date = new Date(invoiceDate);
            date.setUTCDate(date.getUTCDate() + days);
            if (Number.isNaN(date.getTime())) return '';
            const year = date.getUTCFullYear();
            const month = String(date.getUTCMonth() + 1).padStart(2, '0');
            const day = String(date.getUTCDate()).padStart(2, '0');
            return year + '-' + month + '-' + day;
        }

        // Beide stehen als „JJJJ-MM-TT“ da; ein leeres Feld liegt nie davor
        function dueTooEarly(due) {
            return due !== '' && due < document.getElementById('invoice_date').value;
        }

        // Fälligkeit = Rechnungsdatum + Zahlungsziel. Eine Fälligkeit von Hand (data-by-hand) bleibt stehen, und das Zahlungsziel folgt ihr – auch wenn sich danach das
        // Rechnungsdatum ändert; wer ein Zahlungsziel einträgt, lässt wieder die Maske rechnen
        function updatePaymentDueDate() {
            const invoiceDate = document.getElementById('invoice_date').value;
            const due = document.getElementById('payment_due_date');
            if (!invoiceDate) return;
            if (due.hasAttribute('data-by-hand')) {
                const term = document.getElementById('payment_term_days');
                term.value = (Date.parse(due.value) - Date.parse(invoiceDate)) / 86400000;       // beide sind Mitternacht UTC: ganze Tage
                updatePaymentText();
                updatePaymentHint();
            } else {
                due.value = dueDateAfter(invoiceDate, readPaymentTermDays());
            }
        }
        document.getElementById('payment_due_date').addEventListener('input', function() {
            this.removeAttribute('data-by-hand');
            if (!this.value) {                                // geleert oder halb getippt: nichts einsetzen, solange jemand tippt
                updatePaymentHint();
                return;
            }
            this.setAttribute('data-by-hand', '1');
            updatePaymentDueDate();
        });
        document.getElementById('payment_term_days').addEventListener('input', function() {
            document.getElementById('payment_due_date').removeAttribute('data-by-hand');
        });

        document.getElementById('invoice_date').addEventListener('change', updatePaymentDueDate);
        document.getElementById('payment_term_days').addEventListener('input', updatePaymentDueDate);
        
        // Initial due date calculation (eine versendete Rechnung ohne Fälligkeit bleibt ohne)
        if (document.getElementById('invoice_locked').value !== 'true') updatePaymentDueDate();

        function skontoSet() {
            return parseFloat(document.getElementById('discount_percentage').value) > 0
                   && parseInt(document.getElementById('discount_days').value) > 0;
        }

        // Der Zahlungshinweis folgt Zahlungsziel und Skonto, solange er ein Standardtext ist (db/payment_terms.py); einen eigenen Text ändert die Maske nie
        const paymentTexts = __PAYMENT_TEXTS__;
        function updatePaymentText() {
            const terms = document.getElementById('payment_terms');
            const known = terms.value.trim().replace(/von \\d+ Tagen/, 'von {days} Tagen');
            if (terms.disabled || !Object.values(paymentTexts).includes(known)) return;
            const days = readPaymentTermDays();
            terms.value = skontoSet() ? paymentTexts.skonto : days <= 0 ? paymentTexts.now
                          : days === 1 ? paymentTexts.one : paymentTexts.many.replace('{days}', days);
        }
        // Ein eigener Text, der dem Zahlungsziel oder der Zahlungsart widerspricht, und eine Fälligkeit vor dem Rechnungsdatum: Hinweis darunter (Entwurf)
        function updatePaymentHint() {
            const text = document.getElementById('payment_terms').value;
            const days = readPaymentTermDays();
            const skontoDays = skontoSet() ? parseInt(document.getElementById('discount_days').value) : null;
            const named = Array.from(text.matchAll(/(\\d+)\\s*(?:Kalender)?Tag/gi), m => parseInt(m[1])).filter(n => n !== skontoDays);
            const notes = [];
            if (dueTooEarly(document.getElementById('payment_due_date').value)) notes.push('Die Fälligkeit liegt vor dem Rechnungsdatum.');
            if (named.length && !named.includes(days)) {
                notes.push('Der Zahlungshinweis nennt eine andere Frist als das Zahlungsziel (' + days + (days === 1 ? ' Tag).' : ' Tage).'));
            }
            const means = document.getElementById('payment_means');
            if (['10', '48'].includes(means.value) && /überweis/i.test(text)) {
                notes.push('Der Zahlungshinweis bittet um eine Überweisung, die Zahlungsart ist „' + means.options[means.selectedIndex].textContent + '“.');
            }
            const hint = document.getElementById('payment_terms_hint');
            hint.textContent = notes.join(' ');
            hint.hidden = !notes.length || document.getElementById('invoice_locked').value === 'true';
        }
        ['payment_term_days', 'discount_percentage', 'discount_days'].forEach(function(id) {
            document.getElementById(id).addEventListener('input', updatePaymentText);
        });
        ['payment_term_days', 'discount_percentage', 'discount_days', 'payment_terms', 'payment_means'].forEach(function(id) {
            document.getElementById(id).addEventListener('input', updatePaymentHint);
        });
        updatePaymentHint();

        // Skonto gesetzt, der Zahlungshinweis sagt aber „ohne Abzug“: Hinweis unter dem Skonto-Feld (Text über textContent)
        function updateSkontoHint() {
            const terms = document.getElementById('payment_terms');
            const text = terms.value.toLowerCase();
            const contradicts = skontoSet() && !terms.disabled && (text.includes('ohne jeden abzug') || text.includes('ohne abzug'));
            const hint = document.getElementById('skonto_hint');
            hint.textContent = contradicts ? 'Der Zahlungshinweis sagt „ohne Abzug“ – bitte zum Skonto passend ändern.' : '';
            hint.hidden = !contradicts;
        }
        ['discount_percentage', 'discount_days', 'payment_terms'].forEach(function(id) {
            document.getElementById(id).addEventListener('input', updateSkontoHint);
        });
        updateSkontoHint();
        
        // Attach listeners to tax rate
        document.getElementById('tax_rate').addEventListener('input', calculateTotals);
        
        // Attach listeners to initial row
        document.querySelectorAll('.invoice-item-row').forEach(attachCalculationListeners);
        
        // Initial calculation
        calculateTotals();
        artMark();
        
        // Initialize own company (load logo and data for preselected company)
        updateOwnCompany();
        
        // Was die Maske aus ihren Feldern ableitet, neu bestimmen; eine eingegebene Leitweg-ID bleibt
        function docRefresh() {
            const routeId = document.getElementById('buyer_route_id');
            const typed = routeId.value;
            updateOwnCompany();
            updateCustomerAddress();
            if (!routeId.readOnly) routeId.value = typed;
            updateBankDetails();
            mixHeadChange();                   // der Satz im Kopf und alle Summen
            artMark();
            updatePaymentHint();
            updateSkontoHint();
        }

        function showConfirm(text, onOk) { appConfirm(text, onOk); }
        
        // Save invoice to database
        function saveInvoice() {
            // Check if we're editing an existing invoice
            const invoiceId = document.getElementById('invoice_id').value;
            const isEdit = invoiceId !== '';

            // Versendete Rechnung: Betraege, Positionen, Nummer, Datum und Kunde sind gesperrt (der Server
            // lehnt jede Aenderung daran ab) - geschickt wird nur, was sich noch aendern laesst UND was der
            // Nutzer geaendert hat; die Anschrift nur auf ausdruecklichen Wunsch (Kaestchen). Das Speichern
            // ist hier ein Berichtigen: nach Rueckfrage, mit der Fassung, die diese Maske geladen hat
            if (isEdit && document.getElementById('invoice_locked').value === 'true') {
                const current = {
                    paymentTerms: document.getElementById('payment_terms').value,
                    orderNumber: document.getElementById('order_number').value || null,
                    buyerReference: document.getElementById('buyer_route_id').value || null,
                    deliveryDate: document.getElementById('delivery_date').value || null,
                    serviceDateEnd: document.getElementById('service_date_end').value || null
                };
                const changes = {invoiceId: parseInt(invoiceId),
                                 documentVersion: parseInt(document.getElementById('document_version').value)};
                Object.keys(current).forEach(function(key) {
                    if ((current[key] || '') !== (initialOpenFields[key] || '')) changes[key] = current[key];
                });
                const refresh = document.getElementById('refresh_address');
                if (refresh && refresh.checked) changes.refreshAddress = true;
                if (Object.keys(changes).length === 2) {         // nur die ID und die Fassung: nichts geändert
                    showMessage('Es wurde nichts geändert.', 'info');
                    return;
                }
                // Das Leistungsdatum ist Pflicht: geleert wird es nicht (ein leeres, unverändertes - Import - schon)
                if ('deliveryDate' in changes && !changes.deliveryDate) {
                    showMessage(__DELIVERY_DATE_MESSAGE__, 'error');
                    document.getElementById('delivery_date').focus();
                    return;
                }
                // Das Ende des Leistungszeitraums liegt nicht vor dem Leistungsdatum (ein Ende am Beginn ist kein Zeitraum); geprüft nur, wenn eines von beiden geändert ist
                if (('serviceDateEnd' in changes || 'deliveryDate' in changes) && current.serviceDateEnd && current.deliveryDate
                        && current.serviceDateEnd < current.deliveryDate) {
                    showMessage(__SERVICE_PERIOD_MESSAGE__, 'error');
                    document.getElementById('service_date_end').focus();
                    return;
                }
                showConfirm(__CORRECT_QUESTION__, function() { sendInvoice(changes, isEdit, invoiceId); });
                return;
            }

            // Get selected own company ID
            const ownCompanyId = document.getElementById('own_company_select').value;
            if (!ownCompanyId) {
                showMessage('Bitte wählen Sie eine eigene Firma aus.', 'error');
                return;
            }
            
            // Get selected customer
            const customerId = document.getElementById('customer_select').value;
            if (!customerId) {
                showMessage('Bitte wählen Sie einen Kunden aus.', 'error');
                return;
            }
            
            // Get invoice number
            const invoiceNumber = document.getElementById('invoice_number').value.trim();
            if (!invoiceNumber) {
                showMessage('Bitte geben Sie eine Rechnungsnummer ein.', 'error');
                return;
            }
            
            // Get invoice date
            const invoiceDate = document.getElementById('invoice_date').value;
            if (!invoiceDate) {
                showMessage('Bitte wählen Sie ein Rechnungsdatum.', 'error');
                return;
            }
            
            if (!document.getElementById('delivery_date').value) {
                showMessage('Bitte geben Sie das Leistungsdatum an (Pflichtangabe nach § 14 UStG).', 'error');
                document.getElementById('delivery_date').focus();
                return;
            }
            // Das Ende des Leistungszeitraums liegt nicht vor dem Leistungsdatum (der Server prüft es ebenso)
            const serviceDateEnd = document.getElementById('service_date_end').value;
            if (serviceDateEnd && serviceDateEnd < document.getElementById('delivery_date').value) {
                showMessage(__SERVICE_PERIOD_MESSAGE__, 'error');
                document.getElementById('service_date_end').focus();
                return;
            }

            // Steuersatz NaN-sicher lesen (0% darf nicht zu 19% werden).
            // Kleinunternehmer (§19): keine USt -> effektiver Satz 0, Flag showTax=false.
            const showTax = document.getElementById('show_tax').checked;
            const _tr = parseFloat(document.getElementById('tax_rate').value);
            const taxRate = showTax ? (isNaN(_tr) ? 19 : _tr) : 0;

            // Steuersatz je Position: Jede Position schickt den Satz ihrer Auswahl, dazu kommt taxMode; ohne das Häkchen bleibt alles, wie es war
            const mixed = mixOn();

            // Collect items
            if (!docRowsReady()) return;
            const items = [];
            document.querySelectorAll('.invoice-item-row').forEach((row, index) => {
                const description = rowText(row);
                if (description.trim()) {  // Only include rows with description
                    const item = {
                        position: index + 1,
                        quantity: rowQuantity(row),
                        unit: row.querySelector('.item-unit').value,
                        description: description,
                        unitPrice: rowPrice(row),
                        totalPrice: rowCents(row) / 100,
                        taxRate: mixed ? mixRowRate(row) : taxRate
                    };
                    // Ein Steuersatz aus den Stammdaten, den der Satz allein nicht trägt, geht mit seiner ID mit (als letzter Schlüssel der Position)
                    if (mixed && mixRowEntry(row) !== null) item.taxRateId = mixRowEntry(row);
                    items.push(item);
                }
            });
            
            if (items.length === 0) {
                showMessage('Bitte fügen Sie mindestens eine Position hinzu.', 'error');
                return;
            }
            
            // Get bank account ID
            const bankAccountId = document.getElementById('bank_account_select').value || null;
            
            // Get payment terms
            const paymentTermDays = readPaymentTermDays();
            const paymentTerms = document.getElementById('payment_terms').value;
            
            // Calculate due date
            const dueDateField = document.getElementById('payment_due_date').value;
            let dueDate = dueDateField;
            if (!dueDate && invoiceDate) {
                dueDate = dueDateAfter(invoiceDate, paymentTermDays);
            }
            
            // Collect invoice data
            const invoiceData = {
                invoiceNumber: invoiceNumber,
                // Die vorgeschlagene Nummer: bleibt sie unverändert, vergibt der Server beim Speichern frisch
                numberSuggestion: isEdit ? null : (document.getElementById('number_suggestion').value || null),
                invoiceDate: invoiceDate,
                customerId: parseInt(customerId),
                customerNumber: document.getElementById('customer_number').value,
                ownCompanyId: parseInt(ownCompanyId),
                buyerReference: document.getElementById('buyer_route_id').value || null,
                paymentTerms: paymentTerms,
                paymentTermsDays: paymentTermDays,
                dueDate: dueDate,
                bankAccountId: bankAccountId ? parseInt(bankAccountId) : null,
                netAmount: docTotals.net,
                taxRate: taxRate / 100,  // Convert percentage to decimal
                showTax: showTax,        // false = Kleinunternehmer (§19), keine USt-Zeile
                taxAmount: docTotals.tax,
                grossAmount: docTotals.gross,
                currency: 'EUR',
                items: items,
                // XRechnung optional fields
                orderNumber: document.getElementById('order_number').value || null,
                deliveryDate: document.getElementById('delivery_date').value || null,
                discountPercentage: parseFloat(document.getElementById('discount_percentage').value) || null,
                discountDays: parseInt(document.getElementById('discount_days').value) || null
            };
            
            // Leistungszeitraum und Zahlungsart gehen nur mit, wenn gesetzt (kein Ende bzw. Überweisung heißt: nichts schicken – der Server liest fehlend wie leer);
            // so bleibt der Payload ohne sie, wie er war
            if (serviceDateEnd) invoiceData.serviceDateEnd = serviceDateEnd;
            if (document.getElementById('payment_means').value) invoiceData.paymentMeans = document.getElementById('payment_means').value;

            if (mixed) invoiceData.taxMode = 'mixed';

            // Add invoice ID if editing
            if (isEdit) {
                invoiceData.invoiceId = parseInt(invoiceId);
                invoiceData.loadedState = document.getElementById('loaded_state').value;
            } else {
                invoiceData.maskId = document.getElementById('mask_id').value;
            }
            // Ohne das Häkchen schickt der Kopf den Eintrag, den der Satz allein nicht trägt, als letzten Schlüssel (alle Positionen tragen ihn); ohne Steuerausweis nie
            if (!mixed && showTax && mixHeadEntry() !== null) invoiceData.taxRateId = mixHeadEntry();

            // Eine Fälligkeit von Hand bleibt stehen, auch wenn das Rechnungsdatum danach wandert: Liegt sie davor, fragt die Maske und zeigt das Feld (bei den Zusatzdaten)
            if (dueTooEarly(dueDate)) {
                if (document.getElementById('xrechnung_fields').style.display === 'none') toggleXRechnungFields();
                showConfirm('Die Fälligkeit ' + dueDate.split('-').reverse().join('.') + ' liegt vor dem Rechnungsdatum. Trotzdem speichern?',
                            function() { sendInvoice(invoiceData, isEdit, invoiceId); });
                return;
            }
            sendInvoice(invoiceData, isEdit, invoiceId);
        }

        // Send to server
        function sendInvoice(invoiceData, isEdit, invoiceId) {
            if (docSending) return;
            docSending = true;
            const sent = docState();
            fetch('/invoice/save', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(invoiceData)
            })
            .then(response => response.json())
            .then(data => {
                docSending = false;
                if (docAgain(data, 'eine Rechnung', saveInvoice)) return;
                if (data.success) {
                    // Stay in grid view with this invoice selected
                    const redirectId = isEdit ? invoiceId : String(data.invoice_id);
                    const target = '/invoice?id=' + redirectId;
                    // Der Vorschlag war inzwischen vergeben: die Maske zeigt die Nummer, die gilt
                    const otherNumber = !isEdit && data.invoice_number && data.invoice_number !== invoiceData.invoiceNumber;
                    docSaved(sent, function() {
                        if (otherNumber) document.getElementById('invoice_number').value = data.invoice_number;
                        // Ein zweites Speichern, bevor neu geladen ist, ändert diese Rechnung, statt eine weitere anzulegen
                        document.getElementById('invoice_id').value = redirectId;
                        if (data.loadedState) document.getElementById('loaded_state').value = data.loadedState;
                        // Berichtigt: die Maske kennt jetzt die neue Fassung und vergleicht mit den Werten, die sie geschickt hat
                        if (data.documentVersion) document.getElementById('document_version').value = data.documentVersion;
                        Object.keys(initialOpenFields).forEach(function(key) { if (key in invoiceData) initialOpenFields[key] = invoiceData[key]; });
                        // Das bisherige PDF zeigte den alten Stand und ist entfernt: Es gibt nichts mehr herunterzuladen
                        if (data.documentRemoved) {
                            document.getElementById('pdf_exists').value = 'false';
                            document.getElementById('xml_exists').value = 'false';
                        }
                    });
                    // Gespeichert, aber mit Hinweis (z. B. veraltetes PDF): kurz anzeigen, dann weiter
                    if (data.warning) {
                        docDone(target, data.warning, 'warn', 4000);
                    } else if (otherNumber) {
                        docDone(target, 'Gespeichert mit der Rechnungsnummer ' + data.invoice_number
                                        + ' (der Vorschlag ' + invoiceData.invoiceNumber + ' war inzwischen vergeben).', 'info', 3500);
                    } else if (data.documentVersion) {
                        docDone(target, 'Berichtigt: Fassung ' + data.documentVersion
                                        + '. Die neue Fassung muss dem Kunden erneut zugehen.', 'success', 2500);
                    } else {
                        docDone(target);
                    }
                } else {
                    showMessage('Fehler beim Speichern: ' + (data.error || 'Unbekannter Fehler'), 'error');
                }
            })
            .catch(err => {
                docSending = false;
                showMessage('Fehler beim Speichern: ' + err, 'error');
                console.error('Save error:', err);
            });
        }
        
        // PDF (und E-Rechnung) erzeugen und anschliessend echt herunterladen
        function generatePDF() {
            const invoiceId = document.getElementById('invoice_id').value;
            if (!invoiceId) {
                showMessage('Bitte speichern Sie die Rechnung zuerst, bevor Sie ein PDF erstellen.', 'warn');
                return;
            }
            if (docBlocked(true)) return;
            const pdfExists = document.getElementById('pdf_exists').value === 'true';
            if (pdfExists && document.getElementById('invoice_locked').value === 'true') {
                downloadPDF();                 // das Dokument einer versendeten Rechnung bleibt, wie es ist
            } else if (pdfExists) {
                showConfirm('PDF-Datei existiert bereits. Überschreiben und neu generieren?', function() {
                    _runPDFGeneration(invoiceId);
                });
            } else {
                _runPDFGeneration(invoiceId);
            }
        }
        function _runPDFGeneration(invoiceId) {
            fetch('/invoice/pdf_generate?id=' + invoiceId, {method: 'POST'})
                .then(response => response.json())
                .then(data => {
                    if (data.success) {
                        document.getElementById('pdf_exists').value = 'true';
                        // Ein Entwurf, zu dem keine XRechnung entstand, hat auch keine frühere mehr; eine versendete Rechnung behält ihre
                        if (data.xml_filename || document.getElementById('invoice_locked').value !== 'true') {
                            document.getElementById('xml_exists').value = String(!!data.xml_filename);
                        }
                        showMessage('PDF erstellt: ' + data.filename
                                    + (data.warning ? ' (' + data.warning + ')' : ''), 'success');
                        downloadInvoiceFiles(invoiceId, !!data.xml_filename);
                    } else {
                        showMessage('Fehler beim Erstellen der PDF: ' + (data.error || 'Unbekannter Fehler'), 'error');
                    }
                })
                .catch(function(err) {
                    showMessage('Fehler: ' + err.message, 'error');
                });
        }
        // Echter Download der abgelegten Dateien (todo #1) - kein Server-Link,
        // sondern die Datei selbst.
        function downloadInvoiceFiles(invoiceId, withXml) {
            const notify = function(text, type) { showMessage(text, type); };
            appDownload('/invoice/pdf_download?id=' + invoiceId, notify);
            if (withXml) appDownload('/invoice/xml_download?id=' + invoiceId, notify);
        }
        // Herunterladen ohne Neuerzeugung (todo #3)
        function downloadPDF() {
            const invoiceId = document.getElementById('invoice_id').value;
            if (!invoiceId) {
                showMessage('Bitte speichern Sie die Rechnung zuerst.', 'warn');
                return;
            }
            if (docBlocked(true)) return;
            if (document.getElementById('pdf_exists').value !== 'true') {
                showMessage('Kein PDF vorhanden - bitte zuerst erzeugen.', 'error');
                return;
            }
            downloadInvoiceFiles(invoiceId,
                document.getElementById('xml_exists').value === 'true');
        }

        __SAVED_STATE__
    </script>
    '''.replace('__CORRECT_QUESTION__', script_json(CORRECT_QUESTION)
                ).replace('__DELIVERY_DATE_MESSAGE__', script_json(DELIVERY_DATE_MESSAGE)
                ).replace('__SERVICE_PERIOD_MESSAGE__', script_json(SERVICE_PERIOD_MESSAGE)
                ).replace('__PAYMENT_TEXTS__', script_json(payment_text_templates())
                ).replace('__SAVED_STATE__', saved_state_script(outdated, 'Berichtigen' if locked else 'Speichern'))

    # Einer Stornorechnung lassen sich keine Zahlungen zuordnen: statt des Kastens ein Hinweis – solange das Guthaben des
    # Kunden aber offen ist oder es Erstattungen gibt, der Kasten „Erstattung“
    if is_storno:
        s += _refund_box_html(db, invoice_id, existing_invoice, existing_payments, storno_credit, all_movements)

    # Einer Rechnung mit negativem Betrag lässt sich nur eine Auszahlung zuordnen, keine Zahlung
    is_credit_note = bool(is_edit_mode and invoice_id) and is_credit_note_row(existing_invoice)
    if is_credit_note:
        s += _payout_box_html(db, invoice_id, existing_invoice, existing_payments, invoice_status, all_movements)

    # Payment history section (edit mode only)
    if is_edit_mode and invoice_id and not is_storno and not is_credit_note:
        amount_due = existing_invoice[39] if existing_invoice else 0
        skonto_of = db.get_invoice_skonto(invoice_id)          # das Skonto, das Zuordnungen dieser Rechnung ausgebucht haben: {ID der Zuordnung: Euro}
        s += f'''
    <div style="margin: 30px 0; padding: 20px; border: 1px solid #ddd; border-radius: 4px;">
        <h3>Zahlungsverknüpfungen</h3>
'''
        findings = db.find_payment_inconsistencies(invoice_id)
        if findings:
            s += ('        <div class="warnColor"><strong>Zahlungszuordnung prüfen:</strong><ul>\n'
                  + ''.join(f'            <li>{_html.escape(f["text"])}</li>\n' for f in findings)
                  + '        </ul>Alle Rechnungen mit Unstimmigkeiten zeigt die Prüfung unter '
                  '<a href="/miscellaneous?check_payments=1">Daten</a>.</div>\n')
            s += _rebuild_box_html(db, invoice_id, existing_invoice[35],
                                   mixed=has_mixed_rates(existing_invoice[InvoiceCol.MIXED_TAX_RATES]),
                                   entry=db.invoice_entry_accounts(invoice_id))
            rebuild_script = _REBUILD_SCRIPT.replace('__CONFIRM__', script_json(REBUILD_CONFIRM_QUESTION))
        if existing_payments:
            total_paid = sum(p[3] for p in existing_payments)
            s += '''        <table style="width:100%; border-collapse:collapse;">
            <tr style="background:#f5f5f5;">
                <th style="padding:6px 8px; text-align:left;">Datum</th>
                <th style="padding:6px 8px; text-align:left;">Buchung</th>
                <th style="padding:6px 8px; text-align:right;">Betrag</th>
                <th style="padding:6px 8px;"></th>
            </tr>
'''
            for p in existing_payments:
                pid, _, booking_id, amount, pay_date, notes, booking_ref = p
                # Eine Zuordnung, die mit Skonto geschlossen hat: unter dem Geld, das geflossen ist, der Betrag, der als Skonto ausgebucht ist
                skonto_note = f'<div class="hint">+ Skonto {fmt_eur(skonto_of[pid])}</div>' if pid in skonto_of else ''
                s += f'''            <tr>
                <td style="padding:6px 8px;">{_html.escape(str(pay_date or "–"))}</td>
                <td style="padding:6px 8px;">#{_html.escape(str(booking_id), quote=True)} {_html.escape(str(booking_ref or ""))}</td>
                <td style="padding:6px 8px; text-align:right;">{fmt_eur(amount)}{skonto_note}</td>
                <td style="padding:6px 8px; text-align:center;">
                    <a href="javascript:void(0);" onclick="deletePayment({pid})" style="color:#c00;">✕ Entfernen</a>
                </td>
            </tr>
'''
            s += f'''            <tr style="font-weight:bold; border-top:2px solid #ccc;">
                <td colspan="2" style="padding:6px 8px;">Gezahlt gesamt</td>
                <td style="padding:6px 8px; text-align:right;">{fmt_eur(total_paid)}</td>
                <td></td>
            </tr>
'''
            total_skonto = sum(skonto_of.values())
            if total_skonto > 0:
                s += f'''            <tr style="font-weight:bold;">
                <td colspan="2" style="padding:6px 8px;">Skonto</td>
                <td style="padding:6px 8px; text-align:right;">{fmt_eur(total_skonto)}</td>
                <td></td>
            </tr>
'''
            s += f'''            <tr style="font-weight:bold;">
                <td colspan="2" style="padding:6px 8px;">Noch offen</td>
                <td style="padding:6px 8px; text-align:right; color:{"#c00" if (amount_due or 0) > 0.01 else "#2a2"};">{fmt_eur(amount_due or 0)}</td>
                <td></td>
            </tr>
        </table>
'''
        else:
            s += '        <p><em>Keine Zahlungen verknüpft.</em></p>\n'

        # Zahlungs-Aktionen (todo #2): neue Zahlung verbuchen (vorbefüllte
        # Buchungsmaske) oder eine vorhandene Buchung mit freiem Rest zuordnen
        # (Import-Fall). "Bezahlt" ergibt sich automatisch aus der Zuordnung.
        is_invoice_doc = (len(existing_invoice) <= 45
                          or existing_invoice[45] != 'quote')
        # Zahlbar ist eine Rechnung erst ab „versendet“ (PAYABLE_STATUSES; 'partial' ist
        # schon auf 'partial_payment' abgebildet): Davor steht sie noch nicht in den Büchern.
        payable = (is_invoice_doc
                   and invoice_status in PAYABLE_STATUSES
                   and (amount_due is None or amount_due > 0))
        if is_invoice_doc and invoice_status in ('draft', 'finalized'):
            s += ('        <p class="hint">Zahlungen lassen sich erst zuordnen, wenn die '
                  'Rechnung versendet ist.</p>\n')
        if payable:
            open_due = (amount_due if amount_due is not None
                        else (existing_invoice[38] or 0))
            # Ist für den Steuersatz kein Erlöskonto hinterlegt (z. B. 5 %, 16 %), wählt der
            # Nutzer es hier – für „Verknüpfen“ und, per Adresse mitgegeben, für die Maske
            choice = revenue_coa_choice(db, existing_invoice[35],
                                        mixed=has_mixed_rates(existing_invoice[InvoiceCol.MIXED_TAX_RATES]),
                                        entry=db.invoice_entry_accounts(invoice_id))
            if choice:
                s += (f'        <p class="hint">{choice[1]}</p>\n'
                      f'        <p><label>Erlöskonto: {choice[0]}</label></p>\n')
            s += (f'        <p><a href="/transactions?from_invoice={invoice_id}" '
                  'class="coloredButton btn-sm bg-green" onclick="return bookPayment(this)">'
                  '💶 Zahlung verbuchen</a></p>\n')
            # Skonto (2.9.0): was die Rechnung vorsieht (mit der Frist), oder der feste Satz, warum sich keines ausbuchen lässt. Nur mit Skonto-Bedingungen steht hier etwas;
            # die Häkchen der Kandidaten gibt es nur, wo die Rechnung ein Skonto zulässt (``skonto_bookable``). Die Seite hängt nicht daran.
            try:
                skonto_html, skonto_bookable = _skonto_info_html(db.skonto_offer(invoice_id), existing_invoice[2], open_due, today_iso)
            except Exception:
                traceback.print_exc()               # der volle Fehler nur ins Server-Log
                skonto_html, skonto_bookable = '', False
            s += skonto_html
            linked_booking_ids = {p[2] for p in existing_payments}
            # Die Bewegungen, die laut Rechnungsnummer im Verwendungszweck, Betrag und Kunde zu dieser Rechnung passen, stehen zuerst (in der Rangfolge
            # von ``rank_movements``), danach die übrigen wie bisher; die Begründung steht klein unter dem Auftraggeber. Der Haken „✓“ bei
            # gleichem Betrag bleibt. Es wird nur vorgeschlagen – zugeordnet wird mit „Verknüpfen“.
            try:
                suggested = [(pair, movement) for pair, movement in db.suggest_bookings_for_invoice(invoice_id)
                             if movement['id'] not in linked_booking_ids]
            except Exception:                       # die Rechnungsseite hängt nicht an den Vorschlägen
                traceback.print_exc()               # der volle Fehler nur ins Server-Log
                suggested = []
            reasons = {movement['id']: reason_text(pair) for pair, movement in suggested}
            candidates, more_movements = _offered_movements(
                lambda limit: db.get_unallocated_bank_bookings(existing_invoice[13], limit=limit, amount=open_due), linked_booking_ids, all_movements,
                first=[(m['id'], m['date'], m['recipient'], m['contact_id'], from_minor(m['total_minor']), from_minor(m['amount_minor'])) for _pair, m in suggested])
            if candidates:
                s += '''        <h4 id="movements">Vorhandene Buchung verknüpfen</h4>
        <table style="width:100%; border-collapse:collapse;">
            <tr style="background:#f5f5f5;">
                <th style="padding:6px 8px; text-align:left;">Datum</th>
                <th style="padding:6px 8px; text-align:left;">Empfänger/Auftragg.</th>
                <th style="padding:6px 8px; text-align:right;">Betrag</th>
                <th style="padding:6px 8px; text-align:right;">Frei</th>
                <th style="padding:6px 8px; text-align:right;">Zuordnen</th>
                <th style="padding:6px 8px;"></th>
            </tr>
'''
                for c in candidates:
                    b_id, b_date, b_recipient, _, b_amount, b_free = c
                    default_alloc = min(open_due, b_free)
                    match_mark = ' ✓' if b_free == open_due else ''
                    reason_html = f'<div class="hint">{_html.escape(reasons[b_id])}</div>' if b_id in reasons else ''
                    # Das Häkchen „Rest … als Skonto ausbuchen“ (versteckt, nie angehakt): das Skript zeigt es, wenn der Rest nach dem eingegebenen Betrag ins Skonto passt
                    skonto_row = oninput = ''
                    if skonto_bookable:
                        skonto_row = skonto_check_html(f'paySkontoRow_{int(b_id)}', f'paySkonto_{int(b_id)}', f'paySkontoRest_{int(b_id)}',
                                                       data=f' data-free="{format_plain(round_minor(to_minor(b_free), 2))}"')
                        oninput = f' oninput="skoInvoiceRow({int(b_id)})"'
                    s += f'''            <tr>
                <td style="padding:6px 8px;">{_html.escape(str(b_date or "–"))}</td>
                <td style="padding:6px 8px;">{_html.escape(str(b_recipient or ""))}{reason_html}</td>
                <td style="padding:6px 8px; text-align:right;">{fmt_eur(b_amount)}</td>
                <td style="padding:6px 8px; text-align:right;">{fmt_eur(b_free)}{match_mark}</td>
                <td style="padding:6px 8px; text-align:right;"><input type="number" step="0.01" class="noButtons" id="payAmount_{b_id}" value="{default_alloc:.2f}" style="width:90px; text-align:right;"{oninput}>{skonto_row}</td>
                <td style="padding:6px 8px;"><button onclick="linkPayment({b_id}, this)" class="coloredButton btn-sm bg-blue">Verknüpfen</button></td>
            </tr>
'''
                s += '        </table>\n' + (_more_movements_html(invoice_id, all_movements) if more_movements else '')
                if skonto_bookable:
                    s += ('        <script>var SKO_ROWS = ' + script_json([int(c[0]) for c in candidates]) + ';\n'
                          + SKONTO_JS + SKONTO_INVOICE_JS + 'skoInvoiceInit();\n        </script>\n')

        s += f'''    </div>
    <script>
        // Das gewählte Erlöskonto ('' = es gibt kein Feld: die Kontierung ergibt sich aus der
        // Rechnung; null = Feld ohne Wahl, der Nutzer wurde darauf hingewiesen)
        function revenueCoaChoice() {{
            const field = document.getElementById('revenueCoa');
            if (!field) return '';
            if (!field.value) {{
                showMessage('Bitte ein Erlöskonto wählen.', 'error');
                return null;
            }}
            return field.value;
        }}
        function bookPayment(link) {{
            const coa = revenueCoaChoice();
            if (coa === null) return false;
            link.href = '/transactions?from_invoice={invoice_id}'
                + (coa ? '&revenue_coa_id=' + encodeURIComponent(coa) : '');
            return true;
        }}
        function linkPayment(bookingId, button) {{
            const amount = parseFloat(document.getElementById('payAmount_' + bookingId).value);
            if (!amount || amount <= 0) {{
                showMessage('Betrag muss größer 0 sein.', 'error');
                return;
            }}
            const coa = revenueCoaChoice();
            if (coa === null) return;
            const payload = {{invoice_id: {invoice_id}, transaction_id: bookingId,
                             amount_paid: amount}};
            if (coa) payload.revenue_coa_id = parseInt(coa, 10);
            const skontoBox = document.getElementById('paySkonto_' + bookingId);
            if (skontoBox && skontoBox.checked) payload.skonto = true;   // nur mit dem Haken, nie von sich aus
            button.disabled = true;   // ein Doppelklick ordnet nicht doppelt zu
            fetch('/invoice/link-payment', {{
                method: 'POST',
                headers: {{'Content-Type': 'application/json'}},
                body: JSON.stringify(payload)
            }})
            .then(r => r.json())
            .then(data => {{
                if (data.success) {{ location.reload(); }}
                else {{
                    button.disabled = false;
                    showMessage('Fehler: ' + (data.error || 'Unbekannt'), 'error');
                }}
            }})
            .catch(error => {{
                button.disabled = false;
                showMessage('Fehler: ' + appErrorText(error, 'Die Zahlung konnte nicht verknüpft werden.'), 'error');
            }});
        }}
        function deletePayment(paymentId) {{
            showConfirm({script_json(PAYMENT_CONFIRM_QUESTION)}, function() {{
                fetch('/invoice/delete-payment', {{
                    method: 'POST',
                    headers: {{'Content-Type': 'application/json'}},
                    body: JSON.stringify({{payment_id: paymentId}})
                }})
                .then(r => r.json())
                .then(data => {{
                    if (data.success) {{ location.reload(); }}
                    else {{ showMessage('Fehler: ' + (data.error || 'Unbekannt'), 'error'); }}
                }})
                .catch(error => {{ showMessage('Fehler: ' + appErrorText(error, 'Die Zahlungsverknüpfung wurde nicht entfernt.'), 'error'); }});
            }});
        }}
    </script>
'''

    # Steuersatz-Feld, USt-Häkchen und Vorbelegungshinweis stehen an ihrer Stelle im Formular (oben, beim Aufbau): Eine Ersetzung von Platzhaltern über die fertige
    # Seite träfe auch jeden Wert aus der Datenbank, der einen Platzhaltertext enthält (eine Bezeichnung, einen Kunden, einen Artikel).
    # Der Kasten steht voller Daten aus der Datenbank: Er kommt erst am Ende dazu – ebenso das
    # Skript zum Stornieren, das die Rechnungsnummer in seiner Rückfrage trägt
    if is_edit_mode and invoice_id:
        s += _versions_box_html(db, invoice_id)
        if cancel_script:
            s += '<script>\n' + cancel_script + '</script>\n'
        if rebuild_script:
            s += '<script>\n' + rebuild_script + '</script>\n'
    return s


# ── Fassungen und Protokoll ──────────────────────────────────────────────────

_REASON_LABELS = {'corrected': 'berichtigt', 'reopened': 'zurückgeholt'}
_SENT_UNTIL = re.compile(r'versendet bis (\d{4})-(\d{2})-(\d{2})')


def _german_date(day):
    return day.strftime('%d.%m.%Y') if day else '–'


def _download_link(invoice_id, year, filename, label):
    """Link, der eine abgelegte Fassung über ``appDownload`` lädt (``/invoice/version_download``). Er trägt den
    Jahresordner: Dieselbe Datei kann in zwei Jahresordnern liegen, der Name allein träfe den ersten."""
    url = (f'/invoice/version_download?id={int(invoice_id)}&file={quote(filename, safe="")}'
           f'&year={quote(year, safe="")}')
    return (f'<a href="javascript:void(0);" onclick="{_html.escape("appDownload(" + script_json(url) + ")")}">'
            f'{_html.escape(label)}</a>')


def _version_rows(db, invoice_id):
    """Die abgelegten Fassungen als Zeilen ``(Fassung, versendet bis, Anlass, [(Art, Jahresordner, Dateiname,
    vorhanden)])``: die in ``InvoiceDocumentVersions`` festgehaltenen (der Jahresordner steht im ``RelPath``), dazu
    die Dateien in ``Fassungen/<ID>``, zu denen es keine Tabellenzeile gibt (Altbestand aus 2.1.2) – die erscheinen
    ohne Fassungsnummer, mit dem Jahresordner, in dem sie liegen. „Vorhanden“ heißt: im Jahresordner der Zeile."""
    present = {(year, name) for name, _path, year in version_files(invoice_id)}
    grouped, known = {}, set()
    for version, kind, rel_path, _sha, archived_at, reason in db.get_document_versions(invoice_id):
        year, filename = rel_path.split('/', 1)[0], rel_path.rsplit('/', 1)[-1]
        known.add((year, filename))
        row = grouped.setdefault((version, archived_at, reason), [])
        row.append((kind.upper(), year, filename, (year, filename) in present))
    rows = [(version, _german_date(local_date(archived_at)), _REASON_LABELS.get(reason, reason or '–'), files)
            for (version, archived_at, reason), files in sorted(
                grouped.items(), key=lambda kv: (kv[0][0], str(kv[0][1] or '')))]
    loose = {}
    for year, filename in sorted(present - known):
        stem, extension = filename.rsplit('.', 1) if '.' in filename else (filename, '')
        loose.setdefault((year, stem), []).append((extension.upper(), year, filename, True))
    for (_year, stem), files in loose.items():
        found = _SENT_UNTIL.search(stem)
        until = '.'.join(reversed(found.groups())) if found else '–'
        rows.append(('–', until, '–', files))
    return rows


def _protocol_value(field, value):
    if field == 'PaymentTerms' and not value:            # die beiden sind zweierlei (``db/payment_terms.py``)
        return 'Standardtext' if value is None else 'kein Zahlungshinweis'
    if value is None or value == '':
        return '–'
    return STATUS_LABELS.get(value, value) if field == 'Status' else value


def _versions_box_html(db, invoice_id):
    """Kasten „Fassungen und Protokoll“ auf der Rechnungsseite: die abgelegten Fassungen (mit Download je
    Datei) und das Protokoll der Berichtigungen und Statuswechsel. Leer, wenn es nichts gibt. Jeder Wert aus
    der Datenbank ist maskiert, Dateinamen stehen prozentkodiert in der Adresse."""
    versions = _version_rows(db, invoice_id)
    protocol = db.get_invoice_protocol(invoice_id)
    if not versions and not protocol:
        return ''
    h = '    <div class="rectRounded no-pdf" id="invoice_versions">\n        <h3>Fassungen und Protokoll</h3>\n'
    if versions:
        h += ('        <h4>Abgelegte Fassungen</h4>\n        <table class="versionTable">\n'
              '            <tr><th>Fassung</th><th>Versendet bis</th><th>Anlass</th><th>Dateien</th></tr>\n')
        for number, until, reason, files in versions:
            links = ' '.join(_download_link(invoice_id, year, name, kind) if present
                             else f'<span class="muted" title="Datei nicht mehr vorhanden">{_html.escape(kind)}</span>'
                             for kind, year, name, present in files)
            h += (f'            <tr><td>{_html.escape(str(number))}</td><td>{_html.escape(until)}</td>'
                  f'<td>{_html.escape(reason)}</td><td>{links}</td></tr>\n')
        h += '        </table>\n'
    if protocol:
        h += ('        <h4>Protokoll</h4>\n        <table class="versionTable">\n'
              '            <tr><th>Datum</th><th>Benutzer</th><th>Feld</th><th>Alt &rarr; Neu</th></tr>\n')
        for changed_at, user, _action, field, old, new, _version in protocol:
            moment = local_datetime(changed_at)
            when = moment.strftime('%d.%m.%Y %H:%M') if moment else str(changed_at or '–')
            change = f'{_protocol_value(field, old)} \u2192 {_protocol_value(field, new)}'
            h += (f'            <tr><td>{_html.escape(when)}</td><td>{_html.escape(user or "–")}</td>'
                  f'<td>{_html.escape(PROTOCOL_LABELS.get(field, field or "–"))}</td>'
                  f'<td>{_html.escape(change)}</td></tr>\n')
        h += '        </table>\n'
    return h + '    </div>\n'
