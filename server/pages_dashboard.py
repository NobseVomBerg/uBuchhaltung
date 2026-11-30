# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Dashboard – die Übersicht aus den Kontobewegungen, in vier wählbaren Ansichten (``VIEWS``).

Jede Ansicht zeigt dieselben Zahlen, nur anders dargestellt. Gelesen wird über ``Database.get_dashboard_many`` (der gewählte
Zeitraum, derselbe Zeitraum ein Jahr früher und – wo die Ansicht ihn zeigt – der Verlauf über alle Jahre, in EINEM Lauf) und
``db.euer.euer_statement``. Die Seite schreibt nichts. Welche Ansicht ein Benutzer sieht, steht in seinen Stammdaten
(``Database.get_dashboard_view``); die Route reicht sie als ``view`` herein.

Gerechnet wird in Minor Units (``money.to_minor`` je Wert von ``get_dashboard``); Kommazahlen entstehen erst für die Lage der
Diagrammpunkte. Diagramme sind servererzeugtes SVG ohne Bibliothek, alle Farben und Maße stehen in ``buch.css`` (Block
„Dashboard“). Überall steht vor den Privatentnahmen die Zwischensumme ``OPERATING``, der Saldo danach – nie der Saldo allein.
"""
import calendar
import html as _html
import math
import sqlite3
import traceback
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from db import Database
from db.euer import EUER_FILTER_SUFFIX, EUER_LINK_TEXT, euer_statement
from db.reporting import bank_skr_numbers
from db.settings import SETTING_DASHBOARD_VIEW
from money import fmt_eur, from_minor, round_minor, to_minor
from .pages import Header1, Header2, Header3, Footer
from .period import MONTHS_NONE, period_filter_widget

# Nummer -> (Name in den Stammdaten, Beschreibung in einem Satz)
VIEWS = {
    1: ('Säulen', 'Eingänge nach oben, Ausgaben und Privat nach unten, das Vorjahr als Strich.'),
    2: ('Monatstabelle', 'Die Monate als Tabelle mit Balken in den Zellen, kein großes Diagramm.'),
    3: ('Aufgelaufen', 'Aufgelaufene Eingänge gegen Ausgaben, daneben die Übersicht als Treppe.'),
    4: ('Linien mit Vorjahr', 'Monatslinien mit Vorjahr, daneben der Verlauf über alle Jahre.'),
}
DEFAULT_VIEW = 4               # wer nichts gewählt hat (und jeder ungültige Wert) sieht diese
_VIEWS_WITH_HISTORY = frozenset({2, 3, 4})      # nur sie zeigen „Alle Jahre“ – Ansicht 1 liest den Verlauf gar nicht erst
HISTORY_FIRST_YEAR = 1990      # „alle Jahre“: ein Lauf von hier bis ins nächste Jahr, leere Jahre am Rand entfallen
_AXIS_WIDTH = 58               # Breite der Achsenbeschriftung in Pixeln
_PLOT_WIDTH = 1000             # Breite der Zeichenfläche in SVG-Einheiten (wird auf die Kastenbreite gestreckt)

# Topf -> (Bezeichnung, Farbklasse aus buch.css)
SERIES = (('income', 'Zahlungseingänge', 'dashIn'),
          ('expense', 'Betriebsausgaben', 'dashOut'),
          ('private', 'Privatentnahmen', 'dashPriv'))
_TONES = ('successColor', 'errorColor', 'warnColor')      # Textfarben der Übersicht, in der Reihenfolge von SERIES
# Zwischensumme aus Eingängen und Betriebsausgaben: Sie steht überall VOR den Privatentnahmen, der Saldo danach – so liest man
# Entnahmen und Saldo zusammen („eingebracht – entnommen – geblieben“). Eine Zahl des Dashboards, keine der EÜR.
OPERATING = 'Übrig vor Entnahmen'
# Was nach Ausgaben UND Entnahmen bleibt (ohne Überträge zwischen eigenen Konten) – die Fläche der Ansicht „Aufgelaufen“.
# Bewusst nicht „Überschuss“: Das klänge nach dem Ergebnis der EÜR.
AFTER_PRIVATE = 'Nach Entnahmen übrig'


# Schlüssel der Meldung nach dem Speichern in den Stammdaten -> (fester Satz, Farbklasse)
VIEW_SAVED, VIEW_INVALID, VIEW_FAILED = 'dashboard_saved', 'dashboard_invalid', 'dashboard_failed'
VIEW_MESSAGES = {VIEW_SAVED: ('Ansicht gespeichert.', 'successColor'),
                 VIEW_INVALID: ('Diese Ansicht gibt es nicht – nichts gespeichert.', 'errorColor'),
                 VIEW_FAILED: ('Die Ansicht ließ sich nicht speichern. Einzelheiten stehen im Server-Log.', 'errorColor')}


def stored_view(db: Database) -> int:
    """Die Ansicht aus den Stammdaten des Benutzers (Tabelle ``Settings``) – ohne Eintrag und bei jedem ungültigen Wert die
    Standardansicht. Auch wenn sich die Tabelle nicht lesen lässt (gelöscht oder mit anderen Spalten angelegt, etwa über die
    SQL-Konsole): Das Dashboard und die Stammdaten bleiben erreichbar, der volle Fehler steht im Server-Log."""
    try:
        return valid_view(db.get_setting(SETTING_DASHBOARD_VIEW))
    except sqlite3.Error:
        traceback.print_exc()
        return DEFAULT_VIEW


def valid_view(value) -> int:
    """Die Nummer einer Ansicht aus einem beliebigen Wert (Datenbank, Formular) – alles, was keine vorhandene Ansicht nennt, ist
    ``DEFAULT_VIEW``. Nie ein Fehler: Ein kaputter Eintrag darf das Dashboard nicht sperren."""
    text = str(value).strip() if value is not None and not isinstance(value, (bool, float)) else ''
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 2 and int(text) in VIEWS else DEFAULT_VIEW


def _esc(value) -> str:
    """Wert für HTML-Text und -Attribute maskieren (NULL = leer)."""
    return _html.escape(str(value if value is not None else ''), quote=True)


def _eur(minor: int, symbol: bool = True, dp: int = 2) -> str:
    """Betrag in Minor Units als maskierter Anzeigetext."""
    return _esc(fmt_eur(from_minor(minor), symbol=symbol, dp=dp))


def _euros(minor: int) -> float:
    """Minor Units als Kommazahl in Euro – NUR für die Lage eines Diagrammpunkts, nie für eine Summe oder einen Text."""
    return minor / (10 ** 4)


# ── Daten ────────────────────────────────────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Pots:
    """Die vier Töpfe des Dashboards in Minor Units (Vorzeichen wie ``get_dashboard``: Ausgaben negativ)."""
    income: int = 0
    expense: int = 0
    private: int = 0
    transfers: int = 0

    @property
    def balance(self) -> int:
        return self.income + self.expense + self.private + self.transfers

    @property
    def operating(self) -> int:
        """Übrig vor Entnahmen: Eingänge abzüglich Betriebsausgaben – was der Betrieb eingebracht hat, bevor etwas entnommen
        wurde. Mit den Privatentnahmen (und den Überträgen) ergibt er den Saldo."""
        return self.income + self.expense

    def __add__(self, other):
        return Pots(self.income + other.income, self.expense + other.expense, self.private + other.private,
                    self.transfers + other.transfers)

    def any(self) -> bool:
        return bool(self.income or self.expense or self.private or self.transfers)


def _pots(row: dict) -> Pots:
    return Pots(*(to_minor(row[key]) for key in ('income', 'expense', 'private', 'transfers')))


def _sum(pots) -> Pots:
    total = Pots()
    for item in pots:
        total = total + item
    return total


def previous_period(date_from: str, date_to: str) -> tuple[str, str] | None:
    """Derselbe Zeitraum ein Jahr früher – ``None``, wenn er länger als zwölf Kalendermonate ist oder sich nicht lesen lässt.
    Ein Monatsletzter bleibt Monatsletzter (29.02. -> 28.02. und umgekehrt)."""
    try:
        # nur die ersten zehn Stellen, wie die Monatsliste der Datenbankschicht: Angehängtes ändert den Zeitraum nicht
        first, last = date.fromisoformat(str(date_from)[:10]), date.fromisoformat(str(date_to)[:10])
    except (TypeError, ValueError):
        return None
    if last < first or first.year < 2 or (last.year - first.year) * 12 + last.month - first.month >= 12:
        return None

    def back(day: date) -> date:
        month_end = calendar.monthrange(day.year, day.month)[1]
        earlier_end = calendar.monthrange(day.year - 1, day.month)[1]
        return date(day.year - 1, day.month, earlier_end if day.day == month_end else min(day.day, earlier_end))

    return back(first).isoformat(), back(last).isoformat()


@dataclass(frozen=True)
class DashboardData:
    """Alles, was ein Entwurf zeigt – einmal gelesen, für jede Variante gleich."""
    date_from: str
    date_to: str
    account_ids: tuple
    range_label: str                  # maskiert
    totals: dict                      # ``get_dashboard``: Summen des Zeitraums (Kennzahlen)
    months: tuple                     # ((Beschriftung, Pots), …) des Zeitraums
    prev_total: Pots | None           # Summen desselben Zeitraums im Vorjahr
    prev_months: tuple | None         # dieselben Monate im Vorjahr, gleich viele wie ``months``
    years: tuple                      # ((Jahr, Pots), …) über alle Jahre mit Bewegungen
    statement: object                 # ``EuerStatement``
    running: bool                     # der Zeitraum läuft noch (Bis-Datum nicht vor heute)
    past: int                         # so viele Monate des Zeitraums haben schon begonnen: Linien enden dort, statt auf null zu fallen
    current_year: int                 # das Jahr von heute: In „alle Jahre“ ist es als laufend gekennzeichnet

    @property
    def total(self) -> Pots:
        return _pots(self.totals)

    @property
    def month_sum(self) -> Pots:
        return _sum(pots for _, pots in self.months)

    @property
    def prev_month_sum(self) -> Pots | None:
        return _sum(pots for _, pots in self.prev_months) if self.prev_months else None

    @property
    def year(self) -> str:
        """Das Jahr des Zeitraums, wenn er in einem Jahr liegt – sonst leer."""
        return self.date_from[:4] if self.date_from[:4] == self.date_to[:4] else ''

    @property
    def prev_year(self) -> str:
        return str(int(self.year) - 1) if self.year else 'Vorjahr'


def _range_label(date_from: str, date_to: str) -> str:
    if date_from[5:] == '01-01' and date_to[5:] == '12-31' and date_from[:4] == date_to[:4]:
        return _esc(date_from[:4])
    return f'{_esc(date_from)} &ndash; {_esc(date_to)}'


def load_dashboard_data(db: Database, date_from: str, date_to: str, account_ids, today: date, history: bool = True,
                        accounts=None) -> DashboardData:
    """Die Zahlen des Dashboards lesen – EIN Lauf ``get_dashboard_many`` (der Zeitraum, das Vorjahr und mit ``history`` der
    Verlauf über alle Jahre) und die EÜR des Zeitraums. Rein lesend. ``accounts``: die Zeilen von ``fetch_accounts``, wenn der
    Aufrufer sie schon hat."""
    earlier = previous_period(date_from, date_to)
    periods = [(date_from, date_to)]
    periods += [earlier] if earlier else []
    periods += [(f'{HISTORY_FIRST_YEAR}-01-01', f'{today.year + 1}-12-31')] if history else []
    runs = db.get_dashboard_many(periods, account_ids)
    totals, monthly = runs[0]
    months = tuple((entry['label'], _pots(entry)) for entry in monthly)

    prev_total, prev_months = None, None
    if earlier:
        prev_totals, prev_monthly = runs[1]
        if len(prev_monthly) == len(monthly):
            prev_total = _pots(prev_totals)
            prev_months = tuple((entry['label'], _pots(entry)) for entry in prev_monthly)

    by_year: dict[int, Pots] = {}
    for entry in (runs[-1][1] if history else ()):
        year = int(entry['year_month'][:4])
        by_year[year] = by_year.get(year, Pots()) + _pots(entry)
    filled = [year for year, pots in by_year.items() if pots.any()]
    years = tuple((year, by_year[year]) for year in range(min(filled), max(filled) + 1)) if filled else ()

    # Linien enden beim laufenden Monat – oder später, wenn schon Bewegungen mit einem Datum danach gebucht sind
    begun = sum(1 for entry in monthly if entry['year_month'] <= today.strftime('%Y-%m'))
    filled_until = max([index + 1 for index, (_, pots) in enumerate(months) if pots.any()] or [0])

    accounts = db.fetch_accounts() if accounts is None else accounts
    statement = euer_statement(db.get_euer_data(date_from, date_to, account_ids), bank_skr_numbers(accounts))
    return DashboardData(date_from, date_to, tuple(account_ids or ()), _range_label(date_from, date_to), totals, months,
                         prev_total, prev_months, years, statement, date_to >= today.isoformat(), max(begun, filled_until),
                         today.year)


def pct_change(current: int, earlier: int, total: bool = False) -> str:
    """Veränderung gegenüber dem Vorjahr als Text (``+8,2 %``), kaufmännisch auf eine Stelle gerundet – leer bei Vorjahreswert 0,
    bei Vorzeichenwechsel und ab 1000 %.

    Ein Topf (Eingänge, Ausgaben, Privat) wird an seiner Größe gemessen: Ausgaben von −100 auf −120 sind „+20 %“. Eine
    Summenzeile (``total``: „Übrig vor Entnahmen“, Saldo) wird am Wert gemessen, wie in der betriebswirtschaftlichen Auswertung:
    von −100 auf −150 sind „−50 %“ – es wurde schlechter, nicht mehr."""
    if not earlier or current * earlier < 0:
        return ''
    change = (Decimal(current) - Decimal(earlier)) / (abs(Decimal(earlier)) if total else Decimal(earlier)) * 100
    if abs(change) >= 1000:
        return ''
    change = change.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)
    if not change:
        return '±0,0 %'
    text = f'{change:+.1f}'.replace('.', ',').replace('-', '−')
    return f'{text} %'


# ── SVG-Bausteine ────────────────────────────────────────────────────────────────────────────────────────────────────

def _nice_ticks(low: float, high: float, count: int = 4) -> list[float]:
    """Runde Achsenwerte, die ``low`` und ``high`` und immer die Null einschließen."""
    low, high = min(low, 0.0), max(high, 0.0)
    if high - low <= 0:
        high = 100.0
    raw = (high - low) / count
    power = 10 ** math.floor(math.log10(raw))
    step = next(factor * power for factor in (1, 2, 2.5, 5, 10) if factor * power >= raw)
    first, last = math.floor(low / step), math.ceil(high / step)
    return [index * step for index in range(first, last + 1)]


def _n(value: float) -> str:
    """Koordinate für ein SVG-Attribut."""
    return f'{value:.1f}'


class Plot:
    """Eine Zeichenfläche mit senkrechter Euro-Achse und ``slots`` gleich breiten Spalten (Monate oder Jahre).

    Die Fläche ist ein SVG, das in der Breite gestreckt wird (``preserveAspectRatio="none"``, Linienstärken bleiben über
    ``vector-effect`` in ``buch.css`` gleich); senkrecht gilt eine Einheit = ein Pixel. Beschriftungen stehen deshalb
    außerhalb: die Achse in einem eigenen kleinen SVG, die Spaltentitel als HTML darunter."""

    def __init__(self, values, slots: int, height: int = 200):
        values = [float(value) for value in values] or [0.0]
        self.ticks = _nice_ticks(min(values), max(values))
        self.low, self.high = self.ticks[0], self.ticks[-1]
        self.slots = max(slots, 1)
        self.height = height
        self.top, self.bottom = 8, 6

    @property
    def slot_width(self) -> float:
        return _PLOT_WIDTH / self.slots

    def x(self, index: int) -> float:
        return (index + 0.5) * self.slot_width

    def y(self, value: float) -> float:
        span = self.high - self.low
        return self.top + (self.high - value) / span * (self.height - self.top - self.bottom)

    def line(self, values, css: str, dots: bool = True) -> str:
        """Linie durch die Spaltenmitten, auf Wunsch mit einem Punkt je Wert (bei sehr vielen Spalten ohne)."""
        points = [(self.x(index), self.y(value)) for index, value in enumerate(values)]
        out = ''
        if len(points) > 1:
            out += f'<polyline class="dashLine {css}" points="{" ".join(f"{_n(px)},{_n(py)}" for px, py in points)}"/>'
        if (dots and self.slots <= 24) or len(points) == 1:
            out += ''.join(f'<line class="dashDot {css}" x1="{_n(px)}" y1="{_n(py)}" x2="{_n(px)}" y2="{_n(py)}"/>'
                           for px, py in points)
        return out

    def area(self, upper, lower, css: str) -> str:
        """Fläche zwischen zwei Wertereihen."""
        top = [f'{_n(self.x(index))},{_n(self.y(value))}' for index, value in enumerate(upper)]
        back = [f'{_n(self.x(index))},{_n(self.y(value))}' for index, value in reversed(list(enumerate(lower)))]
        return f'<polygon class="dashArea {css}" points="{" ".join(top + back)}"/>' if len(top) > 1 else ''

    def bar(self, index: int, start: float, end: float, css: str, share: float = 0.62, offset: float = 0.0,
            gap: float = 0.0) -> str:
        """Säule in Spalte ``index`` von ``start`` bis ``end`` (Euro); ``share``: Anteil der Spaltenbreite,
        ``offset``: Verschiebung der Mitte in Spaltenbreiten, ``gap``: Pixel Abstand am inneren Ende (gestapelte Säulen)."""
        y_start, y_end = self.y(start), self.y(end)
        top, height = min(y_start, y_end), abs(y_end - y_start)
        if height <= gap:
            return ''
        if gap:
            top, height = (top, height - gap) if y_end < y_start else (top + gap, height - gap)
        width = self.slot_width * share
        left = self.x(index) + offset * self.slot_width - width / 2
        return f'<rect class="dashFill {css}" x="{_n(left)}" y="{_n(top)}" width="{_n(width)}" height="{_n(height)}"/>'

    def mark(self, index: int, value: float, css: str, share: float = 0.8) -> str:
        """Waagerechter Strich in Spalte ``index`` (Vergleichswert)."""
        half = self.slot_width * share / 2
        return (f'<line class="dashMark {css}" x1="{_n(self.x(index) - half)}" y1="{_n(self.y(value))}" '
                f'x2="{_n(self.x(index) + half)}" y2="{_n(self.y(value))}"/>')

    def render(self, body: str, labels, tips, title: str) -> str:
        """Achse, Gitter, ``body`` und je Spalte eine unsichtbare Fläche mit Hinweistext (``tips``, roh – wird maskiert)."""
        # Bei sehr kleinen Beträgen liegen die Linien zwischen ganzen Euro: dann mit Cent, sonst stünde dieselbe Zahl mehrfach da
        places = 0 if all(abs(tick - round(tick)) < 1e-9 for tick in self.ticks) else 2
        axis = ''.join(f'<text x="{_AXIS_WIDTH - 6}" y="{_n(self.y(tick) + 4)}">{_esc(fmt_eur(round(tick, 2), symbol=False, dp=places))}'
                       f'</text>' for tick in self.ticks)
        grid = ''.join(f'<line class="{"dashZero" if tick == 0 else "dashGrid"}" x1="0" x2="{_PLOT_WIDTH}" '
                       f'y1="{_n(self.y(tick))}" y2="{_n(self.y(tick))}"/>' for tick in self.ticks)
        hits = ''.join(f'<g class="dashCol"><rect class="dashHit" x="{_n(index * self.slot_width)}" y="0" '
                       f'width="{_n(self.slot_width)}" height="{self.height}"/><title>{_esc(tip)}</title></g>'
                       for index, tip in enumerate(tips))
        every = max(1, math.ceil(len(labels) / 16))        # sehr viele Spalten: nur jede n-te beschriften
        names = ''.join(f'<span>{_esc(label) if index % every == 0 else ""}</span>' for index, label in enumerate(labels))
        return (f'<div class="dashChart"><svg class="dashAxis" width="{_AXIS_WIDTH}" height="{self.height}" aria-hidden="true">'
                f'{axis}</svg><div class="dashPlotWrap"><svg class="dashPlot" viewBox="0 0 {_PLOT_WIDTH} {self.height}" '
                f'height="{self.height}" preserveAspectRatio="none" role="img" aria-label="{_esc(title)}">'
                f'{grid}{body}{hits}</svg><div class="dashXLabels">{names}</div></div></div>')


def _legend(items) -> str:
    """Legende: ``(Farbklasse, Text, Form)`` mit Form ``box`` (Fläche), ``line`` (Linie) oder ``thin`` (dünne Linie)."""
    return '<div class="dashLegend">' + ''.join(
        f'<span><i class="dashKey dashKey-{shape} {css}"></i>{_esc(text)}</span>' for css, text, shape in items) + '</div>'


def _span_bar(start: float, end: float, css: str) -> str:
    """Balken einer Tabellenzelle von ``start`` bis ``end`` (je 0…1 der Zellenbreite)."""
    left, right = sorted((max(0.0, min(1.0, start)), max(0.0, min(1.0, end))))
    return (f'<svg class="dashBar" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true">'
            f'<rect class="dashFill {css}" x="{_n(left * 100)}" y="0" width="{_n((right - left) * 100)}" height="6"/></svg>')


def _data_bar(share: float, css: str) -> str:
    """Datenbalken einer Tabellenzelle: ``share`` 0…1 der Zellenbreite, von links."""
    return _span_bar(0.0, share, css)


def _tip(heading: str, pots: Pots, prev: Pots | None = None, prev_label: str = '') -> str:
    """Hinweistext einer Spalte (roh, ``Plot.render`` maskiert ihn)."""
    lines = [heading.strip(),
             f'Eingänge: {fmt_eur(from_minor(pots.income))}',
             f'Ausgaben: {fmt_eur(from_minor(pots.expense))}',
             f'Privat: {fmt_eur(from_minor(pots.private))}']
    if round_minor(pots.transfers, 2):
        lines.append(f'Überträge: {fmt_eur(from_minor(pots.transfers))}')
    if prev is not None:
        lines.append(f'{prev_label}: {fmt_eur(from_minor(prev.income))} / {fmt_eur(from_minor(prev.expense))} / '
                     f'{fmt_eur(from_minor(prev.private))}')
    return '\n'.join(lines)


def _month_tips(data: 'DashboardData', extra=None) -> list[str]:
    tips = []
    for index, (label, pots) in enumerate(data.months):
        tip = _tip(f'{label} {data.year}', pots, data.prev_months[index][1] if data.prev_months else None, data.prev_year)
        tips.append(tip + (extra(pots) if extra else ''))
    return tips


def _month_labels(data: 'DashboardData') -> list[str]:
    return [label for label, _ in data.months]


# ── Gemeinsame Kästen ────────────────────────────────────────────────────────────────────────────────────────────────

def _amount_class(minor: int) -> str:
    return 'successColor' if minor >= 0 else 'errorColor'


def _compare_head(data: DashboardData, change_title: str) -> str:
    """Spaltenköpfe des Vorjahresvergleichs. Läuft der Zeitraum noch, steht das ganze Vorjahr daneben und keine Veränderung:
    Ein angefangenes Jahr gegen ein ganzes gerechnet sähe immer wie ein Rückgang aus. Die Spalte heißt in beiden Fällen
    schlicht „Vorjahr“ (Wunsch des Owners)."""
    if data.running:
        return '<th class="num">Vorjahr</th>'
    return f'<th class="num">Vorjahr</th><th class="num">{change_title}</th>'


_TOTAL_KEYS = frozenset({'operating', 'balance'})      # Summenzeilen: Veränderung am Wert gemessen (``pct_change(total=True)``)


def _compare_cells(data: DashboardData, key: str, now: Pots, then: Pots) -> str:
    """Die Vorjahreszellen einer Zeile: der Vorjahreswert, dazu – nur bei abgeschlossenem Zeitraum – die Veränderung."""
    current, earlier = getattr(now, key), getattr(then, key)
    out = f'<td class="num">{_eur(earlier)}</td>'
    return out if data.running else out + f'<td class="num">{_esc(pct_change(current, earlier, key in _TOTAL_KEYS))}</td>'


def _year_labels(data: DashboardData, short_from: int) -> tuple[list[str], str]:
    """Spaltentitel der Jahre (über ``short_from`` Jahren zweistellig). Das laufende Jahr trägt einen Stern, dazu der Hinweis."""
    short = len(data.years) > short_from
    labels = [(f"'{year % 100:02d}" if short else str(year)) + ('*' if year == data.current_year else '') for year, _ in data.years]
    hint = '<p class="hint">* laufendes Jahr</p>' if any(year == data.current_year for year, _ in data.years) else ''
    return labels, hint


def _overview_box(data: DashboardData, compare: bool = False) -> str:
    """Die Übersicht des Dashboards (Summen der Monate, Zeile „Überträge“ nur ab einem Cent) – mit ``compare`` samt Vorjahr."""
    now, then = data.month_sum, data.prev_month_sum
    compare = compare and then is not None
    head = _compare_head(data, 'Ver&auml;nderung') if compare else ''

    def extra(key: str) -> str:
        return _compare_cells(data, key, now, then) if compare else ''

    rows = ''
    for (key, name, css), tone in zip(SERIES, _TONES):
        rows += (f'<tr><td><i class="dashKey dashKey-box {css}"></i>{_esc(name)}</td>'
                 f'<td class="num {tone}">{_eur(getattr(now, key))}</td>{extra(key)}</tr>')
        if key == 'expense':
            rows += (f'<tr class="dashSubtotal"><td>{_esc(OPERATING)}</td>'
                     f'<td class="num {_amount_class(now.operating)}">{_eur(now.operating)}</td>{extra("operating")}</tr>')
    if round_minor(now.transfers, 2):
        rows += ('<tr class="dashTransfers"><td class="hint">&Uuml;bertr&auml;ge zwischen eigenen Konten</td>'
                 f'<td class="hint">{_eur(now.transfers)}</td>'
                 + (f'<td class="num hint">{_eur(then.transfers)}</td>{"" if data.running else "<td></td>"}' if compare else '')
                 + '</tr>')
    return (f'<div class="rectRounded box2"><h3>&Uuml;bersicht {data.range_label}</h3>'
            f'<table class="reportTable"><tr><th>Kategorie</th><th class="num">Betrag</th>{head}</tr>{rows}'
            f'<tr class="bwaSum"><td><strong>Saldo</strong></td><td class="num {_amount_class(now.balance)}">{_eur(now.balance)}</td>'
            f'{extra("balance")}</tr></table>{_count_hint(data) if compare else ""}</div>')


def _euer_link(data: DashboardData) -> str:
    suffix = _esc(EUER_FILTER_SUFFIX) if data.account_ids else ''
    return (f'<p class="hint"><a href="/euer?from={_esc(data.date_from)}&amp;to={_esc(data.date_to)}">{_esc(EUER_LINK_TEXT)}</a>'
            f'{suffix}</p>')


def _euer_rows(lines, bars_css: str = '', scale: int = 0) -> str:
    """Kontenzeilen eines EÜR-Abschnitts; mit ``bars_css`` trägt jede Zeile einen Balken – ihr Anteil am größten Betrag des
    Abschnitts (``scale`` nennt einen anderen Maßstab). Ein gemeinsamer Maßstab aller Abschnitte ließe neben einem großen Erlös
    jede Ausgabe verschwinden."""
    out = ''
    scale = scale or max([abs(line.minor) for line in lines] or [0])
    for line in lines:
        bar = f'<td class="dashBarCell">{_data_bar(abs(line.minor) / scale if scale else 0, bars_css)}</td>' if bars_css else ''
        out += (f'<tr><td>{_esc(line.number)}</td><td>{_esc(line.name)}</td>{bar}'
                f'<td class="num {_amount_class(line.minor)}">{_eur(line.minor)}</td></tr>')
    return out


def _euer_table(statement, bars: bool = False) -> str:
    """Die EÜR des Zeitraums als EINE Tabelle: Einnahmen, Ausgaben, Ergebnis, Sonstige Ausgaben."""
    span = 3 if bars else 2

    def block(title, lines, total, css, tone):
        return (f'<tr><th colspan="{span + 1}">{title}</th></tr>{_euer_rows(lines, css if bars else "")}'
                f'<tr class="bwaSum"><td colspan="{span}">Summe {title}</td><td class="num {tone}">{_eur(total)}</td></tr>')

    bar_head = '<th></th>' if bars else ''
    return (f'<table class="reportTable"><thead><tr><th>SKR-Konto</th><th>Bezeichnung</th>{bar_head}<th class="num">Saldo</th></tr>'
            '</thead><tbody>'
            + block('Betriebseinnahmen', statement.income, statement.income_sum, 'dashIn', 'successColor')
            + block('Betriebsausgaben', statement.expense, statement.expense_sum, 'dashOut', 'errorColor')
            + f'<tr class="bwaSum bwaResult"><td colspan="{span}">Ergebnis E&Uuml;R</td>'
              f'<td class="num {_amount_class(statement.result)}">{_eur(statement.result)}</td></tr>'
            + block('Sonstige Ausgaben', statement.other, statement.other_sum, 'dashNeutral', 'errorColor')
            + '</tbody></table>')


def _euer_box(data: DashboardData, bars: bool = False) -> str:
    return (f'<div class="rectRounded box2"><h3>Einnahmen&uuml;berschussrechnung {data.range_label}</h3>{_euer_link(data)}'
            f'{_euer_table(data.statement, bars)}</div>')


def _compare_text(data: DashboardData, key: str, current: int) -> str:
    """Vergleichszeile einer Kennzahl: Vorjahreswert, dazu die Veränderung – die nur bei abgeschlossenem Zeitraum."""
    if data.prev_total is None:
        return ''
    earlier = getattr(data.prev_total, key)
    change = '' if data.running else pct_change(current, earlier, key in _TOTAL_KEYS)
    return f'Vorjahr {_eur(earlier)}' + (f' &middot; {_esc(change)}' if change else '')


def _kpis(data: DashboardData):
    """Die vier Kennzahlen: ``(Schlüssel, Bezeichnung, Farbklasse, Wert in Minor Units, Unterzeile)``."""
    total = data.total
    count = _count(data)
    return (('income', 'Zahlungseing&auml;nge', 'dashIn', total.income, 'Rechnungen &amp; Erstattungen'),
            ('expense', 'Betriebsausgaben', 'dashOut', total.expense, 'ohne Privatentnahmen'),
            ('private', 'Privatentnahmen', 'dashPriv', total.private, 'SKR 2100&ndash;2199'),
            ('balance', 'Saldo', 'dashNeutral', total.balance, count))


def _count(data: DashboardData, noun: str = 'Bankbuchungen') -> str:
    """Wie viele Bewegungen gezählt sind und wie viele davon noch keinen Buchungssatz tragen (maskiert)."""
    return f'{_esc(data.totals["bank_count"])} {noun}, {_esc(data.totals["unlinked_count"])} offen'


def _count_hint(data: DashboardData) -> str:
    """Die Zahl der Buchungen als Randbemerkung – dort, wo die Kennzahl „Saldo“ sie nicht mehr trägt (Entwürfe 1 und 3)."""
    return f'<p class="hint">{_count(data)}</p>'


def _kpi_sub(data: DashboardData, key: str, value: int, sub: str) -> str:
    """Unterzeile einer Kennzahl mit Vergleich (Entwürfe 1 und 3): beim Saldo der Betrag „Übrig vor Entnahmen“, sonst das Vorjahr."""
    return _before_private(data) if key == 'balance' else (_compare_text(data, key, value) or sub)


def _before_private(data: DashboardData) -> str:
    """Unterzeile der Kennzahl „Saldo“: der Betrag „Übrig vor Entnahmen“ – der Saldo steht nie allein."""
    return f'{_esc(OPERATING)} {_eur(data.total.operating)}'


def kpi_lines(data: DashboardData) -> tuple:
    """Die vier Kennzahlen als fertige, maskierte Texte für eine Darstellung außerhalb dieser Seite (die mobile Seite ``/m``,
    ``pages_mobile``): ``(Schlüssel, Bezeichnung, Farbklasse, Betrag, Unterzeilen, negativ)``. Hier wird nichts neu gerechnet –
    Werte und Vergleich sind die von ``_kpis`` und ``_compare_text``. Der Saldo steht auch hier nie allein: Unter ihm steht
    immer „Übrig vor Entnahmen“ – nach seinem Vorjahreswert, damit der nicht wie das Vorjahr dieser Zeile aussieht.
    Die Zeile geht auf: Überträge zwischen eigenen Konten stehen ab einem Cent als eigene Unterzeile da (übrig vor Entnahmen,
    Privatentnahmen und Überträge ergeben den Saldo). Gezählt sind „Buchungen“ wie in den Kacheln – auch Sätze der Kasse.
    ``negativ`` gilt wie in den Kacheln nur für einen Saldo unter null (Ausgaben sind immer negativ)."""
    lines = []
    for key, name, css, value, sub in _kpis(data):
        compare = _compare_text(data, key, value)
        if key == 'balance':
            transfers = data.total.transfers
            moved = (f'&Uuml;bertr&auml;ge zwischen eigenen Konten {_eur(transfers)}',) if round_minor(transfers, 2) else ()
            subs = ((compare,) if compare else ()) + (_before_private(data),) + moved + (_count(data, 'Buchungen'),)
        else:
            subs = (compare or sub,)
        lines.append((key, name, css, _eur(value), subs, key == 'balance' and value < 0))
    return tuple(lines)


def _magnitudes(pots: Pots) -> tuple[float, float, float]:
    """Eingänge, Ausgaben und Privatentnahmen als Größen nach oben (eine Einlage liegt unter null)."""
    return _euros(pots.income), _euros(-pots.expense), _euros(-pots.private)


def _no_years(css_box: str) -> str:
    return f'<div class="rectRounded {css_box}"><h3>Alle Jahre</h3><p class="hint">Noch keine Bewegungen.</p></div>'


# ── Ansicht 4 „Linien“ (Standard) ───────────────────────────────────────────────────────────────────────────────────

def _tiles(data: DashboardData) -> str:
    out = ''
    for key, name, css, value, sub in _kpis(data):
        tone = ' errorColor' if key == 'balance' and value < 0 else ''
        if key == 'balance':        # zwei Teile, die jeder für sich zusammenbleiben: In einer schmalen Box bricht die Zeile am Punkt
            sub = (f'<span>vor Entnahmen {_eur(data.total.operating)}</span> &middot; '
                   f'<span>{_count(data, "Buchungen")}</span>')
        out += (f'<div class="dashTile {css}"><div class="dashTileLabel">{name} ({data.range_label})</div>'
                f'<div class="dashTileValue{tone}">{_eur(value)}</div><div class="dashTileSub">{sub}</div></div>')
    return out


def _lines_chart(data: DashboardData) -> str:
    """Monatslinien der drei Töpfe, das Vorjahr in derselben Farbe dunkler und dünner."""
    current = [_magnitudes(pots) for _, pots in data.months]
    earlier = [_magnitudes(pots) for _, pots in data.prev_months] if data.prev_months else []
    plot = Plot([value for row in current + earlier for value in row], len(data.months))
    body, legend = '', []
    for column, (_, name, css) in enumerate(SERIES):
        if earlier:
            body += plot.line([row[column] for row in earlier], f'{css}Prev dashLinePrev', dots=False)
    for column, (_, name, css) in enumerate(SERIES):
        body += plot.line([row[column] for row in current[:data.past]], css)
        legend.append((css, f'{name} {data.year}'.strip(), 'line'))
    if earlier:
        legend += [(f'{css}Prev', f'{name} {data.prev_year}', 'thin') for _, name, css in SERIES]
    hint = '' if data.prev_months else '<p class="hint">Vorjahr nur f&uuml;r Zeitr&auml;ume bis zw&ouml;lf Monate.</p>'
    return (f'<div class="rectRounded dashSpan3"><h3>Monatlicher Umsatz {data.range_label}</h3>{_legend(legend)}'
            f'{plot.render(body, _month_labels(data), _month_tips(data), "Monatlicher Umsatz")}{hint}</div>')


def _years_chart(data: DashboardData) -> str:
    """Verlauf über alle Jahre mit Bewegungen: je Topf eine Linie."""
    if not data.years:
        return _no_years('')
    rows = [_magnitudes(pots) for _, pots in data.years]
    plot = Plot([value for row in rows for value in row], len(data.years))
    body = ''.join(plot.line([row[column] for row in rows], css) for column, (_, _, css) in enumerate(SERIES))
    tips = [_tip(str(year), pots) for year, pots in data.years]
    labels, hint = _year_labels(data, 6)
    legend = [(css, name, 'line') for name, css in (('Eingänge', 'dashIn'), ('Ausgaben', 'dashOut'), ('Privat', 'dashPriv'))]
    return (f'<div class="rectRounded"><h3>Alle Jahre</h3>{_legend(legend)}'
            f'{plot.render(body, labels, tips, "Verlauf über alle Jahre")}{hint}</div>')


def _variant_4(data: DashboardData) -> str:
    return f'{_tiles(data)}{_lines_chart(data)}{_years_chart(data)}{_overview_box(data)}{_euer_box_classic(data)}'


# ── Ansicht 1: Kennzahlenzeile und gespiegelte Säulen ────────────────────────────────────────────────────────────────

def _strip(data: DashboardData) -> str:
    cells = ''
    for key, name, css, value, sub in _kpis(data):
        tone = ' errorColor' if key == 'balance' and value < 0 else ''
        cells += (f'<div><div class="dashKpiLabel"><i class="dashKey dashKey-box {css}"></i>{name}</div>'
                  f'<div class="dashKpiValue{tone}">{_eur(value)}</div>'
                  f'<div class="dashKpiSub">{_kpi_sub(data, key, value, sub)}</div></div>')
    return f'<div class="rectRounded box4 dashStrip">{cells}</div>'


def _stack(pots: Pots) -> tuple[float, float, float, float]:
    """Stapel einer Säule: Eingänge bis zum ersten Wert, darüber eine Einlage bis zum zweiten; Ausgaben bis zum dritten,
    darunter Entnahmen bis zum vierten."""
    income, expense, private = _euros(pots.income), _euros(pots.expense), _euros(pots.private)
    return income, income + max(private, 0.0), expense, expense + min(private, 0.0)


def _mirror_chart(data: DashboardData) -> str:
    """Je Monat eine Säule: Eingänge nach oben, Ausgaben und Privat nach unten; Vorjahr als Strich, Überschuss als Linie."""
    stacks = [_stack(pots) for _, pots in data.months]
    earlier = [_stack(pots) for _, pots in data.prev_months] if data.prev_months else []
    plot = Plot([value for row in stacks + earlier for value in row], len(data.months), height=240)
    body = ''
    for index, (up_mid, up, down_mid, down) in enumerate(stacks):
        body += plot.bar(index, 0, up_mid, 'dashIn') + plot.bar(index, up_mid, up, 'dashPriv', gap=2)
        body += plot.bar(index, 0, down_mid, 'dashOut') + plot.bar(index, down_mid, down, 'dashPriv', gap=2)
    for index, (_, up, _, down) in enumerate(earlier):
        body += plot.mark(index, up, 'dashInk') + plot.mark(index, down, 'dashInk')
    body += plot.line([_euros(pots.operating) for _, pots in data.months[:data.past]], 'dashInk')
    tips = _month_tips(data, lambda pots: f'\n{OPERATING}: {fmt_eur(from_minor(pots.operating))}')
    legend = [(css, name, 'box') for _, name, css in SERIES] + [('dashInk', f'{OPERATING} je Monat', 'line')]
    if earlier:
        legend.append(('dashInk', f'{data.prev_year}: Eingänge und Abgänge', 'thin'))
    return (f'<div class="rectRounded box4"><h3>Monate {data.range_label}</h3>{_legend(legend)}'
            f'{plot.render(body, _month_labels(data), tips, "Eingänge und Ausgaben je Monat")}</div>')


def _variant_1(data: DashboardData) -> str:
    return f'{_strip(data)}{_mirror_chart(data)}{_overview_box(data, compare=True)}{_euer_box(data, bars=True)}'


# ── Ansicht 2: Monatstabelle ─────────────────────────────────────────────────────────────────────────────────────────

def _matrix(data: DashboardData) -> str:
    """Die Übersicht nach Monaten: je Topf eine Zeile, je Monat eine Zelle mit Zahl und Balken, dazu Summe und Vorjahr."""
    months, now, then = data.months, data.month_sum, data.prev_month_sum
    rows = list(SERIES)
    # Die Zeile steht da, sobald EIN Monat einen Übertrag trägt – auch wenn sie sich über den Zeitraum aufheben: Sonst ergäben
    # die Zeilen eines solchen Monats seinen Saldo nicht
    if round_minor(now.transfers, 2) or any(round_minor(pots.transfers, 2) for _, pots in months):
        rows.append(('transfers', 'Überträge zwischen eigenen Konten', 'dashNeutral'))
    scale = max([abs(getattr(pots, key)) for _, pots in months for key, _, _ in rows] + [abs(pots.balance) for _, pots in months]
                + [1])
    head = ''.join(f'<th class="num">{_esc(label)}</th>' for label, _ in months)
    compare_head = _compare_head(data, '&plusmn;') if then else ''

    def cell(minor: int, css: str, centred: bool = False) -> str:
        share = abs(minor) / scale
        bar = _span_bar(0.5, 0.5 + (share if minor >= 0 else -share) / 2, css) if centred else _data_bar(share, css)
        return f'<td class="num" title="{_eur(minor)}">{_eur(minor, symbol=False, dp=0)}{bar}</td>'

    def tail(key: str) -> str:
        out = f'<td class="num dashSumCell">{_eur(getattr(now, key))}</td>'
        return out + (_compare_cells(data, key, now, then) if then else '')

    def signed(key: str) -> str:
        """Zellen einer Summenzeile: Balken um die Mitte, grün über und rot unter null."""
        return ''.join(cell(getattr(pots, key), 'dashIn' if getattr(pots, key) >= 0 else 'dashOut', centred=True)
                       for _, pots in months)

    body = ''
    for key, name, css in rows:
        if key == 'transfers':                            # Regel des Dashboards: eigene Zeile, gedämpft, ohne Balken
            compare = (f'<td class="hint">{_eur(then.transfers)}</td>' + ('' if data.running else '<td></td>')) if then else ''
            body += ('<tr class="dashTransfers"><td class="hint">&Uuml;bertr&auml;ge zwischen eigenen Konten</td>'
                     + ''.join(f'<td class="hint" title="{_eur(pots.transfers)}">{_eur(pots.transfers, symbol=False, dp=0)}</td>'
                               for _, pots in months)
                     + f'<td class="hint">{_eur(now.transfers)}</td>{compare}</tr>')
            continue
        body += (f'<tr><td><i class="dashKey dashKey-box {css}"></i>{_esc(name)}</td>'
                 + ''.join(cell(getattr(pots, key), css) for _, pots in months) + tail(key) + '</tr>')
        if key == 'expense':
            body += f'<tr class="dashSubtotal"><td>{_esc(OPERATING)}</td>{signed("operating")}{tail("operating")}</tr>'
    body += ('<tr class="bwaSum"><td><strong>Saldo</strong></td>'
             + signed('balance') + tail('balance') + '</tr>')
    count = _count(data)
    return (f'<div class="rectRounded box4"><h3>&Uuml;bersicht {data.range_label} nach Monaten</h3>'
            f'<div class="splitScroll"><table class="reportTable dashMatrix"><tr><th>in Euro</th>{head}'
            f'<th class="num">Summe</th>{compare_head}</tr>{body}</table></div><p class="hint">{count}</p></div>')


def _running(values) -> list[int]:
    """Aufgelaufene Summen in Minor Units."""
    total, out = 0, []
    for value in values:
        total += value
        out.append(total)
    return out


def _balance_chart(data: DashboardData) -> str:
    """Aufgelaufen: der Betrag „Übrig vor Entnahmen“ und darunter der Saldo – die Fläche dazwischen ist, was entnommen wurde
    (samt Überträgen). Das Vorjahr als dünne Linie des Überschusses."""
    earned = _running(pots.operating for _, pots in data.months)
    kept = _running(pots.balance for _, pots in data.months)
    earlier = _running(pots.operating for _, pots in data.prev_months) if data.prev_months else []
    plot = Plot([_euros(value) for value in earned + kept + earlier], len(data.months), height=170)
    upper, lower = ([_euros(value) for value in values[:data.past]] for values in (earned, kept))
    body = plot.area(upper, lower, 'dashPriv')
    body += plot.line([_euros(value) for value in earlier], 'dashInk dashLinePrev', dots=False) if earlier else ''
    body += plot.line(lower, 'dashNeutral') + plot.line(upper, 'dashAccent')
    tips = []
    for index, (label, _) in enumerate(data.months):
        tip = (f'bis {label} {data.year}'.strip() + f'\n{OPERATING}: {fmt_eur(from_minor(earned[index]))}'
               f'\nSaldo: {fmt_eur(from_minor(kept[index]))}')
        tips.append(tip + (f'\n{OPERATING} {data.prev_year}: {fmt_eur(from_minor(earlier[index]))}' if earlier else ''))
    taken = 'entnommen und übertragen' if any(round_minor(pots.transfers, 2) for _, pots in data.months) else 'entnommen'
    legend = [('dashAccent', OPERATING, 'line'), ('dashPriv dashKeyArea', taken, 'box'), ('dashNeutral', 'Saldo', 'line')]
    legend += [('dashInk', f'{OPERATING} {data.prev_year}', 'thin')] if earlier else []
    return (f'<div class="rectRounded box2"><h3>Aufgelaufen {data.range_label}</h3>{_legend(legend)}'
            f'{plot.render(body, _month_labels(data), tips, "Übrig vor Entnahmen und Saldo, aufgelaufen")}</div>')


def _years_table(data: DashboardData) -> str:
    """Alle Jahre als Tabelle mit Balken, das neueste oben."""
    if not data.years:
        return _no_years('box2')
    scale = max([abs(getattr(pots, key)) for _, pots in data.years for key, _, _ in SERIES] + [1])
    # Überträge als eigene, gedämpfte Spalte, sobald ein Jahr welche trägt (ein Kontofilter, ein Übertrag über den Jahreswechsel):
    # Sonst ergäben die Spalten einer Zeile ihren Saldo nicht
    transfers = any(round_minor(pots.transfers, 2) for _, pots in data.years)
    rows = ''
    for year, pots in reversed(data.years):
        active = ' class="dashActiveRow"' if str(year) == data.year else ''
        moved = f'<td class="num hint">{_eur(pots.transfers, symbol=False, dp=0)}</td>' if transfers else ''
        income, expense, private = (
            f'<td class="num">{_eur(getattr(pots, key), symbol=False, dp=0)}{_data_bar(abs(getattr(pots, key)) / scale, css)}</td>'
            for key, _, css in SERIES)
        rows += (f'<tr{active}><td>{year}{" (laufend)" if year == data.current_year else ""}</td>{income}{expense}'
                 f'<td class="num dashSumCell {_amount_class(pots.operating)}">{_eur(pots.operating, symbol=False, dp=0)}</td>{private}{moved}'
                 f'<td class="num {_amount_class(pots.balance)}">{_eur(pots.balance, symbol=False, dp=0)}</td></tr>')
    return ('<div class="rectRounded box2"><h3>Alle Jahre</h3><table class="reportTable dashMatrix"><tr><th>Jahr</th>'
            '<th class="num">Eing&auml;nge</th><th class="num">Ausgaben</th><th class="num">vor Entnahmen</th>'
            '<th class="num">Privat</th>' + ('<th class="num hint">&Uuml;bertr&auml;ge</th>' if transfers else '')
            + f'<th class="num">Saldo</th></tr>{rows}</table></div>')


def _euer_columns(data: DashboardData) -> str:
    """Die EÜR in drei Spalten nebeneinander: Einnahmen, Ausgaben, Sonstige Ausgaben – jede Zeile mit Balken."""
    statement = data.statement

    def column(title, lines, total, css, tone):
        return (f'<div><table class="reportTable"><tr><th colspan="4">{title}</th></tr>{_euer_rows(lines, css)}'
                f'<tr class="bwaSum"><td colspan="3">Summe</td><td class="num {tone}">{_eur(total)}</td></tr></table></div>')

    return (f'<div class="rectRounded box4"><h3>Einnahmen&uuml;berschussrechnung {data.range_label}</h3>{_euer_link(data)}'
            '<div class="grid3Cols gridMiddle dashTop">'
            + column('Betriebseinnahmen', statement.income, statement.income_sum, 'dashIn', 'successColor')
            + column('Betriebsausgaben', statement.expense, statement.expense_sum, 'dashOut', 'errorColor')
            + column('Sonstige Ausgaben', statement.other, statement.other_sum, 'dashNeutral', 'errorColor')
            + '</div><table class="reportTable"><tr class="bwaSum bwaResult"><td>Ergebnis E&Uuml;R</td>'
              f'<td class="num {_amount_class(statement.result)}">{_eur(statement.result)}</td></tr></table></div>')


def _variant_2(data: DashboardData) -> str:
    return f'{_matrix(data)}{_balance_chart(data)}{_years_table(data)}{_euer_columns(data)}'


# ── Ansicht 3: Aufgelaufen ───────────────────────────────────────────────────────────────────────────────────────────

def _cards(data: DashboardData) -> str:
    out = ''
    for key, name, css, value, sub in _kpis(data):
        tone = ' errorColor' if key == 'balance' and value < 0 else ''
        out += (f'<div class="rectRounded dashCard {css}"><div class="dashKpiLabel">{name}</div>'
                f'<div class="dashKpiValue{tone}">{_eur(value)}</div>'
                f'<div class="dashKpiSub">{_kpi_sub(data, key, value, sub)}</div></div>')
    return out


def _cumulative_chart(data: DashboardData) -> str:
    """Aufgelaufene Eingänge gegen aufgelaufene Abgänge (Ausgaben und Privat); die Fläche dazwischen ist der Überschuss."""
    def series(months):
        return (_running(pots.income for _, pots in months), _running(-(pots.expense + pots.private) for _, pots in months))

    income, outgo = series(data.months)
    prev_in, prev_out = series(data.prev_months) if data.prev_months else ([], [])
    plot = Plot([_euros(value) for value in income + outgo + prev_in + prev_out], len(data.months), height=240)

    def points(values):
        return [_euros(value) for value in values]

    body = plot.area(points(income[:data.past]), points(outgo[:data.past]), 'dashInk')
    if prev_in:
        body += (plot.line(points(prev_in), 'dashInPrev dashLinePrev', dots=False)
                 + plot.line(points(prev_out), 'dashOutPrev dashLinePrev', dots=False))
    body += plot.line(points(outgo[:data.past]), 'dashOut') + plot.line(points(income[:data.past]), 'dashIn')
    tips = []
    for index, (label, _) in enumerate(data.months):
        tip = (f'bis {label} {data.year}'.strip() + f'\nEingänge: {fmt_eur(from_minor(income[index]))}'
               f'\nAusgaben und Privat: {fmt_eur(from_minor(outgo[index]))}'
               f'\n{AFTER_PRIVATE}: {fmt_eur(from_minor(income[index] - outgo[index]))}')
        if prev_in:
            tip += f'\n{data.prev_year}: {fmt_eur(from_minor(prev_in[index]))} / {fmt_eur(from_minor(prev_out[index]))}'
        tips.append(tip)
    legend = [('dashIn', 'Eingänge aufgelaufen', 'line'), ('dashOut', 'Ausgaben und Privat aufgelaufen', 'line'),
              ('dashInk dashKeyArea', AFTER_PRIVATE, 'box')]
    if prev_in:
        legend += [('dashInPrev', f'{data.prev_year} Eingänge', 'thin'),
                   ('dashOutPrev', f'{data.prev_year} Ausgaben und Privat', 'thin')]
    return (f'<div class="rectRounded dashSpan3"><h3>Aufgelaufen {data.range_label}</h3>{_legend(legend)}'
            f'{plot.render(body, _month_labels(data), tips, "Aufgelaufene Eingänge und Ausgaben")}</div>')


def _staircase(data: DashboardData) -> str:
    """Die Übersicht als Treppe: von den Eingängen über Ausgaben, Privat und Überträge zum Saldo. Die Zeile der Überträge
    trägt wie überall im Dashboard keinen Balken."""
    now = data.month_sum
    steps = [(name, getattr(now, key), css, tone) for (key, name, css), tone in zip(SERIES, _TONES)]
    if round_minor(now.transfers, 2):
        steps.append(('Überträge zwischen eigenen Konten', now.transfers, 'dashNeutral', ''))
    levels, level = [], 0
    for _, amount, _, _ in steps:
        levels.append((level, level + amount))
        level += amount
    edges = [0, now.balance] + [value for pair in levels for value in pair]
    low, span = min(edges), (max(edges) - min(edges)) or 1

    def bar(start, end, css):
        """Eigene Zeile unter Bezeichnung und Betrag: Alle Stufen teilen sich die volle Breite als Maßstab."""
        return f'<tr class="dashStep"><td colspan="2">{_span_bar((start - low) / span, (end - low) / span, css)}</td></tr>'

    rows = ''
    for (name, amount, css, tone), (start, end) in zip(steps, levels):
        if tone:
            rows += f'<tr><td>{_esc(name)}</td><td class="num {tone}">{_eur(amount)}</td></tr>{bar(start, end, css)}'
            if css == 'dashOut':                              # Zwischenstand nach den Ausgaben: der Betrag „Übrig vor Entnahmen“
                rows += (f'<tr class="dashSubtotal"><td>{_esc(OPERATING)}</td>'
                         f'<td class="num {_amount_class(now.operating)}">{_eur(now.operating)}</td></tr>'
                         f'{bar(0, now.operating, "dashAccent")}')
        else:
            rows += (f'<tr class="dashTransfers"><td class="hint">{_esc(name)}</td>'            # ohne Balken (Regel)
                     f'<td class="hint">{_eur(amount)}</td></tr>')
    rows += (f'<tr class="bwaSum"><td><strong>Saldo</strong></td><td class="num {_amount_class(now.balance)}">{_eur(now.balance)}</td></tr>'
             f'{bar(0, now.balance, "dashNeutral")}')
    return (f'<div class="rectRounded"><h3>&Uuml;bersicht {data.range_label}</h3>'
            f'<table class="reportTable dashStairs">{rows}</table>{_count_hint(data)}</div>')


def _euer_top(data: DashboardData, limit: int = 8) -> str:
    """Die EÜR mit den größten Ausgabenkonten als Balken; die vollständige Aufstellung klappt darunter auf."""
    statement = data.statement
    ranked = sorted(statement.expense, key=lambda line: line.minor)          # Ausgaben sind negativ: größte zuerst
    top, rest = ranked[:limit], ranked[limit:]
    scale = max([abs(line.minor) for line in top] or [0])
    rows = _euer_rows(top, 'dashOut', scale)
    if rest:
        rest_sum = sum(line.minor for line in rest)
        rows += (f'<tr><td></td><td class="hint">{len(rest)} weitere Konten</td><td class="dashBarCell">'
                 f'{_data_bar(abs(rest_sum) / scale if scale else 0, "dashNeutral")}</td>'
                 f'<td class="num {_amount_class(rest_sum)}">{_eur(rest_sum)}</td></tr>')
    summary = ('<table class="reportTable"><tr><td>Summe Betriebseinnahmen</td><td class="num successColor">'
               f'{_eur(statement.income_sum)}</td></tr><tr><td>Summe Betriebsausgaben</td><td class="num errorColor">'
               f'{_eur(statement.expense_sum)}</td></tr><tr class="bwaSum bwaResult"><td>Ergebnis E&Uuml;R</td>'
               f'<td class="num {_amount_class(statement.result)}">{_eur(statement.result)}</td></tr></table>')
    return (f'<div class="rectRounded box2"><h3>Einnahmen&uuml;berschussrechnung {data.range_label}</h3>{_euer_link(data)}'
            f'{summary}<h4 class="dashSub">Gr&ouml;&szlig;te Ausgabenkonten der E&Uuml;R</h4>'
            f'<table class="reportTable">{rows}</table>'
            f'<details class="dashDetails"><summary>Alle Konten</summary>{_euer_table(statement)}</details></div>')


def _years_bars(data: DashboardData) -> str:
    """Alle Jahre als Säulenpaare: Eingänge neben Abgängen (Ausgaben, darauf Privatentnahmen)."""
    if not data.years:
        return _no_years('box2')
    # Eingänge (eine Einlage – privat über null – liegt darauf) neben Ausgaben (Entnahmen liegen darauf)
    values = [(_euros(pots.income), _euros(pots.income + max(pots.private, 0)),
               _euros(-pots.expense), _euros(-pots.expense - min(pots.private, 0))) for _, pots in data.years]
    plot = Plot([value for row in values for value in row], len(data.years))
    body = ''
    for index, (income, income_top, expense, outgo) in enumerate(values):
        body += plot.bar(index, 0, income, 'dashIn', share=0.3, offset=-0.16)
        body += plot.bar(index, income, income_top, 'dashPriv', share=0.3, offset=-0.16, gap=2)
        body += plot.bar(index, 0, expense, 'dashOut', share=0.3, offset=0.16)
        body += plot.bar(index, expense, outgo, 'dashPriv', share=0.3, offset=0.16, gap=2)
    tips = [_tip(str(year), pots) for year, pots in data.years]
    labels, hint = _year_labels(data, 12)
    return (f'<div class="rectRounded box2"><h3>Alle Jahre</h3>{_legend([(css, name, "box") for _, name, css in SERIES])}'
            f'{plot.render(body, labels, tips, "Alle Jahre")}{hint}</div>')


def _variant_3(data: DashboardData) -> str:
    return f'{_cards(data)}{_cumulative_chart(data)}{_staircase(data)}{_euer_top(data)}{_years_bars(data)}'


_RENDERERS = {1: _variant_1, 2: _variant_2, 3: _variant_3, 4: _variant_4}


# ── Seite ────────────────────────────────────────────────────────────────────────────────────────────────────────────

def _accounts_header(accounts, account_ids) -> str:
    all_selected = account_ids is None
    selected = set(account_ids or ())
    out = ('<input type="checkbox" id="account_all"' + (' checked' if all_selected else '')
           + ' onchange="toggleAllDashAccounts()"> <label for="account_all"><strong>Alle</strong></label> &nbsp;|&nbsp; ')
    for account in accounts:
        account_id = int(account[0])
        checked = ' checked' if all_selected or account_id in selected else ''
        out += (f'<input type="checkbox" id="dacct_{account_id}" value="{account_id}"{checked} onchange="syncDashAccounts()"> '
                f'<label for="dacct_{account_id}">{_esc(account[1])}</label> &nbsp; ')
    return out


# ── Unverändert aus dem bisherigen Dashboard ─────────────────────────────────────────────────────────────────────────

def _euer_box_classic(data: DashboardData) -> str:
    """Der EÜR-Kasten, Zeichen für Zeichen wie bisher (``tests/test_euer_view.py`` hält ihn als Schnappschuss fest – weicht ein
    Zeichen ab, ist der Code zu ändern, nie der Schnappschuss). Er steht in der Ansicht „Linien“ als Letztes vor dem Skript."""
    statement, account_ids, range_label = data.statement, data.account_ids, data.range_label
    h_from, h_to = _html.escape(data.date_from, quote=True), _html.escape(data.date_to, quote=True)
    s = ''
    euer_color = 'green' if statement.result >= 0 else 'red'
    # Die Seite /euer hat keinen Kontofilter: Der Link sagt es, wenn hier einer gewählt ist
    euer_link_suffix = _esc(EUER_FILTER_SUFFIX) if account_ids else ''

    s += f'''
    <div class="rectRounded box2">
        <h3>Einnahmen&uuml;berschussrechnung {range_label}</h3>
        <p class="hint"><a href="/euer?from={h_from}&amp;to={h_to}">{_esc(EUER_LINK_TEXT)}</a>{euer_link_suffix}</p>
        <h4 style="margin-bottom:6px;">Einnahmen</h4>
        <table style="width:100%;border-collapse:collapse;">
            <tr><th style="text-align:left;">SKR-Konto</th>
                <th style="text-align:left;">Bezeichnung</th>
                <th style="text-align:right;">Saldo</th></tr>
    '''
    for line in statement.income:
        color = 'green' if line.minor >= 0 else 'red'
        s += (f"<tr><td>{_esc(line.number)}</td><td>{_esc(line.name)}</td>"
              f"<td style='text-align:right;color:{color};'>"
              f"{fmt_eur(from_minor(line.minor))}</td></tr>")
    s += f'''
            <tr style="border-top:2px solid #666;">
                <td colspan="2"><strong>Summe Betriebseinnahmen</strong></td>
                <td style="text-align:right;font-weight:bold;color:green;">
                    {fmt_eur(from_minor(statement.income_sum))}</td></tr>
        </table>

        <h4 style="margin-bottom:6px;margin-top:18px;">Ausgaben</h4>
        <table style="width:100%;border-collapse:collapse;">
            <tr><th style="text-align:left;">SKR-Konto</th>
                <th style="text-align:left;">Bezeichnung</th>
                <th style="text-align:right;">Saldo</th></tr>
    '''
    for line in statement.expense:
        color = 'green' if line.minor >= 0 else 'red'
        s += (f"<tr><td>{_esc(line.number)}</td><td>{_esc(line.name)}</td>"
              f"<td style='text-align:right;color:{color};'>"
              f"{fmt_eur(from_minor(line.minor))}</td></tr>")
    s += f'''
            <tr style="border-top:2px solid #666;">
                <td colspan="2"><strong>Summe Betriebsausgaben</strong></td>
                <td style="text-align:right;font-weight:bold;color:red;">
                    {fmt_eur(from_minor(statement.expense_sum))}</td></tr>
        </table>

        <table style="width:100%;border-collapse:collapse;">
            <tr><td><strong>Ergebnis EÜR</strong></td>
                <td style="text-align:right;font-weight:bold;font-size:18px;
                    color:{euer_color};">
                    {fmt_eur(from_minor(statement.result))}</td></tr>
        </table>

        <h4 style="margin-bottom:6px;margin-top:18px;">Sonstige Ausgaben</h4>
        <table style="width:100%;border-collapse:collapse;">
            <tr><th style="text-align:left;">SKR-Konto</th>
                <th style="text-align:left;">Bezeichnung</th>
                <th style="text-align:right;">Saldo</th></tr>
    '''
    for line in statement.other:
        color = 'green' if line.minor >= 0 else 'red'
        s += (f"<tr><td>{_esc(line.number)}</td><td>{_esc(line.name)}</td>"
              f"<td style='text-align:right;color:{color};'>"
              f"{fmt_eur(from_minor(line.minor))}</td></tr>")
    s += f'''
            <tr style="border-top:2px solid #666;">
                <td colspan="2"><strong>Summe Sonstige Ausgaben</strong></td>
                <td style="text-align:right;font-weight:bold;color:red;">
                    {fmt_eur(from_minor(statement.other_sum))}</td></tr>
        </table>
    </div>
    '''

    return s


def _accounts_script() -> str:
    """Das Skript der Kontenauswahl in der zweiten Menüzeile (unverändert)."""
    s = ''
    s += '''
    <script>
        function _buildDashURL() {
            const f = document.getElementById('dateFrom').value;
            const t = document.getElementById('dateTo').value;
            let url = '/dashboard?from=' + f + '&to=' + t;
            const allCb = document.getElementById('account_all');
            if (!allCb.checked) {
                document.querySelectorAll(
                    'input[type="checkbox"][id^="dacct_"]:checked'
                ).forEach(cb => { url += '&acct=' + cb.value; });
            }
            return url;
        }
        function toggleAllDashAccounts() {
            const allCb = document.getElementById('account_all');
            document.querySelectorAll('input[type="checkbox"][id^="dacct_"]')
                .forEach(cb => { cb.checked = allCb.checked; });
            window.location.href = _buildDashURL();
        }
        function syncDashAccounts() {
            const cbs = document.querySelectorAll(
                'input[type="checkbox"][id^="dacct_"]');
            const allCb = document.getElementById('account_all');
            allCb.checked = Array.from(cbs).every(cb => cb.checked);
            window.location.href = _buildDashURL();
        }
    </script>
    '''
    return s


def PageDashboard(db: Database, date_from: str = '', date_to: str = '', account_ids: list | None = None,
                  view: int | None = None, today: date | None = None) -> str:
    """Das Dashboard in der Ansicht ``view`` (``VIEWS``; ohne Angabe oder mit einem ungültigen Wert ``DEFAULT_VIEW``).

    Args:
        db:          Database instance
        date_from:   Beginn (YYYY-MM-DD); ohne Angabe der 1. Januar des laufenden Jahres
        date_to:     Ende (YYYY-MM-DD); ohne Angabe der 31. Dezember des laufenden Jahres
        account_ids: Konten-IDs, die zählen (``None`` = alle)
        view:        Nummer der Ansicht – die Route reicht ``Database.get_dashboard_view()`` herein
        today:       „heute“ (Standard: die Uhr) – bestimmt das laufende Jahr und wo die Linien eines laufenden Jahres enden
    """
    today = today or datetime.now().date()
    date_from = date_from or f'{today.year}-01-01'
    date_to = date_to or f'{today.year}-12-31'
    view = valid_view(view)
    accounts = db.fetch_accounts()
    data = load_dashboard_data(db, date_from, date_to, account_ids, today, history=view in _VIEWS_WITH_HISTORY,
                               accounts=accounts)

    # Dritte Menüzeile wie auf jeder Seite mit Zeitraum (ohne Monatsknöpfe); die gewählten Konten bleiben in den Adressen
    s = Header1('dashboard')
    s += Header2(_accounts_header(accounts, account_ids))
    s += Header3(period_filter_widget(date_from, date_to, '/dashboard',
                                      extra_params={'acct': account_ids or []}, months=MONTHS_NONE))
    # Das Raster schließt erst hinter dem Skript: Der EÜR-Kasten der Ansicht „Linien“ reicht im Schnappschuss bis dorthin
    s += f'<div class="grid4Cols gridMain dashView{view}">'
    s += _RENDERERS[view](data)
    s += _accounts_script()
    s += '</div>'
    s += Footer()
    return s
