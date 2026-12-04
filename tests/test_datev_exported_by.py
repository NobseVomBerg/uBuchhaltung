# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Tests für das Vorlauf-Feld „Exportiert von“ des DATEV-Stapels (Feld 9, Einstellung ``datev_exported_by``, seit 2.12.1).

* **``datev_keys.exported_by``:** nimmt einen Text von 1 bis 25 druckbaren Zeichen ohne ``"`` und ``;`` an, der nicht mit ``=``, ``+``, ``-`` oder ``@`` beginnt und sich in Latin-1 schreiben lässt (Rand wird
  abgeschnitten) – alles andere ist ``None``.
* **``export_to_datev(exported_by=…)``:** Feld 9 des Vorlaufs ist der Text; ohne Angabe und mit jedem ungültigen Wert ``uBuchhaltung``. Alle anderen Felder des
  Vorlaufs und alle Datenzeilen bleiben gleich.
* **Handler:** Das Formularfeld ``exported_by`` wird gespeichert, ein leeres löscht die Einstellung, fehlt es, bleibt sie; ein ungültiger Wert bricht ab (fester
  Satz, nie der Wert in der Adresse, nichts exportiert, nichts gespeichert). Gespeichert wird auch, wenn der Export erst nach der Bestätigung läuft.
* **Seite:** das Formular hat das Feld mit ``maxlength="25"`` und dem maskierten Wert; ein per SQL gesetzter ungültiger Wert steht nirgends.

