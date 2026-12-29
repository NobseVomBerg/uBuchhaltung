# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Forderung einer Rechnung in der Buchungsliste (Seite *Buchungen*).

Beim Versenden einer Rechnung bucht die App die Forderung selbst („Debitoren an Wartekonto“, ein eigenständiger Satz). Die Liste zeigte
sie wie eine vollständig gebuchte Zahlung – grüner Haken „Buchung vollständig gebucht“ und ein grün gefärbter, positiver Betrag –,
obwohl niemand etwas gebucht hat und kein Geld eingegangen ist. Jetzt trägt sie das graue Abzeichen „Forderung“ (``RECEIVABLE_HINT`` als
Hinweistext) und einen ungefärbten Betrag; jede andere Zeile bleibt, wie sie war.

Eine Rechnung mit Steuersatz je Position (seit 2.7.0) bucht je Satz eine Forderungszeile – gleiche Beleg-Nr., gleicher Tag. Die Liste fasst solche
Sätze zu EINER aufklappbaren Gruppe zusammen („Split 2×“), und auch sie stand mit Haken und grünem Betrag da. Jetzt tragen die Gruppe, deren Sätze alle
Forderungen sind, und jede ihrer Kindzeilen das Abzeichen statt des Hakens und einen ungefärbten Betrag. Besteht eine Gruppe nur zum Teil aus Forderungen,
bleibt ihre Kopfzeile, wie sie war, und nur die Kindzeilen der Forderungen tragen das Abzeichen. Was unter einer Bankbewegung steht, bleibt unverändert: Eine
Forderung ist nie ihr Kind.

``Database.receivable_entry_ids`` sagt, welche Buchungen eine Forderung sind: dieselbe Bedingung wie überall (``receivable_condition``),
keine eigene Lesart. Die Liste fragt damit EINMAL für alle ihre eigenständigen Sätze (die Einzelzeilen und die Mitglieder der Gruppen).

