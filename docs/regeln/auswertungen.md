# DATEV-Export, Dashboard, BWA, EÜR, Summen- und Saldenliste, Liquidität, Umsatzsteuer-Voranmeldung

## DATEV-Export

- Nachbildung des WISO-Stapels (an einem Bestand gemessen, keine Zusicherung, dass die Kanzlei ihn annimmt). Geprüft ist er gegen den echten
  Stapel EINES Jahres; die abgeleiteten BU-Schlüssel (für Sätze, die in der App entstehen) sind damit nicht geprüft (`docs/aufgaben.md`) – nicht
  als richtig voraussetzen.
- **Ziel (Entscheidung des Owners): Aus einem Bestand, der aus der WISO-Datenbank stammt, entsteht der Stapel Zeichen für Zeichen so, wie
  WISO ihn schreibt.** Der Bestand bleibt dabei, wie die Datenbank ihn führt; was im Stapel anders aussieht, macht der Export. Deshalb
  folgt auch die Schreibweise dem gemessenen Stapel: Versionsnummer 510 im Vorlauf, welche leeren Felder in Anführungszeichen stehen
  (`_TEXT_COLS`) und welche eine `0` tragen (`_ROW_DEFAULTS`: Spalte 100 ja, Spalte 105 nein).
- **Der Betrag (Spalte 1) ist einmal und kaufmännisch auf den Cent gerundet** (`_fmt_amount` → `money.round_to_cent`: 0,125 steht als
  0,13 im Stapel), nie über die Formatierung eines `float`; ein Wert, der kein Betrag ist (unendlich, keine Zahl), bricht den Export ab,
  statt im Stapel zu stehen (`tests/test_datev_export.py`).
- **Keine Aufteilung im Stapel:** Jeder Satz steht mit seinem Betrag im Stapel, auch auf einem Konto mit Privatanteil – so schreibt es die Quelle (an ihren
  Stapeln über mehrere Jahre gemessen). Der Stapel stimmt darin mit EÜR, Voranmeldung und Summen- und Saldenliste überein.
- Soll/Haben-Kennzeichen bezieht sich auf das Feld „Konto“ und folgt der Form (`soll_side`).
- **Merkmal „exportiert“** (`BookingExports`): `handle_datev_export` ruft `Database.mark_datev_export` – setzt wie bisher das Steuerdatum auf heute und legt
  für jeden Satz **im Stapel** (nicht die weggelassenen und nicht die außerhalb des Zeitraums) eine Zeile an, in EINER Transaktion. Nur der erste Export zählt:
  `ExportedAt` ändert ein späterer nie. Eine Jahresbuchung der App, die seit ihrem Export geändert wurde, verliert mit dem Export ihren Vermerk (`YearEndBookings.ChangedSinceExport`, `buchungen.md`). Der Stapel selbst bleibt unverändert (`tests/test_datev_export_marks.py`). Das Merkmal wirkt heute so: Das Zurückholen
  einer Rechnung fragt nach (`rechnungen.md`), und ein exportierter Zahlungssatz zieht beim Umzug der Zahlungen nicht um (`_booking_attachments_exist`,
  `BOOKING_REFERENCES`; der Hinweis nennt den Grund `exported`). Der Stempel `DateTax` bleibt; Wirkungen und Ablösung des Stempels: `docs/aufgaben.md`.
- **BU-Schlüssel als Daten am Satz** (`Bookings.DatevKey`, ganze Zahl 1–9999, Spalte 23; nur die Importe schreiben ihn): Der Export gibt
  ihn unverändert aus (auch 490/100/121 ohne Satz); die ganze Zahl **0** heißt „die Quelle nennt ausdrücklich keinen“: Der Export schreibt 0 und
  leitet nicht ab (für `rates_without_key` zählt der Satz wie einer ohne Schlüssel; `datev_keys.is_no_key`); alles andere (über 9999, Text) gilt als
  nicht gespeichert. Er fällt (NULL), wenn sich Konto,
  Gegenkonto oder Steuersatz ändern: `update_booking_fields` über EINE Stelle (`_datev_key_stale`, im selben UPDATE),
  sofern der Aufrufer `datev_key` nicht selbst nennt oder nur ein Zahlungskonto gegen ein anderes wechselt (`keep_datev_key`: Zweckkonto und Satz sind dieselben) und sofern die Maske nicht nur das fehlende Konto einer Umbuchung ergänzt (wie beim Nachtragen durch den Import bleibt er dann); ebenso der Tabellen-Export des Textimports, der ein leeres Konto füllt. Ein unverändert
  zurückgeschickter Wert lässt ihn stehen.
- **Wo keiner gespeichert ist, leitet der Export ihn ab** (`db/datev_keys.py`, rein) nach der **Art des Zweckkontos** statt der Geldrichtung
  und dem exakten Satz:
  - Erlöskonto 4000–4999 und 6884–6892 (`DISPOSAL_REVENUE_RANGE`): Umsatzsteuer; jedes andere Zweckkonto: Vorsteuer (auch bei Erstattung);
    Debitor und Spiegel: keiner; fehlt das Zweckkonto, zählt die Geldrichtung.
  - 19 / 7 / 16 / 5 % → Vorsteuer 401/402/7/6, Umsatzsteuer 101/102/5/4; **vom 2020-07-01 bis 2020-12-31 tauschen die Plätze**
    (16/5/19/7 %). Kein Satz, 0 % und jeder andere Satz → 0 (auch AfA); bei Umsatzsteuer steht der Satz in Spalte 40. Solche Zeilen zählt
    der Export (`export_to_datev(rates_without_key=…)`, `DatevStack.hint`; fester Hinweis `DATEV_RATE_NOTE` unter dem Formular).
- **Hinweise ohne Rückfrage** (`DatevStack.hint`) sind nie Teil der Datei: Sätze mit einem Steuersatz ohne Schlüssel und Sätze, deren Steuerbetrag nicht der ist,
  den der Empfänger aus Brutto und Schlüssel rechnet (`_tax_deviates`: mehr als zwei Cent, auch ein Steuerbetrag ohne Schlüssel; mit bis zu drei Buchungsdaten,
  nie Text oder Empfänger). Die Antwort trägt sie prozentkodiert im Kopf `X-Datev-Hint`, den Dateinamen in `X-Filename`; das Skript der Seite *Daten* holt den Stapel,
  speichert ihn und zeigt den Hinweis als Text unter dem Formular. Einer Weiterleitung (Ablehnung, Rückfrage) folgt es; ohne Skript sendet das Formular
  wie immer. Kommt der Stapel nicht an, steht ein fester Satz da (`DATEV_FETCH_FAILED`, bei 403 `DATEV_FETCH_REFUSED`), nie der Text der Antwort
  (`tests/test_datev_stack_hint_shown.py`).
- **Datei:** Der Name beginnt mit `EXTF_` (`EXTF_Buchungsstapel_<Jahr>_<von>-<bis>.csv`, auch der Ersatzname des Skripts), jede Zeile endet mit
  CR LF, kein einzelnes LF oder CR in der Datei (`tests/test_datev_stack_hint_shown.py`).
- **Rechnungskette** (Forderung, „Wartekonto an Erlöskonto“, Gegenbuchung einer Stornorechnung; `booking_kind`): kein Schlüssel, in Spalte 40
  der Satz an jeder Umsatzsteuer-Zeile mit Satz über 0. Leistungsdatum (114) nur an der Forderung – das Ende des Leistungszeitraums der Rechnung, sonst ihr Leistungsdatum (`get_datev_invoice_data`, `service_period`); Land (119) an der Kette (leer/D/Deutschland
  = DE, ohne Rechnung DE); Spalte 115 leer (`DateTax` setzt der Handler).
- Belegfeld 1 (`datev_keys.beleg_field`) ohne Leerraum, Steuerzeichen und unsichtbare Formatzeichen, bis 36 Zeichen; jeder Strich, als der ein Bindestrich aus einem PDF ankommt (`_HYPHENS`: weicher Trennstrich, geschützter Bindestrich, U+0002 am Zeilenende …), wird zu „-“ und fällt nie weg. Buchungstext (Spalte 13): Steuerzeichen vor dem Kürzen auf 60 Zeichen zu Leerzeichen.
- **Angaben der Quelle** (`BookingSources`, `get_booking_sources`, streng gelesen): `sort_for_stack` ordnet stabil nach
  (Datum, Zeitpunkt, Rang, Gruppe, Satznummer) – mit Quelle `Stamp`, `SourceGroup` als Zahl und `SourceRow`, aber nur wenn der Tag des `Stamp` das
  Buchungsdatum ist (sonst hat jemand es geändert: Rang 1, `Datum 00:00:00`). Grenze: In älteren Jahren ordnet die Quelle einzelne Zeilen
  eines Tages anders (der Inhalt ist gleich, `docs/aufgaben.md`). Der Buchungstext (`export_to_datev(sources=…)`) ist der `StackText` der Quelle, aber nur wenn
  `StackText` bis auf Leerraum und die Schreibweise der Quelle (Semikolon als Doppelpunkt, Zeichen 0x80–0x9F als Windows-1252) der Text
  des Satzes ist (`_same_text`; sonst gilt der Text des Satzes). Ohne `sources` bleibt alles wie bisher. Die Summen- und
  Saldenliste und andere Aufrufer geben keine `sources`.
- Vorlauf: Berater- und Mandantennummer der eigenen Firma (`CompanyDetails.DatevConsultantNo`/`DatevClientNo`, ASCII-Ziffern ohne führende
  Null: Berater 1001–9999999, Mandant 1–99999; `Database.get_datev_numbers`), sonst Platzhalter und Hinweis auf *Daten*. Jeder Wert im Stapel
  ist streng geprüft – ein per SQL-Konsole gesetzter anderer Wert gilt als nicht vorhanden, nie roh ausgegeben.
  Das Feld „Exportiert von“ steht in der Einstellung `datev_exported_by` (streng geprüft, `datev_keys.exported_by`: 1–25 druckbare Zeichen ohne `"` und `;`, nicht mit `=`, `+`, `-` oder `@` am Anfang, Latin-1; sonst `uBuchhaltung`); das Formular des Exports speichert sie, ein leeres Feld löscht sie.
- **Ein Satz der App steht nicht im Stapel** (`datev.only_for_reports`): die Einnahme einer Zahlung, deren Erlös schon mit der Forderung gebucht ist („4400 an 4400“, `zahlungen.md`). Erlös und Steuer rechnet der
  Empfänger aus der Forderung; die Summen- und Saldenliste zerlegt sie nicht und liest darum diesen Satz: Er nimmt die Steuer mit der Zahlung heraus. Ein Satz der Quelle bleibt immer im Stapel.
- Zeitraum über den Jahreswechsel wird abgelehnt (`DATEV_YEAR_REFUSED`, `handle_datev_export`).
- **Überträge zwischen eigenen Konten werden gezählt, nicht gepaart** (`db/matching.py`: `transfer_legs`, rein `settle_transfers`,
  `Database.check_transfers`, O(n log n)):
  - Beine aus dem ganzen Bestand: Bankbewegung mit Spiegel-Kind oder ohne Kind (Richtung allein nach dem Vorzeichen der **Bankzeile**,
    `mirror_legacy` nie gedeutet), eigenständige Spiegel mit bekannter Lesart, „anders kontierte“ Bankbewegungen. Nicht teil nehmen:
    Konten ohne oder mit doppelter SKR-Nummer, Zeilen mit Datum nicht exakt `JJJJ-MM-TT` oder Betrag keine ganze Zahl.
  - Gruppe = (Ausgangskonto, Eingangskonto, Betrag); Abschnitt = Elemente bis `TRANSFER_DAY_WINDOW` = 7 Tage Abstand; Umfeld = Gruppe bis
    `TRANSFER_NEIGHBOUR_DAYS` = 14 Tage vor und nach dem Abschnitt.
  - **Die Eingangs-Sätze eines Abschnitts fallen aus dem Stapel** (alle oder keiner, kein `DateTax`), wenn jede Ausgangsbewegung ihren Satz
    trägt, `a_m ≥ 1`, `b_m ≥ 1`, `a_m ≥ b_m + b_c` und im Umfeld weder ein Ausgang ohne Satz noch ein eigenständiger Spiegel liegt – sonst
    bleibt jede Zeile stehen.
  - Eine Bankbewegung ohne Satz gilt nur als Gegenseite eines Übertrags, wenn die überschüssigen Spiegel der Gegenseite im Umfeld
    (abzüglich anders kontierter Bewegungen) für ALLE satzlosen ihrer Seite reichen.
