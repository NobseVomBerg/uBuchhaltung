# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Tests für den Import aus der WISO-Datenbank (Firebird ODS 12).

Alle Prüfungen laufen gegen synthetische Dateien aus
:mod:`tests.fdb_builder` – echte Buchungsdaten kommen hier nicht vor.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fdb_builder import (BLOB, FdbBuilder, INT64, LONG, SHORT, TEXT,  # noqa: E402
                         TIMESTAMP, Column)
from importers.wiso_fdb import WisoDatabase, read_wiso_database  # noqa: E402
from importers.wiso_fdb.catalog import Catalog  # noqa: E402
from importers.wiso_fdb.ods import OdsError, OdsFile  # noqa: E402


# ----------------------------------------------------------------------
# Rohformat
# ----------------------------------------------------------------------
def test_rle_literal_und_wiederholung():
    """Steuerbyte < 128 kopiert, >= 128 wiederholt, 0 beendet."""
    assert OdsFile.decompress(bytes([3, 65, 66, 67, 0])) == b'ABC'
    assert OdsFile.decompress(bytes([253, 88])) == b'XXX'      # 256-253 = 3
    assert OdsFile.decompress(bytes([2, 65, 66, 254, 90, 0])) == b'ABZZ'
    assert OdsFile.decompress(b'') == b''


def test_rle_bricht_bei_abgeschnittenen_daten_nicht_ab():
    """Ein angeschnittener Lauf darf keine Ausnahme werfen."""
    assert OdsFile.decompress(bytes([10, 65, 66])) == b'AB'
    assert OdsFile.decompress(bytes([200])) == b''


def test_keine_firebird_datei(tmp_path):
    path = tmp_path / 'kaputt.fdb'
    path.write_bytes(b'\x00' * 4096)
    with pytest.raises(OdsError):
        OdsFile(str(path))


def test_verschluesselte_datei_wird_abgelehnt(tmp_path):
    """Das Crypt-Bit im Header führt zu einer klaren Fehlermeldung."""
    builder = FdbBuilder()
    builder.table('T', [Column('ID', LONG, 4)]).add(ID=1)
    raw = bytearray(builder.build())
    raw[42] = 0x12 | 0x40                       # hdr_encrypted
    path = tmp_path / 'crypt.fdb'
    path.write_bytes(bytes(raw))
    with pytest.raises(OdsError, match='verschlüsselt'):
        OdsFile(str(path))


# ----------------------------------------------------------------------
# Katalog und Werte
# ----------------------------------------------------------------------
@pytest.fixture
def demo_db(tmp_path):
    builder = FdbBuilder()
    table = builder.table('DEMO', [
        Column('ID', LONG, 4),
        Column('LABEL', TEXT, 10),
        Column('AMOUNT', INT64, 8, scale=-2),
        Column('STAMP', TIMESTAMP, 8),
        Column('NOTE', BLOB, 8, sub_type=1),
    ])
    table.add(ID=1, LABEL='Kasse', AMOUNT=1234.56,
              STAMP='2024-03-01 09:30:00', NOTE='eine Bemerkung')
    table.add(ID=2, LABEL='Bank', AMOUNT=-9.99,
              STAMP='2025-12-31 23:59:59', NOTE=None)
    return builder.write(str(tmp_path / 'demo.fdb'))


def test_katalog_kennt_tabelle_und_spalten(demo_db):
    with Catalog(demo_db) as catalog:
        assert catalog.table_names() == ['DEMO']
        relation = catalog.relation_id['DEMO']
        names = [c.name for c in catalog.columns(relation, 0)]
        assert names == ['ID', 'LABEL', 'AMOUNT', 'STAMP', 'NOTE']


def test_werte_kommen_typisiert_zurueck(demo_db):
    with Catalog(demo_db) as catalog:
        rows = list(catalog.rows('DEMO'))
    assert rows[0]['ID'] == 1
    assert rows[0]['LABEL'] == 'Kasse'
    assert rows[0]['AMOUNT'] == pytest.approx(1234.56)
    assert rows[0]['STAMP'] == '2024-03-01 09:30:00'
    assert rows[1]['AMOUNT'] == pytest.approx(-9.99)
    assert rows[1]['STAMP'] == '2025-12-31 23:59:59'


def test_nullwerte_bleiben_none(demo_db):
    with Catalog(demo_db) as catalog:
        rows = list(catalog.rows('DEMO'))
    assert rows[1]['NOTE'] is None


def test_textblob_wird_aufgeloest(demo_db):
    with Catalog(demo_db) as catalog:
        rows = list(catalog.rows('DEMO', blobs=True))
    assert rows[0]['NOTE'] == 'eine Bemerkung'


def test_umlaute_kommen_als_latin1_zurueck(tmp_path):
    builder = FdbBuilder()
    builder.table('T', [Column('T', TEXT, 20)]).add(T='Anhänger')
    path = builder.write(str(tmp_path / 'u.fdb'))
    with Catalog(path) as catalog:
        assert list(catalog.rows('T'))[0]['T'] == 'Anhänger'


def test_grosse_saetze_ueber_mehrere_seiten(tmp_path):
    """Mehr Sätze, als auf eine Seite passen, brauchen mehrere Datenseiten."""
    builder = FdbBuilder(page_size=16384)
    table = builder.table('VIELE', [Column('ID', LONG, 4),
                                    Column('LABEL', TEXT, 60)])
    for number in range(200):
        table.add(ID=number, LABEL=f'Zeile {number}')
    path = builder.write(str(tmp_path / 'viele.fdb'))
    with Catalog(path) as catalog:
        rows = list(catalog.rows('VIELE'))
    assert len(rows) == 200
    assert {r['ID'] for r in rows} == set(range(200))


# ----------------------------------------------------------------------
# Fachschicht: WISO-Tabellen
# ----------------------------------------------------------------------
def _wiso_builder():
    """Minimale WISO-Datenbank: Kontenrahmen und Buchungssätze."""
    builder = FdbBuilder(page_size=16384)
    chart = builder.table('BAS_FINACC_PLAN', [
        Column('ID', LONG, 4),
        Column('SKR04', LONG, 4),
        Column('BOOKINGYEAR', SHORT, 2),
        Column('ACCOUNTTEXT', TEXT, 40),
    ])
    for skr03, skr04, text in ((1210, 1810, 'Bankkonto'),
                               (1360, 1460, 'Verrechnungskonto'),
                               (8400, 4400, 'Erlöse 19 %'),
                               (8405, 4405, 'Erlöse 19 % noch offen'),
                               (1776, 3806, 'Umsatzsteuer 19 %'),
                               (4980, 6850, 'Betriebsbedarf'),
                               (320, 520, 'Pkw'),
                               (4832, 6222, 'Abschreibungen auf Kfz')):
        chart.add(ID=skr03, SKR04=skr04, BOOKINGYEAR=2024, ACCOUNTTEXT=text)

    bookings = builder.table('MOV_FINACC_ACCRECORDS', [
        Column('ID', LONG, 4),
        Column('ACCOUNTINGID', LONG, 4),
        Column('ACCOUNTING_DATE', TIMESTAMP, 8),
        Column('AMOUNTNET', INT64, 8, scale=-2),
        Column('AMOUNTGROSS', INT64, 8, scale=-2),
        Column('TAXRATE', INT64, 8, scale=-2),
        Column('ACCOUNTNO', LONG, 4),
        Column('CONTRA_ACCOUNTNO', LONG, 4),
        Column('ACCOUNTING_TEXT', TEXT, 60),
        Column('REFERENCENO', TEXT, 20),
        Column('INVID', LONG, 4),
        Column('INVENTORYID', LONG, 4),
    ])
    return builder, bookings