Alle Namen, Nummern und Beträge sind erfundene Testwerte; ein „heute“ steht nie da (Stichtage sind feste Tage).
"""
import datetime
import hashlib
import re
from decimal import Decimal
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest

import db.matching as matching
from db import Database
from server import pages_transactions
from server.handlers import link_booking_to_invoice_capped
from server.pages_transactions import RECEIVABLE_HINT, REVERSAL_HINT, PageTransactions
from tests.dom_helpers import Dom, assert_same_structure, expanded
from tests.invoice_world import query_rows
from tests.shortcuts import receivable_booking
from tests.test_invoice_storno import USER, world   # noqa: F401  (``world`` ist die Fixture)
from tests.test_mixed_tax_locks import mixed_draft

FIRST_DAY, LAST_DAY = '2026-01-01', '2026-12-31'          # der Zeitraum der Liste
CHECKED_TITLE = 'Buchung vollständig gebucht'
CHECK_MARK = '✓'

# Die Spalten der Buchungstabelle
DATE, RECIPIENT, TEXT, AMOUNT, CURRENCY, TAX, ACCOUNT, SKR, DOCNR, ACTIONS = range(10)


def storno_today():
    """Der Tag, nach dem kein Stornodatum liegen darf – ein fester Tag, nie die Uhr."""
    return datetime.date(2026, 11, 21)


# ── Bestände, über Wege der App geschrieben ─────────────────────────────────────────────────────────────────────────

def _coa(db, number):
    return db.get_coa_id_by_account_number(number)


def _bank_account(db):
    db.insert_account('Probe-Giro', 'Ich', 'DE02', 'BIC', 'Bank', is_cash=0, skr_account=1800)
    return next(account[0] for account in db.fetch_accounts() if account[1] == 'Probe-Giro')


def _sent_invoice(db, number, gross=119.00, day='2026-03-02'):
    """Eine Rechnung, die über den Statuswechsel der App versendet wird – er bucht die Forderung. Returns ``(Rechnung, Forderung)``."""
    net = round(gross / 1.19, 2)
    invoice_id = db.insert_invoice({
        'invoice_number': number, 'invoice_date': day, 'payment_due_date': '2099-12-31',
        'seller_name': 'Vera Verkäufer', 'seller_company': 'Verkäufer GmbH',
        'buyer_name': 'Kim Käufer', 'buyer_company': 'Käufer AG', 'tax_rate': 0.19,
        'sum_net': net, 'tax_amount': round(gross - net, 2), 'sum_gross': gross, 'amount_due': gross, 'status': 'finalized'})
    change = db.set_invoice_status(invoice_id, 'sent', 'tester')
    assert change.ok, change.message
    receivable = receivable_booking(db, invoice_id)
    assert receivable is not None
    return invoice_id, receivable


def _paid(db, invoice_id, account, amount, day='2026-03-20'):
    """Die Zahlung einer Rechnung, wie die App sie zuordnet: Bankbewegung mit „Bank an Debitoren“ und „Wartekonto an Erlöskonto“ darunter."""
    bank = db.insert_booking(day, Decimal(amount), account_id=account, booking_type='bank', recipient_client='Käufer AG')
    ok, error = link_booking_to_invoice_capped(db, invoice_id, bank)
    assert ok, error
    return bank


def _expense(db, day='2026-03-05', amount='-35.70', number='VR-7', text='Büromaterial'):
    """Ein gewöhnlicher, kontierter Satz ohne Bankbewegung („Aufwand an Verrechnung“): eine eigene Zeile der Liste."""
    return db.insert_booking(day, Decimal(amount), coa_id=_coa(db, 6815), counter_coa_id=_coa(db, 1460), booking_type='entry',
                             document_number=number, recipient_client='Papier Peters', text=text)


def _income(db, day='2026-03-06', amount='42.00', number='VR-8', text='Bareinnahme'):
    return db.insert_booking(day, Decimal(amount), coa_id=_coa(db, 4400), counter_coa_id=_coa(db, 1460), booking_type='entry',
                             document_number=number, recipient_client='Tanja Tester', text=text)


def _loose(db, day='2026-03-08', amount='-5.00', text='Ohne Konto'):
    """Ein Satz ohne Konto: die Liste zeigt ihn ohne Abzeichen."""
    return db.insert_booking(day, Decimal(amount), booking_type='entry', recipient_client='Unbekannt', text=text)


def _group(db):
    """Zwei Sätze desselben Belegs am selben Tag ohne Bankbewegung: Die Liste fasst sie zu einer aufklappbaren Gruppe zusammen."""
    return [_expense(db, day='2026-03-09', amount=amount, number='VR-9', text=text)
            for amount, text in (('-10.00', 'Gruppe eins'), ('-20.00', 'Gruppe zwei'))]


def _plain_stock(db):
    """Ein kleiner Bestand ohne Rechnung: Einzelzeilen, eine Gruppe, eine Bankbewegung mit einem Satz darunter."""
    account = _bank_account(db)
    stock = SimpleNamespace(expense=_expense(db), income=_income(db), loose=_loose(db), group=_group(db))
    stock.bank = db.insert_booking('2026-03-12', Decimal('-25.00'), account_id=account, booking_type='bank', recipient_client='Papier Peters')
    stock.child = db.insert_booking('2026-03-12', Decimal('-25.00'), coa_id=_coa(db, 6815), counter_coa_id=_coa(db, 1800),
                                    booking_type='entry', parent_booking_id=stock.bank, document_number='VR-10', text='Porto')
    return stock


def _world(db):
    """Die Liste mit Forderungen: eine versendete, noch offene Rechnung; eine versendete und bezahlte (Forderung, Bankbewegung, zwei Sätze
    darunter); dazu gewöhnliche Einzelzeilen und eine Gruppe."""
    account = _bank_account(db)
    open_invoice, open_receivable = _sent_invoice(db, 'R26-0001')
    paid_invoice, paid_receivable = _sent_invoice(db, 'R26-0002', gross=238.00, day='2026-03-03')
    return SimpleNamespace(
        account=account, open_invoice=open_invoice, open_receivable=open_receivable,
        paid_invoice=paid_invoice, paid_receivable=paid_receivable, bank=_paid(db, paid_invoice, account, '238.00'),
        expense=_expense(db), income=_income(db), loose=_loose(db), group=_group(db))


# ── Die Tabelle, wie ein Browser sie liest ──────────────────────────────────────────────────────────────────────────

class _Badge:
    def __init__(self, attrs):
        self.classes, self.title, self.text = attrs.get('class'), attrs.get('title'), ''

    def key(self):
        return self.classes, self.title, self.text


class _Cell:
    def __init__(self, attrs):
        self.attrs, self.text, self.badges, self.anchors = attrs, '', [], []


class _Row:
    def __init__(self, attrs):
        self.attrs, self.cells = attrs, []

    @property
    def classes(self):
        return (self.attrs.get('class') or '').split()


class Table(HTMLParser):
    """Die Zeilen von ``#transactionsTable``: je Zeile ihre Attribute und Zellen, je Zelle Attribute, Text, Abzeichen (``span.badge``) und die
    Titel der Verweise – Entitäten aufgelöst, wie im Browser."""

    def __init__(self, page):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self._on = False
        self._row = self._cell = self._badge = None
        self.feed(expanded(page))
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'table':
            self._on = attrs.get('id') == 'transactionsTable'
        elif not self._on:
            return
        elif tag == 'tr':
            self._row = _Row(attrs)
            self.rows.append(self._row)
        elif tag in ('td', 'th') and self._row is not None:
            self._cell = _Cell(attrs)
            self._row.cells.append(self._cell)
        elif tag == 'span' and self._cell is not None and 'badge' in (attrs.get('class') or '').split():
            self._badge = _Badge(attrs)
            self._cell.badges.append(self._badge)
        elif tag == 'a' and self._cell is not None:
            self._cell.anchors.append(attrs.get('title'))

    def handle_endtag(self, tag):
        if tag == 'table':
            self._on = False
        elif tag == 'tr':
            self._row = self._cell = self._badge = None
        elif tag in ('td', 'th'):
            self._cell = self._badge = None
        elif tag == 'span':
            self._badge = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.text += data
        if self._badge is not None:
            self._badge.text += data

    def data_rows(self):
        return [row for row in self.rows if len(row.cells) == 10 and row.cells[0].text != 'Datum']

    def row(self, text):
        """Die eine Zeile, deren Spalte „Text“ genau so lautet."""
        found = [row for row in self.data_rows() if row.cells[TEXT].text == text]
        assert len(found) == 1, (text, len(found))
        return found[0]

    def row_of_group(self, group_id):
        found = [row for row in self.data_rows() if row.attrs.get('data-group-id') == group_id]
        assert len(found) == 1, (group_id, len(found))
        return found[0]


def _page(db):
    return PageTransactions(db, date_from=FIRST_DAY, date_to=LAST_DAY)


def _table(db):
    return Table(_page(db))


def _badges(row):
    """Die Abzeichen der Zeile in der Spalte „Aktionen“ als ``(Klassen, Titel, Text)``."""
    return [badge.key() for badge in row.cells[ACTIONS].badges]


def _groups(table):
    """Die Kopfzeilen der Gruppen aus eigenständigen Sätzen (Belege ohne Bankbewegung mit mehreren Sätzen), in der Reihenfolge der Seite."""
    return [row for row in table.data_rows() if 'group-row' in row.classes]


def _members(table, header):
    """Die Kindzeilen einer Gruppe oder einer Bankbewegung (``header``: ihre Kopfzeile)."""
    return [row for row in table.data_rows() if row.attrs.get('data-parent-group') == header.attrs['data-group-id']]


def _table_html(page):
    """Die Buchungstabelle im Wortlaut der Seite."""
    start = page.index("<table id='transactionsTable'>")
    return page[start:page.index('</table>', start) + len('</table>')]


def _row_html(page):
    """Die Datenzeilen der Buchungstabelle im Wortlaut (ohne Kopfzeile), jede Teilbuchung unter ihrer Zeile."""
    return re.findall(r'<tr.*?</tr>', _table_html(expanded(page)), re.S)[1:]


CHECKED = ('badge bg-green', CHECKED_TITLE, CHECK_MARK)
RECEIVABLE_BADGE = ('badge bg-gray', RECEIVABLE_HINT, 'Forderung')


# ── Database.receivable_entry_ids ───────────────────────────────────────────────────────────────────────────────────

def test_receivable_of_a_sent_invoice_is_a_receivable(tmp_db):
    _invoice_id, receivable = _sent_invoice(tmp_db, 'R26-0001')

    assert tmp_db.receivable_entry_ids([receivable]) == {receivable}


def test_other_bookings_are_not_receivables(tmp_db):
    """Gewöhnlicher Aufwand und Einnahme, Bankbewegung, die Sätze der Zahlung (auch „Bank an Debitoren“: 10000 im Haben) und eine ID, die es
    nicht gibt, sind keine Forderung – die Forderung der bezahlten Rechnung bleibt eine."""
    account = _bank_account(tmp_db)
    invoice_id, receivable = _sent_invoice(tmp_db, 'R26-0001')
    bank = _paid(tmp_db, invoice_id, account, '119.00')
    children = {child[0]: child for child in tmp_db.get_child_bookings_for_bank(bank)}
    payment = next(child_id for child_id, child in children.items() if child[2] == _coa(tmp_db, 10000))
    assert children[payment][1] == _coa(tmp_db, 1800)                   # „Bank an Debitoren“: 10000 steht im Haben
    transfer = next(child_id for child_id in children if child_id != payment)       # „Wartekonto an Erlöskonto“
    expense, income, loose = _expense(tmp_db), _income(tmp_db), _loose(tmp_db)
    # eine Bankzeile mit den Konten einer Forderung (so schreibt sie nur ein Eingriff von Hand): nur ein eigenständiger Satz zählt
    odd_bank = tmp_db.insert_booking('2026-03-21', Decimal('50.00'), coa_id=_coa(tmp_db, 10000), counter_coa_id=_coa(tmp_db, 4405),
                                     booking_type='bank')

    everything = [receivable, expense, income, loose, bank, payment, transfer, odd_bank, 999_999]

    assert tmp_db.receivable_entry_ids(everything) == {receivable}


def test_counter_booking_of_a_storno_invoice_is_a_receivable(tmp_db):
    """Die Gegenbuchung der Stornorechnung („Debitoren an Wartekonto“ mit negativem Betrag) ist die Forderung einer Gutschrift."""
    invoice_id, receivable = _sent_invoice(tmp_db, 'R26-0001', gross=59.50, day='2026-04-01')
    storno = tmp_db.cancel_invoice(invoice_id, '2026-04-10', 'tester', today=storno_today())
    assert storno.ok and storno.counter_booked, storno.message
    counter = receivable_booking(tmp_db, storno.storno_id)
    assert counter is not None and counter != receivable
    assert tmp_db.get_booking_by_id(counter)[11] < 0

    assert tmp_db.receivable_entry_ids([receivable, counter]) == {receivable, counter}


def test_no_ids_no_receivables(tmp_db):
    _sent_invoice(tmp_db, 'R26-0001')

    assert tmp_db.receivable_entry_ids([]) == set()
    assert tmp_db.receivable_entry_ids(iter(())) == set()             # die Liste übergibt einen Generator


def _three_receivables(db):
    """Zwei Forderungen von Rechnungen und die Gegenbuchung einer Stornorechnung – dazu ein gewöhnlicher Aufwand."""
    _first_invoice, first = _sent_invoice(db, 'R26-0001')
    second_invoice, second = _sent_invoice(db, 'R26-0002', gross=59.50, day='2026-04-01')
    storno = db.cancel_invoice(second_invoice, '2026-04-10', 'tester', today=storno_today())
    assert storno.ok, storno.message
    return first, second, receivable_booking(db, storno.storno_id), _expense(db)


class _SpyConnection:
    """Eine Verbindung, die festhält, wie viele Werte jede Abfrage über ``execute`` bekommt (die Bedingung der Forderung und die IDs)."""

    def __init__(self, conn, sizes):
        self._conn, self._sizes = conn, sizes

    def cursor(self):
        return self._conn.cursor()

    def execute(self, sql, params=()):
        self._sizes.append(len(params))
        return self._conn.execute(sql, params)

    def close(self):
        self._conn.close()


def test_more_ids_than_one_chunk(tmp_db, monkeypatch):
    """Mehr IDs als ``_ID_CHUNK``: SQLite begrenzt die Zahl der Werte je Abfrage – gefunden wird in jedem Stück, an jeder Stelle, und keine
    Abfrage bekommt mehr als ein Stück an IDs (unabhängig davon, wie viele Werte die SQLite-Version des Rechners zulässt)."""
    first, second, third, expense = _three_receivables(tmp_db)
    chunk = matching._ID_CHUNK
    ids = list(range(100_000, 100_000 + 2 * chunk + 5))               # IDs, die es nicht gibt
    ids[0], ids[chunk - 1], ids[chunk], ids[-1] = first, expense, second, third      # Anfang, Ende des ersten, Anfang des zweiten, letztes Stück
    assert len(ids) > 2 * chunk
    sizes = []
    real_connection = Database._get_connection
    monkeypatch.setattr(Database, '_get_connection', lambda self: _SpyConnection(real_connection(self), sizes))

    assert tmp_db.receivable_entry_ids(ids) == {first, second, third}

    condition = sizes[-1] - 5                                         # die Werte der Bedingung selbst; im letzten Stück stehen fünf IDs
    assert sizes == [condition + chunk, condition + chunk, condition + 5]


@pytest.mark.parametrize('chunk', [1, 2, 3, 7])
def test_chunk_borders(tmp_db, monkeypatch, chunk):
    """Mit kleinem Stück liegen die Forderungen an wechselnden Grenzen: Keine geht beim Aufteilen verloren."""
    first, second, third, expense = _three_receivables(tmp_db)
    monkeypatch.setattr(matching, '_ID_CHUNK', chunk)
    ids = [first, expense, 900_001, second, 900_002, 900_003, third, first]          # eine ID doppelt: sie zählt einmal

    assert tmp_db.receivable_entry_ids(ids) == {first, second, third}


# ── Die Liste ───────────────────────────────────────────────────────────────────────────────────────────────────────

def test_hint_wording():
    """Der Text am Abzeichen steht fest."""
    assert RECEIVABLE_HINT == ('Forderung an einen Kunden: kein Geldeingang und noch keine Einnahme. Bei einer Rechnung entsteht sie mit dem Versenden; '
                               'der Zahlungseingang wird später an der Rechnung zugeordnet.')


def test_receivable_row_shows_badge_and_plain_amount(tmp_db):
    """Nach dem Versenden steht die Forderung mit dem Abzeichen „Forderung“ da – kein Haken „Buchung vollständig gebucht“, kein Grün am
    Betrag. Alles andere der Zeile bleibt."""
    _world(tmp_db)
    page = _page(tmp_db)
    table = Table(page)
    row = table.row('Rechnung R26-0001 Käufer AG')

    assert _badges(row) == [('badge bg-gray', RECEIVABLE_HINT, 'Forderung')]
    assert CHECK_MARK not in row.cells[ACTIONS].text
    assert row.cells[AMOUNT].attrs == {}                                # kein style: nicht grün, nicht rot
    assert row.cells[AMOUNT].text == '119,00'
    assert [row.cells[column].text for column in (DATE, RECIPIENT, CURRENCY, TAX, SKR, DOCNR)] == \
        ['2026-03-02', 'Käufer AG', 'EUR', '19%', '10000', 'R26-0001']
    assert row.cells[ACTIONS].anchors == ['Bearbeiten', 'Löschen']      # Bearbeiten und Löschen bleiben
    assert row.classes == ['transaction-row']
    assert "<td>119,00</td>" in page
    grey = [badge for other in table.data_rows() for cell in other.cells for badge in cell.badges if 'bg-gray' in badge.classes]
    assert len(grey) == 2                                               # die beiden Forderungen der Liste, sonst nichts


def test_hint_is_masked(tmp_db, monkeypatch):
    """Der Hinweistext wird wie jeder Wert maskiert ausgegeben: Er bleibt der Wert des Attributs, nichts darin wird Markup oder Attribut."""
    _world(tmp_db)
    benign = _page(tmp_db)
    hostile = "x' onmouseover='alert(1)' data-x=\"y\" <b>&amp;"
    monkeypatch.setattr(pages_transactions, 'RECEIVABLE_HINT', hostile)

    page = _page(tmp_db)

    assert hostile not in page
    assert_same_structure(page, benign)
    badges = [attrs for tag, attrs in Dom(page).tags if tag == 'span' and attrs.get('class') == 'badge bg-gray']
    assert [attrs['title'] for attrs in badges] == [hostile, hostile]
    assert all(set(attrs) == {'class', 'title'} for attrs in badges)


def test_receivable_stays_a_receivable_after_payment(tmp_db):
    """Auch nach der Zahlung ist die Forderung eine Forderung; die Zahlung (Bankbewegung und ihre Sätze) bleibt, wie sie war: Dort ist
    Geld geflossen, der Betrag bleibt gefärbt."""
    world = _world(tmp_db)
    table = _table(tmp_db)

    paid = table.row('Rechnung R26-0002 Käufer AG')
    assert _badges(paid) == [('badge bg-gray', RECEIVABLE_HINT, 'Forderung')]
    assert paid.cells[AMOUNT].attrs == {}

    bank = table.row_of_group(f'b{world.bank}')                           # die Bankbewegung, mit ihren zwei Sätzen zusammengefasst
    assert [badge.text for badge in bank.cells[ACTIONS].badges] == [CHECK_MARK]
    assert bank.cells[ACTIONS].badges[0].title == 'Bank + Buchungssätze vollständig'
    assert bank.cells[AMOUNT].attrs == {'style': 'color:green'}
    children = [row for row in table.data_rows() if row.attrs.get('data-parent-group') == f'b{world.bank}']
    assert len(children) == 2
    for child in children:                                                # die Sätze der Zahlung: ✓ und Farbe wie bisher
        assert _badges(child) == [CHECKED]
        assert child.cells[AMOUNT].attrs == {'style': 'color:green'}


def test_ordinary_rows_keep_check_mark_and_colour(tmp_db):
    """Eine gewöhnliche kontierte Zeile neben der Forderung behält Haken und Farbe, ein Satz ohne Konto bleibt ohne Abzeichen."""
    _world(tmp_db)
    page = _page(tmp_db)
    table = Table(page)

    for text, color in (('Büromaterial', 'red'), ('Bareinnahme', 'green')):
        row = table.row(text)
        assert _badges(row) == [CHECKED]
        assert row.cells[AMOUNT].attrs == {'style': f'color:{color}'}
    loose = table.row('Ohne Konto')
    assert _badges(loose) == []
    assert loose.cells[AMOUNT].attrs == {'style': 'color:red'}
    # und so steht es im HTML, Zeichen für Zeichen
    assert "<td style='color:red'>-35,70</td>" in page
    assert f"<span class='badge bg-green' title='{CHECKED_TITLE}'>{CHECK_MARK}</span>" in page


def test_group_and_child_rows_are_unchanged_next_to_receivables(tmp_db):
    """Gruppen- und Kindzeilen (Belege ohne Bankbewegung mit mehreren Sätzen) bleiben, wie sie waren – auch in einer Liste mit Forderungen."""
    _world(tmp_db)
    table = _table(tmp_db)

    headers = [row for row in table.data_rows() if 'group-row' in row.classes]
    assert len(headers) == 1
    header = headers[0]
    assert _badges(header) == [CHECKED]
    assert header.cells[AMOUNT].attrs == {'style': 'color:red'}
    assert header.cells[SKR].badges[0].text == 'Split 2×'
    children = [row for row in table.data_rows() if row.attrs.get('data-parent-group') == header.attrs['data-group-id']]
    assert len(children) == 2
    for child in children:
        assert _badges(child) == [CHECKED]
        assert child.cells[AMOUNT].attrs == {'style': 'color:red'}
    assert [badge.text for row in table.data_rows() for badge in row.cells[ACTIONS].badges].count('Forderung') == 2     # nur die beiden Einzelzeilen


def test_storno_counter_booking_row_is_a_receivable_too(tmp_db):
    """Die Gegenbuchung der Stornorechnung ist dieselbe Art Satz (Forderung einer Gutschrift): Abzeichen statt Haken, Betrag ohne Farbe."""
    invoice_id, _receivable = _sent_invoice(tmp_db, 'R26-0001', gross=59.50, day='2026-04-01')
    storno = tmp_db.cancel_invoice(invoice_id, '2026-04-10', 'tester', today=storno_today())
    assert storno.ok and storno.counter_booked, storno.message

    counter = Table(_page(tmp_db)).row(f'Stornorechnung {storno.storno_number} Käufer AG')

    assert _badges(counter) == [('badge bg-gray', RECEIVABLE_HINT, 'Forderung')]
    assert counter.cells[AMOUNT].attrs == {}
    assert counter.cells[AMOUNT].text == '-59,50'


def test_list_asks_once_for_all_standalone_rows(tmp_db, monkeypatch):
    """EINE Abfrage je Seite, nicht je Zeile – mit den IDs der eigenständigen Sätze: der Einzelzeilen und der Mitglieder einer Gruppe, nie der
    Bankbewegung und ihrer Sätze (eine Forderung ist nie ihr Kind)."""
    world = _world(tmp_db)
    calls = []
    original = Database.receivable_entry_ids

    def counting(self, ids):
        ids = list(ids)
        calls.append(ids)
        return original(self, ids)

    monkeypatch.setattr(Database, 'receivable_entry_ids', counting)

    _page(tmp_db)

    assert len(calls) == 1
    assert sorted(calls[0]) == sorted([world.open_receivable, world.paid_receivable, world.expense, world.income, world.loose, *world.group])


def test_list_without_receivables_is_unchanged(tmp_db):
    """Ein kleiner Bestand ohne Rechnung: Kein Abzeichen „Forderung“, kein graues Abzeichen überhaupt, und jede kontierte Zeile hat ihren Haken
    – Einzelzeilen, die Zeilen der Gruppe, die Bankbewegung mit ihrem Satz."""
    stock = _plain_stock(tmp_db)
    page = _page(tmp_db)
    table = Table(page)
    start = page.index("<table id='transactionsTable'>")
    html = page[start:page.index('</table>', start)]

    assert 'Forderung' not in html and 'bg-gray' not in html
    posted = [row for row in table.data_rows() if row.cells[SKR].text.strip().isdigit()]
    assert len(posted) == 6              # Aufwand, Einnahme, die zwei Sätze der Gruppe, die Bankbewegung (mit Satz zusammengefasst) und dieser Satz
    for row in posted:
        assert [badge.text for badge in row.cells[ACTIONS].badges] == [CHECK_MARK], row.cells[TEXT].text
        assert 'style' in row.cells[AMOUNT].attrs
    assert [badge.title for badge in table.row_of_group(f'b{stock.bank}').cells[ACTIONS].badges] == ['Bank + Buchungssätze vollständig']
    assert _badges(table.row('Ohne Konto')) == []


# ── Was dieser Auftrag nicht anfasst: Einzelzeilen und alles unter einer Bankbewegung, Zeichen für Zeichen ────────────

# Die Tabelle von ``_world`` (Forderungen mit einem Satz, eine davon bezahlt, Einzelzeilen, eine Gruppe aus zwei Aufwandssätzen), am Stand 2.7.0 VOR dem
# Abzeichen für Gruppen aufgenommen: je Zeile als SHA-256, in der Reihenfolge der Seite. Ändert sich ein Zeichen, ist der Code zu ändern, nie diese Aufnahme.
WORLD_ROW_DIGESTS = [
    '6cba28e7402e0e2588b6f23325a817fb1bb851e07229258c45a2ae37cbe19362',    # die Bankbewegung der bezahlten Rechnung, „Split 2×“
    '15e3db3c2452e4fe88f82cb628979624fd8a5ea323e7a987eee2d55fe530f868',    #   ihr Satz „Bank an Debitoren“
    '5e7ecb0eb424d31b424b3a891ef63a2e3fd2bbb6a01bd19559d2e795de7bca8e',    #   ihr Satz „Wartekonto an Erlöskonto“
    '2d6baf29f267009f92fe459b180e7eca5fa17fe00de0b243eb933c349a7ec6a3',    # die Gruppe aus zwei Aufwandssätzen, „Split 2×“
    'ce8426f43a89db4c2d9e2894bd7649646cccb2cf81d76cc188cc6b3ea87702fd',    #   ihre beiden Sätze
    '4b299d0c628172abce291de1f42ae97a1ac12b57211ca2b33cc72aa8627c19dd',
    'ffa0b81ad66c1f1c0737c4594f1acc912d83b6d4d5b1e9d0bd0180927cac2f54',    # ein Satz ohne Konto
    'aeaf0cfbc0cf7713f1efb2b231a7b6cbb0b00cf30f96f1a38f05d2856bc85127',    # die Einnahme
    '298b4c4c59481d6cc6d86b5858e23b2659c50532e1be03d4a37cfd7780348d6d',    # der Aufwand
    '4daf39c8cea52ab20c6f34b02222da72113006947ffa148ea3476fae8517c19f',    # die Forderung der bezahlten Rechnung
    '3f289a0952711ce7aa63f6e6fd00328a422bd09b629f6aa7176030ccefa2026f',    # die Forderung der offenen Rechnung (unten, im Wortlaut)
]

# Die Zeile der offenen Forderung R26-0001 im Wortlaut – die Einzelzeile, die dem Abzeichen der Gruppe am nächsten liegt.
OPEN_RECEIVABLE_ROW = (
    "<tr class='transaction-row' data-account-id='' data-date='2026-03-02' data-contact-id='' data-currency='EUR' "
    "data-amount='119.0000' data-recipient='Käufer AG' data-text='Rechnung R26-0001 Käufer AG'>"
    "<td>2026-03-02</td><td title='Käufer AG'>Käufer AG</td>"
    "<td title='Rechnung R26-0001 Käufer AG'>Rechnung R26-0001 Käufer AG</td><td>119,00</td><td>EUR</td><td>19%</td>"
    "<td title=''></td><td>10000</td><td>R26-0001</td>"
    f"<td><span class='badge bg-gray' title='{RECEIVABLE_HINT}'>Forderung</span> "
    "<a href='javascript:void(0)' onclick='openEditForm(1)' class='action-icon' title='Bearbeiten'>&#9998;</a> "
    "<a href='javascript:void(0);' class='action-icon delete-icon' title='Löschen' "
    "onclick='appConfirmPost(\"/transactions/delete?id=1\", \"Buchung #1 wirklich löschen?\")'>&#128465;</a></td></tr>")


def _without_sides_title(row):
    """Die Zeile ohne den Hinweistext „Soll an Haben“ der Zelle „SKR“ (``pages_transactions.sides_title``): Die Schnappschüsse sind ohne ihn genommen,
    den Hinweis selbst prüft ``tests/test_list_sides_title.py``. Entfernt wird nur das ``title`` einer Zelle, die allein eine Kontonummer zeigt."""
    return re.sub(r"<td title='[^']* an [^']*'>(\d+)</td>", r'<td>\1</td>', row)


def _in_the_old_words(row):
    """Eine Zeile der Liste in den Worten der Schnappschüsse. Damals trug jede Zeile ihr Skript selbst (Aufklappen, Stift, Papierkorb) und sagte manches doppelt: den Text einer Zelle noch
    einmal als Hinweistext und für die Suche, Tag und Währung als Attribut. Heute steht das einmal da (``pages_transactions._row_start``, ``_cells``). Hier entsteht es wieder,
    allein aus dem, was die Zeile zeigt – ginge dabei eine Angabe verloren, stimmte die Prüfsumme nicht. Ohne den Papierkorb einer Bewegung mit mehreren Sätzen und ohne den Satz
    über die Zahlung in seiner Rückfrage: Beides kam nach den Schnappschüssen dazu (``tests/test_bookings_list.py``)."""
    head, cells = row.split('>', 1)
    texts = re.findall(r'<td[^>]*>(.*?)</td>', cells)
    whole = ' split-row' in head                                                                     # ein Klick irgendwo auf die Zeile klappt sie auf
    if head.startswith("<tr class='child-row'"):
        head += " style='display:none'"
    else:
        given = dict(re.findall(r" (data-[a-z-]+|title)='([^']*)'", head))
        group = given.get('data-group-id')
        head = (re.match(r"<tr class='[^']*", head).group(0).replace(' split-row', '') + "'" + (f" data-group-id='{group}'" if group else '')
                + f" data-account-id='{given['data-account-id']}' data-date='{texts[0]}' data-contact-id='' data-currency='{texts[4]}' data-amount='{given['data-amount']}'"
                + f" data-recipient='{given.get('data-recipient', texts[1])}' data-text='{given.get('data-text', texts[2])}'"
                + (f""" onclick='toggleGroup("{group}")' title='{given['title']}'""" if whole else ''))
        sign = f"<span class='split-toggle-icon' id='toggle-icon-{group}'"
        cells = cells.replace("<span class='split-toggle-icon' title='Buchungssatz ein-/ausblenden'>▶",
                              sign + f""" onclick='toggleGroup("{group}")' title='Buchungssatz ein-/ausblenden'>&#9654;""").replace("<span class='split-toggle-icon'", sign)
    parts = re.split(r'(?=<td)', cells)[1:]
    for index in (1, 2, 6, *([8] if whole else [])):
        parts[index] = f"<td title='{texts[index]}'>{texts[index]}</td>"
    cells = ''.join(parts)
    if whole:
        cells = re.sub(r" <a href='#' class='action-icon delete-icon' [^>]*>&#128465;</a>", '', cells)
        cells = re.sub(r"<a href='/transactions/edit\?id=(\d+)' (class='action-icon' title='[^']*')>", r"<a href='javascript:void(0)' \2 onclick='event.stopPropagation(); openEditForm(\1)'>", cells)
    cells = re.sub(r"<a href='/transactions/edit\?id=(\d+)' ", r"<a href='javascript:void(0)' onclick='openEditForm(\1)' ", cells)
    cells = re.sub(r"<a href='#' class='action-icon delete-icon' title='Löschen' data-id='(\d+)' data-ask='(Buchung #\d+ wirklich löschen\?)(?: Die ganze Zuordnung [^']*)?'>",
                   r"""<a href='javascript:void(0);' class='action-icon delete-icon' title='Löschen' onclick='appConfirmPost("/transactions/delete?id=\1", "\2")'>""", cells)
    return head + '>' + cells


