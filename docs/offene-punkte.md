# Offene Einschränkungen und nächste Schritte

Stand 22.12.2026, Version 0.1.0. Diese Liste gehört zu den Lieferobjekten des Auftrags
(Abschnitt 10) und ist bewusst vollständig statt beschönigend.

## Blocker für den Live-Betrieb

1. **Live-Nachweis erst in Teilen.** Seit dem 22.12.2026 läuft ein Gateway an einem Pi mit
   RTL-SDR auf 5C (siehe „Erster Live-Empfang“ unten). Belegt ist damit die Dekodierung der
   realen Signalisierung. Offen bleiben D13 und D17 vollständig, D05, D11, D12, D14 in ihrem
   Hardware-Anteil ([abnahme.md](abnahme.md)) und die Phase-0-Nachweise zu Text und
   Journaline ([phase0-machbarkeit.md](phase0-machbarkeit.md), Abschnitt 5).
2. **Textweg für ASA DE: bisher kein Text beobachtet.** Der Dienst hat nur eine
   Audio-Komponente; der Funktionstest trägt kein DLS-Label, nur eine Ansage, und das Gateway
   meldet ihn korrekt als „kein Text“. Ob eine echte Warnung Text über DLS mitbringt oder
   ebenfalls nur gesprochen wird, ist weiter offen (Journaline gibt es im Ensemble nur beim
   Dienst `D210`, nicht bei ASA DE). Solange das fehlt, ist
   die vollautomatische Textweiterleitung nicht abnahmefähig – der Auftrag nennt das
   ausdrücklich einen dokumentierten Blocker. Eine reine Audio-Warnung ließe sich nur über
   Transkription erschließen (nicht umgesetzt, Punkt 10).
3. **Amtliche Entwarnung wird nicht erkannt.** `warning.all_clear` ist im Vertrag
   definiert, wird vom Gateway aber nie erzeugt. Entwarnungs-Wortlaut im Text wird nur als
   Hinweis in `evidence.notes` vermerkt. Begründung: Eine falsche Entwarnung ist der
   schwerste denkbare Fehler, und es liegt kein einziges reales Beispiel vor, wie MoWaS
   eine Entwarnung über ASA ausstrahlt und an die Vorwarnung bindet. Erst nach Analyse
   realer Aussendungen entscheiden und dann mit Fixtures absichern.
4. **Hessenbot-Seite existiert noch nicht.** Getestet wurde gegen die mitgelieferte
   Referenz der Bot-Seite (`dabgw.botmock`), auch über das Netz: Bot auf derselben Maschine
   (`host.docker.internal`), über die LAN-Adresse und über HTTPS mit lokaler CA. Für den
   realen Ingest stehen `tools/check_bot_ingest.py`, die Fixtures und der Dev-Stack bereit
   (Hessenbot-Auftrag 3.4 bis 3.6); dort gelaufen ist noch nichts. Die Aufstellung auf
   einem Gerät unter Linux (Bot muss an der Docker-Bridge lauschen) ist am Pi zu bestätigen.

## Erster Live-Empfang (22.12.2026, Pi mit RTL-SDR, Kanal 5C)

Beobachtet über die Oberfläche des Geräts, 17:15 bis 20:35 UTC:

- Ensemble „DR Deutschland“ (EId `10BC`, ECC `E0`), SNR 15 bis 20 dB, Heartbeat durchgehend.
- Dienst „ASA DE“ (SId `10C4`, Sub-Channel 1, nur Audio, kein DLS, kein Journaline) sendet
  alle fünf Minuten einen rund 30 Sekunden langen Alarm: Pre-trigger (4 s vorher), Trigger,
  Sustain, End. `stage_raw = 0` (Level 1 Start), `incident_id = 15`, vier Zellen am
  Eiffelturm in Paris, kein Text, Ansage auf Deutsch, die ASA vorstellt.
