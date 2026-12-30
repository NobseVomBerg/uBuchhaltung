# Schema-Migrationen und Projektzahlen

## Projektzahlen bei jedem Versionssprung

- **Bei jedem Versionssprung `python tools/project_stats.py` ausführen und `project_stats.json` mit committen.** Sie trägt die Zahlen von „Projekt in Zahlen“ (About) und die Version, aus der sie stammen;
  `tests/test_project_stats.py` verlangt, dass sie zu `APP_VERSION` gehört (`--check` prüft nur das).
- Das Werkzeug zählt im Projektordner (`os.walk`, Standardbibliothek, ohne `git`), sammelt Testfälle mit `pytest --collect-only` (scheitert das: schreibt nichts), schreibt weder Datum noch Pfade.
- About liest nur diese Datei (`server/project_stats.py`, streng: höchstens 64 KB, ganze Zahlen 0 bis 10⁹, Version aus `[0-9A-Za-z.+-]`; jede Abweichung = `None`, Abschnitt fehlt); zur Laufzeit wird nichts gezählt (im Docker-Image fehlt `tests/`).

## Schema-Migrationen (je Stufe)

Alle laufen nach der Sicherung und in EINER Transaktion; frische und migrierte Datenbank haben dieselbe Spaltenreihenfolge (Ausnahme: `Trips` aus Stand 1, dort stehen Tacho Start, Tacho Ende und Beleg zuletzt – darum nennt `db.trips.TRIP_COLUMNS` die Spalten); der Bestand wird nie umgedeutet (NULL, wo nicht anders genannt).

- 2002 (`INVOICE_VERSIONS_SCHEMA`): `Invoices` +`InvoiceKind`, `CancelsInvoiceId`, `ReplacesInvoiceId` (ohne Index), `SentAt`, `DocumentVersion` (`InvoiceCol` 50–54; NULL = Fassung 1); neu `InvoiceCorrections`, `InvoiceDocumentVersions`
  (bewusst ohne Fremdschlüssel: überleben das Löschen eines Entwurfs), eindeutiger Index auf `CancelsInvoiceId`.
- 2003 (`DATEV_KEY_SCHEMA`): `Bookings.DatevKey` (Index 23), `CompanyDetails.DatevConsultantNo`/`DatevClientNo`; berichtigt `TaxKeys` (`TAX_KEY_CORRECTIONS`: 100/120/121/122/490; abweichende Zeile überschrieben, fehlende angelegt, richtige unberührt;
  nur wenn die Tabelle Zeilen hat, die leere legt `_seed_tax_keys` an).
- 2004 (`VAT_METHOD_SCHEMA`): `Contacts.VatMethod` (NULL = nicht festgelegt); `_CONTACTS_QUERY` Index 34.
- 2005 (`BUSINESS_ONLY_SCHEMA`): `Accounts.BusinessOnly` (`INTEGER NOT NULL DEFAULT 1`; 1 = reines Geschäftskonto, 0 = gemischt) als Index 8. **Bestand bekommt überall 1.**
  `Accounts` wird positionsbasiert gelesen (`fetch_accounts`/`get_account_by_id`: `IsCash` 6, `SKRAccount` 7) – neue Spalten nur hinten anhängen. Geschrieben nur 0/1 (`insert_account(business_only=True)`, `update_account(business_only=None)` = unverändert, sonst `ValueError`),
  gelesen streng (`is_business_only`, `account_allows_selection`). Formular Bankkonten: Kästchen „Reines Geschäftskonto“ (Standard an, bei Kasse nicht); ein nicht angehaktes schickt nichts – das versteckte Feld `business_only_field=1`
  sagt, dass das Formular es führt, nur dann liest der Handler es (genau `1` = angehakt), sonst bleibt der Wert. Ändert nur die Oberfläche des Kontoauszug-Imports.
- 2006 (`DOCUMENT_READINGS_SCHEMA`): nur `DocumentReadings` + Index `idx_documentreadings_gross` (`_ensure_document_readings_schema`, ohne eigenen Schritt in `_run_migrations`). Beleg mit Datei gilt als ungelesen.
- 2007 (`MIXED_TAX_SCHEMA`): `Invoices.MixedTaxRates` (NULL = ein Satz, 1 = Satz je Position; `InvoiceCol.MIXED_TAX_RATES`, Index 55). **Bestand wird weiter allein nach `Invoices.TaxRate` gelesen – nie aus den Positionen ableiten.** `tests/test_mixed_tax_schema_2007.py`
- 2008 (`TAX_RATES_SCHEMA`): neu `TaxRates` (`ID, Label, RateBp, Kind, ExemptReason, RevenueCoaId, VatCoaId, InputTaxCoaId, Active, SortOrder, CreatedAt`; ohne CHECK – prüft `tax_groups.check_tax_entry`);
  `InvoiceItems` +`TaxRateBp` (11), `TaxExemptReason` (12), `RevenueCoaId` (13, ohne Fremdschlüssel), Index `idx_invoiceitems_invoice` (`_ensure_tax_rates_schema`, Schritt in `_run_migrations`). Bestand ohne Momentaufnahme.
  Vorbelegung (19 % und 7 %) genau einmal beim Anlegen der Tabelle (oder beim nächsten Versuch, wenn der erste nach dem Anlegen abbrach). `tests/test_tax_rates_schema_2008.py`, `tests/entry_form_world.to_state_2007`
