# Anpassungsdefinition – Hessenbot: Kurztexte aus mehreren Funknachrichten

**Version:** 1.0 · 26.12.2026  
**Zielprojekt:** [chrishaef/Hessenbot](https://github.com/chrishaef/Hessenbot)  
**Gehört zu:** [Entwicklungsauftrag Hessenbot 1.3](Hessenbot_DAB_Warnungsintegration_Entwicklungsauftrag.md), Abschnitte 3.5, 7.1, 7.2, 8.2 und 8.3. Diese Definition ergänzt ihn; wo sie nichts sagt, gilt der Auftrag unverändert.  
**Gegenstellen:** Gateway ab Commit `81f587e` · Processor [SMLunchen/mh-warning-shortener](https://github.com/SMLunchen/mh-warning-shortener) 0.1.0  
**Maßgeblich im Zweifel:** [`contracts/schema/processor-response-v1.schema.json`](contracts/schema/processor-response-v1.schema.json)

## 1. Worum es geht

Eine amtliche Warnung ist im Mittel rund 700 Bytes lang, eine Funknachricht fasst 200. Der
Kurztext zu einer Warnung kann deshalb jetzt aus **mehreren Funknachrichten** bestehen. Das
Gateway lässt höchstens vier zu, Ziel sind zwei. Der Bot bekommt sie fertig geschnitten und
geprüft; **senden, kennzeichnen und begrenzen muss er sie selbst**.

Gemessen an 2 062 amtlichen Warntexten von 2021 bis 2026 kommen ohne Sprachmodell 20 % der
Warnungen mit zwei Nachrichten aus, 56 % mit vier. Der Rest kommt als unvollständig
gekennzeichnet an. Entwarnungen sind immer eine Nachricht. Der Bot muss also mit drei
Fällen umgehen: eine Nachricht, mehrere Nachrichten, unvollständig.

## 2. Was sich an den eingehenden Daten ändert

Nur das Ereignis `warning.enriched`, und dort nur der Block `processor`. Zwei Felder kommen
hinzu, beide optional:

| Feld | Typ | Bedeutung |
|---|---|---|
| `processor.parts` | Liste von Texten, 0 bis 10 | die Funknachrichten in Sendereihenfolge. `parts[0]` ist wortgleich `processor.summary`. Fehlt das Feld oder ist die Liste leer, besteht das Ergebnis wie bisher aus `summary` allein |
| `processor.parts_needed` | Zahl ≥ 0 | so viele Nachrichten bräuchte das vollständige Ergebnis. Größer als die Zahl der `parts`, wenn mehr nötig wären als erlaubt |

`processor.schema_version` ist bei solchen Ergebnissen `1.1`. **Der Umschlag bleibt bei
`schema_version` `1.0`**; Endpunkte, Antworten, Reihenfolge und alle anderen Ereignisse sind
unverändert.

Auszug aus [`contracts/examples/two-parts.enriched.json`](contracts/examples/two-parts.enriched.json):

```json
"processor": {
  "schema_version": "1.1",
  "status": "candidate",
  "method": "block_table",
  "processor_id": "mh-warning-shortener",
  "processor_version": "0.1.0",
  "ruleset_version": "0.1.0",
  "model_id": null,
  "summary": "Übung: Großbrand in Musterstadt-Nord - Musterstadt: Fenster/Türen zu, Lüftung/Klima aus; Gebiet meiden; Lokalradio hören. In Musterstadt-Nord brennt eine Lagerhalle.",
  "summary_utf8_bytes": 170,
  "parts": [
    "Übung: Großbrand in Musterstadt-Nord - Musterstadt: Fenster/Türen zu, Lüftung/Klima aus; Gebiet meiden; Lokalradio hören. In Musterstadt-Nord brennt eine Lagerhalle.",
    "Es kommt zu starker Rauchentwicklung in Richtung Innenstadt."
  ],
  "parts_needed": 2,
  "incomplete": false,
  "critical_omissions": [],
  "applied_rules": ["BBK-ISC-087", "BBK-ISC-001", "BBK-ISC-009", "R-INFO-DROPPED", "R-INSTRUCTIONS-FIRST", "R-SPLIT-INTO-PARTS"]
}
```

Die drei Fälle, an denen der Bot ein Ergebnis erkennt:

| Fall | `status` | `incomplete` | `parts` | `parts_needed` |
|---|---|---|---|---|
| eine Nachricht | `candidate` | `false` | fehlt, leer oder ein Eintrag | fehlt oder 1 |
| mehrere Nachrichten, vollständig | `candidate` | `false` | 2 bis 4 Einträge | gleich der Zahl der `parts` |
| unvollständig | `over_budget` | `true` | die erlaubten Einträge | größer als die Zahl der `parts` |

## 3. Was das Gateway zusichert – und was nicht

Zugesichert und an jedem Ergebnis geprüft, bevor es den Bot erreicht:

- Das Ergebnis gehört zu genau dieser `alert_id`, dieser `revision` und diesem Originaltext
  (`input_sha256`).
- **Jede** Nachricht in `parts` ist höchstens `aux.max_utf8_bytes − aux.reserved_utf8_bytes`
  lang (Voreinstellung 200 − 20 = 180), gezählt in UTF-8-Bytes, und hat keinen Leerraum am
  Rand.
- Es sind höchstens `aux.max_parts` Nachrichten (Voreinstellung 4).
- `parts[0]` ist `summary`.
- Ein `candidate` liefert so viele Nachrichten, wie er braucht, und ist nicht als
  unvollständig markiert.
- Ein Ergebnis zu einer überholten Revision wird nicht übergeben.

Nicht zugesichert: dass der Inhalt stimmt, dass nichts Wichtiges fehlt, dass die Kurzformen
freigegeben sind. Das Gateway prüft Form und Zugehörigkeit, nicht Bedeutung. Die Prüfungen
nach 7.2 des Auftrags bleiben vollständig beim Bot.

## 4. Wie die Nachrichten aufgebaut sind

Zur Einordnung, nicht als Zusage – der Processor ist austauschbar. Der derzeitige
(`mh-warning-shortener`, Methode `block_table`) arbeitet ohne Sprachmodell:

- **Nachricht 1** beginnt mit der Überschrift der Warnung, dann folgen die
  Handlungsanweisungen als Kurzformen aus einer festen Tabelle („Fenster/Türen zu,
  Lüftung/Klima aus; Gebiet meiden"). Passt danach noch etwas, beginnt der freie Text.
- **Die weiteren Nachrichten** tragen den frei formulierten Teil der Warnung Wort für Wort,
  geschnitten an Satzgrenzen. Ein Satz, der länger als eine Nachricht ist, wird an einer
  Wortgrenze geteilt.
- **Eine Entwarnung** ist immer eine Nachricht: ihre Überschrift und gegebenenfalls „keine
  Gefahr". Die Anweisungen der beendeten Warnung werden nicht wiederholt.
- `applied_rules` nennt die verwendeten Tabelleneinträge und Regeln, `evidence_spans` die
  Stelle im Original zu jedem Stück, `diagnostics.notes` alles Weggelassene.

Daraus folgt für den Bot: **Eine einzelne Nachricht ab der zweiten steht nicht für sich.**
Sie hat keine Überschrift, kann mitten in einem Satz beginnen und sieht ohne Kennzeichnung
aus wie eine eigene Meldung. Deshalb die Anforderungen in 5.3.

## 5. Anforderungen an den Bot

MUSS ist für die Abnahme verbindlich, SOLL ist begründet abweichbar.

### 5.1 Annehmen und auswählen

- **A1 (MUSS)** Ein `warning.enriched` mit `parts` wird angenommen und gespeichert wie jedes
  andere (3.3 des Auftrags). Unbekannte Felder führen nie zur Ablehnung.
- **A2 (MUSS)** Die Nachrichten eines Ergebnisses sind `parts`, wenn die Liste nicht leer
  ist, sonst `summary` allein. Hat `parts` mehr als einen Eintrag, darf `summary` **nicht**
  allein gesendet werden – es ist dann nur der Anfang.
- **A3 (MUSS)** Ein Bot ohne Mehrteil-Versand (abgeschaltet oder nicht umgesetzt) behandelt
  jedes Ergebnis mit mehr als einer Nachricht als nicht automatisch sendefähig: Archiv und
  Portal, keine Aussendung.

### 5.2 Prüfen vor dem Senden

- **A4 (MUSS)** Vollständig ist ein Ergebnis nur, wenn `status = candidate`,
  `incomplete = false`, `critical_omissions` leer ist und `parts_needed` fehlt oder nicht
  größer als die Zahl der `parts` ist. Alles andere ist unvollständig (5.5).
- **A5 (MUSS)** Zusätzlich zu 7.2 prüft der Bot selbst, je Ergebnis: `parts[0]` ist
  `summary`; keine Nachricht ist leer; die Zahl der Nachrichten überschreitet den eigenen
  Höchstwert nicht. Und je Nachricht: Die **fertige** Funknachricht – eigenes Präfix plus
  Teil – hält das eigene Limit in UTF-8-Bytes ein. Scheitert eine Prüfung, wird das ganze
  Ergebnis nicht automatisch gesendet. Auf die Prüfung des Gateways verlässt sich der Bot
  nicht.
- **A6 (MUSS)** Zugelassen wird eine Methode über `processor_id`, `method` und
  `ruleset_version` zusammen (7.2). Eine neue `ruleset_version` heißt: Die Tabelle der
  Kurzformen hat sich geändert, die Zulassung ist zu erneuern. Ist `model_id` nicht `null`,
  hat ein Sprachmodell mitgewirkt; dann gilt ausschließlich Schatten oder manuelle Freigabe.
- **A7 (MUSS)** Eine Nachricht wird nie verändert: nicht gekürzt, nicht abgeschnitten, nicht
  mit einer anderen zusammengelegt, nicht umsortiert. Passt sie mit dem Präfix nicht ins
  Limit, greift A5.

### 5.3 Kennzeichnen

- **A8 (MUSS)** Jede Nachricht eines mehrteiligen Ergebnisses trägt: die Quelle, eine
  Kurz-ID der Warnung, die für alle Teile gleich ist, und einen Zähler „Teil k von N". Das
  ist die „gemeinsame ID" aus 7.1.
- **A9 (MUSS)** Test- und Übungskennzeichen stehen in **jeder** Nachricht, nicht nur in der
  ersten. Dasselbe gilt für das Kennzeichen „unvollständig" (5.5).
- **A10 (SOLL)** Bezugsformat, mit dem die Reserve des Gateways gerechnet ist:

  ```text
  DAB W7F2 1/2: Großbrand in Musterstadt-Nord - Musterstadt: Fenster/Türen zu, …
  DAB W7F2 2/2: Es kommt zu starker Rauchentwicklung in Richtung Innenstadt.
  ```

  | Bestandteil | Beispiel | UTF-8-Bytes |
  |---|---|---|
  | Quelle und Leerzeichen | `DAB ` | 4 |
  | Kurz-ID und Leerzeichen | `W7F2 ` | 5 |
  | Zähler | `1/2` | 3 |
  | Kennzeichen „unvollständig" | `+` | 1 |
  | Testkennzeichen und Leerzeichen | `TEST ` | 5 |
  | Trenner | `: ` | 2 |
  | **längstes Präfix** | `DAB W7F2 TEST 4/4+: ` | **20** |

  Das Format gehört dem Bot. Verbindlich ist nur: **Das längste Präfix darf nicht länger
  sein als die Reserve am Gateway** (`aux.reserved_utf8_bytes`, Voreinstellung 20). Mit dem
  Präfix `DAB/ASA W7F2 UEBUNG 4/4+: ` aus dem Beispiel in 7.2 des Auftrags wären es 26 Bytes;
  dann muss die Reserve am Gateway auf mindestens 26 gestellt werden. Beides ist gemeinsam
  festzulegen.

### 5.4 Senden

- **A11 (MUSS)** Die Nachrichten gehen in der gelieferten Reihenfolge auf denselben Kanal,
  als **ein** Sendeauftrag im Sinn von 8.2. Der Sendeschlüssel enthält zusätzlich
  `input_sha256` und die Nummer des Teils.
- **A12 (MUSS)** Vor der ersten Nachricht steht fest, dass alle N nach Airtime-, Raten- und
  Warteschlangengrenzen gesendet werden dürfen. Ist das nicht der Fall, wird nicht begonnen.
  Jede Nachricht zählt für diese Grenzen voll.
- **A13 (SOLL)** Zwischen zwei Nachrichten liegt ein einstellbarer Abstand, damit der Kanal
  frei bleibt und die Reihenfolge beim Empfänger stimmt. Den Wert am eigenen Kanal erproben;
  als Ausgangspunkt 10 Sekunden.
- **A14 (MUSS)** Vor **jeder** Nachricht wird geprüft, ob der Auftrag noch gilt. Er wird
  abgebrochen, die übrigen Nachrichten werden nicht gesendet, wenn inzwischen
  - eine Revision mit anderem Originaltext vorliegt (`evidence.original_text_sha256` bzw.
    `warning.original_text` weicht ab),
  - sich `warning.kind` oder `warning.test_status` geändert hat oder eine Entwarnung
    vorliegt,
  - der Betreiber gestoppt hat (Kill-Switch, 8.3).

  Eine neue Revision mit **gleichem** Text – etwa `warning.transmission_ended`, das nur das
  Ende der Aussendung meldet – bricht nicht ab.
- **A15 (MUSS)** Das Gateway rechnet den Kurztext für jede Revision neu und übergibt ihn
  erneut. Ein Ergebnis, dessen `input_sha256` und dessen `parts` einem bereits gesendeten
  oder laufenden Auftrag gleichen, löst **keine** zweite Aussendung aus (8.2: ein Broadcast
  je Incident und Update).
- **A16 (MUSS)** Scheitert eine Nachricht am Transport, wird sie nach dem bestehenden
  Retry-Limit wiederholt, bevor die nächste gesendet wird. Ist sie endgültig gescheitert
  oder ihr Verbleib unklar, werden die folgenden nicht gesendet; der Auftrag steht als
  teilweise gesendet im Portal. Nach einem Neustart wird ein begonnener Auftrag fortgesetzt,
  ohne bereits gesendete Teile zu wiederholen.

### 5.5 Unvollständige Ergebnisse

- **A17 (MUSS)** Ein unvollständiges Ergebnis (A4) wird nie als vollständig ausgegeben.
  Voreinstellung: keine automatische Aussendung, Anzeige im Portal zur Entscheidung.
- **A18 (SOLL)** Lässt der Betreiber die Aussendung ausdrücklich zu, tragen alle gesendeten
  Nachrichten das Kennzeichen „unvollständig" (im Bezugsformat das `+` am Zähler: `2/2+`),
  und der volle Originaltext ist über die Kurz-ID beim Bot abrufbar (Abschnitt 9 des
  Auftrags). Das entspricht dem Fallback aus 7.1: eine belegte, eindeutig als Teilinfo
  bezeichnete Meldung mit Verweis auf das lokal abrufbare Original.
- **A19 (MUSS)** `critical_omissions` und `parts_needed` stehen im Portal neben dem
  Ergebnis, damit sichtbar ist, was und wie viel fehlt.

### 5.6 Entwarnung, Test, Wiedergabe

- **A20 (MUSS)** Trifft eine Entwarnung ein, während Nachrichten der Warnung noch ausstehen,
  greift A14, und die Entwarnung wird nach 8.2 vorrangig behandelt.
  `warning.transmission_ended` bleibt, was es ist: keine Entwarnung.
- **A21 (MUSS)** `mode` ungleich `live` geht nie auf Funk – das gilt für jede einzelne
  Nachricht. Bei `test_status = test` gelten die Regeln für Testwarnungen aus 8.3 für den
  ganzen Auftrag.

### 5.7 Protokoll und Portal

- **A22 (MUSS)** Je gesendeter Nachricht wird festgehalten: `alert_id`, `revision`,
  `job_id`, `input_sha256`, Teil k von N, der exakt gesendete Text samt Präfix und dessen
  Hash, Bytezahl, Kanal, Zeit, Transportstatus.
- **A23 (MUSS)** Das Portal zeigt Original und Nachrichten nebeneinander: die Nachrichten
  einzeln mit Bytezahl, Methode und `ruleset_version`, die verwendeten Regeln, das
  Weggelassene und, bei unvollständigen Ergebnissen, was fehlt. Freigegeben wird immer das
  Ergebnis als Ganzes, nie eine einzelne Nachricht.

## 6. Einstellungen

Vorschlag für die Seite des Bots; die Namen sind frei.

| Einstellung | Voreinstellung | Bedeutung |
|---|---|---|
| Mehrteil-Versand | aus | aus: nur Ergebnisse mit einer Nachricht kommen für den Versand in Frage (A3) |
| Höchstzahl der Nachrichten | 4 | nie über dem Wert des Gateways; kleiner ist erlaubt |
| Abstand zwischen Nachrichten | 10 s | A13 |
| Unvollständige senden | nein | A17, A18 |
| Zugelassene Methoden | leer | Einträge aus `processor_id`, `method`, `ruleset_version` (A6) |

Am Gateway gehören dazu: `aux.max_parts` (4), `aux.target_parts` (2), `aux.max_utf8_bytes`
(200) und `aux.reserved_utf8_bytes` (20). Reserve und Präfix müssen zusammenpassen (A10).

## 7. Abnahme

Ergänzt B01 bis B14 des Auftrags. „Einspielen" heißt: an den Ingest des Bots senden, zuerst
`*.original.json`, dann `*.enriched.json`. Die Beispiele tragen `mode = replay`; für M03 bis
M12 braucht es dieselben Inhalte auf einem Testkanal nach 8.3 oder gegen einen simulierten
Transport.

| Nr. | Fall | Erwartet |
|---|---|---|
| M01 | `two-parts` einspielen | 201 für beide; gespeichert; nichts auf Funk (Wiedergabe) |
| M02 | `tools/check_bot_ingest.py` gegen den Bot | alle Punkte bestanden; das Werkzeug schickt ein zweiteiliges Ergebnis mit |
| M03 | zweiteiliges Ergebnis, Mehrteil-Versand aus | keine Aussendung, auch nicht von `summary` allein; im Portal sichtbar |
| M04 | zweiteiliges Ergebnis, Mehrteil-Versand an, Methode zugelassen | zwei Nachrichten in Reihenfolge, gleiche Kurz-ID, Zähler 1/2 und 2/2, jede im Limit |
| M05 | wie M04, als Testwarnung | Testkennzeichen in beiden Nachrichten |
| M06 | Ergebnis mit einer Nachricht (`parts` fehlt) | Verhalten wie vor dieser Anpassung |
| M07 | `incomplete` einspielen | keine automatische Aussendung; Portal zeigt 2 von 4 und was fehlt |
| M08 | wie M07, „Unvollständige senden" an | beide Nachrichten tragen das Kennzeichen; Original über die Kurz-ID abrufbar |
| M09 | eine Nachricht passt mit Präfix nicht ins Limit | ganzes Ergebnis nicht gesendet, Grund im Portal |
| M10 | zwischen Nachricht 1 und 2 trifft eine Revision mit anderem Text ein | Nachricht 2 wird nicht gesendet; Auftrag als abgebrochen vermerkt |
| M11 | zwischen Nachricht 1 und 2 trifft `warning.transmission_ended` mit gleichem Text ein, danach dasselbe Ergebnis für die neue Revision | Nachricht 2 wird gesendet; keine zweite Aussendung |
| M12 | Neustart des Bots zwischen Nachricht 1 und 2 | Nachricht 2 wird gesendet, Nachricht 1 nicht noch einmal |
| M13 | `parts[0]` weicht von `summary` ab (von Hand verändert) | nicht gesendet, Grund im Portal |
| M14 | Ergebnis mit `model_id` ungleich `null` | nur Schatten oder manuelle Freigabe |

## 8. Prüfmittel

- **Beispiele:** [`contracts/examples/`](contracts/examples/) – `two-parts` (vollständig,
  zwei Nachrichten) und `incomplete` (zwei von vier). Mit dem echten Processor erzeugt, vom
  Gateway geprüft, durch `tests/contract/` abgesichert.
- **Prüfwerkzeug:** `tools/check_bot_ingest.py` (3.6 des Auftrags) schickt ein zweiteiliges
  Ergebnis.
- **Eigene Texte durch die echte Kette:** Dev-Stack des Gateways (3.6) mit dem Processor
  daneben; in der Oberfläche unter „Einstellungen" `aux.url` auf
  `http://mh-warning-shortener:8080/api/v1/process` und `aux.mode` auf „aktiv" stellen, dann
  unter „Test & Replay" einen Text einfügen. Das Ergebnis geht an `REPLAY_TARGET_URL`.

  ```sh
  docker build -t mh-warning-shortener:0.1.0 <Pfad zum Processor>
  docker run -d --name mh-warning-shortener --network dab-warning-gateway-dev_default mh-warning-shortener:0.1.0
  ```

- **Nur den Processor:** `python -m shortener try < text.txt` zeigt die Nachrichten zu einem
  Text.

## 9. Nicht Teil dieser Anpassung

- **Das Ziel „zwei Nachrichten" ist ohne Sprachmodell nicht für alle Warnungen erreichbar.**
  Ein lokales Modell für den frei formulierten Teil ist nicht gebaut. Käme es, änderte sich
  an dieser Definition nichts außer `method` und `model_id` – und damit A6.
- **Die Kurzformen** in der Tabelle des Processors sind ein Entwurf und vor dem Echtbetrieb
  vom Betreiber durchzusehen. Ihre Zulassung ist Sache der Freigabe-Policy (7.2).
- **Wie ein Warntext über DAB tatsächlich ankommt**, ist offen: Bisher wurde nur der
  bundesweite Funktionstest empfangen, und der trägt keinen Text.
- Empfangsbestätigungen einzelner Teile, erneutes Anfordern eines fehlenden Teils durch
  Teilnehmer und ein Zusammensetzen beim Empfänger sind nicht vorgesehen.