- **Hinweise** (nie mit Text oder Empfänger): (1) Bankbewegungen im Zeitraum ohne Satz, die kein Übertrag deckt; (2) Überträge über die
  Zeitraumgrenze (je Abschnitt gezählt); (3) Sätze, die einen Übertrag möglicherweise doppelt abbilden (nicht zusammengelegt, obwohl im
  Umfeld Ausgangs-Satz, anders kontierte Gegenbewegung oder eigenständiger Spiegel steht); (4) Sätze ohne Konto oder Gegenkonto
  (`datev.lacks_account`), der Stapel führt sie mit leerem Feld. Mit Hinweisen exportiert der Handler nur mit
  `confirm_export` = `1` und `confirmed_check` = Prüfsumme über Zeitraum und alle gemeldeten Einträge.
- Maßstab: Bei vollständigen Auszügen und höchstens 14 Tagen zwischen beiden Seiten fällt nie ein Übertrag weg und steht keiner doppelt,
  ohne genannt zu sein (`tests/test_datev_transfer_enumeration.py`, Grenzen dort und in `docs/DB_MODEL.md`). **Diese Regeln nicht lockern –
  lieber ein Hinweis zu viel.**
- Bekannte Grenzen: mehr als 14 Tage Laufzeit; eine ferne Lücke sperrt eine ganze Serie (genannt); Stückelung; Konten mit gleicher SKR-Nummer.

## Dashboard

- `Database.get_dashboard_many` (je Zeitraum Summen und Monate): zerlegt **jede** gezählte Bewegung ohne Rest in vier Töpfe –
  Einnahme, Ausgabe, privat, Übertrag (`reporting.split_bank_movement`/`split_cash_entry`, rein, Minor Units); `balance` ist ihre Summe.
- Gezählt: Bankbewegungen der gewählten Konten und eigenständige Sätze auf Kassenkonten (Konto der Kasse auf einer Seite, oder `Account_ID`
  = Kasse und kein AfA-Satz). 1460 (außer als Konto der Kasse) und AfA zählen nicht. EÜR, DATEV-Export und Daten ändern sich nicht.
- **Bankbewegung mit Kindern:** Wirkung eines Satzes = `bank_effect` auf das Konto der Bewegung.
  - *privat* = Summe über Kinder mit 2100–2199 auf einer Seite: bei `transfer` −Betrag (im Konto) bzw. +Betrag (im Gegenkonto), auf beiden
    Seiten 0; bei jeder anderen Form außer den Spiegeln ihr **Betrag**, nicht ihre Wirkung („2100 an 1460“ hat Wirkung 0 und bliebe sonst
    Betriebsausgabe).
  - *Übertrag* nur, wenn die Bewegung mindestens einen Spiegel zwischen eigenen Konten trägt (`is_mirror_row`): Betrag minus Summe der
    Wirkungen aller übrigen Kinder; der Betrag des Spiegels wird nie gelesen, auch nicht bei `mirror_legacy`.
  - Der Rest (Betrag − privat − Übertrag) geht nach Vorzeichen in Einnahme oder Ausgabe. Die Formel „Betrag − privat − Wirkung der übrigen
    Kinder“ ist falsch (zöge einen privaten Umbuchungssatz doppelt ab; Beispiel −50, Spiegel −40, „6805 an Bank“ −10, „2100 an 6805“ +10:
    Übertrag −40, privat −10, Ausgabe 0).
- **Bankbewegung ohne Kind:** Deckt `settle_transfers(…).covered` (ganzer Bestand; `db/matching.py` bleibt unberührt) sie, ist sie ganz
  Übertrag, sonst nach Vorzeichen Einnahme/Ausgabe; „offen“ (`unlinked_count`) bleibt sie in beiden Fällen.
  - **Ausnahme Betrag genau 0,00 € (Entscheidung des Owners):** nicht offen (`Amount IS NOT 0`; `bank_count` zählt sie); Buchungsliste zeigt
    das graue Abzeichen „0,00“ (`pages_transactions.is_zero_movement`, `ZERO_MOVEMENT_HINT`); die Liquiditätsrechnung zählt sie nicht unter
    den Bankbewegungen ohne Satz (`tests/test_zero_amount_movement.py`).
  - Die Rechnung läuft nur, wenn so eine Bewegung zu zählen ist, und einmal je `get_dashboard_many`.
- **Eigenständiger Satz auf der Kasse** (Betrag aus Sicht der Kasse, `_cash_amount_sql`): Spiegel zwischen eigenen Konten (`is_mirror_row`,
  jede Form; `mirror_legacy` und Zeilen ohne Form mit Rohbetrag) = Übertrag, 2100–2199 auf einer Seite = privat, sonst nach Vorzeichen.
- **Kontofilter:** Ein Übertrag auf ein nicht gewähltes eigenes Konto bleibt Übertrag (netto unter „Überträge“). Die Kassenseite eines
  Spiegel-Kindes unter einer Bankbewegung zählt nicht (stünde doppelt da).
- Bekannte Grenzen: unkontierter Rest neben einem Spiegel steckt im Übertrag; Konten ohne oder mit doppelter SKR-Nummer nehmen an der
  Deckung nicht teil; ein eigenständiger `mirror_legacy`-Spiegel auf der Kasse deckt die satzlose Bankseite nicht; die Deckung setzt
  vollständige Auszüge voraus (`docs/aufgaben.md`).
- Beträge aus der Datenbank nur über `_minor_or_zero` (Text, NULL, Kommazahl ab 2^63: 0); ein Datum, das SQLite nicht liest, steht nur in
  den Summen – nie ein Fehler.
- Seite: Zeile „Überträge zwischen eigenen Konten“ (`.dashTransfers`) nur bei Wert ≠ 0 (auf den Cent), im Monats-Tooltip nur bei ≠ 0, ohne
  Balken; Werte maskiert. Test: `tests/test_dashboard_split.py`; `entry_form_golden_2_0_8.json` gilt nur über Saldo, Anzahl, Monatssummen.
- **Vier Ansichten** (`pages_dashboard.VIEWS`: 1 Säulen, 2 Monatstabelle, 3 Aufgelaufen, 4 Linien mit Vorjahr = `DEFAULT_VIEW`): Jede zeigt
  dieselben Zahlen, keine rechnet selbst. Der Benutzer wählt in den Stammdaten (Kasten „Dashboard“, `POST /masterdata/dashboard-view`,
  `Settings.dashboard_view`); gelesen wird streng (`valid_view`/`stored_view`: jeder ungültige Wert ist die Standardansicht, nie ein Fehler).
  Die Meldung nach dem Speichern ist ein fester Satz zu einem Schlüssel der Adresse (`VIEW_MESSAGES`).
  - **Drei Grundlagen (Entscheidung des Owners; `pages_dashboard.BASES`, `Settings.dashboard_basis`, zweite Auswahl im selben Kasten):**
    Woraus die drei Töpfe stammen. Ansicht und Grundlage speichert EIN Formular in EINER Transaktion (`Database.set_settings`);
    gelesen wird streng (`valid_basis`/`stored_basis`: jeder ungültige Wert ist `GELD`). Die Ansichten zeichnen jede Grundlage
    gleich und nehmen nur ihre Texte (`Basis`); auf `GELD` ist jede Seite Zeichen für Zeichen die bisherige.
    - `GELD` (Standard): die Kontobewegungen, wie oben.
    - `EUER`: Einnahmen = Summe Betriebseinnahmen, Ausgaben = Summe Betriebsausgaben der EÜR – die Zwischensumme ist ihr Ergebnis
      und heißt „Ergebnis der EÜR“. Privatentnahmen = der Topf der Kontobewegungen (in beiden Grundlagen derselbe). Ein
      Anlagenkauf zählt so über die Abschreibung, ein Verkauf über Erlös und Restbuchwert. **Die Konten unter „Sonstige Ausgaben“
      stehen als vierter Topf in einer eigenen Zeile** „Sonstige Zahlungen (nicht im Ergebnis)“ (`OTHER_PAYMENTS`; dieselbe
      gedämpfte Zeile ohne Balken, die auf `GELD` die Überträge trägt, nur bei einem Wert): mit Vorzeichen, also weder Einnahme
      noch Minderung der Ausgaben, wenn dort etwas zufließt (ein ausgezahltes Darlehen). Die Summe aller vier Töpfe heißt „Nach
      Entnahmen und Sonstigem übrig“; „Nach Entnahmen übrig“ (Ansicht „Aufgelaufen“) bleibt ohne den vierten Topf.
    - `BWA`: Erlöse = „Summe Erlöse“, Kosten = „Summe Kosten“ der Auswertung (netto), der dritte Topf „Steuer, Zinsen, Übriges“ =
      was sonst im Ergebnis steckt (`db.bwa.summary`, über `build_report` selbst); die Summe ist das Ergebnis der Auswertung
      (gleich dem der EÜR) und heißt „Ergebnis“. Keine Privatentnahmen, kein Text darüber.
    - Monate, Vorjahr und Jahre lesen `EUER` und `BWA` über `Database.get_euer_data_spans`: EIN Lesen je Zeitraum, je Spanne
      genau die Zeilen von `get_euer_data` (dieselben Sätze, dasselbe Aufsummieren – keine eigene Lesart;
      `tests/test_euer_spans.py`). Die Töpfe des Zeitraums kommen aus den Zeilen des ganzen Zeitraums (gleich dem EÜR-Kasten),
      nicht aus der Summe der Monate. Überträge zwischen eigenen Konten gibt es auf diesen Grundlagen nicht; die Zahl der
      Bankbuchungen und der offenen bleibt die der Kontobewegungen.
    - **Die Übersicht nennt ihre Grundlage in der Überschrift** (Wunsch des Owners; `Basis.label`: „Übersicht 2026 –
      Geldbewegungen“, „– EÜR“, „– BWA“; in der Ansicht „Monatstabelle“ die Tabelle nach Monaten) – auf jeder Grundlage.
    - **Der Hinweis zur Grundlage ist kein Absatz über den Kästen (Wunsch des Owners: er störte)**, sondern der Hinweistext eines
      Info-Zeichens oben rechts in der Überschrift jedes Kastens, dessen Zahlen von der Grundlage abhängen (`_h3`, `.dashInfo` in
      `buch.css`; nicht im EÜR-Kasten): nur auf `EUER` und `BWA`, ein Klick führt zu den Stammdaten. Der Text (`_info_text`) nennt
      die Grundlage; mit Kontenauswahl dazu, dass Abschreibungen und andere Sätze ohne Konto fehlen (`BASIS_FILTER_NOTE` – EÜR und
      Auswertung lesen dann nur, was an den gewählten Konten hängt). Die mobile Startseite folgt der Grundlage (`mobil.md`).
    - Der zweite Topf ist ein Saldo: Liegt er im Zeitraum, in einem Monat oder in einem Jahr über null (mehr erstattet als
      ausgegeben), sagt der Hinweistext es (`BASIS_POSITIVE_NOTE`) – nichts wird umgedeutet.
    - **Eine Linie bekommen die sonstigen Zahlungen nur in „Alle Jahre“ der Ansicht „Linien mit Vorjahr“ (Entscheidung des
      Owners;** `Basis.moved_css`, `_years_chart`): nur auf `EUER`, nur wenn ein Jahr einen Wert trägt, als Größe nach oben wie
      Ausgaben und Entnahmen (ein Zufluss liegt unter null). Überall sonst bleibt der vierte Topf die Zeile ohne Balken; die
      Überträge der Grundlage `GELD` bekommen keine Linie.
    - Tests: `tests/test_dashboard_basis.py`.
  - **Die Summe steht nie allein (Entscheidung des Owners):** Vor dem dritten Topf steht die Zwischensumme der ersten beiden
    (`Basis.operating`, `Pots.operating`; auf `GELD` „Übrig vor Entnahmen“, `OPERATING`), danach die Summe (auf `GELD`
    der Saldo) – in Kennzahlen, Übersicht, Monatstabelle, „Alle Jahre“ und Treppe. Auf `GELD` ist es eine Zahl aus den
    Kontobewegungen, nicht das Ergebnis der EÜR; keine Grundlage trägt einen Hinweis auf Steuern. Keine Zahl des Dashboards
    heißt „Überschuss“ (klänge nach der EÜR); was nach Ausgaben und Entnahmen bleibt, heißt „Nach Entnahmen übrig“ (`AFTER_PRIVATE`).
    „Ergebnis“ heißen nur die Summe der Grundlage `BWA` und die Zwischensumme der Grundlage `EUER` – dort sind sie es.
  - **Zeilen gehen auf:** Die Monatstabelle zeigt die Zeile der Überträge (des vierten Topfes), sobald EIN Monat einen trägt (auch
    wenn sie sich über den Zeitraum aufheben) oder das Vorjahr daneben einen trägt – ebenso die Übersicht mit Vorjahr; „Alle Jahre“ der Monatstabelle bekommt eine gedämpfte Spalte „Überträge“, sobald ein Jahr einen trägt. So
    ergeben übrig vor Entnahmen, Privat und Überträge immer den Saldo der Spalte bzw. Zeile.
  - **Veränderung in Prozent** (`pct_change`): kaufmännisch auf eine Stelle gerundet. Ein Topf wird an seiner Größe gemessen (Ausgaben
    von −100 auf −120: +20 %), eine Summenzeile (übrig vor Entnahmen, Saldo) am Wert wie in der BWA (von −100 auf −150: −50 %).
  - **Ein Lauf** (`Database.get_dashboard_many`): der Zeitraum, derselbe Zeitraum ein Jahr früher (`previous_period`: nur bis zwölf
    Kalendermonate, sonst kein Vorjahr und ein Hinweis) und „Alle Jahre“ (`HISTORY_FIRST_YEAR` bis zum nächsten Jahr; Ansicht 1 liest ihn
    nicht). Jeder Zeitraum rechnet für sich; der Bestand wird für alle zusammen höchstens einmal gelesen.
  - **Laufender Zeitraum** (Bis-Datum nicht vor heute): nie eine Veränderung in Prozent gegen das ganze Vorjahr (nur der Vorjahreswert,
    überall schlicht „Vorjahr“ genannt);
    Linien enden beim laufenden Monat bzw. beim letzten Monat mit Bewegung; das laufende Jahr ist in „Alle Jahre“ gekennzeichnet.
    Die Veränderung ist leer bei Vorjahreswert 0 und bei Vorzeichenwechsel (`pct_change`).
  - **Diagramme:** servererzeugtes SVG ohne Bibliothek, je Spalte ein Hinweistext (`<title>`). Farben der drei Töpfe nur als Variablen
    in `buch.css` (`--dashIn`/`--dashOut`/`--dashPriv`, je Farbschema; für Rot-Grün-Schwäche geprüft – nicht nach Gefühl ändern); die
    neuen Kästen tragen kein `style`-Attribut. Eine Säule stapelt, was über null liegt, nach oben und den Rest nach unten (`Plot.stack`,
    die Achse aus `Plot.ends`): Auch wenn mehr erstattet als ausgegeben wurde, verdeckt kein Teil einen anderen. `tests/test_dashboard_charts.py`
  - **Ohne ein gewähltes Konto lädt die Kontenauswahl nicht** (die Adresse hieße „alle“), eine Meldung bittet um eines.
  - **EÜR-Kasten der Standardansicht:** Zeichen für Zeichen der bisherige und der letzte Kasten vor dem Skript (`_euer_box_classic`,
    Schnappschuss in `tests/test_euer_view.py`); die anderen Ansichten zeigen dieselbe Aufbereitung (`euer_statement`) in eigener Form.
  - Tests: `tests/test_dashboard_views.py`, `tests/test_dashboard_setting.py`.

