# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Wer den Datenordner lesen darf (``userctx.create_data_root``, ``userctx.open_to_others``).

Die App legt ihn unter Linux und macOS nur für den eigenen Benutzer an (0700). Einen vorhandenen fasst sie nie an – seine Rechte hat der Betreiber gesetzt oder
Docker, und eine Sicherung von außen kann davon abhängen –; steht er anderen Benutzern des Rechners offen, sagt der Start es mit dem Befehl dagegen.
"""
import os
import stat
import subprocess
import sys

import pytest

import auth
import userctx
from server import app as server_app
from tests.conftest import PROJECT_ROOT

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Rechte wie unter POSIX')


@pytest.fixture(autouse=True)
def usual_umask():
    before = os.umask(0o022)
    yield
    os.umask(before)


@pytest.fixture
def outside_a_container(monkeypatch):
    """Die Prüfung antwortet wie auf einem gewöhnlichen Rechner, auch wenn die Tests selbst im Container laufen."""
    real = os.path.exists
    monkeypatch.setattr(os.path, 'exists', lambda path: False if path in ('/.dockerenv', '/run/.containerenv') else real(path))


def rights(path):
    return stat.S_IMODE(os.stat(path).st_mode)


# ── Anlegen ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize('create', [
    userctx.create_data_root, lambda: userctx.set_mode('multi'), server_app._ensure_directories, lambda: auth.create_user('alice', 'geheim123'),
], ids=['ausdrücklich', 'Konfiguration', 'Start', 'Benutzer'])
def test_whoever_creates_the_data_root_closes_it(create):
    assert not os.path.exists(userctx.DATA_ROOT)
    create()
    assert rights(userctx.DATA_ROOT) == 0o700


@pytest.mark.parametrize('given', [0o755, 0o750, 0o770, 0o777, 0o700])
def test_an_existing_data_root_keeps_its_rights(given):
    os.makedirs(userctx.DATA_ROOT)
    os.chmod(userctx.DATA_ROOT, given)
    userctx.create_data_root()
    userctx.set_mode('multi')
    server_app._ensure_directories()
    auth.create_user('alice', 'geheim123')
    assert rights(userctx.DATA_ROOT) == given


def test_the_first_start_leaves_a_closed_data_root(tmp_path):
    """Der echte Einstieg in seiner Reihenfolge: ``main.py`` in einem leeren Ordner, bis zum Binden des Ports."""
    code = ("import runpy, sys; from server import app; app.build_server = lambda *args: sys.exit(0); sys.argv = ['main.py']; "
            f"runpy.run_path({os.path.join(PROJECT_ROOT, 'main.py')!r}, run_name='__main__')")
    done = subprocess.run([sys.executable, '-c', code], cwd=tmp_path, env={**os.environ, 'PYTHONPATH': PROJECT_ROOT, 'PYTHONDONTWRITEBYTECODE': '1'},
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert rights(tmp_path / 'data') == 0o700
    assert 'HINWEIS' not in done.stdout


# ── Der Hinweis ──────────────────────────────────────────────────────────────
@pytest.fixture
def world_readable(tmp_path, monkeypatch, outside_a_container):
    """Ein Datenordner, bis zu dem jeder kommt: ``tmp_path`` liegt unter Ordnern, die pytest nur für sich öffnet – darum endet der Weg nach oben hier."""
    root = tmp_path / 'offen' / 'data'
    root.mkdir(parents=True)
    os.chmod(root, 0o755)
    os.chmod(root.parent, 0o755)
    monkeypatch.setattr(userctx, 'DATA_ROOT', str(root))
    real, top = os.path.dirname, str(tmp_path / 'offen')
    monkeypatch.setattr(userctx.os.path, 'dirname', lambda path: path if path == top else real(path))
    return root


@pytest.mark.parametrize('given, expected', [(0o755, True), (0o705, True), (0o704, True), (0o701, True), (0o750, False), (0o770, False), (0o700, False)])
def test_what_counts_is_what_others_may_do(world_readable, given, expected):
    os.chmod(world_readable, given)
    assert userctx.open_to_others() is expected


def test_a_closed_folder_above_is_enough(world_readable):
    assert userctx.open_to_others() is True
    os.chmod(world_readable.parent, 0o700)
    assert userctx.open_to_others() is False


@pytest.mark.parametrize('mark', ['/.dockerenv', '/run/.containerenv'])
def test_in_a_container_the_rights_say_nothing(world_readable, monkeypatch, mark):
    monkeypatch.setattr(os.path, 'exists', lambda path: path == mark)
    assert userctx.open_to_others() is False


def test_without_a_data_root_there_is_nothing_to_say(monkeypatch, tmp_path, outside_a_container):
    monkeypatch.setattr(userctx, 'DATA_ROOT', str(tmp_path / 'fehlt'))
    assert userctx.open_to_others() is False


@pytest.mark.parametrize('is_open', [True, False])
def test_the_start_names_the_command(monkeypatch, capsys, tmp_path, is_open):
    monkeypatch.setattr(userctx, 'DATA_ROOT', str(tmp_path / 'mit Leerzeichen'))
    monkeypatch.setattr(userctx, 'open_to_others', lambda: is_open)

    def stop(*args):
        raise SystemExit
    monkeypatch.setattr(server_app, 'build_server', stop)
    with pytest.raises(SystemExit):
        server_app.run_server(host='127.0.0.1', port=1)
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith('HINWEIS')]
    folder = os.path.realpath(tmp_path / 'mit Leerzeichen')
    assert lines == ([f"HINWEIS: Andere Benutzer dieses Rechners können den Datenordner lesen ({folder}). Nur für den eigenen Benutzer: chmod 700 '{folder}'"] if is_open else [])
