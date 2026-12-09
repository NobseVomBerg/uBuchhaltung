# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Angaben der Quelle im DATEV-Stapel (``BookingSources``, seit 2.12.0): Reihenfolge und Buchungstext.

* **``sort_for_stack``:** Ohne Quellen bleibt die Reihenfolge der Eingabe. Mit Quellen gilt ``(Datum, Zeitpunkt, Rang, Gruppe als Zahl,
  Satznummer)``; ein Zeitpunkt, der nicht die Form ``JJJJ-MM-TT hh:mm:ss`` hat oder an einem anderen Tag liegt, gilt nicht. Gruppe und
  Satznummer zählen nur als ganze Zahl (Gruppe höchstens 18 Ziffern), sonst 0.
* **Buchungstext:** Ein ``StackText``, dessen ``rstrip()`` dem Text des Satzes entspricht, steht samt Leerzeichen am Ende im Stapel
  (höchstens 60 Zeichen); jede andere Angabe lässt den Text des Satzes stehen. Jeder Satz einer Zahlung mit Privatanteil trägt
  seinen eigenen Text.
* **Handler:** Der Stapel folgt der Quelle, ``BookingExports`` hat je Satz eine Zeile.

Alle Werte (Beträge, Belegnummern, Konten, Texte) sind erfunden.
"""
import csv as _csv

import pytest

import server.handlers as handlers
import userctx
from export import datev
from tests.datev_helpers import confirmed_export
from tests.entry_form_helpers import execute, query
from tests.invoice_world import build_world
from tests.test_datev_private_share import _cost, _levy, _stack

_C_AMOUNT, _C_BU, _C_BELEG, _C_TEXT = 0, 8, 10, 13
DAY = '2026-03-10'
STAMP = '2026-03-10 09:00:00'
LATER = '2026-03-10 10:00:00'


def _row(number, day=DAY, group=None, text=None):
    """Ein Buchungstupel (24 Spalten) – nur mit den Feldern, die Reihenfolge und Text lesen."""
    row = [None] * 24
    row[0], row[1], row[8], row[9], row[11] = number, day, 1, 2, -10.0
    row[12], row[15], row[16], row[21] = 'EUR', text or f'Satz {number}', f'S-{number}', group
    return tuple(row)


def _ids(rows, sources):
    return [row[0] for row in datev.sort_for_stack(rows, sources)]


def _text(text, stack, number=1):
    """Spalte 13 des einen Satzes, wenn die Quelle ``stack`` nennt."""
    csv_bytes, _ids_ = datev.export_to_datev([_row(number, text=text)], {1: 6815, 2: 1800}, DAY, DAY, sources={number: (STAMP, 1, stack)})
    line = [line for line in csv_bytes.decode('cp1252').split('\r\n') if line][2]
    fields = next(_csv.reader([line], delimiter=';', quotechar='"'))
    assert len(fields) == 124
    return fields[_C_TEXT]


# ── sort_for_stack ───────────────────────────────────────────────────────────

@pytest.mark.parametrize('sources', [None, {}])
def test_without_sources_the_order_of_the_input_stays(sources):
    rows = [_row(3, '2026-03-12'), _row(1, DAY), _row(2, '2026-03-11')]
    assert _ids(rows, sources) == [3, 1, 2]


def test_the_input_is_not_changed_and_an_iterator_is_accepted():
    rows = [_row(2), _row(1)]
    assert _ids(iter(rows), {1: (STAMP, 1, None), 2: (LATER, 2, None)}) == [1, 2]
    assert [row[0] for row in rows] == [2, 1]


def test_the_time_of_the_source_beats_the_order_of_the_ids():
    rows = [_row(1), _row(2), _row(3)]
    sources = {1: (LATER, 5, None), 2: (STAMP, 6, None), 3: ('2026-03-10 09:30:00', 7, None)}
    assert _ids(rows, sources) == [2, 3, 1]


def test_the_date_of_the_booking_comes_before_the_time():
    rows = [_row(1, '2026-03-11'), _row(2, DAY)]
    sources = {1: ('2026-03-11 08:00:00', 1, None), 2: ('2026-03-10 23:00:00', 2, None)}
    assert _ids(rows, sources) == [2, 1]


def test_a_booking_without_a_source_stands_at_the_start_of_its_day_after_a_source_of_the_same_second():
    rows = [_row(1), _row(2), _row(3), _row(4, '2026-03-09')]
    sources = {1: (LATER, 1, None), 3: (DAY + ' 00:00:00', 2, None)}
    assert _ids(rows, sources) == [4, 3, 2, 1]


def test_bookings_without_a_source_keep_their_order():
    rows = [_row(5), _row(3), _row(4), _row(1, '2026-03-11'), _row(2, '2026-03-09')]
    assert _ids(rows, {9: (STAMP, 1, None)}) == [2, 5, 3, 4, 1]


def test_a_stamp_of_another_day_does_not_count():
    rows = [_row(1), _row(2)]
    assert _ids(rows, {1: ('2026-03-11 10:00:00', 1, None), 2: (STAMP, 2, None)}) == [1, 2]
    assert _ids(rows, {1: (LATER, 1, None), 2: (STAMP, 2, None)}) == [2, 1]


@pytest.mark.parametrize('stamp', ['2026-03-10T10:00:00', '2026-03-10 10:00', '2026-03-10 10:00:00.5', ' 2026-03-10 10:00:00', '2026-3-10 10:00:00',
                                   '10.03.2026 10:00:00', '', None, 5, 20260310100000, True, b'2026-03-10 10:00:00', ('2026-03-10 10:00:00',)])
def test_a_stamp_in_any_other_form_does_not_count(stamp):
    """Der Satz mit dem Zeitpunkt 10:00 stünde hinter dem Satz um 09:00 – gilt der Zeitpunkt nicht, bleibt es bei der Eingabe."""
    rows = [_row(1), _row(2)]
    assert _ids(rows, {1: (stamp, 1, None), 2: (STAMP, 2, None)}) == [1, 2]


def test_a_source_without_any_stamp_or_a_short_source_does_not_count():
    rows = [_row(1), _row(2), _row(3)]
    assert _ids(rows, {1: (), 2: (None,), 3: (STAMP,)}) == [1, 2, 3]
    assert _ids([_row(1), _row(2)], {1: (), 2: (STAMP,)}) == [1, 2]


def test_the_number_of_the_source_orders_a_second_in_common():
    rows = [_row(1), _row(2), _row(3)]
    assert _ids(rows, {1: (STAMP, 30, None), 2: (STAMP, 10, None), 3: (STAMP, 20, None)}) == [2, 3, 1]


def test_the_group_comes_before_the_number_so_that_a_process_stays_together():
    rows = [_row(1, group='7'), _row(2, group='5'), _row(3, group='7'), _row(4, group='5')]
    sources = {1: (STAMP, 1, None), 2: (STAMP, 9, None), 3: (STAMP, 3, None), 4: (STAMP, 4, None)}
    assert _ids(rows, sources) == [4, 2, 1, 3]


def test_the_group_is_read_as_a_number_without_its_margin():
    rows = [_row(1, group=' 10 '), _row(2, group='9')]
    sources = {1: (STAMP, 1, None), 2: (STAMP, 2, None)}
    assert _ids(rows, sources) == [2, 1]                       # 9 vor 10, nicht als Text


def test_a_group_of_18_digits_counts_and_one_of_more_does_not():
    rows = [_row(1, group='9' * 18), _row(2, group='3')]
    sources = {1: (STAMP, 1, None), 2: (STAMP, 2, None)}
    assert _ids(rows, sources) == [2, 1]
    rows = [_row(1, group='9' * 19), _row(2, group='3')]
    assert _ids(rows, sources) == [1, 2]                       # 0 vor 3


def test_a_group_of_5000_digits_throws_nothing_and_counts_as_0():
    rows = [_row(1, group='9' * 5000), _row(2, group='3')]
    sources = {1: (STAMP, 1, None), 2: (STAMP, 2, None)}
    assert _ids(rows, sources) == [1, 2]                       # 0 vor 3
    rows = [_row(1, group='1' + '0' * 4999), _row(2, group='3')]
    assert _ids(rows, sources) == [1, 2]


def test_a_group_of_18_digits_counts_as_a_number_against_a_smaller_one():
    rows = [_row(1, group='1' + '0' * 17), _row(2, group='9' * 17)]
    sources = {1: (STAMP, 1, None), 2: (STAMP, 2, None)}
    assert _ids(rows, sources) == [2, 1]                       # 99999999999999999 (17 Ziffern) vor 100000000000000000 (18 Ziffern)


@pytest.mark.parametrize('group', ['abc', '', '  ', '1.5', '-3', '1e3', '٣', '３', '0x10', '1 2', None])
def test_a_group_that_is_not_a_plain_number_counts_as_0(group):
    rows = [_row(2, group='3'), _row(1, group=group)]
    sources = {1: (STAMP, 9, None), 2: (STAMP, 1, None)}
    assert _ids(rows, sources) == [1, 2]


@pytest.mark.parametrize('number', [True, False, 'x', '5', 5.0, None])
def test_a_number_of_the_source_that_is_not_a_whole_number_counts_as_0(number):
    """Ein Wahrheitswert, Text oder eine Kommazahl zählt 0 (und steht vor der Nummer 1; ein ``True`` als 1 stünde hinter der Eingabe)."""
    rows = [_row(1), _row(2)]
    assert _ids(rows, {1: (STAMP, number, None), 2: (STAMP, 1, None)}) == [1, 2]
    assert _ids(rows, {1: (STAMP, 1, None), 2: (STAMP, number, None)}) == [2, 1]


def test_a_short_row_without_a_group_column_still_sorts():
    rows = [tuple(_row(2)[:17]), tuple(_row(1)[:17])]
    assert _ids(rows, {1: (STAMP, 1, None), 2: (LATER, 2, None)}) == [1, 2]


# ── Buchungstext ─────────────────────────────────────────────────────────────

def test_the_stack_text_with_the_blank_at_the_end_is_written_with_it():
    assert _text('Porto', 'Porto ') == 'Porto '


def test_a_stack_text_equal_to_the_text_is_written_as_it_is():
    assert _text('Porto', 'Porto') == 'Porto'


def test_the_stack_text_is_cut_to_60_characters():
    assert _text('x' * 70, 'x' * 70 + ' ') == 'x' * 60


def test_a_text_of_exactly_60_characters_loses_the_blank():
    assert _text('x' * 60, 'x' * 60 + ' ') == 'x' * 60


def test_a_text_of_59_characters_keeps_the_blank():
    assert _text('x' * 59, 'x' * 59 + ' ') == 'x' * 59 + ' '


@pytest.mark.parametrize('text, stack', [('Porto', 'Porto  '), ('Porto  Marke', 'Porto Marke '), ('Porto Marke', 'Porto  Marke'),
                                         ('Miete; Januar', 'Miete: Januar '), ('Kauf \x93Lampe\x94', 'Kauf \u201cLampe\u201d')],
                         ids=['zwei-Leerzeichen-am-Ende', 'Leerraum-im-Satz', 'Leerraum-im-Stapeltext', 'Semikolon', 'Anfuehrungszeichen'])
def test_a_stack_text_that_differs_only_the_way_the_source_writes_it_still_belongs_to_the_text(text, stack):
    """Leerraum, das Semikolon als Doppelpunkt und die Zeichen 0x80–0x9F als Windows-1252: So schreibt die Quelle den Text in den Stapel –
    der Text des Satzes ist derselbe, die Angabe gilt."""
    assert _text(text, stack) == stack


@pytest.mark.parametrize('stack', ['Anderer Text ', 'Porto  x', 'porto ', 'Port', '', ' ', 5, 5.0, None, True, b'Porto ', ['Porto ']])
def test_a_stack_text_that_does_not_belong_to_the_text_leaves_the_text_of_the_booking(stack):
    """Hat jemand den Text geändert (oder ist die Angabe keine Zeichenkette), gilt der Text des Satzes."""
    assert _text('Porto', stack) == 'Porto'


def test_a_control_character_at_the_end_of_the_stack_text_is_made_a_blank():
    assert _text('Porto', 'Porto\t') == 'Porto '               # rstrip() gleicht den Text, das Zeichen wird wie jedes Steuerzeichen zum Leerzeichen


def test_a_source_without_a_third_item_leaves_the_text():
    csv_bytes, _ids_ = datev.export_to_datev([_row(1, text='Porto')], {1: 6815, 2: 1800}, DAY, DAY, sources={1: (STAMP, 1)})
    line = [line for line in csv_bytes.decode('cp1252').split('\r\n') if line][2]
    assert next(_csv.reader([line], delimiter=';', quotechar='"'))[_C_TEXT] == 'Porto'


def test_a_booking_without_a_source_has_its_own_text_even_if_others_have_one():
    csv_bytes, _ids_ = datev.export_to_datev([_row(1, text='Porto'), _row(2, text='Marken')], {1: 6815, 2: 1800}, DAY, DAY,
                                             sources={2: (STAMP, 1, 'Marken ')})
    fields = [next(_csv.reader([line], delimiter=';', quotechar='"')) for line in csv_bytes.decode('cp1252').split('\r\n')[2:] if line]
    assert [f[_C_TEXT] for f in fields] == ['Porto', 'Marken ']


def test_each_row_of_a_payment_with_a_private_share_carries_its_own_text_with_the_blank():
    sources = {1: (STAMP, 1, 'Zahlung '), 2: (STAMP, 2, 'Wertabgabe ')}
    fields, _ids_ = _stack([_cost(text='Zahlung'), _levy(text='Wertabgabe')], sources=sources)
    assert [f[_C_TEXT] for f in fields] == ['Zahlung ', 'Wertabgabe ']
    fields, _ids_ = _stack([_cost(text='Zahlung'), _levy(text='Wertabgabe')])
    assert [f[_C_TEXT] for f in fields] == ['Zahlung', 'Wertabgabe']


def test_a_changed_text_of_the_expense_shows_as_the_text_of_the_booking():
    sources = {1: (STAMP, 1, 'Alter Text '), 2: (STAMP, 2, 'Wertabgabe ')}
    fields, _ids_ = _stack([_cost(text='Zahlung'), _levy(text='Wertabgabe')], sources=sources)
    assert [f[_C_TEXT] for f in fields] == ['Zahlung', 'Wertabgabe ']


# ── Handler ──────────────────────────────────────────────────────────────────

@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    userctx.set_user('anna')
    return build_world(tmp_db)


def _book(db, doc, text, amount=-10.0):
    return db.insert_booking(DAY, amount, coa_id=db.get_coa_id_by_account_number(6815), counter_coa_id=db.get_coa_id_by_account_number(1800),
                             tax_rate=0.19, text=text, document_number=doc, entry_form='purpose_first')


def _note(db, booking_id, stamp, row_id, text):
    execute(db, 'INSERT INTO BookingSources (Booking_ID, Stamp, SourceRow, StackText) VALUES (?, ?, ?, ?)', (booking_id, stamp, row_id, text))


def _handler_stack(db):
    result = confirmed_export(db, '2026-01-01', '2026-12-31')
    assert isinstance(result[0], bytes), result
    lines = [line for line in result[0].decode('cp1252').split('\r\n') if line][2:]
    return [next(_csv.reader([line], delimiter=';', quotechar='"')) for line in lines]


def test_the_handler_follows_the_time_of_the_source_and_the_text_of_the_stack(world):
    db = world.db
    first, second, third = _book(db, 'S-1', 'Porto'), _book(db, 'S-2', 'Marken'), _book(db, 'S-3', 'Papier')
    _note(db, first, LATER, 1, 'Porto ')
    _note(db, second, STAMP, 2, 'Marken ')

    fields = _handler_stack(db)

    assert [f[_C_BELEG] for f in fields] == ['S-3', 'S-2', 'S-1']       # ohne Quelle: Tagesanfang, davor
    assert [f[_C_TEXT] for f in fields] == ['Papier', 'Marken ', 'Porto ']
    assert sorted(row[0] for row in query(db, 'SELECT Booking_ID FROM BookingExports')) == sorted([first, second, third])
    assert len(query(db, 'SELECT Booking_ID FROM BookingExports')) == 3


def test_the_handler_keeps_the_order_of_the_ids_without_sources(world):
    db = world.db
    ids = [_book(db, f'S-{n}', f'Text {n}') for n in (1, 2, 3)]

    fields = _handler_stack(db)

    assert [f[_C_BELEG] for f in fields] == ['S-1', 'S-2', 'S-3']
    assert len(query(db, 'SELECT Booking_ID FROM BookingExports')) == len(ids)


def test_the_handler_ignores_a_source_of_another_day_and_a_changed_text(world):
    db = world.db
    first, second = _book(db, 'S-1', 'Porto'), _book(db, 'S-2', 'Marken')
    _note(db, first, '2026-03-11 10:00:00', 1, 'Porto ')
    _note(db, second, STAMP, 2, 'Anderer Text ')

    fields = _handler_stack(db)

    assert [f[_C_BELEG] for f in fields] == ['S-1', 'S-2']              # der Zeitpunkt von S-1 gilt nicht: Tagesanfang vor 09:00
    assert [f[_C_TEXT] for f in fields] == ['Porto ', 'Marken']         # der Text hängt nicht am Zeitpunkt: 'Porto ' gleicht dem Text, 'Anderer Text ' nicht
