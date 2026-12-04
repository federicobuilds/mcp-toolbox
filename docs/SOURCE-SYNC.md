# Reviewed source synchronization

The maintained local server directories are recorded per file in `source-sync.json`.
Pass their common parent explicitly; the tool does not inspect machine MCP config.
Only listed files are considered. Dependencies, caches, databases, sessions,
credentials, generated resumes and machine migration helpers are excluded. New
source files need explicit review and manifest entries.

```sh
python3 scripts/source-sync.py --check
python3 scripts/source-sync.py --source-root /absolute/path/to/MCP --check
python3 scripts/source-sync.py --source-root /absolute/path/to/MCP --write
```

CI checks repository bytes against the reviewed snapshot. It cannot see a local
runtime or certify live-source freshness. Run the second command locally before
publication. Changed upstream bytes fail closed and require review. There is no
automatic acceptance, broad directory copy, dependency installation or deletion.

`mirror` files have identical reviewed source and destination hashes. `--write`
can restore a missing mirror. To update an existing mirror after reviewing its
source diff, set `source_sha256` and `target_sha256` to the approved new hash and
`previous_target_sha256` to the current repository hash, then run `--write`.
Remove that previous hash after successful synchronization. Unknown repository
edits fail instead of being overwritten. Every file is checked before any write.

`reviewed-variant` files deliberately differ: portable paths, public replacements
for inherited implementations, packaging descriptions, or repository guidance.
Update these manually after comparing both versions, preserving licenses and
public/private boundaries, then update both hashes. `--write` never copies a
variant over the reviewed destination. A source hash is provenance, not approval
to publish the source. Never copy private variants into the public repository.

The initial inventory is scoped to the seven existing server families. Public
licenses and third-party notices remain authoritative. Historical private
`sources.json` commit IDs describe the original consolidation, not current HEADs.
