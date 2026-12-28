# Kontoauszug-Import und WISO-Datenübernahme

## Kontoauszug-Import (CAMT + PDF + CSV)

- Ein Weg für alle Formate: `importers/` liefern `BankStatement` (`base.py`) → `server/upload_handler.py` → Vorschau
  `server/import_preview.py` → bestätigen. Nur CAMT füllt die Zusatzfelder einer Bankbewegung (`importers.base.DETAIL_FIELDS`: Valuta, Bankreferenz,
  End-to-End-Referenz, Mandatsreferenz, Gläubiger-ID); `StatementTransaction.as_dict` nimmt sie nur auf, wo sie einen Wert haben (PDF, CSV und ältere
  Importdateien behalten ihre Schlüssel). Jeder Wert geht durch `clean_bank_text`/`clean_value_date`: Platzhalter der Bank, mehr als 35 Zeichen, Steuerzeichen
  und ein Datum, das es nicht gibt, bleiben leer. Der Import schreibt sie mit der Bankzeile nach `BankTransactionDetails` (`insert_booking(bank_details=…)`, EINE
  Transaktion); die Maske der Bankbewegung zeigt sie nur zum Lesen, kein Schreibweg der Masken fasst die Tabelle an.
- Ablage der Seite *Buchungen*: `#dropZone`/`#fileInput`/`#uploadStatus` stehen im Bereich, den `openEditForm` austauscht. Hörer
  an `document.body`, Elemente bei jedem Ereignis neu suchen; nie ein Hörer oder eine Konstante an diesen Elementen
  (`tests/test_statement_upload_listeners.py`).
- **Es gibt EINE Vorschau, und keine Karte verschwindet still:** Ein Upload wartet, solange ein Import läuft (`importBusy`); solange Karten offen sind (`openCards`), ersetzt er sie erst
  nach einer Rückfrage; während er läuft, ruhen Importieren und Verwerfen (`lockPreview`). Kam kein Kontoauszug mit Umsätzen an, bleiben die offenen Karten stehen, darüber steht nur, was
  mit den Dateien war (`#uploadNotes`). `tests/test_statement_upload_over_preview.py`
- Die Vorschau baut ihre Karten mit `createElement`/`textContent` (`renderCard`), nie mit `innerHTML`.
- **Zwischenablage der Vorschau** (`pending_imports/`, `document_parser.save_parsed_data`):
  - Die Kennung ist `secrets.token_hex(16)` (32 Hex-Zeichen) und zugleich der Dateiname `<Kennung>.json`; geschrieben wird mit `O_EXCL` und
    `O_NOFOLLOW`, nur für den Eigentümer lesbar – zwei Uploads teilen nie eine Datei. Der Name der hochgeladenen Datei steht nur im Inhalt.
  - Bestätigen und Verwerfen finden genau diese Kennung (`pending_import_path`: Länge und Zeichen geprüft, reguläre Datei, kein Link); ein Teil, ein
    Zusatz, ein Pfad oder Großbuchstaben ergeben beim Bestätigen 404 `IMPORT_NOT_FOUND`, wie jede unbekannte Kennung. Das Zurückschreiben nach
    einem Teilimport ersetzt die Datei in einem Schritt (`rewrite_pending_import`).
  - **Je Beleg EINE Transaktion, Bestätigungen nacheinander:** Einordnen (Duplikate), Anlegen und Nachtragen der Texte sehen denselben Stand (`BEGIN IMMEDIATE`).
    Derselbe Auszug, zugleich in zwei Fenstern bestätigt, entsteht einmal; scheitert ein Umsatz, entsteht keiner des Belegs. Bestätigen und Verwerfen warten
    aufeinander (`handlers._IMPORT_LOCK`). `tests/test_confirm_import_once.py`
  - „Verwerfen“ entfernt die Datei: `POST /import/discard` (JSON `{"importId"}`, `_JSON_PATHS` + `_POST_ONLY_JSON_PATHS`; Antwort 200, auch wenn sie
    schon fehlt; ungültige Kennung 400; im Demo-Modus 403).
  - Ein Upload räumt vorher die Vorschauen weg, die seit `PENDING_MAX_AGE` = 7 Tagen nicht geändert wurden (`sweep_pending_imports`: nur Namen einer
    Vorschau, ein Link nur selbst, ein Ordner nie). `tests/test_pending_imports.py`

### Mehrere Auszüge in einer PDF

- Jede Seite nennt in ihrem Kopf ihren Auszug; `pdftext.statement_sections` beginnt einen neuen, wo eine Seite ein Merkmal ANDERS nennt als die Seiten davor – oder wo dieselbe Seite zum
  zweiten Mal kommt, gleich bis auf die Uhrzeit (derselbe Auszug doppelt in der Datei). Was eine Seite nicht nennt, trennt nie: Eine Seite ohne Kopf (Hinweisseite) bleibt beim Auszug vor ihr. Gelesen wird nur der Kopf,
  nie der Zweck einer Buchung.
  - Volksbank (`vbr.page_head`): Nummer und Erstellungsdatum; Kontonummer und IBAN **nur auf Blatt 1** – ein Folgeblatt trennt sich nie wegen seines Kontos ab.
  - DKB (`document_parser._dkb_page_head`): Nummer, Zeitraum, Kontonummer, IBAN – nur von einer Seite mit Spaltentiteln oder einer Buchung; eine Anlage nennt andere Zeiträume.
- **Konto, Datum und Jahr kommen aus dem Kopf der Seiten mit Tabelle** (`_head_text`, `_dkb_head_text`), nie aus einer fremden Seite davor (Brief, Anlage) und nie aus dem Zweck der ersten
  Buchung: Sonst stünden die Umsätze auf dem falschen Konto. Bei der Volksbank zählt für das Konto nur die erste dieser Seiten. Ohne IBAN im Kopf `no_iban`. Buchungszeilen auf einer Seite ohne die Tabelle der Volksbank (der Auszug einer anderen Bank in derselben
  Datei) ergeben `unparsed`.
- Jeder Auszug wird für sich gelesen – Jahr, Konto, Belegdatum, Saldoprüfung aus seinen eigenen Seiten – und bekommt seine Karte („Name (Auszug 2)“, wie bei CAMT). Im Ergebnis stehen die weiteren
  in `following` des ersten (`BankStatement.following`); bei EINEM Auszug fehlt der Schlüssel. Bricht das Lesen eines DKB-Auszugs ab, werden die übrigen trotzdem gelesen.
- Die Datei wird einmal abgelegt, nach dem Belegdatum des ersten. Für die Duplikate zählen die Auszüge wie einzelne Dateien.
- `tests/test_statement_several_in_one_file.py`

### CAMT und PDF

- CAMT (`importers/camt.py`): gelesen werden der Kontoauszug camt.053 (`BkToCstmrStmt`/`Stmt`) und der Kontobericht camt.052
  (`BkToCstmrAcctRpt`/`Rpt`, die Umsatzabfrage zwischen zwei Auszügen) – nur der Rahmen unterscheidet sich (`CONTAINERS`), alles
  darunter liest `_statement_from` für beide gleich. Ein Dokument mit mehr als einem Rahmen (oder Auszügen der anderen Art im Rahmen) wird
  abgelehnt. Ein Zwischensaldo eines Berichts wird nie als Anfangs- oder Schlusssaldo gelesen: Fehlt `OPBD`/`PRCD` oder `CLBD`, steht
  `no_balance`. Gebucht ist nur der Status `BOOK` (`Sts`, `Sts/Cd`, `Sts/Prtry`); ohne Statusangabe gilt ein Umsatz im Auszug als gebucht,
  im Bericht nicht (`STRICT_STATUS`: er kann vorgemerkte Umsätze tragen) – Befund `skipped_status`. Die Umsätze eines Berichts kommen im
  Auszug wieder; die Duplikaterkennung fängt sie, soweit Konto, Buchungstag und Betrag gleich sind. `tests/test_camt_report.py`
- Verwendungszweck: der freie Text (`Ustrd`), sonst die Angabe der Bank (`AddtlTxInf`, `AddtlNtryInf`), dahinter die Nummern eines strukturierten Zwecks (`Strd`: `CdtrRefInf/Ref`,
  `RfrdDocInf/Nb`). Sie stehen HINTER der Angabe, damit der Text eines früheren Imports ihr Anfang bleibt und der Text-Backfill ihn ergänzt.
- Eine beschädigte Datei (XML, ZIP, unbekannte Kodierung) ist ein Fehler DIESER Datei mit festem Satz (`CamtError`, sonst `CAMT_UNREADABLE`); der Befund des Parsers steht nur im Server-Log.
- Storno-Richtung = `CdtDbtInd`; Saldoprüfung exakt in Decimal/Minor Units; DTD/Entities abgelehnt
  (`importers/safe_xml.py`, `parse_untrusted_xml`, auch von der Belegerkennung genutzt); ZIP nur im Speicher mit Grenzen;
  Beträge ≥ 10¹² sind Fehler. Diese Schutzmaßnahmen nicht aufweichen.
- Nennt ein CAMT-Auszug irgendwo eine andere Währung als Euro: keine Umsätze, nur Befund `foreign_currency`
  (`_statement_currency`). **Nur `TxDtls/Amt` teilt eine Sammelbuchung auf** (`_tx_amount`), nie `AmtDtls` – nicht ändern, ohne
  die Duplikaterkennung mitzuziehen.
- Zusatzfelder (`_build`): Valuta `Ntry/ValDt`; Bankreferenz `Ntry/AcctSvcrRef` **nur auf Ebene des Umsatzes** (alle Teile einer Sammelbuchung teilen sie, und sie
  bleibt, wenn eine Sammelbuchung als ein Umsatz gelesen wird); End-to-End- und Mandatsreferenz aus `TxDtls/Refs`; Gläubiger-ID = erstes `Othr` mit Schema `SEPA`
  unter `RltdPties/Cdtr` (Form .02/.04 und .08, `_creditor_id`).
- Saldoprüfung für alle Formate: `pdftext.find_balances` (lineare Laufzeit), `plausibility.check_balance`; `balance` = stimmt
  nicht, `no_balance` = nicht gefunden – nichts wird geraten.
- Der Betrag am Zeilenende eines Volksbank-Auszugs wird in linearer Laufzeit gelesen (`_AMOUNT`, `tests/test_vbr_amount.py`).
- Volksbank-PDF: Jahr nur aus dem Kopf (`header_year`, sonst `no_year`). Nennt der Auszug den Tag des alten Kontostands und den seiner Erstellung, liegt jede Buchung dazwischen, im Auszugsjahr
  oder im Jahr davor oder danach (`_booking_date`); fehlt der alte Kontostand, gehört eine Buchung nach der Erstellung ins Vorjahr. **Für beide Banken** (`pdftext.day_in_period`): Ein Tag außerhalb
  des Zeitraums zählt höchstens 31 Tage daneben (`MAX_DAYS_AFTER_DOCUMENT`), sonst bleibt er leer, ebenso wenn zwei Jahre gleich gut passen;
  nicht existierendes Datum = `None` (Befund `date`, Vorschau `incomplete`), nie das heutige; Buchungskopf ohne lesbaren Betrag
  = `unparsed`. **Jede Zeile zwischen zwei Buchungsköpfen gehört zur Buchung** – auch „4711“, „Blattner GmbH“ oder „Bitte beachten Sie …“: Kopf und Fuß jeder Seite sind vorher ab (`page_parts`; der
  Fuß steht hinter der letzten Buchung der Seite, zuunterst: genau zwei Nummern, der Schlüssel „K…“, die Fußnote – eine Zahl darüber gehört noch zur Buchung; ohne die Fußnote fallen nur die
  Nummern mit ihrem Schlüssel weg). Ausgenommen sind Saldozeilen, Strichzeilen (U+2500–U+257F), Verweise am Seitenwechsel („Übertrag auf Blatt 2 …“, `_CARRY_LINE`) und die
  Formularnummern, die auf den Seiten dieses Auszugs im Fuß stehen (`form_numbers`) – erkannt am Fuß, nie an ihrer Form. Die IBAN der Gegenseite liest `pdftext.find_foreign_iban` wie bei der DKB (unten).
  Eine Zeile „Abschluss …“ macht die Bank zum Empfänger – bei einer Zahlung (`_PAYMENTS`) nur, wenn sie einen Tag nennt.
  `tests/test_document_parser.py`. `daterange` meldet auch ein Datum mehr
  als 31 Tage NACH dem Belegdatum (`MAX_DAYS_AFTER_DOCUMENT`). Ein als Auszug erkanntes PDF ohne Umsätze ist eine Warnung, kein
  Beleg. Texte fest in `FILE_WARN_LABELS`.
