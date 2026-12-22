# Offene Einschränkungen und nächste Schritte

Stand 22.12.2026, Version 0.1.0. Diese Liste gehört zu den Lieferobjekten des Auftrags
(Abschnitt 10) und ist bewusst vollständig statt beschönigend.

## Blocker für den Live-Betrieb

1. **Kein Live-Nachweis.** Entwickelt und getestet wurde ohne RTL-SDR und ohne Empfang von
   5C. Offen sind D01, D13, D17 vollständig und D02, D05, D11, D12, D14 in ihrem
   Hardware-Anteil ([abnahme.md](abnahme.md)). Die Phase-0-Nachweise 1 bis 6 stehen aus
   ([phase0-machbarkeit.md](phase0-machbarkeit.md), Abschnitt 5).
2. **Textweg für ASA DE nicht verifiziert.** Welche Textkomponente (DLS, Journaline, keine)
   der reale Dienst trägt und wie sie mit dem Alarm verknüpft ist, ist nicht am Signal
   belegt. Solange das fehlt, ist die vollautomatische Textweiterleitung nicht abnahmefähig
   – der Auftrag nennt das ausdrücklich einen dokumentierten Blocker. Fremdbeobachtungen
   (WarnBridge) deuten auf Journaline und auf wiederkehrende Alarme ohne Text hin.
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
8. **Region of Interest ist das umschließende Rechteck von Hessen**, keine Landesgrenze.
   Nur Anzeige; für genaue Aussagen eine amtliche Geometrie hinterlegen
   (`config/regions/README.md`).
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
    Replay-Daten, hell, dunkel und schmal. Diagramme mit echten Messwerten, die Karte mit
    Gebieten in Hessen und die Audiowiedergabe hat noch niemand gesehen.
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

## Empfohlene Reihenfolge

1. Pi aufbauen nach [betrieb.md](betrieb.md); arm64-Build; Heartbeat und Diensttabelle auf
   5C prüfen (D01).
2. Mehrere Tage mitschneiden lassen; den ersten ASA-Zyklus mit `tools/fic_inspect.py`
   auswerten und als Fixture nach `contracts/fixtures/replay/` übernehmen. Damit Punkte 2,
   6, 7 und die Phase-0-Nachweise klären.
3. Oberfläche im Browser sichten und korrigieren.
4. Contract-Tests gegen den realen Hessenbot-Ingest laufen lassen.
5. 7-Tage-Lauf im Schattenbetrieb mit Messwerten (D13), danach Betreiberfreigabe.
