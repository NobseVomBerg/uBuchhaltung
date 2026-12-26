# Arbeitszeiten, Fahrtenbuch, Stundenzettel

## Arbeitszeit

- **Rechnet in Minuten** (`server/pages_worktime.py`: `clock_minutes`, `compute_minutes`, `crosses_midnight`, `format_hours`). Uhrzeiten nur `HH:MM` aus ASCII-Ziffern (0–23, 0–59), sonst 0 Minuten und beim Speichern abgelehnt („Bitte die Uhrzeit als HH:MM angeben.“).
- **Ende vor Beginn = Folgetag** (+ 24 h; Ende = Beginn: 0); Eintrag zählt ganz zu seinem Datum, „(+1)“ in Liste und PDF.
- **Summen aus Minuten, nie aus gerundeten Stunden** (`compute_hours` nur Zeilenanzeige). „Arbeitstage“ = Kalendertage mit Arbeit > 0 Minuten, auf Seite und Stundenzettel gleich.
- Überlappung `_wt_overlaps` (rein) rechnet auf der Zeitachse des Eintragsdatums (über Mitternacht über 24:00 hinaus), Nachbartage nicht. Vorschau `wtUpdateHours` rechnet dieselbe Regel.
- **EINE Stelle schreibt** (`handlers._wt_store`, Anlegen und Ändern): erst `_wt_refusal` (Datum ein ISO-Datum – ein leeres ist ungültig –, Uhrzeit, Art, Pause 0 bis 1440 Minuten, Pausentext, Arbeitsort einer der drei des Formulars, Notiz), dann Überschneidungsprüfung und Schreiben in EINER Transaktion
  (`Database.save_worktime`, `BEGIN IMMEDIATE`; die Prüfung liest die übrigen Einträge des Tages im selben Stand). Der Ort ist vorher aufgelöst (`_wt_parse`), in der Transaktion wird nichts nachgeschlagen.
  Beim Ändern zählt die Person des Eintrags, nie die aus dem Formular. Ein Fehlschlag ist eine Meldung (`?error=`: Überschneidung, Eintrag existiert nicht mehr, keine Person, nicht gespeichert), nie ein stilles Weiter.
  `tests/test_worktime_save.py`
- **Gespeichert wird, was dasteht.** Was die App einsetzt, weicht dem Nutzer, nie umgekehrt. `tests/test_worktime_form.py` (die echten Skripte der Seite in Node gegen den echten Server, `tests/page_js.py`)
  - **Vorlage** (letzter Arbeitseintrag, `wtApplyTemplate`): nur für neue Einträge der Art „Arbeit“ und nur in leere Felder, die der Nutzer nicht angefasst hat (`wtTouched`) – ein berichtigtes Datum bringt nichts zurück. Minuten und Text der Pause kommen nur zusammen, ein freier Ort („Sonstiger“) nur für den Kunden der Vorlage.
  - **Pause:** Nennt der Pausentext Zeitbereiche (`12:00-12:30`, auch `12.00-12.30`), nimmt der Server die Minuten aus ihm (`_wt_pause_minutes_from_text`, auf der Seite dieselbe Regel: `wtPauseMinutesFromText`). Ändert der Nutzer die Minuten von Hand auf einen anderen Wert, leert die Seite den Text und sagt es (`wtOnPauseMinutes`).
    Passen Minuten und Text eines gespeicherten Eintrags nicht zusammen, bleiben sie, solange niemand an der Pause etwas ändert (`_wt_parse` mit `stored`) – eine berichtigte Notiz ändert keine Stunden. Ein neuer Eintrag (Vorlage, Kopie) zeigt gleich die Minuten des Textes.
  - **Urlaub, Krank und Feiertag übernehmen nichts von der Arbeit:** Zeiten, Pause und Arbeitsort sind gesperrt und werden nicht mitgeschickt. Der Kunde fällt weg, den der Nutzer nicht selbst gewählt hat (Vorlage, Auswahl der Kopfzeile, geladener Arbeitstag; der einer gespeicherten Abwesenheit gilt als gewählt); zurück zur Arbeit steht er wieder da (`wtOnKindChosen`, am Handy `_WORKTIME_KIND_JS`).
    Mit einem Kunden stehen sie nur auf dessen Stundenzettel – die Liste nennt ihn („Urlaub (nur für …)“).
  - **Ein gespeicherter Eintrag behält Ort und Kunden.** Den Ort, solange Auswahl und Kunde dieselben sind, auch nach einem Umzug (`_wt_resolve_city` mit `stored`; die Seite zeigt ihn schon vor dem Speichern, `wtSetLocCity`); nur ein leerer wird aus dem Kontakt gefüllt. Ein Kontakt, der kein Kunde (mehr) ist, aber an einem Eintrag der Person steht oder in der Kopfzeile gewählt ist, bleibt im Formular wählbar (`_form_customers`).
