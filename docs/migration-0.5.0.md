# Migrating to version 0.5.0

Version 0.5.0 makes the `df12-skylos` verdict depend on code alone, stops both
gates from accepting settings that weakened them silently, and adds
`df12-skylos prune`. The Pylint messages are unchanged.

## Behaviour that can fail a passing gate

`df12-skylos check` no longer counts a method as used because a document
mentions it. Skylos used to read documentation from the whole checkout,
including ignored folders such as `.uv-cache`, so the same code could pass or
fail. A repository can see new findings when it upgrades. For each one, remove
the dead code, or record a documented exception if something outside the
scanned roots calls it. See
[Reproducible results](users-guide.md#reproducible-results).

`check` and `prune` no longer read `.coverage` or `.skylos_trace`. Skylos
counted a definition as used when either recorded its `def` line, which an
import alone does, so a local test run could hide dead code that continuous
integration reports. Remove what now shows, or record an exception.

## Settings that are now refused

Each of these makes the command exit `2` until the configuration is corrected.

- **Unanchored duplication keys.** A key in `[[tool.duplication_gate.allow]]`
  must start at a named file or directory. One whose first path segment is a
  wildcard, such as `**`, would excuse duplication across the whole tree, now
  and in future. `allow` also refuses a key that covers no family in the
  current report.
- **Skylos whitelist names without a reason.** Every entry in
  `tool.skylos.whitelist.names` needs a matching entry in
  `[tool.skylos.whitelist.documented]`. The documented entry is enough by
  itself, so the usual correction is to move the name there and say why it
  stays.

## Installing nose

- `df12-duplication install` keeps a binary that is already the pinned version,
  on any host. It replaces a wrong version only at its own default install
  location. A wrong version supplied from elsewhere, through `--binary` or
  `NOSE_BIN`, is left alone and the command fails.
- `NOSE_BIN` may be a bare command name, which is looked up on `PATH`.

## New command

`df12-skylos prune` lists the exceptions that no longer hide a finding, and
exits `1` when there are any. `df12-skylos prune --write` removes them. Run it
after `check` passes on the new version, and read the diff before committing
it. See [Stale exceptions](users-guide.md#stale-exceptions).

## Reused results

`df12-skylos check` no longer scans while nothing the scan reads has changed
since a clean scan. It prints that the stored result was reused. Force a scan
with `df12-skylos check --no-cache`. Continuous integration (any run with a
non-empty `CI`) always scans, so no workflow change is needed. Results are kept
in `$XDG_CACHE_HOME/df12-python-lints/skylos`, or under `~/.cache`.

## Behaviour to know about

- The Skylos scan runs under a fixed hash seed, so its result no longer varies
  between runs.
- Pylint reports each message once under `--jobs` above one, where it used to
  repeat it for each worker.
