# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Asset management pages (Anlagenverzeichnis)
"""
import datetime
import html as _html
from urllib.parse import quote
from db import Database
from db.assets import ASSET_CATEGORY_NAME, ASSET_RATE, METHOD_BOOKED, degressive_limit, degressive_rate, disposal_year, plannable
from db.euer import german_date
from db.matching import ASSET_ACCOUNT_RANGE
from db.year_end import (GWG_AMBIGUOUS, GWG_EXPENSE_MISSING, GWG_NO_ACCOUNT, GWG_OFF, GWG_OWN_ACCOUNT, GWG_TAX_UNCLEAR, GWG_UNREADABLE)
from money import fmt_eur, from_minor, to_minor
from tax_groups import bp_pct, pct_text
from . import masks
from .pages import Header1, Header2, Header3, Footer, script_json


# ─── Helper ──────────────────────────────────────────────────────────────────

def _esc(value):
    """Wert aus Datenbank oder Anfrage für HTML-Text und -Attribute maskieren (NULL = leer)."""
    return _html.escape(str(value if value is not None else ''), quote=True)


def _status_label(status):
    # ein unbekannter Wert kommt aus der Datenbank (SQL-Konsole, Sicherung) und wird maskiert
    return {'active': 'Aktiv', 'sold': 'Verkauft', 'scrapped': 'Abgang'}.get(
        status, _html.escape(str(status or ''), quote=True))

def _method_label(method):
    return {'linear': 'Linear', 'degressive': 'Degressiv', 'degressiv': 'Degressiv', 'both': 'Linear / Degressiv', 'GWG': 'GWG (Sofort)',
            METHOD_BOOKED: 'Wie gebucht'}.get(method, _html.escape(str(method or ''), quote=True))


def rate_text(rate_bp):
    """Ein Satz in Basispunkten, wie das Formular ihn zeigt und nimmt: 2307 → ``23,07``."""
    return pct_text(bp_pct(rate_bp))


def rate_note(purchase_date, useful_life, rate_bp):
    """Der Satz neben dem Feld der degressiven AfA und ob er warnt: der Höchstsatz für diesen Kauf (``db.assets.degressive_limit``), ein Satz (``rate_bp``, sonst ``None``)
    darüber, ein Kauf, für den keine degressive AfA vorgesehen ist oder die App keinen Höchstsatz kennt. Gesperrt wird nichts."""
    limit = degressive_limit(purchase_date, useful_life)
    if limit is None:
        if plannable(purchase_date, 100, useful_life):                 # Datum und Nutzungsdauer stehen da: ein Kauf vor dem ersten Zeitraum, den die App kennt
            return 'Den Höchstsatz für Käufe vor 2020 kennt die App nicht – bitte prüfen.', True
        return 'Der Höchstsatz richtet sich nach Anschaffungsdatum und Nutzungsdauer.', False
    if limit == 0:
        return 'Für dieses Anschaffungsdatum ist keine degressive AfA vorgesehen – bitte prüfen.', True
    if rate_bp is not None and rate_bp > limit:
        return f'Über dem Höchstsatz von {rate_text(limit)} % für diesen Kauf – bitte prüfen.', True
    return f'höchstens {rate_text(limit)} % für diesen Kauf', False


def plan_rows(plan):
    """Die Zeilen eines AfA-Plans als Text für die Vorschau: Jahr, Buchwert davor, AfA, Buchwert danach, Methode."""
    return [[str(entry['year']), _fmt(entry['book_value_start']), _fmt(entry['depreciation']), _fmt(entry['book_value_end']), _html.unescape(_method_label(entry['method']))]
            for entry in plan]


def _delete_icon(asset_id):
    return (f"<a href='javascript:void(0)' onclick='appConfirmPost(\"/assets/delete?id={int(asset_id)}\", \"Anlage wirklich löschen?\")'"
            " class='action-icon delete-icon' title='Löschen'>&#128465;</a>")

def _fmt(value):
    """Format number as German currency string."""
    return fmt_eur(value)


# Wie eine Erweiterung (Unter-Anlage, die zur Hauptanlage zählt) abgeschrieben wird – siehe
# ``Database.depreciation_plan``
EXTENSION_HINT = ('Eine Erweiterung erhöht den Anschaffungswert dieser Anlage ab dem Jahr ihres Datums '
                  '(im Anschaffungsjahr ab dem Kaufmonat) und wird über die restliche Nutzungsdauer mit '
                  'abgeschrieben; Nutzungsdauer, Methode und Anlagekonto der Hauptanlage gelten. Maßgeblich '
                  'ist das Datum, an dem die Kosten entstanden sind, nicht das Zahlungsdatum.')
EXTENSION_FORM_HINT = ('Nutzungsdauer, Methode und Anlagekonto der Hauptanlage gelten; das Datum ist der Tag, '
                       'an dem die Kosten entstanden sind.')


# Die Jahresbuchung der geringwertigen Wirtschaftsgüter (``db/year_end.py``): die Sätze des Kastens im Anlagenverzeichnis
GWG_TITLE = 'Geringwertige Wirtschaftsgüter (Konto 0670)'
GWG_LABEL = 'Zum Jahresende automatisch abschreiben (6260 an 0670)'
GWG_HINT = ('Für jedes abgeschlossene Jahr – auch rückwirkend – bucht die App zum 31.12. den Betrag in den Aufwand, der auf dem Konto 0670 '
            'stehen geblieben ist, und hält ihn aktuell. Ausschalten lässt vorhandene Jahresbuchungen stehen.')
GWG_NOT_BOOKED = ' Solange das so ist, wird nichts gebucht.'
GWG_STATE_TEXT = {
    GWG_NO_ACCOUNT: 'Der Kontenrahmen führt das Konto 0670 nicht – es gibt nichts zu buchen.',
    GWG_EXPENSE_MISSING: 'Im Kontenrahmen fehlt das Konto 6260.' + GWG_NOT_BOOKED,
    GWG_AMBIGUOUS: 'Das Konto 0670 oder 6260 steht mehrfach im Kontenrahmen.' + GWG_NOT_BOOKED,
    GWG_OWN_ACCOUNT: 'Das Konto 0670 oder 6260 ist zugleich ein Zahlungs-, Steuer- oder Wartekonto.' + GWG_NOT_BOOKED,
    GWG_UNREADABLE: 'Eine Buchung auf dem Konto 0670 lässt sich nicht lesen (Datum, Betrag, Buchungsart oder Richtung).' + GWG_NOT_BOOKED,
    GWG_TAX_UNCLEAR: ('Bei einer Buchung auf dem Konto 0670 passen Steuerbetrag und Steuerschlüssel nicht zusammen: '
                      'Der Buchungsstapel wiese die Steuer anders aus.' + GWG_NOT_BOOKED),
}
GWG_NEGATIVE = ('Ein negativer Betrag nimmt Abschreibung zurück („0670 an 6260“): In dem Jahr wurde mehr ausgebucht, als zugegangen ist.')
GWG_REEXPORT = 'Seit dem Export des Buchungsstapels geändert oder dazugekommen: '
GWG_PENDING = 'Die Jahresbuchungen sind noch nicht auf dem Stand des Bestands; die nächste Änderung führt sie nach.'


def _gwg_year_end_box(db: Database):
    """Der Kasten „Geringwertige Wirtschaftsgüter“: der Schalter der Jahresbuchung (``POST /assets/gwg-year-end``), ihr Zustand und die
    vorhandenen Jahresbuchungen, das neueste Jahr zuerst. Rein lesend (``Database.gwg_year_end_status``)."""
    status = db.gwg_year_end_status()
    checked = '' if status.state == GWG_OFF else ' checked'
    s = (f'<div class="rectRounded" id="gwg_year_end"><h3>{_esc(GWG_TITLE)}</h3>'
         '<form method="POST" action="/assets/gwg-year-end"><div class="rowWithObjects">'
         f'<label><input type="checkbox" name="enabled" value="1"{checked}> {_esc(GWG_LABEL)}</label>'
         '<input type="submit" value="Speichern" class="coloredButton btn-sm bg-indigo"></div></form>'
         f'<p class="hint">{_esc(GWG_HINT)}</p>')
    if status.state in GWG_STATE_TEXT:
        s += f'<p class="hint warnColor">{_esc(GWG_STATE_TEXT[status.state])}</p>'
    if status.pending:
        s += f'<p class="hint warnColor">{_esc(GWG_PENDING)}</p>'
    if status.reexport:
        s += f'<p class="hint warnColor">{_esc(GWG_REEXPORT + ", ".join(str(year) for year in status.reexport))}</p>'
    if any(amount < 0 for _year, amount in status.entries):
        s += f'<p class="hint">{_esc(GWG_NEGATIVE)}</p>'
    if status.entries:
        s += '<table class="reportTable"><tr><th>Jahr</th><th class="num">Jahresbuchung</th></tr>'
        for year, amount in reversed(status.entries):              # ``entries`` steigt mit dem Jahr; angezeigt wird das neueste zuerst
            s += f'<tr><td>{_esc(year)}</td><td class="num">{_esc(_fmt(from_minor(amount)))}</td></tr>'
        s += '</table>'
    return s + '</div>'


# ─── PageAssets ──────────────────────────────────────────────────────────────

def PageAssets(db: Database, status_filter='', edit_id=None, new_parent_id=None, err=None):
    """Anlagenverzeichnis (grid2Cols): Liste links, Formular + Details rechts.

    Rechts: ohne Auswahl ein 'Neue Anlage'-Formular; mit Auswahl das
    Bearbeiten-Formular plus Detail-Blöcke (AfA-Plan, Erweiterungen, Verkauf).
    ``err`` ist eine Fehlermeldung einer abgelehnten Aktion (AfA-Buchung, Löschen);
    sie erscheint als Meldung am Seitenrand.
    """
    assets = db.fetch_assets(status=status_filter if status_filter else None, parent_only=True)
    current_year = datetime.date.today().year

    # Pre-compute book values and depreciation info
    asset_rows = []
    total_purchase = 0.0
    total_book_value = 0.0
    total_depr_planned = 0.0
    total_depr_posted = 0.0

    for a in assets:
        asset_id = a[0]
        purchase_price = db.acquisition_cost(asset_id)  # Preis samt zählenden Erweiterungen, passend zum Buchwert
        purchase_date = a[6]
        method = a[9]
        status = a[17]

        plan = db.depreciation_plan(asset_id)
        book_value = db.get_book_value_at_date(asset_id)

        year_entry = next((e for e in plan if e['year'] == current_year), None)
        depr_this_year = year_entry['depreciation'] if year_entry else 0.0

        # Gebucht: die Buchung gibt es, oder das Jahr stammt als 'booked' aus dem WISO-Import
        depr_status = 'posted' if current_year in db.get_booked_depreciation_years(asset_id) else 'planned'

        if status == 'active':
            total_purchase += purchase_price
            total_book_value += book_value
        if depr_status == 'posted':                       # die AfA des Jahres auch von Anlagen, die abgehen: Sie steht in den Büchern
            total_depr_posted += depr_this_year
        else:
            total_depr_planned += depr_this_year

        asset_rows.append({
            'id': asset_id, 'inv': _html.escape(str(a[1] or '')), 'name': _html.escape(str(a[2] or '')),
            'cat': _esc(a[ASSET_CATEGORY_NAME]), 'sold': _esc(german_date(a[15])) if a[15] and status != 'active' else '',      # 15 = SaleDate
            'purchase_date': _html.escape(str(purchase_date or ''), quote=True), 'purchase_price': purchase_price,
            'book_value': book_value, 'depr_this_year': depr_this_year,
            'depr_status': depr_status, 'status': status, 'method': method,
        })

    s = Header1('assets')
    s += Header2()

    # Filter bar
    filter_options = [('', 'Alle'), ('active', 'Aktiv'), ('sold', 'Verkauft'), ('scrapped', 'Abgang')]
    filter_html = '<div class="rowWithObjects"><label>Status:</label>'
    for val, label in filter_options:
        active = 'font-weight:bold; text-decoration:underline;' if status_filter == val else ''
        filter_html += f'<a href="/assets?status={val}" style="{active}">{label}</a>'
    filter_html += '</div>'
    s += Header3(filter_html)

    # ── Rechte Spalte: Formular (+ Detail-Blöcke bei Auswahl) ──
    state = db.asset_state(edit_id) if edit_id is not None else None            # vor allem, was die Maske anzeigt (``masks.state_field``)
    edit_asset = db.get_asset_by_id(edit_id) if edit_id is not None else None
    parent_asset = db.get_asset_by_id(new_parent_id) if new_parent_id is not None else None

    s += '<div class="grid2Cols gridMain">'
    s += '<div class="gridRightCol gridMiddle" style="order:2">'
    s += _asset_form(db, edit_asset, parent_asset, state)
    if edit_asset:
        s += _asset_details(db, edit_asset, state)
    s += '</div><!-- Ende gridRightCol -->'

    # ── Linke Spalte: Liste ──
    s += '<div class="gridLeftCol" style="order:1">'
    s += (f'<div class="rectRounded">'
          f'Anschaffungskosten (aktiv): {_fmt(total_purchase)} | '
          f'Gesamtrestbuchwert: {_fmt(total_book_value)} | '
          f'AfA {current_year} gebucht: {_fmt(total_depr_posted)} | '
          f'AfA {current_year} geplant: {_fmt(total_depr_planned)}</div>')
    if not asset_rows:
        s += '<p><em>Keine Anlagen gefunden.</em></p>'
    else:
        s += "<table class='docList compactList'>"                                       # Nummer, Datum und Beträge brechen nicht um, nur Bezeichnung und Kategorie
        s += ("<tr><th>Inv.-Nr.</th><th>Bezeichnung</th><th>Kategorie</th><th>Kauf</th>"
              "<th style='text-align:right;'>AK</th><th style='text-align:right;'>Buchwert</th>"
              f"<th style='text-align:right;'>AfA {current_year}</th><th>Status</th><th></th></tr>")
        for row in asset_rows:
            aid = row['id']
            depr_badge = ''
            if row['depr_this_year'] > 0:
                if row['depr_status'] == 'posted':
                    depr_badge = " <span style='color:green;font-size:0.8em;'>✓ gebucht</span>"
                else:
                    depr_badge = " <span style='color:orange;font-size:0.8em;'>● offen</span>"
            status_color = {'active': 'green', 'sold': '#888', 'scrapped': '#cc0000'}.get(row['status'], '#000')
            s += (f"<tr><td><a href='javascript:void(0)' onclick='openEditForm(\"/assets/edit?id={aid}\")'>{row['inv'] or ''}</a></td>"
                  f"<td style='white-space:normal;'><a href='javascript:void(0)' onclick='openEditForm(\"/assets/edit?id={aid}\")'>{row['name']}</a></td>"
                  f"<td style='white-space:normal;'>{row['cat']}</td><td>{row['purchase_date']}</td>"
                  f"<td style='text-align:right;'>{_fmt(row['purchase_price'])}</td>"
                  f"<td style='text-align:right;'>{_fmt(row['book_value'])}</td>"
                  f"<td class='num docStatus'><span class='nowrap'>{_fmt(row['depr_this_year'])}</span>{depr_badge}</td>"
                  f"<td class='docStatus' style='color:{status_color};'>{_status_label(row['status'])}{' ' * bool(row['sold'])}{row['sold']}</td>"
                  f"<td><a href='javascript:void(0)' onclick='openEditForm(\"/assets/edit?id={aid}\")' class='action-icon' title='Öffnen / Bearbeiten'>&#9998;</a>"
                  f" {_delete_icon(aid)}</td></tr>")
        s += "</table>"
    s += _gwg_year_end_box(db)
    s += '</div><!-- Ende gridLeftCol --></div><!-- Ende grid2Cols -->'
    s += '''
    <script>
        function openEditForm(url) {
            fetch(url)
                .then(r => {
                    if (!r.ok) throw new Error('status ' + r.status);
                    return r.text();
                })
                .then(html => {
                    const doc = new DOMParser().parseFromString(html, 'text/html');
                    const newForm = doc.querySelector('.gridRightCol');
                    const curForm = document.querySelector('.gridRightCol');
                    if (newForm && curForm) {
                        curForm.innerHTML = newForm.innerHTML;
                        curForm.querySelectorAll('script').forEach(s => {
                            const ns = document.createElement('script');
                            ns.textContent = s.textContent;
                            s.replaceWith(ns);
                        });
                        appOpened(url);
                    } else {
                        window.location.href = url;
                    }
                })
                .catch(() => { window.location.href = url; });
        }
    </script>
    '''
    if err:
        s += ('<script>document.addEventListener("DOMContentLoaded",function(){'
              'appMsg(' + script_json(err) + ',"error");});</script>')
    s += Footer()
    return s


def PageAssetEdit(db: Database, asset_id=None, parent_id=None):
    """Thin-Wrapper – Anlage anlegen/bearbeiten in der kombinierten Seite."""
    return PageAssets(db, edit_id=asset_id, new_parent_id=parent_id)


def PageAssetView(db: Database, asset_id, err=None):
    """Thin-Wrapper – Detail/Bearbeiten in der kombinierten Seite (rechte Spalte)."""
    return PageAssets(db, edit_id=asset_id, err=err)


# ─── PageAssetView ────────────────────────────────────────────────────────────

#: Beginn einer Tabelle in der Maske einer Anlage (AfA-Plan, Erweiterungen, Vorschau) – Ende: ``</table></div>`` – und die Zahl der Spalten des Plans
PLAN_TABLE = '<div class="tableScroll"><table class="reportTable planTable">'
PLAN_COLUMNS = 6


def _asset_details(db: Database, asset, state):
    """Render-Block: Detail-Inhalte einer Anlage (AfA-Plan inkl. Buchen,
    Erweiterungen/Nachkäufe, Verkauf/Abgang) für die rechte Spalte.
    Die Stammdaten kommen aus dem Bearbeiten-Formular darüber."""
    asset_id = asset[0]
    status = asset[17]

    # Eine Erweiterung, die zur Hauptanlage zählt, hat keinen eigenen Plan und keine eigene Buchung
    counts_toward_parent = db.counts_toward_parent(asset_id)
    plan = db.depreciation_plan(asset_id)
    booked = {e[2]: e for e in db.get_depreciations_for_asset(asset_id)}  # year → row
    # Gebucht: die Buchung gibt es, oder das Jahr stammt als 'booked' aus dem WISO-Import.
    # Eine Zeile 'posted', deren Buchung fehlt, gilt als nicht gebucht (Buchen-Knopf).
    booked_years = db.get_booked_depreciation_years(asset_id)
    current_year = datetime.date.today().year
    children = db.get_asset_children(asset_id)
    coa_rows = db.fetch_chart_of_accounts()
    asset_coa = db.resolve_asset_coa(asset)       # Vorbelegung des Anlagekontos

    # ── AfA-Plan ──
    s = '<div class="rectRounded"><h3>AfA-Plan</h3>'
    if counts_toward_parent:
        # Der Plan ist leer: Ihre AfA steckt im Plan der Hauptanlage
        s += (f'<p>Die AfA dieser Erweiterung läuft über die Hauptanlage. '
              f'<a href="/assets/edit?id={int(asset[19])}">Zur Hauptanlage</a></p>')     # Assets.Parent_ID
    else:
        # Der Satz zählt nur, wo der Plan ein degressives Jahr hat: nicht bei einem GWG, nicht nach abweichender Geschichte
        note, warns = rate_note(asset[6], asset[8], degressive_rate(asset[ASSET_RATE])) if any(entry['method'] == 'degressiv' for entry in plan) else ('', False)
        if warns:
            s += f'<p class="warnColor">Degressive AfA mit {rate_text(degressive_rate(asset[ASSET_RATE]))} %: {note}</p>'
        s += PLAN_TABLE
        s += '<tr><th>Jahr</th><th class="num planWide">Buchwert Anfang</th><th class="num">AfA</th><th class="num">Buchwert Ende</th><th>Methode</th><th>Status</th></tr>'

    for entry in plan:
        yr = entry['year']
        bv_start = entry['book_value_start']
        depr = entry['depreciation']
        bv_end = entry['book_value_end']
        meth = _method_label(entry['method'])
        booked_entry = booked.get(yr)
        is_booked = yr in booked_years
        form_row = ''
        if is_booked:
            depr_status_label = '<span style="color:green;">✓ Gebucht</span>'
            booking_id = booked_entry[5] if booked_entry else None    # fehlt bei importierter AfA
            action = (f'<a href="/transactions/edit?id={int(booking_id)}">Buchung ansehen</a>'
                      if booking_id else '')
        elif yr < current_year:
            depr_status_label = '<span style="color:orange;">⚠ Nicht gebucht</span>'
            action, form_row = (_book_depr_form(asset_id, yr, coa_rows, asset_coa, entry['method'])
                                if entry['bookable'] else ('', ''))
        elif yr == current_year:
            depr_status_label = '<span style="color:#0066cc;">● Laufendes Jahr</span>'
            action, form_row = (_book_depr_form(asset_id, yr, coa_rows, asset_coa, entry['method'])
                                if entry['bookable'] else ('', ''))
        else:
            depr_status_label = '<span style="color:#aaa;">○ Geplant</span>'
            action = ''
        row_style = ' class="row-ok"' if is_booked else ''
        s += (f'<tr{row_style}><td>{yr}</td><td class="num planWide">{_fmt(bv_start)}</td><td class="num">{_fmt(depr)}</td><td class="num">{_fmt(bv_end)}</td><td>{meth}</td>'
              f'<td>{depr_status_label} {action}</td></tr>{form_row}')

    s += '</div>' if counts_toward_parent else '</table></div></div>'

    # ── Erweiterungen / Sub-Anlagen ──
    s += '<div class="rectRounded"><h3>Erweiterungen / Nachkäufe</h3>'
    if children:
        s += PLAN_TABLE
        s += '<tr><th class="planWide">Inv.-Nr.</th><th>Bezeichnung</th><th>Datum</th><th class="num">AK</th><th class="num">Buchwert</th><th></th></tr>'
        for ch in children:
            ch_id = ch[0]
            ch_inv = _html.escape(str(ch[1] or ''))
            ch_name = _html.escape(str(ch[2] or ''))
            ch_date = _html.escape(str(ch[6] or ''), quote=True)
            ch_price = ch[7]
            # Eine zählende Erweiterung hat keinen eigenen Restbuchwert: Er steckt in der Hauptanlage
            ch_bv = ('<td>in der Hauptanlage</td>' if db.counts_toward_parent(ch_id)
                     else f'<td class="num">{_fmt(db.get_book_value_at_date(ch_id))}</td>')
            s += f'<tr><td class="planWide">{ch_inv}</td><td>{ch_name}</td><td>{ch_date}</td><td class="num">{_fmt(ch_price)}</td>{ch_bv}<td class="nowrap"><a href="/assets/edit?id={ch_id}">Öffnen</a> {_delete_icon(ch_id)}</td></tr>'
        s += '</table></div>'
        s += f'<p class="hint">{EXTENSION_HINT}</p>'
    else:
        s += '<p><em>Keine Erweiterungen vorhanden.</em></p>'
    if not asset[19]:                             # Assets.Parent_ID: eine Erweiterung bekommt keine eigene Erweiterung
        s += f'<p><a href="/assets/new?parent_id={asset_id}">+ Erweiterung hinzufügen</a></p>'
    s += '</div>'

    # ── Verkauf / Abgang ── (eine Erweiterung, die zur Hauptanlage zählt, hat keinen eigenen Abgang)
    if not counts_toward_parent:
        s += _disposal_box(db, asset, plan, state)

    return s


def _disposal_box(db: Database, asset, plan, loaded):
    """Der Kasten „Abgang“: bei einer abgegangenen Anlage, was gebucht ist, und immer das Formular dazu – vorbelegt, so lässt sich ein Abgang berichtigen. ``loaded``: der
    Änderungsstand der Anlage, wie im Formular darüber."""
    sold, proceeds, status = asset[15:18]                                           # SaleDate, SalePrice, Status
    unknown = status == 'sold' and proceeds is None                                 # der Import kennt den Erlös nicht
    title, button, state = 'Anlage verkaufen / Abgang buchen', 'Abgang buchen', ''
    if status != 'active' or sold:
        title, button = 'Abgang', 'Abgang ändern'
        if not sold:
            state = 'Ohne Datum läuft die AfA weiter.'
        elif status == 'active':
            state = (f'Am {_esc(german_date(sold))} ist ein Abgang eingetragen, obwohl der Status „Aktiv“ ist: Der AfA-Plan endet damit. '
                     'Wer die Anlage so speichert, entfernt den Abgang.')
        else:
            state = (f"{'Verkauft' if status == 'sold' else 'Abgang'} am {_esc(german_date(sold))}"
                     + (', Erlös nicht bekannt' if unknown else f' für {_fmt(proceeds)}' if proceeds else ' ohne Erlös'))
            year = disposal_year(sold)
            if year is not None:                                                    # sonst endet der Plan nicht mit dem Abgang
                state += f", Restbuchwert {_fmt(plan[-1]['book_value_end'] if plan else db.acquisition_cost(asset[0], year))}"
            state += '.'
    return f'''<div class="rectRounded" id="sell_form"><h3>{title}</h3>
        {f'<p{" class=warnColor" if sold and status == "active" else ""}>{state}</p>' if state else ''}
        <form method="POST" action="/assets/sell" data-once>
            <input type="hidden" name="asset_id" value="{asset[0]}">{masks.state_field(loaded)}
            <table class="form-table">
                <tr><td>Datum:</td><td><input type="date" name="sale_date" value="{_esc(sold)}" required></td></tr>
                <tr><td>Erlös in € (0 = Verschrottung):</td><td><input type="number" name="sale_price" value="{'' if unknown else _input_amount(proceeds or 0)}" min="0" step="0.01"></td></tr>
                <tr><td></td><td><input type="submit" value="{button}" class="coloredButton btn-sm bg-indigo"></td></tr>
            </table>
        </form>
        <p class="hint">Im Jahr des Abgangs plant die App die AfA bis einschließlich des Abgangsmonats; schon gebuchte bleibt.</p></div>'''


def _input_amount(value):
    """Ein Betrag für ein Zahlenfeld: zwei Nachkommastellen, mehr nur, wenn er sie hat."""
    return f'{value:.2f}' if to_minor(value) % 100 == 0 else f'{value:f}'


def _depr_expense_number(method, asset_number):
    """Vorbelegung des Aufwandskontos der AfA (SKR04): 6220 Sachanlagen, 6222 Fahrzeuge
    (Anlagekonten 520 Pkw, 560 sonstige Transportmittel), 6260 GWG-Sofortabschreibung."""
    if method == 'GWG':
        return 6260
    if asset_number in (520, 560):
        return 6222
    return 6220


def _book_depr_form(asset_id, year, coa_rows, asset_coa=None, method=''):
    """„AfA buchen“ für ein Jahr des Plans: ``(Knopf, Zeile)``. Der Knopf steht in der Zeile des Jahres und klappt die eigene Zeile darunter auf und zu; dort hat das Formular
    die ganze Breite der Tabelle – in einer ihrer Zellen schöbe es sie aus dem Kasten.

    Die AfA ist eine Umbuchung „Aufwand an Anlagekonto“ und hängt an keinem Bankkonto:
    Das Anlagekonto (Konten unter 1000) ist mit dem der Anlage vorbelegt – steht dieses
    nicht in der Liste, bleibt die Auswahl leer („– bitte wählen –“) –, das Aufwandskonto
    mit der passenden AfA-Sammelstelle (``_depr_expense_number``)."""
    form_id = f"depr_form_{asset_id}_{year}"
    # Ausgeblendete Konten (ShowInMenu=0) fehlen – außer dem Anlagekonto der Anlage
    shown = [c for c in coa_rows if (c[7] if len(c) > 7 else 1) or c[0] == asset_coa]
    asset_number = next((c[2] for c in coa_rows if c[0] == asset_coa), None)
    expense_coa = next((c[0] for c in shown
                        if c[2] == _depr_expense_number(method, asset_number)), None)

    def options(rows, selected):
        # Ohne Vorbelegung zwingt die leere Auswahl zu einer bewussten Wahl
        head = '' if selected is not None else '<option value="">– bitte wählen –</option>'
        return head + ''.join(
            f'<option value="{c[0]}"{" selected" if c[0] == selected else ""}>'
            f'{_html.escape(str(c[2] or ""))} {_html.escape(str(c[3] or ""))}</option>'
            for c in rows)

    asset_rows = [c for c in shown if c[2] is not None
                  and ASSET_ACCOUNT_RANGE[0] <= c[2] <= ASSET_ACCOUNT_RANGE[1]]
    # Ein Anlagekonto außerhalb der Liste (z. B. an der Anlage ein Konto ab 1000 gepflegt)
    # wird nicht vorbelegt: Sonst nähme der Browser stillschweigend das erste Konto der Liste.
    asset_selected = asset_coa if any(c[0] == asset_coa for c in asset_rows) else None
    asset_options = options(asset_rows, asset_selected)
    coa_options = options(shown, expense_coa)
    toggle = f"var f = document.getElementById('{form_id}'); f.style.display = f.style.display === 'none' ? 'block' : 'none';"
    button = f'<button type="button" onclick="{toggle}" style="font-size:0.85em; padding:2px 8px;">AfA buchen</button>'
    return button, f'''<tr class="planForm"><td colspan="{PLAN_COLUMNS}"><div id="{form_id}" style="display:none">
            <form method="POST" action="/assets/depreciate">
                <input type="hidden" name="asset_id" value="{asset_id}">
                <input type="hidden" name="year" value="{year}">
                <table class="form-table" style="font-size:0.85em;">
                    <tr><td>Anlagekonto:</td><td>
                        <select name="asset_coa_id" required>{asset_options}</select>
                    </td></tr>
                    <tr><td>Aufwandskonto (SKR):</td><td>
                        <select name="coa_id" required>{coa_options}</select>
                    </td></tr>
                    <tr><td>Beschreibung:</td><td>
                        <input type="text" name="description" placeholder="optional">
                    </td></tr>
                    <tr><td></td><td>
                        <input type="submit" value="✓ Jetzt buchen">
                        <button type="button" onclick="document.getElementById('{form_id}').style.display='none';">Abbrechen</button>
                    </td></tr>
                </table>
            </form>
        </div></td></tr>'''


# ─── PageAssetEdit ────────────────────────────────────────────────────────────

def _asset_form(db: Database, asset=None, parent_asset=None, state=None):
    """Render-Block: Anlage-Formular (Neu/Bearbeiten) für die rechte Spalte. ``state``: der Änderungsstand der Anlage (``Database.asset_state``), gelesen vor ihr."""
    categories = db.fetch_asset_categories()
    suppliers = {c[0]: c for c in db.fetch_contacts(contact_type='supplier') + db.fetch_contacts(contact_type='other')}
    if asset and asset[12] and asset[12] not in suppliers:                 # der gespeicherte Lieferant steht immer zur Wahl, auch wenn der Kontakt keiner mehr ist
        suppliers[asset[12]] = db.get_contact_by_id(asset[12])
    coa_rows = db.fetch_chart_of_accounts()
    documents = db.fetch_receipts()

    is_edit = asset is not None
    asset_id = asset[0] if asset else None
    page_title = "Anlage bearbeiten" if is_edit else "Neue Anlage"
    action = "/assets/update" if is_edit else "/assets/add"

    # Pre-fill values
    v = {
        'name': _html.escape(str(asset[2] or '')) if asset else '',
        'description': _html.escape(str(asset[3] or '')) if asset else '',
        'cat': asset[4] if asset else '',
        'coa': asset[5] if asset else '',
        'purchase_date': _html.escape(str(asset[6] or ''), quote=True) if asset else '',
        'purchase_price': _input_amount(asset[7]) if asset and asset[7] is not None else '',
        'useful_life': _html.escape(str(asset[8] if asset[8] is not None else ''), quote=True) if asset else '',
        'method': 'degressive' if asset and asset[9] != 'linear' else 'linear',      # so rechnet auch der Plan
        'serial': _html.escape(str(asset[10] or '')) if asset else '',
        'location': _html.escape(str(asset[11] or '')) if asset else '',
        'supplier': asset[12] if asset else '',
        'document': asset[13] if asset else '',
        'booking': asset[14] if asset else '',
        'notes': _html.escape(str(asset[18] or '')) if asset else '',
        'status': asset[17] if asset else 'active',
        'parent_id': asset[19] if asset else (parent_asset[0] if parent_asset else ''),
    }

    s = '<div class="rectRounded">'
    s += f'<h2>{page_title}</h2>'

    if parent_asset:
        s += f'<p>🔗 Erweiterung von: <strong>{_html.escape(str(parent_asset[2] or ""))}</strong></p>'
        s += f'<p class="hint">{EXTENSION_FORM_HINT}</p>'

    # Eine Erweiterung, die zur Hauptanlage zählt, rechnet mit deren Nutzungsdauer, Methode und Satz: Ihr Formular fragt nicht danach und zeigt keine eigene Vorschau
    counting = db.counts_toward_parent(asset_id) if is_edit else parent_asset is not None and plannable(parent_asset[6], to_minor(parent_asset[7] or 0), parent_asset[8])
    basis = asset or parent_asset if counting else asset
    rate_bp = degressive_rate(basis[ASSET_RATE]) if basis and basis[9] != 'linear' else None

    s += f'<form method="POST" action="{action}" id="asset_form" data-once>'
    s += f'<input type="hidden" name="asset_id" value="{_esc(asset_id)}">{masks.state_field(state)}' if is_edit else masks.id_field()
    s += f'<input type="hidden" name="parent_id" value="{_esc(v["parent_id"])}">'

    # Die Kategorie belegt Nutzungsdauer und Methode vor ('both': degressiv, wo es für den Kauf möglich ist). Die Nutzungsdauer ist eine Zahl; steht in der
    # Datenbank etwas anderes (SQL-Konsole, Sicherung), geht es als Text durch script_json und bleibt Daten.
    cat_data = {}
    for c in categories:
        years = c[2] if c[2] is None or isinstance(c[2], (int, float)) else str(c[2])
        cat_data[str(c[0])] = {'years': years, 'method': c[3] if c[3] in ('degressive', 'both') else 'linear'}
    cat_json = script_json(cat_data)

    cat_options = '<option value="">-- keine Kategorie --</option>'
    for c in categories:
        sel = 'selected' if str(v['cat']) == str(c[0]) else ''
        cat_options += f'<option value="{_esc(c[0])}" {sel}>{_esc(c[1])} ({_esc(c[2])} J., {_method_label(c[3])})</option>'

    coa_options = '<option value="">-- keines --</option>'
    for c in coa_rows:
        sel = 'selected' if str(v['coa']) == str(c[0]) else ''
        if not (c[7] if len(c) > 7 else 1) and not sel:
            continue
        coa_options += f'<option value="{_esc(c[0])}" {sel}>{_esc(c[2])} {_esc(c[3])}</option>'

    supplier_options = '<option value="">-- keiner --</option>'
    for c in filter(None, suppliers.values()):
        sel = 'selected' if str(v['supplier']) == str(c[0]) else ''
        supplier_options += f'<option value="{_esc(c[0])}" {sel}>{_esc(c[3] or c[4])}</option>'

    doc_options = '<option value="">-- kein Beleg --</option>'
    for d in documents:
        sel = 'selected' if str(v['document']) == str(d[0]) else ''
        doc_options += f'<option value="{_esc(d[0])}" {sel}>{_esc(d[1])} – {_esc(d[2])}</option>'

    price_step = '0.01' if not asset or to_minor(asset[7] or 0) % 100 == 0 else 'any'          # ein genauerer Preis (Import) bleibt speicherbar
    if counting:
        life = max(1, min(100, int(basis[8] or 1)))
        method, rate = ('linear', '') if rate_bp is None else ('degressive', rate_text(rate_bp))
        depreciation = ''
        s += (f'<input type="hidden" name="useful_life_years" value="{life}"><input type="hidden" name="depreciation_method" value="{method}">'
              f'<input type="hidden" name="degressive_rate" value="{rate}">')
    else:
        note, warns = rate_note(asset[6], asset[8], rate_bp) if asset else rate_note('', None, None)
        depreciation = f'''
        <tr><td>Nutzungsdauer (Jahre):*</td>
            <td><input type="number" name="useful_life_years" id="useful_life" value="{v['useful_life']}"
                min="1" max="100" required onchange="updatePreview()"></td></tr>
        <tr><td>AfA-Methode:*</td>
            <td><select name="depreciation_method" id="depr_method" onchange="this.dataset.both = ''; updatePreview()">
                <option value="linear"{' selected' if rate_bp is None else ''}>Linear</option>
                <option value="degressive"{'' if rate_bp is None else ' selected'}>Degressiv</option>
            </select></td></tr>
        <tr id="degressive_row"{' hidden' if rate_bp is None else ''}><td>Satz im Jahr (%):*</td>
            <td><input type="text" name="degressive_rate" id="degressive_rate" value="{'' if rate_bp is None else rate_text(rate_bp)}"
                inputmode="decimal" required{' disabled' if rate_bp is None else ''} onchange="updatePreview()">
                <span id="degressive_note" class="{'warnColor' if warns else 'muted'}">{note}</span></td></tr>'''

    s += f'''
    <table class="form-table">
        <tr><td>Bezeichnung:*</td>
            <td><input type="text" name="name" value="{v['name']}" required></td></tr>
        <tr><td>Beschreibung:</td>
            <td><input type="text" name="description" value="{v['description']}"></td></tr>
        <tr><td>AfA-Kategorie:</td>
            <td><select name="asset_category_id" id="cat_select" onchange="prefillFromCategory()">{cat_options}</select></td></tr>
        <tr><td>SKR-Konto (Anlage):</td>
            <td><select name="coa_id">{coa_options}</select></td></tr>
        <tr><td>Anschaffungsdatum:*</td>
            <td><input type="date" name="purchase_date" value="{v['purchase_date']}" required onchange="updatePreview()"></td></tr>
        <tr><td>Anschaffungskosten (netto €):*</td>
            <td><input type="number" name="purchase_price" id="purchase_price" value="{v['purchase_price']}"
                min="0" step="{price_step}" required onchange="updatePreview()">
                {'' if counting else '<span class="muted"> ≤ 800 € → GWG-Sofortabschreibung</span>'}</td></tr>{depreciation}
        <tr><td>Seriennummer:</td>
            <td><input type="text" name="serial_number" value="{v['serial']}"></td></tr>
        <tr><td>Standort:</td>
            <td><input type="text" name="location" value="{v['location']}"></td></tr>
        <tr><td>Lieferant:</td>
            <td><select name="supplier_id">{supplier_options}</select></td></tr>
        <tr><td>Beleg (Eingangsrechnung):</td>
            <td><select name="document_id">{doc_options}</select></td></tr>
        <tr><td>Notizen:</td>
            <td><textarea name="notes" rows="3">{v['notes']}</textarea></td></tr>
    '''

    if is_edit:
        status_opts = ''
        for val, label in [('active', 'Aktiv'), ('sold', 'Verkauft'), ('scrapped', 'Abgang')]:
            sel = 'selected' if v['status'] == val else ''
            status_opts += f'<option value="{val}" {sel}>{label}</option>'
        s += f'<tr><td>Status:</td><td><select name="status" onchange="updatePreview()">{status_opts}</select></td></tr>'

    s += f'''
        <tr><td></td><td>
            <input type="submit" value="{'Anlage aktualisieren' if is_edit else 'Anlage anlegen'}"
                class="coloredButton btn-sm bg-indigo">
            <button type="button" onclick="window.location.href='/assets'" class="coloredButton btn-sm bg-gray">← Abbrechen</button>
        </td></tr>
    </table>
    </form>
    </div>
    '''

    if not counting:
        s += f'''
    <div id="afa_preview" class="rectRounded" style="display:none;">
        <h3>AfA-Vorschau</h3>
        {'<p class="hint">So wäre der AfA-Plan nach dem Speichern.</p>' if is_edit else ''}
        {PLAN_TABLE}
            <thead><tr><th>Jahr</th><th class="num planWide">AK/Buchwert</th><th class="num">AfA</th><th class="num">Restbuchwert</th><th>Methode</th></tr></thead>
            <tbody id="afa_table"></tbody>
        </table></div>
    </div>'''

    # Den Plan rechnet der Server (``GET /assets/plan``). Das Skript läuft beim Öffnen über den Stift noch einmal: oben nur ``var`` und ``function``, nie ``const`` oder ``let``
    s += f'''
    <script>
        var assetCategories = {cat_json};
        var assetPlanRequest = assetPlanRequest || 0;           // nur die jüngste Antwort gilt

        function prefillFromCategory() {{
            const form = document.getElementById('asset_form').elements, category = assetCategories[form['asset_category_id'].value];
            if (!category || !document.getElementById('afa_preview')) return;
            form['useful_life_years'].value = category.years;
            form['depreciation_method'].value = category.method === 'linear' ? 'linear' : 'degressive';
            form['depreciation_method'].dataset.both = category.method === 'both' ? '1' : '';
            updatePreview();
        }}

        function updatePreview() {{
            const form = document.getElementById('asset_form').elements, box = document.getElementById('afa_preview');
            if (!box) return;                                    // die AfA einer Erweiterung steckt im Plan der Hauptanlage
            const method = form['depreciation_method'], rate = form['degressive_rate'], linear = method.value === 'linear';
            document.getElementById('degressive_row').hidden = rate.disabled = linear;
            // Ein Satz, den der Nutzer eingetragen hat oder der gespeichert ist, bleibt. Der vorgeschlagene gehört zu den alten Angaben: Er ist weg, bis die Antwort den neuen bringt
            const own = rate.value !== (rate.dataset.proposed || '') ? rate.value : '';
            if (!own) rate.value = rate.dataset.proposed = '';
            const turn = ++assetPlanRequest;
            fetch('/assets/plan?' + new URLSearchParams({{asset: '{int(asset_id) if is_edit else ''}', price: form['purchase_price'].value, date: form['purchase_date'].value,
                    years: form['useful_life_years'].value, method: method.value, rate: own, status: form['status'] ? form['status'].value : ''}})).then(r => r.json()).then(answer => {{
                if (turn !== assetPlanRequest) return;
                if (!answer.success) throw new Error(answer.error);
                if (method.dataset.both && answer.possible === linear) {{      // die Kategorie erlaubt beides: degressiv nur, wo es möglich ist
                    method.value = linear ? 'degressive' : 'linear';
                    updatePreview();
                    return;
                }}
                if (!own && !rate.value) rate.value = rate.dataset.proposed = answer.rate;
                const note = document.getElementById('degressive_note');
                note.textContent = answer.note;
                note.className = answer.warn ? 'warnColor' : 'muted';
                document.getElementById('afa_table').replaceChildren(...answer.rows.map(row => {{
                    const line = document.createElement('tr');
                    line.append(...row.map((text, column) => {{
                        const cell = document.createElement('td');
                        cell.textContent = text;
                        if (column > 0 && column < 4) cell.className = column === 1 ? 'num planWide' : 'num';
                        return cell;
                    }}));
                    return line;
                }}));
                box.style.display = answer.rows.length ? 'block' : 'none';
            }}).catch(() => {{ if (turn === assetPlanRequest) box.style.display = 'none'; }});
        }}
    </script>
    '''

    return s


# ─── PageAssetCategories ──────────────────────────────────────────────────────

def PageAssetCategories(db: Database, edit_category_id=None, err=None):
    """AfA-Kategorien (Stammdaten): Übersicht links, Inline-Formular rechts.

    Bearbeiten lädt die Kategorie ins rechte Formular (wie PageArticles);
    ohne edit_category_id ist es ein leeres 'Neue Kategorie'-Formular.
    ``err``: Klartext, warum eine Aktion abgelehnt wurde (z. B. eine Kategorie, die Anlagen verwenden, lässt sich nicht
    löschen); er kommt aus der Adresse und erscheint nur als Meldung am Seitenrand (``appMsg``).
    """
    categories = db.fetch_asset_categories()
    coa_rows = db.fetch_chart_of_accounts()
    coa_map = {str(c[0]): _esc(f"{c[2]} {c[3]}") for c in coa_rows}     # maskiert: steht so in der Tabelle

    # AssetCategories (SELECT *): [0]ID [1]Name [2]UsefulLifeYears
    #                             [3]DepreciationMethod [4]COA_ID [5]Notes
    edit_cat = db.get_asset_category_by_id(edit_category_id) if edit_category_id else None

    s = Header1('masterdata')
    submenu = '<a href="/masterdata">Stammdaten</a> → <span class="activePage">📂 AfA-Kategorien</span>'
    s += Header2(submenu)
    s += Header3()

    # Formular-Werte (Bearbeiten oder Neu)
    form_title = "Kategorie bearbeiten" if edit_cat else "Neue Kategorie"
    # Name, Jahre und Notizen stammen aus der Datenbank und stehen als Attributwert im Formular
    ec_name   = _esc(edit_cat[1]) if edit_cat else ''
    ec_years  = _esc(edit_cat[2]) if edit_cat else ''
    ec_method = edit_cat[3] if edit_cat else 'linear'
    ec_coa    = edit_cat[4] if edit_cat else ''
    ec_notes  = _esc(edit_cat[5]) if edit_cat else ''

    method_opts = ''
    for val, label in [('linear', 'Linear'), ('degressive', 'Degressiv'), ('both', 'Linear oder Degressiv')]:
        sel = 'selected' if ec_method == val else ''
        method_opts += f'<option value="{val}" {sel}>{label}</option>'

    coa_options = '<option value="">-- keines --</option>'
    for c in coa_rows:
        sel = 'selected' if ec_coa and str(ec_coa) == str(c[0]) else ''
        if not (c[7] if len(c) > 7 else 1) and not sel:
            continue
        coa_options += f'<option value="{_esc(c[0])}" {sel}>{_esc(c[2])} {_esc(c[3])}</option>'

    id_row = (f'<input type="hidden" name="category_id" value="{_esc(edit_cat[0])}">'
              if edit_cat else '')

    if edit_cat:
        action_buttons = (
            '<input type="submit" value="Aktualisieren" class="coloredButton btn-sm bg-green">'
            '<button type="button" onclick="window.location.href=\'/asset_categories\'" class="coloredButton btn-sm bg-gray">← Abbrechen</button>'
        )
    else:
        action_buttons = ('<input type="submit" value="Kategorie hinzufügen" '
                          'formaction="/asset_categories/add" class="coloredButton btn-sm bg-green">')

    s += f'''
    <div class="grid2Cols gridMain">
    <div class="gridRightCol" style="order:2">
        <div class="rectRounded">
        <h2>{form_title}</h2>
        <form method="POST" action="/asset_categories/update" data-once>
            {id_row or masks.id_field()}
            <table class="form-table">
                <tr><td>Bezeichnung:*</td><td><input type="text" name="name" value="{ec_name}" required></td></tr>
                <tr><td>Nutzungsdauer (Jahre):*</td><td><input type="number" name="useful_life_years" value="{ec_years}" min="1" max="50" required></td></tr>
                <tr><td>AfA-Methode:*</td><td><select name="depreciation_method">{method_opts}</select></td></tr>
                <tr><td>SKR-Standardkonto:</td><td><select name="coa_id">{coa_options}</select></td></tr>
                <tr><td>Notizen:</td><td><input type="text" name="notes" value="{ec_notes}"></td></tr>
                <tr><td></td><td>{action_buttons}</td></tr>
            </table>
        </form>
        </div>
    </div>
    <div class="gridLeftCol" style="order:1">
        <table>
            <tr><th>ID</th><th>Bezeichnung</th><th>Jahre</th><th>Methode</th><th>SKR-Konto</th><th>Notizen</th><th>Aktionen</th></tr>
    '''
    for c in categories:
        coa_label = coa_map.get(str(c[4]), '–') if c[4] else '–'
        # In den Adressen innerhalb des onclick steht die ID prozentkodiert (ein nur
        # HTML-maskiertes Hochkomma löst der Browser dort wieder auf)
        cat_url = quote(str(c[0]), safe='')
        s += f'''<tr>
            <td>{_esc(c[0])}</td>
            <td>{_esc(c[1])}</td>
            <td style="text-align:center;">{_esc(c[2])}</td>
            <td>{_method_label(c[3])}</td>
            <td>{coa_label}</td>
            <td class="muted">{_esc(c[5])}</td>
            <td>
                <a href="javascript:void(0)" onclick="openEditForm('/asset_categories/edit?id={cat_url}')" class="action-icon" title="Bearbeiten">&#9998;</a>
                <a href="javascript:void(0);" class="action-icon delete-icon" title="Löschen"
                   onclick="appConfirmPost('/asset_categories/delete?id={cat_url}', 'Kategorie wirklich löschen?')">&#128465;</a>
            </td>
        </tr>'''

    s += '</table>'
    s += '</div><!-- Ende gridLeftCol --></div><!-- Ende grid2Cols -->'
    s += '''
    <script>
        function openEditForm(url) {
            fetch(url)
                .then(r => {
                    if (!r.ok) throw new Error('status ' + r.status);
                    return r.text();
                })
                .then(html => {
                    const doc = new DOMParser().parseFromString(html, 'text/html');
                    const newForm = doc.querySelector('.gridRightCol');
                    const curForm = document.querySelector('.gridRightCol');
                    if (newForm && curForm) {
                        curForm.innerHTML = newForm.innerHTML;
                        curForm.querySelectorAll('script').forEach(s => {
                            const ns = document.createElement('script');
                            ns.textContent = s.textContent;
                            s.replaceWith(ns);
                        });
                        appOpened(url);
                    } else {
                        window.location.href = url;
                    }
                })
                .catch(() => { window.location.href = url; });
        }
    </script>
    '''
    if err:
        s += ('<script>document.addEventListener("DOMContentLoaded",function(){'
              'appMsg(' + script_json(err) + ',"error");});</script>')
    s += Footer()
    return s


def PageAssetCategoryEdit(db: Database, category_id: int):
    """Thin-Wrapper – Inline-Bearbeiten in der kombinierten Kategorie-Seite."""
    return PageAssetCategories(db, edit_category_id=category_id)
