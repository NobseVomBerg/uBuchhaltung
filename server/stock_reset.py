# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Bestand leeren (``POST /data/reset``): Sperre, Sicherung, Datenbank, Dateien – ohne HTTP.

Ablauf, in dieser Reihenfolge und nur für das Datenverzeichnis des angemeldeten Benutzers:

1. ``dirlock.exclusive`` wie beim Wiederherstellen: Es beginnt erst, wenn keine andere Anfrage dieses Benutzers mehr läuft (sonst
   Ablehnung, nichts geändert); solange es läuft, bekommen neue Anfragen 503.
2. darin **nacheinander** (``backup._exclusive`` ist nicht wiedereintrittsfähig, ``create_backup`` nimmt es selbst): eine
   Vollsicherung (``backup.create_backup(…, 'all', intact=True)``). Scheitert sie, ließe sie sich nicht zurückspielen (beschädigte Datenbank,
   zu viele Dateien), lässt sich das Archiv nicht lesen oder fehlt darin die Datenbank, wird nichts gelöscht (``ResetRefused``). Eine Datei wird später nur gelöscht, wenn sie im
   Archiv steht (``Created.members``) – eine, die sich nicht lesen ließ, fehlt dort.
3. ``Database.reset_stock`` in EINER Transaktion (``db/reset.py``).
4. erst nach dem Commit die Dateien: Dokumente der gelöschten Rechnungen und Angebote nur über ``stored_invoice_path`` und
   ``remove_document_file`` (Dokumentordner, nie „Fassungen“, nicht, wenn ein anderer Beleg sie führt), Belegdateien nur über
   ``receipt_files.remove_receipt_file`` (die Form des Uploads ``Belege/<Jahr>/<Name>``). Scheitert eine Datei, bleibt sie liegen
   (Server-Log) – nie bleibt eine Zeile ohne ihre Datei zurück. Dann die Ergebnisdateien der WISO-Importe und die Protokolle
   (:data:`LOG_FILES`: SQL-Protokoll samt rotierten Vorgängern) – sie beschrieben den alten Bestand; die Sicherung davor enthält sie.
5. zuletzt (seit 2.11.4) **alles Übrige** im Datenordner (:func:`_sweep`): Kontoauszüge unter ``Belege/<Jahr>/Konten``, Fassungen,
   der Altbestand ``Documents/``, ``pending_imports/``, ``db-export.sql`` und jede andere Datei – auch hier nur, was im Archiv steht.

