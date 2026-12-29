# Docker, CI und Release

## Docker und Release

- Image `nobsevomberg/ubuchhaltung` auf Docker Hub und `ghcr.io/nobsevomberg/ubuchhaltung` (`.github/workflows/docker-publish.yml`); die Unraid-Vorlage und die Beispiele der Doku ziehen von Docker Hub. **Ein Versionssprung in `version.py` ist der Release:** Kommt auf `main` eine Version ohne Tag an, baut der Workflow nach den Tests `:X.Y.Z`, `:X.Y`, `:X`, `:latest`
  und legt Tag + GitHub-Release an. Ohne neue Version nur `:edge`. Folge: reine Doku-/CI-Änderungen ohne Versionssprung mergen; jede App-Änderung bekommt ihren PATCH-Sprung und wird mit dem Merge veröffentlicht.
- **Zwei Orte, ein Image:** Mit der Variable `DOCKERHUB_USERNAME` und dem Secret `DOCKERHUB_TOKEN` im Repo geht dasselbe Image mit denselben Tags zusätzlich nach Docker Hub (`docker.io/<Benutzer>/ubuchhaltung`);
  ohne beides, etwa in einem Fork, bleibt es bei ghcr.io, mit nur einem von beiden scheitert der Lauf. Grund: Die Community Applications von Unraid zeigen als Download-Zahl die Pulls des Docker-Hub-Repositorys.
  Das Token geht nur in die Anmelde-Action, der Benutzername wird vor seiner Verwendung geprüft (`tests/test_workflow_docker_hub.py`). Ein abgelaufenes Token lässt den Lauf scheitern – dann entsteht weder Image noch Release.
- **Release-Images neu bauen** (Sicherheitsupdates des Basis-Images, neuer Ort): den Workflow unter *Actions → Run workflow* auf `main` starten. Er baut `:X.Y.Z`, `:X.Y`, `:X`, `:latest` der aktuellen Version neu und legt keinen zweiten Release an.
  Einen alten Lauf erneut auszuführen ergibt nur `:edge`.
- **Unraid Community Applications:** Dieses Repo ist bei Unraid das eine Vorlagen-Repository des Kontos (Unraid empfiehlt eines je Konto, kein zweites). `ca_profile.xml` und die Vorlage von uBuchhaltung (`unraid-template.xml`) liegen im Stamm,
  die Vorlagen weiterer Projekte unter `templates/` – dort `templates/uimmo.xml` für uImmo (Quelltext und Image in `NobseVomBerg/uImmo`, eine gleichlautende Kopie liegt dort als `unraid-template.xml`). Jede Vorlage nennt in `<TemplateURL>` ihre eigene Rohadresse in diesem Repo;
  Bilder nur von GitHub. `ca_profile.xml` beschreibt alle Apps des Repos (`tests/test_workflow_docker_hub.py`). Geprüft wird über das Portal `ca.unraid.net` (Meine Einsendungen).
- Container-Standardport 2824; Betriebsdoku in `DEPLOYMENT.md`.
- **Im Container** (`tests/test_container_files.py`) gehört dem App-Benutzer nur `/app/data`; den Programmcode samt Bytecode kann er lesen, nicht ändern. Python ersetzt die Shell des Startskripts und ist der erste Prozess, als root gestartet (`setpriv`) wie mit `--user`: Nur so erreicht `docker stop` die App (`sicherheit.md`, „Ende“).
  Der Healthcheck fragt eine feste Datei ohne Anmeldung ab, nie eine Seite, die rechnet.

## Workflows

- **Actions sind auf einen Commit festgelegt** (`uses: …@<40 Hex-Zeichen>  # vX.Y.Z`, in ALLEN Workflows, auch dem für Image und Release). Aktualisieren: neuen Commit des Versions-Tags eintragen
  (`git ls-remote https://github.com/<action> refs/tags/vX.Y.Z`), Kommentar mitziehen; je Action derselbe Commit in allen Workflows (`tests/test_workflow_pins.py`).
