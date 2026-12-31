# uBuchhaltung

[![Tests](https://github.com/NobseVomBerg/uBuchhaltung/actions/workflows/tests.yml/badge.svg)](https://github.com/NobseVomBerg/uBuchhaltung/actions/workflows/tests.yml)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](https://www.gnu.org/licenses/agpl-3.0)
[![Docker Ready](https://img.shields.io/badge/Docker-Container-2496ed)](https://hub.docker.com/r/nobsevomberg/ubuchhaltung)
[![Unraid Community Apps](https://img.shields.io/badge/Unraid-Community%20Apps-f15a2c)](https://ca.unraid.net/apps/ubuchhaltung-1qctvlt0v4igqt)

**Selbst gehostete Buchhaltung für Selbstständige und kleine Unternehmen in
Deutschland** – Belege, Kontoauszug-Import (CAMT), Einnahmen-Überschuss-Rechnung,
E-Rechnungen (ZUGFeRD und XRechnung), Anlagen mit AfA und DATEV-Export. Läuft im eigenen
Netz (Docker, Unraid, Proxmox oder direkt mit Python); die Daten bleiben bei dir.

> **Status:** In aktiver Weiterentwicklung; neue Versionen erscheinen als
> Docker-Image und GitHub-Release. Oberfläche und Dokumentation sind deutschsprachig.

*In English:* uBuchhaltung is a self-hosted bookkeeping web app for freelancers
and small businesses in Germany – SKR charts of accounts, EÜR (cash-basis
profit statement), CAMT bank statement import, ZUGFeRD and XRechnung
e-invoices and DATEV export. The user interface and documentation are in German.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/dashboard-dark.png">
  <img alt="Dashboard mit Monatsverlauf und Einnahmen-Überschuss-Rechnung" src="docs/screenshots/dashboard.png">
</picture>

Weitere Bilder: [Blick in die Oberfläche](#blick-in-die-oberfläche).

## Schnellstart

Erst einmal ausprobieren – mit erfundenen Beispieldaten, ohne Einrichtung
(beim Beenden ist alles wieder weg):

```bash
docker run --rm -p 2824:2824 -e UBUCHHALTUNG_DEMO=1 nobsevomberg/ubuchhaltung:latest
```

Dann `http://localhost:2824` öffnen: Jeder Besucher arbeitet dort ohne Anmeldung
als Benutzer „demo“ (kein Administrator). Der Demo-Modus ist nur zum lokalen
Ausprobieren gedacht – Details in [DEPLOYMENT.md](DEPLOYMENT.md#demo-modus-ausprobieren).

Für den echten Betrieb:

Mit Docker (Server, NAS, Unraid, Proxmox & Co.) und eigenem Datenverzeichnis:

```bash
docker run -d --name ubuchhaltung --restart unless-stopped \
  -p 2824:2824 -v /pfad/zu/daten:/app/data \
  nobsevomberg/ubuchhaltung:latest
```

Unter Unraid geht es ohne Kommandozeile: im Tab **Apps** (Community Applications)
nach „uBuchhaltung“ suchen. Danach unter `http://<host>:2824` öffnen; die
Ersteinrichtung läuft im Browser.

Ohne Docker direkt mit Python (3.13 oder neuer):

```bash
pip install -r requirements.txt
python main.py
```

Danach unter `http://localhost:8080` öffnen. Mehr dazu unter
[Installation und Start](#installation-und-start) und in
[DEPLOYMENT.md](DEPLOYMENT.md).

## Am Handy

Im selben Netz lässt sich uBuchhaltung auch am Handy bedienen – unter `http://<host>:<port>/m`, mit denselben Daten und
derselben Anmeldung:

- **Beleg** fotografieren oder als Datei übergeben (PDF, Bild, XML). Eine PDF-Rechnung mit eingebetteter E-Rechnung wird
  dabei gleich gelesen; ein Foto wird abgelegt, aber nicht gelesen (Texterkennung tbd).
- **Arbeitszeit** und **Fahrt** eintragen. Ändern und Löschen bleiben am PC.
- **Kennzahlen** des Jahres mit dem Vorjahr daneben.

<table>
  <tr>
    <td width="33%" valign="top">
      <b>Kennzahlen</b><br><br>
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/mobil/kennzahlen-dark.png">
        <img alt="Kennzahlen des Jahres am Handy" src="docs/mobil/kennzahlen.png">
      </picture>
    </td>
    <td width="33%" valign="top">
      <b>Arbeitszeit</b><br><br>
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/mobil/arbeitszeit-dark.png">
        <img alt="Arbeitszeit am Handy eintragen" src="docs/mobil/arbeitszeit.png">
      </picture>
    </td>
    <td width="33%" valign="top">
      <b>Fahrt</b><br><br>
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/mobil/fahrt-dark.png">
        <img alt="Fahrt am Handy eintragen" src="docs/mobil/fahrt.png">
      </picture>
    </td>
  </tr>
</table>

Es sind Seiten der Anwendung, keine eigene App: ohne Verbindung zum Server geht nichts, und nichts wird im Handy
zwischengespeichert. Die Seite lässt sich als Symbol auf den Startbildschirm legen. Einrichtung und Grenzen:
[DEPLOYMENT.md](DEPLOYMENT.md#handy-im-lan).

## Funktionen im Überblick

| Bereich | Was drin ist |
|---|---|
| **Buchen** | Bankbewegungen und Buchungssätze, Split-Buchungen, Kontierungs-Vorschlag aus der Historie, Belege verknüpfen. Zu einem Zahlungseingang schlägt die App die passende offene Rechnung vor – zugeordnet wird erst auf Klick |
| **Belege** | Dateien hochladen, ansehen und mit Buchungen verknüpfen. E-Rechnungen (XRechnung, ZUGFeRD) werden strukturiert gelesen, PDFs mit Textebene über feste Regeln; dazu Vorschläge für die passende Bankbewegung – verknüpft wird erst auf Klick – und eine aus der Lesung vorbefüllte Zeile im Buchungssatz-Editor – gespeichert erst mit der Maske. Keine Texterkennung für Scans und Fotos; gelesene Werte sind zu prüfen |
| **Kontenrahmen** | SKR04 vorbelegt, eigene Konten (auch weiterer Rahmen wie SKR03) anlegbar, DATEV-Steuerschlüssel |
| **Auswertung** | Dashboard mit Monatsverlauf, Einnahmen-Überschuss-Rechnung (EÜR), betriebswirtschaftliche Auswertung, Summen- und Saldenliste, Liquiditätsrechnung und Umsatzsteuer-Voranmeldung (Ist-Versteuerung, Zahlen zum Übertragen) – als Seite und PDF, die BWA und die Summen- und Saldenliste auch als CSV |
| **Rechnungen & Angebote** | PDF als hybride E-Rechnung (ZUGFeRD/Factur-X, EN 16931) und XRechnung, Steuersatz je Position, E-Mail-Versand, Nummernkreise, Stornorechnung, offene Posten, Mahnwesen, Kleinunternehmerregelung |
| **Anlagen** | Anlagenverzeichnis mit AfA (linear, degressiv, GWG); auf Wunsch bucht die App geringwertige Wirtschaftsgüter vom Konto 0670 zum Jahresende aus |
| **Import & Export** | Kontoauszüge als CAMT.053 oder CAMT.052 (XML oder ZIP, jede Bank), PDF (DKB, Volksbank Rottweil) oder CSV (Umsatzliste der DKB), [Datenübernahme aus WISO Mein Büro](#datenübernahme-aus-wiso-mein-büro), DATEV-Buchungsstapel |
| **Außerdem** | Arbeitszeiten mit Stundenzettel, Fahrtenbuch, [mobile Seiten fürs Handy](#am-handy), ein Benutzer ohne Anmeldung oder mehrere mit Login, Datensicherung, Dark Mode |

Alle Funktionen ausführlich: [Funktionen im Detail](#funktionen-im-detail).

### Blick in die Oberfläche

<table>
  <tr>
    <td width="50%" valign="top">
      <b>Betriebswirtschaftliche Auswertung</b><br>
      Ein Monat und das laufende Jahr im Vergleich mit dem Vorjahr, auch als PDF und CSV<br><br>
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/bwa-dark.png">
        <img alt="Betriebswirtschaftliche Auswertung" src="docs/screenshots/bwa.png">
      </picture>
    </td>
    <td width="50%" valign="top">
      <b>Summen- und Saldenliste</b><br>
      Je Konto Anfangssaldo, Soll, Haben und Endsaldo, auch als PDF und CSV<br><br>
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/susa-dark.png">
        <img alt="Summen- und Saldenliste" src="docs/screenshots/susa.png">
      </picture>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <b>Liquiditätsrechnung</b><br>
      Vom Ergebnis zur Veränderung der flüssigen Mittel, auch als PDF<br><br>
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/liquiditaet-dark.png">
        <img alt="Liquiditätsrechnung" src="docs/screenshots/liquiditaet.png">
      </picture>
    </td>
    <td width="50%" valign="top">
      <b>Buchungen</b><br>
      Bankbewegungen mit Kontierung, Split-Buchungen und Rechnungszahlungen<br><br>
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/transactions-dark.png">
        <img alt="Buchungsliste" src="docs/screenshots/transactions.png">
      </picture>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <b>Rechnungen</b><br>
      Status von Entwurf bis bezahlt, offene Posten und Teilzahlungen<br><br>
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/invoice-list-dark.png">
        <img alt="Rechnungsliste" src="docs/screenshots/invoice-list.png">
      </picture>
    </td>
    <td width="50%" valign="top">
      <b>Anlagenverzeichnis</b><br>
      Restbuchwerte und geplante AfA<br><br>
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/assets-dark.png">
        <img alt="Anlagenverzeichnis" src="docs/screenshots/assets.png">
      </picture>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <b>Fahrtenbuch</b><br>
      Fahrten mit Tachoständen und Belegbezug<br><br>
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/trips-dark.png">
        <img alt="Fahrtenbuch" src="docs/screenshots/trips.png">
      </picture>
    </td>
    <td width="50%" valign="top">
      <b>Arbeitszeiten</b><br>
      Zeiten je Person, mit Stundenzettel als PDF<br><br>
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/worktime-dark.png">
        <img alt="Arbeitszeiten" src="docs/screenshots/worktime.png">
      </picture>
    </td>
  </tr>
</table>

Alle Screenshots zeigen erfundene Beispieldaten aus dem [Demo-Modus](#schnellstart).

## Gut zu wissen

- **Keine Steuerberatung.** uBuchhaltung hilft beim Buchen und Auswerten; die
  Verantwortung für eine ordnungsgemäße Buchführung und für Steuererklärungen
  bleibt beim Anwender. Eine Prüfung oder Zusicherung der GoBD-Konformität gibt
  es nicht.
- **Noch nicht enthalten:** Übermittlung der Umsatzsteuer-Voranmeldung,
  Soll-Versteuerung (die App führt Erlös und Umsatzsteuer nach dem Zahlungseingang; die
  Besteuerungsart lässt sich an der eigenen Firma festhalten, ändert aber keine Buchung),
  Bankanbindung per FinTS/PSD2 und Kontoauszüge im MT940-Format.
- **Für den Betrieb im eigenen Netz gebaut**, nicht fürs offene Internet –
  siehe [Sicherheitshinweise](#sicherheitshinweise).
- **Updates mit Schemaänderung:** Vor jeder Umstellung einer bestehenden Datenbank legt die App
  beim Start automatisch eine Sicherung an: `<Datenordner>/backup/JJJJMMTT_vor_<Version>_buch.db`
  (eine vorhandene Datei wird nie überschrieben). Gelingt die Sicherung nicht, öffnet die Datenbank
  nicht und bleibt unverändert; bricht die Umstellung ab, ist die Datenbank danach so wie vorher.
  Eine Datenbank einer neueren Version öffnet die App nie – ein Zurück auf eine ältere Version gibt
  es nur über die Sicherung. Die Sicherungen lassen sich auf der Seite *Daten* (Abschnitt
  Datensicherung) herunterladen.
  **Sicherung zurückspielen** (die Oberfläche bietet das für diese Kopien nicht an): uBuchhaltung
  beenden, die Datei `backup/<Datum>_vor_<Version>_buch.db` im Datenordner des Nutzers
  (`data/users/<Name>/`, im Container das eingebundene Datenverzeichnis) über `buch.db` kopieren –
  liegen daneben `buch.db-journal`, `buch.db-wal` oder `buch.db-shm`, diese vorher löschen – und die
  ältere Programmversion starten. Was nach der Umstellung eingegeben wurde, geht dabei verloren.

Fehler gefunden oder eine Idee? → [Issues](https://github.com/NobseVomBerg/uBuchhaltung/issues).
Beiträge sind willkommen, siehe [CONTRIBUTING.md](CONTRIBUTING.md).
Offene Fachfragen zu Kontierung und DATEV stehen in [docs/fachfragen.md](docs/fachfragen.md) – wer eine Antwort kennt, ist willkommen.

---

## Datenübernahme aus WISO Mein Büro

uBuchhaltung kann vorhandene Daten aus WISO Mein Büro (Desktop) übernehmen –
direkt aus der Datenbankdatei oder aus den Textexporten (*Daten* → *Import aus der Datenbank* bzw. WISO-Import):

- **Import aus der Datenbank:** liest die Firebird-Dateien (`.FDB`) des Mandanten direkt in Python – ohne
  Firebird-Installation. `DB1.FDB` (Mandant) und optional `DB0.FDB` (Standard-Kontenrahmen) aus dem
  DB-Verzeichnis von WISO werden im Browser hochgeladen (bis 2 GB je Datei, auch bei Betrieb im Container);
  nach dem Import löscht der Server sie wieder. Übernommen werden Buchungen aller Jahre mit ihren Teilbuchungen,
  Anlagen samt AfA-Plan, Kunden sowie Rechnungen mit Positionen. Am sichersten ist eine Kopie der Datei bei
  geschlossenem WISO; ein nicht sauber beendeter Stand wird nicht halbfertig übernommen, der Import nennt, wie viele Sätze das betraf.
  Eine unvollständige Datei (abgebrochene Kopie) lehnt er ab, bevor er etwas schreibt.
- **Textexport:** der Original- und der Tabellen-Export, auch wiederholt im Parallelbetrieb – Details in
  [docs/PARSER_README.md](docs/PARSER_README.md). Was sich nicht lesen oder nicht eindeutig zuordnen lässt, nennt der Import mit dem Grund. CSV- und Datenbank-Import lassen sich nacheinander nutzen; bereits
  übernommene Buchungen werden erkannt und nicht verdoppelt.
- **Konten:** SKR03 wird nach SKR04 umgeschlüsselt. Konten ohne eindeutige Zuordnung werden gemeldet, nicht geraten.
- **BU-Schlüssel** der Buchungen und die Berater-/Mandantennummer (bei leeren Feldern der eigenen Firma) werden übernommen und gehen in den DATEV-Stapel.
- **Ein Import in einen leeren Bestand** ist der vorgesehene Weg; ein weiterer Import verlangt eine ausdrückliche
  Bestätigung. Buchungen, die es in WISO nicht mehr gibt, bleiben im Bestand stehen und stehen in einer Liste auf *Daten* –
  gelöscht wird nichts.
- **Meldungen statt Raten:** Was der Import nicht sicher lesen oder zuordnen kann (Sätze mit negativem Bruttobetrag, unbekannte Steuerschlüssel,
  Buchungen auf Konten 1000–1099, mögliche Doppelungen, abweichende Anlagenpläne), meldet er nach dem Lauf – lieber eine sichtbare zweite Buchung als eine still falsche.

Empfehlung: den Datenbank-Import mit einer Kopie der Datenbankdatei durchführen. Die genauen Regeln stehen in
[`docs/regeln/import.md`](docs/regeln/import.md).

> WISO, MeinBüro, DATEV und die genannten Banken sind Marken ihrer jeweiligen Inhaber. uBuchhaltung ist ein
> unabhängiges Projekt und steht in keiner Verbindung zu den Markeninhabern oder
> dem Hersteller. Die Namen dienen allein der Bezeichnung der unterstützten
> Importformate.

---

## Funktionen im Detail

Jede Funktion mit ihrer Seite im Browser. Die Regeln hinter den Funktionen stehen in [`docs/regeln/`](docs/regeln/).

### Belege (`/receipts`)
- Dateien hochladen (auch mehrere): Jede Datei wird sofort ein Beleg mit Nummer aus dem Kreis *Belegnummern Firma*, liegt unter
  `Belege/<Jahr>/` und lässt sich ansehen (PDF, Bilder) und herunterladen. Ein Kontoauszug ist dort ein Beleg wie jede andere Datei –
  importiert wird er auf der Seite *Buchungen*.
- Die Nummer richtet sich nach dem Jahr des Belegdatums: Zählt der Kreis nach Jahren (Vorlage mit Jahreszahl), beginnt im neuen Jahr
  ein eigener Kreis wieder bei 1. Das Upload-Ergebnis nennt, ob das Datum aus der Datei stammt; eine einzelne Datei öffnet danach
  gleich ihren Beleg.
- Bearbeiten und Löschen; gelöscht wird ein Beleg nur, solange keine Buchung, Anlage oder Fahrt auf ihn verweist. Ändert sich das
  Jahr des Datums, bekommt der Beleg die nächste Nummer dieses Jahres, sofern seine bisherige die zuletzt vergebene war und noch
  nirgends steht.
- Belege und Buchungen verknüpfen: am Beleg eine Buchung suchen, in der Buchungsmaske einen Beleg.
- Belege lesen: E-Rechnungen (XRechnung, ZUGFeRD/Factur-X) aus ihren Feldern, PDFs mit Textebene über feste Regeln – Belegdatum,
  Rechnungsnummer, Absender, USt-IdNr., Brutto, Netto, Steuer, Steuersatz, Währung. Jeder Wert nennt seine Herkunft; ist er nicht eindeutig,
  bleibt das Feld leer. Dazu Vorschläge für passende Bankbewegungen – **verknüpft oder gebucht wird nichts ohne Klick**.
  Grenzen: keine Texterkennung für Scans und Fotos, nicht jede Rechnung ist lesbar, ein gelesener Wert ist eine Lesung, kein geprüfter Inhalt.
  Im Demo-Modus ist das Lesen abgeschaltet.
- Regeln: [`docs/regeln/belege.md`](docs/regeln/belege.md)

### Buchungen (`/transactions`)
- Bankbewegungen (Import oder Erfassung) und Buchungssätze in einer Liste; Split-Buchungen (mehrere Buchungssätze je Bankbewegung),
  Status „verknüpft/offen“, Suche nach Empfänger und Verwendungszweck, Filter nach Zeitraum, Konto, Währung und Betrag.
- **Kontoauszug-Import:** CAMT.053 und CAMT.052 (XML/ZIP, alle Banken), PDF (DKB, Volksbank Rottweil) oder CSV (Umsatzliste der DKB), mit Vorschau,
  Duplikat-Erkennung und Saldo-Prüfung; erst danach wird übernommen. Eine PDF darf mehrere Auszüge enthalten. Als Duplikat gilt Konto + Datum + Betrag; trägt ein verworfener Umsatz eine
  andere Bankreferenz als der vorhandene, markiert ihn die Vorschau, und er lässt sich doch importieren. CAMT-Zusatzfelder (Valuta, Bank-, End-to-End-
  und Mandatsreferenz, Gläubiger-ID) stehen an der Bankbewegung. Bei einem **gemischt genutzten Konto** (Haken „Reines Geschäftskonto“
  in den Stammdaten entfernen) lassen sich einzelne Umsätze auswählen. Grenzen und Einzelheiten:
  [docs/PARSER_README.md](docs/PARSER_README.md), [`docs/regeln/import.md`](docs/regeln/import.md)
- **Vorschlag** (🪄): kontiert eine offene Buchung aus der Historie desselben Empfängers (Konto, Steuersatz, nächste Beleg-Nr.); gespeichert
  wird erst beim Speichern.
- **Als Buchungssatz** (am verknüpften Beleg einer Bankbewegung ohne Buchungssätze): trägt aus der Lesung des Belegs eine Zeile in den leeren
  Buchungssatz-Editor ein – den Betrag der Bankbewegung, Steuersatz und -betrag nur bei einem Satz, dessen Proben stimmen und der ein Steuersatz der
  Buchhaltung ist, das Konto nur, wenn frühere Buchungen desselben Empfängers oder zu Belegen mit derselben (nicht der eigenen) USt-IdNr. sich einig sind
  und es ein Aufwands- oder Erlöskonto ist. Gespeichert wird erst mit „Aktualisieren“. Grenzen: nur gleicher Betrag auf den Cent (kein Skonto, keine
  Teilzahlung), nur ein Steuersatz je Beleg, nur Euro; die gelesenen Werte sind zu prüfen.
- Belege in der Maske suchen, zuordnen, ansehen und lösen.
- Regeln: [`docs/regeln/buchungen.md`](docs/regeln/buchungen.md)

### Stammdaten (`/masterdata`)
- **Bankkonten** (`/masterdata/bankaccounts`): Name, IBAN, BIC, zugeordnetes SKR-Konto, Kennzeichen „Reines Geschäftskonto“ (Standard).
  Die Kasse legt die App selbst an (SKR04 1600); ein Zahlungskonto lässt sich nur löschen, wenn nichts mehr daran hängt – eine Kasse gibt es immer.
- **Kontenrahmen** (`/masterdata/skr`): Standardkonten SKR04 aus `seed_data/`; eigene Konten und weitere Rahmen (SKR03, SKR07, Branchen) anlegbar.
  Fehlende Standardkonten einer neueren Version ergänzt die Seite auf Knopfdruck, nie von selbst.
- **Kontakte** (`/masterdata/contacts`): Unternehmen und Personen als Kunde, Lieferant, eigene Firma u. a., mit Adressen und Logo
  (PNG, JPG, GIF, WEBP bis 5 MB und 25 Megapixel).
- **Artikel** (`/masterdata/articles`): Bezeichnung, Einheit, Nettopreis, Steuersatz; für Rechnungen und Angebote.
- **Nummernkreise** (`/masterdata/numberranges`): Rechnungen, Angebote, Belegnummern Firma und Kategorien, Format z. B. `26R001`.
- **AfA-Kategorien** (`/asset_categories`) und **Steuersätze/Befreiungsgründe** für Rechnungen.
- Gelöscht werden kann nur, worauf nichts mehr verweist; die Seite nennt, was daran hängt.

### Rechnungen (`/invoice`)
- PDF-Rechnung mit Logo; jede neu erzeugte Rechnungs-PDF ist PDF/A-3b mit eingebetteter `factur-x.xml` (ZUGFeRD/Factur-X, Profil EN 16931).
  Die **XRechnung** (UBL) entsteht bei einer Rechnung mit Leitweg-ID, wenn die Pflichtangaben vollständig sind – sonst nennt die Seite, was fehlt.
  Eine Zusicherung der Konformität gibt es nicht.
- Steuersatz je Position, weitere Sätze und steuerfreie Leistungen aus den Stammdaten; bei Kleinunternehmern steht der Hinweis auf § 19 UStG im Dokument. Die Maske markiert eine Position, die vom gespeicherten Artikel abweicht (Einheit, Preis, Steuersatz); eine Position ohne Artikel lässt sich mit „+“ als neuer Artikel anlegen.
- **Leistungszeitraum** („bis“ unter dem Leistungsdatum) in PDF, E-Rechnung und DATEV; **Zahlungsart** (Überweisung, bar, Karte, nicht festgelegt) im Fuß der Maske. Eine Karte
  lässt die XRechnung aus (sie verlangt Kartenziffern, die die App nicht führt); Lastschrift gibt es nicht.
- Ein Beleg an eine Person mit verknüpfter Firma geht an die Firma: mit deren Anschrift, darunter „z. Hd.“ die Person. Ändert sich ein Kontakt, behalten gespeicherte Belege ihre
  Anschrift samt Zusatzzeile („z.Hd. …“), in PDF und E-Rechnung; ein Entwurf sagt, dass er noch einmal zu speichern ist.
- E-Mail-Versand per SMTP (nur verschlüsselt, mit Zertifikatsprüfung), Empfänger aus den Kontakten; Einrichtung: [DEPLOYMENT.md](DEPLOYMENT.md).
- Status: Entwurf → Abgeschlossen → Versendet → Bezahlt (dazu Teilzahlung, Überfällig, Storniert). Storno über „Stornieren“: Die **Stornorechnung**
  ist ein eigener Beleg mit eigener Nummer; „Stornieren und neu ausstellen“ legt den Entwurf einer neuen Rechnung an.
- **Zahlungen** (Bankbewegung ganz, teilweise oder auf mehrere Rechnungen zuordnen; Überschuss bleibt als Guthaben), **Skonto** (Prozent und Frist im PDF,
  Abzug wird beim Zuordnen auf Klick ausgebucht – auch bei mehreren Steuersätzen: 19 %, 7 %, steuerfrei; nach Teilzahlungen nicht immer), **Erstattung** auf der Seite der Stornorechnung,
  **Auszahlung** auf der einer Rechnung mit negativem Betrag (mit einer anderen Rechnung verrechnen lässt sie sich nicht). Mit dem Status *Versendet* steht die Rechnung als
  offener Posten in den Büchern; die EÜR bleibt eine Ist-Rechnung (Einnahme erst mit der Zahlung). Eine Prüfliste unter *Daten* zeigt Unstimmigkeiten.
- **Mahnwesen** (`/invoice/reminders`): überfällige Rechnungen mit drei Mahnstufen nach Verzugstagen (bis 30, bis 60, über 60 Tage) und eine Vorschau der in 7 Tagen fälligen.
- **Angebote** (`/quote`): gleiche Positionen und PDF-Logik, eigener Nummernkreis, Gültigkeitsdatum, Umwandlung in eine Rechnung.
- Regeln: [`docs/regeln/rechnungen.md`](docs/regeln/rechnungen.md), [`docs/regeln/zahlungen.md`](docs/regeln/zahlungen.md); Datenmodell: [docs/DB_MODEL.md](docs/DB_MODEL.md)

### Dashboard und Auswertungen (`/`, `/bwa`, `/euer`, `/susa`, `/liquiditaet`, `/ustva`)
- **Dashboard** (`/`): Monatsverlauf für Einnahmen, Betriebsausgaben und Privatentnahmen, Jahresübersicht mit Saldo (nach Konto filterbar; die Zahlen wahlweise aus den Kontobewegungen, aus der EÜR oder aus der betriebswirtschaftlichen Auswertung – Stammdaten, Kasten „Dashboard“) und
  EÜR-Kasten (Betriebseinnahmen, Betriebsausgaben, „Sonstige Ausgaben“ separat). Überträge zwischen eigenen Konten zählen weder als Einnahme noch als Ausgabe.
  Vier Ansichten derselben Zahlen (Linien mit Vorjahr, Säulen, Monatstabelle, aufgelaufen), wählbar in den Stammdaten; vor den Privatentnahmen
  steht jeweils, was vor Entnahmen übrig war.
- Unter *Auswertungen* fünf Seiten, jede auch als PDF; der Zeitraum kommt aus der Zeitraum-Menüzeile:
  - **Betriebswirtschaftliche Auswertung** (`/bwa`): Monat und aufgelaufenes Jahr, im Vergleich mit dem Vorjahr oder mit Anteilen; Konten aufklappbar; auch als CSV.
  - **Einnahmenüberschussrechnung** (`/euer`): frei gewählter Zeitraum, dieselben Zahlen wie das Dashboard ohne Kontofilter. Kein amtliches Formular.
  - **Summen- und Saldenliste** (`/susa`): je Konto Anfangssaldo, Soll, Haben und Endsaldo, nach Kontenklassen; auch als CSV. Eine Eröffnungsbilanz
    und einen Jahresabschluss gibt es nicht. Kein amtliches Formular.
  - **Liquiditätsrechnung** (`/liquiditaet`): vom Ergebnis der BWA zur Veränderung der flüssigen Mittel, daneben die Bewegungen von Bank und Kasse.
  - **Umsatzsteuer-Voranmeldung** (`/ustva`): Kennzahlen 81, 86, 66 und 83 für Monat oder Quartal, nur bei Ist-Versteuerung; was die Seite nicht sicher zuordnet, steht unter „Nicht zugeordnet“. Die App übermittelt nichts. Kein amtliches Formular.
    - Erlöse zählen mit der Zahlung, die Vorsteuer nach dem *Vorsteuer-Datum* eines Satzes: dem gesetzten Datum, sonst dem Datum des Belegs, sonst dem Datum des Satzes. Die EÜR bleibt bei der Zahlung; die Abstimmung zeigt den Unterschied. Mit dem Wechsel auf das Vorsteuer-Datum kann sich die Kennzahl 66 früherer Zeiträume gegenüber einer älteren Programmversion ändern (Beleg in einem Zeitraum, Zahlung im nächsten); die Seite nennt solche Sätze in beiden Zeiträumen.
      Die Seite *Vorsteuer-Datum prüfen* (`/ustva/input-tax`, Link auf der Voranmeldung) zeigt je Monat oder Quartal die Sätze mit Vorsteuer, die zu prüfen sind (Zahlung und Vorsteuer-Datum liegen in verschiedenen Zeiträumen, ein Datum ist gesetzt oder ein Belegdatum wurde nicht übernommen: verschiedene Daten, nach der Zahlung, mehr als ein Jahr davor oder nicht lesbar), und setzt das Datum je Satz.
    - Grenzen: Das Belegdatum ist nur eine Näherung für den Eingang der Rechnung (es kann der Tag des Uploads sein und gilt deshalb nie nach und höchstens ein Jahr vor der Zahlung); ein später gesetztes Datum, ein verknüpfter oder umdatierter Beleg ändert auch die Zahlen früherer Zeiträume; eine Anzahlung (Zahlung vor der Leistung) erkennt die Seite nicht. Die Regel ab 2028 (Rechnungen von Ist-Versteuerern zählen mit der Zahlung) ist nicht abgebildet.
- Abschreibungen erscheinen in der EÜR, nicht in den Zahlungskarten des Dashboards. Keine Steuerberatung, kein Ersatz für die Auswertung eines Steuerbüros.
- Regeln: [`docs/regeln/auswertungen.md`](docs/regeln/auswertungen.md)

### Anlagenverzeichnis (`/assets`)
- AfA-Methoden: linear, degressiv (Satz je Anlage, vorgeschlagen wird der Höchstsatz nach Kaufdatum und Nutzungsdauer; am Ende linear über die restlichen Monate), GWG (bis 800 €);
  30 BMF-Kategorien aus `seed_data/`; Inventarnummern `INV-YY-###`; Vorschau des Plans beim Eingeben.
- Im Jahr eines Verkaufs oder Abgangs zählt die AfA bis zu dessen Monat. Den Restbuchwert zeigt das Programm, bucht ihn aber nicht.
- Die AfA wird je Anlage und Jahr als Umbuchung „Aufwand an Anlagekonto“ gebucht; gebuchte Jahre bleiben, wie sie gebucht sind, offene Jahre verteilen
  den Restbuchwert neu. Erweiterungen (nachträgliche Anschaffungskosten) werden mit der Hauptanlage abgeschrieben. Ob das steuerlich passt, klärt das Steuerbüro.
  Ein GWG, das schon beim Kauf auf das Aufwandskonto gebucht wurde, darf nicht zusätzlich abgeschrieben werden – das Programm prüft das nicht.
- Regeln: [`docs/regeln/buchungen.md`](docs/regeln/buchungen.md)

### Daten (`/miscellaneous`)
- **Import:** WISO-Datenübernahme (siehe oben).
- **DATEV-Export:** Buchungsstapel als DATEV-CSV je Kalenderjahr. Der Stapel bildet nach, was WISO Mein Büro schreibt; ob das Steuerbüro ihn annimmt, klärt es selbst.
  Berater- und Mandantennummer stehen im Kontaktformular der eigenen Firma. Bankbewegungen ohne Buchungssatz und unstimmige Splits meldet der Export,
  bevor er schreibt. Regeln: [`docs/regeln/auswertungen.md`](docs/regeln/auswertungen.md)
- **Datensicherung und Wiederherstellung:** Archiv nach `<Datenordner>/backup/` (7-Zip, sonst `.zip`; nur Datenbank oder alle Daten). Fehlt darin eine Datei oder ist
  die Datenbank beschädigt, sagt es die Meldung; lässt sich die Datenbank nicht mehr lesen, zeigen die Seiten die Wiederherstellung. Vorhandene Sicherungen lassen sich
  herunterladen und löschen (nicht im Demo-Modus). Regeln: [`docs/regeln/sicherung.md`](docs/regeln/sicherung.md)
- **Reste einer abgebrochenen Wiederherstellung** zeigt die Seite an; entfernt werden sie nur auf Wunsch, einzeln angehakt und mit Bestätigungswort.
- **Werte, die keine Zahlen sind:** Steht in einer Zahlenspalte Text (möglich nach einer zurückgespielten Sicherung oder über die SQL-Konsole), nennt die
  Seite Tabelle, Spalte und Zahl der Zeilen. Die App meldet das nur; berichtigt wird von Hand.
- **Trigger und Sichten, die nicht von der App stammen,** nennt die Seite ebenfalls (möglich über die SQL-Konsole oder eine zurückgespielte Sicherung);
  auch das wird nur gemeldet.
- **Bestand leeren** (nur Administratoren, für die Anfangszeit): löscht Buchungen, Bankbewegungen, Anlagen, Rechnungen, Angebote, Belege,
  Kontakte, Arbeitszeiten, Fahrten und das SQL-Protokoll, setzt die Nummernkreise auf 0 und räumt den Datenordner leer – auch
  Kontoauszüge und Fassungen; es bleiben nur Datenbank, Logos und Sicherungen. Gedacht vor einem Neuaufbau, etwa einem erneuten
  WISO-Import. Vorher entsteht automatisch eine Vollsicherung, die all das zurückbringt; eigene Firma mit Logo, Konten, Kontenrahmen und
  Stammdaten bleiben.

### Arbeitszeiten (`/worktime`)
- Zeiterfassung je Person (Arbeit, Urlaub, Krank, Feiertag) mit Pausen, Einsatzort und Kundenzuordnung; Überlappungsprüfung; Schichten über Mitternacht.
- PDF-Stundenzettel, je Kunde filterbar oder je Kunde ein Zettel zusammen als ZIP. Regeln: [`docs/regeln/zeiten-fahrten.md`](docs/regeln/zeiten-fahrten.md)

### Fahrtenbuch (`/trips`)
- Fahrten je Fahrer mit Start, Ziel, km-Ständen und Belegverknüpfung; locker nutzbar (einzelne Fahrten, ohne Tachostand, in beliebiger Reihenfolge).
- Lückenprüfung auf Wunsch je Fahrzeug und Jahr – ein Hilfsmittel, keine Steuerberatung.

### Mobile Seiten (`/m`)
- Für das Handy im selben Netz: Beleg fotografieren oder als Datei übergeben (`/m/receipt`), Arbeitszeit (`/m/worktime`) und Fahrt (`/m/trip`) eintragen, Kennzahlen des Jahres (`/m`). Geschrieben wird über dieselben Prüfungen wie am PC; Ändern und Löschen bleiben am PC.
- Symbol für den Startbildschirm; kein Offline-Betrieb. Regeln: [`docs/regeln/mobil.md`](docs/regeln/mobil.md)

### Benutzer (`/users`)
- Jeder Benutzer hat ein eigenes Datenverzeichnis `data/users/<Name>/`. Die Ersteinrichtung legt den ersten Administrator an, **ohne Anmeldung**
  (für eine Person im eigenen Netz) oder **mit Passwort** (weitere Benutzer in der Benutzerverwaltung).
- Administratoren legen Benutzer an, löschen sie und setzen Passwörter zurück. Betrieb im LAN und mit HTTPS: [DEPLOYMENT.md](DEPLOYMENT.md).

### About (`/about`)
- Version, „Projekt in Zahlen“ und Datenbank-Übersicht. Ganz unten, nur für Administratoren: **SQL-Konsole** (auf die eigene Datenbank beschränkt, ohne den
  Haken „Schreiben erlauben“ nur lesend; Hilfen wie „Zeitbereich löschen“) und **DB-Export** (`db-export.sql` im Datenordner des Benutzers).
  In einer Sitzung mit „Angemeldet bleiben“ stehen SQL-Konsole, DB-Export, „Bestand leeren“, die Benutzerverwaltung und die Sicherungen nicht zur Verfügung.

---

## Installation und Start

Docker (Server, NAS, Unraid, Proxmox) und die Einrichtung für Netz und HTTPS stehen im [Schnellstart](#schnellstart) und in
[DEPLOYMENT.md](DEPLOYMENT.md) (Umgebungsvariablen, Reverse-Proxy, Unraid-Template, Compose, Dauerbetrieb).

**Ohne Docker:** Python 3.13 oder neuer; der Kern läuft mit der Standardbibliothek, dazu `fonttools` (PDF-Erzeugung) und `pdfplumber`
(Lesen von PDF-Kontoauszügen):

```bash
pip install -r requirements.txt
python main.py
```

Erreichbar unter `http://localhost:8080`; die Datenbank wird beim ersten Start mit den Seed-Daten (SKR04, AfA-Kategorien, DATEV-Steuerschlüssel)
angelegt. Port und Adresse ändern `UBUCHHALTUNG_PORT` und `UBUCHHALTUNG_HOST`. Im Container ist der Standardport 2824.

**E-Mail-Versand (optional):** `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` als Umgebungsvariablen – Einzelheiten in
[DEPLOYMENT.md](DEPLOYMENT.md).

### Ersteinrichtung und Alltag
1. Starten, im Browser den Administrator anlegen (ohne Anmeldung oder mit Passwort).
2. Bankkonten (`/masterdata/bankaccounts`, mit SKR-Zuordnung) und Kontakte (`/masterdata/contacts`) anlegen; optional Daten aus WISO Mein Büro übernehmen.
3. Kontoauszüge unter `/transactions` hochladen, Vorschau prüfen, bestätigen; Buchungen kontieren (🪄 Vorschlag aus der Historie).
4. Rechnungen erstellen, PDF und E-Rechnung erzeugen, versenden; Zahlungen zuordnen.
5. Regelmäßig sichern: *Daten* → Datensicherung.

Standard-Daten liegen in `seed_data/*.json` (wirken nur bei leerer Tabelle); eigene Konten-Ergänzungen in `seed_data/private/` (nicht im Repo).

---

## Für Entwickler

Python-Standardbibliothek (`http.server`, kein Framework), SQLite, serverseitig erzeugtes HTML mit etwas JavaScript, Stylesheet `static/buch.css`.

| Ort | Inhalt |
|---|---|
| `main.py`, `server/` | Einstieg, Routen (`app.py`), POST-Handler (`handlers.py`), Seiten (`pages_*.py`) |
| `auth.py`, `userctx.py`, `money.py`, `tax_groups.py`, `childproc.py`, `version.py` | Gemeinsame Grundlagen aller Pakete: Anmeldung, Benutzer und Datenordner, Geldrechnung, Steuer je Satzgruppe, Kindprozesse, Version |
| `static/` | Feste Dateien, die der Server ausliefert: Stylesheets (`buch.css`, `mobil.css`), Skripte (`js/`), Symbole, Manifest |
| `db/` | Datenbank-Package aus Domänen-Mixins, Schema in `db/schema.py` |
| `export/` | PDF, E-Rechnung (XRechnung, ZUGFeRD), DATEV, CSV |
| `importers/`, `receipt_reading/` | Kontoauszug- und WISO-Import; Belegerkennung |
| `demo/` | Demo-Modus und seine Beispieldaten |
| `seed_data/`, `tests/`, `tools/`, `docs/` | Initialdaten, pytest-Suite, Hilfswerkzeuge, Doku (Regeln, Datenmodell, Screenshots, offene Aufgaben) |
| `data/` | Laufzeitdaten (nicht im Repo): `auth.db`, `config.json`, `users/<Name>/` |

Weiterlesen:
- [`CLAUDE.md`](CLAUDE.md) und [`AGENTS.md`](AGENTS.md): Grundregeln und Hinweise zur Codebasis
- [`docs/regeln/`](docs/regeln/): die Regeln je Bereich (Sicherheit, Buchungen, Rechnungen, Import, Auswertungen, CI, Versionierung)
- [docs/DB_MODEL.md](docs/DB_MODEL.md): Datenbankmodell und Datenfluss
- [docs/PARSER_README.md](docs/PARSER_README.md): Parser und CSV-Import
- [DEPLOYMENT.md](DEPLOYMENT.md): Betrieb, HTTPS, Docker, Demo-Modus, Diagnose-Schnittstelle

Tests:

```bash
pip install -r requirements-dev.txt
python -m pytest -q          # ein Prozess
python -m pytest -q -n 4     # parallel (pytest-xdist)
```

Die Suite läuft bei jedem Push (GitHub Actions); Testdaten sind ausschließlich erfunden.

---

## Sicherheitshinweise

- **Mit Anmeldung**: Login mit scrypt-Passwort-Hashes, Sessions (HttpOnly, SameSite=Strict; gespeichert nur als Hash), CSRF-Schutz für schreibende
  Anfragen, je Nutzer isolierte Daten; optional HTTPS (siehe [DEPLOYMENT.md](DEPLOYMENT.md)).
- **Ohne Anmeldung** (automatische Anmeldung für einen Benutzer) gibt es keine Passwortabfrage – nur auf `localhost` bzw. im eigenen,
  vertrauenswürdigen Netz betreiben.
- **Wichtig:** Konzipiert für lokalen bzw. LAN-Einsatz – **nicht für das offene Internet** (einfacher HTTP-Server, SQL-Konsole mit direktem
  Schreibzugriff auf die eigene Datenbank für Administratoren). Regeln: [`docs/regeln/sicherheit.md`](docs/regeln/sicherheit.md).

---

## Lizenz

Dieses Projekt steht unter der **GNU Affero General Public License v3.0 oder
später (AGPL-3.0-or-later)**. Den vollständigen Lizenztext findest du in der
Datei [`LICENSE`](LICENSE).

Kurz gesagt: Du darfst die Software frei nutzen, weitergeben und verändern.
Wenn du sie veränderst und anderen über ein Netzwerk als Dienst bereitstellst
(z. B. als gehostete Anwendung), musst du den vollständigen Quellcode deiner
Version ebenfalls unter der AGPL verfügbar machen.

Beiträge (Pull Requests) brauchen die Zustimmung zum Contributor License
Agreement, je Pull Request per Kommentar – siehe
[`CONTRIBUTING.md`](CONTRIBUTING.md) und [`CLA.md`](CLA.md).

### Kommerzielle Lizenz

Wer die Software in ein proprietäres Produkt integrieren oder als gehosteten
Dienst anbieten möchte, ohne den eigenen Quellcode unter der AGPL offenlegen
zu müssen, kann eine separate **kommerzielle Lizenz** erwerben.

Anfragen bitte an: **office@unsix.com**

### Unterstützung

Wenn dir das Projekt nützt, freue ich mich über einen Kaffee:
[GitHub Sponsors](https://github.com/sponsors/NobseVomBerg) ☕

## Autor

© 2026 [unsix IT Engineering](https://unsix.de) – entwickelt von NobseVomBerg
