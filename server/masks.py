# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Eine Maske legt höchstens einen Datensatz an, auch wenn sie zweimal ankommt, und überschreibt nichts, was ein anderes Fenster inzwischen gespeichert hat.

**Anlegen:** Jede Maske, die etwas Neues anlegt, trägt eine Kennung (``id_field``; im JSON von Rechnung und Angebot ``maskId``): 32 Hex-Zeichen, gewürfelt beim Erzeugen der
Seite. Ist ihr Datensatz gespeichert, nimmt der Server dieselbe Maske nicht noch einmal an – ein Doppelklick, „Formular erneut senden“, ein zweiter Versuch nach
einer verlorenen Antwort oder „Speichern“ nach „Zurück“ im Browser legt nichts doppelt an. Zwei Anfragen derselben Maske laufen nacheinander: Die zweite wartet, bis
entschieden ist, ob die erste gespeichert hat. Eine Ablehnung verbraucht die Maske nicht.

Gemerkt wird im Speicher des Prozesses, höchstens ``MASKS_KEPT`` gespeicherte Masken je Benutzer: Nach einem Neustart des Servers gilt jede Maske als neu.

**Ändern:** Die Maske eines vorhandenen Datensatzes trägt seinen Änderungsstand (``state_field``, ``db.core.row_state``; im JSON ``loadedState``). Beim Speichern
vergleicht ihn die Datenbankschicht unter der Schreibsperre mit dem gespeicherten: Steht der Datensatz anders da, ist nichts gespeichert, und die Maske sagt es (``if_unchanged``).
"""
import collections
import contextlib
import functools
import re
import secrets
import threading

import userctx
from db.core import RecordChanged, changed_text

FIELD = 'mask_id'
STATE = 'loaded_state'
MASKS_KEPT = 1000
#: Antwort auf eine Maske, deren Datensatz es schon gibt (409; ``appSubmit`` fragt dann, ob daraus noch einer entstehen soll)
MASK_USED = 'Diese Maske ist schon gespeichert – es wurde nichts noch einmal angelegt.'
MASK_INVALID = 'Ungültige Anfrage.'

_MASK_ID = re.compile('[0-9a-f]{32}')
_REFUSED = re.compile('[?&]err(or)?=')         # die Weiterleitung einer Ablehnung trägt ihre Meldung


class _Mask:
    """Eine Maske, die der Server kennt. ``saved``: was ``save_once`` von ihr behält; ``users``: die Anfragen, die sie gerade benutzen."""
    __slots__ = ('lock', 'saved', 'users')

    def __init__(self):
        self.lock, self.saved, self.users = threading.Lock(), None, 0


_masks = {}                                    # Benutzer -> {Kennung: _Mask}, die zuletzt benutzte am Ende
_masks_lock = threading.Lock()


@contextlib.contextmanager
def _locked(mask_id):
    """Die Maske des angemeldeten Benutzers für die Dauer einer Anfrage; eine zweite wartet hier. Gemerkt bleibt danach nur, was gespeichert hat: Zu viele verdrängen die
    ältesten – nie eine, die gerade jemand benutzt, sonst führe ihre zweite Anfrage neben der ersten her."""
    with _masks_lock:
        kept = _masks.setdefault(userctx.get_user(), collections.OrderedDict())
        mask = kept.setdefault(mask_id, _Mask())
        mask.users += 1
    try:
        with mask.lock:
            yield mask
    finally:
        with _masks_lock:
            mask.users -= 1
            kept.move_to_end(mask_id)
            if not mask.users and not mask.saved:
                del kept[mask_id]
            unused = [key for key, other in kept.items() if not other.users]
            for key in unused[:max(0, len(kept) - MASKS_KEPT)]:
                del kept[key]


def new_id():
    """Die Kennung einer neuen Maske."""
    return secrets.token_hex(16)


def id_field():
    """Das versteckte Feld mit einer neuen Kennung – je Maske eines. ``autocomplete="off"``: Beim Neuladen soll der Browser nicht die alte wieder einsetzen."""
    return f'<input type="hidden" name="{FIELD}" value="{new_id()}" autocomplete="off">'


def state_field(state):
    """Das versteckte Feld mit dem Änderungsstand, den die Maske zeigt (``None``: leer). Der Stand gehört VOR den angezeigten Werten gelesen: Schreibt jemand
    dazwischen, lehnt das Speichern einmal zu viel ab, statt etwas zu überschreiben."""
    return f'<input type="hidden" name="{STATE}" value="{state or ""}" autocomplete="off">'


def loaded_state(post_data):
    """Der Änderungsstand aus dem Formular; ``None``, wenn es keinen nennt – dann wird nichts verglichen."""
    return post_data.get(STATE, [''])[0] or None


def is_mask_id(value):
    return isinstance(value, str) and _MASK_ID.fullmatch(value) is not None


def save_once(mask_id, save):
    """``save()`` ausführen, solange die Maske ``mask_id`` nichts gespeichert hat. ``save`` liefert ``(Antwort, gespeichert)``: ``gespeichert`` ist, was sich der Server zu
    der Maske merkt, oder etwas Falsches, wenn nichts entstanden ist (dann darf sie wiederkommen – ebenso nach einer Ausnahme).

    Returns ``(Antwort, None)``, oder ``(None, gespeichert)``, wenn die Maske schon früher gespeichert hat."""
    with _locked(mask_id) as mask:
        if mask.saved:
            return None, mask.saved
        answer, mask.saved = save()
        return answer, None


def _saved(answer):
    status, location = answer
    return status == 303 and not _REFUSED.search(location)


def once_per_mask(handler):
    """Ein Formular-Handler ``(db, post_data) -> (Status, Text)``, der je Maske höchstens einmal anlegt: Dieselbe Maske noch einmal ist 409 ``MASK_USED``. „Gespeichert“ heißt
    eine Weiterleitung, die keine Ablehnung nennt (``err=``, ``error=``). Ohne das Feld gibt es nichts wiederzuerkennen, eine Kennung in anderer Form ist 400."""
    @functools.wraps(handler)
    def wrapped(db, post_data):
        if FIELD not in post_data:
            return handler(db, post_data)
        mask_id = post_data[FIELD][0]
        if not is_mask_id(mask_id):
            return 400, MASK_INVALID

        def save():
            answer = handler(db, post_data)
            return answer, _saved(answer)
        answer, before = save_once(mask_id, save)
        return (409, MASK_USED) if before else answer
    return wrapped


def if_unchanged(what):
    """Ein Formular-Handler ``(db, post_data) -> (Status, Text)``, der einen vorhandenen Datensatz ändert: Zeigt die Maske einen älteren Stand als den gespeicherten
    (``RecordChanged``), ist es 400 mit dem Satz dazu. ``what``: „Dieser Beleg“."""
    def decorate(handler):
        @functools.wraps(handler)
        def wrapped(db, post_data):
            try:
                return handler(db, post_data)
            except RecordChanged:
                return 400, changed_text(what)
        return wrapped
    return decorate
