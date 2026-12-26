# AUX-Referenzprocessor (ohne KI)

Beispiel für die austauschbare Nachrichtenaufbereitung nach Abschnitt 6 des
Gateway-Auftrags. Vertrag: [`contracts/openapi/aux-processor-v1.yaml`](../contracts/openapi/aux-processor-v1.yaml).

| Methode (`PROCESSOR_METHOD`) | Verhalten |
|---|---|
| `extractive_rules` (Standard) | Übernimmt ganze Sätze des Originals in Originalreihenfolge und Originalwortlaut. Sätze mit Gefahr, Gebiet, Handlungsanweisung, Verbot/Verneinung, Bedingung, Ausnahme, Zeitangabe, Unsicherheit oder Testkennzeichnung sind *kritisch* und werden nie weggelassen. Passt das Kritische nicht ins Budget: `over_budget`, `incomplete = true`, `critical_omissions` – nichts wird stillschweigend gekürzt oder umformuliert. |
| `passthrough` | Antwortet `no_summary`. Prüft den gesamten Datenweg ohne Kandidat. |

Budget: `max_utf8_bytes − reserved_utf8_bytes`, gemessen in UTF-8-Bytes. Belegspannen sind
Codepoint-Indizes `[start, end)` in den gehashten Originaltext.

Angewandte Regeln (in `applied_rules` gemeldet, Regelwerk `0.1.0`):

| ID | Wirkung |
|---|---|
| `R001_join_sentences_with_single_space` | Sätze werden mit einem Leerzeichen verbunden |
| `R002_drop_sentence_without_critical_label` | Sätze ohne kritisches Merkmal entfallen, wenn der Platz nicht reicht |
| `R003_drop_generic_reference_to_further_information` | reine Verweise („Weitere Informationen …“) entfallen, wenn der Platz nicht reicht |

## Eigenschaften

- Nur Python-Standardbibliothek, kein Modell, kein Zustand, keine ausgehenden Verbindungen.
- Kein Bot-Token, kein RF-Zugriff, kein Docker-Socket; im Compose-Setup ohne Route nach außen.
- Der Warntext ist nicht vertrauenswürdige Eingabe: Er wird nur gegen feste Muster geprüft.
- Protokolliert keine Anfragen und keine Warntexte.

## Was dieser Processor nicht ist

Eine **Referenz für die Schnittstelle**, kein freigegebenes Verfahren. Die Regeln sind klein,
deutschsprachig und nicht an realen Warntexten kalibriert. Auch reine Extraktion kann
Zusammenhänge zerreißen (z. B. eine Ausnahme, die sich auf den vorigen Satz bezieht). Ob und
welche Methode automatisch verwendet werden darf, entscheidet der Betreiber des Hessenbot
nach eigener Prüfung; das Gateway liefert Kandidaten, der Bot entscheidet.

## Start

```sh
docker compose --profile aux up -d processor      # im Gateway-Stack
python processor.py                               # lokal, Port 8080
curl -s localhost:8080/healthz
```

Tests: `tests/unit/test_processor_example.py`, `tests/integration/test_aux.py`.

## Eigene Processoren

Jeder Dienst, der `POST /api/v1/process` nach Vertrag beantwortet, kann eingehängt werden
(`aux.url`): Regeln, Klassifikator, lokales Sprachmodell, Transkription. Ein Ergebnis darf aus
mehreren Funknachrichten bestehen (`parts`, höchstens `constraints.max_parts`); dieser
Referenzprocessor liefert immer genau einen Text. Vorgaben des
Auftrags dafür: aus dem belegten Original extrahieren statt frei formulieren, nichts
erfinden, bei Platzmangel `over_budget` statt weglassen, Modell-/Regelversion mitliefern,
generative und transkribierte Ergebnisse zunächst nur im Schattenbetrieb (`aux.mode =
enabled_shadow`).
