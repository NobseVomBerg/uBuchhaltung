# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Das Ergebnis des Imports aus der Datenbank auf der Seite *Daten*: kurz, der Rest eingeklappt.

Zu sehen sind die gelesene Datei, eine Zeile mit den Zählungen der Bankbewegungen und – weil dann nichts importiert ist – eine unpassende Datenbank.
Alles Weitere steht in zwei eingeklappten Gruppen: „Bitte prüfen“ (was nachzusehen ist) und „Hinweise“ (was der Import nur mitteilt), jede mit der
Zahl ihrer Punkte. Kein Text geht dabei verloren, und der Kasten des Textimports bleibt, wie er ist.
"""
import json
import os
import re

import pytest

import userctx
from server.pages_miscellaneous import (PageMiscellaneous, _fdb_bank_items, _fdb_bank_lines, _fdb_bank_summary, _import_notice_items, _import_notices,
                                        _notice_groups)

FDB, TEXT = 'wiso_fdb_result.json', 'wiso_import_result.json'
WARN_OPEN, INFO_OPEN = '<details><summary class="warnColor">⚠️ Bitte prüfen (', '<details><summary>ℹ️ Hinweise ('


def _store(name, result):
    os.makedirs(userctx.user_data_dir(), exist_ok=True)
    with open(os.path.join(userctx.user_data_dir(), name), 'w', encoding='utf-8') as handle:
        json.dump(result, handle)


def _box(db):
    """Der Kasten „Import aus der Datenbank“ der Seite, ab der Zeile „Zuletzt gelesen“."""
    page = PageMiscellaneous(db)
    start = page.index('Zuletzt gelesen')
    return page[start:page.index('Datensicherung', start)]


def _group(box, opening):
    """Inhalt einer eingeklappten Gruppe: von ihrer Überschrift bis zum Beginn der nächsten Gruppe bzw. zum Ende des Kastens."""
    start = box.index(opening)
    other = INFO_OPEN if opening == WARN_OPEN else WARN_OPEN
    end = box.find(other, start)
    return box[start:end if end > start else len(box)]


# ── Die Bausteine ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_the_items_joined_are_the_text_the_other_box_shows():
    result = {'negative_gross': 2, 'legacy_mirrors': 3, 'regrouped_rows': 4, 'bank_movements': 5, 'bank_entries_linked': 6, 'bank_unbalanced': 1}
    items = _import_notice_items(result)
    assert [kind for kind, _html in items] == ['warn', 'info', 'info', 'info', 'warn']
    assert ''.join(html for _kind, html in items) == _import_notices(result)
    assert ''.join(html for _kind, html in _fdb_bank_items(result)) == _fdb_bank_lines(result)
    assert _import_notice_items({}) == [] and _fdb_bank_items({}) == []


@pytest.mark.parametrize('key, kind', [
    ('uncommitted_records', 'info'), ('unreadable_versions', 'warn'), ('unknown_tx_state', 'warn'), ('negative_gross', 'warn'),
    ('orphaned_rows_count', 'warn'), ('depreciation_conflicts', 'warn'), ('regrouped_rows', 'info'), ('legacy_stock_rows', 'info'),
    ('legacy_mirrors', 'info'), ('subaccount_rows', 'info'), ('future_depreciations_skipped', 'info'), ('future_depreciations_kept', 'info'),
    ('datev_keys_filled', 'info'), ('datev_key_rate_mismatches', 'info'), ('datev_no_key_marked', 'info'), ('private_shares_set', 'info'),
    ('private_share_conflicts', 'info'), ('datev_numbers_set', 'info'), ('bank_movements', 'info'),
    ('bank_lines_unassigned', 'warn'), ('bank_lines_blocked', 'warn'), ('bank_lines_unusable', 'warn'), ('bank_lines_booked', 'info'),
    ('bank_booked_in_app', 'warn'), ('bank_movements_differ', 'warn'), ('bank_entries_missing', 'warn'), ('bank_unbalanced', 'warn')])
def test_each_counter_gives_one_item_of_its_kind(key, kind):
    (item,) = _import_notice_items({key: 2})
    assert item[0] == kind and item[1].startswith('<') and item[1].endswith('>')


@pytest.mark.parametrize('key, kind', [('bank_accounts_created', 'info'), ('bank_accounts_declined', 'warn')])
def test_a_list_of_accounts_gives_one_item_of_its_kind(key, kind):
    assert [item_kind for item_kind, _html in _import_notice_items({key: [1800]})] == [kind]


def test_the_groups_come_folded_with_their_count_and_the_warnings_first():
    html = _notice_groups([('info', '<p>eins</p>'), ('warn', '<p>zwei</p>'), ('info', '<p>drei</p>')])
    assert html == (WARN_OPEN + '1)</summary><p>zwei</p></details>' + INFO_OPEN + '2)</summary><p>eins</p><p>drei</p></details>')
    assert '<details open' not in html
    assert _notice_groups([]) == ''
    assert _notice_groups([('info', '<p>eins</p>')]) == INFO_OPEN + '1)</summary><p>eins</p></details>'
    assert _notice_groups([('warn', '<p>zwei</p>')]) == WARN_OPEN + '1)</summary><p>zwei</p></details>'


def test_the_line_of_the_bank_movements_carries_only_the_counts():
    assert _fdb_bank_summary({'bank_movements': 7, 'bank_entries_linked': 5, 'bank_movements_open': 2}) == '<p>7 Bankbewegungen, 5 Buchungssätze daran, 2 offen.</p>'
    assert _fdb_bank_summary({'bank_movements': 7, 'bank_entries_linked': 5}) == '<p>7 Bankbewegungen, 5 Buchungssätze daran.</p>'
    assert _fdb_bank_summary({'bank_movements': 1}) == '<p>1 Bankbewegungen, 0 Buchungssätze daran.</p>'


@pytest.mark.parametrize('result', [{}, {'bank_movements': 0, 'bank_entries_linked': 4}, {'bank_movements': '<b>3</b>'}, {'bank_movements': True},
                                    {'bank_movements': -2}, {'bank_movements_open': 3}], ids=['leer', 'null', 'Text', 'bool', 'negativ', 'nur-offen'])
def test_there_is_no_line_without_new_bank_movements(result):
    assert _fdb_bank_summary(result) == ''


def test_a_changed_result_file_gives_no_markup_in_the_line():
    html = _fdb_bank_summary({'bank_movements': 3, 'bank_entries_linked': '<b>4</b>', 'bank_movements_open': [1]})
    assert html == '<p>3 Bankbewegungen, 0 Buchungssätze daran.</p>'


# ── Die Seite ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_the_box_shows_the_file_and_the_counts_and_folds_the_rest(tmp_db):
    _store(FDB, {'file': 'DB1.FDB', 'bank_movements': 7, 'bank_entries_linked': 5, 'bank_movements_open': 2, 'bank_accounts_created': [1800],
                 'bank_lines_cash': 3, 'bank_unbalanced': 1, 'future_depreciations_skipped': 4, 'invoice_warnings': ['Rechnung 1: <i>Hinweis</i>'],
                 'asset_warnings': ['Anlage A', 'Anlage B'], 'created_coa': {'6805': 'Telefon'}})
    box = _box(tmp_db)

    visible = box[:box.index('<details')]
    assert '<code>DB1.FDB</code>' in visible and '<p>7 Bankbewegungen, 5 Buchungssätze daran, 2 offen.</p>' in visible
    assert '⚠️' not in visible and 'ℹ️' not in visible and '<h3>' not in visible

    warnings, notes = _group(box, WARN_OPEN), _group(box, INFO_OPEN)
    assert warnings.startswith(WARN_OPEN + '3)</summary>') and notes.startswith(INFO_OPEN + '4)</summary>')
    assert box.index(WARN_OPEN) < box.index(INFO_OPEN)
    for fragment in ('Bei 1 Bankbewegungen dieses Imports', 'Auffälligkeiten bei Rechnungen', 'Rechnung 1: &lt;i&gt;Hinweis&lt;/i&gt;', 'Anlage B'):
        assert fragment in warnings and fragment not in notes
    for fragment in ('Zahlungskonto aus der Datenbank angelegt: 1800', '7 Bankbewegungen aus den Kontoumsätzen',
                     '4 vorausgeplante AfA-Sätze', 'Neu angelegte SKR-Konten'):
        assert fragment in notes and fragment not in warnings
    assert '<i>Hinweis</i>' not in box and '<details open' not in box
    assert 'liegen auf einer Kasse' not in box                                   # der Schlüssel ``bank_lines_cash`` ist entfallen und wird nicht mehr gezeigt
    assert box.count('<details') == box.count('</details>') == 2


def test_a_result_without_anything_to_report_shows_no_group(tmp_db):
    _store(FDB, {'file': 'DB1.FDB', 'imported': 3})
    box = _box(tmp_db)
    assert '<code>DB1.FDB</code>' in box and '<details' not in box and 'Bankbewegungen' not in box[:box.index('</div>')]


def test_only_warnings_or_only_notes_give_one_group(tmp_db):
    _store(FDB, {'file': 'DB1.FDB', 'bank_unbalanced': 2})
    box = _box(tmp_db)
    assert WARN_OPEN + '1)</summary>' in box and INFO_OPEN not in box
    _store(FDB, {'file': 'DB1.FDB', 'legacy_mirrors': 2})
    box = _box(tmp_db)
    assert INFO_OPEN + '1)</summary>' in box and WARN_OPEN not in box


def test_a_database_that_does_not_fit_stays_visible(tmp_db):
    """Dann ist nichts importiert: Das steht nicht eingeklappt."""
    _store(FDB, {'file': 'DB1.FDB', 'blocker': ['Tabelle <b>X</b> fehlt'], 'hints': ['Teil Y fehlt']})
    box = _box(tmp_db)
    visible = box[:box.index('<details')]
    assert 'Diese Datenbank passt nicht zum Importmodul' in visible and 'Tabelle &lt;b&gt;X&lt;/b&gt; fehlt' in visible
    assert 'Teil Y fehlt' not in visible and 'Teil Y fehlt' in _group(box, INFO_OPEN)


def test_the_lists_inside_a_group_stay_folded_lists(tmp_db):
    """Die Listen „Welche Buchungen das waren“, „Möglicherweise doppelt“ und „Abweichende Form“ bleiben eigene Klappen – jetzt in ihrer Gruppe."""
    row = {'id': 7, 'date': '2026-01-02', 'amount': 30.0, 'text': 'Text'}
    _store(FDB, {'file': 'DB1.FDB', 'adopted': 1, 'adopted_rows': [row], 'possible_duplicates': [row], 'possible_duplicates_count': 1,
                 'form_conflicts': [dict(row, stored='transfer', fresh='purpose_first')], 'form_conflicts_count': 1})
    box = _box(tmp_db)
    assert box.count('<details') == box.count('</details>') == 5
    warnings, notes = _group(box, WARN_OPEN), _group(box, INFO_OPEN)
    assert warnings.startswith(WARN_OPEN + '2)</summary>') and notes.startswith(INFO_OPEN + '1)</summary>')
    assert '<details><summary>Möglicherweise doppelt (1)</summary>' in warnings and '<details><summary>Abweichende Form (1)</summary>' in warnings
    assert '<details><summary>Welche Buchungen das waren</summary>' in notes


def test_the_box_of_the_text_import_is_not_folded(tmp_db):
    _store(TEXT, {'negative_gross': 3, 'legacy_mirrors': 2})
    page = PageMiscellaneous(tmp_db)
    assert 'Negative Bruttobeträge' in page and WARN_OPEN not in page and INFO_OPEN not in page


@pytest.mark.parametrize('value', [None, 'x', 7, [], [1, 2]], ids=['null', 'Text', 'Zahl', 'leer', 'Liste'])
def test_a_result_file_that_is_no_object_or_carries_odd_lists_does_not_break_the_page(tmp_db, value):
    _store(FDB, {'file': 'DB1.FDB', 'invoice_warnings': value if isinstance(value, list) else [], 'orphaned_rows': value, 'bank_accounts_created': value})
    assert 'Zuletzt gelesen' in PageMiscellaneous(tmp_db)


def test_the_groups_use_no_inline_style(tmp_db):
    _store(FDB, {'file': 'DB1.FDB', 'bank_unbalanced': 2, 'legacy_mirrors': 2})
    box = _box(tmp_db)
    assert not re.search(r'<(details|summary)[^>]*style=', box)
