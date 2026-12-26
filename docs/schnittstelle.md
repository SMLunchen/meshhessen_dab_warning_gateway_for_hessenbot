# Eigenen Empfänger anbinden (API v1)

Das Gateway gibt jede empfangene Warnung an **einen** HTTP-Dienst weiter. Gebaut wurde das
für den Hessenbot, festgelegt ist es nicht darauf: Jeder Dienst, der die unten beschriebenen
Endpunkte anbietet, kann an seine Stelle treten – ein eigener Bot, eine Hausautomation, ein
Archiv, eine Brücke in ein anderes Funknetz.

Dieses Dokument ist die Anleitung dazu. Maßgeblich im Zweifel sind die maschinenlesbaren
Dateien im Verzeichnis [`contracts/`](../contracts/README.md):

| Datei | Inhalt |
|---|---|
| [`contracts/openapi/hessenbot-ingest-v1.yaml`](../contracts/openapi/hessenbot-ingest-v1.yaml) | die drei Endpunkte als OpenAPI 3.1 |
| [`contracts/schema/warning-envelope-v1.schema.json`](../contracts/schema/warning-envelope-v1.schema.json) | ein Ereignis (JSON Schema 2020-12) |
| [`contracts/schema/ingest-ack-v1.schema.json`](../contracts/schema/ingest-ack-v1.schema.json) | die Empfangsbestätigung |
| [`contracts/schema/receiver-status-v1.schema.json`](../contracts/schema/receiver-status-v1.schema.json) | der Empfängerzustand |
| [`contracts/fixtures/envelopes/`](../contracts/fixtures/envelopes) | Beispielereignisse, wie das Gateway sie erzeugt |
| [`examples/receiver_minimal.py`](../examples/receiver_minimal.py) | ein vollständiger kleiner Empfänger zum Abschreiben |
| [`tools/check_bot_ingest.py`](../tools/check_bot_ingest.py) | prüft einen Empfänger gegen den Vertrag (72 Einzelpunkte) |

In Pfaden, Einstellungen und Dateinamen steht aus der Entstehung heraus „bot“ oder
„hessenbot“ (`bot.url`, `secrets/bot_token`). Gemeint ist immer: der Empfänger der Ereignisse.

## In fünf Minuten

```sh
pip install jsonschema
python examples/receiver_minimal.py --token mein-geheimnis --gateway-id mh-dab-dev --port 8443

# zweites Terminal: Gateway ohne SDR starten und auf den Empfänger zeigen lassen
BOT_URL=http://host.docker.internal:8443 REPLAY_TARGET_URL=http://host.docker.internal:8443 \
BOT_TOKEN=mein-geheimnis GATEWAY_ID=mh-dab-dev docker compose -f compose.dev.yml up --build
```

In der Oberfläche (`http://127.0.0.1:8080`, admin / dev-admin) unter „Test & Replay“ eine
Fixture abspielen: Im ersten Terminal erscheint je Ereignis eine Zeile. Alles, was so
ankommt, trägt `mode = replay` – Testdaten.

## Wer verbindet sich wohin

Das **Gateway** baut die Verbindung auf, der **Empfänger** nimmt sie an. Der Empfänger muss
das Gateway nicht kennen und nie erreichen. Abfragen („gib mir die letzten Warnungen“) gibt
es in v1 nicht; ist der Empfänger nicht erreichbar, hebt das Gateway die Ereignisse auf und
liefert sie nach.

```
RTL-SDR -> Decoder -> Gateway  --HTTP POST-->  Empfänger (dein Dienst)
                                 <-- 201 + Bestätigung --
```

## Was der Empfänger anbieten muss

| Endpunkt | Pflicht | Zweck |
|---|---|---|
| `POST /api/v1/warnings/ingest` | ja | ein Ereignis entgegennehmen und bestätigen |
| `POST /api/v1/warnings/receivers/status` | nein | Zustand des Empfangs, etwa einmal je Minute. Fehlt der Endpunkt, steht im Gateway nur ein Hinweis; Warnungen sind nicht betroffen |
| `GET /api/v1/warnings/health` | nein | für den Knopf „Bot-Verbindung testen“ in der Oberfläche |

**Anmeldung:** Jede Anfrage trägt `Authorization: Bearer <Token>`. Der Token ist ein
gemeinsames Geheimnis, das du festlegst, und gehört zu genau einer `gateway_id`. Er belegt,
welches Gateway liefert – nicht, dass der Rundfunkinhalt echt ist.

**Format:** `Content-Type: application/json`, UTF-8, ein Ereignis je Anfrage, höchstens
256 KiB. Zeitlimits des Gateways: 3 s für den Verbindungsaufbau, 10 s je Anfrage.
Weiterleitungen (3xx) folgt es nicht.

