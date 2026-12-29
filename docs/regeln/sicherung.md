# Sicherung, Wiederherstellung, Seite „Daten“ und About

## Sichern (`backup.create_backup`)

- **Fertig oder gar nicht:** Das Archiv entsteht als `<Name>.part`, wird aufgelistet, auf die Platte geschrieben und bekommt zuletzt seinen Namen. Reste eines Abbruchs (`JJJJMMTT_Backup….part`) räumt die nächste Sicherung unter
  `_exclusive` weg – nie die Teildatei einer Programm-Umstellung.
- **Eine Quelle für „alle Daten“:** `_data_files` bestimmt mit und ohne 7-Zip, was hineingehört, und folgt dabei Links auf Ordner (nicht im Kreis). 7-Zip bekommt die Einträge der obersten Ebene und die Ausnahmen (`-spd`, nie `*`), der
  Ersatzweg jede Datei. Was das Zurückspielen ablehnt (`_unsafe_member`, Zeilenumbruch im Namen, über 2 GB), bleibt draußen: Ein einziger Eintrag machte das ganze Archiv unbrauchbar.
- **Was fehlt, wird genannt** (`_missing`): Nach dem Packen vergleicht die App mit `archive_members`; dazu kommt jede Datei, die der Schnappschuss nennt und die nicht darin steht (`Belege/` auf einem Laufwerk, das nicht eingehängt ist; ein Beleg am alten
  Ort außerhalb des Datenordners). Ein Dokument mit altem Pfad zählt im selben Jahr unter demselben Namen, wie die App es findet, einen Beleg öffnet sie nur am Pfad.
  Die Meldung nennt die ersten drei (`problem_text`, nur Pfade relativ zum Datenordner), das Server-Log alle mit dem Grund. Inzwischen Gelöschtes, das die Datenbank nicht nennt, fehlt niemandem.
- **Eine einzelne Datei verhindert nie die Sicherung:** Scheitert 7-Zip an diesem Bestand (ein Lesefehler mitten in einer Datei), packt die App ohne 7-Zip und lässt nur diese Datei aus, nie ihren Anfang darin. Ein Fehler beim
  Schreiben des Archivs (voller Datenträger) bricht ab.
- **Was „ok“ heißt, lässt sich zurückspielen:** Der Schnappschuss wird genauso geprüft wie beim Zurückspielen (`_database_state`), und es gelten dieselben Grenzen. Eine beschädigte Datenbank wird trotzdem gesichert, notfalls Byte für
  Byte: Das Archiv heißt dann `…_Backup_beschaedigt`, steht nicht in der Auswahl der Wiederherstellung, und die Meldung rät, die älteren Sicherungen zu behalten. „Bestand leeren“ verlangt ein Archiv, das sich zurückspielen lässt
  (`intact=True`) – nicht lockern. Beschädigt heißt nur, was SQLite so meldet (`is_damage`), nicht: gesperrt, kein Platz, keine Rechte.
- Zeitlimit für 7-Zip nach Menge (`SEVENZIP_SECONDS`, `SEVENZIP_BYTES_PER_SECOND`), beim Packen und beim Entpacken. Liste und Auswahl: neueste zuerst nach dem Datum der Datei, mit Datum und Größe. `tests/test_backup_create.py`

## Wiederherstellen (`server/backup.py`)

- Ablauf: Archiv auflisten (`-t7z`, keine Links, keine absoluten/`..`-Pfade) → nach `backup/restore_*` entpacken → prüfen (keine Symlinks, Datenbank lesbar, von der App (`CORE_TABLES`), nicht neuer als das Programm) → erst dann ersetzen.
  Liegt `buch.db` nur in einem Unterordner (der Datenordner selbst gepackt statt sein Inhalt; nicht: unter `DATA_FOLDERS`), wird abgelehnt; ein Archiv ganz ohne Datenbank bringt nur seine Dateien zurück, und die Meldung sagt es (`restore=files`).
