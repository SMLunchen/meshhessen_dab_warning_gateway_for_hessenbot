# Architektur

## Komponenten

```mermaid
flowchart LR
    RF[DAB+ Band III] --> SDR[RTL-SDR]
    subgraph decoder [Container decoder]
        SUP[supervisor.py] --> WELLE[welle-cli]
    end
    SDR --> WELLE
    subgraph gateway [Container gateway]
        AD[WelleAdapter] --> PIPE[Pipeline]
        PIPE --> FIC[FicDecoder<br>FIB-CRC, FIG]
        FIC --> TR[EwsTracker<br>Alert Sets, Bestätigung]
        TR --> LC[AlertLifecycle<br>Zustandsautomat]
        LC --> DB[(gateway.sqlite)]
        DB --> OUT[OutboxWorker]
        DB --> AUXW[AuxWorker]
        DB --> UI[Web-UI / API]
        PIPE --> MET[(metrics.sqlite)]
        TB[TestBench<br>Replay / Simulation] --> DBT[(test/test.sqlite)]
    end
    WELLE -- "/fic /mux.json /mp3" --> AD
    OUT -- "HTTPS, Bearer" --> BOT[Hessenbot Ingest API]
    AUXW -- HTTP --> PROC[Container processor<br>optional]
    AUXW --> DB
```

| Verzeichnis | Inhalt |
|---|---|
| `decoder/` | Dockerfile für welle-cli (gepinnter Commit) und Supervisor |
| `gateway/dabgw/fic/` | reine FIC-Dekodierung: CRC, FIGs, FIG 0/15, Location Codes, Zeichensatz, Encoder für Fixtures |
| `gateway/dabgw/ews_tracker.py` | Alert Sets zusammensetzen, Wiederholungsbestätigung |
| `gateway/dabgw/lifecycle.py` | Warninstanzen, Revisionen, Textzuordnung |
| `gateway/dabgw/pipeline.py` | Empfangszustand, Verkettung FIB → Warninstanz |
| `gateway/dabgw/decoder/` | Live-Adapter (welle-cli), Replay, Szenario-Generator |
| `gateway/dabgw/outbox.py`, `telemetry.py`, `transport.py` | Übergabe an den Bot |
| `gateway/dabgw/auxproc.py` | AUX-Jobs und Ergebnisprüfung |
| `gateway/dabgw/web/` | API und Oberfläche (ohne externe Ressourcen) |
| `gateway/dabgw/botmock/` | Referenz der Bot-Seite für Contract-Tests und Entwicklung |
| `processor-example/` | AUX-Referenz ohne KI |
| `contracts/` | JSON Schema, OpenAPI, gemeinsame Fixtures |

Ein asyncio-Loop trägt alles. Die Empfangskette ist synchroner Code ohne I/O außer der
Datenbank; Zustellung, AUX, Telemetrie, Metriken und Oberfläche sind eigene Tasks, die sich
nur an der Datenbank treffen. Ein langsamer oder toter Bot oder Processor kann den Empfang
deshalb nicht aufhalten.

## Vom FIB zur Warninstanz

1. **FIB** (32 Byte): CRC-16 prüfen. Fehlerhafte FIBs werden gezählt und nie interpretiert.
2. **FIG**: 0/0, 0/1, 0/2, 0/3, 0/9, 0/10, 0/13, 1/0, 1/1, 1/5 pflegen das Ensemble-Modell
   (EId, ECC, Dienste, Sub-Channels, Ensemblezeit, Journaline-Signalisierung). FIG 0/15 wird
   nach Anhang E dekodiert; inhaltlich ungültige Instanzen werden verworfen und protokolliert.
3. **EwsTracker**: setzt Alert Sets aus 1 bis 4 FIG 0/15 zusammen (C/N = 0 beginnt, NFF zählt
   herunter), trennt Tuned Ensemble (OE = 0) und Other Ensemble (OE = 1).
4. **Bestätigung**: Eine Beobachtung zählt erst, wenn sie innerhalb von 6 s identisch
   wiederholt wurde (`asa.confirmations = 2`). Grund: Ein FIB ist nur mit 16 Bit CRC
   geschützt; bei schlechtem Signal passiert rechnerisch etwa jeder 65 536. zerstörte Block
   die Prüfung. Die Signalisierung wird mindestens sekündlich wiederholt, die Bestätigung
   kostet also deutlich unter einer Sekunde.
