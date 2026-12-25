# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Welche Zahlung der WISO-Datenbank steht schon an ihrer Rechnung, welche fehlt, was passt nicht zusammen? Die reinen Regeln (``db/wiso_payments.py``).

Den ganzen Weg – Datei, Buchungssätze, Zuordnung, Seite – prüft ``tests/test_wiso_fdb_reimport.py``. Alle Beträge und Nummern sind erfunden.
"""
import pytest

from db.wiso_payments import (Link, SourcePayment, Split, invoice_cancelled, invoice_differs, other_invoices, overbooked, payment_beside, payment_differs,
                              payment_doubled, payment_elsewhere, payment_exceeds, payment_misplaced, payment_of_other, payment_transfer, payment_without_entry, per_booking,
                              plan_payments, split_bookings, strays, transfer_unclear)
from importers.wiso_fdb import WisoBooking
from money import to_minor

DAY = '2026-02-20'


def pay(amount, booking=None, own=None, near=(), day=DAY, line=None, entry=None):
    """Eine Zahlung der Datei über ``amount`` Euro; ``booking``: die Buchung, an die sie käme (ohne Angabe steht ihr Satz nicht in den Büchern) – ihr Satz, oder
    mit ``entry`` die Bewegung, unter der dieser Satz steht."""
    movement, own = None if entry is None else booking, {booking, entry} if own is None else own
    return SourcePayment(to_minor(amount), booking, booking if entry is None else entry, movement, frozenset(own) - {None}, frozenset(near), day, line)


def link(amount, booking, day=DAY, line=None, by_app=False, room=None):
    """Eine vorhandene Zuordnung über ``amount`` Euro an ``booking``, die ``room`` Euro verteilen kann (ohne Angabe genau diese); ``by_app``: in der App
    zugeordnet, nicht vom Import."""
    return Link(100 + booking, 1, booking, to_minor(amount), to_minor(amount), day, line, to_minor(amount if room is None else room), by_app)


def whole_plan(payments, links, gross=119, source=None, credit=None, transfers=(), foreign=(), assumed=(), unclear=(), occupied=()):
    """``source``: der Rechnungsbetrag in der Datei, wenn er ein anderer ist, ``transfers``: die Buchungen der Umbuchungen, die nur gezeigtes Geld weiterbewegen
    (oder sie selbst), ``assumed``, ``unclear``: die ungewissen Umbuchungen – die einen zählen als Zahlung, die anderen nicht."""
    passing = [transfer if isinstance(transfer, SourcePayment) else pay(1, transfer) for transfer in transfers]
    rows = Split(payments, passing, list(assumed), list(unclear))
    return plan_payments(rows, links, to_minor(gross), to_minor(gross if source is None else source), None if credit is None else to_minor(credit),
                         frozenset(foreign), frozenset(occupied))


def plan(*args, **kwargs):
    """``([(Buchung, Betrag in Euro)] der neuen Zuordnungen, Hinweise)`` (:func:`whole_plan`)."""
    result = whole_plan(*args, **kwargs)
    return [(payment.target, payment.minor / 10000) for payment in result.new], result.notes


BANK, SECOND, CLEARING, DEBTORS, SUPPLIES = 1800, 1810, 1460, 10000, 6815
PAID = (BANK, DEBTORS, 119)
ARRIVED, PAYOUT = (CLEARING, DEBTORS, 119), (BANK, CLEARING, 119)


@pytest.mark.parametrize('gross,entries,kinds', [
    (119, [ARRIVED, PAYOUT], 'Zahlung Weg'),
    (119, [PAYOUT, ARRIVED], 'Weg Zahlung'),
    (119, [ARRIVED, (BANK, CLEARING, 60), (BANK, CLEARING, 59)], 'Zahlung Weg Weg'),
    (119, [ARRIVED, (BANK, CLEARING, 115.5)], 'Zahlung Weg'),
    (119, [ARRIVED, (BANK, CLEARING, 500)], 'Zahlung Weg'),
    (119, [(SECOND, DEBTORS, 119), (CLEARING, SECOND, 119), PAYOUT], 'Zahlung Weg Weg'),
    (119, [PAYOUT], 'Zahlung'),
    (119, [(BANK, CLEARING, 59.5), (BANK, CLEARING, 59.5)], 'Zahlung Zahlung'),
    (119, [(BANK, SECOND, 119), (SECOND, CLEARING, 119)], 'Weg Zahlung'),
    (119, [(BANK, BANK, 119)], 'Zahlung'),
    (119, [PAYOUT, (CLEARING, BANK, 119)], 'Weg Weg'),
    (119, [PAYOUT, (SUPPLIES, BANK, -3.5)], 'Zahlung Zahlung'),
    (119, [PAYOUT, (DEBTORS, BANK, -19)], 'Zahlung Zahlung'),
    (119, [PAYOUT, (DEBTORS, BANK, -119)], 'Zahlung Zahlung'),
    (119, [PAID, (DEBTORS, CLEARING, -19), (CLEARING, BANK, 19)], 'Zahlung Zahlung Weg'),
    (119, [PAID, (BANK, CLEARING, -119)], 'Zahlung Weg'),
    (119, [ARRIVED, (DEBTORS, BANK, -19), (BANK, SECOND, 19)], 'Zahlung Zahlung Weg'),
    (119, [ARRIVED, (DEBTORS, BANK, -19), (BANK, SECOND, 19), (BANK, SECOND, 19)], 'Zahlung Zahlung Weg angenommen'),
    (119, [PAID, (DEBTORS, BANK, -19), (BANK, SECOND, 50)], 'Zahlung Zahlung offen'),
    (119, [(BANK, DEBTORS, 50), (DEBTORS, BANK, -119), (BANK, SECOND, 119)], 'Zahlung Zahlung angenommen'),
    (119, [(BANK, DEBTORS, 100), (DEBTORS, BANK, -19), (BANK, CLEARING, 19)], 'Zahlung Zahlung angenommen'),
    (119, [(DEBTORS, CLEARING, -119), (CLEARING, BANK, 119)], 'Zahlung Weg'),
    (119, [(DEBTORS, BANK, -119), (BANK, SECOND, 119)], 'Zahlung angenommen'),
    (238, [PAID, PAYOUT], 'Zahlung angenommen'),
    (238, [ARRIVED, PAYOUT, PAYOUT], 'Zahlung Weg angenommen'),
    (238, [ARRIVED, (BANK, CLEARING, 115.5), PAYOUT], 'Zahlung Weg angenommen'),
    (238, [PAYOUT, PAID], 'angenommen Zahlung'),
    (237.991, [PAID, PAYOUT], 'Zahlung angenommen'),
    (237.99, [PAID, PAYOUT], 'Zahlung offen'),
    (119, [PAID, PAYOUT], 'Zahlung offen'),
    (119, [(SECOND, DEBTORS, 119), PAYOUT], 'Zahlung offen'),
    (178.5, [PAID, (BANK, CLEARING, 59.5), (BANK, SECOND, 59.5)], 'Zahlung angenommen offen'),
    (-119, [(DEBTORS, CLEARING, -119), (CLEARING, BANK, 119)], 'Zahlung Weg'),
    (-119, [(CLEARING, BANK, 119)], 'offen'),
    (-119, [(BANK, CLEARING, -119)], 'Zahlung'),
    (-238, [(DEBTORS, BANK, -119), (BANK, CLEARING, -119)], 'Zahlung angenommen'),
], ids=['Zahlung und Auszahlung', 'Auszahlung zuerst genannt', 'in zwei Teilen ausgezahlt', 'abzüglich Gebühr', 'mit anderen Zahlungen ausgezahlt', 'über drei Konten',
        'nur die Auszahlung', 'nur zwei Auszahlungen', 'eine Kette ist eine Zahlung', 'zwei Konten der Quelle unter einer Nummer', 'hin und zurück ist keine',
        'nur die Auszahlung, dazu eine Gebühr', 'nur die Auszahlung, dazu eine Teilerstattung', 'nur die Auszahlung, dazu die ganze Erstattung',
        'Erstattung über das Verrechnungskonto', 'negativ statt umgekehrt', 'Erstattung, vom zweiten Konto ausgeglichen', 'ebenso, zweimal',
        'mehr, als die Erstattung nahm', 'mehr erstattet, als ein Satz zeigt', 'vom Verrechnungskonto kommt kein Ausgleich', 'nur Erstattung und Ausgleich',
        'Erstattung und nur die Auszahlung vom zweiten Konto oder ihr Ausgleich', 'zweite Hälfte nur als Auszahlung', 'ebenso, beide über das Verrechnungskonto',
        'ebenso, die erste abzüglich Gebühr', 'ebenso, zuerst genannt', 'weniger als ein Cent zu viel', 'ein Cent zu viel', 'der Rechnung fehlt nichts',
        'ein Zwischensatz ohne Rechnung', 'nur eine passt noch dazu', 'Gutschrift: Erstattung und Ausgleich', 'Gutschrift: nur der Ausgleich',
        'Gutschrift: negativ statt umgekehrt', 'Gutschrift: zweite Hälfte nur als Umbuchung'])
def test_which_entries_of_an_invoice_are_payments(gross, entries, kinds):
    """``entries``: die Sätze einer Rechnung als (Soll, Haben, Betrag) – der Betrag wie nach dem Lesen: von einem Zahlungskonto weg negativ. *Weg*: Die
    Umbuchung bewegt nur gezeigtes Geld weiter; *angenommen*, *offen*: Die anderen Sätze sagen nicht, ob sie eine Zahlung ist."""
    assert kinds_of(gross, entries) == kinds.split()


def kinds_of(gross, entries):
    bookings = [WisoBooking(account=first, counter_account=second, amount=float(amount)) for first, second, amount in entries]
    split = split_bookings(bookings, {BANK, SECOND, CLEARING}, {CLEARING}, to_minor(gross))
    names = dict(zip(Split._fields, ('Zahlung', 'Weg', 'angenommen', 'offen')))
    return [names[kind] for booking in bookings for kind in Split._fields if any(booking is other for other in getattr(split, kind))]


ONWARD, COLLECTED, TOGETHER = (SECOND, CLEARING, 119), (BANK, SECOND, 500), (BANK, CLEARING, 500)


@pytest.mark.parametrize('gross,entries,kinds', [
    (119, [ONWARD, COLLECTED], 'Zahlung Weg'),
    (119, [COLLECTED, ONWARD], 'Weg Zahlung'),
    (119, [ONWARD, (BANK, SECOND, 119.01)], 'Zahlung Weg'),
    (238, [ONWARD, COLLECTED], 'Zahlung offen'),
    (119, [ARRIVED, (SECOND, CLEARING, 130), COLLECTED], 'Zahlung Weg Weg'),
    (238, [ARRIVED, (SECOND, CLEARING, 130), COLLECTED], 'Zahlung Weg offen'),
    (119, [(SECOND, DEBTORS, 119), (CLEARING, SECOND, 119), PAYOUT, PAYOUT], 'Zahlung Weg Weg offen'),
    (119, [PAYOUT, (DEBTORS, CLEARING, -19), (CLEARING, BANK, 19)], 'Zahlung Zahlung Weg'),
    (119, [TOGETHER], 'angenommen'),
    (119, [TOGETHER, PAYOUT], 'offen Zahlung'),
    (119, [TOGETHER, TOGETHER], 'angenommen offen'),
    (119, [TOGETHER, (SECOND, BANK, 600)], 'angenommen Weg'),
    (119, [PAYOUT, PAYOUT], 'Zahlung offen'),
    (119, [ARRIVED, TOGETHER, (CLEARING, BANK, 0)], 'Zahlung Weg Weg'),
    (119, [(SECOND, DEBTORS, 119), (BANK, SECOND, 119), (DEBTORS, CLEARING, -130), (CLEARING, BANK, 130), (SECOND, BANK, 119)], 'Zahlung Weg Zahlung Weg Weg'),
    (-119, [(BANK, CLEARING, -500)], 'angenommen'),
], ids=['vom zweiten Konto mit anderem Geld weiter', 'ebenso, zuerst genannt', 'ein Cent mehr, als dort ankam', 'ebenso, der Rechnung fehlt noch etwas',
        'erst auf dem dritten Konto mit anderem Geld', 'ebenso, der Rechnung fehlt noch mehr', 'ein zweites Mal weiter', 'was von der Bank zurückkam, ist nicht ihr Geld',
        'nur eine Auszahlung über mehr als die Rechnung', 'daneben die passende', 'zwei solche', 'mit noch mehr weiter', 'zwei gleiche, eine zu viel',
        'ohne Betrag', 'der Ausgleich einer Erstattung nimmt es nicht mit', 'Gutschrift: mehr als ihr Betrag'])
def test_transfers_alone_never_exceed_the_invoice_unnamed(gross, entries, kinds):
    """Zeigt kein Satz eine Zahlung, zählt eine Umbuchung als Zahlung – aber nicht jede Station desselben Geldes, und ohne Hinweis nur, was in die Rechnung passt."""
    assert kinds_of(gross, entries) == kinds.split()


def test_an_unclear_transfer_is_always_named():
    first, second = pay(119, 1), pay(119, 2)
    counted, skipped = (transfer_unclear(to_minor(119), kind) for kind in (True, False))
    assert counted.endswith(' zählt als Zahlung – ob sie eine ist, zeigen die anderen Buchungssätze der Rechnung nicht, bitte prüfen.')
    assert ' zählt nicht als Zahlung – ' in skipped
    assert plan([first], [], gross=238, assumed=[second]) == ([(1, 119), (2, 119)], [counted])
    assert plan([first], [link(119, 1), link(119, 2)], gross=238, assumed=[second]) == ([], [counted])
    assert plan([first], [], unclear=[second]) == ([(1, 119)], [skipped])
    assert plan([first], [link(119, 1), link(119, 2)], unclear=[second]) == ([], [payment_transfer(to_minor(119), again=False)])            # beide zugeordnet
    assert plan([first], [link(119, 1)], unclear=[pay(50, 1)]) == ([], [transfer_unclear(to_minor(50), False)])     # unter der Bewegung der Zahlung
    assert plan([first], [link(119, 1), link(19, 2, by_app=True)], unclear=[pay(119, 2, entry=3)]) == ([], [skipped])       # daneben ist der Rest zugeordnet


def test_a_payment_is_new_unless_one_of_its_bookings_carries_it():
    assert plan([pay(119, 2, own=[1, 2])], []) == ([(2, 119)], [])
    assert plan([pay(119, 2, own=[1, 2])], [link(119, 1)]) == ([], [])


def test_payments_under_one_booking_become_one_assignment():
    assert plan([pay(100, 1), pay(19, 1)], []) == ([(1, 119)], [])
    assert plan([pay(119, 1), pay(-119, 1)], []) == ([], [])                    # gebucht und storniert: nichts zuzuordnen


def test_an_assignment_with_another_sum_is_named_once():
    result = whole_plan([pay(100, 1), pay(19, 2)], [link(90, 1)])
    assert [payment.target for payment in result.new] == [2] and result.notes == [payment_differs(to_minor(90), to_minor(100))]
    assert result.unknown == [link(90, 1)] and result.strange == []             # ``strange`` nennt der Aufrufer noch einmal


def test_an_assignment_on_the_entry_and_on_its_movement_is_doubled():
    assert plan([pay(119, 2, own=[1, 2])], [link(119, 1), link(119, 2)]) == ([], [payment_doubled(to_minor(119))])
    assert plan([pay(119, 1)], [link(119, 1), link(119, 1)]) == ([], [payment_doubled(to_minor(119))])       # an der stornierten Rechnung und an ihrer Ersatzrechnung
    assert plan([pay(81, 5, entry=1), pay(38, own=[5])], [link(81, 1), link(81, 5)]) == ([], [payment_doubled(to_minor(81))])               # daneben fehlt ein Satz


def test_an_assignment_on_the_claim_beside_the_payment_is_doubled():
    """So ordnete eine ältere Version zu: zuerst an den ersten gleich hohen Satz des Vorgangs – die Forderung –, später dazu an die Bewegung."""
    payment, claim, own, doubled = pay(119, 2, near=[2, 5, 6]), link(119, 5), link(119, 2), [payment_doubled(to_minor(119))]
    assert plan([payment], [claim]) == plan([payment], [own]) == ([], []) and plan([payment], [claim, own]) == ([], doubled)
    assert plan([payment], [claim, link(119, 6)]) == ([], doubled)              # zwei solche: Eine steht für die Zahlung
    assert plan([payment], [link(50, 5), own]) == ([], [])                      # ein anderer Betrag ist nicht dieselbe Zahlung
    result = whole_plan([payment], [claim, own])
    assert (result.unknown, result.strange) == ([claim], [])                    # ``strange`` nennt der Aufrufer noch einmal
    other = pay(119, 7, day='2026-02-21')
    assert plan([payment, other], [claim, own], gross=238) == ([], [*doubled, payment_exceeds(to_minor(119))])
    assert plan([payment, pay(119, 3, near=[2, 5])], [claim, own], gross=238) == ([], [])                   # sie steht für die zweite des Vorgangs
    partly = [pay(100, 1, near=[1, 5]), pay(19, own=[1])], [link(100, 1), link(100, 5)]                     # der andere Satz der Bewegung fehlt in den Büchern
    assert plan(*partly) == ([], [payment_doubled(to_minor(100))])


@pytest.mark.parametrize('kind,note', [
    ({'transfers': [5]}, [payment_transfer(to_minor(119))]), ({'unclear': [pay(119, 5)]}, [payment_transfer(to_minor(119), again=False)]), ({'foreign': [5]}, []),
], ids=['Umbuchung', 'ungewisse Umbuchung', 'fremd'])
def test_a_second_assignment_in_the_group_is_named_once(kind, note):
    """Die Umbuchung hat ihren eigenen Hinweis, eine Buchung, die die Datei dieser Rechnung nicht gibt, bekommt ihn vom Aufrufer (``strays``)."""
    assert plan([pay(119, 2, near=[2, 5])], [link(119, 2), link(119, 5)], **kind) == ([], note)


def test_the_whole_sum_is_right_even_if_an_entry_has_changed_since():
    """Zugeordnet ist die ganze Bewegung; einen der Sätze darunter hat der Nutzer danach geändert."""
    assert plan([pay(100, 1), pay(19, own=[1])], [link(119, 1)]) == ([], [])


def test_the_sum_of_the_entries_in_the_books_is_enough():
    assert plan([pay(100, 1), pay(19, own=[1])], [link(100, 1)]) == ([], [payment_without_entry(to_minor(19))])


def test_an_assignment_for_some_of_the_payments_leaves_the_others_to_assign():
    """Mehrere Sätze einer Rechnung unter einer Bewegung, zugeordnet ist nur ein Teil: So ließ es eine ältere Version, oder ein Satz kam später dazu."""
    first, second, third = pay(60, 5, entry=1), pay(59, 5, entry=2), pay(60, 5, entry=3)
    assert plan([first, second], [link(60, 5)]) == ([(2, 59)], [])              # an ihrem Satz: Je Rechnung und Buchung gibt es nur eine Zuordnung
    assert plan([first, second, third], [link(119, 5)], gross=179) == ([(3, 60)], [])
    assert plan([first, second, third], [link(60, 3), link(59, 5)], gross=179) == ([(1, 60)], [])           # die am Satz gehört sicher zu ihm
    assert plan([first, pay(-60, 5, entry=4)], [link(60, 5)]) == ([(4, -60)], [])                           # danach storniert
    assert plan([first, second], [link(50, 5)]) == ([], [payment_differs(to_minor(50), to_minor(119))])
    result = whole_plan([first, second], [link(60, 5)])
    assert result.unknown == result.strange == []


def test_entries_that_are_missing_or_changed_do_not_confuse_the_others_of_the_movement():
    changed, missing, there = pay(81, 5, entry=1)._replace(target=None), pay(60, own=[5]), pay(30, 5, entry=2)
    left_out = [payment_without_entry(to_minor(60))]
    assert plan([changed, missing, there], [link(81, 1)], gross=221) == ([(5, 30)], left_out)
    assert plan([changed, missing, there], [link(81, 1), link(30, 5)], gross=221) == ([], left_out)         # so steht es nach dem ersten Lauf
    assert plan([missing, missing, there], [link(90, 5)], gross=150) == ([], left_out)                      # zwei gleiche: Einer fehlt noch
    assert plan([changed, there], [link(100, 5)], gross=221) == (                                           # nach dem Entfernen fehlten 81 €
        [], [payment_differs(to_minor(100), to_minor(111), again=False), payment_without_entry(to_minor(81))])


def test_each_assignment_stands_only_for_payments_of_its_own_booking():
    """Zwei Bewegungen (5, 6): Die 81 € an der zweiten gehören zu dem Satz darunter, nicht zu dem gleich hohen, der nur zur ersten gehört und fehlt."""
    changed, missing, there = pay(60, 5, entry=1)._replace(target=None), pay(81, own=[5]), pay(81, 6, own=[2, 5, 6], entry=2)
    left_out = [payment_without_entry(to_minor(81))]
    assert plan([changed, missing, there], [link(60, 5)], gross=300) == ([(6, 81)], left_out)
    assert plan([changed, missing, there], [link(60, 5), link(81, 6)], gross=300) == ([], left_out)
    first, second = pay(60, 5, entry=1), pay(60, 6, own=[2, 5, 6], entry=2)
    detached, both = pay(60, 1, own=[1, 5]), pay(60, 2, own=[2, 5, 6])          # gelöst sagt kein Satz, welche es ist: Die erste nähme zuerst die falsche
    for payments in ([second, first], [both, detached]):
        assert plan([*payments, pay(19, 5, entry=3)], [link(60, 5), link(60, 6)], gross=300) == ([(3, 19)], [])
    apart = [pay(60, 5, entry=1), pay(81, 6, entry=2), pay(19, 6, own=[3, 5, 6], entry=3)]                   # 81 € kamen nur auf der zweiten an
    assert plan(apart, [link(81, 5), link(19, 6)], gross=300) == ([], [payment_differs(to_minor(100), to_minor(160))])


def test_an_assignment_that_fits_two_ways_adds_as_little_as_possible():
    missing, small, smaller, last = pay(50, own=[5]), pay(30, 5, entry=2), pay(20, 5, entry=3), pay(19, 5, entry=4)
    assert plan([missing, small, smaller, last], [link(50, 5)], gross=119) == ([(4, 19)], [payment_without_entry(to_minor(50))])
    apart = [pay(30, own=[5]), pay(20, own=[5]), pay(50, 5, entry=1), last]     # umgekehrt: Der eine steht in den Büchern, die zwei fehlen
    assert plan(apart, [link(50, 5)], gross=119) == ([(4, 19)], [payment_without_entry(to_minor(30)), payment_without_entry(to_minor(20))])
    assert plan([pay(50, 5, entry=1), small, smaller, last], [link(50, 5)], gross=119) == ([(1, 50), (4, 19)], [])          # lieber zwei neue als drei
    many = [pay(amount, 5, entry=amount) for amount in range(10, 24)]           # so viele Möglichkeiten sucht niemand durch
    assert plan(many, [link(10, 5)], gross=300) == ([], [payment_differs(to_minor(10), to_minor(231))])


def test_an_assignment_at_a_movement_stands_for_the_entry_that_is_still_below_it():
    """Zwei gleich hohe Zahlungen einer Bewegung, den Satz der einen hat der Nutzer gelöst: An der Bewegung ordnet ein Import nur zu, was darunter steht."""
    detached, there = pay(60, 1, own=[1, 5]), pay(60, 5, entry=2)
    for payments in ([detached, there], [there, detached]):
        assert plan(payments, [link(60, 5)], gross=120) == ([(1, 60)], [])
    changed, last = there._replace(target=None), pay(19, 5, entry=3)            # ist sein Betrag geändert, zählt der, den ein Import noch zuordnen könnte
    assert plan([changed, detached], [link(60, 5)], gross=120) == ([], [payment_without_entry(to_minor(60))])
    assert plan([changed, detached, last], [link(60, 5)], gross=139) == ([(3, 19)], [payment_without_entry(to_minor(60))])


def test_a_payment_without_its_entry_is_named_while_the_invoice_is_not_covered():
    assert plan([pay(119, 1), pay(119)], [link(119, 1)]) == ([], [])
    assert plan([pay(69, 1), pay(50)], [link(69, 1)]) == ([], [payment_without_entry(to_minor(50))])
    assert plan([pay(69, 1), pay(0)], [link(69, 1)]) == ([], [])                # ein Satz über 0 € fehlt niemandem
    assert plan([pay(69, 1), pay(0, own=[1])], [link(50, 1)]) == ([], [payment_differs(to_minor(50), to_minor(69))])


def test_a_refund_without_its_entry_is_always_named():
    """Ohne die Rücklastschrift sieht die Rechnung bezahlt aus; bei einer stornierten bliebe das Guthaben stehen, obwohl das Geld schon zurück ist."""
    named = [payment_without_entry(to_minor(-119))]
    assert plan([pay(119, 1), pay(-119)], [link(119, 1)]) == ([], named)
    assert plan([pay(119, 1), pay(-119)], [link(119, 1)], credit=119) == ([], named)
    assert plan([pay(119, 1), pay(-119)], [link(119, 1)], credit=0) == ([], [])
    assert plan([pay(119, 1), pay(50, own=[1]), pay(-50, own=[1])], [link(119, 1)], gross=300) == ([], [])  # beide fehlen: Zugeordnet ist die Summe der Datei


def test_payments_joined_by_a_common_booking_are_compared_together():
    first, second, shared = pay(50, 1), pay(50, 2), pay(19, 1, own=[1, 2])
    links = [link(60, 1), link(59, 2)]
    assert plan([first, second, shared], links) == ([], [])
    assert plan([first, second, pay(19, own=[1, 2])], links) == ([], [])        # der Satz der dritten fehlt
    assert plan([first, second, shared, pay(10, own=[1])], links, gross=129) == ([], [payment_without_entry(to_minor(10))])
    assert plan([first, second._replace(own=frozenset([2, 3])), shared], [link(60, 1), link(30, 2), link(29, 3)]) == ([], [])


def test_the_same_amount_in_its_group_or_on_the_transfer_is_the_payment():
    assert plan([pay(119, 1, near=[1, 5])], [link(119, 5)]) == ([], [])
    assert plan([pay(119, 1)], [link(119, 7)], transfers=[7]) == ([], [])
    assert plan([pay(119, 1)], [link(119, 1), link(119, 7)], transfers=[7]) == ([], [payment_transfer(to_minor(119))])


def test_in_a_group_too_an_assignment_stands_for_one_payment_of_its_amount():
    two = [pay(119, 1, near=[1, 2, 5]), pay(119, 2, near=[1, 2, 5])]
    assert plan(two, [link(119, 5)], gross=238) == ([(2, 119)], []) and plan(two, [link(119, 5), link(119, 6)], gross=238, transfers=[6]) == ([], [])
    assert plan([pay(119, 1, near=[1, 5])], [link(50, 5)], gross=238) == ([(1, 119)], [])                   # die Bewegung trägt mehr als diese Zahlung


@pytest.mark.parametrize('day,same', [(DAY, True), ('2026-03-06', True), ('2026-03-07', False), ('2026-02-06', True), ('2026-02-05', False), (None, True)])
def test_the_same_amount_elsewhere_is_the_same_payment_up_to_two_weeks_apart(day, same):
    expected = ([], [payment_elsewhere(to_minor(119))]) if same else ([(1, 119)], [])
    assert plan([pay(119, 1)], [link(119, 9, day=day)], gross=238) == expected


@pytest.mark.parametrize('payment_line,link_line,same', [(1, 2, False), (1, 1, True), (1, None, True), (None, 2, True)])
def test_two_bank_lines_are_two_payments(payment_line, link_line, same):
    new, _notes = plan([pay(119, 1, line=payment_line)], [link(119, 9, line=link_line)], gross=238)
    assert new == ([] if same else [(1, 119)])


def test_a_payment_on_a_booking_of_the_file_that_is_not_its_own_is_misplaced():
    """``foreign``: Die Buchung kennt die Datei, gibt sie dieser Rechnung aber nicht. Der Rat, nach einer doppelten Buchung zu suchen, wäre falsch."""
    misplaced = ([], [payment_misplaced(to_minor(119))])
    assert plan([pay(119, 2)], [link(119, 1)], foreign=[1]) == misplaced
    assert plan([pay(119)], [link(119, 1)], foreign=[1]) == ([], [payment_misplaced(to_minor(119), again=False)])       # ohne ihren Satz käme sie nicht wieder
    twice = [link(119, 8), link(119, 9, day='2026-06-20')]                      # an einer zweiten Buchung, die ihr nicht gehört: Danach stünde diese für sie
    assert plan([pay(119, 5)], twice, gross=238, foreign=[8, 9]) == ([], [payment_misplaced(to_minor(119), again=False)])
    assert plan([pay(119)], [link(119, 1)]) == ([], [])                         # sonst steht dann diese Buchung für sie
    far = [pay(119, 2, day='2026-06-01', line=2)], [link(119, 1, line=1)]
    assert plan(*far, gross=238, foreign=[1]) == misplaced and plan(*far, gross=238) == ([(2, 119)], [])    # Tag und Kontoumsatz sagen dann nichts
    assert plan([pay(119, 2, near=[1])], [link(119, 1)], foreign=[1]) == ([], [])                           # so hat eine ältere Version zugeordnet


def test_the_plan_names_the_assignments_on_bookings_that_are_not_their_own():
    """Sie stehen für eine Zahlung, halten aber eine Buchung, die der Rechnung nicht gehört: Für eine andere ist dort kein Platz (``other_invoices``)."""
    def moved(payment, **kind):
        return whole_plan([payment], [link(119, 5)], **kind).moved
    assert moved(pay(119, 1)) == moved(pay(119, 1, near=[5])) == [link(119, 5)]
    assert moved(pay(119, 5)) == moved(pay(119, 1), transfers=[5]) == moved(pay(119, 1), unclear=[pay(119, 5)]) == []


def test_an_old_assignment_of_another_amount_is_named_without_an_entry_in_the_books():
    """Die Sätze der Zahlung sind gelöscht, geändert oder gar nicht angelegt. Was ein früherer Import zugeordnet hat, folgt dann aus nichts mehr; was der Nutzer
    in der App zugeordnet hat, ist seine Entscheidung."""
    gone, short = pay(19, own=[9]), payment_without_entry(to_minor(19))
    differs = payment_differs(to_minor(60), to_minor(19), again=False)
    assert plan([gone], [link(60, 9)], gross=60) == ([], [differs]) and plan([gone], [link(60, 9)], gross=79) == ([], [differs, short])
    assert plan([gone], [link(60, 9, by_app=True)], gross=60) == ([], []) and plan([gone], [link(60, 9, by_app=True)], gross=79) == ([], [short])
    assert whole_plan([gone], [link(60, 9)]).named == [link(60, 9)] and whole_plan([gone], [link(60, 9, by_app=True)]).named == []
    assert plan([pay(119, own=[5, 9], entry=None)], [link(119, 5), link(119, 9)]) == ([], [payment_doubled(to_minor(119))])


def test_the_advice_to_import_again_stands_only_where_the_import_would_assign():
    """An eine stornierte Rechnung und an eine mit anderem Betrag ordnet kein Import mehr zu: Die entfernte Zahlung wäre verloren."""
    payments, there = [pay(60, 5, entry=1), pay(59, 5, entry=2)], [link(70, 5)]
    again, check = ([payment_differs(to_minor(70), to_minor(119), again)] for again in (True, False))
    assert again[0].endswith(' – die Zuordnung entfernen und den Import wiederholen.') and check[0].endswith(' – bitte prüfen.')
    assert plan(payments, there) == ([], again)
    assert plan(payments, there, credit=70) == plan(payments, there, gross=70, source=119) == ([], check)
    misplaced = [payment_misplaced(to_minor(119), again=False)]
    assert misplaced[0].endswith(' – bitte prüfen.') and payment_misplaced(to_minor(119)).endswith(' – die Zuordnung entfernen und den Import wiederholen.')
    assert plan([pay(119, 2)], [link(119, 1)], credit=119, foreign=[1]) == plan([pay(119, 2)], [link(119, 1)], source=238, foreign=[1]) == ([], misplaced)
    transfers = [pay(119, 2), pay(59.5, 3)], [link(59.5, 3), link(59.5, 7)]                                 # die Umbuchung kann für die fehlende Zahlung stehen
    transfer, unsure = (payment_transfer(to_minor(59.5), again) for again in (True, False))
    assert transfer.endswith(' – das ist dieselbe Zahlung noch einmal, bitte diese Zuordnung entfernen.') and unsure.endswith(' – bitte prüfen.')
    assert plan(*transfers, credit=119, transfers=[7]) == ([], [unsure, invoice_cancelled(to_minor(119))])
    assert plan(*transfers, gross=238, transfers=[7])[1][0] == transfer
    assert plan([pay(119, 1)], [link(119, 1), link(119, 7)], credit=238, transfers=[7]) == ([], [payment_transfer(to_minor(119))])          # es fehlt keine
    assert plan([pay(119, 1), pay(50)], [link(119, 1), link(119, 7)], gross=169, transfers=[7]) == ([], [payment_transfer(to_minor(119), again=False)])
    assert payment_of_other(to_minor(119), ['7'], again=False).endswith(' ist noch der Rechnung 7 zugeordnet. Bitte prüfen.')
    assert payment_of_other(to_minor(119), ['7']).endswith(' zugeordnet. Dort entfernen und den Import wiederholen.')


def test_no_advice_to_import_again_while_another_invoice_keeps_the_booking():
    """Von Hand zugeordnet oder an einer Rechnung, an die kein Import zuordnet: Dort fände die Zahlung keinen Platz mehr, sie käme nicht wieder."""
    payments, there = [pay(60, 5, entry=1), pay(59, 5, entry=2)], [link(70, 5)]
    misplaced = [pay(119, 2, own=[2, 5])], [link(119, 9)]
    transfer = [pay(119, 2), pay(59.5, 3)], [link(59.5, 3), link(59.5, 7)]
    for occupied, free in (([], True), ([9], True), ([5], False)):
        assert plan(payments, there, occupied=occupied) == ([], [payment_differs(to_minor(70), to_minor(119), free)])
        assert plan(*misplaced, foreign=[9], occupied=occupied) == ([], [payment_misplaced(to_minor(119), free)])
    for occupied, free in (([3], True), ([2], False)):                          # die eine ist schon zugeordnet, die andere fehlt noch
        assert plan(*transfer, gross=238, transfers=[7], occupied=occupied)[1][0] == payment_transfer(to_minor(59.5), free)


def test_no_advice_to_import_again_while_what_stays_leaves_no_room_for_the_payment():
    """Nach dem Entfernen stünde die Zahlung neben den übrigen Zuordnungen der Rechnung: Überzahlt sie damit oder gilt eine davon als sie, kommt sie nicht wieder."""
    payment, days_later, weeks_later = pay(119, 5, entry=1), '2026-02-23', '2026-04-20'
    for gross, stays, free in ((119, link(19, 9, day=weeks_later), False), (138, link(19, 9, day=weeks_later), True),
                               (238, link(119, 9, day=days_later), False), (238, link(119, 9, day=weeks_later), True)):
        differs = [payment_differs(to_minor(100), to_minor(119), free)]
        assert plan([payment], [link(100, 5), stays], gross=gross) == ([], differs)
        assert plan([pay(119, 1)], [link(119, 8, day='2026-06-20'), stays], gross=gross, foreign=[8]) == ([], [payment_misplaced(to_minor(119), free)])
    for stays, free in ((50, True), (100, False)):                              # neben 59,50 € aus der Datei und dem, was bleibt, 119 € von 238 €
        there = [link(59.5, 3), link(59.5, 7), link(stays, 9, day=weeks_later)]
        assert plan([pay(119, 2), pay(59.5, 3)], there, gross=238, transfers=[7]) == (
            [], [payment_transfer(to_minor(59.5), free), payment_exceeds(to_minor(119))])


def test_an_assignment_that_stands_for_a_payment_without_its_entry_does_not_follow_from_the_file():
    """Kein Hinweis spricht von ihr, und dieselbe Buchung kann das Geld einer anderen Rechnung sein."""
    there = whole_plan([pay(119)], [link(119, 9)])
    assert there.notes == [] and there.moved == there.unknown == [link(119, 9)] and there.strange == []
    assert plan([pay(119), pay(50, 2)], [link(119, 9)]) == ([(2, 50)], [])      # überzahlt ist die Rechnung schon in der Quelle: bleibt so
    assert whole_plan([pay(119, near=[9])], [link(119, 9)]).unknown == whole_plan([pay(119, 1)], [link(119, 9)]).unknown == []


def test_the_plan_tells_which_assignments_its_notes_are_about():
    """An ihrer Buchung zählt für die Schlussprüfung nur, was die Datei der Rechnung dort gibt (``_overbooked_payments``)."""
    def named(*args, **kwargs):
        return [there.booking_id for there in whole_plan(*args, **kwargs).named]
    assert named([pay(119, 2, own=[1, 2])], [link(119, 1), link(119, 2)]) == [1, 2]                         # doppelt
    assert named([pay(100, 1)], [link(90, 1), link(20, 9)]) == [1]                                          # ein anderer Betrag; die fremde daneben nicht
    assert named([pay(119, 2, near=[2, 5])], [link(119, 5), link(119, 2)]) == [5]                           # am Vorgang
    assert named([pay(119, 1)], [link(119, 1), link(119, 7)], transfers=[7]) == [7]                         # an der Umbuchung
    assert named([pay(119, 1)], [link(119, 9)], foreign=[9]) == [9]             # an der Buchung einer anderen Rechnung
    assert named([pay(119, 1)], [link(119, 9)]) == []                           # an einer, die die Datei nicht kennt: Sie sagt nichts darüber
    assert named([pay(119)], [link(119, 9)]) == []                              # ohne Satz: Dann steht diese Buchung für sie
    assert named([pay(100, 1), pay(100, 2), pay(50)], [link(100, 1), link(10, 9)], gross=250) == []         # überzahlt, Satz fehlt: Das nennt keine Zuordnung


def test_an_invoice_with_another_amount_takes_no_new_payment():
    """Dieselbe Nummer, ein anderer Betrag: wohl eine andere Rechnung. Was schon zugeordnet ist, bleibt ohne Hinweis."""
    differs = [invoice_differs(to_minor(50), to_minor(119))]
    assert plan([pay(119, 1)], [], gross=50, source=119) == ([], differs)
    assert plan([pay(100, 1), pay(19, 2)], [], gross=50, source=119) == ([], differs)
    assert plan([pay(119, 1)], [link(119, 1)], gross=50, source=119) == ([], [])
    assert plan([pay(119, 1)], [], source=119.009) == ([(1, 119)], []) and plan([pay(119, 1)], [], source=119.01)[0] == []


def test_an_assignment_elsewhere_stands_for_one_payment_the_nearest():
    elsewhere = [payment_elsewhere(to_minor(119))]
    assert plan([pay(119, 1), pay(119, 2)], [link(119, 9)], gross=238) == ([(2, 119)], elsewhere)
    assert plan([pay(119, 1, day='2026-02-10'), pay(119, 2, day='2026-02-19')], [link(119, 9)], gross=238) == ([(1, 119)], elsewhere)
    links = [link(119, 8, day='2026-02-24'), link(119, 9, day='2026-02-21')]
    assert whole_plan([pay(119, 1)], links, gross=238).moved == [links[1]]


def test_beside_an_unknown_assignment_payments_stop_at_the_amount_of_the_invoice():
    assert plan([pay(100, 1), pay(100, 2)], [link(10, 9)], gross=150) == ([(1, 100)], [payment_exceeds(to_minor(100))])
    assert plan([pay(119, 1), pay(31, 2)], []) == ([(1, 119), (2, 31)], [])     # schon in der Quelle überzahlt: bleibt so


def test_a_credit_note_follows_the_same_rule_in_its_direction():
    assert plan([pay(-119, 1)], [link(-50, 9)], gross=-119) == ([], [payment_exceeds(to_minor(-119))])
    assert plan([pay(-69, 1)], [link(-50, 9)], gross=-119) == ([(1, -69)], [])


def test_a_refund_makes_room_for_a_payment():
    """An der Rechnung hängt eine Zahlung, die die Datei nicht kennt; dort ist sie noch einmal bezahlt und einmal erstattet."""
    assert plan([pay(119, 1), pay(-119, 2)], [link(119, 9, day='2026-01-02')]) == ([(1, 119), (2, -119)], [])


def test_a_cancelled_invoice_takes_refunds_up_to_its_credit():
    payments = [pay(119, 1), pay(-119, 2), pay(-119, 3), pay(50, 4), pay(20)]
    assert plan(payments, [link(119, 1)], credit=119) == ([(2, -119)], [invoice_cancelled(to_minor(-119)), invoice_cancelled(to_minor(50))])


def test_a_new_payment_beside_an_unknown_one_is_named_when_they_can_be_the_same():
    def beside(added, there):
        return (f'Neu zugeordnet sind {added} €; daneben sind {there} € zugeordnet, die nicht in der Datenbank stehen – bitte prüfen, ob eine Zahlung doppelt '
                'gebucht ist.')
    assert payment_beside([pay(60, 1)], [link(50, 9)]) == beside('60,00', '50,00')
    assert payment_beside([pay(50, 1), pay(50, 2)], [link(10, 8), link(10, 9)]) == beside('100,00', '20,00')
    assert payment_beside([pay(60, 1, line=1)], [link(50, 9)]) == beside('60,00', '50,00')
    assert payment_beside([pay(60, 1, line=1)], [link(50, 9, line=2)]) == ''    # zwei Kontoumsätze der Datei
    assert payment_beside([pay(-60, 1)], [link(50, 9)]) == ''                   # Erstattung und Zahlung
    assert payment_beside([], [link(50, 9)]) == payment_beside([pay(60, 1)], []) == ''


def test_a_booking_pays_two_invoices_only_when_it_has_room_for_both():
    full, amount = {5: {2: to_minor(119)}}, {5: to_minor(119)}
    assert other_invoices(pay(119, 5), {1}, full, full, amount) == {2}
    assert other_invoices(pay(60, 5), {1}, full, full, amount) == {2}
    assert other_invoices(pay(119, 5), {1}, full, full, {5: to_minor(238)}) == set()
    assert other_invoices(pay(119, 5), {1}, full, {}, amount) == set()          # so führt es die Datei (Sammelzahlung)
    assert other_invoices(pay(119, 5), {1, 2}, full, full, {5: to_minor(100)}) == set()                     # die Ersatzrechnung
    both = {5: {1: to_minor(119), 2: to_minor(119)}}
    assert other_invoices(pay(119, 5), {1}, both, full, {5: to_minor(238)}) == set()                        # schon zugeordnet: Sie zählt nicht zweimal
    assert other_invoices(pay(119, 5), {1}, both, full, {5: to_minor(237)}) == {2}
    refund, back = {5: {2: to_minor(-119)}}, pay(-119, 5)                       # eine Erstattung ebenso
    assert other_invoices(back, {1}, refund, refund, {5: to_minor(-119)}) == {2} and other_invoices(back, {1}, refund, refund, {5: to_minor(-238)}) == set()


def test_a_booking_is_overbooked_from_one_cent_beyond_its_room():
    for sign in (1, -1):
        room, half = to_minor(119 * sign), to_minor(59.5 * sign)
        assert not overbooked([room], room) and not overbooked([half, half + 99 * sign], room) and overbooked([half, half + 100 * sign], room)
        assert not overbooked([room, -room], room) and not overbooked([-room], room) and overbooked([room, half], room)


def test_an_assignment_on_a_booking_of_the_file_that_belongs_to_another_invoice_is_a_stray():
    one = link(119, 5)
    assert strays([one], {1}, {5: {2}}) == strays([one], {1}, {5: set()}) == [one]                          # einer anderen Rechnung, keiner
    assert strays([one], {1}, {}) == []                                         # die Datei kennt die Buchung nicht
    assert strays([one], {1}, {5: {1, 2}}) == strays([one], {1, 2}, {5: {2}}) == []                         # ihre eigene; die der Rechnung, die sie ersetzt


def test_an_assignment_of_the_app_stands_for_the_free_rest_of_its_movement():
    """In der App lässt sich nur zuordnen, was an einer Bewegung noch frei ist: Neben der Zahlung der Datei ist das anderes Geld und nichts zu melden."""
    by_hand = link(119, 5, by_app=True)
    assert strays([by_hand], {1}, {5: {2}}) == []
    assert plan([pay(119, 1)], [link(119, 1), by_hand], transfers=[pay(119, 5, entry=2)]) == ([], [])       # der Rest neben einer Umbuchung
    assert plan([pay(119, 1, near=[1, 2, 5])], [link(119, 1), by_hand]) == ([], [])                         # neben einem gleich hohen Satz des Vorgangs
    assert plan([pay(119, 5, entry=1)], [link(119, 1), by_hand]) == ([], [])    # neben dem Satz, an dem die Zahlung zugeordnet ist
    assert plan([pay(119, own=[5])], [by_hand], gross=238) == ([], [])          # ihr Satz blieb draußen, die App hat ihn schon gebucht: Es ist die Zahlung
    assert plan([pay(119, 5, entry=1), pay(119, 3)], [link(119, 1), by_hand], gross=238) == ([], [payment_elsewhere(to_minor(119))])        # doppelt gebucht?
    assert plan([pay(119, 5, entry=1), pay(-119, 5, entry=2)], [by_hand]) == ([], [])                       # Zahlung und Erstattung heben sich auf
    split = [pay(60, 1), pay(59, own=[5]), pay(0, own=[1, 5])], [link(60, 1), link(59, 5, by_app=True)]     # zusammen stimmt es
    assert plan(*split) == ([], []) and whole_plan(*split).strange == []


def test_an_assignment_of_the_app_is_other_money_only_beside_an_entry_under_its_movement():
    """Gehört eine Zahlung oder Umbuchung der Datei zu der Bewegung (5), und ihr Satz steht nicht dort, kann die Zuordnung der App ihr Geld sein."""
    by_hand, payment, elsewhere = link(119, 5, by_app=True), pay(119, 1), payment_elsewhere(to_minor(119))
    apart, below = pay(119, 2, own=[2, 5]), pay(119, 5, entry=2)
    assert plan([apart], [by_hand], gross=238) == ([], []) and plan([below], [by_hand], gross=238) == ([(2, 119)], [])
    assert plan([below], [by_hand]) == ([], [payment_exceeds(to_minor(119))])
    assert plan([apart], [link(119, 2), by_hand], gross=238) == ([], [payment_doubled(to_minor(119))])
    assert plan([below], [link(119, 2), by_hand], gross=238) == ([], [])
    unsure = [payment_transfer(to_minor(119), again=False)]
    for transfer, note in ((apart, [payment_transfer(to_minor(119))]), (pay(500, 2, own=[2, 5]), unsure), (below, [])):
        assert plan([payment], [link(119, 1), by_hand], gross=238, transfers=[transfer]) == ([], note)
    assert plan([payment], [link(119, 1), by_hand], gross=238, transfers=[pay(500, 2, own=[2, 5]), pay(119, 7)]) == ([], unsure)            # gleich hoch ist eine andere
    assert plan([payment], [by_hand], gross=238, transfers=[apart]) == ([], [])                             # die Zahlung ist an ihrer Umbuchung zugeordnet
    assert plan([payment], [by_hand], gross=238, transfers=[below]) == ([], [elsewhere])
    assert plan([pay(119, 1, near=[1, 2, 5])], [by_hand], gross=238) == ([], [elsewhere])                   # ein gleich hoher Satz des Vorgangs steht dort
    part = pay(60, 5, entry=2)
    assert plan([part, pay(119, own=[5])], [by_hand], gross=179) == ([(2, 60)], [])                         # sie steht für die zweite Zahlung
    assert plan([part, pay(119, 3, own=[3, 5])], [link(119, 3), by_hand], gross=300) == ([(2, 60)], [payment_doubled(to_minor(119))])
    changed = part._replace(target=None)                                        # sein Betrag ist in der App geändert, er steht trotzdem dort
    assert plan([changed], [link(60, 2), by_hand], gross=300) == ([], [])
    assert plan([changed], [by_hand], gross=300) == ([], [payment_without_entry(to_minor(60))])


def test_no_advice_to_remove_what_the_user_has_assigned():
    """Mit einem anderen Betrag als dem der Datei: Es kann anderes Geld derselben Bewegung sein, und kein Import ordnete es wieder zu."""
    payment = pay(119, 2, own=[2, 5])                                           # ihr Satz ist von der Bewegung gelöst
    for room, sure in (199, False), (198, True):                                # für beides ist Platz oder nicht: Dann ist es dasselbe Geld
        by_hand = link(80, 5, by_app=True, room=room)
        assert plan([payment], [by_hand], gross=300) == ([], [payment_differs(to_minor(80), to_minor(119), again=sure)])
        assert plan([payment], [link(119, 2), by_hand], gross=300) == ([], [payment_differs(to_minor(199), to_minor(119), again=sure)])
        same = link(119, 5, by_app=True, room=room + 39)
        assert plan([payment], [link(119, 2), same], gross=300) == ([], [payment_doubled(to_minor(119), sure)])
    more = link(130, 5, by_app=True)                                            # nach dem Entfernen kämen nur 119 € zurück
    assert plan([payment], [more], gross=300) == ([], [payment_differs(to_minor(130), to_minor(119), again=False)])
    assert payment_doubled(1190000, False).endswith(' (Buchungssatz und Bankbewegung) – bitte prüfen.')
    changed = payment._replace(target=None)                                     # zugeordnet ist sie, auch wenn der Satz in der App einen anderen Betrag trägt
    assert plan([changed], [link(119, 2), by_hand], gross=300) == ([], [])


def test_beside_the_assigned_rest_a_payment_goes_to_its_entry():
    """Die Bewegung (5) trägt für diese Rechnung schon die Zuordnung der App, und je Rechnung und Buchung gibt es nur eine: Die Zahlung der Datei kommt an ihren
    Satz (1). Zum Entfernen rät ein Hinweis nur für das, was nicht der Rest ist – den ordnete kein Import wieder zu."""
    payment, rest = pay(81, 5, entry=1), link(119, 5, by_app=True)
    assert plan([payment], [rest], gross=200) == ([(1, 81)], [])
    assert plan([payment], [rest, link(81, 1)], gross=200) == ([], [])
    assert plan([payment], [rest, link(50, 1)], gross=200) == ([], [payment_differs(to_minor(50), to_minor(81))])
    assert plan([payment], [rest]) == ([], [payment_exceeds(to_minor(81))])      # die Rechnung lautet über 119 €
    assert plan([pay(60, 5, entry=1), pay(21, 5, entry=2)], [rest], gross=200) == ([(1, 60), (2, 21)], [])
    assert plan([payment, pay(-81, 5, entry=2)], [rest], gross=200) == ([], [])                             # gebucht und storniert
    assert plan([pay(81, own=[5])], [rest], gross=200) == ([], [payment_without_entry(to_minor(81))])       # ihr Satz fehlt
    assert payment_beside([payment], [rest]) == '' != payment_beside([pay(81, 1)], [rest])                  # es ist sicher anderes Geld


def test_payments_of_one_booking_are_added_up():
    first, second = pay(119, 1, near=[1, 3]), pay(-3.5, 1, own=[1, 2], near=[1, 4])
    assert per_booking([first, pay(50, 5), second, pay(20)]) == [pay(115.5, 1, own=[1, 2], near=[1, 3, 4]), pay(50, 5)]
    assert per_booking([pay(119, 1), pay(-119, 1)]) == []


def test_the_refund_of_another_invoice_takes_no_room():
    held = {5: {2: to_minor(-50), 3: to_minor(100)}}
    assert other_invoices(pay(119, 5), {1}, held, {5: {2: to_minor(-50)}}, {5: to_minor(119)}) == set()
