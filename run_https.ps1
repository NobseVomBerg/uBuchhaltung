# run_https.ps1 – uBuchhaltung über HTTPS starten (self-signed Zertifikat)
#
# Erzeugt beim ersten Aufruf ein selbst-signiertes Zertifikat (cert.pem/key.pem)
# im Projektordner und startet den Server dann per HTTPS. OpenSSL muss installiert
# und im PATH sein. Der Browser zeigt beim ersten Besuch eine Zertifikatswarnung,
# die einmalig bestätigt wird.
#
# Aufruf (im Projektordner):  .\run_https.ps1
# Im LAN erreichbar machen:   .\run_https.ps1 -BindAll
# Anderer Hostname im Cert:   .\run_https.ps1 -CommonName 192.168.1.10
#
# Das Zertifikat gilt für diesen Namen (oder diese IP-Adresse) und immer für
# localhost und 127.0.0.1. Ein vorhandenes cert.pem bleibt, wie es ist: Für ein
# neues cert.pem und key.pem löschen.

param(
    [switch]$BindAll,                # an 0.0.0.0 binden (Netzzugriff)
    [string]$CommonName = "localhost",
    [int]$Port = 8080
)

$ErrorActionPreference = "Stop"
$cert = Join-Path $PSScriptRoot "cert.pem"
$key  = Join-Path $PSScriptRoot "key.pem"

if (-not (Test-Path $cert) -or -not (Test-Path $key)) {
    Write-Host "Erzeuge selbst-signiertes Zertifikat (cert.pem / key.pem) für CN=$CommonName ..."
    if (-not (Get-Command openssl -ErrorAction SilentlyContinue)) {
        Write-Error "OpenSSL wurde nicht gefunden. Bitte OpenSSL installieren und im PATH bereitstellen."
        exit 1
    }
    # Browser prüfen den Namen nur gegen subjectAltName, nie gegen CN
    $ip = $null
    $names = @("DNS:localhost", "IP:127.0.0.1")
    if ([System.Net.IPAddress]::TryParse($CommonName, [ref]$ip)) { $names = @("IP:$CommonName") + $names }
    elseif ($CommonName -ne "localhost") { $names = @("DNS:$CommonName") + $names }
    & openssl req -x509 -newkey rsa:2048 -nodes -keyout $key -out $cert -days 825 -subj "/CN=$CommonName" -addext "subjectAltName=$($names -join ',')"
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Zertifikatserzeugung fehlgeschlagen (OpenSSL Exit $LASTEXITCODE)."
        exit 1
    }
}

$env:UBUCHHALTUNG_CERT = $cert
$env:UBUCHHALTUNG_KEY  = $key
$env:UBUCHHALTUNG_PORT = "$Port"
if ($BindAll) { $env:UBUCHHALTUNG_HOST = "0.0.0.0" }

Write-Host "Starte uBuchhaltung über HTTPS auf Port $Port ..."
python (Join-Path $PSScriptRoot "main.py")
