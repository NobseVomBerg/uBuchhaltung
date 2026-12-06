# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die eigene Firma der Demodaten trägt ein Logo (``seed_data/test/demo_logo.png``, gezeichnet von ``tools/make_demo_logo.py``).

* Beim Anlegen der Demodaten legt die App die Datei selbst im ``logos``-Ordner des Benutzers ``demo`` ab und trägt den logischen
  Pfad bei der eigenen Firma ein; die Rechnungsseite und das PDF finden sie über die üblichen Prüfstellen.
* Die Datei hält die Regeln für Logos ein: PNG nach Endung und Kennbytes, weit unter der Größengrenze.
* Fehlt die Datei im Paket, entstehen die Demodaten trotzdem – ohne Logo, ohne Ordner.
* Der Logo-Upload eines Besuchers bleibt im Demo-Modus gesperrt (``tests/test_demo_uploads_closed.py``); die Testdaten selbst
  (``load_test_seed_data``) tragen weiter kein Logo.
* ``Database.set_contact_logo`` ändert nur das Logo.

Alle Namen sind erfunden.
"""
import importlib.util
import io
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from PIL import Image

import demo
from demo import seed as demo_seed
import userctx
from export.pdf_core import logo_content_matches, logo_extension, resolve_logo_path
from server.handlers import LOGO_DEMO_REFUSED, MAX_LOGO_BYTES
from tests.http_client import get

ROOT = Path(__file__).resolve().parent.parent
LOGICAL = f'data/logos/{demo.DEMO_LOGO_NAME}'


@pytest.fixture
def seeded(monkeypatch):
    """Demodaten über den Startweg, nur mit den Testdaten (ohne das große Szenario)."""
    monkeypatch.setenv(demo.ENV_VAR, '1')
    monkeypatch.setattr(demo_seed, 'load_demo_scenario', lambda db: None)
    assert demo.prepare(log=lambda message: None) == demo.SEEDED
    return Path(userctx.DATA_ROOT) / 'users' / 'demo'


def own_logos(folder):
    with closing(sqlite3.connect(str(folder / 'buch.db'))) as conn:
        return [row[0] for row in conn.execute("SELECT Logo FROM Contacts WHERE ContactType = 'own'")]


def test_the_seeded_demo_company_carries_the_logo(seeded):
    stored = seeded / 'logos' / demo.DEMO_LOGO_NAME

    assert os.listdir(seeded / 'logos') == [demo.DEMO_LOGO_NAME]
    assert stored.read_bytes() == Path(demo.DEMO_LOGO).read_bytes()
    assert own_logos(seeded) == [LOGICAL]
    userctx.set_user(demo.USERNAME)
    try:
        assert os.path.realpath(resolve_logo_path(LOGICAL)) == os.path.realpath(stored)
    finally:
        userctx.set_user(None)


def test_the_logo_is_served_like_an_uploaded_one_and_the_upload_stays_closed(server_port, seeded):
    response = get(server_port, f'/{LOGICAL}')
    page = get(server_port, '/invoice')

    assert response.status == 200 and response.headers['Content-Type'] == 'image/png'
    assert response.body == Path(demo.DEMO_LOGO).read_bytes()
    assert page.status == 200 and LOGICAL in page.text
    assert get(server_port, '/data/logos/anderes.png').status == 404
    assert LOGO_DEMO_REFUSED                                 # der Upload eines Besuchers bleibt gesperrt (eigener Test)


def test_the_logo_file_keeps_the_rules_for_logos():
    data = Path(demo.DEMO_LOGO).read_bytes()
    image = Image.open(io.BytesIO(data))

    assert logo_extension(demo.DEMO_LOGO_NAME) == '.png' and logo_content_matches('.png', data)
    assert len(data) < 100_000 < MAX_LOGO_BYTES
    assert image.format == 'PNG' and image.mode == 'RGBA' and image.size == (600, 320)       # 150×80, vierfach
    assert image.getpixel((0, 0))[3] == 0                    # durchsichtiger Hintergrund: Das Rechnungsblatt ist weiß


def test_the_drawing_tool_writes_exactly_this_file():
    spec = importlib.util.spec_from_file_location('make_demo_logo_tool', ROOT / 'tools' / 'make_demo_logo.py')
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)

    assert os.path.realpath(tool.TARGET) == os.path.realpath(demo.DEMO_LOGO) and tool.SIZE == (600, 320)
    assert os.path.realpath(demo.DEMO_LOGO) == os.path.realpath(ROOT / 'seed_data' / 'test' / 'demo_logo.png')


def test_without_the_file_the_demo_is_seeded_without_a_logo(monkeypatch, tmp_path):
    monkeypatch.setenv(demo.ENV_VAR, '1')
    monkeypatch.setattr(demo_seed, 'load_demo_scenario', lambda db: None)
    monkeypatch.setattr(demo, 'DEMO_LOGO', str(tmp_path / 'fehlt.png'))

    assert demo.prepare(log=lambda message: None) == demo.SEEDED

    folder = Path(userctx.DATA_ROOT) / 'users' / 'demo'
    assert (folder / demo.MARKER_FILE).is_file() and not (folder / 'logos').exists()
    assert own_logos(folder) in ([''], [None])


def test_the_test_data_themselves_carry_no_logo(db_with_coa):
    own = db_with_coa.fetch_contacts('own')

    assert own and all(not row[13] for row in own)           # Index 13: Logo


def test_setting_the_logo_changes_nothing_else(db_with_coa):
    contact_id = db_with_coa.fetch_contacts('own')[0][0]
    before = db_with_coa.get_contact_by_id(contact_id)

    assert db_with_coa.set_contact_logo(contact_id, LOGICAL) is True
    after = db_with_coa.get_contact_by_id(contact_id)

    assert after[13] == LOGICAL
    assert [value for index, value in enumerate(after) if index != 13] == [value for index, value in enumerate(before) if index != 13]
    assert db_with_coa.set_contact_logo(987654, LOGICAL) is False
    assert db_with_coa.set_contact_logo(contact_id, None) is True and not db_with_coa.get_contact_by_id(contact_id)[13]
