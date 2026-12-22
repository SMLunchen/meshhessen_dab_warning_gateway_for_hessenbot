# Region of Interest

Ohne eigene Datei verwendet das Gateway den mitgelieferten Umriss von Hessen (Natural
Earth 1:10m, gemeinfrei). Der Umriss ist vereinfacht und kann bis etwa 1 bis 2 km von der
amtlichen Grenze abweichen. Deshalb gilt jede Zelle, die näher als 2 km am Umriss liegt,
als „berührt Region“ – lieber einmal zu oft als ein Gebiet in Hessen als „außerhalb“
einzustufen.

Für eine genaue Aussage hier eine GeoJSON-Datei (WGS84, lon/lat; Polygon,
MultiPolygon, Feature oder FeatureCollection) ablegen und in `gateway.toml` eintragen:

```toml
[relevance]
region_file = "/config/regions/hessen.geojson"
region_name = "Hessen"
```

Die Unsicherheit einer eigenen Datei lässt sich mit der Eigenschaft
`properties.tolerance_km` angeben (ohne Angabe: 0). Geeignete amtliche Quelle:
Verwaltungsgebiete des BKG (VG250, Datenlizenz Deutschland – Namensnennung 2.0). Die Datei
wird nur lokal gelesen; es gibt keine Online-Abfrage.

Die Auswertung ist eine Anzeige für den Betreiber. Sie filtert weder das Archiv noch die
Übergabe an den Hessenbot – die geografische Entscheidung trifft der Bot.
