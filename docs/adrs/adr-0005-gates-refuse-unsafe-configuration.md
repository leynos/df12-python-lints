# Architectural decision record (ADR) 005: The gates refuse unsafe configuration

## Status

Accepted, 2026-12-24. Broad or unexplained exceptions fail validation, and
`install` never replaces a detector it did not install. Amends
[ADR 002](adr-0002-df12-duplication-command.md) and
[ADR 003](adr-0003-df12-skylos-command.md).

## Date

2026-12-24.

## Context and problem statement

Both gates accepted configuration that weakened them without saying so:

- a duplication key such as `**` excused duplication across the whole tree, now
  and in future; and
- a Skylos whitelist name with no reason produced only a warning, which nobody
  reads in a passing gate.

`df12-duplication install` also required an approved archive for the host
before it looked for an existing binary, so a host with none could not supply
its own. It overwrote whatever `--binary` or `NOSE_BIN` named.

## Decision outcome

- An allow key must start at a named file or directory. A wildcard in its first
  path segment is an error, in the manifest and on the command line.
- An entry in `tool.skylos.whitelist.names` with no entry in
  `tool.skylos.whitelist.documented` is an error.
- `install` accepts an existing binary that reports the pinned version, on any
  host, without a download. The version must still have approved digests.
- `install` replaces a binary only at its own default location. One supplied
  through `--binary` or `NOSE_BIN` that reports another version, or cannot be
  run, is left alone and the command fails.

## Known risks and limitations

- A repository that relied on either kind of exception fails its gate when it
  upgrades, until it corrects the entry.
- A supplied binary is trusted on the version it reports. Its digest is not
  checked, because its archive is not available.