- Jeder Job hat eine Zeitgrenze (`timeout-minutes`, höchstens 60; `tests/test_container_files.py`): Ein Lauf, der hängt, belegte sonst sechs Stunden lang einen Rechner.
- Jeder Push (alle Branches) → `.github/workflows/tests.yml`: Anonymisierungs-Guard + pytest (Python 3.13, wie das Docker-Image – die Mindestversion).
- **Das Image läuft einmal, bevor es jemand bekommt** (Job `image` derselben Datei): bauen, starten, von außen abfragen, `docker stop` – wie vorgesehen und so eng, wie `DEPLOYMENT.md` es beschreibt (`--user`, schreibgeschützt, ohne Capabilities). Rot heißt: Es antwortet nicht, läuft nicht als App-Benutzer, die App findet kein 7-Zip, der Programmcode ist beschreibbar, oder es endet nicht mit 0.
  `docker-publish.yml` baut und verteilt nur; ein PR mit rotem `image` kommt nicht auf `main`.
- **Validator im Zwischenspeicher** (Job `einvoice` derselben Datei, `rechnungen.md` Abschnitt Dokumente): Die Mustang-JAR kommt über `actions/cache` (Pfad `mustang.jar`, Schlüssel `mustang-<Version>-<SHA-256>`);
  von Maven Central wird nur bei einem Fehltreffer geladen (ein Lauf scheiterte dort einmal an HTTP 429). **Die SHA-256-Prüfung läuft immer, auch nach einem Treffer** – der Zwischenspeicher ersetzt sie nie
  (`tests/test_workflow_mustang_cache.py`). Neue Version = neue Prüfsumme = neuer Eintrag.
- **Testdaten im Arbeitsspeicher:** `tests.yml`, `docker-publish.yml`, `tests-python-versions.yml` legen vor pytest `data/tests` als Verweis nach `/dev/shm` – ein Verweis statt `--basetemp`, damit `tests/conftest.py` zuständig bleibt und
  `tests/test_test_isolation.py` nicht übersprungen wird. Die Schritte sind in den drei Workflows kopiert; `tests/test_workflow_test_steps.py` hält sie gleich. Lokal hilft derselbe Verweis, wenn die Platte bei `fsync` bremst
  (unter Linux mit ext4: ganze Suite auf der Platte nach 59 min abgebrochen, im Arbeitsspeicher mit `-n 8` rund 4 min); nach einem Neustart ist `/dev/shm` leer – `mkdir -p /dev/shm/ubuchhaltung-tests`, zurück mit `rm data/tests`.
- **Vier Prozesse in der CI:** `pytest-xdist` (`requirements-dev.txt`), Aufruf `python -m pytest -q -rs -n 4`. Das `-n` steht nur im Aufruf der drei Workflows, nie in `pytest.ini` (lokal bleibt `python -m pytest` ein Prozess ohne Plugin;
  `tools/project_stats.py` zählt mit `pytest --collect-only` ohne Worker). Worker-Zuordnung ist Zufall – jeder Test hält sich an: eigene Datenwurzel (`tmp_path`; `_isolated_data_root`), Server nur auf Port 0,
  keine festen Dateinamen außerhalb von `tmp_path`, kein Zustand für den nächsten Test, Test-IDs in jedem Prozess gleich (nie Uhr oder Zufall in `parametrize`, sonst bricht xdist ab).
  Jeder Worker hat ein eigenes `--basetemp` (`pytest-N/popen-gwK/`) und räumt nur seine Tests; der Wächter über das echte `data/` (`tests/conftest.py`) läuft je Worker, `tests/test_test_isolation.py` auch dort ohne Skip.