def test_steuerzeilen_werden_uebersprungen(tmp_path):
    """Sätze ohne AMOUNTGROSS sind WISOs Steuerzeilen und gehören nicht rein."""
    builder, bookings = _wiso_builder()
    bookings.add(ID=1, ACCOUNTINGID=100, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTNET=100.0, AMOUNTGROSS=119.0, TAXRATE=19.0,
                 ACCOUNTNO=4980, CONTRA_ACCOUNTNO=1210,
                 ACCOUNTING_TEXT='Büromaterial', REFERENCENO='B1')
    bookings.add(ID=2, ACCOUNTINGID=100, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTNET=19.0, AMOUNTGROSS=None, TAXRATE=19.0,
                 ACCOUNTNO=1776, CONTRA_ACCOUNTNO=1210,
                 ACCOUNTING_TEXT='Steuer', REFERENCENO='B1')
    path = builder.write(str(tmp_path / 'w.fdb'))

    data = read_wiso_database(path, liquid_accounts={1810})
    assert len(data.bookings) == 1
    assert data.tax_rows_skipped == 1
    assert data.bookings[0].text == 'Büromaterial'


def test_konten_werden_auf_skr04_umgeschluesselt(tmp_path):
    builder, bookings = _wiso_builder()
    bookings.add(ID=1, ACCOUNTINGID=100, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTNET=100.0, AMOUNTGROSS=119.0, TAXRATE=19.0,
                 ACCOUNTNO=4980, CONTRA_ACCOUNTNO=1210,
                 ACCOUNTING_TEXT='Büromaterial', REFERENCENO='B1')
    path = builder.write(str(tmp_path / 'w.fdb'))

    booking = read_wiso_database(path, liquid_accounts={1810}).bookings[0]
    assert booking.account == 6850            # SKR03 4980
    assert booking.counter_account == 1810    # SKR03 1210
    assert booking.tax_rate == pytest.approx(0.19)
    assert booking.tax_amount == pytest.approx(-19.0)


def test_vorzeichen_richtet_sich_nach_dem_zahlungskonto(tmp_path):
    """Gegenkonto liquide → Abgang; Konto liquide → Zugang."""
    builder, bookings = _wiso_builder()
    bookings.add(ID=1, ACCOUNTINGID=1, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTGROSS=119.0, ACCOUNTNO=4980, CONTRA_ACCOUNTNO=1210,
                 ACCOUNTING_TEXT='Ausgabe')
    bookings.add(ID=2, ACCOUNTINGID=2, ACCOUNTING_DATE='2024-05-03 00:00:00',
                 AMOUNTGROSS=500.0, ACCOUNTNO=1210, CONTRA_ACCOUNTNO=8400,
                 ACCOUNTING_TEXT='Einnahme')
    path = builder.write(str(tmp_path / 'w.fdb'))

    amounts = {b.text: b.amount
               for b in read_wiso_database(path, liquid_accounts={1810}).bookings}
    assert amounts['Ausgabe'] == pytest.approx(-119.0)
    assert amounts['Einnahme'] == pytest.approx(500.0)


def test_accountingid_wird_zur_split_klammer(tmp_path):
    """Gleicher Betrag, gleicher Tag, verschiedene Vorgänge – wie beim
    Anlagenverkauf. Nur die ACCOUNTINGID trennt sie sauber."""
    builder, bookings = _wiso_builder()
    bookings.add(ID=1, ACCOUNTINGID=500, ACCOUNTING_DATE='2024-04-30 00:00:00',
                 AMOUNTGROSS=7500.0, ACCOUNTNO=1210, CONTRA_ACCOUNTNO=10000,
                 ACCOUNTING_TEXT='Zahlung zu Re. 1', REFERENCENO='1')
    bookings.add(ID=2, ACCOUNTINGID=500, ACCOUNTING_DATE='2024-04-30 00:00:00',
                 AMOUNTNET=6302.52, AMOUNTGROSS=7500.0, TAXRATE=19.0,
                 ACCOUNTNO=8405, CONTRA_ACCOUNTNO=8400,
                 ACCOUNTING_TEXT='Umb. zu Re. 1', REFERENCENO='1')
    bookings.add(ID=3, ACCOUNTINGID=501, ACCOUNTING_DATE='2024-04-30 00:00:00',
                 AMOUNTGROSS=7500.0, ACCOUNTNO=8400, CONTRA_ACCOUNTNO=1360,
                 ACCOUNTING_TEXT='Umbuchung Anlagegut')
    path = builder.write(str(tmp_path / 'w.fdb'))

    groups = {}
    for booking in read_wiso_database(path, liquid_accounts={1810}).bookings:
        groups.setdefault(booking.group, []).append(booking)
    assert len(groups) == 2
    assert sorted(len(v) for v in groups.values()) == [1, 2]
    # Personenkonto 10000 bleibt unverändert – es steht in keinem Sachrahmen.
    assert groups['500'][0].counter_account == 10000


def test_unbekannte_konten_werden_gemeldet_nicht_geraten(tmp_path):
    builder, bookings = _wiso_builder()
    bookings.add(ID=1, ACCOUNTINGID=1, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTGROSS=10.0, ACCOUNTNO=9999, CONTRA_ACCOUNTNO=1210,
                 ACCOUNTING_TEXT='Unbekannt')
    path = builder.write(str(tmp_path / 'w.fdb'))

    data = read_wiso_database(path, liquid_accounts={1810})
    assert data.bookings[0].account is None
    assert data.bookings[0].unmapped == [9999]
    assert data.unmapped_accounts == {9999: 1}


def test_zeilenumbrueche_im_verwendungszweck_werden_geglaettet(tmp_path):
    builder, bookings = _wiso_builder()
    bookings.add(ID=1, ACCOUNTINGID=1, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTGROSS=10.0, ACCOUNTNO=4980, CONTRA_ACCOUNTNO=1210,
                 ACCOUNTING_TEXT='Erste Zeile\r\nzweite  Zeile')
    path = builder.write(str(tmp_path / 'w.fdb'))
    assert read_wiso_database(path).bookings[0].text == 'Erste Zeile zweite Zeile'


