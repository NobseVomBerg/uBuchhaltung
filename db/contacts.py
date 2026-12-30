# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Database-Mixin: contacts."""
import re
import sqlite3
from . import datev_keys
from .core import DeleteRefused, RecordChanged, reference_texts, refuse_older
from .receipt_matching import all_words, name_words

#: Besteuerungsart der Umsatzsteuer (``Contacts.VatMethod``, seit 2.4.0): Ist-Versteuerung (vereinnahmte Entgelte – die
#: Umsatzsteuer entsteht mit der Zahlung) oder Soll-Versteuerung (vereinbarte Entgelte – sie entsteht mit der Leistung).
#: Die Angabe wird gespeichert und angezeigt; keine Buchung liest sie. Die Seite Umsatzsteuer-Voranmeldung zeigt Zahlen nur bei Ist-Versteuerung, der DATEV-Export nennt bei
#: Soll-Versteuerung einen Hinweis.
VAT_METHODS = ('ist', 'soll')
VAT_METHOD_LABELS = {'ist': 'Ist-Versteuerung (vereinnahmte Entgelte)',
                     'soll': 'Soll-Versteuerung (vereinbarte Entgelte)'}
VAT_METHOD_ERROR = 'Bitte Ist- oder Soll-Versteuerung wählen.'


def vat_method(value):
    """Die Besteuerungsart – genau ``'ist'`` oder ``'soll'`` (als Text), sonst ``None`` (nicht festgelegt). Ein per
    SQL-Konsole gesetzter anderer Wert (``'IST'``, ``' ist'``, ``1``) gilt als nicht festgelegt und wird nie roh
    ausgegeben."""
    return value if isinstance(value, str) and value in VAT_METHODS else None


#: Wie lang die Webseite eines Kontakts höchstens sein darf (Zeichen) – und die Meldung, wenn sie länger ist
WEBSITE_MAX_LENGTH = 200
WEBSITE_TOO_LONG = f'Die Webseite darf höchstens {WEBSITE_MAX_LENGTH} Zeichen lang sein.'


def _website_value(value):
    """Die Webseite eines Kontakts, wie sie gespeichert wird: der Text ohne Leerraum am Rand; ``None``, leer oder nur Leerraum = NULL
    (keine Webseite). Länger als ``WEBSITE_MAX_LENGTH``: ``ContactRefused`` mit Klartext, nichts gespeichert. Mehr prüft niemand: Sie steht
    nur als Text im Formular und im Fuß der Dokumente, nie als Verweis."""
    text = '' if value is None else str(value).strip()
    if len(text) > WEBSITE_MAX_LENGTH:
        raise ContactRefused(WEBSITE_TOO_LONG)
    return text or None


def document_tax_id(contact):
    """Steuernummer oder USt-IdNr. für einen Beleg, aus einer Zeile der Kontakt-Abfrage; ohne ``''``. Sie gehört zum Namen, der dort steht: Ist eine Person mit einer
    Firma verknüpft, nennt der Beleg die Firma – dann gilt deren Nummer, nie die der Person."""
    return str(contact['document_tax_id'] or '')


def document_address(contact):
    """``(Straße, PLZ, Ort, Land)`` für einen Beleg, aus einer Zeile der Kontakt-Abfrage. Auch sie gehören zum Namen, der dort steht: bei einer Person mit verknüpfter Firma
    die der Firma. Nur wenn die Firma keine Anschrift hat, gilt die der Person."""
    return (*(contact[f'document_{part}'] or '' for part in ('street', 'postal_code', 'city')), contact['document_country'] or 'DE')


#: So beginnt die Zeile einer Anschrift, die nach der Firma eine Person nennt – und dasselbe, von Hand in eine Zusatzzeile geschrieben
ATTENTION = 'z. Hd. '
_TYPED_ATTENTION = re.compile(r'''(?<!\w)(?:
    (?:z\.\s*|zu[\s-]*)h(?:d|dn|den|(?:ä|a\u0308|ae|a)nden)    # z.Hd., z. Hdn., zu Hd., zu Händen, zuhanden
    |(?-i:z\.\s*[Hh]|zH)                                     # z. H., zH – mit großem Z wären es Initialen
    |(?-i:z\s?[Hh][Dd]|Z\s?[Hh]d)n?                          # zHd, Zhd. – ZHD ist eher eine Firma
    )(?!\w)''', re.IGNORECASE | re.VERBOSE)