- **Das ist der bundesweite ASA-Funktionstest** von Digitalradio Deutschland: Testalarme alle
  fünf Minuten für 30 Sekunden auf „DR Deutschland (5C)“, zum Ausprobieren mit dem
  Test-Standortcode `1253-3513-3668`
  ([Anleitung](https://www.dabplus.de/wp-content/uploads/sites/5/2026/02/ASA-Handout-Anleitung-zum-Funktionstest.pdf), [WorldDAB](https://www.worlddab.org/newsroom/17113/safety-alerts-via-dab+-radio:-automatic-safety-alert-asa-function-test-available-nationwide)).
  Der veröffentlichte Code ergibt mit unserer Umrechnung genau `Z1:894095`, eine der vier
  empfangenen Zellen – eine unabhängige Bestätigung für Anhang A und F.
- Formal ist das eine echte Meldung (nicht Stage 7). Das Gateway kennzeichnet sie als
  Funktionstest (`asa.function_test_codes`), übergibt sie aber unverändert; verwerfen muss
  sie der Bot anhand des Gebiets. In der Warnliste sind sie standardmäßig ausgeblendet, von
  ihren Aufzeichnungen bleiben die letzten drei, die Instanzen selbst sieben Tage.

Dabei gefundene und behobene Fehler:

- **Alle Ereignisse der ersten zwei Stunden wurden lokal abgelehnt** („0 ok, 2 Fehler“):
  Der Decoder meldete einen Gain von 125 dB, der Vertrag erlaubt höchstens 100, und das
  Gateway verwarf deshalb das ganze Ereignis. Jetzt werden unplausible Messwerte verworfen,
  notfalls der ganze Block `reception`; eine Warnung scheitert nie mehr an einer Diagnosezahl.
- **Die End-Meldung wird rund zwanzigmal wiederholt**; jede Wiederholung erzeugte einen
  Eintrag „end_without_instance“ (627 in drei Stunden). Sie werden jetzt der gerade
  beendeten Meldung zugerechnet.
- **Die Karte zeigte nichts**: nur das Rechteck um Hessen und eine unsichtbar kleine Zelle.

Offen aus diesem Lauf:

- **Zwei Empfangsunterbrechungen** (19:20 bis 19:34 und 20:09 bis 20:27 UTC) waren kein
  Fehler: In dieser Zeit wurde der SDR-Stick am Gerät getauscht. Der Supervisor hat den
  Empfänger danach von selbst wieder gestartet. Ein Ausfall ohne Eingriff wurde in diesem
  Lauf nicht beobachtet; der Dauerlauf (D13) steht weiter aus.
- **`pre_trigger_sec:63`**: Das Sec-Feld des Pre-triggers steht auf 63. Zu klären, was die
  Norm für diesen Wert vorsieht; ausgewertet wird das Feld nicht.
- Die abgelehnten Ereignisse aus den ersten zwei Stunden lassen sich nicht nachliefern
  (Revisionen sind unveränderlich). Sie betreffen nur die Pariser Dauer-Aussendung und
  können unter „Übergabe“ abgelegt werden.

## Fachliche Einschränkungen

5. **Journaline nur mit Fork-Backend und nur zeitlich zugeordnet.** Upstream-welle-cli
   dekodiert kein Journaline. Mit dem WarnBridge-Stand als Backend liest das Gateway
   `/journaline.json`; die Zuordnung zum Alarm ist rein zeitlich und wird als
   `content_status = unknown` ausgewiesen. Lizenz des Journaline-Decoders beachten
   (nicht-kommerziell).
6. **DLS-Erfassung über Statusabfrage.** Labels kommen aus `/mux.json` (Abfrage 1 s bzw.
   0,5 s bei aktivem Alarm, Zeitstempel in Sekunden). Sehr schnelle Label-Wechsel können
   verloren gehen. Reine Wiederholungen desselben Labels sind in welle-cli nicht sichtbar.
   Sauberer wäre ein Ereigniskanal im Decoder (kleiner Upstream-Patch) – erst sinnvoll, wenn
   der Live-Befund DLS als Textweg bestätigt.
7. **Erkennung von Test-Wortlaut ist eine kleine Regelliste** („Probewarnung“, „Übung“ …
   mit Verneinungsprüfung). Sie stuft nie auf „echt“ hoch und meldet bei Widerspruch zur
   Signalisierung `unknown`. Sie ist nicht gegen reale Texte kalibriert.
8. **Region of Interest ist ein vereinfachter Umriss von Hessen** (Natural Earth 1:10m),
   keine amtliche Grenze; Zellen näher als 2 km am Umriss gelten als „berührt Region“. Nur
   Anzeige; für genaue Aussagen eine amtliche Geometrie hinterlegen
   (`config/regions/README.md`). Die Ortsangaben („Raum Kassel“) sind aus Zellmitte und
   Ortsliste abgeleitet, keine amtlichen Gebietsnamen, und gehen nicht an den Bot.
9. **Kein IQ-Mitschnitt, kein Signalpegel, keine USB-Drop-Zählung** – das Backend liefert
   sie nicht. Gespeichert werden FIC-Mitschnitt (nur CRC-gültige FIBs) und Audio.
10. **Keine Transkription.** Audio wird aufgezeichnet, nicht in Text gewandelt (COULD/P2).
11. **Ein Stick, ein Ensemble.** Weitere Multiplexe brauchen einen weiteren Stick und eine
    weitere Decoder-/Gateway-Instanz; Parallelbetrieb mehrerer Empfänger in einem Gateway
    ist nicht umgesetzt (P2).
12. **Prometheus-Export** ist nicht umgesetzt (P2).

## Technische Einschränkungen

13. **ARM64 nicht gebaut.** Alle Images wurden auf x86_64 gebaut und gestartet; der
    welle-cli-Build für arm64 und der Betrieb auf dem Pi stehen aus.
14. **Basis-Images nicht per Digest gepinnt.** welle-cli (Commit) und Python-Pakete
    (Hashes) sind gepinnt, `debian:bookworm-slim` und `python:3.12-slim-bookworm` noch
    über Tags. Beim ersten Release-Build Digests eintragen
    ([betrieb.md](betrieb.md), Abschnitt 2).
15. **Oberfläche nur ohne Empfangsdaten gesichtet.** Die erste Fassung lief im Browser gar
    nicht (Namenskollision zweier Skripte, kein Tab reagierte) – gefunden beim ersten
    Anklicken, behoben, und seither durch `tests/integration/test_web_scripts.py` und den
    Browser-Durchlauf `tools/ui_smoke.mjs` abgesichert. Gesehen wurden alle Bereiche mit
    Replay-Daten, hell, dunkel und schmal. Seit dem ersten Live-Empfang auch mit echten
    Messwerten. Eine Warnung für ein Gebiet in Hessen und eine mit Text hat die Oberfläche
    noch nicht gezeigt.
    Der Kartenhintergrund kommt vom MeshHessen-Kachel-Server; der deckt nur Deutschland ab.
    Außerhalb davon und ohne Internet zeigt die Karte mitgelieferte Umrisse und Ortsnamen.
16. **Betriebsschritte am Pi unerprobt** (udev, Treibersperre, Gruppen-ID, Hotplug mit
    echtem Stick, Temperatur-/Zeitstatus im Container).
17. **Sitzungen der Oberfläche liegen im Arbeitsspeicher**; ein Neustart meldet alle ab.
    Kein HTTPS in der Oberfläche selbst – für Zugriff über das LAN hinaus einen
    TLS-terminierenden Reverse Proxy davor setzen und `ui.secure_cookie = true`.
18. **Gateway-Lizenz nicht festgelegt.** Das Repository enthält keine `LICENSE`-Datei für
    den eigenen Code; das entscheidet der Auftraggeber.
19. **Datenbankmigrationen:** Schema-Version 1 ist angelegt und wird geprüft; ein
    Migrationsmechanismus für künftige Versionen existiert noch nicht.
20. **Abnahmewerte sind Engineering-Ziele.** Schwellen wie `asa.confirmations = 2`,
    `resume_window_s = 300`, Text-Wartezeiten und die Watchdog-Grenzen sind begründete
    Startwerte, nicht am Signal kalibriert.
21. **Live-Signal am Antennensignal gesehen, aber nicht vermessen.** Spektrum, Impulsantwort
    und Phasenlage sind gegen den echten Decoder (welle-cli aus dem gepinnten Commit) geprüft,
    und zwar mit einem erzeugten Testsignal aus einer Datei (`tools/dab_test_signal.py`): fünf
    Wege mit bekannten Laufzeiten und Pegeln, bekanntes Rauschen, ein Markierungsträger. Die
    Laufzeitunterschiede kamen auf 0,1 km genau heraus, die Pegel auf etwa 1 dB, die
    Frequenzrichtung stimmt. Offen ist der Weg über den Stick (`rtl_tcp`): Dort hält
    welle-cli die Abtastwerte für das Spektrum in einem kleinen Puffer, der nur beim Abholen
    nachgefüllt wird; das Spektrum ist dadurch ein bis zwei Abfragen alt. Der Schwellwert,
    ab dem eine Spitze als Weg zählt (9 dB über dem Rauschen der Messung, höchstens 24 dB
    unter dem stärksten), ist ein Startwert. Am Antennensignal (Pi, Kanal 5C, Dezember 2026)
    sah das Bild plausibel aus: Block rund 20 dB über dem Rauschen daneben, Streuung der
    Phasen 10 bis 16°, acht und mehr Wege. Schwache Wege nahe am Schwellwert kamen und gingen
    von Bild zu Bild; deshalb mittelt das Gateway die Impulsantwort jetzt über einige
    Sekunden, und die Oberfläche zeigt einen Weg erst, wenn er sich hält. Gegen ein
    Messgerät verglichen ist nichts davon.
22. **Senderkennungen: nur die stärksten; die Senderliste pflegt niemand automatisch.** Was
    welle-cli selbst als TII meldet, ist am Empfangsort unbrauchbar (es nennt zur
    Unterkennung 2 jedes Muster). Das Gateway wertet deshalb das Nullsymbol selbst aus. Der
    Decoder gibt davon nur das Betragsspektrum heraus, und zwar eines Fensters, das rund 200
    Abtastwerte zu früh beginnt und deshalb das Ende des vorherigen Symbols enthält. Im Test
    gegen den echten Decoder (Testsignal mit fünf Sendern bei 0, −4, −6, −9 und −14 dB)
    wurden die drei stärksten erkannt, die beiden schwächsten nicht, ohne Falschmeldung.
    Teilen sich zwei etwa gleich starke Sender eine Unterkennung, lässt sich ohne
    Senderliste nicht sagen, welche es sind. Ob TII tatsächlich nur in jedem zweiten
    Nullsymbol liegt, wie die Auswertung annimmt, ist am Signal zu bestätigen (für den
    anderen Fall gibt es einen Rückfall). Am Antennensignal (Pi, Kanal 5C) erkannte die
    Auswertung den stärksten Sender mit rund 6 dB, zeitweise einen zweiten knapp über der
    Schwelle; mehr nicht. Die Zuordnung der Empfangswege über die Laufzeit
    ist geprüft, hängt aber an einer Senderliste: Eine offene, amtliche Liste mit
    TII-Kennungen und Koordinaten wurde nicht gefunden. Für Kanal 5C liegt eine von Hand
    zusammengestellte bei (16 Standorte in Hessen und den Nachbarländern, Stand Dezember
    2026, Quellen im Kopf von `gateway/dabgw/geodata/transmitters-5C.csv`). Sie veraltet,
    wenn das Netz umgebaut wird, und niemand pflegt sie automatisch nach. Es fehlen
    Gelnhausen/Schnepfenkopf (17/08, keine Koordinaten gefunden) und alle Verzögerungen,
    mit denen der Betreiber einzelne Sender laufen lässt (nicht veröffentlicht; ein
    verzögerter Sender liegt um 0,3 km je Mikrosekunde neben seinem Weg). Kennungen und
    Leistungen aller 16 Zeilen sind an den Sendertabellen nachgeprüft, die Koordinaten nicht
    vor Ort. Für andere Kanäle gibt es keine mitgelieferte Liste.
    Ersatzweise bietet die Karte Türme als Kandidaten an (GeoNames, rund 970 in
    Deutschland), sobald der stärkste Sender feststeht. Aus den Laufzeiten allein lässt er
    sich nicht bestimmen: In einer Simulation mit diesen Türmen erklärten typischerweise 7
    bis 26 Standorte alle Wege gleich gut, mit Bergen als Kandidaten über 3000. Welche
    Türme den Kanal wirklich tragen, weiß die Liste nicht.
    Die Zuordnung steht und fällt mit dem eingetragenen Standort der Antenne: Ein Kilometer
    daneben verschiebt die Wege um bis zu einem Kilometer, und aus „zugeordnet“ wird
    „möglich“. Den Standort aus den Laufzeiten selbst zu schätzen, ist nicht gebaut.
23. **Kurztexte: Zwei Funknachrichten sind das Ziel, erreicht werden sie selten.** Das
    Gateway reicht jetzt Ergebnisse aus mehreren Nachrichten durch (höchstens
    `aux.max_parts` = 4, Ziel `aux.target_parts` = 2) und prüft jede einzelne. Der getrennte
    Dienst `mh-warning-shortener` kürzt mit einer Tabelle der amtlichen Standardsätze, ohne
    Sprachmodell; den frei formulierten Teil einer Warnung nimmt er im Wortlaut mit. An
    2 062 amtlichen Warntexten von 2021 bis 2026 gemessen (Archiv von warnung.bund.de),
    reichen damit zwei Nachrichten bei 20 % der Warnungen, vier bei 56 %; im Mittel sind es
    vier. Der Rest kommt als unvollständig gekennzeichnet an. Auf zwei Nachrichten für die
    meisten Warnungen führt nur eine inhaltliche Verdichtung des freien Teils – ein lokales
    Sprachmodell mit festem Prüfer dahinter; das ist nicht gebaut und nicht erprobt. Offen
    ist außerdem, in welcher Form ein Warntext über DAB überhaupt ankommt (bisher nur der
    Funktionstest ohne Text) und ob der Empfänger mehrteilige Meldungen sendet: Das
    entscheidet dessen Freigabe-Policy, nicht das Gateway.

## Empfohlene Reihenfolge

1. Pi aufbauen nach [betrieb.md](betrieb.md); arm64-Build; Heartbeat und Diensttabelle auf
   5C prüfen (D01).
2. Mehrere Tage mitschneiden lassen; den ersten ASA-Zyklus mit `tools/fic_inspect.py`
   auswerten und als Fixture nach `contracts/fixtures/replay/` übernehmen. Damit Punkte 2,
   6, 7 und die Phase-0-Nachweise klären.
3. Oberfläche im Browser sichten und korrigieren.
4. Contract-Tests gegen den realen Hessenbot-Ingest laufen lassen.
5. 7-Tage-Lauf im Schattenbetrieb mit Messwerten (D13), danach Betreiberfreigabe.