def test_fehlende_anlagentabellen_sind_kein_fehler(tmp_path):
    builder, bookings = _wiso_builder()
    bookings.add(ID=1, ACCOUNTINGID=1, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTGROSS=10.0, ACCOUNTNO=4980, CONTRA_ACCOUNTNO=1210)
    path = builder.write(str(tmp_path / 'w.fdb'))
    assert read_wiso_database(path).assets == []


# ----------------------------------------------------------------------
# Anlagen
# ----------------------------------------------------------------------
def _asset_builder():
    builder, bookings = _wiso_builder()
    assets = builder.table('BAS_INVENTORY', [
        Column('ID', LONG, 4),
        Column('INVNO', LONG, 4),
        Column('LABEL', TEXT, 40),
        Column('PURCHASEDATE', TIMESTAMP, 8),
        Column('PURCHASEAMOUNTNET', INT64, 8, scale=-2),
        Column('SALEDATE', TIMESTAMP, 8),
        Column('SERVICELIFE', SHORT, 2),
        Column('FINACIALACCOUNT', LONG, 4),
        Column('FINACIALACCOUNT_AFA', LONG, 4),
    ])
    payments = builder.table('MOV_INVENTORY_BOOKINGS', [
        Column('ID', LONG, 4),
        Column('INVENTORYID', LONG, 4),
        Column('BOOKINGDATE', TIMESTAMP, 8),
        Column('AMOUNTNET', INT64, 8, scale=-2),
        Column('REMOVEACCOUNT', SHORT, 2),
        Column('DESCRIPTION', TEXT, 60),
    ])
    depreciations = builder.table('MOV_INVENTORY_AMORTIZATIONS', [
        Column('ID', LONG, 4),
        Column('INVENTORYID', LONG, 4),
        Column('BOOKINGDATE', TIMESTAMP, 8),
        Column('AMORT_AMOUNT', INT64, 8, scale=-2),
        Column('AMORT_CUMULATED_AMOUNT', INT64, 8, scale=-2),
        Column('RESIDUALVALUE_AMOUNT', INT64, 8, scale=-2),
    ])
    bookings.add(ID=1, ACCOUNTINGID=1, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTGROSS=10.0, ACCOUNTNO=4980, CONTRA_ACCOUNTNO=1210)
    return builder, assets, payments, depreciations


def test_anschaffungswert_ist_die_summe_der_positiven_zahlungen(tmp_path):
    """Der Abgang steht als negative Zeile in derselben Tabelle und zählt nicht."""
    builder, assets, payments, depreciations = _asset_builder()
    assets.add(ID=5, INVNO=1, LABEL='Fahrzeug', PURCHASEDATE='2022-06-07 00:00:00',
               PURCHASEAMOUNTNET=0.01, SALEDATE=None, SERVICELIFE=3,
               FINACIALACCOUNT=320, FINACIALACCOUNT_AFA=4832)
    payments.add(ID=1, INVENTORYID=5, BOOKINGDATE='2022-06-07 00:00:00',
                 AMOUNTNET=3000.0, DESCRIPTION='Teil 1')
    payments.add(ID=2, INVENTORYID=5, BOOKINGDATE='2022-06-09 00:00:00',
                 AMOUNTNET=2232.0, DESCRIPTION='Teil 2')
    payments.add(ID=3, INVENTORYID=5, BOOKINGDATE='2023-09-29 00:00:00',
                 AMOUNTNET=-4000.0, DESCRIPTION='Abschaffung')
    path = builder.write(str(tmp_path / 'a.fdb'))

    asset = read_wiso_database(path).assets[0]
    assert asset.purchase_price == pytest.approx(5232.0)
    assert asset.account == 520 and asset.depreciation_account == 6222
    assert len(asset.payments) == 3          # der Abgang bleibt sichtbar


def test_restbuchwert_beruecksichtigt_nachtraegliche_anschaffungskosten(tmp_path):
    """Eine spätere Zahlung erhöht den Wert – der Restwert muss mitwachsen."""
    builder, assets, payments, depreciations = _asset_builder()
    assets.add(ID=6, INVNO=2, LABEL='Anhänger', PURCHASEDATE='2019-10-26 00:00:00',
               PURCHASEAMOUNTNET=0.01, SERVICELIFE=11,
               FINACIALACCOUNT=320, FINACIALACCOUNT_AFA=4832)
    payments.add(ID=1, INVENTORYID=6, BOOKINGDATE='2019-10-28 00:00:00',
                 AMOUNTNET=486.55, DESCRIPTION='Kauf')
    payments.add(ID=2, INVENTORYID=6, BOOKINGDATE='2023-09-28 00:00:00',
                 AMOUNTNET=1512.61, DESCRIPTION='Nachruestung')
    depreciations.add(ID=1, INVENTORYID=6, BOOKINGDATE='2019-12-31 00:00:00',
                      AMORT_AMOUNT=11.06, AMORT_CUMULATED_AMOUNT=11.06)
    depreciations.add(ID=2, INVENTORYID=6, BOOKINGDATE='2023-12-31 00:00:00',
                      AMORT_AMOUNT=44.23, AMORT_CUMULATED_AMOUNT=187.98)
    path = builder.write(str(tmp_path / 'a.fdb'))

    asset = read_wiso_database(path).assets[0]
    assert asset.purchase_price == pytest.approx(1999.16)
    # 2019: nur die erste Zahlung ist geleistet
    assert asset.depreciations[0].book_value == pytest.approx(486.55 - 11.06)
    # 2023: beide Zahlungen zählen
    assert asset.depreciations[1].book_value == pytest.approx(1999.16 - 187.98)


W1_ZWEI_BETRAEGE = ('Der Anschaffungswert (2.000,00 €) setzt sich aus dem in WISO eingetragenen Wert (1.500,00 €) und '
                    'den Zahlungen (500,00 €) zusammen – bitte prüfen, ob beides zur Anschaffung gehört.')


def _anlage(tmp_path, stated, payments, plan=(), life=3):
    """Eine Anlage (Kauf 07.06.2022) mit eingetragenem Wert (``PURCHASEAMOUNTNET``), Zahlungen
    ``[(Datum, Betrag)]`` und AfA-Zeilen ``[(Datum, AfA, kumuliert)]``; liefert die gelesene Anlage."""
    builder, assets, pay, depreciations = _asset_builder()
    assets.add(ID=5, INVNO=1, LABEL='Anlage Probe', PURCHASEDATE='2022-06-07 00:00:00',
               PURCHASEAMOUNTNET=stated, SERVICELIFE=life, FINACIALACCOUNT=320, FINACIALACCOUNT_AFA=4832)
    for number, (date, amount) in enumerate(payments, start=1):
        pay.add(ID=number, INVENTORYID=5, BOOKINGDATE=f'{date} 00:00:00', AMOUNTNET=amount, DESCRIPTION='Zahlung')
    for number, (date, amount, cumulated) in enumerate(plan, start=1):
        depreciations.add(ID=number, INVENTORYID=5, BOOKINGDATE=f'{date} 00:00:00', AMORT_AMOUNT=amount,
                          AMORT_CUMULATED_AMOUNT=cumulated)
    return read_wiso_database(builder.write(str(tmp_path / 'a.fdb'))).assets[0]


