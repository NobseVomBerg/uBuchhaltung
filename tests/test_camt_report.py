# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Kontobericht camt.052 neben dem Kontoauszug camt.053 (``importers/camt.py``, ``CONTAINERS``).

Beide Nachrichten tragen dieselben Umsätze, Salden und Kontoangaben; sie unterscheiden sich im Rahmen: ``BkToCstmrStmt``/``Stmt`` beim
Auszug, ``BkToCstmrAcctRpt``/``Rpt`` beim Bericht. Die Tests halten fest:

* ein Bericht wird wie ein Auszug gelesen (Umsätze, Vorzeichen, Valuta, Bankreferenz, Befunde ``balance``, ``skipped_status``,
  ``no_balance``, ``foreign_currency``); ein Zwischensaldo gilt nie als Anfangs- oder Schlusssaldo;
* dasselbe Konto mit denselben Umsätzen als Auszug und als Bericht gibt feldgleiche Umsätze;
* die Fehlertexte für ein Dokument ohne Rahmen, einen Rahmen ohne Auszug bzw. Bericht und eine falsche Wurzel;
* die Schutzregeln bleiben (DTD/Entity, Beträge ab 10^12), im ZIP und im Upload-Weg wird der Bericht wie ein Auszug eingereiht;
* der Hinweis der Upload-Fläche nennt CAMT.052.

