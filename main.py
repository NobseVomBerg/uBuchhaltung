# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
uBuchhaltung - Simple Accounting Software
Entry point for the web server
"""
import signal

import demo
import userctx
from server import layout
from importers.document_parser import DocumentParser
from server import run_server
from server.connections import StopRequest

if __name__ == "__main__":
    stop = StopRequest()
    stop.watch(signal.SIGTERM)  # ab hier geht „docker stop“ nicht mehr verloren
    userctx.create_data_root()  # zuerst: Wer den Datenordner anlegt, entscheidet, wer ihn lesen darf
    layout.migrate()            # Altbestand aus Version 1.x (Daten direkt in data/) nach data/users/<Name>/ umziehen – vor allem anderen
    demo.prepare()              # UBUCHHALTUNG_DEMO=1: Benutzer „demo“ mit Demodaten anlegen
    parser = DocumentParser()   # Init, if Log not exists, create it
    run_server(stop=stop)
