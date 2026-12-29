# uBuchhaltung als Container.
#   Fertiges Image:  nobsevomberg/ubuchhaltung (Docker Hub), ghcr.io/nobsevomberg/ubuchhaltung   (Build via GitHub Actions)
#   Selbst bauen:    docker compose up -d --build        (siehe compose.yaml)
FROM python:3.13-slim

# 7-Zip für Datensicherung (.7zip) und Log-Kompression; ohne 7-Zip fiele die
# App auf .zip/.gz zurück. Das Debian-Paket "7zip" liefert das Binary 7zz.
RUN apt-get update \
    && apt-get install -y --no-install-recommends 7zip \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Abhängigkeiten zuerst kopieren: eigener Layer, bleibt bei Code-Änderungen im Cache
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Anwendungscode (Ausschlüsse in .dockerignore – u.a. data/ und seed_data/private/)
COPY . .

# Standardport 2824 = "BUCH" auf der Telefontastatur; im Container auf allen
# Interfaces lauschen
ENV UBUCHHALTUNG_HOST=0.0.0.0 \
    UBUCHHALTUNG_PORT=2824 \
    PYTHONUNBUFFERED=1

# Zeitzone für „heute“ (Datumsvorschläge, Zeitstempel): Ohne Angabe liefe der Container nach UTC
ENV TZ=Europe/Berlin

# Unprivilegierter App-Benutzer. Der Entrypoint startet als root, übereignet
# das Daten-Volume und wechselt dann zu diesem Benutzer – so funktionieren
# auch root-eigene Bind-Mounts (Unraid/Proxmox) ohne Handarbeit.
# Ihm gehört nur /app/data: Den Programmcode kann die App lesen, aber nicht
# ändern (chmod, weil ein Auszug des Quelltexts engere Rechte haben kann; den
# Bytecode erzeugt der Bau, sie könnte ihn nicht ablegen).
# sed entfernt evtl. Windows-Zeilenenden aus dem Entrypoint-Skript.
RUN useradd --create-home --uid 1000 ubuch \
    && sed -i 's/\r$//' docker-entrypoint.sh \
    && chmod +x docker-entrypoint.sh \
    && python -m compileall -q /app \
    && chmod -R a+rX,go-w /app \
    && mkdir -p /app/data \
    && chown ubuch:ubuch /app/data

VOLUME /app/data
EXPOSE 2824

# Healthy, sobald der Server antwortet: gefragt wird eine feste Datei – die
# Startseite rechnete bei automatischer Anmeldung alle 30 s das ganze Dashboard
# (HTTPS wird berücksichtigt, falls UBUCHHALTUNG_CERT gesetzt ist)
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os,ssl,urllib.request as u; https=bool(os.environ.get('UBUCHHALTUNG_CERT')); ctx=ssl._create_unverified_context() if https else None; u.urlopen(('https' if https else 'http')+'://127.0.0.1:'+os.environ.get('UBUCHHALTUNG_PORT','2824')+'/favicon.ico', timeout=4, context=ctx)"

ENTRYPOINT ["/app/docker-entrypoint.sh"]