- **Personen** (`_persons`, auch für die Fahrten): hinter den wählbaren steht, wer Einträge hat, aber keine wählbare Person mehr ist – nie als erste Wahl der Seite und nicht am Handy, wo sich nur anlegen lässt. Gibt es noch niemanden, steht ein Satz über dem Formular.

## Speichern auf beiden Seiten

- **Ohne die Seite zu verlassen** (`appSubmit` in `server/pages.py`): Lehnt der Server ab (`error=` in seiner Weiterleitung), steht sein Satz als Meldung da und die Eingaben bleiben – ebenso bei abgelaufener Anmeldung oder ohne Antwort. Nur eine Weiterleitung heißt „gespeichert“: Dann geht der Browser dorthin, auch wenn die Seite dort scheitert. „Nicht angenommen“ sagt die Seite nur bei 4xx; nach jeder anderen Antwort (etwa 504 eines Proxys) kann der Eintrag gespeichert sein, und die Meldung rät, das vor dem nächsten Versuch zu prüfen. Solange die Antwort aussteht, schickt ein zweiter Klick nichts. Ohne Skript bleibt der gewöhnliche Weg.
- **Steht der gespeicherte Eintrag nicht in der Liste** (Tag außerhalb des Zeitraums, Arbeitszeit eines anderen Kunden als in der Kopfzeile gewählt), trägt die Adresse `saved=<Tag>`, und die Seite sagt es (`_saved_args`, `saved_note`; nur ein ISO-Datum zählt).

## Fahrtenbuch

- **Bleibt locker** (Entscheidung des Owners): einzelne Fahrten, ohne Tachostand, beliebige Reihenfolge. **Beim Speichern nie ein Anschluss an die Vorfahrt prüfen, weder als Fehler noch Hinweis – nicht einführen.**
- Abgelehnt nur Unmögliches, an EINER Stelle (`handlers._trip_fields`, rein, Anlegen und Ändern): Fahrer/Start-Datum/Ziel fehlen, Datum kein ISO-Datum, Ende vor Start, Uhrzeit nicht `HH:MM`, Kilometer keine ganze Zahl 0 bis 9 999 999,
  Tacho Ende unter Tacho Start, ungültiger Beleg, Text über 500 Zeichen. Meldung als `?error=` (`script_json` + `appMsg`), nichts gespeichert; Formular prüft vorab (`trValidate`), Server maßgeblich.
- **Was die App einsetzt, folgt der Berichtigung; was der Nutzer einträgt, bleibt.** Das End-Datum folgt dem Start, solange es derselbe Tag ist oder leer war (`trEndDays`; auch bei den Zwischenständen, die der Browser beim Tippen meldet); ein anderer Tag – gewählt oder schon gespeichert – bleibt. Kilometer aus einer bekannten Strecke gelten nur für sie: Ein anderes Ziel ersetzt oder leert sie (`trOnRouteChange`), eingetragene und gespeicherte bleiben. `tests/test_trips_form.py`
- **Die Spalten einer Fahrt nennen, nie `SELECT *`** (`db.trips.TRIP_COLUMNS`): In einer Datenbank aus Stand 1 stehen Tacho Start, Tacho Ende und Beleg hinter `CreatedAt` (`versionierung.md`); nach der Stelle gelesen, stünden sie auf der Seite vertauscht, und das nächste Speichern schriebe sie so zurück.
  `insert_trip`/`update_trip` melden Fehlschlag (`None`/`False`).
