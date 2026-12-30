# Oberfläche: Layout, Abschicken und Zeitraum-Menüzeile

## Styling

- **Für den PC-Bildschirm:** uBuchhaltung ist eine Webanwendung für den Schreibtisch – kompakte Dichte, keine Handy- oder Touch-Optik (große Knöpfe, hohe Zeilen). Ausnahme: die mobilen Seiten unter `/m` mit eigenem Gerüst und eigener Datei `mobil.css` (`mobil.md`); an den Seiten für den PC ändern sie nichts.
- **Rechnungen und Angebote:** Das Belegformular rechts ist fest 820px breit (bildet das Blatt nach); das Raster trägt die Breite (`.gridDocForm` neben `.grid2Cols`: `minmax(0, 1fr) 820px`), **nie ein Inline-`min-width`**.
  Liste links (`.docList`): jede Spalte so schmal wie der Inhalt, Kunde bekommt den Rest (gekürzt, ganzer Name im Tooltip); 1441–1700px: Netto und „gültig bis“ entfallen (`.docWide`); bis 1440px steht das Formular unter der niedrigen Liste.
  Gerechnet wird in CSS-Pixeln – die Seite nie selbst gegen die Skalierung verkleinern (`zoom`, `devicePixelRatio`). `tests/test_document_page_layout.py`
- **Maske rechts, ein Drittel der Seite (`.grid2Cols`):** Ab 1280px Fensterbreite ragt nichts aus seinem Kasten. Kontrollkästchen stehen in so vielen Spalten, wie passen (`.check-grid`); eine Tabelle in der Maske ist
  `.reportTable.planTable` in `.tableScroll` (Beträge `.num`; was auch anderswo steht, trägt `.planWide` und entfällt bis 1700px), und ein Formular zu einer Zeile klappt in einer eigenen Zeile über die ganze Breite auf,
  nie in einer Zelle. In der Liste links bleiben Stift und Papierkorb am rechten Rand stehen, auch wenn sie rollt (`.compactList`). `tests/test_form_column_layout.py`
- **Meldungen:** `fetch` sagt auf jeder Seite für den PC, was los ist (`app.js`): Anmeldung abgelaufen, Server nicht erreichbar, unerwartete Antwort. Bleibt bei einer Anfrage, die etwas
  ändert, die Antwort aus, kann sie angekommen sein – der Satz bittet nachzusehen, statt zum zweiten Versuch einzuladen. Wer einen Fehler abfängt, zeigt
  `appErrorText(error, 'fester Satz')` – diesen Text, wenn es einer davon ist, sonst den festen Satz, nie den Text der Ausnahme. Eine Meldung verschwindet nach ihrer eigenen Uhr, ein Fehler
  bleibt stehen. `tests/test_page_requests.py`
