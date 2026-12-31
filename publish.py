#!/usr/bin/env python3
"""Publishes the road packs in dist/ as one release and writes manifest.json.

- One release per data date (tag data-YYYY-MM-DD, .2, .3 … on the same day); releases are never overwritten and
  stay at least 180 days (ODbL).
- manifest.json carries no URLs; the app builds them from tag and file name and checks size and SHA-256.
- Format 2 (Tespit 2.0, road names and numbers) rides along: `roads-XX-v2.bin` in the same release, described in the
  pack's entry under `v2` (file, size, sha256). Apps up to 1.1.25 read `file` (format 1) and never see it.

publish.py                 release dist/roads-*-v1.bin (and -v2.bin), write manifest.json (then commit and push)
publish.py --dist DIR      the packs from another folder (the GitHub run)
publish.py --dry-run       only write manifest.json
publish.py --off / --on    emergency switch: enabled=false (the app removes its packs)
publish.py --disable DE    switch single countries off (--enable DE to undo)
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

from countries import BY_ID

B = Path(__file__).resolve().parent
REPO = 'gena3ekiller/tespit-road-data'
DIST = B / 'dist'
MANIFEST = B / 'manifest.json'
MIN_APP_VERSION = '1.1.17'
FORMAT = 1
FORMAT_LABELS = 2
SIGNS_ON_ROADS = '2026-11-10'   # from this data date on every sign is a point of a road (README, pack format 1)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def load_manifest():
    if MANIFEST.exists():
        return json.loads(MANIFEST.read_text(encoding='utf-8'))
    return {'schema': 1, 'enabled': True, 'disabledCountries': [], 'minAppVersion': MIN_APP_VERSION, 'format': FORMAT, 'packs': {}}


def write_manifest(manifest):
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    print('manifest.json:', {k: v for k, v in manifest.items() if k != 'packs'}, sorted(manifest['packs']))


def existing_tags():
    out = subprocess.run(['gh', 'release', 'list', '--repo', REPO, '--limit', '1000', '--json', 'tagName'],
                         capture_output=True, text=True)
    return {r['tagName'] for r in json.loads(out.stdout or '[]')} if out.returncode == 0 else set()


def pack_header(data, version=FORMAT):
    """Pack id, data date and cell count."""
    if data[:4] != b'TSRD' or data[4] != version:
        sys.exit(f'not a road pack of format {version}')
    return data[7:9].decode(), data[9:19].decode(), int.from_bytes(data[19:23], 'little')


def labelled_pack(path, country, data_date):
    """The format-2 pack built with the format-1 one, or None (then the apps keep to format 1)."""
    labelled = path.with_name(f'roads-{country}-v{FORMAT_LABELS}.bin')
    if not labelled.exists():
        return None
    data = labelled.read_bytes()
    if pack_header(data, FORMAT_LABELS)[:2] != (country, data_date):
        print(f'{labelled.name}: does not match {path.name}, left out')
        return None
    return labelled, {'file': labelled.name, 'size': len(data), 'sha256': sha256(data)}


def publish(dry_run, dist):
    files = sorted(dist.glob(f'roads-*-v{FORMAT}.bin'))
    if not files:
        sys.exit(f'{dist} has no packs')
    manifest = load_manifest()
    changed, dates = {}, set()
    for path in files:
        country = re.match(r'roads-([A-Z]{2})-', path.name).group(1)
        data = path.read_bytes()
        header, data_date, cells = pack_header(data)
        region = BY_ID.get(country)
        if header != country or region is None:
            print(f'{path.name}: unknown pack, skipped')
            continue
        if cells == 0:
            # An extract without a single tagged road: nothing worth a download.
            print(f'{country}: empty, skipped')
            continue
        previous = manifest['packs'].get(country) or {}
        # Packs before SIGNS_ON_ROADS still carry the signs off the roads: a small country's pack is mostly those, so
        # its size says nothing (31.12.2026: eight countries, among them Sudan, stayed at November for that reason).
        if previous.get('size') and previous['dataDate'] >= SIGNS_ON_ROADS and len(data) < previous['size'] * 2 / 3:
            # A broken or cut extract: the published pack stays.
            print(f'{country}: {len(data)} bytes against {previous["size"]} published, skipped')
            continue
        entry = {'file': path.name, 'size': len(data), 'sha256': sha256(data), 'dataDate': data_date,
                 'continent': region['continent'], 'countries': region['countries']}
        pack_files = [path]
        labelled = labelled_pack(path, country, data_date)
        if labelled:
            pack_files.append(labelled[0])
            entry['v2'] = labelled[1]
        if previous.get('sha256') == entry['sha256'] and previous.get('v2') == entry.get('v2'):
            continue
        changed[country] = (pack_files, entry)
        dates.add(entry['dataDate'])
    if not changed:
        print('Unchanged, no new release')
        return
    date = max(dates)
    tags = existing_tags()
    tag, n = f'data-{date}', 1
    while tag in tags:
        n += 1
        tag = f'data-{date}.{n}'
    for country, (_, entry) in changed.items():
        manifest['packs'][country] = dict(entry, tag=tag)
    if dry_run:
        write_manifest(manifest)
        return
    notes = (f'Road data (speed limits, overtaking bans, stop and give-way signs, level crossings, zebra crossings), '
             f'OpenStreetMap as of {date}, {len(changed)} packs: {", ".join(sorted(changed))}. '
             '-v2 files: the same with road names and numbers (format 2).\n\n'
             'Extracts from Geofabrik (download.geofabrik.de). '
             '© OpenStreetMap contributors, ODbL 1.0 — https://www.openstreetmap.org/copyright')
    uploads = [str(p) for pack_files, _ in changed.values() for p in pack_files]
    subprocess.run(['gh', 'release', 'create', tag, *uploads, '--repo', REPO,
                    '--title', f'Data {date}', '--notes', notes], check=True)
    write_manifest(manifest)
    print('Now commit and push manifest.json.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--dist', type=Path, default=DIST)
    parser.add_argument('--off', action='store_true')
    parser.add_argument('--on', action='store_true')
    parser.add_argument('--disable')
    parser.add_argument('--enable')
    args = parser.parse_args()
    if args.off or args.on or args.disable or args.enable:
        manifest = load_manifest()
        if args.off:
            manifest['enabled'] = False
        if args.on:
            manifest['enabled'] = True
        countries = set(manifest.get('disabledCountries', []))
        countries |= {c.strip().upper() for c in (args.disable or '').split(',') if c.strip()}
        countries -= {c.strip().upper() for c in (args.enable or '').split(',') if c.strip()}
        manifest['disabledCountries'] = sorted(countries)
        write_manifest(manifest)
        print('Now commit and push manifest.json.')
        return
    publish(args.dry_run, args.dist)


if __name__ == '__main__':
    main()
