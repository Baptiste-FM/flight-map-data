#!/bin/bash
# Downloads the Geofabrik extracts of an area one by one and keeps only what
# the map shows, so that it all fits on a small disk. Writes OUT.osm.pbf.
set -euo pipefail
area=$1 out=$2
cd "$(dirname "$0")"
mkdir -p osm
while read -r a path; do
  [ "$a" = "$area" ] || continue
  f=osm/$(basename "$path")
  curl -fsSL --retry 5 -o "$f.osm.pbf" "https://download.geofabrik.de/$path-latest.osm.pbf"
  osmium tags-filter --no-progress -O -o "$f-small.osm.pbf" "$f.osm.pbf" \
    w/highway=motorway,trunk,primary,secondary,tertiary,motorway_link,trunk_link,primary_link,secondary_link,tertiary_link \
    w/railway wr/waterway wr/natural n/natural=peak,volcano,saddle n/mountain_pass \
    wr/landuse wr/leisure wr/wetland wr/water wr/aeroway nwr/place
  rm "$f.osm.pbf"
  ls -l "$f-small.osm.pbf"
done < extracts.txt
osmium merge --no-progress -O -o "$out" osm/*-small.osm.pbf
osmium fileinfo -g header.option.osmosis_replication_timestamp osm/*-small.osm.pbf 2>/dev/null || true
rm osm/*-small.osm.pbf
ls -l "$out"
