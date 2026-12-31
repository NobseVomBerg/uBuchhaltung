# Rechnungen und Angebote: Dokumente, Steuer, Sperre, Storno, Nummern

## Dokumente (PDF + XRechnung)

- Ablage `<Datenordner>/invoices/<Jahr des Rechnungsdatums>/<Rechnungs-Nr.> <Kunde>.pdf`, XRechnung gleich mit `.xml`; Schema
  zentral in `export/invoice_files.py`.
- **Hybride E-Rechnung (ZUGFeRD/Factur-X, EN 16931):** jede neue Rechnungs-PDF ist PDF/A-3b mit eingebetteter `factur-x.xml` (CII,
  `/AFRelationship /Alternative`). Fluss: DB → `export/einvoice_model.py` (Minor Units, Aufschlüsselung als Liste) → `cii_invoice.py`
  (eingebettet), `xrechnung_invoice.py` (UBL, Download). PDF/A in `export/pdfa.py` für alle PDFs; nur Rechnungen bekommen XML.
- Schriften: Liberation Sans (OFL 1.1) aus `export/fonts/`, metrisch gleich Helvetica (Layout unverändert), als Untermenge per `fontTools`
  eingebettet, Content-Streams bleiben WinAnsi. Das sRGB-ICC für den OutputIntent erzeugt `tools/make_srgb_icc.py` (Normwerte, keine Fremdlizenz).
- Logo: Ein Bild mit Transparenz wird auf Weiß gelegt und flach als RGB eingebettet, ohne SMask (`tests/test_pdf_logo_transparency.py`). Grenzen und der Hinweis, wenn es fehlt: `sicherheit.md`, „Logos“.
- Validierung: CI-Job `einvoice` prüft `tools/make_einvoice_samples.py`-Beispiele mit Mustang (Version und SHA-256 gepinnt, nur mit
  neuer Prüfsumme ändern); das Werkzeug bricht bei Lücken ab (Prüfung und Mustang müssen übereinstimmen).
- **Leistungsdatum ist Pflicht** (§ 14 UStG): `handle_invoice_save` lehnt ohne ab (nicht bei Angeboten, versendeten Rechnungen,
  Importen). Ein Angebot trägt ein geplantes Leistungsdatum freiwillig (leer = NULL); Angebot → Rechnung übernimmt es, sonst gilt das Rechnungsdatum.
- **Leistungszeitraum** (`Invoices.ServiceDateEnd`, NULL = nur das Leistungsdatum): Beginn ist das Leistungsdatum, das Ende steht in der Spalte. Einen Zeitraum gibt es nur mit zwei ISO-Daten und
  einem Ende NACH dem Beginn – gelesen an EINER Stelle (`db.invoices.service_period`, für PDF, E-Rechnung und DATEV), geprüft beim Speichern (`normalize_service_end`: Ende vor dem Beginn oder
  kein Datum = 400 mit festem Klartext, ein Ende am Beginn wird NULL); was die Datenbank sonst enthält (SQL-Konsole), gilt als „kein Zeitraum“. Das Feld „bis:“ der Maske steht unter dem
  Leistungsdatum. PDF-Kopf in zwei Zeilen: „Leistungszeitraum:“ mit dem Beginn, darunter „bis <Ende>“, ISO wie die übrigen Kopfdaten (eine Zeile „von – bis“ passte nicht in die Wertspalte).
  E-Rechnung: CII `BillingSpecifiedPeriod` und UBL `cac:InvoicePeriod` (BG-14: Beginn BT-73, Ende BT-74) statt des Lieferdatums – BT-72 entfällt dann; ohne Zeitraum bleibt alles, wie es war.
  DATEV: Spalte 114 = das Ende (`auswertungen.md`). Stornorechnung und Ersatzrechnung übernehmen ihn (`_copied_head`), „Als neu kopieren“ füllt das Feld.
  **Im Angebot** ist er ein geplanter Wert, wie das Leistungsdatum freiwillig (leer = NULL; `handle_quote_save`: der Beginn ein Kalendertag, das Ende wie oben, ein Ende ohne Beginn lehnt mit `SERVICE_PERIOD_START_MESSAGE` ab). Die Maske
  („Leistung:“ und „bis:“ unter „gültig bis“, nie gesperrt) und der PDF-Kopf folgen der Rechnung, bei nur einem Datum steht „Leistungsdatum:“ (das PDF druckt nur einen Kalendertag). Angebot → Rechnung übernimmt Beginn und Ende, wenn das Angebot einen gültigen Beginn trägt,
  sonst gilt das Rechnungsdatum ohne Ende; ein gespeichertes Ende ohne gültigen Beginn bleibt liegen. Kein Export und keine Auswertung liest die Daten eines Angebots (`get_datev_invoice_data` nur Rechnungen).
  `tests/test_service_period.py`, `tests/test_quote_service_period.py`
- **Zahlungsart** (`Invoices.PaymentMeans`, Code nach UNTDID 4461): NULL = Überweisung (58), `'10'` bar, `'48'` Karte, `'1'` nicht festgelegt – geschrieben über `stored_payment_means` (die 58 wird NULL,
  jeder andere Wert 400), gelesen streng über `payment_means_code` (alles andere ist nicht lesbar: nichts wird still zur Überweisung). Die Überweisung steht wie immer mit Code 58 und IBAN in CII und UBL
  (ohne IBAN kein Element), jeder andere Code als der Code allein, ohne Konto; eine nicht lesbare Zahlungsart schreibt nichts. Das PDF ändert sich nicht. Auswahl in der Maske im Fuß unter der Bankverbindung.
  Lastschrift (59) gibt es nicht. `tests/test_payment_means.py`
- Kopfblock im PDF folgt der Maske (`tests/test_pdf_header_block.py`); was fehlt, bekommt keine Zeile.
- **Fuß:** Anschrift | Kontakt | Bank (`pdf_document.draw_footer_columns`). Kontakt und Bank sind Paare (Bezeichnung, Wert): Die Bezeichnungen
  stehen am Anfang der Spalte, die Werte bündig untereinander, ein Leerzeichen hinter der breitesten Bezeichnung (Entscheidung des Owners; die
  Golden-Dateien der PDF tragen diesen Stand). Die Kontaktspalte beginnt bei x = 195 (Platz für lange E-Mail-Adressen) und rückt hinter die
  breiteste Zeile der Anschrift, wenn diese mehr braucht – höchstens bis 235, wo sie bis 2.14.x stand (`footer_columns_x`); die Bank bei 410. Die
  Kontaktspalte nennt Telefon und E-Mail, darunter die Webseite (`Web:`), dann USt-IdNr. bzw. Steuer-Nr.
  - **Die Webseite ist Teil der Momentaufnahme des Absenders** (`Invoices.SellerWebsite`, `LOCKED_DERIVED` wie `SellerEmail`): übernommen beim
    Speichern aus dem Kontakt der eigenen Firma, bei Sperre nie neu geholt – auch nicht beim Berichtigen, das das Dokument neu erzeugt. Angebot,
    Umwandlung und Storno tragen sie weiter. Ohne Webseite (NULL, leer, nur Leerraum) keine Zeile; die E-Rechnung hat kein Feld dafür.
  - Eine Webadresse, die nicht bis zur Bankspalte passt, verliert `https://`/`http://` und Schrägstriche am Ende, reicht das nicht, wird sie mit
    „…“ gekürzt (`shorten_link`) – sie läuft nie in die Bankverbindung. Die Vorschau der Maske zeigt die Webseite des Kontakts unter der E-Mail.
    `tests/test_contact_website.py`
- **Rechnung und Angebot drucken gleich**, was sie gemeinsam haben: Kopf und Fuß (`pdf_document.letterhead`), Positionen und Summenblock
  (`draw_positions`); beide Masken rechnen Summen und Positionen über `handlers._document_totals`.
- **PDF-Satz** (`export/pdf_document.py`; Breiten und Umbruch für alle PDF in `export/pdf_text.py`): Kein Feld läuft in ein anderes, aus der Seite oder in den Fuß, so lang
  es ist – es wird erst kleiner, bricht dann um und endet zuletzt mit „…“ (`fitted_lines`), eine Zahl wird nur kleiner (`fitted_size`). Gewöhnliche Belege bleiben Byte für
  Byte gleich (Golden-Dateien). `tests/test_document_layout.py`
  - **Positionen:** Was auf eine Seite passt, bleibt zusammen; eine längere beginnt, wo sie an der Reihe ist (mit mindestens vier Zeilen), und läuft Zeile für Zeile weiter. Die
    Kopfzeile der Tabelle steht nie allein. Menge und Einzelpreis nennen mindestens zwei Nachkommastellen und jede weitere, mit der gerechnet wird (bis sechs, bis vier).
    Mehr als sechs hat die Menge nur, wo „Menge × Einzelpreis“ sonst nicht die Summe der Position ergäbe (ein Drittel von 30.000 €); PDF und E-Rechnung nennen dieselbe (`einvoice_model.shown_quantity`).
  - **Fließtext** (Angebot, Zahlungshinweis) hat die Zeilen des Editors: Jede Grenze eines Absatzes beendet eine Zeile, denn der Browser legt nach Enter nur die neue in ein
    `<div>`. Auszeichnung gilt über Zeilen hinweg, Listen sind Punkte oder Nummern. `tests/test_document_text.py`
  - **Zeichen:** Was WinAnsi nicht hat („Łukasz“), setzt eine zweite Kodierung derselben Schrift (`pdf_core._encode_page`, `/F1U`; Beispiel `zugferd-zeichen.pdf`). Was die
    Schrift nicht kennt, steht als „?“ da und wird gemeldet (`invoice_files.missing_text`: `hints` der Rechnung, `warning` des Angebots). Ein Akzent ohne fertigen Buchstaben („x̄“) steht über oder
    unter seinem Zeichen wie bei den fertigen der Schrift (`pdf_text.accent_shifts`); wer den Text herausliest, bekommt beide zusammen (`ActualText`).
- **Dateiname** `<Nummer> <Kunde>` (`invoice_file_stem`): höchstens `STEM_BYTES` (120) Bytes, davon die Nummer 60; ein sehr langer Kundenname wird gekürzt, nie mitten in einem Zeichen
  – sonst scheiterten Versenden, Berichtigen und Zurückholen am Dateisystem. Eine Datei, die noch ungekürzt heißt, bleibt das Dokument des Belegs (`_stored_by_name`), bis ein neues entsteht (`drop_former_files`).
- **Der Name allein sagt nie, wem eine Datei gehört** (`_own_file`): Nach dem Zurückspielen einer älteren Sicherung liegen die Dokumente späterer Rechnungen noch da, und die nächste an denselben Kunden bekommt dieselbe Nummer. Ohne gespeicherten
  Pfad hat ein Beleg darum kein Dokument; was die Datenbank nicht zuordnet, wird weder gezeigt noch überschrieben, verschoben oder gelöscht (das neue bekommt `(ID n)`). Zeigt der gespeicherte Pfad aus dem Dokumentordner hinaus (der Datenordner ist
  umgezogen), gilt die Datei im selben Jahresordner unter demselben Namen, erst danach die am Namensschema, wenn nicht auch die eines anderen Belegs so heißen kann (`_file_elsewhere`, `_may_be_anothers`); stimmt er und fehlt nur die Datei, gilt keine andere. Ohne Pfad zählt der Name allein bei einer versendeten Rechnung,
  die nicht die App versendet hat (`SentAt` leer: Import; `_file_of_old_stock`), nie bei einem Angebot. Nicht lockern. `tests/test_former_document.py`
- **Dateinamen-Kollision:** gibt es die Datei am Zielpfad schon und ist sie nicht die eigene, bekommt der Name `(ID n)` (`invoice_file_path(…, db)`, für Rechnung und Angebot);
  der Rückfall über das Schema nimmt nie die Datei eines anderen Belegs. **Das Dokument zeigt nie den Stand der Zahlungen** (`prepaid` = 0).
- **Geschrieben wird nie auf ein vorhandenes Dokument** (`write_document`: Teildatei daneben, dann `os.replace`): Scheitert das Schreiben, bleibt das bisherige, wie es war –
  eine halbe Datei gälte als Dokument der Rechnung und ginge an den Kunden. `tests/test_document_files.py`
- **Erzeugt** wird nur über „PDF + E-Rechnung“ und automatisch beim Wechsel Entwurf/abgeschlossen → versendet. Versendete und
  stornierte Rechnungen (`db.invoice_lock.FROZEN_STATUSES`) werden nicht neu erzeugt (`overwrite_sent` nur beim Eintritt in
  „versendet“); fehlt das PDF, darf es erzeugt werden (ein abgelegtes XML bleibt dabei, wie es ist) – liegt es da, lädt der Knopf es ohne Rückfrage herunter. Versendet ↔ überfällig erzeugt nichts.
- **Veraltete Dateien gehen beim Speichern:** Hat sich an einer Rechnung, die sich noch bearbeiten lässt, etwas geändert, das im Dokument steht (jede Spalte
  außer Status, Pfaden und Zeitstempeln, jede Position), entfernt das Speichern PDF und XRechnung (`export/invoice_files.drop_outdated_documents`, nach dem
  Commit; ein Fehler dabei steht im Server-Log und kippt das Speichern nicht) und sagt es (`DOCUMENT_REMOVED`). Unverändert gespeichert bleiben sie. Ein
  Angebot behält seine Datei dabei immer, mit Hinweis (`DOCUMENT_OUTDATED`): Sie kann beim Kunden sein, Fassungen gibt es dort nicht, und sein PDF-Knopf erzeugt
  immer neu (heißt es inzwischen anders, geht dabei die frühere Datei; was in einem früheren Jahr entstand, bleibt). Erzeugen und Entfernen laufen nacheinander (`one_at_a_time`), eine Datei, deren Name zu zwei Rechnungen passt, bleibt liegen.
  `tests/test_outdated_documents.py`
