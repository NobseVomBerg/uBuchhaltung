# Mobile Seiten unter `/m`

Für das Handy im selben Netz. Die Seiten liefert uBuchhaltung selbst aus – kein eigener Server, keine Token-API. Offenes und
der Gerätetest: `docs/aufgaben.md`.

## Grundsätze

- **Eigenes Gerüst, eigene Datei:** `server/pages_mobile.py` (`shell`) und `static/mobil.css`. Mobile Seiten laden nur `mobil.css` und die Skripte
  `static/js/mobile*.js`, die Seiten für den PC nur `buch.css` und die übrigen; es gibt keine gemeinsame dritte Datei. Übernommenes (Farben der Kennzahl-Kacheln, helles/dunkles Schema)
  ist eine Kopie – wer es ändert, ändert beide Dateien. Kein `style`-Attribut, keine Klasse aus `buch.css`.
- **`/mobil.css`** wird wie `/buch.css` ausgeliefert: Ausnahme im Türsteher, `_LOCK_FREE_ROUTES`, ein Jahr `immutable`, eingebunden mit
  `?v=<Version>`. **Änderung an `mobil.css` = Versionssprung.**
- **Mobile Adressen** sind genau `/m` oder beginnen mit `/m/` (`pages_mobile.is_mobile_path`) – nie ein bloßer Präfixvergleich
  (`/masterdata`, `/mobil.css` sind keine).
- **Kein Schreibweg an den Prüfungen vorbei:** Türsteher, Herkunftsprüfung und CSRF-Token gelten unverändert; geschrieben wird nur über
  die Prüfstellen der Seiten für den PC. Formulare tragen das Token als verstecktes Feld vom Server (`csrf_field`, ohne Skript), ein
  kleines Skript im Gerüst hängt es an schreibende `fetch`-Aufrufe.
- **Rücksprungziele sind feste Adressen im Server** (`pages_mobile.HOME`, `LOGIN`, `WORKTIME`, `TRIP`), nie ein Wert aus dem Formular oder der Adresse.
- Kein automatisches Umleiten nach Gerätetyp, kein Offline-Betrieb, kein Zwischenspeichern von Einträgen im Handy.
- Die Knopfleiste (`pages_mobile.NAV`) nennt eine Seite erst, wenn es sie gibt.
- Das Skript einer Seite ist ein fester Text ohne Werte vom Server (`shell(…, script=…)`), nur `var` und `function`; was auf der
  Seite erscheint, geht nur über `textContent`/`createElement`.

## Anmelden und Abmelden

- Ohne Sitzung leitet der Türsteher eine mobile Adresse nach `/login?m=1` – der Wert ist fest und aus dem Pfad abgeleitet.
- Das Merkmal `m=1` (genau EIN Wert `1`, `pages_mobile.wants_mobile`) wählt nur zwischen zwei festen Zielen und zwei Gerüsten:
  `GET /login?m=1` zeigt die mobile Anmeldeseite; `POST /login` mit dem Formularfeld `m=1` führt nach `/m`, ein Fehlversuch oder eine
  Sperre zeigt wieder die mobile Seite; `POST /logout` mit `m=1` führt nach `/login?m=1`. Ohne das Merkmal bleibt alles wie am PC.
- Kein neuer Weg vor der Anmeldung: Drosselung, `attempt_login` und die Größengrenze `MAX_PREAUTH_BODY` sind dieselben.
- Abmelden ist ein Formular auf `/m` (`POST /logout` mit Token). Benutzer wechseln = abmelden und neu anmelden.
- Automatische Anmeldung und Demo-Modus: keine Anmeldeseite, kein Abmelden – wie am PC.

## Angemeldet bleiben

- Haken „Auf diesem Gerät angemeldet bleiben“ nur auf der mobilen Anmeldung, vorbelegt; nach einem Fehlversuch steht er so, wie er
  abgeschickt wurde. Er zählt nur zusammen mit `m=1` (`pages_mobile.wants_remember`, genau EIN Wert `remember=1`). Die Anmeldung am
  PC bleibt ohne: 7 Tage fest, das Cookie endet mit dem Browser.
- Mit Haken: Sitzung mit `Remember = 1` und 90 Tagen Laufzeit (`auth.REMEMBER_TTL`), Cookie mit `Max-Age`. Jede Nutzung verlängert
  auf wieder 90 Tage, geschrieben wird höchstens einmal am Tag (`auth.use_session`, `REMEMBER_RENEW_AFTER`). Verlängert wird nur das
  Ablaufdatum – **das Sitzungs-Token wechselt nie** (das CSRF-Token hängt daran). Eine Sitzung ohne Haken wird nie verlängert.