## Gemeinsames der Auswertungen (BWA, EÜR, SuSa, Liquidität, Umsatzsteuer-Voranmeldung)

- **Abfrage mit Zeitraum** (`DateBooking BETWEEN` in `db/reporting.py`): `+BookingType` und `+ParentBooking_ID IS NULL` schreiben, damit SQLite die Buchungen über das Datum findet statt den halben Bestand zu lesen; wo die Zeilen eine
  Liste bilden, die Reihenfolge nennen (`ORDER BY … ID`) – `_euer_totals` addiert auch `float`. `tests/test_lookup_indexes_schema_2017.py`
- Seiten nehmen den gemeinsamen Zeitraum (`from`/`to`, sonst Cookie, sonst laufendes Jahr – `resolve_period`; das Cookie setzt die Route);
  ungültiger Wert wird ohne Hinweis verworfen. Monatsauswertungen leiten den Monat ab (`period.period_month`, siehe `oberflaeche.md`);
  `year`/`month` liest die Seite nicht.
- PDFs lesen ihre Parameter streng (doppelter Schlüssel ungültig, 400), setzen kein Cookie, landen nie auf der Platte (`appDownload`).
  PDFs und CSV stehen nicht in der Positivliste des Diagnose-MCP; die Seiten `/bwa`, `/euer`, `/susa`, `/liquiditaet`, `/ustva` stehen darin
  (schreiben nichts; Nachweis im Test). Fester Hinweis: keine Steuerberatung; keine Marken- und Produktnamen.
- Untermenü: `REPORT_PAGES`, `reports_submenu` in `server/pages_bwa.py`; jede Seite ruft `Header1('bwa')` auf.
- **Ein Rahmen für alle** – eine neue Auswertung benutzt ihn, statt ihn abzuschreiben:
  - Seite (`server/pages_bwa.py`): Monat einer Download-Adresse `read_month`, Knöpfe `file_buttons`, Auswahl daneben `choice_form`, Zeilen mit aufklappbaren
    Konten `group_row`/`account_row`, dazu EIN Skript (`report_script`, `static/js/reports.js`, nur `var`/`function`; `tests/test_report_script.py`).
  - PDF (`export/pdf_table.py`): `report_pdf` zeichnet Kopf, Fuß, Seitenzahl, Erläuterungen und Summenlinien auf einem Blatt (`LANDSCAPE`, `PORTRAIT`); das
    Modul des Berichts liefert Spalten und Zeilen. Schnappschüsse halten die BWA fest (`tests/test_pdf_table.py`).
  - Route und Datei: `app._send_report` und der Dekorator `handlers._report_file` (Fehler nur ins Server-Log).
- Alle haben keine eigene Lesart der Buchungen; Zahlen kommen aus `get_euer_data` (zerlegt in `_euer_entries`, die gelesenen Sätze, und `_euer_totals`, das
  Aufsummieren – beide nutzt auch die Voranmeldung) bzw. den Zeilen des DATEV-Exports.

## BWA

- `db/bwa.py`, `server/pages_bwa.py`, `export/pdf_bwa.py`, `export/csv_bwa.py`; `GET /bwa`, `/bwa/pdf`, `/bwa/csv`. Reine Umgruppierung von
  `get_euer_data` ohne Kontofilter. Einnahme/Ausgabe/„nicht im Ergebnis“ entscheidet EINE Funktion, `reporting.euer_section` (nutzt auch
  das Dashboard; `tests/test_bwa.py` hält die Regel für alle Kontonummern fest).
- **Lohnblock** (`reporting.PAYROLL_ACCOUNT_RANGES`: 3720–3725, 3727–3759, 3770–3785, 3790–3796 – Verbindlichkeiten aus Lohn und Gehalt, aus
  Lohn- und Kirchensteuer, im Rahmen der sozialen Sicherheit, aus Vermögensbildung, Lohn- und Gehaltsverrechnung): Die Zahlung ist der Abfluss.
  Sie zählt als Betriebsausgabe (`euer_section` → `expense`), steht in der BWA unter „Personal“ (`group_of` prüft den Block vor den Bereichen)
  und in der Liquiditätsrechnung im Ergebnis und in keiner weiteren Zeile (`liquidity._is_financing`); eine Erstattung mindert sie. Die
  Einbuchung des Aufwands („Personalkonto an 3720“) zählt nicht doppelt: Eigenständig und ohne Kasse liest die EÜR sie nicht; unter einer
  Bankbewegung oder auf einer Kasse bucht die Umbuchung beide Seiten gegeneinander, beide unter „Personal“ – netto 0. Ein Konto des Blocks,
  das zugleich eigenes Geldkonto ist, bleibt wie jedes Geldkonto außerhalb. Unter „Sonstige Ausgaben“
  (angezeigt, nicht im Ergebnis) steht nur 3160 (`OTHER_EXPENSE_ACCOUNTS`). Jedes andere Konto 3000–3799 zählt als Ausgabe der Gruppe
  „Tilgungen und Verbindlichkeiten“. `tests/test_bwa.py`, `tests/test_euer_view.py`, `tests/test_liquidity.py`
- Gruppen als Daten in `db/bwa.py` (`RANGES`, `EXCEPTIONS`, `group_of`) und der Lohnblock aus `reporting.PAYROLL_ACCOUNT_RANGES`; keine
  nutzerpflegbaren Gruppen (Schemaänderung). Ein Konto ohne
  Gruppe steht unter „Nicht zugeordnet“ und zählt im Ergebnis – nie still in einer anderen Gruppe. Konten 3800–3849 außer 3806 gehen je
  Konto und Zeitraum nach Vorzeichen des Saldos zu Erstattungen (> 0, unter Betriebseinnahmen) bzw. Zahlungen.
- Invarianten (Test, Minor-Wert, Testwelt und Demobestand): Ergebnis = EÜR-Ergebnis; Betriebseinnahmen − Erstattungen = Summe der
  EÜR-Einnahmen; Betriebsausgaben − Erstattungen = −Summe der EÜR-Ausgaben.
- Gerechnet nur in Minor Units, Prozente erst bei der Ausgabe: Anteil leer bei Bezugsgröße ≤ 0, Veränderung in % leer bei Vorjahreswert 0
  (und bei Quotient, der den Decimal-Kontext sprengt). Gerundet wird erst bei der Anzeige; eine gedruckte Summe kann bei Cent-Bruchteilen um
  wenige Cent von der Summe der Zeilen abweichen – nicht glätten, die Gleichheit mit der EÜR geht vor.
- Zwei Konten gleicher Nummer stehen im Kontennachweis als eine Zeile unter dem zuerst gefundenen Namen.
- Monat und aufgelaufen ab 1. Januar; Darstellung: Vorjahresvergleich (Standard, auch bei ungültiger Angabe) oder `variant=jahr` (Monat
  und Jahr mit Anteilen); Auswahl als GET-Formular mit `from`/`to` im Inhalt. PDF: A4 quer, `read_month`/`parse_variant`,
  `BWA_JJJJ-MM.pdf`, mit Anteilen `…_Anteile.pdf`.
- **CSV:** dieselben Zeilen und Zellen wie die Seite (`cells`), auf Wunsch mit Konten; UTF-8 mit BOM, Semikolon, Dezimalkomma ohne
  Tausenderpunkte, Prozentwerte ohne Zeichen. Texte aus der Datenbank nur über `csv_table.text_cell` (Steuerzeichen weg, höchstens 200
  Zeichen, `'` vor `=`, `+`, `-`, `@` – auch hinter jedem Komma und vor breiten Schreibweisen, verglichen in NFKC; sonst führte eine
  Tabellenkalkulation einen Kontonamen als Formel aus). **Nicht aufweichen.**
- Tests: `tests/test_bwa.py`, `tests/test_bwa_pdf.py`, `tests/test_report_csv.py`.

## Vorsteuer in der EÜR

- `get_euer_data`: Die Vorsteuer aus einer Ausgabe steht für JEDEN Satz in der EÜR. Reihenfolge:
  1. 1401 (5/7 %) bzw. 1406 (16/19 %), Vergleich `abs(Satz − x) < 0,0001` wörtlich, wenn der Kontenrahmen das Konto führt.
  2. Als Prozentzahl gespeicherter Satz über die feste Tabelle der Summen- und Saldenliste.
  3. Vorsteuerkonto des ersten Stammdaten-Eintrags mit Konto für diesen Satz (`db.tax_rates.select_report_tax_accounts`: nach Reihenfolge
     und ID; ungültige Zeilen, Satz 0, die festen vier Sätze und Konten außerhalb des Bereichs zählen nicht).
  4. Sonst die rechnerische Zeile **1409 „Vorsteuer ohne Steuerkonto“** (`reporting.EUER_INPUT_TAX_UNASSIGNED`, ab 1 Cent, BWA-Gruppe
     „Gezahlte Vorsteuer“) – auch bei Steuerbetrag ohne Satz und bei 19/7 % mit gelöschtem 1406/1401.
