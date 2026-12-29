# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Erzeugung von Ausgabe-/Export-Dokumenten (abhängigkeitsarm).

Module:
  - pdf_core, pdfa, pdf_text – PDF-Primitive (Escaping, Logo, Seiten), PDF/A-3b, Schrift und Umbruch
  - pdf_document             – was Rechnung und Angebot gleich drucken (Kopf, Fuß, Positionen, Fließtext)
  - pdf_invoice, pdf_quote   – Rechnungs- und Angebots-PDF
  - pdf_table                – der Rahmen aller Berichte: pdf_bwa, pdf_euer, pdf_susa, pdf_liquidity, pdf_ustva
  - pdf_worktime             – Arbeitszeit-/Monatsstundenzettel (PDF)
  - einvoice_model           – neutrales Modell der E-Rechnung; daraus cii_invoice (ZUGFeRD) und xrechnung_invoice (UBL)
  - unit_codes, vat_ids      – Einheiten und USt-IdNr. der E-Rechnung
  - invoice_files            – Ablage/Namensschema der Rechnungsdokumente (PDF + XML)
  - csv_table                – der Rahmen der CSV-Auswertungen: csv_bwa, csv_susa
  - datev                    – DATEV-Buchungsstapel-Export (CSV)
  - richtext                 – formatierter Text der Dokumente
"""