Alle Namen, Nummern, IBANs und Beträge sind erfundene Testwerte; ein „heute“ steht nie da.
"""
import io
import zipfile
from datetime import datetime
from decimal import Decimal

import pytest

from importers.camt import CamtError, parse_upload, parse_xml
from server.pages_transactions import PageTransactions
from tests.test_import_upload_http import _upload, giro   # noqa: F401  (``giro`` ist die Fixture)

OWN_IBAN = "DE89370400440532013000"
STATEMENT = ("BkToCstmrStmt", "Stmt", "camt.053.001.08")
REPORT = ("BkToCstmrAcctRpt", "Rpt", "camt.052.001.08")
FIELDS = ("amount", "date", "value_date", "recipient", "reference", "bank_ref", "end_to_end_id", "mandate_ref",
          "creditor_id", "foreign_iban")


def _entry(amount, sign, day, ref, name, text, status="BOOK", partner_iban="DE02200505501015871393"):
    """Ein Umsatz mit Buchungstag, Valuta, Bankreferenz, Gegenpartei, Referenzen und Verwendungszweck."""
    party = "Dbtr" if sign == "CRDT" else "Cdtr"
    account = "DbtrAcct" if sign == "CRDT" else "CdtrAcct"
    return (f'<Ntry><Amt Ccy="EUR">{amount}</Amt><CdtDbtInd>{sign}</CdtDbtInd><Sts><Cd>{status}</Cd></Sts>'
            f'<BookgDt><Dt>{day}</Dt></BookgDt><ValDt><Dt>{day}</Dt></ValDt><AcctSvcrRef>{ref}</AcctSvcrRef>'
            f'<BkTxCd><Domn><Cd>PMNT</Cd></Domn></BkTxCd><NtryDtls><TxDtls>'
            f'<Refs><EndToEndId>E2E-{ref}</EndToEndId><MndtId>MANDAT-{ref}</MndtId></Refs>'
            f'<RltdPties><{party}><Pty><Nm>{name}</Nm><Id><PrvtId><Othr><Id>DE98ZZZ09999999999</Id>'
            f'<SchmeNm><Prtry>SEPA</Prtry></SchmeNm></Othr></PrvtId></Id></Pty></{party}>'
            f'<{account}><Id><IBAN>{partner_iban}</IBAN></Id></{account}></RltdPties>'
            f'<RmtInf><Ustrd>{text}</Ustrd></RmtInf></TxDtls></NtryDtls><AddtlNtryInf>{text}</AddtlNtryInf></Ntry>')


# Zwei Belastungen (−50,00 und −20,50) und eine Gutschrift (+100,00): Saldo 1000,00 → 1029,50
ENTRIES = [
    _entry("50.00", "DBIT", "2026-03-05", "BANK-1", "Lieferant Muster AG", "Rechnung L-1"),
    _entry("20.50", "DBIT", "2026-03-06", "BANK-2", "Papier Peters", "Rechnung L-2"),
    _entry("100.00", "CRDT", "2026-03-07", "BANK-3", "Beispiel Kunde GmbH", "Rechnung R26001"),
]


def _balance(code, amount, sign="CRDT", day="2026-03-01", currency="EUR"):
    return (f'<Bal><Tp><CdOrPrtry><Cd>{code}</Cd></CdOrPrtry></Tp><Amt Ccy="{currency}">{amount}</Amt>'
            f'<CdtDbtInd>{sign}</CdtDbtInd><Dt><Dt>{day}</Dt></Dt></Bal>')


def _part(frame, entries=ENTRIES, balances=None, currency="EUR", iban=OWN_IBAN):
    """Ein ``Rpt`` bzw. ``Stmt`` (je nach Rahmen) mit Konto, Salden und Umsätzen; ohne ``FrToDt``."""
    _container, name, _version = frame
    balances = [_balance("OPBD", "1000.00"), _balance("CLBD", "1029.50", day="2026-03-31")] if balances is None else balances
    return (f'<{name}><Id>P1</Id><ElctrncSeqNb>1</ElctrncSeqNb><CreDtTm>2026-03-31T08:00:00</CreDtTm>'
            f'<Acct><Id><IBAN>{iban}</IBAN></Id><Ccy>{currency}</Ccy><Ownr><Nm>Erfundene Firma</Nm></Ownr>'
            f'<Svcr><FinInstnId><BICFI>TESTDEFFXXX</BICFI></FinInstnId></Svcr></Acct>'
            f'{"".join(balances)}{"".join(entries)}</{name}>')


def _document(*parts, frame=REPORT):
    container, _name, version = frame
    return (f'<?xml version="1.0" encoding="UTF-8"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:{version}">'
            f'<{container}><GrpHdr><MsgId>MSG1</MsgId><CreDtTm>2026-03-31T08:00:00</CreDtTm></GrpHdr>'
            f'{"".join(parts)}</{container}></Document>').encode("utf-8")


def _report(**kwargs):
    return _document(_part(REPORT, **kwargs))


def _one(data):
    (statement,) = parse_xml(data)
    return statement


# ══ Der Bericht wird gelesen ═════════════════════════════════════════════════

def test_a_booked_report_is_read_like_a_statement():
    st = _one(_report())
    assert st.bank_code == "CAMT" and st.iban == OWN_IBAN and st.currency == "EUR"
    assert st.warnings == []
    assert st.document_date == datetime(2026, 3, 31)
    assert [(t.date, t.amount) for t in st.transactions] == [("2026-03-05", -50.0), ("2026-03-06", -20.5), ("2026-03-07", 100.0)]
    assert [t.value_date for t in st.transactions] == ["2026-03-05", "2026-03-06", "2026-03-07"]
    assert [t.bank_ref for t in st.transactions] == ["BANK-1", "BANK-2", "BANK-3"]


def test_the_amounts_of_a_report_are_exact_decimals():
    entries = [_entry("0.10", "DBIT", "2026-03-05", "B-1", "Papier Peters", "Probe")]
    st = _one(_report(entries=entries, balances=[_balance("OPBD", "500.00"), _balance("CLBD", "499.90")]))
    assert st.transactions[0].amount == -0.1 and st.warnings == []


def test_a_closing_balance_off_by_a_cent_is_flagged():
    st = _one(_report(balances=[_balance("OPBD", "1000.00"), _balance("CLBD", "1029.51")]))
    assert "balance" in st.warnings and len(st.transactions) == 3


def test_a_pending_entry_is_skipped_and_flagged():
    pending = _entry("999.00", "DBIT", "2026-03-08", "BANK-9", "Papier Peters", "Offen", status="PDNG")
    st = _one(_report(entries=ENTRIES + [pending]))
    assert [t.bank_ref for t in st.transactions] == ["BANK-1", "BANK-2", "BANK-3"]
    assert "skipped_status" in st.warnings and "balance" not in st.warnings


def test_intermediate_balances_are_no_opening_or_closing_balance():
    st = _one(_report(balances=[_balance("ITBD", "1000.00"), _balance("ITAV", "1029.50")]))
    assert "no_balance" in st.warnings and "balance" not in st.warnings
    assert len(st.transactions) == 3


def test_a_report_in_a_foreign_currency_yields_nothing():
    entries = [e.replace('Ccy="EUR"', 'Ccy="USD"') for e in ENTRIES]
    balances = [_balance("OPBD", "1000.00", currency="USD"), _balance("CLBD", "1029.50", currency="USD")]
    st = _one(_report(entries=entries, balances=balances, currency="USD"))
    assert st.transactions == [] and st.warnings == ["foreign_currency"]


def test_two_reports_in_one_document_give_two_statements():
    other = "DE02200505501015871393"
    sts = parse_xml(_document(_part(REPORT), _part(REPORT, iban=other)))
    assert [s.iban for s in sts] == [OWN_IBAN, other]


def test_statement_and_report_with_the_same_content_give_the_same_transactions():
    """Beide Rahmen liest derselbe Code: Jedes Feld jedes Umsatzes ist gleich."""
    from_statement = _one(_document(_part(STATEMENT), frame=STATEMENT))
    from_report = _one(_document(_part(REPORT), frame=REPORT))
    assert len(from_report.transactions) == 3
    for a, b in zip(from_statement.transactions, from_report.transactions):
        assert [getattr(a, f) for f in FIELDS] == [getattr(b, f) for f in FIELDS]
    assert from_statement.transactions[0].end_to_end_id == "E2E-BANK-1"
    assert from_statement.warnings == from_report.warnings and from_statement.iban == from_report.iban


# ══ Fehler ═══════════════════════════════════════════════════════════════════

def test_a_document_with_neither_frame_is_rejected():
    xml = b'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.054.001.08"><BkToCstmrDbtCdtNtfctn/></Document>'
    with pytest.raises(CamtError) as error:
        parse_xml(xml)
    assert str(error.value) == ("Kein CAMT-Kontoauszug (camt.053) und kein CAMT-Kontobericht (camt.052): "
                                "BkToCstmrStmt bzw. BkToCstmrAcctRpt fehlt.")


def test_a_report_frame_without_a_report_is_rejected():
    with pytest.raises(CamtError) as error:
        parse_xml(b"<Document><BkToCstmrAcctRpt><GrpHdr/></BkToCstmrAcctRpt></Document>")
    assert str(error.value) == "Die Datei enthält keinen Kontoauszug und keinen Kontobericht."


def test_a_root_that_is_no_document_is_rejected():
    with pytest.raises(CamtError) as error:
        parse_xml(b"<root><BkToCstmrAcctRpt><Rpt/></BkToCstmrAcctRpt></root>")
    assert str(error.value) == "Kein CAMT-Dokument (Wurzelelement fehlt)."


# ══ Die Schutzregeln gelten auch für den Bericht ═════════════════════════════

def test_dtd_and_entities_are_rejected_in_a_report():
    xml = ('<?xml version="1.0"?><!DOCTYPE Document [<!ENTITY x "boom">]>'
           '<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.052.001.02"><BkToCstmrAcctRpt><Rpt><Id>&x;</Id></Rpt>'
           '</BkToCstmrAcctRpt></Document>').encode()
    with pytest.raises(CamtError):
        parse_xml(xml)


def test_an_absurd_amount_acts_in_a_report_as_in_a_statement():
    entries = [_entry("1000000000000.00", "CRDT", "2026-03-05", "B-1", "Papier Peters", "Riesig")]
    balances = [_balance("OPBD", "100.00"), _balance("CLBD", "100.00")]
    report = _one(_document(_part(REPORT, entries, balances)))
    statement = _one(_document(_part(STATEMENT, entries, balances), frame=STATEMENT))
    assert report.transactions == [] and "bad_entry" in report.warnings
    assert (report.transactions, report.warnings) == (statement.transactions, statement.warnings)


# ══ ZIP, Upload, Seite ═══════════════════════════════════════════════════════

def _zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def test_a_zip_with_a_statement_and_a_report_gives_two_entries_with_their_file_names():
    data = _zip([("auszug.xml", _document(_part(STATEMENT), frame=STATEMENT)), ("bericht.xml", _report())])
    parsed = parse_upload("tag.zip", data)
    assert [label for label, _st in parsed] == ["tag.zip/auszug.xml", "tag.zip/bericht.xml"]
    assert all(len(st.transactions) == 3 for _label, st in parsed)


def test_the_upload_lines_up_a_report_like_a_statement(server_port, giro):
    (file,) = _upload(server_port, giro, ("bericht.xml", _report()))["files"]
    assert file["status"] == "ok" and file["total"] == 3 and file["new_count"] == 3
    assert file["filename"] == "bericht.xml" and not file.get("error")


def test_the_upload_area_names_camt_052(tmp_db):
    page = PageTransactions(tmp_db, date_from="2026-01-01", date_to="2026-12-31")
    assert "PDF, CAMT.053 oder CAMT.052 (XML/ZIP) oder CSV (Umsatzliste der DKB)" in page


# ══ Status, Zwischensalden neben echten Salden, mehrere Rahmen ═══════════════

def _with_status(entry, status_xml):
    """Derselbe Umsatz mit einer anderen Statusangabe (``status_xml`` ersetzt das ganze ``Sts``-Element, leer = keines)."""
    return entry.replace("<Sts><Cd>BOOK</Cd></Sts>", status_xml)


STATUS_FORMS = [
    ("<Sts>PDNG</Sts>", False), ("<Sts>INFO</Sts>", False), ("<Sts><Cd>FUTR</Cd></Sts>", False), ("<Sts><Prtry>PDNG</Prtry></Sts>", False),
    ("<Sts/>", False), ("", False), ("<Sts>BOOK</Sts>", True), ("<Sts><Cd>BOOK</Cd></Sts>", True), ("<Sts><Prtry>BOOK</Prtry></Sts>", True),
]


@pytest.mark.parametrize("status_xml, booked", STATUS_FORMS, ids=[form or "ohne" for form, _booked in STATUS_FORMS])
def test_in_a_report_only_an_explicit_book_counts_as_booked(status_xml, booked):
    """Im Bericht zählt ein Umsatz nur mit ausdrücklichem ``BOOK`` – in jeder der drei Schreibweisen des Status. Ohne Angabe oder mit einem
    anderen Wert wird er übergangen und gemeldet; die Salden gehen hier mit den beiden übrigen Umsätzen auf."""
    third = _with_status(_entry("999.00", "DBIT", "2026-03-08", "BANK-9", "Papier Peters", "Probe"), status_xml)
    closing = "0.50" if booked else "999.50"           # 1000,00 − 50,00 − 20,50 + 70,00 (− 999,00)
    entries = ENTRIES[:2] + [_entry("70.00", "CRDT", "2026-03-07", "BANK-3", "Beispiel Kunde GmbH", "Rechnung R26001"), third]
    st = _one(_report(entries=entries, balances=[_balance("OPBD", "1000.00"), _balance("CLBD", closing)]))
    assert ("BANK-9" in [t.bank_ref for t in st.transactions]) is booked
    assert ("skipped_status" in st.warnings) is (not booked)
    assert "balance" not in st.warnings


@pytest.mark.parametrize("status_xml, booked", [("", True), ("<Sts/>", True), ("<Sts><Prtry>PDNG</Prtry></Sts>", False), ("<Sts>PDNG</Sts>", False)],
                         ids=["ohne", "leer", "prtry-pdng", "text-pdng"])
def test_in_a_statement_an_entry_without_a_status_counts_as_booked(status_xml, booked):
    """Im Kontoauszug gilt ein Umsatz ohne Statusangabe als gebucht (ein Auszug trägt nur gebuchte Umsätze); ein ausdrücklich anderer Status
    wird auch dort übergangen – in jeder Schreibweise."""
    third = _with_status(_entry("999.00", "DBIT", "2026-03-08", "BANK-9", "Papier Peters", "Probe"), status_xml)
    st = _one(_document(_part(STATEMENT, entries=ENTRIES + [third], balances=[]), frame=STATEMENT))
    assert ("BANK-9" in [t.bank_ref for t in st.transactions]) is booked
    assert ("skipped_status" in st.warnings) is (not booked)


@pytest.mark.parametrize("codes", [("OPBD", "ITBD"), ("PRCD", "ITBD"), ("ITBD", "CLBD"), ("OPAV", "CLAV")], ids="-".join)
def test_an_intermediate_balance_next_to_one_real_balance_is_not_checked(codes):
    """Ein Zwischensaldo ersetzt weder den Anfangs- noch den Schlusssaldo: Fehlt einer der beiden echten, steht ``no_balance`` – auch wenn der
    Zwischensaldo rechnerisch passte oder nicht passte."""
    for second_amount in ("1029.50", "5.00"):
        st = _one(_report(balances=[_balance(codes[0], "1000.00"), _balance(codes[1], second_amount)]))
        assert "no_balance" in st.warnings and "balance" not in st.warnings and len(st.transactions) == 3


def _frames(*frames_xml):
    return ('<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.052.001.08">' + "".join(frames_xml) + "</Document>").encode("utf-8")


def _frame(frame, *parts):
    return f"<{frame[0]}><GrpHdr><MsgId>MSG1</MsgId></GrpHdr>{''.join(parts)}</{frame[0]}>"


@pytest.mark.parametrize("document", [
    _frames(_frame(STATEMENT, _part(STATEMENT)), _frame(REPORT, _part(REPORT))),
    _frames(_frame(REPORT, _part(REPORT)), _frame(STATEMENT, _part(STATEMENT))),
    _frames(_frame(REPORT, _part(REPORT)), _frame(REPORT, _part(REPORT))),
    _frames(_frame(REPORT, _part(REPORT), _part(STATEMENT))),
    _frames(_frame(STATEMENT, _part(STATEMENT), _part(REPORT))),
], ids=["auszug+bericht", "bericht+auszug", "zwei-berichtsrahmen", "auszug-im-berichtsrahmen", "bericht-im-auszugsrahmen"])
def test_a_document_with_more_than_one_frame_is_rejected(document):
    """Kein Teil der Umsätze fällt still weg: Trägt ein Dokument mehr als einen Rahmen oder Auszüge der anderen Art im Rahmen, wird es abgelehnt."""
    with pytest.raises(CamtError) as error:
        parse_xml(document)
    assert str(error.value) == "Das CAMT-Dokument trägt mehr als einen Rahmen für Kontoauszüge bzw. Kontoberichte – nicht gelesen."
