# Plan: mobile Seiten (`/m`)

Stand: Stufe 1 ist umgesetzt (Regeln in `docs/regeln/mobil.md`), die übrigen Stufen stehen unten. Ziel: am Handy im selben
LAN einen Beleg fotografieren oder als Datei übergeben, Arbeitszeit und Fahrt eintragen, die Kennzahlen sehen. Die Seiten
liefert uBuchhaltung selbst aus – kein eigener Server, keine Token-API.

## Grundsätze

- Gerüst, Stylesheet-Datei, mobile Adressen und Anmeldung: `docs/regeln/mobil.md`.
- Kein neuer Schreibweg an den Prüfungen vorbei: Türsteher, CSRF-Token und die vorhandenen Prüfstellen
  (`_wt_parse`/`_wt_refusal`, `_trip_fields`, `POST /receipts/upload`) gelten unverändert.
- Rücksprungziele sind feste Adressen im Server, nie ein Wert aus dem Formular.
- Kein Offline-Betrieb, kein Zwischenspeichern von Einträgen im Handy.
- Keine Änderung am Buchhaltungs-Schema (`db/schema.py`). Die gemerkte Anmeldung braucht eine Spalte in der
  Sitzungstabelle der Benutzer-Datenbank (`auth.py`, außerhalb der Schema-Versionierung). Jede Stufe ist ein eigener
  PATCH-Sprung mit ihren Tests.
- Adressen englisch wie der Bestand: `/m`, `/m/receipt`, `/m/worktime`, `/m/trip`.

## Stand heute (aus dem Code)

- Anmeldung: Cookie ohne Ablaufdatum (endet mit der Browser-Sitzung), serverseitig 7 Tage fest (`auth.SESSION_TTL`), keine
  Verlängerung.
- Beleg-Upload nimmt jede Datei an (Multipart-Feld `files`, bis 200 MB, höchstens 100 Dateien). Gelesen wird erst danach
  über `POST /receipts/read` je Beleg. E-Rechnungen im PDF werden dabei strukturiert gelesen; ein Bild (JPG, PNG, GIF, WEBP)
  ergibt „kein Text“, HEIC gilt als nicht unterstützt und lässt sich auch nicht anzeigen.
- Arbeitszeit und Fahrt leiten nach dem Speichern auf die Desktop-Seiten weiter.
- Das Dashboard zeichnet das Monatsdiagramm serverseitig als SVG; seine Farben und Klassen stehen in `buch.css`. Auf `/m` fehlt
  es noch (später, eigene Entscheidung).
- Im LAN ist der Aufruf per IP-Adresse ohne Zusatzkonfiguration erlaubt.

## Entscheidungen des Owners (getroffen)

1. **Angemeldet bleiben:** 90 Tage, gleitend (jede Nutzung verlängert), Haken auf der mobilen Anmeldung vorbelegt, auf der
   Desktop-Anmeldung unverändert ohne.
2. **Arbeitszeit-Schreibweg vorab härten:** Überschneidungsprüfung und Schreiben laufen heute in getrennten Verbindungen,
   das Ergebnis des Schreibens wird nicht ausgewertet. Vor Stufe 4 als eigener kleiner Release in EINE Transaktion
   (`BEGIN IMMEDIATE`) bringen und einen Fehlschlag melden – am Handy sind Doppeltipper wahrscheinlicher.
3. **HEIC-Fotos:** am Handy vor dem Upload mit festem Satz ablehnen (nicht anzeigbar, nicht lesbar), statt eine Datei
   abzulegen, die niemand öffnen kann. Ob iPhones überhaupt HEIC liefern, zeigt der Gerätetest.

## Fortsetzen

- Reihenfolge: Stufe 2, 3, dann der Arbeitszeit-Release aus Entscheidung 2, dann Stufe 4, 5, 6.
- Vor jeder Stufe lesen: `CLAUDE.md`, `docs/regeln/sicherheit.md` und `mobil.md`; dazu für Stufe 3 `belege.md` und
  `werkzeuge.md` (Demo-Sperre), für Stufe 4 und 5 `zeiten-fahrten.md`.
- Ist eine Stufe umgesetzt, wird ihr Abschnitt hier gelöscht und die Regel wandert nach `docs/regeln/mobil.md`; nach
  Stufe 6 entfällt diese Datei.

## Stufe 2 – Angemeldet bleiben

- Haken „Auf diesem Gerät angemeldet bleiben“ auf der mobilen Anmeldung. Mit Haken: Sitzung mit langer Laufzeit und
  Cookie mit `Max-Age`. Ohne Haken bleibt alles wie heute (7 Tage, Cookie endet mit dem Browser).
- Neue Spalte `Remember` in `Sessions` (Bestand: 0), idempotent in `init_auth_db` ergänzt. Nur gemerkte Sitzungen werden
  verlängert: bei Nutzung höchstens einmal am Tag, nur das Ablaufdatum, das Cookie wird mit neuem `Max-Age` gesetzt.
  Das Sitzungs-Token wechselt dabei nie (das CSRF-Token hängt daran).