- **Lückenprüfung nur auf Wunsch** (GET `/trips?…&check_vehicle=&check_year=`, rein lesend): `db.trips.logbook_gaps` (rein), alle Fahrten eines Fahrzeugs im Kalenderjahr, alle Fahrer, Fahrzeug nach `strip()` + `casefold()`.
  Lücke = Fahrt mit Tacho Start, deren nächster Vorgänger mit Tacho Ende anderen Stand hat; Fahrten ohne Tachostand dazwischen zählen (`between`); nach Start ohne Ende ist der Stand unbekannt. Höchstens 100 Einträge plus Zahl.
- Fahrzeuge sind Freitext (Stammliste wäre Schemaänderung).

## „Als neu kopieren“ (Arbeitszeiten, Fahrten)

- **Speichert nichts** (`type="button"`, `wtCopyAsNew`/`trCopyAsNew`): leert die ID, „neu“, Datum heute; angelegt erst mit „Speichern“ (`/worktime/add`, `/trips/add`, alle Prüfungen).
  Arbeitszeit: Vorlage des letzten Eintrags füllt eine Kopie nicht auf (`wtIsCopy`); der Ort des Kunden ist der von heute. Fahrt: Tachostände und Beleg bleiben leer, das Ende folgt dem Start mit der Dauer der Vorlage, ihre Kilometer gelten nur für ihre Strecke. `tests/test_copy_as_new.py`

## Stundenzettel-PDF (`export/pdf_worktime.py`)

- `page_layout(row_count)`: keine Datenzeile/Textzeile unter `BOTTOM_Y`, Summe und Unterschriften zusammen auf der letzten Seite (notfalls eigene Seite), kein Eintrag über zwei Seiten, „Seite n von m“ nur bei mehreren Seiten.
- **Kopf:** Das Logo ist höchstens 60 pt hoch und bleibt auf der Seite; „Person: Name, Firma“ endet wie die Kundenzeile vor ihm mit „…“ (`customer_line`). `tests/test_document_layout.py`
- **Info-Spalte:** Art des Tages, auf Wunsch Arbeitsort (`with_location`), Pausenzeiten (beide nur bei Arbeit), auf Wunsch Notiz (`with_notes`), mit „ · “. Häkchen „Mit Notiz“/„Mit Arbeitsort“ **beide beim Laden an**; Adresse nennt immer beide (`notes`, `location`: nur `1`/`true`/`on` schalten ein, ohne Angabe keines).
- Text **bricht um** (`info_lines`) und endet nach `MAX_INFO_LINES` = 8 Zeilen mit „…“ – nie still abgeschnitten. Gemessen **wie gedruckt** mit Breiten der eingebetteten Schrift (`info_width`; Bausteine in `export/pdf_text.py`).
  **Laufzeit hängt nur von den gedruckten Zeilen ab** (jedes Zeichen höchstens zweimal, nach neun Zeilen Ende); Notiz, Pausentext, Art sind unbegrenzt – nie je Teilstück den ganzen Rest messen. `tests/test_worktime_pdf_info.py`

## Kundenfilter und leere Tage