- 2009 (`SKONTO_SCHEMA`): `InvoicePayments.SkontoAmount` (Minor Units, NULL = kein Skonto). `tests/test_skonto_schema_2009.py`, `tests/entry_form_world.to_state_2008`
- 2010 (`DETAILS_SCHEMA`): `Invoices` +`ServiceDateEnd` (Ende des Leistungszeitraums, NULL = nur das Leistungsdatum), `PaymentMeans` (Zahlungsart nach UNTDID 4461, NULL = Überweisung),
  `QuoteStatusBefore` (Status des Angebots vor der Umwandlung, NULL = `accepted`) als `InvoiceCol` 56–58, in dieser Reihenfolge am Ende (`_run_migrations`); neu `BankTransactionDetails` (Zusatzfelder
  einer Bankbewegung) und `BookingExports` (der Satz stand in einem DATEV-Stapel), beide mit Fremdschlüssel auf `Bookings` und `ON DELETE CASCADE` (`BOOKING_REFERENCES` nennt sie), dazu
  `idx_bookings_sourcegroup` (`_ensure_details_schema`, in der Transaktion der Umstellung). `Bookings` bleibt bei 24 Spalten. `tests/test_schema_2010.py`, `tests/entry_form_world.to_state_2009` –
  jeder ältere Stand beginnt damit, sonst wanderten die neuen Spalten in die Mitte von `Invoices`.
- 2011 (`SETTINGS_SCHEMA`): nur `Settings` (`Name TEXT PRIMARY KEY`, `Value TEXT NOT NULL`: die Einstellungen eines Benutzers, ohne CHECK – Namen und Werte prüft `db/settings.py`;
  `_ensure_settings_schema`, in der Transaktion der Umstellung, ohne eigenen Schritt in `_run_migrations`). Keine vorhandene Tabelle ändert sich, der Bestand bekommt keine Zeile (ohne Eintrag gilt der Standard der
  Einstellung). Zugriff nur über `Database.get_setting`/`set_setting`: Namen aus der Positivliste `SETTING_NAMES` (`dashboard_view` = die gewählte Ansicht des Dashboards, `dashboard_basis` = die Grundlage seiner Zahlen, `datev_exported_by` = der Text im Vorlauf-Feld „Exportiert von“ des DATEV-Stapels), Wert ein Text von 1 bis 200 Zeichen
  ohne Steuerzeichen; gelesen streng (jeder andere gespeicherte Wert gilt als nicht gesetzt, nie als Fehler), geschrieben in EINER Transaktion, das Replay-Log nach dem Commit.
  `tests/test_settings_schema_2011.py`, `tests/entry_form_world.to_state_2010` – jeder ältere Stand beginnt damit.
- 2012 (`BOOKING_SOURCES_SCHEMA`): nur `BookingSources` (`Booking_ID INTEGER PRIMARY KEY`, `Stamp`, `SourceRow`, `StackText`: was die Quelle eines Imports aus einer Datenbank über den Satz weiß – Zeitpunkt, Satznummer, Text im Stapel; ohne CHECK;
  `_ensure_booking_sources_schema`, in der Transaktion der Umstellung, ohne eigenen Schritt in `_run_migrations`), Fremdschlüssel auf `Bookings` mit `ON DELETE CASCADE`. Keine vorhandene Tabelle ändert sich, `Bookings` bleibt bei 24 Spalten, der Bestand
  bekommt keine Zeile. **Nicht in `BOOKING_REFERENCES`:** Eine Zeile verhindert weder das Löschen noch den Umzug eines Satzes. `tests/test_booking_sources_schema_2012.py`, `tests/entry_form_world.to_state_2011` – jeder ältere Stand beginnt damit.
- 2013 (`INPUT_TAX_DATES_SCHEMA`): nur `BookingTaxDates` (`Booking_ID INTEGER PRIMARY KEY`, `InputTaxDate DATE NOT NULL`: das Vorsteuer-Datum eines Buchungssatzes – der Tag, an dem Leistung und Rechnung vorliegen; ohne CHECK und ohne Index;
  `_ensure_input_tax_dates_schema`, in der Transaktion der Umstellung, ohne eigenen Schritt in `_run_migrations`), Fremdschlüssel auf `Bookings` mit `ON DELETE CASCADE`. Keine vorhandene Tabelle ändert sich, `Bookings` bleibt bei 24 Spalten,
  der Bestand bekommt keine Zeile (keine Zeile = nicht gesetzt). **In `BOOKING_REFERENCES`:** Ein Satz mit gesetztem Datum zählt beim Umzug der Zahlungen als „hängt etwas dran“ (`_booking_attachments_exist`) – das Datum ginge beim Neuschreiben verloren; beim Löschen
  des Satzes geht die Zeile per Kaskade mit. Zugriff nur über `read_input_tax_dates` und `Database.set_input_tax_date` (`db/input_tax_dates.py`): ein Datum nur als ISO-Datum (`invoice_versions.is_iso_date`) und nur an einem Buchungssatz (`BookingType = 'entry'`);
  gelesen streng (jeder andere gespeicherte Wert gilt als nicht gesetzt, nie als Fehler), geschrieben in EINER Transaktion (`BEGIN IMMEDIATE`), das Replay-Log nach dem Commit und nur bei einer Änderung.
  `tests/test_input_tax_dates_schema_2013.py`, `tests/entry_form_world.to_state_2012` – jeder ältere Stand beginnt damit.