- **Dritte Menüzeile (Zeitraum):** Auf jeder Seite mit Zeitraum (Dashboard, Buchungen, Rechnungen, Belege, Arbeitszeiten, Fahrten, die fünf Auswertungen) entsteht sie allein aus `period.period_filter_widget`
  (Von/Bis, fünf Jahresknöpfe in eigenem Block, Monatsknöpfe) und **nie als eigenes Formular einer Seite** (sonst springt die Querlinie unter den drei Menüzeilen von Seite zu Seite).
  Je Seite hält ein Test fest, dass der Inhalt von `.header3` genau das Ergebnis der Hilfsfunktion ist (`tests/test_period_menu_row.py`, für die Voranmeldung `tests/test_ustva.py`).
  - Die Knöpfe der Zeile sind schmaler als der Browser-Standard (`.header3 button` in `buch.css`): fünf Jahres- und zwölf Monatsknöpfe bleiben bis ca. 1040px Fensterbreite in einer Zeile. Aktiver Jahres-/Monatsknopf in beiden Farbschemata hervorgehoben (`button.active`).
  - **Eintippen lädt nicht:** Beim Tippen meldet der Browser nach jeder Ziffer ein gültiges Datum. Geladen wird mit Enter oder wenn beide Felder verlassen sind, ein Tag aus dem Kalender gleich (`period.js`).
    Führt ein Klick auf einen Knopf oder Link aus den Feldern, gilt der Klick: Die Felder zeigen wieder den Zeitraum der Seite, eine Meldung sagt es. `tests/test_period_typing.py`
  - Monatsknöpfe (`months=`): `toggle` (Standard: Klick auf den aktiven Monat schaltet aufs ganze Jahr), `always` (Monatsauswertungen: immer genau ein Monat aktiv), `none` (Dashboard: kein Monatsblock, Jahresknöpfe wählen das ganze Jahr).
    Zusatzparameter in `extra_params` (Liste wiederholt den Schlüssel: `acct=1&acct=2`).
  - **Auswertungen nehmen den gemeinsamen Zeitraum** (Adresse > Cookie > laufendes Jahr, `resolve_period`); die Monatsauswertungen (BWA, Summen- und Saldenliste, Liquidität, Umsatzsteuer-Voranmeldung) leiten den Monat daraus ab (`period.period_month`):
    genau ein Kalendermonat → dieser; sonst der Monat des Bis-Datums (ganzes Jahr = Dezember), im laufenden Jahr höchstens der laufende Monat.
  - Eine Zusatzauswahl einer Seite (z. B. „Darstellung“ von BWA und Liquidität oder „Anmeldezeitraum“ (`art`) der Umsatzsteuer-Voranmeldung: kleines GET-Formular mit versteckten Feldern `from`/`to`) steht im Inhalt in der Zeile mit dem PDF-Knopf – nie in der Menüzeile. Die Voranmeldung ist eine Monatsauswertung mit Monatsknöpfen `always`; `art` steht in den Adressen der Knöpfe, solange es nicht `monat` ist.

## Skripte

- **Eine Datei je Seite oder gemeinsamem Baustein in `static/js`**, eingebunden nur über `pages.script` (Daten: `sicherheit.md`) und an ihrer Stelle in der Seite, ohne `defer`: Was ein Skript beim
  Laden anfasst, steht davor. `app.js` steht am Ende jeder Seite für den PC und trägt, was alle brauchen: `fetch` mit lesbaren Fehlern, Meldung, Rückfrage, Abschicken, Stift.
- **Knöpfe und Felder nennen ihre Funktion mit `pages.on`** (`sicherheit.md`). `events.js` steht im Kopf und ruft sie, vor jedem Hörer eines Skripts und auch an Zeilen, die erst später dazukommen. Eine neue
  Funktion kommt in die Liste `APP_ACTIONS` dort. Ein Link, der etwas tut, zeigt auf `#`. Ein Hörer im Skript (`addEventListener`) bleibt für `focus` und `blur` und für das, was kein einzelnes Element der Seite betrifft.
- Fehlt ein Skript oder eine Funktion, sagt die Seite es (`appIncomplete`), statt still nichts zu tun.
- Ausgeliefert wie `buch.css`: `?v=<Version>`, ein Jahr `immutable`, ohne Anmeldung lesbar – in einer Datei steht darum nie ein Wert aus dem Bestand. **Änderung an einem Skript = Versionssprung.**
  Welche Dateien es gibt, liest der Server beim Start aus dem Ordner (`app._SCRIPT_FILES`).

## „Zurück“: Auswahl und Zahlen gehören zusammen

- Der Browser setzt nach „Zurück“ die zuletzt gewählten Felder wieder ein, die Zahlen der Seite aber sind die alten. **Ein Feld, dessen Wahl die Seite neu lädt** (Zeitraum, Konten, Darstellung, Person, Status …),
  trägt darum `data-shown` und zeigt wieder den Wert, mit dem sie geladen ist (`app.js`: `appShown`). Ein Filter, der nur im Browser wirkt, läuft bei `pageshow` noch einmal – dort gilt das Feld.