def test_rows_of_a_world_with_one_rate_are_character_for_character_what_they_were(tmp_db):
    """Forderungen mit EINEM Satz, die Bankbewegung der bezahlten Rechnung mit ihren Sätzen, gewöhnliche Einzelzeilen und eine Gruppe aus Aufwand: Jede Zeile
    der Liste sagt dasselbe wie vor dem Abzeichen für Gruppen – die Einzelzeile der Forderung im Wortlaut, die übrigen als SHA-256. Verglichen wird in den Worten von damals
    (``_in_the_old_words``) und ohne den Hinweistext der Zelle „SKR“ (``_without_sides_title``); weicht sonst ein Zeichen ab, ist der Code zu ändern, nie der Schnappschuss."""
    _world(tmp_db)

    rows = [_in_the_old_words(_without_sides_title(row)) for row in _row_html(_page(tmp_db))]
    assert any(" an " in row for row in _row_html(_page(tmp_db)))           # der Hinweis steht wirklich da und wurde hier nur ausgeblendet

    assert len(rows) == len(WORLD_ROW_DIGESTS)
    assert rows[-1] == OPEN_RECEIVABLE_ROW
    for number, (row, digest) in enumerate(zip(rows, WORLD_ROW_DIGESTS)):
        assert hashlib.sha256(row.encode('utf-8')).hexdigest() == digest, f'Zeile {number}: {row}'