5. **AlertLifecycle**: führt Warninstanzen und schreibt Revisionen.

### Was ist eine Warninstanz?

Eine `alert_id` steht für **eine Alarmmeldung** im Sinne der Norm: Trigger → Sustain → End.
Der Incident Identifier wird vom Sender wiederverwendet und ist deshalb ein Attribut, nie
die Identität. Folgemeldungen desselben Incidents (Stage Update/Repeat) sind eigene
Instanzen mit gleichem `incident_id`; die Korrelation ist Sache des Bots.

| Signalisierung | Wirkung |
|---|---|
| Heartbeat | keine Warninstanz; `asa_state = monitoring` |
| Pre-trigger | Instanz wird lokal angelegt, Text-/Audio-Erfassung vorbereitet, **nichts** veröffentlicht |
| Trigger (bestätigt) | `warning.observed`, Revision 1 |
| Trigger → Sustain | kein Ereignis (normale Fortsetzung), nur Protokoll |
| Text neu oder vollständiger, Gebiet vollständig oder geändert | `warning.updated`, Revision +1 |
| End | `warning.transmission_ended` – **keine Entwarnung** |
| Heartbeat bei offener Instanz | End-Phase verpasst: `warning.transmission_ended` mit `phase = unknown` und Hinweis |
| Neuer Trigger nach Sustain oder mit anderem SubChId/Stage/IId | alte Instanz beendet (`phase = unknown`), neue Instanz |
| Sustain ohne vorherigen Trigger | Instanz mit `test_status = unknown`, `kind = unknown`, Gebiet unbekannt |
| OE-Trigger | eigene Instanz ohne Text; kein End-Ereignis (auf diesem Ensemble nicht beobachtbar) |
| Empfangsverlust | **nichts** – Instanz bleibt offen, Empfängerstatus meldet den Ausfall |
| Neustart / lange Lücke | Fortsetzung nur bei passender Signalisierung und Lücke ≤ `asa.resume_window_s`; sonst neue, gekennzeichnete Instanz |

Jede Revision wird zusammen mit Instanzzeile, Outbox-Eintrag und – falls konfiguriert –
AUX-Job in **einer** Transaktion geschrieben. Revisionen sind per Datenbank-Trigger
unveränderlich. Gespeichert wird exakt der String, der gesendet wird.

### Teststatus und Inhalt

- `test_status` folgt zuerst der Signalisierung: Stage 7 = `test`, sonst `actual`, ohne
  empfangene Stage `unknown`.
- Nennt der **Text** die Meldung ausdrücklich Probe/Übung (nicht verneint, „keine Übung“
  wird erkannt), obwohl die Signalisierung „echt“ sagt, wird standardmäßig `unknown`
  gemeldet (`asa.content_hint_policy = conflict_unknown`) und der Befund in
  `evidence.notes` vermerkt. Alternativen: `classify`, `annotate_only`.
- `kind` folgt der Stage: Start/Repeat/Critical = `alert`, Update = `update`.
  `all_clear` wird **nie automatisch** gesetzt. Entwarnungs-Wortlaut im Text wird nur als
  Hinweis vermerkt (siehe [offene-punkte.md](offene-punkte.md)).

### Warntext

Nur tatsächlich Empfangenes, nie Platzhalter.

- **DLS**: Der Dienst, dessen Audiokomponente im signalisierten Sub-Channel liegt, wird
  dekodiert. Der überwachte ASA-Dienst läuft dauerhaft mit, damit das Label *vor* dem Alarm
  bekannt ist (**Baseline**) und allgemeine Programminformation nie als Warntext gilt. Die
  Baseline ist das Label, das eine Schutzzeit (`asa.dls_baseline_guard_s`) vor dem Trigger
  anlag; ein Label, das innerhalb der Schutzzeit erschien, wird übernommen und die
  Vollständigkeit als `unknown` ausgewiesen.
- `content_status = complete` nur mit Beleg: ein beobachteter Karussell-Umlauf oder eine
  beobachtete End-Phase. Ohne bekannte Baseline immer `unknown`.
- **Journaline** (nur mit passendem Backend): neue oder geänderte Objekte im Alarmfenster,
  ausgewiesen als zeitliche Zuordnung, standardmäßig `unknown`.
