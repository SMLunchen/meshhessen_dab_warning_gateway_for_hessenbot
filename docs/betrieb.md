# Betriebshandbuch: Installation, Offline-Betrieb, Recovery

Zielplattform: Raspberry Pi 4 oder 5, Raspberry Pi OS Lite 64 Bit (Bookworm), Docker Engine
mit Compose-Plugin, RTL-SDR (RTL2832U mit R820T2 o. ä.), Band-III-Antenne.

> Die Schritte am Pi (Abschnitte 1 bis 4) sind aus der Konstruktion abgeleitet und auf
> x86_64 mit Docker erprobt (Build aller Images, Start, Supervisor ohne Stick). **Auf einem
> Raspberry Pi mit RTL-SDR wurden sie noch nicht ausgeführt** – beim ersten Durchgang bitte
> Abweichungen notieren und dieses Dokument korrigieren.

## 1. Host vorbereiten

### 1.1 DVB-Kerneltreiber sperren

Der Kernel belegt RTL2832U-Sticks sonst als DVB-T-Empfänger; libusb bekommt sie dann nicht.

```sh
printf 'blacklist dvb_usb_rtl28xxu\nblacklist rtl2832\nblacklist rtl2830\nblacklist rtl2832_sdr\n' \
  | sudo tee /etc/modprobe.d/blacklist-rtlsdr.conf
sudo rmmod dvb_usb_rtl28xxu 2>/dev/null || true
```

### 1.2 udev-Regel für den Zugriff ohne Root

Der Decoder-Container läuft als unprivilegierter Benutzer und ist Mitglied der Gruppe, der
der Stick gehört.

```sh
printf '%s\n' \
 'SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2838", GROUP="plugdev", MODE="0660"' \
 'SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2832", GROUP="plugdev", MODE="0660"' \
 | sudo tee /etc/udev/rules.d/20-rtlsdr.rules
sudo udevadm control --reload-rules && sudo udevadm trigger
getent group plugdev        # die Zahl ist USB_GID in .env (Standard 46)
lsusb | grep -i 0bda        # Stick sichtbar?
```

Andere VID:PID (z. B. andere Hersteller): Regel und `DECODER_USB_IDS` in `.env` anpassen.

**RTL-SDR Blog V4** (R828D): benötigt den Treiber aus `rtlsdrblog/rtl-sdr-blog`. In `.env`
`RTLSDR_REPO` und `RTLSDR_COMMIT` setzen; das Decoder-Image baut dann diese Bibliothek statt
des Debian-Pakets.

### 1.3 Zeit

Eine batteriegestützte RTC wird empfohlen. Ohne NTP und ohne RTC arbeitet das Gateway
weiter; `time_quality` ist dann `uncertain`, bis die Systemzeit zur DAB-Ensemblezeit passt
(`broadcast_validated`). Die Systemuhr wird vom Gateway nie gestellt.

## 2. Offline-Installation

Die Images werden einmal mit Internetzugang gebaut und danach als Dateien mitgenommen. Zur
Laufzeit wird nichts nachgeladen (keine Registry, kein DNS, kein NTP, keine Lizenzprüfung).

**Auf dem Pi mit Internet oder auf einem Build-Rechner (arm64, ggf. per `buildx`):**

```sh
cp .env.example .env                    # Pins prüfen, siehe unten
docker compose build                    # decoder, gateway
docker compose --profile aux build      # zusätzlich: processor
docker save meshhessen/dab-decoder:0.1.0 meshhessen/dab-gateway:0.1.0 \
            meshhessen/aux-processor-example:0.1.0 | gzip > dab-gateway-images-0.1.0.tar.gz
sha256sum dab-gateway-images-0.1.0.tar.gz > dab-gateway-images-0.1.0.tar.gz.sha256
```

**Auf dem Zielgerät ohne Internet:**

```sh
sha256sum -c dab-gateway-images-0.1.0.tar.gz.sha256
gunzip -c dab-gateway-images-0.1.0.tar.gz | docker load
docker compose up -d --no-build
```