def test_ein_eingetragener_wert_und_die_zahlungen_zaehlen_beide(tmp_path):
    """Das Gerät steht von Hand mit 1.500 € in ``PURCHASEAMOUNTNET``, die Montage als Zahlung über 500 €: zwei
    echte Beträge, der Anschaffungswert ist die Summe."""
    asset = _anlage(tmp_path, 1500.0, [('2022-06-07', 500.0)])
    assert asset.purchase_price == pytest.approx(2000.0)


@pytest.mark.parametrize('stated', [0.01, 0.5, 1.0])
def test_ein_behelfsbetrag_bis_ein_euro_zaehlt_nicht(tmp_path, stated):
    """Der Nutzer trägt bei der Erstanlage oft 1 € als Behelf ein: Er gehört nicht zum Anschaffungswert."""
    asset = _anlage(tmp_path, stated, [('2022-06-07', 3000.0)])
    assert asset.purchase_price == pytest.approx(3000.0)


def test_ein_wert_knapp_ueber_der_behelfsgrenze_zaehlt(tmp_path):
    asset = _anlage(tmp_path, 1.01, [('2022-06-07', 3000.0)])
    assert asset.purchase_price == pytest.approx(3001.01)


def test_ein_eingetragener_wert_gleich_der_zahlungssumme_zaehlt_einmal(tmp_path):
    """Dieselbe Anschaffung zweimal erfasst (von Hand und über die Zahlungen): einmal. Verglichen wird auf den
    Cent – 500,10 € + 1.500,20 € ergeben als float 2000.3000000000002, nicht 2000.3."""
    payments = [('2022-06-07', 500.1), ('2022-06-09', 1500.2)]
    assert 500.1 + 1500.2 != 2000.3
    asset = _anlage(tmp_path, 2000.3, payments)
    assert asset.purchase_price == pytest.approx(2000.3) and asset.warnings == []


def test_ein_eingetragener_wert_einen_cent_neben_der_zahlungssumme_ist_ein_zweiter_betrag(tmp_path):
    asset = _anlage(tmp_path, 3000.31, [('2022-06-07', 3000.3)])
    assert asset.purchase_price == pytest.approx(6000.61)


def test_ohne_zahlungen_gilt_der_eingetragene_wert_wie_bisher(tmp_path):
    assert _anlage(tmp_path, 4200.0, []).purchase_price == pytest.approx(4200.0)
    assert _anlage(tmp_path, 0.01, []).purchase_price == 0.0              # der Platzhalter zählt nicht
    assert _anlage(tmp_path, 1.0, []).purchase_price == pytest.approx(1.0)


def test_zwei_echte_betraege_werden_als_auffaelligkeit_der_anlage_gemeldet(tmp_path):
    asset = _anlage(tmp_path, 1500.0, [('2022-06-07', 500.0)])

    assert asset.purchase_price == pytest.approx(2000.0)
    assert asset.warnings == [W1_ZWEI_BETRAEGE]


def test_ein_wert_einen_cent_neben_der_zahlungssumme_wird_gemeldet_nicht_still_addiert(tmp_path):
    """Zahlung 6.000,00 €, eingetragen 5.999,99 €: Das ist kein „gleich“, die Beträge zählen beide – und der
    Nutzer erfährt es, statt dass der Anschaffungswert still fast doppelt so hoch ist."""
    asset = _anlage(tmp_path, 5999.99, [('2022-06-07', 6000.0)])

    assert asset.purchase_price == pytest.approx(11999.99)
    assert asset.warnings == [
        'Der Anschaffungswert (11.999,99 €) setzt sich aus dem in WISO eingetragenen Wert (5.999,99 €) und den '
        'Zahlungen (6.000,00 €) zusammen – bitte prüfen, ob beides zur Anschaffung gehört.']


@pytest.mark.parametrize('stated, payments', [
    (1.0, [('2022-06-07', 3000.0)]),                                        # Behelf bis 1,00 €
    (0.01, [('2022-06-07', 3000.0)]),                                       # WISOs Platzhalter
    (3000.0, [('2022-06-07', 3000.0)]),                                     # dieselbe Anschaffung doppelt erfasst
    (2000.3, [('2022-06-07', 500.1), ('2022-06-09', 1500.2)]),              # gleich auf den Cent (Gleitkomma-Rauschen)
    (4200.0, []),                                                           # keine Zahlungen: wie bisher
], ids=['behelf', 'platzhalter', 'gleich', 'gleich-mit-rauschen', 'ohne-zahlungen'])
def test_ohne_zaehlenden_eingetragenen_wert_gibt_es_keinen_hinweis(tmp_path, stated, payments):
    assert _anlage(tmp_path, stated, payments).warnings == []


def test_der_hinweis_auf_die_zusammensetzung_steht_vor_dem_hinweis_zum_restwert(tmp_path):
    """Zwei echte Beträge (2.000 €), WISO bucht beim Abgang 1.300 € aus, der Plan ergibt 1.200 €: beide Hinweise."""
    builder, assets, payments, depreciations = _asset_builder()
    assets.add(ID=11, INVNO=7, LABEL='Zwei Betraege', PURCHASEDATE='2020-01-01 00:00:00',
               PURCHASEAMOUNTNET=1500.0, SALEDATE='2021-12-31 00:00:00', SERVICELIFE=5,
               FINACIALACCOUNT=320, FINACIALACCOUNT_AFA=4832)
    payments.add(ID=1, INVENTORYID=11, BOOKINGDATE='2020-01-01 00:00:00', AMOUNTNET=500.0, DESCRIPTION='Montage')
    payments.add(ID=2, INVENTORYID=11, BOOKINGDATE='2021-12-31 00:00:00', AMOUNTNET=-1300.0, REMOVEACCOUNT=1,
                 DESCRIPTION='Abschaffung')
    depreciations.add(ID=1, INVENTORYID=11, BOOKINGDATE='2020-12-31 00:00:00',
                      AMORT_AMOUNT=400.0, AMORT_CUMULATED_AMOUNT=400.0)
    depreciations.add(ID=2, INVENTORYID=11, BOOKINGDATE='2021-12-31 00:00:00',
                      AMORT_AMOUNT=400.0, AMORT_CUMULATED_AMOUNT=800.0)

    asset = read_wiso_database(builder.write(str(tmp_path / 'a.fdb'))).assets[0]

    assert len(asset.warnings) == 2 and asset.warnings[0] == W1_ZWEI_BETRAEGE
    assert asset.warnings[1].startswith('WISO bucht beim Abgang 1300.00 € aus')