def attention(contact):
    """Die Zeile „z. Hd. …“ auf einem Beleg an eine Person, die zu einer Firma gehört (verknüpft oder als Text): Er geht an die Firma. Sonst ``''`` – auch, wenn die Firma
    heißt wie die Person."""
    company = plain(contact['company_name'])
    title, first, last = (str(contact[column] or '').strip() for column in ('Title', 'FirstName', 'LastName'))
    name = ' '.join(filter(None, (title, first, last))) or str(contact['display_name'] or '').strip()
    return ATTENTION + name if contact['EntityType'] == 'person' and company and name and company not in (plain(name), plain(first + last)) else ''


def person_named(line):
    """Die Person aus einer Zeile „z. Hd. …“ (:func:`attention`); ``''``, wenn es keine ist."""
    line = str(line or '')
    return line[len(ATTENTION):].strip() if line.startswith(ATTENTION) else ''


def document_email(contact, company, name):
    """Die E-Mail des Kunden für die E-Rechnung: seine eigene. Hat eine Person keine, die ihrer Firma – nur auf einem Beleg, der an diese Firma geht und die Person nennt."""
    if str(contact['Email'] or '').strip():
        return contact['Email']
    return contact['company_email'] or '' if person_named(name) and plain(company) == plain(contact['company_name']) else ''


def address_line(contact, name, street, postal_code, city):
    """Die Zusatzzeile, die der Kontakt zur Anschrift eines Belegs mitbringt: beim Speichern und für einen Beleg, der seine nicht trägt (``invoice_lock.buyer_line``). Es entscheidet die
    Anschrift: Ist sie die der Firma, gilt deren Zeile, ohne ein „z. Hd.“ von Hand und alles dahinter – es meint jemand anderen. Sonst gilt die des Kontakts selbst; nennt der Beleg
    eine Person und passt keine von beiden (jemand ist umgezogen oder gehört woanders hin), steht keine da."""
    if contact is None:
        return ''
    person = person_named(name)
    place, own, firm = ([plain(part) for part in parts] for parts in (
        (street, postal_code, city), (contact['Street'], contact['PostalCode'], contact['City']), document_address(contact)[:3]))
    if person and place not in (firm, own):
        return ''
    of_firm = place == firm and (person or firm != own)
    line = str(contact['document_address_line1' if of_firm else 'AddressLine1'] or '')
    typed = _TYPED_ATTENTION.search(line) if person or of_firm else None
    return line[:typed.start()].rstrip(' ,;:·|/(–—-') if typed else line


def address_block(company, name, extra, street, postal_code, city, country):
    """Die Zeilen einer Empfängeranschrift: Firma oder Name, der Name, wenn er ein anderer ist (etwa „z. Hd. …“), Zusatzzeile, Straße, PLZ und Ort, im Ausland das Land."""
    lines = [company or name, name if name != (company or name) else '', extra, street, f'{postal_code or ""} {city or ""}'.strip()]
    if str(country or '').strip().upper() not in ('', 'DE', 'DEUTSCHLAND', 'GERMANY'):
        lines.append(str(country).strip())
    return [line for line in lines if line]


def plain(text):
    """Ein Name oder eine Nummer zum Vergleichen: ohne Leerraum, Groß- und Kleinschreibung egal."""
    return ''.join(str(text or '').split()).casefold()


def tax_id_under(contact, name):
    """``document_tax_id`` des eigenen Kontakts für einen Beleg, der den Absender ``name`` schon trägt, aber keine Nummer (Import, älterer Stand). Die Nummer einer
    Person gilt nur, wenn der Beleg sie oder ihre verknüpfte Firma nennt; die einer Firma, wie sie dasteht."""
    if contact['EntityType'] == 'person' and plain(contact['company_name'] or contact['display_name']) != plain(name):
        return ''
    return document_tax_id(contact)


def website_of(contact):
    """Die Webseite aus einer Zeile der Kontakt-Abfrage (Spalte ``website``, 2.15.0), ohne Leerraum am Rand; ohne Kontakt oder Webseite
    ``''``. Gelesen über den Namen, nicht über die Stelle: Index 35 ist in einer Zeile von ``Invoices`` der Steuersatz."""
    try:
        return str(contact['website'] or '').strip()
    except (IndexError, KeyError, TypeError):
        return ''


