# Echte Firebird-Dateien: Satzversionen nicht abgeschlossener Vorgänge

`firebird3_open_tx_4k.fdb.gz` (Seitengröße 4096) und `firebird3_open_tx_8k.fdb.gz` (8192) sind **echte
Firebird-3.0-Dateien** (ODS 12, von Firebird selbst geschrieben), keine mit `tests/fdb_builder.py` gebauten.
Sie zeigen, wie eine WISO-Datenbank aussieht, wenn man sie kopiert, **während WISO geöffnet ist** oder
nicht sauber beendet wurde: Sätze tragen Versionen einer Transaktion, die nie abgeschlossen wurde.

So sind sie entstanden (die `.sql`-Dateien sind die Dokumentation, ohne Firebird nicht ausführbar):

1. `*.create.sql` – Datenbank anlegen, Tabelle `T` (`ID`, `TXT`, `AMOUNT`, in der 4k-Datei dazu `WIDE VARCHAR(12000)` und
   `MEMO BLOB`), Zeilen einfügen und mit `COMMIT` abschließen (in der 4k-Datei danach noch eine abgeschlossene Änderung).
2. `*.open.sql` – in einer **zweiten Verbindung** Änderungen, Löschungen und neue Zeilen, ohne `COMMIT`. Diese Verbindung
   blieb offen, während die Datei kopiert wurde.

Der Inhalt ist erfunden (Texte wie „eins unveraendert“, Zufallszeichen in `WIDE`); es stehen keine echten Daten darin.

`expected.json` nennt je Datei den Inhalt von `T` in zwei Lesarten: `committed` ist der abgeschlossene Stand – was der Leser
liefern muss –, `as_stored_today` das, was ein Leser liefert, der einfach die oberste Version jedes Satzes nimmt.
`WIDE` steht dort als Länge und SHA-256. In beiden Dateien ist die offene Transaktion die Nummer 9; die 4k-Datei
enthält 8 Sätze aus nicht abgeschlossenen Vorgängen, die 8k-Datei 3.

Die Tests (`tests/test_wiso_fdb_committed_versions.py`) entpacken die Dateien nach `tmp_path`.

## Texte und Zeigerseiten

`firebird3_blobs_4k.fdb.gz` (Firebird 3.0, Seitengröße 4096, Inhalt erfunden) zeigt, was ein selbst gebauter Bestand nicht zeigt; angelegt mit
`firebird3_blobs_4k.create.sql`:

- Tabelle `A` braucht so viele Seiten, dass sie zwei Zeigerseiten hat. Danach sind die Sätze 740 bis 800 gelöscht: Die erste Zeigerseite nennt nur noch 752
  statt 808 Seiten. `MEMO` ist ab Satz 700 gefüllt (`Memo <ID>` und 300-mal `xyz`).
- Tabelle `B`, `MEMO`: Satz 1001 aus 8000 Segmenten zu je einem Zeichen (dazu je zwei Bytes für die Länge), 1002 aus einem Segment, 2001 und 2002 als
  Strom ohne Segmente (über den Python-Treiber geschrieben, SQL kann das nicht).

`tests/test_wiso_fdb_completeness.py` prüft daran außerdem, dass in einer ganzen Datei keine Seite als fehlend gilt.
