# Abnahmekriterien D01–D17: Stand

Stand: 23.12.2026, Softwareversion 0.1.0. Automatisierte Tests: `pytest` – 302 Tests, alle
bestanden (Windows 11, Python 3.11); dazu der Browser-Durchlauf `tools/ui_smoke.mjs`. Auf x86_64 mit Docker wurden zusätzlich ausgeführt:
Build aller drei Images (welle-cli aus dem gepinnten Commit), Start des Dev-Stacks mit
Replay, Bot-Mock und Processor, sowie Start des gehärteten Produktions-Stacks ohne Stick
(Gateway und Processor „healthy“, Anmeldung über Secret-Datei, Root-Dateisystem schreibgeschützt,
Processor ohne Route nach außen, Supervisor wartet auf den Stick).

**Legende:** ✅ automatisiert belegt · 🟡 teilweise belegt, Rest braucht Hardware · ⛔ offen
(nur am Gerät bzw. mit realer Aussendung möglich)

Kein Kriterium, das Empfang voraussetzt, ist als bestanden gewertet. Synthetische Tests
ersetzen keinen Live-Nachweis.

| ID | Kriterium | Stand | Beleg / was fehlt |
|---|---|---|---|
| D01 | Live-Empfang 5C: Ensemble und ASA-Dienst identifiziert | 🟡 | Am 22.12.2026 an einem Pi mit RTL-SDR beobachtet: Ensemble „DR Deutschland“ (`10BC`), Dienst „ASA DE“ (`10C4`, Sub-Channel 1), Heartbeat, SNR 15–20 dB ([offene-punkte.md](offene-punkte.md), „Erster Live-Empfang“). Noch kein förmliches Abnahmeprotokoll. Die beiden Unterbrechungen in diesem Lauf gehen auf einen Tausch des SDR-Sticks zurück. Tests: `test_ensemble_model_from_fic`, `test_alert_end_to_end_through_the_welle_interface`. |
| D02 | Normgerechtes ASA-Testsignal / FIC-Fixture | 🟡 | Fixture-Teil ✅: `tests/unit/test_fig015.py`, `test_complete_alert_lifecycle`, `test_test_stage_is_reported_as_test`, `test_alert_set_over_four_figs_is_assembled`, `test_heartbeat_alone_creates_no_warning`. Am 22.12.2026 wurde der reale bundesweite ASA-Funktionstest von „ASA DE“ dekodiert (Pre-trigger, Trigger, Sustain, End; Stage 0; Test-Standort in Paris) – jede Aussendung korrekt als eine Meldung erfasst, und der veröffentlichte Test-Standortcode `1253-3513-3668` entspricht genau einer empfangenen Zelle (`test_published_entry_code_is_the_configured_test_spot`). Ein reales Signal mit Stage 7 oder mit Text wurde noch nicht beobachtet. |
| D03 | Mehrfach-FIG / Reboots / IId-Wiederverwendung | ✅ | `test_repeated_figs_do_not_create_revisions`, `test_incident_id_reuse_creates_new_instance`, `test_restart_during_alert_continues_the_instance`, `test_restart_after_long_gap_does_not_merge`, `test_new_trigger_without_end_supersedes_running_alert` |
| D04 | Warntext fehlt / kommt später | ✅ | `test_text_missing_then_later`, `test_signal_without_any_text_stays_textless`, `test_programme_label_from_before_the_alert_is_not_warning_text`, `test_multi_label_text_is_assembled_in_order` |
| D05 | Endphase, RF-Verlust, echte Entwarnung | 🟡 | Endphase und RF-Verlust ✅: `test_end_phase_is_not_an_all_clear`, `test_reception_loss_creates_no_event_and_keeps_alert_open`, `test_heartbeat_after_reception_gap_ends_with_inferred_end`, `test_fic_gap_is_reported_as_unknown_reception_and_recovers`. **Echte Entwarnung:** bewusst nicht automatisiert; `warning.all_clear` wird nie erzeugt (siehe offene-punkte.md Nr. 3). |
| D06 | Parserfehler / CRC / falscher Dienst | ✅ | `test_fib_with_bad_crc_never_triggers`, `test_malformed_fig015_is_logged_and_ignored`, `test_single_unconfirmed_trigger_is_ignored`, `test_label_of_another_service_is_ignored`, `test_malformed_content_is_rejected[…]` |
| D07 | Bot offline 24 h + Neustart | ✅ (simulierte Zeit) | `test_bot_offline_for_24_hours_then_everything_is_delivered_in_order`: 24 h in 30-s-Schritten mit Testuhr, danach neuer Worker auf derselben Datenbank. Reihenfolge je Warninstanz und `observed_at` bleiben erhalten. Ein Echtzeit-Lauf über 24 h steht aus. |
| D08 | ACK verloren, doppelter POST | ✅ | `test_lost_acknowledgement_leads_to_one_stored_event`, `test_acknowledgement_for_another_event_is_not_accepted`, `test_response_codes_of_section_5_4` |
| D09 | AUX deaktiviert / fehlerhaft / langsam | ✅ | `test_disabled_processor_creates_no_jobs`, `test_broken_processor_does_not_touch_the_original_flow[error500/timeout/garbage/refused]`, `test_slow_processor_does_not_delay_reception`, `test_shadow_mode_keeps_results_local` |
| D10 | AUX ungültiger Hash / überlang / alte Revision | ✅ | Mehrteilige Ergebnisse: `test_a_result_of_several_messages_reaches_the_receiver_whole`, `test_every_message_of_a_result_is_checked[…7 Fälle]`, `test_more_messages_than_allowed_are_passed_on_as_incomplete_never_as_complete`, `test_one_message_is_the_limit_when_the_operator_says_so`. Dazu: `test_invalid_results_are_rejected_and_never_forwarded[…9 Fälle]`, `test_result_for_an_outdated_revision_is_only_archived` |
| D11 | Ohne Internet / DNS / NTP | 🟡 | Software ✅: keine externen Ressourcen in der Oberfläche (`test_interface_loads_nothing_from_outside`), keine Laufzeitabhängigkeit auf Registry/DNS/NTP, Replay und simulierter Bot intern (`test_replay_runs_in_the_test_namespace_only`). Gesamtsystem mit Funk und abgeschaltetem Internet am Gerät: ⛔. |
| D12 | Signal-/Stickverlust, USB-Hotplug | 🟡 | Logik ✅: `tests/unit/test_supervisor.py` (Neustart < 10 s nach neu eingestecktem Stick im simulierten sysfs, „Null device“ wird nicht akzeptiert), `test_stalled_decoder_is_restarted_a_limited_number_of_times`, `test_no_restart_loop_while_there_is_simply_no_signal`. Im Container ohne Stick geprüft: Supervisor wartet. Messung ≤ 120 s mit echtem Stick: ⛔. |
| D13 | Dauerbetrieb 168 h auf Pi 4 | ⛔ | Nicht durchgeführt. Metriken für Speicher-/Thread-Trends werden erfasst (`sys_samples`). |
| D14 | Performance ≤ 5 s bis Persistenz / erster Zustellversuch | 🟡 | Konstruktiv: Persistenz und Outbox-Eintrag in derselben Transaktion direkt nach der Bestätigung (zweites identisches Alert Set, in der Trigger-Phase typ. < 1 s); der Outbox-Worker wird sofort geweckt. `test_alert_end_to_end_through_the_welle_interface` prüft < 5 s von Trigger-Beginn bis zur gespeicherten ersten Revision samt Outbox-Eintrag (simulierter Decoder, x86_64). Messung auf dem Pi: ⛔. |
| D15 | Offline-Diagnose | ✅ | Diagramme, Originale, API-/AUX-Status, CSV/JSON-Export, Debug-Bundle, Diagnose-ZIP: `test_replay_runs_in_the_test_namespace_only`, `test_secrets_never_appear_in_any_response_or_export`, `test_status_distinguishes_no_reception_from_no_alarm`. Oberfläche im echten Browser geprüft mit `tools/ui_smoke.mjs` (headless Edge): alle neun Bereiche, schnelles Durchklicken, Replay, Warnungsdetail, schmale und dunkle Darstellung (auch die Warnliste auf dem Handy), keine Skriptfehler; Screenshots gesichtet. Mit echten Empfangsdaten gesehen über `tools/ui_preview.mjs` (Oberfläche aus dem Arbeitsstand, Daten nur lesend vom laufenden Gateway auf dem Pi): Übersicht mit Verlaufslinien, RF-Diagramme, Warnliste, Warnungsdetail, hell, dunkel und schmal. Das Live-Signal der RF-Analyse (Spektrum, Wasserfall, Impulsantwort, Phasenlage) ist gegen den echten Decoder mit einem erzeugten Testsignal geprüft (`tools/dab_test_signal.py`, `tests/unit/test_signalview.py`, `test_signal_picture_is_read_on_request_without_touching_reception`), am Antennensignal noch nicht gesehen ([offene-punkte.md](offene-punkte.md), Punkt 21). Dass die Seite beim Aktualisieren nicht springt, prüft `tools/ui_smoke.mjs` mit einem Weg, der kommt und geht (Höhe und Zeilenzahl über sechs Sekunden gleich); gegen die Live-Daten des Pi über 30 Sekunden gemessen. Senderkennungen (TII), Senderliste (für 5C mitgeliefert, `test_the_list_for_5c_ships_with_the_gateway`), Standort und die Zuordnung der Empfangswege vom erkannten Sender aus: `tests/unit/test_transmitters.py`, `test_transmitters_are_read_from_the_null_symbol_and_the_waterfall_has_a_past`, ebenfalls gegen den echten Decoder mit dem Testsignal (Punkt 22). Die Schnittstelle für eigene Empfänger ([schnittstelle.md](schnittstelle.md)) ist mit `examples/receiver_minimal.py` belegt, der alle 72 Punkte von `tools/check_bot_ingest.py` besteht. |
| D16 | Sicherheit | ✅ | Zugriff: `test_health_is_public_everything_else_needs_a_login`, `test_login_roles_and_lockout`, `test_state_changes_need_the_request_header`. Schema: `test_manipulated_envelopes_are_rejected[…27 Fälle]`. Isolation: `test_replay_runs_in_the_test_namespace_only`, `test_simulation_from_pasted_text_is_marked_as_simulation`. Secrets: `test_token_never_reaches_database_or_logs`, `test_secrets_never_appear_in_any_response_or_export`, `test_http_transport_does_not_follow_redirects`. Kein externer Penetrationstest. |
| D17 | Reale Ende-zu-Ende-Warnung | ⛔ | Offen bis eine reale Aussendung beobachtet und gegen einen realen Hessenbot-Ingest übergeben wurde. **Nicht** durch synthetische Tests ersetzt. |

## Hardwaremessungen (alle offen)

CPU/RAM/Temperatur im Dauerbetrieb, Leistungsaufnahme, Empfindlichkeit und Signalstabilität,
Verarbeitungszeit, Bootzeit, Gesamtsystem mit Funk und AUX ohne Internet.

## Testlauf wiederholen

```sh
python -m venv .venv && .venv/bin/pip install -r gateway/requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest                       # alle Tests, ohne SDR und ohne Netz
python tools/make_fixtures.py                    # Fixtures neu erzeugen (müssen unverändert bleiben)
docker compose build && docker compose -f compose.dev.yml up --build
```