def test_die_buchwerte_der_planjahre_zaehlen_den_eingetragenen_wert_ab_dem_kaufjahr(tmp_path):
    """Der eingetragene Wert trägt kein Datum und gilt ab dem Kaufjahr; die Zahlungen zählen ab ihrem Jahr."""
    asset = _anlage(tmp_path, 1500.0, [('2022-06-07', 500.0), ('2023-09-01', 300.0)],
                    plan=[('2022-12-31', 100.0, 100.0), ('2023-12-31', 200.0, 300.0)])

    assert asset.purchase_price == pytest.approx(2300.0)
    assert [(d.year, d.book_value) for d in asset.depreciations] == [
        (2022, pytest.approx(1500.0 + 500.0 - 100.0)), (2023, pytest.approx(1500.0 + 500.0 + 300.0 - 300.0))]
    assert asset.residual_value == pytest.approx(2000.0)


def test_die_buchwerte_ohne_zaehlenden_eingetragenen_wert_bleiben_wie_bisher(tmp_path):
    """Behelf und doppelte Erfassung ändern die Basis des Buchwerts nicht."""
    plan = [('2022-12-31', 100.0, 100.0), ('2023-12-31', 200.0, 300.0)]
    for stated in (1.0, 2000.0):
        asset = _anlage(tmp_path, stated, [('2022-06-07', 2000.0)], plan=plan)
        assert asset.purchase_price == pytest.approx(2000.0), stated
        assert [d.book_value for d in asset.depreciations] == [pytest.approx(1900.0), pytest.approx(1700.0)], stated


def test_doppelt_erfasst_rechnet_der_plan_mit_dem_einfachen_wert_und_die_warnung_bleibt(tmp_path):
    """Eingetragen 30.756,30 € und dieselbe Summe als Zahlung: Der AfA-Plan rechnet mit dem einfachen Wert; bucht
    WISO beim Abgang den doppelten aus, steht die Abweichung als Warnung da."""
    builder, assets, payments, depreciations = _asset_builder()
    assets.add(ID=10, INVNO=6, LABEL='Doppelt erfasst', PURCHASEDATE='2018-06-12 00:00:00',
               PURCHASEAMOUNTNET=30756.30, SALEDATE='2019-07-05 00:00:00', SERVICELIFE=5,
               FINACIALACCOUNT=320, FINACIALACCOUNT_AFA=4832)
    payments.add(ID=1, INVENTORYID=10, BOOKINGDATE='2018-06-12 00:00:00', AMOUNTNET=30756.30, DESCRIPTION='Kauf')
    payments.add(ID=2, INVENTORYID=10, BOOKINGDATE='2019-07-05 00:00:00', AMOUNTNET=-48184.87, REMOVEACCOUNT=1,
                 DESCRIPTION='Abschaffung')
    depreciations.add(ID=1, INVENTORYID=10, BOOKINGDATE='2018-12-31 00:00:00',
                      AMORT_AMOUNT=7176.47, AMORT_CUMULATED_AMOUNT=7176.47)
    depreciations.add(ID=2, INVENTORYID=10, BOOKINGDATE='2019-12-31 00:00:00',
                      AMORT_AMOUNT=6151.26, AMORT_CUMULATED_AMOUNT=13327.73)

    asset = read_wiso_database(builder.write(str(tmp_path / 'a.fdb'))).assets[0]

    assert asset.purchase_price == pytest.approx(30756.30)
    assert [d.book_value for d in asset.depreciations] == [pytest.approx(30756.30 - 7176.47),
                                                           pytest.approx(30756.30 - 13327.73)]
    assert asset.residual_value == pytest.approx(17428.57)
    assert len(asset.warnings) == 1 and '48184.87' in asset.warnings[0] and '17428.57' in asset.warnings[0]


def test_bei_zwei_echten_betraegen_stimmt_der_ausgebuchte_restwert_mit_dem_plan_ueberein(tmp_path):
    """Anlage mit eingetragenem Wert und Zahlung: WISO bucht beim Abgang den Restbuchwert aus der Summe aus –
    der Plan der App rechnet mit derselben Summe, es gibt keine Abweichung zu melden."""
    builder, assets, payments, depreciations = _asset_builder()
    assets.add(ID=11, INVNO=7, LABEL='Zwei Betraege', PURCHASEDATE='2020-01-01 00:00:00',
               PURCHASEAMOUNTNET=1500.0, SALEDATE='2021-12-31 00:00:00', SERVICELIFE=5,
               FINACIALACCOUNT=320, FINACIALACCOUNT_AFA=4832)
    payments.add(ID=1, INVENTORYID=11, BOOKINGDATE='2020-01-01 00:00:00', AMOUNTNET=500.0, DESCRIPTION='Montage')
    payments.add(ID=2, INVENTORYID=11, BOOKINGDATE='2021-12-31 00:00:00', AMOUNTNET=-1200.0, REMOVEACCOUNT=1,
                 DESCRIPTION='Abschaffung')
    depreciations.add(ID=1, INVENTORYID=11, BOOKINGDATE='2020-12-31 00:00:00',
                      AMORT_AMOUNT=400.0, AMORT_CUMULATED_AMOUNT=400.0)
    depreciations.add(ID=2, INVENTORYID=11, BOOKINGDATE='2021-12-31 00:00:00',
                      AMORT_AMOUNT=400.0, AMORT_CUMULATED_AMOUNT=800.0)

    asset = read_wiso_database(builder.write(str(tmp_path / 'a.fdb'))).assets[0]

    assert asset.purchase_price == pytest.approx(2000.0)
    assert asset.residual_value == pytest.approx(1200.0)
    assert asset.warnings == [W1_ZWEI_BETRAEGE]                           # nur der Hinweis auf die Zusammensetzung


def test_verkaufserloes_kommt_ueber_den_abgangstext(tmp_path):
    """WISO verknüpft den Erlös **nicht** mit dem Anlagegut – gemeinsam ist
    beiden nur der Abgangstext. Der Restwert steht in der REMOVEACCOUNT-Zeile."""
    builder, assets, payments, _afa = _asset_builder()
    text = 'Umbuchung / Abschaffung Anlagegut Dienstwagen'
    assets.add(ID=7, INVNO=3, LABEL='Dienstwagen',
               PURCHASEDATE='2020-02-27 00:00:00', PURCHASEAMOUNTNET=0.01,
               SALEDATE='2024-04-30 00:00:00', SERVICELIFE=6,
               FINACIALACCOUNT=320, FINACIALACCOUNT_AFA=4832)
    payments.add(ID=1, INVENTORYID=7, BOOKINGDATE='2020-02-27 00:00:00',
                 AMOUNTNET=21787.39, DESCRIPTION='Kauf')
    payments.add(ID=2, INVENTORYID=7, BOOKINGDATE='2024-04-30 00:00:00',
                 AMOUNTNET=-6707.64, REMOVEACCOUNT=1, DESCRIPTION=text)
    bookings = next(t for t in builder.tables
                    if t.name == 'MOV_FINACC_ACCRECORDS')
    for index, (konto, gegen) in enumerate(((8400, 1360), (1360, 8400)), start=80):
        bookings.add(ID=index, ACCOUNTINGID=index,
                     ACCOUNTING_DATE='2024-04-30 00:00:00',
                     AMOUNTNET=13453.78, AMOUNTGROSS=16010.0, TAXRATE=19.0,
                     ACCOUNTNO=konto, CONTRA_ACCOUNTNO=gegen,
                     ACCOUNTING_TEXT=text)
    path = builder.write(str(tmp_path / 'a.fdb'))

    asset = read_wiso_database(path).assets[0]
    assert asset.purchase_price == pytest.approx(21787.39)
    assert asset.residual_value == pytest.approx(6707.64)
    assert asset.sale_price == pytest.approx(13453.78)    # netto, wie der AK
    # Die Abgangszeile zählt nicht zur Anschaffung.
    assert len(asset.payments) == 2


