# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Lesender Zugriff auf Firebird-Datenbankdateien (ODS 12) in reinem Python.

WISO Mein Büro legt seine Daten in Firebird-Dateien ab (``DB1.FDB`` =
Mandant 1). Diese Dateien sind **unverschlüsselt**; für das Lesen braucht es
weder einen Firebird-Server noch ``fbclient.dll`` noch einen Python-Treiber.

Dieses Modul deckt genau den Teil des Dateiformats ab, den ein Export braucht:

* **Seitenverwaltung** – Header-Page, Pointer-Pages, Data-Pages
* **Satzversionen** – je Satz der letzte *abgeschlossene* Stand (siehe unten)
* **Transaktionszustand** – die TIP-Seiten (Transaction Inventory Pages)
* **Fragmente** – Sätze, die über mehrere Seiten verteilt sind
* **RLE** – Firebirds Satzkompression
* **Blobs** – Level 0 bis 2

Schreiben ist ausdrücklich **nicht** vorgesehen: die Datei gehört WISO.

Die Strukturen sind natürlich ausgerichtet (``rhdf`` hat deshalb 22 statt 19
Byte, ``blh`` beginnt seine Nutzdaten bei 28) – das ist der Punkt, an dem
naive Umsetzungen scheitern.

**Satzversionen und Transaktionen.** Firebird überschreibt einen Satz nie, sondern legt bei jeder
Änderung eine neue Version an; die ältere hängt über einen Rückzeiger
(``rhd_b_page``/``rhd_b_line``) dahinter. Ob eine Version gilt, entscheidet der
Zustand ihrer Transaktion, den die TIP-Seiten führen (2 Bit je Transaktion:
aktiv, limbo, tot, abgeschlossen). War WISO beim Kopieren der Datei geöffnet
oder wurde es nicht sauber beendet, stehen dort Versionen nicht abgeschlossener
Transaktionen: Wer einfach die oberste liest, übernimmt geänderte Werte statt der
gültigen, vermisst einen nur vorläufig gelöschten Satz und bekommt einen nie
abgeschlossen angelegten dazu. Der Leser geht deshalb von der obersten Version
über die Rückzeiger zurück bis zur ersten, deren Transaktion abgeschlossen ist. Eine
ältere Version speichert Firebird als Differenz zur nächstneueren (``R_DELTA`` an
der neueren, siehe :func:`apply_diff`). Was dabei auffällt, zählt
:meth:`OdsFile.version_stats` – nichts davon wird still hingenommen.

**Vollständigkeit.** Eine Zeigerseite nennt die Datenseiten ihrer Tabelle, ein Blob seine Seiten. In einer ganzen Datei ist jede davon da, auch
eine leere: vom richtigen Typ, mit der Nummer ihrer Tabelle und ihrem Platz darin (so prüft es auch Firebird selbst). Fehlt eine – die Kopie brach
ab, oder WISO schrieb währenddessen –, fehlen die Sätze darauf. Der Leser liest weiter und merkt sich die Seite (:meth:`OdsFile.missing_pages`); wer
schreibt, fragt danach und lehnt die Datei ab.

Ungeprüft (die vorhandenen Dateien haben keine so hohen Transaktionsnummern; nach ``ods.h``
umgesetzt): das Flag ``rhd_long_tranum``. Die oberen 16 Bit der Transaktionsnummer stehen dann
bei Offset 14 des Satzkopfs, und die Nutzdaten beginnen bei 16 (bei einem fragmentierten Satz
wie sonst bei 22).

