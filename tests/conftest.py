# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Shared pytest fixtures for uBuchhaltung tests.
"""
import os
import sys
import threading
from types import SimpleNamespace

import pytest

# Ensure the project root is on sys.path so `db`, `importers` etc. are importable.
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import auth
import userctx
from db import Database
from tests import data_guard, installation
from tests.http_client import TIMEOUT

# Das echte Datenverzeichnis der App – Tests schreiben dort nie (data/tests/ ausgenommen).
REAL_DATA = os.path.join(PROJECT_ROOT, 'data')
# Alles rund um Testläufe liegt in diesem einen Unterordner: tmp/ (Arbeitsdaten, nach
# Fehlschlägen zur Fehlersuche, siehe pytest_configure) und cache/ (pytest.ini).
TESTS_DIR = os.path.join(REAL_DATA, 'tests')


def pytest_configure(config):
    """Temporäre Testdaten (DBs, SQL-Protokolle, PDFs) liegen unter
    <Projekt>/data/tests/tmp/pytest-of-<Benutzer>/pytest-N/. Nach einem grünen Lauf ist davon
    nichts mehr da; nach Fehlschlägen bleiben die Verzeichnisse der fehlgeschlagenen Tests aus
    den letzten zwei Läufen liegen (tmp_path_retention_policy/-count in pytest.ini). pytest
    nummeriert die Läufe selbst und räumt ältere mit Sperrdateien auf – gleichzeitige Läufe
    (zwei Agents, IDE und Terminal) stören sich daher nicht. Daneben (data/tests/) liegt der
    pytest-Cache. Eine ausdrücklich übergebene --basetemp oder eine schon gesetzte
    PYTEST_DEBUG_TEMPROOT gewinnt.

    Unter pytest-xdist (``-n 4``, so läuft die CI) legt der Hauptprozess den Lauf an (pytest-N/),
    und jeder Worker bekommt von xdist ein eigenes --basetemp darunter (pytest-N/popen-gwK/): Der
    Worker kehrt oben zurück und erbt PYTEST_DEBUG_TEMPROOT vom Hauptprozess. Ein Worker räumt
    nur die Verzeichnisse seiner eigenen Tests (bestandene sofort); den ganzen Lauf räumt der
    Hauptprozess am Ende ab, wenn alles grün war – kein Worker nimmt einem anderen Daten weg.
    ``tests/test_test_isolation.py`` prüft die Ablage auch in einem Worker."""
    if config.option.basetemp or os.environ.get('PYTEST_DEBUG_TEMPROOT'):
        return
    root = os.path.join(TESTS_DIR, 'tmp')
    try:
        os.makedirs(root, exist_ok=True)
    except OSError:
        return                                    # Projektordner schreibgeschützt: pytests Standard
    os.environ['PYTEST_DEBUG_TEMPROOT'] = root    # pytest liest das erst beim ersten tmp_path
    config.add_cleanup(lambda: os.environ.pop('PYTEST_DEBUG_TEMPROOT', None))


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """Jeder Test arbeitet in einem eigenen Datenverzeichnis unter tmp_path.

    Kein Test darf ins echte data/ des Projektordners schreiben: jeder
    protokollierte Datenbankvorgang (Database._log_sql → DocumentParser) legt
    sql_operations.log/.sql unter userctx.DATA_ROOT ab, standardmäßig './data' –
    auch wenn die Test-DB selbst unter tmp_path liegt. Auf einem Entwicklungsrechner
    sind das die echten Bücher; außerdem verweigert der Demo-Modus danach das
    Befüllen, weil data/ nicht mehr leer ist. Der Wächter _real_data_untouched
    schlägt an, falls doch etwas durchrutscht.

    auth.AUTH_DB ist eine eigene Pfadkonstante (./data/auth.db) und wandert mit.
    Das Verzeichnis wird nicht angelegt: Der Code legt es bei Bedarf selbst an,
    wie bei einer Erstinstallation. Tests mit eigenem Datenbereich (data_root in
    test_auth.py, test_http_guard.py, test_demo.py …) biegen DATA_ROOT danach
    selbst um und bleiben dabei unter tmp_path."""
    root = str(tmp_path / "data")
    monkeypatch.setattr(userctx, "DATA_ROOT", root)
    monkeypatch.setattr(auth, "AUTH_DB", os.path.join(root, "auth.db"))
    return root


@pytest.fixture(autouse=True)
def _neutral_app_mode(_isolated_data_root):
    """Tests modus-neutral halten: Der App-Modus verhält sich wie 'noch nicht
    gewählt' (kein Login), sofern ein Test den Modus nicht selbst über
    userctx.set_mode/DATA_ROOT setzt. Hängt von _isolated_data_root ab, denn der
    Modus-Cache ist je Konfig-Pfad geführt – der Pfad muss schon der des Tests sein."""
    userctx._mode_cache[userctx.config_path()] = None
    userctx.clear()
    yield
    userctx.clear()


@pytest.fixture(autouse=True)
def _fresh_login_throttle():
    """Die Sperre nach Fehlversuchen (``auth.attempt_login``) lebt im Speicher des Prozesses: Ohne Rücksetzen
    sperrten sich Tests, die denselben Benutzernamen mehrfach falsch anmelden, gegenseitig."""
    with auth._login_lock:
        auth._known_failures.clear()
        auth._unknown_failures.clear()
    yield


@pytest.fixture(autouse=True)
def _neutral_environment(monkeypatch):
    """Umgebungsvariablen der App aus dem Aufruf heraushalten: Eine in der Shell des
    Entwicklers gesetzte Freigabeliste oder UBUCHHALTUNG_DEMO würde sonst Hostnamen-
    Prüfung, Banner und Anmeldung der Tests verändern. Tests, die eine Variable
    brauchen, setzen sie selbst (monkeypatch.setenv)."""
    for name in ("UBUCHHALTUNG_ALLOWED_HOSTS", "UBUCHHALTUNG_DEMO"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="session", autouse=True)
def _real_data_untouched():
    """Wächter über das echte <Projekt>/data (ohne data/tests/, siehe tests/data_guard.py):
    vergleicht dessen Zustand vor und nach dem ganzen Lauf. Hat sich etwas geändert, ist das
    ein Fehler beim Abbau des letzten Tests, mit den betroffenen Pfaden in der Meldung.

    Unter pytest-xdist ist jeder Worker eine eigene Sitzung, der Wächter läuft also je Worker: Was
    ein Test ins echte data/ schreibt, meldet der Worker, der ihn ausgeführt hat (sein Schnappschuss
    lag davor) – und jeder andere, dessen Sitzung vorher begann. Dieselbe Datei steht dann mehrfach
    da, beim letzten Test des jeweiligen Workers; der Lauf endet in jedem Fall mit Fehler."""
    before = data_guard.snapshot(REAL_DATA)
    yield
    changes = data_guard.diff(before, data_guard.snapshot(REAL_DATA))
    if changes:
        pytest.fail(data_guard.message(changes, REAL_DATA), pytrace=False)


@pytest.fixture
def tmp_db(tmp_path):
    """Fresh Database instance backed by a temporary file (not in-memory so
    FOREIGN KEYS and migrations work identically to production)."""
    db_file = str(tmp_path / "test_buch.db")
    db = Database(db_name=db_file)
    yield db


@pytest.fixture
def db_with_coa(tmp_db):
    """Database pre-populated with a minimal SKR04 chart-of-accounts and one
    bank account so that WISO imports and EÜR tests have something to resolve
    COA references against."""
    db = tmp_db
    db.load_test_seed_data()
    yield db


def _serve(monkeypatch, tls):
    """Server auf 127.0.0.1 (freier Port) in einem Daemon-Thread starten; liefert (Server, Thread)."""
    from server.app import SimpleWebServer, build_server
    monkeypatch.setattr(SimpleWebServer, "log_message", lambda self, *args, **kwargs: None)
    httpd = build_server("127.0.0.1", 0)
    httpd.tls = tls                  # run_server() setzt das, wenn Zertifikat und Schlüssel vorliegen
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01},
                              daemon=True)
    thread.start()
    return httpd, thread


def _stop(httpd, thread):
    """Den Server beenden und warten, bis jede Verbindung zu ist: Eine Anfrage, die ihren Test überlebt (der Client war schon weg), läse und schriebe danach im echten ``data/``."""
    httpd.shutdown()
    httpd.finish_requests(TIMEOUT)
    with httpd._state:
        httpd._state.wait_for(lambda: not httpd._connections, timeout=TIMEOUT)
    httpd.server_close()
    thread.join(timeout=TIMEOUT)


@pytest.fixture
def server_port(monkeypatch):
    """Echter Server auf 127.0.0.1 (freier Port) in einem Daemon-Thread; liefert den Port.

    Er liest DATA_ROOT, config.json und auth.db wie im Betrieb – der Test richtet die
    Installation vorher ein (``auto_login`` unten, ``tests/installation.py``). Anfragen
    stellt ``tests/http_client.py``."""
    httpd, thread = _serve(monkeypatch, tls=False)
    try:
        yield httpd.server_address[1]
    finally:
        _stop(httpd, thread)


@pytest.fixture
def tls_server_port(monkeypatch):
    """Wie ``server_port``, aber der Server gilt als HTTPS-Server (``httpd.tls = True``, wie nach
    UBUCHHALTUNG_CERT/-KEY): Sitzungs-Cookies bekommen das Secure-Flag. Die Verbindung selbst bleibt
    unverschlüsselt – geprüft wird nur, was der Server in die Antwort schreibt."""
    httpd, thread = _serve(monkeypatch, tls=True)
    try:
        yield httpd.server_address[1]
    finally:
        _stop(httpd, thread)


@pytest.fixture
def auto_login():
    """Der Betrieb für eine Person: eingerichtete Installation, der Administrator ``admin``
    wird automatisch angemeldet (keine Sitzung, kein Passwort). Liefert ``name``, seine
    Datenbank ``db`` (users/admin/buch.db) und ``csrf``, das CSRF-Token dieser Anmeldung
    (an ``auto-login:<Name>`` gebunden, so steht es auch im Meta-Tag jeder Seite);
    ``cookie`` ist leer."""
    installation.set_up()
    return SimpleNamespace(name=installation.ADMIN, db=installation.open_db(installation.ADMIN),
                           csrf=auth.csrf_for(f"auto-login:{installation.ADMIN}"),
                           cookie={})            # kein Cookie nötig, wie bei einer Sitzung nutzbar