def test_erloes_bleibt_leer_wenn_der_abgangstext_nichtssagend_ist(tmp_path):
    """Altbestände tragen nur „Abschaffung“. Daraus lässt sich nichts
    eindeutig zuordnen – dann bleibt das Feld leer statt falsch."""
    builder, assets, payments, _afa = _asset_builder()
    assets.add(ID=8, INVNO=4, LABEL='Altwagen',
               PURCHASEDATE='2018-06-12 00:00:00', PURCHASEAMOUNTNET=0.01,
               SALEDATE='2019-07-05 00:00:00', SERVICELIFE=5,
               FINACIALACCOUNT=320, FINACIALACCOUNT_AFA=4832)
    payments.add(ID=1, INVENTORYID=8, BOOKINGDATE='2018-06-12 00:00:00',
                 AMOUNTNET=30756.30, DESCRIPTION='Kauf')
    payments.add(ID=2, INVENTORYID=8, BOOKINGDATE='2019-07-05 00:00:00',
                 AMOUNTNET=-17428.57, REMOVEACCOUNT=1, DESCRIPTION='Abschaffung')
    bookings = next(t for t in builder.tables
                    if t.name == 'MOV_FINACC_ACCRECORDS')
    bookings.add(ID=80, ACCOUNTINGID=80, ACCOUNTING_DATE='2019-07-05 00:00:00',
                 AMOUNTNET=9000.0, AMOUNTGROSS=10710.0, ACCOUNTNO=8400,
                 CONTRA_ACCOUNTNO=1360, ACCOUNTING_TEXT='Abschaffung')
    path = builder.write(str(tmp_path / 'a.fdb'))

    asset = read_wiso_database(path).assets[0]
    assert asset.residual_value == pytest.approx(17428.57)
    assert asset.sale_price is None


def test_restwert_kommt_aus_dem_afa_plan_und_meldet_abweichungen(tmp_path):
    """Ist ein Anlagegut in WISO doppelt erfasst – von Hand und über die
    Zahlungen – bucht der Abgang den doppelten Wert aus. Maßgeblich ist dann
    der AfA-Plan; die Abweichung muss aber auffallen."""
    builder, assets, payments, depreciations = _asset_builder()
    assets.add(ID=10, INVNO=6, LABEL='Doppelt erfasst',
               PURCHASEDATE='2018-06-12 00:00:00', PURCHASEAMOUNTNET=30756.30,
               SALEDATE='2019-07-05 00:00:00', SERVICELIFE=5,
               FINACIALACCOUNT=320, FINACIALACCOUNT_AFA=4832)
    payments.add(ID=1, INVENTORYID=10, BOOKINGDATE='2018-06-12 00:00:00',
                 AMOUNTNET=30756.30, DESCRIPTION='Kauf')
    payments.add(ID=2, INVENTORYID=10, BOOKINGDATE='2019-07-05 00:00:00',
                 AMOUNTNET=-48184.87, REMOVEACCOUNT=1,
                 DESCRIPTION='Abschaffung')          # WISO: doppelter Wert
    depreciations.add(ID=1, INVENTORYID=10, BOOKINGDATE='2018-12-31 00:00:00',
                      AMORT_AMOUNT=7176.47, AMORT_CUMULATED_AMOUNT=7176.47)
    depreciations.add(ID=2, INVENTORYID=10, BOOKINGDATE='2019-12-31 00:00:00',
                      AMORT_AMOUNT=6151.26, AMORT_CUMULATED_AMOUNT=13327.73)
    path = builder.write(str(tmp_path / 'a.fdb'))

    asset = read_wiso_database(path).assets[0]
    assert asset.residual_value == pytest.approx(17428.57)   # 30756,30 − 13327,73
    assert len(asset.warnings) == 1
    assert '48184.87' in asset.warnings[0] and '17428.57' in asset.warnings[0]


def test_stimmiger_abgang_meldet_nichts(tmp_path):
    builder, assets, payments, depreciations = _asset_builder()
    assets.add(ID=11, INVNO=7, LABEL='Sauber', PURCHASEDATE='2020-01-01 00:00:00',
               PURCHASEAMOUNTNET=0.01, SALEDATE='2021-12-31 00:00:00',
               SERVICELIFE=5, FINACIALACCOUNT=320, FINACIALACCOUNT_AFA=4832)
    payments.add(ID=1, INVENTORYID=11, BOOKINGDATE='2020-01-01 00:00:00',
                 AMOUNTNET=1000.0, DESCRIPTION='Kauf')
    payments.add(ID=2, INVENTORYID=11, BOOKINGDATE='2021-12-31 00:00:00',
                 AMOUNTNET=-600.0, REMOVEACCOUNT=1, DESCRIPTION='Abschaffung')
    depreciations.add(ID=1, INVENTORYID=11, BOOKINGDATE='2020-12-31 00:00:00',
                      AMORT_AMOUNT=200.0, AMORT_CUMULATED_AMOUNT=200.0)
    depreciations.add(ID=2, INVENTORYID=11, BOOKINGDATE='2021-12-31 00:00:00',
                      AMORT_AMOUNT=200.0, AMORT_CUMULATED_AMOUNT=400.0)
    path = builder.write(str(tmp_path / 'a.fdb'))

    asset = read_wiso_database(path).assets[0]
    assert asset.residual_value == pytest.approx(600.0)
    assert asset.warnings == []


