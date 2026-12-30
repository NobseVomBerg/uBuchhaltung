# -*- coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Angebots-Seite (Quotes): Liste + Anlegen/Bearbeiten.

Teilt sich die `Invoices`-Tabelle mit den Rechnungen (Diskriminator DocumentType),
ist aber eine eigene Seite unter /quote (Unter-Tab bei „Rechnung"). Reine
Phase-1-Umsetzung: Fließtext vor/nach den Positionen mit einfacher Formatierung
(fett/kursiv) – mehrseitiger Rich-Text folgt in Phase 2.
"""
import datetime
import html as _html
from db import Database
from db.contacts import document_tax_id
from db.invoice_payments import has_mixed_rates
from db.invoices import QUOTE_CONVERTIBLE_STATUSES, SERVICE_PERIOD_MESSAGE, InvoiceCol
from money import fmt_eur
from export.einvoice_model import unit_display
from export.invoice_files import stored_invoice_path
from . import masks
from .pages import THIS, Header1, Header2, Header3, Footer, logo_url, message, on, script
from .pages_invoice import (ITEM_TAX_RATE, MIXED_HEAD_CELL, TAX_LINK_HTML, TAX_NOTE_HTML, TAX_PREFILL_NOTE, add_rows_html, article_json,
                            description_attrs, document_submenu, entry_choices, head_select, item_snapshot, mixed_cell_html, mixed_checkbox_html, mixed_tax_script,
                            outdated_parts, outdated_text, saved_state_texts)
from .richtext import sanitize_richtext


# Angebots-Status
QUOTE_STATUS_COLORS = {
    'draft':     '#888',
    'sent':      '#ff9900',
    'accepted':  '#00aa00',
    'rejected':  '#cc0000',
    'converted': '#0066cc',
}
QUOTE_STATUS_LABELS = {
    'draft':     'Entwurf',
    'sent':      'Versendet',
    'accepted':  'Angenommen',
    'rejected':  'Abgelehnt',
    'converted': 'Umgewandelt',
}

# Rückfrage beim Löschen, in der Liste wie in der Maske (``handlers.handle_delete_quote``)
DELETE_QUOTE_QUESTION = 'Angebot wirklich löschen? Eine schon erzeugte PDF-Datei wird mit gelöscht.'


def PageQuote(db: Database, filters: dict = None, quote_id=None, err=None):
    """Angebotsliste + Formular. ``err``: Grund, warum eine Aktion abgelehnt wurde (z. B. ein Angebot,
    das schon umgewandelt ist) – Klartext, kommt als Meldung auf die Seite."""
    filters = filters or {}
    status_filter = filters.get('status', '')
    search_query = filters.get('search', '')

    if status_filter and status_filter != 'all':
        quotes = db.fetch_quotes(status=status_filter)
    else:
        quotes = db.fetch_quotes()

    if search_query:
        q = search_query.lower()
        quotes = [x for x in quotes
                  if q in str(x[1]).lower() or q in str(x[14]).lower()]

    s = Header1('invoice')

    # Submenü + Such-/Statusfilter gemeinsam einzeilig in Header2
    status_options = {'all': 'Alle', **QUOTE_STATUS_LABELS}
    status_dropdown = f'<select id="statusFilter" {on("change", "applyQuoteFilters")} data-shown>'
    for value, label in status_options.items():
        sel = 'selected' if status_filter == value or (not status_filter and value == 'all') else ''
        status_dropdown += f'<option value="{value}" {sel}>{label}</option>'
    status_dropdown += '</select>'
    s += Header2(
        '<div class="rowWithObjects">'
        f'<div>{document_submenu("quote")}</div>'
        f'<div><label>🔍 Suche:</label> <input type="text" id="searchQuery" '
        f'value="{_html.escape(search_query)}" placeholder="A-Nr. oder Kunde" '
        f'{on("change", "applyQuoteFilters")} data-shown style="width: 200px;"></div>'
        f'<div><label>Status:</label> {status_dropdown}</div>'
        '</div>'
    )
    s += Header3()

    # Statistik
    total_count = len(quotes)
    total_sum = sum(x[38] for x in quotes if len(x) > 38 and x[38])
    open_sum = sum(x[38] for x in quotes if len(x) > 38 and x[38]
                   and len(x) > 40 and x[40] in ('draft', 'sent'))

    s += '<div class="grid2Cols gridDocForm gridMain"><div class="gridLeftCol" style="order:1">'
    s += f'''
    <div class="rectRounded">
        <strong>Statistik:</strong>
        {total_count} Angebot(e) |
        Gesamtsumme: {fmt_eur(total_sum)} |
        Offen: {fmt_eur(open_sum)}
    </div>
    '''

    if not quotes:
        s += "<p><em>Keine Angebote gefunden.</em></p>"
    else:
        s += '<table class="docList">'
        s += ('<tr><th>A-Nr.</th><th>Datum</th><th>Kunde</th><th class="num docWide">Netto</th>'
              '<th class="num">Brutto</th><th>Status</th><th class="docWide">g&uuml;ltig bis</th><th>Aktionen</th></tr>')
        for q in quotes:
            qid = q[0]
            q_number = _html.escape(str(q[1] or ''))
            q_date = _html.escape(str(q[2] or ''))
            buyer = _html.escape(str(q[14] or '')[:30])
            buyer_title = _html.escape(str(q[14] or ''), quote=True)        # die Spalte kürzt, der Tooltip nennt den Namen
            sum_net = q[36]
            sum_gross = q[38]
            status = q[40]
            valid_until = _html.escape(str(q[46] or '')) if len(q) > 46 else ''
            color = QUOTE_STATUS_COLORS.get(status, '#888')
            label = _html.escape(str(QUOTE_STATUS_LABELS.get(status, status)))
            # dieselbe Frage wie beim Download: geprüfter Pfad mit Fallback auf das Namensschema
            pdf_exists = bool(stored_invoice_path(db, qid, 'pdf', q)[0])
            s += "<tr>"
            s += f'<td>{q_number}</td><td>{q_date}</td><td class="docName" title="{buyer_title}">{buyer}</td>'
            s += f'<td class="num docWide">{fmt_eur(sum_net)}</td>'
            s += f'<td class="num"><strong>{fmt_eur(sum_gross)}</strong></td>'
            s += f'<td class="docStatus" style="color:{color};"><strong>{label}</strong></td>'
            s += f'<td class="docWide">{valid_until or "–"}</td>'
            s += "<td>"
            s += (f'<a href="#" {on("click", "handleQuotePDF", qid, pdf_exists)} '
                  'class="action-icon" title="PDF">&#128196;</a> ')
            s += f"<a href='/quote?id={qid}' class='action-icon' title='Bearbeiten'>&#9998;</a> "
            if (status or 'draft') in QUOTE_CONVERTIBLE_STATUSES:
                s += (f'<a href="#" {on("click", "convertQuote", qid)} '
                      'class="action-icon" title="In Rechnung umwandeln">&#10138;</a> ')
            s += (f'<a href="#" {on("click", "deleteQuote", qid)} '
                  'class="action-icon" title="Löschen" style="color:#c00;">&#128465;</a>')
            s += "</td></tr>"
        s += "</table>"

    s += script('quotes', deleteQuestion=DELETE_QUOTE_QUESTION)
    s += '</div><!-- Ende gridLeftCol -->'
    s += '<div class="gridRightCol" style="order:2">'
    s += _quote_form_html(db, quote_id)
    s += '</div><!-- Ende gridRightCol --></div><!-- Ende grid2Cols -->'
    s += message(err)
    s += Footer()
    return s


def _style_buttons(label):
    """Die Knöpfe für fett und kursiv über einem Text des Angebots; der Druck darauf nimmt dem Text die Markierung nicht weg (``richKeep``)."""
    keep = on('mousedown', 'richKeep')
    return f'''<div class="invoice-richtext-toolbar no-pdf">
            <button type="button" {keep} {on('click', 'richStyle', 'bold')}><b>F</b></button>
            <button type="button" {keep} {on('click', 'richStyle', 'italic')}><i>K</i></button>
            <span class="rt-label">{label}</span>
        </div>'''


def _quote_form_html(db: Database, quote_id=None):
    """Angebotsformular (ohne Seiten-Wrapper)."""
    current_year = datetime.datetime.now().year

    existing = None
    existing_items = []
    tax_prefill_note = ''
    if quote_id:
        # Nur Angebote: die ID einer Rechnung zeigt hier kein fremdes Dokument im falschen
        # Formular, sondern das leere Formular für ein neues Angebot
        loaded_state = db.invoice_state(quote_id)           # vor allem, was die Maske anzeigt (``masks.state_field``)
        existing = db.get_document(quote_id, 'quote')
        if existing:
            existing_items = db.get_invoice_items(quote_id)

    own_contacts = db.fetch_contacts(contact_type='own')
    own_contact = own_contacts[0] if own_contacts else None
    customers = db.fetch_contacts(contact_type='customer')
    articles = db.fetch_articles(active_only=True)

    if existing:
        quote_number = str(existing[1] or '')
        quote_date = existing[2] or ''
        selected_own_id = existing[3]
        selected_customer_id = existing[13]
        quote_status = existing[40]
        valid_until = existing[46] if len(existing) > 46 else ''
        delivery_date = existing[25] if len(existing) > 25 else ''
        service_date_end = existing[InvoiceCol.SERVICE_DATE_END] if len(existing) > InvoiceCol.SERVICE_DATE_END else ''
        # Fließtext: auch Altbestand läuft über die Positivliste, nie roh in die Seite
        intro_text = sanitize_richtext(existing[47] if len(existing) > 47 else '')
        closing_text = sanitize_richtext(existing[48] if len(existing) > 48 else '')
        # Steuersatz aus dem gespeicherten Angebot vorbelegen. Gespeichert als
        # Dezimal (0.19) bzw. 0; Sentinel -1 = kein USt-Ausweis (Kleinunternehmer).
        _r = existing[35] if len(existing) > 35 and existing[35] is not None else None
        show_tax = not (_r is not None and float(_r) < 0)
        if _r is None or float(_r) < 0:
            tax_pct = 19
        else:
            tax_pct = float(_r) * 100 if 0 <= float(_r) <= 1 else float(_r)
        # Steuersatz je Position: Trägt das Angebot das Kennzeichen, steht das Häkchen da und jede Zeile zeigt ihren Satz
        mixed_on = show_tax and has_mixed_rates(
            existing[InvoiceCol.MIXED_TAX_RATES] if len(existing) > InvoiceCol.MIXED_TAX_RATES else None)
        page_title = f"Angebot {_html.escape(quote_number)} bearbeiten"
        is_edit = True
    else:
        # Vorschlag aus dem Nummernkreis der Angebote: genau die Nummer, die das Speichern vergibt (eine belegte wird übersprungen);
        # verbraucht wird sie erst dort
        quote_number = db.peek_next_number('quote', current_year)[0] or ''
        quote_date = ''
        selected_own_id = own_contact[0] if own_contact else None
        selected_customer_id = None
        quote_status = 'draft'
        valid_until = ''
        delivery_date = ''
        service_date_end = ''
        intro_text = ''
        closing_text = ''
        tax_pct = 19
        mixed_on = False
        # das Häkchen übernimmt den Stand der jüngsten gewöhnlichen Rechnung; startet es abgehakt, sagt die Maske es dazu
        show_tax = db.last_document_shows_tax()
        if not show_tax:
            tax_prefill_note = TAX_PREFILL_NOTE
        page_title = "Neues Angebot erstellen"
        is_edit = False

    pdf_file_exists = bool(is_edit and stored_invoice_path(db, quote_id, 'pdf', existing)[0])
    mixed_attr = '' if show_tax else ' disabled'        # das Häkchen „Steuersatz je Position“ gibt es nur mit Steuerausweis
    # Die wählbaren Steuersätze aus den Stammdaten und das Feld „Mehrwertsteuer“ im Kopf; eine neue Zeile startet wie das Feld
    choices = entry_choices(db)
    head = head_select(choices, existing_items, tax_pct, bool(existing), show_tax)
    tax_pct = head.rate

    # Die ID gehört nur in den Bearbeiten-Modus (ein fremder oder unbekannter Beleg ergibt das
    # leere Formular, das beim Speichern ein neues Angebot anlegt)
    s = f'<input type="hidden" id="quote_id" value="{quote_id if is_edit else ""}">'
    # Die Nummer im Feld ist nur ein Vorschlag, solange sie unverändert bleibt: Dann vergibt der Server beim Speichern frisch
    # (ein zweites Fenster kann den Vorschlag inzwischen verbraucht haben)
    s += ('<input type="hidden" id="number_suggestion" value="'
          f'{"" if is_edit else _html.escape(quote_number)}">')
    s += f'<input type="hidden" id="is_edit_mode" value="{str(is_edit).lower()}">'
    # Eine neue Maske legt einmal an, die eines vorhandenen Angebots nennt den Stand, den sie zeigt (``server/masks.py``)
    s += f'<input type="hidden" id="mask_id" value="{"" if is_edit else masks.new_id()}">'
    s += f'<input type="hidden" id="loaded_state" value="{loaded_state if is_edit else ""}">'
    s += f'<input type="hidden" id="quote_status_value" value="{_html.escape(str(quote_status))}">'
    s += f'<input type="hidden" id="pdf_exists" value="{str(pdf_file_exists).lower()}">'
    s += '<div id="quote_msg" class="no-pdf" style="display:none; margin-bottom:10px;"></div>'

    # Kopf-Box mit Titel, Status, Buttons
    s += '<div class="rectRounded no-pdf">'
    s += f'<h2>{page_title}</h2>'
    outdated = None
    if is_edit:
        # Was die Maske aus den Stammdaten von heute zeigt, das gespeicherte Angebot aber anders trägt
        outdated = outdated_text(outdated_parts(existing, own_contacts, customers))
        outdated_row = f'<tr><td>Hinweis:</td><td class="warnColor">{_html.escape(outdated)}</td></tr>' if outdated else ''
        color = QUOTE_STATUS_COLORS.get(quote_status, '#888')
        label = _html.escape(str(QUOTE_STATUS_LABELS.get(quote_status, quote_status)))
        status_opts = ''.join(
            f'<option value="{k}"{" selected" if k == quote_status else ""}>{v}</option>'
            for k, v in QUOTE_STATUS_LABELS.items() if k != 'converted' or quote_status == 'converted')     # „Umgewandelt“ wird ein Angebot nur durch eine Rechnung
        convert_button = (f'<button {on("click", "convertQuote", int(quote_id))} class="coloredButton btn-sm bg-orange">➔ In Rechnung umwandeln</button>'
                          if (quote_status or 'draft') in QUOTE_CONVERTIBLE_STATUSES else '')
        s += f'''
        <table width="100%">
            <tr><td>Status:</td><td>
                <strong class="coloredButtonNoClick btn-smNoClick bg-back" style="color:{color};">{label}</strong>
            </td></tr>
            <tr><td>Neuer Status:</td><td><div class="rowWithObjects">
                <select id="statusChangeSelect">{status_opts}</select>
                <button {on('click', 'setQuoteStatus', int(quote_id))} class="coloredButton btn-sm bg-blue">Status setzen</button>
            </div></td></tr>
            {outdated_row}
            <tr><td>Angebot:</td><td><div class="rowWithObjects">
                <button {on('click', 'saveQuote')} class="coloredButton btn-sm bg-green">💾 Speichern</button>
                <button {on('click', 'appGo', '/quote')} class="coloredButton btn-sm bg-gray">← Abbrechen</button>
                <button {on('click', 'generateQuotePDF')} class="coloredButton btn-sm bg-blue">📄 PDF</button>
                {convert_button}
                <button {on('click', 'appConfirmPost', f'/quote/delete?id={quote_id}', DELETE_QUOTE_QUESTION)} class="coloredButton btn-sm bg-red">🗑 Löschen</button>
            </div></td></tr>
        </table>'''
    else:
        s += f'''
        <table width="100%">
            <tr><td>Angebot:</td><td><div class="rowWithObjects">
                <button {on('click', 'saveQuote')} class="coloredButton btn-sm bg-green">💾 Speichern</button>
                <button {on('click', 'appGo', '/quote')} class="coloredButton btn-sm bg-gray">← Abbrechen</button>
            </div></td></tr>
        </table>'''
    s += '</div>'

    # WYSIWYG-Dokument (gleiche .invoice-* Optik)
    s += '<div class="invoice-container" id="quote_container">'
    s += '''
        <div class="invoice-header">
            <div class="invoice-logo">
                <img id="company_logo" src="" alt="Firmenlogo" style="max-width:150px; max-height:80px; display:none;">
            </div>
            <div class="invoice-meta">
                <table class="invoice-meta-table">'''
    s += f'<tr><td>Datum:</td><td><input type="date" id="quote_date" value="{_html.escape(str(quote_date))}" style="width:150px;"></td></tr>'
    # die Daten zusammen, dann die Nummern – wie bei der Rechnung (das PDF folgt dieser Reihenfolge)
    s += f'<tr><td>g&uuml;ltig bis:</td><td><input type="date" id="valid_until" value="{_html.escape(str(valid_until or ""))}" style="width:150px;"></td></tr>'
    # geplanter Leistungstermin bzw. -zeitraum (beide freiwillig; die Rechnung übernimmt sie bei der Umwandlung)
    s += ('<tr><td title="Geplantes Datum der Leistung bzw. Beginn des Leistungszeitraums – leer, wenn noch offen">Leistung:</td>'
          f'<td><input type="date" id="delivery_date" value="{_html.escape(str(delivery_date or ""))}" style="width:150px;"></td></tr>')
    s += ('<tr><td title="Ende des Leistungszeitraums – leer, wenn die Leistung an einem Tag erbracht wird">bis:</td>'
          f'<td><input type="date" id="service_date_end" value="{_html.escape(str(service_date_end or ""))}" style="width:150px;"></td></tr>')
    s += f'<tr><td>Angebots-Nr.:</td><td><input type="text" id="quote_number" value="{_html.escape(quote_number)}" style="width:150px;"></td></tr>'
    s += '''
                    <tr><td>Kunden-Nr.:</td><td><input type="text" id="customer_number" readonly style="width:150px; background-color:#f0f0f0;"></td></tr>
                </table>
            </div>
        </div>
        <div class="invoice-address-block">
            <div class="invoice-customer-address">
                <select id="own_company_select" ''' + on('change', 'updateOwnCompany') + ''' style="margin-bottom:10px; width:100%;" class="no-pdf">
                    <option value="">-- Eigene Firma auswählen --</option>'''
    for own in own_contacts:
        nm = _html.escape(str(own[3])) if own[3] else f"ID {own[0]}"
        sel = 'selected' if (existing and own[0] == selected_own_id) or (not existing and own_contact and own[0] == own_contact[0]) else ''
        s += f'<option value="{own[0]}" {sel}>{nm}</option>'
    s += '</select><div class="invoice-sender-line" id="sender_line">'
    if own_contact:
        s += (f'{_html.escape(str(own_contact[3] or ""))} · {_html.escape(str(own_contact[5] or ""))} · '
              f'{_html.escape(str(own_contact[6] or ""))} {_html.escape(str(own_contact[7] or ""))}')
    s += '''</div>
                <select id="customer_select" ''' + on('change', 'updateCustomerAddress') + ''' style="margin-bottom:10px; width:100%;" class="no-pdf">
                    <option value="">-- Kunde auswählen --</option>'''
    for c in customers:
        nm = _html.escape(str(c[3])) if c[3] else f"ID {c[0]}"
        sel = 'selected' if existing and c[0] == selected_customer_id else ''
        s += f'<option value="{c[0]}" {sel}>{nm}</option>'
    s += '''</select>
                <div id="customer_address_display" style="min-height:80px; white-space:pre-line;"></div>
            </div>
        </div>

        <h1 class="invoice-title">Angebot</h1>

        <!-- Einleitungstext -->
        ''' + _style_buttons('Einleitungstext')
    s += f'<div class="invoice-richtext" id="intro_text_editor" contenteditable="true">{intro_text or ""}</div>'
    s += '''
        <table class="invoice-items''' + (' mixedTaxOn' if mixed_on else '') + '''" id="quote_table">
            <thead>
                <tr>
                    <th style="width:40px;">Pos.</th>
                    <th style="width:70px;">Menge</th>
                    <th style="width:70px;">Einheit</th>
                    <th>Bezeichnung</th>
                    ''' + MIXED_HEAD_CELL + '''
                    <th style="width:100px;">Einzelpreis</th>
                    <th style="width:100px;">Gesamt</th>
                    <th style="width:30px;" class="no-pdf"></th>
                </tr>
            </thead>
            <tbody id="quote_items_body">'''
    if existing_items:
        for idx, item in enumerate(existing_items, 1):
            quantity = _html.escape(str(item[5])); unit = _html.escape(str(unit_display(item[6])))
            price = _html.escape(str(item[7])); total = item[8]
            s += f'''
                <tr class="invoice-item-row">
                    <td>{idx}</td>
                    <td><input type="number" class="item-quantity" value="{quantity}" min="0" step="0.01" style="width:60px;"></td>
                    <td><input type="text" class="item-unit" value="{unit}" style="width:60px;"></td>
                    <td><input type="text" class="item-description" {description_attrs(item[4])} style="width:100%;"></td>
                    {mixed_cell_html(item[ITEM_TAX_RATE], '', choices, item_snapshot(item))}
                    <td><input type="number" class="item-price" value="{price}" min="0" step="0.01" style="width:80px;"> €</td>
                    <td class="item-total" style="text-align:right;">{fmt_eur(total)}</td>
                    <td class="no-pdf"><button type="button" {on('click', 'removeRow', THIS)} style="color:red;">✕</button></td>
                </tr>'''
    else:
        s += '''
                <tr class="invoice-item-row">
                    <td>1</td>
                    <td><input type="number" class="item-quantity" value="1" min="0" step="0.01" style="width:60px;"></td>
                    <td><input type="text" class="item-unit" value="Stk." style="width:60px;"></td>
                    <td><input type="text" class="item-description" style="width:100%;"></td>
                    ''' + mixed_cell_html(head.row_state[0], '', choices, head.row_state[1]) + '''
                    <td><input type="number" class="item-price" value="0" min="0" step="0.01" style="width:80px;"> €</td>
                    <td class="item-total" style="text-align:right;">0,00 €</td>
                    <td class="no-pdf"><button type="button" ''' + on('click', 'removeRow', THIS) + ''' style="color:red;">✕</button></td>
                </tr>'''
    s += '''
            </tbody>
            <tfoot>
                <tr><td colspan="7" style="height:10px; border:none;"></td></tr>
                <tr class="totals-row totals-row-border">
                    <td colspan="5" style="text-align:right; border:none;">Summe netto:</td>
                    <td id="sum_net" style="text-align:right; font-weight:bold;">0,00 €</td>
                    <td class="no-pdf" style="border:none;"></td>
                </tr>
                <tr class="no-pdf">
                    <td colspan="7" style="text-align:right; border:none;">
                        <label><input type="checkbox" id="show_tax" ''' + ('checked' if show_tax else '') + f''' {on('change', 'calculateTotals')}> Umsatzsteuer ausweisen</label>
                        <small style="color:#888;">(aus = Kleinunternehmer §&nbsp;19 UStG; der Hinweis darauf wird automatisch gedruckt)</small>
                        ''' + mixed_checkbox_html(mixed_on, mixed_attr) + ' ' + TAX_LINK_HTML + '''
                        ''' + tax_prefill_note + '''
                        ''' + TAX_NOTE_HTML + '''
                    </td>
                </tr>
                <tr class="totals-row" id="tax_row">
                    <td colspan="4" style="text-align:right; border:none;">Mehrwertsteuer ''' + head.html + '''<input type="hidden" id="tax_rate" value="''' + f'{tax_pct:g}' + '''"></td>
                    <td style="text-align:right; border:none;">auf <span id="tax_base">0,00</span> € netto:</td>
                    <td id="tax_amount" style="text-align:right; font-weight:bold;">0,00 €</td>
                    <td class="no-pdf" style="border:none;"></td>
                </tr>
                <tr class="totals-row totals-row-final">
                    <td colspan="5" style="text-align:right; border:none;"><strong>Gesamtbetrag:</strong></td>
                    <td id="sum_gross" style="text-align:right; font-weight:bold;"><strong>0,00 €</strong></td>
                    <td class="no-pdf" style="border:none;"></td>
                </tr>
            </tfoot>
        </table>

        ''' + add_rows_html() + '''

        <!-- Schlusstext -->
        ''' + _style_buttons('Schlusstext')
    s += f'<div class="invoice-richtext" id="closing_text_editor" contenteditable="true">{closing_text or ""}</div>'

    s += '''    </div><!-- Ende invoice-container -->'''

    # ── Daten + JS ────────────────────────────────────────────────────────────
    own_dict = {str(o[0]): {
        'name': o[3] or '', 'company': o[4] or o[3] or '',
        'street': o[5] or '', 'postal': o[6] or '', 'city': o[7] or '',
        'email': o[9] or '', 'phone': o[10] or '', 'tax_id': document_tax_id(o),
        'logo': logo_url(o[13]) if len(o) > 13 and o[13] else ''} for o in own_contacts}
    cust_dict = {str(c[0]): {
        'customer_number': c[2] or '', 'name': c[3] or '', 'company': c[4] or '',
        'address_line1': c[25] if len(c) > 25 and c[25] else '',
        'street': c[5] or '', 'postal': c[6] or '', 'city': c[7] or ''} for c in customers}
    art_dict = {str(a[0]): article_json(a) for a in articles}

    s += mixed_tax_script(choices)
    # Ein Angebot, das schon beim Kunden ist, darf seinen Stand von damals noch einmal ausgeben: Der Hinweis steht da, hält aber nichts auf
    s += script('quote', ownCompaniesData=own_dict, customersData=cust_dict, articlesData=art_dict, servicePeriodMessage=SERVICE_PERIOD_MESSAGE,
                savedState=saved_state_texts(outdated if quote_status == 'draft' else None)) + '\n'
    # Steuersatz-Feld, USt-Häkchen und Vorbelegungshinweis stehen an ihrer Stelle im Formular (oben, beim Aufbau): Eine Ersetzung von Platzhaltern über die fertige
    # Seite träfe auch jeden Wert aus der Datenbank, der einen Platzhaltertext enthält (eine Bezeichnung, einen Kunden, einen Artikel, den Einleitungstext).
    return s
