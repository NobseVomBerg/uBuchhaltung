# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Database-Mixin: settings – die Einstellungen eines Benutzers (Tabelle ``Settings``: je Name ein Eintrag mit einem Wert als Text).

Jeder Benutzer hat seine eigene Datenbank. Es gibt nur die Namen von ``SETTING_NAMES`` (Positivliste): Jeder andere Name ist beim Lesen wie beim
Schreiben ein ``ValueError``. Ein Wert ist ein Text von 1 bis ``SETTING_VALUE_MAX`` Zeichen ohne Steuerzeichen; was er bedeutet, entscheidet der
Leser der Einstellung.

Gelesen wird streng (``get_setting``): Was kein Text von 1 bis ``SETTING_VALUE_MAX`` Zeichen ist – kein Eintrag, ein anderer Typ, leer, zu lang, kein
UTF-8 –, gilt als nicht gesetzt (``None``) und ist nie ein Fehler: Ein Wert, der per SQL-Konsole an der Anwendung vorbei in die Tabelle kam, sperrt keine Seite.
Geschrieben wird in EINER Transaktion (``BEGIN IMMEDIATE``), je Name eine Zeile (ein neuer Wert ersetzt den alten, ``None`` löscht den Eintrag);
das Replay-Log folgt nach dem Commit."""

#: Die gewählte Ansicht des Dashboards (die Nummer der Ansicht als Text).
SETTING_DASHBOARD_VIEW = 'dashboard_view'

#: Die Grundlage der Zahlen des Dashboards (der Schlüssel einer Grundlage, ``server.pages_dashboard.BASES``).
SETTING_DASHBOARD_BASIS = 'dashboard_basis'

#: Der Text im Vorlauf-Feld „Exportiert von“ des DATEV-Stapels; ohne Eintrag ``uBuchhaltung``.
SETTING_DATEV_EXPORTED_BY = 'datev_exported_by'

#: Bucht die App die geringwertigen Wirtschaftsgüter zum Jahresende selbst aus (``db/year_end.py``)? Nur der Wert ``1`` heißt ja; ohne Eintrag: nein.
SETTING_GWG_YEAR_END = 'gwg_year_end'

#: Die Namen, die es gibt (Positivliste).
SETTING_NAMES = frozenset({SETTING_DASHBOARD_VIEW, SETTING_DASHBOARD_BASIS, SETTING_DATEV_EXPORTED_BY, SETTING_GWG_YEAR_END})

#: So viele Zeichen hat ein Wert höchstens.
SETTING_VALUE_MAX = 200

#: Die festen Sätze der Ablehnung (``ValueError``): nie mit dem Namen oder dem Wert darin.
SETTING_NAME_UNKNOWN = 'Unbekannte Einstellung.'
SETTING_VALUE_INVALID = 'Ungültiger Wert für die Einstellung.'

# Gelesen als BLOB und nur, wenn die Zelle Text ist: Ein Text, der kein UTF-8 ist, ließe sonst schon das Lesen mit einem Fehler scheitern.
_READ = "SELECT CAST(Value AS BLOB) FROM Settings WHERE Name = ? AND typeof(Value) = 'text'"
_WRITE = 'INSERT INTO Settings (Name, Value) VALUES (?, ?) ON CONFLICT(Name) DO UPDATE SET Value = excluded.Value'
_DELETE = 'DELETE FROM Settings WHERE Name = ?'


def _checked_name(name):
    """``name``, wenn es eine Einstellung dieses Namens gibt – sonst ``ValueError`` mit festem Satz (nie mit dem Namen darin)."""
    if not isinstance(name, str) or name not in SETTING_NAMES:
        raise ValueError(SETTING_NAME_UNKNOWN)
    return name


def _is_valid_value(value):
    """Ein Text von 1 bis ``SETTING_VALUE_MAX`` Zeichen ohne Steuerzeichen (``str.isprintable``: auch Zeilenumbruch, Tabulator, unsichtbare Formatzeichen und
    Trennzeichen außer dem Leerzeichen zählen nicht dazu – ein Wert steht einzeilig im Replay-Log)."""
    return isinstance(value, str) and 0 < len(value) <= SETTING_VALUE_MAX and value.isprintable()


class SettingsMixin:
    def get_setting(self, name) -> str | None:
        """Der Wert der Einstellung ``name`` als Text – oder ``None``, wenn es keinen Eintrag gibt oder der gespeicherte Wert kein Text von 1 bis ``SETTING_VALUE_MAX`` Zeichen ist
        (anderer Typ, leer, zu lang, kein UTF-8). Ein unbekannter Name ist ein ``ValueError``. Rein lesend; löst wegen des Inhalts der Datenbank nie eine Ausnahme aus."""
        _checked_name(name)
        conn = self._get_connection()
        try:
            row = conn.execute(_READ, (name,)).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        try:
            value = row[0].decode('utf-8')
        except UnicodeDecodeError:
            return None
        return value if 1 <= len(value) <= SETTING_VALUE_MAX else None

    def set_setting(self, name, value) -> None:
        """Die Einstellung ``name`` auf den Text ``value`` setzen (ein vorhandener Eintrag wird ersetzt) – oder mit ``value=None`` den Eintrag löschen (ohne Eintrag gilt der Standard der
        Einstellung). Ein unbekannter Name und ein Wert, der kein Text von 1 bis ``SETTING_VALUE_MAX`` Zeichen ohne Steuerzeichen ist, sind ein ``ValueError`` mit festem Satz; dann ist
        nichts geschrieben. Das Replay-Log folgt nach dem Commit, und nur, wenn sich eine Zeile geändert hat."""
        _checked_name(name)
        if value is not None and not _is_valid_value(value):
            raise ValueError(SETTING_VALUE_INVALID)
        self.set_settings({name: value})

    def set_settings(self, values) -> None:
        """Mehrere Einstellungen in EINER Transaktion setzen (``values``: Name → Text oder ``None``, wie ``set_setting``): alle oder keine. Geprüft
        wird vor dem Schreiben – bei einem unbekannten Namen oder einem ungültigen Wert (``ValueError`` mit festem Satz) ist nichts geschrieben."""
        statements = []
        for name, value in dict(values).items():
            _checked_name(name)
            if value is not None and not _is_valid_value(value):
                raise ValueError(SETTING_VALUE_INVALID)
            statements.append((_DELETE, (name,), 'Delete setting') if value is None else (_WRITE, (name, value), 'Set setting'))
        with self.transaction() as tx:
            tx.conn.execute('BEGIN IMMEDIATE')
            for sql, params, description in statements:
                if tx.conn.execute(sql, params).rowcount:
                    tx.log.append((sql, params, description))
