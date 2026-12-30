# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Kern-Infrastruktur der Datenbankschicht: Verbindungsaufbau, Init-Guard,
Geld-Grenzkonvertierung und SQL-Logging. Basis-Mixin fuer Database."""
import sqlite3
import os
import re
import itertools
import hashlib
from contextlib import contextmanager, nullcontext
from money import to_minor, from_minor
import threading
import unicodedata


def coa_id(framework, account_number):
    """Berechnete ChartOfAccounts-ID: 1. Ziffer = Rahmen, dahinter 5 Ziffern Kontonummer.

    Bsp.: SKR4 (Framework 4), Konto 6850 -> 406850.
    """
    return int(framework) * 100000 + int(account_number)


#: Deklarierte Typen (``PRAGMA table_info``) der Zahlenspalten; ``TEXT``, ``DATE`` und ``DATETIME`` sind Textspalten. Mehr Typen trägt das Schema
#: nicht – ``tests/test_stock_number_check.py`` hält fest, dass jede Spalte in einer der beiden Gruppen steht.
NUMBER_TYPES = ('INTEGER', 'REAL')


class ForeignKeyError(sqlite3.IntegrityError):
    """Fremdschlüssel-Verletzung im Klartext: welcher Verweis ins Leere zeigt.

    SQLite meldet nur „FOREIGN KEY constraint failed“ – nicht, welcher Verweis
    betroffen ist. Die Meldung dieser Ausnahme nennt ihn und ist für die
    Oberfläche gedacht.
    """


class DeleteRefused(ValueError):
    """Ein Datensatz lässt sich nicht löschen, weil andere Daten auf ihn verweisen. Die Meldung ist Klartext für den Nutzer."""


class RecordChanged(Exception):
    """Der Datensatz steht nicht mehr so da, wie die Maske ihn beim Öffnen gezeigt hat (``row_state``): Es ist nichts geschrieben."""


def changed_text(what):
    """Der Satz zu :class:`RecordChanged`. ``what``: „Dieser Beleg“."""
    return f'{what} wurde inzwischen geändert (zum Beispiel in einem zweiten Fenster). Bitte die Seite neu laden – nichts wurde gespeichert.'


def row_state(rows):
    """Der Änderungsstand: ein Prüfwert über gelesene Zeilen, gleich, solange jeder Wert darin gleich ist. Eine Maske bekommt ihn beim Öffnen und schickt ihn beim
    Speichern zurück. Weicht er dann vom gespeicherten Stand ab, hat inzwischen ein anderes Fenster (oder der Import, der Abgleich) geschrieben, und die Maske
    würde es mit ihren alten Werten überschreiben."""
    return hashlib.sha256(repr([tuple(row) for row in rows]).encode('utf-8', 'backslashreplace')).hexdigest()[:32]


def state_rows(cursor, skip=()):
    """Die Zeilen von ``cursor`` für ``row_state`` ohne die Spalten ``skip``: Was eine Maske weder zeigt noch schreibt, überschreibt sie auch nicht."""
    keep = [index for index, column in enumerate(cursor.description) if column[0] not in skip]
    return [[row[index] for index in keep] for row in cursor]


def refuse_older(state, loaded_state):
    """Trägt die Maske einen anderen Stand (``loaded_state``) als den gespeicherten (``state``), ist es :class:`RecordChanged`. Ohne ihren Stand (``None``) wird nichts verglichen.
    Aufzurufen unter der Schreibsperre, vor dem ersten Schreiben."""
    if loaded_state is not None and state != loaded_state:
        raise RecordChanged()


#: Was zum Änderungsstand eines Datensatzes gehört (``Database.record_state``): je Tabelle die Abfragen mit seiner ID und die Spalten, die nicht zählen – was seine Maske
#: weder zeigt noch schreibt. Den Zähler eines Kreises schreibt die App fort, während die Maske offen ist (``update_number_range`` vergleicht ihn selbst); die Anschrift bekommt
#: mit jedem Speichern eine neue ID. Eine neue Spalte zählt von selbst mit.
RECORD_ROWS = {
    **{table: [(f'SELECT * FROM {table} WHERE ID = ?', ())] for table in ('Accounts', 'Articles', 'AssetCategories', 'ChartOfAccounts', 'TaxRates')},
    'Assets': [('SELECT * FROM Assets WHERE ID = ?', ('Booking_ID',))],
    'NumberRanges': [('SELECT * FROM NumberRanges WHERE ID = ?', ('CurrentNumber',))],
    'Contacts': [('SELECT * FROM Contacts WHERE ID = ?', ()),
                 ("SELECT * FROM ContactAddresses WHERE ContactID = ? AND AddressType = 'main'", ('ID',)),
                 ('SELECT * FROM CompanyDetails WHERE ContactID = ?', ()),
                 ('SELECT * FROM PersonDetails WHERE ContactID = ?', ()),
                 ('SELECT TypeKey FROM ContactTypeLinks WHERE ContactID = ? ORDER BY TypeKey', ()),
                 ('SELECT RoleKey FROM PersonRoles WHERE ContactID = ? ORDER BY RoleKey', ())],
}


def reference_texts(conn, checks):
    """Die Verweise, die es gibt, als Texte („3 Rechnungen“, „1 Angebot“) – in der Reihenfolge von ``checks``.

    ``checks`` ist eine Liste ``(sql, params, einzahl, mehrzahl)``: ``sql`` ein ``SELECT COUNT(*) …`` mit
    Platzhaltern für ``params``. Ein Zähler von 0 ergibt keinen Text. Die Abfragen laufen auf ``conn``, also in
    der Transaktion, in der danach gelöscht wird."""
    texts = []
    for sql, params, singular, plural in checks:
        count = conn.execute(sql, params).fetchone()[0]
        if count:
            texts.append(f'{count} {singular if count == 1 else plural}')
    return texts


# Klartext-Namen der Verweise, die der Nutzer in Formularen auswählt (Schlüssel
# klein geschrieben); alle übrigen erscheinen als Tabelle.Spalte.
FK_LABELS = {
    ('invoices', 'owncompanyid'): 'Eigene Firma',
    ('invoices', 'customerid'): 'Kunde',
    ('invoices', 'bankaccountid'): 'Bankkonto',
    ('invoices', 'sourcequoteid'): 'Quell-Angebot',
    ('invoiceitems', 'invoiceid'): 'Rechnung',
    ('invoiceitems', 'articleid'): 'Artikel',
}


def explain_fk_violation(conn, table, row):
    """Klartext, welche Verweise von ``row`` (Spalte → Wert) ins Leere zeigen.

    Geprüft wird gegen die Fremdschlüssel, die *diese* Datenbank für ``table``
    tatsächlich führt (``PRAGMA foreign_key_list``), nicht gegen das, was der
    Code erwartet – so fällt auch ein abweichendes Schema auf. Muss auf
    derselben Verbindung laufen wie die gescheiterte Anweisung, damit noch
    nicht committete Zeilen derselben Transaktion mitzählen.
    """
    values = {str(k).lower(): v for k, v in row.items()}
    missing, present = [], []
    for fk in conn.execute(f'PRAGMA foreign_key_list("{table}")').fetchall():
        parent, column, parent_column = fk[2], fk[3], fk[4]
        value = values.get(column.lower())
        if value is None:
            continue                      # NULL verweist nie ins Leere
        label = FK_LABELS.get((table.lower(), column.lower()), f'{table}.{column}')
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                            "AND name = ? COLLATE NOCASE", (parent,)).fetchone():
            missing.append(f'{label} {value}: die Tabelle {parent} fehlt')
            continue
        hit = conn.execute(f'SELECT 1 FROM "{parent}" WHERE "{parent_column or "rowid"}" = ? '
                           'LIMIT 1', (value,)).fetchone()
        if hit:
            present.append(f'{label} {value} → {parent}')
        else:
            missing.append(f'{label} mit ID {value} gibt es nicht (Tabelle {parent})')
    if missing:
        return 'Verweis ins Leere – ' + '; '.join(missing)
    return ('Verweis ins Leere laut SQLite, obwohl alle Verweise vorhanden sind ('
            + (', '.join(present) or 'keine gesetzt')
            + ') – Datenbank prüfen (PRAGMA foreign_key_check, integrity_check)')


@contextmanager
def fk_explained(conn, table, row):
    """Übersetzt ein „FOREIGN KEY constraint failed“ der umschlossenen Anweisung
    in eine :class:`ForeignKeyError` mit Klartext (siehe explain_fk_violation)."""
    try:
        yield
    except sqlite3.IntegrityError as exc:
        if isinstance(exc, ForeignKeyError) or 'FOREIGN KEY' not in str(exc):
            raise
        raise ForeignKeyError(explain_fk_violation(conn, table, row)) from exc


#: Was im Nachspiel-Protokoll (``sql_operations.sql``) nie roh in einem Textwert steht: jedes Steuerzeichen (Unicode-Kategorie ``Cc``: U+0000–U+001F und
#: U+007F–U+009F), die Zeilen- und Absatztrenner U+2028/U+2029 und das BOM U+FEFF. Ein Werkzeug, das die Datei Zeile für Zeile liest, bricht an einem davon
#: die Zeile um, schneidet bei NUL ab oder liest es anders.
_LOG_LITERAL_CONTROLS = re.compile(r'[\x00-\x1f\x7f-\x9f\u2028\u2029\ufeff]')


def log_sql_literal(param):
    """Ein Parameter als SQL-Literal für das Nachspiel-Protokoll (``Database._log_sql``): ``NULL``, ein Text in Hochkommas (ein ``'`` darin verdoppelt), alles
    andere über ``str``.

    Enthält ein Text ein Steuerzeichen (``_LOG_LITERAL_CONTROLS``), steht er nie roh im Literal, sondern als ``CAST(X'<UTF-8 als Hex>' AS TEXT)`` – ``CAST(X'610a62' AS
    TEXT)`` für ``'a<LF>b'``, auch mit NUL: Der Eintrag bleibt EINE Zeile und spielt mit jedem Werkzeug (``executescript``, die Shell von SQLite, Zeile für Zeile)
    denselben Wert zurück, auch als Typ ``text`` (die Spalte wendet ihre Affinität an wie auf einen gebundenen Text). Zeit und Größe wachsen linear mit dem Wert – das
    Doppelte an Bytes –, es gibt keine Grenze für Argumente oder die Tiefe eines Ausdrucks; die Datenbank hat die Kodierung UTF-8. Ein Text ohne solches Zeichen sieht
    aus wie ein einfaches Literal."""
    if param is None:
        return 'NULL'
    if not isinstance(param, str):
        return str(param)
    if _LOG_LITERAL_CONTROLS.search(param):
        return "CAST(X'" + param.encode('utf-8').hex() + "' AS TEXT)"
    return "'" + param.replace("'", "''") + "'"


def _warn_replay_log(error):
    """Die Warnung im Server-Log, wenn sich ein Eintrag nicht ins Replay-Log schreiben ließ (Platte voll, Rechte): Die Daten sind da längst festgeschrieben. Eine
    Quelle für beide Wege (``Database._log_sql`` und ``Transaction``), damit der Wortlaut derselbe bleibt."""
    print(f"WARNUNG: Replay-Log konnte nicht geschrieben werden: {error}")


class Transaction:
    """Mehrere Schreibschritte in EINER Transaktion: alles oder nichts.

    Methoden mit ``tx=``-Parameter schreiben über ``tx.conn`` und legen ihre
    Einträge für das Replay-Log in ``tx.log`` ab. Ins Log (sql_operations.sql)
    gehen sie erst nach dem Commit – ein zurückgerolltes Statement darf dort
    nie landen.
    """

    def __init__(self, db):
        self._db = db
        self.conn = db._get_connection()
        self.log = []

    def write(self, sql, params, description):
        """Eine Anweisung ausführen und fürs Replay-Log vormerken (ohne ``description`` nur ausführen). Returns den Cursor."""
        cursor = self.conn.execute(sql, params)
        if description:
            self.log.append((sql, params, description))
        return cursor

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.conn.commit()
            else:
                self.conn.rollback()
        finally:
            self.conn.close()
        if exc_type is None:
            for entry in self.log:
                try:
                    if self._db._log_sql(*entry) is False:
                        break                     # Die Warnung steht schon im Server-Log; kein späterer Eintrag ohne den früheren.
                except Exception as e:
                    # Die Daten sind festgeschrieben. Ein Fehler beim Protokollieren
                    # (Platte voll, Rechte) darf den Vorgang nicht als gescheitert
                    # melden – sonst speichert der Nutzer dieselbe Rechnung noch einmal.
                    _warn_replay_log(e)
                    break
        return False


class _CoreMixin:
    _initialized_dbs = set()
    _init_lock = threading.Lock()
    _app_objects = None                              # ``{(Art, Name)}`` der Trigger und Sichten, die das Schema der App selbst anlegt (``_app_schema_objects``)
    _app_objects_lock = threading.Lock()
    _reference_numbers = itertools.count(1)
    _CONTACTS_QUERY = '''
        SELECT
            c.ID,                          -- 0  id
            c.ContactType,                 -- 1  contact_type
            c.CustomerNumber,              -- 2  customer_number
            COALESCE(
                c.DisplayName,
                CASE c.EntityType
                    WHEN 'company' THEN cd.CompanyName
                    WHEN 'person'  THEN TRIM(
                        COALESCE(pd.Title      || ' ', '') ||
                        COALESCE(pd.FirstName  || ' ', '') ||
                        COALESCE(pd.LastName,           '')
                    )
                    ELSE c.DisplayName
                END
            )                          AS display_name,  -- 3
            CASE c.EntityType
                WHEN 'company' THEN cd.CompanyName
                WHEN 'person'  THEN COALESCE(
                    cd2.CompanyName,
                    pd.CompanyName_Free
                )
                ELSE NULL
            END                        AS company_name,  -- 4
            ca.Street,                     -- 5  street
            ca.PostalCode,                 -- 6  postal_code
            ca.City,                       -- 7  city
            COALESCE(ca.Country, 'DE')  AS country,       -- 8
            c.Email,                       -- 9  email
            c.Phone,                       -- 10 phone
            COALESCE(cd.TaxID,       '') AS tax_id,        -- 11
            c.Notes,                       -- 12 notes
            c.Logo,                        -- 13 logo
            COALESCE(CASE WHEN cd2.ContactID IS NULL THEN cd.BuyerRouteID ELSE cd2.BuyerRouteID END, '') AS buyer_route_id, -- 14 (eine Person hat keine eigene, nur die ihrer Firma)
            c.EntityType,                  -- 15 entity_type  (NEW)
            c.DisplayName AS display_name_manual, -- 16      (NEW)
            cd.LegalForm,                  -- 17 legal_form   (NEW)
            pd.Salutation,                 -- 18 salutation   (NEW)
            pd.Title,                      -- 19 title        (NEW)
            pd.FirstName,                  -- 20 first_name   (NEW)
            pd.LastName,                   -- 21 last_name    (NEW)
            pd.DateOfBirth,                -- 22 date_of_birth(NEW)
            pd.CompanyContactID,           -- 23              (NEW)
            pd.CompanyName_Free,           -- 24              (NEW)
            ca.AddressLine1,               -- 25 address_line1
            c.Abbreviation,                -- 26 abbreviation
            (SELECT GROUP_CONCAT(ctl.TypeKey, ',')
             FROM ContactTypeLinks ctl
             WHERE ctl.ContactID = c.ID
             ORDER BY ctl.TypeKey)         AS type_keys,        -- 27
            pd.JobTitle,                   -- 28 job_title
            pd.Department,                 -- 29 department
            COALESCE(pd.IsPrimaryContact, 0) AS is_primary_contact, -- 30
            (SELECT GROUP_CONCAT(pr.RoleKey, ',')
             FROM PersonRoles pr
             WHERE pr.ContactID = c.ID
             ORDER BY pr.RoleKey)          AS role_keys,        -- 31
            cd.DatevConsultantNo           AS datev_consultant_no, -- 32 (2.3.0, nur die eigene Firma trägt sie)
            cd.DatevClientNo               AS datev_client_no,  -- 33
            c.VatMethod                    AS vat_method,       -- 34 (2.4.0, Rohwert: gelesen wird er mit contacts.vat_method)
            c.Website                      AS website,          -- 35 (2.15.0, NULL = keine)
            -- 36–41: was ein Beleg zum Namen in Spalte 4 nennt – bei einer Person mit verknüpfter Firma die Angaben der Firma (contacts.document_tax_id, document_address);
            -- hat die Firma keine Anschrift, die der Person
            CASE WHEN cd2.ContactID IS NULL THEN cd.TaxID ELSE cd2.TaxID END             AS document_tax_id,        -- 36
            CASE WHEN ca2.ID IS NULL THEN ca.AddressLine1 ELSE ca2.AddressLine1 END      AS document_address_line1, -- 37
            CASE WHEN ca2.ID IS NULL THEN ca.Street ELSE ca2.Street END                  AS document_street,        -- 38
            CASE WHEN ca2.ID IS NULL THEN ca.PostalCode ELSE ca2.PostalCode END          AS document_postal_code,   -- 39
            CASE WHEN ca2.ID IS NULL THEN ca.City ELSE ca2.City END                      AS document_city,          -- 40
            CASE WHEN ca2.ID IS NULL THEN ca.Country ELSE ca2.Country END                AS document_country,       -- 41
            c2.Email                                                                     AS company_email           -- 42 (contacts.document_email)
        FROM Contacts c
        LEFT JOIN CompanyDetails    cd ON c.ID = cd.ContactID
        LEFT JOIN PersonDetails     pd ON c.ID = pd.ContactID
        LEFT JOIN ContactAddresses  ca ON c.ID = ca.ContactID AND ca.AddressType = 'main'
        LEFT JOIN CompanyDetails    cd2 ON cd2.ContactID = pd.CompanyContactID AND c.EntityType = 'person' AND TRIM(cd2.CompanyName) <> ''
        LEFT JOIN Contacts          c2  ON c2.ID = cd2.ContactID
        LEFT JOIN ContactAddresses  ca2 ON ca2.ContactID = cd2.ContactID AND ca2.AddressType = 'main'
                                       AND TRIM(COALESCE(ca2.Street, '') || COALESCE(ca2.PostalCode, '') || COALESCE(ca2.City, '')) <> ''
    '''
    def __init__(self, db_name=None):
        # Ohne expliziten Pfad richtet sich die DB nach dem angemeldeten Benutzer
        # (data/users/<user>/buch.db); ohne Benutzer-Kontext (Werkzeuge,
        # Tests) ist das ./data/buch.db. Ein explizit übergebenes db_name (z. B. Tests)
        # gewinnt immer.
        if db_name is None:
            import userctx
            db_name = userctx.user_db_path()
        self.db_name = db_name
        # Ensure the directory exists
        db_dir = os.path.dirname(self.db_name)
        if db_dir and not os.path.exists(db_dir):
            os.makedirs(db_dir, exist_ok=True)

        key = os.path.abspath(self.db_name)
        if not self._is_initialized(key):
            with _CoreMixin._init_lock:
                if not self._is_initialized(key):             # double-checked locking
                    self.initialize_database()
                    _CoreMixin._initialized_dbs.add(key)      # erst nach Erfolg markieren

    @staticmethod
    def _is_initialized(key):
        """Wurde die Datei unter ``key`` in diesem Prozess schon eingerichtet – und ist
        sie es noch?

        Der Pfad allein reicht nicht: Die Datei kann seither ersetzt worden sein
        (zurückgespielte Sicherung eines älteren Standes, neu angelegte Datei am
        selben Ort). Deshalb zählt zusätzlich die Schema-Zahl in der Datei – weicht
        sie ab, läuft ``initialize_database`` erneut (Migration bzw. Sperre gegen
        neuere Datenbanken).
        """
        if key not in _CoreMixin._initialized_dbs:
            return False
        from version import SCHEMA_VERSION
        if not os.path.isfile(key):
            return False
        try:
            conn = sqlite3.connect(key)
            try:
                return conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
            finally:
                conn.close()
        except sqlite3.Error:
            return False

    def _get_connection(self):
        """Get a database connection with foreign keys enabled"""
        conn = sqlite3.connect(self.db_name)
        conn.execute('PRAGMA foreign_keys = ON')
        return conn
    def transaction(self):
        """Mehrere Schreibschritte atomar ausführen (siehe :class:`Transaction`)."""
        return Transaction(self)

    def _writing(self, tx=None):
        """Worin eine Methode mit ``tx=``-Parameter schreibt: die Transaktion des Aufrufers (Commit, Protokoll und Schließen sind seine Sache) oder eine eigene."""
        return nullcontext(tx) if tx else self.transaction()

    @contextmanager
    def _reading(self, conn=None):
        """Eine Verbindung zum Lesen: die der laufenden Transaktion (``conn``; sie bleibt offen) oder eine eigene, die danach geschlossen ist."""
        own = self._get_connection() if conn is None else None
        try:
            yield conn if own is None else own
        finally:
            if own is not None:
                own.close()

    def record_state(self, table, record_id, conn=None):
        """Der Änderungsstand (``row_state``) des Datensatzes ``record_id`` aus ``table`` (einer Tabelle von ``RECORD_ROWS``) – ``None``, wenn es ihn nicht gibt (ohne ID: die
        Maske eines neuen). ``conn``: die Verbindung der laufenden Transaktion."""
        if record_id is None:
            return None
        with self._reading(conn) as reader:
            first, *details = [state_rows(reader.execute(sql, (record_id,)), skip) for sql, skip in RECORD_ROWS[table]]
        return row_state([*first, *(row for rows in details for row in ((), *rows))]) if first else None

    @staticmethod
    def _minor_opt(value):
        """to_minor, aber None bleibt None (fuer optionale Geldspalten)."""
        return None if value is None or value == '' else to_minor(value)
    @staticmethod
    def _euro_row(row, *money_indices):
        """Wandelt die angegebenen Spalten einer DB-Zeile von Minor Units (int)
        in Euro-Decimal um. Geld wird intern als Festkomma-Integer gespeichert
        (siehe money.py); Konsumenten erhalten Euro-Decimal. None bleibt None.

        Gibt None zurueck, wenn row None ist (z.B. fetchone ohne Treffer).
        """
        if row is None:
            return None
        row = list(row)
        for i in money_indices:
            if row[i] is not None:
                row[i] = from_minor(row[i])
        return tuple(row)
    def _log_sql(self, sql_template, params, description):
        """Helper function to log SQL statements

        Die Werte stehen als Literale im Befehl (``log_sql_literal``): Der Eintrag im Nachspiel-Protokoll ist EINE Zeile.

        Scheitert das Schreiben des Protokolls (Platte voll, Rechte), steht eine Warnung im Server-Log (``_warn_replay_log``), und die Methode endet ohne Fehler: Der
        Aufrufer hat vorher festgeschrieben, ein Fehler hier darf den Vorgang nicht als gescheitert melden. Sie liefert dann ``False`` (sonst ``True``), damit ein
        Aufrufer mit mehreren Einträgen nach dem ersten Fehlschlag aufhören kann.

        Args:
            sql_template: SQL template string (e.g., 'INSERT INTO Zahlung (...) VALUES (?, ?, ...)')
            params: Tuple of parameters
            description: Description for the log entry
        """
        try:
            from importers.document_parser import DocumentParser
            parser = DocumentParser()

            # Platzhalter ersetzen: Template an '?' splitten und Literale
            # einflechten – ein '?' INNERHALB eines Parameterwerts kann so
            # keine nachfolgenden Ersetzungen verschieben.
            pieces = sql_template.split('?')
            if len(pieces) == len(params) + 1:
                out = [pieces[0]]
                for param, tail in zip(params, pieces[1:]):
                    out.append(log_sql_literal(param))
                    out.append(tail)
                sql_statement = ''.join(out)
            else:
                # Platzhalter-Anzahl passt nicht (sollte nicht vorkommen):
                # Template unersetzt loggen statt falsch zu ersetzen
                sql_statement = sql_template
            parser.log_sql(sql_statement, params, description)
        except ImportError:
            pass  # Parser not available, skip logging
        except Exception as e:
            _warn_replay_log(e)
            return False
        return True
    def get_table_statistics(self):
        """Je Tabelle der Datenbank die Zahl ihrer Zeilen: ``[(Name, Anzahl)]``, nach Namen sortiert, ohne die internen Tabellen von SQLite.

        Der Name steht als Bezeichner in Anführungszeichen in der Abfrage (ein ``"`` darin verdoppelt): Eine über die SQL-Konsole angelegte Tabelle
        kann Leerzeichen oder Sonderzeichen im Namen tragen. Lässt sich eine Tabelle nicht zählen (etwa eine virtuelle Tabelle, deren Modul fehlt),
        steht statt der Zahl ``'–'`` da – die Übersicht der anderen bleibt."""
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
            statistics = []
            for (table_name,) in cursor.fetchall():
                name = str(table_name)
                if name.startswith('sqlite_'):
                    continue
                quoted = '"' + name.replace('"', '""') + '"'
                try:
                    cursor.execute(f'SELECT COUNT(*) FROM {quoted}')
                    count = cursor.fetchone()[0]
                except sqlite3.Error:
                    count = '–'
                statistics.append((name, count))
            return statistics
        finally:
            conn.close()

    def non_numeric_values(self):
        """Die Zahlenspalten, in denen Text oder Binärdaten stehen: ``[(Tabelle, Spalte, Anzahl, davon_leer)]``, nach Tabelle und Spalte sortiert, ohne
        die internen Tabellen von SQLite; leer, wenn alles stimmt. Nur lesend – die Prüfung ändert nichts und sperrt nichts.

        Eine Spalte mit dem deklarierten Typ ``INTEGER`` oder ``REAL`` (``NUMBER_TYPES``) nimmt in SQLite jeden Wert. Über die Masken der App
        entsteht dort kein Text, wohl aber über eine zurückgespielte Sicherung oder die SQL-Konsole; SQL rechnet damit still mit 0. ``Anzahl`` ist
        die Zahl der Zeilen, deren Wert laut ``typeof`` ein ``text`` oder ein ``blob`` ist – auch leerer Text: Er lässt dieselben Seiten scheitern wie
        anderer. ``davon_leer`` ist der Teil davon, der ein ``text`` ist, der nach dem Entfernen von Leerraum (Leerzeichen, Tabulator, Zeilenumbruch,
        Wagenrücklauf) leer ist. NULL zählt nicht.

        Eine Abfrage je Tabelle (``SUM(CASE …)`` je Spalte). Namen stehen als Bezeichner in Anführungszeichen im Text der Abfrage, Werte nie.
        Lässt sich eine Tabelle nicht lesen (etwa eine virtuelle Tabelle, deren Modul fehlt), bleibt sie außen vor und steht mit Namen und Art des
        Fehlers im Server-Log – die anderen werden geprüft."""
        conn = self._get_connection()
        try:
            tables = [str(name) for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
                      if not str(name).startswith('sqlite_')]
            found = []
            for table in tables:
                try:
                    columns = [str(name) for name, declared in conn.execute('SELECT name, type FROM pragma_table_info(?)', (table,))
                               if (declared or '').strip().upper() in NUMBER_TYPES]
                    if not columns:
                        continue
                    sums = ', '.join(
                        f"COALESCE(SUM(CASE WHEN typeof({quoted}) IN ('text', 'blob') THEN 1 ELSE 0 END), 0), "
                        f"COALESCE(SUM(CASE WHEN typeof({quoted}) = 'text' AND TRIM({quoted}, ' ' || char(9) || char(10) || char(13)) = '' "
                        f"THEN 1 ELSE 0 END), 0)" for quoted in map(self._sql_identifier, columns))
                    counts = conn.execute(f'SELECT {sums} FROM {self._sql_identifier(table)}').fetchone()
                except sqlite3.Error as error:
                    print(f"WARNUNG: Bestandsprüfung der Zahlenspalten: Tabelle {table!r} übersprungen ({type(error).__name__}: {error})")
                    continue
                found.extend((table, column, count, blank) for column, count, blank in zip(columns, counts[0::2], counts[1::2]) if count)
            return sorted(found)
        finally:
            conn.close()

    @classmethod
    def _app_schema_objects(cls):
        """Die Trigger und Sichten, die das Schema der App selbst anlegt, als Menge ``(Art, Name, Tabelle)`` – so, wie ``foreign_schema_objects`` sie nennt (``Art``:
        ``'trigger'`` oder ``'view'``, wie in ``sqlite_master``).

        Gelesen aus einer frisch eingerichteten Datenbank im Speicher (``initialize_database``, dieselbe Einrichtung wie bei jeder neuen Datenbank): Was das Schema künftig
        anlegt, kommt von selbst dazu, es gibt keine Liste von Hand. Einmal je Prozess gebildet und gemerkt (Größenordnung Millisekunden); schlägt es fehl, wird nichts
        gemerkt, und der Aufrufer sieht die Ausnahme."""
        with _CoreMixin._app_objects_lock:
            if _CoreMixin._app_objects is None:
                _CoreMixin._app_objects = cls._read_app_schema_objects()
            return _CoreMixin._app_objects

    @classmethod
    def _read_app_schema_objects(cls):
        """Eine frische Datenbank im Speicher einrichten und ihre Trigger und Sichten lesen (``_app_schema_objects``). Die Einrichtung öffnet und schließt mehrere
        Verbindungen nacheinander; ein benannter Speicher mit gemeinsamem Cache bleibt bestehen, solange ``keeper`` offen ist."""
        uri = f'file:ub-app-schema-{next(_CoreMixin._reference_numbers)}?mode=memory&cache=shared'

        class Reference(cls):
            def _get_connection(self):
                conn = sqlite3.connect(uri, uri=True)
                conn.execute('PRAGMA foreign_keys = ON')
                return conn

        keeper = sqlite3.connect(uri, uri=True)
        try:
            reference = Reference.__new__(Reference)               # ohne ``__init__``: keine Datei, kein Eintrag in ``_initialized_dbs``
            reference.db_name = uri
            reference.initialize_database()
            if not keeper.execute("SELECT 1 FROM sqlite_master WHERE type = 'table'").fetchone():
                raise RuntimeError('die Referenzdatenbank im Speicher enthält keine Tabelle')
            return frozenset((str(kind), str(name), str(table))
                             for kind, name, table in keeper.execute("SELECT type, name, tbl_name FROM sqlite_master WHERE type IN ('trigger', 'view')"))
        finally:
            keeper.close()

    def foreign_schema_objects(self):
        """Die Trigger und Sichten dieser Datenbank, die das Schema der App nicht selbst anlegt: ``[(Art, Name, Tabelle)]``, nach Art, Name und Tabelle sortiert. Nur
        lesend – die Prüfung ändert nichts und sperrt nichts.

        ``Art`` ist ``'trigger'`` oder ``'view'`` wie in ``sqlite_master``; ``Tabelle`` bei einem Trigger die Tabelle, an der er hängt, bei einer Sicht ihr eigener Name.
        Solche Objekte entstehen nicht über die Masken, sondern über die SQL-Konsole oder eine zurückgespielte Sicherung; ein Trigger kann jede spätere Buchung
        verändern. Was die App selbst anlegt, bestimmt ``_app_schema_objects`` aus dem Schema, nie eine Liste von Hand. SQLite legt selbst weder Trigger noch Sichten an: auch ein
        Objekt, dessen Name mit ``sqlite_`` beginnt, steht in der Liste. Die Schattentabellen virtueller Tabellen sind Tabellen und kommen nicht vor. Verglichen werden
        Art, Name und Tabelle.

        Scheitert die Abfrage (oder die Einrichtung der Referenz), bleibt die Liste leer und der Fehler steht im Server-Log."""
        try:
            known = self._app_schema_objects()
            conn = self._get_connection()
            try:
                rows = conn.execute("SELECT type, name, tbl_name FROM sqlite_master WHERE type IN ('trigger', 'view')").fetchall()
            finally:
                conn.close()
        except Exception as error:
            print(f"WARNUNG: Prüfung auf Trigger und Sichten, die nicht von der App stammen, nicht möglich ({type(error).__name__}: {error})")
            return []
        return sorted((str(kind), str(name), str(table)) for kind, name, table in rows if (str(kind), str(name), str(table)) not in known)

    @staticmethod
    def _sql_identifier(name):
        """Ein Tabellen- oder Spaltenname als Bezeichner in Anführungszeichen (ein ``"`` darin verdoppelt)."""
        return '"' + str(name).replace('"', '""') + '"'

    @staticmethod
    def _sql_literal(value):
        """Ein Wert aus der Datenbank als SQL-Literal für den DB-Export: NULL, Zahl, ``X'…'`` für Binärdaten, sonst Text in Hochkommas."""
        if value is None:
            return 'NULL'
        if isinstance(value, bool):
            return '1' if value else '0'
        if isinstance(value, int):
            return str(value)
        if isinstance(value, float):
            if value != value:
                return 'NULL'
            if value in (float('inf'), float('-inf')):
                return '9e999' if value > 0 else '-9e999'
            return repr(value)
        if isinstance(value, (bytes, bytearray, memoryview)):
            return "X'" + bytes(value).hex() + "'"
        return "'" + str(value).replace("'", "''") + "'"

    def export_to_sql(self, filepath: str) -> tuple[int, int]:
        """Alle Tabellen als INSERT-Befehle in eine .sql-Datei schreiben (ohne die internen Tabellen von SQLite und ohne leere Tabellen).

        Tabellen- und Spaltennamen stehen als Bezeichner in Anführungszeichen (``_sql_identifier``), Werte als Literale (``_sql_literal``) –
        ein Name aus der SQL-Konsole mit Leerzeichen, Klammern oder einem Semikolon bleibt ein Name und wird nie ein eigener Befehl; die
        Kommentarzeile je Tabelle nennt den Namen ohne Zeilenumbrüche. Returns ``(Tabellen, Zeilen)``."""
        import datetime
        import os
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
            tables = [str(row[0]) for row in cursor.fetchall() if not str(row[0]).startswith('sqlite_')]

            os.makedirs(os.path.dirname(filepath), exist_ok=True)
            tables_exported = 0
            rows_exported = 0
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(f"-- DB-Export {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write("-- Direkt verwendbar im SQL-Konsolenbereich (INSERT-Statements)\n\n")
                for table in tables:
                    quoted = self._sql_identifier(table)
                    cursor.execute(f'SELECT * FROM {quoted}')
                    rows = cursor.fetchall()
                    if not rows:
                        continue
                    cols_sql = ', '.join(self._sql_identifier(d[0]) for d in cursor.description)
                    f.write('-- ' + ' '.join(table.split()) + '\n')
                    f.write(f'INSERT INTO {quoted} ({cols_sql}) VALUES\n')
                    last = len(rows) - 1
                    for idx, row in enumerate(rows):
                        vals_sql = ', '.join(self._sql_literal(v) for v in row)
                        # Letzte Zeile bekommt Semikolon, alle anderen ein Komma
                        f.write(f'({vals_sql});\n' if idx == last else f'({vals_sql}),\n')
                        rows_exported += 1
                    f.write('\n')
                    tables_exported += 1
            return tables_exported, rows_exported
        finally:
            conn.close()


# So viele Treffer liefern die Suchen der Belege und Buchungen höchstens – auch bei einem direkten Aufruf der Datenbankschicht.
SEARCH_LIMIT_MAX = 50


def search_limit(limit):
    """``limit`` einer Suche, auf 1 bis ``SEARCH_LIMIT_MAX`` begrenzt: SQLite liest ein ``LIMIT`` unter 0 als „ohne Grenze“."""
    return max(1, min(int(limit), SEARCH_LIMIT_MAX))


def fold_text(value):
    """Text für die Suche ohne Rücksicht auf die Schreibweise (``str.casefold``, auch Umlaute und ß) und darauf, ob ein Umlaut als ein oder als zwei Zeichen
    gespeichert ist (Unicode NFC); NULL bleibt NULL."""
    return None if value is None else unicodedata.normalize('NFC', str(value)).casefold()


def add_fold_function(conn):
    """Die SQL-Funktion ``ub_fold(x)`` (= ``fold_text``) auf ``conn`` anmelden – nur für die Suchen der Belege und Buchungen."""
    conn.create_function('ub_fold', 1, fold_text, deterministic=True)
