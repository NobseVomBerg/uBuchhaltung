# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Bereinigung des Fließtexts im Angebot (Editor-HTML) per Positivliste.

Das HTML kommt aus einem ``contenteditable``-Feld – auch mit Text, der aus einer Webseite
eingefügt wurde – und liegt als Altbestand in der Datenbank. Deshalb läuft ``sanitize_richtext``
beim Speichern UND bei jeder Ausgabe; roh kommt das Feld nie in eine Seite.

Die Ausgabe wird aus den Tokens von ``html.parser`` neu aufgebaut: nur Elemente der Positivliste,
ohne jedes Attribut, Text maskiert. Liest der Parser etwas anders als ein Browser, ändert das nichts
an der Sicherheit – heraus kommt ausschließlich Markup, das hier erzeugt wurde.

Was der Editor in Zeilen zeigt, bleibt in Zeilen: Überschrift, Tabellenzeile und andere Absätze außerhalb der Liste werden zu ``<div>``, die Zellen
einer Zeile trennt ein Abstand. Ein Zeilenumbruch im Quelltext bleibt, was er im Browser ist, ein Leerzeichen (Text aus Word oder einer Webseite) – es sei
denn, der Text enthält überhaupt kein Tag: Dann ist er einfacher Text (Import), der Umbruch ist gemeint, und ein „<info@example.com>“ bleibt als Text stehen.
"""
import html
import re
from collections import Counter
from html.parser import HTMLParser

# Was der Editor erzeugt (fett, kursiv, unterstrichen, Absätze, Listen) und was der PDF-Satz
# (export/pdf_document._richtext_paragraphs) versteht: b/strong, i/em, p, div, br, ul, ol, li
ALLOWED_TAGS = frozenset({'b', 'strong', 'i', 'em', 'u', 'p', 'br', 'ul', 'ol', 'li', 'div', 'span'})
_VOID_TAGS = frozenset({'br'})
# Diese Elemente fallen samt Inhalt weg; alle übrigen nicht erlaubten verlieren nur ihr Tag
# (<embed> ist ein leeres Element ohne Ende-Tag: nur das Tag fällt weg, der Text danach bleibt)
_DROP_WITH_CONTENT = frozenset({'script', 'style', 'iframe', 'object', 'svg', 'math'})
# Absätze außerhalb der Liste und was aus ihnen wird
_HEADINGS = frozenset({'h1', 'h2', 'h3', 'h4', 'h5', 'h6'})
_BLOCKS = _HEADINGS | {'address', 'article', 'aside', 'blockquote', 'caption', 'center', 'dd', 'dl', 'dt', 'figcaption', 'figure', 'footer', 'form', 'header', 'main', 'nav',
                       'pre', 'section', 'table', 'tr'}
_CELLS = frozenset({'td', 'th'})
_CELL_GAP = ' &nbsp; '
_INLINE = frozenset({'b', 'strong', 'i', 'em', 'u', 'span'})
_TOKEN = re.compile(r'(</?[a-z]+>)')
_MEANT_SPACE = re.compile(r'[ \t](?=[ \t])')       # mehrere Leerzeichen hintereinander, von denen HTML nur das letzte zeigte
_LINE_BREAK = re.compile(r'\r\n?|\n')
# Woran man HTML erkennt: ein Tag, das es gibt, ein Kommentar oder eine Deklaration. Ohne ist der Text einfacher Text
_HTML = re.compile(r'<[!?]|</?(?:' + '|'.join(sorted(ALLOWED_TAGS | _DROP_WITH_CONTENT | _BLOCKS | _CELLS | set(
    'a abbr acronym area audio base bdi bdo big body button canvas cite code col colgroup data del details dfn dir embed fieldset font frame h1 h2 h3 h4 h5 h6 head hgroup hr html '
    'img input ins kbd label legend link map mark marquee menu meta nobr noframes noscript option picture plaintext q rp rt ruby s samp select small source strike sub summary sup '
    'tbody template textarea tfoot thead time title track tt var video wbr xmp'.split()))) + r')(?=[\s/>])', re.IGNORECASE)
# Tiefer verschachtelt als das schreibt kein Editor; weitere Start-Tags fallen weg, ihr Text bleibt
MAX_DEPTH = 50


def _on_one_line(cell):
    """Der Inhalt einer Tabellenzelle (geschriebenes Markup) ohne Absätze und Umbrüche – Word setzt um jeden Zellentext einen Absatz."""
    return _TOKEN.sub(lambda found: found.group() if found.group().strip('</>') in _INLINE else ' ', cell).strip()


def _is_filled(cell):
    return bool(_TOKEN.sub('', cell).replace('&nbsp;', ' ').strip())


def _row(cells):
    """Eine Tabellenzeile: die Zellen nebeneinander. Steht nur in einer etwas, ist die Tabelle Gestaltung (eine E-Mail, eine Signatur) – dann bleiben deren Absätze."""
    filled = [cell for cell in cells if _is_filled(cell)]
    if len(filled) < 2:
        return ''.join(filled) or '<br>'
    while not _is_filled(cells[-1]):
        cells.pop()
    return _CELL_GAP.join(map(_on_one_line, cells))


class _Cleaner(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.open = []              # geöffnete Elemente: (Tag der Eingabe, dafür geschriebene Tags), zum Schließen
        self._open_count = Counter()  # dieselben je Tag gezählt – End-Tags ohne Suche in der Liste
        self._depth = 0             # wie tief das Geschriebene verschachtelt ist
        self._rows = []             # die laufenden Tabellenzeilen: je Zeile ihre fertigen Zellen
        self._cells = []            # die laufenden Zellen: wo ihr Inhalt in ``out`` beginnt, und ob sie in einer Zeile ihrer Tabelle stehen
        self._skip = None           # Element, dessen Inhalt gerade wegfällt
        self._skip_depth = 0        # Verschachtelung gleichnamiger Elemente darin

    def handle_starttag(self, tag, attrs):
        if self._skip:
            if tag == self._skip:
                self._skip_depth += 1
        elif tag in _DROP_WITH_CONTENT:
            self._skip, self._skip_depth = tag, 1
        elif tag in _VOID_TAGS:
            self.out.append('<br>')
        elif tag == 'hr':                    # die Trennlinie wird eine leere Zeile
            self.out.append('<div><br></div>')
        elif tag in ALLOWED_TAGS or tag in _BLOCKS or tag in _CELLS:           # attrs fallen weg: kein style, href, on…
            # Eine Zelle (Zeile) endet auch ohne End-Tag, wo die nächste derselben Tabelle beginnt
            around = self._innermost('tr', 'table', *(_CELLS if tag in _CELLS else ())) if tag == 'tr' or tag in _CELLS else None
            if around == tag == 'tr' or around in _CELLS:
                self.handle_endtag(around)
            written = ('div', 'b') if tag in _HEADINGS else ('div',) if tag in _BLOCKS else () if tag in _CELLS else (tag,)
            if tag == 'b' and re.search(r'font-weight:\s*(?:normal|400)', dict(attrs).get('style') or ''):
                written = ('span',)         # so umschließt ein Editor im Browser jeden kopierten Text – fett ist er nicht
            if self._depth + max(len(written), 1) > MAX_DEPTH:
                return
            self.out.extend(f'<{name}>' for name in written)
            if tag == 'tr':
                self._rows.append([])
            elif tag in _CELLS:
                self._cells.append((len(self.out), self._innermost('tr', 'table') == 'tr'))
            self.open.append((tag, written))
            self._open_count[tag] += 1
            self._depth += max(len(written), 1)

    def handle_endtag(self, tag):
        if self._skip:
            if tag == self._skip:
                self._skip_depth -= 1
                if not self._skip_depth:
                    self._skip = None
        elif self._open_count[tag]:         # ein überzähliges </p> oder </br> bleibt ohne Wirkung
            while self._close_last() != tag:
                pass

    def _innermost(self, *tags):
        return next((tag for tag, _written in reversed(self.open) if tag in tags), None)

    def _close_last(self):
        tag, written = self.open.pop()
        self._open_count[tag] -= 1
        self._depth -= max(len(written), 1)
        if tag in _CELLS:
            start, in_row = self._cells.pop()
            cell = ''.join(self.out[start:])
            del self.out[start:]
            self._rows[-1].append(cell) if in_row else self.out.append(f'{cell} ')
        elif tag == 'tr':
            self.out.append(_row(self._rows.pop()))
        self.out.extend(f'</{name}>' for name in reversed(written))
        return tag

    def handle_data(self, data):
        if not self._skip:
            # Anführungszeichen brauchen im Textknoten keine Maskierung; &nbsp; wie im Editor
            text = html.escape(data, quote=False).replace('\xa0', '&nbsp;')
            if self._open_count['pre']:
                text = _MEANT_SPACE.sub('&nbsp;', text)
            self.out.append(_LINE_BREAK.sub('<br>', text) if self._open_count['pre'] else text)

    def result(self):
        while self.open:
            self._close_last()
        text = ''.join(self.out).strip()
        # Blieb von allen Tags keines, wäre der Text beim nächsten Durchgang einfacher Text – seine Umbrüche sind aber nur Leerraum
        return text if _TOKEN.search(text) else _LINE_BREAK.sub(' ', text)

    # Kommentare, <!DOCTYPE>, <?…?> und CDATA-Abschnitte übernimmt niemand (die Voreinstellung
    # von HTMLParser ist, sie zu ignorieren).


# Ein „<“, das kein vollständiges Tag der Positivliste (ohne Attribute) beginnt, und jedes „&“ mit dem, was eine Entität sein könnte
_PLAIN_CHARACTER = re.compile(r'<(?!/?(?:' + '|'.join(sorted(ALLOWED_TAGS)) + r')\s*/?>)|&(#?[0-9a-z]{1,32};)?', re.IGNORECASE)


def _as_text(found):
    known = found.group(1) and 0 < len(html.unescape(found.group())) <= 2          # „&amp;“ nennt ein Zeichen; „&regional;“ läse der Parser als „®ional;“
    return found.group() if known else html.escape(found.group())


def text_as_richtext(text):
    """Der Text eines einfachen Textfelds (Zahlungshinweis) für den Richtext-Satz: Auszeichnung ist nur ein vollständiges Tag der Positivliste ohne Attribute (``<b>``,
    ``<br/>``). Jedes andere ``<…>`` ist Text und bleibt lesbar („Mail an <Adresse>“, „<Object> 7“) – ``sanitize_richtext`` hielte es für ein Element und ließe es weg,
    bei manchen Namen samt allem, was folgt. Zeilen und mehrere Leerzeichen bleiben, wie das Feld sie zeigt."""
    lines = _LINE_BREAK.split(_PLAIN_CHARACTER.sub(_as_text, text or ''))
    return '<br>'.join(re.sub(r'^[ \t]|[ \t](?=[ \t])', '&nbsp;', line) for line in lines)          # auch das Leerzeichen am Zeilenanfang


def sanitize_richtext(html_text):
    """Editor-HTML auf die Positivliste beschränken (``None`` bei leerem Ergebnis).

    Erlaubt sind ``b strong i em u p br ul ol li div span`` ohne Attribute. Skripte, Rahmen und
    eingebettete Objekte (``script style iframe object svg math``) fallen samt Inhalt weg,
    andere Absätze werden zu ``div``, alle übrigen Elemente behalten nur ihren Text, offene Elemente werden geschlossen.
    Idempotent: ein zweiter Durchgang ändert nichts mehr."""
    text = str(html_text or '').strip(' \t\r\n\f')
    if not _HTML.search(text):
        text = _LINE_BREAK.sub('<br>', _PLAIN_CHARACTER.sub(_as_text, text))
    cleaner = _Cleaner()
    cleaner.feed(text)
    cleaner.close()
    return cleaner.result() or None