- **EINE Stelle** (`server/pages_worktime.py`): `customer_filter` (streng: `''` = alle, `'none'` = ohne Kunde, sonst positive ASCII-Ganzzahl 64 Bit, alles andere `None` – auch `customer=%20`), `entry_matches_customer`, `customer_query`; Seite und PDF nehmen dieselbe.
- Kundenzettel = Einträge des Kunden **plus Einträge einer anderen Art als „Arbeit“ ohne Kunden** (Urlaub, Krank, Feiertag – nur Arten des Formulars, `KIND_LABELS`). Nie: Arbeit anderer Kunden, Arbeit ohne Kunde, Urlaub eines anderen Kunden. „ohne Kunde“ = alle ohne Kunden; kein Filter = alles.
- **Ungültig:** Seite = „nicht angegeben“ (`GET /worktime`, `/worktime/edit`, Weiterleitung nach Löschen); **PDF 400** „Ungültiger Kunde.“ (auch ID ohne Kontakt) – nie ein Zettel für alle wegen unlesbarem Kundenwert.
- Auswahl „Kunde“: unbekannte ID bleibt als „Kunde n (unbekannt)“ gewählt, der Filter fällt nie still auf „Alle“. Liste/Summe nur passende Einträge, leere Tage der Monatsansicht bleiben.
  Filter bleibt über Speichern (verstecktes Feld `customer`, nicht `customer_id`), Löschen, Zeitraumwahl, PDF (`pdfBase`); Personenauswahl setzt ihn zurück; neuer Eintrag mit gefiltertem Kunden vorbelegt (`WT_DATA.filterCustomer`, `wtClear`).
- **Stundenzettel** (`generate_worktime_pdf(…, customer, with_empty_days)`): filtert vor allem anderen (Zeilen, Summe, Arbeitstage); vierte Kopfzeile y = 765 („Kunde: …“, gekürzt auf `CUSTOMER_LINE_WIDTH` = 380 pt, `customer_line`, höchstens 200 Zeichen);
  Unterschriftenblock: bei Kundenfilter dieser Kunde (auch ohne Arbeitseintrag), ohne Filter der eine Kunde der Einträge, bei „ohne Kunde“ keiner; Dateiname `Stundenzettel_<Person>_<Kunde>_<Zeitraum>.pdf` („ohne Kunde“ = `ohne-Kunde`, je Name höchstens `FILE_PART_LENGTH` = 80).
- **„Mit leeren Tagen“** (beim Laden an; `empty`: nur `0`/`false`/`off` schalten aus): Monatszettel listet auch Tage ohne Eintrag; über mehrere Monate unverändert. Ohne Filter bleibt jeder Zettel unverändert. `tests/test_worktime_customer_filter.py`
- **ZIP je Kunde** (Knopf neben „PDF“, `GET /worktime/zip`, `export.pdf_worktime.generate_worktime_zip`): ein Zettel je Kunde mit mindestens einem Eintrag der Art „Arbeit“ im Zeitraum, dazu „ohne Kunde“, wenn es Arbeit ohne Kunden gibt – keine Arbeitsstunde fehlt; Urlaub oder Krank allein ergibt keinen Zettel.
  Jeder Zettel ist der von `/worktime/pdf?customer=<ID>` mit denselben Schaltern (`notes`, `location`, `empty`); welche Einträge dazugehören, entscheidet allein `entry_matches_customer`. Eine Kunden-ID ohne Kontakt bekommt im ZIP ihren Zettel („ID n“), während die PDF-Route sie mit 400 ablehnt. Eine Art, die leer oder NULL ist, gilt als Arbeit; eine unbekannte Art ergibt keinen Zettel.
  Trägt ein Arbeitseintrag einen Kundenwert, der weder leer (NULL, `''`, 0) noch eine positive Ganzzahl ist (nur über die SQL-Konsole möglich), gibt es kein ZIP (`WorktimeZipRefused`): Der Eintrag stünde auf keinem Zettel, seine Stunden fehlten still. Abwesenheiten zählen dafür nicht.
  Reihenfolge: Kunden nach Name (ohne Groß-/Kleinschreibung), bei gleichem Namen nach ID, „ohne Kunde“ zuletzt. Namen im ZIP: der Dateiname des einzelnen Zettels (der einzelne Zettel behält ihn); ist er schon vergeben (auch nur in der Schreibweise), steht ` (2)`, ` (3)` vor `.pdf`, damit kein Zettel einen anderen überschreibt.
  Jeder Name im ZIP hat samt Nummer und Endung höchstens `ZIP_NAME_BYTES` = 200 Bytes in UTF-8: Gekürzt wird der Stamm, nie mitten in einem Zeichen, und vor der Prüfung auf einen vergebenen Namen – Namen, die sich erst hinter der Schnittstelle unterscheiden, bekommen ihre Nummer und bleiben verschieden. Das ZIP heißt wie der Zettel ohne Filter (`worktime_filename`, die eine Stelle der Namen), mit `.zip`.
  Die Route liest keinen Kundenwert der Adresse (das ZIP ist immer „je Kunde“; der Knopf nimmt `WT_DATA.zipBase` ohne den Filter der Seite), Person wie beim PDF (400), Zeitraum, Schalter wie `wtOpenPdf`. **Liest nur:** `store=False`, nichts auf der Platte, auch im Demo-Modus.
  Keine Arbeit im Zeitraum: 404, `text/plain`, `Keine Arbeitszeiten im Zeitraum.`, kein leeres ZIP – der Knopf holt das ZIP über `appDownload`, der Satz steht als Meldung auf der Seite. Unlesbarer Kundenwert eines Arbeitseintrags: 409, `text/plain`, fester Satz (`WORKTIME_ZIP_UNREADABLE`, nie der Wert; das Server-Log nennt den Eintrag), auch wenn es sonst keine Arbeit gäbe. Scheitert ein Zettel: 500 mit festem Satz (`Fehler beim Erstellen des ZIP.`, der volle Fehler im Server-Log), kein ZIP mit fehlendem Kunden. `tests/test_worktime_zip.py`

