# Entwicklungsauftrag – MeshHessen DAB+ Warning Gateway

**Version:** 1.0 – Entwurf · 22.12.2026  
**Zielplattform:** Raspberry Pi 4/5, Raspberry Pi OS Lite 64 Bit, Docker Compose, RTL-SDR  
**Schnittstellenpartner:** Hessenbot (separater Entwicklungsauftrag)  
**Projektziel:** Autarker Empfang amtlicher Warninformationen über terrestrisches DAB+ mit vollständiger lokaler Nachvollziehbarkeit und austauschbarer Nachrichtenaufbereitung.

## 1. Motivation und Zielbild

MeshHessen verfügt bereits über internetbasierte Warnquellen wie NINA/MoWaS und KATWARN. Bei einem Ausfall der Internetanbindung soll DAB+ als zusätzlicher unabhängiger Empfangsweg dienen. Über den Hessenbot sollen die empfangenen Warnungen gezielt in das lokale Meshtastic-Netz gelangen können.

Der Gateway ist ein eigenständiges, dauerhaft betriebenes Empfangssystem. Er empfängt, dekodiert, speichert und übergibt Warninformationen. Er ist **kein eigenständiger Meshtastic-Bot** und sendet standardmäßig keine Funkmeldungen: Die Entscheidung über Aussendung, Deduplizierung, Kanal, Zielgebiet und Airtime obliegt dem Hessenbot.

Das Ziel ist keine garantierte Vollständigkeit des amtlichen Warnsystems und auch kein Ersatz für zertifizierte Warnempfänger. Die tatsächliche Verfügbarkeit der ausgestrahlten Inhalte sowie die Strom- und Zuführungsresilienz der Rundfunkinfrastruktur sind externe Abhängigkeiten.

### 1.1 Soll-Architektur

```mermaid
flowchart TD
    RF[DAB+ Band III / ASA DE 5C] --> SDR[RTL-SDR USB]
    SDR --> RX[welle-cli / ASA-fähiger Decoder]
    RX --> AD[Decoder-Adapter: FIC, MSC, Text, Audio]
    AD --> CORE[Gateway Core / Zustandsautomat]
    CORE --> DB[(SQLite: Originale, Versionen, Outbox)]
    DB --> UI[Lokales Diagnose-Webinterface]
    DB --> AUX[Optionaler AUX-Processor]
    AUX --> CORE
    DB --> OUT[HTTP Push / Retry]
    OUT --> BOT[Hessenbot Warning Ingest API]
    BOT --> MESH[Meshtastic über lokalen Funkzugang]
```

Der AUX-Processor bearbeitet eine Kopie der Meldung. Die Verbindung zum Hessenbot funktioniert auch ohne AUX; der unveränderte Meldungseingang wird nicht durch ihn blockiert.

## 2. Umfang und Prioritäten

| Priorität | Lieferumfang |
|---|---|
| MUST / P0 | RTL-SDR-Empfang; ASA-Erkennung; persistente Ereignisse; ausstrahlungsbezogene Zustände; tatsächlich verfügbare Warntexte; Webdiagnose; HTTP-Übergabe; Betrieb ohne Internet; Replay; Docker ARM64 |
| MUST / P0 | Warnsignalisierung ohne Text korrekt verarbeiten; Probewarnungen und unbekannte Zustände nicht als reale Meldungen veröffentlichen; AUX-Schnittstelle mit deaktivierbarem Beispiel-Processor |
| SHOULD / P1 | Journaline-Objekte, DLS und zugehörige Metadaten soweit tatsächlich ausgestrahlt; Audioaufzeichnung zu Warnereignissen; Standortcode-Decoder und Kartenansicht; Langzeitmetriken |
| COULD / P2 | Weitere Empfänger/Muxe parallel; lokales Speech-to-Text; Prometheus; optionale alternative Übertragungsadapter |
| Nicht Bestandteil | Eigenentwicklung eines DAB-OFDM-Demodulators, eigenes HF-PCB, Training eines LLM, automatische freie LLM-Veröffentlichung, Modifikation amtlicher Inhalte oder Garantie einer bestimmten Sender-Notstromdauer |

Journaline als Quelle ist früh zu untersuchen. P0 bedeutet: Keine tatsächlich verfügbare Warninformation darf mit pauschalen Dummywerten ersetzt werden. Wenn der betrachtete Dienst keinen maschinenlesbaren Warntext bietet, ist der rein textbasierte End-to-End-Weg noch nicht vollständig realisiert; der Decoder muss das explizit anzeigen. Eine Audio-Transkription ist eine mögliche separate Ausbaustufe, kein stillschweigender Ersatz für einen Originaltext.

## 3. Technische Grundlage und Rechercheauftrag

### 3.1 Empfang

- Primäres Ziel: bundesweiter DAB+-Multiplex auf **5C (178,352 MHz)**, Dienst ASA DE. Konfiguration von Kanal, Ensemble, Service-ID und ggf. Service Component/Subchannel; Identifikatoren aus Empfangsdaten ermitteln, nicht auf den Sendernamen allein vertrauen.
- Der Dienst ASA DE wurde am 10.09.2026 als zusätzlicher MoWaS-Warnweg eingeführt. Er kann regional adressierte Warnungen tragen. Der Empfänger benötigt keine Internetverbindung.
- Empfänger: RTL-SDR mit RTL2832U und geeignetem Tuner, beispielsweise R820T2-kompatibel; Treiber passend zur tatsächlich verwendeten Hardware (insbesondere neuere Stick-Revisionen).
- VHF-Band-III-Antenne, vorzugsweise vertikal; HF- und USB-Zuführung kurz und störungsarm. Gain und Frequenzkorrektur konfigurierbar.
- Dauerhafter Empfang des ausgewählten Ensembles. Keine periodischen Sendersuchläufe oder Programmrotation, welche die verlässliche ASA-/Warntextauswertung unterbrechen.
- Ein Stick überwacht jeweils ein Ensemble. Weitere Muxe erfordern im Regelfall einen zusätzlichen Stick und eine Decoder-Instanz; keine gleichzeitige Vollüberwachung durch sequenzielles Scannen behaupten.
- Aktive Aussendung ist nicht vorgesehen; SDR ausschließlich als Empfänger.