### Ereignis annehmen

```http
POST /api/v1/warnings/ingest
Authorization: Bearer mein-geheimnis
Content-Type: application/json

{ "schema_version": "1.0", "event_id": "e3603a84-…", "gateway_id": "mh-dab-01", … }
```

Antwort, **nachdem** das Ereignis dauerhaft gespeichert ist:

```http
HTTP/1.1 201 Created
Content-Type: application/json

{ "event_id": "e3603a84-…", "status": "accepted", "stored": true, "duplicate": false }
```

Das Gateway prüft diese Bestätigung: Sie muss dem Schema entsprechen und dieselbe `event_id`
nennen. Erst dann gilt das Ereignis als übergeben. Alles andere wird wiederholt.

| Antwort | Bedeutung | Was das Gateway daraufhin tut |
|---|---|---|
| `201` + Bestätigung | neu gespeichert | fertig |
| `200` + Bestätigung mit `duplicate: true` | dieselbe `event_id` mit demselben Inhalt lag schon vor | fertig |
| `400`, `413`, `422` | kein JSON, zu groß, Schema verletzt | legt das Ereignis als „abgelehnt“ ab; kein weiterer Versuch von selbst |
| `409` | dieselbe `event_id` mit anderem Inhalt, oder dieselbe Revision unter anderer `event_id` | legt es als „Konflikt“ ab; ein Mensch klärt |
| `401`, `403` | Token unbekannt bzw. gehört nicht zu dieser `gateway_id` | Hinweis in der Oberfläche, Zustellung pausiert und versucht es jede Minute erneut |
| `429`, `5xx`, keine Antwort, alles Unerwartete | vorübergehend | wiederholt mit 1, 2, 4 … höchstens 60 s Abstand, beachtet `Retry-After` |

### Zustellregeln, auf die du dich verlassen kannst

- **Mindestens einmal.** Geht eine Bestätigung verloren, kommt dasselbe Ereignis noch
  einmal: gleiche `event_id`, bytegleicher Inhalt. Antworte dann mit `200` und
  `duplicate: true`. Die `event_id` ist der Schlüssel dafür.
- **Reihenfolge je Warnung.** Zu einer `alert_id` ist immer nur das älteste offene Ereignis
  unterwegs; Revision 2 kommt nie vor Revision 1. Verschiedene Warnungen werden nebeneinander
  zugestellt (bis zu vier Anfragen gleichzeitig).
- **Nachlieferung macht nichts neu.** War der Empfänger eine Stunde weg, kommen die
  Ereignisse danach mit ihrer ursprünglichen `observed_at`. Ob eine Warnung noch gilt,
  entscheidet der Empfänger.
- **Empfang wartet nicht.** Die Zustellung läuft getrennt vom Empfang; ein langsamer oder
  abwesender Empfänger kostet keine Warnung.

## Ein Ereignis lesen

Gekürztes Beispiel – der Beginn einer Alarmmeldung, zu der (noch) kein Text empfangen wurde.
Vollständige Beispiele liegen in `contracts/fixtures/envelopes/`.

```json
{
  "schema_version": "1.0",
  "event_id": "e3603a84-d233-5d32-bd3d-f95600ff50f8",
  "event_type": "warning.observed",
  "alert_id": "8051779d-c6a2-5e1f-809c-ca9c2908897a",
  "revision": 1,
  "gateway_id": "mh-dab-01",
  "mode": "replay",
  "observed_at": "2026-12-22T13:44:12Z",
  "time_quality": "synced",
  "source": {
    "transport": "dab_asa", "channel": "5C", "frequency_hz": 178352000,
    "ensemble_id": "10BC", "ensemble_label": "TEST ENSEMBLE", "ecc": "E0",
    "service_id": "D001", "service_label": "ASA TEST", "subchannel_id": 5,
    "phase": "trigger", "stage_raw": 0, "incident_id": 5,
    "decoder_name": "dabgw-fic", "decoder_version": "0.1.0+fixture-b5f6e54c2238"
  },
  "warning": {
    "kind": "alert", "test_status": "actual",
    "original_text": null, "text_origin": "none", "content_status": "absent", "language": null,
    "area": {
      "scope": "coded", "status": "known",
      "location_codes": ["Z1:92C", "Z1:92D"],
      "geometry": { "type": "MultiPolygon", "coordinates": ["…"] },
      "description": null
    }
  },
  "reception": { "rf_locked": true, "snr_db": 18.5, "fib_crc_ok": 40, "fib_crc_failed": 0, "…": "…" },
  "processor": null,
  "evidence": { "notes": [], "raw_ref": "gw:mh-dab-01:alert:8051779d-…", "raw_sha256": "73b41446…" }
}
```