- Ein verlorenes Handy sperrt man wie heute: Passwort ändern beendet alle Sitzungen des Benutzers.
- Grenze: Über HTTP gehen Passwort und Cookie unverschlüsselt durchs LAN, wie heute am PC; mit langer Sitzung zählt das
  mehr. HTTPS bleibt die Empfehlung in `DEPLOYMENT.md`.
- **Tests** (feste Uhr): Laufzeit, Verlängerung, Ende nach Ablauf, keine Verlängerung ohne Haken, Bestand ohne Spalte,
  Token bleibt gleich, Passwortwechsel beendet auch gemerkte Sitzungen. **Prüfung:** `security-review`.

## Stufe 3 – Beleg (`/m/receipt`)

- Zwei Knöpfe: „Foto aufnehmen“ (Dateifeld mit Kamera) und „Datei wählen“ (PDF, Bild, XML; mehrere möglich).
- Upload über den bestehenden `POST /receipts/upload`, danach je angelegtem Beleg `POST /receipts/read` – wie die
  Desktop-Seite. Damit wird eine PDF-Rechnung mit eingebetteter E-Rechnung sofort gelesen.
- Ergebnis je Datei mit den festen Sätzen der Antwort: Nummer, Datum und dessen Herkunft; bei nicht gelesenem Datum der
  Hinweis, es am PC zu prüfen. Knopf während des Uploads gesperrt, Fortschrittsanzeige.
- Grenzen, auf der Seite genannt: eine Datei = ein Beleg; Fotos werden abgelegt, aber nicht gelesen; das Original bleibt
  unverändert (kein Verkleinern im Handy).
- Demo-Modus: fester Satz statt der Ablage; kein neuer Upload-Weg, die Sperre der Route gilt.
- Weg aus einer anderen App oder aus der Mail in dieser Stufe: Anhang im Handy speichern, dann „Datei wählen“.

## Stufe 4 – Arbeitszeit (`/m/worktime`)

- Formular: Datum (heute), Art, Beginn, Ende, Pause, Kunde, Notiz; Person als Auswahl, wenn es mehrere gibt. Vorbelegung
  aus dem letzten Eintrag wie am PC. Darunter die Einträge von heute und die Wochensumme (aus Minuten).
- Speichern: neue Aktion `/m/worktime/add` in `_ACTION_PATHS`. `handle_add_worktime` wird in einen Kern (prüfen +
  schreiben, Ergebnis) und zwei dünne Hüllen geteilt, die nur das Ziel der Weiterleitung bestimmen. EINE Prüfstelle bleibt.
- Nur Anlegen; Ändern und Löschen bleiben am PC.

## Stufe 5 – Fahrt (`/m/trip`)

- Formular: Datum, Fahrer, Start (eigene Adresse vorbelegt), Ziel, Anlass, Fahrzeug (aus der letzten Fahrt), Strecke oder
  Tacho Start/Ende. Darunter die letzten Fahrten.
- Speichern: Aktion `/m/trip/add`, derselbe Kern mit `_trip_fields` und `insert_trip`. Die Regel „Bleibt locker“ gilt:
  kein Anschluss an die Vorfahrt, weder Fehler noch Hinweis.

## Stufe 6 – Startbildschirm und Dokumentation

- Manifest (`start_url` und `scope` `/m`), Symbole 192/512 px und `apple-touch-icon` (Vorlage vom Owner). Browser holen
  das Manifest ohne Cookies: Manifest und Symbole sind feste Dateien ohne Daten und bekommen dieselbe Ausnahme im
  Türsteher wie `/mobil.css`.
- README-Abschnitt mit Handy-Bildern weit oben, `DEPLOYMENT.md`-Abschnitt „Handy im LAN“.
- Unbestätigt: ob Chrome unter Android die Seite über reines HTTP als App installiert oder nur als Lesezeichen ablegt.

## Später, jeweils eigene Entscheidung

- **Teilen aus einer anderen App:** nur Android (iOS-Safari kennt das Teilen-Ziel nicht), nur als installierte Web-App
  und nur über HTTPS mit einem Zertifikat, dem das Handy vertraut – über reines HTTP im LAN geht es nicht.
  Die geteilte Datei fängt ein Service Worker im Handy ab, die Seite lädt sie über den normalen Upload mit CSRF-Token hoch –
  es entsteht keine Schreibroute ohne Token.
- **E-Mail-Eingang:** Der Server müsste ein Postfach abholen (Zugangsdaten, erlaubte Absender, Anhänge von außen).
  Eigenes Vorhaben mit eigener Sicherheitsprüfung.
- **Belegscanner:** Text aus Fotos, mehrere Fotos zu einem Beleg.
- Ändern und Löschen am Handy, Kommen/Gehen-Stempel.

## Gerätetest (emuliert nicht prüfbar)

Je Stufe auf einem Android-Gerät und einem iPhone: Kamera öffnet sich aus dem Dateifeld; Dateiauswahl zeigt PDF aus
Downloads/Dateien; welches Format das Foto hat (JPG oder HEIC); Anmeldung bleibt nach Schließen des Browsers und nach
einem Neustart erhalten; Symbol auf dem Startbildschirm, ob es ohne Adressleiste öffnet und ob die Anmeldung dort
erhalten bleibt; Doppeltipp auf „Speichern“.
