CREATE DATABASE '<Ordner>/firebird3_blobs_4k.fdb' PAGE_SIZE 4096;
CREATE TABLE A (ID INTEGER NOT NULL, WIDE VARCHAR(3600), MEMO BLOB SUB_TYPE TEXT);
CREATE TABLE B (ID INTEGER NOT NULL, MEMO BLOB SUB_TYPE TEXT);
COMMIT;
SET TERM ^;
/* Tabelle A: ein Satz je Seite, mehr Seiten, als eine Zeigerseite nennt (808); jeder Satz ab 700 mit einem Text */
EXECUTE BLOCK AS DECLARE i INT = 1; BEGIN
  WHILE (i <= 860) DO BEGIN
    INSERT INTO A (ID, WIDE, MEMO) VALUES (:i, LPAD('', 3600, 'abcdefghijklmnopqrstuvwxyz0123456789'), IIF(:i >= 700, 'Memo ' || :i || LPAD('', 900, 'xyz'), NULL));
    i = i + 1;
  END
END^
/* Tabelle B: ein Text aus vielen kleinen Segmenten (je ersetztem Zeichen zwei) und einer in einem Stück */
EXECUTE BLOCK AS DECLARE m BLOB SUB_TYPE TEXT; BEGIN
  m = CAST(LPAD('', 8000, 'ab') AS BLOB SUB_TYPE TEXT);
  INSERT INTO B (ID, MEMO) VALUES (1001, REPLACE(:m, 'a', 'x'));
  INSERT INTO B (ID, MEMO) VALUES (1002, 'ein Segment');
END^
SET TERM ;^
COMMIT;
/* die Seiten am Ende der ersten Zeigerseite werden leer: Sie nennt danach weniger als 808, die zweite bleibt */
DELETE FROM A WHERE ID BETWEEN 740 AND 800;
COMMIT;
SELECT COUNT(*) FROM A;
COMMIT;
