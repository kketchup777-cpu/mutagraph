# Archive desk: agent memory and tool permissions

Three fictional museum assistants share one read-only catalogue tool. Each tool scope names a collection, not a different tool. This is synthetic data; the fixture does not connect to a catalogue or grant any real permissions.

From the repository root, with Python 3.12 and `relate-db==1.5.0` installed:

```sh
export DO_NOT_TRACK=1 RELATE_TELEMETRY=off
out=$(mktemp -d)
python examples/agent_memory/build_store.py --store "$out/archive.rl" --spec "$out/replay.jsonl"
```

The builder loads `seed.cypher` into a new persistent `.rl` and copies the fixed `mutants.jsonl` to the replay path. Both paths must be unused. Use `examples/agent_memory/checks.json` as the starting suite. Rebuilding gives the same logical graph and byte-identical replay deck; the binary store is not a golden file.

## Reading the record

- An `Agent` **HOLDS** an `Approval` which **GRANTS_SCOPE** to a `ToolScope`. For a catalogue read, the approval must have started, the grant must not have expired, and no `Revocation` may have taken effect against that approval. These comparisons use the read date, not today's date. Folio's November 4 study-tray lookup was valid even though the loan was withdrawn on November 12.
- An agent **RECORDED** an `Episode` that **USED_SCOPE** and **CONSULTED** a `Source`. Each source is filed **IN_SCOPE** of its collection. A `Belief` is **DERIVED_FROM** an episode and **CITES** a source. Beliefs record confidence, assessment and expiry dates; citations carry a verification date and their own confidence. The old entrance route and loan inventory remain available for audit as archived beliefs.
- At the fixed recall date (December 1, 2026), three graph checks look for an unauthorized read, a published belief missing a corroborating episode/source path, or a published belief outside the recall window or confidence bounds. All three return no clean violations. Two naive checks return counts: four published beliefs and five grants including historical ones. This starting suite is not a complete access-control policy: for example, one good citation can mask a second, unsupported one.

## Replay deck

`am-001` through `am-056` are independent single corruptions, not a sequence of updates. They model lost records (10 edge deletions, 8 node deletions), wrong attachments (10 redirects), property drift (12 node and 8 edge edits), and 8 spurious links. For example, `am-028` backdates a withdrawal to *before* the archived lookup, `am-033` cuts off one of two lookups made on the same permit, and `am-044` adds an unrelated citation without removing the real one.

The last 12 are equivalent controls. Six add disconnected drafts under existing domain labels: a draft approval grants nothing, and a queued observation is not a tool call. Six change or add display-only metadata (`display_tag`, `notes`) on real connected records. They should not change a check result. The deck is authored alongside the archive scenario; no fixture or mutant is generated from synthesis output.
