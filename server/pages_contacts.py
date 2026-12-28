# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Contacts management pages (Stammdaten/Kontakte)
Option C – normalized structure:
  Contacts         – base: ID, ContactType, EntityType, DisplayName, CustomerNumber, Email, Phone, Notes, Logo
  ContactAddresses – 1:n  (AddressType='main' for primary address)
  CompanyDetails   – 1:1  for EntityType='company'
  PersonDetails    – 1:1  for EntityType='person'
"""
import html as _html
import demo
from db import Database
from db.contacts import VAT_METHOD_LABELS, vat_method
from db.countries import COUNTRIES
from export.pdf_core import LOGO_CONTENT_TYPES
from money import fmt_eur
from . import masks
from .handlers import LOGO_DEMO_REFUSED


def Header1(active_page=None):
    from server.pages import Header1 as _H
    return _H(active_page)

def Header2(content=""):
    from server.pages import Header2 as _H
    return _H(content)

def Header3(content=""):
    from server.pages import Header3 as _H
    return _H(content)

def Footer():
    from server.pages import Footer as _F
    return _F()


# ── Constants ────────────────────────────────────────────────────────────────

CONTACT_TYPES = [
    ('own',              '⭐ Eigen'),
    ('customer',         'Kunde'),
    ('supplier',         'Lieferant'),
    ('prospect',         'Interessent'),
    ('employee',         'Mitarbeiter'),
    ('freelancer',       'Freelancer'),
    ('partner',          'Partner'),
    ('service_provider', 'Dienstleister'),
    ('authority',        'Behörde'),
    ('bank',             'Bank'),
    ('insurance',        'Versicherung'),
    ('other',            'Sonstiges'),
]

PERSON_ROLES = [
    ('invoice_recipient', 'Rechnungsempfänger'),
    ('orderer',           'Besteller'),
    ('technical',         'Techn. Ansprechpartner'),
    ('purchasing',        'Einkauf'),
    ('accounting',        'Buchhaltung'),
    ('data_protection',   'Datenschutzbeauftragter'),
    ('contract',          'Vertragsverantwortlicher'),
]

LEGAL_FORMS = [
    '', 'GmbH', 'AG', 'UG (haftungsbeschränkt)', 'GbR', 'OHG', 'KG', 'KGaA',
    'e.K.', 'e.V.', 'Freiberufler', 'Einzelunternehmen', 'Sonstiges',
]

#: Diese Länder stehen in der Auswahl oben, alle anderen darunter nach dem Namen
FIRST_COUNTRIES = ('DE', 'AT', 'CH')


ENTITY_TYPES = ('company', 'person')

#: Fester Hinweis unter der Auswahl der Besteuerungsart (Formular eines eigenen Kontakts und Ersteinrichtung). Keine
#: Steuerberatung: Er sagt nur, was die App tut und was nicht.
VAT_METHOD_HINT = ('Die App bucht Erlös und Umsatzsteuer einer Rechnung mit dem Zahlungseingang – so, wie es der '
                   'Ist-Versteuerung entspricht. Bei Soll-Versteuerung entsteht die Umsatzsteuer schon mit der Leistung; '
                   'das bildet die App noch nicht ab. Die Angabe ändert keine Buchung.')


def _entity_type(value, default='company'):
    """Art des Kontakts nur aus der Positivliste (``?entity=`` kommt aus der Adresse, ``EntityType``
    aus der Datenbank): alles andere ergibt die Vorgabe. Der Wert steht in einem Attribut und in
    einer JavaScript-Zeichenkette."""
    return value if value in ENTITY_TYPES else default


# ── Helper: option builders ───────────────────────────────────────────────────

def _checkbox_grid(items, name, active_keys, wide=False):
    """Kontrollkästchen aus ``(Schlüssel, Text)`` in einem Raster mit so vielen Spalten, wie in die Maske passen. Ein gespeicherter Schlüssel, den die Liste nicht kennt, steht angehakt dahinter –
    sonst ginge er beim nächsten Speichern still verloren.
    ``wide=True``: breitere Spalten (``.check-grid-wide``) für längere Texte.
    """
    css_class = 'check-grid-wide' if wide else 'check-grid'
    known = dict(items)
    labels = []
    for key, label in [*items, *((key, key) for key in active_keys if key not in known)]:
        chk = 'checked' if key in active_keys else ''
        labels.append(f'<label><input type="checkbox" name="{name}" value="{_html.escape(key, quote=True)}" {chk}> {_html.escape(label, quote=True)}</label>')
    return f'<div class="{css_class}">{"".join(labels)}</div>'

def _options(choices, current):
    """Die Optionen einer Auswahl aus ``(Wert, Text)``. Ein gespeicherter Wert, den sie nicht kennt (Import, SQL-Konsole), steht als eigene gewählte da:
    Sonst setzte „öffnen und speichern“ still den ersten der Liste."""
    current = str(current)
    if current not in dict(choices):
        choices = [(current, current), *choices]
    return ''.join(f'<option value="{_html.escape(value, quote=True)}"{" selected" if value == current else ""}>{_html.escape(text, quote=True)}</option>'
                   for value, text in choices)

def _country_opts(current):
    codes = [*FIRST_COUNTRIES, *(code for code in COUNTRIES if code not in FIRST_COUNTRIES)]
    return _options([(code, f'{COUNTRIES[code]} ({code})') for code in codes], current)

def _legal_form_opts(current):
    return _options([(form, form or '– keine –') for form in LEGAL_FORMS], current)

def _sal_opts(current):
    return _options([(form, form or '–') for form in ('', 'Herr', 'Frau', 'Divers')], current)

def _vat_method_opts(current):
    """Optionen der Besteuerungsart: nicht festgelegt, Ist-, Soll-Versteuerung. ``current`` ist der streng gelesene
    gespeicherte Wert (``'ist'``, ``'soll'`` oder ``None``)."""
    options = (('', 'nicht festgelegt'), *VAT_METHOD_LABELS.items())
    return _options(options, current or '')


# ── Helper: shared logo-picker JS ─────────────────────────────────────────────

_LOGO_JS = r'''
        // Promise des laufenden Logo-Uploads (null wenn keiner läuft)
        // var statt let: das Formular wird beim Edit per AJAX neu eingefügt und
        // dieses Script im selben globalen Kontext erneut ausgefuehrt – let/const
        // wuerfen dann "already declared" und legten Datei-Picker + Kuerzel lahm.
        var _logoUploadPromise = null;

        function updateLogoPath(input, inputId, previewId) {
            if (!input.files || !input.files[0]) return;
            const file = input.files[0];
            const field = document.getElementById(inputId);
            // Vorschau aus dem lokalen File (zeigt sofort, dass es geklappt hat)
            const reader = new FileReader();
            reader.onload = function(e) {
                document.getElementById(previewId).innerHTML =
                    '<img src="' + e.target.result + '" class="logo-preview">';
            };
            reader.readAsDataURL(file);
            // Browser geben den echten Pfad nicht preis → Datei hochladen und den
            // serverseitig gespeicherten Pfad ins Feld übernehmen. Während des Uploads
            // den Speichern-Button sperren (verhindert leeres Speichern).
            const saveBtn = document.querySelector('button[type="submit"][form="contact_form"]');
            if (saveBtn) saveBtn.disabled = true;
            const fd = new FormData();
            fd.append('logofile', file);
            // Lehnt der Server ab, während der Browser noch sendet, kommt seine Antwort nicht an: Die Kennung im Kopf lässt den Satz
            // seiner Ablehnung nachfragen (appUploadReason). Ohne Satz bleibt es bei der Meldung des Browsers. Speichern und
            // _logoUploadPromise sind erst nach der Nachfrage wieder frei (finally).
            const attempt = appUploadAttempt();
            _logoUploadPromise = fetch('/masterdata/contacts/upload-logo', {method: 'POST', headers: {'X-Upload-Attempt': attempt}, body: fd})
                .then(r => r.json())
                .then(d => {
                    if (d.success) {
                        if (field) field.value = d.path;
                    } else {
                        alert('Logo-Upload fehlgeschlagen: ' + (d.error || 'Unbekannter Fehler'));
                    }
                })
                .catch(err => appUploadReason(attempt).then(reason => alert('Logo-Upload fehlgeschlagen: ' + (reason || err))))
                .finally(() => { if (saveBtn) saveBtn.disabled = false; _logoUploadPromise = null; });
        }

        // Datei-Input verdrahten (robuster als Inline-onchange) + Submit-Guard.
        (function() {
            const fi = document.getElementById('logo_file_input');
            if (fi) fi.addEventListener('change', function() {
                updateLogoPath(this, 'field_logo', 'logo_preview_div');
            });
            const form = document.getElementById('contact_form');
            if (form) form.addEventListener('submit', function(ev) {
                if (_logoUploadPromise) {
                    ev.preventDefault();
                    _logoUploadPromise.then(function() { appSubmit(form); });
                }
            });
        })();
'''


# ── Helper: shared contact form ───────────────────────────────────────────────

def _contact_form(db: Database, form_action: str, entity_type: str = 'company',
                  c=None, extra_hidden: str = '') -> str:
    """Build the HTML form for creating or editing a contact.

    c  – sqlite3.Row from fetch_contacts (column order defined in db.py), or None.
    Columns used by index:
      0=id, 1=contact_type, 2=customer_number, 3=display_name, 4=company_name,
      5=street, 6=postal_code, 7=city, 8=country, 9=email, 10=phone, 11=tax_id,
      12=notes, 13=logo, 14=buyer_route_id, 15=entity_type, 16=display_name_manual,
      17=legal_form, 18=salutation, 19=title, 20=first_name, 21=last_name,
      22=date_of_birth, 23=company_contact_id, 24=company_name_free, 25=address_line1,
      26=abbreviation, 27=type_keys, 28=job_title, 29=department,
      30=is_primary_contact, 31=role_keys, 32=datev_consultant_no, 33=datev_client_no,
      34=vat_method
    """

    entity_type = _entity_type(entity_type)

    def g(idx, default=''):
        if c is None:
            return default
        try:
            v = c[idx]
            return v if v is not None else default
        except (IndexError, TypeError):
            return default

    contact_id_val      = g(0,  '')
    contact_type        = g(1,  'customer')
    customer_number     = g(2,  '')
    display_name_val    = g(16, '')   # manually set override (index 16)
    abbreviation        = g(26, '')
    type_keys_str       = g(27, '')
    job_title           = g(28, '')
    department          = g(29, '')
    is_primary_contact  = g(30, 0)
    role_keys_str       = g(31, '')

    # Parse comma-separated keys from DB
    active_type_keys = [t.strip() for t in type_keys_str.split(',') if t.strip()]
    # 'own' steht in der Spalte ContactType (kein Link) → zusätzlich vorhaken.
    if contact_type == 'own' and 'own' not in active_type_keys:
        active_type_keys.append('own')
    if not active_type_keys:
        active_type_keys = [contact_type]
    active_role_keys = [r.strip() for r in role_keys_str.split(',') if r.strip()]
    email            = g(9,  '')
    website          = g(35, '')
    phone            = g(10, '')
    notes            = g(12, '')
    logo             = g(13, '')
    # address
    address_line1    = g(25, '')
    street           = g(5,  '')
    postal_code      = g(6,  '')
    city             = g(7,  '')
    country          = g(8,  'DE')
    # company
    company_name     = g(4,  '')
    legal_form       = g(17, '')
    tax_id           = g(11, '')
    buyer_route_id   = g(14, '')
    datev_consultant_no = g(32, '')
    datev_client_no     = g(33, '')
    # person
    salutation       = g(18, '')
    title_val        = g(19, '')
    first_name       = g(20, '')
    last_name        = g(21, '')
    date_of_birth    = g(22, '')
    company_contact_id = g(23, '')
    company_name_free  = g(24, '')

    # XSS-Schutz: freie Texteingaben vor dem Einsetzen in HTML escapen.
    # Felder, die Auswahl-Helfer speisen (legal_form, country, salutation) oder
    # IDs/Flags sind, bleiben bewusst roh, damit Options-Matching/Logik stimmt.
    _esc = _html.escape
    contact_id_val    = _esc(str(contact_id_val))
    date_of_birth     = _esc(str(date_of_birth))
    customer_number   = _esc(str(customer_number))
    display_name_val  = _esc(str(display_name_val))
    abbreviation      = _esc(str(abbreviation))
    email             = _esc(str(email))
    website           = _esc(str(website))
    phone             = _esc(str(phone))
    notes             = _esc(str(notes))
    address_line1     = _esc(str(address_line1))
    street            = _esc(str(street))
    postal_code       = _esc(str(postal_code))
    city              = _esc(str(city))
    company_name      = _esc(str(company_name))
    tax_id            = _esc(str(tax_id))
    buyer_route_id    = _esc(str(buyer_route_id))
    datev_consultant_no = _esc(str(datev_consultant_no), quote=True)
    datev_client_no     = _esc(str(datev_client_no), quote=True)
    title_val         = _esc(str(title_val))
    first_name        = _esc(str(first_name))
    last_name         = _esc(str(last_name))
    job_title         = _esc(str(job_title))
    department        = _esc(str(department))
    company_name_free = _esc(str(company_name_free))

    entity_label = "🏢 Unternehmen" if entity_type == 'company' else "👤 Person"

    # Alt-entity switch (only for new contact forms)
    if not extra_hidden:
        alt       = 'person' if entity_type == 'company' else 'company'
        alt_label = '👤 Als Person anlegen' if entity_type == 'company' else '🏢 Als Unternehmen anlegen'
        alt_link  = f'/masterdata/contacts/new?entity={alt}'
        alt_switch = f'&nbsp; <a href="{alt_link}" style="font-size:0.85em;color:#666;">{alt_label}</a>'
    else:
        alt_switch = ''

    # Companies dropdown for person-company link
    companies    = db.fetch_contacts(entity_type='company')
    company_opts = '<option value="">– keine Firma verknüpft –</option>'
    for comp in companies:
        comp_id   = comp[0]
        comp_name = _html.escape(comp[3]) if comp[3] else f'ID {comp[0]}'
        sel = 'selected' if str(comp_id) == str(company_contact_id) else ''
        company_opts += f'<option value="{comp_id}" {sel}>{comp_name}</option>'

    from server.pages import logo_url, logo_on_server
    if logo and logo_on_server(logo) is False:
        # Statt eines kaputten Bildes sagen, was los ist: der Pfad zeigt auf
        # keine Datei dieses Servers (typisch: Pfad vom eigenen PC eingetippt)
        logo_preview = ('<small class="warnColor">⚠ Diese Datei liegt nicht auf dem Server. '
                        'Bitte über „Datei wählen“ hochladen – das Bild wird dann im '
                        'Datenverzeichnis abgelegt.</small>')
    elif logo:
        logo_preview = f'<img src="{_esc(logo_url(logo))}" class="logo-preview">'
    else:
        logo_preview = ''
    logo = _esc(str(logo))

    if demo.is_active():
        # Im Demo-Modus nimmt der Server keine Datei eines Besuchers an (``POST /masterdata/contacts/upload-logo`` ist 403): statt der Dateiauswahl steht der Satz
        logo_picker = f'<small class="muted">{_esc(LOGO_DEMO_REFUSED, quote=True)}</small>'
    else:
        logo_picker = ('<button type="button"\n'
                       '                        onclick="document.getElementById(\'logo_file_input\').click()">Datei wählen</button>\n'
                       '                <input type="file" id="logo_file_input" accept="' + ','.join(LOGO_CONTENT_TYPES) + '" style="display:none">')

    # Fachliche Rollen (nur für Personen) – muss vor entity_section stehen (wird darin referenziert)
    if entity_type == 'person':
        roles_grid = _checkbox_grid(PERSON_ROLES, 'role_keys', active_role_keys, wide=True)
        roles_section = f'''
        <tr><th colspan="2">🎯 Fachliche Rollen</th></tr>
        <tr><td colspan="2" style="padding:6px 8px;">{roles_grid}</td></tr>'''
    else:
        roles_section = ''

    # Berater- und Mandantennummer für den Vorlauf des DATEV-Stapels: nur im Formular eines eigenen Kontakts
    datev_section = ''
    if contact_type == 'own':
        datev_section = f'''
        <tr><td>DATEV-Beraternummer:</td>
            <td><input type="text" name="datev_consultant_no" value="{datev_consultant_no}" inputmode="numeric"
                       pattern="[1-9][0-9]{{3,6}}" maxlength="7" placeholder="1001–9999999">
                <small class="muted">Vorlauf des DATEV-Stapels</small></td></tr>
        <tr><td>DATEV-Mandantennummer:</td>
            <td><input type="text" name="datev_client_no" value="{datev_client_no}" inputmode="numeric"
                       pattern="[1-9][0-9]{{0,4}}" maxlength="5" placeholder="1–99999"></td></tr>'''

    # Besteuerungsart der Umsatzsteuer: nur ein eigener Kontakt (Firma wie Person) trägt sie, deshalb in beiden Sektionen der
    # Entität eingehängt. Die Zeile steht immer im Formular, damit sie erscheint, sobald der Typ „Eigen“ gewählt wird; bei jedem
    # anderen Typ ist sie versteckt und die Auswahl deaktiviert (ein deaktiviertes Feld geht nicht mit: der Handler lässt die
    # Angabe dann, wie sie ist). Der gespeicherte Wert wird streng gelesen: alles außer 'ist'/'soll' zeigt „nicht festgelegt“.
    vat_own = contact_type == 'own'
    vat_hidden = '' if vat_own else ' hidden'
    vat_disabled = '' if vat_own else ' disabled'
    vat_section = f'''
        <tr id="vat_method_row"{vat_hidden}><td>Besteuerungsart (Umsatzsteuer):</td>
            <td><select name="vat_method"{vat_disabled}>{_vat_method_opts(vat_method(g(34, None)) if vat_own else None)}</select>
                <small class="muted">{_esc(VAT_METHOD_HINT, quote=True)}</small></td></tr>'''

    # Steuernummer oder USt-IdNr.: Auch eine Person kann Unternehmer sein, als Kunde wie als eigener Kontakt
    linked = '' if entity_type == 'company' else '<small class="muted">Ist eine Firma verknüpft, steht auf Belegen deren Name und Nummer.</small>'
    tax_row = f'''<tr><td>USt-IdNr / Steuer-Nr:</td>
            <td><input type="text" name="tax_id" value="{tax_id}" placeholder="z.B. DE123456789">{linked}</td></tr>'''

    # Nur die zur Entität passende Sektion rendern (Handler verträgt fehlende Felder)
    if entity_type == 'company':
        entity_section = f'''
        <tr><th colspan="2">🏢 Unternehmen</th></tr>
        <tr><td>Firmenname: *</td>
            <td><input type="text" name="company_name" id="field_company_name" value="{company_name}"></td></tr>
        <tr><td>Rechtsform:</td>
            <td><select name="legal_form">{_legal_form_opts(legal_form)}</select></td></tr>
        {tax_row}
        <tr><td>Leitweg-ID (B2G):</td>
            <td><input type="text" name="buyer_route_id" value="{buyer_route_id}" placeholder="z.B. 991-ABCDE-12">
                <small class="muted">Nur für öffentliche Auftraggeber (XRechnung B2G)</small></td></tr>
        {datev_section}
        {vat_section}
        '''
    else:
        entity_section = f'''
        <tr><th colspan="2">👤 Person</th></tr>
        <tr><td>Anrede:</td>
            <td><select name="salutation">{_sal_opts(salutation)}</select></td></tr>
        <tr><td>Titel:</td>
            <td><input type="text" name="title" value="{title_val}" placeholder="z.B. Dr., Prof."></td></tr>
        <tr><td>Vorname:</td>
            <td><input type="text" name="first_name" id="field_first_name" value="{first_name}"></td></tr>
        <tr><td>Nachname: *</td>
            <td><input type="text" name="last_name" id="field_last_name" value="{last_name}"></td></tr>
        <tr><td>Geburtsdatum:</td>
            <td><input type="date" name="date_of_birth" value="{date_of_birth}"></td></tr>
        <tr><td>Position / Jobtitel:</td>
            <td><input type="text" name="job_title" value="{job_title}" placeholder="z.B. CEO, Leiter Einkauf"></td></tr>
        <tr><td>Abteilung:</td>
            <td><input type="text" name="department" value="{department}" placeholder="z.B. Buchhaltung, Vertrieb"></td></tr>
        <tr><td>Primärkontakt:</td>
            <td><label><input type="checkbox" name="is_primary_contact" value="1"
                {'checked' if is_primary_contact else ''}>
                Hauptansprechpartner dieser Firma</label></td></tr>
        <tr><td>Zugehörige Firma:</td>
            <td><select name="company_contact_id">{company_opts}</select>
                <small class="muted">Oder Freitext, falls Firma nicht in der DB:</small>
                <input type="text" name="company_name_free" value="{company_name_free}" placeholder="Firmenname (Freitext)"></td></tr>
        {tax_row}
        {datev_section}
        {vat_section}
        {roles_section}
        '''

    # Kontakttyp-Bereich: Checkboxen inkl. 'Eigen'. 'Eigen' ist exklusiv (Systemtyp
    # in Contacts.ContactType, keine Mehrfach-Links) – die Exklusivität erzwingt
    # _TYPE_EXCL_JS clientseitig und der Handler serverseitig.
    type_section = _checkbox_grid(CONTACT_TYPES, 'type_keys', active_type_keys)

    s  = f'<form method="POST" action="{form_action}" id="contact_form" data-once>'
    s += extra_hidden + (masks.id_field() if c is None else '')
    s += f'<input type="hidden" name="entity_type" value="{entity_type}">'
    s += f'''
    <table class="form-table">

        <tr><th colspan="2">{entity_label} {alt_switch}</th></tr>
        <tr><td>Kontakttyp:</td>
            <td>{type_section}</td></tr>
        <tr><td>Anzeigename:</td>
            <td><input type="text" name="display_name" id="field_display_name" value="{display_name_val}"
                       placeholder="Wird automatisch aus den Feldern generiert">
                <small class="muted">Leer lassen für automatische Generierung</small></td></tr>
        <tr><td>Kunden-/Kontaktnummer:</td>
            <td><input type="text" name="customer_number" value="{customer_number}" placeholder="z.B. K-12345"></td></tr>
        <tr><td>Kürzel:</td>
            <td><input type="text" name="abbreviation" id="field_abbreviation" value="{abbreviation}"
                       maxlength="10" style="width:90px;text-transform:uppercase;" placeholder="z.B. MS">
                <span id="abbreviation_feedback" style="margin-left:6px;"></span>
                <small class="muted">2–3 Buchstaben, wird aus dem Namen vorgeschlagen</small></td></tr>

        {entity_section}

        <tr><th colspan="2">📍 Adresse</th></tr>
        <tr><td>Zusatzzeile:</td>
            <td><input type="text" name="address_line1" value="{address_line1}"
                       placeholder="z.Hd. Max Mustermann · Abt. Einkauf · c/o ...">
                <small class="muted">Erscheint zwischen {'Name' if entity_type == 'person' else 'Firmenname'} und Straße</small></td></tr>
        <tr><td>Straße / Nr.:</td>
            <td><input type="text" name="street" value="{street}"></td></tr>
        <tr><td>PLZ:</td>
            <td><input type="text" name="postal_code" value="{postal_code}"></td></tr>
        <tr><td>Stadt:</td>
            <td><input type="text" name="city" value="{city}"></td></tr>
        <tr><td>Land:</td>
            <td><select name="country">{_country_opts(country)}</select></td></tr>

        <tr><th colspan="2">📞 Kontakt &amp; Sonstiges</th></tr>
        <tr><td>E-Mail:</td>
            <td><input type="email" name="email" value="{email}"></td></tr>
        <tr><td>Webseite:</td>
            <td><input type="text" name="website" value="{website}" inputmode="url" maxlength="200"></td></tr>
        <tr><td>Telefon:</td>
            <td><input type="tel" name="phone" value="{phone}"></td></tr>
        <tr><td>Logo / Bild:</td>
            <td><input type="text" name="logo" id="field_logo" value="{logo}"
                       placeholder="Pfad/URL oder Datei wählen">
                {logo_picker}
                <div id="logo_preview_div">{logo_preview}</div></td></tr>
        <tr><td>Notizen:</td>
            <td><textarea name="notes" rows="3">{notes}</textarea></td></tr>
    </table>
    </form>
    '''

    # Append JS (entity_type and contact_id_val are Python variables)
    s += f'''
    <script>
        {_LOGO_JS}

        // Auto-populate Anzeigename placeholder
        function refreshDisplayNameHint() {{
            const display = document.getElementById('field_display_name');
            if (!display || display.value.trim() !== '') return;
            let hint = '';
            const et = '{entity_type}';
            if (et === 'company') {{
                const cn = document.getElementById('field_company_name');
                if (cn) hint = cn.value.trim();
            }} else {{
                const title  = document.querySelector('input[name="title"]');
                const fn     = document.getElementById('field_first_name');
                const ln     = document.getElementById('field_last_name');
                const parts  = [];
                if (title && title.value.trim()) parts.push(title.value.trim());
                if (fn    && fn.value.trim())    parts.push(fn.value.trim());
                if (ln    && ln.value.trim())    parts.push(ln.value.trim());
                hint = parts.join(' ');
            }}
            display.placeholder = hint || '(wird automatisch gesetzt)';
        }}

        ['field_company_name','field_first_name','field_last_name'].forEach(id => {{
            const el = document.getElementById(id);
            if (el) el.addEventListener('input', refreshDisplayNameHint);
        }});
        var titleEl = document.querySelector('input[name="title"]');
        if (titleEl) titleEl.addEventListener('input', refreshDisplayNameHint);

        refreshDisplayNameHint();

        // ── Kürzel-Logik ─────────────────────────────────────────────────────

        function _buildAbbreviation() {{
            const et = '{entity_type}';
            if (et === 'person') {{
                const fn = (document.getElementById('field_first_name')?.value || '').trim();
                const ln = (document.getElementById('field_last_name')?.value  || '').trim();
                if (!fn && !ln) return '';
                const lnParts = ln.split(/[-\\s]+/).filter(p => p.length > 0);
                const fnParts = fn.split(/[-\\s]+/).filter(p => p.length > 0);
                let raw = '';
                if (lnParts.length > 1) {{
                    raw = (fnParts[0]?.[0] || '') + lnParts[0][0] + lnParts[1][0];
                }} else if (fnParts.length > 1) {{
                    raw = fnParts[0][0] + fnParts[1][0];
                }} else {{
                    raw = (fnParts[0]?.[0] || '') + (lnParts[0]?.[0] || '');
                }}
                return raw.toUpperCase();
            }} else {{
                const cn = (document.getElementById('field_company_name')?.value || '').trim();
                if (!cn) return '';
                const words = cn.split(/\\s+/).filter(w => w.length > 0);
                let raw = '';
                if (words.length >= 3) {{
                    raw = words[0][0] + words[1][0] + words[2][0];
                }} else if (words.length === 2) {{
                    raw = words[0].slice(0, 2) + words[1][0];
                }} else {{
                    raw = cn.slice(0, 3);
                }}
                return raw.toUpperCase();
            }}
        }}

        function checkAbbreviationUnique() {{
            const abbr     = document.getElementById('field_abbreviation');
            const feedback = document.getElementById('abbreviation_feedback');
            if (!abbr || !feedback) return;
            const value = abbr.value.trim();
            if (!value) {{ feedback.textContent = ''; abbr.style.borderColor = ''; return; }}
            const excludeId = '{contact_id_val}';
            const url = '/masterdata/contacts/check-abbreviation?value=' + encodeURIComponent(value)
                        + (excludeId ? '&exclude_id=' + excludeId : '');
            fetch(url)
                .then(r => r.json())
                .then(data => {{
                    feedback.textContent = '';
                    if (data.exists) {{
                        // Der Vorschlag ist vom eingegebenen Kürzel abgeleitet: nur als Text einsetzen
                        feedback.appendChild(document.createTextNode('\\u26A0 Bereits vergeben \\u2192 '));
                        const link = document.createElement('a');
                        link.href = '#';
                        link.textContent = data.suggestion;
                        link.addEventListener('click', function(ev) {{
                            ev.preventDefault();
                            useAbbrevSuggestion(data.suggestion);
                        }});
                        feedback.appendChild(link);
                        feedback.style.color = '#c00';
                        abbr.style.borderColor = '#c00';
                    }} else {{
                        feedback.textContent = '\\u2713';
                        feedback.style.color = 'green';
                        abbr.style.borderColor = '';
                    }}
                }})
                .catch(() => {{ feedback.textContent = ''; }});
        }}

        function useAbbrevSuggestion(s) {{
            const abbr = document.getElementById('field_abbreviation');
            if (abbr) {{
                abbr.value = s;
                abbr.dataset.userModified = 'true';
                checkAbbreviationUnique();
            }}
        }}

        function autoFillAbbreviation() {{
            const abbr = document.getElementById('field_abbreviation');
            if (!abbr || abbr.dataset.userModified === 'true') return;
            const generated = _buildAbbreviation();
            if (generated) {{
                abbr.value = generated;
                checkAbbreviationUnique();
            }}
        }}

        (function initAbbrevField() {{
            const abbr = document.getElementById('field_abbreviation');
            if (!abbr) return;
            if (abbr.value.trim()) {{
                abbr.dataset.userModified = 'true';
                checkAbbreviationUnique();
            }}
            abbr.addEventListener('input', function() {{
                this.value = this.value.toUpperCase();
                this.dataset.userModified = 'true';
                checkAbbreviationUnique();
            }});
        }})();

        ['field_company_name','field_first_name','field_last_name'].forEach(id => {{
            const el = document.getElementById(id);
            if (el) el.addEventListener('blur', autoFillAbbreviation);
        }});

        // ── Besteuerungsart: nur beim Typ „Eigen“ sichtbar und gesendet ───────

        (function initVatMethodRow() {{
            const row    = document.getElementById('vat_method_row');
            const select = row && row.querySelector('select');
            const ownBox = document.querySelector('input[name="type_keys"][value="own"]');
            if (!select || !ownBox) return;
            function syncVatMethodRow() {{
                row.hidden = !ownBox.checked;
                select.disabled = !ownBox.checked;
            }}
            ownBox.addEventListener('change', syncVatMethodRow);
            syncVatMethodRow();
        }})();
    </script>
    '''
    return s


# ── Page: Contacts (kombiniert grid2Cols: Tabelle + Formular) ─────────────────

def PageContacts(db: Database, contact_type_filter=None, entity_type_filter=None,
                 edit_contact_id=None, new_entity_type=None, error_msg=None):
    """Kombinierte Kontakt-Seite (grid2Cols): links Übersichtstabelle, rechts Formular.

    Beim Bearbeiten wird der gewählte Kontakt ins rechte Formular geladen (wie
    auf der Artikel-Seite); ohne edit_contact_id ist es ein leeres Neu-Formular.
    """
    contacts = db.fetch_contacts(contact_type=contact_type_filter, entity_type=entity_type_filter)

    s = Header1('masterdata')
    submenu = '<a href="/masterdata">Stammdaten</a> -> <span class="activePage">👥 Kontakte</span>'
    s += Header2(submenu)

    header3 = '''
        <strong>Entität:</strong>
        <a href="/masterdata/contacts">Alle</a>
        <a href="/masterdata/contacts?entity=company">🏢 Unternehmen</a>
        <a href="/masterdata/contacts?entity=person">👤 Personen</a>
        &nbsp;|&nbsp;
        <strong>Typ:</strong>
        <a href="/masterdata/contacts">Alle</a>
        <a href="/masterdata/contacts?type=customer">Kunden</a>
        <a href="/masterdata/contacts?type=supplier">Lieferanten</a>
        <a href="/masterdata/contacts?type=own">Eigene Daten</a>
        <a href="/masterdata/contacts?type=insurance">Versicherungen</a>
        <a href="/masterdata/contacts?type=other">Sonstige</a>
    '''
    s += Header3(header3)

    if error_msg:
        # error_msg kommt aus der Adresse (?error=): nur als JSON in den Skriptblock, nie roh in die Seite
        from server.pages import script_json
        s += ('<script>document.addEventListener("DOMContentLoaded",function(){'
              'appMsg(' + script_json(error_msg) + ',"error");});</script>')

    # ── Formular bestimmen (rechte Spalte): Bearbeiten oder Neu ──────────────
    edit_contact = db.get_contact_by_id(edit_contact_id) if edit_contact_id else None
    if edit_contact:
        entity_type = 'company'
        try:
            entity_type = _entity_type(edit_contact[15])
        except (IndexError, TypeError):
            pass
        display_name_shown = _html.escape(str(edit_contact[3] or '–'))
        form_title = f'Kontakt bearbeiten: <em>{display_name_shown}</em>'
        form_html = _contact_form(
            db, form_action='/masterdata/contacts/update', entity_type=entity_type,
            c=edit_contact,
            extra_hidden=f'<input type="hidden" name="contact_id" value="{edit_contact_id}">',
        )
    else:
        entity_type  = _entity_type(new_entity_type)
        entity_label = "<span style=\"font-size: 0.8em;\">🏢</span> Unternehmen" if entity_type == 'company' else "<span style=\"font-size: 0.8em;\">👤 Person</span>"
        form_title   = f'Neuer Kontakt: {entity_label}'
        form_html    = _contact_form(db, form_action='/masterdata/contacts/add',
                                     entity_type=entity_type)

    # ── grid2Cols: rechts Formular, links Übersichtstabelle ──────────────────
    s += '<div class="grid2Cols gridMain">'
    # Rechte Spalte: oben Box mit Überschrift + Buttons (Aufbau wie Invoice-Seite),
    # darunter das Eingabeformular. Die Buttons liegen außerhalb der <form> und
    # senden sie über das form-Attribut (form="contact_form").
    s += '<div class="gridRightCol gridMiddle" style="order:2">'
    s += '<div class="rectRounded">'
    s += f'<h2>{form_title}</h2>'
    s += '<div class="rowWithObjects">'
    s += '<button type="submit" form="contact_form" class="coloredButton btn-sm bg-green">💾 Speichern</button>'
    s += '<button type="button" onclick="window.location.href=\'/masterdata/contacts\'" class="coloredButton btn-sm bg-gray">← Abbrechen</button>'
    s += '</div>'
    s += '</div>'
    s += f'<div class="rectRounded">{form_html}</div>'

    # Offene Posten (todo #2): versendete Rechnungen mit Rest und nicht zugeordnete
    # Zahlungs-Reste (Guthaben) des Kontakts mit Saldo für den Ausgleich. Abgeschlossene, noch
    # nicht versendete Rechnungen stehen getrennt und gehen nicht in den Saldo ein: Sie sind
    # noch keine Forderung in den Büchern.
    if edit_contact:
        from .pages_invoice import INVOICE_STATUS_LABELS, normalize_status
        items = db.get_open_items_for_contact(edit_contact_id)

        def invoice_table(rows):
            table = ('<table><tr><th>Rechnung</th><th>Datum</th>'
                     '<th>Status</th><th>Offen</th></tr>')
            for inv in rows:
                st = normalize_status(inv[3])
                table += (f'<tr><td><a href="/invoice/edit?id={inv[0]}">'
                          f'{_html.escape(str(inv[1] or inv[0]))}</a></td>'
                          f'<td>{_html.escape(str(inv[2] or "–"))}</td>'
                          f'<td>{_html.escape(INVOICE_STATUS_LABELS.get(st, st))}</td>'
                          f'<td style="text-align:right;">{fmt_eur(inv[4])}</td></tr>')
            return table + '</table>'

        if (items['open_invoices'] or items['credits'] or items['storno_credits']
                or items['unsent_invoices']):
            s += '<div class="rectRounded"><h3>Offene Posten</h3>'
            if items['open_invoices']:
                s += invoice_table(items['open_invoices'])
            if items['credits']:
                s += ('<h4>Nicht zugeordnete Zahlungen (Guthaben)</h4>'
                      '<table><tr><th>Buchung</th><th>Datum</th><th>Frei</th></tr>')
                for c in items['credits']:
                    s += (f'<tr><td><a href="/transactions/edit?id={c[0]}">#{c[0]}</a> '
                          f'{_html.escape(str(c[2] or ""))}</td>'
                          f'<td>{_html.escape(str(c[1] or "–"))}</td>'
                          f'<td style="text-align:right;">{fmt_eur(c[5])}</td></tr>')
                s += '</table>'
            if items['storno_credits']:
                s += ('<h4>Guthaben aus stornierten Rechnungen</h4>'
                      '<table><tr><th>Beleg</th><th>Datum</th><th>Guthaben</th></tr>')
                for c in items['storno_credits']:
                    s += (f'<tr><td><a href="/invoice/edit?id={int(c[0])}">Stornorechnung '
                          f'{_html.escape(str(c[1] or c[0]))}</a> zu Rechnung '
                          f'<a href="/invoice/edit?id={int(c[3])}">{_html.escape(str(c[4] or c[3]))}</a></td>'
                          f'<td>{_html.escape(str(c[2] or "–"))}</td>'
                          f'<td style="text-align:right;">{fmt_eur(c[5])}</td></tr>')
                s += '</table>'
            saldo = items['saldo']
            saldo_color = '#c00' if saldo > 0 else '#2a2'
            s += (f'<p><strong>Saldo: <span style="color:{saldo_color};">'
                  f'{fmt_eur(saldo)}</span></strong> (Forderungen aus versendeten Rechnungen '
                  '− Guthaben aus nicht kontierten Zahlungen und stornierten Rechnungen)</p>')
            if items['unsent_invoices']:
                s += ('<h4>Noch nicht versendet (nicht im Saldo)</h4>'
                      + invoice_table(items['unsent_invoices']))
            s += '</div>'

    s += '</div><!-- Ende gridRightCol -->'

    s += '<div class="gridLeftCol" style="order:1">'
    type_labels = dict(CONTACT_TYPES)

    s += '<table class="compactList">'
    s += ("<tr><th>ID</th><th>Entität</th><th>Typ</th><th>Anzeigename</th>"
          "<th>Kd-Nr.</th><th>Kürzel</th><th>Position / Firma</th><th>E-Mail</th><th>Telefon</th><th>Aktionen</th></tr>")

    for c in contacts:
        # Alles aus der Datenbank steht maskiert in der Tabelle (Import und Formular nehmen
        # beliebigen Text an)
        _e = _html.escape
        cid              = c[0]
        c_type           = c[1] or 'customer'
        cust_nr          = _e(str(c[2] or ''))
        display_name     = _e(str(c[3] or '–'))
        company_name     = _e(str(c[4] or ''))
        email            = _e(str(c[9] or ''))
        phone            = _e(str(c[10] or ''))
        entity_type_row  = c[15] if len(c) > 15 else 'company'
        abbreviation_val = _e(str(c[26] or '')) if len(c) > 26 else ''
        type_keys_raw    = c[27] if len(c) > 27 else ''
        job_title_val    = _e(str(c[28] or '')) if len(c) > 28 else ''
        entity_icon      = "🏢" if entity_type_row == 'company' else "👤"

        # Typ-Tags (aus ContactTypeLinks; für 'own' Fallback)
        if c_type == 'own':
            #type_tags = '<span style="background:#e8f0fe;color:#1a73e8;padding:1px 6px;border-radius:3px;font-size:.85em;">Eigene Daten</span>'
            type_tags = '<small>Eigene Daten</small>'
        elif type_keys_raw:
            type_tags = ' '.join(
                #f'<span style="background:#f1f3f4;padding:1px 6px;border-radius:3px;font-size:.85em;">{type_labels.get(tk.strip(), tk.strip())}</span>'
                f'<small>{_e(type_labels.get(tk.strip(), tk.strip()))}</small>'
                for tk in type_keys_raw.split(',') if tk.strip()
            )
        else:
            #type_tags = f'<span style="color:#999;font-size:.85em;">{type_labels.get(c_type, c_type)}</span>'
            type_tags = f'<small>{_e(str(type_labels.get(c_type, c_type)))}</small>'

        # Positions/Firma-Spalte
        if entity_type_row == 'person':
            pos_parts = [p for p in [job_title_val, company_name] if p]
            position_cell = '<small>' + (' · '.join(pos_parts) if pos_parts else '–') + '</small>'
        else:
            position_cell = f'<small>{company_name}</small>'

        s += f"<tr>"
        s += f"<td>{cid}</td>"
        #s += f"<td style='text-align:center;font-size:1.2em;'>{entity_icon}</td>"
        s += f"<td>{entity_icon}</td>"
        s += f"<td>{type_tags}</td>"
        s += f"<td><strong>{display_name}</strong></td>"
        s += f"<td>{cust_nr}</td>"
        s += f"<td><code>{abbreviation_val or ''}</code></td>"
        s += f"<td>{position_cell}</td>"
        s += f"<td>{email.replace('@', '@<wbr>')}</td>"                              # eine lange Adresse darf hinter dem @ umbrechen
        s += f"<td>{phone}</td>"
        s += f"<td>"
        s += f"<a href='javascript:void(0)' onclick='openEditForm(\"/masterdata/contacts/edit?id={cid}\")' class='action-icon' title='Bearbeiten'>&#9998;</a>"
        s += f" <a href='javascript:void(0);' class='action-icon delete-icon' title='Löschen' "
        s += f"onclick='appConfirmPost(\"/masterdata/contacts/delete?id={cid}\", \"Kontakt wirklich löschen?\")'>&#128465;</a>"
        s += f"</td></tr>"

    if not contacts:
        s += "<tr><td colspan='10' style='text-align:center;padding:20px;'><em>Keine Kontakte vorhanden.</em></td></tr>"

    s += "</table>"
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
    s += Footer()
    return s


# ── New / Edit: Delegation an die kombinierte grid2Cols-Seite ─────────────────

def PageContactNew(db: Database, entity_type: str = 'company', error_msg=None):
    """Neuer Kontakt: kombinierte Seite mit leerem Formular (Firma/Person) rechts."""
    return PageContacts(db, new_entity_type=entity_type, error_msg=error_msg)


def PageContactEdit(db: Database, contact_id, error_msg=None):
    """Kontakt bearbeiten: kombinierte Seite mit geladenem Kontakt im rechten Formular."""
    if not db.get_contact_by_id(contact_id):
        return PageContacts(db, error_msg=error_msg or 'Diesen Kontakt gibt es nicht (mehr).')
    return PageContacts(db, edit_contact_id=contact_id, error_msg=error_msg)