- Das verlängerte Cookie ist ein eigener `Set-Cookie`-Header aus `end_headers`, neben einem Cookie der Seite. Das Merkmal dafür gilt
  für genau EINE Anfrage (zurückgesetzt in `handle_one_request`, `_gate` und nach jeder Antwort) – das Handler-Objekt lebt über
  Keep-Alive, ein stehengebliebenes Cookie ginge sonst an die nächste Anfrage der Verbindung. Setzt die Antwort das Sitzungs-Cookie
  selbst (Anmelden, Abmelden), bleibt es bei dem. Eine Datei aus `serve_static_file` (Stylesheets, Logos) trägt nie ein
  Sitzungs-Cookie – solche Antworten dürfen in einem Zwischenspeicher liegen; das Cookie kommt dann mit der nächsten Verlängerung.
- Die Spalte `Remember` ergänzt `init_auth_db` idempotent; Sitzungen aus dem Bestand gelten als nicht gemerkt.
- Verlorenes Handy: Passwort ändern beendet alle Sitzungen des Benutzers, auch die gemerkten (`set_password`); Abmelden am Handy
  löscht die Sitzung auf dem Server.
- Die SQL-Konsole, der DB-Export und „Bestand leeren“ stehen einer gemerkten Sitzung nicht offen, auch einem Administrator nicht (`sicherheit.md`: `auth.sql_console_allowed` und `auth.admin_tools_allowed`, Merkmal im Request-Kontext je Anfrage); ebenso die Benutzerverwaltung (jede schreibende Aktion unter `/users/`, auch das eigene Passwort und die automatische Anmeldung) und – für jeden Benutzer – die Sicherungen (anlegen, herunterladen, wiederherstellen, löschen, Reste entfernen): immer `auth.remembered_request`, dazu der feste Satz `pages.FUNCTION_REMEMBERED_TEXT` statt der Formulare und Verweise. Passwort ändern, Benutzer verwalten und sichern geschieht in einer gewöhnlichen Anmeldung (am PC); alle anderen Seiten und Rechte der Sitzung bleiben, auch Abmelden.
- Grenze: Über HTTP gehen Passwort und Cookie unverschlüsselt durchs Netz, wie am PC; mit langer Sitzung zählt das mehr. HTTPS ist
  die Empfehlung (`DEPLOYMENT.md`).
- Tests: `tests/test_remember_session.py`.

## Kennzahlen (`/m`)

- Die Kacheln eines Kalenderjahres mit dem Vorjahr daneben, alle Konten (wie das Dashboard ohne Kontenauswahl) und auf der
  Grundlage, die in den Stammdaten gewählt ist (`pages_dashboard.stored_basis`: Kacheln heißen und rechnen wie am PC; die
  Überschrift nennt sie wie die Übersicht dort: „Kennzahlen – EÜR“). Die Ansicht des Dashboards wirkt hier nicht. Die Seite
  rechnet nichts: Zahlen aus `pages_dashboard.load_dashboard_data` (ohne den Verlauf aller Jahre), Texte aus `pages_dashboard.kpi_lines`.
  Die Regeln des Dashboards gelten mit (`auswertungen.md`): Der Saldo steht nie allein, ein laufendes Jahr zeigt das Vorjahr ohne
  Veränderung in Prozent. Überträge zwischen eigenen Konten stehen ab einem Cent als eigene Zeile in der Saldo-Kachel – sonst
  ginge die Zeile aus „Übrig vor Entnahmen“ und Privatentnahmen nicht auf. Auf der Grundlage EÜR sind es an derselben Stelle die
  „Sonstigen Zahlungen (nicht im Ergebnis)“ unter dem „Ergebnis der EÜR“.
- Jahr über `?year=`: streng vier ASCII-Ziffern, von `HISTORY_FIRST_YEAR` bis zum laufenden Jahr (`pages_mobile.read_year`); alles
  andere ist das laufende Jahr, nie ein Fehler.
- Die Seite liest und setzt das Cookie `period` nicht und hat keine Zeitraum-Menüzeile.
- Tests: `tests/test_mobile_pages.py`.

## Beleg (`/m/receipt`)

