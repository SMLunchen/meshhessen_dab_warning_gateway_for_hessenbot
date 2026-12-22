# Region of Interest

Ohne eigene Datei verwendet das Gateway das umschließende Rechteck von Hessen
(7,77–10,24° O, 49,39–51,66° N). Das ist bewusst konservativ: Es kann „berührt Region“
für Gebiete knapp außerhalb der Landesgrenze liefern, aber nie „außerhalb“ für ein
Gebiet in Hessen.

Für eine genaue Aussage hier eine GeoJSON-Datei (WGS84, lon/lat; Polygon,
MultiPolygon, Feature oder FeatureCollection) ablegen und in `gateway.toml` eintragen:

```toml
[relevance]
region_file = "/config/regions/hessen.geojson"
region_name = "Hessen"
```

Geeignete amtliche Quelle: Verwaltungsgebiete des BKG (VG250, Datenlizenz Deutschland –
Namensnennung 2.0). Die Datei wird nur lokal gelesen; es gibt keine Online-Abfrage.

Die Auswertung ist eine Anzeige für den Betreiber. Sie filtert weder das Archiv noch die
Übergabe an den Hessenbot – die geografische Entscheidung trifft der Bot.