| Feld | Bedeutung |
|---|---|
| `event_id` | eindeutig je Ereignis; Schlüssel für Wiederholung und Duplikat |
| `alert_id` | eine Alarmmeldung vom Trigger bis zum Ende. Folgemeldungen desselben Vorfalls haben eine neue `alert_id` und dieselbe `source.incident_id` |
| `revision` | zählt je `alert_id` hoch, sobald sich etwas ändert (Text kommt dazu, Gebiet vollständig, Aussendung endet) |
| `event_type` | was am Gateway geschehen ist: `warning.observed` (neu), `warning.updated` (neue Revision), `warning.transmission_ended` (Aussendung beendet), `warning.enriched` (Zusatz eines Hilfsprozesses zu einer vorhandenen Revision, siehe unten) |
| `mode` | `live` = vom Sender empfangen. `replay` und `simulation` = Testdaten |
| `observed_at`, `time_quality` | wann das Gateway es beobachtet hat (UTC), und wie verlässlich dessen Uhr ist |
| `source.phase` | Zustand der Aussendung: `pre_trigger`, `trigger`, `sustain`, `end`, `unknown` |
| `source.stage_raw` | Alarmstufe 0 bis 7 (Tabelle in [`contracts/README.md`](../contracts/README.md)); 7 ist die Test-Stufe |
| `warning.test_status` | `test`, `actual` oder `unknown` – aus der Stufe und, falls vorhanden, dem Wortlaut |
| `warning.original_text` | der empfangene Warntext, unverändert, oder `null` |
| `warning.content_status` | `absent` (kein Text), `partial`, `complete`, `unknown` |
| `warning.area.scope` | `coded` = bestimmtes Gebiet, `ensemble` = gesamtes Sendegebiet, `unknown` |
| `warning.area.location_codes` | Gebiet in der Notation der Norm (`Z<Zone>:<Hex>`) |
| `warning.area.geometry` | dasselbe als GeoJSON (`Polygon` oder `MultiPolygon`, WGS 84), oder `null` |
| `reception` | Messwerte rund um das Ereignis, oder `null`. Sagt etwas über den Empfang, nichts über die Echtheit des Inhalts |
| `evidence.notes` | Hinweise für Menschen; der Teil vor dem ersten Doppelpunkt ist stabil (Liste in `contracts/README.md`) |

### Fünf Regeln für die Auswertung

1. **Testdaten bleiben Testdaten.** Bei `mode` ungleich `live` nie handeln, als wäre es
   echt – nichts aussenden, niemanden alarmieren.
2. **`warning.transmission_ended` ist keine Entwarnung.** Es heißt nur: Der Sender hat
   aufgehört, diese Meldung auszustrahlen.
3. **`null` heißt „nicht empfangen“, `unknown` heißt „unbekannt“.** Keines von beiden heißt
   „nein“ oder „harmlos“. Das Gateway erfindet nichts dazu.
4. **Unbekannte Felder ignorieren.** Innerhalb von v1 kommen nur optionale Felder hinzu;
   wer bei unbekannten Feldern ablehnt, sperrt sich selbst aus.
5. **Der ASA-Funktionstest ist echt signalisiert.** Auf „DR Deutschland“ (5C) läuft alle
   fünf Minuten ein Testalarm für einen Standort in Paris, gesendet mit einer echten
   Alarmstufe. Das Gateway kennzeichnet ihn mit dem Hinweis `asa_function_test` in
   `evidence.notes`; die signalisierten Werte bleiben, wie sie gesendet wurden.

`warning.enriched` trägt in `processor` das Ergebnis eines optionalen Hilfsprozesses (ein
gekürzter Text als Vorschlag). Das Original ist immer zuerst da und hängt nie davon ab. Wer
damit nichts anfangen will, speichert das Ereignis und ignoriert es – annehmen muss man es
trotzdem, sonst bleibt es in der Warteschlange des Gateways.

Wer den Vorschlag nutzt, liest in `processor`:

| Feld | Bedeutung |
|---|---|
| `status` | `candidate`: vollständiger Vorschlag. `over_budget`: Es passt nicht alles in die erlaubten Nachrichten. `no_summary`: kein Vorschlag |
| `summary` | der Kurztext – bei einem mehrteiligen Ergebnis die erste Nachricht |
| `parts` | die Funknachrichten in Sendereihenfolge, jede für sich im Bytebudget; `parts[0]` ist `summary`. Fehlt das Feld oder ist es leer, besteht das Ergebnis aus `summary` allein |
| `parts_needed` | so viele Nachrichten bräuchte das vollständige Ergebnis; größer als die Zahl der `parts`, wenn mehr nötig wären als erlaubt |
| `incomplete`, `critical_omissions` | `true` und eine Liste dessen, was fehlt, wenn nicht alles hineinpasst. Ein solches Ergebnis ist nie als vollständig auszugeben |
| `applied_rules`, `evidence_spans` | womit gekürzt wurde und von welcher Stelle des Originals jedes Stück stammt |

