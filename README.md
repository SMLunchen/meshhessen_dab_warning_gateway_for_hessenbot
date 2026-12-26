# MeshHessen DAB+ Warning Gateway

Empfängt die ASA/EWS-Warnsignalisierung eines DAB+-Ensembles über RTL-SDR, dekodiert sie
normgerecht (ETSI TS 104 089), speichert jede Beobachtung revisionssicher und übergibt die
**unveränderten Originalinformationen** über eine lokale HTTP-Schnittstelle an den
[Hessenbot](Hessenbot_DAB_Warnungsintegration_Entwicklungsauftrag.md).

Das Gateway ist kein Meshtastic-Bot und sendet nichts auf Funk. Ob, wo und wie eine Warnung
ausgesendet wird, entscheidet allein der Hessenbot. Es ist kein zertifizierter Warnempfänger.

Umsetzung des [Entwicklungsauftrags](MeshHessen_DAB_Warndecoder_Entwicklungsauftrag.md),
Version 0.1.0.

> **Stand:** Die Software ist vollständig implementiert und mit über 230 automatisierten Tests
> gegen synthetische, nach der Norm erzeugte Daten geprüft. **Sie hat noch kein reales
> DAB-Signal gesehen** – es stand kein SDR zur Verfügung. Was am Gerät noch nachzuweisen
> ist, steht in [docs/abnahme.md](docs/abnahme.md) und
> [docs/offene-punkte.md](docs/offene-punkte.md).

## Aufbau

```
compose.yml            Betrieb auf dem Raspberry Pi (decoder, gateway, optional processor)
compose.dev.yml        Entwicklung und Replay ohne SDR (gateway, Bot-Mock, processor)
decoder/               welle-cli aus gepinntem Commit + Supervisor
gateway/               FIC/ASA-Dekodierung, Zustandsautomat, SQLite, Outbox, API, Weboberfläche
processor-example/     AUX-Referenzprocessor ohne KI
contracts/             JSON Schema, OpenAPI, gemeinsame Fixtures (für beide Projekte)
config/                Referenzkonfiguration, Region of Interest
tests/                 unit, integration, contract
tools/                 fic_inspect.py (Decoder-Trace), make_fixtures.py
docs/                  Machbarkeit, Architektur, Betrieb, Abnahme, offene Punkte, Lizenzen
```

## Ausprobieren ohne SDR

```sh
docker compose -f compose.dev.yml up --build
# http://127.0.0.1:8080   Rolle Administrator, Passwort dev-admin
# Port belegt oder reserviert?  DEV_UI_PORT=18080 DEV_BOT_PORT=18090 docker compose -f compose.dev.yml up --build
```

In der Oberfläche unter **Test & Replay** ein Fixture abspielen oder einen Text einfügen und
simulieren. Das läuft im getrennten Test-Datenbestand mit `mode = replay` bzw. `simulation`
gegen einen im Gateway simulierten Bot.

Tests lokal:

```sh
python -m venv .venv
.venv/bin/pip install -r gateway/requirements.txt -r requirements-dev.txt   # Windows: .venv\Scripts\pip
.venv/bin/python -m pytest
```

## Betrieb auf dem Raspberry Pi

Kurzfassung – vollständig in [docs/betrieb.md](docs/betrieb.md):

```sh
# Host: DVB-Treiber sperren, udev-Regel für den Stick (siehe Handbuch)
cp .env.example .env
cp config/gateway.example.toml config/gateway.toml      # gateway_id, bot.url, bot.ca_file
umask 077; openssl rand -base64 24 > secrets/admin_password; touch secrets/viewer_password
printf '%s' '<Bot-Token>' > secrets/bot_token
docker compose up -d --build
```

## Was das Gateway tut

- **Empfang:** dauerhaft ein Ensemble (Standard 5C), kein Suchlauf. Der FIC-Strom von
  welle-cli wird lückenlos ausgewertet; FIBs mit CRC-Fehler werden gezählt, nie interpretiert.