- DKB-PDF (`DocumentParser.parse_bank_statement_dkb`): Jahr nur aus dem Zeitraum im Kopf (`_dkb_year_range`, sonst `None`: Die Buchungen
  tragen dann das laufende Jahr, und der Auszug trägt `no_year`). Über den Jahreswechsel entscheidet der Zeitraum selbst (`_dkb_booking_date`, `day_in_period`): ein Tag,
  den er zweimal enthält (ein Jahr und länger), bleibt leer. Jede Zeile zwischen zwei Buchungsköpfen gehört zur Buchung, auch eine Überweisung an die Bank selbst: Salden, Fußzeile und Zeilen des
  Vordrucks gibt es nur hinter der letzten Buchung einer Seite (`_dkb_page_lines`, `_DKB_FORM_LINE`); beide Salden mit ihren Beträgen beenden die Seite immer (`_DKB_BALANCE_BLOCK`). Nicht existierendes Datum = `None` (Befund `date`, Vorschau `incomplete`),
  nie das heutige; bricht das Lesen mitten im Auszug ab, bleibt das Gelesene mit dem Befund `parse_error`
  (`tests/test_dkb_pdf_dates.py`). Die Spalte (Belastung oder Gutschrift) liest der Leser an der Lage des Datumsworts in der
  Datumsspalte ab: Eine Zeile verbraucht das nächste Datumswort nur, wenn es ihren Buchungstag nennt (`own_top`). Ein Buchungskopf ohne
  lesbaren Betrag verbraucht seines also, eine Detailzeile, die nur wie ein Kopf aussieht, keines – beide ergeben `unparsed`, ebenso Zeilen
  vor der ersten Buchung des Auszugs. Empfänger und Zweck enden am ersten technischen Feld (`_dkb_cut_fields`): `IBAN` nur am Wortanfang
  und vor einem Wert seiner Form, `BIC` am Wortanfang mit Doppelpunkt oder vor einem Wert seiner Form, ein Schlüssel mit Doppelpunkt
  (`EREF:`) und das bloße `REF` nur am Wortanfang, ein Schlüssel mit Pluszeichen (`EREF+`, `SVWZ+`) auch an den Text geklebt – nie
  mitten in einem Wort und nie aus dem Ende eines Worts und dem Anfang des nächsten. Im Zweifel bleibt der Text
  (`tests/test_dkb_pdf_bookings.py`). **Betrag:** am Zeilenende, deutsch mit Komma und zwei Stellen, Tausenderpunkte wahlweise
  („1.234,56“ und „1234,56“), und nur als ganze Zahl – nie das Ende einer längeren (`_DKB_AMOUNT_AT_END`). Endet ein Buchungskopf wie ein
  Betrag, ohne einer zu sein („12.34,56“, „12,5“), ist das ein Betrag, der sich nicht lesen lässt: `unparsed`, wo auch immer die Zeile
  steht – nie eine Buchung, nie die Fortsetzung der Vorseite; was danach auf der Seite steht, gehört zu dieser Seite. **Eigenes
  Datumswort:** Eine Buchung nimmt das nächste Datumswort nur, wenn es ihren Tag nennt UND auf seiner Höhe ein Wort mit ihrem Betrag
  steht – nie das einer Buchung desselben Tags mit anderem Betrag. **Spalte ohne eigenes Datumswort:** Sie wird an den Betragswörtern abgelesen:
  Alle Wörter der Seite mit diesem Betrag, wo sie auch stehen, liegen auf derselben Seite der Spaltengrenze (`_DKB_CREDIT_X0`); sonst
  bleibt der Betrag leer (`amount`, Vorschau `incomplete`, am Auszug `no_balance`) – das Vorzeichen wird nie aus der Art der Buchung
  geraten. **IBAN der Gegenseite** (`pdftext.foreign_iban`, beide Banken): hinter dem Feldnamen `IBAN`, ganz – auch in Gruppen gedruckt –, sie endet
  am Ende einer Gruppe und wird nie auf eine Länge geschnitten; für ein Land der Tabelle (`IBAN_LENGTHS`) in genau dessen Länge,
  für jedes andere nur, wenn sie mindestens zur Hälfte aus Ziffern besteht und genau EIN Gruppenende passende Prüfziffern ergibt; ohne passende Prüfziffern leer.

### PDF im Kindprozess lesen – nicht aufweichen

- **Eine hochgeladene PDF liest nie der Serverprozess** – weder der Import der Seite *Buchungen* (`upload_handler` → `DocumentParser.process_and_organize`) noch das Datum beim Upload
  der Seite *Belege* (`receipt_files.receipt_date`, `belege.md`). Beide rufen `document_parser.parse_document_isolated(name, data)`: Es startet `python -m importers.worker` (derselbe
  Interpreter, Projektordner als Arbeitsordner, ohne `-I`) über den gemeinsamen Läufer `childproc.run` (Zeitlimit, begrenzte Ausgabe, knappe Umgebung: `sicherheit.md`, *Kindprozesse*).
  Weder `pdfplumber` noch `DocumentParser.parse_document` laufen im Serverprozess; `tests/test_statement_read_isolated.py` (`test_only_the_parser_packages_read_a_pdf…`) hält fest, dass
  außerhalb von `importers/document_parser.py`, `importers/` und `receipt_reading/` keine Stelle eine PDF selbst liest.
- **Protokoll:** eine JSON-Kopfzeile `{"name", "timeout", "memory"}` und danach die Bytes der Datei über stdin. Das Kind bekommt keinen Pfad des Servers: Es legt die Bytes selbst in einer neuen Datei
  in einem eigenen Temp-Ordner ab (Name = der bereinigte Basisname, an dem die Importer die Bank miterkennen; ein Pfad, `.`, `..`, NUL oder ein Name über 255 Zeichen ist keine Anfrage, Code 2), ruft
  `DocumentParser.parse_document` und schreibt GENAU dessen Ergebnis als ein JSON-Objekt auf stdout; den Temp-Ordner entfernt es am Ende. Als Erstes nach der Kopfzeile setzt es unter POSIX `RLIMIT_AS`
  (`memory`) und `RLIMIT_CPU` (Zeitlimit + 5 s; `childproc.limit_memory`/`limit_cpu`, dieselben wie beim Worker der Belegerkennung); unter Windows gibt es `resource` nicht, dort schützt allein das Zeitlimit.
  **Nach dem Lesen prüft das Kind seinen Spitzenverbrauch** (`childproc.peak_memory`, Linux `VmPeak`): Hat der Adressraum die gesetzte Grenze bis auf `importers.worker.MEMORY_RESERVE` = 64 MiB erreicht, gilt das
  Ergebnis als nicht vertrauenswürdig – kein Ergebnis auf stdout, Rückgabecode 3 (`EXIT_MEMORY`), der Server meldet `memory_or_crash`. Scheitert eine Anforderung von höchstens dieser Größe, liegt der Spitzenwert über
  „Grenze minus Reserve“, wo auch immer der Fehler danach verschluckt wird; gemessen bleibt er bei einer gescheiterten Anforderung 0,02 bis 0,44 MiB unter der Grenze, ein gewöhnlicher großer Lauf (640 Seiten 89 MiB,
  ein Scan von 190 MB 246 MiB) liegt weit unter der Schwelle von 448 MiB. Wo es keine Grenze oder keine Messung gibt (Windows, kein `/proc`), entfällt die Prüfung.
  Der Läufer legt dem Kind außerdem einen leeren, privaten Ordner als temporäres Verzeichnis an (`TMPDIR`/`TEMP`/`TMP`) und entfernt ihn in jedem Ausgang – auch wenn das Kind beendet wurde.
- **Treue:** Was zurückkommt, ist Wert für Wert und Typ für Typ das Ergebnis von `parse_document` im selben Prozess (`importers/wire.py`): `None`, `bool`, `int`, `float`, `str`, `list`, `dict` mit Textschlüsseln
  tragen sich selbst, dazu ausdrücklich `datetime` (ohne Zeitzone), `date`, `Decimal` und die nicht endlichen `float`; kein `default=str`. Ein Text kommt Zeichen für Zeichen unverändert an: Ein Text mit
  Surrogaten (einzelne Hälften eines Paars) steht als eigene Typangabe da, denn im JSON-Text wären zwei benachbarte Einzelsurrogate EIN Zeichen; ein Schlüssel mit Surrogat ist ein Fehler. Ein Typ, den die Kodierung nicht
  kennt, beendet das Kind mit einem Fehler (nie ein still veränderter Wert); der Dekodierer lehnt alles ab, was die Kodierung nicht schreibt. Die Regeln der Importer, die Saldoprüfung und die Ablage sind dieselben: Das Ablegen (`organize_file`), die
  Vorschau und alles Schreiben bleiben im Serverprozess. `tests/test_statement_wire.py`, `tests/test_statement_read_isolated.py` (Ergebnis gleich für beide Banken, Warnungen, Saldo-Abweichung, mehrseitig,
  Dokument ohne Auszug, kaputte Datei), `tests/test_statement_upload_preview.py` (Vorschau und Ablage Wert für Wert).
- **Grenzen** (Modulkonstanten in `document_parser`, bei jedem Aufruf gelesen – die Tests verkleinern sie): `STATEMENT_READ_TIMEOUT` = 120 s (hart), `STATEMENT_MEMORY_LIMIT` = 512 MiB Adressraum,
  `STATEMENT_MAX_FILE_BYTES` = 200 MiB (wie `MAX_UPLOAD_BODY`), `STATEMENT_MAX_OUTPUT_BYTES` = 32 MiB (höchstens 64 MiB). **Die Leser geben jede Seite nach dem Lesen frei** (`page.close()`, bei VBR, DKB und
  dem Text): Der Adressraum hängt nicht von der Seitenzahl ab (ohne die Freigabe hielte pdfplumber jede Seite bis zum Ende, rund 9 MiB je Seite Text); das Ergebnis ist dasselbe (`tests/test_statement_read_isolated.py`,
  `test_releasing_the_pages_does_not_change_a_result`). Gemessen am echten Worker (`make_pdf`, Zeit und größter Adressraum): Auszug über 200 Seiten mit 4400 Buchungen 9 s, 73 MiB; dicht (15 Buchungen je Seite) 200, 400
  und 640 Seiten 17, 34 und 55 s, 74, 80 und 89 MiB; DKB über 200 Seiten 11 s, 71 MiB; 200 Seiten reiner Text 12 s, 78 MiB (400 Seiten: 25 s, 83 MiB); ein Scan von 190 MB 0,5 s, 246 MiB; eine einzelne Seite mit 100 000 Zeichen 270 MiB (rund 2 KiB je Zeichen; eine gewöhnliche Seite hat wenige Tausend); das Ergebnis bis 1,9 MB
  (640 Seiten). Der Interpreter mit seinen Paketen belegt allein rund 63 MiB. Die Speichergrenze liegt beim 6,5-fachen des Auszugs über 200 Seiten (78 MiB) – mindestens fünffach, höchstens 4 GiB –, das Zeitlimit beim mindestens Siebenfachen.
  **Die Grenze eines Aufrufs** ist `min(STATEMENT_MEMORY_LIMIT, max(childproc.MEMORY_LIMIT, Hälfte des Arbeitsspeichers))` (`document_parser._memory_limit`, der Arbeitsspeicher über `os.sysconf`; lässt er sich
  nicht bestimmen, gilt die Konstante). Mit den ausgelieferten Werten (512 MiB; Standard des Läufers 768 MiB) ist sie auf jedem Rechner dieselbe; die Hälfte des Arbeitsspeichers wirkt erst, wenn die Konstante über
  `childproc.MEMORY_LIMIT` liegt.
- **Höchstens EIN lesendes Kind zugleich je Serverprozess** (`document_parser._read_lock`; für beide Wege, Import der Seite *Buchungen* und Beleg-Upload): Parallele Uploads belegten sonst je bis zu `STATEMENT_MEMORY_LIMIT` und 120 s. Ein zweiter Aufruf wartet auf das
  Ende des ersten und liest danach, mit seinem eigenen Ergebnis. **Die Wartezeit zählt in das Zeitlimit des Aufrufs** (`timeout`, Standard `STATEMENT_READ_TIMEOUT`): Dem Kind bleibt, was übrig ist; reicht die Zeit nicht, bis die Sperre frei wird (oder ist sie danach verbraucht), endet der
  Aufruf mit `busy` (nicht `time`: Es lief kein Kind, die Datei wurde nicht gelesen) – auf der Seite *Buchungen* mit `STATEMENT_BUSY`, beim Beleg-Upload als „kein Datum, kein Auszug“ mit dem Grund `busy` im Log. Wer nicht zum Zug kam, gibt die Sperre nicht frei, und in jedem Ausgang (auch bei einer Ausnahme im Aufruf) ist sie wieder frei. Die Sperre der
  Belegerkennung (`receipt_reader._read_lock`) wartet nicht, sie antwortet sofort mit `busy`; beide sind getrennt. `tests/test_statement_read_isolated.py` (Abschnitt *Höchstens ein lesendes Kind zugleich*).