def test_receivable_shaped_child_of_a_bank_movement_is_left_as_it_was(tmp_db):
    """Eine Forderung ist nie Kind einer Bankbewegung. Steht dort trotzdem ein Satz mit den Konten einer Forderung (so schreibt ihn nur ein Eingriff von Hand),
    bleibt seine Zeile, wie sie war – Haken und Farbe –, auch wenn ``receivable_entry_ids`` ihn nach der Bedingung nennte."""
    account = _bank_account(tmp_db)
    _sent_invoice(tmp_db, 'R26-0001')                                      # eine echte Forderung, daneben
    bank = tmp_db.insert_booking('2026-03-20', Decimal('119.00'), account_id=account, booking_type='bank', recipient_client='Käufer AG')
    child = tmp_db.insert_booking('2026-03-20', Decimal('119.00'), coa_id=_coa(tmp_db, 10000), counter_coa_id=_coa(tmp_db, 4405),
                                  booking_type='entry', parent_booking_id=bank, document_number='R26-0001', text='Von Hand an die Bewegung gehängt')
    assert tmp_db.receivable_entry_ids([child]) == {child}                  # nach der Bedingung allein wäre er eine Forderung

    table = _table(tmp_db)

    (row,) = [row for row in table.data_rows() if row.attrs.get('data-parent-group') == f'b{bank}']
    assert row.cells[TEXT].text == 'Von Hand an die Bewegung gehängt'
    assert _badges(row) == [CHECKED]
    assert row.cells[AMOUNT].attrs == {'style': 'color:green'}
    assert [badge.text for other in table.data_rows() for badge in other.cells[ACTIONS].badges].count('Forderung') == 1       # nur die echte Forderung


