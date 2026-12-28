# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Kontoauszug-Import über HTTP und die Vorschau-Seite (2.0.6).

* Upload zweier überlappender CAMT-Dateien über ``/upload_receipts``: die Vorschau-Antwort nennt je
  Umsatz ``dup_source`` ("db" | "upload") und ``text_differs``, je Datei ``dup_upload_count`` und
  ``dup_upload_differs_count``.
* ``/confirm_transactions`` ohne ``file_index`` („Alle importieren“) legt nichts doppelt an und nennt
  ``skipped_upload``/``skipped_invalid``; mit ``file_index`` nacheinander kommt dasselbe heraus.
* Die Seite enthält die Texte für Duplikate aus anderer Datei und unvollständige Umsätze, und die Karte einer
  Datei ist ein eigenes Element mit allem, was zu ihr gehört (Tabelle der Auffälligen, Einzelbuchungen,
  Import-Knopf): Nach dem Einzelimport bleibt nichts von ihr stehen.
* Die Vorschau besteht aus Knoten (``createElement``/``textContent``), nie aus Markup: Dateiname, Empfänger,
  Zweck und Befunde mit Markup stehen als Text im Baum.

Das JavaScript der Seite läuft in Node (``vm``, ohne Browser) gegen das kleine DOM aus ``tests/js_dom.py``:
``renderPreview``/``renderCard`` bauen den Baum (``innerHTML`` liest ihn als HTML), ``importAll``/``importBeleg``
liefern die Meldungen – gegen Stubs für ``fetch`` und ``appMsg``. Ohne Node laufen nur die statischen Prüfungen.

