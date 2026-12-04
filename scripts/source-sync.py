#!/usr/bin/env python3
"""Check reviewed snapshots; copy only explicitly approved source bytes."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def bounded(root, relative):
    path = root / relative
    if Path(relative).is_absolute() or '..' in Path(relative).parts or path.is_symlink():
        raise ValueError(f'Unsafe path: {relative}')
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f'Path escapes root: {relative}')
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, help='Local MCP source directory; never read from host config')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--write', action='store_true')
    args = parser.parse_args()
    if args.write and not args.source_root:
        parser.error('--write requires --source-root')
    manifest = json.loads((ROOT / 'source-sync.json').read_text())
    errors, updates = [], []
    tracked = set()
    for entry in manifest['files']:
        name = entry['target']
        if name in tracked or not name.startswith('servers/'):
            raise ValueError(f'Invalid or repeated target: {name}')
        tracked.add(name)
        target = bounded(ROOT, name)
        current = digest(target) if target.is_file() else None
        if args.source_root:
            source = bounded(args.source_root, entry['source'])
            if not source.is_file() or digest(source) != entry['source_sha256']:
                errors.append(f'Upstream drift requires review: {entry["source"]}')
                continue
            if current != entry['target_sha256']:
                if args.write and entry['mode'] == 'mirror' and current is None:
                    updates.append((source, target))
                elif args.write and entry['mode'] == 'mirror' and current == entry.get('previous_target_sha256'):
                    updates.append((source, target))
                else:
                    errors.append(f'Repository drift requires review: {name}')
        elif current != entry['target_sha256']:
            errors.append(f'Repository drift requires review: {name}')
        if entry['mode'] not in {'mirror', 'reviewed-variant'}:
            raise ValueError(f'Invalid mode: {name}')
        if entry['mode'] == 'mirror' and entry['source_sha256'] != entry['target_sha256']:
            raise ValueError(f'Mirror hashes differ: {name}')
    # Never partially mutate when another file needs review.
    if errors:
        print('\n'.join(errors), file=sys.stderr)
        return 1
    for source, target in updates:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    print(f'Verified {len(tracked)} reviewed source files; restored {len(updates)} approved mirror files.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