- Texte werden nach `asa.text_settle_s` Ruhe oder bei Vollständigkeit veröffentlicht.

### Gebiet

Location Codes bleiben vollständig erhalten (Sub-Codes expandiert, Notation `Z1:92C`). Die
Geometrie wird offline nach Anhang F berechnet. Ohne Location Codes gilt normgemäß das
gesamte Versorgungsgebiet des Ensembles (`scope = ensemble`, keine Geometrie). Ein
unvollständiges Alert Set ergibt `status = partial`. Die Relevanz für die konfigurierte
Region ist eine Anzeige und filtert nichts.

## Zeit

- Zeitstempel in UTC. Timeouts und Liveness laufen ausschließlich auf der monotonen Uhr.
- `time_quality`: `synced` (NTP), `broadcast_validated` (Systemzeit weicht höchstens 5 s von
  FIG 0/10 ab), sonst `uncertain`. Die Systemuhr wird nie aus HF-Daten gestellt.
- Quellzeiten (`issued_at` usw.) bleiben `null`: DAB überträgt sie nicht.

## Speicherung

| Datei | Inhalt | Dauerhaftigkeit |
|---|---|---|
| `/data/gateway.sqlite` | Warninstanzen, Revisionen, Rohframes, Outbox, AUX, Audit, Konfiguration | WAL, `synchronous=FULL` |
| `/data/metrics.sqlite` | RF- und Systemzeitreihen | WAL, `synchronous=NORMAL`, entbehrlich |
| `/data/artifacts/` | FIC-Mitschnitte und Audio je Alarm | Ringkontingent |
| `/data/test/` | Test-Namespace (Replay, Simulation, simulierter Bot) | wird je Lauf ersetzt |

Tabellen: `receiver_instances`, `decoder_events`, `alert_instances`, `alert_revisions`,
`raw_frames`, `raw_artifact_refs`, `processor_jobs`, `processor_results`, `outbox`,
`delivery_attempts`, `configuration`, `audit_events`; Metriken: `rf_samples`, `rf_rollup`,
`sys_samples`.

Bei knappem Speicher werden zuerst Rohaufzeichnungen ausgesetzt und alte Artefakte sowie
Detailmetriken entfernt; der Zustand wird gemeldet.

## Übergabe an den Bot

Siehe [contracts/README.md](../contracts/README.md). Kurzfassung: At-least-once mit
stabiler `event_id`, Reihenfolge je `alert_id`, Backoff 1 … 60 s mit Jitter, ein
gemeinsamer Backoff bei nicht erreichbarem Ziel, ACK wird geprüft, 400/413/422 →
Dead Letter, 409 → Konflikt, 401/403 → Pause mit Alarm.

## Replay und Simulation

- Eigener Datenbestand (`/data/test/`), eigener Outbox-Worker, Ziel ist ein im Gateway
  simulierter Bot. `mode` ist `replay` bzw. `simulation`.
- Virtuelle Uhr und aus dem Fixture abgeleitete UUIDs: gleiches Fixture, gleiches Ergebnis.
- Eingaben: `.jsonl`-Zeitleisten (synthetisch, `contracts/fixtures/replay/`) und rohe
  `.fic`-Dateien (eigene Mitschnitte oder der `/fic`-Strom von welle-cli).

## Überwachung und Wiederanlauf

| Ebene | Erkennt | Reaktion |
|---|---|---|
| Supervisor im Decoder-Container | welle-cli beendet, Weboberfläche antwortet nicht, „Null device“, Stick entfernt oder neu eingesteckt, geänderte Einstellungen | Neustart mit Backoff 2 … 60 s; nach 8 Fehlstarts in Folge Container-Ende (Restart-Policy) |
| Watchdog im Gateway | Decoder erreichbar und synchron, aber keine FIBs | `POST /restart`, höchstens 3 je Stunde, danach Alarm |
| Loop-Watchdog im Gateway | Verarbeitungsschleife steht > 120 s | Stack-Dump, Prozessende, Neustart durch Restart-Policy |
| Healthcheck | Prozess **und** Datenfluss der Verarbeitung, Datenbankintegrität | Anzeige (`docker ps`) |

Nach einem Neustart rekonstruiert das Gateway offene Instanzen aus der Datenbank.