def test_widerspruechliche_erloesbuchungen_werden_verworfen(tmp_path):
    """Nennen die Treffer verschiedene Beträge, ist die Zuordnung unsicher."""
    builder, assets, payments, _afa = _asset_builder()
    text = 'Umbuchung / Abschaffung Anlagegut Zweifel'
    assets.add(ID=9, INVNO=5, LABEL='Zweifel',
               PURCHASEDATE='2020-01-01 00:00:00', PURCHASEAMOUNTNET=0.01,
               SALEDATE='2024-04-30 00:00:00', SERVICELIFE=6,
               FINACIALACCOUNT=320, FINACIALACCOUNT_AFA=4832)
    payments.add(ID=1, INVENTORYID=9, BOOKINGDATE='2020-01-01 00:00:00',
                 AMOUNTNET=1000.0, DESCRIPTION='Kauf')
    payments.add(ID=2, INVENTORYID=9, BOOKINGDATE='2024-04-30 00:00:00',
                 AMOUNTNET=-500.0, REMOVEACCOUNT=1, DESCRIPTION=text)
    bookings = next(t for t in builder.tables
                    if t.name == 'MOV_FINACC_ACCRECORDS')
    for index, betrag in ((80, 700.0), (81, 900.0)):
        bookings.add(ID=index, ACCOUNTINGID=index,
                     ACCOUNTING_DATE='2024-04-30 00:00:00',
                     AMOUNTNET=betrag, AMOUNTGROSS=betrag, ACCOUNTNO=8400,
                     CONTRA_ACCOUNTNO=1360, ACCOUNTING_TEXT=text)
    path = builder.write(str(tmp_path / 'a.fdb'))

    assert read_wiso_database(path).assets[0].sale_price is None


def _verkauftes_anlagegut(builder, assets, payments, depreciations):
    """Abgang mitten im Jahr: zeitanteilige AfA, danach nur Erinnerungswert."""
    assets.add(ID=7, INVNO=3, LABEL='Verkauft', PURCHASEDATE='2020-02-27 00:00:00',
               PURCHASEAMOUNTNET=0.01, SALEDATE='2024-04-30 00:00:00',
               SERVICELIFE=6, FINACIALACCOUNT=320, FINACIALACCOUNT_AFA=4832)
    payments.add(ID=1, INVENTORYID=7, BOOKINGDATE='2020-02-27 00:00:00',
                 AMOUNTNET=21787.39, DESCRIPTION='Kauf')
    depreciations.add(ID=1, INVENTORYID=7, BOOKINGDATE='2023-12-31 00:00:00',
                      AMORT_AMOUNT=3658.70, AMORT_CUMULATED_AMOUNT=14165.08)
    depreciations.add(ID=2, INVENTORYID=7, BOOKINGDATE='2024-12-31 00:00:00',
                      AMORT_AMOUNT=914.67, AMORT_CUMULATED_AMOUNT=15079.75)
    depreciations.add(ID=3, INVENTORYID=7, BOOKINGDATE='2025-12-31 00:00:00',
                      AMORT_AMOUNT=-0.01, AMORT_CUMULATED_AMOUNT=15079.74)


def test_afa_im_abgangsjahr_bleibt_erhalten(tmp_path):
    """Die zeitanteilige AfA des Abgangsjahres ist echt und muss bleiben.

    Erst was WISO **danach** plant, ist der Erinnerungswert.
    """
    builder, assets, payments, depreciations = _asset_builder()
    _verkauftes_anlagegut(builder, assets, payments, depreciations)
    path = builder.write(str(tmp_path / 'a.fdb'))

    asset = read_wiso_database(path).assets[0]
    assert [d.year for d in asset.depreciations] == [2023, 2024]
    # Restwert im Abgangsjahr = das, was die Abgangsbuchung ausbucht.
    assert asset.depreciations[-1].book_value == pytest.approx(6707.64)


@pytest.mark.parametrize('today, skipped, kept', [('2025-06-30', 1, 1), ('2025-12-30', 1, 1), ('2025-12-31', 0, 2), ('2026-03-01', 0, 2)],
                         ids=['kuenftig', 'Vortag', 'am-Tag', 'danach'])
def test_erinnerungswert_buchungen_werden_nur_verworfen_solange_sie_geplant_sind(tmp_path, today, skipped, kept):
    """Eine AfA-Buchung nach dem Abgangsjahr ist WISO-Ballast, solange sie nur geplant ist (Datum nach dem Stichtag). Ist ihr Datum
    erreicht, führt die Quelle sie in ihren Büchern und schreibt sie in den Stapel – dann kommt sie mit."""
    builder, assets, payments, depreciations = _asset_builder()
    _verkauftes_anlagegut(builder, assets, payments, depreciations)
    bookings = next(t for t in builder.tables
                    if t.name == 'MOV_FINACC_ACCRECORDS')
    bookings.add(ID=90, ACCOUNTINGID=90, ACCOUNTING_DATE='2024-12-31 00:00:00',
                 AMOUNTGROSS=914.67, ACCOUNTNO=4832, CONTRA_ACCOUNTNO=320,
                 ACCOUNTING_TEXT='Afa fuer Inventar', INVENTORYID=7)
    bookings.add(ID=91, ACCOUNTINGID=91, ACCOUNTING_DATE='2025-12-31 00:00:00',
                 AMOUNTGROSS=0.01, ACCOUNTNO=320, CONTRA_ACCOUNTNO=4832,
                 ACCOUNTING_TEXT='Afa fuer Inventar', INVENTORYID=7)
    path = builder.write(str(tmp_path / 'a.fdb'))

    data = read_wiso_database(path, today=today)
    assert data.memo_rows_skipped == skipped
    rows = [b for b in data.bookings if b.text == 'Afa fuer Inventar']
    assert len(rows) == kept                         # die aus 2024 immer, die aus 2025 ab ihrem Datum
    assert not any(b.future_depreciation for b in rows) and data.tax_rows_skipped == 0
    assert (rows[0].date, rows[0].after_disposal_year) == ('2024-12-31', False)                      # das Abgangsjahr selbst
    if kept == 2:
        later = rows[-1]
        assert (later.date, later.is_depreciation, later.inventory_id, later.after_disposal_year) == ('2025-12-31', True, 7, True)
        assert (later.depreciation_year, later.amount) == (2025, 0.01)
        assert (later.account, later.counter_account) == tuple(reversed((rows[0].account, rows[0].counter_account)))   # umgekehrte Richtung: Anlage an AfA


def test_standardrahmen_ergaenzt_fehlende_konten(tmp_path):
    """DB0 liefert Konten, die im Mandantenrahmen fehlen."""
    standard = FdbBuilder(page_size=16384)
    standard.table('BAS_FINACC_PLAN', [
        Column('ID', LONG, 4), Column('SKR04', LONG, 4),
        Column('BOOKINGYEAR', SHORT, 2), Column('ACCOUNTTEXT', TEXT, 40),
    ]).add(ID=9999, SKR04=7777, BOOKINGYEAR=2020, ACCOUNTTEXT='Nur im Standard')
    standard_path = standard.write(str(tmp_path / 'db0.fdb'))

    builder, bookings = _wiso_builder()
    bookings.add(ID=1, ACCOUNTINGID=1, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTGROSS=10.0, ACCOUNTNO=9999, CONTRA_ACCOUNTNO=1210)
    path = builder.write(str(tmp_path / 'db1.fdb'))

    data = read_wiso_database(path, standard_path, liquid_accounts={1810})
    assert data.bookings[0].account == 7777
    assert data.unmapped_accounts == {}