- **Ein Fehlschlag ist nie ein Ergebnis:** `parse_document_isolated` wirft `StatementReadError` mit fester Kennung – `time` (Zeitlimit), `busy` (die Zeit war beim Warten auf das Lesen eines anderen Aufrufs verbraucht),
  `memory_or_crash` (nicht gestartet, Fehlercode, Signal, erschöpfter Speicher, Spitzenverbrauch an der Grenze), `output` (Ausgabe zu groß oder nicht das Ergebnis des Parsers), `too_large` (Datei über der Grenze) –,
  nie einen leeren Auszug, nie ein allgemeines Dokument und nie den Text des Kindes (stderr steht höchstens gekürzt im Server-Log, auch bei einem gelungenen Lesen).
- **Ein erschöpfter Speicher kommt nie als Ergebnis zurück – zwei Sicherungen, jede für sich getestet:** (1) Die Leser (`pdftext.extract_text`, `VbrImporter.parse`, `DocumentParser.parse_bank_statement_dkb`) und
  `importers.find_importer` geben einen `MemoryError` weiter, statt ihn wie einen Lesefehler der Datei zu behandeln – auch wenn pdfplumber ihn verpackt hat (`PdfminerException(e)`): `pdftext.out_of_memory(fehler)` prüft
  den Fehler, sein erstes Argument, `__cause__` und `__context__` über die ganze Kette. **Jedes `except Exception` (und bloße `except`) auf dem Leseweg ruft sie zuerst und wirft `MemoryError`**; wo ein breiter Handler es nicht
  tut, steht er mit Begründung in der Ausnahmeliste des Wächters (`test_every_broad_except_on_the_reading_path…`), sonst ist der Test rot. (2) Der Worker prüft unabhängig davon seinen Spitzenverbrauch (siehe *Protokoll*).
  `tests/test_statement_read_isolated.py`: `MemoryError` in `PDFPageInterpreter.process_page` auf jeder Seite (im Prozess der Tests und im echten Worker, für beide Banken und ein Dokument ohne Auszug), ein wirklich
  ausgeschöpfter Speicher je Sicherung allein, ein Durchlauf über knappe Speichergrenzen (entweder das ganze Ergebnis oder ein Fehler).
- **Seite *Buchungen*:** Ein Fehlschlag ist ein Fehler DIESER Datei (`other_files`, `status: error`) mit einem festen Satz – bei `time` `STATEMENT_TIMEOUT` („Die Datei ließ sich nicht in der vorgesehenen Zeit lesen und
  wurde nicht importiert.“), bei `busy` `STATEMENT_BUSY` („Gerade wird eine andere Datei gelesen – bitte die Datei gleich noch einmal hochladen. Es wurde nichts importiert.“), sonst `STATEMENT_UNREADABLE` („Die Datei
  ließ sich nicht lesen und wurde nicht importiert.“). Nichts wird abgelegt, nichts kommt in die Vorschau; die übrigen Dateien des Uploads und die nächsten Anfragen laufen normal weiter. Der Grund steht nur im Server-Log.
- **Eine Datei ohne Umsätze sieht nie wie erledigt aus:** Gab die PDF keinen Text her, nennt der Leser den Grund (`problem`: `encrypted`, `unreadable`, `no_text`; `pdftext.extract_text`) – auch wenn ihr Name nach
  einem Auszug klingt –, und die Seite warnt mit einem festen Satz (`PDF_SENTENCES`); abgelegt wird sie wie jede andere. Zu jeder Datei, die kein Kontoauszug ist, sagt die Seite, dass keine Umsätze importiert sind.

### DKB-CSV (`importers/dkb_csv.py`)

- Zwei Formate, **erkannt an der Datei, nie konfiguriert**: Kopfzeile = erste Zeile mit erster Zelle `Buchungsdatum`/`Buchungstag`
  (Trennzeichen an ihr gezählt). Spalten nach Bedeutung (`MEANS`), nie nach genauem Namen; Pflicht: Betrag, Verwendungszweck,
  Gegenseite (beide Seiten oder eine Spalte, nie nur eine Seite). Andere Währung als Euro im Namen der Betragsspalte: abgelehnt.
- **Beträge nur über `money.parse_grouped_amount`:** Punkt ist IMMER Tausendertrenner (`-15.000` = −15000), bewusst anders als
  `parse_amount`; nicht angleichen, nie `float()`.
- Befunde: `no_balance` immer, `skipped_status` („Vorgemerkt …“), `unparsed`, `no_iban` (setzt `check_statement`). Still
  übergangen wird nur die Fußzeile ohne Datum UND ohne Betrag.
- **Eine verrutschte Zeile wird nie gelesen** (`unparsed`): mehr Zellen als die Kopfzeile (auch leere) oder zu wenige für Betrag,
  Zweck, Gegenseite. Datum vor 1990 (`MIN_YEAR`) oder mehr als 31 Tage nach heute: nicht lesbar. Nicht lockern.
- `document_date` bleibt `None` (kein `daterange`). Nur im Speicher gelesen (`upload_handler._collect_csv`). Grenzen: 20 MB,
  100 000 Zeilen, Kopfzeile in den ersten 100 Zeilen, 100 Spalten, 2000 Trennzeichen je Zeile (`_lines`);
  `csv.field_size_limit` nie umstellen. Keine DKB-Liste oder unlesbar: Warnung (`other_files`), nie ein Beleg. Meldungen
  (`DkbCsvError`) fest, ohne Feldwerte. Nur an erfundenen Beispielen geprüft.

### Einzelne Umsätze auswählen

- Alle Formate, nur bei gemischt genutztem Konto: `selectable` = Konto gefunden UND `Database.account_allows_selection` (nur die
  ganze Zahl 0 in `Accounts.BusinessOnly` = gemischt; **jeder andere Wert ist „reines Geschäftskonto“, die Kasse nie**;
  `db.accounts.is_business_only`). Vorschau nennt je Umsatz `index` (Position in `import_preview.file_transactions` – DIE eine
  Stelle; Vorschau und Import gehen dieselbe Liste in derselben Reihenfolge) und `importable`.
- `/confirm_transactions` nimmt `selection` (`{"<file_index>": [<index>, …]}`): Beleg mit Eintrag legt nur die genannten Umsätze
  an, ohne Eintrag ganz. **Streng vor dem ersten Schreiben geprüft** (`_import_selection`): kein JSON-Objekt, doppelter
  Schlüssel, Schlüssel ohne kanonische ASCII-Ganzzahl oder fremder `file_index`, Wert keine Liste ganzer Zahlen (kein `bool`) im
  Bereich der Umsätze, doppelte Positionen, Feld mehrfach → `400` „Ungültige Auswahl“; Eintrag für Beleg ohne Konto oder ohne
  erlaubte Auswahl → `400`. Nichts ist dann importiert.
- Duplikat-Zählung unverändert: Jede Zeile wird eingeordnet (`classify_duplicates` rechnet für alle Zeilen der Datei, gewählt oder
  nicht), dann Duplikat → `skipped`, unvollständig → `skipped_invalid`, nicht gewählt → `skipped_unselected`, sonst angelegt.

### Duplikate

- **Die Zahl der Duplikate** je Schlüssel (Konto + Buchungsdatum + Betrag) ist die Zählung, **ohne Text**: `n = min(Umsätze der Datei, nicht erzwungene Bestandszeilen)` (Bestand:
  `Database.bank_stock`, dieselbe Bedingung wie `check_booking_exists`), je Datei. Der Bestand enthält, was frühere Dateien desselben Laufs angelegt haben; über mehrere
  Dateien gilt das Maximum, nicht die Summe. Eine Zeile, die dieser Lauf mit `force` angelegt hat, zählt dafür nicht. „Alle importieren“ (`handle_confirm_import`) =
  Einzelimporte nacheinander; die Vorschau (`build_import_preview`) rechnet dasselbe ohne Schreiben. Die Zählung hat EINE Stelle, `import_preview.classify_duplicates` (Vorschau,
  Import und die Prüfung von `force`; Quelle `db` vor `upload`). **Die Bankreferenz ändert die Zahl nie:** Von selbst wird nie mehr angelegt, als die Zählung erlaubt; ein anderes
  Datum oder Konto gleicht nichts ab.
- **Welche Umsätze** die Duplikate sind, bestimmt die Bankreferenz, wo beide Seiten eine tragen: (1) Ein Umsatz mit Referenz belegt die erste freie Bestandszeile mit genau dieser
  Referenz (auch eine erzwungene) – er ist ihr Duplikat. (2) Die übrigen Umsätze in Dateireihenfolge, solange die Zahl nicht erreicht ist: mit Referenz die erste freie Zeile
  ohne, ohne Referenz zuerst eine mit, dann eine ohne (nur nicht erzwungene Zeilen). (3) Fehlt dann noch etwas an `n`, sind die ersten nicht zugeordneten Umsätze Duplikate
  „nur nach Zählung“. Alles Übrige ist neu. Ohne Referenzen (auf einer Seite) sind die Duplikate die ersten `n` Umsätze, wie die Zählung nach Position sie ergibt; mit
  Referenzen auf beiden Seiten kann eine andere Zeile das Duplikat sein (Bestand A, Datei B, A: A ist das Duplikat, B wird angelegt). `dup_source` ist die Quelle der belegten
  Zeile, bei „nur nach Zählung“ die der ersten freien nicht erzwungenen.
- **Verdächtig** (`ref_differs`/`forceable`, Befund `ref_differs`) sind genau die Umsätze „nur nach Zählung“: Sie tragen eine eigene Referenz, und keine Bestandszeile passt
  („gleiches Datum und gleicher Betrag, aber andere Bankreferenz als die vorhandene Bewegung“). Ohne Referenz ist nie ein Umsatz verdächtig (PDF, CSV, Bestand ohne Details). Er bleibt
  `dup` und nicht `importable`; die Karte bietet je solcher Zeile „trotzdem importieren“ (nie vorab angehakt, auch bei reinem Geschäftskonto – dort steht die Liste dann offen).
- `/confirm_transactions` nimmt `force` (`{"<file_index>": [<index>, …]}`, `_import_force`, so streng wie `selection`): Jede Position muss in der frisch gerechneten Einordnung der
  Belege dieses Laufs verdächtig sein (`_force_refusal`, rechnet wie die Vorschau und kennt keine erzwungene Zeile), sonst `400` vor dem ersten Schreiben: „Ungültige Auswahl“ bei einem
  Formfehler oder einem Beleg, den dieser Lauf nicht anlegt; „Die Vorschau ist nicht mehr aktuell – bitte verwerfen und die Datei erneut hochladen.“ (`STALE_PREVIEW`) bei einer Position,
  die nicht (mehr) verdächtig ist. Der Import prüft jede Position beim Schreiben noch einmal gegen seinen Bestand (eine nicht mehr verdächtige bleibt ein gewöhnliches Duplikat).
  Erzwungen = `inserted` und `forced` (Schlüssel nur bei Treffern), unabhängig von `selection`; die Zeile legt genau sich selbst zusätzlich an (kein als „neu“ gezeigter Umsatz
  verdoppelt eine vorhandene Bewegung), zählt für spätere Belege des Laufs nicht für die Zahl, trifft aber bei gleicher Referenz, und ist beim nächsten Import ein gewöhnliches Duplikat
  mit gleicher Referenz. Beim Einzelimport ist sie Bestand wie jede andere Zeile. Ohne `force` entscheidet allein die Zählung die Zahl (`tests/test_import_bank_refs.py`).
- Der Text-Backfill (`backfill_import_text`) überschreibt nie den Text einer Zeile, die derselbe Beleg gerade angelegt hat oder die ein `force` angelegt hat (`protected`); sie zählt aber wie
  jede passende Zeile für die Mehrdeutigkeit. Was ein früherer Beleg desselben Laufs angelegt hat, lässt sich weiter verlängern (kurzer Text zuerst, langer danach).
  **Nie an eine Bewegung mit anderer Bankreferenz** (`_backfill_rows`): Gibt es zur Referenz des Umsatzes ihre Bewegung, kommt nur sie in Frage, sonst eine ohne Referenz; ein Umsatz ohne Referenz
  (PDF, CSV) kann jede meinen. Ein verdächtiges Duplikat trägt so nie seinen Text in eine fremde Bewegung. Tragen schon so viele Bewegungen genau diesen Text, wie es Umsätze mit ihm gibt,
  bekommt ihn keine weitere.
- Grenzen: CAMT-Sammelbuchung gegen PDF-Summenzeile (die PDF-Seite hat keine Referenz); zwei verschiedene Auszüge desselben Tags (auch in EINER PDF) mit je einem echten, gleichen
  Umsatz, wenn nicht beide eine Bankreferenz tragen (mit verschiedenen: verdächtig, erzwingbar). Ein Umsatz ohne Referenz (PDF, CSV) lässt sich nicht erzwingen.