- **Zeilen, die ein Skript anlegt oder entfernt, bekommen keine alten Eingaben zurück:** Lädt der Browser die Seite bei „Zurück“ neu, setzt er die Eingaben nach Name und Reihenfolge wieder ein – sie
  gerieten in eine andere Zeile oder in die unsichtbare Vorlage. Die Felder der Zeilen im Buchungssatz-Editor tragen darum `autocomplete="off"` (`tests/test_split_editor_new_rows.py`), die der Positionen je einen eigenen Namen.
- Der Stift tauscht nur die Maske: Ihre Adresse schreibt allein `appOpened` in den Verlauf (nie `history.pushState` in einer Seite), und „Zurück“ lädt, was in der Adresse steht. `tests/test_going_back.py`
  - Eine Funktion für alle Listen: `openEditForm(url)` in `app.js`, nie eine Kopie in einer Seite. Sie fragt mit `part=form`, und die Route antwortet über `_respond_mask` nur mit dem rechten Bereich
    (`pages.form_part`: von `<div class="gridRightCol` bis `FORM_END`). Was dafür nicht gebraucht wird, rechnet die Seite nicht (Buchungen: `form_only`). `part=form` steht nie im Verlauf – „Zurück“ zeigte sonst ein Bruchstück.
  - Bis die Skripte der neuen Maske gelaufen sind, gelten noch die Daten der vorigen: So lange nimmt der Bereich keine Eingabe an (`inert`), und die nächste Maske wartet.
  - Kommt etwas anderes (Fehler, Anmeldung) oder lässt sich ein Skript der Maske nicht laden, öffnet der Browser die Adresse. Nach zwei schnellen Klicks gilt der letzte. In der Buchungsliste ist der Stift ein Verweis: mit Strg oder Umschalt ein neuer Tab.
    `tests/test_edit_in_place.py` prüft jede Seite mit Stift.
- Das Skript einer Maske läuft dabei noch einmal: Auf oberster Ebene stehen darin nur `var` und `function`, nie `const` oder `let` – sonst bricht es ab, und die Maske bleibt ohne Skript. `tests/test_asset_form.py`

## Abschicken: einmal anlegen, nichts überschreiben

- **Bis zur Antwort geht nichts ein zweites Mal hinaus** (`app.js`): Eine Maske mit Eingaben trägt `data-once` und geht über `appSubmit` – ohne die Seite zu verlassen: Lehnt der
  Server ab, steht sein Satz als Meldung da und die Eingaben bleiben, ebenso bei abgelaufener Anmeldung oder ohne Antwort. Jedes andere Formular und jede Aktion (`appPost`)
  verlässt die Seite und sperrt weitere für höchstens 15 Sekunden (`appLeaving`). Schickt ein Skript selbst ab, ruft es `appSubmit(form)`, nie `form.submit()`.
  - `appSubmit` schickt die Felder wie der Browser (`appFields`: jeder Umbruch als CR LF) und den Kopf `X-App-Submit`: `_respond_form_result` antwortet dann mit JSON (`location` oder
    `error`) statt mit einer Weiterleitung, der das Skript sonst selbst folgte. „Nicht angenommen“ sagt die Seite nur bei 4xx; nach jeder anderen Antwort (etwa 504 eines Proxys) kann der Eintrag gespeichert sein, und die Meldung rät, das zu prüfen.
  - **`error=` und `err=` in der Adresse einer Weiterleitung heißen „abgelehnt, nichts gespeichert“** – für `appSubmit` (die Maske bleibt stehen) wie für `once_per_mask`. Ist gespeichert und trotzdem etwas zu sagen, steht es als `msg=` (`PAYMENT_NOT_ASSIGNED`).
  - Ein Formular umschließt alle Kästen, deren Felder dazugehören: Beginnt es in einem und endet im nächsten, verliert es seine Felder, sobald ein Skript die Seite einsetzt (der Stift, `openEditForm`). Kein Endtag steht ohne Anfang da, und jede `id` gibt es auf einer Seite einmal. `tests/test_output_sweep.py` prüft jede Seite, ohne Ausnahme.
  - Rechnung und Angebot schicken JSON und sperren mit `docSending`; die Seiten am Handy haben ihr eigenes Skript (`mobil.md`).
