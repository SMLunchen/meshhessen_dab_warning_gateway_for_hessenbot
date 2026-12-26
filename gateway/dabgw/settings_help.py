"""What each setting does, in the words shown next to it in the interface.

Kept beside the configuration and not in the page: the explanations name value ranges
that the validators in ``config.py`` enforce, and they contain example addresses, which
the scripts of the interface must not (they are checked to reference nothing outside).
"""

from __future__ import annotations

# Settings that can be changed in the interface.
EDITABLE_HELP: dict[str, str] = {
    "gateway.gateway_id": "Der Name dieses Gateways. Er steht in jedem übergebenen Ereignis, und der Empfänger bindet seinen Zugangs-Token an genau diese Kennung: Nach einer Änderung lehnt er Ereignisse ab (HTTP 403), bis sie dort ebenfalls geändert ist. 2 bis 63 Zeichen aus Buchstaben, Ziffern, Punkt, Unterstrich, Bindestrich.",
    "decoder.channel": "Der DAB-Block, auf dem das Ensemble mit dem Warndienst sendet. „DR Deutschland“ mit dem Dienst „ASA DE“ sendet bundesweit auf 5C.",
    "decoder.gain": "„auto“ regelt die Verstärkung des Tuners selbst und ist fast immer richtig. Eine Zahl ist die Nummer einer Verstärkungsstufe des Tuners (0 = kleinste), kein Wert in dB – wie viel dB daraus werden, zeigt die Übersicht unter „Gain“. Fest einstellen lohnt sich, wenn ein naher starker Sender den Stick übersteuert (kleinere Stufe) oder die Automatik pumpt.",
    "decoder.ppm": "Frequenzfehler des Sticks, −200 bis 200. Kleine Abweichungen gleicht der Decoder selbst aus; die RF-Analyse zeigt sie als „Frequenzkorrektur“. Erst wenn die dauerhaft bei mehreren Kilohertz liegt, hier nachstellen: 1 ppm entspricht auf 5C etwa 178 Hz. Sticks mit TCXO brauchen 0.",
    "decoder.device": "Nur nötig, wenn mehrere Sticks am Gerät hängen: die Seriennummer des Sticks (etwa 00000DAB) oder seine Nummer in der Reihenfolge (0, 1 …). Leer nimmt den ersten gefundenen.",
    "decoder.service_sid": "Der Dienst, der die Warnansagen trägt. Er wird dauernd dekodiert; daraus stammen Begleittext und Mitschnitt der Ansage. Die Alarmsignalisierung selbst liest das Gateway unabhängig davon aus den Steuerdaten des Ensembles. 4 oder 8 Hex-Ziffern, für „ASA DE“ 10C4. Leer: der Dienst wird über seinen Namen gesucht.",
    "decoder.service_label": "Name des Warndienstes, wie er im Ensemble steht (höchstens 16 Zeichen). Gilt nur, wenn oben keine SId eingetragen ist. Welche Dienste das Ensemble hat, zeigt RF-Analyse → „Ensemble und Dienste“.",
    "receiver.location": "Breite und Länge in Dezimalgrad, etwa 50.5558, 9.6808. Damit berechnet die RF-Analyse Entfernung und Richtung zu den Sendern des Gleichwellennetzes und ordnet die Empfangswege den Sendern zu. Der Standort bleibt im Gateway: Er steht in keinem Ereignis, keiner Zustandsmeldung und keinem Export. Leer: keine Zuordnung.",
    "bot.enabled": "Aus heißt: Es wird weiter empfangen und gespeichert, aber nichts übergeben. Die Ereignisse warten in der Warteschlange und gehen nach dem Einschalten hinaus.",
    "bot.url": "Wohin das Gateway Warnungen meldet, ohne Pfad: https://hessenbot.lan:8443, oder für einen Dienst auf demselben Gerät http://host.docker.internal:8443. Unverschlüsseltes http nimmt das Gateway nur für Ziele auf demselben Gerät an. Leer: kein Ziel, alles wird aufgehoben. Der Zugangs-Token liegt als Datei secrets/bot_token auf diesem Rechner. Es muss nicht der Hessenbot sein – was ein Empfänger können muss, steht in docs/schnittstelle.md.",
    "bot.ca_file": "Nur für https mit selbst ausgestelltem Zertifikat: Pfad der CA-Datei im Container, üblich /config/local-ca.pem (die Datei liegt dann im Ordner config neben compose.yml). Leer: die üblichen öffentlichen Zertifizierungsstellen.",
    "bot.status_interval_s": "So oft meldet das Gateway dem Empfänger, wie es um den Empfang steht (Signal, Kanal, Warteschlange), 10 bis 3600. Warnungen hängen nicht daran, sie gehen sofort hinaus.",
    "aux.mode": "Ein optionaler Hilfsprozess, der aus einem vollständigen Warntext einen Kurztext für den Funk vorschlägt – eine Funknachricht oder mehrere. Das Original wird in jedem Fall zuerst und unverändert übergeben. Im Schattenbetrieb wird der Processor aufgerufen, sein Ergebnis bleibt aber hier (zu sehen unter „AUX-Processor“) – so lässt er sich gefahrlos erproben.",
    "aux.url": "Vollständige Adresse mit Pfad. Im mitgelieferten Aufbau ist das der Container „processor“; er liefert immer genau einen Text. Kurztexte aus mehreren Nachrichten liefert der getrennte Dienst mh-warning-shortener.",
    "aux.timeout_s": "So lange wartet das Gateway auf eine Antwort, 1 bis 120. Danach gilt der Versuch als gescheitert; es gibt bis zu drei.",
    "aux.max_utf8_bytes": "So lang darf eine Funknachricht insgesamt sein, 160 bis 200. Gezählt wird in Bytes: Umlaute und ß brauchen zwei.",
    "aux.max_parts": "Aus so vielen Funknachrichten darf ein Ergebnis höchstens bestehen, 1 bis 10. Jede einzelne hält die Länge oben ein. Braucht eine Warnung mehr, meldet der Processor sie als unvollständig und sagt, was fehlt – gekürzt wird nicht stillschweigend. Ein Processor, der nur einen Text liefert, ist davon nicht betroffen.",
    "aux.target_parts": "So viele Nachrichten soll ein Ergebnis nach Möglichkeit haben. Ein Processor, der verdichten kann, richtet sich danach; mehr als die Höchstzahl werden es nie.",
    "aux.reserved_utf8_bytes": "So viel davon bleibt frei für das, was der Empfänger selbst vor jede Nachricht setzt: Quelle, Kennung der Warnung, Zähler wie „1/2“, Testkennzeichen. 0 bis 100. Jede Nachricht des Kurztexts darf Länge minus Reserve lang sein. Die Reserve muss mindestens so groß sein wie das längste Präfix des Empfängers, sonst passen dessen Nachrichten nicht mehr ins Limit.",
    "recording.audio_enabled": "Zu jeder Alarmmeldung wird die Ansage des Warndienstes aufgenommen (MP3, von etwa 10 Sekunden vor dem Alarm bis 5 Sekunden nach seinem Ende, höchstens 15 Minuten). Abspielbar auf der Seite der Warnung.",
    "recording.fic_enabled": "Zu jeder Alarmmeldung werden die rohen Steuerdaten aufgehoben, 20 Sekunden davor bis 10 Sekunden danach. Wenige hundert Kilobyte – und das, womit sich eine Meldung später nachvollziehen oder als Testfall wieder abspielen lässt.",
    "recording.artifact_quota_mb": "Obergrenze für alle Mitschnitte zusammen, mindestens 16. Ist sie erreicht, werden die ältesten gelöscht. Vom ASA-Funktionstest bleiben ohnehin nur die letzten drei.",
    "retention.alerts_days": "Tage, die eine Warnung mit allen Fassungen und Rohdaten gespeichert bleibt. Was noch nicht übergeben ist, wird nicht gelöscht.",
    "retention.function_test_days": "Der Testalarm kommt alle fünf Minuten, das sind 288 Einträge am Tag. Sie werden nach dieser Zeit gelöscht, auch wenn sie nie übergeben wurden.",
    "retention.decoder_events_days": "Das Protokoll unter „Rohereignisse“: was der Decoder gemeldet hat und wann sich der Empfangszustand geändert hat.",
    "retention.rf_detail_days": "Die Sekundenwerte der RF-Analyse, 1 bis 365. Sie brauchen den meisten Platz.",
    "retention.rf_rollup_days": "Die Minutenwerte der RF-Analyse, aus denen die Ansichten 24 h und 7 d gezeichnet werden. Sie brauchen wenig Platz.",
    "retention.delivery_log_days": "Was der Empfänger auf jeden Zustellversuch geantwortet hat – zu sehen unter „Übergabe“ und auf der Seite jeder Warnung.",
    "retention.min_free_mb": "Fällt der freie Speicher darunter, legt das Gateway keine Mitschnitte mehr an und meldet es in der Übersicht. Warnungen werden weiter empfangen und gespeichert.",
    "ui.timezone": "In dieser Zeitzone zeigt die Oberfläche Uhrzeiten, etwa Europe/Berlin. Gespeichert und übergeben wird immer in UTC.",
    "ui.map_tile_url": "Adresse der Kartenkacheln mit den Platzhaltern {z}, {x} und {y}. Das Gateway holt die Kacheln und hält sie vor, der Browser fragt nur das Gateway. Leer: keine Kacheln, nur die mitgelieferten Umrisse – so funktioniert die Karte auch ohne Internet.",
    "ui.map_tile_url_dark": "Dasselbe für die dunkle Darstellung. Leer: die helle Karte auch im Dunkeln.",
}

