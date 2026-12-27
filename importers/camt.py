# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Kontoauszug-Import im Format CAMT (ISO 20022, XML): der Kontoauszug camt.053 und der Kontobericht camt.052.

Unterstützt camt.053.001.02/.04/.08 und camt.052 in denselben Fassungen – gelesen wird über den *lokalen*
Elementnamen, der Namespace spielt keine Rolle. Beide Nachrichten tragen dieselben Umsätze, Salden und Kontoangaben;
sie unterscheiden sich im Rahmen (``CONTAINERS``): ``BkToCstmrStmt``/``Stmt`` beim Auszug, ``BkToCstmrAcctRpt``/``Rpt``
beim Bericht (die Umsatzabfrage zwischen zwei Auszügen). Eine Datei darf mehrere ``<Stmt>`` bzw. ``<Rpt>`` enthalten,
ein ZIP mehrere XML-Dateien. Jedes ``<Stmt>``/``<Rpt>`` wird zu einem :class:`~importers.base.BankStatement`
(``bank_code`` ``CAMT``). Fehlt einem Bericht der Anfangssaldo (``OPBD``/``PRCD``) oder der Schlusssaldo (``CLBD``), bekommt er wie
jeder Auszug den Befund ``no_balance``: Ein Zwischensaldo wird nie als Anfangs- oder Schlusssaldo gelesen. Im Bericht zählt ein Umsatz nur
mit ausdrücklichem Status ``BOOK`` (``STRICT_STATUS``).

Dateien sind Nutzereingaben und werden entsprechend behandelt:

* XML mit DTD bzw. Entity-Deklaration wird abgelehnt (CAMT enthält nie eine),
* ZIP wird nur im Speicher gelesen, nie entpackt; Anzahl und Größe der
  Einträge sind begrenzt (Zip-Bomb), nur ``.xml``-Einträge zählen,
* Beträge werden als ``Decimal`` aus dem XML-String gelesen, nie über float,
* ein Auszug, der irgendwo eine andere Währung als Euro nennt, wird nicht gelesen
  (die Bewegungen hätten keine Euro-Beträge).

Zusatzfelder je Umsatz (``importers.base.DETAIL_FIELDS``): Valuta (``Ntry/ValDt``), Bankreferenz (``Ntry/AcctSvcrRef`` – nur die des Umsatzes,
alle Teile einer Sammelbuchung teilen sie), End-to-End-Referenz (``TxDtls/Refs/EndToEndId``), Mandatsreferenz (``Refs/MndtId``) und
Gläubiger-ID (``RltdPties/Cdtr``, Schema ``SEPA``, in der Form von .02/.04 und der von .08). Jeder Wert geht durch
``clean_bank_text``/``clean_value_date``: Was kein sicherer Wert ist, bleibt leer.

Befund-Schlüssel auf Beleg-Ebene (``BankStatement.warnings``):