- `text_differs` (Duplikat aus anderer Datei mit nicht passendem Verwendungszweck): nur Hinweis.
- Umsatz ohne Datum oder Betrag: in Vorschau und Import gleich nicht importierbar (`incomplete`, `skipped_invalid`). Betrag 0,00 €
  ist kein Befund: gewöhnlicher Umsatz (`tests/test_import_zero_amount.py`); als Bankbewegung ohne Buchungssatz nicht „offen“
  (siehe *Dashboard*).

## WISO-Datenübernahme

- Zwei Wege: **Textexporte** (`db/wiso_import.py`, CSV) und **WISO-Datenbank** (`db/wiso_fdb_import.py` +
  `importers/wiso_fdb/`; Firebird-Dateien `DB1.FDB` Mandant, `DB0.FDB` Standard-Kontenrahmen, ohne Firebird-Installation gelesen).
  `ACCOUNTINGID` (→ `Bookings.SourceGroup`) nennt Teilbuchungen ausdrücklich.
- **Klammer eines Belegs ist Beleg-Nr. + Datum**, nicht die `SourceGroup` (feiner, greift nur, wo eine Beleg-Nr. fehlt).

### Satzversionen (`importers/wiso_fdb/ods.py`)

- `OdsFile.rows` liefert je Satz den letzten **abgeschlossenen** Stand, nicht die oberste Version. Zustand aus den TIP-Seiten
  (2 Bit je Transaktion, 3 = abgeschlossen; Transaktion 0 gilt als abgeschlossen); zurück über die Rückzeiger; `R_DELTA` →
  Vorversion ist Differenzstrom (`apply_diff`). Kein Rückzeiger oder abgeschlossen gelöscht: Satz gibt es nicht.
- Gezählt, nichts verschwiegen: `version_stats` → `uncommitted_records`, `unreadable_versions` (kein Blocker; auch ein Satz, dessen Fortsetzung oder
  Format fehlt – nie als halber Satz geliefert), `unknown_tx_state`. Tests: `tests/fixtures/firebird/`, `tests/fdb_builder.py`. Nicht aufweichen.
- **Eine unvollständige Datei wird nie halb importiert – nicht aufweichen.** Jede Seite, auf die das Gelesene verweist, muss da sein (`OdsFile._named_page`,
  so prüft es auch Firebird): Zeiger- und Datenseite mit der Nummer ihrer Tabelle und ihrem Platz darin, Blobseite mit der ersten Seite ihres Blobs und
  ihrem Platz, die TIP-Seiten, die `RDB$PAGES` nennt, jede mit der richtigen folgenden. Fehlt eine (`missing_pages`: abgebrochene Kopie, Kopie während WISO schrieb), lehnt der Import die
  Datei ab, bevor er schreibt (`WISO_FDB_INCOMPLETE`, `incomplete`), auch die zweite. Ein Text, der kürzer ist als seine Länge, ohne dass eine Seite fehlt:
  übernommen und gezählt (`cut_texts`).
- Nach Löschungen nennt eine Zeigerseite weniger Seiten, als sie Plätze hat: Die Satznummern der nächsten zählen ab dem vollen Blatt (`pages_per_pointer`) –
  sonst hängen die Texte an den falschen Sätzen. Ein Blob ist ein Strom (`R_STREAM`) oder besteht aus Segmenten mit je zwei Bytes Länge, die zur Grenze zählen.
  `tests/test_wiso_fdb_completeness.py`
- **Die zweite Datei (`DB0.FDB`) wird nie übergangen:** Ist sie kein Standard-Kontenrahmen (keine Firebird-Datei, weder `BAS_FINACC_PLAN` noch
  `FINT_EXTERNDEFS`), importiert der Lauf nichts (`StandardChartError`, `WISO_FDB_STANDARD_UNREADABLE`).
- **Grenzen des Lesers** (`MAX_RECORD_BYTES`, `MAX_FRAGMENTS`, `MAX_BLOB_BYTES`, `PAGE_SIZES`; die Datei kommt aus einem Upload): ein Satz höchstens 1 MiB entpackt, ein Blob höchstens 256 MiB,
  die Blobs einer Tabelle zusammen höchstens so groß wie die Datei, keine Seite und kein Fragment doppelt (eine Kette höchstens 4096 Glieder), Seitengröße 1–32 KB. Sonst `OdsLimit`: feste Ablehnung (`WISO_FDB_LIMIT`, „Es wurde nichts importiert“), nie gekürzt – auch ein Standard-Kontenrahmen
  (`DB0.FDB`) und die Nebentabelle der DATEV-Nummern (`SYS_FINACCSYSTEMS`) außerhalb der Grenzen werden nie übergangen. `tests/test_wiso_fdb_limits.py`

### Konten

- WISO rechnet in SKR03. SKR04-Nummer in dieser Reihenfolge (`WisoDatabase.chart()`): (1) `BAS_FINACC_PLAN.SKR04` (Mandant
  schlägt Standard; **nie überschrieben**), (2) von WISO gespeicherte Nummer (`FINT_EXTERNDEFS.EXTERNVALUE`, `EXTERNKIND = 82`,
  höchste `FINTABLEID`; nur `ACCOUNTNO` < 10000, Wert 1–9999; nicht für `KNOWN_EQUIVALENTS`), (3) `BASEACCOUNTNO` (nur
  Rückgriff), (4) `KNOWN_EQUIVALENTS`. Unterkonten behalten ihre Nummer. Konten ohne Zuordnung **gemeldet, nicht geraten**;
  fehlende SKR04-Konten legt der Import mit WISOs Bezeichnung an.
- Bestand mit Sätzen auf dem Basiskonto bleibt: Re-Import erkennt ihn an der Quellgruppe, zählt ihn (`subaccount_rows`);
  vorhandene Anlage behält ihr Konto. Unterkonto eines Zahlungskontos ohne Zahlungskonto-Rolle: `liquid_subaccounts`.

### Vorzeichen und Form

- Beide Importe richten das Vorzeichen an den liquiden Seiten aus (eigene Konten und 1460): genau eine liquide Seite →
  Richtung der Geldbewegung (negativer Brutto dort: `negative_gross`); keine oder zwei: Rohbetrag. Form: Konto liquide
  `liquid_first`, Gegenkonto liquide `purpose_first`, beide `mirror_coa` (**Rohbetrag**, positiv = Konto im Soll), **keine
  liquide Seite `transfer`** mit Rohbetrag (auch bei leerem Gegenkonto, nie `purpose_first`).
- **Kein Import ändert die Form einer vorhandenen Zeile.** Re-Import erkennt einen `mirror_legacy`-Spiegel wieder (gleiches oder
  umgekehrtes Vorzeichen; Beleg-Nr., Datum, Konto, Gegenkonto gleich; von der Datei nicht selbst beansprucht), legt keinen
  zweiten Satz an, lässt Form und Betrag, zählt ihn (`legacy_mirrors`). Andere abweichende Form: nur `form_conflicts`.
- Altzeilen auf Konten 1000–1099 (damals als Kasse gelesen) erkennen beide Wege am Betrag der alten Regel wieder (Textexport mit
  zusätzlicher Duplikatsuche; Übernahme CSV → Datenbank über `WisoBooking.legacy_amount`). Kein zweiter Satz; Zähler
  `legacy_stock_rows`.

### Textimport (`import_wiso_csv`)

Lesen, Wiedererkennen und Zuordnen stehen rein in `db/wiso_text.py`, geschrieben wird in `db/wiso_import.py`. `tests/test_wiso_text.py`,
`tests/test_wiso_text_import.py`.

- Kodierung: BOM → strenges UTF-8 → cp1252 (cp1252 nie zuerst).
- **Beträge aus Dateien nur über `money.parse_amount`** (nie `float()`; Ausnahme DKB): nur ASCII, `1.234,56` (Tausenderpunkte nur
  in Dreiergruppen) oder ohne Komma mit Punkt als Dezimalpunkt, höchstens 30 Zeichen, unter einer Billion (`MAX_PARSED_AMOUNT`),
  sonst „Ungültiger Betrag“. PDF-Auszüge (`importers/vbr.py`, `importers/document_parser.py`) verlangen das Komma. `money._to_decimal`/
  `to_minor` lehnen NaN/Infinity ab.
- Steuerbetrag aus `_included_tax`: auf dem Brutto der Datei, Brutto × Satz / (1 + Satz), EINE Rundung auf den Cent – nichts
  vorher runden.
- Meldungen der Formaterkennung nennen **keine Feldwerte der Datei** (DATEV-Stapel am ersten Feld `EXTF`/`DTVF` erkannt, mit
  Klartext abgelehnt). Eine abgelehnte Datei ist ein Fehler, kein abgeschlossener Import.
- **Ein Satz mit anderer Felderzahl als die Kopfzeile wird genannt, nie gelesen – nicht lockern** (`read_records`): Seine Werte stünden in den falschen
  Spalten, auch der Betrag. Ebenso einer, dessen Konto keine Zahl ist. Ein Anführungszeichen ohne Ende kostet nur seinen Satz: Wo der nächste beginnt,
  sagt das Datum in seiner Spalte (vielleicht mit Uhrzeit). Was hinter einem nicht gelesenen Satz steht und selbst keiner ist, zählt der Grund mit – keine
  Zeile fällt ungenannt weg. Was die Datei nicht nennt (leeres Konto, fehlende Spalte), steht im Ergebnis (`accounts_empty`, `columns_missing`).
- `SCHLUESSEL` (1–9999) steht am Satz (`DatevKey`). Steuersatz zuerst aus `datev_keys.key_rate`, sonst aus `TaxKeys`. Unbekannter
  Schlüssel wird nicht geraten: Zeile ohne Satz, `unknown_tax_keys`. Die stille 19 % bei „4405 an 4400“ gilt **nur ohne Schlüssel**
  (leer oder 0). Der Import schreibt nur neue Zeilen – ein Duplikat bleibt.
- **Wiedererkennen** (`recognise`): unter derselben Beleg-Nr. und demselben Tag (eine Bankbewegung nur mit Beleg-Nr. und Konto, und nicht neben ihrem Satz,
  der dasselbe sagt); jede Buchung dient einer Zeile, und was am meisten gleicht, findet zuerst zusammen (Konten, Vorzeichen, Text, Steuersatz) – über alle
  Zeilen hinweg, nicht Zeile für Zeile.
- **Ein Konto, das der Kontenrahmen nicht kennt**, steht im Ergebnis (`missing_coa`, `missing_counter_coa`), solange es einer Buchung fehlt; der Satz steht
  ohne dieses Konto in den Büchern. Kennt es der Kontenrahmen beim nächsten Import, bekommt die Buchung es: nur die leere Seite, nur in derselben Form (sonst
  `form_conflicts`) und **nur, wenn es feststeht – nicht lockern** (`_hold`). Es steht nicht fest, wenn Text oder Steuersatz abweichen oder eine andere Zeile
  der Datei, die ebenso passt, dort ein anderes Konto nennt – **auch eine, die selbst schon gebucht ist** (ihre Buchung kann in der App ein anderes Konto
  bekommen haben), und eine ohne Buchung schon dann, wenn sie es nach einer einzigen Änderung in der App sein könnte.
- **Steht es nicht fest, bleibt die Buchung, wie sie ist, und keine Zeile, die sie sein könnte, wird angelegt** (`held`): Das Ergebnis nennt die Buchung, die
  Konten der Datei (zuerst das der Zeile mit demselben Text und Steuersatz) und jede wartende Zeile (`unclear_rows`). Legte der Import sie an, hielte der
  nächste Lauf die Frage für beantwortet und trüge das falsche Konto ein. Ein weiterer Lauf derselben Datei ändert darum nie etwas.
- Ein neuer Satz, dem eine übrige Buchung gleicht, steht in `possible_duplicates` (`alike`; vielleicht dieselbe, in der App geändert – auch in der Beleg-Nr.),
  ebenso eine Buchung ohne Konto, die es mit Konto schon gibt (`surplus`).
- **Eine Buchung, deren Bankkonto in der App gewechselt hat, ist ein Duplikat** (`_moved`): Beleg-Nr., Datum, Betrag und die eine
  Seite gleich, auf der anderen zwei verschiedene Zahlungskonten; jede vorhandene Zeile zählt einmal und nicht, wenn die Datei sie selbst
  nennt. Sie behält das Konto aus der App. Ohne diese Suche stünde „Bank an Erlös“ nach dem nächsten Import doppelt da. Nennt eine Datei nur
  einen Teil der Buchungen, kann so eine Zeile auch eine zweite Zahlung sein: Die Seite zeigt darum an der übersprungenen Zeile das Konto, mit
  dem die Buchung in der App steht (`konto_app`; `tests/test_booking_bank_account.py`).
