# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Robustes Parsing von multipart/form-data.

Der Body wird an seinen Trennzeilen geteilt; was zwischen zwei Trennzeilen steht, ist der Teil – Byte für Byte so, wie der Browser ihn geschickt hat.
Nur die Köpfe (Content-Type der Anfrage, Content-Disposition eines Teils) liest der email-Parser der Standardbibliothek. Den Inhalt sieht er nie: Eine
E-Mail (``message/rfc822``) oder eine gespeicherte Webseite (``multipart/related``) nähme er auseinander, die Datei käme leer oder verändert an.

Eine Trennzeile ist eine ganze Zeile ``--<Boundary>`` (die letzte endet mit ``--``, dahinter höchstens Leerraum). Damit stimmen auch die Fälle, an denen
ein ``body.split(b'--' + boundary)`` scheitert:
- Boundary-Bytes, die zufällig im Datei-Inhalt vorkommen,
- der Zeilenumbruch vor der Trennzeile (er gehört zu ihr, genau einer; jeder weitere zum Inhalt),
- in Anführungszeichen gesetzte Boundary (``boundary="..."``) im Content-Type,
- RFC-2231/2047-kodierte Dateinamen.

Hinweis: ``cgi.FieldStorage`` ist in Python 3.13 entfernt.
"""
import re
from email.parser import BytesParser
from email.policy import default

_HEADER_END = re.compile(rb'\r\n\r\n|\n\n|\r\r')      # die Leerzeile zwischen den Köpfen eines Teils und seinem Inhalt
_NEWLINES = (b'\r\n', b'\n', b'\r')


class Part:
    """Ein Teil eines multipart/form-data-Bodies."""
    __slots__ = ("name", "filename", "content")

    def __init__(self, name, filename, content):
        self.name = name            # Formularfeld-Name (str|None)
        self.filename = filename    # Original-Dateiname (str|None), undekodiert
        self.content = content      # Roh-Bytes des Teils

    @property
    def is_file(self):
        return self.filename is not None


def _headers(raw):
    """Ein Block von Kopfzeilen als Nachricht ohne Inhalt."""
    return BytesParser(policy=default).parsebytes(raw + b'\r\n\r\n', headersonly=True)


def _without_newline(body, start, end):
    """``end`` vor dem einen Zeilenumbruch, mit dem ``body[start:end]`` endet; ohne Umbruch ``end`` selbst."""
    return end - next((len(mark) for mark in _NEWLINES if body.endswith(mark, start, end)), 0)


def _sections(body, boundary):
    """Was zwischen den Trennzeilen steht, als Paare ``(Anfang, Ende)`` in ``body`` – ohne den Zeilenumbruch vor der nächsten Trennzeile. Was vor der ersten und hinter
    der letzten steht, gehört zu keinem Teil. Fehlt die letzte Trennzeile, reicht der letzte Teil bis zum Ende."""
    start = None
    for line in re.finditer(rb'--' + re.escape(boundary) + rb'(--)?[ \t]*(?:\r\n|\n|\r|\Z)', body):
        if line.start() and body[line.start() - 1:line.start()] not in (b'\n', b'\r'):
            continue                                        # mitten in einer Zeile: Inhalt
        if start is not None:
            yield start, _without_newline(body, start, line.start())
        if line.group(1):
            return
        start = line.end()
    if start is not None:
        yield start, _without_newline(body, start, len(body))


def parse_multipart(content_type, body):
    """Zerlegt einen multipart/form-data-Body.

    Args:
        content_type: vollständiger Content-Type-Header-Wert (str).
        body: Roh-Body als bytes.

    Returns:
        list[Part] – leere Liste, wenn kein multipart/form-data vorliegt.
    """
    if not content_type or 'multipart/form-data' not in content_type.lower():
        return []

    # latin-1 ist für Header-Bytes verlustfrei
    boundary = _headers(b'Content-Type: ' + content_type.encode('latin-1')).get_boundary()
    if not boundary:
        return []

    parts = []
    for start, end in _sections(body, boundary.encode('latin-1', 'replace')):
        found = _HEADER_END.search(body, start, end)
        split, content_start = found.span() if found else (end, end)
        head = _headers(body[start:split])
        if head.get_content_disposition() != 'form-data':
            continue
        content = body[content_start:end]
        if head['Content-Transfer-Encoding']:               # Browser schicken es nicht; wer es nennt, hat den Inhalt so verpackt
            head.set_payload(content.decode('ascii', 'surrogateescape'))
            content = head.get_payload(decode=True)
        parts.append(Part(head.get_param('name', header='content-disposition'), head.get_filename(), content))
    return parts


def first_file(content_type, body):
    """Liefert den ersten Datei-Part (mit filename) oder None."""
    for part in parse_multipart(content_type, body):
        if part.is_file:
            return part
    return None