- **ASA:** FIG 0/15 vollständig nach Anhang E – Heartbeat, Pre-trigger, Trigger, Sustain,
  End, Other Ensemble, Alert Sets über mehrere FIGs, Location Codes mit Sub-Codes.
  Jede Beobachtung muss sich einmal wiederholen, bevor sie zählt.
- **Zustände strikt getrennt:** Empfangszustand, Signalisierungsphase und Inhalt. Die
  End-Phase, Funkstille oder Empfangsverlust sind nie eine Entwarnung; „kein Alarm“ wird nur
  bei funktionierendem Empfang angezeigt.
- **Warntext:** nur tatsächlich Empfangenes (DLS des Alarmdienstes, optional Journaline);
  Vollständigkeit nur mit Beleg, sonst `partial` oder `unknown`. Kein Platzhalter.
- **Gebiet:** Location Codes bleiben erhalten und werden offline in GeoJSON umgerechnet.
- **Speicherung:** SQLite, unveränderliche Revisionen, Revision und Outbox-Eintrag atomar.
- **Übergabe:** At-least-once mit stabiler `event_id`, Reihenfolge je Warninstanz, Backoff,
  geprüftes ACK; ohne Bot wird gepuffert.
- **AUX:** optionaler, austauschbarer Kurztext-Processor; die Originalzustellung hängt nie
  von ihm ab. Schattenbetrieb möglich. Ein Ergebnis darf aus mehreren Funknachrichten
  bestehen (höchstens vier, Ziel zwei – einstellbar); das Gateway prüft jede einzelne auf
  das Bytebudget.
- **Weboberfläche:** Übersicht, RF-Analyse, Warnungsmonitor mit Rohdaten, Übergabe, AUX,
  Test & Replay, Karte & Standort, Einstellungen mit Audit. Der Zustand des Empfängers steht
  als ein Satz oben in der Übersicht und auf jeder Seite in der Kopfzeile. Warngebiete stehen
  im Klartext da („Raum Kassel (Hessen)“), die Standortcodes werden automatisch übersetzt.
  Hell, dunkel und auf dem Handy benutzbar. Der Browser lädt nichts von fremden Servern;
  Kartenkacheln holt das Gateway selbst und hält sie vor.
- **Live-Signal:** Die RF-Analyse zeigt das Empfangssignal jede Sekunde neu: Spektrum mit
  Wasserfall (mit Vorgeschichte bis zu einer Stunde), Impulsantwort mit den Empfangswegen des
  Gleichwellennetzes (Laufzeitunterschied in km, Pegel) und die Phasenlage der Träger. Reine
  Diagnose direkt aus dem Decoder; der Warnempfang hängt nicht daran.
- **Sender benennen:** Aus dem Nullsymbol liest das Gateway die Kennungen (TII) der stärksten
  Sender. Mit einer Senderliste und dem Standort der Antenne kommen Namen, Entfernung,
  Richtung, eine Karte und die Zuordnung der Empfangswege zu den Sendern dazu. Für Kanal 5C
  in Hessen liegt die Liste bei (16 Sender, `gateway/dabgw/geodata/transmitters-5C.csv`);
  eine eigene (`config/transmitters.csv`) ersetzt sie. Ohne Liste zeigt die Karte, sobald
  der stärkste Sender gewählt ist, die Ringe, auf denen die übrigen Wege liegen, und die
  Türme darauf als Kandidaten.
- **ASA-Funktionstest:** Der bundesweite Testalarm auf 5C (alle fünf Minuten, Test-Standort
  in Paris) wird erkannt, gekennzeichnet und in der Liste ausgeblendet; er dient als
  Lebenszeichen und verdrängt weder Aufzeichnungen noch Warteschlange echter Warnungen.
- **Replay:** FIC-Mitschnitte und synthetische Fixtures ohne SDR, deterministisch.

## Zentrale Entscheidung (Phase 0)

