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
from itertools import combinations

from db.euer import german_date
from db.matching import SAME_MOVEMENT_DAYS
from money import PAID_RESIDUE, format_de, is_covered, to_minor

#: Die Sätze einer Rechnung, die ein Zahlungskonto berühren (:func:`split_bookings`), je in der Reihenfolge der Datei: ``payments`` die Zahlungen, ``passing``
#: die Umbuchungen, die gezeigtes Geld nur weiterbewegen. Bei den übrigen Umbuchungen ist ungewiss, ob sie eine Zahlung sind: ``assumed`` zählen als solche,
#: ``open`` nicht. Für :func:`plan_payments` stehen darin statt der Sätze ihre :data:`SourcePayment`
Split = namedtuple('Split', 'payments passing assumed open')
#: Eine Zahlung der Datei zu einer Rechnung: der Betrag in Minor Units (mit Vorzeichen); ``target`` die Buchung, an die eine neue Zuordnung käme – die
#: Bewegung ihres Satzes, sonst der Satz, ``None``, wenn er nicht (mehr) mit diesem Betrag in den Büchern steht; ``entry``, ``movement`` der Satz selbst und die
#: Bewegung, unter der er steht (oder ``None`` – auch, wenn die App ihn dort für ihre Zuordnung geschrieben und der Import ihn übernommen hat: Dann steht diese
#: für ihn); ``own`` die Buchungen, die sicher zu ihr gehören (diese beiden und die Bewegung ihres Kontoumsatzes); ``near`` dazu die gleich hohen Sätze desselben
#: Vorgangs samt Bewegungen: Dort hat eine ältere Version Zahlungen zugeordnet; ``day`` ihr Tag, ``line`` die Nummer ihres Kontoumsatzes in der Datei oder
#: ``None``; ``astray`` die Bewegung, unter der ihr Satz nur in der App steht, während die Datei deren Kontoumsatz einem anderen Vorgang gibt, sonst ``None``
SourcePayment = namedtuple('SourcePayment', 'minor target entry movement own near day line astray', defaults=(None,))
#: Eine vorhandene Zuordnung: ihre Nummer, ihre Rechnung und Buchung, das Geld und was sie an der Rechnung erledigt (Geld und Skonto) in Minor Units, der Tag
#: der Buchung, die Nummer des Kontoumsatzes, wenn die Buchung dessen Bewegung aus der Datei ist, was sie an Rechnungen verteilen kann (ihr Betrag und eine
#: einbehaltene Gebühr) und ob die App die Zuordnung geschrieben hat (von Hand oder aus einem Vorschlag: Nur dann stehen unter der Bewegung ihre markierten
#: Sätze; :func:`_can_stand_for`)
Link = namedtuple('Link', 'id invoice_id booking_id minor settled day line room by_app')
#: Das Ergebnis je Rechnung: ``new`` die Zahlungen, die zuzuordnen sind (:data:`SourcePayment`, je ``target`` eine; mehrere Sätze unter einer Bewegung sind
#: zusammengefasst), ``done`` die, die es schon sind, ``notes`` die Sätze für den Nutzer, ``strange`` die Zuordnungen, zu denen die Datei keine Zahlung führt,
#: ``unknown`` diese, die, deren Betrag ein anderer ist als in der Datei, und die, die ohne Hinweis für eine Zahlung ohne Satz stehen, ``moved`` die, die für eine
#: Zahlung stehen, aber an einer Buchung hängen, die ihr die Datei nicht gibt, ``named`` die, von denen ein Satz in ``notes`` sagt, dass sie dort nicht oder
#: nicht so hingehören
Plan = namedtuple('Plan', 'new done notes strange unknown moved named')

#: Zwei Beträge gelten als gleich, wenn sie weniger als einen halben Cent auseinanderliegen
_SAME = PAID_RESIDUE // 2
#: Unter so vielen Zahlungen sucht :func:`_partly` die, für die eine Zuordnung steht (4096 Möglichkeiten)
_MOST_PAYMENTS = 12


def same_amount(left, right):
    return abs(left - right) < _SAME


