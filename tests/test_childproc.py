# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der gemeinsame Läufer für Kindprozesse (``childproc``): Zeitlimit, begrenzte Ausgabe, knappe Umgebung, kein Rest.

Beide Wege, auf denen der Server eine hochgeladene PDF liest (Belegerkennung und Kontoauszüge), starten ihr Kind über ``childproc.run``. Geprüft wird hier der
Läufer selbst mit kleinen Python-Kindern (``python -c``): Das Zeitlimit beendet das Kind – unter POSIX samt dem, was es selbst gestartet hat –, auch ein Kind,
das früh und gut endet, lässt keinen Enkel zurück, der die Rohre hielte (der Aufruf endet sofort mit der Antwort des Kindes), ein Kind, das endlos schreibt,
füllt den Speicher nicht (gehalten werden höchstens ``max_output`` Bytes), das Kind erbt nur die Positivliste der Umgebung, und in jedem Ausgang ist es
eingesammelt und kein Faden des Läufers läuft weiter. Dazu die Grenzen, die ein Kind sich selbst setzt (``limit_memory``, ``limit_cpu``), ihre Messung
(``peak_memory``, ``physical_memory``) und die Kopfzeile der Worker (``read_header``, ``is_timeout``).

Alle Namen und Inhalte sind erfundene Testwerte; kein Test wartet auf eine Uhr länger als ein paar Sekunden.
"""
import json
import logging
import os
import pathlib
import subprocess
import sys
import threading
import time

import pytest

import childproc
from childproc import EXIT, OK, OUTPUT, START, TIME, Result, run

ROOT = pathlib.Path(__file__).resolve().parent.parent
POSIX_ONLY = pytest.mark.skipif(os.name != 'posix', reason='Prozessgruppen und Signale gibt es nur unter POSIX')
LINUX_ONLY = pytest.mark.skipif(not os.path.exists('/proc/self/status'), reason='Zustand und Speicher eines Prozesses stehen unter /proc')


def python(code):
    return [sys.executable, '-c', code]


@pytest.fixture(autouse=True)
def no_thread_of_the_runner_is_left():
    """In jedem Ausgang endet jeder Faden des Läufers – auch nach einem Zeitlimit und nach zu viel Ausgabe."""
    yield
    assert [thread.name for thread in threading.enumerate() if thread.name.startswith('childproc-')] == []


# ── Eingabe und Antwort ──────────────────────────────────────────────────────

def test_the_parts_reach_the_child_in_order_and_its_answer_and_notes_come_back():
    code = 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read().upper()); sys.stderr.write("hinweis")'
    done = run(python(code), (b'abc', bytearray(b'def'), memoryview(b'ghi')), 30, max_output=100)
    assert done == Result(OK, 0, b'ABCDEFGHI', b'hinweis')


def test_a_big_input_reaches_a_child_that_answers_while_it_reads():
    big = b'0123456789abcdef' * (1024 * 1024)                                   # 16 MiB: weit über den Puffern der Rohre
    code = 'import sys; data = sys.stdin.buffer.read(); sys.stdout.write(f"{len(data)} {data.count(b\'f\')}")'
    done = run(python(code), (big[:1000], big[1000:]), 60, max_output=100)
    assert (done.status, done.stdout) == (OK, f'{len(big)} {len(big) // 16}'.encode())


def test_a_child_that_never_reads_its_input_blocks_nothing():
    big = b'x' * (8 * 1024 * 1024)
    started = time.perf_counter()
    done = run(python('import sys; sys.stdout.write("fertig")'), (big,), 30, max_output=100)
    assert (done.status, done.stdout) == (OK, b'fertig')                          # das Schreiben bricht ab, die Antwort des Kindes zählt
    done = run(python('import time; time.sleep(60)'), (big,), 1, max_output=100)  # und eines, das weder liest noch endet: das Zeitlimit gilt auch für das Schreiben
    assert done.status == TIME and time.perf_counter() - started < 15


# ── Zeitlimit ────────────────────────────────────────────────────────────────

@POSIX_ONLY
def test_the_time_limit_ends_the_child_and_no_process_is_left():
    started = time.perf_counter()
    done = run(python('import os, time; print(os.getpid(), flush=True); time.sleep(60)'), (b'',), 3, max_output=100)      # Zeit genug, dass das Kind unter Last anläuft
    assert done.status == TIME and done.returncode < 0                              # von einem Signal beendet
    assert time.perf_counter() - started < 15                                      # nicht die 60 Sekunden des Kindes
    with pytest.raises(ProcessLookupError):
        os.kill(int(done.stdout.split()[0]), 0)                                    # eingesammelt, nicht nur beendet


@POSIX_ONLY
def test_what_the_child_started_ends_with_it_and_does_not_hold_the_call():
    """Ohne die Prozessgruppe hielte der Enkel die Rohre offen, und der Läufer wartete auf seine Fäden (je ``JOIN_TIMEOUT`` Sekunden)."""
    code = ('import subprocess, sys, time\n'
            'subprocess.Popen([sys.executable, "-c", "import time; time.sleep(40)"])\n'
            'print("gestartet", flush=True)\n'
            'time.sleep(60)')
    started = time.perf_counter()
    done = run(python(code), (), 4, max_output=100)
    assert (done.status, done.stdout) == (TIME, b'gestartet\n')
    assert time.perf_counter() - started < 4 + childproc.JOIN_TIMEOUT - 1          # das Zeitlimit und nichts davon, was die Fäden sonst noch abwarten


def has_ended(pid, seconds=15):
    """Der Prozess ist beendet: weg, oder nur noch ein Zombie, den sein neuer Elternprozess (nach dem Ende des Kindes ``init``) noch nicht eingesammelt hat."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            with open(f'/proc/{pid}/stat', 'rb') as handle:
                ended = handle.read().rpartition(b')')[2].split()[0] == b'Z'
        except (FileNotFoundError, ProcessLookupError):         # weg – auch mitten im Lesen (dann ``ESRCH``)
            return True
        if ended or time.monotonic() > deadline:
            return ended
        time.sleep(0.05)


