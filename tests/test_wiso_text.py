# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Textexporte der WISO-Übernahme, rein: Sätze lesen, schon vorhandene Buchungen wiedererkennen, eine Zeile ihrer Buchung zuordnen (``db/wiso_text.py``).

Nichts davon rät: Ein Satz, dessen Felder verschoben sind, wird genannt statt gelesen; ein Konto, das mehrere sein könnten, bleibt leer; eine Zeile, zu der
mehrere Buchungen passen, ändert keine.
"""
import itertools
import random

import pytest

from db import wiso_text
from db.matching import FORM_LIQUID_FIRST as LIQUID, FORM_MIRROR_COA as MIRROR, FORM_MIRROR_LEGACY as OLD_MIRROR, FORM_PURPOSE_FIRST as PURPOSE
from db.wiso_text import AMBIGUOUS, Booking, Line, Row, Stored, additions, alike, assign, read_records, recognise, surplus
from money import FACTOR

TRANSFER = 'transfer'
MULTI = ('Empf', 'Zweck')


# ── Sätze lesen ──────────────────────────────────────────────────────────────
def reasons(records):
    return [(number, reason) for number, _row, reason in records if reason]


def test_every_line_of_the_original_export_is_a_record():
    columns, records = read_records('A; "B" ;C\r\n1;"x; y";3\r\n\r\n4;5;"6"\r7;;\n')
    assert columns == ['A', 'B', 'C'] and [(number, tuple(row.values())) for number, row, _reason in records] == [(1, ('1', 'x; y', '3')), (2, ('4', '5', '6')), (3, ('7', '', ''))]
    assert reasons(records) == []


FIELDS = '{} Felder statt {} – nicht gelesen (ein Semikolon oder Anführungszeichen im Text?)'
QUOTE = 'ein Anführungszeichen ohne Ende – nicht gelesen'


@pytest.mark.parametrize('line, reason', [
    ('02.01.2026;2;3;4', FIELDS.format(4, 3)), ('02.01.2026;2', FIELDS.format(2, 3)), ('02.01.2026;"2;3', QUOTE), ('02.01.2026;2;"3', QUOTE),
    ('02.01.2026;2;' + 'x' * 200_000, QUOTE)], ids=['zu viele', 'zu wenige', 'offen', 'offen am Ende', 'zu lang'])
def test_a_line_that_cannot_be_read_costs_only_itself(line, reason):
    """Verschobene Felder trügen den Betrag eines anderen; ein offenes Anführungszeichen verschluckte sonst alle Zeilen bis zum nächsten."""
    _columns, records = read_records(f'DATUM;B;C\n01.01.2026;vor;2\n{line}\n03.01.2026;nach;"4"\n')
    assert reasons(records) == [(2, reason)] and [row and row['B'] for _number, row, _reason in records] == ['vor', None, 'nach']


def table(*records, footer='3;;;60,00\n', head='Buchungsdatum;Empf;Zweck;Betrag'):
    return f'{head}\n' + ''.join(records) + footer


def read_table(*records, **more):
    return read_records(table(*records, **more), MULTI, footer=True)[1]


def test_a_text_of_the_table_export_may_have_line_breaks():
    """Auch eine Zeile, in der nur ein Datum steht, gehört zum Text – und die letzte, die damit endet."""
    records = read_table('01.02.2026;"Laden\nHamburg";"Zeile 1\n\n03.02.2026\nZeile 4";-10,00\n', '"2.3.2026";b;c;20,00\n', '03.03.2026;d;"Rechnung vom\n15.12.2025";30,00\n')
    assert [tuple(row.values()) for _number, row, _reason in records] == [
        ('01.02.2026', 'Laden\nHamburg', 'Zeile 1\n\n03.02.2026\nZeile 4', '-10,00'), ('2.3.2026', 'b', 'c', '20,00'), ('03.03.2026', 'd', 'Rechnung vom\n15.12.2025', '30,00')]


def test_a_quoted_date_begins_a_record_too():
    """Sonst nähme ein Text ohne schließendes Anführungszeichen den nächsten Satz mit."""
    for stamp in ('', ' 00:00:00'):
        records = read_table('01.02.2026;a;"offen;1,00\n', f'"02.02.2026{stamp}";b;"c";2,00\n')
        assert reasons(records) == [(1, QUOTE)] and records[1][1]['Betrag'] == '2,00'


@pytest.mark.parametrize('stamp', ['', ' 00:00', ' 0:00:00'])
@pytest.mark.parametrize('broken, reason', [
    (';a;"offen;-10,00\n', QUOTE), (';a;"offen\nnoch eine Zeile;-10,00\n', f'{QUOTE}, ebenso die folgende Zeile'),
    (';a;b;"-10,00\n0"\n', f'{QUOTE}, ebenso die folgende Zeile'), (';a;b;c;-10,00\n', FIELDS.format(5, 4)),
    (';a;"b"\nc";-10,00\n', f'{FIELDS.format(3, 4)}, ebenso die folgende Zeile'),
    (';a;"' + 'x\n' * wiso_text.MAX_RECORD_LINES + '";-10,00\n', f'{FIELDS.format(3, 4)}, ebenso die {wiso_text.MAX_RECORD_LINES} folgenden Zeilen'),
], ids=['offen', 'offen über zwei Zeilen', 'Umbruch im Betrag', 'Semikolon', 'Anführungszeichen im Text', 'zu viele Zeilen'])
def test_a_record_of_the_table_export_that_cannot_be_read_costs_only_itself(broken, reason, stamp):
    """Der nächste Satz beginnt mit seinem Datum, vielleicht mit Uhrzeit – auch wenn der Text davor ein Anführungszeichen offen lässt: Sonst läse er sich mit dem
    Betrag des Nachbarn. Was dazwischen steht, zählt der Grund mit."""
    records = read_table(f'01.01.2026{stamp};vor;"x";1,00\n', f'01.02.2026{stamp}{broken}', f'03.02.2026{stamp};nach;"y";2,00\n')
    assert reasons(records) == [(2, reason)] and [row and row['Empf'] for _number, row, _reason in records] == ['vor', None, 'nach']


def test_the_date_need_not_be_the_first_column():
    records = read_table('vor;01.01.2026;x;1,00\n', 'a;02.01.2026;"offen;2,00\n', 'nach;03.01.2026;"y";3,00\n', head='Empf;Buchungsdatum;Zweck;Betrag')
    assert reasons(records) == [(2, QUOTE)] and [row and row['Empf'] for _number, row, _reason in records] == ['vor', None, 'nach']


def test_a_whole_record_after_one_that_cannot_be_read_is_read_even_without_a_date():
    """Der Import nennt dann das Datum, das ihm fehlt."""
    records = read_table('01.01.2026;a;b;c;1,00\n', 'Rest\n', '\n', ';a;b;2,00\n')
    assert reasons(records) == [(1, f'{FIELDS.format(5, 4)}, ebenso die folgende Zeile')] and records[1][1]['Betrag'] == '2,00'


def test_without_a_date_every_line_may_begin_a_record():
    _columns, records = read_records('A;B\n1;2;3\nlose Zeile\n4;5\n')
    assert reasons(records) == [(1, FIELDS.format(3, 2)), (2, FIELDS.format(1, 2))] and records[2][1] == {'A': '4', 'B': '5'}


def test_a_text_of_the_original_export_may_have_line_breaks_too():
    head = 'ID;DATUM;TEXT;BETRAG\n'
    _columns, records = read_records(head + '1;02.01.2026;"Papier\nund Stifte";5,00\n2;"03.01.2026";Porto;6,00\n', ('TEXT',))
    assert [row['TEXT'] for _number, row, _reason in records] == ['Papier\nund Stifte', 'Porto']
    _columns, records = read_records(head + '1;02.01.2026;"Papier;5,00\n2;"03.01.2026";"Porto";6,00\n', ('TEXT',))
    assert reasons(records) == [(1, QUOTE)] and records[1][1]['BETRAG'] == '6,00'


def test_a_stray_line_between_two_records_is_named():
    records = read_table('01.01.2026;a;b;1,00\n', 'lose Zeile\n', '02.01.2026;a;b;2,00\n')
    assert reasons(records) == [(2, FIELDS.format(1, 4))] and len(records) == 3
    assert reasons(read_table('01.01.2026;a;b;1,00\n', '4711;x\n', footer='')) == [(2, FIELDS.format(2, 4))]          # keine Fußzeile


@pytest.mark.parametrize('footer', ['2;;;3,00\n', '"2";;;3,00', '2\n\n', '-1;;;0\n', ''])
def test_the_footer_of_the_table_export_is_no_record(footer):
    records = read_table('01.01.2026;a;b;1,00\n', '02.01.2026;a;b;2,00\n', footer=footer)
    assert [row['Betrag'] for _number, row, _reason in records] == ['1,00', '2,00']


def test_a_number_instead_of_a_date_is_the_footer_only_at_the_end():
    records = read_table('7;a;b;1,00\n', '02.01.2026;a;b;2,00\n')
    assert [row['Buchungsdatum'] for _number, row, _reason in records] == ['7', '02.01.2026']
    assert [row['A'] for _number, row, _reason in read_records('A;B\n1;2\n3;4\n')[1]] == ['1', '3']                # der Fibu-Export hat keine
    records = read_table('01.01.2026;a;"Ref\n4711";1,00\n', footer='')                               # die letzte Zeile eines Texts ist keine
    assert reasons(records) == [] and records[0][1]['Betrag'] == '1,00'


def test_an_empty_file_has_no_columns_and_no_records():
    assert read_records('') == ([], []) and read_records('A;B') == (['A', 'B'], []) and read_records('A;B\n\n', MULTI) == (['A', 'B'], [])


# ── Wiedererkennen ───────────────────────────────────────────────────────────
#: Konten: 1 und 2 sind eigene Zahlungskonten
OWN = {1, 2}


def line(**more):
    return Line(**{**dict(doc='R-1', date='2026-01-02', coa=6, counter=1, minor=-100, form=PURPOSE, text='Papier', rate=0.19, legacy=None), **more})


def stored(number=1, **more):
    values = line()._asdict()
    del values['legacy']
    return Stored(**{**values, 'id': number, 'entry': True, 'mirror': False, **more})


def found(lines, rows, own=frozenset(OWN)):
    """Je Zeile ``(ID der Buchung, wie)`` oder ``None``; je Buchung höchstens eine Zeile – die, die auf ihre Antwort warten (``held``), nicht gezählt."""
    matches, rest = recognise(lines, rows, set(own))
    ids = [match.row.id for match in matches if match and match.how != 'held']
    assert all(match.row.id in ids for match in matches if match)
    left = [row.id for queue in rest.values() for row in queue]
    assert len(ids) == len(set(ids)) and not set(ids) & set(left)
    return [match and (match.row.id, match.how) for match in matches]


@pytest.mark.parametrize('change, how', [
    ({}, 'same'), (dict(text='geändert'), 'same'), (dict(rate=None), 'same'), (dict(counter=5), 'same'), (dict(entry=False), 'same'),
    (dict(doc='R-2'), None), (dict(date='2026-01-03'), None), (dict(minor=100), None), (dict(minor=-101), None), (dict(coa=5), None),
    (dict(counter=2), 'same'), (dict(coa=None), 'unclear'), (dict(coa=None, entry=False), None), (dict(coa=None, mirror=True), None),
    (dict(coa=None, counter=2), 'unclear'), (dict(coa=None, counter=5), None), (dict(coa=None, text='geändert'), 'unclear'),
    (dict(coa=None, text='geändert', rate=None), None), (dict(coa=None, counter=2, rate=None), None), (dict(coa=None, text='geändert', mirror=True), None),
    (dict(coa=None, counter=None), 'unclear'), (dict(coa=None, form=TRANSFER, minor=100), 'open'), (dict(coa=None, form=TRANSFER, minor=100, text='geändert'), None),
], ids=str)
def test_what_makes_a_booking_the_one_of_a_line(change, how):
    """``unclear``: die richtige, aber welches Konto ihr fehlt, steht nicht fest – weil der Text abweicht oder eine zweite Zeile ein anderes nennt."""
    lines = [line(), line(coa=7)] if how == 'unclear' and 'text' not in change else [line()]
    assert found(lines, [stored(**change)])[0] == (how and (1, how))


def test_a_missing_account_that_only_one_line_can_name_is_certain():
    assert found([line()], [stored(coa=None)]) == [(1, 'open')] and found([line()], [stored(counter=None)]) == [(1, 'same')]
    assert found([line()], [stored(coa=None, text='geändert')]) == [(1, 'unclear')] == found([line()], [stored(counter=None, text='geändert')])
    assert found([line(coa=None)], [stored(coa=None)]) == [(1, 'same')]
    assert found([line(coa=None)], [stored(coa=None, entry=False)]) == [None]                          # eine Bankbewegung führt oft keines


@pytest.mark.parametrize('rival, how', [
    (dict(coa=7), 'unclear'), (dict(coa=7, text='anders'), 'open'), (dict(coa=7, rate=0.07), 'open'), (dict(coa=7, doc='R-2'), 'open'),
    (dict(coa=7, minor=100, form=TRANSFER), 'unclear'), (dict(coa=7, minor=100), 'open'), (dict(coa=7, counter=2), 'open'), ({}, 'open')], ids=str)
@pytest.mark.parametrize('booked', [True, False], ids=['gebucht', 'nicht gebucht'])
def test_another_line_that_fits_as_well_makes_the_account_a_guess(rival, how, booked):
    """In einer anderen Form (ein Konto ist jetzt ein Zahlungskonto) sagt das Vorzeichen nichts; in derselben muss es gleichen. Ob die andere Zeile schon gebucht ist,
    zählt nicht: Ein früherer Lauf kann diese Buchung für sie gehalten haben. Ist sie es nicht, zählt sie auch, wenn die Buchung nur in einem Punkt abweicht."""
    other = line(**rival)
    rows = [stored(coa=None)] + ([stored(2, **{key: value for key, value in other._asdict().items() if key != 'legacy'})] if booked else [])
    how = 'unclear' if not booked and rival.keys() & {'text', 'rate', 'counter'} else how
    for lines in ([line(), other], [other, line()]):
        got = found(lines, rows)
        assert (1, how) in got and (booked or how == 'open' or (1, 'held') in got)


def test_a_line_whose_account_is_still_unknown_makes_that_of_another_a_guess():
    """Beide Buchungen stehen ohne Konto da, und nur zu einer Zeile kennt es der Kontenrahmen: Welche ihre ist, steht nicht fest."""
    assert sorted(match[1] for match in found([line(), line(coa=None)], [stored(1, coa=None), stored(2, coa=None)])) == ['same', 'unclear']
    assert found([line(), line(coa=None)], [stored(coa=None)]) == [None, (1, 'same')]                  # zwei Zeilen, danach zwei Buchungen


def test_a_line_that_waits_names_all_that_could_be_the_booking():
    """Die Stellen aller Zeilen in Frage – auch der gebuchten; die ohne Buchung legt der Import nicht an, sonst wäre die Frage im nächsten Lauf scheinbar beantwortet."""
    lines = [line(coa=8), line(text='Porto'), line(), line(coa=7)]
    matches, _rest = recognise(lines, [stored(1, coa=8), stored(2, coa=None)], OWN)
    assert [(match.row.id, match.how, match.rivals) for match in matches if match] == [(1, 'same', ()), (2, 'held', ()), (2, 'unclear', (0, 1, 2, 3)), (2, 'held', ())]


def test_a_booking_that_got_another_account_in_the_app_gives_its_line_back():
    """Zeile 1 gilt mit ihrem umkontierten Satz als gebucht, passt aber ebenso zu dem ohne Konto: Sein Konto steht nicht fest."""
    first = dict(coa=1, minor=100, form=LIQUID)
    lines = [line(**first, counter=6), line(**first, counter=7)]
    for order in (lines, lines[::-1]):
        assert sorted(found(order, [stored(1, **first, counter=5), stored(2, **first, counter=None)])) == [(1, 'same'), (2, 'unclear')]


@pytest.mark.parametrize('change', [dict(text='geändert'), dict(rate=0.07), dict(counter=2), dict(text='')], ids=str)
def test_a_booking_changed_in_the_app_that_resembles_another_line_stays_open(change):
    """In einem Punkt geändert gleicht sie einer neuen Zeile – ihre eigene steht dann ohne Buchung da. Auch, wenn der Kontenrahmen deren Konto nicht kennt."""
    for account in (7, None):
        assert found([line(coa=account), line(**change)], [stored(coa=None, **change)]) == [(1, 'held'), (1, 'unclear')]
    assert found([line(coa=7), line(**change)], [stored(coa=None, **change), stored(2, coa=7)]) == [(2, 'same'), (1, 'open')]


def test_a_booking_changed_in_the_app_is_known_again_but_gets_no_account():
    """Mit Beleg-Nr. in einem Punkt, ohne sie nur, wenn sich nicht zwei Texte widersprechen (einen leeren füllt der Tabellen-Export)."""
    assert found([line()], [stored(coa=None, text='geändert')]) == [(1, 'unclear')] == found([line(counter=None)], [stored(coa=None, text='geändert')])
    assert found([line()], [stored(coa=None, counter=2)]) == [(1, 'unclear')] == found([line()], [stored(coa=None, rate=0.07)])
    assert found([line()], [stored(coa=None, counter=5)]) == [None] == found([line()], [stored(coa=None, text='geändert', rate=0.07)])
    free = dict(doc='', coa=None)
    assert found([line(doc='')], [stored(**free, text='geändert')]) == [None]
    for text, change in (('', dict(text='Monatsbeitrag')), ('Papier', dict(text='')), ('Papier', dict(rate=0.07)), ('Papier', dict(counter=2))):
        assert found([line(doc='', text=text)], [stored(**{**free, 'text': text, **change})]) == [(1, 'unclear')]
    assert found([line()], [stored(coa=5, counter=None, text='geändert')]) == [None]                   # ein anderes Konto auf der anderen Seite
    assert found([line()], [stored(coa=None, minor=100, text='geändert')]) == [None]                   # die andere Richtung
    assert found([line()], [stored(coa=None, form=None, text='geändert')]) == [(1, 'open')]            # aus einer Version ohne Form
    assert found([line(coa=None)], [stored(text='geändert')]) == [None]                                # sie hat ein Konto, das der Zeile kennt niemand
    first = dict(coa=1, minor=100, form=LIQUID)
    assert found([line(**first, counter=6)], [stored(**{**first, 'coa': 2}, counter=None, entry=False)]) == [None]


def test_a_change_counts_only_where_nothing_else_brings_line_and_booking_together():
    """Auch wenn an der geänderten mehr Konten gleichen."""
    rows = [stored(1, coa=None, text='geändert'), stored(2, counter=5)]
    assert found([line()], rows) == [(2, 'same')] and found([line(), line(coa=7, counter=5)], rows) == [(2, 'same'), None]


def test_a_line_that_differs_never_names_the_account():
    """Die zweite Zeile gleicht beiden Buchungen ganz, die erste keiner: Welche Buchung welche ist, steht nicht fest."""
    assert found([line(text='x'), line(coa=7)], [stored(1, coa=None), stored(2, coa=None)]) == [(2, 'unclear'), (1, 'unclear')]


def test_a_line_whose_booking_is_certain_remains_a_rival():
    """Die zweite Zeile kann nur Buchung 2 sein, Buchung 1 aber beide."""
    lines = [line(), line(coa=7, counter=2)]
    assert found(lines, [stored(coa=None, counter=None), stored(2, coa=None, counter=2)]) == [(1, 'unclear'), (2, 'open')]


def test_only_the_side_without_an_account_is_in_question():
    lines = [line(coa=6, counter=8, form=TRANSFER, minor=100), line(coa=None, counter=8, form=TRANSFER, minor=100)]
    assert found(lines, [stored(coa=6, counter=None, form=TRANSFER, minor=100), stored(2, coa=None, counter=8, form=TRANSFER, minor=100)])[0] == (1, 'same')


def test_what_resembles_most_finds_together_first():
    """Über alle Zeilen hinweg: Sonst nähme eine Zeile, deren Buchung in der App gelöscht ist, die einer anderen."""
    lines = [line(text='gelöscht', rate=None), line(text='Papier'), line(coa=7, text='Porto')]
    rows = [stored(1, text='Papier'), stored(2, coa=None, text='Porto')]
    for order in itertools.permutations(range(3)):
        assert sorted(filter(None, found([lines[index] for index in order], rows))) == [(1, 'same'), (2, 'open')]
    assert found([line(coa=None, counter=2, text='x', rate=None), line(coa=8, counter=3, form=TRANSFER)], [stored(coa=None, counter=3, minor=-100)]) == [
        None, (1, 'open')]                                                                             # zwei unbekannte Konten sind nicht dasselbe


@pytest.mark.parametrize('lines, rows, want', [
    # ein gleiches Konto geht vor
    ([line(coa=8, counter=None, form=TRANSFER, minor=100), line(coa=2, counter=4, form=LIQUID, minor=100)],
     [stored(1, coa=None, counter=None, form=TRANSFER, minor=100), stored(2, coa=None, counter=4, form=TRANSFER, minor=100)], [1, 2]),
    ([line()], [stored(1, counter=5), stored(2, counter=None)], [2]),                                  # ein unbekanntes Konto vor einem anderen
    # zwei unbekannte sind weniger als ein gleiches
    ([line(coa=8, counter=None, form=TRANSFER, minor=100, text='Porto', rate=None), line(coa=8, counter=9, form=TRANSFER, minor=100, text='')],
     [stored(1, coa=None, counter=None, form=TRANSFER, minor=100, text='Porto', rate=None), stored(2, coa=8, counter=None, form=TRANSFER, minor=100, text='')], [1, 2]),
    ([line()], [stored(1, counter=5, text='x'), stored(2, counter=5)], [2]), ([line()], [stored(1, counter=5, rate=None), stored(2, counter=5)], [2]),
], ids=['Konto', 'unbekannt', 'beide unbekannt', 'Text', 'Steuersatz'])
def test_the_booking_that_resembles_most_is_the_one_of_a_line(lines, rows, want):
    for left, right in ((lines, rows), (lines, rows[::-1]), (lines[::-1], rows)):
        got = [match and match[0] for match in found(left, right)]
        assert (got if left is lines else got[::-1]) == want


def test_lines_without_a_number_need_an_entry_and_something_that_names_them():
    free = dict(doc='', text='', coa=None, counter=None, form=TRANSFER, minor=100)
    assert found([line(**{**free, 'coa': 6, 'counter': 8})], [stored(**free)]) == [(1, 'unclear')]     # nur Tag und Betrag gleichen
    assert found([line(**{**free, 'counter': 8})], [stored(**{**free, 'coa': 6, 'counter': 8})]) == [None]          # eine andere, die ihr Konto schon hat
    assert found([line(**{**free, 'counter': 8, 'text': 'Papier'})], [stored(**{**free, 'coa': 6, 'counter': 8, 'text': 'Papier'})]) == [(1, 'open')]
    assert found([line(**{**free, 'coa': 6, 'counter': 1, 'form': PURPOSE, 'minor': -100})], [stored(**{**free, 'coa': 6, 'counter': 1})]) == [(1, 'open')]
    assert found([line(**{**free, 'coa': 6, 'counter': 8})], [stored(**{**free, 'counter': 8})]) == [(1, 'open')]
    assert found([line(**{**free, 'coa': 6, 'counter': 8, 'text': 'Papier'})], [stored(**{**free, 'text': 'Papier'})]) == [(1, 'open')]
    assert found([line(doc='')], [stored(doc='', entry=False)]) == [None]


def test_older_readings_and_another_account_of_ones_own():
    mirror = dict(coa=1, counter=2, form=MIRROR, minor=100)
    assert found([line(**mirror)], [stored(**{**mirror, 'form': OLD_MIRROR, 'minor': -100})]) == [(1, 'twin')]
    assert found([line(**mirror)], [stored(**{**mirror, 'minor': -100})]) == [None]                     # die Gegenrichtung ist eine andere Buchung
    assert found([line(**{**mirror, 'doc': ''})], [stored(**{**mirror, 'doc': '', 'form': OLD_MIRROR, 'minor': -100})]) == [None]
    assert found([line(**{**mirror, 'form': LIQUID, 'text': 'x'})], [stored(**{**mirror, 'form': OLD_MIRROR, 'minor': -100})]) == [None]
    stock = dict(coa=9, minor=100, form=TRANSFER)
    assert found([line(**stock, legacy=-100)], [stored(coa=9, minor=-100, entry=False)]) == [None]
    assert found([line(**stock, legacy=-100)], [stored(coa=9, minor=-100)]) == [(1, 'stock')] and found([line(**stock)], [stored(coa=9, minor=-100, counter=5)]) == [None]
    first = dict(coa=1, counter=6, minor=100, form=LIQUID)
    assert found([line(**first)], [stored(**{**first, 'coa': 2})]) == [(1, 'moved')] and found([line(**first)], [stored(**{**first, 'coa': 2})], own={1}) == [None]
    assert found([line(**first)], [stored(**{**first, 'coa': 2, 'minor': -100})]) == [None]             # eine Erstattung
    assert found([line(**first)], [stored(**{**first, 'coa': 2, 'counter': 5})]) == [None] == found([line(**first)], [stored(**{**first, 'coa': 2, 'entry': False})])


def test_an_account_that_became_a_money_account_is_the_same_booking():
    """Beim ersten Import war Konto 1 noch keines: eine Umbuchung mit positivem Betrag."""
    assert found([line()], [stored(form=TRANSFER, minor=100)]) == [(1, 'open')]
    assert found([line()], [stored(form=TRANSFER, minor=100, text='geändert')]) == [None]


def books(rnd):
    """Zeilen und Buchungen eines Tags mit wenigen Beträgen und Texten: Fast alles kommt mehrfach in Frage."""
    texts = rnd.choice((['a', 'b', ''], ['a', 'b', 'c', 'd', 'e', 'f'], ['5 € – x', '5 \x80 \x96 x', 'a']))
    lines = [line(doc=rnd.choice(['R-1', '']), coa=rnd.choice([1, 6, 7, None]), counter=rnd.choice([1, 2, 8]), minor=rnd.choice([-100, 100]), text=rnd.choice(texts),
                  rate=rnd.choice([None, 0.19])) for _ in range(rnd.randrange(1, 9))]
    rows = []
    for number in range(rnd.randrange(1, 9)):
        values = rnd.choice(lines)._asdict()
        del values['legacy']
        for _ in range(rnd.randrange(3)):
            values.update(rnd.choice([dict(coa=None), dict(counter=None), dict(text=rnd.choice(texts)), dict(rate=0.07), dict(coa=6), dict(form=TRANSFER)]))
        rows.append(stored(number, **values))
    return lines, rows


def test_the_short_way_finds_what_comparing_each_with_each_finds(monkeypatch):
    """Bei vielen gleichen Beträgen eines Tags geht es über ein Verzeichnis – mit demselben Ergebnis, auch wo zwei Zeilen oder Buchungen in Frage kommen."""
    used = 0
    for seed in range(600):
        lines, rows = books(random.Random(seed))
        short = recognise(lines, rows, OWN)
        with monkeypatch.context() as patch:
            patch.setattr(wiso_text, '_only_account_missing', lambda lines, kinds: ())
            assert recognise(lines, rows, OWN) == short, seed
        used += any(True for _pair in wiso_text._only_account_missing(lines, rows))
    assert used > 100


def test_the_short_way_takes_nothing_that_belongs_to_another():
    assert found([line(coa=None), line(text='Porto')], [stored(1)]) == [None, (1, 'same')]             # eine Zeile mit beiden Konten geht vor
    other_sign = stored(1, coa=None, form=TRANSFER, minor=100)
    assert found([line()], [other_sign, stored(2, counter=None, text='Porto')]) == [(2, 'unclear')]    # das Vorzeichen zählt vor dem Text
    assert found([line(), line(coa=7)], [other_sign, stored(2, coa=None)]) == [(2, 'unclear'), (1, 'open')]
    lines = [line(text='5 € x'), line(coa=7, text='5 € x'), line(coa=8, text='5 \x80 x')]              # zwei Lesarten desselben Texts
    assert found(lines, [stored(coa=None, text='5 \x80 x')]) == [(1, 'unclear'), (1, 'held'), (1, 'held')]


def test_hundreds_of_equal_amounts_on_one_day_are_not_compared_with_each_other(monkeypatch):
    def compared(*_pair):
        raise AssertionError
    monkeypatch.setattr(wiso_text, '_closeness', compared)
    lines, rows = [line(text=f'Beitrag {number}') for number in range(300)], [stored(number, coa=None, text=f'Beitrag {number}') for number in range(300)]
    assert found(lines, rows) == [(number, 'open') for number in range(300)]


def test_the_text_may_come_from_the_database_of_the_source():
    """Dort sind „€“ und „–“ andere Zeichen als in der Textdatei."""
    assert found([line(coa=1, counter=6, minor=100, form=LIQUID, text='5 € – Porto')],
                 [stored(coa=None, counter=6, minor=100, form=LIQUID, text='5 \x80 \x96 Porto')]) == [(1, 'open')]


@pytest.mark.parametrize('change, similar', [
    ({}, True), (dict(minor=100), True), (dict(coa=5, counter=4, text='x'), True), (dict(text='x'), True), (dict(date='2026-01-03'), False),
    (dict(minor=-101), False), (dict(entry=False), False), (dict(mirror=True), False), (dict(doc='R-2'), True), (dict(doc=''), True), (dict(doc='R-2', text='x'), True),
    (dict(doc='R-2', coa=5), True), (dict(doc='R-2', coa=5, text='x'), False), (dict(doc='R-2', coa=None, text='x'), False)], ids=str)
def test_what_may_be_the_same_booking_changed_in_the_app(change, similar):
    _found, rest = recognise([], [stored(**change)], OWN)
    assert bool(alike(line(), rest)) is similar


def test_without_a_number_the_same_text_or_one_side_may_be_the_same_booking():
    rows = [stored(1, doc='', coa=5), stored(2, doc='', coa=5, text='x'), stored(3, doc='', coa=None, text='x'), stored(4, doc='', coa=None, counter=None, text='x')]
    _found, rest = recognise([], rows, OWN)
    assert [row.id for row in alike(line(doc=''), rest)] == [1, 3]
    assert alike(line(doc='', text='', coa=None, counter=None), recognise([], [stored(doc='R-1', text='', coa=None, counter=None)], OWN)[1]) == []       # Tag und Betrag allein


def test_a_booking_without_its_account_whose_line_has_another_is_surplus():
    """So stand es in den Büchern, wenn eine ältere Version den Satz nach dem Ergänzen des Kontos ein zweites Mal angelegt hat."""
    lines = [line(), line(text='Porto')]
    rows = [stored(1, coa=None), stored(2), stored(3, text='Porto'), stored(4, coa=5), stored(5, coa=None, text='x'), stored(6), stored(7, coa=None, doc='R-2')]
    matches, rest = recognise(lines, rows, OWN)
    assert [(match.row.id, match.how) for match in matches] == [(2, 'same'), (3, 'same')] and [row.id for row in surplus(lines, rest)] == [1]


@pytest.mark.parametrize('entry, times', [({}, 1), (dict(coa=5), 2), (dict(minor=-60), 2), (dict(doc='R-2'), 2), (dict(parent=None), 2), (dict(entry=False), 2)], ids=str)
def test_a_movement_and_its_entry_are_one_booking(entry, times):
    """Sonst gälte eine zweite Zeile desselben Belegs als gebucht. Sagt der Satz etwas anderes, zählen beide."""
    rows = [stored(1, entry=False, form=None, counter=None), stored(2, **{**dict(parent=1), **entry})]
    assert len(list(filter(None, found([line(), line(coa=5), line(minor=-60), line(doc='R-2'), line()], rows)))) == times


# ── Zuordnen ─────────────────────────────────────────────────────────────────
def row(euro=-100, text='Zweck A', doc='', **more):
    return Row(**{**dict(doc=doc, minor=round(euro * FACTOR), text=text, recipient='Laden', iban='', coa=None), **more})


def booking(number, euro=-100, text='Zweck A', doc='', **more):
    return Booking(**{**dict(id=number, today=True, doc=doc, minor=round(euro * FACTOR), text=text, recipient='', iban='', coa=6, entry=True, form=PURPOSE, parent=None), **more})


def targets(rows, bookings):
    """Je Zeile die IDs ihrer Buchungen, ``'unklar'`` oder ``None`` – für jede Reihenfolge der Zeilen und Buchungen dasselbe (gleiche Zeilen sind austauschbar)."""
    results = set()
    for seed in range(6):
        order, mixed = list(range(len(rows))), list(bookings)
        random.Random(seed).shuffle(order)
        random.Random(seed).shuffle(mixed)
        out = [None] * len(rows)
        for index, target in zip(order, assign([rows[index] for index in order], mixed)):
            out[index] = 'unklar' if target is AMBIGUOUS else target and tuple(sorted(entry.id for entry in target.bookings))
        results.add(tuple(sorted(zip(map(str, rows), map(str, out)))))
    assert len(results) == 1, results
    return out


@pytest.mark.parametrize('change, fits', [
    ({}, True), (dict(text='Zweck'), True), (dict(text='Zweck A\nund mehr'), True), (dict(text='ZWECKA'), True), (dict(text=''), True), (dict(text='anders'), False),
    (dict(text='Zwe'), False), (dict(euro=100), False), (dict(euro=100, form=TRANSFER), True), (dict(euro=100, form=MIRROR), True), (dict(euro=-100.01), False),
    (dict(doc='B-1'), False), (dict(today=False), False), (dict(entry=False, form=None, euro=100), False), (dict(entry=False, form=None), True)], ids=str)
def test_a_line_without_a_number_needs_day_amount_and_a_text_that_does_not_differ(change, fits):
    assert targets([row()], [booking(1, **change)]) == [(1,) if fits else None]


@pytest.mark.parametrize('doc, change, fits', [
    ('B-1', dict(doc='B-1', text='ganz anders'), True), ('B-1', dict(doc='B-1, B-2'), True), ('B-1', {}, False), ('B-1', dict(doc='B-2'), False),
    ('B-1', dict(doc='B-1', euro=100), False), ('B-1', dict(doc='B-1', euro=-200), False), ('B-2, B-1', dict(doc='B-1,B-2'), True)], ids=str)
def test_a_line_with_a_number_needs_a_booking_with_it(doc, change, fits):
    assert targets([row(doc=doc)], [booking(1, **change)]) == [(1,) if fits else None]


def test_the_booking_with_exactly_the_numbers_of_the_line_comes_first():
    assert targets([row(doc='B-1')], [booking(1, doc='B-1, B-2'), booking(2, doc='B-1')]) == [(2,)]


def test_two_bookings_that_fit_change_nothing():
    """Geraten bekäme eine von beiden vielleicht den Empfänger der anderen."""
    both = [booking(1, text=''), booking(2, text='')]
    assert targets([row()], both) == ['unklar'] and targets([row(), row(text='Zweck B', recipient='Amt')], both) == ['unklar', 'unklar']
    assert targets([row(), row(text='Zweck B', recipient='Amt')], [booking(1), booking(2, text='Zweck B')]) == [(1,), (2,)]


@pytest.mark.parametrize('doc', ['', 'R-1'])
def test_the_same_text_comes_before_one_that_contains_it(doc):
    """„Beitrag 1“ steckt auch in „Beitrag 10“."""
    texts = [f'Beitrag {number}' for number in range(12)]
    rows, bookings = [row(text=text, doc=doc, recipient=text) for text in texts], [booking(number, text=text, doc=doc) for number, text in enumerate(texts)]
    assert targets(rows, bookings) == [(number,) for number in range(12)]
    assert targets([row(text='Beitrag', doc=doc)], bookings[:2]) == ['unklar'] and targets([row(text='Beitrag 1 Zusatz', doc=doc)], bookings[:2]) == [(1,)]


def test_a_line_that_needs_the_booking_too_makes_the_same_text_a_guess():
    """„Porto“ gleicht der Buchung, „Porto Januar“ enthält ihren Text – und hat keine andere."""
    rows = [row(text='Porto'), row(text='Porto Januar', recipient='Amt')]
    assert targets(rows, [booking(1, text='Porto')]) == ['unklar', 'unklar']
    assert targets(rows, [booking(1, text='Porto'), booking(2, text='Porto Januar')]) == [(1,), (2,)]
    assert targets([rows[0], *rows], [booking(1, text='Porto'), booking(2, text='Porto')]) == ['unklar'] * 3


def test_a_text_that_fits_comes_before_a_booking_without_one():
    assert targets([row(), row(text='Zweck B', recipient='Amt')], [booking(1), booking(2, text='')]) == [(1,), (2,)]
    assert targets([row(), row(text='', recipient='Amt')], [booking(1)]) == [(1,), 'unklar']


def test_two_lines_for_one_booking_change_it_only_if_they_say_the_same():
    assert sorted(targets([row(), row()], [booking(1)]), key=str) == [(1,), 'unklar']
    assert targets([row(), row(recipient='Amt')], [booking(1)]) == ['unklar', 'unklar']


def test_equal_lines_for_equal_bookings_each_get_one():
    assert sorted(targets([row(), row()], [booking(1), booking(2)])) == [(1,), (2,)]
    assert targets([row(), row(recipient='Amt')], [booking(1), booking(2)]) == ['unklar', 'unklar']


def test_a_line_that_has_nothing_to_add_is_no_open_question():
    full = dict(recipient='Laden', text='Zweck A')
    assert targets([row()], [booking(1, **full), booking(2, **full)]) == [()]


def test_the_entries_of_one_document_are_one_payment_if_they_add_up():
    parts = [booking(1, -60, 'Miete', 'B-1'), booking(2, -40, 'Strom', 'B-1')]
    assert targets([row(doc='B-1')], parts) == [(1, 2)] and targets([row(-99.99, doc='B-1')], parts) == [None]
    assert targets([row(-33.33, doc='B-1')], [booking(1, -20.0033, doc='B-1'), booking(2, -13.33, doc='B-1')]) == [(1, 2)]      # vier Nachkommastellen in den Büchern
    assert targets([row(text='Miete')], [part._replace(doc='', text='Miete') for part in parts]) == [(1, 2)]
    assert targets([row(text='Miete')], [part._replace(doc='') for part in parts]) == [None] == targets([row(text='')], [part._replace(doc='', text='') for part in parts])


def test_a_movement_and_its_entries_are_one_payment():
    """Auch wenn ein Satz an einem anderen Tag steht: Er hängt unter der Bewegung."""
    movement = booking(1, entry=False, form=None)
    entries = [booking(2, -60, 'Miete', parent=1, today=False), booking(3, -40, 'Strom', 'B-1', parent=1)]
    assert targets([row()], [movement, *entries]) == [(1, 2, 3)] == targets([row(doc='B-1')], [movement, *entries])
    assert targets([row(-40, doc='B-1')], [movement, *entries]) == [(3,)]
    assert targets([row()], [movement, booking(2, parent=1)]) == [(1, 2)]
    assert targets([row(doc='B-1')], [movement._replace(minor=-90 * FACTOR), *entries]) == [None] == targets([row(doc='B-9')], [movement, *entries])


def test_only_empty_fields_are_filled():
    line = row(iban='DE1', coa=9)
    target = wiso_text.Target((booking(1, coa=None, text=''), booking(2, recipient='Amt', iban='DE2')), False)
    assert additions(line, target) == [(target.bookings[0], {'recipient': 'Laden', 'iban': 'DE1', 'text': 'Zweck A', 'coa': 9})]
    assert additions(line, target._replace(split=True))[0][1] == {'recipient': 'Laden', 'iban': 'DE1', 'text': 'Zweck A'}        # welches Konto welcher Teil trägt, sagt sie nicht
    assert additions(line, wiso_text.Target((booking(1, coa=None, entry=False),), False))[0][1] == {'recipient': 'Laden', 'iban': 'DE1'}
    assert additions(line, wiso_text.Target((booking(1, coa=None, counter=9),), False))[0][1] == {'recipient': 'Laden', 'iban': 'DE1'}      # 9 steht schon hinten
    for form in (LIQUID, TRANSFER):                                                         # dort fehlt vorn nicht das Zweckkonto
        assert additions(line, wiso_text.Target((booking(1, coa=None, form=form),), False))[0][1] == {'recipient': 'Laden', 'iban': 'DE1'}
    assert additions(row(recipient=''), wiso_text.Target((booking(1),), False)) == []
