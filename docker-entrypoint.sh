#!/bin/sh
# Startskript des Containers.
#
# Docker legt Bind-Mount-Verzeichnisse (Unraid: /mnt/user/appdata/...) als
# root an. Startet der Container als root (Default), übereignen wir das
# Daten-Verzeichnis einmalig dem App-Benutzer und geben die Rechte dann ab.
# Mit --user gestartete Container überspringen das und laufen direkt los.
#
# In beiden Fällen ersetzt Python diese Shell und ist damit der erste Prozess:
# „docker stop“ erreicht die App selbst, und sie beendet laufende Anfragen
# noch (server/app.py). setpriv statt su: su bliebe davor stehen und bräche
# sie nach zwei Sekunden hart ab.
set -e

if [ "$(id -u)" = "0" ]; then
    if [ "$(stat -c %u /app/data)" != "1000" ]; then
        chown -R ubuch:ubuch /app/data
    fi
    export HOME=/home/ubuch USER=ubuch LOGNAME=ubuch
    exec setpriv --reuid=ubuch --regid=ubuch --init-groups --no-new-privs /usr/local/bin/python /app/main.py
fi

exec python main.py