GRANDCHILD = ('import subprocess, sys\n'
              'grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'     # erbt stdout und stderr: hält die Rohre offen
              'sys.stdout.write(str(grandchild.pid)); sys.stdout.flush()\n')


@POSIX_ONLY
@LINUX_ONLY
@pytest.mark.parametrize('ending, status, returncode', [('', OK, 0), ('sys.exit(3)', EXIT, 3)])
def test_a_grandchild_outliving_a_child_that_has_ended_is_ended_and_the_call_does_not_wait_for_it(ending, status, returncode):
    """Das Kind startet einen Enkel, der die Rohre erbt und lange schläft, und endet sofort – gut oder mit Fehlercode. Ohne das Ende der Prozessgruppe auch dann
    hielte der Enkel stdout offen: Der Läufer wartete bis zum Zeitlimit und meldete ``TIME`` statt dessen, was das Kind geantwortet hat."""
    started = time.perf_counter()
    done = run(python(GRANDCHILD + ending), (), 60, max_output=100)
    assert time.perf_counter() - started < 15                                      # nicht das Zeitlimit von 60 Sekunden, nicht der Schlaf des Enkels
    assert (done.status, done.returncode) == (status, returncode) and done.stdout.isdigit()      # die Antwort des Kindes: die Nummer des Enkels
    assert has_ended(int(done.stdout))


@POSIX_ONLY
def test_a_process_group_that_cannot_be_signalled_still_ends_the_child(monkeypatch):
    def refused(pid, sig):
        raise PermissionError(1, 'Operation not permitted')
    monkeypatch.setattr(os, 'killpg', refused)
    started = time.perf_counter()
    done = run(python('import time; time.sleep(60)'), (), 1, max_output=100)
    assert done.status == TIME and done.returncode < 0 and time.perf_counter() - started < 15      # das Kind selbst endet durch ein Signal


def test_the_time_limit_counts_from_the_start_and_a_small_one_is_a_time_out():
    done = run(python('import time; time.sleep(60)'), (), 0.001, max_output=100)
    assert done.status == TIME


# ── Begrenzte Ausgabe ────────────────────────────────────────────────────────

def test_a_child_that_writes_without_end_is_stopped_at_the_limit_and_holds_only_the_limit():
    code = 'import sys\nblock = b"x" * 65536\nwhile True:\n    sys.stdout.buffer.write(block)\n    sys.stdout.buffer.flush()'
    started = time.perf_counter()
    done = run(python(code), (), 30, max_output=100_000)
    assert done.status == OUTPUT and done.stdout == b'x' * 100_000                 # genau so viel gehalten, nie mehr
    assert done.returncode != 0 and time.perf_counter() - started < 15             # beendet, nicht erst nach dem Zeitlimit


