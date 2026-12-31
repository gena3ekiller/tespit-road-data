#!/usr/bin/env python3
"""Builds several packs on one of GitHub's machines: loads one extract at a time (kind to Geofabrik) and builds the ones
already there side by side.

build_bundle.py YYYY-MM-DD CH,LI,… [--last]

Geofabrik refuses single GitHub machines altogether (26.12.2026: 31 of 199 jobs, „curl: (7) Failed to connect“, each
after five minutes of retries on the same machine). So the connection is tried first; a machine that is refused ends at
once and leaves its packs to the next wave, which runs on new machines (`countries.py --matrix … DIR`). Only the last
wave (`--last`) waits and tries again, and only it ends with an error when a pack is missing: that one keeps its
published version.
"""
import concurrent.futures
import os
import subprocess
import sys
import time
from pathlib import Path

from build_pack import build
from countries import BY_ID, LARGE, url

PROBE = 'https://download.geofabrik.de/index-v1-nogeom.json'
CURL = ['curl', '-fsSL', '--connect-timeout', '15']


def note(text):
    print(text, flush=True)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as handle:
            handle.write(f'- {text}\n')


def reachable(last):
    """Three tries in half a minute; the last wave keeps trying for about half an hour."""
    pauses = [5, 10] + ([60, 120, 300, 600, 600] if last else [])
    for pause in pauses + [None]:
        if subprocess.run([*CURL, '--max-time', '60', '-o', os.devnull, PROBE]).returncode == 0:
            return True
        if pause is not None:
            time.sleep(pause)
    return False


def download(pack, last):
    files = []
    for number, path in enumerate(BY_ID[pack]['paths']):
        target = Path(f'extract-{pack}-{number}.osm.pbf')
        subprocess.run([*CURL, '--retry', '6' if last else '2', '--retry-delay', '60' if last else '10', '--retry-all-errors',
                        '--speed-limit', '20000', '--speed-time', '120', '-o', str(target), url(path)], check=True)
        files.append(str(target))
    return files


def build_one(pack, date, files):
    started = time.time()
    try:
        stats = build(pack, files, date, work=f'work-{pack}')
    finally:
        subprocess.run(['rm', '-rf', f'work-{pack}', *files])
    return stats, time.time() - started


def main():
    date, packs, last = sys.argv[1], sys.argv[2].split(','), '--last' in sys.argv
    started = time.time()
    if not reachable(last):
        note(f'Geofabrik refuses this machine, left for the next wave: {", ".join(packs)}')
        sys.exit(1 if last else 0)
    failed, running = [], {}
    # A large country has the machine for itself; small ones take about one core each.
    workers = 1 if any(p in LARGE for p in packs) else max(2, (os.cpu_count() or 2) - 1)
    with concurrent.futures.ProcessPoolExecutor(workers) as pool:
        for pack in packs:
            begun = time.time()
            try:
                files = download(pack, last)
            except subprocess.CalledProcessError as error:
                note(f'{pack}: not loaded ({error.returncode})')
                failed.append(pack)
                continue
            size = sum(os.path.getsize(f) for f in files)
            running[pool.submit(build_one, pack, date, files)] = pack, size, time.time() - begun
        for future in concurrent.futures.as_completed(running):
            pack, size, loaded = running[future]
            try:
                stats, seconds = future.result()
                note(f'{pack}: {size / 1e6:.0f} MB in {loaded:.0f} s, built in {seconds:.0f} s, {stats["pieces"]} pieces, '
                     f'{stats["size"] / 1e6:.2f} MB')
            except Exception as error:  # noqa: BLE001 - one broken pack must not take the others along
                note(f'{pack}: not built ({error})')
                for version in (1, 2):
                    Path(f'dist/roads-{pack}-v{version}.bin').unlink(missing_ok=True)
                failed.append(pack)
    note(f'{len(packs) - len(failed)} of {len(packs)} packs in {time.time() - started:.0f} s')
    if failed and last:
        sys.exit('missing, the published packs stay: ' + ', '.join(failed))


if __name__ == '__main__':
    main()
