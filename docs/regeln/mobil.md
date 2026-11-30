# Mobile Seiten unter `/m`

Für das Handy im selben Netz. Die Seiten liefert uBuchhaltung selbst aus – kein eigener Server, keine Token-API. Offene Stufen und
Entscheidungen: `docs/plan-mobil.md`.

## Grundsätze

- **Eigenes Gerüst, eigene Datei:** `server/pages_mobile.py` (`shell`) und `mobil.css`. Mobile Seiten laden nur `mobil.css`, die Seiten
  für den PC nur `buch.css`; es gibt keine gemeinsame dritte Datei. Übernommenes (Farben der Kennzahl-Kacheln, helles/dunkles Schema)
  ist eine Kopie – wer es ändert, ändert beide Dateien. Kein `style`-Attribut, keine Klasse aus `buch.css`.
- **`/mobil.css`** wird wie `/buch.css` ausgeliefert: Ausnahme im Türsteher, `_LOCK_FREE_ROUTES`, ein Jahr `immutable`, eingebunden mit
  `?v=<Version>`. **Änderung an `mobil.css` = Versionssprung.**
- **Mobile Adressen** sind genau `/m` oder beginnen mit `/m/` (`pages_mobile.is_mobile_path`) – nie ein bloßer Präfixvergleich
  (`/masterdata`, `/mobil.css` sind keine).
- **Kein Schreibweg an den Prüfungen vorbei:** Türsteher, Herkunftsprüfung und CSRF-Token gelten unverändert; geschrieben wird nur über
  die Prüfstellen der Seiten für den PC. Formulare tragen das Token als verstecktes Feld vom Server (`csrf_field`, ohne Skript), ein
  kleines Skript im Gerüst hängt es an schreibende `fetch`-Aufrufe.
- **Rücksprungziele sind feste Adressen im Server** (`pages_mobile.HOME`, `LOGIN`), nie ein Wert aus dem Formular oder der Adresse.
- Kein automatisches Umleiten nach Gerätetyp, kein Offline-Betrieb, kein Zwischenspeichern von Einträgen im Handy.
- Die Knopfleiste (`pages_mobile.NAV`) nennt eine Seite erst, wenn es sie gibt.

## Anmelden und Abmelden

- Ohne Sitzung leitet der Türsteher eine mobile Adresse nach `/login?m=1` – der Wert ist fest und aus dem Pfad abgeleitet.
- Das Merkmal `m=1` (genau EIN Wert `1`, `pages_mobile.wants_mobile`) wählt nur zwischen zwei festen Zielen und zwei Gerüsten:
  `GET /login?m=1` zeigt die mobile Anmeldeseite; `POST /login` mit dem Formularfeld `m=1` führt nach `/m`, ein Fehlversuch oder eine
  Sperre zeigt wieder die mobile Seite; `POST /logout` mit `m=1` führt nach `/login?m=1`. Ohne das Merkmal bleibt alles wie am PC.
- Kein neuer Weg vor der Anmeldung: Drosselung, `attempt_login` und die Größengrenze `MAX_PREAUTH_BODY` sind dieselben.
- Abmelden ist ein Formular auf `/m` (`POST /logout` mit Token). Benutzer wechseln = abmelden und neu anmelden.
- Automatische Anmeldung und Demo-Modus: keine Anmeldeseite, kein Abmelden – wie am PC.

## Kennzahlen (`/m`)

- Die Kacheln eines Kalenderjahres mit dem Vorjahr daneben, alle Konten (wie das Dashboard ohne Kontenauswahl). Die Seite rechnet
  nichts: Zahlen aus `pages_dashboard.load_dashboard_data` (ohne den Verlauf aller Jahre), Texte aus `pages_dashboard.kpi_lines`.
  Die Regeln des Dashboards gelten mit (`auswertungen.md`): Der Saldo steht nie allein, ein laufendes Jahr zeigt das Vorjahr ohne
  Veränderung in Prozent.
- Jahr über `?year=`: streng vier ASCII-Ziffern, von `HISTORY_FIRST_YEAR` bis zum laufenden Jahr (`pages_mobile.read_year`); alles
  andere ist das laufende Jahr, nie ein Fehler.
- Die Seite liest und setzt das Cookie `period` nicht und hat keine Zeitraum-Menüzeile.
- Tests: `tests/test_mobile_pages.py`.
