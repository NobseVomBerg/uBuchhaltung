# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Textexporte der WISO-Übernahme: Sätze einer Datei lesen und in den Büchern wiederfinden – rein, ohne Datenbankzugriff und ohne Uhr.

* :func:`read_records` liest die Sätze. Einer mit zu vielen oder zu wenigen Feldern wird genannt statt gelesen: Seine Werte stünden in den falschen
  Spalten, auch der Betrag. Ein Anführungszeichen ohne Ende kostet nur seinen Satz, nicht den Rest der Datei.
* :func:`recognise` sagt, welche Zeilen des Fibu-Exports schon in den Büchern stehen – auch, wenn dort noch ein Konto fehlt oder die App den Satz
  inzwischen anders liest. Was keine Buchung hat, legt der Import an; was vielleicht eine hat, der ein Konto fehlt, nennt er.
* :func:`assign` sagt, welche Buchungen eine Zeile des Tabellen-Exports ergänzt, :func:`additions`, was sie dort einträgt: nur in leere Felder. Kommen
  mehrere in Frage, keine.

Geschrieben wird in ``db/wiso_import.py``; mit denselben Vergleichen (:func:`comparable`, :func:`same_rate`) erkennt auch der Import aus der WISO-Datenbank
Buchungen wieder.
"""
import csv
import functools
import re
import unicodedata
from collections import defaultdict, deque, namedtuple

from money import FACTOR
from .datev_keys import percent
from .matching import FORM_LIQUID_FIRST, FORM_MIRROR_COA, FORM_MIRROR_LEGACY, FORM_PURPOSE_FIRST, MIRROR_FORMS

#: So viele Zeilen darf ein Satz höchstens haben (ein Verwendungszweck des Tabellen-Exports hat etwa zehn)
MAX_RECORD_LINES = 100
#: Die Spalte mit dem Datum in den beiden Exporten. An einem Datum darin (vielleicht mit Uhrzeit) ist zu erkennen, wo ein Satz beginnt. Ein Anführungszeichen
#: nur dahinter beendet einen Text, dessen letzte Zeile ein Datum ist
_DATE_COLUMNS = ('DATUM', 'Buchungsdatum')
_DATE = r'\d{1,2}\.\d{1,2}\.\d{4}(?: \d{1,2}(?::\d{1,2}){1,2})?'
_DATE_FIELD = f'(?:"{_DATE}"|{_DATE}) *;'
#: Die letzte Zeile des Tabellen-Exports, die Fußzeile, beginnt mit der Zahl der Sätze
_FOOTER = re.compile(r'"?-?\d+"?(;|$)')
#: Beträge dieser Formen tragen eine Geldrichtung (Umbuchungen und Spiegel nicht)
_DIRECTED = (FORM_LIQUID_FIRST, FORM_PURPOSE_FIRST)
#: Ein kürzerer Text sagt nichts, wenn er in einem anderen vorkommt
_MIN_PART = 4


# ── Vergleichen ──────────────────────────────────────────────────────────────
def squash(value):
    """Leerraum zusammenfassen: „RE  12“ und „RE 12“ gelten als dieselbe Beleg-Nr."""
    return ' '.join((value or '').split())


def comparable(value):
    """Text für den Vergleich: Leerraum zusammengefasst, Groß-/Kleinschreibung egal.

    Das Auslassungszeichen „…“ zählt als Leerraum: In der WISO-Datenbank ist es das Byte
    0x85, das als latin-1 gelesen ein Zeilentrenner (U+0085) ist und schon beim Lesen der
    Datenbank wie Leerraum behandelt wird – der Text kommt von dort ohne „…“ an."""
    return squash((value or '').replace('\u2026', ' ').replace('\x85', ' ')).casefold()


def as_csv_text(value):
    """Text eines Datenbank-Satzes in der Lesart der CSV – nur für den Vergleich.

    Die CSV wird als cp1252 gelesen, die WISO-Datenbank als latin-1: „€“, „–“, „…“ und
    andere Zeichen aus 0x80–0x9F kämen von dort als Steuerzeichen an und glichen nie dem
    Text der CSV-Zeile. Vor dem Zusammenfassen des Leerraums anwenden (U+0085 gälte
    sonst als Leerraum). Am gespeicherten Text ändert sich nichts; was sich nicht nach
    latin-1 kodieren lässt, bleibt, wie es ist.
    """
    value = value or ''
    try:
        return value.encode('latin-1').decode('cp1252', 'replace')
    except UnicodeEncodeError:
        return value


def same_rate(stored, fresh) -> bool:
    """Trägt die Zeile der App denselben Steuersatz wie der Satz der WISO-Übernahme? Verglichen wird die Prozentzahl auf
    zwei Stellen (``datev_keys.percent``: 0.19 und 19 sind gleich); kein Satz und 0 % gelten als gleich. Nur dann darf der
    BU-Schlüssel des Satzes an die vorhandene Zeile: Er gehört zu dem Steuersatz, für den WISO ihn geschrieben hat."""
    return percent(stored) == percent(fresh)


# ── Sätze lesen ──────────────────────────────────────────────────────────────
def _record(lines, place, most):
    """Der Satz, der in Zeile ``place`` beginnt: ``(Felder, Zahl seiner Zeilen)``, ``(None, 1)`` für einen, den der Leser ablehnt. Ein Feld in
    Anführungszeichen darf über höchstens ``most`` Zeilen gehen."""
    reader = csv.reader((line + '\n' for line in lines[place:place + most]), delimiter=';', quotechar='"')
    try:
        return next(reader, []), reader.line_num
    except csv.Error:                                  # ein Feld über der Grenze des Lesers
        return None, 1


def _start_of_record(columns):
    """Die Probe, ob in einer Zeile der Datei ein Satz beginnt: an einem Datum in dessen Spalte. Hat die Datei keine, könnte es jede sein."""
    place = next((place for place, name in enumerate(columns) if name in _DATE_COLUMNS), None)
    return re.compile('' if place is None else r'(?:[^;]*;){%d}' % place + _DATE_FIELD).match


def read_records(text, multiline=(), footer=False):
    """``(Spalten, Sätze)`` einer Datei mit ``;`` als Trenner. Ein Satz ist ``(Nummer, {Spalte: Wert}, '')`` oder, nicht gelesen, ``(Nummer, None,
    Grund)``; die Nummern zählen die Sätze ab 1, ohne Kopf und Leerzeilen. ``footer``: Die letzte Zeile ist kein Satz, wenn sie mit einer Zahl beginnt.

    ``multiline`` sind die Spalten, deren Text Zeilenumbrüche haben darf. Ein Satz endet spätestens, wo der nächste beginnt: Fehlt ein
    Anführungszeichen, reichte er sonst bis zum nächsten, und dieser läse sich mit dem Betrag eines anderen. Was hinter einem nicht gelesenen Satz steht
    und selbst keiner ist, gilt als sein Rest; der Grund zählt es mit – keine Zeile der Datei geht verloren, ohne genannt zu sein."""
    lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    columns = [name.strip().strip('"\'') for name in _record(lines, 0, 1)[0] or ()]
    starts = _start_of_record(columns)

    def whole(place):
        """Steht in dieser Zeile allein ein ganzer Satz?"""
        return len(_record(lines, place, 1)[0] or ()) == len(columns)

    while lines and not lines[-1].strip():
        lines.pop()
    end = len(lines)
    if footer and end > 1 and _FOOTER.match(lines[-1]) and (whole(end - 1) or ';' not in lines[-1]):
        end -= 1
    records, place = [], 1
    while place < end:
        if not lines[place].strip():
            place += 1
            continue
        fields, used = _record(lines, place, MAX_RECORD_LINES)
        if fields is None or any(starts(line) for line in lines[place + 1:place + used]) or (
                len(fields) == len(columns) and any('\n' in value for name, value in zip(columns, fields) if name not in multiline)):
            reason = 'ein Anführungszeichen ohne Ende – nicht gelesen'
        elif len(fields) != len(columns):
            reason = f'{len(fields)} Felder statt {len(columns)} – nicht gelesen (ein Semikolon oder Anführungszeichen im Text?)'
        else:
            reason = ''
        place += 1 if reason else used
        if reason:
            rest = 0
            while place < end and not starts(lines[place]) and not whole(place):
                rest += bool(lines[place].strip())
                place += 1
            if rest:
                reason += ', ebenso die folgende Zeile' if rest == 1 else f', ebenso die {rest} folgenden Zeilen'
        records.append((len(records) + 1, None if reason else {name: value.strip() for name, value in zip(columns, fields)}, reason))
    return columns, records


# ── Fibu-Export: Was steht schon in den Büchern? ─────────────────────────────
#: Eine Zeile der Datei. ``minor`` ist ihr Betrag, wie der Import ihn schriebe, ``legacy`` der, mit dem eine ältere Version sie gespeichert hat (Konten
#: 1000–1099 galten als Kasse), oder ``None``; ``coa``/``counter`` sind ``None``, wo der Kontenrahmen die Nummer nicht kennt
Line = namedtuple('Line', 'doc date coa counter minor form text rate legacy')
#: Eine Buchung der App. ``entry``: ein Buchungssatz (keine Bankbewegung), ``mirror``: von der App selbst als Spiegel angelegt, ``parent``: die Bewegung,
#: unter der sie steht
Stored = namedtuple('Stored', 'id doc date coa counter minor form text rate entry mirror parent', defaults=(None,))
#: ``how``: ``same`` (Konto und Betrag gleich), ``stock``/``twin`` (Betrag bzw. Vorzeichen einer älteren Lesart), ``moved`` (in der App auf einem anderen
#: eigenen Konto), ``open`` (eine Kontoseite war leer, oder die App liest den Satz inzwischen anders), ``unclear`` (der Buchung fehlt ein Konto, und welches,
#: steht nicht fest: :func:`_hold`), ``held`` (die Zeile hat keine Buchung, könnte aber eine solche sein). ``rivals``: bei ``unclear`` die Stellen aller
#: Zeilen, die in Frage kommen
Match = namedtuple('Match', 'row how rivals', defaults=((),))


_comparable = functools.lru_cache(maxsize=4096)(comparable)
_percent = functools.lru_cache(maxsize=256)(percent)


@functools.lru_cache(maxsize=4096)
def _readings(text):
    """Der Text einer Buchung für den Vergleich, wie er dasteht und in der Lesart der CSV."""
    return comparable(text), comparable(as_csv_text(text))


def _text_gap(line, row):
    """Wie weit gehen die Texte auseinander? 0: derselbe, 1: einer fehlt, 2: zwei verschiedene."""
    wanted, known = _comparable(line.text), _readings(row.text)
    return 0 if wanted in known else 2 if wanted and known[0] else 1


def _place(item):
    """Wo eine Zeile oder Buchung gesucht wird: Beleg-Nr., Tag und Betrag ohne Vorzeichen."""
    return item.doc, item.date, abs(item.minor)


def _sides(line, row):
    return (line.coa, row.coa), (line.counter, row.counter)


def _one_side(line, row):
    """Gleicht wenigstens eine Kontoseite?"""
    return any(None not in pair and pair[0] == pair[1] for pair in _sides(line, row))


def _closeness(line, row):
    """Wie viel gleicht an einer Buchung, die in Frage kommt? Zuerst zählen die Konten (ein gleiches mehr als ein unbekanntes, das mehr als ein anderes),
    dann Vorzeichen, Text und Steuersatz."""
    sides = sum(1 if None in pair else 2 * (pair[0] == pair[1]) for pair in _sides(line, row))
    return sides, line.minor == row.minor, -_text_gap(line, row), _percent(row.rate) == _percent(line.rate)


def _content(item):
    """Alles, was an einer Zeile und an ihrer Buchung gleich ist, wenn niemand sie geändert hat."""
    return _place(item), item.coa, item.counter, item.minor, _comparable(item.text), _percent(item.rate)


def _same(line, row, _own):
    return (row.coa, row.minor) == (line.coa, line.minor)


def _older_stock(line, row, _own):
    return row.entry and (row.coa, row.counter, row.minor) == (line.coa, line.counter, line.legacy)


def _older_mirror(line, row, _own):
    return (row.entry and line.form == FORM_MIRROR_COA and row.form == FORM_MIRROR_LEGACY and bool(line.doc) and None not in (line.coa, line.counter)
            and (row.coa, row.counter, row.minor) == (line.coa, line.counter, -line.minor))


def _moved(line, row, own):
    """Dieselbe Buchung auf einem anderen eigenen Konto: In der App lässt sich das Bankkonto einer Buchung wechseln. Die eine Seite gleicht, auf der anderen
    stehen zwei verschiedene Zahlungskonten."""
    changed = [pair for pair in _sides(line, row) if pair[0] != pair[1]]
    twin = line.form == FORM_MIRROR_COA and row.form == FORM_MIRROR_LEGACY and row.minor == -line.minor
    return row.entry and len(changed) == 1 and own.issuperset(changed[0]) and (twin or row.minor in (line.minor, line.legacy))


def _differences(line, row):
    """In wie vielen Punkten weichen Text und Steuersatz ab?"""
    return (_text_gap(line, row) > 0) + (_percent(row.rate) != _percent(line.rate))


def _may_be(line, row):
    """Kann es dieselbe Buchung sein, wenn beim früheren Import ein Konto noch nicht bekannt war (leere Seite) oder kein Zahlungskonto (andere Form, vielleicht
    andere Richtung)? Zwei Spiegel sind nie dasselbe in anderer Form: Dort sagt das Vorzeichen, wohin das Geld ging (:func:`_older_mirror`)."""
    if not row.entry or row.mirror or any(None not in pair and pair[0] != pair[1] for pair in _sides(line, row)):
        return False
    return row.minor == line.minor if row.form == line.form else not {row.form, line.form} <= set(MIRROR_FORMS)


def agrees(line, row):
    """Widerspricht an der Buchung nichts der Zeile, auch Text und Steuersatz nicht?"""
    return _may_be(line, row) and not _differences(line, row)


def lacks_account(line, row):
    """Hat die Buchung eine leere Kontoseite, zu der die Zeile das Konto kennt?"""
    return (row.coa is None and line.coa is not None) or (row.counter is None and line.counter is not None)


def fillable(line, row):
    """Fehlt der Buchung ein Konto, das ihre Zeile kennt, und bliebe sie mit ihm in ihrer Form?"""
    return lacks_account(line, row) and row.form == line.form


def _open(line, row, _own):
    """Nichts widerspricht sich. Kennt der Kontenrahmen ein Konto der Zeile nicht, das die Buchung schon hat, braucht es dazu Beleg-Nr. oder Text."""
    return agrees(line, row) and bool(
        line.doc or _comparable(line.text) or lacks_account(line, row) or (line.coa, line.counter) == (row.coa, row.counter))


def _edited(line, row, own):
    """Passt die Buchung in genau einem Punkt nicht zur Zeile: Text, Steuersatz oder eigenes Konto? Alles das lässt sich in der App ändern (einen leeren Text
    füllt auch der Tabellen-Export). Ohne Beleg-Nr. dürfen es nicht zwei verschiedene Texte sein."""
    moved = [pair for pair in _sides(line, row) if None not in pair and pair[0] != pair[1]]
    return (row.entry and not row.mirror and row.minor == line.minor and len(moved) + _differences(line, row) == 1
            and all(own.issuperset(pair) for pair in moved) and bool(line.doc or _text_gap(line, row) < 2))


def _changed(line, row, own):
    """Der Buchung fehlt ein Konto, das die Zeile nennt, und in einem Punkt ist sie geändert: zu wenig, um es einzutragen, und zu viel, um sie ein zweites Mal
    anzulegen."""
    return lacks_account(line, row) and _edited(line, row, own)


#: Woran eine Buchung zu erkennen ist, das Sicherste zuerst. Der letzte Weg gilt nur für Zeilen und Buchungen, die kein anderer zusammenbringt
_WAYS = (('same', _same), ('stock', _older_stock), ('twin', _older_mirror), ('moved', _moved), ('open', _open), ('open', _changed))


def _countable(stored):
    """Die Buchungen, die für eine Zeile stehen können: jeder Buchungssatz, eine Bankbewegung nur mit Beleg-Nr. und Konto – sonst gälte ein Satz, dessen Konto
    der Kontenrahmen nicht kennt, als schon da. Eine Bewegung und ihr Satz mit demselben Beleg, Konto und Betrag sind EIN Vorgang: Es zählt der Satz."""
    entries = {(row.parent, _place(row), row.coa, row.minor) for row in stored if row.entry and row.parent is not None}
    return [row for row in stored if row.entry or (row.doc and row.coa is not None and (row.id, _place(row), row.coa, row.minor) not in entries)]


def _only_account_missing(lines, kinds):
    """Zeilen und Buchungen, die sich bis auf eine leere Kontoseite ganz gleichen und für die nichts anderes in Frage kommt, als Paare. Der Vergleich jeder mit
    jeder (:func:`recognise`) brächte dieselben zusammen; bei Hunderten gleicher Beträge an einem Tag dauerte er lange."""
    def key(item, text):
        return _place(item), item.minor, text, _percent(item.rate)

    by_line, by_kind = defaultdict(list), defaultdict(list)
    for line in lines:
        by_line[key(line, _comparable(line.text))].append(line)
    for kind in kinds:
        for text in set(_readings(kind.text)):
            by_kind[key(kind, text)].append(kind)
    accounts = {(_place(kind), kind.coa, kind.counter) for kind in kinds}
    for place, (line, *more) in by_line.items():
        kind = by_kind[place][0] if len(by_kind.get(place, ())) == 1 else None
        if (kind and not more and None in (kind.coa, kind.counter) and _one_side(line, kind) and _open(line, kind, ())
                and (_place(line), line.coa, line.counter) not in accounts                                # eine, die in beiden Konten gleicht, geht vor
                and all(by_line.get(key(kind, text), [line]) == [line] for text in _readings(kind.text))):
            yield line, kind


def recognise(lines, stored, own):
    """Je Zeile der Datei ihre Buchung (:class:`Match`) oder ``None`` – sie steht noch nicht in den Büchern. ``own`` sind die Konten (``COA_ID``) der
    eigenen Zahlungskonten.

    Gesucht wird unter derselben Beleg-Nr. und demselben Datum (:func:`_countable`). **Jede Buchung dient höchstens einer Zeile**, und was am meisten
    gleicht, findet zuerst zusammen, über alle Zeilen hinweg – sonst nähme eine Zeile, deren Buchung in der App gelöscht ist, die einer anderen. Dazu kommt,
    was danach übrig ist: ``(Tag, Betrag ohne Vorzeichen) → Buchungssätze``, die die Datei so nicht kennt (für :func:`alike` und :func:`surplus`)."""
    waiting, rest = defaultdict(deque), defaultdict(lambda: defaultdict(deque))         # gleiche Zeilen und gleiche Buchungen zusammengefasst
    for index, line in enumerate(lines):
        waiting[line].append(index)
    for row in _countable(stored):
        rest[_place(row)][row._replace(id=None, parent=None)].append(row)
    found = [None] * len(lines)

    def pair(line, kind, how):
        rows = rest[_place(kind)][kind]
        while waiting[line] and rows:
            found[waiting[line].popleft()] = Match(rows.popleft(), how)

    unchanged = defaultdict(list)                      # fast jede Zeile, wenn dieselbe Datei noch einmal kommt: ohne jede mit jeder zu vergleichen
    for kinds in rest.values():
        for kind in kinds:
            unchanged[_content(kind)].append(kind)
    for line in waiting:
        for kind in unchanged.get(_content(line), ()):
            pair(line, kind, 'same')
    for line, kind in _only_account_missing([line for line, left in waiting.items() if left], [kind for kinds in rest.values() for kind, rows in kinds.items() if rows]):
        pair(line, kind, 'same' if _same(line, kind, own) else 'open')
    pairs = [((fits is not _changed, *_closeness(line, kind), -order), line, kind, how) for line, left in waiting.items() if left
             for kind, rows in rest.get(_place(line), {}).items() if rows
             for order, (how, fits) in enumerate(_WAYS) if fits(line, kind, own)]
    for _rank, line, kind, how in sorted(pairs, key=lambda entry: entry[0], reverse=True):
        pair(line, kind, how)
    _hold(lines, found, own)
    left = defaultdict(list)
    for (_doc, date, minor), kinds in rest.items():
        left[date, minor] += [row for rows in kinds.values() for row in rows if row.entry and not row.mirror]
    return found, left


def _hold(lines, found, own):
    """Eine leere Kontoseite bekommt ihr Konto nur, wenn es feststeht – **nie lockern**. Sonst wird die Buchung ``unclear``, und eine Zeile ohne Buchung, die
    ebenso diese sein könnte, ``held``: Legte der Import sie an, stünde derselbe Vorgang vielleicht zweimal da, und der nächste Lauf hielte die Frage für
    beantwortet.

    Fest steht es, wenn der Zeile nichts an der Buchung widerspricht, Beleg-Nr., Text oder die andere Kontoseite sie nennt und keine Zeile, die auch zu ihr
    passt, dort ein anderes Konto hat. Dazu zählt jede, der die Buchung ebenso gleicht – auch eine, die selbst schon gebucht ist: Deren Buchung kann in der
    App ein anderes Konto bekommen haben. Und jede, die keine eigene hat, die ihr ganz gleicht, wenn sie es nach einer Änderung in der App sein kann."""
    where, same, loose = {}, defaultdict(list), defaultdict(dict)       # Zeile → ihre Stellen; Beleg, Tag, Betrag (und Text, Satz) → verschiedene Zeilen
    for index, (line, match) in enumerate(zip(lines, found)):
        if line not in where:
            same[_place(line), _comparable(line.text), _percent(line.rate)].append(line)
        where.setdefault(line, []).append(index)
        if match is None or _differences(line, match.row) or any(None not in pair and pair[0] != pair[1] for pair in _sides(line, match.row)):
            loose[_place(line)][line] = None
    for index, match in enumerate(found):
        if match is None or match.how == 'held' or not fillable(lines[index], match.row):
            continue
        line, row = lines[index], match.row
        rivals = {line, *(other for text in _readings(row.text) for other in same.get((_place(row), text, _percent(row.rate)), ()) if _may_be(other, row)),
                  *(other for other in loose.get(_place(row), ()) if _edited(other, row, own))}
        missing = {tuple(account for account, known in ((other.coa, row.coa), (other.counter, row.counter)) if known is None) for other in rivals}
        named = line.doc or _comparable(line.text) or _one_side(line, row)
        if len(missing) == 1 and named and agrees(line, row):
            continue
        found[index] = Match(row, 'unclear', tuple(sorted(place for other in rivals for place in where[other])))
        for place in found[index].rivals:
            if found[place] is None:
                found[place] = Match(row, 'held')


def alike(line, left):
    """Die übrigen Buchungen (``left`` aus :func:`recognise`), die einer neuen Zeile gleichen – vielleicht dieselbe, in der App geändert, das weiß nur der Nutzer.
    Tag und Betrag gleichen immer; dazu die Beleg-Nr. oder der Text oder, wo sich keine zwei Konten widersprechen, eine Kontoseite. Weicht die Beleg-Nr. ab
    (nachgetragen oder geändert), müssen es der Text oder beide Konten sein."""
    def similar(row):
        if line.doc and line.doc == row.doc:
            return True
        same_text = bool(_comparable(line.text)) and not _text_gap(line, row)
        if line.doc != row.doc:
            return same_text or None not in (line.coa, line.counter) and (line.coa, line.counter) == (row.coa, row.counter)
        return not _text_gap(line, row) or _one_side(line, row) and all(None in pair or pair[0] == pair[1] for pair in _sides(line, row))
    return [row for row in left.get((line.date, abs(line.minor)), ()) if similar(row)]


def surplus(lines, left):
    """Die übrigen Buchungen, denen ein Konto fehlt und deren Zeile schon eine andere hat: Ältere Versionen haben einen Satz ein zweites Mal angelegt, sobald der
    Kontenrahmen sein Konto kannte."""
    return [row for line in dict.fromkeys(lines) for row in left.get((line.date, abs(line.minor)), ())
            if row.doc == line.doc and None in (row.coa, row.counter) and _open(line, row, ())]


# ── Tabellen-Export: Welche Buchung ergänzt eine Zeile? ──────────────────────
#: Eine Zeile: ein Kontoumsatz. ``coa`` ist das Konto zu ihrer Kategorie oder ``None``
Row = namedtuple('Row', 'doc minor text recipient iban coa')
Booking = namedtuple('Booking', 'id today doc minor text recipient iban coa entry form parent counter', defaults=(None,))
#: Die Buchungen eines Kontoumsatzes; ``split``: Er ist auf mehrere verteilt (oder eine Bewegung mit ihren Sätzen)
Target = namedtuple('Target', 'bookings split')
#: Mehrere Buchungen kommen für eine Zeile in Frage oder mehrere Zeilen für eine Buchung
AMBIGUOUS = 'ambiguous'


def _numbers(doc):
    """Die Beleg-Nummern eines Feldes: „25F009, 25F073“ nennt zwei."""
    return {part.strip() for part in (doc or '').split(',') if part.strip()}


@functools.lru_cache(maxsize=4096)
def squeezed(text):
    """Text ohne Leerraum: Die beiden Exporte brechen denselben Verwendungszweck verschieden um."""
    return ''.join(unicodedata.normalize('NFC', text or '').split()).casefold()


#: Wie gut der Verwendungszweck einer Zeile zu einer ihrer Buchungen passt: gleich, einer steckt im anderen, eine Seite hat keinen, sie widersprechen sich
_EQUAL, _PART, _WITHOUT, _DIFFERENT = 3, 2, 1, 0


def _text_grade(target, row):
    wanted, known = squeezed(row.text), [text for text in map(squeezed, (booking.text for booking in target.bookings)) if text]
    if not wanted or not known:
        return _WITHOUT
    if wanted in known:
        return _EQUAL
    return _PART if any(min(len(wanted), len(text)) >= _MIN_PART and (wanted in text or text in wanted) for text in known) else _DIFFERENT


def _amount_fits(minor, directed, row, spare=0):
    """Derselbe Betrag? Trägt er eine Geldrichtung, muss es die der Zeile sein – sonst wäre eine Erstattung ihre Zahlung."""
    return abs((minor if directed else abs(minor)) - (row.minor if directed else abs(row.minor))) <= spare


def _directed(booking):
    return not booking.entry or booking.form in _DIRECTED


class Day:
    """Die Buchungen eines Tags (dazu die Sätze unter seinen Bankbewegungen, gleich welchen Tags) – einmal geordnet für alle Zeilen dieses Tags."""

    def __init__(self, bookings):
        self._by_id = {booking.id: booking for booking in bookings}
        self._children = defaultdict(list)             # Bewegung -> ihre Sätze
        self._named = defaultdict(list)                # Beleg-Nummer -> Buchungen; ``None``: die ohne
        for booking in bookings:
            if booking.parent is not None:
                self._children[booking.parent].append(booking)
            if booking.today:
                for number in _numbers(booking.doc) or (None,):
                    self._named[number].append(booking)

    def _whole(self, booking):
        """Der ganze Umsatz, zu dem die Buchung gehört: die Bewegung mit allen Sätzen – oder sie allein."""
        parent = self._by_id.get(booking.parent)
        if parent is not None and abs(parent.minor) == abs(booking.minor):
            booking = parent
        members = (booking, *self._children.get(booking.id, ()))
        return Target(members, len(members) > 1)

    def _targets(self, bookings):
        found = map(self._whole, bookings)
        return list({frozenset(booking.id for booking in target.bookings): target for target in found}.values())

    @staticmethod
    def _together(row, members):
        """Alle Sätze zusammen, wenn ihre Summe der Betrag der Zeile ist (auf einen halben Cent: Die Datenbank führt vier Nachkommastellen)."""
        fits = members and _amount_fits(sum(booking.minor for booking in members), all(map(_directed, members)), row, spare=FACTOR // 200 - 1)
        return [Target(tuple(members), len(members) > 1)] if fits else []

    def targets(self, row):
        """Die Buchungen, die zu einer Zeile in Frage kommen, als Liste von :class:`Target`.

        Mit Beleg-Nr.: Buchungen mit dieser Nummer und dem Betrag, sonst eine Bankbewegung, von deren Sätzen einer sie trägt, sonst alle Sätze des Belegs,
        wenn sie zusammen den Betrag ergeben. Ohne: Buchungen ohne Beleg-Nr. mit dem Betrag, deren Text nicht widerspricht, sonst die Sätze mit genau
        diesem Text, wenn sie zusammen den Betrag ergeben. Eine Bankbewegung und ihre Sätze gehören zusammen."""
        numbers = _numbers(row.doc)
        named = list({booking.id: booking for number in sorted(numbers) or (None,) for booking in self._named.get(number, ())}.values())
        exact = [booking for booking in named if _amount_fits(booking.minor, _directed(booking), row)]
        if not numbers:
            found = [target for target in self._targets(exact) if _text_grade(target, row) != _DIFFERENT]
            wanted = squeezed(row.text)
            return found or self._together(row, [booking for booking in named if booking.entry and wanted and squeezed(booking.text) == wanted])
        exact = [booking for booking in exact if _numbers(booking.doc) == numbers] or exact
        if exact:
            return self._targets(exact)
        under = [booking for booking in self._by_id.values() if booking.today and not booking.entry and _amount_fits(booking.minor, True, row)
                 and any(numbers & _numbers(child.doc) for child in self._children.get(booking.id, ()))]
        return self._targets(under) or self._together(row, [booking for booking in named if booking.entry])


def additions(row, target):
    """Was die Zeile an ihren Buchungen einträgt: ``[(Buchung, {Feld: Wert})]`` – nur in leere Felder, nie statt eines vorhandenen Werts. Das Konto der
    Kategorie nur an einer Buchung für sich – bei einer Aufteilung nennt die Zeile keines der einzelnen Konten – und nur, wo vorn das Zweckkonto fehlt:
    An einer Umbuchung oder mit leerer Geldseite vorn („— an 4400“) stünde es auf der falschen Seite. Nie steht dasselbe Konto auf beiden."""
    out = []
    for booking in target.bookings:
        values = {name: value for name, value, known in (('recipient', row.recipient, booking.recipient), ('iban', row.iban, booking.iban),
                                                         ('text', row.text, booking.text)) if value and not known}
        if row.coa and booking.entry and not booking.coa and booking.form == FORM_PURPOSE_FIRST and row.coa != booking.counter and not target.split:
            values['coa'] = row.coa
        if values:
            out.append((booking, values))
    return out


def assign(rows, bookings):
    """Die Zeilen EINES Tags seinen Buchungen zuordnen: je Zeile ein :class:`Target`, :data:`AMBIGUOUS` oder ``None`` (keine passt).

    **Jede Buchung dient höchstens einer Zeile, und geraten wird nicht**: Zugeordnet wird, wo für die Zeile nur eine Möglichkeit bleibt und keine andere Zeile
    dieselbe braucht. Zuerst zählt nur ein gleicher Verwendungszweck, dann auch einer, der im anderen steckt, zuletzt jeder. Wo mehrere Zeilen dasselbe
    eintrügen, ist die Reihenfolge gleich; und wo ohnehin nichts einzutragen ist, gilt die Zeile als zugeordnet. Das Ergebnis hängt nicht von der Reihenfolge
    der Zeilen ab."""
    day = Day(bookings)
    options = [day.targets(row) for row in rows]
    grades = [[_text_grade(target, row) for target in found] for row, found in zip(rows, options)]
    result, used = [None] * len(rows), set()

    def ids(target):
        return frozenset(booking.id for booking in target.bookings)

    def equal(index, other, among):
        """Trügen beide Zeilen an diesen Buchungen dasselbe ein?"""
        return all(additions(rows[index], target) == additions(rows[other], target) for target in among)

    def choice(least):
        """Was jeder offenen Zeile noch bleibt, wenn der Verwendungszweck mindestens so gut passen muss (``_text_grade``)."""
        return {index: {ids(target): target for target, grade in zip(options[index], grades[index]) if grade >= least and not used & ids(target)}
                for index in range(len(rows)) if result[index] is None}

    def one_round(least, claim):
        """Zuordnen, was feststeht; ``True``, solange etwas dazukommt. Zur Wahl steht, was mindestens so gut passt wie ``least``; streitig macht es jede
        Zeile, zu der es mindestens so gut passt wie ``claim``."""
        left = choice(least)
        rivals = defaultdict(set)                      # Buchung -> die Zeilen, die sie brauchen (``only``) oder brauchen könnten
        only = defaultdict(set)
        for index, found in choice(claim).items():
            for booking_ids in found:
                for booking_id in booking_ids:
                    rivals[booking_id].add(index)
                    if len(found) == 1:
                        only[booking_id].add(index)

        def take(index, booking_ids):
            result[index] = left[index][booking_ids]
            used.update(booking_ids)

        settled = [(index, *found) for index, found in left.items() if len(found) == 1
                   and all(equal(index, other, found.values()) for other in set().union(*(only[booking_id] for booking_id in next(iter(found)))))]
        for index, booking_ids in settled:
            if not used & booking_ids:
                take(index, booking_ids)
        if settled:
            return True
        for index, found in left.items():
            peers = sorted(set().union(*(rivals[booking_id] for booking_ids in found for booking_id in booking_ids)))
            if (1 < len(found) <= len(peers) and sum(map(len, found)) == len(set().union(*found))
                    and all(left[other].keys() == found.keys() and equal(index, other, found.values()) for other in peers)):
                for other, booking_ids in zip(peers, found):
                    take(other, booking_ids)
                return True
        return False

    for least, claim in ((_EQUAL, _PART), (_PART, _PART), (_DIFFERENT, _DIFFERENT)):
        while one_round(least, claim):
            pass
    for index, row in enumerate(rows):
        if result[index] is None and options[index]:
            result[index] = AMBIGUOUS if any(additions(row, target) for target in options[index]) else Target((), False)
    return result