def _euro(minor):
    return f'{format_de(minor)} €'


def payment_doubled(minor, sure=True):
    """``sure``: Es ist sicher dasselbe Geld (``same`` in :func:`plan_payments`)."""
    return (f'Die Zahlung über {_euro(minor)} ist doppelt zugeordnet (Buchungssatz und Bankbewegung) – bitte '
            + ('eine der Zuordnungen entfernen.' if sure else 'prüfen.'))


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
    in verschiedener Richtung, auf zwei Kontoumsätzen der Datei oder nebeneinander an einer Bewegung (:func:`_can_stand_for`)."""
    pairs = [(payment, link) for payment in new for link in strange if payment.minor * link.minor > 0 and (payment.line is None or link.line is None)
             and link.booking_id not in payment.own]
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
    """Eine ungewisse Umbuchung (``Split.assumed``, ``Split.open``)."""
    return (f'Die Umbuchung über {_euro(minor)} zwischen zwei Zahlungskonten zählt {"" if counted else "nicht "}als Zahlung – ob sie eine ist, zeigen die '
            'anderen Buchungssätze der Rechnung nicht, bitte prüfen.')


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


def payment_overbooked(total, room, day, others):
    """An einer Buchung hängt zusammen mehr, als sie verteilen kann (:func:`overbooked`); ``others``: die Nummern der übrigen Rechnungen daran."""
    return (f'Von der Buchung vom {german_date(day or "")} über {_euro(room)} sind {_euro(total)} zugeordnet'
            + (f', auch der Rechnung {", ".join(others)}' if others else '') + ' – bitte prüfen.')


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
    3. **der Weg gezeigten Geldes mit anderem:** wie 1., aber auf das Konto brachte es nur eine Umbuchung (nicht die von dem Konto, auf das sie weitergeht), und
       sie bewegt mehr. Ist die Rechnung ohne sie bezahlt, war es eine Sammelauszahlung, sonst ist es ungewiss (``open``).
    4. **die Zahlung selbst**, wenn kein anderer Satz eine zeigt – sonst fehlte ihr Geld – und die Rechnung damit nicht überzahlt ist.
    5. **ungewiss**, wenn andere Sätze Zahlungen zeigen (eine weitere, oder der Weg der anderen über ein Konto, zu dem ein Satz fehlt) oder wenn sie auch eine
       Erstattung ausgleichen könnte (2.). Sie zählt, soweit die Rechnung damit nicht überzahlt ist (``assumed``, sonst ``open``) – und in jedem Fall, wenn der
       Rechnung sonst jede Zahlung fehlte.

    Genannt wird jede ungewisse (:func:`transfer_unclear`). Bei einer Gutschrift läuft das Geld umgekehrt: zuerst auf das Konto, dann von dort zum Kunden. Als
    Zahlung zählt eine Umbuchung nur, wenn ihr Betrag die Richtung der Rechnung hat."""
    sign = -1 if gross < 0 else 1
    amounts = [to_minor(booking.amount or 0) * sign for booking in bookings]
    arrived, repaid = Counter(), Counter()                    # Zahlungskonto -> Geld der Rechnung, das dort ankam bzw. von dort zurückging
    sources = {}                                              # Zahlungskonto -> woher es kam (``None``: vom Kunden), solange von dort nichts weiterging
    ways, direct = {}, 0                                      # Stelle der Umbuchung -> (von, nach, Betrag); die Summe der übrigen Sätze
    for index, (booking, minor) in enumerate(zip(bookings, amounts)):
        debit, credit = booking.account, booking.counter_account
        if debit in liquid and credit in liquid:
            ways[index] = (*((credit, debit) if minor > 0 else (debit, credit)), abs(minor))
            continue
        direct += minor
        place = debit if debit in liquid else credit
        if minor > 0:
            arrived[place] += minor
            sources[place] = {None}
        else:
            repaid[place] -= minor
    alone = not arrived                                       # kein Satz zeigt eine Zahlung
    for start, end, minor in ways.values():
        if start != end:                                      # zwei Konten der Quelle können in der App eines sein
            arrived[end] += minor
            sources.setdefault(end, set()).add(start)
    kinds, onward = {}, []
    for index, (start, end, minor) in ways.items():
        origins = sources.get(start, set()) - {end}           # leer, wenn dort nichts ankam oder schon etwas weiterging
        if max(arrived[start], 0) >= minor or None in origins:
            kinds[index] = 'passing'
        elif start not in transit and repaid[end] >= minor and (end in transit or 2 * direct > -minor):          # die Hälfte: eine Gebühr daneben sagt nichts
            repaid[end] -= minor
            kinds[index] = 'passing'
            continue
        elif origins:
            onward.append(index)
        else:
            continue
        arrived[start] -= minor
        sources.pop(start, None)
    rest, total = [index for index in ways if index not in kinds and index not in onward], direct
    for index in rest:
        start, end, minor = ways[index]
        if amounts[index] > 0 and total + minor < abs(gross) + PAID_RESIDUE:
            total += minor
            kinds[index] = 'payments' if alone and (start in transit or repaid[end] < minor) else 'assumed'
        else:
            kinds[index] = 'open'
    first = next((index for index in rest if amounts[index] > 0), None)
    if alone and first is not None and all(kinds[index] == 'open' for index in rest):
        total += amounts[first]
        kinds[first] = 'assumed'
    kinds.update(dict.fromkeys(onward, 'passing' if is_covered(abs(gross), total) else 'open'))
    return Split(*([booking for index, booking in enumerate(bookings) if kinds.get(index, 'payments') == kind] for kind in Split._fields))