- Zwei Knöpfe mit je einem Dateifeld: „Foto aufnehmen“ (`accept='image/*'`, `capture`) und „Datei wählen“ (PDF, Bild, XML; mehrere).
- **Kein eigener Schreibweg:** Das Skript lädt jede Datei einzeln über `POST /receipts/upload` hoch und lässt den angelegten Beleg
  danach über `POST /receipts/read` lesen – dieselben Routen und Prüfungen wie die Belege-Seite (`belege.md`). Die Seite selbst
  ist nur GET und schreibt nichts. Bricht die Verbindung beim Hochladen ab, fragt das Skript mit der Kennung aus dem Kopf
  `X-Upload-Attempt` über `POST /wiso/fdb-upload-result` (nur lesend, `sicherheit.md`) nach dem Satz der Ablehnung und zeigt ihn statt
  „Keine Verbindung zum Server“; kommt binnen 5 Sekunden keiner, bleibt es bei dieser Meldung. Das Skript trägt dafür eigene
  Helfer: Das Grundskript der Seiten für den PC lädt die mobile Seite nicht.
- Je Datei steht das Ergebnis mit den festen Sätzen der Antwort da: Nummer, Datum mit Herkunft, Hinweis, Stand der Lesung. Ein
  Datum, das nicht aus der Datei stammt, trägt den Zusatz, es am PC zu prüfen. Während des Laufs sind beide Dateifelder gesperrt;
  der Fortschritt steht als Text und Balken da.
- **HEIC wird im Handy abgelehnt**, bevor etwas hochgeladen wird (Endung `.heic`/`.heif` ODER Typ `image/heic`/`image/heif`): Die
  Datei ließe sich weder anzeigen noch lesen. Das ist Komfort der Seite, keine Prüfung des Servers.
- Grenzen, die die Seite nennt (`RECEIPT_LIMITS`): eine Datei = ein Beleg; Fotos werden abgelegt, aber nicht gelesen; die Datei
  bleibt unverändert (kein Verkleinern im Handy); Anhang aus einer anderen App erst speichern, dann „Datei wählen“.
- Demo-Modus: der feste Satz `upload_handler.RECEIPTS_DEMO_REFUSED` statt der Dateifelder, kein Skript; die Sperre der Routen gilt.
- Tests: `tests/test_mobile_receipt.py`.

## Arbeitszeit (`/m/worktime`)

- Formular zum **Anlegen** (Datum heute, Art, Beginn, Ende, Pause in Minuten, Kunde, Notiz); ändern und löschen bleiben am PC.
  Vorbelegt wie am PC aus dem letzten Arbeitseintrag der Person (Kunde, Beginn, Ende, Pause, Arbeitsort). Den Arbeitsort trägt das
  Formular unsichtbar mit und nennt ihn als Text; ändern lässt er sich am PC. Ein freier Ort („Sonstiger“) gilt wie dort nur für den Kunden
  des letzten Eintrags, für einen anderen dessen Ort (`mobile_worktime.js`). Ist ein frei eingegebener Ort aus dem Bestand länger als
  `LOCATION_MAX_LENGTH` oder trägt er einen Zeilenumbruch oder ein Steuerzeichen, lehnt der Server das Speichern mit dem jeweiligen festen Satz ab (`zeiten-fahrten.md`). Darunter die Einträge von heute und die Summe der
  Woche (Montag bis Sonntag, nur Arbeit, aus Minuten: `compute_minutes`, `format_hours`).
- **Beginn, Ende, Pause und Arbeitsort gehören nur zur Art „Arbeit“** – wie am PC (`wtOnKindChange`): Bei jeder anderen Art sperrt das
  Skript der Seite (`mobile_worktime.js`) die Felder, sie werden nicht mitgeschickt. Sonst stünden die Angaben des letzten Arbeitstags in
  einem Urlaubstag. Auch dessen Kunde fällt weg, wenn der Nutzer ihn nicht selbst gewählt hat (`zeiten-fahrten.md`).
- Person: aus der Adresse (`?person=`); ist sie keine der wählbaren (`pages_worktime._persons`), gilt die erste. Gibt es
  mehrere, wechselt ein GET-Formular ohne Skript.
- **Speichern:** `POST /m/worktime/add` (`handlers.handle_mobile_add_worktime`), eine Formular-Route wie `/worktime/add` mit
  Token. Dieselbe Prüfstelle wie am PC (`_wt_parse`, `_wt_store`, `zeiten-fahrten.md`) – die mobile Aktion bestimmt nur das Ziel:
  die feste Adresse `/m/worktime?person=<ID>` mit `saved=1` oder der Meldung als `error=`.
- Die Meldung aus der Adresse (`pages_mobile.read_message`: genau EIN Wert, höchstens 300 Zeichen) erscheint nur als maskierter
  Text.
- **Abgeschickt wird, ohne die Seite zu verlassen** (`data-once`, `mobile_submit.js`, auch bei der Fahrt): Lehnt der Server ab, steht sein Satz
  über dem Knopf, und die Eingaben bleiben. Ist die Anmeldung abgelaufen (Weiterleitung auf eine andere Seite) oder das Token veraltet (403),
  hat der Server noch nichts getan: Das Formular geht den gewöhnlichen Weg. **Nach jeder anderen Antwort nie von selbst noch einmal** – der
  Eintrag kann schon gespeichert sein; der Satz rät, das zu prüfen.