- **Download** liefert immer die abgelegte Datei (`/invoice/pdf_download`, `/invoice/xml_download`), nie eine frisch erzeugte; fehlt
  sie: 404. Fassungen: `GET /invoice/version_download?id=&file=&year=` (lesend): `file` reiner Dateiname, nur `.pdf`/`.xml` in
  `Fassungen/<id>` genau dieser Rechnung (`path_in_documents`), `year` nur ASCII-Ziffern; alles andere 404. Browser: `appDownload()`.
- **Angebote:** `/quote/pdf_download` nur die abgelegte PDF (`quotes/<Jahr>/…`), sonst 404. Erzeugen nur per POST
  (`/invoice/pdf_generate`, `/quote/pdf_generate`; GET 405; die Antwort nennt nur den Dateinamen). `/worktime/pdf` schreibt nichts auf die Platte (`store=False`).
- **Belegtyp:** Rechnungen und Angebote teilen `Invoices`; jede Route prüft den Typ (`Database.get_document`,
  `invoices.document_type`, beim Schreiben `… AND DocumentType = …`); die ID der anderen Art ergibt 404 und ändert nichts.
- **Gespeicherte Dokumentpfade** (`PDFPath`/`XMLPath`) gelten nur im Dokumentordner des Benutzers (`invoices`/`quotes`;
  `path_in_documents`, `realpath`). Jede Stelle, die einen solchen Pfad öffnet oder löscht (Download, E-Mail-Anhang,
  `drop_stale_file`), geht über `stored_invoice_path`. Pfad außerhalb = nicht vorhanden, nur im Server-Log.

## Maske, Dokument und Datenbank zeigen denselben Stand

Was die Maske zeigt, ist gespeichert – oder sie sagt es, und nichts geht mit dem alten Stand hinaus. `tests/test_document_mask_saved.py`

- **Ungespeicherte Änderungen** (`docRemember` in `static/js/documents.js`, für Rechnung und Angebot): PDF erzeugen, Herunterladen, Status setzen, Kopieren, Umwandeln
  und Stornieren fragen zuerst `docBlocked` – weicht ein Feld vom geladenen Stand ab, kommt eine Meldung und keine Anfrage. Ein neuer Knopf, der den gespeicherten
  Beleg ausgibt oder weiterverarbeitet, fragt ebenso – ein Symbol der Liste für den Beleg in der Maske (`docOpenBlocked`). Verglichen wird, was in den Feldern
  steht (Zahlen als Zahl); was ein Browser beim Neuladen wieder einsetzt, zählt als Änderung (`docRefilled`).
- **Gespeichert ist, was beim Absenden dastand** (`docSaved`): Was jemand tippt, während der Server speichert, gilt als ungespeichert, und die Seite lädt dann nicht neu
  (`docDone`). Nach dem Speichern kennt die Maske Nummer, ID, Fassung und ein entferntes Dokument (`documentRemoved`) – ein zweites Speichern ändert denselben Beleg.
- **Felder haben Namen** (`docNames`, die Zeilen fortlaufend): Nach „Zurück“ setzt der Browser frühere Eingaben nach dem Namen wieder ein. Kein Name steht zweimal, versteckte
  Felder (ID, Fassung) haben keinen. Danach leitet die Seite Summen, Anschrift und Hinweise neu ab (`pageshow`, `docRefresh`).
- **Status eines Angebots:** Speichern ändert ihn nie, auch wenn die Maske einen älteren mitschickt; das tun nur „Status setzen“ und die Umwandlung.
- **Stammdaten von heute:** Ein Beleg, der sich noch bearbeiten lässt, zeigt die heutigen Angaben von Firma, Kunde und Bankkonto, das Dokument nimmt die gespeicherte
  Momentaufnahme. Weichen sie ab (`outdated_parts`; dazu Leitweg-ID, fehlendes Leistungsdatum, fehlende Fälligkeit und ein Kontakt oder Konto, das in der
  Auswahl nicht mehr steht), nennt eine Zeile, was noch nicht gespeichert
  ist; PDF, Herunterladen und „Versendet“ warten auf das Speichern. Ein Angebot jenseits des Entwurfs zeigt die Zeile, wartet aber nicht. Was die Momentaufnahme trägt, steht an
  einer Stelle (`seller_snapshot`, `buyer_snapshot`, `bank_snapshot` in `db/invoice_lock.py`); Speichern und Vergleich lesen dieselbe. Die Anschrift des Kunden setzt für die
  Vorschau und das PDF dieselbe Funktion zusammen (`buyer_lines`).
- **Person in einer Firma:** Gehört der Kunde zu einer Firma, geht der Beleg an sie. Er nennt ihren Namen, darunter „z. Hd.“ die Person mit Titel, Vor- und Nachname
  (`contacts.attention`; ohne Anrede; nicht, wenn die Firma heißt wie die Person). Die Zeile steht in `BuyerName`, in der E-Rechnung ist die Person die Kontaktstelle des Käufers (BT-56).
  - Ist die Firma verknüpft, sind auch Anschrift, Nummer und Leitweg-ID ihre. Nur wenn sie keine Anschrift hat (weder Straße noch PLZ noch Ort), gilt die der Person
    (`contacts.document_address`) – nie eine Mischung aus beiden. Die E-Mail für die E-Rechnung ist die der Person, ohne eine die der Firma, an die der Beleg geht (`contacts.document_email`).
  - Steht die Firma nur als Text im Kontakt, bleibt es bei Anschrift und Nummer der Person.
  - Name und Anschrift des Absenders folgen derselben Regel, ohne „z. Hd.“.
  - Welche **Zusatzzeile** der Beleg vom Kontakt bekommt, sagt die Anschrift (`contacts.address_line`): bei der der Firma deren Zeile, sonst die des Kontakts selbst. Passt auf einem
    Beleg mit „z. Hd.“ keine von beiden (Umzug, andere Firma), steht keine da.
  - Ein „z. Hd.“, das jemand von Hand in die Zusatzzeile geschrieben hat, steht auf Belegen an die Firma selbst wie eingetragen. Ist eine Person gewählt, tritt sie an seine Stelle, und
    alles dahinter fällt mit weg. `tests/test_person_of_a_company.py`
- **Ein geänderter Kontakt ändert die Anschrift keines Belegs – auch nicht die Zusatzzeile** („z.Hd. …“, „Gebäude B“). Käufer und Absender tragen sie auf dem Beleg wie Straße und Ort
  (`Invoices.BuyerAddressLine`, `SellerAddressLine`; leer = keine): Die berichtigte Fassung und die Stornorechnung nennen, wen die Rechnung nannte, ein Entwurf meldet, dass die neue noch
  nicht gespeichert ist. Die Zeile einer versendeten Rechnung ändert nur eine Berichtigung der Anschrift, mit Eintrag im Protokoll.
  - PDF und E-Rechnung nennen dieselbe Zeile, beide über `invoice_lock.buyer_line` und `seller_line`. In der E-Rechnung ist sie die zweite Zeile der Anschrift, auch wenn die Straße fehlt
    (BT-51 beim Käufer, BT-36 beim Absender; CII `LineTwo`, UBL `cbc:AdditionalStreetName`). Gibt es keine, fehlt das Element. Ist bei NULL der Kontakt nicht lesbar, steht das in `warnings`.
  - NULL heißt „nicht gespeichert“ (Import, älterer Bestand): Gedruckt wird die Zeile des Kontakts (`invoice_lock.buyer_line`, `seller_line`). Bevor sich ein Kontakt ändert, halten seine
    Belege und die der Personen, die zu ihm gehören, sie fest (`_keep_address_lines`, in der Transaktion von `update_contact`). Jeder weitere Weg, der Anschrift, Firma oder Verknüpfung
    eines Kontakts ändert, ruft das vorher auf. Ob das versendete Dokument eine andere Zeile trägt, weiß bei NULL niemand: Die Maske sagt darum, dass sie aus dem Kontakt kommt
    (`LINE_FROM_CONTACT`). `tests/test_address_line.py`
- **Positionen:** Eine Zeile mit Preis, aber ohne Bezeichnung hält das Speichern mit Meldung an; leere Zeilen verschwinden vor dem Senden, die Nummern rücken
  sichtbar nach (`docRowsReady`). Eine mehrzeilige Bezeichnung zeigt das Feld in einer Zeile (`one_line`) und schickt sie unverändert zurück, solange niemand sie ändert
  (`data-text`, `rowText`).
- **Die Maske rechnet wie der Server** – auf den Cent, in ganzen Zahlen (`BigInt`) und mit denselben Rundungen (`rowCents`, `mixTax` in `documents.js` gegen
  `recompute_invoice_totals` und `tax_groups.group_tax`): Preis auf vier Stellen, Zeile auf vier und dann auf den Cent, Steuer ohne Eintrag der Stammdaten zweistufig, mit
  Eintrag einmal gerundet (erst ab rund 70 Billionen € zeigt sie einen Cent daneben, gespeichert ist richtig). Wer eine Seite ändert, ändert beide. Zeilen, Summen und
  Artikelsuche stehen EINMAL für Rechnung und Angebot (`documents.js`, nur `var`/`function`; neue Zeilen und Treffer entstehen mit `createElement`). Die Suche geht auch mit Pfeiltasten, Eingabe und Esc; beim bloßen Hineinklicken ist kein Treffer vorgewählt.
  `tests/test_document_rows_mask.py`
- **Fälligkeit:** Rechnungsdatum plus Zahlungsziel. Von Hand eingetragen bleibt sie stehen, und das Zahlungsziel folgt ihr; wer ein Zahlungsziel einträgt, lässt wieder rechnen.
  Liegt sie vor dem Rechnungsdatum, sagt es die Maske unter dem Zahlungshinweis und fragt vor dem Speichern; der Server nimmt sie an.
  „Heute“ ist der Tag nach der Uhr des Nutzers (`docToday`), nie der in UTC.
- **Leitweg-ID:** Hat der Kunde eine, gilt sie und ist im Entwurf nicht änderbar. Hat er keine, ist das Feld frei; die gespeicherte bleibt stehen, solange der
  Kunde derselbe ist.
- **Zahlungshinweis** (`db/payment_terms.py`, die eine Stelle für Maske, Umwandlung, PDF und E-Rechnung): NULL heißt „nicht festgelegt“ – es gilt der Standardtext mit den Tagen
  zwischen Rechnungsdatum und Fälligkeit (ohne sie 14), bei Skonto ohne Frist und ohne „ohne Abzug“. Leer heißt: kein Hinweis. Im Entwurf folgt der Standardtext Zahlungsziel und
  Skonto; einen eigenen Text ändert die Maske nie, nennt aber eine abweichende Frist und „überweisen“ bei Bar oder Karte. Eine Berichtigung druckt nach
  denselben Regeln, auch wenn die abgelegte Fassung einen anderen Hinweis oder eine andere Einheit nennt. `null` in der Anfrage ist bei einer versendeten Rechnung keine Angabe,
  der gespeicherte Hinweis bleibt; das Protokoll unterscheidet „Standardtext“ und „kein Zahlungshinweis“. Das Feld ist einfacher Text: Auszeichnung ist nur
  ein vollständiges bekanntes Tag ohne Attribute (`<b>`), jedes andere `<…>` wird gedruckt, wie die E-Rechnung es nennt (`export.richtext.text_as_richtext`).
- **Bankkonto:** Eine neue Rechnung beginnt mit dem Konto, wenn es genau eines mit IBAN gibt (`default_bank_account`, nie eine Kasse); bei mehreren rät die Maske nicht.
  Fehlt das Konto bei einer Überweisung mit zu zahlendem Betrag, nennt die Seite es, und vor „Versendet“ fragt sie nach.
- **Einheit:** leer bleibt leer, nur NULL ist „Stk.“ (`unit_display`). Der Text bleibt, wie er eingegeben ist; in die E-Rechnung geht sein Code (`export/unit_codes.py`, die eine
  Tabelle: Schreibweisen → Code → Anzeige; ein neuer Code muss in der Liste zu BR-CL-23 stehen). Die deutsche Schreibweise gilt vor dem Code („STK“ ist ein Stück). Was die
  Tabelle nicht kennt („VE“) oder was zweierlei heißt („MM“), geht als „Stück“ hinaus und wird gemeldet; durchgereicht wird ein Code nur, wenn die App ihn
  selbst anzeigt (`LABELS`, `_SAME`: Import).
- **Eine Maske, ein Beleg; ein älteres Fenster überschreibt nichts** (`oberflaeche.md`): `/invoice/save` und `/quote/save` legen je `maskId` einmal an (`handlers._document_once`: sonst 409 mit der Nummer und
  `savedId`) und vergleichen beim Ändern `loadedState` mit `Database.invoice_state` (sonst 409, nichts geschrieben). Eine versendete Rechnung prüft stattdessen ihre Fassung (`documentVersion`, „Berichtigen“).

## Steuer je Satzgruppe

- **`tax_groups.rate_groups` ist die EINE Stelle** für die Steuer je Satz (rein: nur `money`; beliebig viele Sätze, nie „19 und 7“
  fest): Steuer je Gruppe aus der Netto-Summe, kaufmännisch auf den Cent (BR-CO-17), Belegsteuer = Summe, Satz absteigend. Rechnen
  darüber: `handlers.recompute_invoice_totals`, `einvoice_model.build_einvoice`.
- `rate_pct` = Regel von `einvoice_model.rate_to_pct` ohne Vorgabewert; `handlers._rate_to_pct` ist bewusst nicht davon abgeleitet.
- Tests: `tests/test_single_rate_snapshots.py` (`tests/single_rate_golden_2_6_6.json`: ändert sich ein Schnappschuss, ist der Code zu
  ändern, nie die Datei), `tests/test_tax_rate_readers.py` (eine neue Lesestelle schlägt an: prüfen, ob sie mit mehreren Sätzen
  umgeht), `tests/test_tax_groups.py`.

