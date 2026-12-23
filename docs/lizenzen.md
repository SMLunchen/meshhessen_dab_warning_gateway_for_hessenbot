# Decoder-Versionen, Abhängigkeiten, Lizenzen

Stand 22.12.2026. Die Lizenzen der Python-Pakete stammen aus den Metadaten der
installierten Pakete (abgeglichen mit den gepinnten Versionen), die von welle.io und des
Journaline-Decoders aus den Quelltexten. Die Angaben zu den Debian-Bibliotheken sind **nicht
einzeln nachgeprüft** und vor einer Weitergabe von Images anhand von
`/usr/share/doc/<paket>/copyright` im Image zu bestätigen. Für den eigenen Code des Gateways ist noch keine Lizenz festgelegt (Entscheidung
des Auftraggebers).

## Decoder-Image (`meshhessen/dab-decoder`)

| Bestandteil | Version / Pin | Lizenz | Hinweis |
|---|---|---|---|
| welle.io / welle-cli | `AlbrechtL/welle.io` Commit `13563f4c022ed515ef0587927ca7d89d77ab5ca2` (17.12.2026, `v2.7-284`), meldet sich als `pinned-13563f4c022e` | GPL-2.0-or-later | unverändert gebaut; `COPYING` und Commit liegen im Image unter `/opt/welle/share/` |
| Basis | `debian:bookworm-slim` (Tag; Digest beim Release eintragen) | diverse (Debian) | |
| librtlsdr0, rtl-sdr | Debian Bookworm | GPL-2.0-or-later | optional ersetzbar durch `rtlsdrblog/rtl-sdr-blog` (Pin über `RTLSDR_COMMIT`) |
| libfaad2 | Debian Bookworm | GPL-2.0-or-later | AAC-Decoder |
| libfftw3-single3 | Debian Bookworm | GPL-2.0-or-later | |
| libmpg123-0 | Debian Bookworm | LGPL-2.1 | |
| libmp3lame0 | Debian Bookworm | LGPL-2.0-or-later | MP3-Encoder für den Audiostrom |
| libusb-1.0-0 | Debian Bookworm | LGPL-2.1-or-later | |
| python3 | Debian Bookworm | PSF-2.0 | nur für `supervisor.py` |
| `decoder/supervisor.py` | dieses Repository | wie Gateway (offen) | eigener Prozess, startet welle-cli |

**Pflichten bei Weitergabe des Decoder-Images:** Es enthält GPL-Programme. Mitzugeben sind
Lizenztext, Copyright-Hinweise und der vollständige korrespondierende Quelltext bzw. ein
schriftliches Angebot dafür – praktisch: Repository-URL, gepinnter Commit und dieses
`Dockerfile`. Wer das Image nur selbst betreibt, hat keine Weitergabepflichten.

**Alternative Backend-Variante (nicht Standard):** WarnBridge-Stand von welle.io mit
Journaline-Decoder von Fraunhofer IIS. Dessen Dateien erlauben GPL-2.0-or-later
ausdrücklich nur für **nicht-kommerzielle Nutzung** und bitten in Projekten mit
Benutzerinteraktion um den Hinweis: „Features NewsService Journaline(R) decoder technology by
Fraunhofer IIS, Erlangen, Germany.“ Vor Einsatz prüfen und den Hinweis in die Oberfläche
aufnehmen.

## Gateway-Image (`meshhessen/dab-gateway`)

Basis `python:3.12-slim-bookworm` (PSF-2.0, Debian). Python-Pakete exakt gepinnt mit Hashes
in `gateway/requirements.txt` (erzeugt mit `pip-compile --generate-hashes` aus
`gateway/requirements.in`):

| Paket | Version | Lizenz |
|---|---|---|
| fastapi | 0.168.4 | MIT |
| starlette | 1.11.2 | BSD-3-Clause |
| uvicorn | 0.58.0 | BSD-3-Clause |
| httpx | 0.29.0 | BSD-3-Clause |
| httpcore | 1.0.9 | BSD-3-Clause |
| h11 | 0.16.0 | MIT |
| anyio | 4.16.0 | MIT |
| pydantic | 2.14.4 | MIT |
| pydantic-core | 2.50.5 | MIT |
| annotated-types | 0.8.0 | MIT |
| annotated-doc | 0.0.7 | MIT |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.5 | MIT |
| jsonschema | 4.26.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| referencing | 0.37.0 | MIT |
| rpds-py | 2026.9.1 | MIT |
| attrs | 26.1.0 | MIT |
| certifi | 2026.11.20 | MPL-2.0 |
| idna | 3.22 | BSD-3-Clause |
| click | 8.5.1 | BSD-3-Clause |
| opentelemetry-api | 1.46.2 | Apache-2.0 |

