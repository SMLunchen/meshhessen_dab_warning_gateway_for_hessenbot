# Entwicklungsauftrag – Hessenbot: externe Warnquellen und DAB+-Integration

**Version:** 1.0 – Entwurf · 22.12.2026  
**Zielprojekt:** [chrishaef/Hessenbot](https://github.com/chrishaef/Hessenbot)  
**Gegenstelle:** MeshHessen DAB+ Warning Gateway  
**Schnittstellenvertrag:** Abschnitt 5 und 6 des begleitenden Dokuments `MeshHessen_DAB_Warndecoder_Entwicklungsauftrag.md` (API v1); beide Aufträge müssen gemeinsam implementiert und getestet werden.

## 1. Ausgangslage und Ziel

Hessenbot bietet bereits Warninformationen u. a. über !warning und NINA/KATWARN an. Die dokumentierte Bot-Installation nutzt MQTT und zusätzlich eine direkte TCP-Verbindung zu einem Gateway. Der hier beschriebene Auftrag erweitert die bestehende Warnfunktion um eine **lokal erreichbare, quellenoffene Ingest-Schnittstelle**. DAB+ ist die erste neue Quelle; spätere weitere Offline-Quellen sollen grundsätzlich über Adapter integrierbar sein.

Der Bot nimmt Originalwarnungen von einem oder mehreren DAB-Gateways entgegen, speichert Warnungsrevisionen, ordnet Warnungen geografisch und quellenübergreifend ein und kann verifizierte, kompakte Meldungen über vorhandene Meshtastic-Verbindungen zustellen. Der Bot entscheidet über die Aussendung, nicht der DAB-Gateway und nicht ein nachgeschaltetes Sprachmodell.

Der Entwickler prüft zunächst den aktuellen Repository-Stand (bestehender Warnadapter, Datenmodell, Scheduler, Portal, RF-/MQTT-Transport und Konfigurationsmechanismus). Der Quellcode war bei Auftragserstellung nicht direkt abrufbar; die vorhandene Funktion ist anhand der öffentlichen [Hessenbot-Dokumentation](https://forum.meshhessen.de/showthread.php?pid=61&tid=24) bekannt. Daher benennt der Auftrag fachliche Module und Verträge, keine vermeintlich bereits vorhandenen Klassen oder Dateipfade.

### Ziele

- Ergänzen, nicht ersetzen: Onlinequellen und DAB-Quelle parallel behandeln.
- Empfang und Verwaltung ohne Internet ermöglichen; HF-Funktion ohne öffentliches MQTT nachweisen.
- Originale, Updates und mögliche Kurztexte revisionssicher archivieren; Test-, Live- und Replay-Daten strikt unterscheiden.
- Kompakte Aussendung ohne unnötige Airtime und Mehrfachwarnung.
- Warnungsdetails auch dann auf Anfrage liefern, wenn kein Internet mehr existiert.
- Verständlicher Diagnosezustand: Ausfall des Warnempfängers ist nicht mit dem Nichtvorliegen einer Warnung gleichzusetzen.

## 2. Architektur

```mermaid
flowchart TD
    N[NINA / MoWaS / KATWARN - vorhandene Adapter] --> CORE[Gemeinsamer Warning Core]
    D1[DAB Gateway 1] --> API[Lokale authentifizierte HTTP Ingest API]
    D2[DAB Gateway 2] --> API
    API --> CORE
    CORE --> DB[(Persistente Warnungsdatenbank)]
    DB --> DEDUP[Korrelation, Relevanz, Freigabe]
    DEDUP --> BUILD[Message Builder / Bytebudget]
    BUILD --> QUEUE[Persistente Sendewarteschlange]
    QUEUE --> RF[Lokaler Meshtastic-Funkzugang]
    QUEUE --> MQ[MQTT optional]
    DB --> WEB[Bestehendes Webportal / Admin]
    DB --> CMD[Anfrage: !warning / Details]
```

Der vorhandene Bot bleibt zentrale fachliche Instanz. Wenn bereits ein Warnspeicher oder ein Message-Scheduler existiert, diesen erweitern bzw. mit einer klaren Migration integrieren, statt einen zweiten konkurrierenden Warndienst zu bauen. Getrennte Failure Domains für Empfang, Verarbeitung und Versand.

## 3. Gemeinsame Schnittstelle (MUST)

### 3.1 Endpunkte

| Methode/Pfad | Aufgabe |
|---|---|
| POST /api/v1/warnings/ingest | Persistente Übernahme einer Warnrevision oder eines Aufbereitungsergebnisses |
| POST /api/v1/warnings/receivers/status | Empfängerzustand/Heartbeat (keine neue Warnung) |
| GET /api/v1/warnings/health | Authentifizierter Dienstzustand, optional für Betriebsintegration; keine vertraulichen Daten |
| GET /api/v1/warnings/active | Optionale lokale Leseschnittstelle für Diagnose/Client-Integration, paginiert, Zugriff geschützt |

Die beiden POST-Verträge einschließlich JSON-Beispielen, Typen, Enums, Reply-Semantik und AUX-Contract sind im Gateway-Auftrag Abschnitt 5/6 vollständig beschrieben und gelten verbindlich. OpenAPI und JSON Schema als gemeinsam gepflegte Dateien in beiden Repositories übernehmen; API-Version und Kompatibilität in CI prüfen. Eine externe Quelle erhält keine Möglichkeit, direkt einen Sendebefehl oder einen unvalidierten HF-Kanal zu übergeben.

### 3.2 Eingehende Daten

| Gruppe | Beispiele |
|---|---|
| Identität | schema_version, gateway_id, event_id, alert_id, revision |
| Zustand | event_type, mode, observed_at, time_quality |
| Quelle | DAB-Kanal/Frequenz, Ensemble-ID, Service-ID/Subchannel, Incident Identifier, ASA-Phase und Stage, Decoder-Version |
| Amtlicher Inhalt | kind, test_status, Originaltext, Warnungsüberschrift, Gefahr, Herausgeber, Beschreibung, Anweisung |
| Qualität | text_origin, content_status, language, ggf. abgeleitetes Audio-Transkript separat gekennzeichnet |
| Zeit | Empfang, Ausgabe, Beginn, Ende/Gültigkeit (unbekannte Werte null) |
| Geografie | originale ASA Location Codes, GeoJSON-Flächen wenn ermittelbar, Gebietsbeschreibung, Scope/Kenntnisstand |
| Herkunft | optionaler CAP-Identifier (nur wenn tatsächlich übermittelt), Rohdatenreferenz, Prüfsummen |
| Empfang | SNR, dBFS, FIB-CRC, Frequenzoffset, Lock, Messfenster, Messzeit |
| Aufbereitung | input_revision, original_text-Hash, Kandidat, Bytezahl, Belegspannen, Methode, Version, Status, Fehler und Auslassungen |

Keine CAP-Daten vortäuschen, wenn DAB diese nicht übermittelt. Nicht alle CAP-Felder müssen zur Aufnahme vorhanden sein. Ein normgerecht empfangenes Signal ohne Warntext ist ein valides Empfangsereignis, aber keine textlich vollständige Warnung.

### 3.3 Ingest-Logik

1. Request-Limit, Authentifizierung und Gateway-Zuordnung prüfen. Token ist an gateway_id gebunden; HTTPS im LAN mit lokaler CA bzw. abgesicherter Tunnel/Loopback.
2. Striktes Schema v1 validieren; mode, test_status, event_type, revision und erlaubte Zustandsübergänge prüfen. Numerische Werte/GeoJSON und Zeitangaben auf Plausibilität begrenzen. Keine externen URLs aus Payload automatisch abrufen.
3. Roh-Envelope unverändert speichern; eindeutiger event_id-Index. Identische Wiederholung => 200 duplicate ACK. Abweichender Inhalt mit derselben ID => 409, sichtbar im Konfliktlog.
4. Fachlichen Datensatz und Verarbeitungseintrag in derselben Transaktion anlegen. ACK erst nach Commit; HTTP 201 für neue Annahme. Bot kann unmittelbar nach ACK abstürzen, ohne Verarbeitung zu verlieren.
5. alert_id nur in Verbindung mit gateway_id als lokale Warninstanz identifizieren. Originalrevisionen monoton verwalten. Eine ältere/spät zugestellte Revision darf aktuellen Inhalt nicht zurückrollen; historische Daten separat erhalten. Gleiches Revisions-Level mit abweichenden Originaldaten = Konflikt.
6. Processor-Ergebnis als separate Version zum Original archivieren, Hash und input_revision abgleichen, keine Überschreibung des Originals. Kommt enrichment vor der Originalrevision an, begrenzt zwischenparken (z. B. 10 min) bzw. im Audit verwerfen, aber nicht senden.
7. Ein dauerhafter Worker normalisiert, korreliert und prüft Daten, erzeugt bei Bedarf einen Sendekandidaten. Asynchrone HF-Aussendung außerhalb des Ingest-Threads.

HTTP-ACK und Fehlercodes siehe verbindlichen Gateway-Vertrag. ACK bedeutet gespeicherte Übernahme, keine Aussendefreigabe, kein Funk-ACK und keine bestätigte Zustellung beim Endgerät.

## 4. Gemeinsames Warnungsdatenmodell

Alle Quellen über Adapter in ein gemeinsames internes Modell überführen. Bestehende CAP-basierte Quellen weiterhin mit ihren vollständigen Metadaten verarbeiten. Keine Felder in den Originaldatensätzen ändern.

| Entität | Inhalt |
|---|---|
| warning_incident | Interne, stabile Bot-UUID, kurze lokale Referenz für !warning, fachlicher Status, Relevanz, Statuskenntnis |
| source_warning | Original-ID im Quellscope, Gateway, Kanal, Quellenidentität; optional CAP-ID, Incident-ID |
| warning_revision | Originalpayload, Text, Geometrie, belegte Zeit-/Statuswerte, Versionsfolge |
| correlation | Zuordnung mehrerer Quellen/Empfänger, Score, Begründung, Konfliktzustand |
| enrichment | Unveränderliche Aufbereitungskandidaten mit Hash und Referenz zur Originalrevision |
| gateway_status | Letzter empfangener Status, RF/ASA, Outbox, Liveness, Fehler |
| dispatch_candidate | Geplante Funknachricht, Inhalt, Policyentscheidung, Bytezahl, Ziel/Route |
| dispatch_attempt | Sendeversuche und Transportbelege, ggf. Mesh-Packet-ID, Ergebnis |
| audit | Manuelle Korrelation, Freigabe, Policyänderung, Konflikt und Testbetrieb |

Falls das bestehende Datenbankmodell andere Tabellen erfordert, gleichwertig integrieren. Datenbankmigration mit Backup/Rollback, keine Änderungen an historisch gespeicherten Meldungen ohne Kennzeichnung.

### 4.1 Drei getrennte Statusachsen

| Statusachse | Mögliche Werte |
|---|---|
| Übertragungszustand DAB | pre_trigger, trigger, sustain, end, receive_unknown |
| Fachlicher Warnzustand | active, updated, official_all_clear, expired, unknown |
| Verarbeitung/Zustellung | stored, held, candidate, approved, queued, attempted, accepted_by_transport, failed, uncertain |

Hinzu kommen test_status (test/actual/unknown), mode (live/replay/simulation), Textstatus und Quellenqualität.

**Nicht verhandelbar:**
- ASA-Endphase, Verstummen des Senders, Ablauf des Heartbeats, Verlust des Gateways oder Ende einer Gültigkeitsfrist sind **keine amtliche Entwarnung**.
- Nur explizite, belegbare, der richtigen Warninstanz und dem zutreffenden Teilgebiet zugeordnete Entwarnungen können eine fachliche Entwarnung auslösen.
- Unbekannte Warnungsart, fehlende Warnstufe, unklarer Teststatus oder unklare Geografie müssen als solche angezeigt werden. Keine automatische Ableitung „höchste Warnstufe“ oder „ganz Hessen“ aus fehlenden Feldern.
- Eine unverifizierte Korrelation darf nicht die Entwarnung einer anderen Warninstanz bewirken. Konflikte anzeigen und sicher behandeln.

## 5. Quellenübergreifende Deduplizierung

Der Bot bekommt möglicherweise dieselbe amtliche Warnung über mehrere DAB-Gateways und über die bestehenden Onlinequellen. Ziel: keine unnötigen Doppelmeldungen im LoRa-Netz, aber auch keine Unterdrückung verschiedener Gefahrenlagen.

### 5.1 Stufen

1. **Transport-Deduplizierung:** event_id eindeutig; wiederholter POST verändert keine Sendewarteschlange.
2. **Instanz-Deduplizierung:** gateway_id + alert_id + revision; identische Originalrevisionen und identische Aufbereitungskandidaten nur einmal verarbeiten.
3. **Quellen-Deduplizierung:** Nachweis identischer CAP-ID, falls wirklich vorhanden, oder belastbare normgerechte gemeinsame DAB-Referenz einschließlich Lebenszyklus, Multiplex/Service etc. IId alleine reicht nicht.
4. **Quellenkorrelation:** Normalisierte Originaltexte, jeweiliges Warngebiet (geografische Überlappung), Gefahrentyp, Zeitfenster und bekannte Behörde vergleichen. Hashgleichheit des Textes alleine genügt nicht bei generischen Formulierungen.
5. **Konservative Entscheidung:** Sicher übereinstimmende Quellen in ein Incident verlinken; unsichere Ähnlichkeit als mögliche Dublette markieren. Weder automatisch zusammenführen noch aufgrund eines schwachen Mappings eine gefährliche Warnung unterdrücken. Bei Unsicherheit je nach Policy zurückhalten/manuell prüfen oder separat gekennzeichnet berücksichtigen.

Zuerst deterministische Methoden, bei Bedarf Fuzzy-Matching; kein cloudbasierter Embedding-Dienst als Voraussetzung. Parametrisierung der Zeitfenster, Ähnlichkeitsschwellen und Gebietskriterien; protokollierte Entscheidung. Stets vollständige Originale aller Quellen erhalten.

### 5.2 Änderungen und neue Zusatzinformationen

- Gleiche Gefahr und gleiche Handlungsempfehlungen, zusätzliche Empfangsbestätigung: keine neue Aussendung.
- Technisch neue DAB-Revision mit erstmals verfügbarem Text: kann eine relevante Ergänzung sein, sofern noch keine gleichwertige Meldung veröffentlicht wurde.
- Relevante inhaltliche Änderung, neue Handlungsanweisung, neues Gebiet, neue zeitliche Einschränkung: als Update behandeln und über die normale Policy neu bewerten.
- Neuer KI-Kandidat ohne geänderte amtliche Fakten: grundsätzlich keine erneute automatische Funkmeldung.
- Konflikt zwischen Quelle A und B: beide Versionen zeigen, nicht „die neueste gewinnt“ ohne fachlich belastbare Zuordnung.
- Entwarnung oder Update nach längerer Offlinephase: auf Referenz, Zeit und Gültigkeit prüfen, veraltete Events archivieren; keinen alten Alarm allein wegen Queue-Nachlieferung neu auslösen.

## 6. Geografische Relevanz und Zielgebiete

- Warngebiete aus CAP-Polygonen, Verwaltungsschlüsseln und dekodierten DAB-Geozellen nutzen. GeoJSON WGS84 (lon/lat), getrennte Originalcodes behalten.
- Hessen-Grenzen, Kreise/Gemeinden und ggf. AGS/ARS offline versioniert bereitstellen; nicht bei jeder Warnung eine Kartendienst-/Geocoding-Abfrage durchführen.
- Gateway-Standort ist nicht das Warngebiet und nicht automatisch das Zielgebiet. Geofilter mit Überschneidung des Warngebiets und konfigurierten Regionen; auch hessenweit und länderübergreifend prüfen.
- Polygone/Zellen nicht unzulässig auf einen Punkt vereinfachen. Grenzen robust behandeln, ggf. konservative Überlappung.
- Aus ungenauer Gebietsbeschreibung oder unbekannten Location Codes keine angebliche exakte Zuordnung erzeugen. Status unknown/partial für Betreiberprüfung und Abfrage erhalten.
- Für !warning vorhandenen Standortmechanismus des Bots weiterverwenden, möglichst ohne externe Geocodierung. Standortdaten mit Aktualität auswerten. Kein stiller Fallback auf Bot-Standort bei unbekannter Nutzerposition, sofern dadurch irreführende Warnabdeckung entsteht; Nutzer alternativ Kreis/Ort angeben lassen.
- Aussendung in konfigurierte Funkregion/Kanäle; Meshtastic-Broadcast ist nicht geografisch exklusiv, deshalb muss das **tatsächlich betroffene Gebiet in der lesbaren Funknachricht stehen**. Keine Annahme, dass Empfänger automatisch geografisch gefiltert werden.

## 7. Nachrichtenaufbereitung und AUX-Resultate

Der Gateway übergibt stets Originaldaten; der optionale AUX-Processor liefert später zusätzliche Kurztext-Kandidaten. Hessenbot muss beide unabhängig verarbeiten können. Bestehende Verfahren zur Formatierung von NINA-/KATWARN-Meldungen sollen nach Möglichkeit dieselbe Engine bzw. dieselbe Freigabepolicy verwenden.

### 7.1 Message Builder und harte Anforderungen

- Standardziel max. 200 UTF-8-Byte **für die komplette Funknachricht**, inkl. Quelle, Kurz-ID, Präfix, Teilmeldungshinweis u. Ä. Pro Kanal/Transport konfigurierbar; tatsächliches Meshtastic-Payload-Limit prüfen. Bytezahl final mit len(text.encode("utf-8")) bzw. Äquivalent messen, niemals Zeichenanzahl gleichsetzen.
- Mindestinformationen, soweit vorhanden und sicher belegbar: Quelle, Gefahrenart, tatsächliches Warngebiet, wichtige Handlungsanweisungen, Verbote, Bedingungen, Ausnahmen, Zeitbegrenzungen. Entwarnung/Update/Test deutlich kennzeichnen.
- Originalwert und gekürzte Version getrennt. Keine freie Ergänzung von Warnstufen, Handlungen oder Ortsnamen. Regelbasierte, freigegebene Kompression, extraktive Textstellen bevorzugen. Kein unkontrolliertes Abschneiden mit substring.
- Wenn alle notwendigen Fakten nicht passen: Kandidat als unvollständig markieren; nicht Vollständigkeit suggerieren. Geeigneter Fallback ist nur eine belegte, eindeutig als Kurz-/Teilinfo bezeichnete Meldung mit Referenz auf lokal abrufbaren Originaltext, sofern die verbleibende Aussage nicht irreführend ist. Bei fehlender sicherer Mindestinformation ausschließlich Archiv/Admin-Anzeige. Mehrteilige Funkmeldungen nur explizit konfiguriert, koordiniert, begrenzt und mit gemeinsamer ID; jede einzelne Nachricht muss korrekt interpretierbar sein.
- Quellkennzeichnung z. B. "DAB/ASA" bzw. kombinierte Quellen in Details. Keine Behauptung, eine gekürzte Meldung sei das unveränderte amtliche Original.

### 7.2 Kandidatenprüfung

Processor-Kandidat nur berücksichtigen, wenn:
- alert_id/gateway_id/revision passend, input_sha256 stimmt mit Originaltext überein.
- status=candidate, Engine/Regelversion zugelassen, keine critical_omissions, nicht incomplete, erlaubtes Format, Bytebudget inkl. Bot-Zusätzen eingehalten.
- Verneinungen, Bedingungen, Ausnahmen, Zeit-/Gebietsangaben und zentrale Handlungsanweisungen nach der jeweiligen zugelassenen Methode erhalten. Mechanische Prüfungen sind keine Garantie inhaltlicher Wahrheit.
- Bei generativer Zusammenfassung oder Audio-Transkription: zunächst ausschließlich Shadow/manuelle Freigabe, unabhängig von Modell-Konfidenz.
- Nur vorab getestete, konservative, explizit freigegebene automatische Methoden zulassen. Rohtext-Extraktion kann ebenfalls kritische Aussagen verlieren, daher geeignete Tests und Freigabe erforderlich.
- Ein spätes Ergebnis darf keine inzwischen überholte Revision veröffentlichen. Generativer Kandidat darf niemals kind, test_status, severity oder Fachstatus ändern.

Entscheidungskette:

| Fall | Standardverhalten |
|---|---|
| DAB-Signal ohne Warntext | Im Portal sichtbar; keine erfundene Gefahrenmeldung. Optional später nach Betreiberfreigabe neutrale Signal-Info mit belegter Quelle/Region, sofern tatsächlicher Alarm und Ausgabe zulässig. Keine reguläre automatische Funkwarnung als Default. |
| Vollständiger Text vorhanden, AUX aus | Bestehende deterministische / unveränderte sichere Ausgabe nach Policy; sonst zur Prüfung |
| AUX gültiger Kandidat | Im Portal vergleichbar; automatische Verwendung nur bei explizit zugelassener Methode und bestandener Policy |
| AUX Timeout / Fehler / over_budget | Original bleibt vorhanden; sicherer Fallback oder Prüfung; keine Abhängigkeit des Bot-Empfangs vom Processor |
| Nachträglich vervollständigte Warnung | Aktuelle Revision gegen bereits gesendete Fakten vergleichen; ggf. Update |
| Entwarnung lediglich aus ASA-Endsignal abgeleitet | Verwerfen als Entwarnung; nur Empfangszustand dokumentieren |

Beispielhafte Testmeldung (fiktiv):
```text
DAB/ASA W7F2: UEBUNG Musterstadt: Rauchentwicklung. Bereich meiden.
```
Die Testkennzeichnung ist Teil des Budgets. W7F2 ist eine Bot-lokale Referenz, keine globale amtliche Warnungs-ID. Kollisionen bei Kurz-IDs durch persistente Zuordnung und Prüfung verhindern.

## 8. Funkversand und Resilienz

### 8.1 Lokaler Betrieb ohne öffentliches Internet

Ein lokal funktionierender DAB-Receiver alleine genügt nicht. Der komplette Pfad DAB-Gateway → Hessenbot → Meshtastic-Gerät muss offline erreichbar und stromversorgt sein.

- Gateway sendet an eine lokal erreichbare Bot-IP bzw. einen lokal auflösbaren Namen.
- Der Hessenbot muss ohne externe APIs starten und Warnungsspeicher, DAB-Ingest und Detailanfragen weiterhin bedienen können. Fehlschläge der NINA-/KATWARN-Onlineadapter nur als Quelle offline behandeln; keine blockierende Initialisierung.
- Vorhandenen direkten Meshtastic-Transport (TCP zu lokalem Node; ggf. USB/seriell) nutzen/erweitern. MQTT nur optionaler Transport. Dokumentierter Nachweis mit abgeschaltetem Internet und öffentlichem MQTT-Broker.
- Im Krisenfall, wenn der zentral betriebene Hessenbot nicht über das lokale LAN erreichbar ist: als Ausbau eine lokale abgespeckte Bot-Instanz oder lokale Warning-Core-Instanz vorsehen. Der DAB-Gateway sammelt bis dahin persistent; er wird nicht automatisch selbst zum Sender.
- Mehrere Bot-Instanzen dürfen nicht unkoordiniert gleichzeitig dieselbe Warnung ins erreichbare Mesh senden. Je Funkregion aktiver Dispatcher mit administrativ definiertem Failover/Leader-Regelung. Ohne koordinierbaren Failover keine parallele automatische Aussendung in überlappende Funkbereiche. Keine Internet-Leader-Abhängigkeit.
- Keine automatische Behauptung, der öffentliche MeshHessen-MQTT-Server oder alle Gateways seien im Blackout verfügbar.

### 8.2 Sendewarteschlange und Airtime

- Persistente, pro Incident/Revision/Kanal/Aussendetyp eindeutige Sendeschlüssel. Getrennte Pending-/Approved-/Sent-/Failed-/Uncertain-Zustände.
- Wiederholte Ingest-Requests oder Bot-Neustarts sollen keine unkontrollierten Doppelübertragungen auslösen. Transaktionale Outbox + idempotenter Dispatch soweit Transport erlaubt. Bei Absturz zwischen Funk-Übergabe und Speicherung kann genau-einmal-Funkversand nicht garantiert werden; unklare Zustellung markieren und nach konservativer Policy entscheiden, statt blind erneut zu senden.
- Meshtastic-API-Akzeptanz ist keine Empfangsbestätigung aller Nodes. Paket-ID/Transportstatus protokollieren; Broadcasts nicht als garantiert zugestellt melden.
- Priorisierung neuer kritischer Informationen/Entwarnungen gegenüber Routineabfragen, aber keine willkürliche Ableitung einer Gefahrklasse. Verarbeitung weiterhin kompatibel zur vorhandenen Bot-Warteschlange.
- Standard: ein Broadcast pro relevantem Incident/Update und Zielkanal; keine periodische Wiederholung des gleichen DAB-Alarmtexts bloß wegen Sustain/Heartbeat.
- Kanal-Allowlist, Quelle, Warngebiet, Mindestintervall, Retrylimit, Rate-Limits, globale Airtime-/Queue-Grenzen und Betreiberfreigabe konfigurierbar. Backpressure und sichtbare Admin-Eskalation statt Warnungen still zu verwerfen.
- Bei Short Slow beachten: Funkzeit ist knapp. Keine Roh-JSON-/GeoJSON-/Journaline-Payloads über normale Textnachrichten übertragen. Diagnosetelemetrie bleibt im LAN bzw. optional MQTT, niemals automatische HF-Telemetrieflut.
- Kein pauschales Hinzufügen eines zweiten MQTT- und RF-Versands, wenn die vorhandenen Gateways dadurch dieselbe Nachricht erneut auf Funk bringen.
- Gesetzliche/konfigurierte Funkbeschränkungen, Duty Cycle und User-Traffic nicht umgehen.
- ACK/Status-Abfragen vorzugsweise lokal; keine öffentlichen Bestätigungs-Broadcasts pro Empfänger.

### 8.3 Betriebsmodi der Warnquelle

| Modus | Wirkung |
|---|---|
| disabled | Quelle deaktiviert; kein neues Live-Processing/kein Versand |
| shadow (Default) | Annehmen, speichern, vergleichen, Sendekandidaten berechnen; keine öffentliche Aussendung |
| manual | Betreiber prüft konkrete aktuelle Revision und gibt gezielt frei |
| automatic | Nur nach geprüfter Betriebsfreigabe und expliziter Policy; sichere Teilmengen, harte Prüfkriterien und Stop-Schalter |

Replay/simulation sind unabhängig vom gewählten Betriebsmodus nie als echte Warnung sendefähig. Testwarnungen dürfen nur separat und eindeutig gekennzeichnet auf explizit konfiguriertem Testkanal nach Testfreigabe gesendet werden; realer öffentlicher Test nicht versehentlich möglich. Ein globaler Kill-Switch muss geplante HF-Aussendungen zuverlässig stoppen, ohne Archiv/Empfang zu deaktivieren.

## 9. Erweiterung der Bot-Abfragen

Bestehenden Befehl !warning weiterverwenden; genaue Syntax anhand aktueller Bot-Implementierung anpassen. Folgende Erweiterung ist vorgeschlagen:

| Kommando | Verhalten |
|---|---|
| !warning | Aktuelle relevante Warnungen für belastbar bekannten Nutzerstandort aus lokalem Speicher; Quelle und Datenalter kennzeichnen |
| !warning <Ort/Kreis> | Gezielte Abfrage anhand offline vorhandener Verwaltungsdaten |
| !warning <Kurz-ID> | Aktuelle Detail-Kurzfassung der identifizierten Warnung |
| !warning details <Kurz-ID> | Weitere belegte Originalinfos (paginiert, begrenzte Menge via DM; ggf. Hinweis auf lokales Portal) |
| !warning status | Kompakter Quellenzustand, letzte erfolgreiche Aktualisierung/ASA-Empfangsqualität (keine umfangreiche Diagnosetelemetrie) |

Keine Meldung darf als allgemein warnungsfrei interpretiert werden, wenn Daten veraltet oder nicht verfügbar sind: z. B. "Keine relevanten Warnungen im lokalen Bestand. DAB-Empfang unbekannt seit …". Keine irreführenden Online-Links als einziger Detailabruf bei Internetausfall. Kapazitätsgrenzen, Abfrage-Cooldown, vorhandene Kanal-/DM-Regeln und bestehende Befehle beachten.

## 10. Hessenbot-Webportal: neue Warnungsverwaltung

- Dashboard pro Quelle/Gateway: last_seen, Uptime sofern übertragen, Kanal, SNR, letzte gültige FIC/ASA-Beobachtung, Empfängerzustand, Datenalter, ausstehende Zustellung. Receiver-Statuswerte älter als konfigurierbare Schwelle (z. B. 3 Statusintervalle) als stale; ausreichend aktuelle Heartbeats bedeuten nicht automatisch Warntext verfügbar.
- Aktive und historische Warnungen mit Quelle(n), Originaltext, Gebiet, Gültigkeit, Test-/Live-Markierung, Empfangsphase und fachlichem Status getrennt.
- Detaillierte Revisionsansicht mit NINA-/DAB-Vergleich, Flags für unsichere Korrelation, abweichende Texte/Handlungsanweisungen, Entwarnungszuordnung und Quelle.
- Originaltext vs. AUX-Kandidat vs. tatsächlich geplante/übertragene Funkmeldung nebeneinander; Byteanzahl, Herkunft/Version, Belegspannen, Validierungsresultat, Zeitpunkt und Transport.
- Kartenansicht mit lokal verfügbaren Geometrien und eindeutiger Kennzeichnung ungenauer Warngebiete. Bei unbekannter Geometrie keine Fläche erfinden.
- Ingest-, Konflikt- und Delivery-Log, Retry/Dead-Letter, Audit, Quellenstatus und Fehler.
- Operator-Workflow: Review, Kandidat bearbeiten (als manuell bearbeitete Version, niemals Original ändern), freigeben, zurückhalten, Korrelation prüfen, Replay nur Testumgebung.
- Freigabe bindet an Incident, Revision, exakten Nachrichtentext/Hash und konkrete Zielkanäle; bei Revision/Policy-/Textänderung neu prüfen. Test- und Replay-Schutz darf nicht durch Editieren des Kurztextes aufgehoben werden.
- Admin: Quellen konfigurieren, Token provisionieren/rotieren/deaktivieren, Zielregionen/Kanäle, Betriebsmodi, globale Sperre und Retry-Policy. Rollen/Rechte für Ansicht vs. Freigabe; keine Tokens im öffentlichen Portal.
- Bestehendes Portal kann öffentliche Informationen getrennt anbieten. Rohdaten, interne Statusdetails, Geheimnisse, Debug und manuelle Sende-Funktionen ausschließlich administrativ geschützt.
- UI/Assets offline nutzbar; große externe Karten-/Bibliotheksabhängigkeiten vermeiden.

## 11. Sicherheit, Datenhaltung und Betrieb

- Ingest nicht öffentlich exponieren. Authentifizierung je Gateway, Rechte nur zur Warn-/Statusübermittlung des eigenen Gateways; TLS/CA offline provisionierbar; keine Trust-on-first-use- oder TLS-Disable-Standardeinstellung.
- Gateway-Authentifizierung belegt den internen Transportabsender, nicht die kryptografische Echtheit des terrestrischen Rundfunkinhalts. RF-Qualität und CRC sind ebenso keine Echtheitsprüfung.
- Eingaben untrusted: Schema-/Längenlimits, XSS-sichere Rendering-Strategie, parameterisierte Datenbankabfragen, Rate-Limits, ungültige GeoJSON begrenzen, keine Befehls-/Prompt-Injection in Bot-Dispatcher.
- Deduplizierung und Schutz gegen Replay über stabile IDs und Payload-Hashes. Zeitstempel zur Plausibilität, aber nicht allein als Auth-Nachweis; fehlendes NTP berücksichtigen.
- Speicherung/Audit mit Rotation und Backup. Warnungen und fachliche Revisionen nicht ohne definierte Aufbewahrungsregel löschen. Rohdateien verbleiben primär am Gateway; kein beliebiges URL-Fetching.
- Bei Ausfall des Bots: Gateway puffert. Bei Ausfall des Gateways: Bot zeigt letzte Daten und deren Alter, weiterhin vorhandene Onlinequellen nutzen.
- Kein Eintrag einer amtlichen Entwarnung durch Timeout. Abgelaufene/unsichere Warnungen sinnvoll kennzeichnen; für Veröffentlichungsentscheidungen bei nicht vertrauenswürdiger Zeit konservativ bleiben.
- Metriken: Ingest-Anzahl/Fehler/Duplikate, Last-Seen, Korrelationskonflikte, Warnungsdurchlaufzeit, Warteschlangengröße, Sendestatus, abgelehnte KI-Kandidaten, Bytegrößen und geschätzte/erfasste Airtime.
- Vor öffentlichem Produktivbetrieb mit zuständigen Warnstellen/BBK und Betreiber des Mesh abstimmen, welche verkürzte Weiterverbreitung, Quellkennzeichnung und Freigabe zulässig/sinnvoll ist. Kein amtlicher Warnmultiplikator-Status behauptet.

## 12. Abnahmetests

| ID | Testfall | Erwartung |
|---|---|---|
| B01 | Bestehende Warnquellen und !warning | Regression: bestehende Funktionen und Berechtigungen bleiben intakt |
| B02 | Valider DAB-Envelope | Persistente Übernahme, korrektes ACK, nachvollziehbares Original |
| B03 | Doppelte event_id / verlorenes ACK | Ein fachlicher Eingang, kein doppelter Dispatch |
| B04 | Gleiche ID anderer Payload | 409 + Konfliktlog, keine Überschreibung |
| B05 | Alte oder ungeordnet eintreffende Revision | Aktueller Zustand bleibt korrekt; Historie vollständig |
| B06 | DAB-Signal ohne Text, spätere Vervollständigung | Keine Erfindung, korrektes Update |
| B07 | ASA-End / RF-Ausfall / Gateway-Stale | Keine amtliche Entwarnung; sichtbarer Empfangsstatus |
| B08 | Teilentwarnung / echte Entwarnung | Nur belegte zugeordnete Warnung/Teilfläche betroffen |
| B09 | DAB+ und NINA identisches Ereignis | Sichere Korrelation, Originale erhalten, keine unnötige zweite HF-Warnung |
| B10 | Verschiedene Warnungen mit ähnlichem Text/gleichem IId | Keine unsichere automatische Zusammenführung |
| B11 | Enrichment korrekt / veraltet / manipuliert / ohne Original | Hash/Revision geprüft, Kandidat passend oder zurückgehalten |
| B12 | Umlaute, Kurz-ID, Präfix, 200-Budget | Komplette Ausgabe hält Byte-Limit ein; keine abgeschnittenen kritischen Aussagen |
| B13 | Negation, Bedingung, Ausnahme, Zeit, Gebiet | Regression-Fixtures: keine Bedeutungsumkehr oder kritische Auslassung bei automatisch freigegebenen Methoden |
| B14 | Replay/Test/unknown test_status | Keine reale automatische Aussendung; Testkanal nur bewusst freigegeben |
| B15 | Multi-Gateway / mehrere Botinstanzen | Kein unkoordiniertes doppeltes HF-Broadcasting; dokumentierte Failover-Semantik |
| B16 | Kein Internet, DNS, NTP oder öffentliches MQTT | Lokaler Gateway-Ingest, Persistenz, !warning und lokaler RF-Transport funktionieren |
| B17 | Verlust der Netzwerkverbindung 24 h, Queue-Replay | Ereignisse nachgeliefert, aber alte Warnungen nicht unberechtigt neu gesendet |
| B18 | Auth-Fehler, falsche Gateway-ID, XSS, Oversize | Abwehr und Audit ohne Ausfall der übrigen Quellen |
| B19 | Bot-Neustart vor/nach Dispatch | Warteschlange bleibt konsistent; unklare Übertragung markiert, keine blinde Wiederholung |
| B20 | Admin-Kill-Switch / Widerruf einer Freigabe | Versand stoppt, auch bereits wartende Jobs; Empfang/Archiv laufen weiter |
| B21 | Unbekanntes Gebiet/fehlende Zeit | Keine falsche „ganz Hessen“-/„warnungsfrei“-Aussage oder unzulässige automatische Sendung |
| B22 | Warnmeldungssturm / Gateway-Retry-Sturm | Begrenzter Ressourcenverbrauch, priorisierte Behandlung, verantwortbare Funklast |
| B23 | Gemeinsame Live-E2E-Abnahme | Sobald reale DAB-Aussendung nachweisbar: identische Revision von Originalaufnahme bis Bot-Archiv und kontrollierte Testentscheidung; bis dahin Live-Abnahme als offen ausweisen |

Zusätzlicher Zielwert: Bei gesundem lokalem LAN und normaler Last ACK innerhalb 2 Sekunden nach Eingang, Verarbeitung unabhängig von RF. Keine garantierte RF-Zustellzeit. Replay/Contract-Tests können die API vor Fertigstellung des SDR-Gateways prüfen.

## 13. Meilensteine

1. Bestehenden Hessenbot analysieren: Warnquellen, Cache/DB, Webportal, Sendewarteschlange, TCP/MQTT und Offline-Start. Integrationsentscheid dokumentieren.
2. Gemeinsame OpenAPI-/JSON-Schema- und Mock-Fixtures veröffentlichen; Bot-Ingest samt Authentifizierung, Datenbankmigration, ACK/Idempotenz.
3. Gemeinsame Warnverwaltung, Lebenszyklus, Korrelation, Geofilter, Originalarchiv und Receiver-Status.
4. AUX-Kandidaten und sichere Message-Builder-Policy; Byte-/Regressions-Tests, keine automatische Freigabe generativer Modelle.
5. Webportal, Abfragen, Sendewarteschlange/Betriebsmodi, kontrollierte lokale RF-Integration.
6. Integration mit realem DAB-Gateway, Offline-Test, Multi-Gateway, Restart-/Failover-Test.
7. Schattenbetrieb; fachliche Review realer Warnungen; Freigabe der Regeln/Quellen/Regionen durch Betreiber, erst dann kontrollierter Produktionspilot.

**Lieferobjekte:** Pull Request im Hessenbot-Repository, Migrations- und Rollback-Anleitung, Konfigurationsbeispiele, versionierter Ingest-/Status-/AUX-Vertrag, Contract- und Regressionstests, Offline-Installations-/Recovery-Handbuch, Dokumentation der Befehle und Adminfunktionen, Testergebnisse und Liste offener Einschränkungen.

**Definition of Done:** Der Bot kann Originalwarnungen und optional aufbereitete Kandidaten über eine stabile lokale API von mehreren DAB-Gateways aufnehmen, sicher deduplizieren, offline anzeigen und auf Anfrage aus dem lokalen Speicher liefern. Die öffentliche HF-Aussendung bleibt unter expliziter Betreiberkontrolle; ohne Internet und öffentliches MQTT ist ein kompletter lokaler Übertragungsweg nachgewiesen. Unbekannte Datenqualität, Empfangsausfall und echte amtliche Entwarnung sind jederzeit unterscheidbar.
