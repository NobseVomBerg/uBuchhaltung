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
from db.invoice_payments import has_mixed_rates
from db.invoices import SERVICE_PERIOD_MESSAGE, InvoiceCol
from money import fmt_eur
from export.einvoice_model import unit_display
from export.invoice_files import stored_invoice_path
from .pages import Header1, Header2, Header3, Footer, logo_url, script_json
from .pages_invoice import (ITEM_TAX_RATE, MIXED_HEAD_CELL, TAX_LINK_HTML, TAX_NOTE_HTML, TAX_PREFILL_NOTE, _json_for_script, article_json, document_submenu,
                            entry_choices, head_select, item_snapshot, mixed_cell_html, mixed_checkbox_html, mixed_tax_script, outdated_parts, outdated_text,
                            saved_state_script)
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
    status_dropdown = '<select id="statusFilter" onchange="applyQuoteFilters()">'
    for value, label in status_options.items():
        sel = 'selected' if status_filter == value or (not status_filter and value == 'all') else ''
        status_dropdown += f'<option value="{value}" {sel}>{label}</option>'
    status_dropdown += '</select>'
    s += Header2(
        '<div class="rowWithObjects">'
        f'<div>{document_submenu("quote")}</div>'
        f'<div><label>🔍 Suche:</label> <input type="text" id="searchQuery" '
        f'value="{_html.escape(search_query)}" placeholder="A-Nr. oder Kunde" '
        'onchange="applyQuoteFilters()" style="width: 200px;"></div>'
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
            pdf_exists = "true" if stored_invoice_path(db, qid, 'pdf', q)[0] else "false"
            s += "<tr>"
            s += f'<td>{q_number}</td><td>{q_date}</td><td class="docName" title="{buyer_title}">{buyer}</td>'
            s += f'<td class="num docWide">{fmt_eur(sum_net)}</td>'
            s += f'<td class="num"><strong>{fmt_eur(sum_gross)}</strong></td>'
            s += f'<td class="docStatus" style="color:{color};"><strong>{label}</strong></td>'
            s += f'<td class="docWide">{valid_until or "–"}</td>'
            s += "<td>"
            s += (f'<a href="javascript:void(0);" onclick="handleQuotePDF({qid}, {pdf_exists})" '
                  'class="action-icon" title="PDF">&#128196;</a> ')
            s += f"<a href='/quote?id={qid}' class='action-icon' title='Bearbeiten'>&#9998;</a> "
            if status != 'converted':
                s += (f'<a href="javascript:void(0);" onclick="convertQuote({qid})" '
                      'class="action-icon" title="In Rechnung umwandeln">&#10138;</a> ')
            s += (f'<a href="javascript:void(0);" onclick="deleteQuote({qid})" '
                  'class="action-icon" title="Löschen" style="color:#c00;">&#128465;</a>')
            s += "</td></tr>"
        s += "</table>"

    s += '''
    <script>
        function handleQuotePDF(quoteId, pdfExists) {
            if (docOpenBlocked(quoteId, true)) return;
            function _do() {
                const viewer = window.open('about:blank', '_blank');  // im Klick-Kontext -> kein Popup-Blocker
                fetch('/quote/pdf_generate?id=' + quoteId, {method: 'POST'})
                    .then(r => r.json())
                    .then(d => {
                        appMsg(d.success ? ('PDF erstellt: ' + d.filename) : ('Fehler: ' + (d.error || '?')), d.success ? 'success' : 'error');
                        if (d.success && viewer) viewer.location = '/quote/pdf_download?id=' + quoteId + '&inline=1';
                        else if (viewer) viewer.close();
                    })
                    .catch(e => { if (viewer) viewer.close(); appMsg('Fehler: ' + e, 'error'); });
            }
            if (pdfExists) {
                appConfirm('PDF existiert bereits. Überschreiben und neu generieren?', _do);
            } else {
                _do();
            }
        }
        function convertQuote(quoteId) {
            appConfirm('Aus diesem Angebot eine Rechnung erstellen? Das Angebot wird als "Umgewandelt" markiert.', function() {
                appPost('/quote/convert', {quote_id: quoteId});
            });
        }
        function deleteQuote(quoteId) {
            appConfirmPost('/quote/delete?id=' + quoteId, 'Angebot wirklich löschen?');
        }
        function applyQuoteFilters() {
            const status = document.getElementById('statusFilter').value;
            const search = document.getElementById('searchQuery').value;
            const p = new URLSearchParams();
            if (status && status !== 'all') p.append('status', status);
            if (search) p.append('search', search);
            window.location.href = '/quote' + (p.toString() ? '?' + p.toString() : '');
        }
    </script>
    '''
    s += '</div><!-- Ende gridLeftCol -->'
    s += '<div class="gridRightCol" style="order:2">'
    s += _quote_form_html(db, quote_id)
    s += '</div><!-- Ende gridRightCol --></div><!-- Ende grid2Cols -->'
    if err:
        s += ('<script>document.addEventListener("DOMContentLoaded",function(){'
              'appMsg(' + script_json(err) + ',"error");});</script>')
    s += Footer()
    return s


def _quote_form_html(db: Database, quote_id=None):
    """Angebotsformular (ohne Seiten-Wrapper)."""
    current_year = datetime.datetime.now().year

    existing = None
    existing_items = []
    tax_prefill_note = ''
    if quote_id:
        # Nur Angebote: die ID einer Rechnung zeigt hier kein fremdes Dokument im falschen
        # Formular, sondern das leere Formular für ein neues Angebot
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
            for k, v in QUOTE_STATUS_LABELS.items())
        s += f'''
        <table width="100%">
            <tr><td>Status:</td><td>
                <strong class="coloredButtonNoClick btn-smNoClick bg-back" style="color:{color};">{label}</strong>
            </td></tr>
            <tr><td>Neuer Status:</td><td><div class="rowWithObjects">
                <select id="statusChangeSelect">{status_opts}</select>
                <button onclick="setQuoteStatus({quote_id})" class="coloredButton btn-sm bg-blue">Status setzen</button>
            </div></td></tr>
            {outdated_row}
            <tr><td>Angebot:</td><td><div class="rowWithObjects">
                <button onclick="saveQuote()" class="coloredButton btn-sm bg-green">💾 Speichern</button>
                <button onclick="window.location.href='/quote'" class="coloredButton btn-sm bg-gray">← Abbrechen</button>
                <button onclick="generateQuotePDF()" class="coloredButton btn-sm bg-blue">📄 PDF</button>
                <button onclick="convertQuote({quote_id})" class="coloredButton btn-sm bg-orange">➔ In Rechnung umwandeln</button>
                <button onclick="appConfirmPost('/quote/delete?id={quote_id}', 'Angebot wirklich löschen?')" class="coloredButton btn-sm bg-red">🗑 Löschen</button>
            </div></td></tr>
        </table>'''
    else:
        s += '''
        <table width="100%">
            <tr><td>Angebot:</td><td><div class="rowWithObjects">
                <button onclick="saveQuote()" class="coloredButton btn-sm bg-green">💾 Speichern</button>
                <button onclick="window.location.href='/quote'" class="coloredButton btn-sm bg-gray">← Abbrechen</button>
            </div></td></tr>
        </table>'''
    s += '</div>'

    # WYSIWYG-Dokument (gleiche .invoice-* Optik)
    s += '<div class="invoice-container" id="quote_container">'
    s += '''
        <div class="invoice-header">
            <div class="invoice-logo">
                <img id="company_logo" src="" alt="Firmenlogo" style="max-width:150px; max-height:80px;" onerror="this.style.display='none';">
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
                <select id="own_company_select" onchange="updateOwnCompany()" style="margin-bottom:10px; width:100%;" class="no-pdf">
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
                <select id="customer_select" onchange="updateCustomerAddress()" style="margin-bottom:10px; width:100%;" class="no-pdf">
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
        <div class="invoice-richtext-toolbar no-pdf">
            <button type="button" onmousedown="event.preventDefault()" onclick="document.execCommand('bold')"><b>F</b></button>
            <button type="button" onmousedown="event.preventDefault()" onclick="document.execCommand('italic')"><i>K</i></button>
            <span class="rt-label">Einleitungstext</span>
        </div>'''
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
            description = _html.escape(str(item[4] or '')); price = _html.escape(str(item[7])); total = item[8]
            s += f'''
                <tr class="invoice-item-row" data-row="{idx}">
                    <td>{idx}</td>
                    <td><input type="number" class="item-quantity" value="{quantity}" min="0" step="0.01" style="width:60px;"></td>
                    <td><input type="text" class="item-unit" value="{unit}" style="width:60px;"></td>
                    <td><input type="text" class="item-description" value="{description}" style="width:100%;"></td>
                    {mixed_cell_html(item[ITEM_TAX_RATE], '', choices, item_snapshot(item))}
                    <td><input type="number" class="item-price" value="{price}" min="0" step="0.01" style="width:80px;"> €</td>
                    <td class="item-total" style="text-align:right;">{fmt_eur(total)}</td>
                    <td class="no-pdf"><button type="button" onclick="removeRow(this)" style="color:red;">✕</button></td>
                </tr>'''
    else:
        s += '''
                <tr class="invoice-item-row" data-row="1">
                    <td>1</td>
                    <td><input type="number" class="item-quantity" value="1" min="0" step="0.01" style="width:60px;"></td>
                    <td><input type="text" class="item-unit" value="Stk." style="width:60px;"></td>
                    <td><input type="text" class="item-description" style="width:100%;"></td>
                    ''' + mixed_cell_html(head.row_state[0], '', choices, head.row_state[1]) + '''
                    <td><input type="number" class="item-price" value="0" min="0" step="0.01" style="width:80px;"> €</td>
                    <td class="item-total" style="text-align:right;">0,00 €</td>
                    <td class="no-pdf"><button type="button" onclick="removeRow(this)" style="color:red;">✕</button></td>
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
                        <label><input type="checkbox" id="show_tax" ''' + ('checked' if show_tax else '') + ''' onchange="calculateTotals()"> Umsatzsteuer ausweisen</label>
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

        <div style="margin:10px 0;" class="no-pdf">
            <button type="button" onclick="addFreeRow()" style="margin-right:10px;">+ Position frei editierbar hinzufügen</button>
            <span style="position:relative; display:inline-block;">
                <input type="text" id="articleComboInput" placeholder="Artikel suchen …"
                       style="width:280px; padding:4px 8px;" autocomplete="off"
                       oninput="filterArticles(this.value)" onfocus="filterArticles(this.value)"
                       onblur="setTimeout(()=>document.getElementById('articleDropdown').style.display='none',150)">
                <div id="articleDropdown" style="display:none; position:absolute; top:100%; left:0;
                     width:440px; background:#fff; border:1px solid #ccc; border-radius:4px;
                     max-height:280px; overflow-y:auto; z-index:999;
                     box-shadow:0 2px 8px rgba(0,0,0,0.18);"></div>
            </span>
        </div>

        <!-- Schlusstext -->
        <div class="invoice-richtext-toolbar no-pdf">
            <button type="button" onmousedown="event.preventDefault()" onclick="document.execCommand('bold')"><b>F</b></button>
            <button type="button" onmousedown="event.preventDefault()" onclick="document.execCommand('italic')"><i>K</i></button>
            <span class="rt-label">Schlusstext</span>
        </div>'''
    s += f'<div class="invoice-richtext" id="closing_text_editor" contenteditable="true">{closing_text or ""}</div>'

    s += '''    </div><!-- Ende invoice-container -->'''

    # ── Daten + JS ────────────────────────────────────────────────────────────
    own_dict = {str(o[0]): {
        'name': o[3] or '', 'company': o[4] or o[3] or '',
        'street': o[5] or '', 'postal': o[6] or '', 'city': o[7] or '',
        'email': o[9] or '', 'phone': o[10] or '', 'tax_id': o[11] or '',
        'logo': logo_url(o[13]) if len(o) > 13 and o[13] else ''} for o in own_contacts}
    cust_dict = {str(c[0]): {
        'customer_number': c[2] or '', 'name': c[3] or '', 'company': c[4] or '',
        'address_line1': c[25] if len(c) > 25 and c[25] else '',
        'street': c[5] or '', 'postal': c[6] or '', 'city': c[7] or ''} for c in customers}
    art_dict = {str(a[0]): article_json(a) for a in articles}

    s += mixed_tax_script(choices)
    s += '<script>\n'
    s += 'const ownCompaniesData = ' + _json_for_script(own_dict) + ';\n'
    s += 'const customersData = ' + _json_for_script(cust_dict) + ';\n'
    s += 'const articlesData = ' + _json_for_script(art_dict) + ';\n'
    s += '''
        if (!document.getElementById('quote_date').value) {
            document.getElementById('quote_date').valueAsDate = new Date();
        }
        const isEditMode = document.getElementById('is_edit_mode').value === 'true';

        function updateOwnCompany() {
            const id = document.getElementById('own_company_select').value;
            const logo = document.getElementById('company_logo');
            const sender = document.getElementById('sender_line');
            if (!id) { logo.src=''; logo.style.display='none'; sender.textContent='Eigene Adresse in Kontakte anlegen (Typ: own)'; return; }
            const c = ownCompaniesData[id];
            if (!c) return;
            if (c.logo) { logo.src=c.logo; logo.style.display=''; } else { logo.src=''; logo.style.display='none'; }
            const dn = c.company || c.name;
            sender.textContent = dn + ' · ' + c.street + ' · ' + c.postal + ' ' + c.city;
        }
        function updateCustomerAddress() {
            const id = document.getElementById('customer_select').value;
            const disp = document.getElementById('customer_address_display');
            const num = document.getElementById('customer_number');
            if (!id) { disp.innerHTML=''; num.value=''; return; }
            const c = customersData[id];
            if (!c) return;
            const dn = c.company || c.name;
            let a = dn + '\\n';
            if (c.address_line1) a += c.address_line1 + '\\n';
            if (c.street) a += c.street + '\\n';
            if (c.postal || c.city) a += (c.postal + ' ' + c.city).trim();
            disp.textContent = a; num.value = c.customer_number;
        }

        // Name und Einheit der Artikel stammen aus den Stammdaten: Sie kommen als DOM-Knoten
        // (textContent) in die Seite, nie als Markup.
        function filterArticles(query) {
            const dropdown = document.getElementById('articleDropdown');
            const q = query.toLowerCase();
            const entries = Object.entries(articlesData).filter(([id, a]) =>
                !q || a.name.toLowerCase().includes(q)
            );
            if (!entries.length) { dropdown.style.display = 'none'; return; }
            dropdown.textContent = '';
            entries.forEach(([id, a]) => {
                const option = document.createElement('div');
                option.className = 'article-option';
                option.addEventListener('mousedown', () => selectArticle(id));
                const name = document.createElement('strong');
                name.textContent = a.name;
                const meta = document.createElement('span');
                meta.className = 'article-option-meta';
                meta.textContent = a.unit + ' · ' + fmtDe(a.price) + ' € · ' + a.taxRate + '%';
                option.appendChild(name);
                option.appendChild(meta);
                dropdown.appendChild(option);
            });
            dropdown.style.display = 'block';
        }
        function selectArticle(articleId) {
            addArticleRow(articleId);
            document.getElementById('articleComboInput').value = '';
            document.getElementById('articleDropdown').style.display = 'none';
        }

        let rowCounter = 1;
        function addFreeRow() {
            rowCounter++;
            const tb = document.getElementById('quote_items_body');
            const r = document.createElement('tr');
            r.className='invoice-item-row'; r.setAttribute('data-row', rowCounter);
            r.innerHTML = `
                <td>${rowCounter}</td>
                <td><input type="number" class="item-quantity" value="1" min="0" step="0.01" style="width:60px;"></td>
                <td><input type="text" class="item-unit" value="Stk." style="width:60px;"></td>
                <td><input type="text" class="item-description" style="width:100%;"></td>
                <td><input type="number" class="item-price" value="0" min="0" step="0.01" style="width:80px;"> €</td>
                <td class="item-total" style="text-align:right;">0,00 €</td>
                <td class="no-pdf"><button type="button" onclick="removeRow(this)" style="color:red;">✕</button></td>`;
            mixAddCell(r, mixDefaultRate());
            tb.appendChild(r); attachCalculationListeners(r); calculateTotals(); artMark();
        }
        function addArticleRow(articleId) {
            const a = articlesData[articleId]; if (!a) return;
            rowCounter++;
            const tb = document.getElementById('quote_items_body');
            const r = document.createElement('tr');
            r.className='invoice-item-row'; r.setAttribute('data-row', rowCounter); r.setAttribute('data-article-id', articleId);
            // Das Gerüst enthält keine Artikeldaten; Einheit, Text und Preis kommen als Wert in die
            // Felder (in das Markup eingesetzt, bräche ein " im Namen aus dem Attribut)
            r.innerHTML = `
                <td>${rowCounter}</td>
                <td><input type="number" class="item-quantity" value="1" min="0" step="0.01" style="width:60px;"></td>
                <td><input type="text" class="item-unit" style="width:60px;"></td>
                <td><input type="text" class="item-description" style="width:100%;"></td>
                <td><input type="number" class="item-price" value="0" min="0" step="0.01" style="width:80px;"> €</td>
                <td class="item-total" style="text-align:right;">0,00 €</td>
                <td class="no-pdf"><button type="button" onclick="removeRow(this)" style="color:red;">✕</button></td>`;
            r.querySelector('.item-unit').value = a.unit;
            r.querySelector('.item-description').value = a.description ? a.name + ' - ' + a.description : a.name;
            r.querySelector('.item-price').value = a.price;
            mixAddCell(r, mixArticleRate(a));
            tb.appendChild(r); attachCalculationListeners(r); calculateTotals(); artMark();
        }
        function removeRow(b){ b.closest('tr').remove(); renumberRows(); calculateTotals(); artMark(); }
        function renumberRows(){
            const rows = document.querySelectorAll('.invoice-item-row');
            rows.forEach((row,i)=>{ row.querySelector('td:first-child').textContent=i+1; row.setAttribute('data-row', i+1); });
            rowCounter = rows.length;
        }
        // Betrags-Anzeige/-Parsing im deutschen Format (Tausenderpunkt, Dezimalkomma).
        // Die Anzeigefelder werden von den Berechnungen zurückgelesen – daher immer
        // über fmtDe/parseDe, nie nur '.'/',' tauschen.
        function fmtDe(n) { return n.toLocaleString('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 2}); }
        function parseDe(t) { return parseFloat(String(t).replace(/<[^>]*>/g, '').replace('€', '').replace(/\\./g, '').replace(',', '.').trim()); }
        // Die Menge einer Zeile – Anzeige und Speichern lesen sie hier: eine lesbare Zahl bleibt, wie sie ist (auch 0),
        // ein leeres oder unlesbares Feld ist 1 (so rechnet der Server eine leere Menge)
        function rowQuantity(row){
            const q = parseFloat(row.querySelector('.item-quantity').value);
            return Number.isFinite(q) ? q : 1;
        }
        function calculateRowTotal(row){
            const q = rowQuantity(row);
            const p = parseFloat(row.querySelector('.item-price').value)||0;
            row.querySelector('.item-total').textContent = fmtDe(q*p) + ' €';
        }
        function calculateTotals(){
            // Der Hinweis „vorbelegt ohne Umsatzsteuer“ gilt nur, solange das Häkchen aus ist
            const taxNote = document.getElementById('tax_prefill_note');
            if (taxNote) taxNote.hidden = document.getElementById('show_tax').checked;
            let net = 0;
            document.querySelectorAll('.invoice-item-row').forEach(row=>{
                calculateRowTotal(row);
                net += parseDe(row.querySelector('.item-total').textContent)||0;
            });
            document.getElementById('sum_net').textContent = fmtDe(net) + ' €';
            document.getElementById('tax_base').textContent = fmtDe(net);
            const showTax = document.getElementById('show_tax').checked;
            const taxRow = document.getElementById('tax_row');
            if (taxRow) taxRow.style.display = showTax ? '' : 'none';
            const tr = showTax ? (parseFloat(document.getElementById('tax_rate').value)||0) : 0;
            const tax = net*(tr/100);
            document.getElementById('tax_amount').textContent = fmtDe(tax) + ' €';
            document.getElementById('sum_gross').innerHTML = '<strong>' + fmtDe(net+tax) + ' €</strong>';
            // Steuersatz je Position: eine Steuerzeile je Satz (ohne das Häkchen räumt der Aufruf nur auf)
            mixTotals();
        }
        function attachCalculationListeners(row){
            row.querySelector('.item-quantity').addEventListener('input', calculateTotals);
            row.querySelector('.item-price').addEventListener('input', calculateTotals);
            mixAttach(row);
        }
        document.getElementById('tax_rate').addEventListener('input', calculateTotals);
        document.querySelectorAll('.invoice-item-row').forEach(attachCalculationListeners);
        calculateTotals();
        artMark();
        updateOwnCompany();
        if (isEditMode) { updateCustomerAddress(); }

        function showMessage(text, type){
            type = type || 'success';
            const bar = document.getElementById('quote_msg'); if(!bar) return;
            const st = {success:'background:#d4edda;color:#155724;border:1px solid #c3e6cb',
                        error:'background:#f8d7da;color:#721c24;border:1px solid #f5c6cb',
                        warn:'background:#fff3cd;color:#856404;border:1px solid #ffc107'};
            bar.setAttribute('style', (st[type]||st.success) + ';display:block;padding:10px 16px;border-radius:4px;margin-bottom:10px;');
            bar.textContent = text;
            if (type !== 'error') setTimeout(()=>{ bar.style.display='none'; }, 6000);
        }

        function saveQuote(){
            const quoteId = document.getElementById('quote_id').value;
            const isEdit = quoteId !== '';
            const status = document.getElementById('quote_status_value')?.value || 'draft';
            const ownId = document.getElementById('own_company_select').value;
            if (!ownId) { showMessage('Bitte eigene Firma auswählen.', 'error'); return; }
            const custId = document.getElementById('customer_select').value;
            if (!custId) { showMessage('Bitte Kunde auswählen.', 'error'); return; }
            const number = document.getElementById('quote_number').value;
            if (!number) { showMessage('Bitte Angebotsnummer eingeben.', 'error'); return; }
            const date = document.getElementById('quote_date').value;
            if (!date) { showMessage('Bitte Angebotsdatum wählen.', 'error'); return; }
            // Leistungsdatum und Ende des Leistungszeitraums sind freiwillig; ein Ende braucht einen Beginn und liegt nicht davor (der Server prüft es ebenso)
            const deliveryDate = document.getElementById('delivery_date').value;
            const serviceDateEnd = document.getElementById('service_date_end').value;
            if (serviceDateEnd && (!deliveryDate || serviceDateEnd < deliveryDate)) {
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
            if (!docRowsReady()) return;
            const items = [];
            document.querySelectorAll('.invoice-item-row').forEach((row,i)=>{
                const desc = row.querySelector('.item-description').value;
                if (!desc.trim()) return;
                const item = {
                    position: i+1,
                    quantity: rowQuantity(row),
                    unit: row.querySelector('.item-unit').value,
                    description: desc,
                    unitPrice: parseFloat(row.querySelector('.item-price').value)||0,
                    taxRate: mixed ? mixRowRate(row) : taxRate
                };
                // Ein Steuersatz aus den Stammdaten, den der Satz allein nicht trägt, geht mit seiner ID mit (als letzter Schlüssel der Position)
                if (mixed && mixRowEntry(row) !== null) item.taxRateId = mixRowEntry(row);
                items.push(item);
            });
            if (!items.length) { showMessage('Bitte mindestens eine Position hinzufügen.', 'error'); return; }
            const data = {
                quoteNumber: number, quoteDate: date,
                customerId: parseInt(custId), ownCompanyId: parseInt(ownId),
                validUntil: document.getElementById('valid_until').value || null,
                deliveryDate: deliveryDate || null,
                serviceDateEnd: serviceDateEnd || null,
                introText: document.getElementById('intro_text_editor').innerHTML || null,
                closingText: document.getElementById('closing_text_editor').innerHTML || null,
                taxRate: taxRate/100, showTax: showTax, status: status, items: items,
                // Die vorgeschlagene Nummer: bleibt sie unverändert, vergibt der Server beim Speichern frisch
                numberSuggestion: isEdit ? null : (document.getElementById('number_suggestion').value || null)
            };
            if (mixed) data.taxMode = 'mixed';
            if (isEdit) data.quoteId = parseInt(quoteId);
            // Ohne das Häkchen schickt der Kopf den Eintrag, den der Satz allein nicht trägt, als letzten Schlüssel (alle Positionen tragen ihn); ohne Steuerausweis nie
            if (!mixed && showTax && mixHeadEntry() !== null) data.taxRateId = mixHeadEntry();
            fetch('/quote/save', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(data)})
                .then(r=>r.json())
                .then(d=>{
                    if (!d.success) { showMessage('Fehler beim Speichern: '+(d.error||'?'), 'error'); return; }
                    // Ein zweites Speichern, bevor neu geladen ist, ändert dieses Angebot, statt ein weiteres anzulegen
                    document.getElementById('quote_id').value = String(d.quote_id);
                    docSaved();
                    const target = '/quote?id=' + d.quote_id;
                    // Gespeichert, aber mit Hinweis (veraltetes PDF): kurz anzeigen, dann weiter
                    if (d.warning) { showMessage(d.warning, 'warn'); docReload(target, 4000); }
                    else window.location.href = target;
                })
                .catch(e=>showMessage('Fehler: '+e, 'error'));
        }

        function generateQuotePDF(){
            const id = document.getElementById('quote_id').value;
            if (!id) { showMessage('Bitte Angebot zuerst speichern.', 'warn'); return; }
            if (docBlocked(true)) return;
            const exists = document.getElementById('pdf_exists').value === 'true';
            function _run() {
                const viewer = window.open('about:blank', '_blank');  // im Klick-Kontext -> kein Popup-Blocker
                fetch('/quote/pdf_generate?id='+id, {method:'POST'}).then(r=>r.json())
                    .then(d=>{ if(d.success){ document.getElementById('pdf_exists').value='true'; showMessage('PDF erstellt: '+d.filename, 'success');
                                              if (viewer) viewer.location = '/quote/pdf_download?id='+id+'&inline=1'; }
                              else { if (viewer) viewer.close(); showMessage('Fehler: '+(d.error||'?'), 'error'); } })
                    .catch(e=>{ if (viewer) viewer.close(); showMessage('Fehler: '+e, 'error'); });
            }
            if (exists) { appConfirm('PDF existiert bereits. Überschreiben?', _run); } else { _run(); }
        }
        function setQuoteStatus(id){
            const ns = document.getElementById('statusChangeSelect').value;
            if (docBlocked(ns === 'sent')) return;
            fetch('/quote/status', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({quote_id:id, status:ns})})
                .then(r=>r.json()).then(d=>{ if(d.success) location.reload(); else showMessage('Fehler: '+(d.error||'?'), 'error'); });
        }
        function convertQuote(id){
            if (docOpenBlocked(id)) return;                    // auch das Symbol der Liste ruft hier
            appConfirm('Aus diesem Angebot eine Rechnung erstellen? Das Angebot wird als "Umgewandelt" markiert.', function() {
                appPost('/quote/convert', {quote_id: id});
            });
        }

        __SAVED_STATE__
    </script>
    '''.replace('__SERVICE_PERIOD_MESSAGE__', script_json(SERVICE_PERIOD_MESSAGE)
                # Ein Angebot, das schon beim Kunden ist, darf seinen Stand von damals noch einmal ausgeben: Der Hinweis steht da, hält aber nichts auf
                ).replace('__SAVED_STATE__', saved_state_script(outdated if quote_status == 'draft' else None))      # nur im festen Text des Skripts, nie über die fertige Seite (unten)
    # Steuersatz-Feld, USt-Häkchen und Vorbelegungshinweis stehen an ihrer Stelle im Formular (oben, beim Aufbau): Eine Ersetzung von Platzhaltern über die fertige
    # Seite träfe auch jeden Wert aus der Datenbank, der einen Platzhaltertext enthält (eine Bezeichnung, einen Kunden, einen Artikel, den Einleitungstext).
    return s
