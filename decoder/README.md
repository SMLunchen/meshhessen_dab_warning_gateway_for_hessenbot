# Decoder-Container

welle-cli (headless welle.io) aus einem gepinnten Commit plus `supervisor.py`.

- Einziger Container mit USB-Zugriff; unprivilegiert, nur USB-Zeichengeräte (Major 189).
- Der Supervisor startet welle-cli, überwacht Prozess, Weboberfläche und den USB-Bus und
  startet bei Bedarf neu (Backoff, Obergrenze, danach Container-Ende).
- Einstellungen: Umgebung (`DECODER_CHANNEL`, `DECODER_GAIN`, `DECODER_PPM`,
  `DECODER_DEVICE`, `DECODER_USB_IDS`) und Steuerdatei `/control/decoder.json`, die das
  Gateway schreibt.
- `DECODER_GAIN` ist `auto` oder der **Index** einer Gain-Stufe des Tuners (so erwartet es
  `welle-cli -g`); den Wert in dB zeigt die Oberfläche.
- Bei gesetztem ppm oder Gerät läuft `rtl_tcp` davor (welle-cli kennt beides nicht).

Das Gateway liest von hier `/fic` (als **einziger** Abnehmer), `/mux.json`, `/mp3/<SId>` und
ruft `POST /restart`. Alle ASA-Signalisierung dekodiert das Gateway selbst.

Wechsel des Backends und Lizenzpflichten: [docs/phase0-machbarkeit.md](../docs/phase0-machbarkeit.md),
[docs/lizenzen.md](../docs/lizenzen.md). Host-Vorbereitung (Treibersperre, udev):
[docs/betrieb.md](../docs/betrieb.md).