- 2014 (`YEAR_END_SCHEMA`): nur `YearEndBookings` (`Booking_ID INTEGER PRIMARY KEY`, `Kind TEXT NOT NULL`, `Year INTEGER NOT NULL`, `ChangedSinceExport INTEGER NOT NULL DEFAULT 0`: welcher Buchungssatz die Jahresbuchung der App zu einem Jahr ist – bisher nur `gwg`; `ChangedSinceExport` = 1: seit dem Export des Jahres geändert oder angelegt; ohne CHECK;
  `_ensure_year_end_schema`, in der Transaktion der Umstellung, ohne eigenen Schritt in `_run_migrations`), Fremdschlüssel auf `Bookings` mit `ON DELETE CASCADE`, eindeutiger Index `idx_yearendbookings_kind_year` (je Art und Jahr höchstens eine). Keine vorhandene Tabelle ändert sich, `Bookings` bleibt bei 24 Spalten,
  der Bestand bekommt keine Zeile: Kein vorhandener Satz gilt nachträglich als Jahresbuchung. **In `BOOKING_REFERENCES`.** Dazu der Name `gwg_year_end` in `SETTING_NAMES` (nur `1` = ein). Zugriff nur über `db/year_end.py` (`docs/regeln/buchungen.md`).
  `tests/test_year_end_schema_2014.py`, `tests/entry_form_world.to_state_2013` – jeder ältere Stand beginnt damit.
- 2015 (`WEBSITE_SCHEMA`): `Contacts.Website` (Text, NULL = keine) als letzte Spalte; `_CONTACTS_QUERY` Index 35, gelesen über den Namen (`db.contacts.website_of`) –
  eine `[35]` liest `tests/test_tax_rate_readers.py` als Steuersatz einer Rechnung. Dazu `Invoices.SellerWebsite` (`InvoiceCol.SELLER_WEBSITE` = 59), die Momentaufnahme am
  Beleg (`docs/regeln/rechnungen.md`, Fuß). Der Bestand behält in beiden NULL – kein Beleg bekommt nachträglich eine Webseite. `Contacts.Website` wird nur über
  `insert_contact`/`update_contact` geschrieben (ohne Leerraum am Rand, leer = NULL; `website=None` beim Ändern = unverändert).
  Die älteren Schema-Tests, die ganze Tabellen vergleichen, nennen jede Spalte, die danach ans Ende von `Contacts` und `Invoices` kam.
  `tests/test_website_schema_2015.py`, `tests/entry_form_world.to_state_2014` – jeder ältere Stand beginnt damit.
- 2016 (`DEGRESSIVE_RATE_SCHEMA`): `Assets.DegressiveRateBp` (Satz der degressiven AfA in Basispunkten) als letzte Spalte, Index 21; die Namen von Kategorie und Lieferant aus der Abfrage stehen dahinter (`db.assets.ASSET_RATE`,
  `ASSET_CATEGORY_NAME`). **Der Bestand behält NULL = 25 %**, den Satz, mit dem jede degressive Anlage davor rechnete – nie nachträglich den Höchstsatz eintragen.
  `tests/test_degressive_rate_schema_2016.py`, `tests/entry_form_world.to_state_2015` – jeder ältere Stand beginnt damit.
- 2017 (`LOOKUP_INDEX_SCHEMA`): zwei Indizes (`db.schema.LOOKUP_INDEXES`), `InvoicePayments(BookingID)` und `AssetDepreciations(Booking_ID)`; keine Tabelle und keine Zeile ändert sich. Vor einem weiteren Index prüfen, ob eine
  Abfrage durch ihn einen besseren verliert (`EXPLAIN QUERY PLAN`; SQLite kennt die Mengen nicht) und ob eine ohne `ORDER BY` an der bisherigen Reihenfolge hängt (`PRAGMA reverse_unordered_selects`).
  `tests/test_lookup_indexes_schema_2017.py`, `tests/entry_form_world.to_state_2016` – jeder ältere Stand beginnt damit.
- 2018 (`ADDRESS_LINE_SCHEMA`): `Invoices.SellerAddressLine` (60) und `BuyerAddressLine` (61), die Zusatzzeilen der Anschriften am Beleg (`docs/regeln/rechnungen.md`). Leer = keine;
  **der Bestand behält NULL = nicht gespeichert** und druckt weiter die Zeile des Kontakts – die Umstellung trägt nie eine ein.
  `tests/test_address_line_schema_2018.py`, `tests/entry_form_world.to_state_2017` – jeder ältere Stand beginnt damit.