- Die Umsatzsteuer bleibt EINE virtuelle Zeile 3806 (das Umsatzsteuerkonto eines Eintrags wirkt nur in der Summen- und Saldenliste).
- **Umsatzsteuer einer Umbuchung:** Sie folgt dem Erlöskonto im Gegenkonto („Wartekonto an Erlöskonto“: Nettobetrag auf das Erlöskonto, Steuer in
  3806). Steht das Erlöskonto (4000–4999 ohne die Wartekonten) als **Konto** und ein Wartekonto (`OPEN_REVENUE_ACCOUNTS`) als **Gegenkonto**, läuft
  die Steuer mit dem Nettobetrag des Erlöskontos, gleich welches Vorzeichen: Mit positivem Betrag ist das die zurückgenommene Zahlungsumbuchung
  („Erlöskonto an Wartekonto“ – so schreibt eine Quelle die Rücknahme; die App selbst schreibt die Erstattung als „Wartekonto an Erlöskonto“ mit
  negativem Betrag), sie zieht den Nettobetrag vom Erlöskonto UND ihre Steuer von 3806 ab (`_euer_totals`; `EuerTotals.vat_minor` trägt denselben
  Summanden). So bucht sie die Summen- und Saldenliste auf der Seite des Erlöskontos (Probe (c)). Die Voranmeldung liest den Satz genauso
  (`ustva.revenue_side`): Er läuft mit umgekehrtem Vorzeichen durch die Erlösregeln und mindert bei 19 oder 7 % die Kennzahl; die Abstimmung dort geht für ihn auf. `tests/test_euer_revenue_reversal.py` (dort auch: die Wartekonten
  sind Bestandskonten der EÜR – sonst griffe der Zweig nicht).
  **Grenzen** (nicht Teil dieser Regel, die Liste liest sie anders als die EÜR): „Erlöskonto an Debitor“ mit Steuer nimmt in der EÜR nur den
  Nettobetrag vom Erlöskonto, die Steuer steht nirgends (die Liste bucht brutto); 6884–6892 gegen ein Wartekonto führt in der EÜR keine
  Umsatzsteuer; zwei Erlöskonten und ein Erlöskonto gegen ein Aufwandskonto lesen sich wie bisher.
- Gelesen wird der Stand der Stammdaten von heute (verschiebt Steuer früherer Zeiträume zwischen Sammelzeile und Konto; Summen bleiben).
- Grenzen: Einordnung 6884–6892 (EÜR: Vorsteuer, Liste: Umsatzsteuer) gilt für jeden Satz; Zweckkonten, die kein Aufwand sind (Privat,
  Darlehen), führen ihre Steuer bei 19 % als Vorsteuer – die Voranmeldung nimmt Vorsteuer auf Privatkonten (`private_tax`) und Vorsteuer zu einem Satz außer 19, 16, 7 und 5 % (`input_other_rate`) aus Kz 66 heraus. Test:
  `tests/test_tax_accounts_reports.py`.

## EÜR-Ansicht

- `db/euer.py`, `server/pages_euer.py`, `export/pdf_euer.py`; `GET /euer`, `/euer/pdf`. EINE Aufbereitung für Dashboard-Kasten und Seite:
  `db.euer.euer_statement` (Zeilen von `get_euer_data` nach `reporting.euer_section` in Einnahmen, Ausgaben, „Sonstige Ausgaben“; Summen aus
  Minor Units, nie `float`; echte und virtuelle 3806 bleiben zwei Zeilen; Ergebnis = Einnahmen + Ausgaben, „Sonstige Ausgaben“ zählen nicht).
- Der Dashboard-Kasten bleibt **zeichengleich** – bis auf die Zeile mit dem Link „zur Auswertung“ (mit „(dort ohne Kontofilter)“, wenn Konten
  gewählt sind): SHA-256-Schnappschüsse (`tests/test_euer_view.py`); ändert sich ein Zeichen, ist der Code zu ändern, nie der Schnappschuss.
- Leerer Adresswert (`from=`) gilt als nicht angegeben. **Kein Kontofilter** auf der Seite (mit Filter fielen 1460 und AfA weg). `from` nach
  `to` wird auf der Seite getauscht (`valid_period`); Menüzeile ist `period_filter_widget`.
- Das PDF liest den Zeitraum streng (`period.parse_iso_date`): beide nötig, `from` nicht nach `to` – **kein stiller Tausch** –, 400
  „Ungültiger Zeitraum.“. A4 hoch; `EUER_JJJJ.pdf` (volles Kalenderjahr) sonst `EUER_von_bis.pdf`. Hinweis: kein amtliches Formular.

## Summen- und Saldenliste

- `db/susa.py`, `Database.get_susa`, `server/pages_susa.py`, `export/pdf_susa.py`, `export/csv_susa.py`; `GET /susa`, `/susa/pdf`,
  `/susa/csv`. Je Konto Anfangssaldo, Soll/Haben im Monat und aufgelaufen seit 1. Januar, Endsaldo (`1.234,56 S`/`H`).
- **Dieselben Zeilen wie der Export für das Steuerbüro:** `accounts.LEDGER_ROWS_WHERE` = `WHERE` von `fetch_bookings_range` (alle Sätze außer
  Bankbewegungen bis Monatsende; Vorjahre bilden den Anfangssaldo); Form und Soll-Seite aus `matching.ledger_form`/`coa_in_soll` wie
  `export_to_datev` (SHA-256-Schnappschüsse des Exports in `tests/test_susa.py`: Code ändern, nie den Schnappschuss; verglichen wird der
  Stapel in der Schreibweise bis 2.11.27, `tests/datev_helpers.spelling_until_2_11_27`); der Stapel teilt keine Zahlung mit Privatanteil auf (oben);
  Art aus `datev_keys.booking_kind`, Wartekonten aus `get_waiting_account_numbers`; es fehlen die Eingangs-Sätze gepaarter Überträge
  (`settle_transfers(…).omitted`) und gedeckte Bankbewegungen ohne Satz (`.covered`). Ein Test hält für JEDE Zeile der Testwelt und des
  Demobestands fest, dass die Liste dieselbe Seite bucht wie die Exportzeile.
- **Buchungsregel** (`entry_postings`, rein, Minor Units): Betrag ohne Vorzeichen; `purpose_first` und `mirror_counter` positiv Gegenkonto
  im Soll; `liquid_first`/`transfer`/`mirror_coa` positiv Konto im Soll. `mirror_legacy` bucht nie (Hinweis).
- **Steuer:** Der **gespeicherte** Steuerbetrag wird aus der Seite des Zweckkontos herausgerechnet (nichts nachgerechnet) und steht auf
  1401/1406 (Vorsteuer) bzw. 3801/3806 (Umsatzsteuer; 16 % und 5 % auf den Konten von 19 % und 7 %, `TAX_ACCOUNTS`). Anderer Satz: Konto der
  Stammdaten (`SusaContext.tax_accounts`; die feste Tabelle gilt zuerst, der Export kennt diese Konten nicht), sonst „Steuer ohne
  Steuerkonto“. Ein Steuerkonto, das der Kontenrahmen nicht führt, trägt „(nicht im Kontenrahmen)“. Forderung einer Rechnung und
  Gegenbuchung der Stornorechnung (Debitor auf einer Seite) werden nie zerlegt.
- **Kontenklassen und Vortrag an EINER Stelle** (`GROUPS`, `group_key`, `is_carried`): Bestandskonten und Wartekonten 4340/4345/4405
  (Gruppe „Offene Posten“) tragen vor; Erfolgskonten 4000–7999 beginnen bei 0, ihre Vorjahressumme steht auf dem virtuellen Konto „Ergebnis
  der Vorjahre (rechnerisch)“ beim Eigenkapital; Privat- und Steuerkonten werden vorgetragen; keine Eröffnungsbilanz.
- **Ausgleich:** Jede Buchung schreibt gleich viel ins Soll wie ins Haben; was fehlt, steht auf dem virtuellen Konto „Nicht kontiert“ (Seite
  ohne Konto oder Nummer, Gegenseite einer Bankbewegung ohne Satz, die kein Übertrag deckt). Summe Soll = Summe Haben je Spalte, Summe der
  Anfangs- und Endsalden 0.
- Satz unter einer Bankbewegung ohne Geldseite zählt für das Konto der Bankbewegung (Hinweis; ohne Nummer „Nicht kontiert“). Zeile ohne
  Form wird wie im Export mit den Zahlungskonten von heute gelesen (Hinweis).
- **Was sich nicht buchen lässt** (`mirror_legacy`, Betrag keine ganze Zahl bis 10^15 Minor Units, Datum kein Kalendertag, Zeile ohne
  Buchungsart, Satz mit Betrag 0 und Steuerbetrag) steht nur in den **Hinweisen** (`NOTICE_TEXTS`) – nie ein Fehler, nie still.
  `unbalanced` rechnet `get_susa` mit den lesbaren Beträgen selbst (`_susa_unbalanced`, Regel `bank_effect` wie `find_unbalanced_splits`).
- **Gültiges Datum** = Kalendertag als Text `JJJJ-MM-TT` ab Jahr 0001 (`_SUSA_DATE_OK`: `typeof = 'text'`, Muster und `x IS date(x)`): EINE
  Bedingung für gebuchte Sätze und Bankbewegungen ohne Satz. `bad_date`: Zeile mit Buchungsart und ungültigem Datum, auch Bankbewegung,
  **ohne Fenster**; `unknown_type`: `BookingType` NULL; `not_readable`: gültiges Datum bis Monatsende, Betrag unlesbar. Jede Zeile in genau
  einem Hinweis (Reihenfolge Buchungsart, Datum, Betrag). Andere Buchungsart als `entry`/`bank` liest der Export wie einen Satz, so bucht sie
  die Liste. `zero_amount_tax`: Satz mit Betrag 0 und Steuerbetrag bucht nichts.
- **Abstimmungsproben** (Pflicht-Tests, Minor-Wert): (a) Summe Soll = Summe Haben, Anfangs- + Endsalden 0, jeder Bestand und Monat, auch
  Zufallsbestände (fester Seed); (b) eigenes Bankkonto (keine Kasse, eigene SKR-Nummer): Endsaldo = Summe aller Bankbewegungen bis
  Monatsende (nach Datum als Text; „Abgleich mit den Bankbewegungen“ auf der Seite; Abweichungen werden gezählt als `child_other_period`,
  `child_other_account`, ein Spiegel zwischen eigenen Konten zählt nicht); (c) je EÜR-Zeile außer 3806 Saldo der EÜR = Haben − Soll der
  Liste, Umsatzsteuer der EÜR = 3801 + 3806 (Sätze ohne Bankbewegung, Umbuchungen ohne Zahlung und `resolved` zählt die Liste nach ihrem
  Datum, die EÜR nicht).
- **Laufzeit:** Sätze werden in SQL nach dem gruppiert, was ihre Lesart bestimmt, und je Gruppe einmal gebucht (`book_group`, linear) – nie
  eine Zeile je Satz in Python. Bei Summe über 2^63 Minor Units rechnet `reporting._sum_groups` dieselbe Abfrage in Python (jeder andere
  Datenbankfehler geht weiter). Ein Name, der kein Text ist, wird als Text gelesen (`_name_text`).
- PDF: A4 quer, `read_month`, `Summen_und_Salden_JJJJ-MM.pdf`. Fester Hinweis: ohne Zusicherung der Richtigkeit. **Diese Regeln
  nicht still ändern.**
- **CSV:** je Konto und Gruppe die sechs Werte immer als Zahl, Salden als Betrag mit eigenem Kennzeichen S/H, am Ende die Gesamtsumme;
  Hinweise und Bankabgleich nur auf Seite und PDF.
- Tests: `tests/test_susa.py`, `tests/test_susa_pdf.py`, `tests/test_report_csv.py`.

## Liquiditätsrechnung

- `db/liquidity.py`, `Database.get_liquidity`, `server/pages_liquidity.py`, `export/pdf_liquidity.py`; `GET /liquiditaet`,
  `/liquiditaet/pdf`. Vom BWA-Ergebnis zur Veränderung der flüssigen Mittel; Monat und aufgelaufen; Vorjahresvergleich (Standard, acht
  Wertspalten) oder `variant=jahr` (zwei Spalten, **keine Anteile**; `pages_bwa.read_variant`: unbekannt/doppelt → Standard;
  `pages_bwa.read_pdf_query`: 400).
