# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Tests für das robuste multipart/form-data-Parsing (server/multipart.py)."""
import pytest

from server.multipart import parse_multipart, first_file

MAIL = (b'From: rechnung@example.com\r\nTo: buero@example.com\r\nSubject: Ihre Rechnung 4711\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n'
        b'Gesamtbetrag 119,00 EUR\r\n')
WEB_PAGE = (b'MIME-Version: 1.0\r\nContent-Type: multipart/related; boundary="abc"\r\n\r\n--abc\r\nContent-Type: text/html\r\n\r\n<p>x</p>\r\n--abc--\r\n')


def _build(boundary, parts):
    """Baut einen multipart-Body. parts: Liste von (headers:str, content:bytes)."""
    out = b''
    b = boundary.encode()
    for headers, content in parts:
        out += b'--' + b + b'\r\n'
        out += headers.encode() + b'\r\n\r\n'
        out += content + b'\r\n'
    out += b'--' + b + b'--\r\n'
    return out


def test_single_file():
    body = _build("XB", [
        ('Content-Disposition: form-data; name="csvfile"; filename="t.csv"',
         b'a;b;c\r\n1;2;3'),
    ])
    parts = parse_multipart('multipart/form-data; boundary=XB', body)
    assert len(parts) == 1
    assert parts[0].name == 'csvfile'
    assert parts[0].filename == 't.csv'
    assert parts[0].content == b'a;b;c\r\n1;2;3'
    assert parts[0].is_file


def test_text_field_and_file_mixed():
    body = _build("ZZ", [
        ('Content-Disposition: form-data; name="kind"', b'wiso'),
        ('Content-Disposition: form-data; name="f"; filename="x.csv"', b'DATA'),
    ])
    parts = parse_multipart('multipart/form-data; boundary=ZZ', body)
    assert [p.name for p in parts] == ['kind', 'f']
    assert parts[0].is_file is False
    assert parts[0].content == b'wiso'
    assert parts[1].filename == 'x.csv'


def test_boundary_bytes_inside_content_are_preserved():
    # Inhalt enthält Bytes, die wie eine Boundary-Zeile aussehen – manuelles
    # split(b'--'+boundary) würde hier falsch trennen.
    tricky = b'line1\r\n--XB not really a boundary\r\nline2--XB\r\nline3 --XB--\r\nline4'
    body = _build("XB", [
        ('Content-Disposition: form-data; name="f"; filename="a.bin"', tricky),
    ])
    parts = parse_multipart('multipart/form-data; boundary=XB', body)
    assert len(parts) == 1
    assert parts[0].content == tricky


def test_quoted_boundary_in_content_type():
    body = _build("My Boundary 123", [
        ('Content-Disposition: form-data; name="f"; filename="a.csv"', b'X'),
    ])
    parts = parse_multipart('multipart/form-data; boundary="My Boundary 123"', body)
    assert len(parts) == 1
    assert parts[0].content == b'X'


def test_binary_content_with_crlf_and_nulls():
    blob = bytes(range(256)) * 2  # enthält \r \n \x00 etc.
    body = _build("BB", [
        ('Content-Disposition: form-data; name="f"; filename="x.pdf"', blob),
    ])
    parts = parse_multipart('multipart/form-data; boundary=BB', body)
    assert parts[0].content == blob


def test_non_multipart_returns_empty():
    assert parse_multipart('application/json', b'{}') == []
    assert parse_multipart('', b'') == []


def test_first_file_skips_text_fields():
    body = _build("QQ", [
        ('Content-Disposition: form-data; name="a"', b'text'),
        ('Content-Disposition: form-data; name="up"; filename="d.csv"', b'CSV'),
    ])
    part = first_file('multipart/form-data; boundary=QQ', body)
    assert part is not None and part.filename == 'd.csv' and part.content == b'CSV'


def test_first_file_none_when_no_file():
    body = _build("QQ", [('Content-Disposition: form-data; name="a"', b'text')])
    assert first_file('multipart/form-data; boundary=QQ', body) is None


