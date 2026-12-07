# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Auto-Abgleich über die Beleg-Nr. (Stufe 4 von ``link_bank_to_entries``): Passen nach Datum und Wirkung mehrere Sätze zu einer
Bankbewegung, entscheidet ihre Beleg-Nr. nur für den EINEN Satz, der dieselbe Nummer trägt – als ganze Nummer, nie als Stück einer
längeren – und nur, wenn das sicher ist: Er trägt sie genau so, oder kein anderer passender Satz trägt eine ähnliche Nummer. Eine
ähnliche Nummer ist ein anderer Beleg: Dann entscheidet diese Stufe nichts (die übrigen Stufen des Abgleichs lesen die Nummer nicht).

Beträge und Nummern sind erfunden.
"""
from decimal import Decimal

import pytest

from db.matching import MAX_COMPARED_NUMBER_LENGTH, same_document_number, similar_document_number
from tests.entry_form_helpers import bank_account, coa, query

DAY = '2026-03-04'


@pytest.fixture
def giro(tmp_db):
    bank_account(tmp_db, 'Giro', 1800)
    return next(a[0] for a in tmp_db.fetch_accounts() if a[1] == 'Giro')


def movement(db, giro, number, amount='-119'):
    return db.insert_booking(DAY, Decimal(amount), account_id=giro, booking_type='bank', text='Bewegung', document_number=number)


def entry(db, number, amount='-119', text='Satz'):
    """Ein freier Ausgabensatz (Aufwand an Girokonto) mit seiner Beleg-Nr."""
    return db.insert_booking(DAY, Decimal(amount), coa_id=coa(db, 6325), counter_coa_id=coa(db, 1800), booking_type='entry', text=text,
                             document_number=number)


def children(db, bank):
    return [row[0] for row in query(db, 'SELECT ID FROM Bookings WHERE ParentBooking_ID = ? ORDER BY ID', (bank,))]


@pytest.mark.parametrize('left, right', [
    ('26B100', '26B100'), (' 26B100 ', '26B100'), ('26B100', 'RE-26B100'), ('26B100', '26B100/2'), ('26B100', 'RE 26B100 vom 4.3.'),
    ('RE-26B100', '26B100'), ('4711', 'ER.4711'), ('A-1', 'A-1_B'), ('26B100', '26B1000 und 26B100'),
])
def test_the_same_number_alone_or_as_a_whole_part_names_the_same_receipt(left, right):
    assert same_document_number(left, right) and same_document_number(right, left)


@pytest.mark.parametrize('left, right', [
    ('26B100', '26B1000'), ('26B100', '126B100'), ('A999', '99A999'), ('4711', '14711'), ('4711', '47110'), ('26B100', '26b100'),
    ('26B100', 'X77'), ('', '26B100'), ('26B100', ''), (None, '26B100'), ('26B100', None), ('', ''), (' ', ' '), ('1', '11'),
    ('4711', 'ER4711'), ('26B100', '26B100A'), ('4711', 'ER4711ß'), ('4711', 'Ä4711'),       # ein Buchstabe grenzt nicht ab, auch kein Umlaut
    ('26B100', '26B100\u200b0'), ('4711', '4711\u0301'),                                     # ein unsichtbares Zeichen und ein Akzent auch nicht
    ('-', '-'), ('-', 'A-1'), ('/', 'RE/4711'), ('--', '--'),                                 # ohne Buchstabe oder Ziffer: keine Nummer
])
def test_a_similar_number_or_no_number_names_no_common_receipt(left, right):
    assert not same_document_number(left, right) and not same_document_number(right, left)


def test_among_several_fitting_rows_the_one_with_the_number_of_the_movement_is_linked(tmp_db, giro):
    wanted = entry(tmp_db, '26B100', text='Satz A')
    entry(tmp_db, 'X77', text='Satz B')
    bank = movement(tmp_db, giro, '26B100')
    assert tmp_db.link_bank_to_entries()['linked'] == 1 and children(tmp_db, bank) == [wanted]


@pytest.mark.parametrize('number_of_row', ['RE-26B100', '26B100/2'])
def test_the_number_may_stand_as_a_whole_part_in_the_number_of_the_row(tmp_db, giro, number_of_row):
    wanted = entry(tmp_db, number_of_row, text='Satz A')
    entry(tmp_db, 'X77', text='Satz B')
    bank = movement(tmp_db, giro, '26B100')
    assert tmp_db.link_bank_to_entries()['linked'] == 1 and children(tmp_db, bank) == [wanted]


@pytest.mark.parametrize('number_of_row', ['26B1000', '126B100', '26b100'])
def test_a_row_with_a_similar_number_is_not_the_receipt_of_the_movement(tmp_db, giro, number_of_row):
    """Die Bewegung trägt „26B100“; einer der beiden gleich hohen Sätze trägt eine ähnliche Nummer, der andere eine fremde: Keiner nennt
    ihren Beleg – die Nummer entscheidet nichts, und hier gibt es sonst nichts, woran der Abgleich einen der beiden erkennen könnte."""
    entry(tmp_db, number_of_row, text='Satz A')
    entry(tmp_db, 'X77', text='Satz B')
    bank = movement(tmp_db, giro, '26B100')
    assert tmp_db.link_bank_to_entries()['linked'] == 0 and children(tmp_db, bank) == []


def test_the_similar_number_does_not_stand_in_the_way_of_the_right_one(tmp_db, giro):
    """„26B1000“ und „26B100“ an zwei gleich hohen Sätzen: Nur der zweite trägt die Nummer der Bewegung."""
    entry(tmp_db, '26B1000', text='Satz A')
    wanted = entry(tmp_db, '26B100', text='Satz B')
    bank = movement(tmp_db, giro, '26B100')
    assert tmp_db.link_bank_to_entries()['linked'] == 1 and children(tmp_db, bank) == [wanted]


def test_two_rows_with_the_number_of_the_movement_stay_undecided(tmp_db, giro):
    entry(tmp_db, '26B100', text='Satz A')
    entry(tmp_db, 'RE-26B100', text='Satz B')
    bank = movement(tmp_db, giro, '26B100')
    assert tmp_db.link_bank_to_entries()['linked'] == 0 and children(tmp_db, bank) == []



def test_very_long_numbers_name_the_same_receipt_only_when_they_are_equal():
    limit = MAX_COMPARED_NUMBER_LENGTH
    long = 'A' * (limit + 1)
    assert same_document_number(long, long)
    assert not same_document_number('4711', '4711-' + long) and not same_document_number(long, long + '-1')
    assert same_document_number('4711', '4711-' + 'A' * (limit - 5)) and len('4711-' + 'A' * (limit - 5)) == limit      # an der Grenze noch gelesen


@pytest.mark.parametrize('left, right, similar', [
    ('26B100', '26B1000', True), ('17', 'RE2026/17', True), ('2026/17', 'RE2026/17', True), (' 4711 ', '14711', True),
    ('26B100', 'X77', False), ('', '26B100', False), (None, None, False),
])
def test_a_number_that_is_a_piece_of_the_other_is_similar(left, right, similar):
    assert similar_document_number(left, right) is similar and similar_document_number(right, left) is similar


@pytest.mark.parametrize('number_of_movement, numbers_of_rows', [
    ('RE2026/17', ('2026/17', '17')),              # der eine Satz trägt nur ein Stück, der andere die Nummer ohne Trenner
    ('ER4711-2026', ('4711', '2026')),
    ('2026-100', ('2026', '2026-1000')),           # eine Jahreszahl ist kein Beleg
    ('-', ('-', 'A-1')),                           # ein Strich ist keine Nummer
])
def test_a_single_whole_number_does_not_decide_while_another_row_carries_a_similar_one(tmp_db, giro, number_of_movement, numbers_of_rows):
    """Genau ein Satz trägt die Nummer der Bewegung als ganze Nummer – aber ein anderer passender Satz trägt eine, die mit ihr zu tun haben
    könnte. Welcher der Beleg ist, sagt die Nummer dann nicht: Der Abgleich verknüpft keinen."""
    for index, number in enumerate(numbers_of_rows):
        entry(tmp_db, number, text=f'Satz {index}')
    bank = movement(tmp_db, giro, number_of_movement)
    assert tmp_db.link_bank_to_entries()['linked'] == 0 and children(tmp_db, bank) == []


def test_the_exact_number_decides_even_beside_a_similar_one(tmp_db, giro):
    wanted = entry(tmp_db, '17', text='Satz A')
    entry(tmp_db, '170', text='Satz B')
    bank = movement(tmp_db, giro, '17')
    assert tmp_db.link_bank_to_entries()['linked'] == 1 and children(tmp_db, bank) == [wanted]
