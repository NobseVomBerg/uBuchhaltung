# Diagnose-MCP-Server und Demo-Modus

## Diagnose-MCP-Server (`tools/mcp_ubuchhaltung.py`)

- Nur Standardbibliothek, stdio; fragt eine laufende Instanz per HTTP ab.
- **Lesend per Konstruktion:** genau ein SELECT ohne `;` über `/execute_sql` (ohne `write`, also Lesemodus der Konsole – der Wächter bleibt die erste Schicht), nur lesende `pragma_`-Funktionen (`_READ_PRAGMAS`),
  kein WITH/RECURSIVE/zeroblob/randomblob; Seiten nur aus `_PAGE_ALLOWLIST` samt erlaubten Query-Schlüsseln. Lesewächter (`check_select`, `check_page_path`) nicht aufweichen; neue Seiten/Schlüssel nur für GET-Handler, die nichts schreiben (Nachweis im Test). Die Seite für das Vorsteuer-Datum (`/ustva/input-tax`, Schlüssel `year`, `month`, `art`, `alle`) steht in der Liste: Sie liest nur (`tests/test_input_tax_review.py`, der Lauf in `tests/test_mcp_ubuchhaltung.py`).
- Bewusst nicht in der Positivliste: `/backup/download` (ganzer Datenbestand), `/receipts/search`, `/transactions/search`, `/receipts/suggestions`, `/transactions/receipt-proposal`, `/transactions/suggest` (JSON-Suchen/Vorschläge), `/receipts/read` (POST, schreibt die Lesung),
  `/bwa/pdf`, `/bwa/csv`, `/euer/pdf`, `/susa/pdf`, `/susa/csv`, `/liquiditaet/pdf`, `/ustva/pdf` (Dokumente), `/ustva/input-tax/set` (POST, setzt das Vorsteuer-Datum).
- Zugangsdaten aus Windows-Anmeldeinformationsverwaltung, keyring oder Umgebung, nie im Repo; über `http://` nur an den eigenen Rechner, sonst nur mit `UBUCHHALTUNG_MCP_ALLOW_HTTP`.
  Registrierung nur lokal (`claude mcp add --scope local`), Einrichtung in `DEPLOYMENT.md`.

## Demo-Modus (`UBUCHHALTUNG_DEMO=1`, `demo/__init__.py`)

- Demodaten **ausschließlich unter `data/users/demo/`**, nur geladen, wenn das Verzeichnis fehlt oder leer ist und es keinen Benutzer `demo` gibt – **diese Garantie nie aufweichen**.
  Jeder Besucher arbeitet als `demo` (kein Administrator); `demo` ist wie `tests` ein reservierter Benutzername. Demodaten (`demo/seed.py`, `seed_data/test/demo_scenario.json`) entstehen über die App-eigenen Code-Pfade, relativ zum Startdatum; pytest-Testdaten bleiben getrennt.
- **Der Demo-Modus nimmt gar keine Datei eines Besuchers an** (403 vor dem Lesen, die Seite zeigt den Satz statt der Ablage/Dateiauswahl):
  - WISO-Datenbank (`wiso_upload.DEMO_REFUSED`), Belege `POST /receipts/upload` (`upload_handler.RECEIPTS_DEMO_REFUSED`), Kontoauszüge `POST /upload_receipts` (`upload_handler.STATEMENTS_DEMO_REFUSED`; `POST /confirm_transactions` und `POST /import/discard` ebenfalls 403, gelöscht wird nichts;
    `tests/test_statement_upload_demo.py`), Logo `POST /masterdata/contacts/upload-logo` (`handlers.LOGO_DEMO_REFUSED`), WISO-Textexport `POST /wiso/import` (`handlers.WISO_TEXT_DEMO_REFUSED`).
  - **Ein neuer Upload-Weg braucht dieselbe Sperre** (`tests/test_demo_uploads_closed.py` zählt die Wege auf).
  - **Logo der Demo-Firma:** Die App legt es beim Anlegen der Demodaten selbst ab (`demo._install_logo`: `seed_data/test/demo_logo.png`
    in den `logos`-Ordner des Benutzers `demo`, der logische Pfad über `Database.set_contact_logo` bei der eigenen Firma) – kein
    Upload eines Besuchers, der bleibt gesperrt. Gezeichnet von `tools/make_demo_logo.py` (frei erfunden, PNG, durchsichtiger
    Hintergrund). Fehlt die Datei, entstehen die Demodaten ohne Logo. Die Testdaten selbst (`load_test_seed_data`) tragen keines.
    `tests/test_demo_logo.py`