- **Keine eigene Lesart.** Gerechnet wird nur mit: den Zeilen von `get_euer_data` (ohne Kontofilter, `euer_section`; je Spanne ein Aufruf mit
  allen Zeilen und einer mit `only_asset_transfers=True`: nur Umbuchungen Anlage ↔ Erfolgskonto ohne Geldfluss – Sektion 3 der EÜR und
  solche UNTER einer Bankbewegung (`is_asset_transfer`); Standard ohne Schalter unverändert), dem BWA-Bericht (`build_report`) über die
  vollen Zeilen und den Dashboard-Töpfen (`_dashboard_movements`, je Spanne EIN Aufruf; Einnahme + privat + Ausgabe + Übertrag =
  Karte `balance` in `get_dashboard_many`). Einzige neue Abfrage: `_liquidity_unbooked` (Bankbewegungen ohne Satz, die kein Übertrag deckt; Auswahl
  wie der Zweig „ohne Kind“ des Dashboards, `_minor_or_zero`, `_settle_stock` nur bei ganzzahligem Betrag ≠ 0, höchstens einmal je Aufruf).
  Schnappschüsse (BWA-PDF, EÜR-Kasten, SuSa-Export) bleiben unverändert.
- **Zeilen** (Minor Units, Wirkung auf die flüssigen Mittel, Zufluss +; `R` = Saldo der EÜR-Zeile je Konto, `U` = Saldo des Kontos in den
  Umbuchungen Anlage ↔ Erfolgskonto):
  1. Ergebnis = BWA. 2. Abschreibungen = −Σ U der BWA-Gruppe `depreciation` (6200–6299). 3. Anlagenabgänge zum Restbuchwert = −Σ U der Konten
     4855–4858, 6895–6898 (`DISPOSAL_RANGES`). 3a. Übrige Umbuchungen ohne Geldfluss = −Σ U jedes anderen Kontos (nur bei Wert).
  4. Darlehen/Verbindlichkeiten im Ergebnis = BWA-Gruppe `liabilities` (3000–3799 ohne 3160 und ohne den Lohnblock), herausgerechnet.
  5. Zwischensumme „Ergebnis vor Abschreibungen und Darlehen“ = 1 + 2 + 3 + 3a + 4.
  6. Anlagenzugänge = Σ R der Konten unter 1000 außerhalb des Ergebnisses. 7. Darlehen/Verbindlichkeiten = Σ R aller Konten 3000–3799 außer dem Lohnblock.
  8. Privatentnahmen 2100–2179. 9. Privateinlagen 2180–2199. 10. Übrige Konten außerhalb des Ergebnisses (erwartet 0, nur bei Wert).
  11. Veränderung laut Überleitung = 5 bis 10. 12. Bankbewegungen ohne Buchungssatz (Bezeichnung nennt ihre Zahl).
  13. **Nicht zugeordnet** = Ist − (11 + 12), steht immer da, auch bei 0,00.
  14. „Ist“ = Einnahme + privat + Ausgabe aller Bank- und Kassenkonten **ohne Überträge zwischen eigenen Konten**; Überträge und Veränderung
      laut Kontobewegungen nur nachrichtlich und nur, wenn Überträge dastehen.
- **Die Überleitung rechnet nur zurück, was die EÜR als Umbuchung Anlage ↔ Erfolgskonto liest** (AfA, Restbuchwert beim Abgang): Eine
  EÜR-Zeile allein füllt 2, 3, 3a nie; eine direkt bezahlte Abschreibung („6260 an Bank“) bleibt im Ergebnis. Prüfreihenfolge:
  `DISPOSAL_RANGES`, dann Gruppe `depreciation`, sonst 3a (`_noncash_line`). Der Kontennachweis zeigt den Betrag der Umbuchungen, nicht den
  ganzen Saldo.
- Bereiche als Daten an EINER Stelle (`DISPOSAL_RANGES`, `FINANCING_RANGE`, `WITHDRAWAL_RANGE`, `DEPOSIT_RANGE`, `ASSET_LIMIT`), nur für
  ganzzahlige Kontonummern. **Jede EÜR-Zeile steht an genau einer Stelle** (ein Test je Grenze). Zwei Zeilen gleicher Nummer werden je
  Zeitraum addiert und stehen als EINE Zeile unter dem zuerst gefundenen Namen.
- **Abstimmung:** „Nicht zugeordnet“ ist per Definition die Differenz, keine dritte Lesart – nie einer anderen Zeile zuschlagen. „Geht auf“
  = exakt 0 Minor Units; ein Rest unter einem halben Cent steht als 0,00 da, wird als Rundungsrest genannt, nie geglättet.
- **Grenze der Ist-Seite** (die des Dashboards): Trägt eine Bankbewegung einen Spiegel zwischen eigenen Konten, steckt der von keinem Satz
  erklärte Teil im Übertrag – ein unstimmiger Split neben einem Übertrag steht nur nachrichtlich unter den Überträgen.
- **Pflicht-Tests** (`tests/test_liquidity.py`, Hilfen `tests/liquidity_helpers.py`): „Nicht zugeordnet“ ist im Demobestand und in
  Zufallsbeständen (`random_books`) in jedem Monat und aufgelaufen 0; feste Werte der SuSa-Welt und Testwelt sind der Maßstab; für jeden
  benannten Grenzfall (1460-Satz in anderem Monat, Datum über Monatsgrenze, unstimmiger Split, Steuersatz außer 5/7/16/19 %, `resolved`,
  Kasse als `Account_ID`, Spiegel alter Art, Rundungsrest) und jede aufgehende Konstellation („6260 an Bank“, „6815 an 0520“, Abgang über
  1460, Umbuchung unter einer Bankbewegung) ist festgehalten, was dort landet. **Diese Erwartungen nicht lockern** – ändert sich ein Wert,
  ist die Ursache zu klären.
- Seite: vorhandene Klassen (`bwaTable` …), Zeilen mit Konten aufklappbar. Fester Hinweis:
  „Aus den Buchungen dieser App gerechnet. Keine Steuerberatung; ersetzt nicht die Auswertung eines Steuerbüros.“ PDF: A4 quer,
  `Liquiditaet_JJJJ-MM.pdf` (`…_Monat_Jahr.pdf`), auf Wunsch mit Kontennachweis, Textblock zur Abstimmung. Die Routen stehen in keiner der
  Mengen `_ACTION_PATHS`, `_JSON_PATHS`, `_LOCK_FREE_ROUTES`.
- Laufzeit: je Spanne zwei `get_euer_data`-Aufrufe; den größten Teil macht `_settle_stock` (liest den ganzen Bestand), die Liquiditätsrechnung
  ruft es einmal je Aufruf.
- Tests: `tests/test_liquidity.py`, `tests/test_liquidity_pdf.py`.

## Umsatzsteuer-Voranmeldung

- `db/ustva.py` (rein), `Database.get_ustva` (liest über `_ustva_read`), `server/pages_ustva.py`, `export/pdf_ustva.py`; `GET /ustva`, `/ustva/pdf`; dazu die Seite für das Vorsteuer-Datum (`server/pages_input_tax.py`,
  `Database.get_input_tax_review`; `GET /ustva/input-tax`, `POST /ustva/input-tax/set` – eigener Absatz unten). Die Kennzahlen 81 (Umsätze zu 19 %), 86 (zu
  7 %), 66 (Vorsteuer) und 83 (Vorauszahlung) für einen Monat oder ein Quartal, zum Übertragen in den Vordruck – **die App übermittelt nichts**, kein amtliches
  Formular, keine Steuerberatung. **Nur bei `VatMethod='ist'`** (`Database.get_vat_method`): bei `'soll'` und ohne Angabe steht ein fester Satz da (`USTVA_SOLL_TEXT`,
  `USTVA_UNSET_TEXT`), `get_ustva` läuft nicht, und `/ustva/pdf` antwortet 400 (`USTVA_PDF_NOT_IST_TEXT`). Ein Merkmal „Kleinunternehmer“ an der Firma gibt es
  nicht (§ 19 steht nur je Beleg): Der Satz dazu steht fest auf der Seite ohne Zahlen, mit Zahlen nur, wenn im Zeitraum Erlöse auf 4184 stehen.
- **Zeitraum:** `art` = `monat` oder `quartal` (`read_kind`: genau einmal und gültig, sonst `quartal`, wenn der gemeinsame Zeitraum genau ein Kalenderquartal ist
  (`is_calendar_quarter`), sonst `monat` – ohne Hinweis). Der Monat folgt dem gemeinsamen Zeitraum (`period.period_month`, siehe `oberflaeche.md`); bei einem Quartal gilt
  das Quartal dieses Monats (`quarter_end_month`). Das PDF liest `year`, `month`, `art` streng (`read_ustva_pdf_query`: doppelter Schlüssel ungültig, `art` fehlt = Monat,
  ein Quartal nur mit Monat 3, 6, 9 oder 12, 400 „Ungültiger Zeitraum.“, nichts getauscht oder korrigiert); `USt-Voranmeldung_JJJJ-MM.pdf` bzw. `…_JJJJ-Q1.pdf`.
- **Keine eigene Lesart:** dieselben Sätze wie die EÜR (`_euer_entries` ohne Kontofilter: es zählt das Datum der Bankbewegung bzw. der Kassenbuchung; die Vorsteuer zählt danach
  nach ihrem Vorsteuer-Datum, siehe unten), dazu Ergänzungen, damit nichts still fehlt: (a) Kinder einer Bankbewegung im Zeitraum mit eigenem Datum außerhalb, (b) eigenständige Sätze ohne
  Bankbewegung, die die EÜR nicht liest – nur die Forderung einer Rechnung („10000 an 4405“: Debitor und Wartekonto auf den zwei Seiten, `datev_keys.is_receivable_row`) und die
  Gegenbuchung ihrer Stornorechnung nicht: Sie bewegen kein Geld, die Steuer entsteht erst mit der Zahlung; jede andere eigenständige Umbuchung bleibt sichtbar (`no_bank`,
  `private_transfer` …) –, (c) Bankbewegungen ohne Satz (`_liquidity_unbooked`, nur gezählt, nicht in der Summe), (d) Bankbewegungen, deren Sätze nicht ihren Betrag ergeben
  (`_susa_unbalanced` über den Zeitraum: dieselbe Auswahl und Regel wie `find_unbalanced_splits` – betroffen ist eine Bewegung, wenn sie selbst oder einer ihrer Sätze im Zeitraum
  liegt –, nur Zahl und Summe der Reste ohne Vorzeichen, nicht in der Summe; Text als Betrag bricht sie nicht ab), (e) Sätze mit Vorsteuer, die die EÜR in diesem Zeitraum nicht liest
  (weder ihr Datum noch das ihrer Bankbewegung liegt darin) und deren Vorsteuer-Datum im Zeitraum liegt (Quelle `SOURCE_INPUT_DATE`). Formen und Art wie in der EÜR und im
  DATEV-Export (`matching.read_entry_form`, `is_asset_transfer`, `datev_keys`). Die Sätze, die Namen der Konten, die Summen der EÜR und die gesetzten Vorsteuer-Daten liest EINE
  Funktion, `Database._ustva_read(cursor, von, bis)` (`UstvaRead`), in einer festen Zahl von Abfragen – nie eine je Satz.
