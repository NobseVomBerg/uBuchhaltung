# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Angebots-PDF-Generator (Phase 1).

Teilt sich die Dokument-Bausteine (Kopf, Adressen, Positionstabelle, Beträge,
Fließtext) mit dem Rechnungs-Generator über :mod:`export.pdf_document`. Abweichend von
der Rechnung: Titel „Angebot", Gültigkeitsdatum, Einleitungs-/Schlusstext (formatierter
Fließtext) statt Bank-/Zahlungsteil.
"""
import datetime
import os
from db import Database
from db.contacts import tax_id_under
from db.invoices import InvoiceCol, service_period
from db.invoice_versions import is_iso_date
from .pdf_core import load_image_xobject, build_multi_page_pdf, resolve_logo_path
from .invoice_files import drop_stale_file, invoice_file_path, one_at_a_time, write_document
from . import pdf_document as D
from .einvoice_model import (exemption_note, log_snapshot_findings, log_unflagged_rates, per_item_rates, small_business_note,
                             snapshot_rate_text, tax_id_kind, unit_display)


def _pct(tax_rate):
    if tax_rate is None:
        return 0
    return tax_rate * 100 if tax_rate <= 1 else tax_rate


@one_at_a_time
def generate_quote_pdf(db: Database, quote_id: int, missing=None):
    """PDF für ein bestehendes Angebot erzeugen. Returns (pdf_bytes, pdf_path). ``missing`` (Menge) nimmt die Zeichen auf, die sich nicht drucken lassen.

    Nur für Angebote: Gehört die ID zu einer Rechnung, wird nichts erzeugt und deren
    PDFPath bleibt unberührt (``(None, None)``). Der Name folgt der Regel der Rechnungen
    (``invoice_file_path``): Zwei Angebote teilen sich nie eine Datei, und heißt das Angebot
    inzwischen anders, geht die frühere."""
    quote = db.get_document(quote_id, 'quote')
    if not quote:
        print(f"Quote {quote_id} not found")
        return None, None

    items_rows = db.get_invoice_items(quote_id)
    if not items_rows:
        print(f"No items found for quote {quote_id}")
        return None, None

    quote_number = quote[1] or 'ENTWURF'
    quote_date = quote[2] or datetime.datetime.now().strftime('%Y-%m-%d')

    seller_name = quote[4] or ''
    seller_company = quote[5] or ''
    seller_street = quote[6] or ''
    seller_postal = quote[7] or ''
    seller_city = quote[8] or ''
    seller_email = quote[11] or ''
    seller_phone = quote[12] or ''
    # die Webseite der eigenen Firma, wie das Angebot sie beim Speichern übernommen hat (Momentaufnahme wie E-Mail und Telefon, seit 2.15.0)
    seller_website = str(quote[InvoiceCol.SELLER_WEBSITE] or '').strip() if len(quote) > InvoiceCol.SELLER_WEBSITE else ''
    # USt-IdNr. oder Steuernummer aus der Momentaufnahme des Angebots; der Kontakt nur, wenn sie leer ist (Import)
    tax_kind, tax_number = tax_id_kind(quote[10])

    buyer_name = quote[14] or ''
    buyer_company = quote[15] or ''
    buyer_street = quote[16] or ''
    buyer_postal = quote[17] or ''
    buyer_city = quote[18] or ''

    # 0 nicht zu 19% verfälschen; Sentinel -1 = Kleinunternehmer (§19), keine USt
    tax_rate = quote[35] if quote[35] is not None else 0.19
    show_tax = tax_rate >= 0
    sum_net = quote[36] or 0
    tax_amount = quote[37] or 0
    sum_gross = quote[38] or 0

    valid_until = quote[46] if len(quote) > 46 else ''
    intro_text = quote[47] if len(quote) > 47 else ''
    closing_text = quote[48] if len(quote) > 48 else ''

    image = None
    seller_addr_extra = ''
    own_company_id = quote[3]
    if own_company_id:
        own_contact = db.get_contact_by_id(own_company_id)
        if own_contact and len(own_contact) > 13 and own_contact[13]:
            image = load_image_xobject(resolve_logo_path(own_contact[13]))
        if own_contact and not tax_number:
            tax_kind, tax_number = tax_id_kind(tax_id_under(own_contact, seller_company or seller_name))
        if own_contact and len(own_contact) > 25:
            seller_addr_extra = own_contact[25] or ''

    # Käufer-Kontakt für Kunden-Nr. und Adress-Zusatzzeile
    buyer_customer_number = ''
    buyer_addr_extra = ''
    customer_id = quote[13]
    if customer_id:
        buyer_contact = db.get_contact_by_id(customer_id)
        if buyer_contact:
            if len(buyer_contact) > 2:
                buyer_customer_number = buyer_contact[2] or ''
            if len(buyer_contact) > 25:
                buyer_addr_extra = buyer_contact[25] or ''

    # Dreispaltige Fußzeile (Anschrift | Kontakt) – pro Seite identisch
    col_address = [seller_company or seller_name]
    if seller_addr_extra:
        col_address.append(seller_addr_extra)
    col_address += [seller_street, f"{seller_postal} {seller_city}".strip()]
    # Kontakt als (Bezeichnung, Wert): Die Werte stehen bündig untereinander (``draw_footer_columns``)
    col_contact = []
    if seller_phone:
        col_contact.append(("Tel:", seller_phone))
    if seller_email:
        col_contact.append(("E-Mail:", seller_email))
    if seller_website:
        col_contact.append(("Web:", seller_website, True))
    if tax_number:
        col_contact.append(("USt-IdNr.:" if tax_kind == 'vat' else "Steuer-Nr.:", tax_number))

    # ── Content-Stream (seitenfähig) ──────────────────────────────────────────
    flow = D.PageFlow([col_address, col_contact, []])

    # Reihenfolge und Bezeichnungen wie im Eingabeformular (``pages_quote``): die Daten zusammen, dann die Nummern
    meta = [("Datum:", quote_date)]
    if valid_until:
        meta.append(("gültig bis:", valid_until))
    # Der geplante Leistungszeitraum steht wie im Rechnungs-PDF in zwei Zeilen („Leistungszeitraum:“ mit dem Beginn, darunter „bis“ mit dem Ende, ISO wie die übrigen
    # Kopfdaten); ``draw_letterhead`` setzt die Zeilen der Reihe nach und beginnt die Tabelle unter dem Kopf: Mehr Zeilen schieben sie nach unten
    delivery_date = quote[25]
    period = service_period(delivery_date, quote[InvoiceCol.SERVICE_DATE_END] if len(quote) > InvoiceCol.SERVICE_DATE_END else None)
    if period:
        meta += [("Leistungszeitraum:", delivery_date), ("", f"bis {period[1].isoformat()}")]
    elif is_iso_date(delivery_date):                # nur ein Kalendertag wird gedruckt – wie die Umwandlung in eine Rechnung ihn liest
        meta.append(("Leistungsdatum:", delivery_date))
    meta.append(("Angebots-Nr.:", quote_number))
    if buyer_customer_number:
        meta.append(("Kunden-Nr.:", buyer_customer_number))
    # Absenderzeile im Adressfeld OHNE Zusatzzeile (nur in der Fußzeile)
    sender_line = " · ".join(p for p in [
        seller_company or seller_name, seller_street,
        f"{seller_postal} {seller_city}".strip()] if p)
    buyer_country = quote[19] if len(quote) > 19 else None
    address_lines = D.address_block(buyer_company, buyer_name, buyer_addr_extra,
                                    buyer_street, buyer_postal, buyer_city, buyer_country)
    flow.y = D.draw_letterhead(flow.ops, image, "Angebot", meta, sender_line, address_lines)

    # Einleitungstext
    D.flow_richtext(flow, intro_text, size=10, leading=14)
    if intro_text:
        flow.y -= 6

    items = [{'pos': it[2], 'quantity': it[5], 'unit': unit_display(it[6]),
              'description': it[4], 'price': it[7], 'total': it[8]} for it in items_rows]
    # Steuersatz je Position (``Invoices.MixedTaxRates``): je Position ihr Satz, im Summenblock eine Zeile je Satzgruppe – nur mit dem
    # Kennzeichen, nie nach den Sätzen der Positionen. ``tax_rate`` ist bei so einem Beleg nur ein Platzhalter und wird nicht gedruckt
    per_item = per_item_rates(quote, items_rows, tax_rate)
    if per_item is not None:
        for item, rate in zip(items, per_item.item_rates):
            item['rate'] = rate
    else:
        log_unflagged_rates(quote, items_rows, tax_rate)             # nur das Log; gedruckt wird wie immer
    log_snapshot_findings(quote, items_rows, tax_rate)               # ebenso: nur das Log
    # Ohne Umsatzsteuerausweis (§ 19 UStG) steht der Hinweis unter den Summen – es sei denn, Einleitung oder Schluss
    # (Richtext) zitieren das Gesetz schon; Positionstexte zählen nicht. Mit Steuerausweis steht dort, wenn die steuerfreien
    # Positionen die Momentaufnahme eines Steuersatzes der Stammdaten tragen, deren Befreiungsgrund (``exemption_note``; ein Angebot baut
    # kein Modell der E-Rechnung, deshalb schreibt es die Zeile zu verschiedenen Gründen selbst: mit der Belegnummer)
    tax_note = small_business_note(tax_rate, intro_text, closing_text) or (exemption_note(items_rows, quote_number) if show_tax else None)
    # Beleg mit EINEM Satz und Momentaufnahme: der Satz in der Steuerzeile mit Dezimalkomma wie in jeder Satzgruppe; sonst wie immer
    rate_text = snapshot_rate_text(items_rows, tax_rate)
    D.draw_item_table(flow, items, tax_rate_pct=_pct(tax_rate) if rate_text is None else rate_text,
                      sum_net=sum_net, tax_amount=tax_amount, sum_gross=sum_gross,
                      show_tax=show_tax, tax_note=tax_note,
                      tax_groups=None if per_item is None else per_item.groups,
                      exempt_rates=frozenset() if per_item is None else per_item.exempt,
                      document_number='' if per_item is None else per_item.number)

    # Schlusstext: eine Zeile tiefer beginnen, dann seitenweise fließen lassen
    D.flow_richtext(flow, closing_text, size=10, leading=14, gap_before=20)

    full_pdf = build_multi_page_pdf(flow.finish(), image=image, title=f'Angebot {quote_number}', author=seller_company or seller_name,
                                    subject=f'Angebot an {buyer_company or buyer_name}', missing=missing)

    pdf_path = invoice_file_path(quote, 'pdf', db)
    try:
        write_document(pdf_path, full_pdf)
        print(f"Quote PDF saved to: {pdf_path}")
        former = quote[InvoiceCol.PDF_PATH]
        if isinstance(former, str) and os.path.abspath(os.path.dirname(former)) == os.path.abspath(os.path.dirname(pdf_path)):     # was in einem früheren Jahr entstand, bleibt
            drop_stale_file(former, pdf_path, db, quote_id, quote)
        db.update_invoice_pdf_path(quote_id, pdf_path)
    except Exception as e:
        print(f"Error saving quote PDF: {e}")
        return None, None

    return full_pdf, pdf_path
