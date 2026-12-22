# Phase 0 – Machbarkeit und Decoder-Entscheidung

Stand: 22.12.2026. Dieses Dokument beantwortet die fünf Prüfaufträge aus Abschnitt 3.2 des
Entwicklungsauftrags. Es trennt strikt zwischen **am Quelltext bzw. an der Norm belegt**
und **noch nicht am realen Signal nachgewiesen**.

> **Wichtigste Einschränkung:** Die Entwicklung fand ohne RTL-SDR und ohne Empfang von
> Kanal 5C statt. Alles, was einen Live-Empfang voraussetzt (Punkte 2 bis 4 des
> Prüfauftrags), ist **offen** und unten als solches gekennzeichnet. Sämtliche Tests laufen
> mit synthetischen FIC-Daten, die nach ETSI TS 104 089 erzeugt wurden.

## 1. Geprüfte Quellen

| Quelle | Stand | Lizenz | Befund |
|---|---|---|---|
| [welle.io Upstream](https://github.com/AlbrechtL/welle.io) | Commit `13563f4c` vom 17.12.2026 (`v2.7-284`) | GPL-2.0-or-later | aktiv gepflegt; welle-cli mit `/fic`, `/mux.json`, `/mp3/<SId>`, `POST /restart`; **kein** FIG 0/15, **kein** Journaline |
| [ASA-Fork TogeriX-hub/welle.io](https://github.com/TogeriX-hub/welle.io) | Commit `af9868b2` vom 20.04.2026, Basis welle.io 2.7 (03/2025) | GPL-2.0-or-later, Journaline-Teil siehe unten | FIG 0/15 mit **falschem Feldlayout**; seit April 2026 nicht mehr gepflegt |
| [WarnBridge](https://github.com/TogeriX-hub/dab-warnings-meshcore) | Commit `b31fd67` vom 15.12.2026, enthält eine neuere Kopie des Forks unter `welle.io/` | keine Lizenzdatei im Repository; eingebettetes welle.io GPL | FIG 0/15 mit korrigiertem Layout, aber stark vereinfacht; Journaline per `/journaline.json` |
| [ETSI TS 104 089 V1.1.1 (2024-09)](https://www.etsi.org/deliver/etsi_ts/104000_104099/104089/01.01.01_60/ts_104089v010101p.pdf) | vollständig ausgewertet | – | Grundlage des Parsers, insbesondere Abschnitt 6, Anhang A, E und F |

Es wurde kein Code aus dem Fork oder aus WarnBridge übernommen.

## 2. Befund zum ASA-Fork

Der öffentlich beschriebene Funktionsumfang („FIG 0/15 nach ETSI TS 104 089 wird erkannt“)
ist am Quelltext nur eingeschränkt belegt:

**Fork-Repository (`af9868b2`)** – `FIG0Extension15` liest das Id-Feld als
`IId(4) Last(1) Level(2) Test(1)` und ein Statusfeld als `SId(5) Alert(1)`. Das entspricht
nicht Anhang E der Norm (dort: Id-Feld = `Phase(2) SubChId(6)`, Statusfeld =
`Last(1) Stage(3) IId(4)`). Mit diesem Stand würden reale Aussendungen falsch gedeutet.

**In WarnBridge eingebettete Kopie (`b31fd67`)** – das Feldlayout ist korrigiert, es bleiben
aber für den Auftrag wesentliche Lücken:

| Anforderung des Auftrags (4.1) | In WarnBridge |
|---|---|
| OE-Flag: Tuned Ensemble vs. Other Ensemble | wird ignoriert; ein OE-Verweis (Id-Feld = 16 Bit EId) wird als Phase/SubChId fehlgelesen |
| Alert Sets über mehrere FIGs, C/N, NFF, Last | nicht ausgewertet |
| Location Codes vollständig | nur der erste Code des ersten FIG, Sub-Codes werden verworfen |
| Mehrere gleichzeitige Alerts | ein globaler Zustand |
| P/D-Flag | nicht ausgewertet |
| Zustandswechsel verlustfrei | Polling von `/mux.json` mit 10 s „Holdover“ im Decoder |
| Zuordnung Warntext ↔ Alarm | Zeitfenster von 30 s, keine normgerechte Verknüpfung |

**Feldbeobachtungen aus dem WarnBridge-Changelog** (nicht selbst verifiziert, aber
aufschlussreich):

- Auf 5C wird FIG 0/13 mit Journaline (UA-Typ 0x44A) für mehrere Dienste signalisiert.
- Journaline-Texte mit Umlauten werden empfangen („Böblingen“).
- Es laufen wiederkehrende ASA-Zyklen **ohne Text** mit derselben Incident-ID im Abstand
  von ein bis drei Tagen. Das bestätigt die Forderung des Auftrags, dass der IId nicht als
  Identität taugt und dass Signalisierung ohne Text ein eigener, korrekt zu behandelnder
  Fall ist. Welche Stage diese Zyklen tragen, ist mit dem vereinfachten Parser dort nicht
  sicher zu sagen – das ist beim ersten Live-Mitschnitt zu klären.

## 3. Entscheidung

**FIC-Auswertung als eigener Adapter im Gateway, Upstream-welle-cli als unverändertes
Backend.**

```
RTL-SDR ─ welle-cli (Upstream, gepinnt) ─ /fic ──► dabgw.fic      FIB-CRC, FIG 0/0..0/13, 0/15, 1/x
                                         /mux.json ─► Metriken    SNR, Frequenzkorrektur, CRC-Zähler, DLS
                                         /mp3/<SId> ─► Audio      hält den Dienst dekodiert (DLS), Mitschnitt
```

Begründung:

1. **Kontinuierlicher FIC-Strom statt Polling.** `/fic` liefert jeden CRC-gültigen FIB. Kurze
   Zustände (Trigger-Phase ≥ 5 s, End-Phase 2 s) gehen nicht zwischen zwei Abfragen
   verloren; das entspricht der Vorgabe in Abschnitt 3.2 des Auftrags.
2. **Normtreue ist testbar.** Der Parser ist reines Python ohne I/O. Er wird gegen die
   Zahlenbeispiele der Norm geprüft (Anhang A, C, F) und läuft identisch für Live-Empfang,
   FIC-Mitschnitt und synthetische Fixtures.
3. **Kein gepflegter C++-Fork nötig.** Upstream bleibt ohne Patch nutzbar; ein Wechsel des
   gepinnten Commits ist eine Build-Variable.
4. **Rohdaten bleiben erhalten.** FIBs werden je Alarm als `.fic`-Mitschnitt abgelegt und
   sind per Replay erneut dekodierbar – auch mit einer späteren, verbesserten Parserversion.

### Textdienste

| Quelle | Weg | Verknüpfung mit dem Alarm | Status |
|---|---|---|---|
| **DLS** | Upstream: Dienst wird durch offenen `/mp3/<SId>`-Strom dekodiert, Label in `/mux.json` | normgerecht: FIG 0/15 nennt den Sub-Channel, FIG 0/2 den Dienst mit Audiokomponente darin (TS 104 089, 4.1 und 7.6.2) | implementiert, mit simuliertem welle-cli getestet |
| **Journaline** | nur mit Fork-Backend (`/journaline.json`) | nicht normativ – nur zeitlich; wird so ausgewiesen (`content_status = unknown`) | Adapter implementiert, optional; nicht am Signal verifiziert |
| **Audio** | MP3-Mitschnitt des Alarmdienstes mit Vor-/Nachlauf | über den Sub-Channel | implementiert; keine Transkription |

Wer Journaline nutzen will, baut das Decoder-Image aus dem WarnBridge-Stand
(`WELLE_REPO`, `WELLE_COMMIT`, `WELLE_SUBDIR=welle.io`). Das Gateway erkennt die
Schnittstelle zur Laufzeit; die ASA-Auswertung bleibt in jedem Fall die eigene.

Einschränkungen, die aus welle-cli folgen und dokumentiert sind:

- `/fic` übergibt jeden FIB genau **einem** Leser. Das Gateway muss der einzige Abnehmer sein.
- Der DLS-Decoder meldet ein Label einmal je Wechsel des Toggle-Bits; reine Wiederholungen
  sind nicht sichtbar. Ein einzelnes, unverändertes Label gilt deshalb erst mit beobachteter
  End-Phase als vollständig.
- `/mux.json` hat für das DLS Sekundenauflösung und wird gepollt (1 s, bei aktivem Alarm
  0,5 s). Label-Wechsel schneller als das Abfrageintervall können übersprungen werden.
- welle-cli meldet keinen Signalpegel und keine USB-Aussetzer; beides erscheint als
  „nicht verfügbar“.
- welle-cli hat keine Option für ppm oder Geräteauswahl; dafür startet der Supervisor bei
  Bedarf `rtl_tcp` davor.
- IQ-Mitschnitt im laufenden Betrieb ist mit diesem Backend nicht möglich.

## 4. Lizenzlage

- **welle.io**: GPL-2.0-or-later. Das Decoder-Image enthält ein abgeleitetes Binärprogramm;
  bei Weitergabe des Images sind Quelltextangebot bzw. Quelltext (gepinnter Commit),
  Lizenztext und Copyright-Hinweise mitzugeben. Das Image legt `COPYING` und den Commit
  unter `/opt/welle/share/` ab.
- **Gateway ↔ Decoder** kommunizieren ausschließlich über HTTP zwischen getrennten
  Prozessen und Containern. Das Gateway linkt keinen GPL-Code.
- **Journaline-Decoder (Fraunhofer IIS)** im Fork: GPL-2.0-or-later **nur für
  nicht-kommerzielle Nutzung**, mit der Bitte um den Hinweis „Features NewsService
  Journaline(R) decoder technology by Fraunhofer IIS, Erlangen, Germany“ in Projekten mit
  Benutzerinteraktion. Vor Verwendung des Fork-Backends klären, ob der Einsatzzweck darunter
  fällt; den Hinweis in diesem Fall in die Oberfläche aufnehmen.
- **WarnBridge (Python-Teil)**: keine Lizenz angegeben, daher nicht nachnutzbar. Es wurde
  nichts übernommen.
- Laufzeitbibliotheken und Python-Abhängigkeiten: siehe [lizenzen.md](lizenzen.md).

## 5. Offene Live-Nachweise (vor Architekturfreigabe am Gerät zu erbringen)

| Nr. | Nachweis (Auftrag 3.2) | Vorgehen | Status |
|---|---|---|---|
| 1 | ARM64-Build des gepinnten Upstream-Commits | `docker compose build decoder` auf dem Pi | **offen** (amd64-Build siehe Testprotokoll) |
| 2 | 5C: Ensemble, Dienst ASA DE, EId, SId, Sub-Channel aus Empfangsdaten | Oberfläche → RF-Analyse → „Ensemble und Dienste“; `tools/fic_inspect.py` | **offen** |
| 3 | FIG 0/15 Heartbeat auf 5C, P/D-Wechsel bei Sekunde 30 | `fic_inspect.py --all` auf einem Mitschnitt | **offen** |
| 4 | Welche Textkomponenten tatsächlich ausgestrahlt werden (DLS, Journaline, Audio getrennt) | Mitschnitt während eines ASA-Testereignisses; FIG 0/13 in der Diensttabelle | **offen** |
| 5 | Aufzeichnung eines ASA-Testereignisses mit Decoder-Trace und Feldzuordnung | FIC-Mitschnitt entsteht automatisch je Alarm; Trace mit `fic_inspect.py`, Feldzuordnung steht im Kopf von `gateway/dabgw/fic/ews.py` | **offen** |
| 6 | Beobachtung einer echten Warnung | sobald verfügbar | **offen** |

Bis diese Nachweise vorliegen, gilt: Die Implementierung ist normkonform und gegen
synthetische Daten getestet, **nicht** gegen die reale Aussendung von ASA DE. Abweichungen
des realen Signals von der Norm (oder von meiner Lesart der Norm) sind erst dann sichtbar.
Der eingebaute FIC-Mitschnitt und das Replay sind genau dafür gedacht: ein einmal
aufgezeichnetes reales Ereignis wird zum dauerhaften Regressions-Fixture.