## Mehrere Steuersätze je Beleg (Rechnung und Angebot)

- **Kennzeichen** `Invoices.MixedTaxRates` (NULL = ein Satz, `1` = je Position) liest EINE Funktion streng:
  `db.invoices.has_mixed_rates` (nur die Zahl 1; in `db/invoice_payments.py`). Geschrieben nur NULL oder 1 (`insert_invoice`).
- `Invoices.TaxRate` ist bei `MixedTaxRates = 1` nur Platzhalter (höchster Satz als Bruch), nie negativ. Was rechnet oder bucht,
  nimmt die Satzgruppen, nie den Kopfsatz.
- **Speichern prüft EINE Funktion** (`handlers._tax_fields`; verglichen wird der ungerundete Satz, `_exact_rate`). `taxMode` fehlt/leer
  oder `'mixed'`, sonst ungültig. Reihenfolge:
  1. Ohne Steuerausweis (`showTax` falsch): `'mixed'` abgelehnt, sonst Kopf −1, jede Position Satz 0.
  2. Mit Steuerausweis ohne `taxMode`: Kopf 0–100 %, alle Positionen GENAU derselbe Satz wie der Kopf; Satz zwischen 0 und 1 % wird
     abgelehnt (nicht eindeutig lesbar).
  3. `'mixed'`: jede Position GENAU einen Satz aus `tax_groups.MIXED_TAX_RATES` (19, 7 %) oder einem wählbaren Stammdaten-Eintrag
     (`taxRateId`). Alle gleich = gewöhnlicher Beleg (Kennzeichen NULL), sonst Kopf = höchster Satz, Kennzeichen 1.
  - Ablehnungen: fester Klartext `TAX_*` in `handlers.py`, vor dem ersten Schreiben, keine Nummer verbraucht.
- Versendet: Satz einer Position gesperrt (`_items_differ`), Kennzeichen abgeleitet, nie für sich verglichen (`invoice_lock.FIELDS`).
  `convert_quote_to_invoice`, Stornorechnung und Ersatzrechnung (`_copied_head`) übernehmen es.
- **Gruppen:** `Database._mixed_groups` (`tax_groups.mixed_groups`; auf den Cent gleich den Summen, sonst `MIXED_GROUPS_MISMATCH`;
  Platzhalter, negative/unlesbare/über 100 liegende Sätze, nicht ganzzahlige Nettobeträge gelten nicht); zum Buchen
  `_checked_mixed_groups` (jede Gruppe Brutto > 0, sonst `MIXED_GROUP_NOT_POSITIVE`; `MixedNotBookable` = `ValueError` mit festem
  Klartext). Satz in `Bookings.TaxRate` in EINER Form (`tax_groups.booking_rate`: 0,19 / 0,07 / 0,055, 0 % = NULL).
- **Grundsatz:** Ein Weg, der so einen Beleg bucht, bucht je Satz oder lehnt ab – nie mit dem Kopfsatz. Auswertungen unverändert
  (`tests/test_mixed_tax_reports.py`).
- **Versenden/Wiederbeleben:** je Gruppe Forderung „10000 an Wartekonto“ (`_book_mixed_receivable`: 4405 für 19 %, 4345 für 7 %),
  Wartekonto nur bei GENAU diesem Satz (`_group_waiting_entry`, nie `_tax_rate_key`). Fehlt es einer Gruppe: gar keine Forderung,
  Zahlung bucht je Satz „Erlöskonto an Bank“. Konten vor der Transaktion (`_mixed_receivable_accounts`); die Transaktion vergleicht den
  Stand der Gruppen (Schlüssel `('mixed', Gruppen)`, sonst `CHANGED_MESSAGE` 409; auch `ensure_receivable_booking`).
- **Zahlung** (`_assign_in_tx` → `_assign_mixed`, nur über das Kennzeichen; Kennzeichen und Kontext `mixed` müssen passen, sonst
  „geändert“): „Bank an Debitoren“ gesamt + je Satz „Wartekonto an Erlöskonto“ (`payment_rows(parts=…)`), ohne Forderung je Satz
  „Erlöskonto an Bank“.
  - Anteil: reine Funktion `tax_groups.split_payment`. Betrag: schließende Zahlung schließt jede Gruppe mit ihrem Rest; sonst je Satz
    auf den Anteil am Brutto, den die Summe der Zahlungen erreicht (**genau ein halber Cent nach unten**); Cent-Rest an die Gruppe mit
    größtem offenen Betrag (Gleichstand höherer Satz). Steuer: schließender Teil den Rest, sonst anteilig, höchstens den Rest (nie
    Betrag 0 mit Steuer).
  - Eingabe: `_mixed_booked` liest die markierten Sätze; Zuordnung ohne sie, fremder Satz, nicht aufgehende Summe:
    `MIXED_ALLOCATION_UNREADABLE` (die App rät nicht); Forderungen `_receivable_sides_by_rate` (genau die Sätze des Belegs, sonst
    `MIXED_RECEIVABLE_MISMATCH`).
  - **Erlöskonto je Satz:** `_group_revenue_coa` (`resolve_revenue_coa` über `booking_rate`; 0 % hat bewusst keines, nie 4184/4185).
    Der Nutzer wählt keines (`revenue_coa_choice(mixed=…)` leer, `MIXED_NO_REVENUE_COA`). Gelernt wird aus `Bookings.TaxRate` des
    Satzes (`_learned_revenue_row`), nie aus dem Kopf.
  - Bankzeile bekommt nur Kunde und Beleg-Nr. (`_movement_traces`). Entfernen nimmt die ganze Zuordnung mit; Stufe 7 löst die
    Forderungszeilen gemeinsam (`zahlungen.md`).
  - **Skonto:** je Satz – ein Satz „Skonto-Konto an Bank“ je Gruppe, auf die Skonto entfällt (`tax_groups.split_skonto`, nur 19 %, 7 % und steuerfrei), siehe `zahlungen.md`.
- **Stornieren** (`cancel_invoice`): Vorprüfung liest die Gruppen (nicht buchbar: 409 `MIXED_GROUPS_MISMATCH`/`MIXED_GROUP_NOT_POSITIVE`
  vor dem Auflösen der Konten); die Transaktion vergleicht den Stand (`CHANGED_MESSAGE`). Stornorechnung: Kennzeichen, negierte
  Positionen und Summen, Gruppen = negierte (`round_minor`, halb von null weg). Gegenbuchung (nur bei stehenden Forderungen der App):
  je Gruppe „10000 an Wartekonto“ negativ mit Steuer und Satz. Ergeben die Positionen nicht die Summen: `MIXED_GROUPS_MISMATCH`, alles
  zurück, keine Nummer verbraucht.
- **Erstattung** (`assign_storno_refund`, `_refund_plan` → `_mixed_refund_parts`; trägt nur EINER der Belege das Kennzeichen:
  `MIXED_GROUPS_MISMATCH`): Verteilung über `split_payment`; Topf je Satz = was die Zahlungen der stornierten Rechnung getragen haben
  (`_mixed_booked`), nicht das Brutto; frühere Erstattungen zählen als gebucht; die Erstattung, die das Guthaben ausgleicht, nimmt von
  jedem Satz den ganzen Rest samt Steuer. Gebucht „Bank an Debitoren“ gesamt + je Satz „Wartekonto an Erlöskonto“ (negativ; ohne
  Gegenbuchung je Satz „Erlöskonto an Bank“); Wartekonten = die der Gegenbuchung, sonst `MIXED_RECEIVABLE_MISMATCH`. Erlöskonto je Satz
  = das der Zahlungen (`_refund_revenue_coas_by_rate`); mehr als eines/kein Erlöskonto: `MIXED_REFUND_REVENUE_AMBIGUOUS`; der Nutzer
  wählt keines (`revenue_coa_id` gilt nie, `refund_revenue_coas_differ` immer falsch). Aufteilung geht nicht auf: `MIXED_REFUND_SPLIT`;
  Zuordnung ohne Sätze der App: `MIXED_ALLOCATION_UNREADABLE`. Die Transaktion plant neu und vergleicht mit der Vorprüfung.
- **Neu ausstellen/Umzug:** `create_replacement_draft` kopiert das Kennzeichen, bucht nichts. Zahlungen ziehen nicht um, wenn die
  stornierte ODER die neue Rechnung ein Kennzeichen trägt (`_move_replaced_payments` bucht mit EINEM Satz/Erlöskonto; je Satz zu
  verallgemeinern ist offen und berührt eine nicht zu lockernde Regel). Hinweise `MOVE_MIXED_HINT`, `MOVE_REFUNDED_HINT`,
  `MOVE_NONE_HINT`; `_payment_move_context` löst für den Platzhalter nie ein Erlöskonto auf.
- Zuordnung neu aufbauen: nur offener Betrag (Grund `mixed`). Prüfliste: `rate_split_mismatch`, `rate_refund_mismatch`,
  `unflagged_rate_mix` (alle `zahlungen.md`).
- **Ein Weg lehnt ab** (`MIXED_LINK_NOT_BOOKABLE`, vor dem ersten Schreiben, am frisch gelesenen Beleg):
  `_link_payment` (WISO-Import). `update_invoice_status` (ungeprüfter Baustein) bleibt unverändert.
- **PDF:** nur mit dem Kennzeichen, nie nach den Positionssätzen; ohne Kennzeichen druckt es wie sonst (verschiedene Positionssätze:
  Server-Log `einvoice_model.log_unflagged_rates`). Spalte „USt“ (`pdf_document.COL_RATE_R`, `_rate_layout` einmal je Beleg),
  Summenblock je Satzgruppe „zzgl. 7 % MwSt. auf 50,00 EUR:“ (Seitenumbruch; ab 46 Gruppen Folgeseite, der Gesamtbetrag nie allein);
  der Kopfsatz wird nie gedruckt. Gruppen aus `tax_groups.item_groups` (dieselbe Stelle wie die Buchungen) über
  `einvoice_model.per_item_rates`; weicht eine vom Cent der E-Rechnung/den Summen ab, druckt das PDF trotzdem, das Server-Log nennt es.
  Beispiele `zugferd-mischsatz.pdf`, `xrechnung-mischsatz.xml`.
- **Maske:** Häkchen `#mixed_tax` (nur mit Steuerausweis, in gesperrter Rechnung gesperrt, vorbelegt aus `has_mixed_rates`) schaltet
  Spalte „USt“ (`mixedTaxOn`, `buch.css`) und Satzzeilen ein (nur Anzeige, der Server rechnet). Auswahl vom Server als Daten
  aus den Stammdaten (`entry_choices(db)`, sonst `MIXED_TAX_RATES`), im Skript steht kein Satz. Ohne Häkchen der
  Standard-Payload, mit Häkchen `taxMode: 'mixed'` und Satz je Position. Ein gespeicherter Satz außerhalb der Liste erscheint als
  eigene gewählte Option (nichts still umgedeutet, der Server lehnt ab). EIN Skript für beide Masken (`documents.js`,
  nur `var`/`function`, Präfix `mix`).
- Tests: `tests/test_mixed_tax_save.py`, `tests/test_mixed_tax_locks.py`, `tests/test_mixed_tax_bookings.py`, `tests/test_mixed_tax_reports.py`, `tests/test_mixed_tax_storno.py`, `tests/test_mixed_tax_documents.py`, `tests/test_mixed_tax_mask.py`,
  `tests/test_tax_groups_split.py`.

## Steuersätze aus den Stammdaten

- Weitere Sätze (5,5 % …) und steuerfreie Leistungen aus Stammdaten → Steuersätze (`TaxRates`, `/masterdata/taxrates`,
  `db/tax_rates.py`: `TaxRatesMixin`, `TaxEntry`, `TaxRateRefused`), für den ganzen Beleg oder je Position, mit 19/7 % mischbar.
- **Eintrag:** Bezeichnung, Satz in Hundertstel Prozent (`RateBp`: 1900 = 19 %; aus Text nur `tax_groups.parse_rate_bp`, Anzeige
  `bp_pct`), Art `standard`/`exempt` (steuerfrei nur mit Satz 0 und Pflicht-Grund), Erlöskonto (Pflicht außer 19/7 % ohne eigene
  Angabe: `has_default_revenue`), optional Umsatzsteuer-/Vorsteuerkonto (nur 3800–3849 bzw. 1400–1439, nie bei Satz 0 und nie bei
  Sätzen mit festen Steuerkonten 19/16/7/5 %, `FIXED_TAX_BPS`), Reihenfolge, „wählbar“. 19/7 % sind einmal beim Anlegen der Tabelle
  vorbelegt.
- **Die Regeln eines Eintrags stehen an EINER Stelle** (`tax_groups.check_tax_entry`, feste Sätze `TAX_ENTRY_*`; Satz zwischen 0 und
  1 % gilt nicht; Bezeichnung/Grund ohne Steuer-/Formatzeichen), gelten beim Schreiben wie Lesen (`TaxEntry.valid`; wählbar = gültig UND
  aktiv; ungültige Zeilen aus der SQL-Konsole stehen in keiner Auswahl). Der letzte wählbare Eintrag bleibt
  (`TAX_ENTRY_LAST_ACTIVE`); sonst frei änderbar/löschbar – **kein Beleg verweist auf einen Eintrag**. Kein Befreiungscode (BT-121).
- **Momentaufnahme:** Die Position trägt nie die ID, sondern den Stand beim Speichern: `InvoiceItems.TaxRateBp` (Index 11),
  `TaxExemptReason` (12), `RevenueCoaId` (13, ohne Fremdschlüssel; `delete_chart_of_accounts` schützt das Konto), `TaxCategory` (9, `'E'` =
  steuerfrei) – `db.invoice_payments.ITEM_SNAPSHOT_KEYS`, nur vom Server gebaut (`db.tax_rates.entry_snapshot`).
  - **Merkmal ist `TaxRateBp IS NOT NULL`**, nie `'E'` allein (das § 19-Beispiel schreibt `'E'` ohne Momentaufnahme). Gültig: 0 oder
    100–10000 und gleich `rate_pct(TaxRate)` × 100 (`invoice_payments.valid_rate_bp`, `einvoice_model.item_bp`; ein Test hält beide gleich).
  - Stornorechnung, Ersatzrechnung, Angebot → Rechnung kopieren alle vier Spalten; **jeder neue Kopierweg einer Position muss es auch
    tun** (`tests/test_tax_rates_schema_2008.py`). Stammdaten-Änderungen wirken nur auf neue/neu gespeicherte Entwürfe.