# Settings that only the configuration file can change.
FIXED_HELP: dict[str, str] = {
    "decoder.url": "Adresse des Decoders (welle-cli) im Docker-Netz.",
    "decoder.backend": "welle: echter Empfang. none: ohne Empfänger, nur „Test & Replay“.",
    "bot.allow_insecure_http": "true erlaubt unverschlüsseltes http auch zu anderen Geräten – gedacht für einen gesicherten Tunnel.",
    "bot.local_http_hosts": "Namen, zu denen http erlaubt ist, weil der Verkehr das Gerät nicht verlässt.",
    "replay.target_url": "Wohin „Test & Replay“ zustellt.",
    "bot.max_request_bytes": "Größtes Ereignis, das übergeben wird, in Bytes.",
    "asa.confirmations": "So oft muss eine Alarmsignalisierung gleichlautend empfangen sein, bevor eine Warnung angelegt wird.",
    "asa.content_hint_policy": "Was gilt, wenn der Text „Übung“ sagt, die Signalisierung aber „echt“. conflict_unknown: der Teststatus wird „unbekannt“.",
    "relevance.region_name": "Die Region, auf die sich „berührt“ und „außerhalb“ beziehen.",
    "receiver.transmitters_file": "Liste der Sender des Ensembles (CSV) für die Senderanzeige; Vorlage: config/transmitters.example.csv.",
    "decoder.signal_history_step_s": "Alle so viele Sekunden hebt das Gateway ein Spektrum für den Wasserfall auf. 0: nur während jemand zusieht.",
}

HELP: dict[str, str] = {**EDITABLE_HELP, **FIXED_HELP}