- **Ohne die Datenbank erreichbar:** `POST /backup/restore` öffnet sie nicht (`_dispatch_post`). Ist sie beschädigt oder neuer als das Programm, zeigt jede Seite, die sie braucht, den Grund und die Wiederherstellung (`PageDatabaseUnusable`,
  `_respond_unusable`; JSON-Routen den Satz). Bei jedem anderen Fehler (gesperrt, keine Rechte) steht dort nur der feste Satz: Eine ältere Sicherung zurückzuspielen, wäre der falsche Rat – nicht aufweichen. Dasselbe gilt, wenn eine
  andere Datei beschädigt ist (`auth.db`): Die Seite gibt es nur für den angemeldeten Benutzer und nur, wenn seine eigene Datenbank betroffen ist (`is_damaged` sieht nach). `tests/test_database_unusable.py`
- **Die ersetzte Datenbank geht dabei nicht verloren:** Lässt sich die bisherige nicht öffnen, liegt sie danach als `JJJJMMTT_ersetzt[_n]_buch.db` bei den Sicherungen (`_keep_unusable_database`; herunterladen und löschen, nicht zurückspielen).
  Nur in ihr steht, was nach der letzten Sicherung dazukam. Aufgehoben wird sie als zweiter Name derselben Datei (braucht keinen Platz), sonst als Kopie. Scheitert beides, wird eine beschädigte trotzdem ersetzt, und die Meldung sagt es;
  eine unversehrte, nur neuere wird dann nicht ersetzt (`SOUND_NOT_KEPT`, auch eine gerade gesperrte) – nicht lockern. Scheitert das Zurückspielen, bleibt keine überzählige Kopie liegen.
- Alter Stand nach `backup/replaced_*`, erst nach Erfolg entfernt (`replaced_*` nie automatisch aufräumen). Über Dateisystemgrenzen kopieren statt umbenennen; `buch.db` zuletzt;
  „vorher löschen“ mit Nur-Datenbank-Sicherung abgelehnt. **Diese Reihenfolgen nie umdrehen.**
- Sicherung und Wiederherstellung sperren sich je Datenverzeichnis (`_exclusive`). Nie gesichert/gelöscht/überschrieben: `backup/`, `users/`, `tests/`, `upload_tmp/` (`_EXCLUDED_DIRS`, EINE Liste für alle drei Wege).
- **Grenzen beim Entpacken** (vor dem ersten Byte, `_check_extract_size`): höchstens 200 000 Einträge (`MAX_RESTORE_ENTRIES`), je Datei 2 GB (`MAX_RESTORE_FILE_BYTES`), und die Summe plus 64 MB (`RESTORE_SPACE_MARGIN`) muss frei sein –
  aus der Liste von 7-Zip (`_check_7z_listing`, `Size` nur aus ASCII-Ziffern) bzw. dem Zentralverzeichnis des zip. Dieselbe Prüfung auf Anzahl und Dateigröße danach am entpackten Baum (`_check_staging`). Feste Sätze (`RESTORE_TOO_MANY` …), nichts am Datenverzeichnis geändert. `tests/test_backup_restore_limits.py`
- **Reste:** Die Seite *Daten* zeigt `backup/replaced_*` (nur echte Ordner, kein Link) und `*.restore_tmp` (nur reguläre Dateien neben ihrem Ziel, die kein Beleg und kein Rechnungsdokument sind; `restore_leftovers`) und entfernt sie nur auf Wunsch:
  `POST /backup/leftovers/remove` (`_ACTION_PATHS`), nur Angehaktes, mit dem Wort `ENTFERNEN`, nie im Demo-Modus, nur unter `_exclusive` ohne Warten, nur Namen aus der frisch gebildeten Liste, ohne einem Link zu folgen; automatisch nie.
  Das Formular nennt die gezeigte Zahl der Zwischendateien (`temp_count`, verstecktes Feld, `_form_int`): Mit Häkchen bei den Zwischendateien muss die frisch gebildete Liste genau so viele nennen, sonst wird nichts entfernt, auch kein Ordner (`LEFTOVERS_CHANGED`); ohne Häkchen zählt die Zahl nicht. `tests/test_restore_leftovers.py`
