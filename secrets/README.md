# Secrets

Je Datei genau ein Wert, ohne Anführungszeichen. Die Dateien werden als Docker-Secrets
nach `/run/secrets/…` gereicht und erscheinen weder in Logs noch in der Oberfläche oder
in Exporten.

| Datei | Inhalt |
|---|---|
| `bot_token` | Pro Gateway provisionierter Bearer-Token des Hessenbot (an `gateway_id` gebunden) |
| `admin_password` | Passwort der Rolle Administrator der Weboberfläche |
| `viewer_password` | Passwort der Rolle „Nur lesen“ (Datei darf leer sein: Rolle dann nicht verfügbar) |

```sh
umask 077
openssl rand -base64 24 > secrets/admin_password
openssl rand -base64 24 > secrets/viewer_password
printf '%s' '<Token aus dem Hessenbot-Portal>' > secrets/bot_token
```

Alle drei Dateien müssen existieren (Compose verlangt das), dürfen aber leer sein.
Dieses Verzeichnis ist bis auf diese Datei von Git ausgeschlossen.