Alle Werte sind erfunden.
"""
import re
import urllib.parse

import pytest

import server.handlers as handlers
from db import datev_keys
from db.settings import SETTING_DATEV_EXPORTED_BY
from export import datev
from server.pages_miscellaneous import PageMiscellaneous
from tests.datev_helpers import confirmed_export, datev_post, is_confirm_redirect
from tests.entry_form_helpers import execute, query
from tests.test_datev_private_share import LIQUID, NUMBERS, _cost
from tests.test_datev_transfer_duplicates import PERIOD, _bank, _book_transfer, world  # noqa: F401

_C_EXPORTED_BY, _C_STAMP = 8, 5
DEFAULT = '"uBuchhaltung"'
NAME = 'Erika Beispiel'


# ── datev_keys.exported_by ───────────────────────────────────────────────────

@pytest.mark.parametrize('value, expected', [
    ('Erika Beispiel', 'Erika Beispiel'),
    ('Jörg Müller-Ärmel', 'Jörg Müller-Ärmel'),
    ('A' * 25, 'A' * 25),
    ('  Erika Beispiel \t', 'Erika Beispiel'),
    ('\nErika\n', 'Erika'),
    ('X', 'X'),
    (' ' + 'B' * 25 + ' ', 'B' * 25),
], ids=['Name', 'Umlaute-Bindestrich', '25-Zeichen', 'Rand', 'Zeilenwechsel-am-Rand', 'ein-Zeichen', '25-Zeichen-mit-Rand'])
def test_a_valid_text_is_taken_without_its_margin(value, expected):
    assert datev_keys.exported_by(value) == expected


@pytest.mark.parametrize('value', [
    '', '   ', ' \t\n', 'A' * 26, 'Erika "E" Beispiel', 'Erika;Beispiel', 'Erika\nBeispiel', 'Erika\tBeispiel', 'Erika\rBeispiel', 'Erika\x00',
    'Иван', 'Erika €uro ☃', 5, 25, 1.5, None, True, b'Erika', ['Erika'], ('Erika',),
    '=1+1', '+49 Erika', '-Erika', '@Erika', ' =Erika', 'Erika €', 'Erika…', 'Erika – Beispiel',
], ids=['leer', 'Leerraum', 'Leerraum-gemischt', '26-Zeichen', 'Anfuehrungszeichen', 'Semikolon', 'Zeilenwechsel', 'Tabulator', 'Wagenruecklauf', 'Nullzeichen',
        'kyrillisch', 'ausserhalb-cp1252', 'Zahl', 'Zahl-25', 'Kommazahl', 'None', 'bool', 'bytes', 'Liste', 'Tupel',
        'Gleichheitszeichen-vorn', 'Plus-vorn', 'Minus-vorn', 'At-vorn', 'Gleichheitszeichen-nach-Rand', 'Eurozeichen', 'Auslassungspunkte', 'Halbgeviertstrich'])
def test_anything_else_is_no_text(value):
    assert datev_keys.exported_by(value) is None


def test_the_constants_are_what_the_form_says():
    assert datev_keys.EXPORTED_BY_MAX == 25 and datev_keys.EXPORTED_BY_DEFAULT == 'uBuchhaltung'


# ── export_to_datev ──────────────────────────────────────────────────────────

def _export(**kwargs):
    csv_bytes, _ids = datev.export_to_datev([_cost()], NUMBERS, *PERIOD, liquid_coa_ids=LIQUID, **kwargs)
    return [line for line in csv_bytes.decode('cp1252').split('\r\n') if line]


def _without_stamp(line):
    fields = line.split(';')
    del fields[_C_STAMP]
    return fields


def test_without_a_value_the_front_matter_names_the_program():
    lines = _export()
    assert lines[0].split(';')[_C_EXPORTED_BY] == DEFAULT
    assert _export(exported_by=None)[0].split(';')[_C_EXPORTED_BY] == DEFAULT


@pytest.mark.parametrize('value, written', [
    (NAME, f'"{NAME}"'), ('Jörg Müller-Ärmel', '"Jörg Müller-Ärmel"'), ('A' * 25, '"' + 'A' * 25 + '"'), ('  Erika  ', '"Erika"'),
], ids=['Name', 'Umlaute', '25-Zeichen', 'Rand'])
def test_a_valid_text_is_field_nine_of_the_front_matter(value, written):
    lines = _export(exported_by=value)
    assert lines[0].split(';')[_C_EXPORTED_BY] == written


@pytest.mark.parametrize('value', ['', '   ', 'A' * 26, 'Erika "E"', 'Erika;Beispiel', 'Erika\nBeispiel', 'Erika\tBeispiel', 'Иван', 5, b'Erika', ['Erika'], True],
                         ids=['leer', 'Leerraum', '26-Zeichen', 'Anfuehrungszeichen', 'Semikolon', 'Zeilenwechsel', 'Tabulator', 'kyrillisch', 'Zahl', 'bytes', 'Liste', 'bool'])
def test_any_invalid_value_gives_the_name_of_the_program_and_never_appears_in_the_stack(value):
    lines = _export(exported_by=value)
    assert lines[0].split(';')[_C_EXPORTED_BY] == DEFAULT
    if isinstance(value, str) and value.strip():
        assert value.strip() not in '\n'.join(lines)
    assert lines[0].count(';') == _export()[0].count(';')


@pytest.mark.parametrize('value', [NAME, 'A' * 25, None, '', 'A' * 26, 'a;b'], ids=['Name', '25', 'None', 'leer', '26', 'Semikolon'])
def test_every_other_field_of_the_front_matter_and_all_data_rows_stay_the_same(value):
    base, other = _export(), _export(exported_by=value)
    assert len(other) == len(base) and other[1:] == base[1:]
    a, b = _without_stamp(base[0]), _without_stamp(other[0])
    index = _C_EXPORTED_BY - 1
    assert a[:index] + a[index + 1:] == b[:index] + b[index + 1:]


# ── Handler ──────────────────────────────────────────────────────────────────

def _stack(world, **more):
    """Der Export über den Handler, mit Bestätigung falls nötig: die Vorlauf-Zeile als Felder."""
    first = handlers.handle_datev_export(world.db, datev_post(*PERIOD, **more))
    if is_confirm_redirect(first):
        raise AssertionError(first)
    assert isinstance(first[0], bytes), first
    return first[0].decode('cp1252').split('\r\n')[0].split(';')


def _booked(world):
    _book_transfer(world)


def _exports(world):
    return query(world.db, 'SELECT Booking_ID FROM BookingExports')


def test_a_valid_field_is_saved_and_stands_in_the_front_matter(world):
    _booked(world)
    head = _stack(world, exported_by=NAME)
    assert head[_C_EXPORTED_BY] == f'"{NAME}"' and world.db.get_setting(SETTING_DATEV_EXPORTED_BY) == NAME


def test_the_value_is_saved_without_its_margin(world):
    _booked(world)
    head = _stack(world, exported_by='  Erika Beispiel  ')
    assert head[_C_EXPORTED_BY] == f'"{NAME}"' and world.db.get_setting(SETTING_DATEV_EXPORTED_BY) == NAME


def test_without_the_field_the_saved_setting_stays_and_stands_in_the_front_matter(world):
    _booked(world)
    world.db.set_setting(SETTING_DATEV_EXPORTED_BY, NAME)
    head = _stack(world)
    assert head[_C_EXPORTED_BY] == f'"{NAME}"' and world.db.get_setting(SETTING_DATEV_EXPORTED_BY) == NAME


def test_an_empty_field_deletes_the_setting_and_the_name_of_the_program_stands_again(world):
    _booked(world)
    world.db.set_setting(SETTING_DATEV_EXPORTED_BY, NAME)
    for empty in ('', '   '):
        world.db.set_setting(SETTING_DATEV_EXPORTED_BY, NAME)
        head = _stack(world, exported_by=empty)
        assert head[_C_EXPORTED_BY] == DEFAULT and world.db.get_setting(SETTING_DATEV_EXPORTED_BY) is None


def test_an_empty_field_without_a_setting_changes_nothing(world):
    _booked(world)
    head = _stack(world, exported_by='')
    assert head[_C_EXPORTED_BY] == DEFAULT and world.db.get_setting(SETTING_DATEV_EXPORTED_BY) is None


def test_a_new_value_replaces_the_saved_one(world):
    _booked(world)
    world.db.set_setting(SETTING_DATEV_EXPORTED_BY, 'Alt')
    head = _stack(world, exported_by=NAME)
    assert head[_C_EXPORTED_BY] == f'"{NAME}"' and world.db.get_setting(SETTING_DATEV_EXPORTED_BY) == NAME


@pytest.mark.parametrize('value', ['Erika ' + 'B' * 21, 'Erika "E" Beispiel', 'Erika;Beispiel', 'Erika\x07Beispiel', 'Erika Иван'],
                         ids=['26-Zeichen', 'Anfuehrungszeichen', 'Semikolon', 'Steuerzeichen', 'kyrillisch'])
def test_an_invalid_value_stops_the_export_and_changes_nothing(world, value):
    _booked(world)
    world.db.set_setting(SETTING_DATEV_EXPORTED_BY, 'Alt')

    result = handlers.handle_datev_export(world.db, datev_post(*PERIOD, exported_by=value))

    assert result[0] == 303 and result[1].startswith('/miscellaneous?datev_export=error&msg=')
    location = result[1]
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)['msg'] == [handlers.DATEV_EXPORTED_BY_INVALID]
    assert 'Erika' not in location and 'Erika' not in urllib.parse.unquote(location)
    assert _exports(world) == []
    assert world.db.get_setting(SETTING_DATEV_EXPORTED_BY) == 'Alt'


def test_an_invalid_value_without_a_saved_setting_saves_nothing(world):
    _booked(world)
    result = handlers.handle_datev_export(world.db, datev_post(*PERIOD, exported_by='A' * 26))
    assert result[0] == 303 and 'datev_export=error' in result[1]
    assert world.db.get_setting(SETTING_DATEV_EXPORTED_BY) is None and _exports(world) == []


def test_the_message_of_the_refusal_is_the_fixed_sentence():
    assert handlers.DATEV_EXPORTED_BY_INVALID == ('Exportiert von: höchstens 25 Zeichen, ohne Anführungszeichen, Semikolon und Sonderzeichen wie das Eurozeichen, '
                                                  'nicht mit =, +, - oder @ am Anfang.')


def test_the_value_is_saved_when_the_export_first_asks_for_a_confirmation_and_the_confirmed_export_carries_it(world):
    _booked(world)
    _bank(world, world.a, '2026-03-05', '-10.00')                               # eine Bankbewegung ohne Buchungssatz: der Export fragt zurück

    asked = handlers.handle_datev_export(world.db, datev_post(*PERIOD, exported_by=NAME))

    assert is_confirm_redirect(asked) and 'datev_export=confirm' in asked[1]
    assert world.db.get_setting(SETTING_DATEV_EXPORTED_BY) == NAME and _exports(world) == []
    assert 'Beispiel' not in urllib.parse.unquote(asked[1].split('msg=')[0])

    result = confirmed_export(world.db, *PERIOD)
    assert isinstance(result[0], bytes), result
    assert result[0].decode('cp1252').split('\r\n')[0].split(';')[_C_EXPORTED_BY] == f'"{NAME}"'


def test_a_value_set_past_the_application_never_stands_in_the_stack(world):
    _booked(world)
    for bad in ('x' * 30, 'Erika "E"', 'Erika;Beispiel'):
        execute(world.db, 'DELETE FROM Settings WHERE Name = ?', (SETTING_DATEV_EXPORTED_BY,))
        execute(world.db, 'INSERT INTO Settings (Name, Value) VALUES (?, ?)', (SETTING_DATEV_EXPORTED_BY, bad))
        head = _stack(world)
        assert head[_C_EXPORTED_BY] == DEFAULT, bad


# ── Seite ────────────────────────────────────────────────────────────────────

_FIELD = re.compile(r'<input type="text" name="exported_by"[^>]*>')


def _field(page):
    found = _FIELD.findall(page)
    assert len(found) == 1, found
    return found[0]


def test_the_form_has_the_field_with_a_maximum_length_and_a_placeholder(tmp_db):
    page = PageMiscellaneous(tmp_db)
    field = _field(page)
    assert 'maxlength="25"' in field and 'placeholder="uBuchhaltung"' in field and 'value=""' in field
    assert 'Exportiert von (Vorlauf)' in page
    assert page.index('name="date_to"') < page.index('name="exported_by"') < page.index('DATEV-CSV exportieren')


def test_the_form_shows_the_saved_value(tmp_db):
    tmp_db.set_setting(SETTING_DATEV_EXPORTED_BY, NAME)
    assert f'value="{NAME}"' in _field(PageMiscellaneous(tmp_db))


def test_a_saved_value_with_markup_characters_is_escaped_in_the_form(tmp_db):
    tmp_db.set_setting(SETTING_DATEV_EXPORTED_BY, 'A<B&C')
    field = _field(PageMiscellaneous(tmp_db))
    assert 'value="A&lt;B&amp;C"' in field and 'A<B' not in field


@pytest.mark.parametrize('bad', ['y' * 30, 'Erika "E" Beispiel', 'Erika;Beispiel'], ids=['30-Zeichen', 'Anfuehrungszeichen', 'Semikolon'])
def test_a_value_set_past_the_application_is_not_in_the_form(tmp_db, bad):
    execute(tmp_db, 'INSERT INTO Settings (Name, Value) VALUES (?, ?)', (SETTING_DATEV_EXPORTED_BY, bad))
    page = PageMiscellaneous(tmp_db)
    assert 'value=""' in _field(page) and bad not in page and 'Erika' not in page
