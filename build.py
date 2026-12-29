#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline map of a country: map-*.pmtiles, relief-*.pmtiles
and maps.json. See README.md.

  build.py cover  --area fr --out OUT
  build.py map    --area fr --out OUT --mbtiles planetiler.mbtiles --date 2026-12-28
  build.py relief --area fr --out OUT --version 1
  build.py list   --area fr --out OUT --name France --date 2026-12-28 --base URL/
"""
import argparse, glob, gzip, http.client, io, json, math, os, sqlite3, time, urllib.request
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
COUNTRIES = os.path.join(HERE, 'countries.json')  # Natural Earth 1:50m, public domain
MAP_ZOOM, RELIEF_ZOOM, COVER_ZOOM = (8, 12), (7, 11), 9  # as in the reader
MARGIN_KM = 25
DEM = 'https://elevation-tiles-prod.s3.amazonaws.com/terrarium/%d/%d/%d.png'

# What the reader draws, and the runways.
KEEP = {
    'landcover': {'class'}, 'landuse': {'class'}, 'water': {'class', 'brunnel'},
    'waterway': {'class', 'brunnel'}, 'transportation': {'class', 'brunnel', 'service'},
    'aeroway': {'class', 'ref'}, 'place': {'class', 'name', 'name:latin', 'rank'},
    'mountain_peak': {'class', 'name', 'name:latin', 'ele', 'rank'},
}


# --- tiles -------------------------------------------------------------------

def tile_x(lon, z): return (lon + 180) / 360 * 2 ** z
def tile_y(lat, z):
    r = math.radians(lat)
    return (1 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2 * 2 ** z
def tile_lon(x, z): return x / 2 ** z * 360 - 180
def tile_lat(y, z): return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / 2 ** z))))


def inside(rings, lat, lon):
    x, y, odd = lon * 1000, lat * 1000, False
    for r in rings:
        j = len(r) - 2
        for i in range(0, len(r), 2):
            if (r[i + 1] > y) != (r[j + 1] > y) and \
                    x < (r[j] - r[i]) * (y - r[i + 1]) / (r[j + 1] - r[i + 1]) + r[i]:
                odd = not odd
            j = i
    return odd


def cover(area, metro):
    """Whole tiles of COVER_ZOOM that come within MARGIN_KM of the country."""
    rings = json.load(open(COUNTRIES))[area]['p']
    w, s, e, n = metro
    out, step = set(), 0.05
    d = MARGIN_KM / 111.195
    for i in range(int((n - s) / step) + 1):
        lat = s + i * step
        dl = d / math.cos(math.radians(lat))
        for k in range(int((e - w) / step) + 1):
            lon = w + k * step
            if inside(rings, lat, lon):
                for a in range(0, 360, 30):
                    out.add((int(tile_x(lon + dl * math.cos(math.radians(a)), COVER_ZOOM)),
                             int(tile_y(lat + d * math.sin(math.radians(a)), COVER_ZOOM))))
    return sorted(out)


# Mainland and Corsica; the overseas parts would be maps of their own.
METRO = {'fr': (-5.6, 41.0, 9.8, 51.5), 'mc': (7.41, 43.75, 7.42, 43.76)}  # mc: a quick test


def spread(cov, zooms):
    """Every tile above or below the covered ones."""
    for z in range(zooms[0], zooms[1] + 1):
        if z <= COVER_ZOOM:
            k = COVER_ZOOM - z
            yield from sorted({(z, x >> k, y >> k) for x, y in cov})
        else:
            k = 1 << (z - COVER_ZOOM)
            for x, y in cov:
                for dx in range(k):
                    for dy in range(k):
                        yield z, x * k + dx, y * k + dy


# --- vector tiles (github.com/mapbox/vector-tile-spec, 2.1) ---------------------

def varint(b, p):
    r = s = 0
    while True:
        c = b[p]; p += 1
        r |= (c & 127) << s; s += 7
        if c < 128: return r, p


def pack(n):
    o = bytearray()
    while n > 127:
        o.append(n & 127 | 128); n >>= 7
    o.append(n)
    return bytes(o)


def fields(b):
    p = 0
    while p < len(b):
        k, p = varint(b, p)
        w = k & 7
        if w == 0: v, p = varint(b, p)
        elif w == 2:
            n, p = varint(b, p); v = b[p:p + n]; p += n
        elif w == 5: v = b[p:p + 4]; p += 4
        elif w == 1: v = b[p:p + 8]; p += 8
        else: raise ValueError('bad tile')
        yield k >> 3, w, v


def msg(f, b): return pack(f << 3 | 2) + pack(len(b)) + b


def slim(tile):
    """Drops the layers and tags that the reader does not use: about a third."""
    out = b''
    for _, _, layer in fields(tile):
        parts = list(fields(layer))
        name = next(v for k, _, v in parts if k == 1).decode()
        if name not in KEEP: continue
        keys = [v.decode() for k, _, v in parts if k == 3]
        vals = [v for k, _, v in parts if k == 4]
        nk, nv, feats, rest = {}, {}, [], b''
        for k, _, v in parts:
            if k == 2:
                o = b''
                for a, w, x in fields(v):
                    if a == 1: continue  # the id
                    if a == 2:
                        p, t, tags = 0, [], b''
                        while p < len(x):
                            q, p = varint(x, p); t.append(q)
                        for i in range(0, len(t), 2):
                            if keys[t[i]] in KEEP[name]:
                                tags += pack(nk.setdefault(keys[t[i]], len(nk)))
                                tags += pack(nv.setdefault(vals[t[i + 1]], len(nv)))
                        o += msg(2, tags)
                    elif w == 0: o += pack(a << 3) + pack(x)
                    else: o += msg(a, x)
                feats.append(msg(2, o))
            elif k in (5, 15): rest += pack(k << 3) + pack(v)
        out += msg(3, msg(1, name.encode()) + b''.join(feats) +
                   b''.join(msg(3, k.encode()) for k in nk) +
                   b''.join(msg(4, v) for v in nv) + rest)
    return out


def slim_gz(raw):
    raw = gzip.decompress(raw) if raw[:2] == b'\x1f\x8b' else raw
    s = slim(raw)
    return gzip.compress(s, 9, mtime=0) if s else b''


# --- relief ----------------------------------------------------------------------

def metres(png):
    """A Terrarium tile in whole metres, without the sea floor (below -10 m). Still a Terrarium tile."""
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(png)).convert('RGB')).astype(int)
    h = a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768
    # Halves away from zero.
    h = np.maximum(np.sign(h) * np.floor(np.abs(h) + .5), -10).astype(int) + 32768
    im = np.zeros((256, 256, 3), np.uint8)
    im[..., 0], im[..., 1] = h >> 8, h & 255
    b = io.BytesIO()
    Image.fromarray(im).save(b, 'PNG', compress_level=9)
    return b.getvalue()


def fetch(url, path):
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        for n in range(5):
            try:
                with urllib.request.urlopen(url, timeout=60) as r: b = r.read()
                break
            except (OSError, http.client.HTTPException):
                if n == 4: raise
                time.sleep(2 ** n)
        with open(path + '.part', 'wb') as f: f.write(b)
        os.replace(path + '.part', path)
    return path


# --- output -----------------------------------------------------------------------

def write(path, tiles, kind, zooms, meta):
    from pmtiles.tile import Compression, TileType, zxy_to_tileid
    from pmtiles.writer import Writer
    png = kind == 'relief'
    n = size = 0
    with open(path + '.tmp', 'wb') as f:
        w = Writer(f)
        for (z, x, y), b in sorted(tiles, key=lambda t: zxy_to_tileid(*t[0])):
            if not b: continue
            w.write_tile(zxy_to_tileid(z, x, y), b); n += 1; size += len(b)
        e7 = lambda v: int(v * 1e7)
        s, west, north, e = meta.pop('box')
        w.finalize({
            'tile_type': TileType.PNG if png else TileType.MVT,
            'tile_compression': Compression.NONE if png else Compression.GZIP,
            'min_zoom': zooms[0], 'max_zoom': zooms[1],
            'min_lon_e7': e7(west), 'min_lat_e7': e7(s), 'max_lon_e7': e7(e), 'max_lat_e7': e7(north),
            'center_zoom': zooms[0], 'center_lon_e7': e7((west + e) / 2), 'center_lat_e7': e7((s + north) / 2),
        }, meta)
    os.replace(path + '.tmp', path)
    print(f'{path}: {n} tiles, {os.path.getsize(path) / 1e6:.1f} MB')


def main():
    a = argparse.ArgumentParser()
    a.add_argument('step', choices=['cover', 'map', 'relief', 'list'])
    a.add_argument('--area', default='fr')
    a.add_argument('--out', required=True)
    a.add_argument('--mbtiles')
    a.add_argument('--date', default='')
    a.add_argument('--version', default='1', help='of the relief')
    a.add_argument('--name', default='France')
    a.add_argument('--base', default='', help='address of the files, with a / at the end')
    o = a.parse_args()
    os.makedirs(o.out, exist_ok=True)
    cfile = f'{o.out}/cover-{o.area}.json'
    if o.step == 'cover' or not os.path.exists(cfile):
        json.dump(cover(o.area, METRO[o.area]), open(cfile, 'w'))
    cov = [tuple(c) for c in json.load(open(cfile))]
    xs, ys = [c[0] for c in cov], [c[1] for c in cov]
    box = [tile_lat(max(ys) + 1, COVER_ZOOM), tile_lon(min(xs), COVER_ZOOM),
           tile_lat(min(ys), COVER_ZOOM), tile_lon(max(xs) + 1, COVER_ZOOM)]
    if o.step == 'cover':
        print(f'{len(cov)} tiles of zoom {COVER_ZOOM}; west,south,east,north '
              f'{box[1]:.4f},{box[0]:.4f},{box[3]:.4f},{box[2]:.4f}')
    elif o.step == 'map':
        db = sqlite3.connect(f'file:{o.mbtiles}?mode=ro', uri=True)
        want, raw = list(spread(cov, MAP_ZOOM)), []
        for z, x, y in want:
            r = db.execute('select tile_data from tiles where zoom_level=? and tile_column=? '
                           'and tile_row=?', (z, x, 2 ** z - 1 - y)).fetchone()
            raw.append(r[0] if r else b'')
        with ProcessPoolExecutor() as ex:
            done = list(ex.map(slim_gz, raw, chunksize=64))
        for f in glob.glob(f'{o.out}/map-{o.area}-*.pmtiles'): os.remove(f)
        write(f'{o.out}/map-{o.area}-{o.date.replace("-", "")}.pmtiles', zip(want, done), 'map',
              MAP_ZOOM, {'box': box, 'name': f'{o.area} {o.date}', 'attribution':
                         '© OpenMapTiles © OpenStreetMap contributors',
                         'vector_layers': [{'id': k, 'fields': {f: 'String' for f in sorted(v)}}
                                           for k, v in KEEP.items()]})
    elif o.step == 'relief':
        want = list(spread(cov, RELIEF_ZOOM))
        with ThreadPoolExecutor(12) as ex:
            files = list(ex.map(lambda t: fetch(DEM % t, f'{o.out}/dem/%d/%d/%d.png' % t), want))
        with ProcessPoolExecutor() as ex:
            done = list(ex.map(_metres_file, files, chunksize=32))
        write(f'{o.out}/relief-{o.area}-{o.version}.pmtiles', zip(want, done), 'relief', RELIEF_ZOOM,
              {'box': box, 'encoding': 'terrarium', 'attribution': 'AWS Terrain Tiles. Produced using '
               'Copernicus data and information funded by the European Union - EU-DEM layers'})
    else:
        files = sorted(glob.glob(f'{o.out}/map-{o.area}-*.pmtiles')) + \
            sorted(glob.glob(f'{o.out}/relief-{o.area}-*.pmtiles'))
        assert len(files) == 2, files
        check(files, cov, o.area)
        j = {'schema': 1, 'packs': [{
            'area': o.area, 'name': o.name, 'date': o.date, 'box': [box[1], box[0], box[3], box[2]],
            'cover': sorted(y * 2 ** COVER_ZOOM + x for x, y in cov),
            'files': [{'name': os.path.basename(f), 'url': o.base + os.path.basename(f),
                       'size': os.path.getsize(f)} for f in files]}]}
        json.dump(j, open(f'{o.out}/maps.json', 'w'))
        print(sum(f['size'] for f in j['packs'][0]['files']) / 1e6, 'MB')


def check(files, cov, area):
    """Every covered tile is there, and the map has roads and towns."""
    from pmtiles.reader import MmapSource, Reader
    for f in files:
        with open(f, 'rb') as h:
            r = Reader(MmapSource(h))
            got = [r.get(COVER_ZOOM, x, y) for x, y in cov]
            empty = sum(not g for g in got)
            print(f'{f}: {empty} of {len(cov)} tiles empty')
            assert empty <= len(cov) * .15, 'holes in ' + f  # open sea
            if '/map-' in f and area != 'mc':
                text = b''.join(gzip.decompress(g) for g in got if g)
                assert all(n in text for n in (b'transportation', b'place', b'landcover'))
                for town in {'fr': ('Brest', 'Gap', 'Ajaccio', 'Lille', 'Strasbourg')}.get(area, ()):
                    assert town.encode() in text, town


def _metres_file(f): return metres(open(f, 'rb').read())


if __name__ == '__main__':
    main()
