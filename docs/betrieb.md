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

**Hessenbot-Ziel.** Das Gateway baut die Verbindung zum Bot auf; der Bot bietet die
Ingest-API an. Beide Aufstellungen werden unterstützt:

| Aufstellung | `bot.url` | Voraussetzung |
|---|---|---|
| Bot auf **demselben Gerät** (Host-Prozess) | `http://host.docker.internal:<port>` | Der Bot lauscht auf `0.0.0.0` oder der Docker-Bridge-Adresse. Unter Linux reicht `127.0.0.1` **nicht**: aus dem Container ist das Loopback des Hosts nicht erreichbar. Host-Firewall: Port für das Docker-Netz freigeben, nicht für das LAN |
| Bot auf demselben Gerät **in Docker** | `http://<servicename>:<port>` | beide Container im selben Docker-Netz; Servicename in `bot.local_http_hosts` eintragen |
| Bot auf einem **anderen Gerät** | `https://<name-oder-ip>:<port>` | TLS mit lokaler CA, siehe unten; statische IP oder lokal auflösbarer Name |

`127.0.0.1` in `bot.url` meint aus Sicht des Gateway-Containers den Container selbst und
funktioniert nur, wenn das Gateway ohne Container betrieben wird.

Unverschlüsseltes HTTP sendet das Gateway nur an Ziele auf demselben Gerät (Loopback und
Namen aus `bot.local_http_hosts`, sofern sie auf private Adressen zeigen). Für ein anderes
Gerät ist HTTPS vorgesehen. Für einen abgesicherten Tunnel (z. B. WireGuard) kann
`bot.allow_insecure_http = true` bewusst in der Datei gesetzt werden; über die Oberfläche
ist das nicht änderbar.

**TLS mit lokaler CA** (ohne Internet, einmalig; in dieser Form am 22.12.2026 geprüft):

```sh
# CA
openssl req -x509 -newkey rsa:4096 -nodes -days 3650 -keyout ca.key -out local-ca.pem -subj "/CN=MeshHessen Local CA"
# Zertifikat für den Bot: Name UND IP als SAN, sonst lehnt das Gateway die Verbindung ab
openssl req -newkey rsa:2048 -nodes -keyout bot.key -out bot.csr -subj "/CN=hessenbot.lan"
printf "subjectAltName=DNS:hessenbot.lan,IP:192.168.1.50\n" > san.cnf
openssl x509 -req -in bot.csr -CA local-ca.pem -CAkey ca.key -CAcreateserial -days 825 -out bot.pem -extfile san.cnf
```

`bot.pem` und `bot.key` bekommt der Hessenbot, `local-ca.pem` kommt nach
`config/local-ca.pem` und `bot.ca_file = "/config/local-ca.pem"` wird gesetzt. `ca.key`
gehört nicht auf den Pi.

Prüfen: Oberfläche → Einstellungen → „Bot-Verbindung testen“. Die Zeile „Hessenbot-API“
in der Übersicht (Gruppe „Weitergabe“) zeigt, wie verbunden wird (TLS, HTTP gleiches Gerät,
HTTP ausdrücklich erlaubt). Vom Bot-Rechner aus prüft `tools/check_bot_ingest.py` die Ingest-API selbst.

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

In der Oberfläche (Übersicht) muss nach etwa einer Minute oben *Empfang in Ordnung – kein
Alarm signalisiert* stehen (derselbe Zustand steht auf jeder Seite in der Kopfzeile), in der
Gruppe „Empfang“ darunter *Decoder erreichbar*, *gültiger FIC* und *Kein Alarm signalisiert*
mit Heartbeat-Alter, weiter unten Ensemble-ID und Label.
Steht dort *Kein FIG 0/15 im Ensemble*, sendet der eingestellte Kanal keine
EWS-Signalisierung.

Mit AUX-Referenzprocessor: `docker compose --profile aux up -d` und in den Einstellungen
`aux.mode = enabled_shadow`.