### 3.2 Decoder-Auswahl (Phase 0)

Ausgangspunkt ist **welle-cli** (headless welle.io) mit RTL-SDR. Upstream stellt bereits Ensembleinformationen, FIC-Daten, SNR, Spektrum, Konstellation, Impulsantwort, DLS und weitere Diagnosedaten bereit. Die ASA-Erweiterung muss separat verifiziert oder implementiert werden.

Relevante Vorarbeit: WarnBridge für MeshCore sowie der zugehörige ASA-Fork. Dieser Ansatz beschreibt FIG-0/15- und Journaline-Verarbeitung. Der aktuelle Code dieser Forks konnte bei Erstellung des Auftrags nicht direkt eingesehen werden; der öffentlich beschriebene Funktionsumfang ist **kein Nachweis** der vollständigen Live-Decodierung am heutigen ASA-DE-Dienst. Der Entwickler muss vor Architekturfreigabe:
1. Upstream und Fork auf aktuelle Commits, ARM64-Build, Lizenzen und verfügbare Schnittstellen prüfen.
2. Live auf 5C Ensemble, ASA-Dienst, FIC/FIG 0/15 und ggf. Heartbeat/Testsignale erfassen.
3. Welche Text-/Datendienstkomponenten tatsächlich ausgestrahlt werden, durch Aufnahme und Analyse nachweisen. DLS, Journaline und Audio getrennt prüfen; Journaline nicht voraussetzen.
4. Eine Aufzeichnung mit einem ASA-Testereignis, einen Decoder-Trace und eine dokumentierte Feldzuordnung bereitstellen. Zusätzlich eine echte Warnung beobachten, sobald verfügbar; Testdaten sind bis dahin ausdrücklich Testdaten.
5. Entscheidung dokumentieren: Fork wiederverwenden, gezielte Upstream-Erweiterung oder FIC-Auswertung als eigener Adapter. Lizenzkompatibilität und Pflichten bei Distribution beachten.

Ein vorhandener kontinuierlicher FIC-Stream (z. B. /fic) ist gegenüber reinem periodischen Polling eines flüchtigen Zustands vorzuziehen, sofern die gewählte Variante die erforderlichen Daten liefert. Alternativ ein ereignisbasiertes Interface im Decoder implementieren. /mux.json eignet sich für Monitoring; reine Status-Snapshots dürfen kurze Zustandswechsel nicht unbemerkt verlieren.

### 3.3 Normen und Quellen