Das Gateway spricht mit dem Decoder ausschließlich über HTTP zwischen getrennten Prozessen
und Containern und enthält keinen Code aus welle.io, dem Fork oder WarnBridge.

Die Zeichentabelle „EBU Latin“ (`gateway/dabgw/fic/charset.py`) gibt die Zuordnung aus
ETSI TS 101 756 wieder; die Location-Code-Berechnung folgt ETSI TS 104 089, Anhang A und F.

## Processor-Image (`meshhessen/aux-processor-example`)

`python:3.12-slim-bookworm`, nur Standardbibliothek. Kein Modell, keine Fremdpakete.

## Oberfläche

Keine eingebetteten Schriften oder Icons Dritter, keine Ressource von fremden Servern.
Für die Karte liegt Folgendes im Image:

| Bestandteil | Stand | Lizenz | Ort |
|---|---|---|---|
| Leaflet (Kartenbibliothek) | 1.9.4, unverändert aus dem npm-Paket (`sha512-nxS1ynzJOmOlHp+iL3FyWqK89GtNL8U8rvlMOsQdTTssxZwCXh8N2NB3GDQOL+YR3XnWyZAxwQixURb+FA74PA==`) | BSD-2-Clause, Text in `leaflet.LICENSE.txt` | `gateway/dabgw/web/static/leaflet.{js,css}` |
| Umrisse von Ländern und Bundesländern, Umriss von Hessen | Natural Earth 1:10m und 1:50m, vereinfacht | gemeinfrei (public domain) | `gateway/dabgw/geodata/basemap.json`, `hessen.geojson` |
| Ortsliste (rund 19 000 Orte, Deutschland ab 1 000 Einwohnern) | GeoNames `cities1000`/`cities15000`, Auszug | CC BY 4.0 – Namensnennung steht in der Fußzeile der Oberfläche | `gateway/dabgw/geodata/places.tsv` |
| Türme und Masten in Deutschland (rund 970; Kandidaten für Senderstandorte) | GeoNames `DE`, Merkmal `S.TOWR`, Auszug | CC BY 4.0 – wie oben | `gateway/dabgw/geodata/towers.tsv` |
| Senderliste für Kanal 5C (16 Standorte in Hessen und den Nachbarländern) | von Hand zusammengestellt, Stand Dezember 2026. Kennungen (TII) und Leistungen: Sendertabellen des UKW/TV-Arbeitskreis e.V. (ukwtv.de, DABLIST von fmlist.org). Koordinaten: GeoNames, für Mainz-Kastel der Wikipedia-Artikel zum Sender | Kennungen, Leistungen und Koordinaten sind Tatsachenangaben, hier 16 Zeilen; die Quellen stehen im Kopf der Datei. GeoNames CC BY 4.0 – wie oben | `gateway/dabgw/geodata/transmitters-5C.csv` |

Erzeugt mit `tools/build_geodata.py` (deterministisch, nur Standardbibliothek); die
Rohdaten liegen nicht im Repository.

**Kartenkacheln** gehören nicht zum Image. Das Gateway holt sie zur Laufzeit vom
eingestellten Kachel-Server (Voreinstellung: der MeshHessen-Server) und speichert sie
unter `/data/tiles`. Kartendaten © OpenStreetMap-Mitwirkende (ODbL); der Hinweis steht in
jeder Karte. Wer einen anderen Server einträgt, muss dessen Nutzungsbedingungen einhalten.

## Testdaten

Alle Fixtures unter `contracts/fixtures/` sind synthetisch (mit
`dabgw.decoder.scenario` nach der Norm erzeugt) und frei von Rechten Dritter. Es liegen
**keine** RF-Aufzeichnungen bei. Eigene FIC-Mitschnitte enthalten ausgestrahlte
Service-Informationen und ggf. Warntexte; vor einer Weitergabe prüfen, ob das zulässig ist.

## Noch einzutragen

| Was | Wert |
|---|---|
| Digest `debian:bookworm-slim` | _beim Release-Build ermitteln_ |
| Digest `python:3.12-slim-bookworm` | _beim Release-Build ermitteln_ |
| Build-Datum und Plattform der ausgelieferten Images | _offen_ |