- Doppeltipp: Der Knopf ist gesperrt, solange die Antwort aussteht (Komfort); maßgeblich ist der Server: Einträge mit Uhrzeit hält die
  Überschneidungsregel auf, jeden anderen (Urlaub, Krank, Feiertag) die Kennung der Maske (`mask_id`, `oberflaeche.md`). Kommt dieselbe Maske
  noch einmal („Zurück“ und erneut „Speichern“), antwortet er mit 409, und die Seite fragt, ob aus ihr noch ein Eintrag entstehen soll.
- Tests: `tests/test_mobile_worktime.py`, die Abläufe mit den Skripten beider Formulare `tests/test_mobile_form_script.py`.

## Fahrt (`/m/trip`)

- Formular zum **Anlegen** (Datum, Start, Ziel, Anlass, Fahrzeug, Strecke oder Tacho Start/Ende); ändern und löschen bleiben am PC.
  Ein leerer Start heißt „eigene Adresse“ wie am PC (sie steht als Platzhalter im Feld, gespeichert wird leer); das Fahrzeug ist
  mit dem der letzten Fahrt vorbelegt, die bisherigen stehen als Vorschläge da. Darunter die letzten fünf Fahrten des Fahrers.
- Fahrer: aus der Adresse (`?person=`), sonst die erste wählbare Person; Wechsel wie bei der Arbeitszeit.
- **Speichern:** `POST /m/trip/add` (`handlers.handle_mobile_add_trip`), eine Formular-Route mit Token. Derselbe Kern wie am PC
  (`handlers._trip_add`: `_trip_fields`, `insert_trip`, `zeiten-fahrten.md`) – die mobile Aktion bestimmt nur das Ziel: die feste
  Adresse `/m/trip?person=<ID>` mit `saved=1` oder der Meldung als `error=`.
- **„Bleibt locker“ gilt auch hier:** kein Anschluss an die Vorfahrt, weder Fehler noch Hinweis. Eine doppelt abgeschickte Fahrt hält die
  Kennung der Maske auf (`mask_id`).
- Tests: `tests/test_mobile_trip.py`.

## Startbildschirm

- `manifest.webmanifest` (`start_url` und `scope` `/m`, `display: standalone`), `icon-192.png`, `icon-512.png` und
  `apple-touch-icon.png` liegen in `static/` neben `favicon.ico` (`server.app.STATIC_DIR`: über den Ort des Moduls gefunden, nicht über das Arbeitsverzeichnis); jede mobile Seite – auch die Anmeldung – nennt Manifest,
  Symbol und `theme-color` im Kopf (`pages_mobile.shell`).
- **Feste Dateien ohne Daten, lesend ohne Anmeldung** (`_HOME_SCREEN_FILES`, Teil von `_OPEN_STATIC_ROUTES`): Ein Browser holt
  das Manifest ohne Cookies. Dieselbe Ausnahme im Türsteher wie `/mobil.css` – nur lesend (GET; HEAD beantwortet der Server
  nicht), genau diese Adressen ohne Query, außerhalb der Lesesperre der Wiederherstellung, einen Tag gecacht (nicht versioniert
  eingebunden), nie mit Sitzungs-Cookie. **Eine Datei mit Daten gehört nie in diese Liste.**
- Die Symbole erzeugt `tools/make_mobile_icons.py` aus `docs/icon.png` (256 px; das Symbol mit 512 px ist vergrößert). Neue
  Vorlage: `docs/icon.png` ersetzen, Werkzeug laufen lassen.
- Die mobile Anmeldung `/login?m=1` liegt außerhalb von `scope` – was eine installierte Seite dort zeigt, entscheidet der
  Browser. Nicht zugesichert: dass ein Browser die Seite über reines HTTP als App installiert.
- `scope` ist für den Browser ein bloßer Präfix: Auch `/masterdata` oder `/miscellaneous` gelten einer installierten Seite als
  „im Bereich“ und erscheinen ohne Adressleiste. Das betrifft nur die Darstellung – es gibt keinen Service Worker, Anmeldung und
  Prüfungen sind dieselben. Was eine mobile Seite ist, entscheidet im Server allein `is_mobile_path`.
- Bilder für das README: `tools/screenshots_mobile.py` (`docs/mobil/`, Demo-Modus – deshalb ohne die Beleg-Seite).
- Tests: `tests/test_mobile_home_screen.py`.