- **Speichern** (`handlers._tax_fields(db, data, items)`, EINE Stelle für Rechnung und Angebot): `taxRateId` im Kopf (nur ohne
  `taxMode`; Kennzeichen NULL – ganz steuerfreier Beleg mit Kopf 0) oder je Position (nur mit `taxMode: 'mixed'`). Eintrag muss
  wählbar sein, Satz des Formulars = Satz des Eintrags, `0` immer Ablehnung, ohne Steuerausweis keine ID (`TAX_CHOICE_*`).
  - **Je Satz höchstens EINE Momentaufnahme – auch „mit“ gegen „ohne“** (`TAX_SAME_RATE_TWICE`): nie zwei 0-%-Arten, zwei
    Befreiungsgründe, gemischte Rundung. Dokumente und Buchen verlassen sich darauf – nicht lockern.
  - Payload ohne `taxRateId`: gespeichert wie ohne Stammdaten (Entwurf verliert Momentaufnahmen). Sperre versendeter Rechnungen
    vergleicht die vier Spalten mit (`invoice_lock.stored_items`, `_items_differ`).
  - Ein Eintrag, den der Standard-Payload trägt (`legacy_expressible`: 19/7 % ohne Erlöskonto), schreibt keine Momentaufnahme
    (`handlers._snapshot_to_write`) – „öffnen und unverändert speichern“ ändert keine Spalte; `TAX_SAME_RATE_TWICE` gilt nach dem
    Gespeicherten.
  - Das Erlöskonto jeder zu schreibenden Momentaufnahme wird zuerst in der Schreibtransaktion geprüft
    (`_refuse_gone_revenue_accounts`, `Database.missing_revenue_coas`): fehlt es `TAX_CHOICE_CHANGED`, nichts gespeichert.
- **Maske:** `#tax_choice` (`taxChoice`) wählt den Eintrag im Kopf, mit „Steuersatz je Position“ je Zeile; `#tax_rate` bleibt verstecktes
  Feld (bei gesperrter Rechnung `disabled`), `#tax_choice` schreibt bei `change` hinein und ruft `calculateTotals()`. Liste =
  `entry_choices(db)` als Daten (`MIX_RATES`; im Skript kein Satz, keine ID, keine Bezeichnung).
  - Ein `legacy_expressible`-Eintrag hat als Optionswert den Satz, keine ID: **der Payload für 19/7 % bleibt Zeichen für Zeichen gleich**
    (`tests/test_mixed_tax_mask.py`); jeder andere `e<ID>`, `taxRateId` als letzter Schlüssel.
  - **Ein geladener Beleg wählt den Eintrag nach seiner Momentaufnahme** (`entry_snapshot` gleich Art, Satz, Grund, Erlöskonto; auch bei
    „Als neu kopieren“, Angebot → Rechnung, Ersatzrechnung). Gibt es ihn nicht mehr: Option `e0` (`taxRateId: 0`, der Server lehnt ab,
    bis neu gewählt ist). Ohne Momentaufnahme: Vorbelegung nach Satz, sonst Satz als eigene Option ohne ID.
  - **Eine Zeile aus dem Artikelfeld** (`mixArticleRate`) wählt die Option, die den Satz des Artikels trägt, wenn es GENAU EINE gibt – mit oder ohne ID (ein Artikel mit 5,5 % oder 0 % startet auf seinem
    Eintrag, nicht auf 19 %). Bei keiner oder mehreren gilt die Option, die nur den Satz trägt (die Vorbelegung), sonst wie bei einer neuen Zeile der Satz des Kopfs. Ohne das Häkchen „Steuersatz je Position“
    geht die Wahl nie in den Payload (`tests/test_tax_entries_mask.py`).
  - Befreiungsgrund `#tax_note` über `textContent`.
    `buch.css`: `.invoice-items .item-tax` ≤ 130px, `.taxChoice` ≤ 260px.
  - **Werte bekommt ein Skript als Daten (`pages.script`), nie über Platzhalter (`__…__`) und nie per `s.replace` über eine Seite mit Datenbankwerten**
    (`tests/test_mask_placeholder_values.py`).
- **Rundung – zwei Regeln, eine Stelle** (`tax_groups.group_tax(net, pct, exact)`): Eine Gruppe, deren Positionen ALLE eine
  Momentaufnahme tragen, rechnet einstufig (Netto × Satz, EINMAL auf den Cent, halb weg von null); jede andere zweistufig wie ohne
  Stammdaten. Gleich bei ganzzahligem Satz und Netto in ganzen Cent (`tests/test_tax_entries_pure.py`); 5,5 % weicht ab. `rate_groups`,
  `item_groups`, `mixed_groups` nehmen ein drittes Element (`exact` bzw. `bp`); `recompute_invoice_totals(items, default, snapshots)`.
  **Jede Stelle, die Gruppen aus Positionen liest, liest `TaxRateBp` mit** – sonst laufen Summen, Dokument, Buchung auseinander. Sätze in
  Texten nur über `pct_text`/`group_label`.
- **Buchen:** Das Erlöskonto der Momentaufnahme gilt bei Zahlung und Erstattung immer – nie 4184/4185, nie gelernt, keine Nutzerwahl
  (`revenue_coa_choice(…, entry=…)`); ein Stammdaten-Erlöskonto lehrt keines (`_learned_revenue_row`).
  - Kein Erlöskonto (mehr): `TAX_PAYMENT_NO_REVENUE`. **Das Versenden prüft vorab** (`_entry_revenue_blocker`, 409
    `TAX_SEND_NO_REVENUE`, vor dem Anlegen von Konten und dem ersten Schreiben).
  - **Wartekonten bleiben fest:** 19 % → 4405, 7 % → 4345, 0 % (steuerfrei) → 4340, genau (`_group_waiting_entry`). Jeder andere Satz hat
    keines: keine Forderung, Zahlung „Erlöskonto an Bank“ je Satz, `NO_WAITING_HINT`. Ein Wartekonto je Eintrag gibt es bewusst nicht
    (EÜR, SuSa, DATEV-Kette und Storno erkennen Wartekonten an festen Nummern).
  - **Widersprüche der Momentaufnahme** (verschiedene Angaben in einer Gruppe, teils mit/teils ohne, halbe Angabe, `'E'` mit Satz ≠ 0,
    unlesbarer/unpassender Satz, Kopf passt nicht) lehnen Versenden, Zahlung, Stornieren vor dem ersten Schreiben ab
    (`TAX_ENTRY_CONTRADICTION`; `MIXED_GROUPS_MISMATCH` bleibt für „Positionen ≠ Summen“). Die **Erstattung prüft sie bewusst nicht**.
  - **Skonto:** je Satz mit dem Skonto-Konto des Satzes (19 % → 4736, 7 % → 4731, steuerfrei → 4730; 5,5 % und jeder andere Satz lehnt ab); das Erlöskonto der Momentaufnahme gilt,
    ist es selbst ein Skonto-Konto, lehnt die Zuordnung mit Skonto ab (`SKONTO_REVENUE_DISCOUNT`) – siehe `zahlungen.md`.
  - Umzug unterbleibt bei Stammdaten-Erlöskonto (`MOVE_ENTRY_HINT`); „Zuordnung neu aufbauen“ rechnet dann nur den offenen Betrag (Grund
    `tax_entry`) – Bedingungen beider Wege nicht lockern. Prüfliste `tax_entry_mismatch` (feste Sätze `TAX_ENTRY_FINDINGS`; `'E'` ohne
    Angaben ist kein Befund, die halbe Angabe schon). Meldungen „steuerfreie Leistungen“ (`rate_sentence`), Listen/PDF „steuerfrei“
    (`group_label`).
- **Dokumente:** Satz der Position aus der Momentaufnahme; steuerfrei = Kategorie E, Befreiungsgrund BT-120 aus EINER Funktion für PDF und
  XML (`einvoice_model.exempt_reason`: erster nicht leere Grund der steuerfreien Positionen, bereinigt, ≤ `MAX_REASON_LENGTH` plus „…“),
  nie der § 19-Text. Fehlt er: `einvoice_gaps` meldet es, UBL entsteht nicht. PDF: Summenzeile „steuerfrei auf … EUR:“, Grund unter dem
  Summenblock (≤ 12 Zeilen). Ein Beleg OHNE Momentaufnahme ergibt Byte für Byte dieselben Dokumente wie ohne Stammdaten. Beispiele
  `zugferd-satz-5-5`, `zugferd-steuerfrei-gemischt`, `zugferd-steuerfrei` (Einstufig-Regel: `tests/test_tax_entries_demo_samples.py`).
- **DATEV:** Satz außerhalb 19/16/7/5 % bekommt keinen BU-Schlüssel (0; bei Umsatzsteuer der Satz in Spalte 40); der Export zählt solche
  Zeilen (`export_to_datev(rates_without_key=…)`, `DatevStack.hint`), fester Hinweis `DATEV_RATE_NOTE`; der Stapel bleibt Byte für Byte
  gleich. Weitere Auswertungen: `auswertungen.md`.
- **Bekannte Grenzen:** kein Wartekonto für weitere Sätze; kein Skonto-Konto für weitere Sätze (nur 19 %, 7 % und steuerfrei); kein Skonto bei mehreren Sätzen nach Teilzahlungen, deren gerundete Steuer die einer kleinen Gruppe aufbraucht (`SKONTO_MIXED_SPLIT`, `zahlungen.md`); ein Eintrag mit genau 100 % ist speicherbar, der Beleg aber nicht
  versendbar; Reverse Charge, innergemeinschaftliche Lieferung, Ausfuhr fehlen (`docs/aufgaben.md`). Keine Steuerberatung in Texten.
- Tests: `tests/test_tax_entries_pure.py`, `tests/test_tax_rates_schema_2008.py`, `tests/test_tax_rates_db.py`, `tests/test_tax_rates_page.py`,
  `tests/test_tax_entries_save.py`, `tests/test_tax_entries_mask.py`, `tests/test_tax_entries_storno.py`, `tests/test_tax_entries_bookings.py`, `tests/test_tax_entries_reports.py`, `tests/test_tax_entries_documents.py`, `tests/test_tax_entries_demo_samples.py`,
  `tests/test_tax_accounts_reports.py`, `tests/test_standard_accounts_purchase.py`.

## Abweichung vom Artikel (Maske von Rechnung und Angebot)

- **Reine Anzeige:** Eine Position, die vom gespeicherten Artikel abweicht, fällt in der Maske auf; Speichern, Payload, Sperre und Summen bleiben, wie sie waren (`tests/test_mixed_tax_mask.py`,
  `tests/test_tax_entries_mask.py`). EIN Skript für beide Masken (`documents.js`, nur `var`/`function`, Präfix `art`, Texte
  `ARTICLE_TEXTS` als Daten). Das Zeilen-Markup des Servers bleibt unverändert: Klassen, Tooltips und das „+“ setzt allein das Skript. `artMark()` läuft nach dem Laden, nach dem Hinzufügen und Entfernen
  einer Zeile und bei jedem `input`/`change` der Tabelle (Zeilen, „Steuersatz je Position“, „Umsatzsteuer ausweisen“, Feld „Mehrwertsteuer“ im Kopf).
- **Welcher Artikel (`artFind`, rein):** Die `data-article-id` der Zeile (aus der Artikelsuche) gilt nur, **solange die Beschreibung noch mit dem Namen DIESES Artikels beginnt** (`artStarts`: normalisiert – außen
  ohne Leerraum, Leerraum zusammengefasst, `toLowerCase()` –, danach das Ende oder ein Zeichen, das weder Buchstabe noch Ziffer ist); wer die Beschreibung auf einen anderen Artikel umschreibt, vergleicht mit diesem.
  Sonst gilt der Artikel mit dem LÄNGSTEN Namen, mit dem die Beschreibung so beginnt („Beratung“ trifft nicht „Beratungspaket“). Tragen mehrere Artikel denselben normalisierten Namen, gewinnt die kleinste ID; zwei
  verschiedene Namen derselben Länge können nie beide der Anfang desselben Textes sein (`tests/test_article_marks.py` prüft es gegen die einfache Suche). Namen unter 3 Zeichen nehmen nur über die ID teil.
  Die Namen stehen einmal vorbereitet (`artNames`: Verzeichnis nach normalisiertem Namen, neu aufgebaut, wenn ein Artikel über „+“ dazukommt); gefragt wird nur, ob ein Anfang der Beschreibung bis zu einer
  Wortgrenze ein Name ist – der Aufwand hängt an der Länge des Texts, nicht an der Zahl der Artikel (5000 Artikel × 200 Zeilen: wenige Millisekunden je Tastendruck).