- **Tabellen-Export: nur leere Felder, nur die eine Buchung** (`assign`, `additions`). Ein vorhandener Empfänger bleibt (`recipients_kept`). Eine Zeile ist ein
  Kontoumsatz: Tag, Betrag mit Richtung und Beleg-Nr. (ohne sie der Verwendungszweck) müssen passen; eine Bewegung und ihre Sätze gehören zusammen, ebenso
  die Sätze eines Belegs, die den Betrag ergeben. Kommen mehrere Buchungen in Frage oder braucht eine andere Zeile dieselbe, ändert der Import nichts und
  nennt die Zeile mit dem Grund (`not_found`). Das Konto zur Kategorie nur, wenn genau eines so heißt; eine leere Kategorie nennt keines. Eingetragen wird es nur an
  einer Zahlung, der vorn das Zweckkonto fehlt, nie an einer Umbuchung (auf welche ihrer Seiten es gehört, sagt die Zeile nicht) und nie, wenn es schon
  auf der anderen Seite steht.
- Alles, was der Import meldet, zeigt die Seite (`_text_import_items`; ein Test vergleicht die Schlüssel), und die Meldung nach dem Lauf wird gelb. Scheitert
  ein Lauf, ersetzt er das gespeicherte Ergebnis (`failed`).

### BU-Schlüssel und Nummern aus der WISO-Datenbank

- `DATEVVATKEY` (leer, 0, außerhalb 1–9999 = kein Schlüssel) steht beim neuen Satz am Satz (`WisoBooking.datev_key`); CSV-Übernahme füllt
  ihn nur, wo er fehlt (`COALESCE`); Re-Import trägt ihn an der wiedererkannten Zeile bekannter Quellgruppe nach – **nur diese
  Spalte, nur wo leer, nur bei genauem Treffer** (`datev_keys_filled`) **und nur bei gleichem Steuersatz** (`_same_rate`). Sonst
  bleibt `DatevKey`, wie es ist – leer (Export leitet ab) oder das Kennzeichen 0 (Export schreibt 0) –, Zähler `datev_key_rate_mismatches`. Gleichen sich Zeilen in Datum, Konten, Betrag,
  bekommt der Satz zuerst die Zeile mit seinem Steuersatz.
- **Kennzeichen „die Quelle nennt keinen Schlüssel“ = `DatevKey` 0:** Hat die Buchungstabelle die Spalte `DATEVVATKEY` und ist der Wert des Satzes
  NULL (0 und Werte außerhalb 1–9999 zählen nicht), schreibt der Import 0 (`WisoBooking.key_absent`, `_source_key`) – nur an einem Satz mit Quellgruppe
  (nur den erkennt der nächste Lauf sicher wieder). Dieselben Bedingungen wie beim
  Schlüssel: nur wo `DatevKey` leer ist, nur bei genauem Treffer, nur bei gleichem Steuersatz (`datev_no_key_marked`; `datev_key_rate_mismatches`
  zählt nur echte Schlüssel). Fehlt die Spalte, bleibt der Satz unberührt. Die 0 gilt für einen echten Schlüssel als leer: Nennt die Quelle später
  einen, ersetzt er sie am wiedererkannten Satz (`datev_keys_filled`). Bekommt ein Satz mit 0 sein Konto oder seinen Steuersatz erst nachträglich
  (`backfill_booking_fields`), fällt sie.
- **Schlüssel aus der Zahlung:** Ist am Satz keiner gespeichert, trägt aber die ZAHLUNG des Satzes einen Steuerschlüssel (`PAYMENTID` →
  `MOV_PAYMENTS.TAXKEYNO`, `WisoBooking.payment_tax_key`), schreibt die Quelle für bestimmte Paare aus diesem Steuerschlüssel und dem
  Buchungsschlüssel des Satzes (`POSTINGKEYNO`, `WisoBooking.posting_key`) doch einen BU-Schlüssel in den Stapel. Der Import schreibt ihn dann
  statt der 0 – nur für die an Stapeln der Quelle gemessenen Paare (`importers.wiso_fdb.PAYMENT_KEY_TO_DATEV`: „ohne Vorsteuerabzug“ an einer
  Ausgabe ohne Vorsteuer → 490, Vorsteuer an einer Ausgabe mit 19 % → 401) **und nur, wenn der Satz den Steuersatz trägt, zu dem der
  Schlüssel gehört** (`PAYMENT_KEY_RATE`: 490 ohne Steuer, 401 mit 19 %); jedes andere Paar und jeder andere Satz bleibt bei der 0.
  Bei denselben Buchungsschlüsseln schreibt die Quelle ohne gespeicherten Schlüssel auch den TEXT der Zahlung (`MOV_PAYMENTS.NOTES`) in den
  Stapel statt den des Satzes (`POSTING_KEYS_WITH_PAYMENT_TEXT`): Er ist dann der Stapeltext. Fehlt die Tabelle der Zahlungen oder die
  Spalte, gilt jede Zahlung als ohne Steuerschlüssel; lässt sie sich nicht lesen, meldet der Import es wie bei den Kontoumsätzen
  (`bank_unreadable`). Eine 0 aus einem früheren Lauf ersetzt der
  nächste Lauf am wiedererkannten Satz (wie ein später genannter Schlüssel). Die Tabelle nicht aus Vermutung erweitern – nur mit einem Stapel.
- **Stapeltext** (`_stack_text`, an Stapeln der Quelle gemessen): jeder Zeilenwechsel und jeder Tabulator EIN Leerzeichen, nichts wird
  zusammengezogen; links ohne Rand, rechts mit; die Zeichen 0x80–0x9F als Windows-1252 (typografische Anführungszeichen, Gedankenstrich);
  ein Semikolon als Doppelpunkt. Der Text des Satzes (`Bookings.Text`) bleibt der auf eine Zeile gebrachte der Quelle.
- **Angaben der Quelle** (`BookingSources`: Zeitpunkt `ACCOUNTING_DATE`, Satznummer, Stapeltext des Buchungstextes) stehen an neuen, übernommenen und
  wiedererkannten Sätzen, in derselben Transaktion (im Replay-Log nur für vorhandene Sätze – das Anlegen eines Satzes steht dort nicht; fehlt der Satz
  beim Nachspielen, geschieht nichts); `Bookings` bleibt dabei, wie es ist. Ein zweiter Lauf mit derselben Datei schreibt nichts.
- **Privatanteil** (`BAS_FINACC_PLAN.PRIVATEPERCENT`, ganz 1–100) geht ans Konto der App (SKR04) – **nur wo es keinen hat, nie überschrieben**; ein
  abweichender Anteil bleibt und wird gezählt (`private_share_conflicts`), ebenso verschiedene Anteile der Quelle für dieselbe Nummer.
- Berater-/Mandantennummer aus `SYS_FINACCSYSTEMS` (`NAME` = „Datev-Format“; **nur** `NAME`, `CONSULTANT_NO`, `CLIENT_NO` lesen –
  die Tabelle trägt Zugangsdaten anderer Schnittstellen; nie loggen). Sie gehen nur in die eigene Firma (gibt es keine, in die eigene Person), wenn deren
  beide Felder leer sind (`datev_numbers_set`), **erst nachdem die Buchungen geschrieben sind**. Kein eigener Kontakt, fehlende Tabelle/Spalte,
  Lesefehler (`datev_numbers_unreadable`): Hinweis ohne Nummern/Fehlertext, nie ein Abbruch – außer einer Grenze des Lesers (`OdsLimit`,
  *Satzversionen*): Sie lehnt den ganzen Import ab.

### Kontoumsätze der Datenbank (`_insert_wiso_bank_movements`)

Führt die Datenbank die Umsätze der Bankkonten selbst (`MOV_BANKINGPAYMENTS`; ein Satz nennt seine Zahlung in `PAYMENTID`, die Zahlung ihren
Umsatz in `MOV_PAYMENTS.BANKINGPAYMENTID`; eigene Konten mit Sachkonto in `BAS_CUSTOMERS_BANKACCOUNTS.FINANCIALACCOUNT`), entstehen daraus die
Bankbewegungen – ohne Kontoauszüge. Die Auswertungen zählen Geld auf einem Bankkonto nur über Bankbewegungen (`buchungen.md`); ohne diesen
Schritt stünden die Sätze eines Bestands, der nur aus der Datenbank kommt, frei da und fielen aus Dashboard und EÜR. Das gilt für jedes
Zahlungskonto, das die App führt – auch eines ohne Bank (`IsCash = 1`: die Kasse, ein Verrechnungskonto auf 1460): Dort
entsteht die Bewegung genauso (auf der Kasse schreibt sie auch die Buchungsmaske), und eine Umbuchung ohne Geldseite, die zu so einem Umsatz gehört
(„Wartekonto an Erlöskonto“), liest die EÜR erst als Kind seiner Bewegung.

- **Nichts davon ist Pflicht:** Fehlt eine der drei Tabellen oder eine ihrer Spalten (`BANK_COLUMNS`; sie stehen nicht in `OPTIONAL`), gibt es keine
  Umsätze, und der Import läuft und meldet genau wie ohne sie. Ein Lesefehler in diesen Tabellen bricht nichts ab (`bank_unreadable`: ein Hinweis
  ohne Wert oder Fehlertext) – außer `OdsLimit`.
- **Zahlungskonten zuerst:** Die Zahlungskonten bestimmen Vorzeichen und Form. `_plan_wiso_bank_accounts` plant vor `wiso.read` (rein lesend),
  gelesen wird mit den Zahlungskonten der App und den geplanten Nummern, angelegt erst nach dem Lesen (`_create_wiso_bank_accounts`: eigene
  Transaktion, dieselbe Prüfung im selben Stand, sonst `StockChanged` – Abbruch vor dem Schreiben der Buchungen). Kandidat ist ein eigenes Konto der
  Quelle mit mindestens einem Umsatz und einem Sachkonto im Bereich der Banken (`BANK_ACCOUNT_RANGE` 1800–1899: ein Bankkonto) oder dem des
  Verrechnungskontos (`CLEARING_ACCOUNT_NUMBERS`, 1460: ein Zahlungskonto ohne Bank, `IsCash = 1`, Name der Quelle, sonst „Verrechnungskonto“,
  ohne Bank, IBAN und BIC). Eine Kasse legt der Import nicht an – ihre Umsätze werden nur Bewegungen, wenn die App ein Zahlungskonto mit ihrer
  Nummer führt. Ein angelegtes Verrechnungskonto ist ein eigenes Zahlungskonto wie jedes andere, auch im Abgleich (`docs/regeln/buchungen.md`). Auch ein
  vorhandenes bekommt nie die Umsätze eines Kontos der Quelle auf 1460, das eine IBAN trägt (`bank_lines_unassigned`). Die Seite nennt ein
  abgelehntes Verrechnungskonto in einem eigenen Satz (seine Nummer lässt sich in den Stammdaten bei keinem Konto eintragen).
  **Angelegt wird nur, wenn alle Bedingungen gelten – nicht lockern** (`_creatable_bank_accounts`):
  - die App hat zu der Nummer kein Zahlungskonto (`SKRAccount`, auch als Text gespeichert);
  - das Verrechnungskonto: Keines der Konten der Quelle mit dieser Nummer trägt eine IBAN – sonst ist es dort ein Bankkonto und stünde als Konto
    ohne Bank neben demselben Bankkonto der App;
  - ein Bankkonto ist sicher ein anderes als jedes, das die App schon führt (Zahlungskonto, keine Kasse): Jedes Konto der Quelle mit dieser Nummer
    trägt eine IBAN in gültiger Form, jedes Bankkonto der App ebenso, und keine ist gleich (ohne Leer- und Trennzeichen verglichen; auch nicht
    mit einem im selben Lauf geplanten Konto). Führt die App noch kein Bankkonto, braucht es die IBAN nicht. Dasselbe Bankkonto stünde sonst
    zweimal da, seine Umsätze doppelt;
  - kein Buchungssatz führt die Nummer als Konto oder Gegenkonto (wie beim Ändern der SKR-Nummer in den Stammdaten), und es gibt keinen Satz mit
    einer leeren Kontoseite (`_OPEN_SIDE_SQL`, auch als Kind einer Bewegung: ein früherer Import kannte das Konto nicht). Solche Sätze stehen in der Lesart ohne dieses
    Zahlungskonto, der neu gelesene Satz derselben Buchung stünde in der Lesart mit ihm – der Import erkennte ihn nicht wieder und legte ihn
    doppelt an (Bestand aus einem früheren Import, auch aus dem Textexport).
  Name, Bank, IBAN, BIC aus der Quelle; das Sachkonto entsteht im Kontenrahmen mit (`_create_missing_coa`). Was fehlt und nicht anlegbar ist,
  nennt `bank_accounts_declined`; seine Umsätze bleiben ohne Bewegung (`bank_lines_unassigned`). Die Seite rät dann, beim vorhandenen Zahlungskonto
  die Kontonummer einzutragen oder in einen leeren Bestand zu importieren – nie, ein zweites Konto anzulegen.
