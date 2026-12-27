# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Tests for DocumentParser._parse_vbr_text – VBR bank statement text parser.

These tests work on plain text strings (no PDF required) and verify the
regex-based transaction extraction logic.
"""
import sys
import os
import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from importers.document_parser import DocumentParser
from importers.vbr import page_parts, parse_text


def page_body(text):
    """Der Rumpf einer Seite, ohne Kopf und Fuß."""
    return page_parts(text)[0]


@pytest.fixture
def parser():
    return DocumentParser(data_dir='/tmp/test_belege', log_dir='/tmp/test_log')


YEAR = 2024


class TestParseVbrText:
    def test_single_debit_transaction(self, parser):
        """S = Soll = debit = negative amount."""
        text = (
            "01.12. 01.12. Lastschrift PN:931 1.142,18 S\n"
            "Telekom AG\n"
            "Rechnung Nov\n"
        )
        txns = parser._parse_vbr_text(text, YEAR)
        assert len(txns) == 1
        t = txns[0]
        assert t['amount'] == pytest.approx(-1142.18)
        assert t['date'] == '2024-12-01'
        assert 'Telekom' in t['recipient']

    def test_single_credit_transaction(self, parser):
        """H = Haben = credit = positive amount."""
        text = (
            "15.03. 15.03. Gutschrift 2.500,00 H\n"
            "Kunde GmbH\n"
            "Zahlung Rechnungen\n"
        )
        txns = parser._parse_vbr_text(text, YEAR)
        assert len(txns) == 1
        assert txns[0]['amount'] == pytest.approx(2500.0)
        assert txns[0]['date'] == '2024-03-15'

    def test_multiple_transactions(self, parser):
        """Two consecutive transactions are both parsed."""
        text = (
            "03.01. 03.01. Überweisung 200,00 S\n"
            "Empfänger A\n"
            "Referenz A\n"
            "10.01. 10.01. Gutschrift 500,00 H\n"
            "Empfänger B\n"
            "Referenz B\n"
        )
        txns = parser._parse_vbr_text(text, YEAR)
        assert len(txns) == 2
        amounts = sorted(t['amount'] for t in txns)
        assert amounts[0] == pytest.approx(-200.0)
        assert amounts[1] == pytest.approx(500.0)

    def test_german_thousands_separator(self, parser):
        """1.234,56 (German format) parses correctly."""
        text = "07.06. 07.06. Lastschrift 1.234,56 S\nMuster AG\n"
        txns = parser._parse_vbr_text(text, YEAR)
        assert txns[0]['amount'] == pytest.approx(-1234.56)

    def test_iban_extracted(self, parser):
        """IBAN in detail lines is captured in foreign_iban."""
        text = (
            "20.05. 20.05. Überweisung 100,00 S\n"
            "Empfänger\n"
            "IBAN: DE89370400440532013000\n"
            "Verwendungszweck\n"
        )
        txns = parser._parse_vbr_text(text, YEAR)
        assert len(txns) == 1
        assert txns[0]['foreign_iban'] == 'DE89370400440532013000'

    def test_sepa_fields_removed_fieldwise(self, parser):
        """EREF/MREF/CRED/IBAN/BIC werden feldweise entfernt (auch bei
        Zeilenumbruch mitten im Feld) — der Inhalt davor bleibt vollständig.
        Früher wurde ab dem ersten Schlüsselwort der gesamte Rest verworfen."""
        text = (
            "13.07. 13.07. Lastschrift PN:931 8,22 S\n"
            "Onlineshop Beispiel S.C.A.\n"
            "302-1234567-8901234 Bestellung ABC123XYZ EREF\n"
            ": ABC123XYZ MREF: xTestMandat)28R\n"
            "4 CRED: DE98ZZZ09999999999 IBAN: DE89370400440532013000\n"
            "0 BIC: GENODEF1XXX\n"
        )
        txns = parser._parse_vbr_text(text, YEAR)
        assert len(txns) == 1
        t = txns[0]
        assert t['recipient'] == 'Onlineshop Beispiel S.C.A.'
        assert t['reference'] == '302-1234567-8901234 Bestellung ABC123XYZ'
        assert t['foreign_iban'] == 'DE89370400440532013000'

    def test_multiline_purpose_fully_preserved(self, parser):
        """Mehrzeiliger Verwendungszweck vor dem SEPA-Block bleibt komplett
        erhalten (Kern des Verlustfrei-Fixes)."""
        text = (
            "02.04. 02.04. Überweisung 250,00 S\n"
            "Vermietung Beispiel GmbH\n"
            "Miete April Objekt Musterweg 1\n"
            "inkl. Nebenkosten lt. Vertrag\n"
            "EREF: NOTPROVIDED IBAN: DE89370400440532013000 BIC: GENODEF1XXX\n"
        )
        txns = parser._parse_vbr_text(text, YEAR)
        assert len(txns) == 1
        t = txns[0]
        assert t['recipient'] == 'Vermietung Beispiel GmbH'
        assert t['reference'] == ('Miete April Objekt Musterweg 1\n'
                                  'inkl. Nebenkosten lt. Vertrag')

    def test_content_between_and_after_sepa_fields_preserved(self, parser):
        """Feldwerte sind einzelne Token – Inhalt ZWISCHEN und NACH den
        Technikfeldern bleibt erhalten (Review-Befund: die erste Fassung war
        funktional noch ein Komplett-Abschnitt ab dem ersten Schlüsselwort)."""
        text = (
            "05.05. 05.05. Überweisung 99,00 S\n"
            "Empfänger GmbH\n"
            "Rechnung 4711 EREF: NOTPROVIDED Zusatz Vereinbarung\n"
            "IBAN: DE89370400440532013000 BIC: GENODEF1XXX Danke sehr\n"
        )
        txns = parser._parse_vbr_text(text, YEAR)
        ref = txns[0]['reference']
        assert 'Rechnung 4711' in ref
        assert 'Zusatz Vereinbarung' in ref
        assert 'Danke sehr' in ref
        assert 'NOTPROVIDED' not in ref
        assert 'DE8937' not in ref and 'GENODEF' not in ref

    def test_keyword_lookalikes_not_swallowed(self, parser):
        """Beidseitige Wortgrenzen + Pflicht-Doppelpunkt: 'Arabic', 'DB IC'
        und der Vorname 'Iban' sind keine SEPA-Schlüsselwörter."""
        text = (
            "11.03. 11.03. Überweisung 50,00 H\n"
            "Iban Garcia\n"
            "Arabic-Coffee Bestellung DB IC 2024 Hamburg\n"
        )
        txns = parser._parse_vbr_text(text, YEAR)
        assert txns[0]['recipient'] == 'Iban Garcia'
        assert txns[0]['reference'] == 'Arabic-Coffee Bestellung DB IC 2024 Hamburg'

    def test_footer_stripped(self, parser):
        """Page footer block (K-number + 'Bitte beachten') is ignored."""
        text = (
            "05.02. 05.02. Gutschrift 300,00 H\n"
            "Firma Z\n"
            "\n0128\n000\nK00009283\nBitte beachten Sie die Hinweise auf der Rückseite\n"
            "10.02. 10.02. Lastschrift 50,00 S\n"
            "Lieferant\n"
        )
        txns = parser._parse_vbr_text(text, YEAR)
        assert len(txns) == 2

    def test_empty_text_returns_empty_list(self, parser):
        txns = parser._parse_vbr_text("", YEAR)
        assert txns == []

    def test_no_transactions_in_header_only(self, parser):
        """Header lines without transaction patterns produce no results."""
        text = "Kontoauszug Nr. 1/2024\nIBAN DE89370400440532013000\nBIC VBRTDE1X\n"
        txns = parser._parse_vbr_text(text, YEAR)
        assert txns == []

    def test_year_used_in_date(self, parser):
        """Year parameter is applied to parsed dates."""
        text = "01.06. 01.06. Gutschrift 10,00 H\nKunde\n"
        txns_2023 = parser._parse_vbr_text(text, 2023)
        txns_2024 = parser._parse_vbr_text(text, 2024)
        assert txns_2023[0]['date'].startswith('2023')
        assert txns_2024[0]['date'].startswith('2024')


class TestPageBody:
    """Seitenumbruch: Kopf und Fuß raus, Buchung wieder zusammensetzen.

    Jede VBR-Seite trägt oben den Briefkopf bis "Bu-Tag Wert Vorgang" und
    unten Formularnummern plus die Fußnote. Läuft eine Buchung über den
    Umbruch, standen beide Blöcke mitten in ihren Detailzeilen: Die Fußnote
    wurde zum Empfänger, die echten Detailzeilen der Folgeseite fielen weg.
    """

    HEADER = (
        "Internet: www.volksbank-musterstadt.de\n"
        "Telefon: 0000 000-0 / Fax: 0000 000-000\n"
        "Bankleitzahl: 123 456 78\n"
        "Firmenkonto M\n"
        "EUR-Konto Kontonummer 12345678\n"
        "Nina Nutzer\n"
        "Kontoauszug Nr. 1/2024\n"
        "erstellt am 31.01.2024 22:05 Blatt 2 von 3\n"
        "Bu-Tag Wert Vorgang\n"
    )
    FOOTER = "0128\n000\nK00001234\n5M Bitte beachten Sie die Hinweise auf der Rueckseite\n"
    # Neuere Auszuege liefern die Fussnote ohne Leerzeichen
    FOOTER_TIGHT = "0128\n000\nK00001234 BittebeachtenSiedieHinweiseaufderRueckseite\n"

    def test_header_and_footer_are_cut(self):
        body = page_body(self.HEADER + "01.12. 01.12. Lastschrift 10,00 S\n"
                         "Musterhaendler GmbH\n" + self.FOOTER)
        assert body == "01.12. 01.12. Lastschrift 10,00 S\nMusterhaendler GmbH"

    def test_footer_without_spaces_is_cut(self):
        body = page_body(self.HEADER + "01.12. 01.12. Lastschrift 10,00 S\n"
                         "Musterhaendler GmbH\n" + self.FOOTER_TIGHT)
        assert 'beachten' not in body.lower().replace(' ', '')
        assert '0128' not in body

    def test_page_without_table_carries_no_bookings(self):
        """Die Hinweisseite am Ende hat keine Tabellenueberschrift."""
        assert page_body("Sehr geehrte Kundin,\nSie haben eine Bankmitteilung\n") == ''

    def test_transaction_across_the_page_break_is_reassembled(self, parser):
        """Der gemeldete Fehler: Kopfzeile am Seitenende, Details auf der
        Folgeseite. Frueher wurde die Fussnote zum Empfaenger."""
        seite1 = (self.HEADER + "17.01. 17.01. Lastschrift PN:931 42,08 S\n"
                  + self.FOOTER)
        seite2 = (self.HEADER + "Telefonanbieter Musterstadt GmbH\n"
                  "Kd-Nr.: 111, Rg-Nr.: 222, Ihre Rechnung\n"
                  "19.01. 19.01. Entgelt 5,00 S\nJahrespreis Karte\n" + self.FOOTER)

        rumpf = '\n'.join(page_body(s) for s in (seite1, seite2))
        txns = parser._parse_vbr_text(rumpf, YEAR)

        assert len(txns) == 2
        assert txns[0]['recipient'] == 'Telefonanbieter Musterstadt GmbH'
        assert 'Rg-Nr.: 222' in txns[0]['reference']
        assert txns[0]['amount'] == pytest.approx(-42.08)
        assert txns[1]['recipient'] == 'Jahrespreis Karte'

    def test_seitenweise_lesen_verlor_den_empfaenger(self, parser):
        """Gegenprobe: ohne den Zusammenbau bleibt nur Muell uebrig."""
        seite1 = (self.HEADER + "17.01. 17.01. Lastschrift PN:931 42,08 S\n"
                  + self.FOOTER)
        txns = parser._parse_vbr_text(seite1, YEAR)
        assert txns and txns[0]['recipient'] == '0128' and 'Bitte beachten' in txns[0]['reference']


class TestLinesOfABooking:
    """Kopf und Fuß der Seite sind ab, bevor eine Buchung gelesen wird: Jede Zeile zwischen zwei Buchungsköpfen gehört zu ihrer Buchung, auch wenn sie an den
    Vordruck erinnert. Ausgenommen sind nur Salden, Strichzeilen und der Übertrag zwischen zwei Blättern."""

    @pytest.mark.parametrize('details', [
        ['Blattner Elektro GmbH', 'Rechnung 12'],
        ['Muster Verlag', 'Abo Tageblatt Januar'],
        ['Grundbuchamt Musterstadt', 'Grundbuch Musterstadt Blatt 1234'],
        ['Muster AG', 'Erstattung Entgelt Kontoauszug 12/2024'],
        ['Muster AG', 'Rechnungsnummer', '4711', 'Danke'],
        ['Muster AG', 'Kundennummer', 'K00123456'],
        ['Grundbuchamt Musterstadt', 'Grundbuch Musterstadt', 'Blatt 1234'],
        ['Muster AG', 'Bitte beachten Sie unsere neue Anschrift'],
        ['Muster AG', 'Übertrag auf Sparkonto'],
        ['Fortsetzung Verlag GmbH', 'Heft 3'],
    ])
    def test_every_line_belongs_to_its_booking(self, parser, details):
        text = '02.01. 02.01. Dauerauftrag PN:4 100,00 S\n' + '\n'.join(details) + '\n03.01. 03.01. Gutschrift 5,00 H\nBeispiel Kunde GmbH\n'
        first, second = parser._parse_vbr_text(text, YEAR)
        assert [first['recipient'], *first['reference'].split('\n')] == details and second['recipient'] == 'Beispiel Kunde GmbH'

    @pytest.mark.parametrize('line', ['Übertrag auf Blatt 2 1.234,56 H', 'Übertrag von Blatt 1 1.234,56 H', 'Uebertrag auf Blatt 2', 'bertrag von Blatt 12 1,00 S',
                                      'ÜbertragaufBlatt21.234,56H', 'Übertrag auf Blatt 2 1.234,56 EUR H', 'Übertrag auf Blatt 2 EUR 1.234,56 H', 'Übertrag von Blatt 1 vom 03.01.2024 1.234,56 H',
                                      'Zwischensaldo Blatt 1 1.234,56 H', 'Fortsetzung auf Blatt 2',
                                      'Fortsetzung von Blatt 1', 'Blatt 2 folgt', 'Blatt 2 von 3', 'neuer Kontostand vom 31.01.2024 1,00 H', '\u2500' * 20])
    def test_what_the_bank_prints_between_two_pages_does_not(self, parser, line):
        text = f'02.01. 02.01. Dauerauftrag PN:4 100,00 S\nMuster AG\n{line}\nRechnung 12\n'
        (booking,) = parser._parse_vbr_text(text, YEAR)
        assert (booking['recipient'], booking['reference']) == ('Muster AG', 'Rechnung 12')

    @pytest.mark.parametrize('kind', ['Lastschrift PN:931', 'Basislastschrift', 'Überweisung', 'Ueberweisung', 'Überweisungsgutschr. PN:4', 'Dauerauftrag', 'Gutschrift', 'Kartenzahlung girocard',
                                      'LOHN/GEHALT'])
    @pytest.mark.parametrize('details', [['Versicherung Muster AG', 'Beitrag 4711', 'Abschluss Vertrag 12', 'Danke'], ['Abschluss Bau GmbH', 'Rechnung 7']])
    def test_the_word_abschluss_in_a_payment_does_not_replace_its_recipient(self, parser, kind, details):
        (booking,) = parser._parse_vbr_text(f'02.01. 02.01. {kind} 100,00 S\n' + '\n'.join(details) + '\n', YEAR)
        assert [booking['recipient'], *booking['reference'].split('\n')] == details

    @pytest.mark.parametrize('kind, details', [('Abschluss PN:905', ['Abschluss per 30.06.2024']), ('Entgelt', ['Kontoführung 5,00', 'Abschluss per 30.06.2024']),
                                               ('Lastschrift PN:905', ['Abschluss per 30.06.2024']), ('Abschluss PN:905', ['Kontoführung 5,00', 'Abschluss 2. Quartal'])])
    def test_the_closing_of_the_bank_keeps_the_bank_as_recipient(self, parser, kind, details):
        (booking,) = parser._parse_vbr_text(f'30.06. 30.06. {kind} 9,99 S\n' + '\n'.join(details) + '\n', YEAR)
        assert (booking['recipient'], booking['reference']) == ('VBR', details[-1])

    def test_the_sentence_of_the_footnote_in_a_purpose_does_not_end_the_page(self):
        body = ('02.01. 02.01. Dauerauftrag PN:4 100,00 S\nMuster AG\nBitte beachten Sie die Hinweise zur Kündigung\n'
                '03.01. 03.01. Gutschrift 5,00 H\nBeispiel Kunde GmbH')
        for foot in (TestPageBody.FOOTER, TestPageBody.FOOTER_TIGHT, ''):
            assert page_body(TestPageBody.HEADER + body + '\n' + foot).rstrip('\n') == body

    @pytest.mark.parametrize('sentence', ['Bitte beachten Sie die Hinweise', 'Bitte beachten Sie unsere Hinweise'])
    def test_nor_does_it_in_the_last_booking_of_the_page(self, sentence):
        """Der Fuß ist der unterste Treffer: Steht der Satz auch im Zweck darüber, bleibt der Zweck ganz."""
        body = f'02.01. 02.01. Lastschrift PN:4 100,00 S\nMuster AG\n{sentence}\nRechnung R26001'
        for foot in (TestPageBody.FOOTER, TestPageBody.FOOTER_TIGHT, '0128\n000\nK00001234'):
            assert page_body(TestPageBody.HEADER + body + '\n' + foot).rstrip('\n') == body

    @pytest.mark.parametrize('foot', ['0128\n000\nK00001234\n5M\nBitte beachten Sie die Hinweise', '0128\n000\nK00001234\nBitte beachten Sie die Hinweise',
                                      '0128\n000\nK00001234 5M Bitte beachten Sie die Hinweise'])
    def test_the_whole_form_number_is_cut_in_every_known_shape(self, foot):
        body = '02.01. 02.01. Dauerauftrag PN:4 100,00 S\nMuster AG\nABO 5M'
        assert page_body(TestPageBody.HEADER + body + '\n' + foot) == body

    @pytest.mark.parametrize('foot', ['0128\n000\nK00001234\n5M\nBitte beachten Sie die Hinweise', '0128\n000\nK00001234 BittebeachtenSiedieHinweise', '0128\n000\nK00001234', '0128\n000'])
    @pytest.mark.parametrize('end', [['Rechnungsnummer', '4711'], ['Rechnungsnummer', '4711', '123'], ['Kundennummer', 'K00123456'], ['Rechnungsnummer', '0128']])
    def test_a_number_directly_above_the_foot_belongs_to_its_booking(self, foot, end):
        """Der Fuß besteht aus zwei Nummern und dem Schlüssel: Was darüber steht, ist die letzte Zeile der Buchung, auch wenn es genauso aussieht."""
        body = '\n'.join(['02.01. 02.01. Gutschrift PN:4 100,00 H', 'Beispiel Kunde GmbH', *end])
        assert page_parts(TestPageBody.HEADER + body + '\n' + foot) == (body, ['0128', '000'] + ([] if 'Bittebeachten' in foot or 'K' not in foot else ['K00001234']))

    @pytest.mark.parametrize('end', [['Rechnungsnummer', '4711'], ['Kundennummer', 'K00123456'], ['Kundennummer', 'K00123456', 'ABO1'], ['123', '4711'], ['4711', '0815']])
    def test_a_page_without_a_foot_loses_nothing(self, end):
        body = '\n'.join(['02.01. 02.01. Gutschrift PN:4 100,00 H', 'Beispiel Kunde GmbH', *end])
        assert page_parts(TestPageBody.HEADER + body) == (body, [])

    @pytest.mark.parametrize('sentence, kept', [('Bitte beachten Sie auch die Hinweise auf der Rückseite', ''), ('Bitte beachten Sie unsere Hinweise', ''),
                                                ('Fortsetzung siehe Rückseite', '\nFortsetzung siehe Rückseite'), ('Beitrag Januar\nDanke', '\nBeitrag Januar\nDanke'), ('', '')])
    def test_the_numbers_of_the_form_are_cut_whatever_stands_below_and_nothing_else_is_lost(self, sentence, kept):
        """Ohne die Fußnote ist nicht zu sagen, was unter den Nummern steht: Nur sie fallen weg."""
        body = '02.01. 02.01. Dauerauftrag PN:4 100,00 S\nMuster AG\nBeitrag'
        text, numbers = page_parts(TestPageBody.HEADER + body + '\n0128\n000\nK00001234\n' + sentence)
        assert text.rstrip('\n') == body + kept and numbers == ['0128', '000', 'K00001234']

    def test_the_footnote_may_carry_the_key_on_its_own_line_and_read_a_little_differently(self):
        body = '02.01. 02.01. Dauerauftrag PN:4 100,00 S\nMuster AG\nBeitrag'
        assert page_body(TestPageBody.HEADER + body + '\n0128\n000\nK00001234 Bitte beachten Sie auch die Hinweise') == body

    def test_the_footnote_ends_the_page_even_if_the_numbers_stand_further_up(self):
        """Auf einer vollen Seite können sie zwischen den Zeilen der Buchung liegen: Was danach kommt, gehört noch zu ihr."""
        body = '02.01. 02.01. Dauerauftrag PN:4 100,00 S\nMuster AG\n0128\n000\nK00001234\nBeitrag\nDanke'
        assert page_body(TestPageBody.HEADER + body + '\nBitte beachten Sie die Hinweise') == body

    def test_a_short_word_above_the_footnote_is_only_a_mark_of_the_form_behind_its_key(self):
        body = '02.01. 02.01. Dauerauftrag PN:4 100,00 S\nMuster AG\nHEFT\nABO1'
        assert page_body(TestPageBody.HEADER + body + '\nBitte beachten Sie die Hinweise') == body

    def test_the_form_numbers_of_the_own_pages_are_no_purpose_wherever_they_stand(self):
        """Auf einer vollen Seite kann die Formularnummer zwischen zwei Zeilen einer Buchung stehen, oder der Seite fehlt der übrige Fuß. Sie ist an den Seiten
        desselben Auszugs erkannt, nicht an ihrer Form: Eine Rechnungsnummer aus vier Ziffern bleibt stehen."""
        full = TestPageBody.HEADER + '02.01. 02.01. Dauerauftrag PN:4 100,00 S\nMuster AG\n0128\n000\nRechnungsnummer\n4711\nK00001234\n5M Bitte beachten Sie die Hinweise'
        last = TestPageBody.HEADER + 'Danke\n03.01. 03.01. Gutschrift 5,00 H\nBeispiel Kunde GmbH\n' + TestPageBody.FOOTER.rstrip('\n')
        parts = [page_parts(full), page_parts(last)]
        assert parts[1] == ('Danke\n03.01. 03.01. Gutschrift 5,00 H\nBeispiel Kunde GmbH', ['0128', '000', 'K00001234'])
        text, numbers = '\n'.join(body for body, _ in parts), {number for _, found in parts for number in found}
        first, _ = parse_text(text, YEAR, form_numbers=numbers)
        assert first['reference'] == 'Rechnungsnummer\nDanke'                    # „4711“ steht hier direkt über dem Fuß: nicht von ihm zu trennen
        moved = text.replace('Rechnungsnummer', 'Rechnungsnummer\n4712')
        assert parse_text(moved, YEAR, form_numbers=numbers)[0]['reference'] == 'Rechnungsnummer\n4712\nDanke'

    @pytest.mark.parametrize('lines', [
        ['IBAN: DE89 3704 0044 0532 0130 00 BIC: GENODEF1XXX'], ['IBAN: DE89 3704 0044 0532 0130 00'], ['IBAN: DE89370400440532013000 BIC: GENODEF1XXX'],
        ['IBAN: DE89370400', '440532013000 BIC: GENODEF1XXX'], ['IBAN: DE893704004405320130', '00 BIC: GENODEF1XXX'], ['IB', 'AN: DE89 3704 0044', '0532 0130 00 BIC: GENODEF1XXX'],
        ['EREF: NOTPROVIDED IBAN: DE8937040044053201', '3000 BIC: GENODEF1XXX'],
    ])
    def test_the_foreign_iban_is_read_whole_and_leaves_nothing_in_the_purpose(self, parser, lines):
        text = '02.01. 02.01. Gutschrift 100,00 H\nBeispiel Kunde GmbH\nRe 12\n' + '\n'.join(lines) + '\n'
        (booking,) = parser._parse_vbr_text(text, YEAR)
        assert (booking['recipient'], booking['reference'], booking['foreign_iban']) == ('Beispiel Kunde GmbH', 'Re 12', 'DE89370400440532013000')

    @pytest.mark.parametrize('line, iban', [('IBAN: AT61 1904 3002 3457 3201', 'AT611904300234573201'), ('IBAN: BE68 5390 0754 7034 BIC: X', 'BE68539007547034'),
                                            ('IBAN: DE89 3704 0044 0532 0130', ''), ('IBAN: DE8937040044053201300' + '1', ''), ('IBAN: folgt', '')])
    def test_an_iban_counts_only_whole_and_with_fitting_check_digits(self, parser, line, iban):
        (booking,) = parser._parse_vbr_text(f'02.01. 02.01. Gutschrift 100,00 H\nBeispiel Kunde GmbH\n{line}\n', YEAR)
        assert booking['foreign_iban'] == iban