- **Gemerkte Sitzung:** `POST /backup/create`, `/backup/restore`, `/backup/delete` und `/backup/leftovers/remove` antworten für jeden Benutzer in einer Sitzung mit „Angemeldet bleiben“ 403 mit `pages.FUNCTION_REMEMBERED_TEXT` als Klartext (`_respond_form_result`), vor allem anderen im Handler (nach der Demo-Ablehnung): nichts gelesen, nichts geschrieben, kein Zwischenordner (`auth.remembered_request`, `sicherheit.md`, `tests/test_remember_locks.py`).
- **Meldungen:** Ablehnung = `BackupRefused` (`RuntimeError`; unbekanntes Archiv/Link als Archiv: `BackupNotFound`, zugleich `FileNotFoundError`) mit Klartext – nie Serverpfad, 7-Zip-Ausgabe oder Systemausnahme (nur Server-Log).
  `downloadable_backups` nennt nur reguläre Dateien, keine Ordner oder Links; `_next_archive_path` vergleicht ohne Groß-/Kleinschreibung. Scheitert beim Überschreiben die Datenbank: `OVERLAY_DB_FAILED`; bleibt eine Begleitdatei liegen: `OVERLAY_SIDECARS_LEFT`.
- **Wiederherstellen läuft allein** (`server/dirlock.py`):
  - Jede Anfrage eines angemeldeten Benutzers läuft unter der Lesesperre seines Datenverzeichnisses (`SimpleWebServer._run_locked`; `do_GET`/`do_POST` bestehen nur aus `_gate()` und `_run_locked` – keinen Zweig daran vorbei bauen).
    Ausgenommen `_LOCK_FREE_ROUTES`: `/backup/download`, `/receipts/file` (`_SELF_LOCKING_ROUTES`: nimmt die Lesesperre selbst, nur zum Nachschlagen und Öffnen; gesendet wird ohne sie – unter Windows, wo sich eine geöffnete Datei nicht ersetzen lässt, mit ihr bis zum Ende des Sendens: `_SEND_RECEIPT_UNDER_LOCK`; `belege.md`) und die festen Dateien ohne Daten (`_OPEN_STATIC_ROUTES`: `/buch.css`, `/mobil.css`, die Skripte unter `/js/`, `/favicon.ico`, Manifest und Symbole des Startbildschirms) – nur GET.
  - `handle_backup_restore` (ebenso das Leeren, `stock_reset.reset`) nimmt die ausschließliche Sperre: neue Anfragen sofort 503 mit `Retry-After` (JSON auf `_JSON_ANSWER_ROUTES`); auf laufende wartet es `RESTORE_WAIT_SECONDS` = 30 s, sonst Ablehnung, nichts geändert.
  - Archivprüfung VOR der ausschließlichen Sperre (`backup.has_archive`).
  - Demo-Modus: `DEMO_WAIT_SECONDS` = 2 s, danach `DEMO_COOLDOWN_SECONDS` = 60 s Ruhe – nicht verlängern bzw. streichen.
  - Sperrreihenfolge: `dirlock` außen, `_exclusive` innen – nie umdrehen. Grenze: gilt nur in einem Prozess (nicht: zweiter Serverprozess, Handzugriffe, Umzug beim Start). `tests/test_dirlock.py`

## Sicherungen herunterladen (`GET /backup/download?file=<Name>`)

- Angeboten wird nur, was `backup.downloadable_backups` nennt (Positivliste): Archive, Kopien vor einer Programm-Umstellung (`<Datum>_vor_<Version>[_n]_buch.db`) und ersetzte Datenbanken (`<Datum>_ersetzt[_n]_buch.db`), beide nur herunterladbar; reguläre Dateien direkt in `backup/`;
  nie `restore_*`/`replaced_*`, `.part`/`.tmp`, Verstecktes, Ordner, Links, Pfadanteile. Alles andere: dieselbe 404 ohne Pfad.