- [ETSI TS 104 089 – EWS Systemdefinition, V1.1.1](https://www.etsi.org/deliver/etsi_ts/104000_104099/104089/01.01.01_60/ts_104089v010101p.pdf), insbesondere FIG 0/15, Alert Sets/Groups, Phasen, Incident Identifier (IId), Location Codes und Annex F.
- [ASA – Guidelines, Empfängerstandard TS 104 090 und Downloads](https://www.dabplus.de/asa/). Bei Implementierungsbeginn aktuelle Versionen prüfen.
- [Einführung ASA DE auf 5C](https://www.dabplus.de/2026/09/10/sicherheitsmeldungen-im-dab-radio-deutschlandradio-und-media-broadcast-starten-den-service-asa-de-zum-bundesweiten-warntag/).
- [welle.io Upstream](https://github.com/AlbrechtL/welle.io), [welle-cli Web-Interface](https://github.com/AlbrechtL/welle.io/wiki/Using-the-welle-cli-Web-Interface).
- [WarnBridge Projektbeschreibung](https://tobiasguertler.de/blog/warnbridge-offizielle-katastrophenwarnungen-offline-ins-meshcore-mesh), [WarnBridge Repository](https://github.com/TogeriX-hub/dab-warnings-meshcore), [ASA-Fork](https://github.com/TogeriX-hub/welle.io).

## 4. Funktionale Anforderungen an den Decoder

### 4.1 RF-/FIC-/MSC-Verarbeitung

Der Decoder liefert mindestens die vom gewählten Backend tatsächlich verfügbaren Daten:

- RF-Synchronisation, Kanalsynchronisation, FIC-Decodierung und FIB-CRC-Prüfung; fehlerhafte FIBs für Statistik zählen, nicht zur Warnungsauslösung verwenden.
- ASA-Systemteilnahme, Heartbeat und Warnsignalisierung nach ETSI TS 104 089; vollständige Alert Sets über mehrere FIGs zusammensetzen, Last-/OE-/P/D-/SIV-Felder normgerecht auswerten.
- Originäres Ensemble vs. Other-Ensemble-Verweis unterscheiden. Ein Verweis auf eine Warnung eines anderen Ensembles bedeutet nicht, dass der zugehörige Warntext empfangen wurde.
- Normgerechte Zuordnung zu Ensemble, Service, Subchannel und Warninstanz; Phasen und Stage-Rohwert erhalten.
- Wiederholte FIGs dürfen keine neue Warnung erzeugen.
- Lokale Geofilterung darf die Rohdatenerfassung nicht beschneiden: alle empfangenen Ereignisse archivieren; Hessen-Relevanz separat auswerten.
- Area/Location-Codes vollständig erhalten, auch bei unbekannter Kodierung. Offline-Umrechnung gemäß Norm in tatsächliche Zellflächen (WGS84 GeoJSON) soweit möglich; keine Online-Geocoding-Abhängigkeit. Unbekanntes Gebiet darf weder als ganz Hessen noch als „nicht betroffen“ interpretiert werden.
- Warntext aus den tatsächlich zugehörigen Textdiensten erfassen. DLS-Fragmente, Wiederholungen und Journaline-Objekte korrekt zusammensetzen, Vollständigkeit und Sprache erfassen. Audio und Text zeitlich bzw. anhand normgerechter Verknüpfungen zuordnen. Allgemeine Programminformationen nicht als Warntext verwenden.
- Möglichst kurz nach aktivem Alert relevante Daten dekodieren, ohne die FIC-Überwachung zu unterbrechen.

### 4.2 Zustandsautomat

Empfangszustand, Warnsignalisierung und Inhalt strikt getrennt halten:

| Zustand / Ereignis | Bedeutung |
|---|---|
| Heartbeat | EWS/ASA-Signalisierung vorhanden; kein Alarm |
| Pre-trigger | Vorankündigung, keine Veröffentlichung als bestätigte neue Warnung |
| Trigger / Sustain | Empfang eines tatsächlich aktiven ASA-Alarms; Stage und Testklassifizierung nach Norm auswerten |
| End | Ende der ausgestrahlten Alarmphase; **keine amtliche Entwarnung** |
| RF lost / decoder stalled | Empfang nicht verifizierbar; kein Schluss auf Ende der Gefahr |
| Explizite Entwarnung | Nur bei eindeutig zuordenbarem, tatsächlich empfangenem amtlichem Inhalt/Status, nicht aus Funkstille oder ASA-End abgeleitet |
| Update | Relevante inhaltliche Änderung oder nachträglich vervollständigter Warntext |
| Test / unbekannt | Diagnose/Archiv; keine reale Alarmaussendung des Bots |

Incident Identifier sind wiederverwendbar und nicht global eindeutig. Eine lokal persistierte Warninstanz bekommt deshalb eine UUID (alert_id); die Zuordnung berücksichtigt Ensemble, Service/Subchannel, Incident Identifier, normgerechte Phasen und Lebenszyklus. Nach Neustarts aktive Instanzen aus der Datenbank rekonstruieren. Besteht Unsicherheit beim Wiedererkennen oder beim Zusammenführen, getrennt archivieren und kennzeichnen statt blind zusammenzuführen.

Jede inhaltliche oder relevante Zustandsänderung führt zu einer neuen Revision. Signaldatenänderungen oder periodische Wiederholungen allein erzeugen keine Warnrevision.

### 4.3 Fehlertoleranz und lokale Speicherung

SQLite mit Transaktionen und einem persistenten Volume. Tabellen bzw. äquivalente Strukturen:

- receiver_instances, rf_samples, decoder_events
- alert_instances, alert_revisions (immutable)
- raw_frames / raw_artifact_refs mit Prüfsumme, Decoder-Version und Herkunft
- processor_jobs, processor_results
- outbox, delivery_attempts, configuration/audit_events

Originaldaten und abgeleitete Kurztexte getrennt ablegen, nie Original überschreiben. Empfang, Revision und Outbox-Eintrag atomar speichern. ACK löscht keine Originalmeldung. Standardaufbewahrung als Vorschlag: Warnereignisse 365 Tage; detaillierte RF-Zeitreihe 7 Tage, verdichtete Werte 90 Tage; IQ-/Audio-Dateien begrenztes eigenes Kontingent. Regeln und Limits konfigurierbar. Kritische neue Ereignisse dürfen nicht unbemerkt durch Rohdatenfüllung verloren gehen: freier Platz überwachen, Ringpuffer für große Dateien, Warnstatus bei Speichermangel. Keine unlimitierte Dauer-IQ-Aufzeichnung.

UTC/RFC3339 für Zeitstempel, Quellzeit und lokale Empfangszeit getrennt. Zeitqualität ausweisen (synchronisiert, Broadcastzeit validiert, unbekannt); lokale monotone Zeit für Liveness und Timeouts. System kann mit fehlendem NTP arbeiten; RTC empfohlen. Keine Quellzeit erfinden und kein ungeprüftes Setzen der Systemuhr aus HF-Daten.

### 4.4 Aufzeichnungen und Replay

- Originale FIG/FIB-Daten (ggf. Ausschnitt), Rohtext, dekodierte ASA-Felder und Empfangsmetadaten exportierbar.
- Optional ereignisbezogenes Audio/IQ mit konfigurierbarem Pre-/Post-Buffer. Aufwand und Speichervolumen messen.
- Dateireplay für FIC/Decoder-Events und IQ (falls Backend unterstützt), synthetische Fixtures und Import/Paste von Warntext für Entwicklung.
- Replay immer mit mode=replay, separat sichtbarer Testdatenbank bzw. Namespace und simulierten Bot-Zielen; keine öffentliche Aussendung.
- Replay muss ohne SDR möglich sein. Gleiches Fixture liefert gleiche semantische Ergebnisse (UUIDs/Zeitstempel aus Fixtures oder normalisiert).

## 5. Gemeinsamer Schnittstellenvertrag Gateway → Hessenbot (API v1)

Dieser Abschnitt ist der führende Vertrag für beide Entwicklungsaufträge. Die endgültige Umsetzung muss daraus OpenAPI 3.1 und JSON Schema 2020-12 erstellen; jede inkompatible Änderung benötigt eine neue Major-Version (z. B. v2). Erweiterungen in v1 nur additiv und nach vereinbarten Kompatibilitätsregeln. Beide Projekte verwenden gemeinsame Fixtures und Contract-Tests. Der Vertrag transportiert empfangene Informationen, nicht bereits fertig formatierte Bot-Befehle.

### 5.1 Transport

- **HTTP POST /api/v1/warnings/ingest** am Hessenbot, Content-Type application/json, Authorization: Bearer <pro Gateway provisionierter Token>.
- Ein POST pro Event, kompakte UTF-8-JSON-Daten; maximale Requestgröße zunächst 256 KiB konfigurierbar. Keine binären IQ-/Audio-Daten im Ingest. Optionale Rohdateien verbleiben lokal; interne Referenzen sind keine Aufforderung an den Bot, beliebige URLs abzurufen.
- TLS mit lokaler/verifizierter CA, ohne Internet; alternativ ausschließlich abgesicherte lokale Loopback-/Tunnel-Verbindung. Keine öffentliche unverschlüsselte Token-API. Secret-Dateien/Umgebungsvariablen, nie Tokens in Logs, UI oder Export.
- Gateway sendet zuerst die Originalrevision, anschließend optional ein enrichment-Event. Auch wenn der AUX-Processor fehlt, darf die Originalrevision nicht auf ihn warten.
- Empfangsbestätigung erst nach persistenter Übernahme im Hessenbot. Sie bestätigt **keine LoRa-Zustellung**.
- Gateway-Outbox mindestens At-least-once mit Wiederholung und stabilem event_id-Idempotenzschlüssel. Reihenfolge pro alert_id erhalten, Retry-Backoff (z. B. 1, 2, 4, … max. 60 s plus Jitter); andere Warninstanzen/Empfang nicht blockieren. Heartbeats/Status über getrennte, zusammenfassbare Übertragung.
- Eine veraltete Warnung kann nach Wiederverbindung nachgeliefert werden, erhält dadurch aber keine neue Gültigkeit. Bot bewertet Laufzeit, Aktualität und Modus vor Funkversand.

### 5.2 Ereignistypen und Envelope

Pflichtfelder auf Envelope-Ebene: schema_version, event_id, gateway_id, event_type, mode, observed_at, time_quality, alert_id, revision, source, warning. Optional: reception, processor, evidence. JSON null bedeutet ausdrücklich unbekannt/nicht empfangen. Felder mit Pflichtcharakter (z. B. source.transport, warning.test_status) sind auch bei fehlenden Inhalten vorhanden. Unknown ist ein bewusster Wert, nicht „false“.

| Feld | Typ / Semantik |
|---|---|
| schema_version | String "1.0" |
| event_id | UUID, bei Retry identisch; unterscheidet originäre Revision und enrichment |
| gateway_id | Stabile provisionierte ID, an Token gebunden |
| event_type | warning.observed, warning.updated, warning.transmission_ended, warning.enriched; warning.all_clear nur mit belegbarer amtlicher Entwarnung |
| mode | live / replay / simulation |
| observed_at | UTC RFC3339, lokale Empfangs-/Erstellungszeit des Events |
| time_quality | synced / broadcast_validated / uncertain |
| alert_id | UUID für lokale Warninstanz, im Scope des gateway_id stabil |
| revision | Ganzzahl >=1, monoton bei Originaländerungen; enrichment referenziert exakt dieselbe Revision |
| source | Transport/Quellmetadaten |
| warning | Normalisierte Warninformationen, einschließlich Originaltext |
| reception | Optional: Empfangsdiagnose zum Beobachtungszeitpunkt |
| processor | Nur bei Aufbereitungsereignissen; null oder nicht vorhanden sonst |
| evidence | Herkunfts-/Integritätsnachweise, Rohdatenreferenzen, SHA-256 sofern vorhanden |

source (transport und decoder_name/decoder_version Pflicht; übrige Felder optional/null, sofern nicht durch einen konkreten Zustand benötigt):
- transport: "dab_asa"; broadcaster, channel, frequency_hz, ensemble_id, ensemble_label, ecc, service_id, service_label, subchannel_id, incident_id, phase, stage_raw, other_ensemble_id (unbekannte Werte null). IDs in einheitlich normalisierter Hexdarstellung wo zutreffend, incident_id numerisch.
- phase: pre_trigger / trigger / sustain / end / unknown; Stage-Rohwert numerisch nach Norm. Expliziter Quellenbezeichner/Behörde nur wenn tatsächlich im empfangenen Inhalt identifizierbar.
- cap_identifier: nur übernehmen, wenn tatsächlich verfügbar; niemals aus IId synthetisieren.
- decoder_name, decoder_version, optional firmware/commit.

warning (kind, test_status, original_text, text_origin, content_status, area und language Pflicht; übrige Werte optional/null):
- kind: alert / update / all_clear / unknown (amtlicher Inhalt, nicht mit event_type oder ASA-Phase gleichsetzen).
- test_status: test / actual / unknown, anhand belegbarer normgerechter Signalisierung bzw. empfangenem Inhalt.
- authority, headline, event, description, instruction, severity, urgency, certainty: Textwerte oder null; keine künstliche CAP-Vollständigkeit.
- original_text: empfangener zusammengesetzter Warntext ohne inhaltliche Änderung oder null.
- text_origin: journaline / dls / audio_transcript / other / none; Transkript als abgeleitete Quelle kennzeichnen, Originalaudio separat referenzieren.
- content_status: absent / partial / complete / unknown. „complete“ nur bei belegbarer Vollständigkeit des empfangenen Warntextes, nicht der MoWaS-Originalmeldung.
- language: BCP47 (z. B. de-DE), null falls unbekannt.
- issued_at, onset_at, expires_at: UTC RFC3339 oder null, nur aus Originaldaten; expire bedeutet nicht all-clear.
- area: { description, location_codes, geometry, status }. location_codes Array von normgerecht dokumentierten Code-Strings; geometry null oder GeoJSON Geometry WGS84 lon/lat; status: known / partial / unknown. Ensembleweite Warnung nur mit Normbeleg kennzeichnen (zusätzlich area.scope: ensemble / coded / unknown). Keine synthetische Kreis-/Landeszuordnung ohne Beleg.

reception (optional): snr_db, signal_dbfs, frequency_offset_hz, gain_db, fib_crc_ok, fib_crc_failed, metric_window_s, rf_locked, measurement_at. Alles optional/null, Messfenster definiert; Werte sind Empfangsqualität, keine Authentizitätsbestätigung.

processor (nur enrichment): siehe Abschnitt 6. Ergebnis enthält input_revision und input_sha256, keine Änderung von source/warning. Bot muss das Ergebnis auf genau die bekannte Originalrevision beziehen.

evidence: raw_ref (opakes lokales Artefakt), raw_sha256, original_text_sha256 (UTF-8 des exakt übertragenen original_text), notes; alle optional, aber Hash des Originaltextes für enrichment zwingend. Für explizite Entwarnungen muss zusätzlich eine belegbare Textstelle/Originalquelle mit Zuordnung zur vorherigen Warnung vorliegen.

### 5.3 Beispiel (rein synthetisches Replay-Fixture; keine reale Warnung)

```json
{
  "schema_version": "1.0",
  "event_id": "1725bb2a-53fc-4324-81d1-e123fb8d592e",
  "gateway_id": "mh-dab-01",
  "event_type": "warning.observed",
  "mode": "replay",
  "observed_at": "2026-12-22T13:45:00Z",
  "time_quality": "synced",
  "alert_id": "45cf35ac-48e0-4b00-bd75-e50143642587",
  "revision": 1,
  "source": {
    "transport": "dab_asa",
    "channel": "5C",
    "frequency_hz": 178352000,
    "ensemble_id": null,
    "ensemble_label": null,
    "service_id": null,
    "service_label": "ASA DE",
    "subchannel_id": null,
    "incident_id": 3,
    "phase": "trigger",
    "stage_raw": null,
    "other_ensemble_id": null,
    "cap_identifier": null,
    "decoder_name": "fixture",
    "decoder_version": "1.0"
  },
  "warning": {
    "kind": "alert",
    "test_status": "test",
    "authority": null,
    "headline": "Übungswarnung: Rauchentwicklung",
    "event": "Rauchentwicklung",
    "original_text": "Übung: In Musterstadt kommt es zu Rauchentwicklung. Meiden Sie den Bereich.",
    "text_origin": "other",
    "content_status": "complete",
    "description": null,
    "instruction": null,
    "severity": null,
    "urgency": null,
    "certainty": null,
    "language": "de-DE",
    "issued_at": null,
    "onset_at": null,
    "expires_at": null,
    "area": {
      "description": "Musterstadt",
      "location_codes": [],
      "geometry": null,
      "scope": "unknown",
      "status": "partial"
    }
  },
  "reception": {
    "snr_db": 18.5,
    "signal_dbfs": null,
    "frequency_offset_hz": 12,
    "rf_locked": true,
    "measurement_at": "2026-12-22T13:45:00Z"
  }
}
```

Erstmeldung ohne verfügbaren Text: original_text=null, text_origin=none, content_status=absent. Später vollständig empfangener Text = warning.updated, gleiche alert_id, revision+1, neue event_id. Empfangsende = warning.transmission_ended; kind bleibt letztes belegtes amtliches Ereignis (z. B. alert). Reine HF-Unterbrechungen werden nur als Receiver-Status gemeldet.

### 5.4 Antworten und Fehlertypen

| HTTP | Verhalten |
|---|---|
| 201 | Neue Revision/Event persistent angenommen |
| 200 | Identische event_id mit identischem Payload bereits verarbeitet; ACK zurückgeben |
| 400 / 422 | Schema/semantischer Vertragsfehler; Dead-Letter mit Ursache, kein Endlos-Retry |
| 401 / 403 | Zugang ungültig/falsche gateway_id; Alarm in UI, verzögert erneut nach Konfigurationskorrektur |
| 409 | event_id mit anderem Inhalt oder widersprüchliche Revision; Konflikt archivieren, manuell klären |
| 413 | Request überschreitet Limit, Dead-Letter |
| 429 / 5xx / Timeout | Wiederholung mit Backoff, Retry-After berücksichtigen |

ACK-Beispiel:
```json
{
  "event_id": "1725bb2a-53fc-4324-81d1-e123fb8d592e",
  "status": "accepted",
  "stored": true,
  "duplicate": false
}
```

Der Gateway prüft, dass ACK-event_id zum gesendeten Ereignis gehört und stored=true ist. Ein verlorenes ACK führt nicht zu doppeltem Warnversand.

### 5.5 Receiver-Telemetrie (nicht auf LoRa)

POST /api/v1/warnings/receivers/status, gleiche Authentifizierung; konfigurierbarer Takt (Default 60 s), neuester Status ersetzt ältere, bei Fehlern nicht unbegrenzt aufstauen. Beispiel:
```json
{
  "schema_version": "1.0",
  "gateway_id": "mh-dab-01",
  "mode": "live",
  "observed_at": "2026-12-22T13:45:00Z",
  "time_quality": "synced",
  "sequence": 42,
  "boot_id": "d693b8c2-f09d-45c1-b9ab-f187208759ae",
  "receiver_state": "receiving",
  "channel": "5C",
  "rf_locked": true,
  "snr_db": 18.5,
  "last_valid_fib_at": "2026-12-22T13:44:59Z",
  "last_asa_signal_at": "2026-12-22T13:44:55Z",
  "asa_state": "monitoring",
  "outbox_pending": 0,
  "software_version": "1.0.0"
}
```
receiver_state: starting / receiving / degraded / no_signal / error / maintenance; asa_state: monitoring / active / not_detected / unknown. sequence zählt je boot_id, Bot speichert zusätzlich die eigene letzte Empfangszeit, erkennt veraltete/unplausible Meldungen und zeigt stale an. Heartbeat ist normgemäß während aktiver Warnsignalisierung nicht zwingend vorhanden; Liveness aus gültigen ASA-Signalen und FIC-Aktivität bewerten.

## 6. AUX-Schnittstelle – austauschbare Nachrichtenaufbereitung

### 6.1 Ziel

Der Gateway ist unabhängig vom konkreten Aufbereitungsverfahren. Eine zusätzliche lokale Software kann die Warnung verkürzen, strukturieren, Gefahrenart/Handlungsanweisungen extrahieren oder klassifizieren. Der Nachrichtenfluss ist sowohl mit als auch ohne Zusatzsoftware funktional.

**Referenz:** Extractive Summarization + regelbasierte Kompression vor generativer Zusammenfassung. Das vollständige Original wird immer weitergeleitet und gespeichert. Kein LLM entscheidet über Gültigkeit, Echtheit, Warnstufe, Entwarnung oder HF-Freigabe.

### 6.2 Empfohlene Implementierung

- Optionaler eigener Docker-Service (HTTP-Adapter), lokal im Docker-Netz oder auf separatem Rechner im lokalen LAN. Kein Cloud-Dienst erforderlich.
- Gateway-interner Job-Worker nimmt immutable Originalrevision aus SQLite, POST an konfigurierbare URL wie http://processor:8080/api/v1/process. HTTP-Aufruf läuft nicht in RF-/Decoder-Thread.
- Modus: disabled / enabled_shadow / enabled. Shadow protokolliert Ergebnisse, gibt sie nicht als sendefähigen Kurztext frei.
- Referenz-Processor ohne KI: Identitäts-/Passthrough-Variante (summary=null) und einfache, freigegebene Regeln. Damit kann der Datenweg ohne Modell getestet werden.
- Timeout (Vorschlag 30 s, begrenzt konfigurierbar), Ressourcenlimits, maximal 1 aktiver Job je Warninstanz/Revision. Fehler, Timeout und begrenzte Retry-Versuche führen zu sichtbarem Status; Originalzustellung läuft unabhängig weiter.
- Veraltetes Ergebnis (ältere Revision) nur archivieren, nicht als neue aktuelle Kurzmeldung ausliefern.
- Standard-Bytebudget 200 UTF-8-Byte **inklusive Quellenpräfix, Referenzen etc.** Bot gibt die tatsächliche Kanal-/Formatreserve vor; zunächst konfigurierbarer Wert 160–200 Byte. Kein Abschneiden mitten im Wort, Utf-8-Zeichen, Verbot oder in einer Anweisung.
- Der Processor ist ein unprivilegierter Datenverarbeiter, ohne Bot-Token, RF-Zugriff, Zugriff auf Docker-Socket oder Möglichkeit externe Aktionen auszuführen. Eingabetext ist untrusted, keine Befehle an das Modell.

### 6.3 Request- und Response-Vertrag

POST /api/v1/process  
Request: schema_version="1.0", job_id (UUID, stabil bei Retry), alert (vollständiges Original-Envelope nach §5, ohne processor), input_sha256 (SHA-256 von warning.original_text in UTF-8), constraints:

```json
{
  "max_utf8_bytes": 200,
  "reserved_utf8_bytes": 20,
  "language": "de-DE",
  "preserve_negations": true,
  "preserve_conditions": true,
  "preserve_exceptions": true,
  "preserve_scope": true,
  "allow_new_facts": false
}
```

Wenn kein verwertbarer Originaltext vorhanden ist, kein regulärer Text-Processor-Job; signal_only weiterleiten. Ein separates STT-Plugin kann später eine eindeutig gekennzeichnete Transkription als abgeleitete Information liefern.

Beispiel Response (rein illustrativ; IDs und Hash sind Platzhalter; tatsächliche Werte müssen mit Request übereinstimmen):
```json
{
  "schema_version": "1.0",
  "job_id": "<request UUID>",
  "input_revision": 1,
  "input_sha256": "<64 hex characters>",
  "status": "candidate",
  "method": "extractive_rules",
  "processor_id": "meshhessen-extractor",
  "processor_version": "0.1.0",
  "model_id": null,
  "model_version": null,
  "ruleset_version": "0.1.0",
  "summary": "Übung: Rauchentwicklung in Musterstadt. Bereich meiden.",
  "summary_utf8_bytes": 56,
  "language": "de-DE",
  "incomplete": false,
  "critical_omissions": [],
  "evidence_spans": [
    {"start": 7, "end": 75, "label": "HAZARD_ACTION"}
  ],
  "diagnostics": {
    "runtime_ms": 24,
    "confidence": null,
    "notes": []
  }
}
```

status: candidate / no_summary / over_budget / unsupported / error. summary ist nullable. evidence_spans sind 0-basierte Unicode-Codepoint-Indizes [start,end) im exakt gehashten original_text; keine UTF-8-Byteindizes. Labels z. B. HAZARD, LOCATION, AREA, ACTION, PROHIBITION, CONDITION, EXCEPTION, TIME, UNCERTAINTY. Belege sind Vorschläge, keine Garantie der fachlichen Richtigkeit. Optionale Liste konkreter freigegebener Transformationsregel-IDs für nicht wortgetreue Kompression. Alle Ergebnisse sind **Kandidaten**: Bot/Freigabepolicy trifft die Entscheidung.

Gateway prüft technische Korrespondenz (Job-ID, Revision, Hash, erlaubte Enumwerte, Spangrenzen, angegebene und selbst berechnete UTF-8-Bytegrenze inklusive Reserve). Ein syntaktisch valides Ergebnis ohne nachweisbare Semantik ist nicht automatisch sicher. Unklare, abgeschnittene, überlange oder unvollständige Ausgabe nicht als vollständige Warnung kennzeichnen.

Der Gateway übergibt zulässige Processor-Ergebnisse mit einem neuen warning.enriched-Envelope und unverändertem source/warning an den Bot; processor enthält den Response inklusive input_revision. Kein erneuter Originalwarnungsversand auf LoRa allein wegen eines neuen KI-Ergebnisses.

### 6.4 Leitplanken für spätere lokale KI

Plugins möglich: rules, TF-IDF-Klassifikator, German DistilBERT/NER ONNX, eigenes Extractive-Modell, lokales LLM (z. B. llama.cpp) oder STT. Kein Frameworkzwang und keine NPU-Pflicht.

- Extraktion aus dem belegten Original bevorzugen; Regeln für Kompression versionieren und testen.
- Gefahrenart, tatsächliches Warngebiet, Zeiten, Einschränkungen, Verbote und Ausnahmen erhalten; keine neue Gefahr oder Handlungsempfehlung erfinden.
- Falls Pflichtinformationen nicht in das Budget passen: klar markierter Status over_budget/incomplete; kein willkürliches Weglassen. Bot entscheidet über eine sichere Teilmeldung oder Abrufdetails.
- Modell-/Regelversion, Laufzeit, Ergebnis, Fehler und Hash zu Debugging-Zwecken speichern.
- Generative und transkribierte Inhalte zunächst immer Schattenbetrieb/manuell freigeben. Automatische Freigabe nur nach eigenständiger Qualitätsprüfung, klaren Freigabekriterien und Betreiberentscheidung.

## 7. Lokales Webinterface (MUST)

Browserbasierte, responsive Diagnoseoberfläche ohne extern geladene Schriften, CDN, Cloud oder externe Karten. Sie dient dem Betreiber im lokalen Netz. Keine Radio- oder HF-Sende-Fähigkeit.

### 7.1 Dashboard

- Gesamtzustand mit deutlicher Trennung: SDR verbunden, DAB synchronisiert, gültiger FIC, ASA-Signalisierung beobachtet, letzter Alarm, letzter empfangener Text, Hessenbot-API erreichbar, Outbox, AUX-Status.
- Aktueller Kanal/Frequenz, Ensemble-ID/Name, Service-ID, Subchannel, Gain, Offset, Uhrzeit und Zeitqualität; Firmware/Decoder-Version, Uptime und letzte Neustarts.
- SNR in dB, relative Signalstärke dBFS (falls verfügbar), FIB-CRC-Fehlerquote, FIB/s bzw. gültige FIB/s; Fehlerquote mit eindeutigem Nenner und Messfenster, bei fehlendem Nenner null.
- CPU/RAM, Pi-Temperatur (wenn verfügbar), USB-Drops, freier Speicher, Diskgröße, Datenalter.
- Messwerte mit Zeitstempel und Anzeige „nicht verfügbar“ bzw. „veraltet“. Unkalibrierter RTL-SDR darf keine absolute Feldstärke/RSSI in dBm vortäuschen.
- EWS-Heartbeat bzw. aktive ASA-Signalisierung mit Alter der letzten Beobachtung. „Kein Alarm“ nur bei tatsächlich funktionierendem Empfang; bei Verlust „Empfang unbekannt“.

### 7.2 RF-Analyzer / Zeitreihen

- Verlauf SNR, Empfangspegel, Frequenzkorrektur, FIB-CRC-Rate und Lock; Zeitbereiche Live/15 min/1 h/24 h/7 d.
- Optional TII (Senderkennungen), Spektrum, Konstellation, Impulsantwort und Service-Tabelle aus dem Backend. TII ist nur ein Hinweis auf empfangene Sender; keine unvalidierte Standortzusage.
- Live-Metriken z. B. über SSE/WebSocket (1–2 Hz); Detailansicht nur on demand, keine Überlastung des Decoderthreads.
- Export CSV/JSON; Min/Max/Mittel/Median optional.

### 7.3 Warnungsmonitor

- Tabelle aller Warninstanzen und Revisionen: Zeit, Quelle, Empfangsphase, Warnungsart, Test/Live, Gebiet, Status Text/Weiterleitung, Processor.
- Filter nach Gateway, Zeitraum, tatsächlichem Warngebiet, Phase, Test, Inhalt; Volltextsuche und Anzeige unzugeordneter Rohereignisse.
- Detailansicht: Originaltext, DLS/Journaline-Struktur, Roh-FIGs/decoded JSON, Gebietscodes, empfangene Quelle, Zeitqualität, alternative Revisionen, Kandidaten-Kurztext, UTF-8-Bytes und Extraktionsbelege, Übergabeversuche/ACK.
- Signalverlauf zum Zeitpunkt des Ereignisses; optional lokale Audiowiedergabe, Karte mit offline vorhandenen Geometriedaten, Export eines anonymisierten Debug-Bundles. Bei fehlenden Gebietsdaten keine Fantasieflächen.

### 7.4 Einstellungen und Test

- Kanal, SDR-Seriennummer, Gain/Auto, PPM, Service-Auswahl, Gateway-ID, API-Ziel, TLS-CA, AUX-URL/Timeout/Bytebudget, Aufbewahrung, Zeitzone für Anzeige.
- Nur Admin darf Änderungen ausführen; persistieren, validieren, Audit-Log, klarer Hinweis auf kurzen Empfangsverlust bei Retune/Restart. Secrets maskieren. Read-only Nutzer optional.
- API-Verbindung testen, Processor-Test mit synthetischem Text, Replay starten/stoppen, Diagnosedateien exportieren. Simulierte und echte Daten visuell trennen; keine versehentliche Live-Aussendung aus Debugseite.
- Kein Remote-Shell-Endpoint; keine beliebigen HTTP-Ziele für nicht autorisierte Nutzer.

## 8. Deployment, Docker und Offlinebetrieb

Empfohlen: Docker Compose mit getrennten Services decoder, gateway, optional processor. Alle Services für linux/arm64; Multi-Stage-Build, reproduzierbar gepinnte Versionsstände/Digests, base OS dokumentieren. Eine AMD64-Fassung für Entwicklung/Replay ist sinnvoll.

- Nur decoder bekommt USB-Zugriff. libusb/udev-Strategie für Zugriff auf tatsächlichen Stick inkl. Hotplug nach Neustart/Umstecken dokumentieren und testen. Kein privileged=true als Standard; keine Weitergabe des Host-Docker-Sockets. Falls Bus-Mapping erforderlich, Zugriff über passende Gerätegruppen/cgroup-Regeln minimieren. DVB-Kerneltreiber-Konflikte auf dem Host dokumentieren.
- Gateway-Core z. B. Python/FastAPI + SQLite; Programmiersprache austauschbar. Klare IPC/API zwischen Decoder und Gateway. Decoder-Webserver intern, Gateway-UI kontrolliert im LAN verfügbar.
- Persistente Volumes /data und /config; Secrets separat. Benötigte Images, Pakete, Modelle, Assets, Gebietsdatensätze offline vorhalten; Containerstarts auch ohne DNS/NTP/Registry.
- restart policy, Healthchecks für Prozess **und** aktiven Datenfluss. Ein Docker-Healthcheck allein startet einen ungesunden Container nicht automatisch neu: Supervisor/Watchdog mit begrenzten Neustarts, Backoff, Eskalation vorsehen.
- Logs rotieren und stetig abführen; keine blockierten stdout/stderr-Pipes. HTTP-Timeouts auch bei lokalem Decoder; Watchdog soll festhängende Warnverarbeitung erkennen, nicht nur einen erreichbaren Statusendpoint.
- API-Client und AUX-Worker vom Empfang entkoppeln. CPU/RAM/Disk-Limits, Threading und Lastverhalten auf Pi dokumentieren.
- Betrieb über DC-/USV-/LiFePO4-Infrastruktur möglich. Kein Cloud-Lizenz-/Online-Aktivierungszwang.
- Geregeltes Herunterfahren, Wiederanlauf nach abruptem Aus-/Einschalten, SQLite-Integritätscheck und dokumentiertes Backup/Restore.
- Authentifizierte Admin-Oberfläche, keine öffentlichen Ports per Default. Eine lokale Adresse des Hessenbots verwenden, statische IP oder lokal auflösbaren Hostnamen, keine zwingend externe DNS-/MQTT-Abhängigkeit.

Beispiel-Verzeichnis (Konzept, kein einsatzfertiges Compose):
```text
dab-warning-gateway/
  compose.yml
  .env.example
  decoder/                 # gepinnter Fork/Adapter + Dockerfile
  gateway/                 # Zustandsautomat, Speicherung, Outbox, API, UI
  processor-example/       # AUX-Referenz ohne KI
  contracts/               # OpenAPI, JSON Schema, Fixtures
  config/
  tests/                   # unit, integration, replay, contract
  docs/
```

## 9. Abnahmekriterien

Die folgenden Zahlen sind vorgeschlagene Engineering-Ziele, keine bereits gemessenen Garantien. Bei der Hardwareinbetriebnahme Review der Werte.

| ID | Test | Mindestanforderung |
|---|---|---|
| D01 | Live-Empfang 5C | Ensemble und ASA-Dienst identifiziert, Zustand korrekt angezeigt |
| D02 | Normgerechtes ASA-Testsignal / FIC-Fixture | Alert Set vollständig dekodiert; Test separat; Heartbeat erzeugt keine Warnung |
| D03 | Mehrfach-FIG/Reboots/IId-Wiederverwendung | Keine Doppelinstanz für Wiederholung, neue echte Instanz nicht unterschlagen |
| D04 | Warntext fehlt/kommt später | Originalrevision ohne erfundenen Text, Update mit belegtem Text |
| D05 | Endphase, RF-Verlust, echte Entwarnung | Endphase/RF-Verlust erzeugen keine amtliche Entwarnung |
| D06 | Parserfehler / CRC / falscher Service | Keine Veröffentlichung fehlerhafter oder fremder Textdaten als Warnung |
| D07 | Bot offline 24 h + Neustart | Originalevents und Reihenfolge erhalten, Wiederzustellung nach Erreichbarkeit; keine automatische Aussendung veralteter Warnung |
| D08 | ACK verloren, doppelter POST | Dieselbe event_id; genau eine persistente fachliche Übernahme |
| D09 | AUX deaktiviert/fehlerhaft/langsam | Empfang und Originalzustellung unbeeinträchtigt; Kandidat separater Zustand |
| D10 | AUX ungültiger Hash/überlang/alte Revision | Kandidat verworfen bzw. archiviert, keine aktuelle Ausgabefreigabe |
| D11 | Ohne Internet/DNS/NTP | Empfang, Archiv, Web-UI, lokaler Bot und AUX funktionieren mit vorinstallierten Assets |
| D12 | Signal-/Stickverlust, USB-Hotplug | Fehler sichtbar, Wiederanlauf automatisch; Ziel <=120 s nach Wiederverfügbarkeit |
| D13 | Dauerbetrieb | Mindestens 168 h auf Pi 4 mit RTL-SDR, Messwerte, Speicher-/Thread-Trends, keine ungeklärten Hänger |
| D14 | Performance | Ziel: <=5 s vom vollständig dekodierten relevanten Ereignis bis lokale Persistenz/erstem Zustellversuch bei intaktem LAN; keine Aussage über Rundfunkzuführung oder noch fehlenden Text |
| D15 | Offline-Diagnose | Diagramme, Originale, API-/AUX-Status und Replay exportierbar; keine externen Abfragen |
| D16 | Sicherheit | Unzulässiger API-Zugriff, manipuliertes Schema, Test-/Replay-Isolation und Secret-Redaktion nachweisbar |
| D17 | Reale Ende-zu-Ende-Warnung | Bei verfügbarer realer Aussendung: Rohdaten → Inhalt → revisionssichere Bot-Übernahme belegt; sonst offen, nicht durch synthetischen Test als live bestanden deklarieren |

Hardwaremessungen: CPU/RAM/Temperatur, Leistungsaufnahme an Versorgung, Empfindlichkeit/Signalstabilität, Verarbeitungszeit, Bootzeit. Gesamtsystem mit Funk und AUX ohne Internet testen. Fehlende echte Warntextübertragung ist ein dokumentierter Blocker für die vollautomatische Textweiterleitung.

## 10. Meilensteine und Lieferobjekte

1. **Machbarkeit:** Nachweis des ASA-Empfangs, Auswahl Decoder/Fork, Nachweis/Befund der Textdienste, Lizenzprüfung.
2. **Decoder MVP:** Docker ARM64, kontinuierliche FIC-/ASA-Dekodierung, Zustandsautomat, Rohdaten und Replay.
3. **Gateway:** SQLite, Outbox, gemeinsamer Schnittstellenvertrag, Bot-Mock, Telemetrie.
4. **Webdiagnose:** Live-RF, Warnarchiv, Detailansicht, Einstellungen, Datenexport.
5. **AUX:** Beispielservice, Kandidaten- und Fehlerpfad, Test-/Shadow-Mode.
6. **Integration:** parallel entwickelter Hessenbot-Ingest, Offline-E2E mittels Fixture, Hardwaretest und reale Live-Verifikation sobald verfügbar.
7. **Pilotbetrieb:** Schattenbetrieb, 7-Tage-Soak-Test, Betreiberfreigabe; erst dann gezielte manuell kontrollierte Funkversuche.

Zur Übergabe gehören Quellcode, Dockerfiles/Compose, Offline-Installations-/Recovery-Handbuch, Referenzkonfiguration, OpenAPI/JSON Schema, gemeinsame Testfixtures, automatisierte Tests, dokumentierte Decoder-Versionen/Abhängigkeiten/Lizenzen, RF-Aufzeichnungen (rechtmäßig teilbar), Testergebnisse und Liste offener Einschränkungen.

**Definition of Done:** Ein zweiter Entwickler kann einen Raspberry Pi mit SDR nach Anleitung ohne externe Laufzeitdienste betreiben, Warnsignalisierung und vorhandene Inhalte nachvollziehen, den AUX-Processor beliebig ein-/ausschalten und die vollständigen Originaldaten zuverlässig an den lokalen Hessenbot übergeben. Sicherheitskritische Veröffentlichung bleibt bis zur gesonderten Freigabe im Schattenbetrieb.