- **Was markiert wird:** Menge und Beschreibung nie. Ein Feld, das abweicht, bekommt `itemDeviates` und den Tooltip „Artikel: …“ (er verschwindet mit der Abweichung; das Auswahlfeld des Satzes behält den Tooltip von
  `mixTotals`): Einheit (außen ohne Leerraum, Kleinbuchstaben), Netto-Einzelpreis – abweichend genau dann, wenn |Zeile − Artikel| ≥ 0,005, **in Dezimalzahlen gerechnet** (`artPriceDiffers`: der Text wird
  Ziffer für Ziffer gelesen, nie als Gleitkomma; ein leeres oder ungültiges Feld gilt als 0, wie die Summenrechnung der Maske es liest) –, Steuersatz: mit „Steuersatz je Position“ die Auswahl der Zeile gegen `mixRate`
  des Artikels, sonst der Satz des Belegs (Zelle der Positionsnummer). Ohne Steuerausweis (§ 19) und bei einem Artikelsatz, der sich nicht lesen lässt, keine Steuer-Markierung. Eine Zeile mit Beschreibung ohne
  Artikel trägt `itemNoArticle` (Rand links) und `itemCanSave`; eine Zeile ohne Beschreibung bleibt unmarkiert. **In einer gesperrten Rechnung (`#invoice_locked`) läuft nichts, es gibt kein „+“.** `buch.css`: Das
  Blatt ist in beiden Farbschemata weiß (`.invoice-container`), die Regeln brauchen `!important` gegen `.invoice-container *`; der Platz des „+“ bleibt reserviert (`visibility`), sonst spränge die Spalte beim Tippen.
- **„+“ (`.itemAddArticle`) gibt es nur an einer Zeile OHNE Artikel** (`itemCanSave`; `artAdd` tut an jeder anderen nichts, auch wenn das Stylesheet fehlt): An einer Zeile, die von ihrem Artikel abweicht, übernähme es
  den Tippfehler als neuen Artikel und schaltete die Warnung ab. Nach Rückfrage `POST /articles/quick-add` (`_JSON_PATHS` + `_POST_ONLY_JSON_PATHS`: GET 405, Herkunft und CSRF-Token wie jede JSON-Route;
  JSON `{name, unit, price, taxRate}`, `handlers.handle_article_quick_add`): `name` ist die Beschreibung der Zeile (Leerraum zusammengefasst, höchstens 200 Zeichen), `unit` ihre Einheit, `price` der auf zwei Stellen
  gerundete Preis, den die Rückfrage zeigt (`artPrice`: EINE Funktion für Anzeige und Wert, exakt und ab der Hälfte aufgerundet), `taxRate` der Satz der Zeile bzw. des Belegs (ohne Steuerausweis 0). Der Server
  verlangt: Name 1–200 und Einheit 1–20 Zeichen ohne Steuerzeichen (auch Zeilenumbruch und Tabulator), Zeilen- und Absatztrenner, Ersatz-, private und nicht zugewiesene Zeichen und ohne die Richtungszeichen, die die
  Anzeige umdrehen (U+202A–U+202E, U+2066–U+2069, U+200E, U+200F, U+061C), mit mindestens einem sichtbaren Zeichen – weiche Trennstriche, ZWJ im Emoji und geschützte Leerzeichen sind erlaubt –; Preis 0 bis unter
  10⁹, **EINMAL und exakt auf den Cent gerundet** (`money.round_to_cent`: 1,00495 ergibt 1,00, nie über vier Stellen und dann noch einmal); Satz 0 oder 1 bis 100 – ein Satz zwischen 0 und 1 wird abgelehnt, die App
  läse ihn überall als Bruch (`tax_groups.rate_pct`). Jede andere Form 400 mit festem Satz, nichts angelegt. **Es wird nur angelegt, nie ein vorhandener Artikel geändert:** Gibt es schon einen mit derselben
  Bezeichnung (aktiv oder nicht, ohne Rücksicht auf Schreibweise und Leerraum: `db.articles.article_key`, dieselbe Regel wie `artNorm`), 409 `ARTICLE_EXISTS`. Prüfung und Anlegen laufen in EINER Transaktion
  (`insert_article_unique`, `BEGIN IMMEDIATE`). Antwort: der Artikel in der Form eines Eintrags von `articlesData` (`pages_invoice.article_json`: EINE Funktion für beide Masken und die Antwort). Im Demo-Modus erlaubt
  (keine Datei).
- Tests: `tests/test_article_marks.py`, `tests/test_article_quick_add.py`.

## Pflichtangaben und Hinweise im Dokument

- **§ 19-Hinweis:** Beleg ohne Steuerausweis (`Invoices.TaxRate` = Platzhalter −1) trägt ihn automatisch (Rechnung, Stornorechnung,
  Angebot). EIN Wortlaut an EINER Stelle (`export/einvoice_model.EXEMPT_REASON_KLEINUNTERNEHMER`) für PDF (`draw_item_table(…,
  tax_note=…)`), CII (BT-120), UBL.
  - `small_business_note` entscheidet: nur beim Platzhalter (nicht 0 %); nicht gedruckt, wenn ein gedruckter Freitext (Rechnung:
    Zahlungshinweis; Angebot: Einleitung, Schluss) das Gesetz zitiert („§ 19“/„§ 19a“, höchstens „Abs./Satz n“, direkt gefolgt von
    „UStG“/„Umsatzsteuergesetz“), geprüft am gedruckten Text (Richtext erst durch `sanitize_richtext`; der Zahlungshinweis ist einfacher Text und muss es in
    beiden Lesarten tun, wörtlich gedruckt und als Richtext gelesen). Positionstexte, „Kleinunternehmer“
    allein, „§ 19 BGB“ unterdrücken nichts. **Ein fehlender Hinweis wiegt schwerer als ein doppelter: Erkennung nicht lockern.**
  - Häkchen eines neuen Belegs (ohne Quelle) folgt der jüngsten gewöhnlichen Rechnung (`Database.last_document_shows_tax`: keine
    Storno-/Ersatzrechnung, kein Angebot; ohne eine an); startet es abgehakt, sagt die Maske das sichtbar.
- **Steuernummer vs. USt-IdNr.** der eigenen Firma unterscheidet EINE Stelle (`einvoice_model.tax_id_kind`): vorangestellte Bezeichnung
  fällt weg; USt-IdNr. nur mit bekanntem Länderpräfix und dessen Format (DE + 9 Ziffern), alles andere Steuernummer. Gilt für
  Momentaufnahme und Kontakt-Rückgriff (`contacts.document_tax_id`: Ist eine Person mit einer Firma verknüpft, steht deren Name mit deren Nummer da; der Rückgriff auf eine Person nur, wenn der Beleg sie nennt, `tax_id_under`), CII (`VA`/`FC`), UBL (`VAT`/`TAX`), PDF-Fuß (liest die Momentaufnahme, den Kontakt nur wenn
  leer). Nur Steuernummer: zusätzlich BT-29 (`Party.identifier`, sonst lehnt der Validator ab, BR-CO-26). Eine Käuferangabe, die keine
  USt-IdNr. ist, geht nicht in die E-Rechnung.
- **Skonto-Bedingungen** (`Invoices.SkontoDays`/`SkontoPercent`, `parse_skonto`): Tage 1–365, Prozent 0–100 mit ≤ 2 Nachkommastellen,
  geprüft am Text bzw. an der Zahl, BEVOR umgerechnet wird (`1e9999999`); nur beim Speichern einer nicht eingefrorenen Rechnung, nur
  bei Brutto > 0 und gültigem Rechnungsdatum; Frist nicht nach der Fälligkeit (Zahlungsziel 0 ist erlaubt und lässt kein Skonto zu; leer = 14 Tage; die Maske zeigt und sendet
  dieselbe Fälligkeit: `readPaymentTermDays` liest das Ziel, `dueDateAfter` rechnet für Anzeige und Speichern in UTC, `tests/test_invoice_payment_term_zero.py`). PDF: Absatz nach dem Zahlungshinweis (Abzug in EINEM
  Schritt halb auf den Cent, `skonto_amount`). E-Rechnung: erste Zeile der Zahlungsbedingungen (`#SKONTO#TAGE=7#PROZENT=2.00#` +
  Zeilenumbruch). Die Stornorechnung trägt nie Skonto. Gebucht: `zahlungen.md`.
- **Gespeichert** wird in den Zahlenspalten nur eine Zahl (oder NULL), nie der Text der Anfrage – bei Rechnung und Angebot gleich. Die Prüfung und die Rechnung laufen mit den Werten des Formulars (gleiche Annahmen, gleiche Ablehnungen,
  gleiche Summen), danach schreibt der Server Zahlen und lehnt ab, was sich nicht als die gerechnete Zahl speichern lässt; eine JSON-Zahl steht so da, wie sie ist. `tests/test_invoice_save_number_fields.py` (Skonto, Bankverbindung), `tests/test_invoice_save_item_numbers.py` (Positionen, Mengen, Steuersätze, Kontakte), `tests/test_invoice_quantity_zero.py` (Menge 0: Server, Seiten, Ausgaben, Masken)
  - `Invoices.SkontoDays`/`SkontoPercent`/`BankAccountId`: „kein Skonto“ in der Form leer (nichts, `''`, nur Leerraum) ist NULL, ein gültiges Skonto steht als `int` und Kommazahl da, eine 0 bleibt 0 (`handlers._skonto_columns`, nach
    `_check_skonto`); die Bankverbindung liest `handlers._bank_account_id` streng (leer ist NULL, sonst eine ID in der Form von `_json_positive_id`, alles andere lehnt mit festem Satz ab: 400, vor dem ersten Schreiben). Angebote schreiben
    die drei Spalten nie.
  - `InvoiceItems.Position` ist die Zeile der Maske als `int` (`handlers._read_position`: ganze Zahl von 1 bis 9999, dieselbe Lesart wie die Meldungen von `_tax_fields`); alles andere – fehlt, Text, Kommazahl, Wahrheitswert, außerhalb des Bereichs –
    lehnt mit `POSITION_INVALID` ab (400, vor dem ersten Schreiben, keine Nummer verbraucht).
  - `InvoiceItems.Quantity`, `InvoiceItems.TaxRate` und der Satz im Kopf `Invoices.TaxRate` (`handlers._store_as_numbers`, nach `_tax_fields` und `recompute_invoice_totals`): Ein Text, den die Rechnung als Zahl gelesen hat (Leerraum außen, auch ein
    geschütztes Leerzeichen; bei der Menge Dezimalkomma und Exponent), steht als diese Zahl da – `''` als Menge als 1, wie gerechnet; eine Menge 0 ist erlaubt und steht als 0 da, und die Maske zeigt und sendet dieselbe Zahl (`rowQuantity`: eine lesbare Zahl, auch 0, bleibt, ein leeres oder unlesbares Feld ist 1); ein Satz bleibt Bruch oder Prozentzahl, wie er kam (0,19 bleibt 0,19). Was die Rechnung ablehnt (`' '` als Menge,
    `''` als Satz), lehnt weiter ab. Gespeichert wird die Zahl, mit der gerechnet wurde; was sich nicht als sie speichern lässt, lehnt ab, vor dem ersten Schreiben (nichts angelegt, keine Nummer verbraucht) und unabhängig vom Preis
    (`handlers._comma_number`: Vergleich als Zahl, `19.0` und `1e2` bleiben): bei der Menge ein Wert, der nicht endlich ist oder dessen Betrag 1e12 erreicht, und ein Text, dessen Kommazahl nicht dieselbe Zahl ist (`'1e999'` stünde sonst bei Preis 0 als `inf` da) –
    mit dem Satz jeder unlesbaren Menge („Speichern fehlgeschlagen: Beträge, Mengen oder Positionen sind ungültig …“, `_save_error_text`); beim Satz, im Kopf wie an einer Position, ein Wert, der nicht endlich ist, und ein Text, dessen Kommazahl nicht dieselbe Zahl ist (`'1.00000000000000001'` stünde sonst als `1.0` da, und die App liest `1.0` als 100 %) –
    mit `TAX_RATE_INVALID` (Kopf) bzw. `TAX_ITEM_INVALID` (Position). Der Einzelpreis steht über `to_minor` immer als ganze Zahl (Minor Units); was nicht endlich oder zu groß ist, lehnt `to_minor` bzw. die Spalte ab, ohne eigene Prüfung.
  - `Invoices.CustomerId`/`OwnCompanyId`: `handlers._contact_id` liest streng wie `_json_positive_id` (ganze Zahl oder Ziffern in Normalform); alles andere endet mit „Kunde nicht gefunden“ bzw. „Eigene Firma nicht gefunden“ (nichts geschrieben,
    keine Nummer verbraucht); ein fehlender Wert (nichts, `''`, `0`, `false`) bleibt „Pflichtfelder fehlen“.
  - `Invoices.PaymentDueDate` und `Invoices.ValidUntil` („gültig bis“ des Angebots): leer (nichts, `''`, nur Leerraum) steht so da, wie es kam, sonst gilt nur ein Kalendertag `JJJJ-MM-TT`, alles andere lehnt mit festem Satz ab
    (`handlers._check_optional_day`: 400, vor dem ersten Schreiben, die Fälligkeit vor `_check_skonto`; die eingefrorene Rechnung prüft ihre Fälligkeit nicht). `tests/test_invoice_save_due_date.py`, `tests/test_quote_save_fields.py`
  - `Invoices.InvoiceDate` (Rechnungsdatum, beim Angebot das Angebotsdatum) und `Invoices.DeliveryDate` (Leistungsdatum der Rechnung, beim Angebot das geplante: freiwillig, leer ist NULL): Es gilt nur, was die App überall als Tag liest (`period.parse_iso_date`, wie das Buchungsdatum: genau `JJJJ-MM-TT`,
    ein Kalendertag, Jahr 1900–2200, kein Leerraum, kein Zeitanteil, kein anderer Typ), alles andere lehnt mit festem Satz des Felds ab (`handlers._check_day`: `INVOICE_DATE_INVALID`, `DELIVERY_DATE_INVALID`, `QUOTE_DATE_INVALID`; 400, vor dem ersten Schreiben:
    nichts angelegt, keine Nummer verbraucht). Fehlt ein Pflichtdatum ganz (nichts, `''`), bleiben die Sätze der Anwesenheitsprüfung („Pflichtfelder fehlen“, „Leistungsdatum fehlt …“); sie läuft zuerst, die Form danach und vor allem, was mit dem Datum rechnet
    (`normalize_service_end`, die Fälligkeit, `_check_skonto`). Beim Angebot ist ein leeres Leistungsdatum (nichts, `''`, nur Leerraum) erlaubt und steht als NULL da, ein vorhandenes prüft `_check_day` wie bei der Rechnung. Die eingefrorene Rechnung prüft ihr Rechnungsdatum nicht (gesperrt: Der Wert geht roh in den Vergleich der Sperre, ein Altwert blockiert keine Berichtigung); ihr Leistungsdatum prüft
    `Database.correct_invoice` selbst. `tests/test_invoice_save_dates.py`, `tests/test_quote_service_period.py`
  - `quoteId` liest `/quote/save` streng wie `/invoice/save` die `invoiceId` (`handlers._document_id`: eine ganze Zahl in einer der drei Formen, sonst `'Ungültige Angebots-ID'`, 400); die Antwort trägt die ID als Zahl.
  - **Eine eingefrorene Rechnung schreibt nichts:** Ihre Positionen und Sätze gehen so, wie sie kommen, in den Vergleich der Sperre (nicht normalisiert, Position, Menge und Satz nicht auf Speicherbarkeit geprüft), damit ein Altwert im Bestand sie nicht als geändert erscheinen lässt und keine
    Berichtigung blockiert; der Altwert bleibt stehen.