def test_the_limit_counts_the_bytes_held_exactly():
    exactly = run(python('import sys; sys.stdout.buffer.write(b"y" * 1000)'), (), 30, max_output=1000)
    assert (exactly.status, len(exactly.stdout)) == (OK, 1000)                     # genau die Grenze: gelesen
    over = run(python('import sys; sys.stdout.buffer.write(b"y" * 1001)'), (), 30, max_output=1000)
    assert (over.status, len(over.stdout)) == (OUTPUT, 1000)                       # ein Byte mehr: zu viel
    nothing = run(python('pass'), (), 30, max_output=0)
    assert (nothing.status, nothing.stdout) == (OK, b'')


def test_stderr_is_held_up_to_its_limit_and_read_to_the_end():
    code = 'import sys; sys.stderr.write("e" * 1_000_000); sys.stdout.write("ok")'
    done = run(python(code), (), 30, max_output=100)
    assert (done.status, done.stdout, len(done.stderr)) == (OK, b'ok', childproc.STDERR_KEEP)    # kein Stau im Rohr, kein Wachsen im Speicher
    assert run(python(code), (), 30, max_output=100, max_stderr=10).stderr == b'e' * 10


# ── Ausgänge ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('ending, returncode', [('sys.exit(3)', 3), ('raise RuntimeError("x")', 1), ('os._exit(7)', 7)])
def test_a_child_that_ends_with_an_error_code_is_exit_even_if_it_answered(ending, returncode):
    code = f'import os, sys; sys.stdout.write("antwort"); sys.stdout.flush(); {ending}'
    done = run(python(code), (), 30, max_output=100)
    assert (done.status, done.returncode, done.stdout) == (EXIT, returncode, b'antwort')


@POSIX_ONLY
def test_a_child_that_a_signal_ended_is_exit():
    done = run(python('import os, signal; os.kill(os.getpid(), signal.SIGKILL)'), (), 30, max_output=100)
    assert (done.status, done.returncode) == (EXIT, -9)


def test_a_command_that_cannot_start_is_start_and_never_an_exception(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger='childproc')
    done = run([str(tmp_path / 'gibt-es-nicht')], (b'x',), 30, max_output=100)
    assert done == Result(START, None, b'', b'')
    assert 'FileNotFoundError' in caplog.text and str(tmp_path) not in caplog.text   # nur der Name der Ausnahme, kein Pfad
    assert run(python('pass'), (), 30, max_output=100, cwd=str(tmp_path / 'fehlt')).status == START   # auch ein Arbeitsordner, den es nicht gibt


def test_a_wrong_argument_is_an_error_before_anything_starts(monkeypatch):
    def started(*args, **kwargs):
        raise AssertionError('es darf kein Prozess starten')
    monkeypatch.setattr(subprocess, 'Popen', started)
    for parts, timeout in (('text', 5), (('text',), 5), ((1,), 5), ((b'x',), 'lange'), ((b'x',), None)):
        with pytest.raises(TypeError):
            run(python('pass'), parts, timeout, max_output=10)


def test_the_child_is_reaped_in_every_outcome(monkeypatch):
    seen = []
    real = subprocess.Popen

    class Recording(real):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            seen.append(self)

    monkeypatch.setattr(subprocess, 'Popen', Recording)
    flood = 'import sys, time; sys.stdout.write("x" * 100); sys.stdout.flush(); time.sleep(60)'
    outcomes = [run(python('pass'), (), 30, max_output=10).status,
                run(python('import time; time.sleep(60)'), (), 0.5, max_output=10).status,
                run(python(flood), (), 30, max_output=10).status,
                run(python('import sys; sys.exit(2)'), (), 30, max_output=10).status]
    assert outcomes == [OK, TIME, OUTPUT, EXIT]
    assert len(seen) == 4 and all(process.returncode is not None for process in seen)     # eingesammelt: kein Zombie


# ── Umgebung ─────────────────────────────────────────────────────────────────