Die ASA-Auswertung liegt **im Gateway**, nicht im Decoder. Als Backend genügt ein
unverändertes Upstream-welle-cli; der öffentlich verfügbare ASA-Fork dekodiert FIG 0/15 nur
vereinfacht bzw. – im Fork-Repository selbst – mit einem Feldlayout, das nicht der Norm
entspricht. Begründung und Belege: [docs/phase0-machbarkeit.md](docs/phase0-machbarkeit.md).

## Dokumentation

| Dokument | Inhalt |
|---|---|
| [docs/phase0-machbarkeit.md](docs/phase0-machbarkeit.md) | Prüfung von Upstream, Fork, WarnBridge; Entscheidung; Lizenzlage; offene Live-Nachweise |
| [docs/architektur.md](docs/architektur.md) | Komponenten, Zustandsautomat, Textzuordnung, Speicherung, Überwachung |
| [docs/betrieb.md](docs/betrieb.md) | Offline-Installation, Konfiguration, Backup, Recovery |
| [docs/abnahme.md](docs/abnahme.md) | D01–D17 mit Beleg bzw. offenem Rest |
| [docs/offene-punkte.md](docs/offene-punkte.md) | Einschränkungen und empfohlene nächste Schritte |
| [docs/lizenzen.md](docs/lizenzen.md) | Decoder-Version, Abhängigkeiten, Lizenzen |
| [docs/schnittstelle.md](docs/schnittstelle.md) | Eigenen Empfänger anbinden: Endpunkte, Bestätigung, Zustellregeln, Beispiel – für alle, die etwas anderes als den Hessenbot betreiben |
| [contracts/README.md](contracts/README.md) | Schnittstellenvertrag v1 (OpenAPI, JSON Schema), Kompatibilitätsregeln, Fixtures |

## Werkzeuge

```sh
python tools/fic_inspect.py aufnahme.fic        # Decoder-Trace: Ensemble, jedes FIG 0/15 mit Feldern
python tools/make_fixtures.py                   # gemeinsame Fixtures neu erzeugen
python tools/check_bot_ingest.py --url … --token … --gateway-id …   # Empfänger (Hessenbot oder eigener) gegen den Vertrag prüfen
python examples/receiver_minimal.py --token … --gateway-id …        # vollständiger kleiner Empfänger als Vorlage
node tools/ui_smoke.mjs http://127.0.0.1:8080 ./ui-smoke dev-admin  # Oberfläche im Browser durchklicken
node tools/ui_preview.mjs http://<gateway>:8080                     # Oberfläche aus dem Arbeitsstand mit den Daten eines laufenden Gateways ansehen (nur lesend)
python tools/build_geodata.py <ordner-mit-rohdaten>                 # mitgelieferte Umrisse und Ortsliste neu erzeugen
python tools/dab_test_signal.py <welle.io>/src/backend/phasetable.cpp out/dabtest.u8.iq   # DAB-Testsignal ohne SDR, für den echten Decoder
```

## Verbindung zum Hessenbot – oder zu einem eigenen Empfänger

Der Empfänger der Warnungen muss nicht der Hessenbot sein: Jeder Dienst, der die drei
Endpunkte der API v1 anbietet, kann angeschlossen werden. Anleitung, Beispiel und
Prüfwerkzeug: [docs/schnittstelle.md](docs/schnittstelle.md).

Das Gateway meldet per HTTP an den Bot; der Bot bietet die Ingest-API an. Der Bot kann auf
demselben Gerät laufen (`bot.url = "http://host.docker.internal:<port>"`) oder auf einem
anderen (`https://…` mit lokaler CA). Was der Bot dafür anbieten muss, steht im
[Hessenbot-Auftrag](Hessenbot_DAB_Warnungsintegration_Entwicklungsauftrag.md), Abschnitt 3.4
bis 3.6; die Einrichtung am Gateway in [docs/betrieb.md](docs/betrieb.md), Abschnitt 3.