- **Eine Maske legt höchstens einmal an** (`server/masks.py`): Wer etwas Neues anlegt, das nicht schon Name oder Nummer eindeutig machen, trägt eine Kennung (`masks.id_field`; JSON
  `maskId`), und der Handler ist mit `@once_per_mask` umschlossen (Rechnung und Angebot: `_document_once`). Kommt dieselbe Maske noch einmal – Doppelklick, „Zurück“ und erneut „Speichern“, eine verlorene Antwort –, ist es 409, und die
  Seite fragt, ob aus ihr noch ein Eintrag entstehen soll (dann mit neuer Kennung). Die zweite Anfrage wartet auf die erste; eine Ablehnung verbraucht die Maske nicht.
  - **Die Kennung schreibt der Server in die Seite, nie das Skript beim Laden:** Nach „Zurück“ zeigt der Browser die Seite aus seinem Speicher – nur so ist es dieselbe Maske.
  - Gemerkt sind je Benutzer die letzten 1000 gespeicherten Masken, nur im Speicher und nur mit einer ID oder einem Ja – nie mit Text aus der Anfrage. Ohne das Feld (ein Skript) wird nichts geprüft.
- **Ein älteres Fenster überschreibt nichts:** Jede Maske, die einen vorhandenen Datensatz ändert, trägt den Änderungsstand, den sie zeigt (`masks.state_field`; JSON `loadedState`;
  `db.core.row_state`). Weicht er beim Speichern vom gespeicherten ab, ist nichts geschrieben und ein Satz sagt es (`changed_text`) – geprüft unter der Schreibsperre, vor dem ersten
  Schreiben (`refuse_older`).
  - Für eine neue Maske: die Tabelle in `core.RECORD_ROWS`, `db.record_state` auf der Seite und in der schreibenden Methode (`loaded_state=`), der Handler mit `@if_unchanged('Dieser …')`, eine Zeile in
    `tests/test_masks_older_window_records.py` (dort fällt eine fehlende Adresse `…/update` auf). Füllt ein Skript die Maske aus einer Liste (Belege, Arbeitszeiten, Fahrten), trägt jede Zeile ihren Stand (`data-state`);
    der Satz sagt darum „die Seite neu laden“ – der Stift allein füllte die Maske wieder aus der alten Zeile.
  - Zum Stand gehört, was die Maske zeigt oder schreibt; was sich nebenbei ändert (Status, abgelegte Dateien, die Zusatzzeilen der Anschriften eines Belegs, die ausgeblendeten Spiegel, der Zähler eines Nummernkreises), steht nicht darin. **Eine neue Spalte zählt von selbst mit.**
  - Die Seite liest den Stand VOR den Werten, die sie zeigt – andersherum hielte sie eine Änderung dazwischen für ihre eigene.
  - „Zurück“ auf eine Maske, die ihren Datensatz schon gespeichert hat, lädt sie neu (`appSaved` am Eintrag des Verlaufs; mit `location.replace`, denn `reload()` setzt in manchem Browser die alten Eingaben wieder ein): Sie zeigte sonst den Stand davor und gälte als veraltet. „Als neu anlegen“ ändert den gezeigten Datensatz nicht: Diese Maske bleibt, wie sie ist.
  - Ändert die Maske selbst etwas, ohne neu zu laden, nennt ihr die Antwort den neuen Stand, gelesen in derselben Transaktion (Beleg zuordnen: `stateBefore`/`stateAfter`; Rechnung und
    Angebot: `loadedState`).
- **Ein Umschalter nennt den Stand, den der Nutzer will** (`on=1|0`, Benutzerverwaltung `admin=1|0`), nie „umdrehen“.
- Tests: `tests/test_masks_once.py`, `tests/test_masks_older_window.py`, `tests/test_masks_older_window_records.py`, die Skripte `tests/test_masks_script.py`
