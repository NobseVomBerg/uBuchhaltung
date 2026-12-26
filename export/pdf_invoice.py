# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Rechnungs-PDF-Generator.

Erzeugt das Rechnungs-PDF direkt aus den Datenbankdaten – als hybride E-Rechnung
(ZUGFeRD 2.x / Factur-X, Profil EN 16931): PDF/A-3b mit eingebetteter
``factur-x.xml`` (CII). Die gemeinsamen
Dokument-Bausteine (Kopf, Adressen, Positionstabelle, Beträge) liegen in
:mod:`export.pdf_document` und werden mit dem Angebots-Generator geteilt; hier bleiben
nur die rechnungsspezifischen Teile (Zahlungsbedingungen, Bankverbindung, Fußzeile).
"""
import datetime
import html
import os
from db import Database
from db.invoice_lock import STORNO_KIND
from db.invoices import InvoiceCol, service_period
from db.payment_terms import payment_text
from money import to_minor
from .pdf_core import (load_image_xobject, build_multi_page_pdf, resolve_logo_path)
from .cii_invoice import build_cii
from .einvoice_model import (build_einvoice, correction_note_text, correction_notice, exemption_note, log_snapshot_findings,
                             log_unflagged_rates, per_item_rates, replacement_note, skonto_sentence, small_business_note,
                             snapshot_rate_text, unit_display)
from .invoice_files import drop_stale_file, invoice_file_path, write_document
from .richtext import text_as_richtext
from . import pdf_document as D

STORNO_TITLE = 'Stornorechnung'


def _german_date(value):
    """ISO-Datum (``JJJJ-MM-TT``) als ``TT.MM.JJJJ``; was sich nicht lesen lässt, bleibt, wie es ist."""
    try:
        return datetime.date.fromisoformat(str(value)[:10]).strftime('%d.%m.%Y')
    except ValueError:
        return str(value or '')


def _pct(tax_rate):
    """Steuersatz als Prozent (DB speichert teils 0.19, teils 19)."""
    if tax_rate is None:
        return 0
    return tax_rate * 100 if tax_rate <= 1 else tax_rate


def generate_invoice_pdf(db: Database, invoice_id: int, missing=None):
    """PDF für eine bestehende Rechnung erzeugen. ``missing`` (Menge) nimmt die Zeichen auf, die sich nicht drucken lassen.

    Returns:
        tuple: (pdf_bytes, pdf_path) oder (None, None), falls Rechnung/Positionen fehlen
        oder die ID zu einem Angebot gehört (dessen PDFPath bleibt unberührt).
    """
    invoice = db.get_document(invoice_id, 'invoice')
    if not invoice:
        print(f"Invoice {invoice_id} not found")
        return None, None

    invoice_items = db.get_invoice_items(invoice_id)
    if not invoice_items:
        print(f"No items found for invoice {invoice_id}")
        return None, None

    # Das Modell der E-Rechnung wird einmal gebaut: Die eingebettete CII, das Skonto und die Steuernummer im Fuß lesen es.
    # Schlägt das fehl, bricht das PDF ab – kein stilles Nicht-Hybrid-PDF.
    model = build_einvoice(db, invoice, invoice_items)

    invoice_number = invoice[1] or 'DRAFT'
    invoice_date = invoice[2] or datetime.datetime.now().strftime('%Y-%m-%d')
    # Stornorechnung: eigener Titel, „zu Rechnung Nr. … vom …“ unter dem Titel, die gespeicherten (negativen)
    # Beträge; sie trägt nie den Hinweis einer Berichtigung
    storno = len(invoice) > 50 and invoice[50] == STORNO_KIND
    doc_title = STORNO_TITLE if storno else 'Rechnung'
    subtitle = None
    if storno:
        original = db.get_invoice_by_id(invoice[51]) if invoice[51] else None
        if original is not None:
            subtitle = f"zu Rechnung Nr. {original[1]} vom {_german_date(original[2])}"

    seller_name = invoice[4] or ''
    seller_company = invoice[5] or ''
    seller_street = invoice[6] or ''
    seller_postal = invoice[7] or ''
    seller_city = invoice[8] or ''
    seller_email = invoice[11] or ''
    seller_phone = invoice[12] or ''
    # die Webseite der eigenen Firma, wie die Rechnung sie beim Speichern übernommen hat (Momentaufnahme wie E-Mail und Telefon, seit 2.15.0)
    seller_website = str(invoice[InvoiceCol.SELLER_WEBSITE] or '').strip() if len(invoice) > InvoiceCol.SELLER_WEBSITE else ''

    buyer_name = invoice[14] or ''
    buyer_company = invoice[15] or ''
    buyer_street = invoice[16] or ''
    buyer_postal = invoice[17] or ''
    buyer_city = invoice[18] or ''

    bank_name = invoice[31] or ''
    bank_iban = invoice[32] or ''
    bank_bic = invoice[33] or ''

    # 0 nicht zu 19% verfälschen; Sentinel -1 = Kleinunternehmer (§19), keine USt
    tax_rate = invoice[35] if invoice[35] is not None else 0.19
    show_tax = tax_rate >= 0
    sum_net = invoice[36] or 0
    tax_amount = invoice[37] or 0
    sum_gross = invoice[38] or 0

    # Der Zahlungshinweis wie in Maske und E-Rechnung; ohne festgelegten der Standardtext zum Zahlungsziel (mit Skonto die Fassung ohne „ohne jeden Abzug“)
    terms_text = payment_text(invoice[26], invoice[2], invoice[27], invoice[38], skonto=model.skonto is not None)
    payment_terms = text_as_richtext(terms_text)

    # Logo und Adress-Zusatzzeile der eigenen Firma laden (live, wie bisher; die Steuernummer steht in der Momentaufnahme)
    image = None
    seller_addr_extra = ''
    own_company_id = invoice[3]
    if own_company_id:
        own_contact = db.get_contact_by_id(own_company_id)
        if own_contact and len(own_contact) > 13 and own_contact[13]:
            image = load_image_xobject(resolve_logo_path(own_contact[13]))
        if own_contact and len(own_contact) > 25:
            seller_addr_extra = own_contact[25] or ''

    # Käufer-Kontakt für Kunden-Nr. und Adress-Zusatzzeile
    buyer_customer_number = ''
    buyer_addr_extra = ''
    customer_id = invoice[13]
    if customer_id:
        buyer_contact = db.get_contact_by_id(customer_id)
        if buyer_contact:
            if len(buyer_contact) > 2:
                buyer_customer_number = buyer_contact[2] or ''
            if len(buyer_contact) > 25:
                buyer_addr_extra = buyer_contact[25] or ''

    # Dreispaltige Fußzeile (Anschrift | Kontakt | Bankverbindung) – pro Seite
    col_address = [seller_company or seller_name]
    if seller_addr_extra:
        col_address.append(seller_addr_extra)
    col_address += [seller_street, f"{seller_postal} {seller_city}".strip()]
    # Kontakt und Bank als (Bezeichnung, Wert): Die Werte einer Spalte stehen bündig untereinander (``draw_footer_columns``)
    col_contact = []
    if seller_phone:
        col_contact.append(("Tel:", seller_phone))
    if seller_email:
        col_contact.append(("E-Mail:", seller_email))
    if seller_website:
        col_contact.append(("Web:", seller_website, True))
    # USt-IdNr. oder Steuernummer aus der Momentaufnahme der Rechnung (der Kontakt nur, wenn sie leer ist: Import)
    if model.seller.vat_id:
        col_contact.append(("USt-IdNr.:", model.seller.vat_id))
    elif model.seller.tax_number:
        col_contact.append(("Steuer-Nr.:", model.seller.tax_number))
    col_bank = []
    if bank_name or bank_iban or bank_bic:
        col_bank.append("Bankverbindung")
        if bank_name:
            col_bank.append(("Bank:", bank_name))
        if bank_iban:
            col_bank.append(("IBAN:", bank_iban))
        if bank_bic:
            col_bank.append(("BIC:", bank_bic))

    # ── Content-Stream aufbauen (seitenfähig) ────────────────────────────────
    flow = D.PageFlow([col_address, col_contact, col_bank])

    # Reihenfolge und Bezeichnungen wie im Eingabeformular (``pages_invoice``): die beiden Daten zusammen, dann die Nummern
    meta_rows = [("Rechnungsdatum:", invoice_date)]
    # Ein Leistungszeitraum steht in zwei Zeilen (die Wertspalte ist 75 pt breit, „2026-03-01 – 2026-03-31“ brauchte 113): „Leistungszeitraum:“ mit dem Beginn, darunter
    # „bis“ mit dem Ende – im ISO-Format wie die übrigen Kopfdaten; die Zeile ohne Bezeichnung zeichnet ``draw_letterhead`` wie jede andere
    period = service_period(invoice[25], invoice[56] if len(invoice) > 56 else None)
    if period:
        meta_rows += [("Leistungszeitraum:", invoice[25]), ("", f"bis {period[1].isoformat()}")]
    elif invoice[25]:
        meta_rows.append(("Leistungsdatum:", invoice[25]))
    meta_rows.append(("Rechnungs-Nr.:", invoice_number))
    if buyer_customer_number:
        meta_rows.append(("Kunden-Nr.:", buyer_customer_number))
    # Eine berichtigte Fassung nennt ihre Nummer im Kopf und trägt den Hinweis vor der Positionstabelle
    # (derselbe Text steht als BT-22 in der eingebetteten E-Rechnung); er ergibt sich aus dem Stand der Datenbank
    notice = None if storno else correction_notice(db, invoice)
    replaced = None if storno else replacement_note(db, invoice)
    if notice:
        meta_rows.append(("Fassung:", str(notice.version)))
    # Absenderzeile im Adressfeld OHNE Zusatzzeile (sonst zu lang); die
    # Zusatzzeile erscheint nur in der Fußzeile.
    sender_line = " · ".join(p for p in [
        seller_company or seller_name, seller_street,
        f"{seller_postal} {seller_city}".strip()] if p)
    buyer_country = invoice[19] if len(invoice) > 19 else None
    address_lines = D.address_block(buyer_company, buyer_name, buyer_addr_extra,
                                    buyer_street, buyer_postal, buyer_city, buyer_country)
    flow.y = D.draw_letterhead(flow.ops, image, doc_title, meta_rows, sender_line, address_lines,
                               subtitle=subtitle)
    # Die Ersatzrechnung nennt die stornierte Rechnung (derselbe Text steht als BT-22 in der E-Rechnung), vor dem
    # Hinweis einer berichtigten Fassung
    if replaced:
        D.flow_richtext(flow, f'<b>{html.escape(replaced, quote=False)}</b>', size=9, leading=12)
    if notice:
        D.flow_richtext(flow, f'<b>{html.escape(correction_note_text(notice), quote=False)}</b>',
                        size=9, leading=12)

    items = [{'pos': it[2], 'quantity': it[5], 'unit': unit_display(it[6]),
              'description': it[4], 'price': it[7], 'total': it[8]} for it in invoice_items]
    # Steuersatz je Position (``Invoices.MixedTaxRates``): je Position ihr Satz, im Summenblock eine Zeile je Satzgruppe – nur mit dem
    # Kennzeichen, nie nach den Sätzen der Positionen. ``tax_rate`` ist bei so einem Beleg nur ein Platzhalter und wird nicht gedruckt
    per_item = per_item_rates(invoice, invoice_items, tax_rate)
    if per_item is not None:
        for item, rate in zip(items, per_item.item_rates):
            item['rate'] = rate
    else:
        log_unflagged_rates(invoice, invoice_items, tax_rate)        # nur das Log; gedruckt wird wie immer
    log_snapshot_findings(invoice, invoice_items, tax_rate)          # ebenso: nur das Log
    # Ohne Umsatzsteuerausweis (§ 19 UStG) steht der Hinweis unter den Summen – es sei denn, der Zahlungshinweis (samt
    # Standardtext) zitiert das Gesetz schon: im gedruckten Wortlaut UND als Richtext gelesen – in einem Kommentar oder
    # Attribut zitiert er nichts, auch wenn es wörtlich dasteht; Positionstexte zählen nicht. Derselbe Wortlaut steht als
    # BT-120 in der E-Rechnung. Mit Steuerausweis steht dort, wenn die steuerfreien Positionen die Momentaufnahme eines Steuersatzes
    # der Stammdaten tragen, deren Befreiungsgrund (``exemption_note``, ebenso BT-120 und derselbe Text); der Hinweis nach § 19 hat Vorrang
    tax_note = (small_business_note(tax_rate, payment_terms) or small_business_note(tax_rate, terms_text)
                or (exemption_note(invoice_items) if show_tax else None))
    # Beleg mit EINEM Satz und Momentaufnahme: der Satz in der Steuerzeile mit Dezimalkomma wie in jeder Satzgruppe; sonst wie immer
    rate_text = snapshot_rate_text(invoice_items, tax_rate)
    D.draw_item_table(flow, items, tax_rate_pct=_pct(tax_rate) if rate_text is None else rate_text,
                      sum_net=sum_net, tax_amount=tax_amount, sum_gross=sum_gross,
                      show_tax=show_tax, tax_note=tax_note,
                      tax_groups=None if per_item is None else per_item.groups,
                      exempt_rates=frozenset() if per_item is None else per_item.exempt,
                      document_number='' if per_item is None else per_item.number)

    # Zahlungsbedingungen (Fließtext), danach das Skonto: Fristende, Abzug und Zahlbetrag auf Grundlage des gedruckten
    # Bruttos; die Zeile für die E-Rechnung (BR-DE-18) steht in der CII und im UBL
    D.flow_richtext(flow, payment_terms, size=9, leading=12, gap_before=6)
    if model.skonto:
        sentence = skonto_sentence(model.skonto, to_minor(sum_gross), model.due_date)
        D.flow_richtext(flow, html.escape(sentence, quote=False), size=9, leading=12, gap_before=4)

    # Eingebettete E-Rechnung (CII) aus demselben Modell wie die UBL-XRechnung.
    facturx_xml = build_cii(model)
    full_pdf = build_multi_page_pdf(
        flow.finish(), image=image, title=f"{doc_title} {invoice_number}",
        author=seller_company or seller_name, subject=f"{doc_title} an {buyer_company or buyer_name}",
        facturx_xml=facturx_xml, missing=missing)

    # PDF-Datei speichern (im Datenbereich des aktuellen Nutzers) unter der
    # Namenskonvention "[Rechnungs-Nr.] [Kundenname]" (todo #2)
    pdf_path = invoice_file_path(invoice, 'pdf', db)

    try:
        write_document(pdf_path, full_pdf)
        print(f"PDF saved to: {pdf_path}")
        # Umbenannte Rechnung (neue Nummer/anderer Kunde): Vorgänger entfernen
        drop_stale_file(invoice[InvoiceCol.PDF_PATH], pdf_path, db, invoice_id)
        db.update_invoice_pdf_path(invoice_id, pdf_path)
    except Exception as e:
        print(f"Error saving PDF file: {e}")
        return None, None

    return full_pdf, pdf_path