- **Großer Bestand:** Neben dem handgepflegten Szenario (`demo_scenario.json`, unverändert) erzeugt `demo_history.build_history(today, profile)` mehrere Jahre – rein, ohne Datenbank, Zufall und Uhr (Auswahl je Monat über `zlib.crc32`,
  Tabellen `seed_data/test/demo_history.json`). Profil `full` = drei volle Vorjahre + laufendes Jahr (≈ 300 Rechnungen; `demo._seed` → `load_demo_scenario(db)`), `test` = ein Vorjahr.
  - `DemoScenario(db, today, extra=…, documents_days=…)` hängt Vorgaben an die Listen des Szenarios (ohne `extra` genau das Szenario) und lädt alle Rechnungsereignisse über EINE Warteschlange nach Datum; Nummern je Jahr in Datumsfolge,
    Rechnungen über den Weg der Maske (`handlers._invoice_fields`, `allocate_invoice_number`, `set_invoice_status`).
  - PDF/E-Rechnung nur für die letzten 30 Tage (`documents_days`); **in den letzten 14 Tagen legt der Erzeuger keine Rechnung an** (das E-Rechnungs-Beispiel `tools/make_einvoice_samples.py` bleibt die jüngste 19-%-Rechnung – nie ein Beleg mit Steuersatz je Position).
  - **Genau zwei Belege mit Steuersatz je Position** (`mixed_example`: 7 % und 19 %; `tax_entry_example`: 19 % und steuerfreie Position aus den Stammdaten, samt zwei Steuersatz-Einträgen steuerfrei und 5,5 %, die `DemoScenario.load_tax_entries` vorher anlegt; je in zwei Raten bezahlt, `taxMode: mixed`)
    **nur im Profil `full`** (`profiles.full.mixed_example`, `demo_history._mixed_invoice`): 45 Tage vor dem Stichtag, Werktag, nie im ersten Jahr, ohne Dokumente. Profil `test` (fest gepinnte Werte: EÜR-Schnappschüsse, Summen- und Saldenliste, Liquidität) und Handszenario bleiben ohne sie.
  - Erstes Jahr = Kleinunternehmerjahr; drei Bankbewegungen im laufenden Monat bleiben absichtlich offen. Für abgeschlossene Jahre bleiben Prüfliste, Splits, Übertragsprüfung und DATEV-Export ohne Befund – ändert sich der Erzeuger, die DATEN anpassen, nie die Prüfregeln. `tests/test_demo_history.py`
  - `load_test_seed_data(include_dated=False)` lässt fest datierte Buchungen, Anlagen, Angebote, Arbeitszeiten weg (Demo-Start); `convert_quote_to_invoice(quote_id, today=…)` nimmt den Tag der Demodaten.
- README-Bilder: `node tools/screenshots.mjs` → `docs/screenshots/` (hell + `*-dark.png`, README bindet beide per `<picture>`).
  Ohne Node: `python tools/screenshots_firefox.py` (Firefox ohne Fenster, Wegwerf-Profil, dieselben Seiten und Dateinamen –
  `tests/test_screenshot_tools.py` hält Listen und Fenstergrößen gleich). Beide nehmen ein echtes 1440×900 großes Fenster bei
  doppelter Auflösung auf, nie eine vergrößerte Seite: Die Rechnungsseite hängt von der Fensterbreite ab. Sie (`WIDE`) bekommt
  ein 1920×1200 großes Fenster bei Maßstab 1,5, damit das Formular neben der Liste steht; jedes Bild ist 2880×1800 Bildpunkte groß.
  Alle Bilder mit EINEM der beiden Werkzeuge erzeugen (Datumsfelder und Knöpfe sehen je Browser anders aus);
  `python tools/screenshots_firefox.py <Name>` erneuert einzelne.