def test_mandantenrahmen_schlaegt_standardrahmen(tmp_path):
    """Bei Konflikt gilt der Mandant – er ist der gepflegte Stand."""
    standard = FdbBuilder(page_size=16384)
    standard.table('BAS_FINACC_PLAN', [
        Column('ID', LONG, 4), Column('SKR04', LONG, 4),
        Column('BOOKINGYEAR', SHORT, 2), Column('ACCOUNTTEXT', TEXT, 40),
    ]).add(ID=4980, SKR04=1111, BOOKINGYEAR=2020, ACCOUNTTEXT='Alt')
    standard_path = standard.write(str(tmp_path / 'db0.fdb'))

    builder, bookings = _wiso_builder()          # kennt 4980 → 6850, Jahr 2024
    bookings.add(ID=1, ACCOUNTINGID=1, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTGROSS=10.0, ACCOUNTNO=4980, CONTRA_ACCOUNTNO=1210)
    path = builder.write(str(tmp_path / 'db1.fdb'))

    data = read_wiso_database(path, standard_path, liquid_accounts={1810})
    assert data.bookings[0].account == 6850


def test_unterkonten_erben_die_umschluesselung_des_basiskontos(tmp_path):
    """Selbst angelegte Konten (je Fahrzeug, je Projekt) stehen nur in
    FINT_ACCOUNTS und nennen dort ihr Basiskonto."""
    builder, bookings = _wiso_builder()
    builder.table('FINT_ACCOUNTS', [
        Column('ID', LONG, 4), Column('ACCOUNTNO', LONG, 4),
        Column('BASEACCOUNTNO', LONG, 4), Column('ACCOUNTLABEL', TEXT, 40),
    ]).add(ID=1, ACCOUNTNO=4982, BASEACCOUNTNO=4980,
           ACCOUNTLABEL='Betriebsbedarf Projekt X')
    bookings.add(ID=1, ACCOUNTINGID=1, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTGROSS=10.0, ACCOUNTNO=4982, CONTRA_ACCOUNTNO=1210,
                 ACCOUNTING_TEXT='Unterkonto')
    path = builder.write(str(tmp_path / 'w.fdb'))

    data = read_wiso_database(path, liquid_accounts={1810})
    assert data.bookings[0].account == 6850          # geerbt von 4980
    assert data.unmapped_accounts == {}


def test_unterkonto_kette_wird_verfolgt(tmp_path):
    """Ein Basiskonto darf selbst ein Unterkonto sein."""
    builder, bookings = _wiso_builder()
    sub = builder.table('FINT_ACCOUNTS', [
        Column('ID', LONG, 4), Column('ACCOUNTNO', LONG, 4),
        Column('BASEACCOUNTNO', LONG, 4), Column('ACCOUNTLABEL', TEXT, 40),
    ])
    sub.add(ID=1, ACCOUNTNO=4982, BASEACCOUNTNO=4980, ACCOUNTLABEL='Stufe 1')
    sub.add(ID=2, ACCOUNTNO=4983, BASEACCOUNTNO=4982, ACCOUNTLABEL='Stufe 2')
    bookings.add(ID=1, ACCOUNTINGID=1, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTGROSS=10.0, ACCOUNTNO=4983, CONTRA_ACCOUNTNO=1210)
    path = builder.write(str(tmp_path / 'w.fdb'))
    assert read_wiso_database(path).bookings[0].account == 6850


def test_unbekanntes_konto_wird_mit_bezeichnung_gemeldet(tmp_path):
    """Ohne Basiskonto und ohne geprüfte Entsprechung bleibt es unaufgelöst –
    aber mit Klartext, damit der Nutzer entscheiden kann. Geraten wird nichts."""
    builder, bookings = _wiso_builder()
    builder.table('FINT_ACCOUNTS', [
        Column('ID', LONG, 4), Column('ACCOUNTNO', LONG, 4),
        Column('BASEACCOUNTNO', LONG, 4), Column('ACCOUNTLABEL', TEXT, 40),
    ]).add(ID=1, ACCOUNTNO=9111, BASEACCOUNTNO=None,
           ACCOUNTLABEL='Irgendein Sonderkonto')
    bookings.add(ID=1, ACCOUNTINGID=1, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTGROSS=10.0, ACCOUNTNO=9111, CONTRA_ACCOUNTNO=1210)
    path = builder.write(str(tmp_path / 'w.fdb'))

    data = read_wiso_database(path, liquid_accounts={1810})
    assert data.bookings[0].account is None
    assert data.unmapped_accounts == {9111: 1}
    assert data.unmapped_labels[9111] == 'Irgendein Sonderkonto'


def test_geprueft_nachgetragene_entsprechungen_greifen(tmp_path):
    """Bilanzkonten fehlen in WISOs Umschlüsselung; für sie steht die
    Entsprechung in KNOWN_EQUIVALENTS."""
    builder, bookings = _wiso_builder()
    for index, konto in enumerate((640, 986, 2150), start=1):
        bookings.add(ID=index, ACCOUNTINGID=index,
                     ACCOUNTING_DATE='2024-05-02 00:00:00',
                     AMOUNTGROSS=10.0, ACCOUNTNO=konto, CONTRA_ACCOUNTNO=1210)
    path = builder.write(str(tmp_path / 'w.fdb'))

    data = read_wiso_database(path, liquid_accounts={1810})
    assert [b.account for b in data.bookings] == [3160, 1940, 6880]
    assert data.unmapped_accounts == {}


def test_mandantenrahmen_schlaegt_die_nachgetragene_entsprechung(tmp_path):
    """Pflegt WISO das Konto selbst, gilt WISO – nicht die Nachtragsliste."""
    builder, bookings = _wiso_builder()
    chart = next(t for t in builder.tables if t.name == 'BAS_FINACC_PLAN')
    chart.add(ID=640, SKR04=3170, BOOKINGYEAR=2024,
              ACCOUNTTEXT='Vom Mandanten gepflegt')
    bookings.add(ID=1, ACCOUNTINGID=1, ACCOUNTING_DATE='2024-05-02 00:00:00',
                 AMOUNTGROSS=10.0, ACCOUNTNO=640, CONTRA_ACCOUNTNO=1210)
    path = builder.write(str(tmp_path / 'w.fdb'))

    assert read_wiso_database(path).bookings[0].account == 3170


def test_tabellenliste_ohne_systemtabellen(tmp_path):
    builder, _bookings = _wiso_builder()
    path = builder.write(str(tmp_path / 'w.fdb'))
    with WisoDatabase(path) as wiso:
        assert sorted(wiso.tables) == ['BAS_FINACC_PLAN', 'MOV_FINACC_ACCRECORDS']