# ── Rechnung mit Steuersatz je Position: die Gruppe der Forderungen ───────────────────────────────────────────────────

MIXED_NUMBER = 'M-100'                  # 19 % × 100,00 und 7 % × 50,00: Forderungen über 119,00 und 53,50, zusammen 172,50
MIXED_DAY = '2026-06-07'                # das Rechnungsdatum der Testwelt
MIXED_TEXT = 'Rechnung M-100 Malermeister Pinsel'


def _mixed_sent(w, number=MIXED_NUMBER):
    """Eine Rechnung mit zwei Steuersätzen, über den Statuswechsel der App versendet: Er bucht je Satz eine Forderungszeile (gleiche Beleg-Nr., gleicher Tag),
    die Liste fasst sie zu einer Gruppe zusammen. Returns die ID der Rechnung."""
    invoice_id = mixed_draft(w, number)
    change = w.db.set_invoice_status(invoice_id, 'sent', USER)
    assert change.ok, change.message
    return invoice_id


def test_group_of_receivables_shows_badge_and_plain_amount(world):
    """Die Forderungen einer Rechnung mit zwei Sätzen stehen als EINE Gruppe „Split 2×“ da – wie die einzelne Forderung ohne Haken „Buchung vollständig
    gebucht“, ohne gefärbten Betrag und ohne den grünen Hintergrund einer vollständig gebuchten Zeile; aufklappbar bleibt sie, die Summe bleibt. Jede
    Kindzeile trägt ebenso das Abzeichen statt des Hakens und einen ungefärbten Betrag, Bearbeiten und Löschen bleiben."""
    _mixed_sent(world)
    page = _page(world.db)
    table = Table(page)

    (group,) = _groups(table)
    assert _badges(group) == [RECEIVABLE_BADGE]
    assert CHECK_MARK not in group.cells[ACTIONS].text
    assert group.cells[AMOUNT].attrs == {}                                 # kein style: nicht grün, nicht rot
    assert group.cells[AMOUNT].text == '172,50'                            # die Summe bleibt
    assert group.cells[SKR].badges[0].text == 'Split 2×'
    assert group.classes == ['transaction-row', 'group-row', 'split-row']               # aufklappbar, aber kein ``row-ok``: Das grüne Hinterlegen hieße „vollständig gebucht“
    assert '▶' in group.cells[ACTIONS].text
    assert [group.cells[column].text for column in (DATE, RECIPIENT, TEXT, CURRENCY, DOCNR)] == \
        [MIXED_DAY, 'Malermeister Pinsel', MIXED_TEXT, 'EUR', MIXED_NUMBER]
    members = _members(table, group)
    assert sorted(member.cells[AMOUNT].text for member in members) == ['119,00', '53,50']
    for member in members:
        assert member.classes == ['child-row']
        assert _badges(member) == [RECEIVABLE_BADGE]
        assert CHECK_MARK not in member.cells[ACTIONS].text
        assert member.cells[AMOUNT].attrs == {}
        assert member.cells[ACTIONS].anchors == ['Bearbeiten', 'Löschen']
    html = _table_html(page)
    assert 'bg-green' not in html and CHECK_MARK not in html               # nirgends in der Tabelle ein Haken
    assert html.count(f"<span class='badge bg-gray' title='{RECEIVABLE_HINT}'>Forderung</span>") == 3       # die Gruppe und ihre beiden Sätze


def test_receivable_rows_in_a_group_carry_the_same_badge_as_a_single_row(world):
    """Die Kindzeile einer Forderung in der Gruppe und die Einzelzeile einer Forderung tragen dasselbe Abzeichen, denselben Betrag-Stil und dieselben
    Aktionen: dasselbe Element, derselbe Hinweistext – auch an der Kopfzeile der Gruppe."""
    _mixed_sent(world)
    _single_invoice, _single_receivable = _sent_invoice(world.db, 'R26-0001')
    table = _table(world.db)

    single = table.row('Rechnung R26-0001 Käufer AG')
    (group,) = _groups(table)
    for member in _members(table, group):
        assert _badges(member) == _badges(single) == [RECEIVABLE_BADGE]
        assert member.cells[AMOUNT].attrs == single.cells[AMOUNT].attrs == {}
        assert member.cells[ACTIONS].anchors == single.cells[ACTIONS].anchors
    assert _badges(group) == _badges(single)


def test_group_of_receivables_stays_a_receivable_group_after_payment_until_the_match_resolves_it(world):
    """Nach der vollen Zahlung bleibt die Gruppe der Forderungen eine Forderungsgruppe; die Zahlung steht unter ihrer Bankbewegung, dort Haken und Farbe wie
    bisher. Löst der Abgleich die Forderungen auf (``resolved``), stehen sie wie die einzelne Forderung gar nicht mehr in der Liste."""
    invoice_id = _mixed_sent(world)
    bank = _paid(world.db, invoice_id, world.bank, '172.50', day='2026-07-01')
    page = _page(world.db)
    table = Table(page)

    (group,) = _groups(table)
    assert _badges(group) == [RECEIVABLE_BADGE]
    assert group.cells[AMOUNT].attrs == {}
    assert [_badges(member) for member in _members(table, group)] == [[RECEIVABLE_BADGE]] * 2
    movement = table.row_of_group(f'b{bank}')                              # die Bankbewegung, mit ihren drei Sätzen zusammengefasst
    assert movement.cells[SKR].badges[0].text == 'Split 3×'
    assert _badges(movement) == [('badge bg-green', 'Bank + Buchungssätze vollständig', CHECK_MARK)]
    assert movement.cells[AMOUNT].attrs == {'style': 'color:green'}
    paid = _members(table, movement)
    assert len(paid) == 3
    for row in paid:                                                       # die Sätze der Zahlung: ✓ und Farbe wie bisher
        assert _badges(row) == [CHECKED]
        assert row.cells[AMOUNT].attrs == {'style': 'color:green'}
    before = _row_html(page)
    assert len(before) == 7                                                # die Bankbewegung und ihre drei Sätze, die Gruppe und ihre zwei Sätze

    assert world.db.link_bank_to_entries()['resolved'] == 2                # beide Forderungszeilen, gemeinsam
    after = _row_html(_page(world.db))

    assert after == before[:4]                      # es bleibt allein die Bankbewegung mit ihren drei Sätzen, Zeichen für Zeichen wie vorher
    assert 'Forderung' not in _table_html(_page(world.db))