- **PDF und E-Rechnung nennen dasselbe – oder der Nutzer erfährt es** (`EInvoice.warnings`: fertige Sätze, nie ein Ausnahmetext; `hints` im Ergebnis des Erzeugens): auf der
  Rechnungsseite und in der Rückfrage vor dem Versenden, in der Antwort beim Erzeugen, Versenden, Berichtigen und Stornieren (`handlers.document_message`). `tests/test_einvoice_figures.py`
  - Ein negativer Einzelpreis (Rabattzeile) steht im PDF, wie er eingegeben ist; in der E-Rechnung trägt die Menge das Minus (BR-27), die Beträge sind dieselben.
  - Das PDF druckt die gespeicherten Summen, die E-Rechnung rechnet aus den Positionen. Was sich als Rundung einer importierten Bruttorechnung erklärt – das Netto höchstens
    einen halben Cent je Position und einen, die Steuer so weit wie dieses Netto und einen –, steht als Rundungsbetrag da (BT-114, `_rounding`): Zu zahlen ist in beiden
    derselbe Betrag. Alles andere ist keine Rundung und wird gemeldet.
- **Lückenprüfung** (`einvoice_gaps`): Fehlen Angaben, die die XRechnung verlangt (Leitweg-ID/Käuferreferenz, IBAN – nur bei der Überweisung, PLZ/Ort,
  Kontaktname, Telefon und E-Mail der eigenen Firma, E-Mail des Kunden, Zahlungshinweis ohne „#“) oder beide E-Rechnungen (BR-CO-25: bei zu zahlendem Betrag
  eine Fälligkeit oder ein Zahlungshinweis, `DUE_DATE_OR_TERMS_GAP`; BR-CL-14: das Land beider Seiten als Kürzel der Norm), wird die UBL-Datei **nicht
  geschrieben** (ein abgelegtes XML eines Entwurfs wird entfernt – nur `.xml`, nie das PDF); das PDF mit CII entsteht immer. Ergebnis
  trägt den Klartext („XRechnung (XML) nicht erstellt – es fehlt: …“); die Rechnungsseite zeigt die Lücken, vor dem Versenden fragt sie
  nach. UBL entsteht nur bei Leitweg-ID/Käuferreferenz (`wants_xrechnung`; Bestellnummer allein nicht). Kontoname (BT-85) wird nicht
  geschrieben. **Zahlungsart:** Eine Karte (48) ist eine Lücke der XRechnung (BR-DE-24 verlangt die Ziffern der Kartennummer, die die App nicht führt): kein UBL, die CII im PDF
  entsteht; eine nicht lesbare Zahlungsart ist eine Lücke auch der CII.

## Sperre versendeter Rechnungen (`db/invoice_lock.py`)

- **Eine Stelle entscheidet** (`check_changes`, Statusgruppen); jeder Schreibweg geht darüber: Speichern (`Database.update_invoice_fields`,
  bei versendeter nur aus `correct_invoice`) und Statuswechsel (`Database.set_invoice_status`) – nie `update_invoice_status`
  (ungeprüft, für Seed/Tests; Angebote `set_quote_status`).
- Bearbeitbar alles bei `draft`/`finalized`. Bei `sent`/`overdue`/`partial_payment`/`partial`/`paid` gesperrt: Nummer, Rechnungsdatum,
  Kunde, eigene Firma, Positionen, Steuer, Summen, Fälligkeit, Skonto, Bank, Zahlungsart, Währung, Käufer-USt-IdNr. (`/invoice/save`: **409** mit
  Klartext, nichts geschrieben; die Überweisung gilt in jeder Schreibweise als dieselbe – NULL, leer, `'58'`). Nur als **Berichtigung** änderbar: Zahlungshinweis (`PaymentTerms`), Anschrift, Bestellnummer,
  Leitweg-ID, Leistungsdatum, Leistungszeitraum. `cancelled` und Stornorechnung (`row_group`: `InvoiceKind='storno'` gilt als abgeschlossen): gar nichts.
  Unbekannter Status gilt als gesperrt.
- Geprüft gegen den gespeicherten Stand **in der Transaktion** (`BEGIN IMMEDIATE`, `UPDATE` trägt die Statusgruppe im `WHERE`).
  Unverändert Zurückgeschicktes ist kein Verstoß (Minor Units, Positionen Feld für Feld, `unit_display`, 0,19 = 19).
- **Die Maske überschreibt bei versendeter Rechnung nichts still:** zeigt gespeicherte Werte (auch Absender und Bank im Fuß, wie das PDF), holt nichts aus den Stammdaten, schickt
  nur geänderte Felder (kein `items`); der Server schreibt nur Abweichendes (`changed_open_fields`) – unverändert ändert keine Spalte
  (auch nicht `NULL` zu leer) und legt weder Fassung noch Protokoll an.
- Anschrift = Momentaufnahme; neu aus den Stammdaten **desselben** Kunden nur auf ausdrücklichen Wunsch (`refreshAddress`, mit alt →
  neu). Absender, Bank, Käufer-USt-IdNr. sind abgeleitet und werden bei Sperre nie neu geholt. Nennen die Stammdaten einen anderen Namen, zu dem die Nummer der
  Rechnung nicht gehört, lässt sich die Anschrift nicht übernehmen (`invoice_lock.other_buyer`): stornieren und neu ausstellen.
- **Status und `AmountDue` kommen nie vom Client:** neue Rechnung `draft` (oder `finalized`), `AmountDue` im Entwurf das Brutto, danach
  die Zahlungslogik.

## Berichtigen (`Database.correct_invoice`, `db/invoice_versions.py`)

- Keine eigene Schreibroute: `/invoice/save` mit Teil-Payload (Knopf „Berichtigen“, nach Rückfrage). Gesperrte Felder zuerst
  abgelehnt; ohne Abweichung passiert nichts (auch ohne `documentVersion`). **Das Leistungsdatum bleibt ein Datum:** unter den
  geänderten Angaben ISO, sonst `CorrectionInvalid` (400, vor dem Verschieben der Dokumente); unverändert (auch leer) ist kein Verstoß.
  Das Ende des Leistungszeitraums gilt mit dem Beginn, neu oder gespeichert (`normalize_service_end`): ein Ende, das kein Datum ist oder vor dem Beginn liegt, ein Beginn hinter dem
  gespeicherten Ende und ein Ende ohne Beginn sind ebenso `CorrectionInvalid`; ein Ende am Beginn ist kein Zeitraum (NULL, bei gleichem gespeicherten Wert ändert sich nichts).
  Protokoll „Leistungszeitraum (bis)“, Hinweis der Fassung „Leistungszeitraum“.
- In EINER Transaktion (`BEGIN IMMEDIATE`, Rechnung neu gelesen): geladene Fassung (`documentVersion`; `Invoices.DocumentVersion`, NULL =
  1) muss die aktuelle sein, sonst 409 (fehlt/veraltet: nichts geschrieben); PDF/XML nach `Fassungen/<ID>/` (`archive_sent_documents`)
  samt Fassung, Pfad (relativ zu `invoices/`), SHA-256 in `InvoiceDocumentVersions`, Pfade in der Rechnung geleert; je geändertes Feld
  eine Zeile `InvoiceCorrections` (`Action='correct'`; `refreshAddress`: je Anschriftsspalte); `DocumentVersion` +1. Scheitert
  Verschieben, `_archive_documents` oder Commit: Dateien zurück, 409, nichts geändert.
- Danach erzeugt `handlers._correct_invoice` das Dokument der neuen Fassung – nur, wenn eines abgelegt war (Import: kein Dokument).
  Scheitert das: Berichtigung bleibt, Antwort trägt Warnung, „PDF + E-Rechnung“ erzeugt nach.
- **Die berichtigte Fassung trägt einen Hinweis** (PDF: Zeile vor der Positionstabelle und „Fassung: n“; CII BT-22; UBL `cbc:Note`;
  TypeCode 380 und Nummer bleiben), abgeleitet aus dem Datenbankstand (`correction_notice`: `DocumentVersion` > 1 und Berichtigungen zur
  aktuellen Fassung, keine Rückkehr auf Entwurf danach), nicht aus einem Parameter. „Ersetzt die Fassung vom …“ = jüngster
  Protokolleintrag vor der ersten Berichtigung der aktuellen Fassung, der Berichtigung oder Versand ist, sonst `SentAt`, sonst entfällt
  der Teil. Zeiten UTC gespeichert, Ortszeit angezeigt.
- Die stornierte Rechnung bleibt ganz gesperrt. Eine Ersatzrechnung trägt daneben „Ersetzt die stornierte Rechnung …“ (beide Hinweise,
  der der Ersetzung zuerst).

## Statusübergänge (`db.invoice_lock.TRANSITIONS`)

- Auswahl bietet nur erlaubte Ziele; `set_invoice_status` lehnt den Rest ab (409; „bezahlt“ ohne Zahlung 400). Entwurf ↔ abgeschlossen frei.
- **Entwurf/abgeschlossen → versendet** ist der einzige Übergang, der die Forderung bucht und das Dokument erzeugt. Versendet ↔
  überfällig bucht und erzeugt nichts.
- Teilzahlung/bezahlt und Rückweg setzt die Zahlungslogik (`next_payment_status`); „bezahlt“ von Hand nur mit ≥ 1 Zahlung (Skonto);
  Rückweg bezahlt/Teilzahlung → versendet/überfällig von Hand nur ohne Zahlung. Versendet/überfällig → Entwurf/abgeschlossen
  („zurückholen“) nur ohne Zahlung: Forderung entfernt, Dokumente nach „Fassungen“. **Stand die Forderung schon in einem DATEV-Export**
  (`BookingExports`), fragt `set_invoice_status` zuerst nach: `409` mit `REOPEN_EXPORTED_QUESTION` und `confirm == 'exported'`, nichts
  geändert; erst `confirm_exported: true` (JSON-Wahrheitswert, sonst `InvalidRequest`) lässt es geschehen, die Seite fragt über
  `appConfirm` und schickt neu. Keine Sperre; ohne Export keine Rückfrage; die Ablehnungen (`REOPEN_*`) gehen ihr vor
  (`tests/test_reopen_after_export.py`).
- **Nach „storniert“ nur für Rechnungen ohne positiven Betrag** (Brutto ≤ 0), Art `cancel`: Forderung geht, solange keine Zahlung hängt
  und nur die der App. `check_transition` entscheidet am Betrag, den `set_invoice_status` in der Transaktion liest (Bedingung
  `NO_POSITIVE`; `check_transition`/`allowed_targets` nehmen `gross`, ohne Angabe positiv). Brutto > 0: `set_invoice_status(…,
  'cancelled')` lehnt mit 409 ab (storniert wird über „Stornieren“); Knopf nur bei Brutto > 0, „Storniert“ in der Auswahl nur bei ≤ 0.
- Storniert → versendet/überfällig („wiederbeleben“) nur ohne Stornorechnung: bucht die Forderung neu, lässt ein Dokument stehen; mit
  Stornorechnung 409. Die Stornorechnung ändert ihren Status nie (409).
- **Status, Forderungsbuchung und (beim Zurückholen) das Ablegen der Dokumente in EINER Transaktion** (`set_invoice_status`); nur das
  Erzeugen des Dokuments beim Versenden folgt danach (`handle_update_invoice_status`). **Jeder gelungene Wechsel steht im Protokoll**
  (`InvoiceCorrections`, `Action='status'`, selbe Transaktion; `_recalc_invoice` protokolliert nicht); `send` setzt `SentAt` beim ersten
  Versand. Konten, die das Buchen anlegen könnte, vorher in eigenen Verbindungen (`_receivable_accounts`), nie innerhalb.
- **Die App entfernt nur die Forderung, die sie selbst gebucht hat** (`_receivable_removal`: ohne `SourceGroup`, Wartekonto als
  Gegenkonto, keiner Bankbewegung zugeordnet) – beim Zurückholen, Storno von Hand (Brutto ≤ 0), Entfernen der letzten Zahlung einer von
  Hand stornierten Rechnung (`_drop_receivable`): nie ein Satz mit Quellklammer. Hängt eine importierte, von Hand gebuchte oder an
  eine Bankbewegung gehängte Forderung oder ein Zahlungssatz an der Rechnung, lehnt das Zurückholen ab (409); Stornieren, Storno von
  Hand, Zahlungsentfernen lassen sie stehen.

### Umzug der Zahlungen beim Versenden einer Ersatzrechnung