def test_the_list_of_the_environment_is_fixed():
    assert set(childproc.ENV_NAMES) == {'PATH', 'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'SYSTEMROOT', 'TEMP', 'TMP', 'TMPDIR',
                                        'LANG', 'LC_ALL', 'LC_CTYPE', 'TZ', 'PYTHONPATH', 'PYTHONHOME', 'PYTHONUSERBASE'}
    assert len(set(childproc.ENV_NAMES)) == len(childproc.ENV_NAMES)


def test_child_env_passes_exactly_the_names_of_the_list_that_the_server_has():
    source = {name: f'wert-{name}' for name in childproc.ENV_NAMES}
    source.update({'SMTP_PASSWORD': 'geheim', 'UBUCHHALTUNG_ALLOWED_HOSTS': 'x', 'GITHUB_TOKEN': 'geheim', 'VIRTUAL_ENV': '/x', 'LD_PRELOAD': '/x',
                   'path': 'klein'})
    assert childproc.child_env(source) == {name: f'wert-{name}' for name in childproc.ENV_NAMES}
    assert childproc.child_env({}) == {}                                          # was der Server nicht hat, bekommt das Kind nicht
    assert childproc.child_env({'PATH': '/bin', 'SMTP_PASSWORD': 'geheim'}) == {'PATH': '/bin'}


def test_the_child_does_not_inherit_a_secret_but_the_names_of_the_list(monkeypatch):
    monkeypatch.setenv('UB_TEST_SECRET', 'geheim')
    monkeypatch.setenv('SMTP_PASSWORD', 'noch-ein-geheimnis')
    monkeypatch.setenv('LANG', 'C.UTF-8')
    monkeypatch.setenv('TZ', 'Europe/Berlin')
    done = run(python('import json, os; print(json.dumps(dict(os.environ)))'), (), 30, max_output=100_000)
    assert done.status == OK
    seen = json.loads(done.stdout)
    assert 'UB_TEST_SECRET' not in seen and 'SMTP_PASSWORD' not in seen and b'geheim' not in done.stdout
    assert (seen['LANG'], seen['TZ']) == ('C.UTF-8', 'Europe/Berlin')                # die Positivliste kommt an
    assert seen.get('PATH') == os.environ.get('PATH')
    assert set(seen) <= set(childproc.ENV_NAMES)                                      # und sonst nichts (``LC_CTYPE`` steht auf der Liste)


def test_an_environment_given_to_the_runner_replaces_the_default(monkeypatch):
    monkeypatch.setenv('UB_TEST_SECRET', 'geheim')
    done = run(python('import json, os; print(json.dumps(os.environ.get("ONLY")), json.dumps("UB_TEST_SECRET" in os.environ))'), (), 30,
               max_output=1000, env={**childproc.child_env(), 'ONLY': 'ja'})
    assert done.stdout.split() == [b'"ja"', b'false']


# ── Grenzen, die ein Kind sich selbst setzt ──────────────────────────────────

class FakeResource:
    RLIMIT_AS, RLIMIT_CPU, RLIM_INFINITY = 9, 0, -1

    def __init__(self, hard=-1):
        self.hard, self.calls = hard, []

    def getrlimit(self, which):
        return (self.hard, self.hard)

    def setrlimit(self, which, limits):
        self.calls.append((which, limits))


def test_the_memory_limit_is_the_default_or_the_value_given_and_never_above_the_hard_limit(monkeypatch):
    assert childproc.MEMORY_LIMIT == 768 * 1024 * 1024 and childproc.CPU_MARGIN == 5
    fake = FakeResource()
    monkeypatch.setattr(childproc, 'resource', fake)
    assert childproc.limit_memory() == childproc.MEMORY_LIMIT                       # der gesetzte Wert kommt zurück
    assert childproc.limit_memory(4 * 1024 ** 3) == 4 * 1024 ** 3
    childproc.limit_cpu(120)
    assert fake.calls == [(9, (childproc.MEMORY_LIMIT,) * 2), (9, (4 * 1024 ** 3,) * 2), (0, (125, 125))]
    lower = FakeResource(hard=100 * 1024 * 1024)
    monkeypatch.setattr(childproc, 'resource', lower)
    assert childproc.limit_memory(4 * 1024 ** 3) == 100 * 1024 * 1024               # nie über die harte Grenze: dieser Wert gilt
    assert lower.calls == [(9, (100 * 1024 * 1024,) * 2)]