Reproduzierbarkeit: Der welle-cli-Stand ist über `WELLE_COMMIT` gepinnt, die
Python-Abhängigkeiten über `gateway/requirements.txt` mit Hashes. Die Basis-Images sollten
zusätzlich per Digest gepinnt werden (`DEBIAN_IMAGE=debian:bookworm-slim@sha256:…`,
`PYTHON_IMAGE=…@sha256:…`); die Digests einmal mit
`docker buildx imagetools inspect <image>` ermitteln und in
[lizenzen.md](lizenzen.md) festhalten. Das ist beim ersten Release-Build nachzuholen.

## 3. Konfiguration

```sh
cp config/gateway.example.toml config/gateway.toml     # gateway_id, bot.url, bot.ca_file ...
umask 077
openssl rand -base64 24 > secrets/admin_password
openssl rand -base64 24 > secrets/viewer_password      # oder leere Datei: touch
printf '%s' '<Token aus dem Hessenbot>' > secrets/bot_token
```

| Was | Wo |
|---|---|
| Kanal, Gain, ppm, Stick | `.env` (Startwerte) oder Oberfläche → Einstellungen (wirkt über Steuerdatei, unterbricht den Empfang kurz) |
| Gateway-ID, Bot-URL, CA, AUX, Aufbewahrung | `config/gateway.toml` oder Oberfläche |
| Token und Passwörter | nur als Dateien unter `secrets/` |
| Veröffentlichte Adresse der Oberfläche | `.env`: `GATEWAY_UI_BIND`, `GATEWAY_UI_PORT` |

**Hessenbot-Ziel:** statische IP oder lokal auflösbarer Name, z. B.
`https://hessenbot.lan:8443`. TLS mit lokaler CA: CA-Zertifikat nach
`config/local-ca.pem` legen und `bot.ca_file = "/config/local-ca.pem"` setzen. Unverschlüsseltes
HTTP wird nur zu Loopback-Zielen akzeptiert; für einen abgesicherten Tunnel muss
`bot.allow_insecure_http = true` bewusst in der Datei gesetzt werden (nicht über die
Oberfläche änderbar).

**Oberfläche:** Standard ist `127.0.0.1:8080` (nur am Pi erreichbar, z. B. per SSH-Tunnel).
Für Zugriff aus dem lokalen Netz `GATEWAY_UI_BIND` auf die LAN-Adresse des Pi setzen. Den
Port nie ins Internet weiterleiten.

## 4. Start und Kontrolle

```sh
docker compose up -d
docker compose ps                       # decoder und gateway "healthy"
docker compose logs -f decoder          # "starting: channel=5C ..." und kein "No devices found"
curl -s http://127.0.0.1:8080/healthz   # status ok, receiver_state receiving, asa_state monitoring
```

In der Oberfläche (Übersicht) müssen nach etwa einer Minute stehen: *Decoder erreichbar*,
*gültiger FIC*, *Kein Alarm signalisiert* mit Heartbeat-Alter, Ensemble-ID und Label.
Steht dort *Kein FIG 0/15 im Ensemble*, sendet der eingestellte Kanal keine
EWS-Signalisierung.

Mit AUX-Referenzprocessor: `docker compose --profile aux up -d` und in den Einstellungen
`aux.mode = enabled_shadow`.

**Ohne SDR (Entwicklung, Replay):** `docker compose -f compose.dev.yml up --build`.

## 5. Betrieb

- **Hotplug:** Der Supervisor erkennt einen entfernten oder neu eingesteckten Stick über
  sysfs und startet den Empfänger neu; ohne Stick wartet er. Zielwert ≤ 120 s nach
  Wiederverfügbarkeit (per Test mit simuliertem sysfs belegt, am Gerät zu messen).
- **Logs:** nur stdout/stderr, Rotation durch den Docker-Log-Treiber (10 MB × 5). Tokens und
  Passwörter werden vor der Ausgabe geschwärzt.
- **Ressourcen:** Grenzen stehen in `compose.yml` (`mem_limit`, `cpus`). Dauerlast: ein
  Dienst wird ständig dekodiert (AAC → MP3), dazu FIC-Auswertung in Python mit 125 FIB/s.
  Messwerte für Pi 4/5 fehlen noch (siehe [abnahme.md](abnahme.md), D13).