- **Zuordnung** (`db.ustva.assign`, rein; jede Regel hat einen Fall in `tests/test_ustva.py`): Jeder Satz steht in genau einer Kennzahl, genau einem Grund unter „Nicht zugeordnet“
  (`UNASSIGNED_REASONS`, in dieser Reihenfolge) oder bei `neutral` – nie mit Steuer. Nicht lesbar (Text, Bruchteil, über 2^63) → `unreadable` (Basis und Steuer 0); Betrag und
  Steuer 0 → neutral. Das Zweckkonto wie in `get_euer_data` (`purpose_first` das Konto, sonst das Gegenkonto; Umbuchung das Gegenkonto).
  - Spiegel: neutral, mit Steuer `tax_other`. Umbuchung mit Debitor oder Wartekonto auf einer Seite („Rechnungskette“): „4405 an 4400“ nach den Erlösregeln. Die zurückgenommene
    Zahlungsumbuchung „4400 an 4405“ (Erlöskonto 4000–4999 an Wartekonto) ist dieselbe Buchung, von der Seite des Erlöskontos gelesen: „Wartekonto an Erlöskonto“ mit umgekehrtem
    Vorzeichen von Betrag und Steuer (`revenue_side`, EINE Stelle – auch die Summen der gelesenen Sätze zählen sie so). Sie läuft durch die Erlösregeln und die Regeln zu Herkunft
    und Datum wie jede Zahlungsumbuchung: Bei 19 oder 7 % mit passender Steuer mindert sie Kz 81 bzw. 86 in dem Zeitraum, in dem sie gebucht ist (die Kennzahl kann negativ werden),
    sonst steht sie mit Minuszeichen unter ihrem Grund (`other_rate`, `other_date`, `no_bank` …). „Erlöskonto an Debitor“ und 6884–6892 an ein Wartekonto bleiben
    `transfer_other` (die EÜR liest sie nicht als Rücknahme), ebenso eine Umbuchung der Kette ohne Erlös (ohne Steuer neutral). Anlage ↔ Erfolgskonto ohne
    Steuer neutral (Abschreibung, Restbuchwert), mit Steuer `transfer_other` (eine Inzahlunggabe „0520 an 4845“) – ebenso jeder andere Satz der Sektion 3 (AfA alter Form ohne Gegenkonto), nie Vorsteuer. Die
    EÜR rechnet eigenständige Sätze dieser Art ohne Steuer (Sektion 3; mit der Kasse oder 1460 als Konto oder Gegenkonto ist auch ein Satz des AfA-Plans für sie eine Zahlung); die gebuchte kommt aus `EuerEntry.booked_tax`/`booked_rate`. Privat ↔ Erfolgskonto `private_transfer` – bis auf „Privat an Erlöskonto“ (4000–4999) mit Steuer in einem Satz, den die EÜR liest (unter einer Bankbewegung
    oder auf einer Kasse), den Privatanteil einer Zahlung („2100 an 4640“): Er zählt nach den Erlösregeln und den Regeln zu Herkunft und Datum, mit dem gebuchten Betrag. Ohne Steuer,
    in der Gegenrichtung, gegen ein anderes Konto (auch 6884–6892) und eigenständig ohne Kasse bleibt es `private_transfer`. Beide Regeln zählen genau, was die EÜR als Umsatzsteuer führt (`_euer_totals`; `tests/test_euer_revenue_reversal.py`,
    `test_the_private_share_of_a_payment_counts_in_81_and_the_reconciliation_adds_up`). Jede andere Umbuchung neutral, mit Steuer oder Erlöskonto `transfer_other`.
  - Zahlung, deren Erlös schon seit der Forderung in den Büchern steht (der Satz „4400 an 4400“ der App, `zahlungen.md`): `booked_before`, nie eine Kennzahl. Nach einer Soll-Versteuerung ist die Steuer
    schon gemeldet – mitgezählt stünde sie doppelt da, still weggelassen fehlte sie vielleicht; die Abstimmung zeigt sie als Abweichung.
  - Zahlung: ohne Zweckkonto `no_account`; Wartekonto `waiting`; Erlöskonto (4000–4999 und 6884–6892 ohne die Wartekonten) nach den Erlösregeln; Aufwand oder Anlage (5000–7999 ohne
    6884–6892, 1–999) mit Steuer: ohne Satz `tax_without_rate`, Satz außer 19, 16, 7 und 5 % `input_other_rate` (5,5, 15, 20 % …, z. B. ausländische Steuer – nie Kz 66, sichtbar
    unter „Nicht zugeordnet“; `INPUT_TAX_RATES`, EINE Stelle: die Sätze mit festem Vorsteuerkonto der Summen- und Saldenliste, abgeleitet aus `susa.TAX_ACCOUNTS`), Vorzeichen von Betrag
    und Steuer verschieden oder Steuer um mehr als zwei Cent neben Netto × Satz `rate_tax_mismatch`, sonst **Kz 66** (19, 16, 7 und 5 %, die Basis als −Netto: eine Ausgabe ist positiv);
    Privat mit Steuer `private_tax`; ein Steuerkonto der Summen- und Saldenliste (1401, 1406, 3801, 3806: `TAX_ACCOUNT_NUMBERS` aus `susa.TAX_ACCOUNTS`, nicht die Zahllast- und
    Finanzamtskonten 3820 ff.) mit einem Betrag ≠ 0 `tax_account` – auch ohne Steuerbetrag („Satz direkt auf einem Steuerkonto“); Debitor und jedes andere Konto mit Steuer
    `tax_other`; alle ohne Steuer neutral.
  - Erlösregeln: 4185 `account_4185` (gleich welcher Satz); Satz 0 mit Steuer `tax_without_rate`, ohne Steuer `zero_rate` (4184, 4730, 4100 …); Satz außer 19 und 7 %
    `other_rate` (auch 16 und 5 %: bei den Erlösen zählen nur 19 und 7 %, `FORM_RATES`); 19 oder 7 % mit Steuer 0, gegenläufigem Vorzeichen oder einer Steuer, die um mehr als zwei Cent von Netto × Satz abweicht (Netto = Betrag − Steuer; Betrag
    gleich Steuer ist so ein Fall), `rate_tax_mismatch`; sonst **Kz 81** bzw. **Kz 86** (auch gewährte Skonti 4736/4731 und Erstattungen mit negativem Vorzeichen, 6885). Die
    Grenze (`TAX_TOLERANCE_MINOR`, ganzzahlig in `Decimal`, kein `float`) gilt für Erlös und Vorsteuer gleich; was die App selbst bucht (Teilzahlung, Skonto, mehrere Sätze), liegt
    darunter (`test_partial_payments_discounts_and_several_rates_booked_by_the_app_fit_their_rates`). Grenze: Bei sehr vielen Teilzahlungen einer Rechnung (ab etwa neun)
    trägt der schließende Teil den gesammelten Rundungsrest und kann darüber liegen – er steht dann sichtbar unter „Nicht zugeordnet“.
  - Herkunft und Datum (nur bei einer Kennzahl oder einem Grund): ein eigenständiger Satz (Quelle `standalone`) ist `private_transfer` oder `no_bank` – das Vorsteuer-Datum ändert
    daran nichts; ein Satz mit Vorsteuer (`is_input_tax_entry`) zählt im Zeitraum seines Vorsteuer-Datums (Kz 66 bzw. einer der Gründe `tax_without_rate`, `input_other_rate`, `rate_tax_mismatch`) und steht in jedem anderen unter
    `input_other_period`; jeder andere Satz, dessen eigenes Datum oder dessen Bankbewegung außerhalb des Zeitraums liegt, ist `other_date` – er steht in beiden betroffenen
    Zeiträumen dort und in keiner Kennzahl. Liegen beide Daten im Zeitraum, zählt der Satz normal. Die Wartekonten stehen nie im Kontendetail einer Kennzahl; erhaltenes Skonto
    und Erstattungen auf ein Aufwandskonto mindern 66 über das Vorzeichen (keine Sonderregel).
- **Vorsteuer-Datum:** Die Erlöse zählen mit dem Datum der Zahlung, die Vorsteuer mit dem Vorsteuer-Datum eines Satzes – dem Tag, an dem Leistung und Rechnung vorliegen; die EÜR
  bleibt bei der Zahlung. Gespeichert ist es nur, wenn jemand es gesetzt hat (`BookingTaxDates`, `read_input_tax_dates`/`Database.set_input_tax_date`,
  `docs/DB_MODEL.md`). Die Regel steht an EINER Stelle, `db.ustva.input_tax_date(gesetztes Datum, Belegdaten, Datum des Satzes, Zahlungsdatum)` – rein, mit Herkunft
  (`InputTaxDate(date, origin, refused)`); das maßgebliche Datum `date` heißt hier M:
  1. Ein gesetztes Datum gilt (`ORIGIN_SET`), auch nach der Zahlung und ohne Grenze davor.
  2. Sonst das Datum der Belege (`ORIGIN_DOCUMENT`): betrachtet wird EINE Ebene (`document_dates_of`): die Belege des Satzes selbst (`BookingDocuments` mit `RelationType` `receipt` oder `invoice`,
     `DOCUMENT_RELATIONS`); hat der Satz keinen solchen Beleg, die seiner Bankbewegung. Hat der Satz Belege, aber keinen mit lesbarem Datum, bleibt es bei seinen – die Belege der Bankbewegung treten nie an ihre Stelle.
     Lesbar ist ein Datum in derselben strengen Form wie das gesetzte (`dates.iso_day`: ein Kalendertag `JJJJ-MM-TT` im Jahr 1900 bis 2200 – `0026-03-05` und `2026-3-5` sind keines; ein Beleg ohne Datum hat auch keines).
     Es gilt nur, wenn JEDER betrachtete Beleg ein lesbares Datum hat – ein einziger unlesbarer genügt, denn er kann der maßgebliche sein (die vorsichtige Seite) –, alle diese Daten gleich sind und dieses Datum weder nach dem Zahlungsdatum noch mehr als
     `DOCUMENT_MAX_AGE_DAYS` = 366 Tage davor liegt – `Documents.Date` kann der Tag des Uploads sein, ein Datum nach der Zahlung verschiebt die Vorsteuer nie von selbst nach hinten, und ein
     viel älteres ist meist ein Tippfehler oder ein alter Beleg, den jemand später zugeordnet hat. Zahlungsdatum = Datum der Bankbewegung, bei einem Satz ohne Bankbewegung sein eigenes
     (`UstvaEntry.payment_date`); ist es kein lesbarer Kalendertag (`_strict_day`), lässt sich nichts prüfen, und das Belegdatum gilt nicht. Warum ein vorhandenes Belegdatum nicht galt, steht in
     `refused` und in `UstvaEntry.document_refused` – fünf Gründe, in dieser Reihenfolge geprüft: `DOCUMENT_UNREADABLE` (mindestens ein betrachteter Beleg hat kein lesbares Datum; geht allen anderen vor), `DOCUMENTS_DIFFER` (die Belege tragen verschiedene Daten),
     `PAYMENT_UNREADABLE` (das Zahlungsdatum ist nicht lesbar), `DOCUMENT_AFTER_PAYMENT` (das Datum liegt nach der Zahlung), `DOCUMENT_TOO_OLD` (mehr als 366 Tage davor); jeder steht mit seinem Vermerk in der Standardansicht der Seite für das
     Vorsteuer-Datum.
  3. Sonst das Datum des Satzes (`ORIGIN_OWN`).
  Ein Satz „trägt Vorsteuer“ (`is_input_tax_entry`), wenn Betrag und Steuer lesbar sind, die Steuer ≠ 0 ist, die Form weder Spiegel noch Umbuchung ist (auch kein anderer Satz der Sektion 3, eine AfA alter Form) und das Zweckkonto ein Aufwands-
  oder Anlagekonto (`datev_keys.is_expense_or_asset_number`) – genau die Sätze, die die Regel „Aufwand oder Anlage mit Steuer“ der Zuordnung oben auf Kz 66 oder einen der drei Gründe der Vorsteuer verteilt. Nur er zählt nach seinem Vorsteuer-Datum; ein Betrag oder eine Steuer, die nicht lesbar ist, bleibt
  `unreadable`. Ein solcher Satz zählt im Zeitraum von M (Kz 66 oder einer der Gründe `tax_without_rate`, `input_other_rate`, `rate_tax_mismatch`) und liest ihn die Seite für einen
  anderen Zeitraum, steht er dort unter `input_other_period` („Vorsteuer mit Vorsteuer-Datum in einem anderen Zeitraum (steht dort)“) – nie in Kz 66.
  Die Fälle (P = Zeitraum; Quelle: EÜR, (a), (b) oder (e); A und B sind die Werte der Abstimmung; „Hinweis“ zählt der Hinweis der Seite, wenn das Datum nicht gesetzt ist):
  - Kind einer Bankbewegung, Bankbewegung und Datum des Satzes in P: M in P → EÜR, Kz 66 (oder Grund); M außerhalb (gesetzt oder Beleg) → EÜR, `input_other_period`, B.
  - Kind, Bankbewegung in P, Datum des Satzes außerhalb: M = Datum des Satzes (außerhalb) → (a), `input_other_period`; M in P (gesetzt oder Beleg) → (a), Kz 66, A.
  - Kind, Bankbewegung außerhalb, Datum des Satzes in P: M = Datum des Satzes → EÜR, Kz 66, Hinweis; M außerhalb → EÜR, `input_other_period`, B.
  - Kind, beide Daten außerhalb, M in P → (e), Kz 66, A, Hinweis.
  - Kasse (ein eigenständiger Satz, den die EÜR in Sektion 2 oder 2b liest), Datum in P: M in P → EÜR, Kz 66; M außerhalb → EÜR, `input_other_period`, B. Datum außerhalb, M in P → (e), Kz 66, A, Hinweis.
  - Eigenständig ohne Kasse → (b), `no_bank`, M ohne Wirkung.
  Die EÜR liest ein Kind einer Bankbewegung nach dem EIGENEN Datum des Satzes; „in der EÜR hier“ heißt deshalb für A und B: gelesen über die EÜR (Quelle `euer`), nicht „bezahlt“. Die Kasse sind die Konten, die die EÜR als Kassen
  liest, ohne Kontofilter dazu das Verrechnungskonto 1460 (`_euer_cash_scope`). Zusätzlich gelesen (e) wird nur ein Kind einer Bankbewegung auf einem eigenen Konto oder ein eigenständiger
  Satz auf einer Kasse, der Vorsteuer trägt und dessen M im Zeitraum liegt; Sätze mit Status `resolved` und ohne Steuer zählen nie. Die Kandidaten (Sätze mit Datum, Datum der Bankbewegung, gesetztem Datum oder
  Belegdatum im Zeitraum) wählt EINE Abfrage (CTE `cand`); die Belegdaten je Satz und je Bankbewegung kommen in EINER Abfrage, `BookingTaxDates` wird ganz gelesen
  (`input_tax_dates.read_input_tax_dates`, streng: nur ein ISO-Datum gilt), ein Datum, das kein Text oder kein UTF-8 ist, gilt als kein Datum.
