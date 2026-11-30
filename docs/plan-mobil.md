# Plan: mobile Seiten (`/m`)

Stand: Stufe 1 bis 3 sind umgesetzt (Regeln in `docs/regeln/mobil.md`), die übrigen Stufen stehen unten. Ziel: am Handy im selben
LAN einen Beleg fotografieren oder als Datei übergeben, Arbeitszeit und Fahrt eintragen, die Kennzahlen sehen. Die Seiten
liefert uBuchhaltung selbst aus – kein eigener Server, keine Token-API.

## Grundsätze

- Gerüst, Stylesheet-Datei, mobile Adressen, Anmeldung, „Angemeldet bleiben“ und Beleg: `docs/regeln/mobil.md`.
- Kein neuer Schreibweg an den Prüfungen vorbei: Türsteher, CSRF-Token und die vorhandenen Prüfstellen
  (`_wt_parse`/`_wt_store`, `_trip_fields`) gelten unverändert.
- Rücksprungziele sind feste Adressen im Server, nie ein Wert aus dem Formular.
- Kein Offline-Betrieb, kein Zwischenspeichern von Einträgen im Handy.
- Keine Änderung am Buchhaltungs-Schema (`db/schema.py`). Jede Stufe ist ein eigener PATCH-Sprung mit ihren Tests.
- Adressen englisch wie der Bestand: `/m/worktime`, `/m/trip`.

## Stand heute (aus dem Code)

- Arbeitszeit und Fahrt leiten nach dem Speichern auf die Desktop-Seiten weiter.
- Das Dashboard zeichnet das Monatsdiagramm serverseitig als SVG; seine Farben und Klassen stehen in `buch.css`. Auf `/m` fehlt
  es noch (später, eigene Entscheidung).
- Im LAN ist der Aufruf per IP-Adresse ohne Zusatzkonfiguration erlaubt.

## Fortsetzen

- Reihenfolge: Stufe 4, 5, 6.
- Vor jeder Stufe lesen: `CLAUDE.md`, `docs/regeln/sicherheit.md` und `mobil.md`; dazu für Stufe 4 und 5
  `zeiten-fahrten.md`.
- Ist eine Stufe umgesetzt, wird ihr Abschnitt hier gelöscht und die Regel wandert nach `docs/regeln/mobil.md`; nach
  Stufe 6 entfällt diese Datei.

## Stufe 4 – Arbeitszeit (`/m/worktime`)

- Formular: Datum (heute), Art, Beginn, Ende, Pause, Kunde, Notiz; Person als Auswahl, wenn es mehrere gibt. Vorbelegung
  aus dem letzten Eintrag wie am PC. Darunter die Einträge von heute und die Wochensumme (aus Minuten).
- Speichern: neue Aktion `/m/worktime/add` in `_ACTION_PATHS`. Der Kern ist `handlers._wt_store` (prüfen + schreiben in
  einer Transaktion, Ergebnis); die Seite am PC und die mobile Seite sind zwei dünne Hüllen, die nur das Ziel der
  Weiterleitung bestimmen. EINE Prüfstelle bleibt.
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