- **Aufbewahrung:** Warnungen 365 Tage, Decoder-Ereignisse 90 Tage, RF-Detail 7 Tage,
  RF-Minutenwerte 90 Tage, Aufzeichnungen nach Kontingent (512 MB). Alles einstellbar.
- **Stromversorgung:** Betrieb an DC/USV/LiFePO4 ist vorgesehen; SQLite läuft im WAL-Modus
  mit `synchronous=FULL`, ein abruptes Ausschalten verliert keine bestätigte Transaktion.

## 6. Backup und Wiederherstellung

Gesichert werden muss das Volume `data` (und `config/`, `secrets/`, `.env`).

**Online-Backup der Datenbank (konsistent, ohne Stopp):**

```sh
docker compose exec gateway python -c "
import sqlite3, sys
src = sqlite3.connect('file:/data/gateway.sqlite?mode=ro', uri=True)
dst = sqlite3.connect('/data/backup-gateway.sqlite'); src.backup(dst); dst.close(); src.close()"
docker compose cp gateway:/data/backup-gateway.sqlite ./backup-gateway-$(date +%F).sqlite
```

**Vollsicherung im Stillstand:**

```sh
docker compose stop gateway
docker run --rm -v dab-warning-gateway_data:/data -v "$PWD":/backup debian:bookworm-slim \
  tar czf /backup/dab-gateway-data-$(date +%F).tar.gz -C /data .
docker compose start gateway
```

**Wiederherstellung:** Dienst stoppen, Volume leeren, Archiv zurückspielen, starten. Beim
Start läuft eine Integritätsprüfung; das Ergebnis steht in der Übersicht und im Health-Endpunkt.
Ausstehende Outbox-Einträge werden danach normal zugestellt (gleiche `event_id`, der Bot
erkennt Duplikate).

## 7. Recovery

| Symptom | Ursache / Abhilfe |
|---|---|
| Decoder-Log: „no RTL-SDR on the USB bus“ | Stick fehlt, falsche VID:PID (`DECODER_USB_IDS`), USB-Kabel |
| Decoder-Log: „No devices found“ / „usb_claim_interface error“ | DVB-Kerneltreiber aktiv (1.1) oder Stick von anderem Prozess belegt |
| Decoder-Log: „Permission denied“ bei USB | udev-Regel bzw. `USB_GID` (1.2) |
| Übersicht: „kein gültiger FIC“, Decoder erreichbar | Antenne, Kanal, Gain; RF-Analyse → SNR und FIB-CRC-Quote ansehen |
| „Kein FIG 0/15 im Ensemble“ | Kanal ohne EWS; Kanal prüfen |
| „Hessenbot lehnt Token … ab“ | Token/Gateway-ID stimmen nicht; nach Korrektur wird automatisch weiter zugestellt |
| Abgelehnte Ereignisse (Dead Letter) | Ursache in „Übergabe“ lesen; nach Behebung „erneut einreihen“ |
| „Integritätsprüfung fehlgeschlagen“ | Dienst stoppen, `gateway.sqlite*` sichern, letztes Backup einspielen; Metrikdatenbank darf gelöscht werden |
| Gateway startet in Schleife | `docker compose logs gateway`; bei „schema version … is newer“ wurde ein älteres Image gestartet |
| Speicher knapp | Aufzeichnungen werden automatisch ausgesetzt; Kontingent/Aufbewahrung senken oder Datenträger vergrößern |

**Testlauf nach jeder Änderung:** Oberfläche → *Test & Replay* → Fixture
`01-test-stage-with-text` abspielen. Erwartet: eine Warninstanz, vier Ereignisse, alle vom
simulierten Bot angenommen.

## 8. Update ohne Internet

Neue Images wie in Abschnitt 2 übertragen und laden, dann `docker compose up -d --no-build`.
Das Datenbankschema trägt eine Versionsnummer; ein neueres Schema wird von älterer Software
abgelehnt, statt es zu beschädigen. Vor jedem Update ein Backup nach Abschnitt 6.
