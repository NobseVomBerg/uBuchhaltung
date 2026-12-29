# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Benutzer-Authentifizierung für den Mehrbenutzer-/LAN-Betrieb (TODO #4).

Eigene SQLite-Datenbank (``data/auth.db``), getrennt von den Nutzer-Büchern.
Passwörter werden mit ``scrypt`` (stdlib) und einem zufälligen Salt pro Nutzer
gehasht – niemals im Klartext gespeichert; der Vergleich erfolgt zeitkonstant.
Auch das Token einer Sitzung steht nur als Hash in der Datei (``_stored_token``).

Alle Funktionen akzeptieren optional einen ``db_path`` (für Tests), sonst gilt
die zentrale ``AUTH_DB``.

Die Anmeldung über ``attempt_login`` ist gedrosselt (Sperre nach Fehlversuchen, höchstens zwei
gleichzeitige scrypt-Läufe); ``authenticate`` prüft nur Name und Passwort.
"""
import contextlib
import hashlib
import hmac
import math
import os
import re
import secrets
import sqlite3
import threading
import time

AUTH_DB = "./data/auth.db"
SESSION_TTL = 7 * 24 * 3600          # 7 Tage
# „Angemeldet bleiben“: 90 Tage ab der letzten Nutzung. Verlängert wird höchstens einmal am Tag – sonst schriebe jede Anfrage in die
# Benutzer-Datenbank.
REMEMBER_TTL = 90 * 24 * 3600
REMEMBER_RENEW_AFTER = 24 * 3600
_NO_PLAIN_TOKENS = 1                 # ``user_version`` einer auth.db, in der auch in freien Bereichen kein Token im Klartext steht (``_hash_plain_tokens``)
_TOKEN_HASH = "sha256:"              # so beginnt ein gespeichertes Token (``_stored_token``); im Klartext kommt kein Doppelpunkt vor
_USERNAME_RE = re.compile(r"[A-Za-z0-9_-]{3,32}")
# Reservierte Benutzernamen (Vergleich ohne Groß-/Kleinschreibung): "tests" ist
# der Ordner für Testartefakte im Datenverzeichnis (data/tests/) und wird von
# Datensicherung und Umzug übergangen, "demo" ist der Benutzer des Demo-Modus
# (demo/__init__.py) – kein Nutzer darf so heißen. Nur der Code selbst legt sie an
# (create_user(..., allow_reserved=True)). Dazu die Gerätenamen von Windows: Einen
# Datenordner data/users/CON/ kann es dort nicht geben.
_RESERVED_USERNAMES = frozenset({"tests", "demo", "con", "prn", "aux", "nul",
                                 *(f"{device}{number}" for device in ("com", "lpt") for number in range(10))})
_MIN_PW_LEN = 8      # gilt beim Setzen; bestehende kürzere Passwörter bleiben gültig

# scrypt-Parameter (RFC 7914): n=2^14 ⇒ ~16 MB, für interaktiven Login angemessen.
_SCRYPT = dict(n=2 ** 14, r=8, p=1, dklen=32, maxmem=64 * 1024 * 1024)

# Höchstens zwei scrypt-Läufe gleichzeitig (je ~16 MB): Ohne Grenze belegten parallele Anmeldeversuche
# beliebig viel Speicher und Rechenzeit.
_HASH_SLOTS = threading.BoundedSemaphore(2)
# So viele Anmeldungen warten zugleich auf einen der beiden Plätze; jede weitere ist sofort „ausgelastet“. Jede wartende hält eine
# Verbindung – ohne Grenze belegte eine Flut von Anmeldungen alle (``server.connections``).
LOGIN_QUEUE = 32
_LOGIN_QUEUE = threading.BoundedSemaphore(LOGIN_QUEUE)

# Drosselung der Anmeldung (``attempt_login``), alles im Speicher: ein Neustart hebt Sperren auf.
LOGIN_FREE_ATTEMPTS = 5        # mit dem fünften Fehlversuch in Folge beginnt die Sperre (davor keine)
LOGIN_BLOCK_START = 30         # Sekunden Sperre nach dem fünften Fehlversuch, danach jeweils doppelt …
LOGIN_BLOCK_MAX = 900          # … höchstens so viele Sekunden
LOGIN_FORGET_AFTER = 900       # Ein Eintrag verfällt so lange nach dem letzten Fehlversuch bzw. dem Ende der Sperre
LOGIN_TRACK_MAX = 10000        # Obergrenze für die Einträge zu unbekannten Namen
LOGIN_SLOT_WAIT = 10           # Sekunden, die eine Anmeldung auf einen freien scrypt-Platz wartet


class LoginBusy(Exception):
    """Beide scrypt-Plätze sind belegt, und die Wartezeit ist um oder die Reihe davor voll."""


class AdminExists(Exception):
    """Die Ersteinrichtung ist schon geschehen: Es gibt einen Administrator (``create_user(…, first_admin=True)``)."""


class LastAdmin(Exception):
    """Der letzte Administrator lässt sich weder löschen noch herabstufen (``keep_last_admin=True``)."""


# Prozess-Geheimnis für CSRF-Token (im Speicher; Neustart invalidiert offene
# Formulare, Sessions bleiben gültig). Zusätzlich zu SameSite=Strict.
_APP_SECRET = secrets.token_bytes(32)


def csrf_for(session_token):
    """CSRF-Token für eine Session (HMAC des Session-Tokens)."""
    if not session_token:
        return ""
    return hmac.new(_APP_SECRET, session_token.encode("utf-8"), "sha256").hexdigest()


def check_csrf(session_token, token):
    """Zeitkonstanter Vergleich des übermittelten CSRF-Tokens. Verglichen werden Bytes: ``compare_digest`` nimmt Text nur in ASCII, und
    was der Browser schickt, kann alles sein."""
    if not session_token or not token:
        return False
    return hmac.compare_digest(csrf_for(session_token).encode("ascii"), token.encode("utf-8", "replace"))


# ── DB-Helfer ────────────────────────────────────────────────────────────────
def _path(db_path):
    """AUTH_DB erst beim Aufruf auflösen – nicht als Default-Argument binden,
    damit ein zur Laufzeit gesetztes ``auth.AUTH_DB`` (Tests/Config) greift."""
    return db_path or AUTH_DB


def _conn(db_path=None):
    db_path = _path(db_path)
    folder = os.path.dirname(db_path)
    if folder and not os.path.exists(folder):
        import userctx
        userctx.create_private(folder)                 # der Datenordner
    return sqlite3.connect(db_path)


def _stored_token(token):
    """Was von einem Sitzungs-Token in der Datenbank steht: sein SHA-256 mit Kennzeichen. Das Token selbst hat nur der Browser – wer die
    Datei liest (eine Kopie, ein anderer Benutzer des Rechners), kann sich damit nicht anmelden. Der schnelle Hash genügt, weil das
    Token zufällig ist (256 Bit) und nicht gewählt wie ein Passwort."""
    return _TOKEN_HASH + hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


def _hash_plain_tokens(con):
    """Sitzungen, deren Token im Klartext in der Datei steht (von einem älteren Stand), auf den Hash umstellen: Niemand wird abgemeldet.

    Danach wird die Datei neu geschrieben (``VACUUM``): In ihren freien Bereichen stünden die Token sonst weiter im Klartext – und sie
    gelten ja noch. Dass das gelungen ist, sagt ``PRAGMA user_version`` (``_NO_PLAIN_TOKENS``); bis dahin holt es jeder Start nach.

    Lässt sich die Datei gerade nicht schreiben, hält das den Start nicht auf: Was nicht umgestellt ist, gilt nicht mehr
    (``use_session`` sucht den Hash), und die nächste Anmeldung löscht es."""
    plain = con.execute("SELECT Token FROM Sessions WHERE substr(Token, 1, ?) <> ?", (len(_TOKEN_HASH), _TOKEN_HASH)).fetchall()
    if not plain and con.execute("PRAGMA user_version").fetchone()[0] == _NO_PLAIN_TOKENS:
        return
    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute("PRAGMA user_version = 0")          # im selben Schritt: Endet der Prozess vor dem VACUUM, weiß es der nächste Start
        con.executemany("UPDATE Sessions SET Token = ? WHERE Token = ?", [(_stored_token(token), token) for (token,) in plain])
        con.commit()
        con.execute("VACUUM")
        con.execute(f"PRAGMA user_version = {_NO_PLAIN_TOKENS}")
    except sqlite3.OperationalError as failure:
        print("WARNUNG: Die Sitzungen in der Benutzer-Datenbank ließen sich nicht vollständig auf Hashes umstellen – wer betroffen ist, meldet sich neu an; "
              f"ein neues Passwort beendet frühere Sitzungen. {failure}")


def init_auth_db(db_path=None):
    """Auth-Tabellen anlegen und auf den heutigen Stand bringen (idempotent)."""
    with contextlib.closing(_conn(db_path)) as con:
        if not con.execute("SELECT 1 FROM sqlite_master").fetchone():
            con.execute(f"PRAGMA user_version = {_NO_PLAIN_TOKENS}")        # eine neue Datei: In ihr stand noch nie ein Token
        con.execute('''
            CREATE TABLE IF NOT EXISTS Users (
                Username  TEXT PRIMARY KEY,
                PwHash    BLOB NOT NULL,
                Salt      BLOB NOT NULL,
                IsAdmin   INTEGER NOT NULL DEFAULT 0,
                CreatedAt DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        con.execute('''
            CREATE TABLE IF NOT EXISTS Sessions (
                Token     TEXT PRIMARY KEY,
                Username  TEXT NOT NULL,
                ExpiresAt INTEGER NOT NULL,
                Remember  INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (Username) REFERENCES Users(Username) ON DELETE CASCADE
            )
        ''')
        # Bestand ohne die Spalte: ergänzen, vorhandene Sitzungen gelten als nicht gemerkt (0) und laufen wie bisher ab
        if 'Remember' not in {row[1] for row in con.execute("PRAGMA table_info(Sessions)")}:
            try:
                con.execute("ALTER TABLE Sessions ADD COLUMN Remember INTEGER NOT NULL DEFAULT 0")
            except sqlite3.OperationalError:
                # Ein zweiter Prozess war schneller: Dann steht die Spalte da, alles andere ist ein echter Fehler
                if 'Remember' not in {row[1] for row in con.execute("PRAGMA table_info(Sessions)")}:
                    raise
        con.commit()
        _hash_plain_tokens(con)


# ── Passwort-Hashing ─────────────────────────────────────────────────────────
def valid_username(username, allow_reserved=False):
    name = username or ""
    return bool(_USERNAME_RE.fullmatch(name)) and (allow_reserved
                                                   or name.lower() not in _RESERVED_USERNAMES)


def _scrypt(password, salt):
    return hashlib.scrypt((password or "").encode("utf-8"), salt=salt, **_SCRYPT)


@contextlib.contextmanager
def _hash_slot(wait=None):
    """Einen der beiden scrypt-Plätze belegen. ``wait``: Sekunden, die eine Anmeldung auf einen freien wartet – höchstens ``LOGIN_QUEUE``
    zugleich (``None``: so lange wie nötig, ohne diese Grenze); bekommt der Aufrufer keinen, wird ``LoginBusy`` geworfen."""
    queued = wait is not None
    if queued and not _LOGIN_QUEUE.acquire(blocking=False):
        raise LoginBusy()
    try:
        if not _HASH_SLOTS.acquire(timeout=wait):
            raise LoginBusy()
    finally:
        if queued:
            _LOGIN_QUEUE.release()
    try:
        yield
    finally:
        _HASH_SLOTS.release()


def _hash(password, salt, wait=None):
    with _hash_slot(wait):
        return _scrypt(password, salt)


# ── Benutzerverwaltung ───────────────────────────────────────────────────────
def has_any_user(db_path=None):
    init_auth_db(db_path)
    con = _conn(db_path)
    n = con.execute("SELECT COUNT(*) FROM Users").fetchone()[0]
    con.close()
    return n > 0


def create_user(username, password, is_admin=False, db_path=None, allow_reserved=False, first_admin=False):
    """Neuen Benutzer anlegen. Wirft ValueError bei ungültigen Eingaben/Duplikat.

    Ein Name, der sich von einem vorhandenen nur in der Groß- und Kleinschreibung unterscheidet, gilt als vergeben (``name_taken``):
    Unter Windows und macOS arbeiteten beide im selben Datenordner.

    ``allow_reserved`` erlaubt reservierte Namen (``demo``) und die andere Schreibweise eines vorhandenen – nur für den Code selbst
    (Demo-Modus, Umzug: Er darf an einem alten Konto „Admin“ nicht scheitern), nie für Eingaben aus dem Browser. ``first_admin``: der Administrator der
    Ersteinrichtung – gibt es schon einen, wirft es ``AdminExists`` und legt nichts an."""
    if not allow_reserved and (username or "").lower() in _RESERVED_USERNAMES:
        raise ValueError("Dieser Benutzername ist reserviert.")
    if not valid_username(username, allow_reserved=allow_reserved):
        raise ValueError("Ungültiger Benutzername (3–32 Zeichen: A–Z, a–z, 0–9, _ , -).")
    if not password or len(password) < _MIN_PW_LEN:
        raise ValueError(f"Passwort zu kurz (mindestens {_MIN_PW_LEN} Zeichen).")
    init_auth_db(db_path)
    salt = secrets.token_bytes(16)
    pwhash = _hash(password, salt)
    con = _conn(db_path)
    try:
        con.execute("BEGIN IMMEDIATE")            # Prüfung und Anlegen im selben Stand: Zwei gleichzeitige Anfragen sehen sich
        if first_admin and _admins(con):
            raise AdminExists()
        taken = _taken_as(con, username)
        if taken == username:
            raise ValueError("Benutzer existiert bereits.")
        if taken and not allow_reserved:
            raise ValueError(f"Es gibt schon den Benutzer „{taken}“ – Namen müssen sich in mehr als der "
                             "Groß- und Kleinschreibung unterscheiden.")
        con.execute(
            "INSERT INTO Users (Username, PwHash, Salt, IsAdmin) VALUES (?, ?, ?, ?)",
            (username, pwhash, salt, 1 if is_admin or first_admin else 0),
        )
        con.commit()
    finally:
        con.close()


def _taken_as(con, username):
    """Der vorhandene Benutzer mit diesem Namen, sonst einer, dessen Name sich nur in der Groß- und Kleinschreibung unterscheidet, sonst ``None``."""
    row = con.execute("SELECT Username FROM Users WHERE Username = ? COLLATE NOCASE ORDER BY Username = ? DESC", (username, username)).fetchone()
    return row[0] if row else None


def name_taken(username, db_path=None):
    """Gibt es einen Benutzer mit diesem Namen, gleich in welcher Groß- und Kleinschreibung? (``user_exists`` fragt nach genau diesem.)"""
    with contextlib.closing(_conn(db_path)) as con:
        return _taken_as(con, username) is not None


def _admins(con):
    return [name for (name,) in con.execute("SELECT Username FROM Users WHERE IsAdmin = 1")]


def _user_row(username, db_path=None):
    """``(PwHash, Salt)`` des Benutzers oder ``None``, wenn es ihn nicht gibt."""
    con = _conn(db_path)
    try:
        return con.execute("SELECT PwHash, Salt FROM Users WHERE Username = ?",
                           (username,)).fetchone()
    finally:
        con.close()


def _password_matches(row, password):
    """Stimmt ``password`` mit der Zeile aus ``_user_row`` überein? Zeitkonstanter Vergleich. Ohne Zeile
    läuft ein Dummy-Hash gegen Timing-Orakel (User-Existenz nicht unterscheidbar). Der Aufrufer hält
    einen scrypt-Platz (``_hash_slot``)."""
    if not row:
        _scrypt(password or "", b"\x00" * 16)
        return False
    pwhash, salt = row
    return hmac.compare_digest(bytes(pwhash), _scrypt(password, bytes(salt)))


def authenticate(username, password, db_path=None):
    """True, wenn Username/Passwort stimmen. Zeitkonstanter Vergleich, keine Drosselung: Die Anmeldung
    im Browser geht über ``attempt_login``."""
    row = _user_row(username, db_path)
    with _hash_slot():
        return _password_matches(row, password)


# ── Drosselung der Anmeldung ──────────────────────────────────────────────────
class _Failures:
    """Fehlversuche in Folge zu einem Namen; die Zeiten sind ``time.monotonic()``-Werte."""
    __slots__ = ("count", "last", "blocked_until")

    def __init__(self):
        self.count = 0
        self.last = 0.0
        self.blocked_until = 0.0


_login_lock = threading.Lock()
# Zwei Tabellen, nach außen gleich: Einträge vorhandener Benutzer werden nie verdrängt (sonst ließe sich
# ihre Sperre mit erfundenen Namen wegspülen) und verfallen nur über die Zeit; die zu unbekannten Namen
# sind auf LOGIN_TRACK_MAX begrenzt. Schlüssel ist der Name ohne Groß-/Kleinschreibung.
_known_failures = {}
_unknown_failures = {}


def reset_login_throttle():
    """Alle gemerkten Fehlversuche vergessen (Tests)."""
    with _login_lock:
        _known_failures.clear()
        _unknown_failures.clear()


def _block_seconds(count):
    """Sperre in Sekunden nach dem ``count``-ten Fehlversuch in Folge: 30 s beim fünften, dann doppelt,
    höchstens 900 s."""
    if count < LOGIN_FREE_ATTEMPTS:
        return 0
    return min(LOGIN_BLOCK_MAX, LOGIN_BLOCK_START << min(count - LOGIN_FREE_ATTEMPTS, 16))


def _expired(entry, now):
    return now >= max(entry.last, entry.blocked_until) + LOGIN_FORGET_AFTER


def _find_failures(key, now):
    """Eintrag zu ``key`` (erst die vorhandenen Benutzer) oder ``None``; ein verfallener wird entfernt.
    Nur mit ``_login_lock`` aufrufen."""
    for table in (_known_failures, _unknown_failures):
        entry = table.get(key)
        if entry is None:
            continue
        if _expired(entry, now):
            del table[key]
            continue
        return entry
    return None


def _block_left(entry, now):
    return max(0.0, entry.blocked_until - now) if entry is not None else 0.0


def _failures_for(key, entry, exists, now):
    """Eintrag, in dem ein Fehlversuch zu ``key`` gezählt wird: der vorhandene (ein Eintrag zu einem
    inzwischen angelegten Benutzer zieht zu den vorhandenen um), sonst ein neuer. Nur mit ``_login_lock``."""
    if entry is not None:
        if exists and _unknown_failures.get(key) is entry:
            del _unknown_failures[key]
            _known_failures[key] = entry
        return entry
    if exists:
        entry = _known_failures[key] = _Failures()
        return entry
    if len(_unknown_failures) >= LOGIN_TRACK_MAX:
        for stale in [k for k, e in _unknown_failures.items() if _expired(e, now)]:
            del _unknown_failures[stale]
        if len(_unknown_failures) >= LOGIN_TRACK_MAX:
            del _unknown_failures[min(_unknown_failures, key=lambda k: _unknown_failures[k].last)]
    entry = _unknown_failures[key] = _Failures()
    return entry


def attempt_login(username, password, db_path=None, now=None, on_block=None):
    """Anmeldeversuch mit Drosselung. Liefert ``(ergebnis, wartezeit)``, ``ergebnis`` ist

    * ``'ok'`` – Name und Passwort stimmen; die Fehlversuche des Namens sind vergessen.
    * ``'wrong'`` – falsch (auch ein Name, der keiner sein kann, und ein leeres Passwort: ohne Hash, ohne Eintrag).
    * ``'blocked'`` – gesperrt, ``wartezeit`` in Sekunden (aufgerundet bzw. die Dauer einer eben ausgelösten
      Sperre). Ein Versuch während der Sperre wird nicht geprüft, nicht gezählt und verlängert nichts –
      auch nicht mit dem richtigen Passwort.
    * ``'busy'`` – beide scrypt-Plätze blieben ``LOGIN_SLOT_WAIT`` Sekunden belegt; nichts wurde gezählt.

    Der Fehlversuch wird gezählt, **bevor** gehasht wird, unter der Sperre und mit einem Platz in der Hand:
    So zählen auch gleichzeitige Versuche, und es werden nie mehr Passwörter geprüft, als die Sperre
    erlaubt. Ob es den Namen gibt, sieht man von außen nicht (gleiche Antworten, gleicher Aufwand).
    ``now`` (Sekunden, ``time.monotonic``) gibt Tests die Uhr; ``on_block(sekunden)`` wird gerufen, wenn
    dieser Versuch eine Sperre auslöst."""
    name = username or ""
    if not password or not valid_username(name, allow_reserved=True):
        return "wrong", 0
    key = name.casefold()

    def clock():
        return time.monotonic() if now is None else now

    with _login_lock:
        left = _block_left(_find_failures(key, clock()), clock())
    if left > 0:
        return "blocked", math.ceil(left)

    try:
        with _hash_slot(LOGIN_SLOT_WAIT):
            row = _user_row(name, db_path)
            with _login_lock:
                moment = clock()
                entry = _find_failures(key, moment)
                left = _block_left(entry, moment)
                if left > 0:
                    return "blocked", math.ceil(left)
                entry = _failures_for(key, entry, row is not None, moment)
                entry.count += 1
                entry.last = moment
                started = _block_seconds(entry.count)
                if started:
                    entry.blocked_until = moment + started
            matches = _password_matches(row, password)
    except LoginBusy:
        return "busy", 0

    if matches:
        with _login_lock:
            _known_failures.pop(key, None)
            _unknown_failures.pop(key, None)
        return "ok", 0
    if started:
        if on_block is not None:
            on_block(started)
        return "blocked", started
    return "wrong", 0


def set_password(username, password, db_path=None, keep_session=None):
    """Passwort setzen. Alle Sitzungen des Benutzers enden dabei (in derselben Transaktion), bis auf die
    mit dem Token ``keep_session`` – wer sein eigenes Passwort ändert, bleibt angemeldet."""
    if not password or len(password) < _MIN_PW_LEN:
        raise ValueError(f"Passwort zu kurz (mindestens {_MIN_PW_LEN} Zeichen).")
    salt = secrets.token_bytes(16)
    pwhash = _hash(password, salt)
    con = _conn(db_path)
    try:
        con.execute("UPDATE Users SET PwHash = ?, Salt = ? WHERE Username = ?",
                    (pwhash, salt, username))
        # IS NOT: Ohne keep_session (NULL) trifft es alle Sitzungen des Benutzers
        con.execute("DELETE FROM Sessions WHERE Username = ? AND Token IS NOT ?",
                    (username, _stored_token(keep_session) if keep_session else None))
        con.commit()
    finally:
        con.close()


def delete_user(username, db_path=None, keep_last_admin=False):
    """Benutzer samt Sitzungen löschen. ``keep_last_admin``: Den letzten Administrator nicht – dann ``LastAdmin``, geprüft im selben Stand."""
    with contextlib.closing(_conn(db_path)) as con:
        con.execute("BEGIN IMMEDIATE")
        if keep_last_admin and _admins(con) == [username]:
            raise LastAdmin()
        con.execute("DELETE FROM Sessions WHERE Username = ?", (username,))
        con.execute("DELETE FROM Users WHERE Username = ?", (username,))
        con.commit()


def is_admin(username, db_path=None):
    con = _conn(db_path)
    row = con.execute("SELECT IsAdmin FROM Users WHERE Username = ?", (username,)).fetchone()
    con.close()
    return bool(row and row[0])


def set_admin(username, is_admin_flag, db_path=None, keep_last_admin=False):
    """Administratorrechte geben oder entziehen. ``keep_last_admin``: dem letzten Administrator nicht – dann ``LastAdmin``, geprüft im selben Stand."""
    with contextlib.closing(_conn(db_path)) as con:
        con.execute("BEGIN IMMEDIATE")
        if keep_last_admin and not is_admin_flag and _admins(con) == [username]:
            raise LastAdmin()
        con.execute("UPDATE Users SET IsAdmin = ? WHERE Username = ?",
                    (1 if is_admin_flag else 0, username))
        con.commit()


def count_admins(db_path=None):
    con = _conn(db_path)
    n = con.execute("SELECT COUNT(*) FROM Users WHERE IsAdmin = 1").fetchone()[0]
    con.close()
    return n


def admin_exists(db_path=None):
    """Gibt es mindestens einen Administrator? Legt dabei nichts an: Fehlt die
    auth.db oder sind ihre Tabellen noch nicht angelegt, lautet die Antwort Nein."""
    if not os.path.isfile(_path(db_path)):
        return False
    try:
        return count_admins(db_path) > 0
    except sqlite3.OperationalError:          # Tabellen fehlen noch
        return False


def remembered_request():
    """Kommt die Anfrage aus einer Sitzung mit „Angemeldet bleiben“ (``Sessions.Remember``, 90 Tage am Handy, ``userctx.remembered_session``)? Für jeden Benutzer, auch
    für Nicht-Administratoren: Die Benutzerverwaltung und die Sicherungen sind so einer Sitzung zu (``server/app.py``, ``server/handlers.py``), die SQL-Konsole und die
    Werkzeuge des Administrators dazu (``sql_console_allowed``, ``admin_tools_allowed``). Die automatische Anmeldung hat keine Sitzung und gilt als gewöhnlich; ohne
    eingerichtete Anmeldung (Werkzeuge, Tests vor der Einrichtung) lautet die Antwort Nein."""
    import userctx
    return bool(userctx.auth_enabled() and userctx.remembered_session())


def sql_console_allowed(db_path=None):
    """Darf der aktuelle Nutzer die SQL-Konsole verwenden?

    Nur Administratoren in einer gewöhnlichen Anmeldung: Eine Sitzung mit „Angemeldet bleiben“ (``remembered_request``) lässt die Konsole nie zu, auch einem
    Administrator nicht – er meldet sich am PC neu an (``sql_console_remembered``). Die automatische Anmeldung hat keine Sitzung und gilt als gewöhnlich. Solange
    die Installation nicht eingerichtet ist (Werkzeuge, Tests ohne Einrichtung), gibt es keine Einschränkung.

    Dieselbe Frage entscheidet über den DB-Export und das Leeren des Bestands (``admin_tools_allowed``).
    """
    import userctx
    if not userctx.auth_enabled():
        return True
    user = userctx.get_user()
    return bool(user and is_admin(user, db_path)) and not remembered_request()


def sql_console_remembered(db_path=None):
    """Bleibt dem aktuellen Nutzer die SQL-Konsole nur verschlossen, weil seine Sitzung „Angemeldet bleiben“ ist – er wäre sonst berechtigt (Administrator)? Damit
    unterscheiden die About-Seite und die Antwort von ``POST /execute_sql`` den Hinweis auf die gemerkte Sitzung von der Ablehnung eines Nutzers ohne das Recht."""
    import userctx
    if not remembered_request():
        return False
    user = userctx.get_user()
    return bool(user and is_admin(user, db_path))


def admin_tools_allowed(db_path=None):
    """Darf der aktuelle Nutzer die Werkzeuge des Administrators benutzen – SQL-Konsole, DB-Export und „Bestand leeren“? Dieselbe Prüfung wie ``sql_console_allowed``
    (sie ruft diese auf; ``sql_console_allowed`` bleibt der Name dort, wo es um die Konsole selbst geht): nur Administratoren in einer gewöhnlichen Anmeldung.
    DB-Export und „Bestand leeren“ fragen hier, damit der Name sagt, was die Prüfung steuert. Beide bauen auf ``remembered_request`` auf."""
    return sql_console_allowed(db_path)


def admin_tools_remembered(db_path=None):
    """Bleiben die Werkzeuge des Administrators dem aktuellen Nutzer nur verschlossen, weil seine Sitzung „Angemeldet bleiben“ ist – er wäre sonst berechtigt? Dieselbe
    Frage wie ``sql_console_remembered``: Sie wählt für DB-Export und „Bestand leeren“ den Satz für die gemerkte Sitzung statt der Ablehnung für Nicht-Administratoren."""
    return sql_console_remembered(db_path)


def auto_login_user(db_path=None):
    """Benutzer der automatischen Anmeldung – nur, wenn er existiert und
    Administrator ist; sonst None (dann gilt die normale Anmeldung)."""
    import userctx
    name = userctx.get_auto_login()
    if name and is_admin(name, db_path):
        return name
    return None


def user_exists(username, db_path=None):
    con = _conn(db_path)
    row = con.execute("SELECT 1 FROM Users WHERE Username = ?", (username,)).fetchone()
    con.close()
    return row is not None


def list_users(db_path=None):
    """Liste (Username, IsAdmin, CreatedAt), nach Name sortiert."""
    con = _conn(db_path)
    rows = con.execute(
        "SELECT Username, IsAdmin, CreatedAt FROM Users ORDER BY Username"
    ).fetchall()
    con.close()
    return rows


# ── Sessions ─────────────────────────────────────────────────────────────────
def _now():
    """Die Uhr der Sitzungen (Sekunden). Eigene Stelle, damit ein Test sie festhalten kann."""
    return int(time.time())


def _with_sessions(db_path, work):
    """``work(con)`` auf der Benutzer-Datenbank ausführen und das Ergebnis liefern. Fehlt der Tabelle ``Sessions`` die Spalte
    ``Remember`` (eine Datei eines älteren Stands, die seit dem Start des Servers an diese Stelle kam), wird sie ergänzt und
    ``work`` EINMAL wiederholt."""
    for attempt in (0, 1):
        con = _conn(db_path)
        try:
            return work(con)
        except sqlite3.OperationalError as exc:
            if attempt or 'Remember' not in str(exc):
                raise
        finally:
            con.close()
        init_auth_db(db_path)


def create_session(username, db_path=None, ttl=None, remember=False, now=None):
    """Neue Sitzung, liefert ihr Token (gespeichert wird nur sein Hash, ``_stored_token``). ``remember``: „Angemeldet bleiben“ – die
    Sitzung läuft ``REMEMBER_TTL`` und wird bei Nutzung verlängert (``use_session``); ohne läuft sie fest ``SESSION_TTL``.

    Dabei fällt weg, was nie wieder jemand benutzt: abgelaufene Sitzungen aller Benutzer und Zeilen mit einem Token im Klartext (aus einer
    Datei, die seit dem Start an diese Stelle kam)."""
    if ttl is None:
        ttl = REMEMBER_TTL if remember else SESSION_TTL
    token = secrets.token_urlsafe(32)
    now = _now() if now is None else int(now)

    def insert(con):
        con.execute("DELETE FROM Sessions WHERE ExpiresAt < ? OR substr(Token, 1, ?) <> ?", (now, len(_TOKEN_HASH), _TOKEN_HASH))
        con.execute("INSERT INTO Sessions (Token, Username, ExpiresAt, Remember) VALUES (?, ?, ?, ?)",
                    (_stored_token(token), username, now + ttl, 1 if remember else 0))
        con.commit()
    _with_sessions(db_path, insert)
    return token


def use_session(token, db_path=None, now=None):
    """Eine Sitzung benutzen: ``(Benutzername, neue Laufzeit, gemerkt)``. Ohne gültige Sitzung ``(None, None, False)``; eine abgelaufene wird
    dabei gelöscht.

    Die neue Laufzeit (Sekunden, für ``Max-Age`` des Cookies) gibt es nur, wenn eine GEMERKTE Sitzung gerade verlängert wurde –
    höchstens einmal je ``REMEMBER_RENEW_AFTER``; sonst ``None``. Verlängert wird nur das Ablaufdatum: Das Token bleibt, weil
    das CSRF-Token daran hängt. Eine Sitzung ohne „Angemeldet bleiben“ wird nie verlängert. Lässt sich die Verlängerung gerade
    nicht schreiben (Datenbank belegt), gilt die Sitzung trotzdem bis zu ihrem bisherigen Ablauf; die nächste Anfrage versucht es
    wieder.

    ``gemerkt``: Es ist eine Sitzung mit „Angemeldet bleiben“ (``Sessions.Remember``). Der Türsteher stellt es dem Request-Kontext
    bereit (``userctx.remembered_session``); die SQL-Konsole steht so einer Sitzung nicht offen (``sql_console_allowed``)."""
    if not token:
        return None, None, False
    now = _now() if now is None else int(now)
    stored = _stored_token(token)

    def use(con):
        row = con.execute("SELECT Username, ExpiresAt, Remember FROM Sessions WHERE Token = ?", (stored,)).fetchone()
        if row is None:
            return None, None, False
        username, expires, remember = row
        remembered = bool(remember)
        if expires < now:
            con.execute("DELETE FROM Sessions WHERE Token = ?", (stored,))
            con.commit()
            return None, None, False
        if not remember or now - (expires - REMEMBER_TTL) < REMEMBER_RENEW_AFTER:
            return username, None, remembered
        try:
            changed = con.execute("UPDATE Sessions SET ExpiresAt = ? WHERE Token = ? AND Remember = 1",
                                  (now + REMEMBER_TTL, stored)).rowcount
            con.commit()
        except sqlite3.OperationalError:
            return username, None, remembered
        # Keine Zeile getroffen: Die Sitzung wurde inzwischen beendet (Abmelden, Passwortwechsel) – dann gibt es auch kein Cookie
        return username, (REMEMBER_TTL if changed else None), remembered
    return _with_sessions(db_path, use)


def get_session_user(token, db_path=None):
    """Username zu einem gültigen Session-Token (oder None). Räumt abgelaufene Token ab."""
    if not token:
        return None
    stored = _stored_token(token)
    with contextlib.closing(_conn(db_path)) as con:
        row = con.execute("SELECT Username, ExpiresAt FROM Sessions WHERE Token = ?",
                          (stored,)).fetchone()
        if row and row[1] < int(time.time()):
            con.execute("DELETE FROM Sessions WHERE Token = ?", (stored,))
            con.commit()
            row = None
    return row[0] if row else None


def delete_session(token, db_path=None):
    if not token:
        return
    with contextlib.closing(_conn(db_path)) as con:
        con.execute("DELETE FROM Sessions WHERE Token = ?", (_stored_token(token),))
        con.commit()


def delete_all_sessions(db_path=None):
    """Alle Sitzungen aller Benutzer beenden (beim Ein- und Ausschalten der automatischen Anmeldung)."""
    con = _conn(db_path)
    try:
        con.execute("DELETE FROM Sessions")
        con.commit()
    finally:
        con.close()