- **Rundung:** nur ganze Zahlen (Minor Units), nie `float`. Die Bemessungsgrundlage steht genau und in vollen Euro ohne Cent (`BASE_ROUNDING`, EINE Stelle: zur Null hin, die Richtung ist
  nicht belegt – `docs/fachfragen.md`; aus der Summe je Kennzahl, nie je Konto). Der Vordruck rechnet die Steuer zu 81 und 86 selbst aus den vollen Euro × Satz (eine eigene Kennzahl hat
  die Steuerspalte dort nicht): Die Zeile der Kennzahl zeigt diese Steuer (`Figure.form_tax`, EINE Stelle: `tax_on_whole_euros` mit den ganzen Prozentzahlen `FORM_RATES`; ganzzahlig und ohne
  Rundung, volle Euro × 19 bzw. 7 % sind immer ein ganzer Cent-Betrag – geht die Division nicht auf, ist es ein Fehler, nie ein gerundeter Wert), die Zeile `LABEL_VAT_TOTAL` ihre Summe
  (`form_vat_total`) und **Kz 83 ist `form_vat_total` − Kz 66** (`prepayment`). Direkt darunter stehen immer, auch bei 0,00, die gebuchte Umsatzsteuer (`vat_total`, Summe der `Figure.tax`)
  und die Rundungsdifferenz (`rounding_difference` = gebucht − Formular); die Konten darunter zeigen die gebuchte Steuer. Kz 66 steht wie gebucht, auf den Cent (`form_tax` = `tax`). Die
  Abstimmung und die Invarianten rechnen mit der gebuchten Steuer (`Figure.tax`). Seite und PDF zeigen dieselben Zeilen in derselben Reihenfolge.
- **Abstimmung:** die GEBUCHTE Steuer der Kennzahlen (`vat_total` − Kz 66, nicht die Steuer des Vordrucks, `recon_page`) gegen `EuerTotals.vat_minor + input_tax_minor` (Umsatzsteuer und Vorsteuer laut EÜR im selben Zeitraum, Rohvorzeichen,
  `recon_euer`) mit der Abweichung (`RECON_COLUMNS`: die gebuchte Steuer „Gebuchte Steuer der Kennzahlen (81 + 86 − 66)“, `LABEL_INPUT_SHIFT_IN`, `LABEL_INPUT_SHIFT_OUT`, die EÜR, die Abweichung). Die EÜR zählt die Vorsteuer mit der Zahlung, die Seite nach
  dem Vorsteuer-Datum; den Unterschied gleichen zwei Werte aus: **A** (`input_shift_in`, „Vorsteuer hier gezählt, in der EÜR in einem anderen Zeitraum“) = die Vorsteuer, die tatsächlich in Kz 66 steht (positiv, eine Ausgabe ist positiv), von Sätzen mit einer anderen Quelle als der EÜR; **B**
  (`input_shift_out`, „Vorsteuer in der EÜR hier, gezählt in einem anderen Zeitraum“) = −Steuer der Sätze unter `input_other_period` mit Quelle EÜR, die ohne die Regel des Vorsteuer-Datums in Kz 66 stünden (`_classify` ergibt Kz 66, also 19, 16, 7 und 5 %) – nur
  dann zählt der Satz in einem anderen Zeitraum in Kz 66. Ein Satz, der in seinem Zählzeitraum unter einem Grund der Vorsteuer steht (`input_other_rate`, `tax_without_rate`, `rate_tax_mismatch`), ist weder in A noch in B: Die EÜR hat ihn im Zahlungszeitraum, keine
  Kennzahl hat ihn – er bleibt dort eine Abweichung (`test_input_tax_that_never_counts_in_kz_66_stays_a_deviation_where_the_euer_has_it`: 120,00 € mit 20,00 € zu 20 %, bezahlt am 10.3., gesetzt auf den 20.4. – März B = 0 und Abweichung 20,00 €, April
  `input_other_rate`). `recon_difference` = `recon_page` + A − B − `recon_euer` (Beispiel von Hand: 19,00 € Vorsteuer im Dezember gezählt, im Januar
  bezahlt – Dezember: A = 19,00 €, Januar: B = 19,00 €, beide Monate Abweichung 0,00 €; `test_input_tax_counted_in_december_and_paid_in_january_stands_once_and_both_reconciliations_close`). Sie geht auf, wenn nichts unter „Nicht zugeordnet“ steht; ein Posten dort, den die
  EÜR mit seiner Steuer liest, zeigt sich als Abweichung (so auch ein Satz mit anderem Datum als seine Bankbewegung, der keine Vorsteuer trägt – `other_date`; Vorsteuer, die mit einem anderen Vorsteuer-Datum in Kz 66 zählt, gleichen A und B aus); eine eigenständige Umbuchung Anlage ↔ Erfolgskonto mit Steuer nicht – ihre Steuer kennt die EÜR nicht. 6884–6892 trennt sie nicht: Die EÜR führt die Steuer als Vorsteuer (positiv), die Seite als Kz 81 – dieselbe Summe, andere Einordnung. Ein
  Satz, dessen Betrag, Steuerbetrag oder Steuersatz Text ist, bräche `_euer_totals` ab (wie `get_euer_data`): `get_ustva` lässt ihn in der Gegenrechnung aus; bei Text als Betrag
  oder Steuerbetrag steht er unter `unreadable`, ein Text als Steuersatz zählt wie ein Satz ohne Steuersatz (`tax_without_rate`, ohne Steuerbetrag `zero_rate`) – nie eine Ausnahme.
  Ist die Umsatzsteuer oder Vorsteuer der EÜR keine ganze Zahl (eine Kommazahl als Steuerbetrag im Bestand), bleiben `recon_euer` und `recon_difference` `None`, Seite und PDF
  zeigen dort „–“: nichts wird abgeschnitten.
- **Invarianten (Pflicht-Tests, `tests/test_ustva.py`) – nicht lockern:** in der SuSa-Welt, in `random_books` (Seeds 1–5) und im Demobestand, für jeden Monat und jedes Quartal: Zahl,
  Netto (die Basis von Kz 66 als −Netto) und Steuer der Kennzahlen, der Gründe (auch `unreadable`) und von `neutral` ergeben genau die der gelesenen Sätze; `neutral` trägt nie
  Steuer; die Zahl der gelesenen Sätze (EÜR + (a) + (b) + (e)) stimmt mit eigener SQL überein (die Gegenzählung der Sätze von (e) in `input_date_entries_by_sql` baut den Filter der App
  nicht nach); `recon_difference` = `recon_page` + A − B − `recon_euer`, B ohne Sätze unter `input_other_period` und A ohne Sätze in Kz 66 sind 0, der Hinweis zählt höchstens die Sätze mit
  Vorsteuer in Kz 66 und den Gründen der Vorsteuer; B zählt nur Sätze, die ohne die Regel des Vorsteuer-Datums in Kz 66 stünden, A nur Sätze, die darin stehen. Die Gegenzählung in `input_date_entries_by_sql` kennt die
  Grenze von 366 Tagen, die Jahre 1900 bis 2200, die Ebene der Belege (der Satz, sonst seine Bankbewegung) und die Regel, dass jeder Beleg der Ebene lesbar sein muss (`test_the_input_tax_counts_in_the_month_the_receipt_level_gives_and_the_sql_count_agrees`; Belege 365, 366 und 367 Tage vor der Zahlung: `test_receipts_365_366_and_367_days_before_the_payment_count_the_input_tax_once_and_every_month_and_quarter_closes`). Die SuSa-Welt, die Zufallsbestände und der Demobestand lesen keinen Satz zusätzlich (Belege vom Tag der Zahlung, keine gesetzten Daten):
  A und B sind dort 0. Eine kleine Welt mit jeder Zeile der Tabelle (`input_date_world`): Die Abstimmung geht in jedem Monat und Quartal auf, jeder Satz mit Vorsteuer steht über das Jahr genau
  einmal in Kz 66. Feste Werte der SuSa-Welt (1. Quartal 2026: 81 = 400,00 €/76,00 €, 86 = 100,00 €/7,00 €, 66 = 21,57 €, 83 = 61,43 €, Abweichung 0,00 €) sind der Maßstab. `get_euer_data` ist durch das Herausziehen von `_euer_entries`/`_euer_totals` unverändert (SHA-256-Schnappschüsse –
  Code ändern, nie den Schnappschuss).
- **Weitere Proben** (`tests/test_ustva.py`, dieselben Bestände und Zeiträume): Jeder gelesene Satz trägt Betrag, Steuerbetrag und Steuersatz seiner Buchung (die Invarianten zählen nur, was gelesen ist); jede Form mit
  jedem Kontenpaar und Steuer steht in einer Kennzahl oder unter einem Grund – nur die Forderung einer Rechnung nicht (`test_no_entry_with_tax_disappears_whatever_its_accounts_and_its_form`). Die Gegenzählung in SQL zählt über die Kontonummern und baut den Filter der eigenständigen Sätze nicht nach; unter `rate_tax_mismatch`,
  `input_other_rate` und `tax_account` steht nichts (die Bestände entstehen über Wege der App); Zahl und Summe der unstimmigen Bankbewegungen sind die von `find_unbalanced_splits` über
  denselben Zeitraum; `form_tax` von 81 und 86 ist genau `base_whole` × 19 bzw. 7 % (ein ganzer Cent-Betrag), Kz 83 = `form_vat_total` − Kz 66, und `|vat_total − form_vat_total|` bleibt unter
  0,26 € plus 0,02 € je Satz in 81 und 86 (die Basis weicht je Satz um weniger als einen vollen Euro ab, dazu die Toleranz der Zuordnung).
