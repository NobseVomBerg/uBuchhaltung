# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Database-Mixin: year_end – die Jahresbuchung der geringwertigen Wirtschaftsgüter (Tabelle ``YearEndBookings``).

Wer geringwertige Wirtschaftsgüter auf dem Anlagekonto ``GWG_ACCOUNT`` (0670) erfasst, bucht sie zum Jahresende in den Aufwand
(``GWG_EXPENSE_ACCOUNT``, 6260): „6260 an 0670“. Mit der Einstellung ``SETTING_GWG_YEAR_END`` führt die App diese Buchung selbst – EINE je
abgeschlossenem Kalenderjahr, zum 31.12., über den Betrag, den alle übrigen Sätze des Jahres auf 0670 stehen lassen (Soll minus Haben).
**Danach steht 0670 in jedem abgeschlossenen Jahr mit einer Jahresbewegung von null.**

* **Gerechnet wird wie in der Summen- und Saldenliste** (``db.susa.book_group``): netto, wo der Satz einen Steuerbetrag trägt, brutto ohne
  Steuer. Was jemand im selben Jahr schon selbst ausgebucht hat – über den AfA-Plan einer Anlage oder von Hand –, steht im Haben und zählt mit.
* **Mehr ausgebucht als zugegangen:** Steht in einem Jahr mehr im Haben als im Soll (eine Erstattung, eine Umbuchung auf ein anderes
  Anlagekonto oder die Ausbuchung eines Guts, das die Jahresbuchung eines früheren Jahres schon abgeschrieben hat), nimmt die Jahresbuchung den
  Überhang zurück: „0670 an 6260“ (Betrag in ``GwgYearEnd.entries`` negativ). So wird über die Jahresgrenze nichts doppelt abgeschrieben. Erst
  wenn das Jahr abgeschlossen ist – bis dahin steht die Ausbuchung des laufenden Jahres neben der Jahresbuchung des alten.
* **Nur abgeschlossene Jahre:** Das laufende Jahr bekommt nichts.
* **Die Buchung gehört der App:** ``YearEndBookings`` nennt sie. Jeder Lauf stellt sie auf den Betrag und die Form, die zum Bestand passen –
  auch nach einer Änderung von Hand; wird der Betrag 0, geht der Satz (mit seinen Belegverknüpfungen). Text und Beleg-Nr. des Satzes bleiben,
  wie sie sind. Wird der Satz gelöscht, legt ihn der nächste Lauf neu an (die Zeile der Tabelle geht per Kaskade mit).
* **Schon exportiert:** Ändert der Lauf eine Jahresbuchung, die in einem Buchungsstapel stand (``BookingExports``), oder legt er eine in
  einem Jahr an, aus dem schon Sätze in einem Stapel standen, gilt sie als „seit dem Export geändert“
  (``YearEndBookings.ChangedSinceExport``, ``GwgYearEnd.reexport``), bis ein Export sie führt (``Database.mark_datev_export`` setzt den
  Vermerk zurück). Das Merkmal „exportiert“ selbst bleibt, wie es ist. Fällt eine exportierte Jahresbuchung ganz weg (Betrag 0), bleibt
  kein Vermerk.
* **Nichts still falsch:** Fehlt eines der beiden Konten, ist es mehrfach im Kontenrahmen oder zugleich ein Zahlungs-, Steuer- oder Wartekonto,
  liest die Liste einen Satz auf 0670 nicht (Datum, Betrag, Buchungsart, Umbuchung unbekannter Richtung) oder führt sie auf 0670 einen
  anderen Betrag, als der Empfänger des Buchungsstapels bucht (``db.susa.tax_as_exported``: Steuerbetrag und Steuerschlüssel passen nicht
  zusammen; eine Rundungsdifferenz bis zu einem Cent je Satz gilt als gleich), schreibt der Lauf nichts und meldet den Grund
  (``GwgYearEnd.state``). Konten legt er nie an.
* **SQL-Protokoll:** Was der Lauf schreibt, steht nach dem Commit im Protokoll (``Database.transaction``).

