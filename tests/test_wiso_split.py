# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Tests für WISO-Split-Buchungen: Empfänger aus dem Tabellen-Export wird auf
ALLE Teilbuchungen einer Split-Gruppe übertragen.

Zwei Split-Varianten:
- Beleg-Split (Original-Import erzeugt mehrere Entry-Zeilen mit gleicher
  Belegnummer; kein Bank-Parent).
- Bank-Parent-Split (Bank-Buchung + verknüpfte Entry-Kinder via ParentBooking_ID).

Inhalte sind zufällig/anonymisiert; Assertions vergleichen gegen die erzeugten Werte.
"""
import random
import uuid


def _rand_name():
    return f"Firma {uuid.uuid4().hex[:6].upper()}"


def _rand_doc():
    return f"25F{random.randint(100, 999)}"


def _distinct_amounts(n):
    """n verschiedene Beträge (vermeidet die Duplikat-Erkennung im Import)."""
    return [c / 100 for c in random.sample(range(500, 5000), n)]


def _orig_split_csv(doc, lines, date='03.07.2025 06:40'):
    """Bewegungsdaten-Export (9 Spalten). lines: [(konto, amount, schluessel), ...]."""
    header = "ID;DATUM;KONTO;GEGENKONTO;TEXT;REFERENZNUMMER;BRUTTOBETRAG;SCHLUESSEL;USTIDENTNUMMER"
    rows = [header]
    for idx, (konto, amount, schl) in enumerate(lines, start=1):
        rows.append(f'{idx};{date};{konto};1460;"Erfahrungsaustausch";"{doc}";{amount:.2f};{schl};')
    return ("\n".join(rows) + "\n").encode('utf-8')


def _table_split_csv(doc, recipient, total, date='03.07.2025'):
    """Tabellen-Export mit einer Splittbuchung-Zeile (Gesamtbetrag, deutsches Dezimal)."""
    header = "Buchungsdatum;Empf./Auft.;Konto-Nr. / IBAN;Verwendungszweck;Kategorie;Beleg Nr.;Betrag"
    betrag = f"{-total:.2f}".replace('.', ',')
    row = f"{date};{recipient};;Erfahrungsaustausch;Splittbuchung;{doc};{betrag}"
    return (header + "\n" + row + "\n").encode('utf-8')


def test_sammelzahlung_ausgaben_mit_eigenen_belegnummern(db_with_coa):
    """Sammelüberweisung mehrerer Lieferantenrechnungen (Aufwand an Bank) mit
    je eigener Beleg-Nr. wird über die Nummern im Verwendungszweck erkannt.

    Regression: Die Sammelzahlungs-Stufe summierte nur Buchungen mit Bank-COA
    (Zahlungseingangs-Muster) – bei Ausgaben liegt das Bankkonto aber auf der
    Gegenseite, sodass nie ein Treffer entstand.
    """
    db = db_with_coa
    acct = next(a for a in db.fetch_accounts() if not a[6])
    bank_coa = db.get_coa_id_by_account_number(acct[7])
    aufwand = db.get_coa_id_by_account_number(6815)
    for nr, amt in (('20260001', -100.00), ('20260002', -200.00),
                    ('20260003', -300.00)):
        db.insert_booking('2026-06-01', amt, coa_id=aufwand,
                          counter_coa_id=bank_coa, document_number=nr,
                          booking_type='entry')
    bk = db.insert_booking('2026-06-01', -600.00, account_id=acct[0],
                           text='Sammelueberweisung RG 20260001 20260002 20260003',
                           booking_type='bank')

    db.link_bank_to_entries()

    assert len(db.get_child_bookings_for_bank(bk)) == 3
    euer = {nr: t for nr, _, t in db.get_euer_data('2026-01-01', '2026-12-31')}
    assert euer.get(6815) == -600.0


def test_sammelzahlung_ohne_passende_summe_bleibt_offen(db_with_coa):
    """Stimmt die Summe nicht, wird nichts verknüpft."""
    db = db_with_coa
    acct = next(a for a in db.fetch_accounts() if not a[6])
    bank_coa = db.get_coa_id_by_account_number(acct[7])
    aufwand = db.get_coa_id_by_account_number(6815)
    for nr, amt in (('30260001', -100.00), ('30260002', -200.00)):
        db.insert_booking('2026-07-01', amt, coa_id=aufwand,
                          counter_coa_id=bank_coa, document_number=nr,
                          booking_type='entry')
    bk = db.insert_booking('2026-07-01', -999.00, account_id=acct[0],
                           text='Zahlung 30260001 30260002', booking_type='bank')

    db.link_bank_to_entries()
    assert db.get_child_bookings_for_bank(bk) == []


def _bookings_by_doc(db, doc):
    conn = db._get_connection()
    cur = conn.cursor()
    cur.execute(
        'SELECT ID, RecipientClient, TaxRate, DatevKey, Text '
        'FROM Bookings WHERE DocumentNumber=? ORDER BY ID', (doc,))
    rows = cur.fetchall()
    conn.close()
    return rows


def test_recipient_propagated_to_docnr_split(db_with_coa):
    db = db_with_coa
    doc = _rand_doc()
    recipient = _rand_name()
    amts = _distinct_amounts(4)
    total = round(sum(amts), 2)
    schluessel = ['490', '490', '490', '']  # 3× ohne Vorsteuerabzug, 1× ohne Schlüssel
    lines = [(6815, amts[i], schluessel[i]) for i in range(4)]

    res1 = db.import_wiso_csv(_orig_split_csv(doc, lines))
    assert res1['format'] == 'original'
    assert res1['imported'] == 4, res1

    rows = _bookings_by_doc(db, doc)
    assert len(rows) == 4
    # Beleg-Split: alle Zeilen tragen dieselbe Beleg-Nr. (die Klammer)
    # 490 (ohne Vorsteuerabzug) hat seit 2.3.0 keinen Satz in TaxKeys (vorher 0.0) und steht als Schlüssel am Satz;
    # ohne Schlüssel: kein Schlüssel und kein Satz
    assert [r[2] for r in rows] == [None] * 4
    assert sorted(r[3] or 0 for r in rows) == [0, 490, 490, 490]
    # Vor dem Tabellen-Import: noch kein Empfänger
    assert all((r[1] or '') == '' for r in rows)

    res2 = db.import_wiso_csv(_table_split_csv(doc, recipient, total))
    assert res2['format'] == 'table'
    assert res2['updated'] >= 1, res2

    rows2 = _bookings_by_doc(db, doc)
    assert len(rows2) == 4
    # Empfänger auf ALLEN Teilbuchungen
    assert all(r[1] == recipient for r in rows2), rows2
    # Zeilen-Text bleibt erhalten (nicht überschrieben)
    assert all(r[4] == 'Erfahrungsaustausch' for r in rows2)


def test_split_with_identical_amount_positions_not_skipped(db_with_coa):
    """Zwei Split-Positionen mit gleichem Konto UND gleichem Betrag (z.B. zwei
    gleichteure Mobilfunkverträge auf 6805) dürfen nicht als Duplikat
    übersprungen werden.

    Regression: Die Duplikat-Prüfung verglich nur Beleg+Datum+Konto+Betrag und
    sah nach dem Insert der ersten Position die zweite Zeile desselben Splits
    als Duplikat an.
    """
    db = db_with_coa
    doc = _rand_doc()
    amt = random.randint(500, 3000) / 100
    lines = [(6815, amt, '401'), (6815, amt, '401'), (4400, round(amt + 1.11, 2), '401')]

    res = db.import_wiso_csv(_orig_split_csv(doc, lines))
    assert res['imported'] == 3, res
    assert res['skipped'] == 0, res

    rows = _bookings_by_doc(db, doc)
    assert len(rows) == 3
    # Alle drei Zeilen unter derselben Beleg-Nr.

    # Re-Import derselben Datei: jetzt sind alle drei echte Duplikate
    res2 = db.import_wiso_csv(_orig_split_csv(doc, lines))
    assert res2['imported'] == 0, res2
    assert res2['skipped'] == 3, res2
    assert len(_bookings_by_doc(db, doc)) == 3


def test_reimport_adds_missing_split_row_to_existing_group(db_with_coa):
    """Nachimport ergänzt eine früher fälschlich übersprungene Split-Zeile.

    Szenario: Ein früherer (fehlerhafter) Import hat von zwei betragsgleichen
    Positionen nur eine übernommen. Der erneute Import der vollständigen Datei
    darf nur die fehlende Zeile einfügen; sie gehört über dieselbe Beleg-Nr.
    automatisch zum bestehenden Split.
    """
    db = db_with_coa
    doc = _rand_doc()
    amt = random.randint(500, 3000) / 100
    other = round(amt + 2.22, 2)
    full = [(6815, amt, '401'), (6815, amt, '401'), (4400, other, '401')]
    partial = [full[0], full[2]]  # eine der beiden identischen Zeilen fehlt

    res1 = db.import_wiso_csv(_orig_split_csv(doc, partial))
    assert res1['imported'] == 2, res1

    res2 = db.import_wiso_csv(_orig_split_csv(doc, full))
    assert res2['imported'] == 1, res2
    assert res2['skipped'] == 2, res2

    rows = _bookings_by_doc(db, doc)
    assert len(rows) == 3

    # Summe des Belegs entspricht allen drei Zeilen
    conn = db._get_connection()
    cur = conn.cursor()
    cur.execute('SELECT COALESCE(SUM(ABS(Amount)), 0) FROM Bookings '
                'WHERE DocumentNumber=?', (doc,))
    total_minor = cur.fetchone()[0]
    conn.close()
    from money import to_minor
    expected = to_minor(round(2 * amt + other, 2))
    assert total_minor == expected, (total_minor, expected)


def test_recipient_propagated_to_bank_parent_split(db_with_coa):
    db = db_with_coa
    doc = _rand_doc()
    recipient = _rand_name()
    coa = {r[2]: r[0] for r in db.fetch_chart_of_accounts()}

    parent = db.insert_booking(date_booking='2025-07-03', amount=-100.0, booking_type='bank')
    c1 = db.insert_booking(date_booking='2025-07-03', amount=-60.0, coa_id=coa.get(6815),
                           text='Pos1', document_number=doc, booking_type='entry',
                           parent_booking_id=parent)
    c2 = db.insert_booking(date_booking='2025-07-03', amount=-40.0, coa_id=coa.get(4400),
                           text='Pos2', document_number=doc, booking_type='entry',
                           parent_booking_id=parent)

    res = db.import_wiso_csv(_table_split_csv(doc, recipient, 100.0))
    assert res['format'] == 'table'
    assert res['updated'] >= 1, res

    conn = db._get_connection()
    cur = conn.cursor()
    cur.execute('SELECT ID, RecipientClient FROM Bookings WHERE ID IN (?,?,?)', (parent, c1, c2))
    rows = cur.fetchall()
    conn.close()
    assert len(rows) == 3
    assert all(r[1] == recipient for r in rows), rows


def test_split_without_document_number(db_with_coa):
    """Split-Buchungen ohne Belegnummer aus Tabellen-Export werden zugeordnet.

    Problem: WISO-Tabellen-Export hat oft keine Belegnummer (z.B. bei 1%-Methode/
    Privatnutzung), aber die Bewegungsdaten-Zeilen (Split-Teile) haben unterschiedliche
    Beträge. Der Tabellen-Export kombiniert sie zur Summe. Der Import muss
    Beleg-Splits erkennen, auch ohne Belegnummer.
    """
    db = db_with_coa
    recipient = _rand_name()
    coa = {r[2]: r[0] for r in db.fetch_chart_of_accounts()}

    # Zwei Split-Buchungen ohne Belegnummer (wie bei 1%-Methode/Privatnutzung)
    # Alle Werte frei erfunden: Teilbeträge 150,00 + 50,00 = 200,00
    c1 = db.insert_booking(date_booking='2025-12-31', amount=-150.00, coa_id=coa.get(4645),
                           text='E-Firmenwagen Privatnutzung')
    c2 = db.insert_booking(date_booking='2025-12-31', amount=-50.00, coa_id=coa.get(4639),
                           text='E-Firmenwagen Privatnutzung')

    # Tabellen-Export ohne Belegnummer, mit Summe 200,00
    header = "Buchungsdatum;Empf./Auft.;Konto-Nr. / IBAN;Verwendungszweck;Kategorie;Beleg Nr.;Betrag"
    row = f"31.12.2025;{recipient};;E-Firmenwagen Privatnutzung;Splittbuchung;;-200,00"
    text = (header + "\n" + row + "\n").encode('utf-8')

    res = db.import_wiso_csv(text)
    assert res['format'] == 'table'
    assert res['updated'] >= 1, res

    conn = db._get_connection()
    cur = conn.cursor()
    cur.execute('SELECT ID, RecipientClient FROM Bookings WHERE ID IN (?,?)', (c1, c2))
    rows = cur.fetchall()
    conn.close()
    assert len(rows) == 2
    # Empfänger auf BEIDEN Teilbuchungen
    assert all(r[1] == recipient for r in rows), rows


def test_multiple_splits_same_day_separated_by_text(db_with_coa):
    """Mehrere unabhängige Split-Gruppen am selben Datum ohne Belegnummer.

    Kritischer Fall: Bei der 1%-Methode (Privatnutzung) entstehen mehrere
    Split-Gruppen pro Tag ohne Belegnummern (z.B. E-Fahrzeug vs. PKW).
    Die Zuordnung muss über den Verwendungszweck-Text erfolgen.
    Zeilenumbrüche müssen normalisiert werden.

    Beispiel (alle Werte frei erfunden):
    - E-Firmenwagen (0,25%-Methode): 150,00 + 50,00 = 200,00
    - Firmen-PKW (1%-Methode): 300,00 + 100,00 = 400,00

    Der Tabellen-Export hat zwei Zeilen, eine für jede Split-Gruppe.
    Jede Zeile muss der richtigen Gruppe zugeordnet werden, nicht beide
    zu einer kombiniert.
    """
    db = db_with_coa
    recipient = _rand_name()
    coa = {r[2]: r[0] for r in db.fetch_chart_of_accounts()}

    # Split-Gruppe 1: E-Firmenwagen (zwei Zeilen)
    e1 = db.insert_booking(date_booking='2025-12-31', amount=-150.00, coa_id=coa.get(4645),
                           text='E-Firmenwagen Privatnutzung')
    e2 = db.insert_booking(date_booking='2025-12-31', amount=-50.00, coa_id=coa.get(4639),
                           text='E-Firmenwagen Privatnutzung')

    # Split-Gruppe 2: Firmen-PKW (zwei Zeilen) – anderer Text!
    im1 = db.insert_booking(date_booking='2025-12-31', amount=-300.00, coa_id=coa.get(4650),
                            text='Firmen-PKW Privatnutzung')
    im2 = db.insert_booking(date_booking='2025-12-31', amount=-100.00, coa_id=coa.get(4659),
                            text='Firmen-PKW Privatnutzung')

    # Tabellen-Export: zwei Zeilen, eine für jede Gruppe
    # E-Firmenwagen mit Zeilenumbruch im Text (wird normalisiert)
    # CSV-Format: Zeilenumbrüche müssen in Anführungszeichen stehen
    # WICHTIG: WISO-Export nutzt CP1252-Encoding, nicht UTF-8!
    header = "Buchungsdatum;Empf./Auft.;Konto-Nr. / IBAN;Verwendungszweck;Kategorie;Beleg Nr.;Betrag"
    row1 = f'31.12.2025;{recipient};;"E-Firmenwagen\nPrivatnutzung";Splittbuchung;;-200,00'
    row2 = f"31.12.2025;{recipient};;Firmen-PKW Privatnutzung;Splittbuchung;;-400,00"
    text = (header + "\n" + row1 + "\n" + row2 + "\n").encode('cp1252')

    res = db.import_wiso_csv(text)
    assert res['format'] == 'table'
    # Zwei Zeilen sollten zu zwei Updates führen
    assert res['updated'] == 2, f"Expected 2 updates, got {res['updated']}"

    conn = db._get_connection()
    cur = conn.cursor()

    # Prüfe Elektroauto-Gruppe
    cur.execute('SELECT RecipientClient FROM Bookings WHERE ID IN (?,?)', (e1, e2))
    e_rows = cur.fetchall()
    assert len(e_rows) == 2
    assert all(r[0] == recipient for r in e_rows), f"Elektroauto rows: {e_rows}"

    # Prüfe Immobilien-Gruppe
    cur.execute('SELECT RecipientClient FROM Bookings WHERE ID IN (?,?)', (im1, im2))
    im_rows = cur.fetchall()
    assert len(im_rows) == 2
    assert all(r[0] == recipient for r in im_rows), f"Immobilie rows: {im_rows}"

    conn.close()


def test_bank_entry_pair_without_doc_number_matched(db_with_coa):
    """bank+entry-Paar ohne Belegnummer wird korrekt als Treffer erkannt.

    Realfall: Privatentnahme, Bankgebühr oder Zinszahlung ohne Belegnummer.
    Die bank-Buchung (DocNr=NULL) und ihr entry-Child (DocNr='',
    ParentBooking_ID=bank.ID) haben identisches Datum, Betrag und Text.
    Stage 1 findet beide → len==2; Stage A muss sie als Paar erkennen und
    RecipientClient + IBAN auf BEIDEN aktualisieren, ohne dass sie in
    not_found landen.
    """
    db = db_with_coa
    recipient = _rand_name()
    iban = "DE00 0000 0000 0000 0000 00"

    bank_id = db.insert_booking(
        date_booking='2025-09-01', amount=-1000.00,
        booking_type='bank', text='Privatentnahme September'
    )
    entry_id = db.insert_booking(
        date_booking='2025-09-01', amount=-1000.00,
        booking_type='entry', text='Privatentnahme September',
        parent_booking_id=bank_id
    )

    header = "Buchungsdatum;Empf./Auft.;Konto-Nr. / IBAN;Verwendungszweck;Kategorie;Beleg Nr.;Betrag"
    row = f"01.09.2025;{recipient};{iban};Privatentnahme September;;;-1000,00"
    text = (header + "\n" + row + "\n").encode('utf-8')

    res = db.import_wiso_csv(text)
    assert res['format'] == 'table'
    assert res['not_found'] == [], f"bank+entry-Paar nicht gefunden: {res['not_found']}"
    assert res['updated'] >= 1, res

    conn = db._get_connection()
    cur = conn.cursor()
    cur.execute('SELECT ID, RecipientClient FROM Bookings WHERE ID IN (?,?)', (bank_id, entry_id))
    rows = dict(cur.fetchall())
    conn.close()
    assert rows[bank_id] == recipient, f"Bank-Buchung nicht aktualisiert: {rows}"
    assert rows[entry_id] == recipient, f"Entry-Buchung nicht aktualisiert: {rows}"


def test_two_bank_entry_pairs_same_amount_disambiguated_by_text(db_with_coa):
    """Zwei bank+entry-Paare am selben Tag mit identischem Betrag, nur über den
    Verwendungszweck unterscheidbar (Realfall: zwei 1-Cent-Ident-Buchungen).

    Regression: Stage A (Paar-Erkennung) greift nur bei genau 2 Kandidaten über
    Datum+Betrag; bei 4 (zwei Paare) musste Stage B das per Text gefundene
    bank+entry-Paar erkennen. Vorher wurde es als Split-Gruppe behandelt
    (Summe = 2×Betrag ≠ Zeilenbetrag) und landete fälschlich in not_found.
    """
    db = db_with_coa
    recipient = _rand_name()
    coa = {r[2]: r[0] for r in db.fetch_chart_of_accounts()}
    amt = -(random.randint(1, 99) / 100)
    betrag = f"{amt:.2f}".replace('.', ',')
    text_a = f"Ident-Check {uuid.uuid4().hex[:6]}"
    text_b = f"Ident-Check {uuid.uuid4().hex[:6]}"

    ids = []
    for text in (text_a, text_b):
        bank_id = db.insert_booking(date_booking='2025-04-11', amount=amt,
                                    booking_type='bank', text=text)
        entry_id = db.insert_booking(date_booking='2025-04-11', amount=amt,
                                     coa_id=coa.get(2100), booking_type='entry',
                                     text=text, parent_booking_id=bank_id)
        ids += [bank_id, entry_id]

    header = "Buchungsdatum;Empf./Auft.;Konto-Nr. / IBAN;Verwendungszweck;Kategorie;Beleg Nr.;Betrag"
    rows = [header] + [f'11.04.2025;{recipient};;"{text}";;;{betrag}'
                       for text in (text_a, text_b)]
    res = db.import_wiso_csv(("\n".join(rows) + "\n").encode('cp1252'))

    assert res['format'] == 'table'
    assert res['not_found'] == [], res['not_found']
    assert res['updated'] >= 2, res

    conn = db._get_connection()
    cur = conn.cursor()
    cur.execute(f"SELECT ID, RecipientClient FROM Bookings WHERE ID IN ({','.join('?'*len(ids))})", ids)
    rows_db = cur.fetchall()
    conn.close()
    assert len(rows_db) == 4
    assert all(r[1] == recipient for r in rows_db), rows_db


def test_similar_individual_bookings_disambiguated_by_text(db_with_coa):
    """Zwei gleichartige Einzelbuchungen (KEIN Split) mit identischem Datum
    und Betrag, die sich nur im Verwendungszweck unterscheiden.

    Beispiel: zwei Privatentnahmen am selben Tag, gleicher Betrag, keine
    Belegnummer. Der Verwendungszweck unterscheidet sich nur in der
    EREF/MREF-Referenz. Über Datum+Betrag allein sind sie mehrdeutig –
    die Zuordnung muss über den Text erfolgen.

    Jede Tabellen-Zeile darf nur GENAU EINE Buchung treffen (Gruppensumme =
    Betrag), nicht beide kombiniert (sonst Summe = 2×Betrag → kein Match).

    Hinweis: alle Werte frei erfunden (Muster-/Testdaten, z.B. 123-456789-0123).
    """
    db = db_with_coa
    recipient = _rand_name()
    iban = "DE00 1234 5678 9012 3456 78"
    coa = {r[2]: r[0] for r in db.fetch_chart_of_accounts()}

    # Verwendungszweck mit gemeinsamem Rahmen; nur die Referenz unterscheidet sich.
    def _oneline(ref):
        # Einzeilig, wie aus dem Original-Import gespeichert.
        return (f"123-456789-0123 TESTSHOP op pp {ref} EREF "
                f": {ref} MREF: zz 0a1b2c3d4e5f6g7h)00 "
                f"0 CRED: DE00ZZZ00000000000 IBAN: DE00123456789012345678 0 BIC: MUSTDEFF")

    def _multiline(ref):
        # Wie im Tabellen-Export: gleiche Daten, aber mit Zeilenumbrüchen.
        return (f"123-456789-0123 TESTSHOP\nop pp {ref} EREF\n"
                f": {ref} MREF: zz\n0a1b2c3d4e5f6g7h)00\n"
                f"0 CRED: DE00ZZZ00000000000\nIBAN: DE00123456789012345678\n0 BIC: MUSTDEFF\n")

    ref_a = "REF-AAAA-1111"
    ref_b = "REF-BBBB-2222"

    # Zwei Einzelbuchungen, gleiches Datum + Betrag, keine Belegnummer
    b_a = db.insert_booking(date_booking='2024-03-15', amount=-123.45,
                            coa_id=coa.get(2100), text=_oneline(ref_a))
    b_b = db.insert_booking(date_booking='2024-03-15', amount=-123.45,
                            coa_id=coa.get(2100), text=_oneline(ref_b))

    # Tabellen-Export: zwei Zeilen mit Zeilenumbrüchen im Verwendungszweck
    header = "Buchungsdatum;Empf./Auft.;Konto-Nr. / IBAN;Verwendungszweck;Kategorie;Beleg Nr.;Betrag"
    row1 = f'15.03.2024;{recipient};{iban};"{_multiline(ref_a)}";Privatentnahmen;;-123,45'
    row2 = f'15.03.2024;{recipient};{iban};"{_multiline(ref_b)}";Privatentnahmen;;-123,45'
    text = (header + "\n" + row1 + "\n" + row2 + "\n").encode('cp1252')

    res = db.import_wiso_csv(text)
    assert res['format'] == 'table'
    # Beide Zeilen müssen je genau eine Buchung treffen → 2 Updates, nichts offen
    assert res['updated'] == 2, f"Expected 2 updates, got {res['updated']}; not_found={res.get('not_found')}"
    assert res['not_found'] == [], res['not_found']

    conn = db._get_connection()
    cur = conn.cursor()
    cur.execute('SELECT ID, RecipientClient FROM Bookings WHERE ID IN (?,?)', (b_a, b_b))
    rows = dict(cur.fetchall())
    conn.close()
    assert rows[b_a] == recipient, rows
    assert rows[b_b] == recipient, rows