CUSTOMER_NUMBER_TAKEN = 'Die Kunden-/Kontaktnummer ist schon vergeben.'


class ContactRefused(ValueError):
    """Ein Kontakt lässt sich nicht speichern, weil die Datenbank den Satz ablehnt (Kunden-/Kontaktnummer oder Kürzel schon
    vergeben). Die Meldung ist Klartext für den Nutzer – nie der Text der SQLite-Meldung."""


def _contact_refusal(error):
    """Die ``ContactRefused`` zu einem ``sqlite3.IntegrityError`` beim Speichern eines Kontakts: Welche eindeutige Spalte
    betroffen ist, steht im Text der SQLite-Meldung (``Contacts.CustomerNumber``, ``Contacts.Abbreviation``)."""
    detail = str(error)
    if 'UNIQUE' in detail and 'Contacts.CustomerNumber' in detail:
        return ContactRefused(CUSTOMER_NUMBER_TAKEN)
    if 'UNIQUE' in detail and 'Contacts.Abbreviation' in detail:
        return ContactRefused('Das Kürzel ist schon vergeben.')
    return ContactRefused('Der Kontakt konnte nicht gespeichert werden.')


# Umlaute, wie Banken sie schreiben: ausgeschrieben oder ohne Punkte („ß“ macht ``name_words`` schon zu „ss“)
_UMLAUTS = (str.maketrans({'ä': 'ae', 'ö': 'oe', 'ü': 'ue'}), str.maketrans('äöü', 'aou'))


def _spellings(words):
    """Die Wörter in jeder Schreibweise: wie sie dastehen und mit umgeschriebenen Umlauten."""
    return {*words, *(word.translate(table) for word in words for table in _UMLAUTS)}