def per_booking(payments, taken=frozenset()):
    """Die Zahlungen, deren Satz in den Büchern steht, je Buchung zusammengezählt: Je Rechnung und Buchung gibt es nur eine Zuordnung. Was sich aufhebt (gebucht
    und storniert), entfällt. An einer Buchung aus ``taken`` ist die Rechnung schon zugeordnet: Dort kommt jede Zahlung an ihren Satz."""
    by_target = {}
    for payment in payments:
        if payment.target is not None:
            by_target.setdefault(payment.target, []).append(payment)
    merged = []
    for target, members in by_target.items():
        minor = sum(payment.minor for payment in members)
        if same_amount(minor, 0):
            continue
        if target in taken:
            merged += [payment._replace(target=payment.entry) for payment in members]
        else:
            merged.append(members[0]._replace(minor=minor, own=frozenset().union(*(payment.own for payment in members)),
                                              near=frozenset().union(*(payment.near for payment in members))))
    return merged


def _can_stand_for(link, payment):
    """Kann die Zuordnung für diese Zahlung (oder Umbuchung) stehen? Sie hängt an einer ihrer Buchungen – außer die App hat sie geschrieben, und der Satz der
    Zahlung steht unter derselben Bewegung: In der App lässt sich nur zuordnen, was die Sätze dort frei lassen, also ist es anderes Geld."""
    return link.booking_id in payment.own and not (link.by_app and link.booking_id == payment.movement)


def _clusters(payments, links):
    """Zahlungen und Zuordnungen, die zusammengehören (:func:`_can_stand_for`): ``[(Zahlungen, Zuordnungen)]`` in der Reihenfolge der Zahlungen.

    Eine Zuordnung kann für mehrere Zahlungen stehen (zwei Sätze einer Rechnung unter EINER Bewegung: je Rechnung und Buchung gibt es nur eine), und eine
    Zahlung kann an mehreren Buchungen zugeordnet sein. Verglichen werden darum die Summen einer Gruppe, nicht einzelne Paare. Eine Zahlung, für die keine
    Zuordnung stehen kann, steht allein."""
    clusters = []                                             # [(Stellen der Zuordnungen, Zahlungen)]
    for payment in payments:
        places = {place for place, link in enumerate(links) if _can_stand_for(link, payment)}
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
    return [(members, [links[place] for place in sorted(places)]) for places, members in clusters]