- Öffnen mit `O_NOFOLLOW` + `realpath`-Prüfung, kurz unter `_exclusive` (wartet `DOWNLOAD_WAIT_SECONDS` = 5 s, sonst 409). Geliefert **ohne Sperre in Stücken** (`copy_to` je 1 MiB, `SEND_CHUNK`), nie ganz im Speicher;
  Zeitgrenze je Stück `DOWNLOAD_SEND_TIMEOUT` = 120 s; `Cache-Control: no-store`. `Range` überhört, kein `HEAD`; Fehler nach den Köpfen schließt die Verbindung. Ein Dateiname, der sich nicht als UTF-8 schreiben lässt, wird weder gelistet noch geliefert.
- Rein lesend, kein CSRF-Token, aber Herkunftsprüfung (`request_is_same_origin`, fremde `Sec-Fetch-Site` → 403); steht **vor `_open_db()`**. Jeder angemeldete Benutzer, nur eigener Ordner – nicht aus einer Sitzung mit „Angemeldet bleiben“: Dort antwortet die Route für jeden Benutzer 403 als Klartext mit `pages.FUNCTION_REMEMBERED_TEXT` und sendet nie eine Datei; die Prüfung kommt nach der Herkunftsprüfung und vor dem Nachsehen im Ordner (ein unbekannter Name bekommt dieselbe Antwort; `auth.remembered_request`, `sicherheit.md`). Nicht aufweichen. `tests/test_backup_download.py`, `tests/test_remember_locks.py`

## Bestand leeren (`POST /data/reset`)

- Zweck: Werkzeug der Anfangszeit, wenn man mit Importen und Sicherungen probiert – den Bestand des **angemeldeten Benutzers** vor einem
  Neuaufbau leeren (typisch: erneuter Import der WISO-Datenbank). **Alles geht, nur die Einrichtung bleibt** (Entscheidung des Owners;
  passt etwas nicht, hilft die Sicherung davor). `db/reset.py` (nur Datenbank), `server/stock_reset.py` (Sperre, Sicherung, Dateien),
  `handlers.handle_data_reset`, Kasten auf *Daten* (keine Auswahl).
- **Geleert:** alle Zeilen in `Bookings` (Buchungssätze, Bank- und Kassenbewegungen, auch von Hand erfasste) samt `BankTransactionDetails`,
  `BookingExports`, `BookingSources`, `BookingTaxDates`, `YearEndBookings`, `BookingDocuments`; alle `InvoicePayments`; Anlagen samt AfA-Plan; alle Rechnungen und Angebote samt Positionen,
  `InvoiceCorrections`, `InvoiceDocumentVersions` – auch versendete/gesperrte; Belege samt Lesungen; Arbeitszeiten; Fahrten; alle Kontakte
  außer `ContactType = 'own'` (eine eigene Person verliert nur die Zuordnung zu einer fremden Firma). Danach ist `Bookings` leer: Der
  WISO-Datenbank-Import fragt nicht nach (`wiso_import_stock`).
- **Zähler aller Nummernkreise auf 0** (Format, Buchstabe, Präfix bleiben) – ausdrücklich auch die Nummer einer gelöschten, schon
  versendeten Rechnung (Entscheidung des Owners für dieses Werkzeug; abweichend von „Nummer nie frei“ in `rechnungen.md`/`belege.md`).
- **Bleibt:** eigene Firma bzw. Person (samt Adressen, DATEV-Nummern, Logo), Zahlungskonten, Kontenrahmen (mit eigenen Anpassungen),
  Kategorien, Artikel, Anlagenkategorien, Steuerschlüssel/-sätze, Einstellungen, die Nummernkreise selbst; `sqlite_sequence` bleibt (IDs
  zählen weiter, `Fassungen/<ID>` gehört nie einer neuen Rechnung). `db.reset.TABLES` ordnet jede Tabelle zu (`empty`/`own`/`counters`/
  `keep`) – eine neue Tabelle muss dort eingeordnet werden (`tests/test_stock_reset.py`).