@pytest.mark.parametrize('booked', [True, False], ids=['all booked', 'one without account'])
def test_group_with_a_member_that_is_no_receivable_keeps_its_header(tmp_db, booked):
    """Eine Forderung und ein anderer eigenständiger Satz mit derselben Beleg-Nr. am selben Tag (von Hand gebucht) ergeben eine gemischte Gruppe: Ihre Kopfzeile
    bleibt, wie sie war – Haken und grüner Hintergrund nur, wenn alle Sätze kontiert sind, der Betrag nach seinem Vorzeichen gefärbt. Nur die Kindzeile der
    Forderung trägt das Abzeichen statt des Hakens und einen ungefärbten Betrag."""
    _sent_invoice(tmp_db, 'R26-0001')                                      # die Forderung: 2026-03-02, Beleg-Nr. R26-0001
    if booked:
        _expense(tmp_db, day='2026-03-02', amount='-35.70', number='R26-0001', text='Von Hand zum selben Beleg')
    else:
        tmp_db.insert_booking('2026-03-02', Decimal('-5.00'), booking_type='entry', document_number='R26-0001', recipient_client='Unbekannt',
                              text='Von Hand ohne Konto')

    table = _table(tmp_db)

    (group,) = _groups(table)
    assert group.cells[SKR].badges[0].text == 'Split 2×'
    assert _badges(group) == ([CHECKED] if booked else [])
    assert group.classes == (['transaction-row', 'group-row', 'split-row', 'row-ok'] if booked else ['transaction-row', 'group-row', 'split-row'])
    assert group.cells[AMOUNT].attrs == {'style': 'color:green'}           # 119,00 − 35,70 bzw. − 5,00: positiv
    members = _members(table, group)
    assert len(members) == 2
    receivable = next(member for member in members if member.cells[SKR].text == '10000')
    other = next(member for member in members if member is not receivable)
    assert _badges(receivable) == [RECEIVABLE_BADGE]
    assert receivable.cells[AMOUNT].attrs == {} and receivable.cells[AMOUNT].text == '119,00'
    assert receivable.cells[ACTIONS].anchors == ['Bearbeiten', 'Löschen']
    assert _badges(other) == ([CHECKED] if booked else [])
    assert other.cells[AMOUNT].attrs == {'style': 'color:red'}


def test_counter_bookings_of_a_storno_invoice_with_two_rates_are_a_group_of_receivables_too(world):
    """Die Gegenbuchungen der Stornorechnung (je Satz eine, negativ) sind ebenfalls Forderungen: Auch sie stehen als Gruppe mit dem Abzeichen da, und die der
    stornierten Rechnung bleiben, was sie sind."""
    invoice_id = _mixed_sent(world)
    storno = world.db.cancel_invoice(invoice_id, '2026-07-01', USER, today=storno_today())
    assert storno.ok and storno.counter_booked, storno.message

    table = _table(world.db)

    groups = _groups(table)
    assert [group.cells[DOCNR].text for group in groups] == [storno.storno_number, MIXED_NUMBER]            # nach Datum, die jüngste zuerst
    assert [group.cells[AMOUNT].text for group in groups] == ['-172,50', '172,50']
    for group in groups:
        assert _badges(group) == [RECEIVABLE_BADGE]
        assert group.cells[AMOUNT].attrs == {}
        assert group.cells[SKR].badges[0].text == 'Split 2×'
        assert [_badges(member) for member in _members(table, group)] == [[RECEIVABLE_BADGE]] * 2
        assert all(member.cells[AMOUNT].attrs == {} for member in _members(table, group))


def test_hint_is_masked_on_group_and_child_rows(world, monkeypatch):
    """Der Hinweistext des Abzeichens wird auch an der Gruppe und an ihren Kindzeilen maskiert ausgegeben."""
    _mixed_sent(world)
    benign = _page(world.db)
    hostile = "x' onmouseover='alert(1)' data-x=\"y\" <b>&amp;"
    monkeypatch.setattr(pages_transactions, 'RECEIVABLE_HINT', hostile)

    page = _page(world.db)

    assert hostile not in page
    assert_same_structure(page, benign)
    badges = [attrs for tag, attrs in Dom(page).tags if tag == 'span' and attrs.get('class') == 'badge bg-gray']
    assert [attrs['title'] for attrs in badges] == [hostile] * 3             # die Gruppe und ihre beiden Sätze
    assert all(set(attrs) == {'class', 'title'} for attrs in badges)


def test_list_asks_the_connection_once_for_all_standalone_rows(world, monkeypatch):
    """Mit einem Hook an der Verbindung gezählt (``set_trace_callback``, nicht an einer Methode): EINE Abfrage nach den Forderungen je Seite – mit den IDs der
    Einzelzeile und der beiden Mitglieder der Gruppe, nie mit der Bankbewegung der Zahlung und ihren drei Sätzen."""
    invoice_id = _mixed_sent(world)
    bank = _paid(world.db, invoice_id, world.bank, '172.50', day='2026-07-01')
    expense = _expense(world.db)
    members = [row['ID'] for row in query_rows(
        world.db, "SELECT ID FROM Bookings WHERE DocumentNumber = ? AND BookingType = 'entry' AND ParentBooking_ID IS NULL ORDER BY ID", MIXED_NUMBER)]
    under_the_bank = [row['ID'] for row in query_rows(world.db, 'SELECT ID FROM Bookings WHERE ParentBooking_ID = ? ORDER BY ID', bank)]
    assert len(members) == 2 and len(under_the_bank) == 3
    statements = []
    real_connection = Database._get_connection

    def traced(self):
        conn = real_connection(self)
        conn.set_trace_callback(statements.append)                           # jede Anweisung, die SQLite ausführt, mit den eingesetzten Werten
        return conn

    monkeypatch.setattr(Database, '_get_connection', traced)

    _page(world.db)

    asks = [sql for sql in statements if 'credit_note.SumGross' in sql and re.search(r'AND ID IN \([\d,]+\)\s*$', sql)]
    assert len(asks) == 1
    asked = [int(booking_id) for booking_id in re.search(r'AND ID IN \(([\d,]+)\)\s*$', asks[0]).group(1).split(',')]
    assert sorted(asked) == sorted([*members, expense])


# ── Die Rücknahme einer Forderung: „4405 an 10000“ mit positivem Betrag und der Nummer einer Stornorechnung ─────────────

REVERSAL_DAY = '2026-04-12'            # ein anderer Tag als der der Gegenbuchung der App (2026-04-10): Die Sätze bilden keine gemeinsame Gruppe mit ihr
REVERSAL_BADGE = ('badge bg-gray', REVERSAL_HINT, 'Storno')


def _storno_invoice(db):
    """Eine versendete und stornierte Rechnung: Die Stornorechnung hat negatives Brutto und eine Nummer. Returns ``(Nummer, Gegenbuchung der App)``."""
    invoice_id, _receivable = _sent_invoice(db, 'R26-0001', gross=59.50, day='2026-04-01')
    storno = db.cancel_invoice(invoice_id, '2026-04-10', 'tester', today=storno_today())
    assert storno.ok and storno.counter_booked, storno.message
    assert _coa(db, 4405) is not None and _coa(db, 10000) is not None
    [row] = query_rows(db, 'SELECT SumGross FROM Invoices WHERE ID = ?', storno.storno_id)
    assert row['SumGross'] < 0
    assert storno.storno_number
    return storno.storno_number, receivable_booking(db, storno.storno_id)


def _reversal(db, number, amount='59.50', day=REVERSAL_DAY, text='Storno Probe', **kwargs):
    """Ein eigenständiger Satz „4405 an 10000“ – so bucht ein importierter Bestand eine Stornorechnung."""
    parts = dict(coa_id=_coa(db, 4405), counter_coa_id=_coa(db, 10000), booking_type='entry', document_number=number,
                 recipient_client='Käufer AG', text=text)
    parts.update(kwargs)
    return db.insert_booking(day, Decimal(amount), **parts)


def test_reversal_of_a_receivable_is_found_and_is_no_receivable(tmp_db):
    """„4405 an 10000“ mit positivem Betrag und der Nummer einer Rechnung mit negativem Brutto ist die Rücknahme einer Forderung – keine Forderung."""
    number, _counter = _storno_invoice(tmp_db)
    reversal = _reversal(tmp_db, number)

    assert tmp_db.receivable_reversal_ids([reversal]) == {reversal}
    assert reversal not in tmp_db.receivable_entry_ids([reversal])