- **Je Umsatz eine Bewegung** (`BookingType='bank'`) auf dem Zahlungskonto mit seiner SKR04-Nummer: Buchungstag, Betrag mit Vorzeichen, Text,
  Empfänger und dessen Konto, Kategorie des Umsatzes (`Categories` nach Namen, fehlende wird angelegt). Der Tag ist der der Quelle, auch ein
  unplausibler. Die Sätze des Umsatzes werden ihre Kinder, soweit sie frei sind; ein Umsatz, an den kein Satz gehängt wurde, ist eine offene Bewegung
  (`bank_movements`, `bank_entries_linked`, `bank_movements_open`).
- **Wiederholbar:** Die Nummer des Umsatzes steht in `BookingSources.SourceRow` der Bewegung (dort ist `SourceRow` bei einer Bewegung die Nummer des
  Umsatzes, bei einem Satz die des Satzes; der Vermerk einer Bewegung trägt weder `Stamp` noch `StackText`, `_OWN_MOVEMENT_MARK`). Ein zweiter Lauf
  legt nichts doppelt an (`bank_movements_known`) – wiedererkannt wird nur eine Bewegung auf demselben Konto mit demselben Betrag; sonst bleibt sie
  unberührt und der Umsatz wird nicht angelegt (`bank_movements_differ`). An eine in diesem Lauf angelegte Bewegung gehen alle freien Sätze ihres
  Umsatzes, an eine wiedererkannte nur die in diesem Lauf angelegten – **eine von Hand gelöste Zuordnung kommt nicht zurück**. Eine gelöschte
  Bewegung entsteht beim nächsten Lauf neu (ihr Vermerk fiel mit ihr).
- **Nicht übernommen, immer gezählt** (die Sätze bleiben dann frei, wie ohne diesen Schritt):
  - Umsatz ohne Buchungstag, ohne Betrag oder nicht in Euro (`EURO_MARKS`; `bank_lines_unusable`);
  - Umsatz, dessen Konto in der App kein Zahlungskonto ist oder dessen Nummer zwei tragen (`bank_lines_unassigned`, `bank_accounts_unassigned`);
    Ziel ist nur ein Zahlungskonto, dessen Nummer als Zahl gespeichert ist – so liest sie auch `_liquid_skr_accounts`, mit dem die Sätze gelesen sind;
    ebenso ein Umsatz, dessen Konto in der Quelle eine andere IBAN trägt als das Zahlungskonto dieser Nummer (beide in gültiger Form): Es ist ein
    anderes Bankkonto, die Nummer allein entscheidet nicht;
  - Umsatz auf einem Konto mit Bewegungen anderer Herkunft (Kontoauszüge, von Hand, auf der Kasse die Buchungsmaske) und noch keiner aus der Datenbank – und auf jedem Konto
    ein Umsatz, zu dem eine Bewegung anderer Herkunft mit demselben Tag und Betrag steht (`bank_lines_blocked`, `bank_accounts_blocked`):
    **Dieselben Umsätze stünden sonst doppelt in den Büchern – nicht lockern.**
  - Umsatz, von dessen Sätzen einer schon an einer Bewegung hängt (`bank_lines_booked`): Er ist in den Büchern.
- **Kontoumsatz in der App schon gebucht:** Hängt unter der Bewegung eines Umsatzes ein Satz, der nicht aus der Quelle stammt (ohne Quellgruppe
  und ohne Vermerk: von Hand, aus der Zuordnung einer Rechnung, `_LINES_BOOKED_IN_APP_SQL`), legt `_insert_wiso_bookings` einen **neuen** Satz zu
  diesem Umsatz nicht an, ebenso wenig die übrigen neuen Sätze seiner Quellgruppe – der Vorgang stünde sonst zweimal in den Büchern. Gezählt und
  genannt (`bank_booked_in_app`, `bank_booked_in_app_rows`); löscht der Nutzer die Buchung der App, holt der nächste Lauf den Satz nach. Zeilen dieses
  Vorgangs, die der Lauf übernimmt oder wiedererkennt, bekommen darum nur den Vermerk, noch nicht die Quellgruppe: Ein Satz einer bekannten Gruppe wird
  nie nachgeholt.
- **Wächter, gezählt und auf der Seite gemeldet:** `bank_entries_missing` (Sätze eines neu angelegten Umsatzes, die sich nicht anhängen ließen,
  und neue Sätze eines Umsatzes, dessen Bewegung abweicht),
  `bank_unbalanced` (Bewegungen, an die dieser Lauf Sätze gehängt hat und deren Sätze nicht ihren Betrag ergeben, `find_unbalanced_splits` nach dem
  Commit) – führt eine Quelle Betrag oder Zuordnung anders, fällt es hier auf.
- **Betrag:** im Leser einmal kaufmännisch auf den Cent (`round_to_cent`) und in Minor Units; kein Betrag bei einem nicht endlichen Wert und ab
  `money.MAX_PARSED_AMOUNT`.
- **Replay-Log:** Der Schritt schreibt nichts hinein – Bewegungen entstehen wie neue Sätze nur durch den Import, angehängt werden nur Sätze an
  Bewegungen, die er selbst angelegt hat, oder Sätze dieses Laufs.
- Danach läuft wie nach jedem Import der automatische Abgleich (`link_bank_to_entries`): Er fasst nur Bewegungen ohne Kind und freie Sätze an.
- Grenzen: Kontoauszüge und Datenbank für dasselbe Konto nicht mischen (nach dem ersten Lauf aus der Datenbank erkennt der Schutz einen nachträglich
  importierten Auszug nur an gleichem Tag und Betrag); ein Zahlungskonto, das erst nach einem früheren Import von Hand angelegt wurde, lässt dessen
  Sätze in der alten Lesart (`form_conflicts`) – dafür in einen leeren Bestand importieren. Auf einem Zahlungskonto ohne Bank zählt das Dashboard
  auch eigenständige Sätze: Eine offene Bewegung dort (Umsatz ohne Satz) und ein von Hand dazu erfasster eigenständiger Satz zählen dort zusammen
  doppelt, bis der Satz der Bewegung zugeordnet ist (die EÜR zählt ihn einmal). Ein Kind, dessen Tag in einem anderen Zeitraum liegt als der seines
  Umsatzes, führt die Voranmeldung unter „anderes Datum“ – wie bei einer Bank (ein Kind mit Vorsteuer zählt dagegen nach seinem Vorsteuer-Datum,
  `docs/regeln/auswertungen.md`).

### CSV und Datenbank nacheinander

- `_insert_wiso_bookings` übernimmt eine CSV-Buchung (`entry` ohne `SourceGroup`, `AutoMirror`, `Account_ID`) nur, wenn Datum,
  Betrag, Konto, Beleg-Nr. **und ein nicht leerer Text** gleich sind (Leerraum/`casefold`; WISO-Text latin-1 → cp1252) und das
  Gegenkonto nicht widerspricht; gleiches Gegenkonto vor kleinster ID; jede Zeile höchstens einmal.
- `mirror_legacy`-Spiegel mit umgekehrtem Vorzeichen: übernommen, wenn Konto, Gegenkonto (beide bekannt), Beleg-Nr., Text gleich
  und die Datenbank keine Zeile mit seinem Betrag enthält; Form und Betrag bleiben. Füllt die Übernahme ein fehlendes Konto, gilt
  die Form des Imports. Gleicher Schlüssel + Text bei verschiedenen Gegenkonten ist mehrdeutig → Zeile ohne Gegenkonto bleibt
  liegen; Ersatzsuche ohne Konto nur bei gleichem Gegenkonto und nicht, wenn sich zwei Sätze des Imports nur im Konto
  unterscheiden.
- Grundsatz: **im Zweifel neu anlegen und melden – nie aufweichen**; Ähnliches: `possible_duplicates`. Übernommen per UPDATE
  (Replay-Log; `adopted_rows`).
- **Anderes Bankkonto:** Eine CSV-Buchung auf einem anderen eigenen Konto als der neu angelegte Satz (in der App gewechselt) wird nie übernommen, steht
  aber in `possible_duplicates`, wenn Datum, Betrag, Gegenkonto und Beleg-Nr. oder (nicht leerer) Text gleich sind.

### Neu angelegte Sätze (Wiedererkennung)

- **Verwaist** = `entry` mit Quellgruppe, die in keinem Satz der Datei vorkommt (auch nicht in einem künftigen AfA-Satz). Der Import
  liest immer die ganze Datenbank, kein Zeitraumfilter – bekäme er einen, wäre die Logik abzuschalten.
- Jeder Satz mit **unbekannter**, nicht leerer Quellgruppe bekommt – vor der CSV-Übernahme und vor dem Neuanlegen – eine
  verwaiste Zeile, wenn eine passt. **Die Zuordnung steht fest, bevor die Hauptschleife läuft**, unabhängig von der
  Satzreihenfolge (`_REGROUP_PASSES`, feste Ordnung nach Inhalt, Zeilen nach ID); jede Zeile dient höchstens einem Satz und
  umgekehrt.
- **Immer nötig:** gleiches Datum, Konto, Gegenkonto (leer = leer) und **gleicher Steuersatz** (`_same_rate`). Dann nacheinander:
  1. gleicher Betrag mit Vorzeichen und gleiche nicht leere Beleg-Nr.; Text darf abweichen (`regrouped_text_differs`)
  2. gleicher Betrag, beide ohne Beleg-Nr., gleicher nicht leerer Text
  3. gleicher Betrag, Zeile ohne Beleg-Nr., Satz mit nachgetragener, gleicher nicht leerer Text
  4. nur Altbestand: Zeile `mirror_legacy` mit umgekehrtem Betrag, sonst wie 1–3, nur wenn kein Satz der Datei auf demselben
     Schlüssel (Datum, Konten, Beleg-Nr.) den Betrag der Zeile selbst trägt
- **Kein Rückfall auf den Absolutbetrag** für jede andere Form; Zeile mit Beleg-Nr. passt nie zu Satz ohne, zwei verschiedene
  Nummern nie.
- Ein Treffer ist **kein neuer Satz**: Nur `SourceGroup` wird gesetzt (UPDATE im Replay-Log), jede andere Spalte bleibt. Danach
  zählt die Zeile wie eine in bekannter Gruppe wiedererkannte (`claim`). Zähler `regrouped_rows`,
  `regrouped_text_differs`.
- **Verwaiste Zeilen ohne Treffer** meldet der Lauf (`orphaned_rows_count`, `orphaned_rows`) und die Seite *Daten*, auch Zeilen ohne Quellgruppe, deren
  vermerkter Satz fehlt oder nicht mehr passt. Sie zählen in Auswertungen weiter mit, **gelöscht wird nichts**.
- **In einer bekannten Gruppe** bekommt jeder Satz zuerst die Zeile mit seinem Vermerk (`BookingSources.SourceRow`), dann die mit seinem Text, dann eine
  andere gleiche – nie eine mit dem Vermerk eines anderen Satzes der Datei: Fehlt die eigene, trüge er sonst dessen Zahlung.
- **Zeile ohne Quellgruppe, aber mit Vermerk:** Sie gehört ihrem Satz, wenn höchstens eines von Datum, Konten, |Betrag| und Text abweicht; sonst wird er
  neu angelegt.
- **Leere Kontoseite nachtragen** (`accounts_filled`): Kannte ein früherer Lauf das Konto nicht (kein `DB0.FDB`) und nennt die Datei es jetzt, bekommt die
  Zeile es – nur die leere Seite, nur wenn sonst alles gleicht (Datum, Betrag, Text, Beleg-Nr., Steuersatz, die andere Seite) und der Satz mit dem Konto
  dieselbe Form hat. Ist es ein Zahlungskonto, bleibt die Zeile und steht in `form_conflicts`. **Nichts raten – nicht lockern:** Trägt die Zeile keinen
  Vermerk und kommen Sätze mit verschiedenen Konten in Frage (auch einem, das der Kontenrahmen noch nicht kennt, wenn die andere Seite gleicht), bleibt sie
  leer; und einer Zeile ohne Konto schreibt der Import einen Vermerk nur, wenn sie dem Satz sonst ganz gleicht und die Datei keinen zweiten solchen hat –
  der nächste Lauf vertraut ihm. Sonst bekäme eine Buchung still das Konto einer anderen. Was leer bleibt, obwohl die Datei ein Konto nennt, zählt
  `accounts_unclear`.
  `tests/test_wiso_fdb_late_accounts.py`
- **Eine Änderung innerhalb einer weiter bestehenden Buchungsgruppe bemerkt der Import nicht** – außer der leeren Kontoseite.
- **In der App gelöscht:** Ein Satz, dessen Gruppe noch andere Zeilen in der App hat, bleibt weg; war es die letzte Zeile der Gruppe, kennt die App die
  Gruppe nicht mehr, und der nächste Lauf legt den Satz wieder an (der Hinweis über dem Formular sagt es, `STOCK_NOTICE_WISO_ROWS`).