class ContactsMixin:
    def fetch_contacts(self, contact_type=None, entity_type=None):
        """Fetch contacts, optionally filtered by ContactType and/or EntityType.
        Returns sqlite3.Row objects (support both index and column-name access)."""
        conn = self._get_connection()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        conditions = []
        params = []
        if contact_type:
            if contact_type == 'own':
                # 'own' ist ein Systemtyp, der direkt in Contacts.ContactType steht
                conditions.append("c.ContactType = 'own'")
            else:
                # Alle anderen Typen werden über ContactTypeLinks geprüft
                conditions.append(
                    'EXISTS (SELECT 1 FROM ContactTypeLinks ctl'
                    ' WHERE ctl.ContactID = c.ID AND ctl.TypeKey = ?)'
                )
                params.append(contact_type)
        if entity_type:
            conditions.append('c.EntityType = ?')
            params.append(entity_type)

        where = ('WHERE ' + ' AND '.join(conditions)) if conditions else ''
        cursor.execute(f'{self._CONTACTS_QUERY} {where} ORDER BY display_name ASC', params)
        rows = cursor.fetchall()
        conn.close()
        return rows

    def _contact_named(self, conn, text):
        """Der Kontakt, den ``text`` nennt (Empfänger oder Auftraggeber einer Bankbewegung): der eine, mit dessen Namen er die meisten Wörter gemeinsam hat (``name_words``, wie bei den
        Zahlungsvorschlägen; Umlaute auch so, wie Banken sie umschreiben, ``_spellings`` – passen zwei gleich gut, gewinnt die genaue Schreibweise). Hat er mit keinem eines gemeinsam,
        zählt ein Name, der ganz dasteht („Bau AG“): jedes seiner Wörter, auch einzelne Buchstaben, Zahlen und die Rechtsform – „X & Y KG“ ist nicht „Meier & Co. KG“. ``None``, wenn es
        keinen gibt oder mehrere gleich gut passen – geraten wird nie. Liest auf ``conn``."""
        names = []
        for row in conn.execute(self._CONTACTS_QUERY):
            company = row[4] if row[15] == 'company' else ''                    # 15 = EntityType: Bei einer Person ist es ihr Arbeitgeber
            names.append((row[0], ' '.join(str(part or '') for part in (row[3], company, row[20], row[21]))))      # 3 Anzeigename, 20/21 Vor- und Nachname
        for split, whole in ((name_words, False), (all_words, True)):
            words, hits = split(text), {}
            spellings = _spellings(words)
            for contact_id, name in names:
                own = split(name)
                found = sum(not spellings.isdisjoint(_spellings([word])) for word in own)
                if found and (not whole or found == len(own) and len(''.join(own)) > 1):          # ein einzelner Buchstabe ist kein Name
                    hits[contact_id] = found, len(words & own)
            if hits:
                best = max(hits.values())
                named = [contact_id for contact_id, count in hits.items() if count == best]
                return named[0] if len(named) == 1 else None
        return None

    def get_contact_by_id(self, contact_id):
        """Get full contact row by ID (same column layout as fetch_contacts)."""
        conn = self._get_connection()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(f'{self._CONTACTS_QUERY} WHERE c.ID = ?', (contact_id,))
        row = cursor.fetchone()
        conn.close()
        return row
    def check_abbreviation_unique(self, abbreviation, exclude_id=None):
        """Check if abbreviation is unique. Returns (is_unique, suggestion)."""
        conn = self._get_connection()
        cursor = conn.cursor()
        if exclude_id:
            cursor.execute('SELECT COUNT(*) FROM Contacts WHERE Abbreviation=? AND ID!=?',
                           (abbreviation, int(exclude_id)))
        else:
            cursor.execute('SELECT COUNT(*) FROM Contacts WHERE Abbreviation=?', (abbreviation,))
        exists = cursor.fetchone()[0] > 0
        conn.close()
        if not exists:
            return True, abbreviation
        base = abbreviation.rstrip('0123456789') or abbreviation
        n = 2
        conn = self._get_connection()
        cursor = conn.cursor()
        while n <= 999:
            candidate = f'{base}{n}'
            if exclude_id:
                cursor.execute('SELECT COUNT(*) FROM Contacts WHERE Abbreviation=? AND ID!=?',
                               (candidate, int(exclude_id)))
            else:
                cursor.execute('SELECT COUNT(*) FROM Contacts WHERE Abbreviation=?', (candidate,))
            if cursor.fetchone()[0] == 0:
                conn.close()
                return False, candidate
            n += 1
        conn.close()
        return False, f'{base}999'
    def get_datev_numbers(self):
        """Berater- und Mandantennummer für den Vorlauf des DATEV-Stapels, aus den Stammdaten der eigenen Firma:
        ``(Beraternummer, Mandantennummer)`` als Ziffernfolgen (4–7 bzw. 1–5 Stellen) – oder ``(None, None)``,
        wenn sie nicht beide eingetragen und gültig sind (ein per SQL-Konsole gesetzter anderer Wert gilt als nicht
        eingetragen). Der Stapel trägt dann Platzhalter. Gibt es mehrere eigene Kontakte, gilt die erste Firma mit beiden, sonst die erste Person."""
        conn = self._get_connection()
        try:
            rows = conn.execute(
                "SELECT cd.DatevConsultantNo, cd.DatevClientNo FROM Contacts c "
                "JOIN CompanyDetails cd ON cd.ContactID = c.ID WHERE c.ContactType = 'own' ORDER BY c.EntityType <> 'company', c.ID").fetchall()
        finally:
            conn.close()
        for consultant, client in rows:
            consultant, client = datev_keys.consultant_no(consultant), datev_keys.client_no(client)
            if consultant and client:
                return consultant, client
        return None, None

    def _own_contact_and_vat_method(self):
        """``(ID, Besteuerungsart)`` der eigenen Firma (oder Person) – bei mehreren eigenen Kontakten der erste (nach ID) mit einer gültigen Besteuerungsart, sonst der erste
        (nach ID) und ``None``; ohne eigenen Kontakt ``(None, None)``. Die EINE Stelle dieser Wahl (``get_vat_method``, ``get_own_contact``)."""
        conn = self._get_connection()
        try:
            rows = conn.execute("SELECT ID, VatMethod FROM Contacts WHERE ContactType = 'own' ORDER BY ID").fetchall()
        finally:
            conn.close()
        return next(((contact_id, vat_method(stored)) for contact_id, stored in rows if vat_method(stored)), (rows[0][0] if rows else None, None))

    def get_vat_method(self):
        """Besteuerungsart der eigenen Firma (oder Person): ``'ist'``, ``'soll'`` oder ``None`` (nicht festgelegt). Gibt es
        mehrere eigene Kontakte, gilt der erste (nach ID) mit einem gültigen Wert; ein per SQL-Konsole gesetzter anderer
        Wert gilt als nicht festgelegt. Rein lesend – keine Buchung rechnet damit; die Seite Umsatzsteuer-Voranmeldung zeigt Zahlen nur bei ``'ist'``, der DATEV-Export nennt bei ``'soll'`` einen Hinweis."""
        return self._own_contact_and_vat_method()[1]

    def get_own_contact(self):
        """Die eigene Firma (oder Person), wo die App EINE braucht – im Kopf der Auswertungen und des Stundenzettels, als „eigener Ort“ und als Startpunkt einer Fahrt: der
        eigene Kontakt, dessen Besteuerungsart gilt (``get_vat_method``), sonst der erste nach ID – nie der erste nach Namen: Neben der Firma stehen oft eigene Personen. Eine Zeile wie von
        ``fetch_contacts`` oder ``None``."""
        contact_id = self._own_contact_and_vat_method()[0]
        return self.get_contact_by_id(contact_id) if contact_id is not None else None

    @staticmethod
    def _vat_method_for(contact_type, given, stored=None):
        """Der Wert für ``Contacts.VatMethod``. Nur ein eigener Kontakt (``contact_type`` ``own``, Firma oder Person) trägt
        die Besteuerungsart, jeder andere bekommt NULL. ``None`` heißt „unverändert“ (``stored``), ein leerer Text
        „leeren“; alles andere muss genau ``'ist'`` oder ``'soll'`` sein, sonst ``ValueError`` mit Klartext – auch bei
        einem Kontakt, der sie nicht trägt (der Aufrufer hat dann einen Fehler gemacht)."""
        if given is None:
            value = stored
        elif given == '':
            value = None
        else:
            value = vat_method(given)
            if value is None:
                raise ValueError(VAT_METHOD_ERROR)
        return value if contact_type == 'own' else None

    @staticmethod
    def _datev_numbers_for(contact_type, consultant_no, client_no, stored=(None, None)):
        """``(Beraternummer, Mandantennummer)``, wie ``CompanyDetails`` sie bekommt. Nur ein eigener Kontakt
        (``contact_type`` ``own``, Firma oder Person) trägt sie, bei jedem anderen bleiben beide leer (NULL).
        ``None`` heißt „unverändert“ (``stored``), ein leerer Text „leeren“; alles andere muss eine
        Ziffernfolge von 4–7 bzw. 1–5 Stellen sein, sonst ``ValueError`` mit Klartext."""
        if contact_type != 'own':
            return None, None
        numbers = []
        for given, kept, valid, error in ((consultant_no, stored[0], datev_keys.consultant_no,
                                           datev_keys.CONSULTANT_NO_ERROR),
                                          (client_no, stored[1], datev_keys.client_no, datev_keys.CLIENT_NO_ERROR)):
            if given is None:
                numbers.append(kept)
            elif str(given).strip() == '':
                numbers.append(None)
            else:
                number = valid(given)
                if number is None:
                    raise ValueError(error)
                numbers.append(number)
        return tuple(numbers)

    @staticmethod
    def _customer_number(conn, given, contact_id=None):
        """Die Kunden-/Kontaktnummer, wie sie gespeichert wird: ohne Leerraum am Rand, leer = keine. Trägt sie schon ein ANDERER Kontakt, gleich in welcher
        Groß-/Kleinschreibung, lehnt ``ContactRefused`` ab. Nur ein neuer oder geänderter Wert wird geprüft: Im Bestand kann „K-1000“ neben „k-1000“ stehen."""
        number = '' if given is None else ' '.join(str(given).split())
        if not number:
            return None
        taken = False
        for other, stored in conn.execute('SELECT ID, CustomerNumber FROM Contacts WHERE CustomerNumber IS NOT NULL').fetchall():
            spelled = ' '.join(str(stored).split())
            if other != contact_id:
                taken = taken or spelled.casefold() == number.casefold()
            elif spelled == number:
                return stored
        if taken:
            raise ContactRefused(CUSTOMER_NUMBER_TAKEN)
        return number

    @staticmethod
    def _insert_details(cursor, contact_id, contact_type, entity_type, address, company, datev_numbers, person, type_keys, role_keys):
        """Die Anschrift (``address``: Zusatzzeile, Straße, PLZ, Ort, Land), die Angaben einer Firma (``company``: Name, Rechtsform, Steuernummer, Leitweg-ID) bzw. einer Person (``person``: die Spalten von ``PersonDetails`` ab
        ``Salutation``), Typen und Rollen eines Kontakts anlegen. Eine Person trägt in ``CompanyDetails`` nur, was sie als Unternehmer braucht – Steuernummer oder
        USt-IdNr. und die DATEV-Nummern; ohne eine davon hat sie dort keine Zeile."""
        extra, *place, country = address
        cursor.execute("INSERT INTO ContactAddresses (ContactID, AddressType, AddressLine1, Street, PostalCode, City, Country) VALUES (?, 'main', ?, ?, ?, ?, ?)",
                       (contact_id, extra or None, *place, country or 'DE'))
        if entity_type == 'person':
            company = (None, None, company[2], None)
            salutation, title, first_name, last_name, born, company_id, *work, primary = person
            person = (salutation or None, title or None, first_name, last_name, born or None, int(company_id) if company_id else None,
                      *(value or None for value in work), 1 if primary else 0)
            columns = 'Salutation, Title, FirstName, LastName, DateOfBirth, CompanyContactID, CompanyName_Free, JobTitle, Department, IsPrimaryContact'
            cursor.execute(f'INSERT INTO PersonDetails (ContactID, {columns}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', (contact_id, *person))
        if entity_type == 'company' or any((*company, *datev_numbers)):
            cursor.execute('INSERT INTO CompanyDetails (ContactID, CompanyName, LegalForm, TaxID, BuyerRouteID, DatevConsultantNo, DatevClientNo) '
                           'VALUES (?, ?, ?, ?, ?, ?, ?)', (contact_id, *(value or None for value in company), *datev_numbers))
        # 'own' ist Systemtyp (Spalte ContactType) und kein Link – ein Kontakt darf aber gleichzeitig 'own' und etwa 'customer' sein
        for key in dict.fromkeys([contact_type, *(type_keys or [])]):
            if key and key != 'own':
                cursor.execute('INSERT INTO ContactTypeLinks (ContactID, TypeKey) VALUES (?, ?)', (contact_id, key))
        for key in dict.fromkeys(role_keys or []) if entity_type == 'person' else ():
            if key:
                cursor.execute('INSERT INTO PersonRoles (ContactID, RoleKey) VALUES (?, ?)', (contact_id, key))

    def insert_contact(self, contact_type='customer', entity_type='company',
                       display_name=None, customer_number=None, abbreviation='',
                       email='', phone='', notes='', logo='',
                       # address
                       address_line1='', street='', postal_code='', city='', country='DE',
                       # company
                       company_name='', legal_form='', tax_id='', buyer_route_id='',
                       # person
                       salutation='', title='', first_name='', last_name='',
                       date_of_birth='', company_contact_id=None, company_name_free='',
                       job_title='', department='', is_primary_contact=0,
                       # multi-value
                       type_keys=None, role_keys=None,
                       # DATEV-Vorlauf (nur ein eigener Kontakt, sonst ignoriert)
                       datev_consultant_no=None, datev_client_no=None,
                       # Besteuerungsart (nur ein eigener Kontakt, Firma oder Person; sonst NULL)
                       vat_method=None,
                       # Webseite (freier Text; leer oder nur Leerraum = keine)
                       website=None,
                       tx=None):
        """Insert a new contact with sub-table records.

        ``vat_method``: ``'ist'`` oder ``'soll'`` (nur ein eigener Kontakt trägt sie, jeder andere bekommt NULL);
        ``None`` und ein leerer Text lassen sie leer, alles andere ist ein ``ValueError`` mit Klartext.
        ``website``: gespeichert ohne Leerraum am Rand (``_website_value``); ``None``, leer oder nur Leerraum = NULL.
        ``tx``: optionale :class:`db.core.Transaction`, in der geschrieben wird (Commit und Zurückrollen sind dann Sache des Aufrufers)."""
        conn = tx.conn if tx else self._get_connection()
        cursor = conn.cursor()
        try:
            if not tx:
                conn.execute('BEGIN IMMEDIATE')
            customer_number = self._customer_number(conn, customer_number)
            datev_numbers = self._datev_numbers_for(contact_type, datev_consultant_no, datev_client_no)
            vat = self._vat_method_for(contact_type, vat_method)
            cursor.execute(
                'INSERT INTO Contacts (ContactType, EntityType, DisplayName, CustomerNumber, Abbreviation, Email, Phone, Notes, Logo, '
                'VatMethod, Website) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (contact_type, entity_type, display_name or None, customer_number,
                 abbreviation or None, email, phone, notes, logo, vat, _website_value(website))
            )
            contact_id = cursor.lastrowid

            self._insert_details(
                cursor, contact_id, contact_type, entity_type, (address_line1, street, postal_code, city, country),
                (company_name, legal_form, tax_id, buyer_route_id), datev_numbers,
                (salutation, title, first_name, last_name, date_of_birth, company_contact_id, company_name_free, job_title, department, is_primary_contact),
                type_keys, role_keys)
            if not tx:
                conn.commit()
            return contact_id          # Aufrufer braucht ihn für Verknüpfungen
        except Exception as e:
            if not tx:
                conn.rollback()
            print(f'Error inserting contact: {e}')
            if isinstance(e, sqlite3.IntegrityError):
                raise _contact_refusal(e) from e
            raise
        finally:
            if not tx:
                conn.close()
    def update_contact(self, contact_id, contact_type='customer', entity_type='company',
                       display_name=None, customer_number=None, abbreviation='',
                       email='', phone='', notes='', logo='',
                       address_line1='', street='', postal_code='', city='', country='DE',
                       company_name='', legal_form='', tax_id='', buyer_route_id='',
                       salutation='', title='', first_name='', last_name='',
                       date_of_birth='', company_contact_id=None, company_name_free='',
                       job_title='', department='', is_primary_contact=0,
                       type_keys=None, role_keys=None,
                       datev_consultant_no=None, datev_client_no=None,
                       vat_method=None, website=None, loaded_state=None):
        """Update an existing contact and all sub-table records. ``loaded_state``: der Änderungsstand, den die Maske zeigt (``refuse_older``).

        ``datev_consultant_no``/``datev_client_no`` (nur ein eigener Kontakt trägt sie): ``None`` lässt die
        gespeicherte Nummer, wie sie ist (die Firmendaten werden gelöscht und neu geschrieben – sie dürfen dabei
        nicht verloren gehen), ein leerer Text leert sie.

        ``vat_method`` (nur ein eigener Kontakt, Firma oder Person, trägt die Besteuerungsart): ``None`` lässt die
        gespeicherte Angabe, wie sie ist, ein leerer Text leert sie, ``'ist'``/``'soll'`` setzen sie, alles andere ist
        ein ``ValueError`` mit Klartext. Wird ein eigener Kontakt zu einem anderen Typ, wird sie NULL.

        ``website``: ``None`` lässt die gespeicherte Webseite, wie sie ist (ein Aufrufer, der das Feld nicht führt, löscht sie
        nicht); sonst gespeichert wie bei ``insert_contact`` – leer oder nur Leerraum leert sie."""
        conn = self._get_connection()
        cursor = conn.cursor()
        try:
            conn.execute('BEGIN IMMEDIATE')
            refuse_older(self.record_state('Contacts', contact_id, conn), loaded_state)
            customer_number = self._customer_number(conn, customer_number, contact_id)
            self._keep_address_lines(conn, contact_id)
            stored = cursor.execute('SELECT DatevConsultantNo, DatevClientNo FROM CompanyDetails WHERE ContactID=?',
                                    (contact_id,)).fetchone() or (None, None)
            datev_numbers = self._datev_numbers_for(contact_type, datev_consultant_no, datev_client_no, stored)
            stored_row = cursor.execute('SELECT VatMethod, Website FROM Contacts WHERE ID=?', (contact_id,)).fetchone()
            vat = self._vat_method_for(contact_type, vat_method, stored_row[0] if stored_row else None)
            site = (stored_row[1] if stored_row else None) if website is None else _website_value(website)
            cursor.execute(
                'UPDATE Contacts SET ContactType=?, EntityType=?, DisplayName=?, CustomerNumber=?, Abbreviation=?, '
                'Email=?, Phone=?, Notes=?, Logo=?, VatMethod=?, Website=? WHERE ID=?',
                (contact_type, entity_type, display_name or None, customer_number,
                 abbreviation or None, email, phone, notes, logo, vat, site, contact_id)
            )
            # Anschrift, Einzelangaben, Typen und Rollen: löschen und neu schreiben
            cursor.execute("DELETE FROM ContactAddresses WHERE ContactID=? AND AddressType='main'", (contact_id,))
            for table in ('CompanyDetails', 'PersonDetails', 'ContactTypeLinks', 'PersonRoles'):
                cursor.execute(f'DELETE FROM {table} WHERE ContactID=?', (contact_id,))
            self._insert_details(
                cursor, contact_id, contact_type, entity_type, (address_line1, street, postal_code, city, country),
                (company_name, legal_form, tax_id, buyer_route_id), datev_numbers,
                (salutation, title, first_name, last_name, date_of_birth, company_contact_id, company_name_free, job_title, department, is_primary_contact),
                type_keys, role_keys)
            conn.commit()
        except RecordChanged:
            conn.rollback()
            raise
        except sqlite3.IntegrityError as e:
            conn.rollback()
            print(f'Error updating contact: {e}')
            raise _contact_refusal(e) from e
        except Exception as e:
            conn.rollback()
            print(f'Error updating contact: {e}')
            raise
        finally:
            conn.close()

    def set_contact_logo(self, contact_id, logo) -> bool:
        """Nur das Logo eines Kontakts setzen – der logische Pfad ``data/logos/<Datei>``, wie ihn der Logo-Upload liefert, oder
        leer. Alle anderen Angaben des Kontakts bleiben. EINE Transaktion, das Replay-Log folgt nach dem Commit. ``True``, wenn es
        den Kontakt gibt. Ob es die Datei gibt, prüft erst die Stelle, die das Logo zeigt (``export.pdf_core.resolve_logo_path``)."""
        sql, params = 'UPDATE Contacts SET Logo = ? WHERE ID = ?', (str(logo or ''), contact_id)
        with self.transaction() as tx:
            tx.conn.execute('BEGIN IMMEDIATE')
            changed = tx.conn.execute(sql, params).rowcount
            if changed:
                tx.log.append((sql, params, 'Set contact logo'))
        return bool(changed)

    def delete_contact(self, contact_id):
        """Kontakt löschen – nur, wenn keine anderen Daten auf ihn verweisen (``DeleteRefused`` mit Klartext, nichts
        gelöscht). Jeder Verweis sperrt, auch einer, den das Schema per CASCADE oder SET NULL mitnähme: Eine Person
        löscht nie still ihre Arbeitszeiten und Fahrten. Prüfung und Löschen laufen in einer Transaktion. Die eigenen
        Untertabellen des Kontakts (Adressen, Details, Typen, Rollen) gehen per CASCADE mit."""
        conn = self._get_connection()
        try:
            conn.execute('BEGIN IMMEDIATE')
            used = reference_texts(conn, [
                ("SELECT COUNT(*) FROM Invoices WHERE DocumentType = 'invoice' AND (CustomerId = ? OR OwnCompanyId = ?)",
                 (contact_id, contact_id), 'Rechnung', 'Rechnungen'),
                ("SELECT COUNT(*) FROM Invoices WHERE DocumentType = 'quote' AND (CustomerId = ? OR OwnCompanyId = ?)",
                 (contact_id, contact_id), 'Angebot', 'Angebote'),
                ('SELECT COUNT(*) FROM Bookings WHERE Contact_ID = ?', (contact_id,), 'Buchung', 'Buchungen'),
                ('SELECT COUNT(*) FROM Assets WHERE Supplier_ID = ?', (contact_id,), 'Anlage', 'Anlagen'),
                ('SELECT COUNT(*) FROM PersonDetails WHERE CompanyContactID = ? AND ContactID <> ?',
                 (contact_id, contact_id), 'zugeordnete Person', 'zugeordnete Personen'),
                ('SELECT COUNT(*) FROM WorkTimes WHERE PersonID = ? OR CustomerID = ?',
                 (contact_id, contact_id), 'Arbeitszeit-Eintrag', 'Arbeitszeit-Einträge'),
                ('SELECT COUNT(*) FROM Trips WHERE DriverID = ?', (contact_id,), 'Fahrt', 'Fahrten'),
            ])
            if used:
                raise DeleteRefused('Der Kontakt lässt sich nicht löschen, solange andere Daten auf ihn verweisen: '
                                    + ', '.join(used) + '.')
            conn.execute('DELETE FROM Contacts WHERE ID = ?', (contact_id,))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
