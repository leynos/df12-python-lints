# Architectural decision record (ADR) 006: Reuse a clean Skylos verdict

## Status

Accepted, 2026-12-31. `df12-skylos check` reuses a clean verdict while nothing
the scan reads has changed. Amends [ADR 003](adr-0003-df12-skylos-command.md).

## Date

2026-12-31.

## Context and problem statement

A scan takes 6 to 16 seconds on the larger consumers, mostly on one core, and
`make lint` is run again and again on unchanged code. A wrong "clean" is far
worse than a slow scan, so a result may be reused only if every input that
could change it is known.

## What the scan reads

Skylos 4.33.2 was traced with `strace` on four consumers (lading, concordat,
episodic and df12-ansible), and its sources were read for inputs that none of
them happens to hold. Beyond the Python files under the roots, it reads:

- `pyproject.toml`, `.gitignore` and the file list that
  `git ls-files -co --exclude-standard` gives for the whole checkout;
- HTML, template, MDX and FXML files anywhere in that list;
- `.coverage`, `.skylos_trace` and `.skylos/config.yaml`, ignored or not;
- workspace manifests and `__init__.py` above the checkout; and
- the user's `.skylos/feedback.json`.

## Decision outcome

- The key is a SHA-256 of the content of every listed file, of every file under
  the roots (ignored ones included), of the files above, of the file list
  itself, of the scan's command line and hash seed, of the interpreter, of the
  names of the installed distributions with their versions, of this package's
  own sources (its version does not change from commit to commit), and of the
  parent directory names that Skylos treats specially. Times are never used.
- A scan runs, and nothing is stored, when an input cannot be pinned down: not
  the top of a Git checkout; a submodule or nested repository; a link to a
  directory outside the checkout; a `package.json`, `tsconfig.json`,
  `lerna.json`, `pnpm-workspace.yaml` or `rush.json` above the checkout, which
  can move the analysis root; any `SKYLOS_` environment variable; a
  `.skylos/config.yaml`; a `[tool.skylos]` key other than `gate`, `exclude`,
  `whitelist` or `dead_code`, or a whitelist table other than `documented` or
  `names` (`addopts` can widen the scan, and a temporary exception lapses by
  date); or any error while reading.
- With a non-empty `CI`, every check scans. No CI cache step is added.
- Only a clean verdict is stored, and only if the key is the same after the
  scan as before it. A scan that does not pass removes the entry for its key.
- The store is `$XDG_CACHE_HOME/df12-python-lints/skylos`, or under
  `~/.cache`, outside the checkout, so that checkouts with equal inputs share
  it. It keeps the 256 most recently used entries, writes each atomically, and
  treats an unreadable one as absent.
- `check --no-cache` scans. `allow`, `prune` and `validate-config` are
  unaffected: `prune` scans under temporary manifests and never consults the
  store.

Review added these rules:

- A scan runs when `HOME` is not absolute, because Skylos would find the home
  directory some other way, and when the store cannot be written, because an
  old marker could then not be removed.
- Each file above the checkout is keyed with how far above it lies, with the
  names of the unbroken chain of packages, and so are coverage and trace files
  there, which a workspace above can bring into the scan.
- When an entry-point rule selects by `path`, or an `exclude` entry holds a
  separator, the checkout's own path is keyed: Skylos matches the first against
  absolute paths and resolves the second against the scan root.
- `target` directories under a root are keyed. Skylos's optional native file
  discovery reads them.
- A scan that does not pass removes the entry for its key again when it ends,
  so that an overlapping scan of the same inputs cannot leave a pass behind.

## Known risks and limitations

- Any edit to a listed file, documentation included, causes a scan. That is
  slower than necessary, and safe.
- The list of what Skylos reads holds for the pinned release. Moving the pin
  means tracing it again.
- An input that changes and changes back during one scan is not detected.
- While the store cannot be written, nothing is reused, but a forced scan that
  fails cannot remove an older entry either; that entry can answer for the same
  inputs once the store can be written again.
- `.coverage` is an input that Git ignores and continuous integration does not
  have, so a local test run can change a local verdict. This record keys it and
  leaves the gate's behaviour alone.
