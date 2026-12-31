# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Ablage der Rechnungsdokumente (PDF + XRechnung-XML).

Eine Rechnung liegt im Datenbereich des Nutzers unter
``invoices/<Jahr>/<Rechnungs-Nr.> <Kundenname>.<Endung>`` – derselbe Name, unter
dem sie auch zum Download angeboten wird (todo #2). Dieses Modul bündelt

* die Namenskonvention (:func:`invoice_file_stem`, :func:`invoice_dir`),
* das Erzeugen beider Dokumente (:func:`generate_invoice_documents`),
* das Ablegen, bei dem nie eine halbe Datei an ihrem Platz steht (:func:`write_document`), und
* das Ausliefern der *gespeicherten* Dateien (:func:`stored_invoice_document`).

Heruntergeladen wird stets die abgelegte Datei, nie eine frisch erzeugte: ab
Status „versendet“ muss der Kunde exakt das Dokument bekommen, das im Haus liegt
(todo #3). Dasselbe gilt für Angebote (``quotes/<Jahr>/…``, geschrieben von
``export/pdf_quote.py``).

Geht eine versendete Rechnung zurück auf Entwurf oder wird sie berichtigt, wandern ihre Dokumente in
``invoices/<Jahr>/Fassungen/<ID>/`` (:func:`archive_sent_documents`): Der Kunde hat sie bekommen, sie
verschwinden nicht und werden nie überschrieben. Welche Fassung das war, hält ``InvoiceDocumentVersions``
fest (``db/invoice_versions.py``); heruntergeladen werden sie über :func:`version_file_path` (Name und Jahresordner:
dieselbe Datei kann in zwei Jahresordnern liegen). Ein Ordner mit einer Datei ist auch bei einem Bestand ohne
Protokoll das Merkmal „war schon versendet“ (:func:`was_sent_before`, ein Teil der Frage
``Database.was_sent_before``).

Ein in der Datenbank gespeicherter Dokumentpfad wird nur benutzt, wenn er im
Dokumentordner des Nutzers liegt (:func:`path_in_documents`): Die Datenbank lässt
sich per SQL-Konsole oder zurückgespielte Sicherung verändern, und sonst ließe sich
darüber jede lesbare Datei (``auth.db``, die Datenbank eines anderen Benutzers)
ausliefern oder löschen.
"""
import datetime
import functools
import itertools
import os
import re
import shutil
import threading
import uuid

from db.invoice_lock import FROZEN_STATUSES
from db.invoices import document_type
from .einvoice_model import SCOPE_EN16931, SCOPE_XRECHNUNG, build_einvoice, einvoice_gaps, gap_texts
from .pdf_core import cut_bytes, safe_filename_component

# Spaltenindizes der Invoices-Zeile (``SELECT *``), siehe db/schema.py
_IDX_NUMBER = 1
_IDX_DATE = 2
_IDX_BUYER_NAME = 14
_IDX_BUYER_COMPANY = 15
_IDX_BUYER_REFERENCE = 21
_IDX_ROUTE_ID = 22
_IDX_PDF_PATH = 41
_IDX_XML_PATH = 42
_IDX_SENT_AT = 53


# Erzeugen und Aufräumen laufen nacheinander: Eine Rechnung, die ein zweites Fenster gerade versendet, verliert so nie ihr neues Dokument, und das PDF eines Stands,
# den das Speichern eben überholt hat, bleibt nicht liegen
_DOCUMENTS_LOCK = threading.RLock()


def one_at_a_time(function):
    @functools.wraps(function)
    def turn(*args, **kwargs):
        with _DOCUMENTS_LOCK:
            return function(*args, **kwargs)
    return turn


MAX_MISSING_IN_TEXT = 10


def missing_text(missing):
    """Der Hinweis zu Zeichen, die das PDF nicht drucken kann – ``None``, wenn es keine gibt."""
    if not missing:
        return None
    shown = sorted(missing)
    return f"Diese Zeichen kann das PDF nicht drucken, dort steht „?“: {' '.join(shown[:MAX_MISSING_IN_TEXT])}{' …' if len(shown) > MAX_MISSING_IN_TEXT else ''}"


def write_document(path, content):
    """Ein Dokument ablegen, ein vorhandenes ersetzen: erst als Teildatei (``<32 Hex-Zeichen>.part``) daneben, dann an seinen Platz (``os.replace``). Scheitert das
    Schreiben (Platte voll), bleibt die bisherige Datei, wie sie war – eine halbe gälte sonst als Dokument der Rechnung und ginge an den Kunden. Die neue hat die Rechte
    der bisherigen."""
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    part = os.path.join(folder, f'{uuid.uuid4().hex}.part')
    try:
        with open(part, 'xb') as f:
            f.write(content)
        try:
            shutil.copymode(path, part)
        except OSError:                           # keine bisherige Datei (oder ein Dateisystem ohne Rechte)
            pass
        os.replace(part, path)
    except BaseException:
        try:
            os.remove(part)
        except OSError:
            pass
        raise


def _col(invoice, idx):
    return invoice[idx] if invoice and len(invoice) > idx else None


# Länge eines Dateinamens in Bytes (UTF-8): Ein Dateisystem nimmt meist 255, und unter Windows zählt der ganze Pfad (260). ``STEM_BYTES`` hat der Name höchstens – Nummer und
# Kunde, davon ``NUMBER_BYTES`` die Nummer –, dazu kommen die ID des Belegs und die Endung; in „Fassungen“ steht noch das Datum dahinter (``VERSION_STEM_BYTES``: Der Name
# davor behält dort Platz für die ID)
STEM_BYTES = 120
NUMBER_BYTES = 60
VERSION_STEM_BYTES = 150


def _name_parts(invoice):
    """Nummer und Kunde eines Belegs als Teile des Dateinamens, ungekürzt."""
    return (safe_filename_component(_col(invoice, _IDX_NUMBER) or 'DRAFT'),
            safe_filename_component(_col(invoice, _IDX_BUYER_COMPANY) or _col(invoice, _IDX_BUYER_NAME)))


def invoice_file_stem(invoice) -> str:
    """Dateiname ohne Endung: ``"<Rechnungs-Nr.> <Kundenname>"``, höchstens ``STEM_BYTES`` lang – ein sehr langer Kundenname wird gekürzt.

    Beispiel: ``R26003 Malermeister Pinsel``. Fehlt der Kunde, bleibt die
    Rechnungsnummer allein stehen.
    """
    number, customer = _name_parts(invoice)
    return cut_bytes(' '.join(p for p in (cut_bytes(number, NUMBER_BYTES), customer) if p), STEM_BYTES) or 'Rechnung'


def _whole_stem(invoice) -> str:
    """Derselbe Name ungekürzt: So heißen lange Dateien in einem Bestand."""
    return ' '.join(p for p in _name_parts(invoice) if p) or 'Rechnung'


def invoice_dir(invoice=None) -> str:
    """Ablageordner der Rechnungsdokumente (Jahr aus dem Rechnungsdatum)."""
    import datetime
    import userctx
    date = str(_col(invoice, _IDX_DATE) or '')
    year = date[:4] if len(date) >= 4 and date[:4].isdigit() else None
    if not year:
        year = str(datetime.datetime.now().year)
    return os.path.join(userctx.user_data_dir(), 'invoices', year)


def _file_names(invoice, extension, stem=None):
    """Die Dateinamen eines Belegs in der Reihenfolge, in der sie zählen, wenn der vorige schon einem anderen Beleg gehört: der einfache, der mit seiner ID, dann mit Zähler."""
    stem, own_id = stem or invoice_file_stem(invoice), _col(invoice, 0)
    yield f'{stem}.{extension}'
    yield f'{stem} (ID {own_id}).{extension}'
    for number in itertools.count(2):
        yield f'{stem} (ID {own_id}, {number}).{extension}'


def invoice_file_path(invoice, extension: str, db=None) -> str:
    """Vollständiger Ablagepfad für ``extension`` ("pdf" / "xml") – Rechnung: das Jahr des Rechnungsdatums, Angebot: das laufende.

    Mit ``db``: Gehört der Name schon zur abgelegten Datei eines ANDEREN Belegs (zwei Nummern, die
    zum selben Dateinamen werden, etwa durch ersetzte Sonderzeichen) oder zu einer Datei, die die Datenbank
    keinem Beleg zuordnet (:func:`_own_file`), bekommt der Dateiname die ID des Belegs als Zusatz – überschrieben
    wird nur die eigene."""
    folder = os.path.join(documents_root(invoice), str(datetime.date.today().year)) if is_quote(invoice) else invoice_dir(invoice)
    invoice_id = _col(invoice, 0)
    if db is None or invoice_id is None:
        return os.path.join(folder, next(_file_names(invoice, extension)))
    own = _changeable_file(db, invoice, extension)
    for name in _file_names(invoice, extension):
        path = os.path.join(folder, name)
        if not db.document_path_in_use(path, invoice_id) and (not os.path.lexists(path) or _same_file(path, own)):
            return path


def is_quote(invoice) -> bool:
    """True, wenn die Zeile ein Angebot ist (``DocumentType = 'quote'``)."""
    return document_type(invoice) == 'quote'


def documents_root(invoice=None) -> str:
    """Ordner, in dem die Dokumente des aktuellen Nutzers liegen dürfen: ``invoices``,
    bei einem Angebot ``quotes`` (dorthin schreibt ``generate_quote_pdf``)."""
    import userctx
    return os.path.join(userctx.user_data_dir(), 'quotes' if is_quote(invoice) else 'invoices')


def path_in_documents(path, invoice=None) -> bool:
    """Liegt ``path`` – nach Auflösen von Links und ``..`` – im Dokumentordner des Nutzers?

    Gilt für jeden gespeicherten Dokumentpfad, bevor die Datei gelesen oder gelöscht
    wird. ``invoice`` bestimmt den Ordner (Rechnung oder Angebot, siehe
    :func:`documents_root`). Alles, was kein Pfad ist (z. B. eine Zahl, die ``open`` als
    Dateinummer läse) oder sich nicht auflösen lässt, gilt als außerhalb.
    """
    if not isinstance(path, str) or not path:
        return False
    try:
        real = os.path.realpath(path)
        root = os.path.realpath(documents_root(invoice))
        return os.path.normcase(os.path.commonpath([real, root])) == os.path.normcase(root)
    except (OSError, ValueError):     # NUL im Pfad, anderes Laufwerk unter Windows …
        return False


def drop_stale_file(old_path, new_path, db=None, invoice_id=None, invoice=None):
    """Vorgänger-Datei löschen, wenn der Name sich geändert hat.

    Ändern sich Rechnungsnummer oder Kunde, würde die alte Datei sonst als
    Dublette liegen bleiben. Gelöscht wird nur im Dokumentordner des Nutzers (``invoice``: die Zeile, sie bestimmt ihn wie bei
    :func:`remove_document_file`): Der alte Pfad stammt aus der Datenbank (siehe :func:`path_in_documents`). Mit ``db``
    bleibt die Datei außerdem liegen, wenn ein anderer Beleg auf sie verweist – sonst
    ließe sich über einen umgebogenen Pfad die archivierte PDF einer fremden Rechnung löschen.
    """
    if not old_path or not new_path or _same_file(old_path, new_path):      # dieselbe Datei unter anderem Namen ist kein Vorgänger, sondern das eben geschriebene Dokument
        return
    try:
        # Ein Vorgänger ist eine Datei derselben Art: Ein gespeicherter Pfad, der per SQL auf die PDF (oder das XML) derselben
        # Rechnung zeigt, darf sie nicht das Leben kosten, wenn die andere Datei neu geschrieben wird
        if os.path.splitext(old_path)[1].lower() != os.path.splitext(new_path)[1].lower():
            return
    except (OSError, ValueError, TypeError):
        return
    remove_document_file(old_path, db, invoice_id, invoice)


def drop_former_files(db, invoice, kind, new_path):
    """Nach dem Schreiben eines Dokuments seinen Vorgänger entfernen (:func:`drop_stale_file`): die Datei am gespeicherten Pfad – Nummer oder Kunde haben sich geändert. Führt
    er nicht mehr zu ihr, weil der Datenordner umgezogen ist, ist es die im heutigen (:func:`_file_elsewhere`) oder die unter dem ungekürzten Namen, wie sie in einem Bestand
    heißt – außer sie könnte nach ihrem Namen auch die einer anderen Rechnung sein (:func:`_may_be_anothers`)."""
    index, extension, _label = _KINDS[kind]
    filed = _col(invoice, index)
    drop_stale_file(filed, new_path, db, _col(invoice, 0), invoice)
    if filed and not path_in_documents(filed, invoice):
        for former in (_file_elsewhere(db, invoice, filed, extension), _stored_under_whole_name(invoice, extension, db)):
            if former and not _may_be_anothers(db, invoice, former):
                drop_stale_file(former, new_path, db, _col(invoice, 0), invoice)


def remove_document_file(path, db=None, invoice_id=None, invoice=None):
    """Eine abgelegte Rechnungsdatei löschen – nur im Dokumentordner des Nutzers
    (:func:`path_in_documents`) und, mit ``db``, nur wenn kein anderer Beleg auf sie verweist.
    ``invoice`` (die Zeile, ``SELECT *``) bestimmt den Ordner wie bei :func:`path_in_documents`: Ohne
    Angabe gilt ``invoices``, bei einem Angebot ``quotes``. Nie in „Fassungen“.
    Returns ``True``, wenn die Datei gelöscht wurde."""
    try:
        if not (isinstance(path, str) and os.path.isfile(path)):
            return False
        if not path_in_documents(path, invoice):
            print(f"Rechnungsdatei liegt außerhalb des Dokumentordners, nicht entfernt: {path!r}")
            return False
        if _in_versions(path):
            print(f"Rechnungsdatei gehört zu einer versendeten Fassung, nicht entfernt: {path!r}")
            return False
        if db is not None and db.document_path_in_use(path, invoice_id):
            print(f"Rechnungsdatei gehört zu einem anderen Beleg, nicht entfernt: {path!r}")
            return False
        os.remove(path)
        return True
    except OSError as e:      # Nicht löschbar ist kein Grund, den Vorgang abzubrechen
        print(f"Rechnungsdatei nicht entfernt ({path}): {e}")
        return False


@one_at_a_time
def delete_document(db, document_id, doc_type, delete):
    """Einen Beleg löschen – ``delete(document_id)``; was es wirft, geht durch, und nichts ist weg – und danach seine abgelegten Dateien (:func:`stored_invoice_path`,
    :func:`remove_document_file`). Nicht neben dem Erzeugen: Das legte sonst eine Datei zu einem Beleg ab, den es nicht mehr gibt.
    Returns ``False``, wenn es den Beleg (``doc_type`` wie bei ``Database.get_document``) nicht gibt."""
    document = db.get_document(document_id, doc_type)
    if document is None:
        return False
    paths = [stored_invoice_path(db, document_id, kind, document)[0] for kind in _KINDS]
    delete(document_id)
    for path in filter(None, paths):
        remove_document_file(path, db, document_id, document)
    return True


# ── Fassungen: was versendet war, bleibt liegen ─────────────────────────────────
FASSUNGEN = 'Fassungen'


def versions_dir(invoice) -> str:
    """Ablageordner der versendeten Fassungen einer Rechnung: ``invoices/<Jahr>/Fassungen/<ID>``."""
    return os.path.join(invoice_dir(invoice), FASSUNGEN, str(_col(invoice, 0)))


def _in_versions(path) -> bool:
    """Liegt ``path`` in einem Ordner „Fassungen“ unter dem Dokumentordner? Dort wird nie gelöscht. Ohne Rücksicht auf die
    Schreibweise: Auf einem Dateisystem, das sie nicht unterscheidet (macOS, SMB), ist „fassungen“ derselbe Ordner, und
    ``realpath`` gleicht die Schreibweise dort nicht an."""
    try:
        relative = os.path.relpath(os.path.realpath(path), os.path.realpath(documents_root()))
    except (OSError, ValueError):
        return False
    return FASSUNGEN.casefold() in (part.casefold() for part in relative.split(os.sep)[:-1])


def _folder_id(invoice_id):
    """Der Ordnername ``<ID>`` unter ``Fassungen`` zu einer Rechnungs-ID: die ID als Ganzzahl, nie als der Text, den
    die Anfrage schrieb – die Datenbank findet die Rechnung 1 auch mit ``1.0`` oder ``'01'``, einen Ordner dieses Namens
    gibt es nicht. ``None``, wenn sich die ID nicht als Ganzzahl lesen lässt."""
    if isinstance(invoice_id, bool):
        return None
    try:
        return str(int(invoice_id))
    except (TypeError, ValueError, OverflowError):
        return None


def was_sent_before(invoice_id) -> bool:
    """Liegt zu dieser Rechnung eine versendete Fassung im Ordner ``Fassungen/<ID>``, in irgendeinem
    Jahresordner (das Rechnungsdatum kann sich im Entwurf ändern)? Das ist die Dateiprobe, mit der 2.1.2 den
    Entwurf einer zurückgeholten Rechnung erkannte; eine Rechnung ohne abgelegte Dokumente hinterlässt hier
    keine Spur. Die ganze Frage „war schon versendet“ stellt ``Database.was_sent_before``: Versandzeitpunkt,
    Protokoll und diese Probe. Eine ID, die keine Ganzzahl ist, hat keine Fassung."""
    import userctx
    folder_id = _folder_id(invoice_id)
    if folder_id is None:
        return False
    root = os.path.join(userctx.user_data_dir(), 'invoices')
    try:
        years = os.listdir(root)
    except OSError:
        return False
    for year in years:
        folder = os.path.join(root, year, FASSUNGEN, folder_id)
        try:
            if any(os.path.isfile(os.path.join(folder, name)) for name in os.listdir(folder)):
                return True
        except OSError:
            continue
    return False


def version_files(invoice_id):
    """Die abgelegten Dokumente (PDF, XML) einer Rechnung in ihren Ordnern ``invoices/<Jahr>/Fassungen/<ID>``,
    über alle Jahresordner: ``[(Dateiname, Pfad, Jahr)]``, nach Name sortiert (``Jahr`` ist der Name des
    Jahresordners). Nur gewöhnliche Dateien, die nach Auflösen von Links im Dokumentordner liegen
    (:func:`path_in_documents`). Eine ID, die keine Ganzzahl ist, hat keine."""
    import userctx
    found = []
    folder_id = _folder_id(invoice_id)
    if folder_id is None:
        return found
    root = os.path.join(userctx.user_data_dir(), 'invoices')
    try:
        years = sorted(os.listdir(root))
    except OSError:
        return found
    for year in years:
        folder = os.path.join(root, year, FASSUNGEN, folder_id)
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            path = os.path.join(folder, name)
            if (os.path.splitext(name)[1].lower() in ('.pdf', '.xml') and os.path.isfile(path)
                    and path_in_documents(path)):
                found.append((name, path, year))
    return sorted(found)


def version_file_path(invoice_id, filename, year=None):
    """Der Pfad einer abgelegten Fassung, um sie auszuliefern – ``None``, wenn es sie nicht gibt.

    ``filename`` kommt aus der Anfrage und ist ein reiner Dateiname: ohne Pfadtrenner, ohne ``..``, ohne
    Steuerzeichen. Gefunden wird er nur unter den Dokumenten dieser Rechnung (:func:`version_files`) –
    nie eine Datei außerhalb von ``Fassungen/<ID>`` oder zu einer anderen Rechnung.

    ``year`` – der Jahresordner, ebenfalls aus der Anfrage – trennt gleiche Namen in zwei Jahresordnern. Ist er
    angegeben, muss er ein reiner Ordnername aus (ASCII-)Ziffern sein und die Datei in genau diesem Ordner liegen;
    ohne ``year`` gilt der erste Treffer."""
    if (not isinstance(filename, str) or not filename or filename in ('.', '..')
            or any(c in filename for c in '/\\') or any(ord(c) < 32 for c in filename)):
        return None
    if year is not None and not (isinstance(year, str) and year.isascii() and year.isdigit()):
        return None
    for name, path, folder_year in version_files(invoice_id):
        if name == filename and (year is None or folder_year == year):
            return path
    return None


def _version_name(folder, stem, extension, day):
    """Ein Dateiname im Ordner der Fassungen, der noch nicht vergeben ist:
    ``<Name> – versendet bis <JJJJ-MM-TT>.<Endung>``, bei Kollision mit Zähler (``… (2)``). Der Name ist höchstens ``VERSION_STEM_BYTES`` lang:
    Ein Bestand hat auch längere."""
    stem = cut_bytes(stem, VERSION_STEM_BYTES)
    name = f"{stem} – versendet bis {day}{extension}"
    counter = 1
    while os.path.exists(os.path.join(folder, name)):
        counter += 1
        name = f"{stem} – versendet bis {day} ({counter}){extension}"
    return os.path.join(folder, name)


def archive_sent_documents(db, invoice_id: int, today=None):
    """PDF und XML der versendeten Rechnung nach ``Fassungen/<ID>/`` **verschieben** – beim
    Zurückholen auf Entwurf und beim Berichtigen. Was dort hinkommt, ist die Datei, die der Kunde bekommen hat: Sie wird
    nie überschrieben (ein vergebener Name bekommt einen Zähler) und nie gelöscht.

    Verschoben wird nur, was der Nutzer als Dokument der Rechnung sieht (``stored_invoice_path``) und kein anderer Beleg als
    seine Datei führt. Zeigt der gespeicherte Pfad auf die Datei eines anderen Belegs oder in einen Ordner „Fassungen“ (er lässt
    sich per SQL umbiegen), bleibt sie, wo sie ist, und die Datei am Namensschema zählt (:func:`_changeable_file`). Das Eintragen
    der geleerten Pfade ist Sache des Aufrufers.

    Scheitert ein Verschieben, geht das schon Verschobene zurück und es folgt ein ``OSError``.

    Returns: ``[(alter Pfad, neuer Pfad)]``."""
    invoice = db.get_document(invoice_id, 'invoice')
    if invoice is None:
        return []
    day = today or datetime.date.today().isoformat()
    folder = versions_dir(invoice)
    paths = [_changeable_file(db, invoice, kind) or _file_of_old_stock(db, invoice, kind) for kind in ('pdf', 'xml')]        # beide, bevor die erste umzieht
    moved = []
    try:
        for path in filter(None, paths):
            stem, extension = os.path.splitext(os.path.basename(path))
            os.makedirs(folder, exist_ok=True)
            target = _version_name(folder, stem, extension, day)
            shutil.move(path, target)
            moved.append((path, target))
    except OSError:
        restore_archived(moved)
        raise
    return moved


def restore_archived(moved):
    """Verschobene Dokumente zurücklegen (``[(alter Pfad, neuer Pfad)]`` aus
    :func:`archive_sent_documents`) und einen dabei leer gewordenen Ordner entfernen."""
    for old, new in reversed(moved):
        try:
            if os.path.isfile(new) and not os.path.exists(old):
                shutil.move(new, old)
        except OSError as e:
            print(f"Fassung konnte nicht zurückgelegt werden ({new} → {old}): {e}")
    for _old, new in moved:
        try:
            os.rmdir(os.path.dirname(new))
        except OSError:
            pass


def wants_xrechnung(invoice) -> bool:
    """True, wenn die Rechnung eine Leitweg-ID oder Käuferreferenz trägt (BT-10): Nur dann ist ein UBL gewollt. Eine
    Bestellnummer allein ergäbe ein UBL ohne Käuferreferenz (BR-DE-15), das das Portal des Empfängers abweist; sie steht
    in der CII im PDF (BT-13)."""
    return any(str(_col(invoice, idx) or '').strip() for idx in (_IDX_ROUTE_ID, _IDX_BUYER_REFERENCE))


# Ab diesen Stati (``db.invoice_lock.FROZEN_STATUSES``: versendet … bezahlt, storniert) ist die
# Rechnung eingefroren
_IDX_STATUS = 40


@one_at_a_time
def generate_invoice_documents(db, invoice_id: int, with_xml=None,
                               overwrite_sent=False) -> dict:
    """PDF (hybride ZUGFeRD-E-Rechnung) und ggf. UBL-XML erzeugen und ablegen.

    Das PDF ist PDF/A-3b mit eingebetteter ``factur-x.xml`` (Profil EN 16931).
    Eine bereits versendete Rechnung (siehe :data:`FROZEN_STATUSES`) wird nicht
    neu erzeugt, solange ihr PDF vorliegt – ``overwrite_sent=True`` erzwingt es
    (nur beim Eintritt in den Status „versendet“ und nach einer Berichtigung, wenn die bisherige
    Fassung in „Fassungen“ liegt). Fehlt das PDF einer versendeten Rechnung (Import, gescheiterte
    Erzeugung nach einer Berichtigung), wird es auch ohne ``overwrite_sent`` erzeugt.

    Args:
        db: Datenbank-Instanz.
        invoice_id: ID der Rechnung.
        with_xml: ``None`` = automatisch (UBL-XML nur bei Leitweg-ID oder Käuferreferenz, siehe
            :func:`wants_xrechnung`), ``True``/``False`` erzwingt bzw. unterdrückt das XML.
        overwrite_sent: auch eine eingefrorene Rechnung neu erzeugen.

    Das UBL entsteht nur, wenn dem Modell nichts fehlt (:func:`export.einvoice_model.einvoice_gaps`): Ein UBL, das wie eine
    XRechnung aussieht und vom Portal des Empfängers abgewiesen wird, ist schlechter als keines – und beim Versenden
    friert die Rechnung ein. Das PDF mit der eingebetteten CII entsteht immer. Ein früher abgelegtes UBL, das nicht mehr
    zum Dokument passt (Lücke oder kein Auslöser mehr), wird entfernt – nur bei einer Rechnung, die noch nicht eingefroren
    ist oder neu erzeugt wird (``overwrite_sent``), nie ein UBL in „Fassungen“. Fehlt einer eingefrorenen nur das PDF, bleibt ihr
    abgelegtes UBL, wie es ist: Es ist das, was der Kunde bekam.

    Returns:
        dict mit ``pdf_path``/``pdf_filename`` (bzw. ``None``), ``xml_path``/``xml_filename`` und ``error`` (Text oder
        ``None``). Fehlende Angaben stehen auch in ``error`` (das PDF liegt dann trotzdem vor); dann ist ``incomplete``
        wahr: Ein erneutes Erzeugen hilft erst, wenn die Angaben ergänzt sind – anders als bei einem Fehler beim Erzeugen.
        ``hints``: Sätze zu dem, was die E-Rechnung anders nennt als das PDF (``EInvoice.warnings``), zu einem Logo, das nicht ins PDF kommt
        (``load_image_xobject``), und zu Zeichen, die das PDF nicht drucken kann (``missing_text``) – die Dokumente sind vollständig, der Nutzer soll es wissen.
    """
    from .pdf_invoice import generate_invoice_pdf

    result = {'pdf_path': None, 'pdf_filename': None,
              'xml_path': None, 'xml_filename': None, 'error': None, 'incomplete': False, 'hints': []}

    # Nur Rechnungen: für ein Angebot (oder eine fehlende ID) wird nichts erzeugt und kein
    # abgelegter Pfad überschrieben.
    current = db.get_document(invoice_id, 'invoice')
    if current is None:
        result['error'] = 'Rechnung nicht gefunden.'
        return result
    if (not overwrite_sent
            and _col(current, _IDX_STATUS) in FROZEN_STATUSES):
        existing, existing_name, _ = stored_invoice_document(db, invoice_id, 'pdf')
        if existing:
            result['pdf_path'] = stored_invoice_path(db, invoice_id, 'pdf')[0]
            result['pdf_filename'] = existing_name
            return result

    missing, hints = set(), []
    pdf_bytes, pdf_path = generate_invoice_pdf(db, invoice_id, missing, hints)
    if not pdf_bytes or not pdf_path:
        result['error'] = 'PDF konnte nicht erstellt werden.'
        return result
    result['pdf_path'] = pdf_path
    result['pdf_filename'] = os.path.basename(pdf_path)

    invoice = db.get_invoice_by_id(invoice_id)
    if with_xml is None:
        with_xml = wants_xrechnung(invoice)
    model = build_einvoice(db, invoice, db.get_invoice_items(invoice_id))
    result['hints'] = [hint for hint in (*model.warnings, *hints, missing_text(missing)) if hint]
    gaps = einvoice_gaps(model)
    renewed = overwrite_sent or _col(current, _IDX_STATUS) not in FROZEN_STATUSES
    if with_xml and not gaps:
        xml_path = (None if renewed else stored_invoice_path(db, invoice_id, 'xml', invoice)[0]) or _write_xrechnung(db, invoice, invoice_id, model)
        if xml_path:
            result['xml_path'] = xml_path
            result['xml_filename'] = os.path.basename(xml_path)
        else:
            result['error'] = 'XRechnung (XML) konnte nicht erstellt werden.'
        return result

    # Kein UBL (keines gewollt oder es fehlt etwas). Auch hier behält eine eingefrorene Rechnung ihres
    if renewed:
        _drop_document(db, invoice, invoice_id, 'xml')
    # Der erste Satz nennt, was nur dem UBL fehlt – und nur, wenn eines entstehen sollte; der zweite, was auch die CII im PDF
    # braucht. Keine Angabe steht in beiden
    problems = []
    for_xrechnung = gap_texts(gaps, SCOPE_XRECHNUNG) if with_xml else []
    for_pdf = gap_texts(gaps, SCOPE_EN16931)
    if for_xrechnung:
        problems.append(f"XRechnung (XML) nicht erstellt – es fehlt: {', '.join(for_xrechnung)}.")
    elif with_xml and for_pdf:
        # Was der CII fehlt, fehlt auch dem UBL: Es entsteht nicht – das sagt die Meldung ausdrücklich
        problems.append("XRechnung (XML) nicht erstellt.")
    if for_pdf:
        problems.append(f"Die E-Rechnung im PDF ist unvollständig – es fehlt: {', '.join(for_pdf)}.")
    if problems:
        result['error'] = ' '.join(problems)
        result['incomplete'] = True
    return result


def _same_file(first, second) -> bool:
    """Zeigen beide Pfade auf dieselbe Datei – nach Auflösen von Links oder unter anderer Schreibweise (Windows und macOS trennen „GmbH“ und „gmbh“ nicht)?
    Alles, was kein Pfad ist, nicht."""
    if not (isinstance(first, str) and isinstance(second, str) and first and second):
        return False
    try:
        return os.path.realpath(first) == os.path.realpath(second) or (os.path.exists(first) and os.path.exists(second) and os.path.samefile(first, second))
    except (OSError, ValueError):
        return False


def _may_be_anothers(db, invoice, path):
    """Heißt die Datei so, wie auch die eines anderen Belegs heißen kann (``26R1/07`` und ``26R107`` beim selben Kunden)? Dann sagt der Name allein nicht, wem sie
    gehört – dessen gespeicherter Pfad kann veraltet sein. Verglichen werden Jahresordner und Name in diesem Pfad (seine Nummer kann sich seither geändert haben) und die Namen des
    Schemas (:func:`_file_names`), gekürzt und ungekürzt, bei einer Rechnung samt Jahresordner (den eines Angebots kennt der Datensatz nicht)."""
    folder, wanted = os.path.split(os.path.splitext(path)[0].casefold())
    quote = is_quote(invoice)
    for row in db.fetch_quotes() if quote else db.fetch_invoices():
        if _col(row, 0) == _col(invoice, 0):
            continue
        if any(_place(str(_col(row, index) or '').casefold()) == _place(path.casefold()) for index in (_IDX_PDF_PATH, _IDX_XML_PATH)):
            return True
        if quote or invoice_dir(row).casefold() == folder:
            names = (name for stem in {invoice_file_stem(row), _whole_stem(row)} for name in itertools.islice(_file_names(row, 'pdf', stem), 2))
            if any(os.path.splitext(name)[0].casefold() == wanted for name in names):
                return True
    return False


def _drop_document(db, invoice, invoice_id, kind, stored=None):
    """Die abgelegte Datei einer Rechnung entfernen (``kind``: ``'pdf'`` | ``'xml'``): die am gespeicherten Pfad; führt er nicht zu ihr, die, die der Download
    stattdessen fände (:func:`_file_elsewhere`).
    Entfernt wird nur eine Datei mit der Endung ihrer Art und nie die andere Datei dieses Belegs (ein Pfad lässt sich per SQL auf sie biegen);
    ``remove_document_file`` löscht nur im Dokumentordner, nie in „Fassungen“ und nie die Datei eines anderen Belegs. Der gespeicherte Pfad wird in jedem
    Fall geleert. ``invoice``: die Zeile, unter deren Namen die Datei liegt; ``stored``: die Zeile mit den heutigen Pfaden, wenn es eine andere ist."""
    index, extension, _label = _KINDS[kind]
    paths = invoice if stored is None else stored
    filed = _col(paths, index)
    other = _col(paths, _IDX_PDF_PATH if kind == 'xml' else _IDX_XML_PATH)

    def remove(path):
        if isinstance(path, str) and os.path.splitext(path)[1].lower() == '.' + extension and not _same_file(path, other):
            remove_document_file(path, db, invoice_id, invoice)

    remove(filed)
    remove(_file_elsewhere(db, invoice, filed, extension))               # stimmte der Pfad, gibt es jetzt keine mehr
    if filed:
        (db.update_invoice_xml_path if kind == 'xml' else db.update_invoice_pdf_path)(invoice_id, None)


# Spalten, die sich ändern dürfen, ohne dass das Dokument veraltet: Status, die beiden Pfade, CreatedAt, UpdatedAt
_NOT_IN_DOCUMENT = (_IDX_STATUS, _IDX_PDF_PATH, _IDX_XML_PATH, 43, 44)

DOCUMENT_REMOVED = 'Gespeichert. Das bisherige PDF zeigte den alten Stand und ist entfernt – bitte bei Bedarf neu erzeugen.'
DOCUMENT_OUTDATED = 'Gespeichert. Das abgelegte PDF zeigt noch den Stand vor dieser Änderung – bitte bei Bedarf neu erzeugen.'


def document_state(db, document_id):
    """Der gespeicherte Stand eines Belegs für :func:`drop_outdated_documents`: ``(Zeile, was sein Dokument zeigt)`` – ``None``, wenn es ihn nicht gibt."""
    row = db.get_invoice_by_id(document_id)
    if row is None:
        return None
    head = [value for index, value in enumerate(row) if index not in _NOT_IN_DOCUMENT]
    return row, (head, [tuple(item[2:]) for item in db.get_invoice_items(document_id)])


@one_at_a_time
def drop_outdated_documents(db, before):
    """Nach dem Speichern eines Belegs, der sich noch bearbeiten lässt: Hat sich gegenüber ``before`` (:func:`document_state`) etwas geändert, zeigen die
    abgelegten Dateien (PDF, XRechnung) einen Stand, den es nicht mehr gibt. Die einer Rechnung werden entfernt, damit kein Download sie weitergibt. Ein Angebot
    behält seine Datei: Sie kann beim Kunden sein, Fassungen gibt es dort nicht, und sein PDF-Knopf erzeugt immer neu.

    Returns den Hinweis für den Nutzer; ``None``, wenn nichts geändert oder nichts abgelegt war. Das Speichern ist hier schon festgeschrieben: Ein Fehler
    beim Aufräumen steht im Server-Log und ergibt den Hinweis, keine Ausnahme."""
    old_row, old_state = before
    document_id = _col(old_row, 0)

    def stored(*rows):
        return any(stored_invoice_path(db, document_id, kind, row)[0] for kind in _KINDS for row in rows)

    try:
        row, state = document_state(db, document_id)
        # Unter dem alten Namen und am heutigen Pfad: Ein Dokument kann entstanden sein, während gespeichert wurde
        if state == old_state or not stored(old_row, row):
            return None
        if is_quote(row):
            return DOCUMENT_OUTDATED
        if _col(row, _IDX_STATUS) in FROZEN_STATUSES:          # inzwischen in einem zweiten Fenster versendet
            return None
        for kind in _KINDS:
            _drop_document(db, old_row, document_id, kind, row)
        return DOCUMENT_OUTDATED if stored(None) else DOCUMENT_REMOVED        # None: die Zeile, wie sie jetzt ist
    except Exception as e:
        print(f"Veraltete Dokumente zu Beleg {document_id} nicht entfernt: {e}")
        return DOCUMENT_OUTDATED


def _write_xrechnung(db, invoice, invoice_id, model):
    """XRechnung-XML aus dem Modell neben das PDF legen; Pfad zurückgeben (oder ``None``)."""
    from .xrechnung_invoice import XRechnungGenerator
    try:
        xml_content = XRechnungGenerator().generate_from_model(model)
        xml_path = invoice_file_path(invoice, 'xml', db)
        write_document(xml_path, xml_content.encode('utf-8'))
        drop_former_files(db, invoice, 'xml', xml_path)
        db.update_invoice_xml_path(invoice_id, xml_path)
        return xml_path
    except Exception as e:
        print(f"Error saving XRechnung XML for invoice {invoice_id}: {e}")
        return None


# Endung, DB-Spalte und Klartext je Dokumentart
_KINDS = {
    'pdf': (_IDX_PDF_PATH, 'pdf', 'PDF'),
    'xml': (_IDX_XML_PATH, 'xml', 'XRechnung (XML)'),
}


def _is_document_file(path, invoice):
    """Datei vorhanden UND – nach Auflösen von Links – im Dokumentordner (ein Symlink am
    Namensschema, der hinausführt, zählt nicht)."""
    return os.path.isfile(path) and path_in_documents(path, invoice)


def _stored_by_name(invoice, extension, db=None):
    """Datei am Namensschema suchen (``None``, wenn es sie nicht gibt) – ist der Name gekürzt (:func:`invoice_file_stem`), danach unter dem ungekürzten:
    So heißt sie in einem Bestand."""
    return _stored_under(invoice_file_stem(invoice), invoice, extension, db) or _stored_under_whole_name(invoice, extension, db)


def _stored_under_whole_name(invoice, extension, db=None):
    """Die Datei eines Belegs unter dem ungekürzten Namen; ``None``, wenn es sie nicht gibt oder der Name gar nicht gekürzt ist."""
    whole = _whole_stem(invoice)
    return _stored_under(whole, invoice, extension, db) if whole != invoice_file_stem(invoice) else None


def _stored_under(stem, invoice, extension, db=None):
    """Die Datei eines Belegs unter dem Namen ``stem`` (``None``, wenn es sie nicht gibt).

    Rechnung: ``invoices/<Jahr des Rechnungsdatums>/…``. Beim Angebot steht im Ordnernamen
    das Jahr der Erzeugung, das der Datensatz nicht kennt – dort zählt der neueste Treffer.

    Mit ``db`` wird nie die abgelegte Datei eines ANDEREN Belegs genommen (zwei Nummern, die zum
    selben Dateinamen werden). Die Datei mit der ID im Namen (:func:`invoice_file_path`) zählt zuerst: Den einfachen Namen kann ein
    gelöschter Beleg hinterlassen haben.
    """
    if is_quote(invoice):
        root = documents_root(invoice)
        try:
            folders = [os.path.join(root, year) for year in sorted(os.listdir(root), reverse=True)]
        except OSError:
            return None
    else:
        folders = [invoice_dir(invoice)]
    own_id = _col(invoice, 0)
    plain, with_id = itertools.islice(_file_names(invoice, extension, stem), 2)
    for folder in folders:
        for path in (os.path.join(folder, with_id), os.path.join(folder, plain)):
            if _is_document_file(path, invoice) and (db is None or own_id is None or not db.document_path_in_use(path, own_id)):
                return path
    return None


def _own_file(db, invoice, kind):
    """Die Datei, die die Datenbank einem Beleg zuordnet; sonst ``None``.

    Ohne gespeicherten Pfad gibt es keine: Der Name allein sagt nicht, wem eine Datei gehört. Nach dem Zurückspielen einer älteren Sicherung liegt noch das Dokument
    einer Rechnung da, die es nicht mehr gibt, und die nächste an denselben Kunden bekommt ihre Nummer – sie darf es weder zeigen noch überschreiben oder löschen."""
    index, extension, _label = _KINDS[kind]
    path = _col(invoice, index)
    if path and not path_in_documents(path, invoice):
        print(f"Dokumentpfad außerhalb des Dokumentordners ignoriert "
              f"(Dokument {_col(invoice, 0)}, {kind}): {path!r}")
    elif path and os.path.isfile(path):
        return path
    return _file_elsewhere(db, invoice, path, extension)


def _place(path):
    """Jahresordner und Name in einem gespeicherten Pfad, auch in dem eines anderen Systems (``C:\\…``)."""
    return re.split(r'[\\/]', path)[-2:]


def _file_elsewhere(db, invoice, path, extension):
    """Die Datei eines Belegs, dessen gespeicherter Pfad ``path`` nicht zu ihr führt, weil der Datenordner umgezogen ist (auch von einem anderen System her, ``C:\\…``) oder
    jemand ihn umgebogen hat: im heutigen Dokumentordner im selben Jahresordner unter demselben Namen, sonst die am Namensschema – außer so kann auch die eines anderen Belegs
    heißen (:func:`_may_be_anothers`). ``None`` ohne gespeicherten Pfad und wenn er stimmt und es die Datei nur nicht mehr gibt: Was dann so ähnlich heißt, ist eine fremde."""
    if not isinstance(path, str) or not path or (path_in_documents(path, invoice) and not os.path.lexists(path)):
        return None
    moved = os.path.join(documents_root(invoice), *_place(path))
    if (os.path.splitext(moved)[1].lower() == '.' + extension and _is_document_file(moved, invoice)
            and not db.document_path_in_use(moved, _col(invoice, 0))):
        return moved
    named = _stored_by_name(invoice, extension, db)
    return named if named and not _may_be_anothers(db, invoice, named) else None


def _changeable_file(db, invoice, kind):
    """Die Datei eines Belegs, die ersetzt oder verschoben werden darf: seine (:func:`_own_file`), aber nie eine Fassung, eine Datei der anderen Art oder die, die ein
    anderer Beleg führt – auf alles das lässt sich ein gespeicherter Pfad per SQL biegen. Sonst ``None``."""
    index, extension, _label = _KINDS[kind]
    own = _own_file(db, invoice, kind)
    if own and (_in_versions(own) or os.path.splitext(own)[1].lower() != '.' + extension or db.document_path_in_use(own, _col(invoice, 0))):
        own = _file_elsewhere(db, invoice, _col(invoice, index), extension)
    return own


def _file_of_old_stock(db, invoice, kind):
    """Die Datei am Namensschema zu einer versendeten Rechnung, die die App nicht selbst versendet hat (Import, Bestand ohne Versandzeitpunkt) und zu der die Datenbank keine
    nennt; sonst ``None``. Zu einer, die sie versendet hat, kennt sie den Pfad – fehlt er, ist das Erzeugen gescheitert, und was so heißt, ist eine fremde Datei.
    PDF und XML eines Belegs heißen gleich: Heißt die gespeicherte andere Datei anders, gehört auch diese ihm nicht."""
    index, extension, _label = _KINDS[kind]
    if _col(invoice, index) or is_quote(invoice) or _col(invoice, _IDX_STATUS) not in FROZEN_STATUSES or _col(invoice, _IDX_SENT_AT):
        return None
    other = _col(invoice, _IDX_XML_PATH if kind == 'pdf' else _IDX_PDF_PATH)
    named = _stored_by_name(invoice, extension, db)
    same_name = isinstance(other, str) and named and _stem_of(other) == _stem_of(named)
    return named if not other or same_name else None


def _stem_of(path):
    return os.path.splitext(os.path.basename(path))[0]


def stored_invoice_path(db, invoice_id: int, kind: str = 'pdf', invoice=None):
    """Pfad des abgelegten Dokuments einer Rechnung (bzw. eines Angebots).

    Der in der Datenbank gespeicherte Pfad zählt nur im Dokumentordner des Nutzers
    (:func:`path_in_documents`). Liegt er außerhalb, wird die Datei im heutigen Dokumentordner gesucht (:func:`_file_elsewhere`);
    die Antwort verrät davon nichts, nur das Server-Log. Ohne gespeicherten Pfad zählt der Name nur bei einer
    versendeten Rechnung, die nicht die App versendet hat (:func:`_file_of_old_stock`). Wer ein gespeichertes Dokument öffnet (Download, E-Mail-Anhang) oder anzeigt,
    ob es eines gibt (Listen, Formulare), holt den Pfad hier.

    ``invoice`` ist die schon geladene Zeile (``SELECT *``); damit entfällt das erneute Lesen,
    etwa je Zeile einer Liste.

    Returns:
        tuple: ``(pfad, fehlertext)`` – bei Erfolg ist der Fehlertext ``None``, sonst der Pfad.
    """
    if invoice is None:
        invoice = db.get_invoice_by_id(invoice_id)
    if not invoice:
        return None, 'Rechnung nicht gefunden.'
    label = _KINDS[kind][2]
    path = _own_file(db, invoice, kind) or _file_of_old_stock(db, invoice, kind)
    if not path:
        hint = ' – bitte zuerst erzeugen' if is_quote(invoice) else ''
        return None, f'Kein {label} vorhanden{hint}.'
    return path, None


def stored_invoice_document(db, invoice_id: int, kind: str = 'pdf'):
    """Abgelegtes Dokument einer Rechnung (bzw. eines Angebots) laden.

    Returns:
        tuple: ``(bytes, dateiname, fehlertext)`` – bei Erfolg ist der
        Fehlertext ``None``, sonst sind Bytes und Dateiname ``None``.
    """
    path, error = stored_invoice_path(db, invoice_id, kind)
    if error:
        return None, None, error
    try:
        with open(path, 'rb') as f:
            return f.read(), os.path.basename(path), None
    except OSError as e:
        print(f"Error reading {kind} for invoice {invoice_id}: {e}")
        return None, None, f'{_KINDS[kind][2]} konnte nicht gelesen werden.'
