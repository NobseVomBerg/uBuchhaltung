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
from db import Database
from db.invoice_lock import STORNO_KIND
from db.invoices import service_period
from db.payment_terms import payment_text
from money import to_minor
from .pdf_core import build_multi_page_pdf
from .cii_invoice import build_cii
from .einvoice_model import (build_einvoice, correction_note_text, correction_notice, exemption_note, replacement_note, skonto_sentence,
                             small_business_note)
from .invoice_files import drop_former_files, invoice_file_path, write_document
from .richtext import text_as_richtext
from . import pdf_document as D

STORNO_TITLE = 'Stornorechnung'


def _german_date(value):
    """ISO-Datum (``JJJJ-MM-TT``) als ``TT.MM.JJJJ``; was sich nicht lesen lässt, bleibt, wie es ist."""
    try:
        return datetime.date.fromisoformat(str(value)[:10]).strftime('%d.%m.%Y')
    except ValueError:
        return str(value or '')


def generate_invoice_pdf(db: Database, invoice_id: int, missing=None, hints=None):
    """PDF für eine bestehende Rechnung erzeugen. ``missing`` (Menge) nimmt die Zeichen auf, die sich nicht drucken lassen, ``hints`` (Liste) den Satz, warum das Logo fehlt.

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

    head = D.letterhead(db, invoice, hints)
    # Der Zahlungshinweis wie in Maske und E-Rechnung; ohne festgelegten der Standardtext zum Zahlungsziel (mit Skonto die Fassung ohne „ohne jeden Abzug“)
    terms_text = payment_text(invoice[26], invoice[2], invoice[27], invoice[38], skonto=model.skonto is not None)
    payment_terms = text_as_richtext(terms_text)

    # ── Content-Stream aufbauen (seitenfähig), mit drei Fußspalten je Seite: Anschrift, Kontakt, Bankverbindung ──
    bank = [line for line in (("Bank:", invoice[31]), ("IBAN:", invoice[32]), ("BIC:", invoice[33])) if line[1]]
    flow = D.PageFlow([*head.footer, ["Bankverbindung", *bank] if bank else []])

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
    if head.customer_number:
        meta_rows.append(("Kunden-Nr.:", head.customer_number))
    # Eine berichtigte Fassung nennt ihre Nummer im Kopf und trägt den Hinweis vor der Positionstabelle
    # (derselbe Text steht als BT-22 in der eingebetteten E-Rechnung); er ergibt sich aus dem Stand der Datenbank
    notice = None if storno else correction_notice(db, invoice)
    replaced = None if storno else replacement_note(db, invoice)
    if notice:
        meta_rows.append(("Fassung:", str(notice.version)))
    flow.y = D.draw_letterhead(flow.ops, head.image, doc_title, meta_rows, head.sender_line, head.address_lines, subtitle=subtitle)
    # Die Ersatzrechnung nennt die stornierte Rechnung (derselbe Text steht als BT-22 in der E-Rechnung), vor dem
    # Hinweis einer berichtigten Fassung
    if replaced:
        D.flow_richtext(flow, f'<b>{html.escape(replaced, quote=False)}</b>', size=9, leading=12)
    if notice:
        D.flow_richtext(flow, f'<b>{html.escape(correction_note_text(notice), quote=False)}</b>',
                        size=9, leading=12)

    # Ohne Umsatzsteuerausweis (§ 19 UStG) steht der Hinweis unter den Summen – es sei denn, der Zahlungshinweis (samt
    # Standardtext) zitiert das Gesetz schon: im gedruckten Wortlaut UND als Richtext gelesen – in einem Kommentar oder
    # Attribut zitiert er nichts, auch wenn es wörtlich dasteht; Positionstexte zählen nicht. Derselbe Wortlaut steht als
    # BT-120 in der E-Rechnung. Mit Steuerausweis steht dort, wenn die steuerfreien Positionen die Momentaufnahme eines Steuersatzes
    # der Stammdaten tragen, deren Befreiungsgrund (``exemption_note``, ebenso BT-120 und derselbe Text); der Hinweis nach § 19 hat Vorrang
    tax_rate = D.head_rate(invoice)
    tax_note = (small_business_note(tax_rate, payment_terms) or small_business_note(tax_rate, terms_text)
                or (exemption_note(invoice_items) if tax_rate >= 0 else None))
    D.draw_positions(flow, invoice, invoice_items, tax_note)

    # Zahlungsbedingungen (Fließtext), danach das Skonto: Fristende, Abzug und Zahlbetrag auf Grundlage des gedruckten
    # Bruttos; die Zeile für die E-Rechnung (BR-DE-18) steht in der CII und im UBL
    D.flow_richtext(flow, payment_terms, size=9, leading=12, gap_before=6)
    if model.skonto:
        sentence = skonto_sentence(model.skonto, to_minor(invoice[38] or 0), model.due_date)
        D.flow_richtext(flow, html.escape(sentence, quote=False), size=9, leading=12, gap_before=4)

    # Eingebettete E-Rechnung (CII) aus demselben Modell wie die UBL-XRechnung.
    facturx_xml = build_cii(model)
    full_pdf = build_multi_page_pdf(
        flow.finish(), image=head.image, title=f"{doc_title} {invoice_number}",
        author=head.sender, subject=f"{doc_title} an {head.recipient}",
        facturx_xml=facturx_xml, missing=missing)

    # PDF-Datei speichern (im Datenbereich des aktuellen Nutzers) unter der
    # Namenskonvention "[Rechnungs-Nr.] [Kundenname]" (todo #2)
    pdf_path = invoice_file_path(invoice, 'pdf', db)

    try:
        write_document(pdf_path, full_pdf)
        print(f"PDF saved to: {pdf_path}")
        # Umbenannte Rechnung (neue Nummer/anderer Kunde): Vorgänger entfernen
        drop_former_files(db, invoice, 'pdf', pdf_path)
        db.update_invoice_pdf_path(invoice_id, pdf_path)
    except Exception as e:
        print(f"Error saving PDF file: {e}")
        return None, None

    return full_pdf, pdf_path