def _days_apart(payment, link):
    """Der Abstand in Tagen zwischen einer Zahlung und einer Zuordnung an einer fremden Buchung – ``None``, wenn es sicher zwei Zahlungen sind: zwei
    verschiedene Kontoumsätze der Datei, der Rest ihrer eigenen Bewegung (:func:`_can_stand_for`), oder mehr als ``SAME_MOVEMENT_DAYS`` Tage (gleich hohe
    Raten). Ohne lesbaren Tag gilt 0."""
    if link.booking_id in payment.own or payment.line is not None and link.line is not None and payment.line != link.line:
        return None
    try:
        days = abs((date.fromisoformat(str(payment.day)[:10]) - date.fromisoformat(str(link.day)[:10])).days)
    except ValueError:
        return 0
    return days if days <= SAME_MOVEMENT_DAYS else None


def _match_near(payments, links, on_way):
    """Schritt 3a von :func:`plan_payments`: die Zahlungen, die schon an der Umbuchung ihres Geldes (``on_way``: Zuordnungen) oder von einem früheren Import an
    einem gleich hohen Satz ihres Vorgangs zugeordnet sind – ``{Stelle der Zahlung: Stelle der Zuordnung}``."""
    found = {}
    for index, payment in enumerate(payments):
        place = next((place for place, link in enumerate(links) if place not in found.values() and same_amount(link.minor, payment.minor)
                      and (link in on_way or link.booking_id in payment.near and not link.by_app)), None)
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


def _at_its_entry(link, payment):
    """Hängt die Zuordnung am Satz der Zahlung, mit ihrem Betrag? Dann gehört sie sicher zu ihr."""
    return link.booking_id == payment.entry and same_amount(link.minor, payment.minor)


def _partly(links, payments, places):
    """Die Stellen der Zahlungen (aus ``places``), für die diese Zuordnungen stehen: jede für einige, für die sie stehen kann, mit genau ihrem Betrag – ``None``,
    wenn das nicht aufgeht. Passt es mehrfach, zuerst die, deren Satz in den Büchern steht: So kommt am wenigsten neu dazu. Darunter die, deren Satz unter der
    Bewegung der Zuordnung steht: Nur sie ordnet der Import dort zu, einen gelösten an ihm selbst."""
    if not links:
        return set()
    link, *others = links
    own = [place for place in places if _can_stand_for(link, payments[place])]
    if len(own) > _MOST_PAYMENTS:
        return None
    parts = [part for size in range(len(own), 0, -1) for part in combinations(own, size) if same_amount(link.minor, sum(payments[place].minor for place in part))]
    for part in sorted(parts, key=lambda part: (sum(payments[place].target is None for place in part),
                                                sum(payments[place].movement != link.booking_id for place in part))):
        found = _partly(others, payments, [place for place in places if place not in part])
        if found is not None:
            return found.union(part)
    return None


def _paid_by(links, payments):
    """Für welche der Zahlungen (an gemeinsamen Buchungen) diese Zuordnungen stehen: ``(diese, die übrigen)`` – keine, wenn ihre Beträge zu keinen passen.

    Sicher sind die am Satz (:func:`_at_its_entry`). Die anderen stehen zusammen für alle übrigen oder für die, deren Satz in den Büchern steht (mehr könnte kein
    Import zuordnen) – sonst jede für einen Teil (:func:`_partly`)."""
    paid, there = set(), []
    for link in links:
        place = next((place for place, payment in enumerate(payments) if place not in paid and _at_its_entry(link, payment)), None)
        if place is None:
            there.append(link)
        else:
            paid.add(place)
    others = [place for place in range(len(payments)) if place not in paid]
    found = next((part for part in (others, [place for place in others if payments[place].target is not None])
                  if same_amount(sum(link.minor for link in there), sum(payments[place].minor for place in part))), None)
    found = _partly(there, payments, others) if found is None else found
    if found is None:
        return [], payments
    paid.update(found)
    return tuple([payment for place, payment in enumerate(payments) if (place in paid) == kind] for kind in (True, False))