Das Gateway hat an jedem Ergebnis geprüft: Es gehört zu genau dieser Revision und diesem
Text, und **jede** Nachricht hält das Bytebudget ein (`aux.max_utf8_bytes` minus Reserve,
gezählt in UTF-8-Bytes); mehr als `aux.max_parts` Nachrichten kommen nie an. Ob und wie
gesendet wird – alle Teile, nur der erste, mit welcher Nummerierung –, entscheidet der
Empfänger. Die Reserve ist für das gedacht, was er selbst davorsetzt („1/2", eine Kennung).
Was ein Empfänger beim Senden mehrerer Nachrichten beachten sollte, ist für den Hessenbot
ausgeschrieben in der
[Anpassungsdefinition](../Hessenbot_Anpassung_Mehrteilige_Kurztexte.md); zwei Ereignisse zum
Einspielen liegen unter [`contracts/examples/`](../contracts/examples/).

## Zustand des Empfangs (optional)

Etwa einmal je Minute (`bot.status_interval_s`) schickt das Gateway seinen Zustand an
`POST /api/v1/warnings/receivers/status`: Empfang vorhanden oder nicht, Kanal, SNR, letzter
gültiger Datenblock, `asa_state`, Größe der Warteschlange. Der neueste Stand ersetzt den
vorigen; bei Fehlern wird nichts aufgestaut. Antwort: irgendein `2xx`.

Wichtig ist das Feld `asa_state`: `monitoring` heißt „Empfang steht, kein Alarm
signalisiert“. `unknown` heißt „kein Empfang – über Warnungen ist keine Aussage möglich“.
Ein Empfänger, der Stille als „alles in Ordnung“ deutet, sollte diesen Unterschied kennen.

## Das Gateway auf den Empfänger einstellen

| Was | Wo |
|---|---|
| Adresse des Empfängers | Oberfläche → Einstellungen → „Hessenbot-Basis-URL“ (`bot.url`), ohne Pfad, z. B. `https://empfaenger.lan:8443` |
| Token | Datei `secrets/bot_token` auf dem Gateway-Rechner (eine Zeile, kein Zeilenumbruch nötig); danach `docker compose up -d` |
| Kennung des Gateways | Einstellungen → „Gateway-ID“ (`gateway.gateway_id`); muss zu dem passen, was der Empfänger für diesen Token erwartet |
| Übergabe ein/aus | Einstellungen → „Übergabe an den Bot aktiv“ (`bot.enabled`) |

Unverschlüsseltes HTTP sendet das Gateway nur an Ziele auf demselben Gerät. Für einen
Empfänger auf einem anderen Gerät ist HTTPS mit einer eigenen CA vorgesehen; die Schritte
und die Sonderfälle (Docker, Tunnel) stehen in [betrieb.md](betrieb.md), Abschnitt 3.

Prüfen: Einstellungen → „Bot-Verbindung testen“, danach unter „Übergabe“ zusehen, wie die
Warteschlange abgebaut wird. Dort steht zu jedem Ereignis, was der Empfänger geantwortet hat.

## Den eigenen Empfänger prüfen

```sh
python tools/check_bot_ingest.py --url http://127.0.0.1:8443 --token mein-geheimnis --gateway-id mh-dab-01
```

Das Werkzeug verhält sich wie das Gateway: Es sendet die Beispielereignisse und prüft jede
Antwort, auf die sich das Gateway verlässt – Bestätigung, Duplikat, Konflikt, Anmeldung,
Schemafehler, Größenlimit, Reihenfolge, parallele Zustellung, Zustand, Antwortzeit. Es
braucht nur Python und das Verzeichnis `contracts/`; alles Gesendete trägt `mode = replay`.
Der Beispiel-Empfänger besteht alle 72 Punkte.

## Versionen

Innerhalb von v1 wird nur ergänzt: neue optionale Felder, `schema_version` steigt auf `1.1`,
`1.2` … Die Werte der Aufzählungen (`event_type`, `mode`, `phase` …) bleiben, wie sie sind.
Eine unverträgliche Änderung bekäme einen neuen Pfad (`/api/v2/…`).

Das Ergebnis des Hilfsprozesses in `processor` trägt seine eigene `schema_version`, die der
Processor-Schnittstelle. Dort ist `1.1` der Stand mit mehrteiligen Ergebnissen (`parts`,
`parts_needed`). Der Umschlag selbst ist dabei unverändert geblieben und trägt weiter `1.0`.