- **Nach einer späten Änderung an `server/app.py` oder an gemeinsamem Code läuft vor dem PR die ganze Suite**, nicht nur die betroffenen Dateien – Nachbauten des Servers in den Tests (z. B. `_FakeHTTPD` in `tests/test_layout.py`) fallen sonst erst in der CI auf.
- Abhängigkeiten stehen nur mit Untergrenzen in `requirements*.txt`, das Basis-Image ohne Digest – bewusst, sonst kämen ohne regelmäßige Pflege keine Sicherheitsupdates an. Die festen Commits der Actions brauchen dafür gelegentlich ein Update von Hand.
- Neuere Python-Versionen: `.github/workflows/tests-python-versions.yml` wöchentlich und per `workflow_dispatch`, ganze Suite je Version; neue Version dort in der Liste ergänzen. Der Schritt „Python-Build nennen“ loggt, ob `_decimal` kompiliert ist
  (ohne: `decimal` ~10× langsamer). Zeitgrenze `RATE_PROOF_SECONDS` in `tests/test_receipt_reading_text.py`: 5 s mit, 60 s ohne `_decimal` – ein Test, der fast nur rechnet, braucht diesen Spielraum.
- **CLA-Zustimmung** (`.github/workflows/cla.yml`, `.github/workflows/cla-trigger.yml`, `tools/cla_check.py`, nur Standardbibliothek): Zustimmung je Pull Request per Kommentar mit dem Satz aus `CLA.md` samt Fassung in eigener Zeile – vom PR-Eröffner und jedem weiteren Commit-Autor.
  Das Skript setzt den Status „CLA-Zustimmung“ am letzten Commit und hält die Zustimmung in einem eigenen Kommentar fest; Inhaber und Bot-Konten ausgenommen.
  - Zwei Workflows, kein `pull_request_target` (GitHub sperrt es in öffentlichen Repositorys standardmäßig): `cla-trigger.yml` („CLA-Anstoß“) läuft bei `pull_request` (`opened`, `reopened`, `synchronize`), hat keine Rechte (`permissions: {}` oben und im Job) und tut nichts – ein Schritt `true`, kein Checkout, keine Action.
    Sein Start und sein Ende (`workflow_run`, Typen `requested` und `completed`) stoßen `cla.yml` an; deren zweites Ereignis ist `issue_comment`. Ein `workflow_run`-Lauf nimmt die Workflow-Datei immer vom Standard-Branch und läuft im Kontext des Repositorys, auch bei Pull Requests aus Forks.
    Der Name des Anstoß-Workflows steht in `cla.yml` unter `workflow_run` und muss mit dessen `name:` übereinstimmen (`tests/test_cla_check.py`, Teil 7).
  - Bei `workflow_run` kommt der Pull Request aus der API, nicht aus dem Ereignis: Das Skript nimmt daraus nur `workflow_run.head_sha` (genau 40 Hex-Zeichen) und sucht über die API die **offenen** Pull Requests dieses Repositorys, deren `head.sha` genau dieser Wert ist (Seiten zu 100, höchstens 10 Seiten – `MAX_PULL_PAGES`; mehr ist ein Fehler, kein stilles Übersehen).
    `workflow_run.pull_requests` bleibt unbenutzt (bei Forks leer). Jeden gefundenen Pull Request prüft es wie bei einem Kommentar, frisch über die API; der Status geht an den Kopf-Commit, den die API für ihn nennt, nie an den Wert aus dem Ereignis.
    Kein offener Pull Request mit diesem Kopf, oder ein auslösender Lauf, der nicht von `pull_request` stammt: nichts zu prüfen (Ende mit 0).
  - Der Status eines Commits ist das schlechteste Ergebnis aller offenen Pull Requests mit diesem Kopf – bei einem Kommentar samt dem Pull Request des Ereignisses, auch wenn er geschlossen ist – und wird je Lauf genau einmal geschrieben (Reihenfolge der Zustände: `STATE_ORDER` in `tools/cla_check.py`).
  - Der Lauf hat Schreibrechte (`workflow_run`, `issue_comment`) und läuft **nie mit Code aus dem Pull Request**: ausgecheckt wird nur der Standard-Branch; Werte aus dem PR gehen nie in eine Shell-Zeile, Text daraus (Kommentare, Titel, Branchnamen)
    nie in Ausgabe, Status oder Kommentar – nur Nummern und bereinigte Anmeldenamen (`safe_login`). **Nicht aufweichen.**
  - Ändert sich `CLA.md`, bekommt es eine neue Fassungsnummer; der Satz in `CONTRIBUTING.md` und `.github/pull_request_template.md` zieht mit (`tests/test_cla_check.py`).