- Beim Versenden (`ReplacesInvoiceId`, Art `send`) **ziehen die Zahlungen der stornierten Rechnung um** – in derselben Transaktion, nach
  der Forderungsbuchung (`_payment_move_context` löst das Erlöskonto vorher in eigenen Verbindungen auf, `_move_replaced_payments`
  schreibt; `update_invoice_status` zieht nie um). Voraussetzung: gleicher Kunde, gleiche Währung, hinterlegtes Erlöskonto für den Satz
  der neuen Rechnung – sonst bleibt alles, der Hinweis sagt es. Bei Steuersatz je Position oder Stammdaten-Erlöskonto zieht nichts um.
- **Nach einer Erstattung zieht höchstens das verbleibende Guthaben um:** `movable_left` = alle Zuordnungen der stornierten Rechnung
  (auch negative des WISO-Imports: ziehen nie um, mindern das Guthaben) minus Erstattungen an der Stornorechnung, vor dem Umzug; je
  Zuordnung `min(Betrag, Rest der neuen Rechnung, movable_left)`, bei `<= 0` Ende, danach sinkt `movable_left`; der Rest bleibt an der
  stornierten Rechnung (`allow_cancelled`). Nie mehr erstattet als gezahlt; ohne Erstattung bremst `movable_left` nie.
- Umgezogen wird je Zuordnung (älteste zuerst, solange die neue Rechnung offen ist) und nur, was die App **genau so geschrieben hat**
  und sich eindeutig neu schreiben lässt (`_movable_payment`: Bankbewegung mit Zahlungseingang und SKR-Konto, nicht überbucht, ohne
  Sätze mit `SourceGroup`, genau eine Zuordnung zum Paar).
  - **Die Sätze müssen genau die von `_assign_in_tx` geschriebenen sein** (`_revenue_coa_if_as_written`, Vergleich mit `payment_rows`):
    Bestand („Bank an Debitoren“ + „Wartekonto an Erlöskonto“ oder Einzelsatz „Erlöskonto an Bank“, keiner mehr/weniger), Bankkonto,
    Konten in ihrer Rolle, Betrag, Datum, Steuerdatum, Empfänger, Währung, Kunde, Text, Steuersatz, Steuerbetrag (anteilig; der Rest nur
    bei voll bezahlter Rechnung: `_prorated_tax`, `_remaining_tax`), Debitoren-/Wartekonto = die der Forderung (`_receivable_sides`),
    keine Kategorie.
  - Dazu: kein Beleg/Verweis an den Sätzen (`_booking_attachments_exist`, `BOOKING_REFERENCES`, `_delete_booking_rows`); unter der Bewegung
    kein markierter Satz mit einer Beleg-Nr., die zu keiner ihrer Zuordnungen gehört, und kein Satz ohne Marke, der die Beleg-Nr. der
    Rechnung trägt oder Debitoren berührt; bei gleichem Steuersatz muss das Erlöskonto der Sätze das heute hinterlegte sein.
  - Sonst bleibt die Zuordnung liegen (der Umzug löschte die Sätze). Beurteilt wird jede Zuordnung gegen den Stand VOR dem ersten Umzug.
    Importe, überbuchte Bewegungen, geänderte Sätze bleiben; eine Sammelzahlung zieht nur mit dem Anteil der stornierten Rechnung um.
- Je Zuordnung: samt Sätzen entfernen (`_unassign`), neue Rechnung bekommt, was sie braucht (`_assign_in_tx`: Datum der Bankbewegung,
  Satz und Erlöskonto der neuen Rechnung; Steuer anteilig, schließender Teil den Rest), ein Rest wird an der stornierten Rechnung wieder
  zugeordnet (`allow_cancelled`, bisheriges Erlöskonto) = ihr Guthaben.
- **Je Zuordnung ein Savepoint:** Lässt sie sich nicht vollständig mit den erwarteten Beträgen neu buchen, geht er zurück (Zuordnung,
  Sätze, Replay-Log-Einträge unverändert), sie zählt als übersprungen, der Versand gelingt; nur ein unerwarteter Datenbankfehler lehnt
  den Versand ab (409, `PaymentMoveFailed` → `_Refusal`, nichts geändert).
- **Was geschah, nennt `hint`** (`StatusChange.payment_hint`) mit Grund (`MOVE_SKIP_REASONS`: Import, Bankkonto ohne SKR-Nummer,
  überbuchte Bewegung, Sätze ohne Marke, geänderte/ergänzte Sätze oder Beleg, eine Forderung direkt auf dem Erlöskonto (`zahlungen.md`), anderes Erlöskonto als hinterlegt, Sätze schon in einem
  DATEV-Export (Merkmal „exportiert“, `exported`), allein anderes Steuerdatum (`tax_date`: ein Export von vorher stempelte nur das Datum),
  mehrfach zugeordnete Bewegung, keine Bankbewegung mit Zahlungseingang, nicht neu buchbar; je Grund einmal, feste Reihenfolge, mit
  Gesamtbetrag). Ein Satz mit dem Merkmal „exportiert“ zählt als „hängt etwas dran“ (`_booking_attachments_exist`): Die Zuordnung zieht nicht
  um, und `_movable_payment` nennt `exported`, sobald ein Satz der Zuordnung (`_payment_children`) das Merkmal trägt (vor `tax_date`).
  Spätes Entfernen der Zahlung von Hand: nichts wandert zurück.

## Stornobeleg (`Database.cancel_invoice`, `db/invoice_storno.py`)

- **Route** `POST /invoice/cancel`, JSON `{"invoiceId", "date"}` (`invoiceId` streng Ganzzahl), in `_JSON_PATHS` und
  `_POST_ONLY_JSON_PATHS` (CSRF und Herkunft, GET 405). Knopf „Stornieren …“ nur bei Brutto > 0, mit Rückfrage und Stornodatum
  (vorbelegt heute, nicht vor Rechnungsdatum, nicht nach heute; trägt die Rechnung selbst ein späteres Datum, geht genau dieses).
- **Stornorechnung:** Nummer aus dem Kreis des **Jahres des Stornodatums** (`allocate_invoice_number`), Kopf der Ursprungsrechnung (auch Leistungszeitraum und
  Zahlungsart) ohne Fälligkeit und Skonto, `PaymentTerms` = `STORNO_PAYMENT_TEXT`, `InvoiceKind='storno'`, `CancelsInvoiceId`, Status `sent` mit `SentAt`,
  **Summen exakt negiert** (Minor Units × −1, nichts neu gerechnet), Positionen mit negativer Menge und positivem Einzelpreis,
  `AmountDue` = negatives Brutto. Die Ursprungsrechnung wird `cancelled`.
- Alles in EINER Transaktion (`BEGIN IMMEDIATE`: Prüfung, Nummer, Beleg, Positionen, Status, je eine Protokollzeile für beide Belege,
  Gegenbuchung, Neuberechnung) – ganz oder gar nicht, keine Nummer verbraucht. Konten der Forderung vorher in eigenen Verbindungen,
  erst wenn sich die Rechnung stornieren lässt.
- Abgelehnt mit Klartext, nichts geschrieben: Stornodatum kein ISO-Datum, vor dem Rechnungsdatum oder **in der Zukunft** (400;
  maßgeblich `_today()`, Ortsdatum des Servers, bei einer vordatierten Rechnung ihr Datum – sonst entstünde ein Nummernkreis 2062; nur Demodaten übergeben `today`); unbekannte
  ID/Angebot (404); Stornorechnung, Entwurf/abgeschlossen, schon storniert mit Stornorechnung, unbekannter Status, Brutto ≤ 0, schon
  eine Stornorechnung (409; eindeutiger Index auf `CancelsInvoiceId` zusätzlich). Verweis ins Leere (`ForeignKeyError`): Klartext, 409.
- **Die Forderung wird nie gelöscht:** Hat die App sie gebucht (`_is_app_receivable`, wie `_receivable_removal`, nur ohne Rücksicht auf
  Bankbewegung), bucht die Stornierung die **Gegenbuchung** („Debitoren an Wartekonto“ über `_book_receivable`, Form `transfer`,
  negativer Betrag und Steuer, Datum und Beleg-Nr. der Stornorechnung – für `receivable_condition` die Forderung einer Gutschrift);
  sonst (Import, Satz ohne Wartekonto, importierte/von Hand gebuchte Forderung) keine, Antwort trägt `hint`. Beleg mit Steuersatz je
  Position: je Satzgruppe.
- Zahlungen bleiben an der stornierten Rechnung. **Guthaben = Σ `InvoicePayments.Amount` über beide Belege des Paares**
  (`get_storno_credits`, `get_storno_credit`, `get_storno_credits_for_contact`, lesend); angezeigt wird das verbleibende
  (Rechnungsliste, beide Belegseiten, „Guthaben aus stornierten Rechnungen“ bei den offenen Posten des Kontakts: `storno_credits`, der
  Saldo zieht es ab).

### Erstattung (`Database.assign_storno_refund`, `db/invoice_payments.py`)

- Weg `POST /invoice/link-payment` mit der ID der Stornorechnung (`handle_link_invoice_payment` erkennt sie). Eine ausgehende
  Bankbewegung (Betrag < 0, Bankkonto mit SKR-Nummer) gleicht das Guthaben aus, zugeordnet **an der Stornorechnung** mit negativem
  Betrag; erstattet min(Guthaben, freier Rest, gewünschter Betrag auf Cent).
- Sätze (`payment_rows`, negativ): Datum, Steuerdatum, Empfänger, Währung der Bewegung, **Nummer der Stornorechnung** als Beleg-Nr.,
  Marke `invoice_payment`. Mit Gegenbuchung (`_receivable_sides`): „Bank an Debitoren“ + „Wartekonto an Erlöskonto“, sonst Einzelsatz
  „Erlöskonto an Bank“. Die folgenden Regeln zu Steuer und Erlöskonto gelten für den Beleg mit EINEM Satz.
- **Steuer:** nimmt zurück, was die Zahlungen an der stornierten Rechnung gebucht haben (`_allocations_tax`); gleicht die Erstattung das
  Guthaben aus: der Rest (Steuer der Zahlungen minus frühere Erstattungen), sonst anteilig (Cent, halb auf, nie mehr als der Rest).
  Ändern sich die Zahlungen nach der ersten Erstattung, kann die Summe um Cent abweichen.
- **Erlöskonto:** das der Zahlungen (`_payment_revenue_coa` über die markierten Sätze), wenn alle dasselbe tragen; bei **mehr als einem**
  (`refund_revenue_coas_differ`) wählt der Nutzer (`revenue_coa_id`, ein Erlöskonto, sonst Ablehnung; legt kein Konto an). Ohne
  markierte Sätze (Import) das für den Satz hinterlegte, sonst wählt der Nutzer. Erstattungssätze lehren kein Erlöskonto.
- Vorprüfung vor der Transaktion (eine abgelehnte Erstattung legt kein Konto an), Prüfung frisch in ihr; danach `_recalc_invoice`
  (Status der Stornorechnung ändert sich nie). Die Bankzeile bekommt nur den Kunden nachgetragen (Route, nicht DB-Schicht).
- **Entfernen** wie jede Zuordnung: Forderung und Gegenbuchung bleiben, das Guthaben ist wieder da. Entfernen einer **Erstattung** bleibt
  auf allen Wegen frei.
- **Das Guthaben wird auf keinem Weg der Oberfläche negativ:** Jeder Weg, der eine **Zahlung** an einer stornierten Rechnung mit
  Stornorechnung entfernt, fragt vor dem ersten Schreiben in seiner Transaktion `_refund_removal_blocker`: bliebe von den Zuordnungen
  beider Belege weniger als 0, lehnt `PaymentRemovalRefused` ab.
  - **Paar mit Steuersatz je Position:** zusätzlich je Satz (mehr Betrag/Steuer erstattet als gezahlt, Satz ganz erstattet ohne ganze
    Steuer, Satz ohne Zahlung erstattet): `MIXED_REMOVAL_REFUSED` mit Satz und Nummer der Stornorechnung – genau der Stand, in dem
    `split_payment` die nächste Erstattung ablehnte (`tax_groups.booked_fault`, `refund_pool`; `_mixed_booked` ohne die entfernten
    Zuordnungen: `_unbalanced_rate_after_removal`). Gilt, wenn die stornierte ODER die Stornorechnung das Kennzeichen trägt; nicht
    lesbarer Stand (`MixedNotBookable`): nur die Summe.
  - Wege: Rechnungsseite (`unassign_invoice_payment`, 409), ✕ im Bank-Editor, `remove_assignment_for_child`, `delete_transaction`,
    `/transactions/delete`. `_unassign` selbst prüft nichts (der Umzug braucht es so).
  - Der Editor prüft **alle** entfernten Zeilen zusammen beim Planen (`_plan_split_rows` → `Database.split_removal_blocker`, lesend, ein
    nur abgehängter Satz zählt nicht): 400 vor dem ersten Schreiben. Das Speichern des Editors ist EINE Transaktion (`save_bank_with_rows`,
    `buchungen.md`), die Einzelprüfung bleibt zusätzlich. Die Löschroute leitet mit Grund auf `/transactions?err=`.
  - Prüfliste: `refund_exceeds_credit` für Eingriffe an der App vorbei (bei Paar mit Steuersatz je Position dazu `rate_refund_mismatch`).
- Die Seite der Stornorechnung zeigt den Kasten „Erstattung“ (`_outgoing_box_html`; dieselben Bausteine tragen den Kasten „Auszahlung“ einer Rechnung mit negativem Betrag:
  `zahlungen.md`). Die EÜR nimmt den Erlös am Tag der Erstattung zurück, das Dashboard zählt
  die Bankbewegung als Ausgabe.

### Stornorechnung: Sperre und Dokument

- **Der Stornorechnung lässt sich keine Zahlung zuordnen** (`payment_blocker`, `assign_invoice_payment`, `_link_payment`;
  nie Kandidat, nie offener/überfälliger Posten – ihre Zuordnung ist allein die Erstattung); die Zahlungslogik ändert ihren Status nie.
