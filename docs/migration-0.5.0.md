# Migrating to version 0.5.0

Version 0.5.0 makes the `df12-skylos` verdict depend on code alone, and adds
`df12-skylos prune`. The Pylint messages are unchanged.

## Behaviour that can fail a passing gate

`df12-skylos check` no longer counts a method as used because a document
mentions it. Skylos used to read documentation from the whole checkout,
including ignored folders such as `.uv-cache`, so the same code could pass or
fail. A repository can see new findings when it upgrades. For each one, remove
the dead code, or record a documented exception if something outside the
scanned roots calls it. See
[Reproducible results](users-guide.md#reproducible-results).

## New command

`df12-skylos prune` lists the exceptions that no longer hide a finding, and
exits `1` when there are any. `df12-skylos prune --write` removes them. Run it
after `check` passes on the new version, and read the diff before committing
it. See [Stale exceptions](users-guide.md#stale-exceptions).

## Behaviour to know about

- The Skylos scan runs under a fixed hash seed, so its result no longer varies
  between runs.
- Pylint reports each message once under `--jobs` above one, where it used to
  repeat it for each worker.