Ausschalten lässt vorhandene Jahresbuchungen stehen (sie sind gewöhnliche Buchungssätze und lassen sich löschen)."""
import datetime
from typing import NamedTuple

from . import datev_keys
from .matching import FORM_TRANSFER
from .settings import SETTING_GWG_YEAR_END

#: Das Anlagekonto der geringwertigen Wirtschaftsgüter und das Aufwandskonto ihrer Abschreibung (SKR04)
GWG_ACCOUNT = 670
GWG_EXPENSE_ACCOUNT = 6260

#: Die Art der Jahresbuchung in ``YearEndBookings.Kind``
KIND_GWG = 'gwg'

#: Der Wert der Einstellung, der die Jahresbuchung einschaltet (jeder andere: aus)
GWG_YEAR_END_ON = '1'

#: Die Zustände eines Laufs (``GwgYearEnd.state``): aus, in Ordnung – oder der Grund, aus dem nichts geschrieben wird
GWG_OFF = 'off'
GWG_OK = 'ok'
GWG_NO_ACCOUNT = 'no_account'               # der Kontenrahmen führt 0670 nicht: nichts zu tun
GWG_EXPENSE_MISSING = 'expense_missing'     # der Kontenrahmen führt 6260 nicht
GWG_AMBIGUOUS = 'ambiguous'                 # eines der beiden Konten steht mehrfach im Kontenrahmen
GWG_OWN_ACCOUNT = 'own_account'             # eines der beiden Konten ist zugleich ein Zahlungs-, Steuer- oder Wartekonto
GWG_UNREADABLE = 'unreadable'               # die Liste liest einen Satz auf 0670 (oder eine Zeile der Tabelle) nicht
GWG_TAX_UNCLEAR = 'tax_unclear'             # die Liste bucht die Steuer eines Satzes auf 0670 anders, als der Export sie ausweist
GWG_BLOCKERS = frozenset({GWG_EXPENSE_MISSING, GWG_AMBIGUOUS, GWG_OWN_ACCOUNT, GWG_UNREADABLE, GWG_TAX_UNCLEAR})

_INSERT = ("INSERT INTO Bookings (DateBooking, DateTax, Account_ID, COA_ID, CounterCOA_ID, Amount, Currency, Text, BookingType, Status, EntryForm) "
           "VALUES (?, ?, NULL, ?, ?, ?, 'EUR', ?, 'entry', 'posted', ?)")
# Das Steuerdatum bleibt beim Berichtigen, wie es ist: Der Export stempelt es (``mark_datev_export``)
_UPDATE = ("UPDATE Bookings SET DateBooking = ?, Account_ID = NULL, COA_ID = ?, CounterCOA_ID = ?, Amount = ?, TaxRate = NULL, "
           "TaxAmount = NULL, BookingType = 'entry', ParentBooking_ID = NULL, EntryForm = ?, DatevKey = NULL WHERE ID = ?")
_LINK = 'INSERT INTO YearEndBookings (Booking_ID, Kind, Year) VALUES (?, ?, ?)'
_UNLINK = 'DELETE FROM YearEndBookings WHERE Booking_ID = ? AND Kind = ?'
_FLAG_CHANGED = 'UPDATE YearEndBookings SET ChangedSinceExport = 1 WHERE Booking_ID = ? AND Kind = ?'
# Stand aus diesem Jahr schon ein Satz in einem Buchungsstapel?
_YEAR_EXPORTED = ("SELECT EXISTS (SELECT 1 FROM BookingExports x JOIN Bookings b ON b.ID = x.Booking_ID "
                  "WHERE b.DateBooking >= ? AND b.DateBooking <= ? AND b.BookingType != 'bank')")
# Die Jahresbuchungen samt dem, was an ihrem Satz zur Form gehört (LEFT JOIN: eine Zeile ohne Satz gibt es nur an der Kaskade vorbei)
_LINKED = ("SELECT y.Booking_ID, typeof(y.Year), y.Year, y.ChangedSinceExport, "
           "EXISTS (SELECT 1 FROM BookingExports x WHERE x.Booking_ID = y.Booking_ID), "
           "b.ID, b.DateBooking, b.Account_ID, b.COA_ID, b.CounterCOA_ID, typeof(b.Amount), b.Amount, "
           "b.TaxRate, b.TaxAmount, b.BookingType, b.ParentBooking_ID, b.EntryForm, b.DatevKey "
           "FROM YearEndBookings y LEFT JOIN Bookings b ON b.ID = y.Booking_ID WHERE y.Kind = ? ORDER BY y.Booking_ID")


class GwgYearEnd(NamedTuple):
    """Das Ergebnis eines Laufs (``sync_gwg_year_end``) oder der Stand (``gwg_year_end_status``): ``state`` (``GWG_OFF``, ``GWG_OK``,
    ``GWG_NO_ACCOUNT`` oder ein Grund aus ``GWG_BLOCKERS``), ``written`` und ``removed`` (angelegte oder geänderte bzw. gelöschte Jahresbuchungen
    dieses Laufs), ``entries`` (die Jahresbuchungen danach als ``(Jahr, Betrag in Minor Units)``, aufsteigend; ein negativer Betrag nimmt
    Abschreibung zurück: „0670 an 6260“), ``reexport`` (Jahre, deren Jahresbuchung seit dem Export des Jahres geändert oder angelegt wurde)
    und ``pending`` (nur im Stand: Ein Lauf hätte jetzt etwas zu schreiben – er steht noch aus oder ist gescheitert)."""
    state: str
    written: int = 0
    removed: int = 0
    entries: tuple = ()
    reexport: tuple = ()
    pending: bool = False


class _Stored(NamedTuple):
    """Eine Jahresbuchung des Bestands: ihr Satz, der Betrag mit Vorzeichen (``None``, wenn Betrag oder Konten nicht zu lesen sind), ob die
    Form stimmt, ob der Satz das Merkmal „exportiert“ trägt und ob er seit einem Export geändert wurde."""
    booking_id: int
    amount: int | None
    fits: bool
    exported: bool
    changed: bool


class _Found(NamedTuple):
    """Was ``_gwg_read`` liest: Zustand, die COA-IDs der beiden Konten, die Jahresbuchungen des Bestands (``{Jahr: _Stored}``), die Zeilen ohne
    Satz (Booking_IDs) und die Beträge, die stehen sollen (``{Jahr: Minor Units ≠ 0}``)."""
    state: str
    stored: dict
    orphans: tuple
    gwg_id: int | None = None
    expense_id: int | None = None
    targets: dict | None = None


def gwg_entry_text(year: int) -> str:
    """Der Buchungstext der Jahresbuchung eines Jahres."""
    return f'GWG {year}: Abschreibung zum Jahresende (automatisch)'


def _last_closed_year(today) -> int:
    return (today or datetime.date.today()).year - 1


def _entries(stored: dict) -> tuple:
    return tuple(sorted((year, entry.amount) for year, entry in stored.items() if entry.amount is not None))


def _reexport(stored: dict) -> tuple:
    return tuple(sorted(year for year, entry in stored.items() if entry.changed))


def _ids_of(coa_numbers: dict, number: int) -> list:
    return sorted(coa_id for coa_id, found in coa_numbers.items() if found == number)


def _read_stored(cursor, gwg_ids, expense_ids):
    """Die Jahresbuchungen des Bestands über ``cursor``: ``({Jahr: _Stored}, Zeilen ohne Satz, nicht lesbar?)``. Der Betrag trägt das Vorzeichen
    der Buchung: „6260 an 0670“ positiv, „0670 an 6260“ negativ."""
    stored, orphans, unreadable = {}, [], False
    for (link_id, year_type, year, changed, exported, booking_id, day, account_id, coa_id, counter_id, amount_type, amount, tax_rate, tax_amount,
         booking_type, parent_id, form, datev_key) in cursor.execute(_LINKED, (KIND_GWG,)).fetchall():
        if booking_id is None:
            orphans.append(link_id)
            continue
        if year_type != 'integer' or not 1 <= year <= 9999:
            unreadable = True
            continue
        signed = None
        if amount_type == 'integer' and amount > 0:
            if [coa_id] == expense_ids and [counter_id] == gwg_ids:
                signed = amount
            elif [coa_id] == gwg_ids and [counter_id] == expense_ids:
                signed = -amount
        fits = (signed is not None and day == f'{year:04d}-12-31' and account_id is None and not tax_rate and not tax_amount
                and booking_type == 'entry' and parent_id is None and form == FORM_TRANSFER and datev_key is None)
        stored[year] = _Stored(booking_id, signed, fits, bool(exported), changed == 1)
    return stored, tuple(orphans), unreadable


class YearEndMixin:
    def gwg_year_end_enabled(self) -> bool:
        """Ist die Jahresbuchung der geringwertigen Wirtschaftsgüter eingeschaltet (``SETTING_GWG_YEAR_END``)?"""
        return self.get_setting(SETTING_GWG_YEAR_END) == GWG_YEAR_END_ON

    def gwg_year_end_status(self, today=None) -> GwgYearEnd:
        """Der Stand der Jahresbuchungen, rein lesend: der Zustand, den ein Lauf jetzt hätte, die vorhandenen Jahresbuchungen, die Jahre,
        deren Jahresbuchung seit dem Export geändert wurde, und ob ein Lauf etwas zu schreiben hätte (``pending``). Ohne die Einstellung
        ``GWG_OFF`` – dann werden nur die vorhandenen Jahresbuchungen gelesen, nicht der Bestand. ``today`` wie bei ``sync_gwg_year_end``."""
        enabled = self.gwg_year_end_enabled()
        waiting = tuple(self.get_waiting_account_numbers()) if enabled else ()
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            if enabled:
                last_year = _last_closed_year(today)
                found = self._gwg_read(cursor, waiting, last_year)
                return GwgYearEnd(found.state, entries=_entries(found.stored), reexport=_reexport(found.stored),
                                  pending=bool(self._gwg_changes(found, last_year)))
            numbers = {coa_id: datev_keys.account_number(number)
                       for coa_id, number in cursor.execute('SELECT ID, AccountNumber FROM ChartOfAccounts').fetchall()}
            stored, _orphans, _unreadable = _read_stored(cursor, _ids_of(numbers, GWG_ACCOUNT), _ids_of(numbers, GWG_EXPENSE_ACCOUNT))
            return GwgYearEnd(GWG_OFF, entries=_entries(stored), reexport=_reexport(stored))
        finally:
            conn.close()

    def sync_gwg_year_end(self, today=None) -> GwgYearEnd:
        """Die Jahresbuchungen der geringwertigen Wirtschaftsgüter auf den Stand des Bestands bringen (Modul-Docstring): je abgeschlossenem Jahr
        anlegen, berichtigen oder löschen. ``today`` ist der Tag, an dem gerechnet wird (``datetime.date``, sonst heute) – abgeschlossen sind
        die Jahre davor.

        Ohne die Einstellung geschieht nichts (``GWG_OFF``, ohne den Bestand zu lesen). Sonst wird erst gelesen; nur wenn etwas zu schreiben ist,
        beginnt die Transaktion (``BEGIN IMMEDIATE``), liest im selben Stand noch einmal und schreibt danach – alles oder nichts; das
        SQL-Protokoll folgt nach dem Commit. Ein zweiter Lauf ändert nichts."""
        if not self.gwg_year_end_enabled():
            return GwgYearEnd(GWG_OFF)
        last_year = _last_closed_year(today)
        waiting = tuple(self.get_waiting_account_numbers())
        conn = self._get_connection()
        try:
            found = self._gwg_read(conn.cursor(), waiting, last_year)
            if not self._gwg_changes(found, last_year):
                return GwgYearEnd(found.state, entries=_entries(found.stored), reexport=_reexport(found.stored))
        finally:
            conn.close()
        written = removed = 0
        with self.transaction() as tx:                          # alles oder nichts; das SQL-Protokoll folgt nach dem Commit
            conn = tx.conn

            def write(sql, params, description):
                cursor = conn.execute(sql, params)
                tx.log.append((sql, params, description))
                return cursor

            conn.execute('BEGIN IMMEDIATE')
            found = self._gwg_read(conn.cursor(), waiting, last_year)
            stored = found.stored
            for action, year, booking_id, target in self._gwg_changes(found, last_year):
                day = f'{year:04d}-12-31'
                # „6260 an 0670“ schreibt ab; ein negativer Betrag nimmt zurück: „0670 an 6260“ – der Satz trägt den Betrag immer positiv
                coa_id, counter_id = (found.expense_id, found.gwg_id) if target > 0 else (found.gwg_id, found.expense_id)
                if action == 'unlink':                          # eine Zeile ohne Satz
                    write(_UNLINK, (booking_id, KIND_GWG), 'GWG year end: drop a row without booking')
                elif action == 'delete':
                    write(_UNLINK, (booking_id, KIND_GWG), 'GWG year end: unlink')
                    self._delete_booking_rows(conn, [booking_id])
                    tx.log.append(('DELETE FROM Bookings WHERE ID = ?', (booking_id,), 'GWG year end: delete booking'))
                    removed += 1
                elif action == 'update':
                    write(_UPDATE, (day, coa_id, counter_id, abs(target), FORM_TRANSFER, booking_id), 'GWG year end: update booking')
                    if found.stored[year].exported:             # der Stapel führt einen anderen Stand
                        write(_FLAG_CHANGED, (booking_id, KIND_GWG), 'GWG year end: changed since export')
                    written += 1
                else:                                           # 'insert'
                    cursor = write(_INSERT, (day, day, coa_id, counter_id, abs(target), gwg_entry_text(year), FORM_TRANSFER),
                                   'GWG year end: insert booking')
                    write(_LINK, (cursor.lastrowid, KIND_GWG, year), 'GWG year end: link')
                    if conn.execute(_YEAR_EXPORTED, (f'{year:04d}-01-01', day)).fetchone()[0]:      # der Stapel des Jahres führt sie nicht
                        write(_FLAG_CHANGED, (cursor.lastrowid, KIND_GWG), 'GWG year end: added after export')
                    written += 1
            if found.gwg_id is not None and found.expense_id is not None:
                stored, _orphans, _unreadable = _read_stored(conn.cursor(), [found.gwg_id], [found.expense_id])
        return GwgYearEnd(found.state, written, removed, _entries(stored), _reexport(stored))

    @staticmethod
    def _gwg_changes(found: _Found, last_year: int) -> list:
        """Was zu schreiben ist, als ``(Aktion, Jahr, Booking_ID oder None, Betrag mit Vorzeichen)``: Zeilen ohne Satz lösen (``unlink``), dann je
        abgeschlossenem Jahr ``insert``, ``update`` oder ``delete``. Leer, wenn der Zustand nichts zu schreiben erlaubt oder alles stimmt. Eine
        Jahresbuchung eines Jahres nach ``last_year`` bleibt unberührt."""
        if found.state != GWG_OK or found.targets is None:
            return []
        changes = [('unlink', 0, booking_id, 0) for booking_id in found.orphans]
        for year in sorted(set(found.targets) | set(found.stored)):
            if year > last_year:
                continue
            target = found.targets.get(year, 0)
            entry = found.stored.get(year)
            if entry is None:
                changes.append(('insert', year, None, target))
            elif not target:
                changes.append(('delete', year, entry.booking_id, 0))
            elif entry.amount != target or not entry.fits:
                changes.append(('update', year, entry.booking_id, target))
        return changes

    def _gwg_read(self, cursor, waiting, last_year: int) -> _Found:
        """Den Stand lesen, über ``cursor`` (im Stand seiner Verbindung): die beiden Konten, die Jahresbuchungen des Bestands und je
        abgeschlossenem Jahr bis ``last_year`` der Betrag, den die übrigen Sätze auf 0670 stehen lassen. ``waiting`` sind die Nummern der
        Wartekonten (der Aufrufer liest sie vorher in einer eigenen Verbindung)."""
        context, _names, _accounts = self._susa_context(cursor, waiting)
        gwg_ids, expense_ids = _ids_of(context.coa_numbers, GWG_ACCOUNT), _ids_of(context.coa_numbers, GWG_EXPENSE_ACCOUNT)
        stored, orphans, unreadable = _read_stored(cursor, gwg_ids, expense_ids)

        def found(state, **more):
            return _Found(state, stored, orphans, **more)

        if not gwg_ids:
            return found(GWG_NO_ACCOUNT)
        tax_numbers = {number for by_rate in (context.tax_accounts or {}).values() for number in by_rate.values()}
        own = context.own_numbers | tax_numbers | {datev_keys.account_number(number) for number in waiting}
        if GWG_ACCOUNT in own or GWG_EXPENSE_ACCOUNT in own or any(coa_id in context.liquid_coa_ids for coa_id in gwg_ids + expense_ids):
            return found(GWG_OWN_ACCOUNT)
        if len(gwg_ids) > 1 or len(expense_ids) > 1:
            return found(GWG_AMBIGUOUS)
        if unreadable:
            return found(GWG_UNREADABLE)
        movements = self._yearly_movements(cursor, context, gwg_ids, GWG_ACCOUNT, f'{last_year:04d}-12-31',
                                           'AND e.ID NOT IN (SELECT Booking_ID FROM YearEndBookings WHERE Kind = ?)', (KIND_GWG,))
        if movements.unreadable:
            return found(GWG_UNREADABLE)
        if movements.tax_unclear:
            return found(GWG_TAX_UNCLEAR)
        if not expense_ids:
            # ohne Aufwandskonto lässt sich nichts buchen – gemeldet wird es, sobald es etwas zu buchen oder zu pflegen gibt
            return found(GWG_EXPENSE_MISSING if movements.by_year or stored else GWG_OK)
        return found(GWG_OK, gwg_id=gwg_ids[0], expense_id=expense_ids[0], targets=movements.by_year)
