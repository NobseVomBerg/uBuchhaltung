# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Database-Mixin: wiso_import – die Textexporte (CSV) der WISO-Übernahme.

Zwei Dateien: der **Fibu-Export** legt Buchungen an (:meth:`WisoImportMixin._import_wiso_original_rows`), der **Tabellen-Export** ergänzt vorhandene um
Empfänger und IBAN (:meth:`WisoImportMixin._import_wiso_table_rows`). Wie die Sätze gelesen und welche Buchungen darin wiedererkannt werden, steht rein in
``db/wiso_text.py``. Was sich nicht lesen oder nicht eindeutig zuordnen lässt, wird genannt, nie geraten."""
import datetime
import traceback
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP

from money import from_minor, parse_amount, to_minor
from .datev_keys import key_rate, parse_key
from .matching import (
    FORM_MIRROR_COA, FORM_MIRROR_LEGACY, LEGACY_CASH_NUMBERS, LEGACY_CASH_RANGE, MIRROR_FORMS, import_entry_form)
from .wiso_fdb_import import MAX_ADOPTED_ROWS
from .wiso_text import (
    AMBIGUOUS, Booking, Line, Row, Stored, additions, agrees, alike, assign, comparable, fillable, lacks_account, read_records, recognise, squash, squeezed,
    surplus)

#: SKR04-Konten 1000–1099 (Vorräte): Ältere Versionen haben sie als Kasse gelesen.
STOCK_RANGE = LEGACY_CASH_NUMBERS

#: Der Import nennt höchstens so viele verschiedene unbekannte Steuerschlüssel (``unknown_tax_keys``),
#: jeden höchstens so lang: Die Werte stammen aus der Datei und landen in der Ergebnisdatei und auf der Seite.
MAX_UNKNOWN_TAX_KEYS = 50
MAX_TAX_KEY_LENGTH = 20
#: Ein Wert der Datei in einer Meldung, höchstens so lang
MAX_SHOWN_VALUE = 30

#: Ein Satz, dessen Verarbeitung scheitert (der volle Fehler steht im Server-Log)
RECORD_FAILED = 'ließ sich nicht verarbeiten – Einzelheiten stehen im Server-Log'
#: Steht im Ergebnis hinter den Konten einer Zeile, die der Buchung bis auf das fehlende Konto ganz gleicht – nur, wenn eine andere es nicht tut
WHOLE_LINE = 'gleicher Text und Steuersatz'
#: Warum eine Zeile des Tabellen-Exports nichts ergänzt hat (``not_found``, Schlüssel ``grund``)
NO_BOOKING = 'keine passende Buchung'
NOT_UNIQUE = 'nicht eindeutig'


_CENT = Decimal('0.01')


def _included_tax(amount, tax_rate):
    """Der im Brutto ``amount`` (Euro, ``Decimal``) enthaltene Steueranteil, auf Cent gerundet, mit dem Vorzeichen des
    Betrags. ``tax_rate`` ist der Satz als Bruch (0.19).

    Gerechnet wird exakt auf dem Brutto, wie es in der Datei steht, und mit EINER Rundung (kaufmännisch auf den Cent):
    Brutto × Satz / (1 + Satz). Weder das Brutto noch ein Zwischenwert wird vorher gerundet – in Minor Units gerechnet
    und danach auf Cent gerundet läge die Steuer bei rund 0,4 % der Beträge einen Cent neben der Rechnung, die dieser
    Import immer hatte, und ein vorab auf Cent gerundetes Brutto (drei oder vier Nachkommastellen) ebenso."""
    rate = Decimal(str(tax_rate))
    tax = (abs(amount) * rate / (1 + rate)).quantize(_CENT, rounding=ROUND_HALF_UP)
    return -tax if amount < 0 else tax


def _iso_date(value):
    """Das Datum eines Felds „TT.MM.JJJJ“ (eine Uhrzeit dahinter zählt nicht) als ISO-Datum; ``ValueError`` mit fertigem Satz."""
    try:
        return datetime.datetime.strptime(value.partition(' ')[0], '%d.%m.%Y').strftime('%Y-%m-%d')
    except ValueError:
        raise ValueError(f"Ungültiges Datum '{value[:MAX_SHOWN_VALUE]}'") from None


def _amount(value):
    try:
        return parse_amount(value)
    except ValueError:
        raise ValueError(f"Ungültiger Betrag '{value[:MAX_SHOWN_VALUE]}'") from None


def _account_number(value, column):
    """Die Kontonummer eines Felds oder ``None``, wenn es leer ist. Alles andere ist keine: Der Satz wird genannt, nicht ohne Konto gebucht."""
    if not value:
        return None
    if value.isascii() and value.isdigit() and len(value) <= 9:
        return int(value)
    raise ValueError(f"{column} '{value[:MAX_SHOWN_VALUE]}' ist keine Kontonummer")


class WisoImportMixin:
    def import_wiso_csv(self, csv_bytes: bytes) -> dict:
        """WISO Mein Büro CSV-Export in die Bookings-Tabelle importieren.
        
        Unterstützt zwei Formate:
        
        1. Original-Export (9 Spalten):
           ID;DATUM;KONTO;GEGENKONTO;TEXT;REFERENZNUMMER;BRUTTOBETRAG;SCHLUESSEL;USTIDENTNUMMER
           
        2. Tabellen-Export (7 Spalten):
           Buchungsdatum;Empf./Auft.;Konto-Nr. / IBAN;Verwendungszweck;Kategorie;opt. Beleg Nr.;Betrag
           Die Spalte ``opt. Beleg Nr.`` kann ``Beleg Nr.`` heißen; ältere Exporte haben die
           Spalte ``Konto-Nr. / IBAN`` nicht.

        Format wird automatisch erkannt. Tabellen-Export aktualisiert bestehende Buchungen.

        Returns:
            dict: {imported: int, updated: int, skipped: int, errors: list[str], format: str}
            ``format`` ist ``original``, ``table``, ``datev`` (ein DATEV-Buchungsstapel: lässt sich
            hier nicht importieren) oder ``unknown``; die Meldung zu den beiden letzten nennt
            keinen Wert aus der Datei.
            Der Original-Export meldet zusätzlich ``negative_gross`` (Zeilen mit negativem
            Bruttobetrag und genau einer liquiden Seite: WISO schreibt den Bruttobetrag nicht
            negativ – Umkehrungen stehen als vertauschte Konten; der Zähler ist ein Wächter für
            Sätze außerhalb dieses Musters. Die Regel ist festgeschrieben: Bei genau einer
            liquiden Seite bestimmt die Geldbewegung das Vorzeichen), ``stock_range_accounts``
            (Konten 1000–1099 in der Datei: ältere Versionen haben sie als Kasse gelesen; je Konto
            ``nummer``, ``bezeichnung``, ``anzahl`` der Zeilen), ``legacy_mirrors`` (Spiegel der
            Datei, die als schon vorhandene Spiegel des Bestands wiedererkannt wurden – mit
            gleichem oder umgekehrtem Vorzeichen; sie stehen noch in der alten Lesart und bleiben
            unverändert), ``legacy_stock_rows`` (Zeilen auf Konten 1000–1099, die eine ältere
            Version mit ihrer Lesart – diese Konten als Kasse – gespeichert hat: Sie gelten als
            Duplikat und werden nicht erneut angelegt) und ``unknown_tax_keys`` (Steuerschlüssel
            der Datei, die ``TaxKeys`` nicht kennt, ausgenommen leer und ``0``: Die Zeilen sind
            ohne Steuersatz importiert. Liste von ``{'schluessel': str, 'anzahl': int}``, nach
            Schlüssel sortiert, höchstens 50 Einträge, der Schlüssel auf 20 Zeichen gekürzt, leer,
            wenn es keinen gibt; ``unknown_tax_key_rows`` zählt alle. Gezählt werden nur Zeilen, die tatsächlich importiert wurden –
            kein Duplikat).

            Dazu, was dem Nutzer zu sagen ist: ``missing_coa`` und ``missing_counter_coa`` (Nummern der Spalten KONTO und GEGENKONTO, die der Kontenrahmen
            nicht kennt und ohne die ein Satz jetzt in den Büchern steht), ``accounts_filled`` (schon importierte Sätze, deren leere Kontoseite dieser Lauf
            gefüllt hat), ``unclear_rows``/``unclear_count`` (Buchungen, denen ein Konto fehlt, ohne dass feststeht, welches: ``konten`` nennt die der Datei, die
            der ganz gleichen Zeile zuerst, ``zeilen`` die Zeilen, die keine andere Buchung haben), ``held`` (davon die, für die es keine gibt: noch nicht gebucht),
            ``form_conflicts``/``form_conflicts_count``
            (schon importierte Sätze, die die App inzwischen anders liest – ein Konto ist jetzt ein Zahlungskonto oder keines mehr; sie bleiben, wie sie
            sind), ``possible_duplicates``/``possible_duplicates_count`` (Buchungen, die einem neu angelegten Satz in Tag, Betrag und mehr gleichen: vielleicht
            dieselbe, in der App geändert; dazu Buchungen ohne Konto, die es mit Konto schon gibt), ``accounts_empty`` (neue Sätze, zu denen die Datei selbst
            kein KONTO oder GEGENKONTO nennt) und ``columns_missing`` (Spalten, die der Datei fehlen). Der Tabellen-Export meldet
            ``not_found`` (mit ``grund``) und ``recipients_kept`` (Zeilen, deren Buchung einen anderen Empfänger oder eine andere IBAN trägt; sie bleibt).
            ``errors`` nennt je nicht gelesenem Satz den Grund: feste Sätze, dazu höchstens der Wert eines Felds, gekürzt.
        """
        # Kodierung: Mit UTF-8-BOM strikt UTF-8, sonst zuerst strenges UTF-8, dann cp1252, zuletzt
        # latin-1. cp1252 dekodiert fast jede Bytefolge und darf deshalb nie zuerst stehen: Eine
        # UTF-8-Datei würde so zu Mojibake („Ã¼“ statt „ü“), ein BOM zu einem Zeichenpräfix im ersten
        # Spaltennamen. Ein einzelnes 0xE4 (cp1252-„ä“) ist kein gültiges UTF-8 und fällt auf cp1252.
        # Eine Datei mit BOM, die danach kein gültiges UTF-8 ist, ist beschädigt: abgelehnt, nicht geraten.
        encodings = (('utf-8-sig',) if csv_bytes.startswith(b'\xef\xbb\xbf')
                     else ('utf-8', 'cp1252', 'latin-1'))
        text = None
        for enc in encodings:
            try:
                text = csv_bytes.decode(enc)
                break
            except (UnicodeDecodeError, LookupError):
                continue
        if text is None:
            return {'imported': 0, 'updated': 0, 'skipped': 0,
                    'errors': ['Encoding der Datei nicht erkennbar'], 'format': 'unknown'}

        # Format-Erkennung über Header-Zeile
        # Anführungszeichen und Whitespace aus den Spaltenbezeichnungen entfernen
        first_line = text.split('\n')[0].strip()
        headers = [h.strip().strip('"').strip("'") for h in first_line.split(';')]

        # Tabellen-Format erkennen (Empf./Auft. + Verwendungszweck vorhanden)
        if any('Empf' in h or 'Auft' in h for h in headers) and any('Verwendungszweck' in h for h in headers):
            return self._import_wiso_table_format(text)
        # Original-Format erkennen (KONTO + GEGENKONTO vorhanden)
        elif 'KONTO' in headers and 'GEGENKONTO' in headers:
            return self._import_wiso_original_format(text)
        # Ein DATEV-Buchungsstapel beginnt mit dem Vorlauf (erstes Feld EXTF bzw. DTVF, dann Berater-
        # und Mandantennummer). Die Meldungen unten nennen keinen Feldwert der Datei.
        elif headers[0].strip().casefold() in ('extf', 'dtvf'):
            return {'imported': 0, 'updated': 0, 'skipped': 0,
                    'errors': ['Das ist ein DATEV-Buchungsstapel. Er lässt sich hier nicht importieren '
                               '– bitte den Fibu-Export (Bewegungsdaten) oder die WISO-Datenbank '
                               'verwenden.'],
                    'format': 'datev'}
        else:
            return {'imported': 0, 'updated': 0, 'skipped': 0,
                    'errors': ['Unbekanntes Format: In der ersten Zeile fehlen die Spalten des '
                               'WISO-Exports (KONTO und GEGENKONTO bzw. Empf./Auft. und '
                               f'Verwendungszweck). Spalten in der ersten Zeile: {len(headers)}.'],
                    'format': 'unknown'}

    def _import_wiso_original_format(self, text: str) -> dict:
        """Import des Original WISO-Exports (9 Spalten).
        
        CSV-Spalten:
            ID;DATUM;KONTO;GEGENKONTO;TEXT;REFERENZNUMMER;BRUTTOBETRAG;SCHLUESSEL;USTIDENTNUMMER

        Mapping:
            KONTO      → ChartOfAccounts.AccountNumber → COA_ID
            GEGENKONTO → ChartOfAccounts.AccountNumber → CounterCOA_ID
            SCHLUESSEL → BU-Schlüssel → TaxRate: zuerst die Tabelle der Regeln (``db.datev_keys.key_rate``: 401/101/121
                         Regelsatz, 402/102/122 ermäßigt, 7/6/5/4 die anderen Sätze – im zweiten Halbjahr 2020 mit
                         16 % und 5 %), sonst ``TaxKeys``; ein Schlüssel, den beide nicht kennen, bekommt keinen
                         Steuersatz und wird gezählt (``unknown_tax_keys``, siehe :meth:`import_wiso_csv`). Ein Schlüssel von
                         1 bis 9999 steht außerdem am Satz (``Bookings.DatevKey``) und geht unverändert in den
                         DATEV-Stapel; leer, 0 und alles andere bleiben ohne (der Export leitet ihn ab)

        Ein Satz, der sich nicht lesen lässt (Zahl der Felder, Datum, Betrag, Kontonummer), steht in ``errors`` und wird nicht gebucht. Was schon in den
        Büchern steht, entscheidet :func:`db.wiso_text.recognise`: Es wird nicht noch einmal angelegt. Geändert wird an einer vorhandenen Buchung nur eine
        leere Kontoseite, zu der der Kontenrahmen das Konto inzwischen kennt – nur, wenn es feststeht (sonst ``unclear_rows``) und der Satz mit ihm dieselbe
        Form hat (sonst ``form_conflicts``).

        Returns:
            dict: {imported: int, updated: int, skipped: int, errors: list[str]}
        """
        with self.transaction() as tx:
            return self._import_wiso_original_rows(tx, text)

    def _import_wiso_original_rows(self, tx, text: str) -> dict:
        """:meth:`_import_wiso_original_format` in seiner Transaktion."""
        columns, records = read_records(text, multiline=('TEXT',))
        cursor = tx.conn.cursor()
        # Ab hier zählt EIN Stand für Kontenrahmen, Suche und Anlegen: Zweimal zugleich importiert, wartet der zweite Lauf und findet die Sätze des ersten
        cursor.execute('BEGIN IMMEDIATE')
        # BU-Schlüssel → Steuersatz aus DB-Tabelle laden
        bu_rates = {row[0]: row[1] for row in cursor.execute('SELECT Code, TaxRate FROM TaxKeys')}
        coa_map = {row[0]: row[1] for row in cursor.execute('SELECT AccountNumber, ID FROM ChartOfAccounts')}
        # Bankkonten-SKR-Nummern für Vorzeichen-Logik
        liquid_account_nrs = {row[0] for row in cursor.execute('SELECT SKRAccount FROM Accounts WHERE SKRAccount IS NOT NULL')}
        stock_names = {row[0]: row[1] for row in cursor.execute(
            'SELECT AccountNumber, Name FROM ChartOfAccounts WHERE AccountNumber BETWEEN ? AND ?', (LEGACY_CASH_RANGE[0], LEGACY_CASH_RANGE[1]))}

        # Dieselbe Menge wie der Datenbank-Import und get_payment_coa_ids (keine zweite
        # Kopie): das Verrechnungskonto 1460. Die Kasse der App (SKR04 1600) und die
        # Bankkonten zählen über ihr eigenes Konto in liquid_account_nrs. Der SKR03-Kassenbereich
        # 1000–1099 zählt nicht (SKR04: Vorräte); Zeilen darauf meldet der Import.
        from importers.wiso_fdb import DEFAULT_LIQUID_ACCOUNTS
        liquid = liquid_account_nrs | set(DEFAULT_LIQUID_ACCOUNTS)

        errors = []
        negative_gross = 0
        stock_counts = Counter()                                # Konto 1000–1099 → Zeilen der Datei

        def parsed(number, row):
            """Der Satz der Datei als ``(Line, Angaben fürs Anlegen und für die Seite)``; ``ValueError`` mit fertigem Satz, wenn er nicht zu lesen ist."""
            nonlocal negative_gross
            booking_date = _iso_date(row.get('DATUM', ''))
            amount = _amount(row.get('BRUTTOBETRAG', ''))
            konto_nr = _account_number(row.get('KONTO', ''), 'KONTO')
            gegenkonto_nr = _account_number(row.get('GEGENKONTO', ''), 'GEGENKONTO')
            coa_id, counter_coa_id = coa_map.get(konto_nr), coa_map.get(gegenkonto_nr)

            # Vorzeichen: GEGENKONTO = liquides Konto → Abgang (negativ)
            #             KONTO      = liquides Konto → Zugang (positiv)
            # Dazu die Form des Satzes, wie das Vorzeichen gesetzt wurde. Zwei liquide Seiten:
            # Spiegel, der Rohbetrag bleibt (positiv = Konto im Soll). Keine: Umbuchung.
            konto_liquid, gegen_liquid = konto_nr in liquid, gegenkonto_nr in liquid
            raw_amount = amount
            if gegen_liquid != konto_liquid:
                if amount < 0:
                    # WISO schreibt den Brutto nicht negativ (Umkehrungen stehen als vertauschte
                    # Konten): Wächter für Sätze außerhalb des Musters. Die Geldseite bestimmt das Vorzeichen.
                    negative_gross += 1
                amount = -abs(amount) if gegen_liquid else abs(amount)
            # Berührt die Zeile ein Konto 1000–1099, hat eine ältere Version sie mit einem anderen
            # Betrag gespeichert (diese Konten galten als Kasse): der Betrag der Regel von 2.0.x
            legacy_amount = None
            if konto_nr in STOCK_RANGE or gegenkonto_nr in STOCK_RANGE:
                legacy_konto = konto_liquid or konto_nr in STOCK_RANGE
                legacy_gegen = gegen_liquid or gegenkonto_nr in STOCK_RANGE
                legacy_amount = ((-abs(raw_amount) if legacy_gegen else abs(raw_amount))
                                 if legacy_konto != legacy_gegen else raw_amount)
            for nr in {konto_nr, gegenkonto_nr}:
                if nr in STOCK_RANGE:
                    stock_counts[nr] += 1

            schluessel = row.get('SCHLUESSEL', '')
            # Der Schlüssel steht am Satz, wenn er eine ganze Zahl von 1 bis 9999 ist; den Satz nennt zuerst die
            # Tabelle der Regeln (mit den befristeten Sätzen im zweiten Halbjahr 2020), sonst TaxKeys
            datev_key = parse_key(schluessel)
            tax_rate = key_rate(datev_key, booking_date)
            known_key = tax_rate is not None
            if not known_key:
                tax_rate = bu_rates.get(schluessel)
                known_key = schluessel in bu_rates
            # Ein Schlüssel, den die Regeln und TaxKeys nicht kennen (leer und 0 sind keiner), wird nicht geraten:
            # Die Zeile kommt ohne Steuersatz und wird gezählt, sobald sie importiert ist (unten).
            # In TaxKeys steht auch ein Schlüssel ohne Satz (z. B. 400) – der ist bekannt.
            unknown_key = (schluessel[:MAX_TAX_KEY_LENGTH]
                           if schluessel not in ('', '0') and not known_key else None)
            # 4405→4400 Umbuchung: implizit 19% USt, aber nur ohne BU-Schlüssel (leer oder 0) – eine Zeile mit einem
            # Schlüssel, auch einem ohne Satz (490), behält, was der Schlüssel sagt
            if schluessel in ('', '0') and tax_rate is None and konto_nr == 4405 and gegenkonto_nr == 4400:
                tax_rate = 0.19
                unknown_key = None      # die Zeile bekommt ihren Satz – nichts zu melden
            # Steuerbetrag berechnen (Brutto → MwSt-Anteil)
            tax_amount = None
            if tax_rate is not None and tax_rate > 0 and amount != 0:
                tax_amount = _included_tax(amount, tax_rate)
            line = Line(row.get('REFERENZNUMMER', ''), booking_date, coa_id, counter_coa_id, to_minor(amount),
                        import_entry_form(coa_id, konto_liquid, counter_coa_id, gegen_liquid), row.get('TEXT', '').replace('\n', ' '), tax_rate,
                        None if legacy_amount is None else to_minor(legacy_amount))
            return line, {'zeile': number, 'konto': row.get('KONTO', ''), 'betrag': float(amount), 'tax_amount': tax_amount,
                          'unknown_key': unknown_key, 'datev_key': datev_key, 'numbers': (konto_nr, gegenkonto_nr)}

        lines, details = [], []
        for number, row, reason in records:
            try:
                if reason:
                    raise ValueError(reason)
                line, detail = parsed(number, row)
            except ValueError as refusal:                       # der Grund in einem festen Satz
                errors.append(f'Zeile {number}: {refusal}')
            except Exception:
                traceback.print_exc()
                errors.append(f'Zeile {number}: {RECORD_FAILED}')
            else:
                lines.append(line)
                details.append(detail)

        dates = [line.date for line in lines]
        stored = [Stored(row_id, doc, date, coa, counter, minor, form, stored_text, rate, kind == 'entry', bool(mirror), parent)
                  for row_id, doc, date, coa, counter, minor, form, stored_text, rate, kind, mirror, parent in cursor.execute(
                      "SELECT ID, COALESCE(DocumentNumber, ''), DateBooking, COA_ID, CounterCOA_ID, Amount, EntryForm, Text, TaxRate, BookingType, "
                      'COALESCE(AutoMirror, 0), ParentBooking_ID FROM Bookings WHERE DateBooking BETWEEN ? AND ? ORDER BY ID',
                      (min(dates, default=''), max(dates, default=''))) if type(minor) is int]
        own_coa_ids = {coa_map[nr] for nr in liquid if nr in coa_map}
        coa_numbers = {coa_id: number for number, coa_id in coa_map.items()}
        found, left = recognise(lines, stored, own_coa_ids)

        imported = skipped = legacy_mirrors = legacy_stock_rows = accounts_filled = accounts_empty = held = 0
        missing = set(), set()                                  # Nummern der Datei, die der Kontenrahmen nicht kennt und die der Buchung fehlen (KONTO, GEGENKONTO)
        skipped_rows, conflicts, unclear = [], [], {}           # unclear: Buchung → (Buchung, Konten laut Datei → ganz gleich?, Zeilen ohne andere Buchung)
        possible = {row.id: row for row in surplus(lines, left)}
        unknown_keys = Counter()                                # Steuerschlüssel ohne Eintrag in TaxKeys → importierte Zeilen
        fill_sql = 'UPDATE Bookings SET COA_ID = COALESCE(COA_ID, ?), CounterCOA_ID = COALESCE(CounterCOA_ID, ?) WHERE ID = ?'

        def unsettled(row, number, rivals=()):
            _row, accounts, numbers = unclear.setdefault(row.id, (row, {}, []))
            for place in rivals:
                names = ' an '.join(str(account or '?') for account in details[place]['numbers'])
                accounts[names] = accounts.get(names, False) or agrees(lines[place], row)
            numbers.append(number)

        def named(accounts):
            """Die Konten für die Seite, die der ganz gleichen Zeile zuerst und, wenn es andere gibt, mit dem Vermerk dazu."""
            mixed = len(set(accounts.values())) > 1
            return [f'{names} ({WHOLE_LINE})' if whole and mixed else names for names, whole in sorted(accounts.items(), key=lambda item: not item[1])]

        for index, (line, detail, match) in enumerate(zip(lines, details, found)):
            if match is None or match.how != 'held':
                booked = (match.row.coa, match.row.counter) if match else (None, None)
                for number, known, own, numbers in zip(detail['numbers'], (line.coa, line.counter), booked, missing):
                    if number is not None and known is None and own is None:
                        numbers.add(number)
            if match is None:
                # Mehrzeilige Belege bleiben über DocumentNumber + Datum
                # zusammen – eine eigene Gruppen-Zeile braucht es nicht.
                cursor.execute('''
                    INSERT INTO Bookings
                        (DateBooking, COA_ID, CounterCOA_ID,
                         Amount, TaxRate, TaxAmount, Text, DocumentNumber, BookingType, EntryForm, DatevKey)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ''', (line.date, line.coa, line.counter, line.minor, line.rate, self._minor_opt(detail['tax_amount']), line.text, line.doc,
                      'entry', line.form, detail['datev_key']))
                imported += 1
                accounts_empty += None in detail['numbers']
                if detail['unknown_key'] is not None:
                    unknown_keys[detail['unknown_key']] += 1
                possible.update((row.id, row) for row in alike(line, left))
                continue
            row, how, rivals = match
            if how == 'held':                                   # vielleicht diese Buchung, vielleicht ein eigener Satz: genannt, nicht gebucht
                held += 1
                unsettled(row, detail['zeile'])
                continue
            # Die Zeile ist schon da: zählen und für die Seite festhalten – mit ``konto_app``, wenn die Buchung in der App ein anderes Bankkonto trägt
            skipped += 1
            shown = {'zeile': detail['zeile'], 'datum': line.date, 'ref': line.doc, 'konto': detail['konto'], 'betrag': detail['betrag'],
                     'text': line.text[:60]}
            if how == 'moved':
                shown['konto_app'] = coa_numbers[row.coa if row.coa != line.coa else row.counter]
            skipped_rows.append(shown)
            if not row.entry:
                continue
            if how != 'stock' and row.form == FORM_MIRROR_LEGACY and line.form == FORM_MIRROR_COA:
                legacy_mirrors += 1
            elif how in ('stock', 'moved'):
                legacy_stock_rows += row.minor != line.minor
            elif row.form and row.form != line.form and not {row.form, line.form} <= set(MIRROR_FORMS):
                conflicts.append({'id': row.id, 'date': line.date, 'amount': float(from_minor(row.minor)), 'text': row.text or '', 'stored': row.form,
                                  'fresh': line.form})
            elif how == 'unclear' or (lacks_account(line, row) and not fillable(line, row)):
                unsettled(row, detail['zeile'], rivals or (index,))
            elif lacks_account(line, row):
                params = (line.coa, line.counter, row.id)
                cursor.execute(fill_sql, params)
                tx.log.append((fill_sql, params, 'WISO-Textimport: fehlendes Konto nachgetragen'))
                accounts_filled += 1

        return {
            'imported':          imported,
            'updated':           0,
            'skipped':           skipped,
            'skipped_rows':      skipped_rows,
            'missing_coa':       sorted(missing[0]),
            'missing_counter_coa': sorted(missing[1]),
            'accounts_filled':   accounts_filled,
            'accounts_empty':    accounts_empty,
            'columns_missing':   [name for name in ('TEXT', 'REFERENZNUMMER', 'SCHLUESSEL') if name not in columns],
            'held':              held,
            'unclear_count':     len(unclear),
            'unclear_rows': [
                {'id': row.id, 'date': row.date, 'amount': float(from_minor(row.minor)), 'text': row.text or '', 'konten': named(accounts), 'zeilen': numbers}
                for _row_id, (row, accounts, numbers) in sorted(unclear.items())[:MAX_ADOPTED_ROWS]],
            'form_conflicts_count': len(conflicts),
            'form_conflicts':    conflicts[:MAX_ADOPTED_ROWS],
            'possible_duplicates_count': len(possible),
            'possible_duplicates': [
                {'id': row.id, 'date': row.date, 'amount': float(from_minor(row.minor)), 'text': row.text or ''}
                for _row_id, row in sorted(possible.items())[:MAX_ADOPTED_ROWS]],
            'negative_gross':    negative_gross,
            'stock_range_accounts': [
                {'nummer': nr, 'bezeichnung': stock_names.get(nr, ''), 'anzahl': count}
                for nr, count in sorted(stock_counts.items())],
            'legacy_mirrors':    legacy_mirrors,
            'legacy_stock_rows': legacy_stock_rows,
            'unknown_tax_keys': [
                {'schluessel': key, 'anzahl': count}
                for key, count in sorted(unknown_keys.items())[:MAX_UNKNOWN_TAX_KEYS]],
            'unknown_tax_key_rows': sum(unknown_keys.values()),
            'errors':            errors,
            'format':            'original'
        }

    def _import_wiso_table_format(self, text: str) -> dict:
        """Import des WISO Tabellen-Exports (7 Spalten).

        CSV-Spalten:
            Buchungsdatum;Empf./Auft.;Konto-Nr. / IBAN;Verwendungszweck;Kategorie;opt. Beleg Nr./Beleg Nr.;Betrag
            (ältere Exporte haben die Spalte ``Konto-Nr. / IBAN`` nicht)

        Eine Zeile ist ein Kontoumsatz. Der Import legt nichts an, er ergänzt vorhandene Buchungen – **nur leere Felder**, nie anstelle eines Werts, der
        schon da steht: Empfänger (``Empf./Auft.``), IBAN, Verwendungszweck und an einer einzelnen Buchung das Konto zur Kategorie (nur, wenn genau ein
        Konto des Kontenrahmens so heißt). Welche Buchungen es sind, entscheidet :func:`db.wiso_text.assign`; ist es nicht eindeutig, bleibt alles, wie es
        ist, und die Zeile steht in ``not_found``. Zeilenumbrüche in den Texten werden zu Leerzeichen.

        Returns:
            dict: {imported: int, updated: int, skipped: int, errors: list[str]}
        """
        with self.transaction() as tx:
            return self._import_wiso_table_rows(tx, text)

    def _import_wiso_table_rows(self, tx, text: str) -> dict:
        """:meth:`_import_wiso_table_format` in seiner Transaktion."""
        records = read_records(text, multiline=('Empf./Auft.', 'Verwendungszweck'), footer=True)[1]
        cursor = tx.conn.cursor()
        cursor.execute('BEGIN IMMEDIATE')                       # Kontenrahmen, Suche und Ändern sehen denselben Stand
        names = defaultdict(list)                               # Bezeichnung eines Kontos → seine IDs
        for name, coa_id in cursor.execute('SELECT Name, ID FROM ChartOfAccounts'):
            if squash(name):                                    # ein Konto ohne Bezeichnung gehört zu keiner Kategorie, auch nicht zu einer leeren
                names[squash(name).casefold()].append(coa_id)

        errors = []
        by_date = defaultdict(list)                             # Tag → [(Nummer, Betrag, Row)]
        for number, row, reason in records:
            try:
                if reason:
                    raise ValueError(reason)
                if not any(row.values()):               # ein leerer Satz zählt in keinem Zähler mit
                    continue
                booking_date = _iso_date(row.get('Buchungsdatum', ''))
                amount = _amount(row.get('Betrag', ''))
                accounts = names.get(squash(row.get('Kategorie', '')).casefold(), [])
                by_date[booking_date].append((number, amount, Row(
                    row.get('opt. Beleg Nr.', row.get('Beleg Nr.', '')), to_minor(amount), squash(row.get('Verwendungszweck', '')),
                    squash(row.get('Empf./Auft.', '')), squash(row.get('Konto-Nr. / IBAN', '')), accounts[0] if len(accounts) == 1 else None)))
            except ValueError as refusal:                       # der Grund in einem festen Satz
                errors.append(f'Zeile {number}: {refusal}')
            except Exception:
                traceback.print_exc()
                errors.append(f'Zeile {number}: {RECORD_FAILED}')

        updated = skipped = recipients_kept = 0
        not_found = []
        for booking_date, rows in by_date.items():
            bookings = [Booking(row_id, date == booking_date, doc, minor, stored_text, recipient, iban, coa, kind == 'entry', form, parent, counter)
                        for row_id, date, doc, minor, stored_text, recipient, iban, coa, kind, form, parent, counter in cursor.execute(
                            'SELECT ID, DateBooking, DocumentNumber, Amount, Text, RecipientClient, ForeignBankAccount, COA_ID, BookingType, EntryForm, '
                            'ParentBooking_ID, CounterCOA_ID FROM Bookings WHERE DateBooking = ? OR ParentBooking_ID IN (SELECT ID FROM Bookings WHERE DateBooking = ?) '
                            'ORDER BY ID', (booking_date, booking_date)) if type(minor) is int]
            for (number, amount, row), target in zip(rows, assign([row for _number, _amount_, row in rows], bookings)):
                if target is None or target is AMBIGUOUS:
                    not_found.append({'zeile': number, 'datum': booking_date, 'beleg': row.doc, 'betrag': float(amount), 'text': row.text[:60],
                                      'grund': NO_BOOKING if target is None else NOT_UNIQUE})
                    continue
                changes = additions(row, target)
                for booking, values in changes:
                    self._add_to_booking(tx, booking.id, values)
                updated += bool(changes)
                skipped += not changes
                recipients_kept += any(known and value and comparable(known) != comparable(value) for booking in target.bookings
                                       for known, value in ((booking.recipient, row.recipient), (squeezed(booking.iban), squeezed(row.iban))))

        return {
            'imported':  0,
            'updated':   updated,
            'skipped':   skipped,
            'recipients_kept': recipients_kept,
            'not_found': sorted(not_found, key=lambda row: row['zeile']),
            'errors':    errors,
            'format':    'table'
        }

    def _add_to_booking(self, tx, booking_id, values):
        """Leere Felder einer Buchung füllen (``values`` aus :func:`db.wiso_text.additions`), in der Transaktion ``tx``."""
        columns = {'recipient': 'RecipientClient', 'iban': 'ForeignBankAccount', 'text': 'Text', 'coa': 'COA_ID'}
        fields = {columns[name]: value for name, value in values.items()}
        if 'coa' in values:
            # Ein mitgebrachter BU-Schlüssel passt nicht mehr zum neuen Konto: Er fällt – dieselbe Regel
            # (``_datev_key_stale``) wie in ``update_booking_fields``
            if self._datev_key_stale(tx.conn, booking_id, {'coa_id': values['coa']}):
                fields['DatevKey'] = None
            # Bekommt ein Buchungssatz sein Konto erst hier, ändert sich seine
            # Kontierung: Die Form wird mit den Konten neu abgeleitet
            reformed = self._form_after_accounts_change(tx.conn, booking_id, {'coa_id': values['coa']})
            if reformed is not None:
                fields.update({name: value for name, value in zip(('EntryForm', 'Amount', 'TaxAmount'), reformed) if name == 'EntryForm' or value is not None})
        sql, params = f'UPDATE Bookings SET {", ".join(f"{name} = ?" for name in fields)} WHERE ID = ?', (*fields.values(), booking_id)
        tx.conn.execute(sql, params)
        tx.log.append((sql, params, 'WISO-Textimport: Buchung aus dem Tabellen-Export ergänzt'))