- **Ablauf, Reihenfolge nicht umdrehen:** Demo → 403; kein Administrator (`auth.admin_tools_allowed`) → 403 (ein Administrator in einer Sitzung mit „Angemeldet bleiben“: derselbe Status mit dem festen Satz `pages.FUNCTION_REMEMBERED_TEXT`); Feld `confirm_word` nicht genau
  `LEEREN` → Meldung, nichts geändert. Dann `dirlock.exclusive` (wie Wiederherstellen, eigene Ablehnungstexte `stock_reset.LOCK_TEXTS`), darin
  **nacheinander** Vollsicherung (`create_backup(…, 'all', intact=True)`; scheitert sie, ließe sie sich nicht zurückspielen, ist das
  Archiv unlesbar oder fehlt darin `buch.db`: `ResetRefused`, nichts gelöscht) → `reset_stock` in EINER
  Transaktion (`BEGIN IMMEDIATE`, Fremdschlüssel an; ein Verweis, der danach neu ins Leere zeigt: `ResetRefused`, Rollback; ein schon
  vorher kaputter hält nicht auf) → Replay-Log nach dem Commit → **erst dann Dateien**.
- **Dateien** nur, wenn sie im Archiv stehen (`Created.members`; eine, die sich nicht lesen ließ, fehlt dort), und
  nur über die Prüfstellen: Rechnungen/Angebote `stored_invoice_path` + `remove_document_file` (Dokumentordner, nie
  „Fassungen“, nicht wenn ein anderer Beleg sie führt), Belege `receipt_files.remove_receipt_file` (nur `Belege/<Jahr>/<Name>`; was
  dieser erste Durchgang liegen lässt – Ordner des Kontoauszug-Imports, `Documents/`, „Fassungen“ –, räumt der letzte Schritt unten auf).
  Scheitert eine Datei, bleibt sie liegen (gezählt, Server-Log; eine Rechnungs- oder Angebotsdatei, die danach noch liegt, nennt die
  Meldung eigens). Pfade mit „..“ gelten nie als gesichert. Dann gehen die Ergebnisdateien der WISO-Importe
  und die **Protokolle** (`stock_reset.LOG_FILES`: `sql_operations.log`/`.sql` samt rotierten, gepackten Vorgängern; Entscheidung des
  Owners, abweichend von „rotierte Protokolle werden nie gelöscht“) – nur direkt im Datenordner, nur Dateien, nur was im Archiv steht.
  Zurückspielen der Sicherung (beide Arten) bringt sie wieder.
- **Zuletzt der ganze Datenordner** (seit 2.11.4, `stock_reset._sweep`; Entscheidung des Owners: „keinerlei Reste im Dateisystem“, der
  Neuaufbau soll nicht von Hand nachräumen müssen): Es bleiben allein die Datenbank samt Begleitdateien (Name aus `db.db_name`,
  `DB_COMPANIONS`), `logos/` (`KEEP_DIRS`) und was die Sicherung nie anfasst (`backup._EXCLUDED_DIRS`: `backup/` mit den Sicherungen,
  `users/`, `tests/`, `upload_tmp/`). Alles andere geht – Belege samt Kontoauszügen (`Belege/<Jahr>/Konten`, `…/general`), `Documents/`,
  Rechnungs- und Angebotsdokumente samt „Fassungen“, `pending_imports/`, `db-export.sql`, Kopien der Datenbank, jede andere Datei –, aber
  nur, was im Archiv steht, und nie über einen Link hinaus: Von den Links direkt im Datenordner wird nur `Belege/` geleert (auf einem
  anderen Laufwerk, `DEPLOYMENT.md`), der Link selbst bleibt; jeder andere Link (auch eine Windows-Verzeichnisverbindung) bleibt samt Ziel
  unangetastet – die Sicherung folgt Links und gäbe sonst einen fremden Ordner zum Löschen frei. Ein Link weiter
  unten wird nur selbst entfernt. Leer gewordene Ordner gehen mit.
  `files_kept` zählt jede liegengebliebene Datei einmal (nach beiden Durchgängen, nach dem, was wirklich noch liegt).