- Grenzen: Die Suche braucht dieselben Konten (Basiskonto-Altbestand, Altzeilen auf 1000–1099: neu angelegt, Altzeile gemeldet,
  bis zum Bereinigen doppelt). Gedacht für EINE WISO-Datenbank je Bestand (anderer Mandant: nicht unterstützt). Neu gerechneter
  AfA-Plan unter neuer Gruppe zählt das Jahr bis zum Bereinigen doppelt.

### Upload und Bedienung (*Daten* → „Import aus der Datenbank“)

- **Das Ergebnis steht kurz da, der Rest eingeklappt:** Zu sehen sind die Meldung nach dem Lauf, die gelesene Datei, eine Zeile mit den Zählungen
  der Bankbewegungen (`_fdb_bank_summary`) und – weil dann nichts importiert ist – eine unpassende Datenbank. Alles Weitere steht in zwei
  eingeklappten Gruppen mit der Zahl ihrer Punkte (`_notice_groups`): „Bitte prüfen“ (in Warnfarbe, zuerst) und „Hinweise“. Jeder Punkt trägt seine
  Art (`_import_notice_items`: `warn` oder `info`); ein neuer Punkt, der nachzusehen ist, gehört zu `warn` – kein Punkt entfällt, nur weil er
  eingeklappt ist. Der Kasten des Textimports zeigt dieselben Texte offen. `tests/test_wiso_fdb_result_box.py`.
- **Was fehlt, steht im Ergebnis:** `errors`, nicht übernommene und abweichende Rechnungen und Kunden (`_FDB_LISTS`), leere Kontoseiten (`accounts_unclear`,
  `unresolved_accounts`), gekürzte Texte; die Meldung nach dem Lauf zählt Ausgelassenes (`refused`) und ist dann gelb.
- **Ein Lauf, der scheitert, ersetzt das gespeicherte Ergebnis** (`failed`: der feste Satz der Meldung) – der Kasten zeigte sonst das des vorigen Laufs. Hatte
  er schon geschrieben, nennt `WISO_FDB_ABORTED`, was dazugekommen ist: gezählt am Bestand (`wiso_import_counts`), nicht aus den Zählern des Laufs.
- **Dateien kommen als Upload (`server/wiso_upload.py`), einen Serverpfad nimmt der Import nicht entgegen:** `DB1.FDB` (Pflicht),
  optional `DB0.FDB`, roher Body über `POST /wiso/fdb-upload?slot=client|standard[&upload=<Kennung>]`; das Formular nennt danach
  nur die Kennung (`upload`).
- Ablage `<Datenordner>/upload_tmp/wiso_fdb/<Kennung>/` mit FESTEN Namen (Browser-Dateiname nie verwendet). Kennung
  (`secrets.token_hex(16)`, gegen `[0-9a-f]{32}` geprüft, Ordner direkt unter der Wurzel, kein Link) ist die einzige Eingabe, die
  einen Pfad bestimmt. Vor dem ersten gelesenen Byte: Token, Demo-Modus, Slot, Kennung, Länge, freier Platz. Schreiben in
  `*.part`, nach voller Länge umbenennen.
- **Freier Platz für ALLE laufenden Uploads zusammen:** Jeder `store` meldet vor dem ersten Byte an, wie viel er noch schreiben will
  (`pending_bytes`, je Prozess unter einem Lock); der Betrag sinkt mit jedem geschriebenen Stück, und in jedem Ausgang – Erfolg,
  Abbruch, Fehler – ist der Rest abgemeldet. Jede Prüfung verlangt, dass der freie Platz für den eigenen Rest, die Reste aller anderen
  laufenden Uploads und `FREE_SPACE_MARGIN` (64 MB) reicht: die Prüfung der Route vor dem Lesen des Bodys (`enough_space(Länge)`)
  ebenso wie die von `store` – vor dem ersten Byte (Anmelden und Prüfen in einem Zug), nach jeweils `SPACE_CHECK_EVERY` = 16 MB und
  je gelesenem Stück, wenn seit dem letzten Prüfpunkt mehr als `MARKER_REFRESH_AFTER` = 60 Sekunden (`time.monotonic`) vergangen
  sind. Reicht der Platz nicht, endet der Upload mit `UploadNoSpace`: Teildatei weg (eine frühere Datei im Ordner bleibt), ein in
  dieser Anfrage angelegter Ordner weg, Antwort 507 mit demselben Satz wie die Prüfung vor dem Lesen (`NO_SPACE_TEXT`), Verbindung zu
  (`_refuse_body`); der Rest des Bodys wird weder geschrieben noch als nächste Anfrage gelesen.
- **Der Grund einer Ablehnung wird nachgefragt:** Lehnt der Server ab, während der Browser noch sendet, schließt er die Verbindung, und
  seine Antwort kommt im Browser nicht an – nur der Abbruch. Jede Upload-Anfrage der Seite trägt darum eine gewürfelte Kennung
  (`attempt`, 32 Hex-Zeichen, kein Geheimnis). Die Route merkt den festen Satz jeder Ablehnung nach dem Token zu dieser Kennung
  (`wiso_upload.note_failure`: je Benutzer höchstens `FAILURES_PER_USER` = 8, je `FAILURE_KEEP` = 300 Sekunden, nur im Speicher; nie
  ein Ausnahmetext oder Pfad), und die Seite fragt ihn nach einem Abbruch auf einer eigenen Verbindung ab: `POST /wiso/fdb-upload-result`
  (JSON `{"attempt"}`, `_JSON_PATHS` + `_POST_ONLY_JSON_PATHS`, `handlers.handle_wiso_upload_result`; Antwort `reason`, liest nur, zeigt
  nie den Versuch eines anderen Benutzers). Nicht gemerkt wird ein unvollständiger Body (`UploadIncomplete`): Kommt kein Satz zurück,
  nennt die Seite den Abbruch der Verbindung. Der Body einer abgelehnten Anfrage wird dafür nicht weggelesen (`sicherheit.md`). Die
  übrigen Uploads fragen auf demselben Weg nach, mit der Kennung im Kopf `X-Upload-Attempt` (`sicherheit.md`).
- **Je Benutzer höchstens EIN wartender Upload** (`begin` und `sweep` räumen alle anderen Ordner weg) – nie aber einen Ordner mit
  frischem Marker: `.importing` (ein Import läuft, höchstens `STALE_AFTER` = 6 Stunden alt) oder mindestens einem Marker
  `.uploading-<32 Hex-Zeichen>` (eine Datei kommt gerade an, höchstens `UPLOAD_STALE_AFTER` = 1 Stunde alt; ein älterer stammt von
  einem Prozessabbruch). Als Marker zählt nur eine reguläre Datei (`lstat`), ein Link oder Ordner dieses Namens nicht.
  - Jeder `store` legt seinen eigenen Marker an (`O_CREAT | O_EXCL | O_NOFOLLOW`, Name aus `secrets.token_hex(16)`), frischt ihn mit
    jedem Prüfpunkt auf und entfernt nur ihn – auch bei Abbruch und Fehler. Zwei `store` in einem Ordner schützen ihn, bis der
    zweite endet.
  - `begin()` legt nur den Ordner an. `begin(uploading=True)` (so ruft die Route es auf) legt `.uploading-<Kennung>` im selben Zug mit
    dem Ordner an: Er ist geschützt, bis `store` seinen eigenen Marker trägt. Der Marker entfällt mit dem Ende des ersten `store`
    dieser Kennung (in jedem Ausgang); kommt kein `store`, schützt er den Ordner höchstens `UPLOAD_STALE_AFTER`.
  - Ein Marker ist nie eine Datei des Imports: `files` kennt nur `DB1.FDB` und `DB0.FDB`. `discard` und `sweep` räumen veraltete mit
    dem Ordner ab.
- **Ein Lock je Prozess** (`_folders`; der Server ist EIN Prozess) umschließt jede Entscheidung über Ordner und Marker: das Räumen
  in `sweep` (Entscheiden und Entfernen), das Anlegen von Ordner und Marker in `begin`, das Setzen und Auffrischen der Marker (auch
  `.importing`), bei `store` die letzte Prüfung samt `os.replace`, und `discard`. Kein Thread setzt so einen Marker zwischen
  Entscheiden und Räumen eines anderen.
- **`_touch` fasst nur eine eigene reguläre Datei als Marker an:** Es öffnet mit `O_NOFOLLOW | O_NONBLOCK` (ein Link wird nie
  verfolgt, ein FIFO lässt den Aufruf nicht hängen), prüft per `fstat` auf eine reguläre Datei mit `st_nlink == 1` (ein harter Link
  auf eine fremde Datei bleibt unverändert) – sonst `OSError` – und setzt die Zeit über den Deskriptor (`os.utime`; unter Windows über das Handle der geöffneten Datei,
  `_touch_handle`, nie über den Pfad); in einen Marker wird nie geschrieben. Das gilt für das Auffrischen der Marker der Uploads wie für `.importing` (`mark_importing`).
- **Import und Upload derselben Kennung:** `handle_wiso_fdb_import` markiert den Ordner zuerst (`mark_importing`) und fragt dann
  `files` nach den Dateien. Läuft in einem Ordner ein Import, schreibt `store` nichts hinein (`UploadFailed`): geprüft vor dem ersten
  Byte, an jedem Prüfpunkt und – unter dem Lock – unmittelbar vor `os.replace`. Beide Schritte des Imports (Buchungen, Zahlungen)
  lesen so dieselben Bytes. Der Import räumt seinen Ordner trotzdem ab; ein gleichzeitiger Upload derselben Kennung endet dann mit
  einem Fehler.
- **Feste Sätze:** `UploadIncomplete` und `UploadFailed` tragen nie den Text ihrer Ursache oder einen Pfad (`raise … from`); die Route
  schreibt die volle Ausnahme ins Server-Log und antwortet fest: 400 „Ungültige Anfrage.“, 500 „Die Datei konnte nicht gespeichert
  werden – Einzelheiten stehen im Server-Log.“, 507 `NO_SPACE_TEXT`. Ebenso die Fehlerliste des Imports: Lässt sich eine Datei nicht
  lesen, steht in `errors` EINE Zeile `<Dateiname>: <Grund>` (`DB1.FDB: keine Firebird-Datei` – der Name einmal, kein Pfad); den Grund
  nennt nur `OdsError`, jede andere Ausnahme gibt `FILE_UNREADABLE` (für Kunden und Zahlungen `CUSTOMER_FAILED`, `PAYMENT_FAILED`; nur
  `ContactRefused` nennt seinen Klartext). `tests/test_wiso_fdb_upload.py`, `tests/test_wiso_fdb_upload_hardening.py`
- **`handle_wiso_fdb_import` löscht den Zwischenordner in jedem Fall** (`finally: discard`), und **kein Serverpfad geht in
  Antwort, Weiterleitung oder `wiso_fdb_result.json`** (`_without_upload_path`) – nicht aufweichen. `result['unreadable']` ist
  ein Fehler der Seite. `WisoDatabase.check` bricht vor dem Schreiben ab, wenn Tabellen/Spalten abweichen.
- **Gedacht für einen leeren Bestand:** Ist `Bookings` nicht leer (`Database.wiso_import_stock`), zeigt das Formular Hinweis und
  Pflicht-Kästchen (`confirm_existing`, genau `1`); `handlers.handle_wiso_fdb_import` prüft das vor jedem Zugriff auf die Datei
  und importiert sonst nichts. `Database.import_wiso_fdb` selbst prüft nichts. Leer macht ihn *Daten* → „Bestand leeren“ (auch die
  Bankbewegungen; `sicherung.md`) – danach keine Rückfrage. Reihenfolge danach: Kontoauszüge einlesen, dann die WISO-Datenbank.

### Anlagen

- Anschaffungswert und Verkaufserlös stehen **netto** in den Büchern. Der Erlös trägt in WISO keine `INVENTORYID`; nicht
  eindeutig über den Abgangstext → Feld leer.
- **Anschaffungswert** (`_purchase_price`): Summe der positiven Zahlungen plus `PURCHASEAMOUNTNET`, wenn über 1,00 € und nicht auf
  den Cent gleich der Zahlungssumme. Zählt er zusätzlich, warnt der Import je Anlage; Rest über 1,00 € bei nicht abgegangener
  Anlage ohne geplantes Jahr: `depreciation_rest_warnings`.
- **Wiedererkannt** wird eine Anlage (`db/wiso_assets.py`, `match_assets`, für Buchungs- und Anlagenschritt dieselbe Regel) der Reihe nach an
  1. Name, Kaufdatum und Preis, wenn es auf beiden Seiten nur eine solche gibt – gleich, welche Nummer sie trägt
  2. der in der Datei eindeutigen Inventarnummer und dazu dem Namen (ohne Namen: dem Kaufdatum oder Preis) oder Kaufdatum und Preis – ein gleicher Wert
     genügt nicht: Die Nummer kann neu vergeben sein
  3. Name, Kaufdatum und Preis unter mehreren gleichen, zuerst mit demselben Verkaufsdatum; dann an zwei dieser drei, wenn es auf beiden Seiten nur eine
     solche gibt – beides **nie an einer Anlage der App mit einer anderen Nummer**
