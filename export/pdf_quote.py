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
from db.invoices import InvoiceCol, service_period
from db.invoice_versions import is_iso_date
from .pdf_core import build_multi_page_pdf
from .invoice_files import drop_stale_file, invoice_file_path, one_at_a_time, write_document
from . import pdf_document as D
from .einvoice_model import exemption_note, small_business_note


@one_at_a_time
def generate_quote_pdf(db: Database, quote_id: int, missing=None, hints=None):
    """PDF für ein bestehendes Angebot erzeugen. Returns (pdf_bytes, pdf_path). ``missing`` (Menge) nimmt die Zeichen auf, die sich nicht drucken lassen, ``hints`` (Liste)
    den Satz, warum das Logo fehlt.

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

    head = D.letterhead(db, quote, hints)
    valid_until = quote[46] if len(quote) > 46 else ''
    intro_text = quote[47] if len(quote) > 47 else ''
    closing_text = quote[48] if len(quote) > 48 else ''

    # ── Content-Stream (seitenfähig) ──────────────────────────────────────────
    flow = D.PageFlow([*head.footer, []])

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
    if head.customer_number:
        meta.append(("Kunden-Nr.:", head.customer_number))
    flow.y = D.draw_letterhead(flow.ops, head.image, "Angebot", meta, head.sender_line, head.address_lines)

    # Einleitungstext
    D.flow_richtext(flow, intro_text, size=10, leading=14)
    if intro_text:
        flow.y -= 6

    # Ohne Umsatzsteuerausweis (§ 19 UStG) steht der Hinweis unter den Summen – es sei denn, Einleitung oder Schluss
    # (Richtext) zitieren das Gesetz schon; Positionstexte zählen nicht. Mit Steuerausweis steht dort, wenn die steuerfreien
    # Positionen die Momentaufnahme eines Steuersatzes der Stammdaten tragen, deren Befreiungsgrund (``exemption_note``; ein Angebot baut
    # kein Modell der E-Rechnung, deshalb schreibt es die Zeile zu verschiedenen Gründen selbst: mit der Belegnummer)
    tax_rate = D.head_rate(quote)
    tax_note = small_business_note(tax_rate, intro_text, closing_text) or (exemption_note(items_rows, quote_number) if tax_rate >= 0 else None)
    D.draw_positions(flow, quote, items_rows, tax_note)

    # Schlusstext: eine Zeile tiefer beginnen, dann seitenweise fließen lassen
    D.flow_richtext(flow, closing_text, size=10, leading=14, gap_before=20)

    full_pdf = build_multi_page_pdf(flow.finish(), image=head.image, title=f'Angebot {quote_number}', author=head.sender,
                                    subject=f'Angebot an {head.recipient}', missing=missing)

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