@pytest.mark.parametrize('content_type, content', [
    pytest.param('message/rfc822', MAIL, id='E-Mail'), pytest.param('message/rfc822', b'', id='leere-E-Mail'), pytest.param('message/partial', MAIL, id='Teil-einer-E-Mail'),
    pytest.param('message/external-body', MAIL, id='Verweis'), pytest.param('multipart/related', WEB_PAGE, id='gespeicherte-Webseite'),
    pytest.param('multipart/mixed', MAIL, id='multipart-ohne-Teile'), pytest.param('text/plain; charset=utf-8', 'Grün\r\n'.encode(), id='Text'),
    pytest.param('application/pdf', b'\r\n\r\n%PDF\n\n\r\n\r\n', id='Leerzeilen-am-Rand'), pytest.param('', b'\n', id='ohne-Typ')])
def test_the_content_of_a_part_is_never_interpreted_whatever_its_type(content_type, content):
    """Eine E-Mail oder eine gespeicherte Webseite ist hier eine Datei: Ihr Inhalt kommt Byte für Byte an, die Teile dahinter bleiben eigene Teile."""
    body = _build('XB', [(f'Content-Disposition: form-data; name="files"; filename="a.bin"\r\nContent-Type: {content_type}', content),
                         ('Content-Disposition: form-data; name="nach"', b'da')])
    first, second = parse_multipart('multipart/form-data; boundary=XB', body)
    assert (first.name, first.filename, first.content) == ('files', 'a.bin', content)
    assert (second.name, second.filename, second.content) == ('nach', None, b'da')


def test_text_around_the_parts_an_empty_boundary_and_a_missing_end_line():
    part = b'--XB\r\nContent-Disposition: form-data; name="a"\r\n\r\n1\r\n'
    read = lambda body, kind='multipart/form-data; boundary=XB': [(p.name, p.content) for p in parse_multipart(kind, body)]
    assert read(b'davor\r\n' + part + b'--XB--\r\ndahinter\r\n--XB\r\n' + part) == [('a', b'1')]          # was davor und hinter der letzten Trennzeile steht, zählt nicht
    assert read(b'--XB\r\n' + part + b'--XB \t\r\n--XB--') == [('a', b'1')]                                # Trennzeilen ohne Teil dazwischen, Leerraum dahinter
    assert read(part + b'--XB\r\nX-Anders: 1\r\n\r\n2\r\n--XB--') == [('a', b'1')]                         # ein Teil, der kein Formularfeld ist
    assert read(part) == [('a', b'1')]                                                                    # ohne letzte Trennzeile: bis zum Ende
    assert read(b'--XB\r\nContent-Disposition: form-data; name="a"\r\n\r\n\r\n--XB--') == [('a', b'')]     # ein leeres Feld
    assert read(part.replace(b'\r\n', b'\n') + b'--XB--') == [('a', b'1')]                                # nur Zeilenvorschübe
    assert read(part + b'--XB--', 'multipart/form-data') == [] and read(part, 'multipart/form-data; boundary=""') == [] and read(b'') == []


def test_a_part_that_names_its_encoding_is_decoded():
    headers = 'Content-Disposition: form-data; name="f"; filename="a.bin"\r\nContent-Transfer-Encoding: '
    content = lambda encoding, raw: parse_multipart('multipart/form-data; boundary=XB', _build('XB', [(headers + encoding, raw)]))[0].content
    assert content('base64', b'R3L8bg==') == 'Grün'.encode('latin-1') and content('binary', bytes(range(256))) == bytes(range(256))


def test_a_large_file_is_not_copied_over_and_over():
    """Der Upload nimmt bis zu 200 MB an: Der Inhalt wird einmal kopiert, nicht in Text und Zeilen zerlegt."""
    import tracemalloc
    content = b'\r\n'.join([b'x' * 70] * 60_000)                                # rund 4 MB in vielen Zeilen
    body = _build('XB', [('Content-Disposition: form-data; name="f"; filename="a.bin"', content)])
    tracemalloc.start()
    try:
        assert parse_multipart('multipart/form-data; boundary=XB', body)[0].content == content
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 2 * len(content)
