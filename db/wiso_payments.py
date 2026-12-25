# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Zahlungen der WISO-Datenbank an den Rechnungen: Welche steht schon, welche fehlt? – rein, ohne Datenbankzugriff und ohne Uhr.

Der Import läuft mehr als einmal, und dazwischen ändert sich der Bestand: Ein Buchungssatz bekommt eine Bankbewegung (Kontoauszug, Kontoumsätze der
Datei) oder verliert sie, eine Zahlung wird in der App zugeordnet oder entfernt. Eine Zuordnung (``InvoicePayments``) nennt aber nur EINE Buchung – den
Satz oder die Bewegung, je nachdem, was es beim Zuordnen gab. :func:`plan_payments` sucht darum jede Zahlung der Datei an allen Buchungen, an denen sie
stehen kann, bevor sie eine neue Zuordnung vorschlägt. Vorhandene Zuordnungen ändert, versetzt oder löscht niemand: Was nicht zusammenpasst, kommt als
Satz für den Nutzer zurück.

Die Buchungen zu einer Zahlung stellt ``WisoFdbImportMixin._link_wiso_invoice_payments`` zusammen; er schreibt auch.
"""
from collections import Counter, namedtuple
from datetime import date

from db.matching import SAME_MOVEMENT_DAYS
from money import PAID_RESIDUE, format_de, is_covered, to_minor

#: Die Sätze einer Rechnung, die ein Zahlungskonto berühren (:func:`split_bookings`), je in der Reihenfolge der Datei: ``payments`` die Zahlungen, ``passing``
#: die Umbuchungen, die gezeigtes Geld nur weiterbewegen. Bei den übrigen Umbuchungen zeigt kein Satz, woher ihr Geld kam: ``assumed`` zählen als Zahlung,
#: ``open`` nicht. Für :func:`plan_payments` stehen darin statt der Sätze ihre :data:`SourcePayment`
Split = namedtuple('Split', 'payments passing assumed open')
#: Eine Zahlung der Datei zu einer Rechnung: der Betrag in Minor Units (mit Vorzeichen); ``target`` die Buchung, an die eine neue Zuordnung käme – die
#: Bewegung ihres Satzes, sonst der Satz, ``None``, wenn er nicht (mehr) mit diesem Betrag in den Büchern steht; ``own`` die Buchungen, die sicher zu ihr
#: gehören (Satz, seine Bewegung, die Bewegung ihres Kontoumsatzes); ``near`` dazu die gleich hohen Sätze desselben Vorgangs samt Bewegungen: Dort hat
#: eine ältere Version Zahlungen zugeordnet; ``day`` ihr Tag, ``line`` die Nummer ihres Kontoumsatzes in der Datei oder ``None``
SourcePayment = namedtuple('SourcePayment', 'minor target own near day line')
#: Eine vorhandene Zuordnung: ihre Nummer, ihre Rechnung und Buchung, das Geld und was sie an der Rechnung erledigt (Geld und Skonto) in Minor Units, der Tag
#: der Buchung, die Nummer des Kontoumsatzes, wenn die Buchung dessen Bewegung aus der Datei ist, der Betrag der Buchung und ob die App sie geschrieben hat
#: (von Hand oder aus einem Vorschlag zugeordnet: Nur dann stehen unter der Bewegung ihre markierten Sätze)
Link = namedtuple('Link', 'id invoice_id booking_id minor settled day line amount by_app')
#: Das Ergebnis je Rechnung: ``new`` die Zahlungen, die zuzuordnen sind (:data:`SourcePayment`, je ``target`` eine; mehrere Sätze unter einer Bewegung sind
#: zusammengefasst), ``notes`` die Sätze für den Nutzer, ``strange`` die Zuordnungen, zu denen die Datei keine Zahlung führt, ``unknown`` diese und die,
#: deren Betrag ein anderer ist als in der Datei, ``moved`` die, die für eine Zahlung stehen, aber an einer Buchung hängen, die ihr die Datei nicht gibt
Plan = namedtuple('Plan', 'new notes strange unknown moved')

#: Zwei Beträge gelten als gleich, wenn sie weniger als einen halben Cent auseinanderliegen
_SAME = PAID_RESIDUE // 2


def same_amount(left, right):
    return abs(left - right) < _SAME


def _euro(minor):
    return f'{format_de(minor)} €'


def payment_doubled(minor):
    return f'Die Zahlung über {_euro(minor)} ist doppelt zugeordnet (Buchungssatz und Bankbewegung) – bitte eine der Zuordnungen entfernen.'


def _advice(again):
    """Der Rat zu einer falschen Zuordnung; ``again``: Der nächste Import ordnet die Zahlung wieder zu – sonst wäre sie nach dem Entfernen verloren."""
    return 'die Zuordnung entfernen und den Import wiederholen.' if again else 'bitte prüfen.'


def payment_differs(there, wanted, again=True):
    return f'Zugeordnet sind {_euro(there)}, nach der Datenbank müssten es {_euro(wanted)} sein – {_advice(again)}'


def payment_misplaced(minor, again=True):
    return (f'Die Zahlung über {_euro(minor)} ist einer Buchung zugeordnet, die nach der Datenbank nicht zu dieser Rechnung gehört – {_advice(again)}')


def payment_stray(minor):
    """Eine Zuordnung an einer Buchung der Datei, die sie dieser Rechnung nicht gibt (:func:`strays`), und keine Zahlung, für die sie stehen könnte."""
    return f'Zugeordnet sind {_euro(minor)} an einer Buchung, die nach der Datenbank nicht zu ihr gehört – bitte prüfen.'


def payment_elsewhere(minor):
    return (f'Die Zahlung über {_euro(minor)} ist schon einer anderen Buchung zugeordnet – nicht noch einmal zugeordnet, bitte prüfen, ob sie '
            'doppelt gebucht ist.')


def payment_exceeds(minor):
    return f'Die Zahlung über {_euro(minor)} ist nicht zugeordnet – mit den schon zugeordneten wäre die Rechnung überzahlt.'


def payment_beside(new, strange):
    """Der Satz zu neuen Zuordnungen (``new``) neben solchen, die die Datei nicht kennt (``strange``) – leer, wenn es sicher verschiedene Zahlungen sind:
    in verschiedener Richtung oder auf zwei Kontoumsätzen der Datei."""
    pairs = [(payment, link) for payment in new for link in strange if payment.minor * link.minor > 0 and (payment.line is None or link.line is None)]
    if not pairs:
        return ''
    added = sum(minor for _target, minor in {(payment.target, payment.minor) for payment, _link in pairs})
    there = sum(minor for _id, minor in {(link.id, link.minor) for _payment, link in pairs})
    return (f'Neu zugeordnet sind {_euro(added)}; daneben sind {_euro(there)} zugeordnet, die nicht in der Datenbank stehen – bitte prüfen, ob eine '
            'Zahlung doppelt gebucht ist.')


def payment_transfer(minor, again=True):
    """``again``: Die Umbuchung bewegt sicher nur gezeigtes Geld weiter, und der Rechnung fehlt keine Zahlung, für die diese Zuordnung stehen könnte, oder der
    nächste Import ordnet sie zu."""
    return (f'Zugeordnet ist auch die Umbuchung über {_euro(minor)} zwischen zwei Zahlungskonten – '
            + ('das ist dieselbe Zahlung noch einmal, bitte diese Zuordnung entfernen.' if again else 'bitte prüfen.'))


def transfer_unclear(minor, counted):
    """Eine Umbuchung, deren Geld kein anderer Satz der Rechnung zeigt (``Split.assumed``, ``Split.open``)."""
    return (f'Die Umbuchung über {_euro(minor)} zwischen zwei Zahlungskonten zählt {"" if counted else "nicht "}als Zahlung – kein anderer Buchungssatz '
            'der Rechnung zeigt dieses Geld, bitte prüfen.')


def payment_without_entry(minor):
    return f'Die Zahlung über {_euro(minor)} ist nicht zugeordnet – ihr Buchungssatz steht nicht (mehr) so in den Büchern.'


def payment_of_other(minor, numbers, again=True):
    """Die Buchung der Zahlung hängt noch an einer anderen Rechnung: nicht zugeordnet. ``again``: Die andere bekäme ihre eigene Zahlung vom nächsten
    Import (:func:`_advice`)."""
    return (f'Die Zahlung über {_euro(minor)} ist nicht zugeordnet – ihre Buchung ist noch der Rechnung {", ".join(numbers)} zugeordnet. '
            + ('Dort entfernen und den Import wiederholen.' if again else 'Bitte prüfen.'))


def payment_shared(minor, numbers, sure=True):
    """Die Buchung der Zahlung hängt an dieser und an einer anderen Rechnung (Bestand einer älteren Version). ``sure``: Dort gehört sie nach der Datei nicht hin,
    und fehlt der anderen danach eine Zahlung, ordnet der nächste Import sie zu."""
    return (f'Die Buchung ihrer Zahlung über {_euro(minor)} ist auch der Rechnung {", ".join(numbers)} zugeordnet'
            + (', nach der Datenbank gehört sie nur hierher – bitte dort entfernen.' if sure else ' – bitte prüfen.'))


#: Zwei Rechnungen der Datei mit derselben Nummer: Die App führt nur die erste
INVOICE_TWICE = 'Die Nummer tragen in der Datenbank mehrere Rechnungen – zugeordnet sind nur die Zahlungen der ersten.'


def invoice_cancelled(minor):
    return f'In der App storniert – die Zahlung über {_euro(minor)} ist nicht zugeordnet.'


def invoice_differs(in_app, in_source):
    return f'In der App steht sie mit {_euro(in_app)}, in der Datenbank mit {_euro(in_source)} – neue Zahlungen sind nicht zugeordnet.'


def split_bookings(bookings, liquid, transit, gross):
    """Welche Sätze einer Rechnung sind Zahlungen, welche bewegen nur Geld weiter? (:data:`Split`)

    ``bookings``: ihre Sätze (``account``, ``counter_account``, ``amount``), die ein Zahlungskonto (``liquid``) berühren, ``transit``: die Verrechnungskonten
    darunter, ``gross``: der Rechnungsbetrag der Datei in Minor Units. Eine Zahlung hat genau eine Seite auf einem Zahlungskonto. Eine Umbuchung zwischen zweien
    ist, was zuerst zutrifft:

    1. **der Weg gezeigten Geldes:** Ein anderer Satz bringt es auf das Konto, das sie verlässt (Verrechnungskonto an Bank). Die erste Umbuchung von einem Konto,
       auf dem eine Zahlung ankam, darf mehr bewegen als diese (Sammelauszahlung), eine Gebühr weniger; was danach übrig ist, erklärt keine weitere.
    2. **der Ausgleich einer Erstattung** von dem Konto, auf das sie Geld bringt – nie vom Verrechnungskonto aus, und auf ein Bankkonto nur, wenn nicht mehr
       hinausging, als ankam: Sonst zeigt eher sie die Zahlung.
    3. **die Zahlung selbst**, wenn kein anderer Satz eine zeigt – sonst fehlte ihr Geld.
    4. **ungewiss**, wenn andere Sätze Zahlungen zeigen: eine weitere Zahlung, oder der Weg der anderen über ein Konto, zu dem ein Satz fehlt. Sie zählt, soweit
       die Rechnung damit nicht überzahlt ist (``assumed``, sonst ``open``) – genannt wird sie immer (:func:`transfer_unclear`).

    Bei einer Gutschrift läuft das Geld umgekehrt: zuerst auf das Konto, dann von dort zum Kunden. Als Zahlung zählt eine Umbuchung nur, wenn ihr Betrag die
    Richtung der Rechnung hat."""
    sign = -1 if gross < 0 else 1
    amounts = [to_minor(booking.amount or 0) * sign for booking in bookings]
    arrived, repaid = Counter(), Counter()                    # Zahlungskonto -> Geld der Rechnung, das dort ankam bzw. von dort zurückging
    ways, direct = {}, 0                                      # Stelle der Umbuchung -> (von, nach, Betrag); die Summe der übrigen Sätze
    for index, (booking, minor) in enumerate(zip(bookings, amounts)):
        debit, credit = booking.account, booking.counter_account
        if debit in liquid and credit in liquid:
            ways[index] = (*((credit, debit) if minor > 0 else (debit, credit)), abs(minor))
        else:
            direct += minor
            (arrived if minor > 0 else repaid)[debit if debit in liquid else credit] += abs(minor)
    alone, fresh = not arrived, set(arrived)                  # ``fresh``: die Konten, von denen noch nichts weiterging
    for start, end, minor in ways.values():
        if start != end:                                      # zwei Konten der Quelle können in der App eines sein
            arrived[end] += minor
    kinds, total = {}, direct
    for index, (start, end, minor) in ways.items():
        if arrived[start] >= minor or start in fresh:
            arrived[start] -= minor
            fresh.discard(start)
            kinds[index] = 'passing'
        elif start not in transit and repaid[end] >= minor and (end in transit or 2 * direct > -minor):          # die Hälfte: eine Gebühr daneben sagt nichts
            repaid[end] -= minor
            kinds[index] = 'passing'
        elif alone and amounts[index] > 0:
            kinds[index] = 'payments'
    for index in (index for index in ways if index not in kinds):
        fits = amounts[index] > 0 and total + amounts[index] < abs(gross) + PAID_RESIDUE
        kinds[index] = 'assumed' if fits else 'open'
        total += amounts[index] if fits else 0
    return Split(*([booking for index, booking in enumerate(bookings) if kinds.get(index, 'payments') == kind] for kind in Split._fields))


def per_booking(payments):
    """Die Zahlungen, deren Satz in den Büchern steht, je Buchung zusammengezählt: Je Rechnung und Buchung gibt es nur eine Zuordnung. Was sich aufhebt (gebucht
    und storniert), entfällt."""
    by_target = {}
    for payment in payments:
        if payment.target is not None:
            by_target.setdefault(payment.target, []).append(payment)
    merged = [members[0]._replace(minor=sum(payment.minor for payment in members), own=frozenset().union(*(payment.own for payment in members)),
                                  near=frozenset().union(*(payment.near for payment in members)))
              for members in by_target.values()]
    return [payment for payment in merged if not same_amount(payment.minor, 0)]


def _clusters(payments, links):
    """Zahlungen und Zuordnungen, die über ihre Buchungen zusammengehören: ``[(Zahlungen, Zuordnungen)]`` in der Reihenfolge der Zahlungen.

    Eine Zuordnung kann für mehrere Zahlungen stehen (zwei Sätze einer Rechnung unter EINER Bewegung: je Rechnung und Buchung gibt es nur eine), und eine
    Zahlung kann an mehreren Buchungen zugeordnet sein. Verglichen werden darum die Summen einer Gruppe, nicht einzelne Paare. Eine Zahlung, an deren
    Buchungen (``own``) nichts zugeordnet ist, steht allein."""
    by_booking = {}
    for link in links:
        by_booking.setdefault(link.booking_id, []).append(link)
    clusters = []                                             # [(belegte Buchungen, Zahlungen)]
    for payment in payments:
        places = {booking_id for booking_id in payment.own if booking_id in by_booking}
        joined = [cluster for cluster in clusters if cluster[0] & places]
        if not joined:
            clusters.append((places, [payment]))
            continue
        first = joined[0]
        first[0].update(places)
        first[1].append(payment)
        for other in joined[1:]:                              # die Zahlung verbindet zwei Gruppen
            first[0].update(other[0])
            first[1].extend(other[1])
            clusters.remove(other)
    return [(members, [link for booking_id in sorted(places) for link in by_booking[booking_id]]) for places, members in clusters]


def _days_apart(payment, link):
    """Der Abstand in Tagen zwischen einer Zahlung und einer Zuordnung an einer fremden Buchung – ``None``, wenn es sicher zwei Zahlungen sind: zwei
    verschiedene Kontoumsätze der Datei, oder mehr als ``SAME_MOVEMENT_DAYS`` Tage (gleich hohe Raten). Ohne lesbaren Tag gilt 0."""
    if payment.line is not None and link.line is not None and payment.line != link.line:
        return None
    try:
        days = abs((date.fromisoformat(str(payment.day)[:10]) - date.fromisoformat(str(link.day)[:10])).days)
    except ValueError:
        return 0
    return days if days <= SAME_MOVEMENT_DAYS else None


def _match_near(payments, links, transfers):
    """Schritt 3a von :func:`plan_payments`: die Zahlungen, die schon an einem gleich hohen Satz ihres Vorgangs oder an der Umbuchung ihres Geldes zugeordnet
    sind – ``{Stelle der Zahlung: Stelle der Zuordnung}``."""
    found = {}
    for index, payment in enumerate(payments):
        place = next((place for place, link in enumerate(links) if place not in found.values() and link.booking_id in payment.near | transfers
                      and same_amount(link.minor, payment.minor)), None)
        if place is not None:
            found[index] = place
    return found


def _match_elsewhere(payments, links, foreign):
    """Schritt 3b: gleich hohe Zuordnungen an einer fremden Buchung, die dieselbe Zahlung sein können – die zeitlich nächsten Paare zuerst. An einer Buchung,
    die die Datei selbst kennt (``foreign``), sagt der Abstand nichts: Dort steht eine andere Zahlung, und die Zuordnung ist stehen geblieben."""
    pairs = sorted((days, index, place) for index, payment in enumerate(payments) for place, link in enumerate(links) if same_amount(link.minor, payment.minor)
                   and (days := 0 if link.booking_id in foreign else _days_apart(payment, link)) is not None)
    found = {}
    for _days, index, place in pairs:
        if index not in found and place not in found.values():
            found[index] = place
    return found


def _rest(items, taken):
    return [item for place, item in enumerate(items) if place not in taken]


def _standing_for(payments, links):
    """Für welche der Zahlungen (``payments``, an gemeinsamen Buchungen) stehen welche der Zuordnungen dort? ``(Zahlungen, Zuordnungen)``, wenn eine Summe
    stimmt – die aller Zahlungen oder die derer, deren Satz in den Büchern steht –, sonst ``None``. Eine Zuordnung der App kann daneben für den freien Rest der
    Bewegung stehen: Stimmt es ohne sie, gehört sie nicht dazu (auch, wenn dann keine bleibt und sich die Zahlungen aufheben)."""
    present = [payment for payment in payments if payment.target is not None]
    for chosen in (links, [link for link in links if not link.by_app]):
        for members in (payments, present):
            if members and same_amount(sum(link.minor for link in chosen), sum(payment.minor for payment in members)):
                return members, chosen
    return None


def plan_payments(rows, links, gross, source_gross, credit=None, foreign=frozenset()):
    """Was mit den Zahlungen der Datei zu EINER Rechnung geschieht (:data:`Plan`).

    ``rows``: ihre Zahlungen und Umbuchungen (:data:`Split` aus :data:`SourcePayment`), ``links``: die vorhandenen Zuordnungen (:data:`Link`) – bei einer in der
    App stornierten Rechnung dazu die ihrer Stornorechnung und der Rechnungen, die sie ersetzen: Dorthin gehen Erstattung und Zahlung. ``gross``,
    ``source_gross``: der Rechnungsbetrag in der App und in der Datei, in Minor Units (eine Gutschrift negativ), ``credit``: das Guthaben einer stornierten
    Rechnung, sonst ``None``, ``foreign``: die Buchungen, die die Datei kennt, dieser Rechnung aber nicht gibt (:func:`strays`).

    1. Steht an den Buchungen einer Zahlung (``own``) schon eine Zuordnung, wird nie noch einmal zugeordnet. Stimmt die Summe, ist nichts zu tun – auch, wenn
       sie nur zu den Zahlungen passt, deren Satz in den Büchern steht: Mehr könnte kein Import zuordnen (:func:`_standing_for`). Sonst kommt ein Hinweis
       (:func:`payment_doubled`, :func:`payment_differs`); steht keiner der Sätze in den Büchern, bleibt es bei 5.
    2. Die übrigen Zahlungen werden je Buchung zusammengezählt (:func:`per_booking`).
    3. Trägt die Rechnung noch eine Zuordnung mit diesem Betrag, ist sie es: an einem gleich hohen Satz desselben Vorgangs (``near``) oder an der Umbuchung
       ihres Geldes ohne Hinweis, an einer anderen Buchung mit :func:`payment_elsewhere` – die Zahlung steht dann wohl zweimal in den Büchern – oder, wenn
       die Datei diese Buchung selbst kennt (``foreign``), mit :func:`payment_misplaced`. Sonst sind zwei verschiedene Kontoumsätze und Tage, die weit
       auseinanderliegen, zwei Zahlungen (:func:`_days_apart`). Ist die Umbuchung zusätzlich zur Zahlung zugeordnet, sagt es :func:`payment_transfer`,
       bei einem Satz ihres Vorgangs :func:`payment_doubled` – nicht, wenn die App die Zuordnung geschrieben hat: Sie steht für den freien Rest der Bewegung.
    4. Was bleibt, wird zugeordnet – außer die Rechnung wäre damit überzahlt und trägt eine Zuordnung, die nicht aus der Datei folgt (aus der App, oder
       ihre Summe stimmt nicht, 1.): :func:`payment_exceeds`. Eine Erstattung zählt dabei zuerst. Eine Rechnung, die schon in der Quelle überzahlt ist,
       bleibt es. Kommt etwas zu einer Zuordnung dazu, die die Datei nicht kennt, nennt :func:`payment_beside` beide (der Aufrufer, wenn feststeht, was er
       schreibt). Trägt die Rechnung in der App einen anderen Betrag als in der Datei, ist es wohl eine andere: nichts zuordnen (:func:`invoice_differs`).
    5. Fehlt der Satz einer Zahlung in den Büchern (in der App gelöscht oder geändert), nennt sie :func:`payment_without_entry`, solange die Zahlungen die
       Rechnung nicht decken – eine Erstattung immer: Ohne sie sieht die Rechnung bezahlt aus.

    **Storniert in der App** (``credit``): Statt 4 wird nur eine Erstattung zugeordnet, bis zum Guthaben – sonst bliebe es stehen, und der Kunde bekäme
    sein Geld zweimal. Fehlt ihr Satz, nennt sie 5; alles andere nennt :func:`invoice_cancelled`."""
    differs = abs(gross - source_gross) >= PAID_RESIDUE
    again = credit is None and not differs                    # eine entfernte Zahlung käme mit dem nächsten Import wieder, wenn ihr Satz in den Büchern steht
    passing, unclear = (frozenset().union(*(transfer.own for transfer in transfers)) for transfers in (rows.passing, rows.open))
    transfers = passing | unclear
    notes, unknown = [transfer_unclear(payment.minor, True) for payment in rows.assumed], []
    left = list(links)                                        # Zuordnungen, zu denen (noch) keine Zahlung der Datei gehört
    missing, gone, done = [], [], []                          # was fehlt: mit und ohne Satz in den Büchern; was schon zugeordnet ist
    for members, standing in _clusters([*rows.payments, *rows.assumed], links):
        paid, chosen = _standing_for(members, standing) or ([], standing)
        done += paid
        left = [link for link in left if link not in chosen]
        rest = [payment for payment in members if payment not in paid]
        gone += [payment for payment in rest if payment.target is None]
        present = [payment for payment in rest if payment.target is not None]
        if not standing:
            missing += present
        elif not paid:
            unknown += standing
            if present:
                there, wanted = (sum(row.minor for row in part) for part in (standing, present))
                doubled = len(standing) > 1 and same_amount(there, 2 * wanted)
                notes.append(payment_doubled(wanted) if doubled else payment_differs(there, wanted, again))

    beside = {link.booking_id for link in left if not link.by_app}              # ist die Umbuchung selbst zugeordnet, nennt :func:`payment_transfer` sie
    notes += [transfer_unclear(transfer.minor, False) for transfer in rows.open if transfer.own.isdisjoint(beside)]
    waiting = per_booking(missing) + [payment for payment in gone if not same_amount(payment.minor, 0)]
    near = _match_near(waiting, left, transfers)
    moved = [left[place] for place in near.values() if left[place].booking_id not in transfers]
    done += [waiting[index] for index in near]
    waiting, left = _rest(waiting, near), _rest(left, near.values())
    comes_back = all(again and payment.target is not None for payment in waiting)
    notes += [payment_transfer(link.minor, comes_back and link.booking_id not in unclear) for link in left if link.booking_id in transfers and not link.by_app]
    twice = [link for link in left if link.booking_id not in transfers | foreign and not link.by_app
             and any(link.booking_id in payment.near and same_amount(link.minor, payment.minor) for payment in done)]
    notes += [payment_doubled(link.minor) for link in twice]
    unknown += twice
    left = [link for link in left if link not in twice]
    elsewhere = _match_elsewhere(waiting, left, foreign)
    for index, place in sorted(elsewhere.items()):
        moved.append(left[place])
        if left[place].booking_id in foreign:
            notes.append(payment_misplaced(waiting[index].minor, again and waiting[index].target is not None))
        elif waiting[index].target is not None:
            notes.append(payment_elsewhere(waiting[index].minor))
    waiting, left = _rest(waiting, elsewhere), _rest(left, elsewhere.values())
    unknown += left

    sign = (gross > 0) - (gross < 0)
    ready = [payment for payment in waiting if payment.target is not None]
    settled = sum(link.settled for link in links) + sum(payment.minor for payment in ready if payment.minor * sign < 0)
    new = []
    for payment in ready:
        if credit is not None:
            if payment.minor * sign >= 0 or (credit + payment.minor) * sign <= -PAID_RESIDUE:
                notes.append(invoice_cancelled(payment.minor))
                continue
            credit += payment.minor
        elif payment.minor * sign >= 0:
            if unknown and (settled + payment.minor - gross) * sign >= PAID_RESIDUE:
                notes.append(payment_exceeds(payment.minor))
                continue
            settled += payment.minor
        new.append(payment)
    for payment in (payment for payment in waiting if payment.target is None):
        refund = payment.minor * sign < 0
        if (refund and (credit + payment.minor) * sign > -PAID_RESIDUE) if credit is not None else (refund or not is_covered(gross, settled)):
            notes.append(payment_without_entry(payment.minor))
    if new and differs:
        new = []
        notes.append(invoice_differs(gross, source_gross))
    return Plan(new, notes, left, unknown, moved)


def strays(links, ours, given):
    """Die Zuordnungen aus ``links`` an Buchungen, die die Datei selbst gebucht hat, ihrer Rechnung aber nicht gibt.

    ``ours``: die Rechnung, dazu die Belege, die an ihre Stelle getreten sind, ``given``: ``{Buchung: die Rechnungen, die die Datei dort nennt}`` – alle Buchungen,
    an denen Sätze der Datei stehen. Was die App selbst zugeordnet hat (``Link.by_app``), steht für den freien Rest der Bewegung und zählt nie; jede andere
    Zuordnung stammt aus einem früheren Import: Seitdem hat sich die Quelle geändert."""
    return [link for link in links if not link.by_app and link.booking_id in given and given[link.booking_id].isdisjoint(ours)]


def other_invoices(payment, ours, held, unknown, amounts):
    """Die anderen Rechnungen (IDs), denen das Geld einer Zahlung schon zugeordnet ist – leer, wenn ihre Buchungen Platz für beide haben.

    ``payment``: die Zahlung (``own``, ``minor``), ``ours``: ihre Rechnung samt den Belegen, die an ihre Stelle getreten sind, ``held``: ``{Buchung: {Rechnung:
    zugeordnet}}``, ``unknown``: davon, was nicht aus der Datei folgt (``Plan.unknown``) – für eine neue Zuordnung dazu, was dort für eine Zahlung steht, die
    die Datei an einer anderen Buchung führt (``Plan.moved``), ``amounts``: der Betrag je Buchung. Was die Datei selbst dort einer anderen Rechnung gibt
    (Sammelzahlung), zählt nie, auch wenn es den Betrag der Bewegung übersteigt (eine einbehaltene Gebühr)."""
    sign = 1 if payment.minor > 0 else -1
    found = set()
    for booking_id in payment.own:
        foreign = {other for other, there in unknown.get(booking_id, {}).items() if other not in ours and there * sign > 0}
        used = payment.minor + sum(there for other, there in held.get(booking_id, {}).items() if other not in ours)
        if foreign and (used - amounts.get(booking_id, 0)) * sign >= PAID_RESIDUE:
            found |= foreign
    return found