Es bleiben allein die Datenbank samt Begleitdateien, ``logos/`` und was die Sicherung nie anfasst (``backup/`` mit den Sicherungen,
``users/``, ``tests/``, ``upload_tmp/``): Entscheidung des Owners, der Neuaufbau soll keine Reste im Dateisystem vorfinden. Grenze wie
bei ``dirlock``: Ein zweiter Serverprozess oder Zugriffe von Hand auf denselben Datenordner sind nicht gesperrt.
"""
import collections
import os
import re
import traceback

import userctx
from db.reset import ResetRefused
from export.invoice_files import remove_document_file, stored_invoice_path

from . import backup as backup_mod
from . import dirlock
from . import receipt_files

#: Das Wort, das der Nutzer zur Bestätigung eintippt (genau so, Groß-/Kleinschreibung zählt)
CONFIRM_WORD = 'LEEREN'

#: Ergebnisdateien der WISO-Importe im Datenordner: Sie nennen Zeilen des alten Bestands (verwaiste Sätze, Duplikate …)
RESULT_FILES = ('wiso_fdb_result.json', 'wiso_import_result.json')

#: Was im Datenordner nach dem Leeren bleibt (seit 2.11.4, Entscheidung des Owners: „keinerlei Reste im Dateisystem“): die Datenbank
#: samt Begleitdateien (Name aus ``db.db_name``), die Logos der eigenen Firma – und was die Datensicherung nie anfasst
#: (``backup._EXCLUDED_DIRS``: ``backup/`` mit den Sicherungen, ``users/``, ``tests/``, ``upload_tmp/``). Alles andere geht, wenn es im
#: Archiv der Sicherung davor steht: Belege samt Kontoauszügen (``Belege/<Jahr>/Konten``, ``…/general``), der Altbestand
#: ``Documents/``, Rechnungs- und Angebotsdokumente samt Fassungen, die Zwischenablage der Importe (``pending_imports/``),
#: ``db-export.sql``, Protokolle, Importergebnisse, Kopien der Datenbank.
KEEP_DIRS = ('logos',)
DB_COMPANIONS = ('', '-wal', '-shm', '-journal')

#: Die Protokolle im Datenordner (``document_parser``): das SQL-Protokoll ``sql_operations.log``/``.sql`` und seine rotierten, oft
#: gepackten Vorgänger (``<JJJJMMTT-hhmmss>[-n]_sql_operations.log[.7z|.gz]``). Sie beschreiben den alten Bestand und gehen mit
#: (Entscheidung des Owners; sonst werden rotierte Protokolle nie gelöscht) – die Sicherung davor enthält sie, das Zurückspielen bringt
#: sie wieder.
LOG_FILES = re.compile(r'(\d{8}-\d{6}(-\d+)?_)?sql_operations\.(log|sql)(\.7z|\.gz)?')

BACKUP_FAILED = ('Die Sicherung vor dem Leeren ist fehlgeschlagen – es wurde nichts gelöscht. '
                 'Einzelheiten stehen im Server-Log.')
BACKUP_REFUSED = 'Die Sicherung vor dem Leeren wurde nicht angelegt – es wurde nichts gelöscht. {reason}'

#: Die Sätze der Sperre (``dirlock``) sprechen vom Wiederherstellen: Hier gelten eigene
LOCK_TEXTS = {
    dirlock.WAIT_REFUSED: ('Das Leeren wurde nicht begonnen: Es laufen noch andere Anfragen für dieses Datenverzeichnis '
                           '(zum Beispiel ein Import, ein Upload oder eine Sicherung). Bitte deren Ende abwarten und erneut '
                           'versuchen. Es wurde nichts geändert.'),
    dirlock.ALREADY_RESTORING: ('Für dieses Datenverzeichnis läuft gerade eine Wiederherstellung oder ein Leeren – bitte deren '
                                'Ergebnis abwarten. Es wurde nichts geändert.'),
    dirlock.COOLING_DOWN: ('Ein Versuch wurde gerade abgelehnt, weil andere Anfragen für dieses Datenverzeichnis liefen – bitte '
                           'in einer Minute erneut versuchen. Es wurde nichts geändert.'),
}

Outcome = collections.namedtuple('Outcome', 'counts archive files_removed files_kept documents_kept')
Outcome.__doc__ = """``counts``: die Zähler aus ``ResetResult``; ``archive``: Dateiname der Sicherung davor; ``files_removed``: entfernte
Dateien; ``files_kept``: Dateien, die noch liegen (nicht in der Sicherung, außerhalb der Ablage, nicht löschbar – Einzelheiten im
Server-Log); ``documents_kept``: davon Rechnungs- und Angebotsdateien – sie könnte eine importierte
Rechnung mit derselben Nummer über das Namensschema finden, die Meldung sagt es deshalb eigens."""


def lock_text(busy):
    """Der Klartext zu einer Ablehnung der Sperre (``dirlock.DirBusy``) – für das Leeren statt des Satzes zum Wiederherstellen."""
    return LOCK_TEXTS.get(str(busy), str(busy))


def reset(db, timeout=None, cooldown=0):
    """Den Bestand des angemeldeten Benutzers leeren – Ablauf im Modul-Docstring, was geht und was bleibt in ``db/reset.py``.
    ``timeout``/``cooldown`` wie ``dirlock.exclusive`` (Demo-Modus kommt hier nie an).

    Raises ``dirlock.DirBusy`` (Sperre belegt, nichts geändert; Klartext über :func:`lock_text`), ``ResetRefused`` (Sicherung
    gescheitert oder Fremdschlüssel verletzt, nichts gelöscht) und jede andere Ausnahme der Datenbank (Rollback, nichts gelöscht;
    die Sicherung liegt dann trotzdem in ``backup/``)."""
    user_dir = userctx.user_data_dir()
    with dirlock.exclusive(user_dir, timeout=timeout, cooldown=cooldown):
        try:
            # Ließe sich die Sicherung nicht zurückspielen, wird nichts gelöscht (``intact``)
            made = backup_mod.create_backup(user_dir, db.db_name, 'all', intact=True)
            # Was gelöscht wird, muss im Archiv stehen: die Datenbank (das prüft ``create_backup``) und jede Datei vor ihrem Löschen (``_remove_files``)
            members = {_key(name) for name in made.members}
        except backup_mod.BackupRefused as refused:
            raise ResetRefused(BACKUP_REFUSED.format(reason=refused)) from refused
        except Exception as failure:
            raise ResetRefused(BACKUP_FAILED) from failure
        result = db.reset_stock()
        # Ab hier ist die Datenbank geleert und festgeschrieben: Ein Fehler beim Aufräumen der Dateien macht daraus kein
        # „fehlgeschlagen“ – die Dateien bleiben liegen, der volle Fehler steht im Server-Log
        removed = 0
        remaining, documents = set(), set()
        try:
            removed, remaining, documents = _remove_files(db, result, user_dir, members)
        except Exception:
            traceback.print_exc()
        try:
            _remove_result_files(user_dir, members)        # Protokolle zählen nicht als Dateien gelöschter Zeilen
        except Exception:
            traceback.print_exc()
        try:
            swept, left = _sweep(user_dir, members, db.db_name)
            removed += swept
            remaining |= left
        except Exception:
            traceback.print_exc()
        # Gezählt wird, was danach wirklich noch liegt: Eine Datei, die der erste Durchgang liegen ließ (ein Kontoauszug, eine Fassung),
        # entfernt das Aufräumen meist doch
        remaining = {path for path in remaining if os.path.lexists(path)}
        documents = {path for path in documents if os.path.lexists(path)}
    return Outcome(result.counts, os.path.basename(made.path), removed, len(remaining), len(documents))


def _key(relative):
    """Vergleichsform eines Pfads relativ zum Datenordner (Archiveintrag oder Datei): ``/`` als Trenner, Schreibweise wie das System
    sie vergleicht (``normcase``)."""
    return os.path.normcase(os.path.normpath(relative)).replace(os.sep, '/')


def _archived(path, user_dir, members):
    """Steht die Datei ``path`` (absolut, ungelöst – ein Link bleibt ein Link) in der Sicherung? Außerhalb des Datenordners nie, und
    nie ein Pfad mit „..“: ``abspath`` kürzt ihn rein textlich, das Löschen löst erst Links und dann „..“ auf – geprüft würde eine
    andere Datei als die, die gelöscht wird."""
    if os.pardir in re.split(r'[\\/]', str(path)):
        return False
    try:
        relative = os.path.relpath(os.path.abspath(path), os.path.abspath(user_dir))
    except ValueError:                      # anderes Laufwerk unter Windows
        return False
    if relative == os.pardir or relative.startswith(os.pardir + os.sep) or os.path.isabs(relative):
        return False
    return _key(relative) in members


def _remove_files(db, result, user_dir, members):
    """Die Dateien der gelöschten Zeilen entfernen – nach dem Commit, nur über die Prüfstellen und nur, was die Sicherung davor
    enthält (``members``). Returns ``(entfernt, Pfade der liegengebliebenen Dateien, davon die der Rechnungen und Angebote)`` – die Pfade
    in Vergleichsform (:func:`_path_key`), gezählt wird erst nach dem Aufräumen."""
    removed = 0
    remaining, documents = set(), set()
    for row in result.documents:
        invoice_id = row[0]
        for kind in ('pdf', 'xml'):
            try:
                path = stored_invoice_path(db, invoice_id, kind, row)[0]
            except Exception:
                traceback.print_exc()
                continue
            if not path:
                continue
            if not _archived(path, user_dir, members):
                print(f'Bestand leeren: Datei steht nicht in der Sicherung, nicht entfernt: {path!r}')
            elif remove_document_file(path, db, invoice_id, row):
                removed += 1
                continue
            if os.path.lexists(path):
                remaining.add(_path_key(path))
                documents.add(_path_key(path))
    for path in result.receipt_paths:
        real = receipt_files.stored_receipt_path(path, log=False)
        if real is None:
            continue
        candidate = os.path.join(user_dir, *str(path).replace('\\', '/').split('/'))
        if not _archived(candidate, user_dir, members):
            print(f'Bestand leeren: Belegdatei steht nicht in der Sicherung, nicht entfernt: {path!r}')
        elif receipt_files.remove_receipt_file(db, path):
            removed += 1
            continue
        if os.path.lexists(candidate):
            remaining.add(_path_key(candidate))
    return removed, remaining, documents


def _remove_result_files(user_dir, members):
    """Die Ergebnisdateien der WISO-Importe und die Protokolle (:data:`LOG_FILES`) entfernen – nur direkt im Datenordner, nur
    reguläre Dateien oder Links (kein Ordner) und wie jede Datei nur, wenn sie in der Sicherung steht. Läuft als Letztes: Auch was das
    Leeren selbst gerade ins SQL-Protokoll schrieb, geht so mit, solange die Datei schon vorher bestand. Returns die Zahl der entfernten."""
    try:
        names = sorted(os.listdir(user_dir))
    except OSError:
        traceback.print_exc()
        return 0
    removed = 0
    for name in names:
        if name not in RESULT_FILES and not LOG_FILES.fullmatch(name):
            continue
        path = os.path.join(user_dir, name)
        try:
            if (os.path.islink(path) or os.path.isfile(path)) and _key(name) in members:
                os.remove(path)
                removed += 1
        except OSError:
            traceback.print_exc()
    return removed


def _sweep(user_dir, members, db_name):
    """Alles im Datenordner entfernen, was nach dem Leeren nicht bleibt (:data:`KEEP_DIRS`, die Datenbank samt :data:`DB_COMPANIONS`,
    ``backup._EXCLUDED_DIRS`` – ohne Rücksicht auf Groß-/Kleinschreibung, wo das System sie nicht unterscheidet). Läuft nach den Dateien der
    gelöschten Zeilen und den Protokollen und erfasst, was dort nicht gemeint war: Kontoauszüge unter ``Belege/<Jahr>/Konten``, Fassungen,
    den Altbestand, die Zwischenablage der Importe und alles Übrige.

    Wie jede Datei des Leerens nur, was in der Sicherung steht (``members``, :func:`_archived`), und nie über einen Link hinaus: Ein Ordner
    direkt im Datenordner, der ein Link ist, wird nur geleert, wenn er ``Belege/`` heißt (auf einem anderen Laufwerk, ``DEPLOYMENT.md``) –
    der Link selbst bleibt; jeder andere Link dort bleibt samt Ziel unangetastet. Ein Link weiter unten wird als Datei behandelt (nur er
    selbst wird entfernt, nie sein Ziel; eine Verzeichnisverbindung unter Windows betritt ``os.walk`` nicht, sie bleibt). Leer gewordene
    Ordner gehen mit. Scheitert etwas, bleibt es liegen (Server-Log). Returns ``(entfernte Dateien, Pfade der liegengebliebenen)``."""
    keep = {os.path.normcase(name) for name in (*KEEP_DIRS, *backup_mod._EXCLUDED_DIRS)}
    base = os.path.basename(db_name or 'buch.db')
    keep |= {os.path.normcase(base + suffix) for suffix in DB_COMPANIONS}
    removed, left = 0, set()
    for name in sorted(os.listdir(user_dir)):
        if os.path.normcase(name) in keep:
            continue
        path = os.path.join(user_dir, name)
        if _is_link(path) and os.path.normcase(name) != os.path.normcase(receipt_files.BELEGE_DIR):
            # Nur ``Belege/`` darf ein Link sein (DEPLOYMENT.md); jeder andere Link bleibt, und hinter ihm wird nichts gelöscht – er
            # könnte auf einen fremden Ordner zeigen, den die Sicherung mit aufgenommen hat
            print(f'Bestand leeren: Link im Datenordner, nicht angefasst: {path!r}')
            left.add(_path_key(path))
            continue
        if os.path.isdir(path):                         # auch ``Belege/`` als Link auf einen Ordner: nur sein Inhalt geht
            gone, stays = _sweep_tree(path, user_dir, members)
        else:
            gone, stays = _remove_one(path, user_dir, members)
        removed += gone
        left |= stays
    return removed, left


def _is_link(path):
    """Ein symbolischer Link oder – unter Windows – eine Verzeichnisverbindung (Junction)."""
    return os.path.islink(path) or os.path.isjunction(path)


def _path_key(path):
    """Vergleichsform eines Pfads auf der Platte (absolut, Schreibweise wie das System sie vergleicht) – um liegengebliebene Dateien aus beiden
    Durchgängen nur einmal zu zählen."""
    return os.path.normcase(os.path.abspath(path))


def _remove_one(path, user_dir, members):
    """Eine Datei oder einen Link entfernen, wenn sie in der Sicherung steht. Returns ``(1, leer)`` entfernt, ``(0, {Pfad})``
    liegengeblieben."""
    if not _archived(path, user_dir, members):
        print(f'Bestand leeren: Datei steht nicht in der Sicherung, nicht entfernt: {path!r}')
        return 0, {_path_key(path)}
    try:
        os.remove(path)
        return 1, set()
    except FileNotFoundError:
        return 0, set()
    except OSError:
        traceback.print_exc()
        return 0, {_path_key(path)}


def _sweep_tree(root, user_dir, members):
    """Den Ordner ``root`` (direkt im Datenordner, vielleicht ein Link) von unten nach oben leeren: Dateien und Links über
    :func:`_remove_one`, leer gewordene Ordner mit ``os.rmdir`` (nie ein voller); ``root`` selbst nur, wenn er kein Link ist."""
    removed, left = 0, set()
    for folder, dirs, files in os.walk(root, topdown=False, followlinks=False):
        for name in files + [entry for entry in dirs if os.path.islink(os.path.join(folder, entry))]:   # ein Link: nur er selbst
            gone, stays = _remove_one(os.path.join(folder, name), user_dir, members)
            removed += gone
            left |= stays
        if folder == root and _is_link(root):
            continue
        try:
            os.rmdir(folder)
        except OSError:
            pass                                        # nicht leer (etwas blieb liegen) oder schon weg
    return removed, left


def summary(outcome):
    """Die Erfolgsmeldung für die Seite *Daten* (nur Zahlen und der Name der Sicherung aus ``backup/``)."""
    counts = outcome.counts

    def amount(number, one, many):
        return f'{number} {one if number == 1 else many}'

    parts = [amount(counts['entries'], 'Buchungssatz', 'Buchungssätze'),
             amount(counts['bank'], 'Bank- oder Kassenbewegung', 'Bank- und Kassenbewegungen')]
    for key, one, many in (('assets', 'Anlage', 'Anlagen'), ('invoices', 'Rechnung', 'Rechnungen'),
                           ('quotes', 'Angebot', 'Angebote'), ('receipts', 'Beleg', 'Belege'), ('contacts', 'Kontakt', 'Kontakte'),
                           ('worktimes', 'Arbeitszeit', 'Arbeitszeiten'), ('trips', 'Fahrt', 'Fahrten')):
        if counts[key]:
            parts.append(amount(counts[key], one, many))
    text = ', '.join(parts) + ' gelöscht.'
    if counts['counters']:
        text += f' {amount(counts["counters"], "Nummernkreis", "Nummernkreise")} auf 0 gesetzt.'
    if outcome.files_removed:
        text += f' {amount(outcome.files_removed, "Datei", "Dateien")} entfernt.'
    if outcome.files_kept:
        text += (f' {amount(outcome.files_kept, "Datei bleibt", "Dateien bleiben")} liegen (nicht in der Sicherung oder gerade '
                 'geöffnet) – Einzelheiten im Server-Log.')
    if outcome.documents_kept:
        text += (f' Darunter {amount(outcome.documents_kept, "Rechnungs- oder Angebotsdatei", "Rechnungs- und Angebotsdateien")}: '
                 'bitte von Hand entfernen, sonst zeigt eine importierte Rechnung mit derselben Nummer das alte Dokument.')
    text += (f' Der Stand davor – samt SQL-Protokoll und Importergebnissen, die mit entfernt wurden – liegt in der Sicherung '
             f'{outcome.archive} (Wiederherstellung mit „vorher löschen“).')
    return text