def test_reversal_ids_ignore_every_other_booking(tmp_db):
    """Jede Abweichung für sich: gewöhnliche Rechnung, keine Beleg-Nr., Kind einer Bankbewegung, Zahlungskonto, negativer Betrag, die Gegenbuchung der App,
    Bankzeile – keine ist eine Rücknahme."""
    number, counter = _storno_invoice(tmp_db)
    _ordinary_invoice, _ordinary_receivable = _sent_invoice(tmp_db, 'R26-0002', gross=119.00, day='2026-05-02')
    account = _bank_account(tmp_db)
    bank = tmp_db.insert_booking('2026-04-12', Decimal('59.50'), account_id=account, booking_type='bank', recipient_client='Käufer AG')

    ordinary = _reversal(tmp_db, 'R26-0002')
    without_number = _reversal(tmp_db, None)
    child = _reversal(tmp_db, number, parent_booking_id=bank)
    payment_account = _reversal(tmp_db, number, coa_id=_coa(tmp_db, 1800))
    negative = _reversal(tmp_db, number, amount='-59.50')
    bank_row = _reversal(tmp_db, number, booking_type='bank')
    everything = [ordinary, without_number, child, payment_account, negative, counter, bank_row, bank]

    assert tmp_db.receivable_reversal_ids(everything) == set()
    assert negative in tmp_db.receivable_entry_ids([negative])             # „4405 an 10000“ negativ ist nach der Bedingung eine Forderung
    assert counter in tmp_db.receivable_entry_ids([counter])               # die Gegenbuchung der App („10000 an 4405“, negativ) ebenso
    assert tmp_db.get_booking_by_id(counter)[11] < 0


def test_no_ids_no_reversals(tmp_db):
    _storno_invoice(tmp_db)

    assert tmp_db.receivable_reversal_ids([]) == set()
    assert tmp_db.receivable_reversal_ids(iter(())) == set()           # die Liste übergibt einen Generator


def test_reversal_hint_wording_and_brand_free():
    """Der Text am Abzeichen „Storno“ steht fest und nennt keinen Marken- oder Produktnamen."""
    assert REVERSAL_HINT == ('Stornorechnung oder Gutschrift: Sie nimmt die Forderung an den Kunden zurück – kein Geldabgang und keine Ausgabe. Gebucht ist die '
                             'Umbuchung mit positivem Betrag; die Liste zeigt ihn mit Minuszeichen.')
    assert not re.search(r'wiso|datev|lexware|sevdesk|buhl', REVERSAL_HINT, re.I)


def test_reversal_row_shows_storno_badge_and_a_minus_sign(tmp_db):
    """Die Rücknahme steht mit dem Abzeichen „Storno“ da – kein Haken, keine Farbe am Betrag, der Betrag mit Minuszeichen; gebucht bleibt er positiv
    (``data-amount``). Die Gegenbuchung der App daneben behält ihr Abzeichen „Forderung“."""
    number, _counter = _storno_invoice(tmp_db)
    _reversal(tmp_db, number)
    page = _page(tmp_db)
    table = Table(page)

    row = table.row('Storno Probe')

    assert _badges(row) == [REVERSAL_BADGE]
    assert CHECK_MARK not in row.cells[ACTIONS].text
    assert row.cells[AMOUNT].attrs == {}                                # kein style: nicht grün, nicht rot
    assert row.cells[AMOUNT].text == '-59,50'
    assert row.attrs['data-amount'] == '59.5000'                        # gebucht bleibt der Betrag positiv
    assert row.classes == ['transaction-row']
    [html] = [html for html in _row_html(page) if 'Storno Probe' in html]
    assert 'bg-green' not in html and 'color:' not in html
    assert f"<span class='badge bg-gray' title='{REVERSAL_HINT}'>Storno</span>" in html
    counter = table.row(f'Stornorechnung {number} Käufer AG')
    assert _badges(counter) == [RECEIVABLE_BADGE]


def test_group_of_reversals_shows_storno_badge_and_minus_sums(tmp_db):
    """Zwei Rücknahmen derselben Stornorechnung am selben Tag stehen als Gruppe da: Kopfzeile mit „Storno“, ohne ``row-ok``, die Summe mit Minuszeichen;
    beide Kindzeilen mit „Storno“, ohne Farbe, mit Minuszeichen."""
    number, _counter = _storno_invoice(tmp_db)
    _reversal(tmp_db, number, amount='30.00', text='Storno eins')
    _reversal(tmp_db, number, amount='29.50', text='Storno zwei')
    table = _table(tmp_db)

    (group,) = [row for row in _groups(table) if row.cells[DOCNR].text == number]

    assert _badges(group) == [REVERSAL_BADGE]
    assert group.classes == ['transaction-row', 'group-row', 'split-row']              # kein ``row-ok``
    assert group.cells[AMOUNT].attrs == {}
    assert group.cells[AMOUNT].text == '-59,50'
    assert group.cells[SKR].badges[0].text == 'Split 2×'
    members = _members(table, group)
    assert sorted(member.cells[AMOUNT].text for member in members) == ['-29,50', '-30,00']
    for member in members:
        assert _badges(member) == [REVERSAL_BADGE]
        assert member.cells[AMOUNT].attrs == {}
        assert CHECK_MARK not in member.cells[ACTIONS].text


def test_mixed_group_with_a_reversal_keeps_its_header(tmp_db):
    """Eine Rücknahme und ein gewöhnlicher Satz derselben Beleg-Nr. am selben Tag: Die Kopfzeile bleibt, wie sie war (kein „Storno“); nur die Kindzeile der
    Rücknahme trägt das Abzeichen und den Betrag mit Minuszeichen."""
    number, _counter = _storno_invoice(tmp_db)
    _reversal(tmp_db, number, amount='59.50', text='Storno Probe')
    _expense(tmp_db, day=REVERSAL_DAY, amount='-35.70', number=number, text='Von Hand zum selben Beleg')
    table = _table(tmp_db)

    (group,) = [row for row in _groups(table) if row.cells[DOCNR].text == number]

    assert 'Storno' not in [badge.text for badge in group.cells[ACTIONS].badges]
    assert _badges(group) == [CHECKED]
    members = _members(table, group)
    assert len(members) == 2
    reversal = next(member for member in members if member.cells[TEXT].text == 'Storno Probe')
    other = next(member for member in members if member is not reversal)
    assert _badges(reversal) == [REVERSAL_BADGE]
    assert reversal.cells[AMOUNT].attrs == {} and reversal.cells[AMOUNT].text == '-59,50'
    assert _badges(other) == [CHECKED]
    assert other.cells[AMOUNT].attrs == {'style': 'color:red'}


def test_reversal_hint_is_masked(tmp_db, monkeypatch):
    """Der Hinweistext des Abzeichens „Storno“ wird maskiert ausgegeben – an der Einzelzeile, an der Gruppe und an ihren Kindzeilen."""
    number, _counter = _storno_invoice(tmp_db)
    _reversal(tmp_db, number, text='Storno Einzel', day='2026-04-13')
    _reversal(tmp_db, number, amount='30.00', text='Storno eins')
    _reversal(tmp_db, number, amount='29.50', text='Storno zwei')
    benign = _page(tmp_db)
    hostile = "x' onmouseover='alert(1)' data-x=\"y\" <b>&amp;"
    monkeypatch.setattr(pages_transactions, 'REVERSAL_HINT', hostile)

    page = _page(tmp_db)

    assert hostile not in page
    assert_same_structure(page, benign)
    badges = [attrs for tag, attrs in Dom(page).tags if tag == 'span' and attrs.get('class') == 'badge bg-gray' and attrs.get('title') == hostile]
    assert len(badges) == 4                                                # Einzelzeile, Gruppe und ihre beiden Sätze
    assert all(set(attrs) == {'class', 'title'} for attrs in badges)


# ── Die Rücknahme unter der Bankbewegung mit derselben Beleg-Nr. (``attach_reversals``, nur Anzeige) ─────────────────────

def _entry(booking_id, number, day=REVERSAL_DAY):
    """Eine Buchung mit 23 Feldern wie aus ``fetch_bookings_grouped``: Index 0 die ID, 1 das Datum, 16 die Beleg-Nr."""
    booking = [None] * 23
    booking[0], booking[1], booking[16] = booking_id, day, number
    return booking


def _normal(booking_id, number, day=REVERSAL_DAY):
    return {'type': 'normal', 'date': day, 'booking': _entry(booking_id, number, day)}