- **Seite:** vorhandene Klassen (`bwaTable`, `reportTable`, `group-row`, `child-row` …); Konten aufklappbar; die gebuchte Umsatzsteuer und die
  Rundungsdifferenz (`LABEL_VAT_BOOKED`, `LABEL_ROUNDING_DIFFERENCE`) sind zwei einfache Zeilen direkt unter der Summe (ohne Klasse, weder aufklappbar noch versteckt); die Auswahl „Anmeldezeitraum“ steht im
  Inhalt (GET-Formular mit `from`/`to`), nie in der Menüzeile. Unter „Nicht zugeordnet“ stehen hinter den Gründen die Zeilen der Bankbewegungen ohne Satz und der Bankbewegungen, deren Buchungssätze nicht den Betrag ergeben (Zahl und
  Netto bzw. Summe der Reste, ohne Steuer, nicht in der Summe). Hinweise: Zeitraum noch nicht abgelaufen (Ende nach heute), Posten unter „Nicht zugeordnet“, Bankbewegungen
  ohne Satz oder unstimmige Bankbewegungen (derselbe feste Satz), Kleinunternehmer (nur bei 4184), Vorsteuer, die hier zählt, deren Vorsteuer-Datum nicht gesetzt ist und deren Zahlung in einem
  anderen Zeitraum liegt (`warnColor`, `USTVA_INPUT_SHIFT_TEXT` mit Zahl und Vorsteuer: `input_hint_count`, `input_hint_tax`; ohne eigenständige Sätze und Erlöse) und Vorsteuer, die in diesem Zeitraum gebucht oder bezahlt ist, aber nach ihrem Vorsteuer-Datum in einem anderen zählt (`warnColor`, `USTVA_INPUT_ELSEWHERE_TEXT`: Zahl und Vorsteuer der Gruppe `input_other_period`, `input_elsewhere` – eine Ausgabe positiv; „Ist dieser Zeitraum schon abgegeben, bitte prüfen, ob die Vorsteuer dort enthalten ist.“). Der Link „Vorsteuer-Datum prüfen“ auf
  `/ustva/input-tax?year=…&month=…&art=…` (`INPUT_TAX_PATH`, `input_tax_address`: jeder Wert kodiert, im Attribut maskiert) steht immer neben dem Knopf zum PDF und in jedem der beiden Hinweise; die Seite selbst bleibt rein lesend. Die Abstimmung hat fünf Spalten. Die
  Routen stehen in keiner der Mengen `_ACTION_PATHS`, `_GENERATE_PATHS`, `_JSON_PATHS`, `_POST_ONLY_JSON_PATHS`, `_SEARCH_PATHS`, `_UPLOAD_PATHS`, `_LOCK_FREE_ROUTES`.
  PDF: A4 hoch, nichts auf der Platte; die beiden Zeilen unter der Summe sind Zeilen der Art `figure` (nicht fett, nicht grau) im Block der Kennzahlen 81 und 86; die Abstimmung hat fünf Zeilen, die Hinweise zur Vorsteuer stehen (grau, nach dem Text zum Datum) nur bei
  `input_hint_count` > 0 bzw. wenn `input_elsewhere` Sätze nennt; ein Grund mit langer Bezeichnung wird umbrochen (die Anzahl am Ende bleibt), ein Kontoname gekürzt.
- **Seite für das Vorsteuer-Datum** (`server/pages_input_tax.py`, `Database.get_input_tax_review`, `GET /ustva/input-tax`; gesetzt wird nur über `POST /ustva/input-tax/set`, `handlers.handle_input_tax_date_set`): der EINE Ort, an dem das
  Vorsteuer-Datum gepflegt wird – Buchungsmasken, Bank-Editor, Import, DATEV-Export, EÜR, BWA, Summen- und Saldenliste, Dashboard und Liquidität kennen es nicht, und die Seite `/ustva` bleibt rein lesend (ein GET, der nichts schreibt).
  Kein eigener Menüpunkt: erreichbar über den Link der Voranmeldung (`INPUT_TAX_PATH`); im Menü steht dieselbe Markierung wie bei der Voranmeldung (`Header1('bwa')`, `reports_submenu('ustva')`), die dritte Menüzeile bleibt leer.
  - **Adresse:** Der Zeitraum steht ausdrücklich in der Adresse (`read_input_tax_query`: `year`, `month`, `art` wie beim PDF der Voranmeldung, streng gelesen – ein doppelter oder ungültiger Wert ist 400 „Ungültiger Zeitraum.“, nichts getauscht –, dazu
    `alle`: fehlt es, stehen nur die Sätze zum Prüfen da; sonst muss es genau einmal und genau `1` sein). Die Seite liest und setzt das Cookie des gemeinsamen Zeitraums nicht. Nur bei Ist-Versteuerung (sonst der feste Satz der Voranmeldung, ohne
    Abfrage); oben ein fester Erklärtext (`INPUT_TAX_INTRO`: was das Vorsteuer-Datum ist und welches Datum gilt, dass die EÜR bei der Zahlung bleibt, dass bei einer Zahlung vor der Leistung – einer Anzahlung – das Datum zu setzen ist und dass ein gesetztes Datum, ein nachträglich verknüpfter oder umdatierter Beleg auch frühere Zeiträume ändert) und der Link zurück zur Voranmeldung desselben Zeitraums.
  - **Was sie listet** (`db.ustva.input_tax_entries`, `needs_review`, `build_input_tax_review`): die Sätze mit Vorsteuer, die `_ustva_read` für den Zeitraum liest – dieselben Sätze mit demselben Datum und derselben Herkunft wie die Voranmeldung –, nicht der
    eigenständige Satz ohne Kasse (`no_bank`: sein Datum bliebe ohne Wirkung). Standard: nur die zu prüfenden – Zahlung und Vorsteuer-Datum liegen in verschiedenen Anmeldezeiträumen (der Art der Seite: Monat oder Quartal), das Datum ist gesetzt, oder ein
    vorhandenes Belegdatum galt nicht (einer der fünf Gründe der Regel des Vorsteuer-Datums, von `DOCUMENT_UNREADABLE` bis `DOCUMENT_TOO_OLD`); mit `alle=1` alle. Je Zeile: Zahlung, Datum des Satzes, Buchungstext und Beleg-Nr. (auf 60 Zeichen gekürzt, in EINER Abfrage für die gezeigten Sätze), Konto, Betrag und Steuer wie gebucht, die Belegdaten (ein Beleg ohne lesbares Datum steht als „nicht lesbar“), das maßgebliche Datum mit
    Herkunft (`gesetzt` / `Belegdatum` / `Datum des Satzes`), der Anmeldezeitraum, in dem der Satz zählt, ein Vermerk („Belegdatum nicht lesbar – nicht übernommen“, „Belegdatum nach der Zahlung – nicht übernommen“, „Belege mit verschiedenen Daten – nicht übernommen“, „Belegdatum mehr als ein Jahr vor der Zahlung – nicht übernommen“,
    „Zahlungsdatum nicht lesbar – Belegdatum nicht übernommen“; steht der Satz unter „Nicht zugeordnet“, dessen Grund), ein Datumsfeld mit „Speichern“ und, wo ein Datum gesetzt ist, „Zurücksetzen“. Ein Satz, dessen gesetztes Datum nicht im Zeitraum liegt und den der Zeitraum auch sonst nicht liest, steht dort nicht: Er steht im Zeitraum seiner
    Zahlung (unter `input_other_period`) und in dem seines Datums (Kz 66) – in beiden listet ihn die Seite. Der Hinweis der Voranmeldung (`input_hint_*`) zählt nur Sätze, die in der Standardansicht stehen.
  - **Abschnitt „Gesetztes Datum, das derzeit nicht wirkt“** (`Database._set_date_rows`, `db.ustva.idle_reason`, `set_date_row`): ein gesetztes Datum ist nie unsichtbar. Der Abschnitt nennt über alle Zeiträume jede Zeile von
    `BookingTaxDates`, deren Datum die Voranmeldung in keinem Zeitraum anwendet – alles, was `_ustva_read` in keinem Zeitraum als Satz mit Vorsteuer in Kz 66 oder einem Grund der Vorsteuer mit diesem Datum liefert –, mit dem Grund (Spalte „Grund“;
    in dieser Reihenfolge geprüft): eine Bankbewegung statt eines Buchungssatzes (`IDLE_NOT_AN_ENTRY`; nur über die SQL-Konsole möglich, ohne Knopf – `set_input_tax_date` setzt dort nichts zurück), der Satz trägt keine Vorsteuer (`IDLE_NOT_INPUT_TAX`:
    ohne Steuer, Erlös-, Privat- oder anderes Konto, Umbuchung, Spiegel, Betrag nicht lesbar), er ist `resolved` (`IDLE_RESOLVED`), er hängt an einer Bankbewegung ohne eigenes Zahlungskonto (`IDLE_PARENT_WITHOUT_ACCOUNT`) oder steht eigenständig ohne
    Bankbewegung und ohne Kasse da (`IDLE_STANDALONE`, etwa ein vom Bank-Editor abgehängter Satz: Die Voranmeldung nennt ihn `no_bank`). Ob sie den Satz nach dem Datum liest, entscheidet `reporting._read_for_input_date` – dieselbe Stelle wie die Ergänzung (e) von
    `_ustva_read`; `tests/test_input_tax_review.py` prüft den Abschnitt gegen eine eigene Probe über `_ustva_read` (`effective_set_dates`). Wird der Satz einer Bankbewegung oder Kasse zugeordnet oder so geändert, dass er Vorsteuer trägt, wirkt das Datum von selbst.
    „Zurücksetzen“ entfernt es; höchstens `SET_ROWS_MAX` = 200 Sätze (nach dem Datum des Satzes), der Rest als „und n weitere“.
  - **Schreiben:** nur `POST /ustva/input-tax/set` (JSON `{"bookingId", "date": "JJJJ-MM-TT" | null}`, `null` setzt zurück; Regeln der Route: `sicherheit.md`): `Database.set_input_tax_date` in EINER Transaktion, 400 bei einem ungültigen Datum, 404 ohne Satz, 409 an einer
    Bankbewegung, sonst ein fester Satz. Die Route prüft die Besteuerungsart nicht und lässt sich im Demo-Modus benutzen (es geht keine Datei ein). Nach dem Speichern lädt die Seite neu (derselbe Zeitraum, dieselbe Ansicht).
  - **Das Datum gehört zum Satz** (`ON DELETE CASCADE`): Entfernt der Nutzer im Bank-Editor die Zeile eines Satzes, wird der Satz gelöscht und sein Datum mit ihm; ein behaltener Satz (der Editor schreibt jede vorhandene Zeile per UPDATE auf ihre ID, auch unverändert
    gespeichert) und ein abgehängter (Import, AfA-Buchung) behalten es – an den Masken ändert sich nichts.
  - Skript: nur `var`/`function` mit Präfix `ustva`, die ID des Satzes steht als `data-ustva-id` an der Zeile, Meldungen nur über `appMsg`; jeder Wert steht maskiert im HTML (`tests/test_output_sweep.py`), die Seite nennt keine Marke. Die Routen: die Seite in keiner der Mengen
    `_ACTION_PATHS`, `_GENERATE_PATHS`, `_JSON_PATHS`, `_POST_ONLY_JSON_PATHS`, `_SEARCH_PATHS`, `_UPLOAD_PATHS`, `_LOCK_FREE_ROUTES`; `/ustva/input-tax/set` in `_JSON_PATHS` und `_POST_ONLY_JSON_PATHS`.
- **Grenzen:** Das Belegdatum ist eine Näherung für den Eingang der Rechnung und kann der Tag des Uploads sein (deshalb gilt es nie nach der Zahlung und höchstens 366 Tage davor); ein später gesetztes Datum, ein später verknüpfter oder umdatierter Beleg ändert auch die Zahlen vergangener Zeiträume (die Seite liest den Stand von heute; der zweite Hinweis der Voranmeldung nennt die Vorsteuer, die ein anderer Zeitraum zählt, und die Seite für das Vorsteuer-Datum nennt solche Sätze in beiden Zeiträumen); eine Anzahlung erkennt die Seite nicht – bei einer Zahlung vor der Leistung gilt ohne gesetztes Datum das Datum des Belegs oder des Satzes, der Tag, an dem Rechnung und Zahlung vorliegen, ist dann zu setzen (der Erklärtext der Seite sagt es); die Regel ab 2028 (Rechnungen von Ist-Versteuerern zählen mit der Zahlung) ist nicht abgebildet
  (`docs/fachfragen.md`); Kz 66 nur für 19, 16, 7 und 5 % (jeder andere Satz, z. B.
  eine ausländische Steuer, steht unter `input_other_rate`) – ob eine Rechnung zu 16 oder 5 % aus dem Inland stammt, prüft die Seite nicht, Kz 81 und 86 nur für 19 und 7 % (16 und 5 % bei Erlösen: `other_rate`); als Steuerkonto
  zählen nur die vier der Summen- und Saldenliste (ein Konto, das ein Eintrag der Steuersätze nennt, ist keines); kein Merkmal „Kleinunternehmer“; keine
  Kennzahlen 43, 48, 87, 41, 35, 36, kein § 13b, keine innergemeinschaftlichen Vorgänge, keine Einfuhrumsatzsteuer, keine Kz 39, 65, 69; steuerfreie Umsätze stehen unter „Nicht
  zugeordnet“. Viele eigenständige, nicht abgeglichene Sätze (Importbestände) ergeben viele Posten `no_bank`.
- Tests: `tests/test_ustva.py`, `tests/test_ustva_pdf.py`, `tests/test_input_tax_review.py` (die Seite für das Vorsteuer-Datum, die zwei Routen, der Bank-Editor).