def come_back(payments, removed, rows, links, gross, source_gross, credit=None, foreign=frozenset(), occupied=frozenset()):
    """Sind diese Zahlungen der Rechnung nach dem nächsten Import alle zugeordnet, wenn der Nutzer vorher die Zuordnungen ``removed`` entfernt? Das zeigt ein
    Probelauf ohne sie; die übrigen Angaben sind die von :func:`plan_payments`. Neben einer anderen Rechnung, die an der Buchung bleibt (``occupied``), käme eine
    Zahlung nicht sicher wieder, an eine stornierte Rechnung keine."""
    if credit is not None:
        return not payments
    plan = plan_payments(rows, [link for link in links if link not in removed], gross, source_gross, None, foreign, trial=True)
    there = frozenset().union(*(payment.own for payment in plan.done), *(payment.own for payment in plan.new if payment.own.isdisjoint(occupied)))
    return all(payment.entry in there for payment in payments)


def plan_payments(rows, links, gross, source_gross, credit=None, foreign=frozenset(), occupied=frozenset(), trial=False):
    """Was mit den Zahlungen der Datei zu EINER Rechnung geschieht (:data:`Plan`).

    ``rows``: ihre Zahlungen und Umbuchungen (:data:`Split` aus :data:`SourcePayment`), ``links``: die vorhandenen Zuordnungen (:data:`Link`) – bei einer in der
    App stornierten Rechnung dazu die ihrer Stornorechnung und der Rechnungen, die sie ersetzen: Dorthin gehen Erstattung und Zahlung. ``gross``,
    ``source_gross``: der Rechnungsbetrag in der App und in der Datei, in Minor Units (eine Gutschrift negativ), ``credit``: das Guthaben einer stornierten
    Rechnung, sonst ``None``, ``foreign``: die Buchungen, die die Datei kennt, dieser Rechnung aber nicht gibt (:func:`strays`), ``occupied``: die, an denen eine
    andere Rechnung hängt und bleibt (von Hand zugeordnet, oder sie bekäme ihre Zahlung nicht wieder). Zum Entfernen einer Zuordnung rät ein Hinweis nur, wenn die
    Zahlung wiederkommt (:func:`come_back`), sonst heißt es „bitte prüfen“; ``trial``: der Probelauf dazu, ohne Rat.

    1. Steht an den Buchungen einer Zahlung (``own``) schon eine Zuordnung, wird sie nie noch einmal zugeordnet. Stimmt die Summe, ist nichts zu tun; passt sie
       nur zu einem Teil der Zahlungen an diesen Buchungen, fehlen die anderen (:func:`_paid_by`). Sonst kommt ein Hinweis (:func:`payment_doubled`,
       :func:`payment_differs`); steht keiner der Sätze in den Büchern, nur, wenn die Zuordnungen früherer Importe nicht passen – was der Nutzer dann
       zugeordnet hat, ist seine Entscheidung (5.). Was die App neben einer Zahlung zugeordnet hat, zählt für sie nicht (:func:`_can_stand_for`). Zum Entfernen
       einer Zuordnung aus der App rät der Hinweis nur, wenn sie sicher dasselbe Geld ist (``same``): Ihre Bewegung hat keinen Platz für beides, und die Datei
       gibt der Rechnung mindestens so viel.
    2. Die übrigen Zahlungen werden je Buchung zusammengezählt (:func:`per_booking`). Trägt die Bewegung schon eine Zuordnung dieser Rechnung (ein Teil aus 1.,
       der Rest aus der App), kommt die Zahlung an ihren Satz.
    3. Trägt die Rechnung noch eine Zuordnung mit diesem Betrag, ist sie es: an einem gleich hohen Satz desselben Vorgangs (``near``) oder an der Umbuchung
       ihres Geldes ohne Hinweis, an einer anderen Buchung mit :func:`payment_elsewhere` – die Zahlung steht dann wohl zweimal in den Büchern – oder, wenn
       die Datei diese Buchung selbst kennt (``foreign``), mit :func:`payment_misplaced`. Sonst sind zwei verschiedene Kontoumsätze und Tage, die weit
       auseinanderliegen, zwei Zahlungen (:func:`_days_apart`). Ist die Umbuchung zusätzlich zur Zahlung zugeordnet, sagt es :func:`payment_transfer`,
       bei einem Satz ihres Vorgangs :func:`payment_doubled` – nicht, wenn es der Rest ist, den die App neben ihnen zugeordnet hat.
    4. Was bleibt, wird zugeordnet – außer die Rechnung wäre damit überzahlt und trägt eine Zuordnung, die nicht aus der Datei folgt (aus der App, oder
       ihre Summe stimmt nicht, 1.): :func:`payment_exceeds`. Eine Erstattung zählt dabei zuerst. Eine Rechnung, die schon in der Quelle überzahlt ist,
       bleibt es. Kommt etwas zu einer Zuordnung dazu, die die Datei nicht kennt, nennt :func:`payment_beside` beide (der Aufrufer, wenn feststeht, was er
       schreibt). Trägt die Rechnung in der App einen anderen Betrag als in der Datei, ist es wohl eine andere: nichts zuordnen (:func:`invoice_differs`).
    5. Fehlt der Satz einer Zahlung in den Büchern (in der App gelöscht oder geändert), nennt sie :func:`payment_without_entry`, solange die Zahlungen die
       Rechnung nicht decken – eine Erstattung immer: Ohne sie sieht die Rechnung bezahlt aus.

    **Storniert in der App** (``credit``): Statt 4 wird nur eine Erstattung zugeordnet, bis zum Guthaben – sonst bliebe es stehen, und der Kunde bekäme
    sein Geld zweimal. Fehlt ihr Satz, nennt sie 5; alles andere nennt :func:`invoice_cancelled`."""
    def again(payments, *removed):
        return not trial and come_back(payments, removed, rows, links, gross, source_gross, credit, foreign, occupied)

    passing, unclear = (frozenset().union(*(transfer.own for transfer in part)) for part in (rows.passing, rows.open))
    transfers = passing | unclear
    on_way = [link for link in links if any(_can_stand_for(link, transfer) for transfer in rows.passing + rows.open)]           # an der Umbuchung zugeordnet
    notes, unknown, named = [transfer_unclear(payment.minor, True) for payment in rows.assumed], [], []
    left = list(links)                                        # Zuordnungen, zu denen (noch) keine Zahlung der Datei gehört
    missing, gone, done, silent = [], [], [], []              # was fehlt: mit und ohne Satz in den Büchern; was schon zugeordnet ist; (3.) ohne Hinweis und Satz
    for members, standing in _clusters([*rows.payments, *rows.assumed], links):
        paid, rest = _paid_by(standing, members)
        done += paid
        left = [link for link in left if link not in standing]
        lost = [payment for payment in rest if payment.target is None and not same_amount(payment.minor, 0)]
        gone += [payment for payment in lost if not any(_at_its_entry(link, payment) for link in standing)]
        present = [payment for payment in rest if payment.target is not None]
        if paid or not standing:
            missing += present
            continue
        unknown += standing
        imported = [link for link in standing if not link.by_app]
        if present or imported and not _paid_by(imported, members)[0]:
            there, wanted, whole = (sum(row.minor for row in part) for part in (standing, present or members, members))
            doubled = len(standing) > 1 and same_amount(there, 2 * wanted)
            same = not any(link.by_app and (abs(link.minor) >= abs(whole) + _SAME or not overbooked([link.minor, whole], link.room)) for link in standing)
            back = same and (lost or present) and again(lost + present, *standing)
            notes.append(payment_doubled(wanted, same) if doubled else payment_differs(there, whole, back))
            named += standing

    beside = {link.booking_id for link in left if link in on_way}               # ist die Umbuchung selbst zugeordnet, nennt :func:`payment_transfer` sie
    notes += [transfer_unclear(transfer.minor, False) for transfer in rows.open if transfer.own.isdisjoint(beside)]
    waiting = per_booking(missing, {link.booking_id for link in links}) + gone
    near = _match_near(waiting, left, on_way)
    moved = [left[place] for place in near.values() if left[place].booking_id not in transfers]
    done += [waiting[index] for index in near]
    waiting, left = _rest(waiting, near), _rest(left, near.values())
    sure = [link for link in on_way if link.booking_id not in unclear and (
        not link.by_app or any(_can_stand_for(link, row) and same_amount(link.minor, row.minor) for row in rows.passing))]
    moving = [link for link in left if link in on_way]
    notes += [payment_transfer(link.minor, link in sure and again(waiting, link)) for link in moving]
    twice = [link for link in left if link.booking_id not in transfers | foreign and not link.by_app
             and any(link.booking_id in payment.near and same_amount(link.minor, payment.minor) for payment in done)]
    notes += [payment_doubled(link.minor) for link in twice]
    named += moving + twice
    unknown += twice
    left = [link for link in left if link not in twice]
    elsewhere = _match_elsewhere(waiting, left, foreign)
    for index, place in sorted(elsewhere.items()):
        payment, link = waiting[index], left[place]
        moved.append(link)
        if link.booking_id in foreign:
            notes.append(payment_misplaced(payment.minor, again([payment], link)))
            named.append(link)
        elif payment.target is not None:
            notes.append(payment_elsewhere(payment.minor))
        else:
            silent.append(link)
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
    if new and abs(gross - source_gross) >= PAID_RESIDUE:
        new = []
        notes.append(invoice_differs(gross, source_gross))
    return Plan(new, done, notes, left, unknown + silent, moved, named)