====================  =======================================================
``balance``           Anfangssaldo + Umsätze ≠ Schlusssaldo
``no_balance``        Anfangs- oder Schlusssaldo fehlt: nicht geprüft
``split_mismatch``    Einzelbeträge einer Sammelbuchung ≠ Gesamtbetrag
``skipped_status``    nicht gebuchte Umsätze (nicht ``BOOK``) wurden übergangen
``bad_entry``         ein Umsatz war nicht lesbar und wurde übergangen
``foreign_currency``  Auszug nicht in Euro: keine Umsätze übernommen
====================  =======================================================
"""
import io
import lzma
import re
import sys
import zipfile
import zlib
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import List, Optional, Tuple
from xml.etree import ElementTree as ET

from money import to_minor

from .base import BankStatement, StatementTransaction, clean_bank_text, clean_value_date
from .safe_xml import UnsafeXml, parse_untrusted_xml

BANK_CODE = 'CAMT'

#: Grenzen gegen Zip-Bombs und überlange Eingaben
MAX_XML_BYTES = 20 * 1024 * 1024          # je XML (entpackt)
MAX_ZIP_ENTRIES = 50                      # XML-Einträge je ZIP
MAX_ZIP_TOTAL_BYTES = 100 * 1024 * 1024   # alle XML eines ZIP (entpackt)
MAX_AMOUNT = Decimal('1e12')              # Beträge darüber sind Fehler/Angriff
MAX_ZIP_RATIO = 200                       # entpackt : gepackt


#: Der Rahmen der beiden gelesenen Nachrichten: (Element unter ``Document``, Element je Auszug bzw. Bericht)
CONTAINERS = (('BkToCstmrStmt', 'Stmt'),            # camt.053, Kontoauszug
              ('BkToCstmrAcctRpt', 'Rpt'))           # camt.052, Kontobericht
#: Im Kontobericht zählt ein Umsatz nur mit ausdrücklichem Status ``BOOK`` (``_is_booked``)
STRICT_STATUS = frozenset({'Rpt'})


class CamtError(ValueError):
    """Datei ist kein (zulässiger) CAMT-Kontoauszug oder -Kontobericht – Text ist für Nutzer gedacht."""


# ── XML sicher lesen ─────────────────────────────────────────────────────────

def _parse_xml(data: bytes) -> ET.Element:
    # Der Wächter (Größe, keine DTD/Entity-Deklaration, wohlgeformt) liegt in importers/safe_xml.py; hier bleiben die
    # Meldungen für den Nutzer. Die Grenze wird bei jedem Aufruf gelesen (die Tests verkleinern sie).
    try:
        return parse_untrusted_xml(data, MAX_XML_BYTES)
    except UnsafeXml as e:
        if e.reason == 'too_large':
            raise CamtError('XML-Datei ist zu groß.') from None
        if e.reason == 'dtd':
            raise CamtError('XML mit DTD/Entity-Deklaration wird aus Sicherheitsgründen '
                            'nicht gelesen (CAMT enthält keine).') from None
        print(f'CAMT-Import: XML nicht lesbar ({e.detail[:200]!r})', file=sys.stderr)        # der Befund des Parsers steht nur im Server-Log
        raise CamtError('Kein gültiges XML – die Datei ist beschädigt oder unvollständig.') from None


def _local(tag) -> str:
    return tag.rsplit('}', 1)[-1] if isinstance(tag, str) else ''


def _children(el, name):
    return [c for c in el if _local(c.tag) == name]


def _child(el, name):
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _path(el, *names):
    """Erstes Element entlang eines Pfades lokaler Namen (oder None)."""
    for name in names:
        if el is None:
            return None
        el = _child(el, name)
    return el


def _text(el, *names) -> str:
    node = _path(el, *names) if names else el
    return (node.text or '').strip() if node is not None else ''


def _parse_amount(node) -> Decimal:
    raw = (node.text or '').strip() if node is not None else ''
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise CamtError(f'Betrag nicht lesbar: {raw!r}')
    # Exponenten wie 1E+100 sind endlich, sprengen aber quantize/to_minor
    if not value.is_finite() or abs(value) >= MAX_AMOUNT:
        raise CamtError(f'Betrag nicht lesbar oder unrealistisch groß: {raw!r}')
    return value


def _signed(amount: Decimal, indicator: str) -> Decimal:
    if indicator == 'DBIT':
        return -amount
    if indicator == 'CRDT':
        return amount
    raise CamtError(f'Unbekannte Soll/Haben-Kennung: {indicator!r}')


def _iso_date(el) -> Optional[str]:
    """``Dt`` oder ``DtTm`` eines Datumscontainers als ``YYYY-MM-DD``."""
    if el is None:
        return None
    raw = _text(el, 'Dt') or _text(el, 'DtTm')
    try:
        return datetime.strptime(raw[:10], '%Y-%m-%d').strftime('%Y-%m-%d')
    except ValueError:
        return None


# ── Währung ──────────────────────────────────────────────────────────────────

_CURRENCY_CODE = re.compile(r'[A-Z]{3}')


def _currency(raw: Optional[str]) -> Optional[str]:
    """Die Währung, die eine Angabe nennt: ``None`` = keine Angabe, ``''`` = eine Angabe, die kein
    dreibuchstabiger Code ist, sonst der Code (getrimmt, groß geschrieben)."""
    if raw is None:
        return None
    code = raw.strip().upper()
    return code if _CURRENCY_CODE.fullmatch(code) else ''


def _amount_currency(node) -> Optional[str]:
    """Die Währung am Attribut ``Ccy`` eines ``Amt``-Elements (siehe ``_currency``)."""
    return _currency(node.get('Ccy')) if node is not None else None


def _not_euro(currency: Optional[str]) -> bool:
    """Nennt die Angabe eine Währung, und ist es nicht Euro? Eine unlesbare Angabe (``''``) zählt dazu."""
    return currency is not None and currency != 'EUR'


def _is_booked(entry, strict: bool = False) -> bool:
    """Ist der Umsatz gebucht? Der Status steht als Text in ``Sts`` (.02/.04), als ``Sts/Cd`` oder als ``Sts/Prtry`` (.08): Gebucht ist nur
    ``BOOK``, jeder andere Wert (``PDNG``, ``INFO``, ``FUTR`` …) nicht. Ohne Statusangabe gilt ein Umsatz im Kontoauszug als gebucht – ein
    Auszug trägt nur gebuchte Umsätze. Im Kontobericht (``strict``) nicht: Er kann vorgemerkte Umsätze tragen, und ohne ausdrückliches
    ``BOOK`` wird keiner übernommen (Befund ``skipped_status``)."""
    status = _text(entry, 'Sts') or _text(entry, 'Sts', 'Cd') or _text(entry, 'Sts', 'Prtry')
    if status:
        return status == 'BOOK'
    return not strict


def _statement_currency(stmt) -> Tuple[bool, Optional[str]]:
    """Lautet der Auszug auf Euro? Liefert (nicht Euro, Währungscode).

    Gelesen werden die Währung des Kontos (``Acct/Ccy``), die der gebuchten Umsätze und die der verwendeten
    Salden (``Amt/@Ccy``). Eine fehlende Angabe nennt keine Währung; nennt irgendeine Stelle eine andere als
    Euro, ist es kein Euro-Auszug – der Code ist dann der erste abweichende (``None``, wenn dieser kein Code ist).
    Sonst ``'EUR'``, wenn irgendwo Euro steht, und ``None``, wenn nirgends eine Währung steht."""
    account = _path(stmt, 'Acct', 'Ccy')
    mentions = [_currency(account.text or '') if account is not None else None]
    mentions += [_amount_currency(_child(entry, 'Amt'))
                 for entry in _children(stmt, 'Ntry') if _is_booked(entry)]
    for codes in (('OPBD', 'PRCD'), ('CLBD',)):
        bal = _balance_node(stmt, codes)
        mentions.append(_amount_currency(_child(bal, 'Amt')) if bal is not None else None)
    for mention in mentions:
        if _not_euro(mention):
            return True, mention or None
    return False, 'EUR' if 'EUR' in mentions else None


# ── Einzelne Umsätze ─────────────────────────────────────────────────────────

def _tx_amount(tx):
    """Eigener Betrag einer ``TxDtls``: ihr ``Amt``.

    Die Beträge unter ``AmtDtls`` (``TxAmt``, ``InstdAmt``) teilen eine Sammelbuchung bewusst NICHT auf: So hat der
    Import solche Einträge immer gelesen – als EINEN Umsatz mit dem Gesamtbetrag –, und die Duplikaterkennung läuft
    über Datum und Betrag. Würden sie jetzt aufgeteilt, fände der erneute Import eines schon eingelesenen Auszugs
    seine Summenzeile nicht wieder und legte die Einzelbeträge zusätzlich an."""
    return _path(tx, 'Amt')


def _structured_references(rmt) -> List[str]:
    """Die Nummern eines strukturierten Verwendungszwecks (``RmtInf/Strd``): Referenz des Zahlungsempfängers (``CdtrRefInf/Ref``) und
    Nummern der genannten Belege (``RfrdDocInf/Nb``), jede einmal, in Dateireihenfolge, durch ``clean_bank_text``."""
    numbers = []
    for part in _children(rmt, 'Strd') if rmt is not None else ():
        numbers.append(_text(part, 'CdtrRefInf', 'Ref'))
        numbers += [_text(document, 'Nb') for document in _children(part, 'RfrdDocInf')]
    return list(dict.fromkeys(number for number in map(clean_bank_text, numbers) if number))


def _reference(entry, tx) -> str:
    """Der Verwendungszweck: der freie Text (``Ustrd``), sonst die Angabe der Bank zum Umsatz. Ist er nur strukturiert angegeben, stehen
    seine Nummern HINTER dieser Angabe: So ist der Text eines früheren Imports sein Anfang, und ein zweiter ergänzt ihn."""
    if tx is None:
        return _text(entry, 'AddtlNtryInf')
    rmt = _path(tx, 'RmtInf')
    lines = [(u.text or '').strip() for u in _children(rmt, 'Ustrd')] if rmt is not None else []
    text = ' '.join(l for l in lines if l)
    if text:
        return text
    return ' '.join(filter(None, [_text(tx, 'AddtlTxInf') or _text(entry, 'AddtlNtryInf'), *_structured_references(rmt)]))


def _counterparty(tx, indicator: str) -> Tuple[str, str]:
    """(Name, IBAN) der Gegenseite: Dbtr bei Gutschrift, Cdtr bei Lastschrift."""
    if tx is None:
        return '', ''
    rel = _path(tx, 'RltdPties')
    if rel is None:
        return '', ''
    party, acct = ('Dbtr', 'DbtrAcct') if indicator == 'CRDT' else ('Cdtr', 'CdtrAcct')
    name = _text(rel, party, 'Nm') or _text(rel, party, 'Pty', 'Nm')
    iban = _text(rel, acct, 'Id', 'IBAN').replace(' ', '').upper()
    return name, iban


def _creditor_id(tx) -> str:
    """Die Gläubiger-ID aus ``RltdPties/Cdtr``: das erste ``Othr`` mit dem Schema ``SEPA`` (``SchmeNm/Prtry``, ohne Rücksicht auf Schreibweise
    und Leerraum) – in der Form von camt.053.001.02/.04 (``Cdtr/Id/PrvtId``) wie in der von .08 (``Cdtr/Pty/Id/PrvtId``) –, durch
    ``clean_bank_text``; ``''`` ohne eine solche Angabe."""
    for holder in (_path(tx, 'RltdPties', 'Cdtr', 'Id', 'PrvtId'), _path(tx, 'RltdPties', 'Cdtr', 'Pty', 'Id', 'PrvtId')):
        for other in _children(holder, 'Othr') if holder is not None else ():
            if _text(other, 'SchmeNm', 'Prtry').upper() == 'SEPA':
                return clean_bank_text(_text(other, 'Id'))
    return ''


def _entry_transactions(entry, amount: Decimal, indicator: str, date: str,
                        warnings: list) -> List[StatementTransaction]:
    """Ein ``Ntry`` in eine oder – bei Sammelbuchung – mehrere Bewegungen."""
    storno = _text(entry, 'RvslInd').lower() == 'true'
    prefix = 'Storno: ' if storno else ''
    txs = [t for d in _children(entry, 'NtryDtls') for t in _children(d, 'TxDtls')]

    if len(txs) > 1:
        parts = []
        for tx in txs:
            node = _tx_amount(tx)
            # Ein Einzelbetrag in anderer Währung (etwa der beauftragte Betrag in Originalwährung) ist kein
            # eigener Euro-Betrag: Dann bleibt es ein Umsatz mit dem Gesamtbetrag.
            if node is None or _not_euro(_amount_currency(node)):
                parts = None
                break
            tx_ind = _text(tx, 'CdtDbtInd') or indicator
            parts.append((tx, _signed(_parse_amount(node), tx_ind), tx_ind))
        if parts is not None:
            if sum(p[1] for p in parts) == _signed(amount, indicator):
                return [
                    _build(entry, tx, value, ind, date, prefix)
                    for tx, value, ind in parts
                ]
            warnings.append('split_mismatch')
        # Ohne eigene Einzelbeträge: als ein Umsatz mit dem Gesamtbetrag

    tx = txs[0] if len(txs) == 1 else None
    return [_build(entry, tx, _signed(amount, indicator), indicator, date, prefix)]


def _build(entry, tx, value: Decimal, indicator: str, date: str,
           prefix: str) -> StatementTransaction:
    name, iban = _counterparty(tx, 'CRDT' if value > 0 else 'DBIT')
    reference = _reference(entry, tx)
    return StatementTransaction(
        date=date,
        amount=float(value.quantize(Decimal('0.01'))),
        recipient=name,
        reference=(prefix + reference).strip(),
        foreign_iban=iban,
        value_date=clean_value_date(_iso_date(_child(entry, 'ValDt')) or ''),
        end_to_end_id=clean_bank_text(_text(tx, 'Refs', 'EndToEndId')),
        mandate_ref=clean_bank_text(_text(tx, 'Refs', 'MndtId')),
        creditor_id=_creditor_id(tx),
        bank_ref=clean_bank_text(_text(entry, 'AcctSvcrRef')),
    )


# ── Statements ───────────────────────────────────────────────────────────────

def _balance_node(stmt, codes):
    """Das erste ``Bal`` mit einem dieser Saldo-Codes (oder None) – das, was die Prüfung verwendet."""
    for bal in _children(stmt, 'Bal'):
        if _text(bal, 'Tp', 'CdOrPrtry', 'Cd') in codes:
            return bal
    return None


def _balance(stmt, codes) -> Optional[Decimal]:
    bal = _balance_node(stmt, codes)
    if bal is None:
        return None
    return _signed(_parse_amount(_child(bal, 'Amt')), _text(bal, 'CdtDbtInd'))


def _statement_from(stmt, strict_status: bool = False) -> BankStatement:
    iban = (_text(stmt, 'Acct', 'Id', 'IBAN') or _text(stmt, 'Acct', 'Id', 'Othr', 'Id'))
    result = BankStatement(bank_code=BANK_CODE,
                           iban=iban.replace(' ', '').upper() or None)
    foreign, result.currency = _statement_currency(stmt)
    warnings: list = []
    total = Decimal(0)
    dates = []
    skipped_status = False

    for entry in _children(stmt, 'Ntry'):
        if not _is_booked(entry, strict_status):
            skipped_status = True
            continue
        try:
            amount = _parse_amount(_child(entry, 'Amt'))
            indicator = _text(entry, 'CdtDbtInd')
            total += _signed(amount, indicator)
            date = _iso_date(_child(entry, 'BookgDt')) or _iso_date(_child(entry, 'ValDt'))
            result.transactions.extend(
                _entry_transactions(entry, amount, indicator, date, warnings))
            if date:
                dates.append(date)
        except CamtError:
            warnings.append('bad_entry')

    if skipped_status:
        warnings.append('skipped_status')

    # Plausibilität: Anfangssaldo + Umsätze = Schlusssaldo (Cent-genau)
    try:
        opening = _balance(stmt, ('OPBD', 'PRCD'))
        closing = _balance(stmt, ('CLBD',))
    except CamtError:
        opening = closing = None
        warnings.append('balance')
    if opening is not None and closing is not None:
        if to_minor(opening + total) != to_minor(closing):
            warnings.append('balance')
    elif 'balance' not in warnings:
        warnings.append('no_balance')       # nichts zum Vergleichen: die Vollständigkeit ist ungeprüft

    raw = (_text(stmt, 'FrToDt', 'ToDtTm') or _text(stmt, 'CreDtTm')
           or (max(dates) if dates else ''))
    try:
        result.document_date = datetime.strptime(raw[:10], '%Y-%m-%d')
    except ValueError:
        result.document_date = None
    if foreign:
        # Beträge in Fremdwährung wären als Euro gebucht worden: nichts übernehmen, nur der eine Befund
        result.transactions = []
        result.warnings = ['foreign_currency']
        return result
    # eindeutige Befunde, Reihenfolge erhalten
    result.warnings = list(dict.fromkeys(warnings))
    return result


def parse_xml(data: bytes) -> List[BankStatement]:
    """Eine CAMT-Datei (Bytes) in Kontoauszüge zerlegen: camt.053 (``Stmt``) oder camt.052 (``Rpt``), siehe ``CONTAINERS``. Das Dokument
    trägt GENAU EINEN Rahmen mit Auszügen bzw. Berichten seiner Art; alles darunter liest ``_statement_from`` für beide gleich. Ein Dokument
    mit mehr als einem Rahmen oder mit Auszügen der anderen Art im Rahmen wird abgelehnt – sonst fiele ein Teil der Umsätze still weg."""
    root = _parse_xml(data)
    if _local(root.tag) != 'Document':
        raise CamtError('Kein CAMT-Dokument (Wurzelelement fehlt).')
    names = dict(CONTAINERS)
    frames = [child for child in root if _local(child.tag) in names]
    if not frames:
        raise CamtError('Kein CAMT-Kontoauszug (camt.053) und kein CAMT-Kontobericht (camt.052): '
                        'BkToCstmrStmt bzw. BkToCstmrAcctRpt fehlt.')
    container = frames[0]
    statement_name = names[_local(container.tag)]
    if len(frames) > 1 or any(_children(container, other) for other in names.values() if other != statement_name):
        raise CamtError('Das CAMT-Dokument trägt mehr als einen Rahmen für Kontoauszüge bzw. Kontoberichte – nicht gelesen.')
    stmts = _children(container, statement_name)
    if not stmts:
        raise CamtError('Die Datei enthält keinen Kontoauszug und keinen Kontobericht.')
    return [_statement_from(s, statement_name in STRICT_STATUS) for s in stmts]


#: Was ``zipfile`` und die Entpacker bei einem beschädigten oder fremden Archiv werfen
_BROKEN_ZIP = (zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, OSError, ValueError, NotImplementedError, RuntimeError)


def _read_zip(data: bytes) -> List[Tuple[str, bytes]]:
    """XML-Einträge eines ZIP – nur im Speicher, begrenzt."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except _BROKEN_ZIP:
        raise CamtError('Kein gültiges ZIP-Archiv.') from None
    files = []
    total = 0
    with zf:
        infos = [i for i in zf.infolist()
                 if not i.is_dir() and i.filename.lower().endswith('.xml')
                 and not i.filename.startswith('__MACOSX/')]
        if len(infos) > MAX_ZIP_ENTRIES:
            raise CamtError(f'ZIP enthält mehr als {MAX_ZIP_ENTRIES} XML-Dateien.')
        for info in infos:
            if info.flag_bits & 0x1:
                raise CamtError('Verschlüsselte ZIP-Archive werden nicht gelesen.')
            if info.file_size > MAX_XML_BYTES:
                raise CamtError(f'{info.filename}: Datei ist zu groß.')
            if info.compress_size and info.file_size / info.compress_size > MAX_ZIP_RATIO:
                raise CamtError(f'{info.filename}: unplausibles Kompressionsverhältnis.')
            try:
                with zf.open(info) as fh:
                    content = fh.read(MAX_XML_BYTES + 1)   # Größenangabe nicht trauen
            except _BROKEN_ZIP as e:
                print(f'CAMT-Import: Eintrag eines ZIP nicht lesbar ({e!r})', file=sys.stderr)
                raise CamtError(f'{info.filename}: nicht lesbar – das ZIP-Archiv ist beschädigt.') from None
            if len(content) > MAX_XML_BYTES:
                raise CamtError(f'{info.filename}: Datei ist zu groß.')
            total += len(content)
            if total > MAX_ZIP_TOTAL_BYTES:
                raise CamtError('ZIP ist entpackt zu groß.')
            files.append((info.filename, content))
    if not files:
        raise CamtError('Das ZIP enthält keine XML-Dateien.')
    return files


def parse_upload(filename: str, data: bytes) -> List[Tuple[str, BankStatement]]:
    """Upload (``.xml`` oder ``.zip``) lesen.

    Returns Liste von (Anzeigename, Kontoauszug). Der Anzeigename ergänzt bei
    ZIP den Namen der XML-Datei und bei mehreren Auszügen deren Nummer.
    Raises :class:`CamtError`, wenn nichts Lesbares enthalten ist.
    """
    if filename.lower().endswith('.zip'):
        sources = [(f'{filename}/{n}', c) for n, c in _read_zip(data)]
    else:
        sources = [(filename, data)]
    out: List[Tuple[str, BankStatement]] = []
    for name, content in sources:
        statements = parse_xml(content)
        for idx, st in enumerate(statements, 1):
            label = name if len(statements) == 1 else f'{name} (Auszug {idx})'
            out.append((label, st))
    return out