def test_no_memory_limit_is_reported_where_none_could_be_set(monkeypatch):
    monkeypatch.setattr(childproc, 'resource', None)                                # Windows
    assert childproc.limit_memory(1 << 30) is None

    class Refusing(FakeResource):
        def setrlimit(self, which, limits):
            raise ValueError('not allowed')
    monkeypatch.setattr(childproc, 'resource', Refusing())
    assert childproc.limit_memory(1 << 30) is None                                  # das System lässt es nicht zu: nichts gesetzt


@LINUX_ONLY
def test_the_peak_memory_is_the_largest_address_space_the_process_had():
    """In einem frischen Prozess gemessen: Der Prozess der Tests hat einen großen Spitzenwert, und ein Block darüber könnte ein kleiner Rechner verweigern."""
    code = ('import childproc\n'
            'before = childproc.peak_memory()\n'
            'block = bytearray(300 * 1024 * 1024)\n'                                 # nur Adressraum, kaum Speicher
            'grown = childproc.peak_memory()\n'
            'del block\n'
            'print(before, grown, childproc.peak_memory())')
    done = subprocess.run(python(code), capture_output=True, text=True, cwd=ROOT, timeout=60, check=True)
    before, grown, after = (int(part) for part in done.stdout.split())
    assert before > 10 * 1024 * 1024
    assert grown >= before + 250 * 1024 * 1024                                      # der Spitzenwert wächst mit dem Adressraum …
    assert after >= grown                                                           # … und sinkt nie


def test_the_peak_memory_is_none_where_it_cannot_be_read(monkeypatch, tmp_path):
    import builtins
    real_open = builtins.open
    status = tmp_path / 'status'
    for content, expected in ((b'Name: x\nVmSize: 100 kB\n', None), (b'VmPeak: viel kB\n', None), (b'VmPeak:\n', None), (b'Name: x\nVmPeak: 2048 kB\n', 2048 * 1024)):
        status.write_bytes(content)
        monkeypatch.setattr(builtins, 'open', lambda path, *args, **kwargs: real_open(status if path == '/proc/self/status' else path, *args, **kwargs))
        assert childproc.peak_memory() == expected
    monkeypatch.setattr(builtins, 'open', lambda path, *args, **kwargs: real_open(tmp_path / 'gibt-es-nicht', *args, **kwargs))
    assert childproc.peak_memory() is None                                          # kein /proc (Windows, macOS)


def test_the_physical_memory_is_pages_times_page_size_and_none_where_it_cannot_be_found(monkeypatch):
    sizes = {'SC_PAGE_SIZE': 4096, 'SC_PHYS_PAGES': 1000}
    monkeypatch.setattr(os, 'sysconf', lambda name: sizes[name], raising=False)
    assert childproc.physical_memory() == 4096 * 1000

    def unknown(name):
        raise ValueError('configuration name is not defined')
    monkeypatch.setattr(os, 'sysconf', unknown, raising=False)
    assert childproc.physical_memory() is None
    monkeypatch.setattr(os, 'sysconf', lambda name: -1, raising=False)
    assert childproc.physical_memory() is None                                      # ein System, das keine Größe nennt
    monkeypatch.delattr(os, 'sysconf', raising=False)                               # Windows: es gibt ``os.sysconf`` nicht
    assert childproc.physical_memory() is None


@POSIX_ONLY
def test_the_physical_memory_of_this_machine_is_a_plausible_size():
    assert childproc.physical_memory() > 64 * 1024 * 1024


# ── Kopfzeile ────────────────────────────────────────────────────────────────

def test_the_header_of_a_worker_is_a_json_object_in_one_line_that_is_not_too_long():
    assert childproc.read_header(b'{"a": 1}\n') == {'a': 1}
    too_long = b'{"a": "' + b'x' * childproc.MAX_HEADER_BYTES + b'"}\n'
    for bad in (b'', b'\n', b'kein JSON\n', b'[]\n', b'null\n', b'"x"\n', b'{"a": 1}', b'{"a": 1}x', b'\xff\xfe\n', b'[' * 100_000 + b'\n', too_long):
        assert childproc.read_header(bad) is None, bad[:40]


def test_a_timeout_in_a_header_is_a_number_above_zero_up_to_the_maximum():
    assert all(childproc.is_timeout(value) for value in (1, 0.5, 120, 3600, 3600.0))
    assert not any(childproc.is_timeout(value) for value in (0, -1, 0.0, 3601, True, False, '5', None, float('nan'), float('inf'), [1]))