def strays(links, ours, given):
    """Die Zuordnungen aus ``links`` an Buchungen, die die Datei selbst gebucht hat, ihrer Rechnung aber nicht gibt.

    ``ours``: die Rechnung, dazu die Belege, die an ihre Stelle getreten sind, ``given``: ``{Buchung: die Rechnungen, die die Datei dort nennt}`` – alle Buchungen,
    an denen Sätze der Datei stehen. Was die App neben ihnen zugeordnet hat (``Link.by_app``), ist der Rest der Bewegung und zählt nie; jede andere Zuordnung
    stammt aus einem früheren Import: Seitdem hat sich die Quelle geändert."""
    return [link for link in links if not link.by_app and link.booking_id in given and given[link.booking_id].isdisjoint(ours)]


def overbooked(there, room):
    """Hängt zusammen mehr an einer Buchung (``there``: die Beträge der Zuordnungen), als sie verteilen kann?"""
    return (sum(there) - room) * (-1 if room < 0 else 1) >= PAID_RESIDUE


def other_invoices(payment, ours, held, unknown, room, new=False):
    """Die anderen Rechnungen (IDs), denen das Geld einer Zahlung schon zugeordnet ist – leer, wenn ihre Buchungen Platz für beide haben.

    ``payment``: die Zahlung (``own``, ``minor``), ``ours``: ihre Rechnung samt den Belegen, die an ihre Stelle getreten sind, ``held``: ``{Buchung: {Rechnung:
    zugeordnet}}``, an einer Bewegung mit dem, was an ihren Sätzen hängt, ``unknown``: was nicht aus der Datei folgt (``Plan.unknown``) – für eine neue
    Zuordnung dazu, was dort für eine Zahlung steht, die die Datei an einer anderen Buchung führt (``Plan.moved``), ``room``: was je Buchung zu verteilen ist
    (``Link.room``). Was die Datei selbst dort einer anderen Rechnung gibt (Sammelzahlung), zählt nie, auch wenn es mehr ist. ``new``: Die Zahlung ist noch
    nicht zugeordnet – dann nimmt ihr auch Platz, was ihre eigene Rechnung dort schon hat."""
    sign = 1 if payment.minor > 0 else -1
    found = set()
    for booking_id in payment.own:
        foreign = {other for other, there in unknown.get(booking_id, {}).items() if other not in ours and there * sign > 0}
        used = payment.minor + sum(there for other, there in held.get(booking_id, {}).items() if new or other not in ours)
        if foreign and (used - room.get(booking_id, 0)) * sign >= PAID_RESIDUE:
            found |= foreign
    return found