def _bank_item(booking_id, *child_numbers, day=REVERSAL_DAY):
    """Eine Bankbewegung mit ihren Kindern; gleich danach folgen die Kindzeilen in der flachen Liste. Returns ``(Eintrag, [Eintrag, Kinder…])``."""
    children = [{'type': 'child', 'group_id': f'b{booking_id}', 'date': day, 'booking': _entry(booking_id * 100 + number, child_number, day)}
                for number, child_number in enumerate(child_numbers, 1)]
    item = {'type': 'bank', 'date': day, 'booking': _entry(booking_id, None, day), 'children': children, 'linked': bool(children)}
    return item, [item, *children]


def _group_item(group_id, members, day=REVERSAL_DAY):
    """Eine Gruppe eigenständiger Sätze (``members``: Buchungen) mit ihren Kindzeilen. Returns ``(Eintrag, [Eintrag, Kinder…])``."""
    children = [{'type': 'child', 'group_id': group_id, 'date': day, 'booking': booking} for booking in members]
    item = {'type': 'group', 'group_id': group_id, 'date': day, 'booking': members[0], 'children': children}
    return item, [item, *children]


def _ids(items):
    return [item['booking'][0] for item in items]


def test_attach_without_reversal_ids_returns_the_same_list():
    bank, rows = _bank_item(1, 'X')
    items = [*rows, _normal(2, 'X')]

    assert pages_transactions.attach_reversals(items, set()) is items
    assert pages_transactions.attach_reversals(items, frozenset()) is items


def test_attach_puts_the_reversal_under_the_one_bank_movement_with_its_number():
    bank, rows = _bank_item(1, 'X')
    reversal = _normal(2, 'X')
    items = [reversal, *rows]
    snapshot = list(items)

    result = pages_transactions.attach_reversals(items, {2})

    assert _ids(result) == [1, 101, 2]                                      # die Bewegung, ihr Kind, dann die Rücknahme als weitere Kindzeile
    assert result[0]['type'] == 'bank' and result[0]['attached'] == [reversal['booking']]
    assert result[0]['children'] == bank['children']                        # die eigenen Kinder bleiben getrennt von den angehängten
    assert result[1] is bank['children'][0]
    assert result[2] == {'type': 'child', 'group_id': 'b1', 'date': REVERSAL_DAY, 'booking': reversal['booking']}
    assert items == snapshot and all(a is b for a, b in zip(items, snapshot))      # die ursprüngliche Liste bleibt, wie sie war
    assert 'attached' not in bank                                           # und das ursprüngliche Eintrag der Bewegung auch


def test_attach_leaves_the_reversal_alone_when_two_movements_carry_the_number():
    _first, first_rows = _bank_item(1, 'X')
    _second, second_rows = _bank_item(3, 'X')
    items = [_normal(2, 'X'), *first_rows, *second_rows]

    result = pages_transactions.attach_reversals(items, {2})

    assert result == items and all('attached' not in item for item in result)


def test_attach_leaves_the_reversal_alone_when_no_movement_carries_the_number():
    _bank, rows = _bank_item(1, 'Y')
    items = [_normal(2, 'X'), *rows]

    result = pages_transactions.attach_reversals(items, {2})

    assert result == items and all('attached' not in item for item in result)


@pytest.mark.parametrize('number', ['', None, '   '], ids=['empty', 'none', 'blank'])
def test_attach_leaves_a_reversal_without_a_number_alone(number):
    _bank, rows = _bank_item(1, 'X', '')
    items = [_normal(2, number), *rows]

    result = pages_transactions.attach_reversals(items, {2})

    assert result == items and all('attached' not in item for item in result)


def test_attach_moves_a_group_of_reversals_with_its_header_and_rows():
    _bank, rows = _bank_item(1, 'X')
    members = [_entry(10, 'X'), _entry(11, 'X')]
    group, group_rows = _group_item('g1', members)
    items = [*group_rows, *rows]

    result = pages_transactions.attach_reversals(items, {10, 11})

    assert [item['type'] for item in result] == ['bank', 'child', 'child', 'child']          # Kopf und Kindzeilen der Gruppe stehen nicht mehr für sich
    assert _ids(result) == [1, 101, 10, 11]                                  # Reihenfolge wie in der Gruppe
    assert result[0]['attached'] == members
    assert [item['group_id'] for item in result[1:]] == ['b1'] * 3


def test_attach_leaves_a_mixed_group_alone():
    _bank, rows = _bank_item(1, 'X')
    group, group_rows = _group_item('g1', [_entry(10, 'X'), _entry(11, 'X')])
    items = [*group_rows, *rows]

    result = pages_transactions.attach_reversals(items, {10})                  # nur einer der beiden Sätze ist eine Rücknahme

    assert result == items and all('attached' not in item for item in result)


def test_attach_reads_the_number_without_blanks_at_the_border():
    _bank, rows = _bank_item(1, ' X ')
    reversal = _normal(2, 'X')

    result = pages_transactions.attach_reversals([reversal, *rows], {2})

    assert _ids(result) == [1, 101, 2] and result[0]['attached'] == [reversal['booking']]
    _bank, rows = _bank_item(1, 'X')
    result = pages_transactions.attach_reversals([_normal(2, ' X '), *rows], {2})
    assert _ids(result) == [1, 101, 2]


def test_attach_keeps_a_normal_row_that_is_no_reversal_even_with_a_matching_number():
    _bank, rows = _bank_item(1, 'X')
    other, reversal = _normal(2, 'X'), _normal(3, 'X')
    items = [other, reversal, *rows]

    result = pages_transactions.attach_reversals(items, {3})

    assert _ids(result) == [2, 1, 101, 3]                                   # nur die Rücknahme wandert; der gewöhnliche Satz bleibt für sich
    assert result[0] is other and 'attached' not in other


# ── In der Liste ────────────────────────────────────────────────────────────────────────────────────────────────────

def _bank_with_child(db, number, day=REVERSAL_DAY):
    """Eine Bankbewegung über -59,50 mit einem kontierten Satz darunter, der die Beleg-Nr. trägt (vollständig gebucht). Returns die ID der Bewegung."""
    account = _bank_account(db)
    bank = db.insert_booking(day, Decimal('-59.50'), account_id=account, booking_type='bank', recipient_client='Papier Peters', text='Bank Probe')
    db.insert_booking(day, Decimal('-59.50'), coa_id=_coa(db, 6815), counter_coa_id=_coa(db, 1800), booking_type='entry', parent_booking_id=bank,
                      document_number=number, text='Satz der Bewegung')
    return bank


def test_reversal_stands_under_the_bank_movement_with_the_same_number(tmp_db):
    """Die Rücknahme steht nicht mehr für sich, sondern als weitere Kindzeile unter der Bankbewegung mit derselben Beleg-Nr.: mit „Storno“ und
    Minuszeichen. Der Zähler der Bewegung nennt sie mit, ihr Status bleibt, und gespeichert ändert sich nichts."""
    number, _counter = _storno_invoice(tmp_db)
    bank = _bank_with_child(tmp_db, number)
    before = Table(_page(tmp_db)).row('Bank Probe')
    assert [badge.text for badge in before.cells[ACTIONS].badges] == [CHECK_MARK]          # vollständig gebucht, ohne Split
    reversal = _reversal(tmp_db, number)

    table = _table(tmp_db)

    header = table.row_of_group(f'b{bank}')
    assert header.cells[SKR].badges[0].text == 'Split 2×'                         # ein eigener Satz und die angehängte Rücknahme
    assert _badges(header) == _badges(before)                                    # Status wie ohne die Rücknahme
    members = _members(table, header)
    assert [member.cells[TEXT].text for member in members] == ['Satz der Bewegung', 'Storno Probe']
    assert _badges(members[1]) == [REVERSAL_BADGE]
    assert members[1].cells[AMOUNT].text == '-59,50' and members[1].cells[AMOUNT].attrs == {}
    standing_alone = [row for row in table.data_rows() if row.cells[TEXT].text == 'Storno Probe' and not row.attrs.get('data-parent-group')]
    assert standing_alone == []                                                  # keine für sich stehende Zeile mit „Storno“
    assert [row['ParentBooking_ID'] for row in query_rows(tmp_db, 'SELECT ParentBooking_ID FROM Bookings WHERE ID = ?', reversal)] == [None]


def test_reversal_stays_alone_when_the_movement_is_outside_the_period(tmp_db):
    """Liegt die Bankbewegung außerhalb des Zeitraums der Liste, steht die Rücknahme weiter für sich – mit „Storno“."""
    number, _counter = _storno_invoice(tmp_db)
    bank = _bank_with_child(tmp_db, number, day='2025-12-30')
    _reversal(tmp_db, number)

    table = _table(tmp_db)

    row = table.row('Storno Probe')
    assert _badges(row) == [REVERSAL_BADGE]
    assert not row.attrs.get('data-parent-group')
    assert [header for header in table.data_rows() if header.attrs.get('data-group-id') == f'b{bank}'] == []
