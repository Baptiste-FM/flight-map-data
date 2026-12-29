# flight-map-data

Offline maps of whole countries, one download each, made from open data. Each [release](../../releases) has:

- `map-*.pmtiles`: roads, railways, rivers, water, woods, towns, peaks, runways. Vector tiles, OpenMapTiles schema, zoom 8 to 12, only the tags needed to draw them.
- `relief-*.pmtiles`: heights as Terrarium PNG tiles, zoom 7 to 11, whole metres.
- `maps.json`: what there is, with sizes, date and the zoom 9 tiles covered (`y * 512 + x`).

[PMTiles 3](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md) puts all the tiles of a country in one file, so a cut download can go on from where it stopped.

To make a new version: Actions, Build a map, Run workflow, `fr`. `mc` is a quick test.

## Credits and licence

See [CREDITS.md](CREDITS.md). The map files are under the Open Database License. The scripts are under GPL-3.0-or-later.