**Grenzen.** Die Datei kommt aus einem Upload und wird nicht als vertrauenswürdig gelesen: Ein Satz hat entpackt höchstens
``MAX_RECORD_BYTES``, eine Fragmentkette höchstens ``MAX_FRAGMENTS`` Glieder (kein Fragment doppelt), ein Blob höchstens
``MAX_BLOB_BYTES`` (keine Seite doppelt), die Seitengröße ist eine aus ``PAGE_SIZES``. Wer darüber liegt, bekommt
:class:`OdsLimit` – die Datei wird nicht gelesen, nie gekürzt. Die Grenzen werden bei jedem Aufruf gelesen.
"""
import functools
import os
import struct

# Seitentypen
P_HEADER, P_PIP, P_TIP, P_POINTER, P_DATA, P_ROOT, P_INDEX, P_BLOB = 1, 2, 3, 4, 5, 6, 7, 8

# Satz-Flags (Ods::rhd_*)
R_DELETED, R_CHAIN, R_FRAGMENT, R_INCOMPLETE = 1, 2, 4, 8
R_BLOB, R_DELTA, R_LARGE, R_DAMAGED = 16, 32, 64, 128
R_LONG_TRANUM = 1024
#: Nur an einem Blob (``R_BLOB``): Er liegt als Strom da, ohne die Längenpräfixe der Segmente. An einem Satz heißt dasselbe Bit ``R_DELTA``.
R_STREAM = 32

#: Zustand einer Transaktion in der TIP-Seite (``tra_*`` in ``ods.h``).
TRA_ACTIVE, TRA_LIMBO, TRA_DEAD, TRA_COMMITTED = 0, 1, 2, 3

#: Satzkopf ``rhd`` = 13 Byte. Bei fragmentierten Sätzen (``rhdf``) folgen
#: hinter ``rhd_format`` drei Füllbytes, dann ``f_page`` (4) und ``f_line`` (2);
#: die Nutzdaten beginnen deshalb bei 22, nicht bei 19. Mit ``R_LONG_TRANUM`` (``rhde``) bei 16.
HEAD, HEAD_F, HEAD_LONG = 13, 22, 16
F_PAGE_OFF, F_LINE_OFF = 16, 20
TRA_HIGH_OFF = 14

#: Kopf einer Zeigerseite; danach je Datenseite 4 Byte für ihre Nummer und 1 Byte für ihre Flags.
POINTER_HEAD = 32

#: Die ersten 20 Byte einer TIP-Seite sind Seitenkopf (16) und ``tip_next`` (4); danach 2 Bit je Transaktion.
TIP_HEAD = 20

#: ``rhd_transaction``, ``rhd_b_page``, ``rhd_b_line``, ``rhd_flags``, ``rhd_format``.
_RECORD_HEAD = struct.Struct('<IIHHB')

#: Flags eines Slots, der nicht der Anfang eines Satzes ist: eine ältere Version, ein Fragment, ein Blob.
NOT_A_RECORD = R_CHAIN | R_FRAGMENT | R_BLOB | R_DAMAGED

#: Sätze, die kein aktueller Datensatz sind (so liest ``RDB$PAGES``, ohne den Zustand einer Transaktion zu kennen).
SKIP_FLAGS = R_DELETED | NOT_A_RECORD

#: Längste Kette von Vorversionen, der der Leser folgt – eine längere gilt als beschädigt.
MAX_VERSIONS = 1024

#: Header-Flag für verschlüsselte Datenbanken (Firebird 3+).
HDR_ENCRYPTED = 0x40

#: Ein Satz hat entpackt höchstens so viele Bytes. Firebird begrenzt einen Satz auf 64 KB; das ist das 16-Fache.
MAX_RECORD_BYTES = 1024 * 1024
#: Eine Fragmentkette hat höchstens so viele Glieder.
MAX_FRAGMENTS = 4096
#: Ein Blob hat höchstens so viele Bytes: mehr als das größte Dokument, das die App selbst annimmt (200 MB).
MAX_BLOB_BYTES = 256 * 1024 ** 2
#: Die Seitengrößen, die Firebird kennt.
PAGE_SIZES = frozenset({1024, 2048, 4096, 8192, 16384, 32768})


class OdsError(Exception):
    """Datei ist keine lesbare Firebird-Datenbank."""


class OdsLimit(OdsError):
    """Die Datei enthält Daten außerhalb der Grenzen einer WISO-Datenbank (``MAX_RECORD_BYTES`` …). Der Text ist fest: Er nennt weder einen
    Pfad noch einen Wert aus der Datei."""

    def __init__(self):
        super().__init__('Die Datei enthält Daten außerhalb der Grenzen einer WISO-Datenbank.')


def apply_diff(diff, newer):
    """Differenzstrom auf die Daten der neueren Version anwenden – ergibt die Daten der älteren.

    Firebird speichert eine ältere Version als Differenz zur nächstneueren. Steuerbyte ``c``: ``0..127``
    ersetzt ab der laufenden Stelle ``c`` Bytes durch die ``c`` folgenden des Stroms (wörtlich),
    ``128..255`` (``c − 256``, negativ) lässt ``256 − c`` Bytes der neueren Version unverändert. Das Ergebnis endet
    dort, wo der Strom endet: kürzer als die neuere Version, wenn die ältere kürzer war, länger, wenn
    wörtliche Bytes über das Ende der neueren hinausgehen.

    ``None``, wenn der Strom sich nicht anwenden lässt: ein wörtlicher Lauf, der über das Ende des
    Stroms hinausgeht (abgeschnitten), oder Unverändertes jenseits der Daten der neueren Version.

    Kommt das Ergebnis über ``MAX_RECORD_BYTES`` (ein Lauf oder ein Sprung führt dorthin), ``OdsLimit``: Sonst ließe ein kurzer Strom aus
    lauter Sprüngen und einem wörtlichen Byte am Ende die Rechnung auf ein Vielfaches seiner Länge wachsen.
    """
    out = bytearray(newer)
    pos = i = 0
    while i < len(diff):
        control = diff[i]
        i += 1
        if control < 128:
            chunk = diff[i:i + control]
            if len(chunk) < control:
                return None
            if pos + control > MAX_RECORD_BYTES:
                raise OdsLimit()
            if pos + control > len(out):
                out.extend(b'\0' * (pos + control - len(out)))
            out[pos:pos + control] = chunk
            pos += control
            i += control
        else:
            pos += 256 - control
            if pos > MAX_RECORD_BYTES:
                raise OdsLimit()
    return bytes(out[:pos]) if pos <= len(out) else None


class OdsFile:
    """Eine geöffnete ``.FDB``-Datei.

    >>> db = OdsFile('DB1.FDB')          # doctest: +SKIP
    >>> for fmt, raw in db.rows(176):    # doctest: +SKIP
    ...     ...
    """

    def __init__(self, path, cache_pages=512):
        self.path = path
        self.size = os.path.getsize(path)
        self.f = open(path, 'rb')
        header = self.f.read(64)
        if len(header) < 64 or header[0] != P_HEADER:
            raise OdsError(f'{path}: keine Firebird-Datei')
        self.page_size, ods = struct.unpack_from('<HH', header, 16)
        if self.page_size not in PAGE_SIZES:
            raise OdsError(f'{path}: keine Firebird-Datei')
        self.ods = ods & 0x7FFF
        if self.ods != 12:
            raise OdsError(f'{path}: ODS {self.ods}, unterstützt wird nur 12')
        self.pages_pointer = struct.unpack_from('<I', header, 20)[0]
        self.flags = struct.unpack_from('<H', header, 42)[0]
        if self.flags & HDR_ENCRYPTED:
            raise OdsError(f'{path}: Datenbank ist verschlüsselt')
        # Satznummern zählen seitenweise: so viele Sätze passen maximal auf
        # eine Datenseite (Slot 4 Byte + kleinster Satzkopf 13 Byte).
        self.max_records = (self.page_size - 24) // 17
        # Ebenso die Datenseiten: so viele nennt eine Zeigerseite (in ganzen Blöcken zu acht).
        self.pages_per_pointer = (self.page_size - POINTER_HEAD) // 5 & ~7
        self._cache_limit = cache_pages
        self._cache = {}
        self._pages_of = {}
        # Was bei den Satzversionen auffiel, je Menge von Sätzen (Datenseite << 16 | Zeile): Wer eine Relation mehrfach
        # liest, zählt nicht doppelt.
        self._uncommitted = set()
        self._unreadable = set()
        self._unknown = set()
        self._per_tip = (self.page_size - TIP_HEAD) * 4
        self._heads, self._tip_pages = self._read_pages_relation()

    def close(self):
        self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------------
    # Seiten
    # ------------------------------------------------------------------
    def page(self, number):
        """Rohe Seite; leeres bytes bei Seiten außerhalb der Datei."""
        cached = self._cache.get(number)
        if cached is not None:
            return cached
        if number < 0 or number * self.page_size >= self.size:
            return b''
        self.f.seek(number * self.page_size)
        data = self.f.read(self.page_size)
        if len(self._cache) >= self._cache_limit:
            self._cache.clear()
        self._cache[number] = data
        return data

    @functools.cached_property
    def _missing(self):
        """Nummern der Seiten, auf die die Datei verweist und die nicht da sind (:meth:`missing_pages`)."""
        return set()

    @functools.cached_property
    def _cut_blobs(self):
        """``(Relation, Satznummer)`` der Blobs, die sich nicht ganz lesen ließen (:meth:`cut_blobs`)."""
        return set()

    def _named_page(self, number, page_type):
        """Die Seite ``number``, auf die die Datei als Seite vom Typ ``page_type`` verweist. ``None``, wenn sie es nicht ist – hinter dem Ende der
        Datei, abgeschnitten, eine andere Seite: Sie fehlt dann (:meth:`missing_pages`)."""
        page = self.page(number)
        if len(page) == self.page_size and page[0] == page_type:
            return page
        self._missing.add(number)
        return None

    def missing_pages(self):
        """Wie viele Seiten fehlen, auf die die bisher gelesenen Tabellen und Blobs verweisen: Die Datei ist unvollständig oder beschädigt, und was
        darauf stand, hat der Leser nicht geliefert. Entsteht beim Lesen – nach dem Lesen aller Tabellen fragen."""
        return len(self._missing)

    def cut_blobs(self):
        """Wie viele der gelesenen Blobs kürzer sind als ihre Länge oder ganz fehlen."""
        return len(self._cut_blobs)

    def _pointer_chain(self, first, relation_id):
        """``ppg_next``-Kette abgehen; Ergebnis ist die Datenseitenfolge.

        Nullen bleiben als Lücken erhalten – der Index in der Liste ist die
        Sequenznummer, aus der sich Satznummern errechnen. Jede Zeigerseite steht dabei
        für gleich viele Plätze (``pages_per_pointer``), auch wenn sie weniger nennt: Nach
        Löschungen am Ende einer Zeigerseite zählt sie die leeren Plätze nicht mehr mit.
        """
        pages, seen, number = [], set(), first
        while number:
            page = self._named_page(number, P_POINTER) if number not in seen else None
            if page is None:
                self._missing.add(number)              # auch eine Kette, die auf sich zurückführt: Ihr Rest ist nicht zu finden
                break
            sequence, nxt, count, relation = struct.unpack_from('<IIHH', page, 16)
            if relation != relation_id or sequence != len(seen):
                self._missing.add(number)
                break
            seen.add(number)
            pages += [0] * (sequence * self.pages_per_pointer - len(pages))
            count = min(count, (len(page) - POINTER_HEAD) // 4)
            pages += struct.unpack_from(f'<{count}I', page, POINTER_HEAD)
            number = nxt
        return pages

    def _read_pages_relation(self):
        """``RDB$PAGES`` lesen → ``(Relation → ihre erste Pointer-Page, TIP-Seiten)``.

        ``RDB$PAGES`` ist Relation 0; ihre eigene Pointer-Page steht im
        Dateikopf. Damit hängt sich der Rest des Katalogs auf. Ihre Sätze gelten, wie sie
        oben stehen: Den Zustand einer Transaktion kennt erst, wer die TIP-Seiten gefunden hat,
        und die nennt diese Tabelle (Seitentyp 3, je Sequenznummer eine Seite).
        """
        heads, tips = {}, {}
        for place, page_no in enumerate(self._pointer_chain(self.pages_pointer, 0)):
            if not page_no:
                continue
            for _line, flags, _fmt, data in self.raw_records(page_no, 0, place):
                if flags & SKIP_FLAGS:
                    continue
                row = self.decompress(data)
                if len(row) < 18:
                    continue
                page = struct.unpack_from('<I', row, 4)[0]
                relation = struct.unpack_from('<H', row, 8)[0]
                sequence = struct.unpack_from('<I', row, 12)[0]
                page_type = struct.unpack_from('<H', row, 16)[0]
                if page_type == P_POINTER and sequence == 0:
                    heads[relation] = page
                elif page_type == P_TIP:
                    tips[sequence] = page
        return heads, tips

    @property
    def relations(self):
        """Relation-Ids, für die überhaupt Seiten angelegt sind."""
        return set(self._heads)

    def data_pages(self, relation_id):
        """Datenseiten einer Relation; Listenindex = Sequenznummer."""
        if relation_id not in self._pages_of:
            head = self._heads.get(relation_id)
            self._pages_of[relation_id] = self._pointer_chain(head, relation_id) if head else []
        return self._pages_of[relation_id]

    # ------------------------------------------------------------------
    # Transaktionen
    # ------------------------------------------------------------------
    @functools.cached_property
    def _tips(self):
        """Je TIP-Seite, die ``RDB$PAGES`` nennt (Sequenznummer), ihre Zustandsbytes ab Byte 20 – einmal gelesen, nicht über den Seitenpuffer, der sich
        leert. Eine, die es nicht ist oder auf eine andere folgende verweist als ``RDB$PAGES`` (``tip_next``, Byte 16; so prüft es auch Firebird), steht nicht
        darin und fehlt (:meth:`missing_pages`): Welche Sätze abgeschlossen sind, sagt die Datei nicht mehr."""
        tips = {}
        for sequence, number in self._tip_pages.items():
            page = self._named_page(number, P_TIP)
            if page is not None and struct.unpack_from('<I', page, 16)[0] not in (0, self._tip_pages.get(sequence + 1)):
                self._missing.add(number)
            elif page is not None:
                tips[sequence] = page[TIP_HEAD:]
        return tips

    def tra_state(self, tra):
        """Zustand der Transaktion ``tra`` aus den TIP-Seiten (``TRA_ACTIVE`` … ``TRA_COMMITTED``).

        Transaktion 0 gilt als abgeschlossen. ``None``, wenn sich der Zustand nicht lesen lässt (TIP-Seite fehlt,
        ist keine, oder ist zu kurz für diese Transaktion).
        """
        if not tra:
            return TRA_COMMITTED
        sequence, index = divmod(tra, self._per_tip)
        tip = self._tips.get(sequence, b'')
        if index >> 2 >= len(tip):
            return None
        return tip[index >> 2] >> ((index & 3) << 1) & 3

    def version_stats(self):
        """Was beim Lesen der Sätze an ihren Versionen auffiel – ``{'uncommitted', 'unreadable', 'unknown'}``, je die
        Zahl der Sätze (jeder höchstens einmal je Menge, auch wenn die Relation mehrfach gelesen wird).

        * ``uncommitted`` – die oberste Version war nicht abgeschlossen (WISO war geöffnet oder wurde nicht sauber beendet):
          geliefert wurde der letzte abgeschlossene Stand oder, wenn es keinen gibt, nichts.
        * ``unreadable`` – die Kette der Vorversionen ließ sich nicht bis zu einem abgeschlossenen Stand zurückverfolgen
          (Rückzeiger ins Leere, Differenz nicht anwendbar, Schleife), eine Fortsetzung des Satzes fehlt oder sein Format, oder sein Platz
          weist über die Seite hinaus: der Satz fehlt.
        * ``unknown`` – der Zustand einer Transaktion ließ sich nicht lesen: der Satz wurde gelesen, wie er in der Datei steht.

        Die Zahlen entstehen beim Lesen – wer sie braucht, fragt nach dem Lesen aller Tabellen.
        """
        return {'uncommitted': len(self._uncommitted), 'unreadable': len(self._unreadable),
                'unknown': len(self._unknown)}

    def note_unreadable(self, relation_id, place):
        """Der Satz Nr. ``place``, den :meth:`rows` zu dieser Relation liefert, lässt sich nicht deuten (kein Format) – zählt wie einer ohne lesbare
        Version (``unreadable``)."""
        self._unreadable.add((relation_id, place))

    # ------------------------------------------------------------------
    # Sätze
    # ------------------------------------------------------------------
    def _slots(self, page_no, relation_id, place):
        """Belegte Slots einer Datenseite als ``(line, rohbytes)`` – samt Satzkopf. Eine Zeigerseite nennt sie als Seite Nr. ``place`` der Relation:
        Ist sie es nicht, fehlt sie (:meth:`missing_pages`)."""
        page = self._named_page(page_no, P_DATA)
        if page is None:
            return
        sequence, relation, count = struct.unpack_from('<IHH', page, 16)
        if relation != relation_id or sequence != place:
            self._missing.add(page_no)
            return
        count = min(count, (len(page) - 24) // 4)
        for line in range(count):
            offset, length = struct.unpack_from('<HH', page, 24 + line * 4)
            if not length:
                continue
            if length < HEAD or offset + length > len(page):           # kein ganzer Satz auf dieser Seite
                self._unreadable.add(page_no << 16 | line)
                continue
            yield line, page[offset:offset + length]

    def raw_records(self, page_no, relation_id, place):
        """Slots einer Datenseite als ``(line, flags, format, daten)``."""
        for line, record in self._slots(page_no, relation_id, place):
            flags = struct.unpack_from('<H', record, 10)[0]
            head = HEAD_F if flags & R_INCOMPLETE else HEAD
            yield line, flags, record[12], record[head:]

    def slot(self, page_no, line):
        """Rohbytes eines Slots einschließlich Satzkopf."""
        page = self.page(page_no)
        if len(page) < 24 or page[0] != P_DATA:
            return None
        _seq, _relation, count = struct.unpack_from('<IHH', page, 16)
        if line >= count:
            return None
        offset, length = struct.unpack_from('<HH', page, 24 + line * 4)
        if not length or offset + length > len(page):
            return None
        return page[offset:offset + length]

    @staticmethod
    def decompress(data, limit=None):
        """Firebirds RLE.

        Steuerbyte c: ``0`` beendet, ``1..127`` kopiert c Bytes wörtlich,
        ``128..255`` wiederholt das nächste Byte ``256-c`` mal.

        Mehr als ``limit`` Bytes (Vorgabe ``MAX_RECORD_BYTES``, bei jedem Aufruf gelesen) ergeben ``OdsLimit`` – geprüft, bevor angehängt
        wird: Ein Lauf von 128 Wiederholungen je zwei Byte Eingabe machte aus einer kleinen Seite sonst Megabytes.
        """
        room = MAX_RECORD_BYTES if limit is None else limit
        out, i, n = bytearray(), 0, len(data)
        while i < n:
            control = data[i]
            i += 1
            if control == 0:
                break
            if control < 128:
                chunk = data[i:i + control]
                if len(out) + len(chunk) > room:
                    raise OdsLimit()
                out += chunk
                i += control
            else:
                if i >= n:
                    break
                if len(out) + 256 - control > room:
                    raise OdsLimit()
                out += bytes(data[i:i + 1]) * (256 - control)
                i += 1
        return bytes(out)

    def _assemble(self, page_no, line, flags, data):
        """Fragmentkette eines übergroßen Satzes zusammensetzen.

        Der ganze Satz hat höchstens ``MAX_RECORD_BYTES`` entpackt, die Kette höchstens ``MAX_FRAGMENTS`` Glieder, und jedes Fragment steht
        nur einmal darin (``OdsLimit``): Eine Kette, die auf sich zurückführt, ergäbe sonst den Satz viele tausend Mal. ``None``, wenn eine
        Fortsetzung fehlt oder zu kurz ist: Der Rest des Satzes ist verloren, und ein halber Satz sähe aus wie einer mit leeren Feldern."""
        out = bytearray(self.decompress(data))
        seen = {page_no << 16 | line}
        guard = 0
        while flags & R_INCOMPLETE:
            if guard == MAX_FRAGMENTS:
                raise OdsLimit()
            guard += 1
            record = self.slot(page_no, line)
            if record is None or len(record) < HEAD_F:
                return None
            page_no = struct.unpack_from('<I', record, F_PAGE_OFF)[0]
            line = struct.unpack_from('<H', record, F_LINE_OFF)[0]
            if not page_no:
                return None
            if page_no << 16 | line in seen:
                raise OdsLimit()
            seen.add(page_no << 16 | line)
            fragment = self.slot(page_no, line)
            if fragment is None or len(fragment) < HEAD:
                return None
            flags = struct.unpack_from('<H', fragment, 10)[0]
            head = HEAD_F if flags & R_INCOMPLETE else HEAD
            out += self.decompress(fragment[head:], MAX_RECORD_BYTES - len(out))
        return bytes(out)

    @staticmethod
    def _head(record):
        """Satzkopf: ``(Transaktion, Rückzeiger-Seite, Rückzeiger-Zeile, Flags, Format, Beginn der Nutzdaten)``."""
        tra, b_page, b_line, flags, fmt = _RECORD_HEAD.unpack_from(record)
        if flags & R_INCOMPLETE:
            start = HEAD_F
        elif flags & R_LONG_TRANUM:
            start = HEAD_LONG
        else:
            start = HEAD
        if flags & R_LONG_TRANUM and len(record) >= HEAD_LONG:
            tra |= struct.unpack_from('<H', record, TRA_HIGH_OFF)[0] << 32
        return tra, b_page, b_line, flags, fmt, start

    def rows(self, relation_id):
        """Sätze einer Relation als ``(format, rohbytes)`` – je Satz sein letzter abgeschlossener Stand.

        Ist die oberste Version eines Satzes nicht abgeschlossen (aktiv, limbo, tot), gilt die Vorversion, die es ist; einen Satz,
        den es nie abgeschlossen gab, liefert der Leser nicht, einen abgeschlossen gelöschten auch nicht, ebenso wenig einen, dessen
        Fortsetzung fehlt (``unreadable``). Was dabei auffällt, zählt :meth:`version_stats`.
        """
        last_tra = last_state = None
        for place, page_no in enumerate(self.data_pages(relation_id)):
            if not page_no:
                continue
            for line, record in self._slots(page_no, relation_id, place):
                tra, _b_page, _b_line, flags, fmt, head = self._head(record)
                if flags & NOT_A_RECORD:
                    continue
                if tra != last_tra:
                    last_tra, last_state = tra, self.tra_state(tra)
                if last_state is None:
                    self._unknown.add(page_no << 16 | line)
                elif last_state != TRA_COMMITTED:
                    found = self._older_version(page_no, line, record)
                    if found is not None:
                        yield found
                    continue
                if not flags & R_DELETED:
                    data = self._assemble(page_no, line, flags, record[head:])
                    if data is None:
                        self._unreadable.add(page_no << 16 | line)
                    else:
                        yield fmt, data

    def _older_version(self, page_no, line, record):
        """Der letzte abgeschlossene Stand eines Satzes, dessen oberste Version es nicht ist, als ``(format, rohbytes)``.

        Von der obersten Version geht es über die Rückzeiger zurück, bis eine Version abgeschlossen ist. Ist die
        neuere Version ``R_DELTA``, hält die Vorversion nur eine Differenz zu ihr (:func:`apply_diff`), sonst einen
        ganzen Satz. Eine abgeschlossen gelöschte Version, ein fehlender Rückzeiger (der Satz wurde nie abgeschlossen
        angelegt): ``None``. ``None`` auch, wenn die Kette beschädigt ist (``unreadable``): ein Rückzeiger ins Leere
        oder auf etwas, das keine Version ist, eine Differenz, die sich nicht anwenden lässt, eine Schleife oder eine
        Kette über ``MAX_VERSIONS``.
        """
        key = page_no << 16 | line
        self._uncommitted.add(key)
        seen = {key}
        _tra, b_page, b_line, flags, _fmt, head = self._head(record)
        # die Daten der Version, bei der die Suche steht (None: ein Löschvermerk hat keine, oder eine Fortsetzung fehlt)
        data = None if flags & R_DELETED else self._assemble(page_no, line, flags, record[head:])
        for _ in range(MAX_VERSIONS):
            if not b_page:
                return None
            prior = self.slot(b_page, b_line)
            if prior is None or len(prior) < HEAD or b_page << 16 | b_line in seen:
                break
            seen.add(b_page << 16 | b_line)
            p_tra, p_b_page, p_b_line, p_flags, p_fmt, p_head = self._head(prior)
            if p_flags & (R_FRAGMENT | R_BLOB | R_DAMAGED):
                break
            stored = None if p_flags & R_DELETED else self._assemble(b_page, b_line, p_flags, prior[p_head:])
            if flags & R_DELTA:
                stored = None if data is None or stored is None else apply_diff(stored, data)
                if stored is None:
                    break
            data = stored
            state = self.tra_state(p_tra)
            if state is None:
                self._unknown.add(key)
                state = TRA_COMMITTED
            if state == TRA_COMMITTED:
                if p_flags & R_DELETED:
                    return None
                if data is None:
                    break
                return p_fmt, data
            b_page, b_line, flags = p_b_page, p_b_line, p_flags
        self._unreadable.add(key)
        return None

    # ------------------------------------------------------------------
    # Blobs
    # ------------------------------------------------------------------
    def blob(self, relation_id, record_number):
        """Blobinhalt über ``(Relation, Satznummer)``; Segmentköpfe entfernt.

        ``blh`` ist natürlich ausgerichtet: ``level`` bei 12, ``count`` bei 16,
        ``length`` bei 20, ``sub_type`` bei 24 – Nutzdaten bzw. Seitenvektor
        ab 28. Ein Blob, der fehlt oder kürzer ist als seine Länge, zählt in :meth:`cut_blobs`.
        """
        if not relation_id and not record_number:
            return b''                                       # der leere Verweis
        pages = self.data_pages(relation_id)
        sequence, line = divmod(record_number, self.max_records)
        record = self.slot(pages[sequence], line) if sequence < len(pages) and pages[sequence] else None
        if record is None or len(record) < 28 or not struct.unpack_from('<H', record, 10)[0] & R_BLOB:
            self._cut_blobs.add((relation_id, record_number))
            return b''
        level = record[12]
        segments, length = struct.unpack_from('<II', record, 16)
        streamed = struct.unpack_from('<H', record, 10)[0] & R_STREAM
        # Echte Blobs belegen jede Seite einmal und füllen genau ihre Länge, dazu zwei Bytes je Segment; ein Strom hat keine Segmente. Eine Seite
        # Spielraum genügt damit. Gegen ``MAX_BLOB_BYTES`` zählt beides zusammen, also ist auch der Strom begrenzt.
        size = length if streamed else length + 2 * segments
        if size > MAX_BLOB_BYTES:
            raise OdsLimit()
        stream = record[28:] if level == 0 else self._blob_pages(record, level, size + self.page_size)
        content = bytes(stream[:length]) if streamed else self._unsegment(stream, length)
        if len(content) < length:
            self._cut_blobs.add((relation_id, record_number))
        return content

    def _blob_pages(self, record, level, limit):
        """Blobseiten einsammeln (Level 1 direkt, Level 2 über Zeigerseiten). Jede nennt die erste Seite ihres Blobs (Byte 16, im Satz Byte 0) und
        ihren Platz darin (Byte 20); eine, die eine andere ist, fehlt (:meth:`missing_pages`) – sonst stünde der Text eines anderen Satzes da.

        Jede Seite wird nur einmal gelesen und der Strom ist höchstens ``limit`` Bytes lang (``OdsLimit``): Ein Verzeichnis, das dieselbe
        Seite beliebig oft nennt, ergäbe sonst – über zwei Ebenen – ein Vielfaches der Datei."""
        out = bytearray()
        seen = set()
        lead, place = struct.unpack_from('<I', record, 0)[0], 0        # die erste Seite des Blobs und der Platz der nächsten mit Inhalt

        def blob_page(number, sequence=None):
            """Die Blobseite ``number`` – ``None``, wenn es keine dieses Blobs ist (mit Inhalt: an diesem Platz) –, jede Seite höchstens einmal."""
            if number in seen:
                raise OdsLimit()
            seen.add(number)
            page = self._named_page(number, P_BLOB)
            if page is not None and (struct.unpack_from('<I', page, 16)[0] != lead
                                     or sequence not in (None, struct.unpack_from('<I', page, 20)[0])):
                self._missing.add(number)
                return None
            return page

        def add(number):
            page = blob_page(number, place)
            if page is not None:
                out.extend(page[28:28 + struct.unpack_from('<H', page, 24)[0]])
                if len(out) > limit:
                    raise OdsLimit()

        count = (len(record) - 28) // 4
        for page_no in struct.unpack_from(f'<{count}I', record, 28):
            if not page_no:
                continue
            if level == 1:
                add(page_no)
                place += 1
                continue
            page = blob_page(page_no)
            if page is None:
                continue
            used = min(struct.unpack_from('<H', page, 24)[0], len(page) - 28)
            for inner in struct.unpack_from(f'<{used // 4}I', page, 28):
                if inner:
                    add(inner)
                    place += 1
        return bytes(out)

    @staticmethod
    def _unsegment(stream, length):
        """Blobs speichern Segmente mit 2-Byte-Längenpräfix."""
        out, i = bytearray(), 0
        while i + 2 <= len(stream) and len(out) < length:
            size = struct.unpack_from('<H', stream, i)[0]
            i += 2
            out += stream[i:i + size]
            i += size
        return bytes(out[:length])