- **Neuaufbau danach** (Text `RESET_NEXT` auf *Daten*): zuerst der Import der WISO-Datenbank, Kontoauszüge oder CSV-Exporte nur für
  Zeiträume, die die WISO-Datenbank nicht enthält.
- **Meldung:** `?reset=ok&msg=` mit Zahlen und dem Namen der Sicherung (`stock_reset.summary`), sonst Klartext von `ResetRefused`/Sperre
  oder `RESET_FAILED` – nie Ausnahmetext oder Pfad. Nicht aufweichen.

## Seite „Daten“ und About

- `/miscellaneous` („Daten“): Import, Export, Sicherung, Wiederherstellung, Bestand leeren (nur Administratoren, nicht im Demo-Modus; unter
  der Wiederherstellung; in einer Sitzung mit „Angemeldet bleiben“ stehen dort Titel und der Satz `pages.FUNCTION_REMEMBERED_TEXT` statt des Formulars), Prüfung der Zahlungszuordnungen. In so einer Sitzung zeigen auch die Kästen *Datensicherung* (ohne Liste und Verweise), *Wiederherstellung* und *Reste* den Satz statt der Formulare, Verweise und Skripte – für jeden Benutzer; der Kasten *Reste* nennt weiter, was da liegt, ohne Kästchen und Formular. Die Kästen mit Befunden bleiben. *About*: Datenbank-Übersicht (`Database.get_table_statistics`, Tabellennamen als Bezeichner in Anführungszeichen);
  SQL-Konsole und DB-Export nur für `auth.sql_console_allowed` (`PageAbout(db, query)`); ein Administrator in einer Sitzung mit „Angemeldet bleiben“ sieht an ihrer Stelle den festen Hinweis `pages.CONSOLE_REMEMBERED_TEXT` (`auth.sql_console_remembered`, `sicherheit.md`).
- **Zahlenspalten:** Eine Zahlenspalte (deklarierter Typ `INTEGER` oder `REAL`, `db.core.NUMBER_TYPES`) nimmt in SQLite jeden Wert; über die Masken entsteht dort kein Text, wohl aber über eine zurückgespielte Sicherung oder die SQL-Konsole. Der Kasten *Werte, die keine Zahlen sind* (`pages_miscellaneous._numbers_box`, `Database.non_numeric_values`) steht auf *Daten* nur, wenn so ein Wert da ist – auch im Demo-Modus – und nennt Tabelle, Spalte und Zahl der Zeilen, nie einen Wert.
  - **Was zählt:** jeder Wert, der laut `typeof` Text oder Binärdaten ist – auch leerer Text (`''`, nur Leerzeichen, Tabulator, Zeilenumbruch, Wagenrücklauf): Er lässt dieselben Seiten scheitern wie anderer Text. Die Fundzeile nennt ihn mit „, davon *m* mit leerem Text“ (`Database.non_numeric_values` liefert je Spalte `(Tabelle, Spalte, Anzahl, davon_leer)`). NULL zählt nicht. Eine frische, eine umgestellte und die Demo-Datenbank haben nach dem Laden keinen Fund.
  - Nur melden: kein Knopf, keine Aktion, nichts wird gesperrt oder geändert (Berichtigen über die SQL-Konsole oder eine frühere Sicherung). Namen stehen maskiert da (sie können aus der SQL-Konsole stammen). Lässt sich eine Tabelle nicht lesen, steht sie mit Namen und Art des Fehlers im Server-Log, nie in der Seite.
  - *Daten* und *About* (SQL-Konsole) laden mit Text in jeder Zahlenspalte; kann die Prüfung der Zahlungszuordnungen dann nicht rechnen, steht `PAYMENT_CHECK_FAILED` da. `ensure_kasse_exists` legt keine Kasse an, wenn es ein Konto namens „Kasse“ gibt (auch mit Text in `IsCash`). `tests/test_stock_number_check.py`
