# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
File upload handler for receipts and bank statements.

Liefert eine JSON-Antwort mit einer Import-Vorschau pro Beleg, damit die
Transaktionsseite den Import inline (ohne Seitenwechsel) anzeigen kann
(``handle_file_upload``, ``POST /upload_receipts``).

Die Belege-Seite hat ihren eigenen Weg (``handle_receipt_upload``, ``POST /receipts/upload``): Jede Datei wird ein Beleg –
auch ein Kontoauszug –, ohne Import-Vorschau.

Eine hochgeladene Datei landet nie direkt am Ziel: Sie liegt zuerst allein in einem neuen Zwischenordner
(``upload_tmp/statements/<32 Hex-Zeichen>/``), von dort liest sie der Parser, und von dort zieht sie an ihren Platz – ein Kontoauszug mit Datum
nach ``Belege/<Jahr>/Konten/<Bank>/`` (``DocumentParser.organize_file``), alles andere nach ``Documents/`` (``_to_documents``). Nie wird eine
vorhandene Datei überschrieben, nie folgt die Ablage einem Link. Der Zwischenordner entfällt nach jeder Datei (``finally``); Reste nach einem
Prozessende räumt ``receipt_files.sweep_staging`` auf.

Gelesen wird eine PDF nie im Serverprozess, sondern in einem Kindprozess (``DocumentParser.process_and_organize`` → ``document_parser.parse_document_isolated``):
Scheitert das Lesen (Zeitlimit, besetzt, Speicher, Absturz), ist das ein Fehler dieser Datei mit festem Satz (``STATEMENT_TIMEOUT``, ``STATEMENT_BUSY``,
``STATEMENT_UNREADABLE``) – nichts wird abgelegt, nichts kommt in die Vorschau. Das Ablegen, die Vorschau und alles Schreiben bleiben im Serverprozess.
"""
import errno
import os
import json
import secrets
import shutil
import sys
import traceback

import userctx

from . import receipt_files
from .import_preview import build_import_preview
from .multipart import parse_multipart

try:
    from importers.document_parser import DocumentExists, DocumentParser, StatementReadError
    PARSER_AVAILABLE = True
except ImportError:
    PARSER_AVAILABLE = False

# Was die Antwort je Datei sagt, wenn das Ablegen scheitert: ein fester Satz. Der Text einer Systemausnahme nennt Serverpfade –
# er steht nur im Server-Log. Klartext tragen allein eigene Klassen (``CamtError``, ``DkbCsvError``, ``DocumentExists``).
UPLOAD_FAILED = 'Die Datei konnte nicht verarbeitet werden – Einzelheiten stehen im Server-Log.'
# Das Lesen einer PDF im Kindprozess ist gescheitert (``StatementReadError``): die Antwort nennt nur diese Sätze, nie den Grund des Kindes.
STATEMENT_TIMEOUT = 'Die Datei ließ sich nicht in der vorgesehenen Zeit lesen und wurde nicht importiert.'
STATEMENT_BUSY = 'Gerade wird eine andere Datei gelesen – bitte die Datei gleich noch einmal hochladen. Es wurde nichts importiert.'
STATEMENT_UNREADABLE = 'Die Datei ließ sich nicht lesen und wurde nicht importiert.'
STATEMENT_SENTENCES = {'time': STATEMENT_TIMEOUT, 'busy': STATEMENT_BUSY}       # jede andere Kennung: ``STATEMENT_UNREADABLE``
STATEMENT_EMPTY = 'Kontoauszug erkannt, aber keine Umsätze gelesen.'
# Eine PDF, die keinen Text hergab (``problem`` des Lesers, ``pdftext.extract_text``): abgelegt wie jede andere, aber nie als Erfolg gemeldet
PDF_SENTENCES = {
    'encrypted': 'Die PDF ist mit einem Kennwort geschützt – keine Umsätze importiert. Bitte ohne Kennwort speichern und noch einmal hochladen.',
    'unreadable': 'Die PDF ließ sich nicht lesen (beschädigt oder leer) – keine Umsätze importiert.',
    'no_text': 'Die PDF enthält keinen Text (vermutlich ein Scan) – keine Umsätze importiert.',
}
CAMT_UNREADABLE = 'Die Datei ließ sich nicht als CAMT-Auszug lesen – keine Umsätze importiert.'

# Kontoauszug-Upload der Buchungen-Seite (``POST /upload_receipts``) und Bestätigung des Imports (``POST /confirm_transactions``):
# im Demo-Modus abgeschaltet – die Besucher teilen ein Verzeichnis, keine Datei eines Besuchers kommt auf den Server
STATEMENTS_DEMO_REFUSED = 'Im Demo-Modus ist das Hochladen von Kontoauszügen abgeschaltet.'

# Beleg-Upload der Belege-Seite: Die Antwort nennt je Datei nur diese festen Sätze (nie den Text einer Ausnahme, nie einen Pfad)
RECEIPTS_DEMO_REFUSED = 'Im Demo-Modus ist das Hochladen von Belegen abgeschaltet.'
RECEIPT_UPLOAD_FAILED = 'Die Datei konnte nicht als Beleg gespeichert werden – Einzelheiten stehen im Server-Log.'
RECEIPT_EMPTY_FILE = 'Die Datei ist leer.'
RECEIPT_INVALID_REQUEST = 'Ungültige Anfrage.'
RECEIPT_TOO_MANY_FILES = 'Höchstens 100 Dateien je Upload.'
RECEIPT_STATEMENT_HINT = ('Kontoauszug erkannt und als Beleg abgelegt – '
                          'Umsätze werden auf der Seite „Buchungen“ importiert.')
RECEIPT_NO_NUMBER_HINT = 'Kein brauchbarer Nummernkreis „Belegnummern Firma“ – der Beleg hat keine Nummer.'
MAX_RECEIPT_FILES = 100             # so viele Dateien nimmt EIN Upload der Belege-Seite höchstens an


def _collect_camt(name, content, statement_files, other_files):
    """CAMT-Upload (camt.053, camt.052) auswerten und wie einen PDF-Kontoauszug einreihen."""
    from importers import check_statement
    from importers.camt import CamtError, parse_upload
    try:
        parsed = parse_upload(name, content)
    except CamtError as e:
        other_files.append({'filename': name, 'status': 'error', 'error': str(e)})
        return
    except Exception:
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort; die übrigen Dateien laufen weiter
        other_files.append({'filename': name, 'status': 'error', 'error': CAMT_UNREADABLE})
        return
    for label, statement in parsed:
        data = check_statement(statement).as_dict()
        data['filename'] = label
        statement_files.append(data)


def _collect_csv(name, content, statement_files, other_files):
    """DKB-Umsatzliste (CSV) auswerten und wie einen PDF-Kontoauszug einreihen – nur im Speicher, nie auf der Platte.

    Was keine DKB-Umsatzliste ist oder sich nicht lesen lässt, wird nicht als Beleg abgelegt, sondern als Warnung gemeldet:
    mit dem festen Satz der Importschicht (``DkbCsvError``), nie mit dem Text einer anderen Ausnahme (der steht im Log)."""
    from importers import check_statement
    from importers.dkb_csv import UNREADABLE, DkbCsvError, parse_csv
    try:
        statement = parse_csv(content)
    except DkbCsvError as e:
        other_files.append({'filename': name, 'status': 'warning', 'error': str(e)})
        return
    except Exception:
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        other_files.append({'filename': name, 'status': 'warning', 'error': UNREADABLE})
        return
    data = check_statement(statement).as_dict()
    data['filename'] = name
    statement_files.append(data)


def _collect_pdf(filename, parsed, reported, statement_files, other_files):
    """Das Gelesene einer PDF einreihen: ``parsed`` das Ergebnis des Lesers, ``reported`` der gemeldete Pfad der abgelegten Datei.

    Enthält die Datei mehrere Auszüge, bekommt jeder seine eigene Karte (wie bei CAMT: „Name (Auszug 2)“). Ein Auszug ohne Umsätze und eine
    PDF, die sich nicht lesen ließ, sind eine Warnung – nie eine Datei, die wie erledigt aussieht."""
    if 'transactions' not in parsed:
        problem = PDF_SENTENCES.get(parsed.get('problem'))
        other_files.append({'filename': filename, 'status': 'warning', 'error': problem, 'path': reported} if problem
                           else {'filename': filename, 'status': 'organized', 'path': reported})
        return
    statements = [parsed, *(parsed.get('following') or [])]
    for number, statement in enumerate(statements, 1):
        label = filename if len(statements) == 1 else f'{filename} (Auszug {number})'
        if statement['transactions']:
            statement_files.append({
                'filename': label,
                'bank_code': statement.get('bank_code'),
                'iban': statement.get('iban'),
                'document_date': statement.get('document_date'),
                'currency': statement.get('currency'),
                # Befunde zum ganzen Beleg (Saldo, nicht lesbare Zeile …): die Vorschau zeigt sie
                'warnings': list(statement.get('warnings') or []),
                'transactions': statement['transactions'],
            })
        else:
            other_files.append({'filename': label, 'status': 'warning', 'error': STATEMENT_EMPTY, 'path': reported})


def _stage(name, content):
    """Die hochgeladene Datei allein in einen neuen Zwischenordner legen (``upload_tmp/statements/<32 Hex-Zeichen>/``, nur für den Eigentümer
    zugänglich), unter ihrem bereinigten Namen und mit ``O_CREAT|O_EXCL|O_NOFOLLOW``. Returns ``(Ordner, Pfad der Datei)``; scheitert das
    Schreiben, ist der Ordner wieder weg."""
    root = os.path.join(userctx.user_data_dir(), *receipt_files.STATEMENT_STAGING_DIR)
    os.makedirs(root, exist_ok=True)
    folder = os.path.join(root, secrets.token_hex(16))
    os.mkdir(folder, 0o700)
    path = os.path.join(folder, name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    try:
        with os.fdopen(os.open(path, flags, 0o666), 'wb') as handle:
            handle.write(content)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return folder, path


def _to_documents(staged, name, content):
    """Eine Datei, die nicht ins Belegarchiv gehört (kein Kontoauszug mit Datum, kein PDF), aus dem Zwischenordner nach ``Documents/`` legen und den
    Namen liefern, unter dem sie dort liegt. ``Documents/`` selbst darf kein Link sein (``receipt_files.safe_subfolder``). Gibt es den Namen schon mit
    demselben Inhalt, wird nichts geschrieben; mit anderem Inhalt (oder als Link, Ordner) bekommt die Datei einen neuen Namen – ``_2``, ``_3`` … vor der
    Endung (``receipt_files.reserve_name``). Nie wird eine vorhandene Datei überschrieben. Liegt der Zwischenordner auf einem anderen Dateisystem
    (``EXDEV``), schreibt ``receipt_files.place_new`` den Inhalt unter dem reservierten Namen, und die Quelle entfällt – wie in
    ``DocumentParser.organize_file``."""
    folder = receipt_files.safe_subfolder(os.path.realpath(userctx.user_data_dir()), 'Documents')
    target = os.path.join(folder, name)
    if receipt_files.same_content(target, content) is True:
        return name
    path, file_name = receipt_files.reserve_name(folder, name)
    try:
        os.replace(staged, path)                 # ersetzt nur den leeren Platz, den ``reserve_name`` eben selbst angelegt hat
    except OSError as exc:
        receipt_files.remove_quietly(path)
        if exc.errno != errno.EXDEV:
            raise
        receipt_files.place_new(folder, file_name, content)
        receipt_files.remove_quietly(staged)
    except BaseException:
        receipt_files.remove_quietly(path)
        raise
    return file_name


def handle_file_upload(request_handler, db):
    """Multipart-Upload von Belegen / Kontoauszügen verarbeiten.

    Returns (status_code, json_string):
        { "import_id": str|None,
          "files": [ <Beleg-Vorschau>, ... ],
          "other_files": [ {filename, status, ...}, ... ] }
    """
    # Die gemeldeten Pfade der abgelegten Dateien stehen relativ zu ``Documents/`` und bestehen nur aus Teilen, die die Ablage selbst bildet – nie aus
    # aufgelösten Pfaden: Ist ``Belege/`` ein Link, verriete ein aufgelöster Pfad die Lage seines Ziels auf dem Server. Der Ordner entsteht bei jedem
    # Upload, auch bei einem, der nichts dorthin legt (CAMT, CSV); geschrieben wird dort nur über ``_to_documents``.
    documents = os.path.join(userctx.user_data_dir(), 'Documents')
    os.makedirs(documents, exist_ok=True)

    content_type = request_handler.headers.get('Content-Type') or ''
    if 'multipart/form-data' not in content_type:
        return 400, json.dumps({'error': 'Ungültiger Content-Type'})

    receipt_files.sweep_staging()

    content_length = int(request_handler.headers['Content-Length'])
    post_data = request_handler.rfile.read(content_length)

    statement_files = []   # als Kontoauszug erkannt (mit Transaktionen)
    other_files = []       # alles andere (abgelegte Belege, Fehler, ...)

    for part in parse_multipart(content_type, post_data):
        filename = part.filename
        if not filename:
            continue
        content = part.content

        # Schutz gegen Path-Traversal: nur den reinen Dateinamen verwenden,
        # nie vom Client gelieferte Verzeichnisanteile (.., absolute oder
        # Windows-Backslash-Pfade). basename nach Normalisierung der Trenner.
        safe_name = os.path.basename(filename.replace('\\', '/'))
        if not safe_name or safe_name in ('.', '..'):
            continue
        lower_name = safe_name.lower()

        # CAMT (camt.053, camt.052; XML / ZIP): nur im Speicher lesen, nie auf Platte ablegen
        if lower_name.endswith(('.xml', '.zip')):
            _collect_camt(safe_name, content, statement_files, other_files)
            continue

        # DKB-Umsatzliste (CSV): ebenfalls nur im Speicher lesen, nie auf Platte ablegen
        if lower_name.endswith('.csv'):
            _collect_csv(safe_name, content, statement_files, other_files)
            continue

        stage_dir = None
        try:
            stage_dir, staged = _stage(safe_name, content)
            if PARSER_AVAILABLE and filename.lower().endswith('.pdf'):
                parser = DocumentParser()
                new_path, parsed_data = parser.process_and_organize(staged)
                if os.path.abspath(new_path) == os.path.abspath(staged):
                    reported = _to_documents(staged, safe_name, content)       # ohne Datum bleibt die Datei im Zwischenordner
                else:
                    reported = os.path.relpath(new_path, documents)
                _collect_pdf(filename, parsed_data, reported, statement_files, other_files)
            else:
                _to_documents(staged, safe_name, content)
                other_files.append({'filename': filename, 'status': 'uploaded'})
        except DocumentExists as e:
            other_files.append({
                'filename': filename, 'status': 'warning', 'error': str(e)
            })
        except StatementReadError as e:
            print(f'Kontoauszug-Import: PDF nicht gelesen ({e.reason})', file=sys.stderr)       # nur die Kennung, nie der Text des Kindes
            other_files.append({
                'filename': filename, 'status': 'error',
                'error': STATEMENT_SENTENCES.get(e.reason, STATEMENT_UNREADABLE)
            })
        except Exception:
            traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
            other_files.append({
                'filename': filename, 'status': 'error', 'error': UPLOAD_FAILED
            })
        finally:
            if stage_dir is not None:
                shutil.rmtree(stage_dir, ignore_errors=True)

    # Kontoauszüge: pending-import speichern + Vorschau berechnen
    import_id = None
    preview_files = []
    if statement_files:
        parser = DocumentParser()
        combined = {'files': statement_files}
        combined_name = f"combined_{len(statement_files)}_files"
        import_id = parser.save_parsed_data(combined_name, combined)
        preview_files = build_import_preview(db, combined)['files']

    return 200, json.dumps({
        'import_id': import_id,
        'files': preview_files,
        'other_files': other_files,
    }, default=str)


def _store_receipt(db, filename, content):
    """Eine hochgeladene Datei als Beleg ablegen; liefert den Eintrag der Antwort (``status`` ``created`` oder ``error``).
    Jede unerwartete Ausnahme steht nur im Server-Log, die Antwort nennt den festen Satz ``RECEIPT_UPLOAD_FAILED``. Ein angelegter Beleg
    trägt ``dateRead``: ob das Datum aus der Datei stammt (``receipt_files.receipt_date``) oder der Tag des Uploads eingesetzt ist."""
    shown = receipt_files.display_name(filename)
    if not content:
        return {'filename': shown, 'status': 'error', 'error': RECEIPT_EMPTY_FILE}
    try:
        day, statement, date_read = receipt_files.receipt_date(shown, content)
        receipt_id, number, _path = db.insert_receipt_with_file(day, filename, '', content)
    except Exception:
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log, nie in die Antwort
        return {'filename': shown, 'status': 'error', 'error': RECEIPT_UPLOAD_FAILED}
    entry = {'filename': shown, 'status': 'created', 'id': receipt_id, 'number': number, 'date': day, 'dateRead': date_read}
    hints = [hint for hint, applies in ((RECEIPT_STATEMENT_HINT, statement), (RECEIPT_NO_NUMBER_HINT, not number)) if applies]
    if hints:
        entry['hint'] = ' '.join(hints)
    return entry


def handle_receipt_upload(db, content_type, body):
    """Dateien der Belege-Seite (``POST /receipts/upload``, Multipart) als Belege ablegen: je Datei ein Eintrag mit Nummer aus
    dem Kreis „Belegnummern Firma“, Datum und Dateiname, die Datei unter ``Belege/<Jahr>/`` (``Database.insert_receipt_with_file``).
    Ein Kontoauszug ist dabei ein Beleg wie jede andere Datei (``receipt_files.receipt_date`` liest ihn nur für das Datum und den
    Hinweis): kein Import, nichts in ``pending_imports/``.

    ``body`` ist der schon gelesene Body (der Server prüft Token, Demo-Modus und Größe, bevor er liest). Returns
    ``(Status, Antwort als dict)``: ``{"success": true, "files": [{"filename", "status": "created"|"error", "id", "number", "date",
    "dateRead", "hint", "error"}, …]}`` (je Datei nur die zutreffenden Schlüssel; ``dateRead`` ist wahr, wenn ``date`` aus der Datei
    gelesen ist, falsch, wenn der Tag des Uploads eingesetzt ist). Kein Multipart und keine Datei: 400; mehr als
    ``MAX_RECEIPT_FILES`` Dateien: 400, nichts angelegt. Eine Datei, die sich nicht ablegen lässt, ist ein Fehler ihrer Zeile –
    die übrigen werden trotzdem angelegt."""
    parts = [part for part in parse_multipart(content_type, body) if part.filename]
    if not parts:
        return 400, {'success': False, 'error': RECEIPT_INVALID_REQUEST}
    if len(parts) > MAX_RECEIPT_FILES:
        return 400, {'success': False, 'error': RECEIPT_TOO_MANY_FILES}
    return 200, {'success': True, 'files': [_store_receipt(db, part.filename, part.content) for part in parts]}