## Notiz und Art

- **Notiz höchstens `NOTE_MAX_LENGTH` = 300 Zeichen** (Entscheidung des Owners): Formularfeld `maxlength` aus der Konstante; Server lehnt beim Anlegen und Ändern ab (EINE Stelle `handlers._wt_refusal`): nichts gespeichert, 303 mit `?error=` und
  „Die Notiz ist zu lang (höchstens 300 Zeichen).“, nie still gekürzt. **Gemessen und gespeichert ohne Leerraum am Rand** (`_wt_parse`: `strip()`).
- **Pausentext höchstens `PAUSE_TEXT_MAX_LENGTH` = 300, frei eingegebener Arbeitsort höchstens `LOCATION_MAX_LENGTH` = 200 Zeichen** (`pages_worktime`; Formularfelder `maxlength` aus den Konstanten; Server `handlers._wt_texts_refusal`, EINE Stelle für Anlegen und Ändern, am PC wie am Handy): gemessen ohne Leerraum am Rand, nie still gekürzt, 303 mit `?error=` und festem Satz. Der Arbeitsort zählt nur bei „Sonstiger“ (`other`); bei „eigener Ort“ und „Ort des Kunden“ stammt er aus dem Kontakt. Beide Texte ohne Zeilenumbruch und Steuerzeichen (Unicode-Kategorie `Cc` sowie U+2028/U+2029; Formatzeichen `Cf` wie U+200D in einem Emoji oder das weiche Trennzeichen sind erlaubt), jeder mit eigenem festem Satz (`_WT_PAUSE_TEXT_FORM_ERROR`, `_WT_LOCATION_FORM_ERROR`); ein zu langer Pausentext wird nie auf Zeitbereiche gelesen. Die Pause in Minuten liest nur ASCII-Ziffern von 0 bis 1440 (leer = 0), sonst `_WT_PAUSE_ERROR`.
- Abgelehnt auch eine **Art, die das Formular nicht kennt** („Bitte eine gültige Art wählen.“). `customer_id` liest nur ASCII-Ziffern, sonst „kein Kunde“. Prüfreihenfolge: Datum, Uhrzeit, Art, Pause, Pausentext, Arbeitsort, Notiz, Überschneidung. Die Art steht nur maskiert auf der Seite.
- **Bestand bleibt:** längere Notizen, Pausentexte und Arbeitsorte weder gekürzt noch migriert; PDF bricht sie um (8 Zeilen, „…“); beim Ändern greift die Prüfung. `tests/test_worktime_note_limit.py`, `tests/test_worktime_text_limits.py`