**Kurztexte aus mehreren Funknachrichten:** Eine amtliche Warnung ist im Mittel rund 700
Bytes lang, eine Funknachricht fasst 200. Ein Processor darf deshalb mehrere Nachrichten
liefern: höchstens `aux.max_parts` (Voreinstellung 4), nach Möglichkeit `aux.target_parts`
(2). Jede einzelne hält `aux.max_utf8_bytes` minus Reserve ein; das Gateway prüft jede und
lehnt ein Ergebnis ab, in dem eine zu lang ist oder die erste nicht der Kurztext ist. Braucht
eine Warnung mehr als erlaubt, kommt das Ergebnis als `over_budget` und unvollständig
gekennzeichnet, mit den erlaubten Nachrichten und der Angabe, was fehlt. Unter
„AUX-Processor“ stehen die Nachrichten einzeln mit ihrer Länge.
Der mitgelieferte Referenzprocessor liefert immer genau einen Text. Mehrteilig arbeitet der
getrennte Dienst [mh-warning-shortener](https://github.com/SMLunchen/mh-warning-shortener)
(Tabelle der amtlichen Standardsätze, ohne Sprachmodell): Image bauen, im Netz des Gateways starten und `aux.url` auf
`http://<name>:8080/api/v1/process` stellen – zuerst im Schattenbetrieb.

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
- **Live-Signal (RF-Analyse):** Oben auf der Seite steht das Empfangssignal, jede Sekunde
  neu, solange die Seite im Vordergrund ist; nach fünf Minuten hält die Anzeige von selbst an
  („fortsetzen“). Das Gateway fragt den Decoder dafür höchstens alle 0,7 s, gleich wie viele
  Browser offen sind. Es ist reine Diagnose: Nichts davon geht in die Warnauswertung, und ein
  Fehler dort lässt nur die Anzeige leer.
  *Spektrum und Wasserfall* zeigen die 2,048 MHz um die Kanalmitte; der DAB-Block ist der
  1,536 MHz breite Sockel. Die Zahl darunter sagt, wie weit er über dem Rauschen daneben
  steht – zum Ausrichten der Antenne die schnellste Rückmeldung. Ein schmaler Strich im
  Wasserfall, der nicht zum Block gehört, ist ein Störer. Damit der Wasserfall beim Öffnen
  der Seite schon eine Vorgeschichte hat, hebt das Gateway alle fünf Sekunden ein Spektrum
  auf (eine Stunde, nur im Arbeitsspeicher; `decoder.signal_history_step_s`, 0 schaltet das
  ab). Umschaltbar sind zehn Minuten und eine Stunde.
  *Impulsantwort:* Jede Spitze ist ein Weg, auf dem dasselbe Signal eintrifft – ein Sender
  des Gleichwellennetzes oder eine Reflexion –, aufgetragen über dem Laufzeitunterschied zum
  stärksten. Wege innerhalb des Schutzintervalls (74 km bzw. 246 µs nach dem ersten) helfen
  dem Empfang; eine kräftige Spitze dahinter stört ihn.
  *Phasenlage:* vier scharfe Strahlen sind ein sauberes Signal, eine gleichmäßig gefüllte
  Scheibe ist Rauschen (Streuung 26°).
  Alle Pegel sind relativ; ein RTL-SDR ist nicht kalibriert. Die Momentaufnahme lässt sich
  als JSON herunterladen.
- **Sender benennen (RF-Analyse → „Sender des Gleichwellennetzes“):** Jeder Sender schickt
  im Nullsymbol eine Kennung mit (TII: Haupt- und Unterkennung, angezeigt als `12/03`). Das
  Raster zeigt, welche Kennungen ankommen; erkannt werden auf diesem Weg nur die stärksten
  Sender (bis etwa 8 dB unter dem stärksten), und die Auswertung braucht rund eine Minute.
  Namen gibt es mit einer **Senderliste**. Für Kanal 5C (bundesweiter Multiplex) liegt eine
  bei: `gateway/dabgw/geodata/transmitters-5C.csv` mit den Standorten in Hessen und den
  Nachbarn, die dort ankommen können (16 Sender, Stand und Quellen im Kopf der Datei). Für
  andere Kanäle, andere Gegenden oder Korrekturen `config/transmitters.example.csv` nach
  `config/transmitters.csv` kopieren und die eigenen Sender eintragen (Kennung, Name, Breite,
  Länge; optional Leistung und Verzögerung). Eine eigene Liste ersetzt die mitgelieferte
  vollständig; das Gateway liest sie neu, sobald sie sich ändert. Welche Liste gilt, steht
  unter der Tabelle der Sender.
  Ist zusätzlich der **Standort der Antenne** eingetragen (Einstellungen → Standort), kommen
  Entfernung, Richtung und eine Karte dazu, und die Wege der Impulsantwort werden den Sendern
  zugeordnet: Alle Sender strahlen dasselbe Signal gleichzeitig ab, also zeigen sich die
  Unterschiede in der Entfernung als Unterschiede in der Laufzeit. Ausgangspunkt ist der
  stärkste Sender, den das Gateway an seiner Kennung erkannt hat – er gehört zum stärksten
  Weg. Von ihm aus bekommt jeder weitere Weg den Sender der Liste, dessen Entfernung auf
  0,75 km passt; jeder Sender wird nur einmal vergeben. Das klappt auch für Sender, deren
  Kennung zu schwach ist. Liegt ein Sender bis 2,5 km neben einem Weg, nennt die Oberfläche
  ihn als „möglich“ und schreibt den Abstand dazu. Mehrere solche Fälle zugleich heißen
  meist, dass der eingetragene Standort nicht genau stimmt (Ortsmitte statt Antenne: ein
  Kilometer Fehler verschiebt die Wege um bis zu einem Kilometer) oder dass ein Sender im
  Netz verzögert läuft (Spalte `delay_us`). Eine Reflexion ist ein Weg ohne Sender. Solange
  noch keine Kennung erkannt ist, behauptet die Oberfläche wenig: Erst wenn vier Wege
  zugleich auf die Liste passen, nennt sie die Zuordnung, und dann nur als Hinweis. Der
  Standort bleibt im Gateway: Er steht in keinem Ereignis, keiner Zustandsmeldung, keinem
  Export und nicht im Audit-Protokoll.
  Damit die Liste der Wege ruhig bleibt, mittelt das Gateway die Impulsantwort über einige
  Sekunden; ein Weg erscheint erst, wenn er in mehreren Bildern hintereinander zu sehen war,
  und verschwindet erst, wenn er eine Weile fehlt. Gezeigt werden höchstens die acht
  stärksten Wege.
  **Für Wege ohne Sender in der Liste** – und ganz ohne Liste – hilft die Karte beim Suchen.
  Die Impulsantwort kennt nur Unterschiede in der Entfernung; jeder Weg liegt deshalb auf
  einem Ring um die Antenne, dessen Radius bis auf einen gemeinsamen Betrag feststeht – die
  Entfernung des stärksten Senders. Ist dieser an seiner Kennung erkannt, zeichnet die Karte
  die Ringe von selbst, und sie bleiben an ihm hängen: Das ist gemessen, ein Klick in die
  Karte ändert daran nichts, und eine frühere eigene Wahl verwirft die Oberfläche. Nur
  solange keine Kennung erkannt ist, wählt man den stärksten Sender unter der Karte (aus den
  Sendern und Türmen der Umgebung oder per Klick in die Karte); dann zeichnet die Karte die
  Ringe und markiert die Türme, die darauf stehen, und die Tabelle der Wege nennt sie als
  Kandidaten. Ist gewählt, verschiebt ein weiterer Klick in die Karte nichts mehr – nur ein
  Klick auf einen der markierten Türme nimmt diesen stattdessen, „aufheben“ nimmt die Wahl
  zurück. Die Türme stammen aus einer mitgelieferten Liste (rund 970 Türme und Masten in
  Deutschland, GeoNames). Das sind Kandidaten, keine Feststellung: Nicht jeder Turm trägt
  den Kanal, nicht jeder Sender steht in der Liste, und eine Verzögerung im Netz verschiebt
  den Ring. Den stärksten Sender aus den Ringen selbst zu bestimmen, geht nicht – meist
  erklären zehn bis zwanzig Standorte alle Wege gleich gut; die Oberfläche nennt diese Zahl.
  Die Wahl merkt sich nur der Browser.
- **Karte und Ortsangaben:** Warngebiete werden im Klartext angezeigt („Raum Kassel
  (Hessen)“); die Übersetzung der Standortcodes läuft offline aus einer mitgelieferten
  Ortsliste. Den Kartenhintergrund holt das **Gateway** vom Kachel-Server
  (`ui.map_tile_url`, in den Einstellungen änderbar; Voreinstellung
  `https://tile.meshhessenclient.de/osm/{z}/{x}/{y}.png`) und hält ihn unter `/data/tiles`
  vor (höchstens 200 MB, 30 Tage). Der Browser spricht nur mit dem Gateway. Ohne Internet,
  außerhalb der Abdeckung des Kachel-Servers (er liefert nur Deutschland) oder mit leerer
  Adresse zeigt die Karte die mitgelieferten Umrisse mit Ortsnamen. Verlangt der
  Kachel-Server einen Zugangs-Token, `TILE_TOKEN` in `.env` setzen; er wird als Kopfzeile
  `X-MH-Client` mitgeschickt.
- **ASA-Funktionstest:** Auf 5C läuft ein bundesweiter Funktionstest: alle fünf Minuten ein
  Testalarm von 30 Sekunden für den Test-Standort `1253-3513-3668` (Eiffelturm, Paris). Das
  Gateway empfängt ihn wie jede Meldung, kennzeichnet ihn als Funktionstest und übergibt ihn
  an den Bot. Damit er nicht stört: In der Warnliste ist er ausgeblendet (Filter
  „Test / Live“: Voreinstellung „ohne ASA-Funktionstest“; unter „Test“ und „nur
  ASA-Funktionstest“ erscheint er, unter „Live-Signalisierung“ nicht), von seinen Aufzeichnungen bleiben nur die letzten drei
  (`recording.function_test_keep`), und seine Einträge werden nach sieben Tagen gelöscht,
  auch wenn sie nie zugestellt wurden (`retention.function_test_days`). Solange ein
  solcher Testalarm läuft, steht in der Übersicht und in der Kopfzeile „ASA-Funktionstest
  läuft“ statt „ASA-Signalisierung aktiv“. Die Zeile
  „ASA-Funktionstest“ in der Übersicht (Gruppe „Alarme“) ist ein bequemes Lebenszeichen: Liegt der letzte
  Testalarm deutlich länger als fünf Minuten zurück, stimmt etwas am Empfang nicht. Wer die
  Kennzeichnung nicht will: `asa.function_test_codes = []`.
- **Abgelehnte Ereignisse:** Was der Bot endgültig ablehnt oder was lokal ungültig ist,
  bleibt unter „Übergabe“ stehen und löst einen Hinweis in der Übersicht aus. Nach der
  Klärung dort „ablegen“ (einzeln oder alle): Die Einträge bleiben gespeichert, werden aber
  nicht mehr übergeben. Messwerte des Decoders außerhalb des Vertragsbereichs (z. B. ein
  gemeldeter Gain von 125 dB) verwirft das Gateway; eine Warnung scheitert daran nicht mehr.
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
| Übersicht: „kein gültiger FIC“, Decoder erreichbar | Antenne, Kanal, Gain; RF-Analyse → Live-Signal (steht der Block über dem Rauschen?), SNR und FIB-CRC-Quote ansehen |
| „Kein FIG 0/15 im Ensemble“ | Kanal ohne EWS; Kanal prüfen |
| „Hessenbot lehnt Token … ab“ | Token/Gateway-ID stimmen nicht; nach Korrektur wird automatisch weiter zugestellt |
| Abgelehnte Ereignisse (Dead Letter) | Ursache in „Übergabe“ lesen; nach Behebung „erneut einreihen“ |
| „Integritätsprüfung fehlgeschlagen“ | Dienst stoppen, `gateway.sqlite*` sichern, letztes Backup einspielen; Metrikdatenbank darf gelöscht werden |
| Gateway startet in Schleife | `docker compose logs gateway`; bei „schema version … is newer“ wurde ein älteres Image gestartet |
| Speicher knapp | Aufzeichnungen werden automatisch ausgesetzt; Kontingent/Aufbewahrung senken oder Datenträger vergrößern |

| Bot-Verbindungstest: „Connection refused“ bei Bot auf demselben Gerät | Bot lauscht nur auf `127.0.0.1`, oder `bot.url` zeigt auf `127.0.0.1` statt `host.docker.internal` |
| Bot-Verbindungstest: „CERTIFICATE_VERIFY_FAILED“ | `bot.ca_file` fehlt oder das Zertifikat enthält den in `bot.url` verwendeten Namen bzw. die IP nicht als SAN |
| „host.docker.internal ist nicht auflösbar“ | `extra_hosts` fehlt im Compose-Eintrag des Gateways (in `compose.yml` enthalten) |

**Testlauf nach jeder Änderung:** Oberfläche → *Test & Replay* → Fixture
`01-test-stage-with-text` abspielen. Erwartet: eine Warninstanz, vier Ereignisse, alle vom
simulierten Bot angenommen.

## 8. Update ohne Internet

Neue Images wie in Abschnitt 2 übertragen und laden, dann `docker compose up -d --no-build`.
Das Datenbankschema trägt eine Versionsnummer; ein neueres Schema wird von älterer Software
abgelehnt, statt es zu beschädigen. Vor jedem Update ein Backup nach Abschnitt 6.