- **Trigger und Sichten, die nicht von der App stammen:** Ein Trigger kann jede spätere Buchung verändern; er und eine Sicht entstehen nicht über die Masken, sondern über die SQL-Konsole oder eine zurückgespielte Sicherung. Der Kasten (`pages_miscellaneous._foreign_objects_box`, `Database.foreign_schema_objects`) steht auf *Daten* nur, wenn es so ein Objekt gibt – auch im Demo-Modus –, nennt je Objekt eine Zeile (`Trigger <Name> an Tabelle <Tabelle>`, `Sicht <Name>`) und einen Hinweis, nie den SQL-Text eines Objekts. Nur melden: kein Knopf, nichts wird gesperrt oder entfernt (Prüfen und Entfernen über die SQL-Konsole). Namen stehen maskiert da (frei wählbar).
  - **Was die App selbst anlegt**, bestimmt die Funktion aus dem Schema, nie aus einer Liste von Hand: `Database._app_schema_objects` liest die Trigger und Sichten einer frisch eingerichteten Datenbank im Speicher (`initialize_database` auf einem benannten Speicher mit gemeinsamem Cache, ohne Datei), einmal je Prozess gebildet und gemerkt (Größenordnung Millisekunden). Je Seitenaufruf kostet die Prüfung eine Abfrage auf `sqlite_master`. Verglichen werden Art, Name und Tabelle; ein Objekt mit dem Namen `sqlite_…` zählt wie jedes andere (SQLite hat keine internen Trigger oder Sichten, so ein Name entsteht nur über `PRAGMA writable_schema`), die Schattentabellen virtueller Tabellen kommen nicht vor (das sind Tabellen). Scheitert die Abfrage oder die Einrichtung der Referenz, bleibt die Liste leer (die Referenz wird dann nicht gemerkt, der nächste Aufruf versucht es wieder) und der Fehler steht im Server-Log. `tests/test_foreign_schema_objects.py`; der Namenstest mit der Nutzlast des Durchlaufs steht in `tests/test_output_sweep.py`.
- **DB-Export** `POST /db_export`: prüft das Recht selbst (`auth.admin_tools_allowed`; 403 `DB_EXPORT_REFUSED`, in einer Sitzung mit „Angemeldet bleiben“ 403 mit `pages.FUNCTION_REMEMBERED_TEXT`; nichts geschrieben), leitet auf `/about?export=ok&tables=N&rows=M` bzw. `export=error`; Zahlen streng gelesen (`pages.export_message`, nur Ziffern).
  `Database.export_to_sql`: Namen als Bezeichner in Anführungszeichen, Werte als Literale (`_sql_identifier`, `_sql_literal`, Binär `X'…'`) – ein Tabellenname wird nie ein eigener Befehl.
- **Sicherungen löschen** `POST /backup/delete` (`_ACTION_PATHS`, Feld `file`, Frontend `appConfirmPost`): nur, was `downloadable_backups` nennt (`backup.delete_backup`: reiner Dateiname, reguläre Datei in `backup/`, `realpath`, nie `restore_*`/`replaced_*`,
  Teildateien, Ordner, Links; sonst dieselbe Meldung wie beim Download); unter `_exclusive` (läuft Sicherung/Wiederherstellung: abgelehnt ohne Warten); Demo 403 (`BACKUP_DELETE_DEMO_REFUSED`).
  Meldung nennt nur den Namen aus der Liste, nie Pfad/Ausnahmetext; der Vorspann steht fest im Skript, `msg` trägt nur Name bzw. Grund.
- Nicht aufweichen. `tests/test_data_page_cleanup.py`