Zugangsdaten, Namen und Beträge sind erfunden; die IBAN ist die erlaubte Test-IBAN.
"""
import json
import re
import shutil
import subprocess
import uuid
from decimal import Decimal
from html.parser import HTMLParser

import pytest

from server.import_preview import build_import_preview, match_account
from server.pages_transactions import PageTransactions
from tests.http_client import own_origin, post, send
from tests.js_dom import MINI_DOM_JS
from tests.test_confirm_import import (IBAN_A, _txn,  # noqa: F401
                                       db_two_accounts)

OWN_IBAN = "DE89370400440532013000"
NODE = shutil.which("node")
NO_NODE = pytest.mark.skipif(NODE is None, reason="Node.js nicht installiert – die statischen "
                                                  "Prüfungen derselben Datei decken das Wichtigste ab")

E1 = ("119.00", "CRDT", "2026-03-05", "Rechnung R26001")
E1_OTHER_TEXT = ("119.00", "CRDT", "2026-03-05", "Ganz anderer Verwendungszweck")
E2 = ("23.45", "DBIT", "2026-03-10", "Bueromaterial")


# ── CAMT-Dateien und Anfragen ────────────────────────────────────────────────

def _camt(statement_id, entries):
    """Minimaler CAMT.053-Auszug (Aufbau wie ``tests/fixtures/camt``) mit gebuchten Umsätzen
    ``(Betrag, CRDT|DBIT, Datum, Verwendungszweck)``; der Schlusssaldo stimmt."""
    opening = Decimal("1000.00")
    closing = opening + sum((Decimal(amount) if sign == "CRDT" else -Decimal(amount)
                             for amount, sign, _date, _text in entries), Decimal(0))
    body = "".join(
        f'<Ntry><Amt Ccy="EUR">{amount}</Amt><CdtDbtInd>{sign}</CdtDbtInd><Sts>BOOK</Sts>'
        f'<BookgDt><Dt>{date}</Dt></BookgDt><ValDt><Dt>{date}</Dt></ValDt><NtryDtls><TxDtls>'
        f'<RltdPties><Dbtr><Nm>Beispiel Kunde GmbH</Nm></Dbtr></RltdPties>'
        f'<RmtInf><Ustrd>{text}</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry>\n'
        for amount, sign, date, text in entries)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02">\n<BkToCstmrStmt>\n'
        '<GrpHdr><MsgId>MSG1</MsgId><CreDtTm>2026-03-31T08:00:00</CreDtTm></GrpHdr>\n'
        f'<Stmt><Id>{statement_id}</Id><CreDtTm>2026-03-31T08:00:00</CreDtTm>'
        f'<Acct><Id><IBAN>{OWN_IBAN}</IBAN></Id></Acct>\n'
        '<Bal><Tp><CdOrPrtry><Cd>OPBD</Cd></CdOrPrtry></Tp><Amt Ccy="EUR">'
        f'{opening}</Amt><CdtDbtInd>CRDT</CdtDbtInd><Dt><Dt>2026-03-01</Dt></Dt></Bal>\n'
        '<Bal><Tp><CdOrPrtry><Cd>CLBD</Cd></CdOrPrtry></Tp><Amt Ccy="EUR">'
        f'{closing}</Amt><CdtDbtInd>CRDT</CdtDbtInd><Dt><Dt>2026-03-31</Dt></Dt></Bal>\n'
        f'{body}</Stmt>\n</BkToCstmrStmt>\n</Document>\n').encode("utf-8")


def _multipart(files):
    boundary = "GRENZE" + uuid.uuid4().hex
    body = b""
    for name, content in files:
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="files"; '
                 f'filename="{name}"\r\nContent-Type: text/xml\r\n\r\n').encode() + content + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return f"multipart/form-data; boundary={boundary}", body


@pytest.fixture
def giro(server_port, auto_login):
    """Der Server läuft für den automatisch angemeldeten Administrator, dessen Datenbank das
    Bankkonto zur IBAN der CAMT-Dateien hat."""
    auto_login.db.insert_account("Giro", "Owner", OWN_IBAN, "TESTDEFF", "Testbank", skr_account=1800)
    return auto_login


def _upload(port, login, *files):
    content_type, body = _multipart(files)
    response = send(port, "POST", "/upload_receipts",
                    {"Origin": own_origin(port), "X-CSRF-Token": login.csrf,
                     "Content-Type": content_type}, body)
    assert response.status == 200, response.text
    data = json.loads(response.text)
    assert data["import_id"] and not data["other_files"], data
    return data


def _confirm(port, login, import_id, file_index=None):
    form = {"import_id": import_id}
    if file_index is not None:
        form["file_index"] = str(file_index)
    response = post(port, "/confirm_transactions", headers={"Origin": own_origin(port)},
                    form=form, csrf=login.csrf)
    assert response.status == 200, response.text
    data = json.loads(response.text)
    assert data["ok"], data
    return data


def _bookings(login):
    conn = login.db._get_connection()
    try:
        return sorted(conn.execute("SELECT DateBooking, Amount FROM Bookings"
                                   " WHERE BookingType = 'bank'").fetchall())
    finally:
        conn.close()


DAY = ("tagesauszug.xml", _camt("S1", [E1]))
MONTH = ("monatsauszug.xml", _camt("S2", [E1, E2]))
MONTH_OTHER_TEXT = ("monatsauszug.xml", _camt("S2", [E1_OTHER_TEXT, E2]))
BOOKED = [("2026-03-05", 1190000), ("2026-03-10", -234500)]


# ── Upload und Vorschau ──────────────────────────────────────────────────────

def test_upload_of_overlapping_camt_files_marks_upload_duplicates(server_port, giro):
    """Tagesauszug (x1) und Monatsauszug (x1, x2): die Vorschau sagt bei der zweiten Datei, dass der
    Umsatz schon in einer anderen Datei dieses Uploads steckt – nicht im Bestand."""
    data = _upload(server_port, giro, DAY, MONTH)
    first, second = data["files"]

    assert (first["total"], first["new_count"], first["dup_count"], first["dup_upload_count"],
            first["dup_upload_differs_count"]) == (1, 1, 0, 0, 0)
    assert (second["total"], second["new_count"], second["dup_count"], second["dup_upload_count"],
            second["dup_upload_differs_count"]) == (2, 1, 1, 1, 0)
    assert [t["dup_source"] for t in first["transactions"]] == [None]
    assert [t["dup_source"] for t in second["transactions"]] == ["upload", None]
    assert [t["text_differs"] for t in second["transactions"]] == [False, False]
    assert [t["dup"] for t in second["transactions"]] == [True, False]
    assert second["status"] == "warn" and second["account_name"] == "Giro"
    assert _bookings(giro) == []                              # die Vorschau schreibt nichts


def test_preview_flags_an_overlapping_transaction_with_another_text(server_port, giro):
    """Derselbe Umsatz mit anderem Verwendungszweck in der zweiten Datei: „Text weicht ab“."""
    first, second = _upload(server_port, giro, DAY, MONTH_OTHER_TEXT)["files"]
    assert second["transactions"][0]["dup_source"] == "upload"
    assert [t["text_differs"] for t in second["transactions"]] == [True, False]
    assert (second["dup_upload_count"], second["dup_upload_differs_count"]) == (1, 1)
    assert first["dup_upload_differs_count"] == 0


def test_same_camt_file_twice_in_one_upload(server_port, giro):
    first, second = _upload(server_port, giro, MONTH, ("kopie.xml", MONTH[1]))["files"]
    assert (first["new_count"], first["dup_count"]) == (2, 0)
    assert (second["new_count"], second["dup_count"], second["dup_upload_count"]) == (0, 2, 2)
    assert [t["dup_source"] for t in second["transactions"]] == ["upload", "upload"]


# ── Bestätigen ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["all", "single"])
def test_confirm_imports_each_transaction_once(server_port, giro, mode):
    """Ohne ``file_index`` („Alle importieren“) und mit ``file_index`` nacheinander: dieselben zwei
    Buchungen, nichts doppelt. ``skipped_upload`` kennt nur der Lauf über alle Dateien."""
    data = _upload(server_port, giro, DAY, MONTH)
    if mode == "all":
        answer = _confirm(server_port, giro, data["import_id"])
        results, done = answer["results"], answer["all_done"]
        assert done is True
    else:
        answers = [_confirm(server_port, giro, data["import_id"], index) for index in (0, 1)]
        assert [a["all_done"] for a in answers] == [False, True]
        results = [a["results"][0] for a in answers]

    assert [(r["inserted"], r["skipped"], r["skipped_invalid"]) for r in results] == [
        (1, 0, 0), (1, 1, 0)]
    assert [r["skipped_upload"] for r in results] == ([0, 1] if mode == "all" else [0, 0])
    assert all(r["account_found"] and r["error"] is None for r in results)
    assert _bookings(giro) == BOOKED


def test_a_second_identical_upload_inserts_nothing(server_port, giro):
    """Wer denselben Upload noch einmal schickt, sieht alles als Duplikat aus dem Bestand – und der
    Import legt nichts an."""
    _confirm(server_port, giro, _upload(server_port, giro, DAY, MONTH)["import_id"])
    assert _bookings(giro) == BOOKED

    again = _upload(server_port, giro, DAY, MONTH)
    first, second = again["files"]
    assert (first["new_count"], first["dup_count"], first["dup_upload_count"]) == (0, 1, 0)
    assert (second["new_count"], second["dup_count"], second["dup_upload_count"]) == (0, 2, 0)
    assert [t["dup_source"] for t in second["transactions"]] == ["db", "db"]

    results = _confirm(server_port, giro, again["import_id"])["results"]
    assert [(r["inserted"], r["skipped"], r["skipped_upload"]) for r in results] == [
        (0, 1, 0), (0, 2, 0)]
    assert _bookings(giro) == BOOKED


def test_confirm_leaves_the_text_of_the_first_file(server_port, giro):
    """Der Hinweis „Text weicht ab“ ändert den Import nicht: Maximum über die Dateien, der Text der
    ersten Datei bleibt."""
    data = _upload(server_port, giro, DAY, MONTH_OTHER_TEXT)
    results = _confirm(server_port, giro, data["import_id"])["results"]
    assert [(r["inserted"], r["skipped"], r["text_updated"]) for r in results] == [
        (1, 0, 0), (1, 1, 0)]
    conn = giro.db._get_connection()
    try:
        texts = sorted(row[0] for row in conn.execute(
            "SELECT Text FROM Bookings WHERE BookingType = 'bank'"))
    finally:
        conn.close()
    assert texts == ["Bueromaterial", "Rechnung R26001"]


# ── Die Seite: Texte ─────────────────────────────────────────────────────────

def _page_script(db):
    """Das Skript der Transaktionsseite, das Vorschau und Import steuert."""
    page = PageTransactions(db, date_from="2026-01-01", date_to="2026-12-31")
    (script,) = [s for s in re.findall(r"<script>(.*?)</script>", page, re.S)
                 if "function renderCard(" in s]
    return script


def _preview_source(db):
    """Vorschau-Teil des Skripts: ab ``currentImportId`` bis vor das Bearbeitungsformular. Er
    enthält nur Definitionen (und Hörer), lässt sich also ohne Seite ausführen."""
    script = _page_script(db)
    return script[script.index("let currentImportId = null;"):script.index("function openEditForm(")]


def test_page_contains_the_texts_for_upload_duplicates_and_incomplete_rows(tmp_db):
    script = _page_script(tmp_db)
    for text in ("bereits in anderer Datei dieses Uploads", "mit abweichendem Text",
                 "'in anderer Datei dieses Uploads'", "Text weicht ab, bitte prüfen",
                 "ohne Datum/Betrag – wird nicht importiert", "aus anderer Datei dieses Uploads",
                 "ohne Datum/Betrag nicht importiert"):
        assert text in script, text
    assert "f.dup_upload_differs_count" in script and "p.text_differs" in script
    assert "res.skipped_invalid" in script and "r.skipped_invalid" in script


def test_preview_script_sets_no_markup_with_data(tmp_db):
    """Von ``currentImportId`` bis vor ``refreshTable`` (Hochladen, Vorschau, Auswahl, Import, Verwerfen) setzt das
    Skript kein Markup: Die Karten entstehen mit ``createElement`` und ``textContent``, und keine Zeichenkette
    beginnt mit einem Tag. ``refreshTable`` und ``openEditForm`` tauschen Seitenteile aus einer Antwort des Servers
    aus und gehören nicht dazu."""
    script = _page_script(tmp_db)
    part = script[script.index("let currentImportId = null;"):script.index("function refreshTable()")]
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "Function("):
        assert forbidden not in part, forbidden
    assert "createElement(" in part and "textContent" in part and "replaceChildren(" in part
    assert not re.search(r"""['"`]<[A-Za-z/!]""", part)            # kein HTML aus Zeichenketten


# ── Die Seite: Baum und Meldungen im Skript (Node) ───────────────────────────

HARNESS = r"""
const vm = require('vm');
const fs = require('fs');
const [, , sourceFile, scenarioFile] = process.argv;
const scenario = JSON.parse(fs.readFileSync(scenarioFile, 'utf8'));
const messages = [], calls = [], out = {headers: [], asked: []};
const document = miniPage(['importPreview', 'uploadStatus']);
const preview = document.getElementById('importPreview');
const sandbox = {
  document,
  window: {location: {href: 'http://127.0.0.1/transactions'}},
  appMsg: (text, kind) => messages.push([text, kind]),
  // die Helfer des Seitenfußes (``pages.appUploadAttempt``/``appUploadReason``): eine feste Kennung, der Satz des Servers aus dem Szenario
  appUploadAttempt: () => 'ab'.repeat(16),
  appUploadReason: attempt => { out.asked.push(attempt); return Promise.resolve(scenario.reason || ''); },
  fetch: (url, init) => {
    calls.push({url, body: init && init.body ? String(init.body) : ''});
    out.headers.push(init && init.headers ? init.headers : {});
    if (url === '/upload_receipts') out.statusDuring = document.getElementById('uploadStatus').innerHTML;
    if (scenario.network_error) return Promise.reject(new Error('offline'));
    return Promise.resolve({json: () => Promise.resolve(scenario.response || {}), text: () => Promise.resolve('')});
  },
  DOMParser: class { parseFromString() { return {getElementById: () => null}; } },
  filterTransactions: () => {},                              // steht in einem anderen Skript der Seite
  FormData: class { append() {} },
  URLSearchParams, console,
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(sourceFile, 'utf8'), sandbox);

// Karten von Hand, mit dem Zustand des Szenarios (angehakt, gesperrt, Suchtext): dieselben Ids, Klassen und data-Felder, die renderCard
// schreibt – für die Läufe, die nur Auswahl und Import prüfen
function make(tag, attributes, children = []) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) if (value !== undefined) node.setAttribute(name, value);
  node.append(...children);
  return node;
}
function tick(kind, idx, row) {
  const box = make('input', {type: 'checkbox', class: kind, 'data-idx': idx, 'data-i': row.i});
  box.checked = !!row.checked;
  box.disabled = !!row.disabled;
  return box;
}
for (const [idx, spec] of Object.entries(scenario.cards || {})) {
  const rows = (spec.rows || []).map(row => make('tr', {class: 'selRow', 'data-hay': row.hay},
                                                  [make('td', {class: 'selCell'}, [tick('selBox', idx, row)])]));
  const forced = (spec.force || []).map(row => make('tr', {}, [make('td', {}, [make('label', {}, [tick('forceBox', idx, row)])])]));
  const button = {id: 'btnimp-' + idx, class: 'btnImportBeleg', 'data-idx': idx};
  for (const [name, value] of Object.entries(spec.data || {})) button['data-' + name] = value;
  preview.append(make('div', {id: 'beleg-' + idx}, [make('span', {id: 'selcount-' + idx}), make('button', button),
                                                     make('div', {id: 'det-' + idx}, [make('table', {}, rows.concat(forced))])]));
}
const nodes = () => [...document.body.descendants()];
const idsOf = () => nodes().map(node => node.id).filter(Boolean);

(async () => {
  if (scenario.preview) {
    vm.runInContext('renderPreview(' + JSON.stringify(scenario.preview) + ')', sandbox);
    out.html = preview.innerHTML;
  }
  out.idsBefore = idsOf();
  out.start = Object.fromEntries(nodes().filter(node => /^det-/.test(node.id)).map(list => [list.id, list.style.display]));
  for (const step of [].concat(scenario.action || [])) {
    vm.runInContext(step, sandbox);
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  out.seen = {};
  for (const id of scenario.clicks || []) {                       // Klick auf den Umschalter, der auf die Liste zeigt
    document.fire('click', document.querySelectorAll('.btnToggleDet').find(button => button.dataset.target === id));
    (out.seen[id] = out.seen[id] || []).push(document.getElementById(id).style.display);
  }
  out.messages = messages;
  out.calls = calls;
  out.ids = idsOf();
  out.tags = tagNames(preview);
  out.status = document.getElementById('uploadStatus').innerHTML;
  out.cards = Object.fromEntries(Object.keys(scenario.cards || {}).map(idx => [idx,
    document.querySelectorAll('#det-' + idx + ' .selRow').map(row => {
      const box = row.querySelector('.selBox');
      return {i: box.dataset.i, checked: box.checked, disabled: box.disabled, hidden: row.classList.contains('selHidden')};
    })]));
  out.elements = Object.fromEntries(nodes().filter(node => /^(btnimp|selcount)-/.test(node.id))
                                           .map(node => [node.id, {text: node.textContent, disabled: node.disabled}]));
  console.log(JSON.stringify(out));
})();
"""


def _node(tmp_path, source, scenario):
    """Führt das Skript mit einem Szenario aus: ``preview`` (Vorschau-Daten, die ``renderPreview`` zeichnet) oder
    ``cards`` (von Hand gebaute Karten mit dem Zustand ihrer Kästchen), ``action`` (ein Aufruf oder eine Liste),
    ``clicks`` (Ids von Listen, deren Umschalter angeklickt wird) und ``response`` (die Antwort des Servers); ``network_error``
    lässt jede Anfrage scheitern, ``reason`` ist der Satz, den ``appUploadReason`` dann liefert.
    Ergebnis: ``html`` (die Vorschau nach dem Zeichnen), ``messages``, ``calls``, ``headers`` (die Köpfe jeder Anfrage), ``asked``
    (die Kennungen, nach denen ``appUploadReason`` gefragt hat), die Ids vor und nach dem Lauf, ``start``
    und ``seen`` (``style.display`` der Listen vor und nach jedem Klick), ``cards``, ``elements``, ``tags`` und der Statusbereich
    der Ablage (``statusDuring``: beim Senden eines Uploads, ``status``: am Ende)."""
    harness, script, data = (tmp_path / name for name in ("harness.js", "preview.js", "scenario.json"))
    harness.write_text(MINI_DOM_JS + HARNESS, encoding="utf-8")
    script.write_text(source, encoding="utf-8")
    data.write_text(json.dumps(scenario), encoding="utf-8")
    done = subprocess.run([NODE, str(harness), str(script), str(data)], capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


class Tree(HTMLParser):
    """Baut aus erzeugtem HTML einen Baum. Ein Endtag ohne passenden Starttag und ein nicht
    geschlossenes Element stehen in ``errors`` – so sieht man, ob eine Karte zu früh endet."""

    VOID = {"br", "hr", "img", "input", "meta", "link"}

    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.root = {"tag": "#root", "attrs": {}, "children": [], "text": ""}
        self.stack = [self.root]
        self.errors = []
        self.feed(text)
        self.close()
        if len(self.stack) > 1:
            self.errors.append("nicht geschlossen: " + ", ".join(n["tag"] for n in self.stack[1:]))

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag, "attrs": dict(attrs), "children": [], "text": ""}
        self.stack[-1]["children"].append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        if len(self.stack) > 1 and self.stack[-1]["tag"] == tag:
            self.stack.pop()
        else:
            self.errors.append(f"unerwartetes </{tag}>")

    def handle_data(self, data):
        self.stack[-1]["text"] += data


def _walk(node):
    yield node
    for child in node["children"]:
        yield from _walk(child)


def _text(node):
    return "".join(n["text"] for n in _walk(node))


def _buttons(card, css_class):
    return [n for n in _walk(card) if n["tag"] == "button" and css_class in n["attrs"].get("class", "")]


@pytest.fixture
def preview_data(db_two_accounts):
    """Vorschau eines Uploads mit allem, was eine Karte zeigen kann: ein unvollständiger Umsatz, ein
    Duplikat aus einer anderen Datei mit abweichendem und eines mit passendem Text, ein Duplikat aus
    dem Bestand und eine Datei ohne Konto."""
    db_two_accounts.insert_booking("2026-03-20", -3.0, account_id=_account(db_two_accounts),
                                   text="Bestand", booking_type="bank")
    incomplete = _txn(None, 5.0, "ohne Datum")

    def one_file(name, transactions, iban=IBAN_A):
        return {"filename": name, "bank_code": "CAMT", "iban": iban, "document_date": "2026-03-31",
                "transactions": transactions}

    files = [
        one_file("eins.xml", [_txn("2026-03-15", -9.99, "Musterabo"), incomplete]),
        one_file("zwei.xml", [_txn("2026-03-15", -9.99, "Musikabo"), _txn("2026-03-16", -5.0, "Neu")]),
        one_file("drei.xml", [_txn("2026-03-15", -9.99, "Musterabo Abo")]),
        one_file("vier.xml", [_txn("2026-03-01", -1.0, "Fremd")], iban="DE00000000000000000000"),
        one_file("fuenf.xml", [_txn("2026-03-20", -3.0, "Bestand")]),
    ]
    return build_import_preview(db_two_accounts, {"files": files})


def _account(db):
    return match_account(db.fetch_accounts(), IBAN_A)[0]


@NO_NODE
def test_preview_html_keeps_every_card_closed_and_its_import_button_inside(tmp_path, db_two_accounts,
                                                                           preview_data):
    """Das HTML von ``renderPreview`` hat gleich viele öffnende und schließende Elemente; jede Karte
    ist ein eigenes Element unterhalb der Vorschau und enthält ihren Import-Knopf – so verschwindet
    er mit der Karte nach dem Einzelimport."""
    out = _node(tmp_path, _preview_source(db_two_accounts), {"preview": {
        "files": preview_data["files"], "other_files": []}})
    tree = Tree(out["html"])
    assert tree.errors == []

    cards = [n for n in tree.root["children"] if n["attrs"].get("id", "").startswith("beleg-")]
    assert [c["attrs"]["id"] for c in cards] == [f"beleg-{i}" for i in range(5)]
    # nichts steht neben den Karten außer der Kopfzeile mit „Alle importieren“ / „Verwerfen“
    others = [n for n in tree.root["children"] if n not in cards]
    assert len(others) == 1 and _buttons(others[0], "btnImportAll") and _buttons(others[0], "btnDismiss")

    for index, card in enumerate(cards):
        imports = _buttons(card, "btnImportBeleg")
        if index == 3:                                            # Datei ohne Konto
            assert imports == [] and "Import nicht möglich" in _text(card)
        else:
            assert [b["attrs"]["data-idx"] for b in imports] == [str(index)]
        assert len(_buttons(card, "btnToggleDet")) == 1
        assert any(n["attrs"].get("id") == f"det-{index}" for n in _walk(card))   # Einzelbuchungen


@NO_NODE
def test_the_problem_table_lies_in_the_card_and_the_import_button_comes_after_it(tmp_path, db_two_accounts,
                                                                                preview_data):
    """Die Tabelle „Auffällige Buchungen“ ist ein Kind der Karte und enthält nur sich selbst; die
    Einzelbuchungen stehen in ihrer eigenen Liste dahinter, und der Import-Knopf folgt beiden – er gehört
    zur Karte und verschwindet mit ihr."""
    out = _node(tmp_path, _preview_source(db_two_accounts), {"preview": {
        "files": preview_data["files"], "other_files": []}})
    (card,) = [n for n in Tree(out["html"]).root["children"] if n["attrs"].get("id") == "beleg-0"]
    parts = card["children"]

    note = next(i for i, n in enumerate(parts) if "Auffällige Buchungen" in _text(n))
    problems = parts[note + 1]
    assert problems["tag"] == "table" and "ohne Datum/Betrag – wird nicht importiert" in _text(problems)

    toggle = next(i for i, n in enumerate(parts) if _buttons(n, "btnToggleDet") == [n])
    listing = parts[toggle + 1]
    assert toggle > note + 1 and listing["attrs"]["id"] == "det-0"           # Umschalter und Liste folgen der Tabelle
    assert len([n for n in _walk(listing) if n["tag"] == "table"]) == 1     # nur die Tabelle der Einzelbuchungen
    assert not [n for n in _walk(listing) if n is problems]                 # die Auffälligen stehen nicht darin

    imports = [i for i, n in enumerate(parts) if _buttons(n, "btnImportBeleg")]
    assert len(imports) == 1 and imports[0] > toggle + 1                    # der Knopf kommt danach, in derselben Karte


@NO_NODE
def test_card_texts_name_where_a_duplicate_comes_from(tmp_path, db_two_accounts, preview_data):
    out = _node(tmp_path, _preview_source(db_two_accounts), {"preview": {
        "files": preview_data["files"], "other_files": []}})
    cards = [n for n in Tree(out["html"]).root["children"]
             if n["attrs"].get("id", "").startswith("beleg-")]
    texts = [re.sub(r"\s+", " ", _text(c)) for c in cards]

    assert "2 erkannt · 1 neu · 0 mögliche Duplikate" in texts[0]
    assert "(davon" not in texts[0]
    assert "ohne Datum/Betrag – wird nicht importiert" in texts[0]
    assert "2 erkannt · 1 neu · 1 mögliche Duplikate (davon 1 bereits in anderer Datei dieses Uploads, " \
           "davon 1 mit abweichendem Text)" in texts[1]
    assert "in anderer Datei dieses Uploads – Text weicht ab, bitte prüfen" in texts[1]
    assert "1 mögliche Duplikate (davon 1 bereits in anderer Datei dieses Uploads)" in texts[2]
    assert "mit abweichendem Text" not in texts[2] and "Text weicht ab" not in texts[2]
    assert "in anderer Datei dieses Uploads" in texts[2]
    assert "Duplikat" in texts[4] and "in anderer Datei" not in texts[4]
    assert "(davon" not in texts[4]


@NO_NODE
def test_card_marks_upload_duplicates_in_the_row_not_only_in_the_counter(tmp_path, db_two_accounts,
                                                                         preview_data):
    out = _node(tmp_path, _preview_source(db_two_accounts), {"preview": {
        "files": preview_data["files"], "other_files": []}})
    tree = Tree(out["html"])
    rows = [n for n in _walk(tree.root) if n["tag"] == "tr" and "row-open" in n["attrs"].get("class", "")
            and len([c for c in n["children"] if c["tag"] == "td"]) == 5]     # Tabelle der Auffälligen
    tags = [[td["text"] for td in r["children"] if td["tag"] == "td"][-1] for r in rows]
    assert len(tags) == 4
    assert tags[0].endswith("ohne Datum/Betrag – wird nicht importiert")     # evtl. mit „Datum?“ davor
    assert tags[1:] == ["in anderer Datei dieses Uploads – Text weicht ab, bitte prüfen",
                        "in anderer Datei dieses Uploads",
                        "Duplikat"]


@NO_NODE
def test_messages_after_the_import_name_upload_duplicates_and_incomplete_rows(tmp_path, db_two_accounts):
    """„Alle importieren“: Duplikate (davon aus anderer Datei dieses Uploads), unvollständige Umsätze
    und Dateien ohne Konto stehen in der Meldung."""
    response = {"ok": True, "all_done": False, "results": [
        {"file_index": 0, "inserted": 1, "skipped": 0, "skipped_upload": 0, "skipped_invalid": 1,
         "text_updated": 0, "account_found": True, "error": None},
        {"file_index": 1, "inserted": 0, "skipped": 2, "skipped_upload": 2, "skipped_invalid": 2,
         "text_updated": 1, "account_found": True, "error": None},
        {"file_index": 2, "inserted": 0, "skipped": 0, "account_found": False, "error": "kein Konto"},
    ]}
    out = _node(tmp_path, _preview_source(db_two_accounts), {"response": response,
                                                             "action": "importAll()"})
    ((text, kind),) = out["messages"]
    assert text == ("1 neu importiert, 2 Duplikate (davon 2 aus anderer Datei dieses Uploads), "
                    "1 Texte vervollständigt, 3 ohne Datum/Betrag nicht importiert, 1 ohne Konto")
    assert kind == "warn"


@NO_NODE
def test_message_without_extras_stays_short(tmp_path, db_two_accounts):
    response = {"ok": True, "results": [
        {"file_index": 0, "inserted": 3, "skipped": 0, "skipped_upload": 0, "skipped_invalid": 0,
         "text_updated": 0, "account_found": True, "error": None}]}
    out = _node(tmp_path, _preview_source(db_two_accounts), {"response": response,
                                                             "action": "importAll()"})
    assert out["messages"] == [["3 neu importiert", "success"]]


@NO_NODE
def test_single_import_message_and_the_card_is_removed(tmp_path, db_two_accounts, preview_data):
    """Einzelimport: Meldung mit „davon aus anderer Datei“ und „ohne Datum/Betrag“; die Karte mit
    ihrem Knopf verschwindet, die übrigen bleiben."""
    response = {"ok": True, "results": [
        {"file_index": 1, "inserted": 0, "skipped": 2, "skipped_upload": 2, "skipped_invalid": 1,
         "text_updated": 0, "account_found": True, "error": None}]}
    out = _node(tmp_path, _preview_source(db_two_accounts), {
        "preview": {"files": preview_data["files"], "other_files": []}, "response": response,
        "action": "importBeleg(1)"})
    assert out["messages"] == [[
        "0 neu importiert, 2 Duplikate übersprungen (davon 2 aus anderer Datei dieses Uploads), "
        "1 ohne Datum/Betrag nicht importiert", "success"]]
    assert set(out["idsBefore"]) - set(out["ids"]) == {"beleg-1", "det-1", "btnimp-1"}    # die Karte, sonst nichts
    assert {"beleg-0", "btnimp-0", "beleg-2", "btnimp-2", "beleg-4", "btnimp-4"} <= set(out["ids"])


@NO_NODE
def test_the_upload_shows_a_waiting_note_and_then_the_preview(tmp_path, db_two_accounts, preview_data):
    """``uploadFiles``: Während der Anfrage steht im Statusbereich der Hinweis (als Absatz mit Text), nach der
    Antwort ist er leer, und die Vorschau steht unter ``#importPreview``."""
    response = {"import_id": "kennung", "files": preview_data["files"], "other_files": []}
    out = _node(tmp_path, _preview_source(db_two_accounts), {"response": response,
                                                             "action": "uploadFiles([{name: 'eins.xml'}])"})
    assert out["statusDuring"] == "<p>Lade hoch &amp; analysiere ...</p>"
    assert out["status"] == "" and out["messages"] == []
    assert [i for i in out["ids"] if i.startswith("beleg-")] == [f"beleg-{n}" for n in range(5)]


@NO_NODE
def test_dismissing_the_preview_empties_it_and_asks_the_server_to_discard_the_file(tmp_path, db_two_accounts,
                                                                                   preview_data):
    out = _node(tmp_path, _preview_source(db_two_accounts), {
        "preview": {"files": preview_data["files"], "other_files": []},
        "action": ["currentImportId = 'kennung'", "dismissPreview()"]})
    assert [i for i in out["idsBefore"] if i.startswith(("beleg-", "btnimp-"))]       # sie stand da
    assert out["ids"] == ["importPreview", "uploadStatus"]                            # jetzt steht nichts mehr darin
    (call,) = out["calls"]
    assert call["url"] == "/import/discard" and json.loads(call["body"]) == {"importId": "kennung"}


# ── Werte mit Markup bleiben Text ────────────────────────────────────────────

HOSTILE_TAG = "<img src=x onerror=alert(1)>"
HOSTILE_DATE = "<i>1</i>"
HOSTILE_TAGS = {"div", "strong", "span", "em", "table", "tr", "th", "td", "button", "input", "label"}   # was die Karten bauen


def _hostile_row(index, **fields):
    return {"index": index, "date": HOSTILE_DATE, "recipient": HOSTILE_TAG, "reference": HOSTILE_TAG,
            "amount": HOSTILE_TAG, "dup": False, "importable": True, "forceable": False, **fields}


def _hostile_card(index, **fields):
    return {"file_index": index, "filename": HOSTILE_TAG + ".xml", "bank_code": HOSTILE_TAG, "iban": HOSTILE_TAG,
            "document_date": HOSTILE_DATE, "status": "warn", "account_name": HOSTILE_TAG, "total": 2, "new_count": 1,
            "dup_count": 1, "dup_upload_count": 0, "dup_upload_differs_count": 0, "warnings": [HOSTILE_TAG],
            "selectable": False, "transactions": [], "problems": [], **fields}


@NO_NODE
def test_hostile_file_and_row_texts_stay_text(tmp_path, db_two_accounts):
    """Dateiname, Bank, IBAN, Konto, Befund-Schlüssel, Empfänger, Zweck und Betrag mit Markup stehen als Text im
    Baum – auch ein Schlüssel, den das Skript nicht kennt – und Angaben zu anderen Dateien ebenso. Geprüft wird der
    Baum selbst (kein Element außer denen der Karten, ``innerHTML`` wirft in der Attrappe) und seine Ausgabe als HTML."""
    problem = {"date": HOSTILE_DATE, "recipient": HOSTILE_TAG, "reference": HOSTILE_TAG, "amount": HOSTILE_TAG,
               "dup": True, "dup_source": "db", "warn": [HOSTILE_TAG]}
    plain = _hostile_card(0, problems=[problem], transactions=[
        _hostile_row(0, dup=True, importable=False), _hostile_row(1, dup=True, importable=False, forceable=True)])
    mixed = _hostile_card(1, selectable=True, transactions=[_hostile_row(0)])
    others = [{"filename": HOSTILE_TAG + ".pdf", "status": "error", "error": HOSTILE_TAG},
              {"filename": HOSTILE_TAG + ".pdf", "status": "organized", "path": HOSTILE_TAG},
              {"filename": HOSTILE_TAG + ".txt", "status": "uploaded"}]
    out = _node(tmp_path, _preview_source(db_two_accounts), {"preview": {"files": [plain, mixed], "other_files": others}})

    assert set(out["tags"]) <= HOSTILE_TAGS, out["tags"]                      # der Baum, nicht erst sein HTML
    tree = Tree(out["html"])
    assert tree.errors == [] and "<img" not in out["html"] and "&lt;img src=x onerror=alert(1)&gt;" in out["html"]
    assert not [n for n in _walk(tree.root) if n["tag"] not in HOSTILE_TAGS | {"#root"}]

    box, head, first, second = tree.root["children"]
    assert [_text(n) for n in box["children"]] == [
        f"⚠ {HOSTILE_TAG}.pdf: {HOSTILE_TAG}",
        f"{HOSTILE_TAG}.pdf: kein Kontoauszug erkannt, keine Umsätze importiert – abgelegt ({HOSTILE_TAG})",
        f"{HOSTILE_TAG}.txt: kein unterstütztes Format, keine Umsätze importiert – abgelegt"]
    (title, account, counts, warning, note, problems, toggle, listing, imports) = first["children"]
    assert title["children"][0]["tag"] == "strong" and _text(title["children"][0]) == HOSTILE_TAG + ".xml"
    assert _text(account) == f"{HOSTILE_TAG} · {HOSTILE_TAG} · {HOSTILE_DATE} · Konto: {HOSTILE_TAG}"
    assert _text(warning) == "⚠ " + HOSTILE_TAG                                                       # Schlüssel ohne Beschriftung
    (problem_row,) = [r for r in problems["children"] if r["tag"] == "tr"]
    assert [_text(td) for td in problem_row["children"]] == [HOSTILE_DATE, HOSTILE_TAG, HOSTILE_TAG, HOSTILE_TAG,
                                                             "Duplikat, " + HOSTILE_TAG]
    table = next(n for n in listing["children"] if n["tag"] == "table")
    detail_rows = [r for r in table["children"] if r["tag"] == "tr" and r["children"][0]["tag"] == "td"]
    assert [[_text(td) for td in r["children"]][:4] for r in detail_rows] == [[HOSTILE_DATE, HOSTILE_TAG, HOSTILE_TAG, HOSTILE_TAG]] * 2
    select_row = next(n for n in _walk(second) if n["tag"] == "tr" and "selRow" in n["attrs"].get("class", ""))
    assert [_text(td) for td in select_row["children"]][1:] == [HOSTILE_DATE, HOSTILE_TAG, HOSTILE_TAG, HOSTILE_TAG]
    assert HOSTILE_TAG in select_row["attrs"]["data-hay"]                                              # als Attributwert, nicht als Markup


# ── Das kleine DOM selbst ────────────────────────────────────────────────────

MINI_DOM_CHECK = r"""
const out = {};
const document = miniPage(['host']);
const host = document.getElementById('host');
const row = document.createElement('tr');
row.className = 'selRow';
const box = document.createElement('input');
box.type = 'checkbox';
box.dataset.i = 3;
box.checked = true;
const cell = document.createElement('td');
cell.append(box, ' a & <b>"x"</b>');
row.append(cell);
host.append(row);
out.html = host.innerHTML;
out.text = host.textContent;

const attribute = document.createElement('div');
attribute.setAttribute('data-hay', 'a "q" <b>&');
attribute.style.display = 'none';
out.attribute = toHTML(attribute);

const count = selector => document.querySelectorAll(selector).length;
out.counts = {open: count('.selRow:not(.selHidden) input:not(:disabled)'), chain: count('#host td input'), list: count('td, tr'),
              none: count('#host .selBox'), checked: count('input:checked'), attribute: count('input[type="checkbox"][data-i]'), other: count('input[type="radio"], td[data-i]'),
              start: count('input[type^="check"]'), noStart: count('input[type^="box"], input[data-j^=""]')};
row.classList.toggle('selHidden', true);
box.disabled = true;
out.after = {open: count('.selRow:not(.selHidden) input:not(:disabled)'), disabled: count('input:disabled'), hidden: count('.selHidden')};
out.closest = [box.closest('.selRow') === row, box.closest('#nobody'), box.closest('td') === cell];

const other = document.createElement('div');
other.id = 'other';
other.append(cell);                                                   // ein Knoten ist nur an einer Stelle
out.moved = {rowEmpty: row.childNodes.length, found: document.getElementById('other'), attached: host.contains(cell)};
document.body.append(other);
out.moved.foundAfter = document.getElementById('other') === other;
other.remove();
out.removed = [document.getElementById('other'), other.parentNode];

host.replaceChildren('x', document.createElement('b'));
out.replaced = host.innerHTML;
host.textContent = '';
out.emptied = [host.childNodes.length, host.innerHTML];

const seen = [];
document.addEventListener('click', event => seen.push('document'));
host.addEventListener('click', event => { seen.push('host'); });
host.append(row);
cell.append(box);
row.append(cell);
document.fire('click', box);
out.bubbled = seen.slice();
seen.length = 0;
row.addEventListener('click', event => { seen.push('row'); event.stopPropagation(); });
document.fire('click', box);
out.stopped = seen.slice();

const throws = [];
for (const attempt of [() => { host.innerHTML = 'x'; }, () => { host.outerHTML = 'x'; }, () => host.insertAdjacentHTML('beforeend', 'x'),
                       () => count('td > input'), () => count('[id$="t"]'), () => count('tr:hover')]) {
  try { attempt(); throws.push(false); } catch (error) { throws.push(true); }
}
out.throws = throws;
console.log(JSON.stringify(out));
"""


@NO_NODE
def test_the_mini_dom_serializes_selects_and_refuses_markup_like_the_browser_does(tmp_path):
    """Die Attrappe ist selbst Teil der Prüfung: Text und Attribute maskiert, ``:not``/``:disabled`` und Nachfahren,
    ein Knoten nur an einer Stelle, Ereignisse mit Aufstieg – und Markup setzen oder ein Selektor, den die Attrappe
    nicht liest, wirft."""
    script = tmp_path / "mini_dom_check.js"
    script.write_text(MINI_DOM_JS + MINI_DOM_CHECK, encoding="utf-8")
    done = subprocess.run([NODE, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)

    assert out["html"] == ('<tr class="selRow"><td><input type="checkbox" data-i="3" checked>'
                           ' a &amp; &lt;b&gt;"x"&lt;/b&gt;</td></tr>')
    assert out["text"] == ' a & <b>"x"</b>'
    assert out["attribute"] == '<div data-hay="a &quot;q&quot; &lt;b&gt;&amp;" style="display:none"></div>'
    assert out["counts"] == {"open": 1, "chain": 1, "list": 2, "none": 0, "checked": 1, "attribute": 1, "other": 0, "start": 1, "noStart": 0}
    assert out["after"] == {"open": 0, "disabled": 1, "hidden": 1}
    assert out["closest"] == [True, None, True]
    assert out["moved"] == {"rowEmpty": 0, "found": None, "attached": False, "foundAfter": True}
    assert out["removed"] == [None, None]
    assert out["replaced"] == "x<b></b>" and out["emptied"] == [0, ""]
    assert out["bubbled"] == ["host", "document"] and out["stopped"] == ["row"]
    assert out["throws"] == [True] * 6