- **Sie ist ganz gesperrt:** Status (409), Speichern, Berichtigen, Löschen, Kopieren – jede Abweichung: „Stornorechnung: Sie lässt sich
  nicht ändern.“, unverändertes Speichern ändert nichts. Seite schreibgeschützt, nennt die Ursprungsrechnung. Rechnungsliste: Status
  „Stornorechnung“, negative Beträge, in keiner Statistik-Summe.
- **Dokument:** Typ 381 – CII mit `ram:InvoiceReferencedDocument` (BT-25/BT-26) und BT-22 „Storno zu Rechnung … vom …“; UBL `CreditNote`
  mit `cac:BillingReference`, `cbc:CreditedQuantity`, ohne `cbc:DueDate` (`export/xrechnung_invoice.py`). Im XML **positive** Beträge
  (das Modell negiert genau einmal), im PDF die gespeicherten negativen, Titel „Stornorechnung“; kein Berichtigungs-Hinweis. Das
  Dokument der Ursprungsrechnung bleibt unangetastet. Erzeugt nach dem Commit (`handle_invoice_cancel`; Fehler lässt die Stornierung
  stehen, `warning`). Der E-Mail-Versand nennt sie „Stornorechnung“ und fordert nichts an.

### Neu ausstellen (`Database.create_replacement_draft`)

- `POST /invoice/reissue`, JSON `{"invoiceId"}`, in `_JSON_PATHS` und `_POST_ONLY_JSON_PATHS`. „Stornieren und neu ausstellen …“ schickt
  `reissue: true` an `/invoice/cancel`; ein Wert, der kein Wahrheitswert ist, ist eine ungültige Anfrage, bevor etwas geschieht.
- Zu einer stornierten Rechnung **mit** Stornorechnung entsteht ein Entwurf: Kopf und Positionen der stornierten (positiv, nichts neu
  gerechnet; Leistungsdatum und -zeitraum, Zahlungsart, Zahlungshinweis, Skonto übernommen), Nummer aus dem Kreis des Jahres von heute (`_today()`), heutiges Datum,
  Fälligkeit um dasselbe Zahlungsziel verschoben (sonst leer), Status `draft`, `Invoices.ReplacesInvoiceId`; kein Protokolleintrag.
- **Höchstens eine Ersatzrechnung je stornierter Rechnung** (Prüfung in der `BEGIN IMMEDIATE`-Transaktion, kein eindeutiger Index).
  Abgelehnt, nichts geschrieben, kein Zähler verbraucht: unbekannte ID/Angebot (404); Stornorechnung, nicht stornierte, stornierte ohne
  Stornorechnung, schon ersetzte, Kreis ohne brauchbare Nummer, Speicherfehler (409).
- „Stornieren und neu ausstellen“: Der Entwurf ist eine zweite Transaktion; scheitert er, bleibt die Stornierung stehen, `warning`.
  „Als neu kopieren“ (`copy_from`) setzt nie `ReplacesInvoiceId`.
- **Dokument:** „Ersetzt die stornierte Rechnung … (Stornorechnung …)“ (PDF fette Zeile vor der Tabelle; CII BT-22; UBL `cbc:Note`;
  TypeCode 380) aus dem Datenbankstand (`replacement_note`), nicht aus einem Parameter.
- **Nachträglich stornieren:** Von Hand stornierte Rechnung ohne Stornorechnung mit Brutto > 0: „Stornorechnung nachträglich erstellen
  …“ (`cancel_invoice` auf Status `cancelled`: Rechnung bleibt mit Status und Protokoll; Gegenbuchung nur bei stehender Forderung der
  App, sonst `hint`; Prüfliste `legacy_cancelled_open`). Danach kein Wiederbeleben.

## Nummern

- **Rechnungsnummer beim ersten Speichern** (`allocate_invoice_number`, `release_invoice_number`, `peek_next_number` in
  `db/numbering.py`): vergeben in der Transaktion des Speicherns (auch Entwurf, Angebot → Rechnung); Zähler rückt dort vor (gelesen und
  geschrieben in `BEGIN IMMEDIATE`, kein `RETURNING`: ältere SQLite-Versionen); scheitert das Speichern, ist sie nicht verbraucht.
- Der Vorschlag der Maske ist genau diese Nummer, auch ohne Kreis des Jahres (derselbe Rechenweg: `_started_target`, `_next_free_number`).
  **Die Nummer im Feld zählt nur als Vorschlag, solange sie unverändert bleibt:** Die
  Maske schickt ihn mit (`numberSuggestion`); ist sie beim Speichern genau er, vergibt der Server frisch und nennt sie in der Antwort
  (`invoice_number`).
- **Vergeben wird nach dem Jahr des Rechnungsdatums** (`_target_range`, für Belege dieselbe Funktion): Fehlt der Kreis des Jahres, zählt eine
  Vorlage **ohne Jahreszahl im jüngsten Kreis weiter** – ein zweiter vergäbe dieselben Nummern noch einmal. Sonst entsteht er (Buchstabe, Zusatz,
  Vorlage des jüngsten) und beginnt hinter der größten Nummer, die es zu seiner Vorlage schon gibt (`_used_running`). Eine
  eigene Nummer, die zur Vorlage eines Kreises passt, hebt dessen Zähler, nie nach unten und höchstens bis `MAX_RUNNING` (999 999 999; eine größere
  gilt als Text). Statuswechsel und spätere Änderungen zählen nie.
- **Eine Nummer, unter der schon eine Rechnung versendet war, vergibt die App nie wieder** (`_next_free_number`; Ausnahme: *Bestand leeren*, siehe „Fassungen“): auch nicht, wenn die Rechnung
  gelöscht und der Zähler von Hand zurückgesetzt ist. Woher sie es weiß: aus dem Protokoll (`SENT_ROWS_SQL`: Berichtigung, Wechsel in einen versendeten
  Status oder aus ihm); kennt es den Versand nicht, trägt das Löschen die Zeile nach (`_keep_sent_number`). Verglichen wird, was auf dem Papier dieselbe
  Nummer wäre: ohne Leerraum außen, ohne Groß-/Kleinschreibung. Eine von Hand eingetragene Nummer prüft das nicht. `tests/test_number_ranges.py`
- **Mehrere Kreise einer Art in einem Jahr:** Vergeben wird aus dem ersten nach Buchstabe und Zusatz; die Seite der Nummernkreise nennt ihn und zeigt bei den übrigen
  „keine neuen Nummern“ (`number_range_outlook`; „Nächste Nr.“ ist die Nummer, die wirklich kommt).
- **Das Formular eines Kreises** (`handle_update_number_range`) schreibt den Zähler nur, wenn der Nutzer ihn geändert hat (`loaded_number` ist der Stand beim
  Öffnen): Ein älteres Fenster setzt ihn sonst zurück, und Nummern kämen doppelt. Hat er seither weitergezählt und soll geändert werden, lehnt es ab, ebenso ein leeres Feld. Einen Kreis,
  den es schon gibt (`NumberRangeExists`), meldet die Seite. Alles andere vergleicht der Änderungsstand (`oberflaeche.md`); der Zähler gehört nicht dazu.
- **Leerraum außen gehört zu keiner Nummer:** Das Speichern schneidet ihn ab, und ein Kreis bildet und erkennt seine Nummern ohne ihn (`_apply_number_format`, `_number_in_range`), auch die der Belege.
  Der Zusatz im Kreis bleibt, wie er eingegeben ist: Steht er vor der Nummer, trennt sein Leerzeichen.
- **War die Rechnung schon einmal versendet** (`Database.was_sent_before`), ist die Nummer auch im Entwurf gesperrt (409; Feld
  `readonly`; eine nur durch Leerraum abweichende Nummer bleibt unberührt).
- `invoiceId` liest `/invoice/save` als Ganzzahl (`"1"` und `1.0` gelten; `"01"`, `1.5`, `true` sind 400): Der Ordner `Fassungen/<ID>`
  heißt nach der Zahl.
- Eine Formatvorlage braucht **genau einen Zähler** (`{n}`, `{nn}`, `{nnn}`, `number_format_error`): sonst Ablehnung beim Speichern eines
  Kreises; ein Altbestand mit anderer Vorlage lässt den Vorschlag leer (`peek_next_number` wirft nie) und das Speichern mit
  `NumberRangeError` scheitern, nie die Seite. Die Meldung nennt die Art des Belegs („Rechnungsnummer“, „Angebotsnummer“: `DOCUMENT_NUMBER_NAMES`).
- **Angebote auf demselben Weg** (`allocate_document_number(conn, 'quote', Datum, requested)`; `allocate_invoice_number` ist dieselbe
  Funktion für `'invoice'`): Kreis der Art `quote` entsteht beim ersten Speichern (Buchstabe `A`, `DOCUMENT_LETTERS`). `/quote/save` antwortet
  `{success, quote_id}`, dazu `quote_number`, wenn ein neues Angebot eine andere Nummer bekam als die geschickte (die Maske zeigt und meldet sie). Löschen eines Angebots gibt
  die Nummer nicht zurück, Ändern fasst den Zähler nie an.
  `tests/test_quote_numbering.py`.

## Entwurf löschen, Angebot umwandeln

- **Entwurf löschen** (`POST /invoice/delete?id=`, `Database.delete_draft_invoice`): nur `draft`, ohne zugeordnete Zahlung und Forderung,
  in einer Transaktion; Ablehnung mit Grund (`err`). Ein Quellangebot `converted` ohne weitere Rechnung geht auf den Status vor der Umwandlung zurück (`Invoices.QuoteStatusBefore` des Entwurfs, gelesen über
  `restored_quote_status`; Bestand und Unlesbares: `accepted`). PDF/XML
  gehen danach mit – nur im Dokumentordner, nur wenn kein anderer Beleg darauf verweist, nie in
  „Fassungen“ (`invoice_files.delete_document`, `remove_document_file`). Ein abgeschlossener Entwurf wird erst auf Entwurf zurückgesetzt.
- **Angebot löschen** (`POST /quote/delete?id=`, `handlers.handle_delete_quote`): in jedem Status, auf demselben Weg – die abgelegte PDF geht mit, und die Rückfrage sagt es (`DELETE_QUOTE_QUESTION`).
  Beides läuft nie neben dem Erzeugen (`one_at_a_time`). Eine PDF aus einem früheren Jahr, die das Neuerzeugen stehen ließ, kennt die Datenbank nicht: Sie bleibt. `tests/test_document_files.py`
- **Angebot → Rechnung** (`convert_quote_to_invoice`): einmal je Angebot, nur aus Entwurf/versendet/angenommen (`UPDATE … WHERE Status IN
  (…)` in einer Transaktion). Ein Angebot **bleibt „umgewandelt“, solange es eine Rechnung daraus gibt**: `/quote/status`
  (`set_quote_status`) und `/quote/save` (`QUOTE_STAYS_CONVERTED_SQL`) lassen den Status nicht verlassen. Umgekehrt wird es das nur mit einer Rechnung, nie von Hand
  (`QUOTE_BECOMES_CONVERTED_SQL`; ein neues Angebot mit diesem Status beginnt als Entwurf); die Seite bietet Umwandlung und Status nur an, wo der Server sie zulässt.
  Fälligkeit und Zahlungshinweis (übliches Ziel ab heute), das einzige Bankkonto mit IBAN (`payment_terms.new_invoice_payment`) und die Leitweg-ID des Angebots, sonst die des
  Kunden, schreibt schon die Umwandlung: Die Maske zeigt an der neuen Rechnung nichts, was nicht gespeichert ist. `tests/test_quote_to_invoice_defaults.py`

## Fassungen (`export/invoice_files.py`)

- Geht eine versendete Rechnung zurück auf Entwurf/abgeschlossen oder wird berichtigt, **verschiebt** `archive_sent_documents` PDF und
  XML nach `invoices/<Jahr>/Fassungen/<ID>/<bisheriger Name> – versendet bis <JJJJ-MM-TT>.<pdf|xml>`:
  - nie überschreiben (Zähler am vergebenen Namen), nie löschen; nur Dateien im Dokumentordner, die kein anderer Beleg führt; was schon
    in „Fassungen“ liegt, wird nie weiterverschoben; zeigt der gespeicherte Pfad woandershin, wird zusätzlich die Datei am Schema
    abgelegt; `PDFPath`/`XMLPath` geleert.
  - Zurückholen: `DocumentVersion` +1 (nur wenn eine Datei abgelegt wurde); `InvoiceDocumentVersions` hält Fassung, Pfad, SHA-256 (Anlass
    `reopened`, beim Berichtigen `corrected`).
  - Scheitert ein Verschieben: Verschobenes zurück, Zurückholen abgelehnt (auch bei scheiterndem Commit). Erneutes Versenden erzeugt
    eine neue Datei am Schema; die Fassung bleibt.
- **„War schon versendet“** (`Database.was_sent_before`, auch in einer Transaktion): `SentAt` gesetzt, ODER das Protokoll kennt einen
  Statuswechsel aus einem versendeten Status, ODER eine Datei liegt in `Fassungen/<ID>` in irgendeinem Jahresordner
  (`export.invoice_files.was_sent_before`). `delete_draft_invoice` gibt die Nummer dann **nie** frei (Lücke bleibt, auch ohne abgelegte
  Datei), die Rückfrage beim Löschen sagt es.
- Der Ordner liegt unter `invoices/` und ist Teil von Sicherung und Wiederherstellung (`tests/test_invoice_versions.py`).
- *Bestand leeren* (`sicherung.md`) löscht alle Rechnungen und Angebote samt `InvoiceCorrections`/`InvoiceDocumentVersions` und ihre
  Dateien über `remove_document_file`; seit 2.11.4 räumt das Leeren danach den ganzen Datenordner auf, auch „Fassungen“ (IDs werden
  trotzdem nie neu vergeben, die Sicherung davor enthält alles). Die Zähler gehen auf 0:
  Dort wird auch die Nummer einer versendeten Rechnung wieder frei (Entscheidung des Owners für dieses Werkzeug der Anfangszeit).
