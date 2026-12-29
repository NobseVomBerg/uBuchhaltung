# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Was im Container gilt, an seinen Dateien abgelesen (``Dockerfile``, ``docker-entrypoint.sh``), dazu das Zertifikat aus ``run_https.ps1`` und die Zeitgrenzen der Workflows.

* Der App-Benutzer besitzt nur ``/app/data``: Den Programmcode kann die App lesen, nicht ändern.
* Python ist der erste Prozess des Containers, als root gestartet wie mit ``--user``: Nur so erreicht ``docker stop`` die App selbst (``server.app.run_server``).
* Der Healthcheck fragt eine feste Datei ohne Anmeldung ab, nie eine Seite, die rechnet.
"""
import glob
import os
import re

import pytest

from server import app as server_app
from tests.conftest import PROJECT_ROOT


def text_of(*path):
    with open(os.path.join(PROJECT_ROOT, *path), encoding='utf-8') as file:
        return file.read()


def instructions():
    """Die Anweisungen des Dockerfile, je eine Zeile, ohne Kommentare."""
    lines = [line for line in text_of('Dockerfile').splitlines() if not line.lstrip().startswith('#')]
    return [re.sub(r'\s+', ' ', line).strip() for line in '\n'.join(lines).replace('\\\n', ' ').splitlines() if line.strip()]


def steps(instruction):
    """Die Befehle aller ``RUN``-Anweisungen, die ``instruction`` enthalten, der Reihe nach."""
    return [step.strip() for line in instructions() if line.startswith('RUN ') and instruction in line for step in line[4:].split('&&')]


# ── Der Programmcode ─────────────────────────────────────────────────────────
def test_the_app_owns_nothing_but_its_data():
    owned = re.findall(r'\bchown\b.*', '\n'.join(step for line in instructions() if line.startswith('RUN ') for step in line.split('&&')))
    assert owned == ['chown ubuch:ubuch /app/data']
    assert not any('--chown' in line for line in instructions())


def test_everyone_may_read_the_code_and_only_root_may_change_it():
    order = steps('useradd')
    assert 'chmod -R a+rX,go-w /app' in order and 'python -m compileall -q /app' in order
    # erst der Bytecode, dann die Rechte für alles, zuletzt der Datenordner (sonst nähme ``chmod -R`` ihm die Rechte des Betreibers)
    assert order.index('python -m compileall -q /app') < order.index('chmod -R a+rX,go-w /app') < order.index('chown ubuch:ubuch /app/data')


# ── Der Start ────────────────────────────────────────────────────────────────
def test_python_replaces_the_shell_in_both_cases():
    code = [line.strip() for line in text_of('docker-entrypoint.sh').splitlines() if line.strip() and not line.lstrip().startswith('#')]
    started = [line for line in code if 'main.py' in line]
    assert started == ['exec setpriv --reuid=ubuch --regid=ubuch --init-groups --no-new-privs /usr/local/bin/python /app/main.py', 'exec python main.py']
    assert code[-1] == started[1] and not any(re.match(r'(exec )?su\b', line) for line in code)
    assert code[code.index(started[0]) - 1] == 'export HOME=/home/ubuch USER=ubuch LOGNAME=ubuch'


def test_the_healthcheck_asks_for_a_fixed_file():
    check = next(line for line in instructions() if line.startswith('HEALTHCHECK '))
    asked = re.search(r"\+'(/[^']*)'", check).group(1)
    assert asked == '/favicon.ico' and asked in server_app._OPEN_STATIC_ROUTES


# ── Das selbst-signierte Zertifikat ──────────────────────────────────────────
def test_the_certificate_of_the_script_names_its_host_where_browsers_look():
    script = text_of('run_https.ps1')
    call = next(line for line in script.splitlines() if line.strip().startswith('& openssl req'))
    assert '-addext "subjectAltName=$($names -join \',\')"' in call
    assert '$names = @("DNS:localhost", "IP:127.0.0.1")' in script


# ── Die Workflows ────────────────────────────────────────────────────────────
@pytest.mark.parametrize('name', sorted(os.path.basename(path) for path in glob.glob(os.path.join(PROJECT_ROOT, '.github', 'workflows', '*.yml'))))
def test_every_job_has_a_time_limit(name):
    """Ein Lauf, der hängt, belegt sonst sechs Stunden lang einen Rechner."""
    jobs = re.split(r'^  (?=[\w-]+:$)', text_of('.github', 'workflows', name).split('\njobs:\n')[1], flags=re.M)[1:]
    assert jobs
    for job in jobs:
        limit = re.search(r'^    timeout-minutes: (\d+)$', job, re.M)
        assert limit and 1 <= int(limit.group(1)) <= 60, job.split(':')[0]


def test_the_image_runs_once_before_anyone_gets_it():
    """Die CI baut es bei jedem Push, startet es wie vorgesehen und so eng, wie ``DEPLOYMENT.md`` es beschreibt, und beendet es."""
    job = re.search(r'^  image:\n(?:(?:    .*)?\n)+', text_of('.github', 'workflows', 'tests.yml'), re.M).group(0)
    assert 'run: docker build -t ubuchhaltung:pruefung .' in job and ' if:' not in job.replace(' if [', '')
    assert re.findall(r'^ +check (?=[a-z])(.*)$', job, re.M) == ['standard', 'eng --user 1000:1000 --read-only --tmpfs /tmp --cap-drop ALL']