- Was übrig bleibt, wird genannt: eine Anlage der App, die einer der Datei gleicht (`equal_assets`) oder deren Nummer dort eine andere trägt
  (`asset_replaced`). Zwei Anlagen der Datei mit derselben Nummer sind zwei Anlagen; die zweite kommt ohne Nummer in den Bestand (`InventoryNumber` ist
  eindeutig).
- **An einer vorhandenen Anlage** (`merge_asset`) führt die Datenbank Kaufdatum, Preis und einen Verkauf, den sie kennt – jeder ersetzte Wert steht in
  `asset_warnings`. **Ein Verkauf, den nur die App kennt, bleibt** (gemeldet): Für die Jahre danach entstehen weder AfA-Satz noch Planzeile. Name, Nutzungsdauer,
  Anlagekonto, Nummer, der Status „Abgang“ und was die Datei nicht nennt (Preis, Erlös), bleiben ebenso. Ausnahme sind die Platzhalter des Imports selbst
  („Anlagegut“, „1 Jahr“ ohne Planjahre): Nennt die Datei den Wert inzwischen, gilt er.
- Ohne Kaufdatum wird keine Anlage angelegt (gemeldet). Anlagen und Plan entstehen in EINER Transaktion.

### Vorausgeplante AfA

- **Ein AfA-Satz mit Datum nach dem Importtag wird nie als Buchung angelegt** (`today`; `future_depreciations_skipped`). AfA-Satz
  = `INVENTORYID` und `INVENTORYAMORTID` oder `ACCOUNTINGKIND = 28`; Spalte da und leer, Art nicht 28 → Abgangsbuchung; kennt der
  Satz die Spalte nicht: gleiche Anlage, Datum, Betrag einer Zeile der AfA-Tabelle. Anlage nur über eindeutige Inventarnummer,
  sonst Warnung.
- **Satz einer Anlage nach ihrem Abgangsjahr** (jeder Satz mit `INVENTORYID` einer abgegangenen Anlage, meist die AfA des
  Erinnerungswerts): Nur der künftige bleibt weg (Datum nach dem Importtag, `memo_rows_skipped` – was die Quelle für eine abgegangene Anlage
  weiterplant). Einen solchen Satz mit erreichtem Datum führt die Quelle in ihren Büchern und schreibt ihn in den Stapel (an ihren Stapeln
  gemessen): Er wird gelesen und angelegt wie jeder andere (`WisoBooking.after_disposal_year`) – auch nachgetragen, wenn seine Gruppe schon im
  Bestand steht (ein Lauf vor seinem Datum hat ihn weggelassen; eine Planzeile gibt es für das Jahr nicht). Der AfA-Plan einer Anlage, die
  als abgegangen importiert wird, endet weiter mit dem Abgangsjahr.
- **Der Planstatus folgt der Buchung, nicht dem Datum:** `AssetDepreciations`-Jahr ist `booked`, wenn sein AfA-Satz in den Büchern
  steht, sonst `planned`. `_insert_wiso_bookings` führt den Status in seiner Transaktion mit (`BEGIN IMMEDIATE`; auch bei
  `with_assets=False`), `_insert_wiso_assets` legt neue Planzeilen nach derselben Menge an, hebt/senkt sonst nie. Buchungen vor
  Anlagen. Hat die App ein Jahr selbst gebucht (`Booking_ID`), bleibt die Planzeile (`depreciation_conflicts`).
- **Bekannte Quellgruppe:** nie neu anlegen – Ausnahme: Gruppe hat für das Jahr keine Zeile und die eindeutig zugeordnete Anlage
  führt es als `planned` → nachtragen. Nicht genau passende Zeile: Jahr gilt als gebucht. Künftige AfA aus älterem Import bleibt
  (`future_depreciations_kept`).
- Planzeile, die `booked` wird, trägt den **Betrag der Bücher** (Wirkung der AfA-Sätze auf das Anlagekonto, nie unter 0); der
  WISO-Planwert aktualisiert nur `planned`. Abweichung des App-Plans (`depreciation_plan`) über 1,00 €:
  `depreciation_plan_mismatches`. Nicht aufweichen – sonst doppelte oder fehlende AfA.

### Rechnungen

- Positionstext: Blob (`ARTDESCR`, Text oder RTF) an der Auftragsposition, auf die `ORDPOSID` zeigt. Einheiten: UN/ECE-Code aus
  `SUP_ARTICLES_UNITS.OPENTRANSCODE`. RTF (`rtf.py`): Zeichen jenseits der Codepage samt Ersatzzeichen (`\uN`, `\ucN`); eine einzelne Hälfte eines Zeichens
  wird U+FFFD – die Datenbank nähme sie nicht.
- **Alle Rechnungen entstehen in EINER Transaktion, jede mit ihren Positionen** (Sicherungspunkt je Rechnung): Eine Rechnung ohne Positionen erkennte der
  nächste Lauf an der Nummer wieder und ließe sie so. Eine, die sich nicht speichern lässt, hält die übrigen nicht auf. Regeln und Sätze: `db/wiso_invoices.py`
  (rein).
- **Nichts wird still ausgelassen:** ohne Nummer, ohne Datum, zweite Rechnung mit derselben Nummer (die erste zählt, auch für die Zahlungen), ein Betrag, eine
  Menge oder ein Steuersatz, mit dem sich nicht rechnen lässt (`money.is_amount`), nicht speicherbar → `invoices_refused`. Unter der Nummer steht in der App ein anderes Datum, ein anderer Betrag oder keine Position → `invoices_differ`; die
  Rechnung der App bleibt. Ein Zahlungsziel, das keinen Tag ergibt: ohne Fälligkeit, mit Hinweis.
- Steuer: `VAT1` + `VAT2`, der Satz ist der erste mit Steuer (`VAT2PERC` ist vorbelegt und zählt nur mit Betrag). Zwei Sätze oder Summen, die nicht aufgehen:
  übernommen, wie sie sind, mit Hinweis (`_tax_warnings`).
- Kunden behalten ihre WISO-Nummer; Sammelposten („(alle)“, nicht-positive Id) sind keine Kunden. Ohne Nummer oder mit der eines anderen Kunden der Datei: nicht
  angelegt und genannt (`customers_refused`) – seine Rechnungen hängen an keinem Kontakt, nie an dem des anderen. Heißt der Kontakt der App anders, bleibt er
  (`customers_differ`). `tests/test_wiso_invoices.py`
- Land (Kunde und Rechnung): Die Quelle kürzt wie das Kfz-Kennzeichen ab (`COUNTRY_CODES`), die App nach ISO 3166-1; ohne Angabe Deutschland. Zwei Buchstaben, die ISO kennt, gelten als ISO-Kürzel. Was weder Kürzel noch
  Name eines Landes ist, bleibt stehen, wie es dasteht, und wird genannt (`countries_unknown`) – nie still Deutschland.
- **Zahlungen** (`link_wiso_invoice_payments`, nach dem Abgleich; was zuzuordnen ist, entscheidet `db/wiso_payments.py` rein): Eine Zuordnung nennt den Satz
  oder seine Bankbewegung, je nachdem, was es beim Zuordnen gab. Gesucht wird darum an **allen** Buchungen einer Zahlung (Satz über den Vermerk der Quelle,
  seine Bewegung, die Bewegung ihres Umsatzes), bevor eine neue entsteht – sonst stünde sie doppelt an der Rechnung. Nicht lockern.
  - Eine **Umbuchung** zwischen zwei Zahlungskonten (Verrechnungskonto an Bank) ist keine zweite Zahlung, soweit ein anderer Satz der Rechnung ihr Geld zeigt;
    zeigt kein Satz eine Zahlung, ist sie es selbst (`split_bookings`). Bleibt es ungewiss, zählt sie, soweit die Rechnung damit nicht überzahlt ist – und
    steht in jedem Fall im Ergebnis. Über den Rechnungsbetrag hinaus zählt keine Umbuchung, ohne genannt zu werden.
  - **Keine Buchung bezahlt zwei Rechnungen** (`other_invoices`): Hängt sie schon an einer anderen, der die Datei sie nicht gibt, und hat sie keinen Platz für
    beide, wird nicht zugeordnet. Belegt ist, was an ihr und an ihren Sätzen hängt, auch von derselben Rechnung. Platz sind ihr Betrag und was davon einbehalten
    wurde (`_kept_back`): Sätze in der Gegenrichtung mit genau einer Seite auf einem Zahlungskonto, die zu keiner Rechnung gehören. Skonto und Erstattung der
    App, ein zurückgebuchter Erlös und eine Umbuchung machen keinen Platz. Zum Schluss prüft `_overbooked_payments` den fertigen Stand: Hängt an einer Buchung
    mehr, als sie hat, steht es im Ergebnis – außer die Datei selbst führt es so (nicht, wenn die App eine der Zuordnungen geschrieben hat, und nicht, wenn ein
    Satz nur in der App unter der Bewegung steht und die Datei deren Kontoumsatz einem anderen Vorgang gibt) oder die anderen Hinweise erklären es (trügen
    deren Rechnungen, was ihnen die Datei dort gibt, wäre für alles Platz).
  - Eine gleich hohe Zuordnung an einer fremden Buchung gilt als dieselbe Zahlung, außer es sind zwei verschiedene Kontoumsätze der Datei oder mehr als
    `SAME_MOVEMENT_DAYS` Tage dazwischen (Raten).
  - **In der Quelle umgehängt oder gelöst** (`strays`): Eine Zuordnung an einer Buchung, die die Datei selbst gebucht hat und dieser Rechnung nicht gibt, steht im
    Ergebnis – die Rechnung sähe sonst still bezahlt aus. Das gilt auch an der Bewegung ihres Kontoumsatzes, von der der Satz in der App gelöst wurde. Kein
    Hinweis an einer Rechnung, die die Datei nicht kennt.
  - **In der App zugeordnet** (`Link.by_app`, erkannt an den markierten Sätzen unter der Bewegung wie in `_payment_children`) ist, was die Sätze unter einer
    Bewegung frei lassen. Neben einer Zahlung, deren Satz dort steht, ist es also anderes Geld (`_can_stand_for`): nie doppelt, nie umgehängt, und die Zahlung
    selbst kommt daneben an ihren Satz. Steht ihr Satz woanders oder nicht in den Büchern, kann es ihr Geld sein – dann ist es eine Zuordnung wie jede andere.
    Ebenso, wenn der Import den Satz übernommen hat, den die App für diese Zuordnung geschrieben hat (gleicher Tag, Betrag und Text wie in der Datei).
  - **Zum Entfernen rät ein Hinweis nur, wenn danach keine Zahlung fehlt oder der nächste Import sie wieder zuordnet.** Das zeigt ein Probelauf ohne die
    Zuordnung (`come_back`), auch für die andere Rechnung, bei der etwas zu entfernen wäre (`_plan_invoices`). Verloren wäre die Zahlung zum Beispiel an einer
    in der App stornierten Rechnung, an einer mit anderem Betrag, ohne ihren Satz und neben einer anderen Rechnung, die an ihrer Buchung bleibt. Was die App
    zugeordnet hat, bringt kein Import zurück: Dazu rät er nur, wenn es sicher dasselbe Geld ist, sonst heißt es „bitte prüfen“.
  - Rechnung **in der App storniert:** gelesen zusammen mit Stornorechnung und Ersatzrechnung; zugeordnet wird nur noch eine Erstattung bis zum Guthaben.
  - Vorhandene Zuordnungen ändert, versetzt oder löscht der Import nie. Was nicht zusammenpasst (doppelt zugeordnet, anderer Betrag, an einer anderen
    Buchung, die Rechnung wäre überzahlt, Satz fehlt, Rechnung in der App storniert oder mit anderem Betrag), steht in `payment_warnings` – eine Erstattung
    ohne Satz auch, wenn die Rechnung gedeckt aussieht, und eine Zuordnung aus einem früheren Import, deren Betrag nicht zur Datei passt, auch, wenn kein Satz
    ihrer Zahlung in den Büchern steht (gelöscht, ausgelassen, Betrag in der Quelle geändert).
  - Mehrere Sätze einer Rechnung unter einer Bewegung ergeben EINE Zuordnung mit ihrer Summe. Trägt die Bewegung schon einen Teil davon, kommen die übrigen an
    ihren Satz (`_paid_by`, `per_booking`).
  - **Eine in der App entfernte Zuordnung kommt zurück**, wenn die Datenbank die Zahlung führt: Von Hand ließe sie sich nicht wieder anlegen (die Bewegung hat ihre
    Sätze schon). `payments_added` nennt jede neue Zuordnung an einer Rechnung, die in der App schon geändert war.
  - `tests/test_wiso_payments.py` (die Regeln), `tests/test_wiso_fdb_reimport.py`, Anlagen: `tests/test_wiso_fdb_reimport_assets.py`
