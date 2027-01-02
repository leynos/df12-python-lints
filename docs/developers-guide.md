# Developer guide

This guide explains the contributor workflow for the generated project.

## Plugin architecture

Pylint discovers the plugin through `register()` in
`df12_python_lints/__init__.py`, the entry point pylint calls when
`load-plugins` names the package. It instantiates and registers the ten
checkers, each defined in its own module: `MatchDispatchChecker`,
`AssertMessageChecker`, `ConstantChainChecker`, `TrivialWrapperChecker`,
`ReexportAssignmentChecker`, `SuppressionCommentChecker`,
`SnapshotAssertionChecker`, `DataclassSlotsChecker`, `TypeAliasChecker`, and
`FutureAnnotationsChecker`. Between them, they expose thirteen messages. The
`register()` function is idempotent per linter and exact checker class. Pylint
invokes it again in each worker under `--jobs` above one, reloading dynamic
plugins with `force=True` on the unpickled linter. Registration therefore skips
checker classes already present without sharing state across independent
linters.

The last two are gated on pylint's `py-version` option: the type-alias check
needs a 3.12+ baseline (PEP 695) and the future-annotations check a 3.14+
baseline (PEP 749 deferred evaluation), so the end-to-end shim tests pass
`--py-version=3.14` explicitly — the shim runs under PyPy, whose interpreter
version would otherwise gate both checks off.

Reusable or substantial checker analysis lives in private helper modules:

- `_chains.py` holds the traversal used by the dispatch-oriented checkers to
  walk a head `if` statement and its `elif` chain. Its pure selection kernels
  (`repeated_subject`, `narrowing_prefix`) carry PEP 316 `pre:`/`post:`
  contracts so CrossHair can model-check them symbolically, separate from the
  astroid-bound checker classes that consume them.
- `_expressions.py` holds the attribute-chain and name-binding helpers — for
  example resolving the base `Name` of a pure `name.attr.deeper` chain — used
  by the wrapper and re-export checkers.
- `_dataclass_decorators.py` resolves `dataclasses.dataclass` and related
  decorators from active lexical import bindings. It deliberately avoids
  qualified-name spelling alone, inference that imports the linted program, and
  ambiguous lookup chains. This strict resolver is intentionally distinct from
  the type-alias checker's import recognition: a dataclass decorator is valid
  only when one unambiguous active binding proves its identity, while the
  type-alias checker conservatively classifies a name when its lookup chain
  contains a supported import. Keep the shared primitives policy-neutral if
  these implementations are consolidated; do not weaken either checker's
  ambiguity contract merely to remove similar traversal code.
- `_dataclass_state.py` distinguishes runtime `__slots__` assignments and real
  dataclass fields from class-only names. It is the shared source-state
  boundary for slot-layout and direct-method mutation analysis; keep
  inheritance and replacement-class decisions out of this module.
- `_dataclass_inference.py` resolves Astroid base candidates to unambiguous
  class definitions and defines the ordered layout classification used by
  inherited-layout and replacement-class hazard analysis.
- `_dataclass_analysis.py` classifies direct-method state evidence,
  replacement-class hazards, and inherited layouts for `DataclassSlotsChecker`.
  A `LayoutAnalyzer` is created once per module. It caches eligibility and
  per-class inherited layouts, and performs a reverse inheritance pass before
  class visits, so local dataclass bases later combined through multiple
  inheritance are suppressed before either base can report. The provisional
  caches are cleared after that reverse pass so final decisions include every
  discovered conflict.

The runtime dependency is bounded to `pylint>=3.3,<5`. Dataclass base inference
uses Astroid's private `Instance._proxied` bridge because no public API exposes
the underlying `ClassDef`; a new Pylint major version therefore requires the
focused inference and inherited-layout tests to be revalidated before widening
the range. [ADR 001](adrs/adr-0001-conservative-dataclass-layout-analysis.md)
records the conservative analysis, caching, and compatibility decision.

The dataclass-slots decorator pass preserves source order. Decorators below
`dataclass` run first and suppress the check unless they are a proven
identity-preserving marker; decorators above it see the replacement class and
do not suppress. Direct-method analysis uses each method's first instance
parameter and ignores static methods. Open-state checks do not enter nested
executable scopes. Replacement-class checks scan nested executable scopes but
stop at nested `ClassDef` bodies: nested helper classes own their class cells,
so a helper's zero-argument `super()` is not an outer dataclass hazard.
Inference ambiguity is a reason to stay silent.

Inherited-layout analysis is transitive, including through a local dataclass
that already requests generated slots. `object` and proven empty-slot marker
bases are neutral; a single non-empty slotted lineage is safe; unslotted,
unknown, variable-length, or conflicting lineages suppress. Reverse analysis
suppresses local dataclass bases only when a direct multiple-inheritance shape
would combine more than one prospectively non-empty slot lineage. A local
dataclass that is itself eligible for R9111 is treated as prospectively
slotted, allowing a safe single-inheritance chain to report every missing
declaration in one run. The checker never imports or executes the linted
program and never mutates its AST.

`SuppressionCommentChecker` is token-based rather than AST-based: it inspects
comment tokens to find suppression pragmas and the explanations that may
accompany them, because a bare pragma carries no node in the abstract syntax
tree to attach a check to.

Its Ruff grammar follows Ruff 0.16.0:

- Bare `noqa` is case-insensitive, including when it follows code on the same
  line. The file-level `ruff: noqa` and `flake8: noqa` aliases are
  case-sensitive and must occupy standalone comments; they accept blanket
  suppression or rule-code lists.
- `ruff: ignore[...]`, `ruff: file-ignore[...]`, and `ruff: disable[...]`
  accept rule codes or preview rule names. Whitespace around the colon, before
  the opening bracket, and around comma separators is permitted, as is a
  trailing comma. Ruff keywords are case-sensitive; `file-ignore`, `disable`,
  and `enable` are recognized only in standalone comments, while `ignore` may
  follow code on the same line.
- `ruff: enable[...]` is a range terminator, not a suppression opener. It
  emits no C9106 diagnostic and is classified as a directive rather than
  explanatory prose.

A suppression opener is explained by non-directive prose in the same comment
segment, prose after a second `#`, or a standalone prose comment immediately
above it. Another pragma on the preceding line never explains it. This includes
`ruff: enable[...]`: the terminator is neutral, so it neither requires an
explanation nor supplies one for the next suppression.

The `ambrleaks` subpackage is a separate, standalone scanner exposed as its own
console script, split into four modules: `rules.py` pairs each detection
pattern with an optional entropy floor and allowlists, `scanner.py` walks
`.ambr` files line by line and attributes findings to their `# name:` test
block, `config.py` holds the `Config` model and its parser, and `cli.py`
provides the command-line entry point. Each module keeps a pure core behind a
thin filesystem boundary, so the reusable logic reads no files and never
consults the working directory: `scanner.py` pairs the pure `scan_text` with the
`scan_file` boundary, `config.py` pairs the pure `parse_config` with the
`read_config` boundary, and `cli.py` pairs `apply_baseline` with
`read_baseline`. Both scanner entry points take an explicit `base_dir`; the CLI
resolves it from the working directory once, at its own boundary, and injects
it into scanning, so path canonicalization stays deterministic. Suppression
lives in external configuration and baseline files rather than inline markers
because syrupy rewrites `.ambr` files wholesale on `--snapshot-update` and
would destroy any annotation.

### Observability

`ambrleaks` emits standard-library structured logs at its operational
boundaries — configuration load, scan (with a finding count), baseline
suppression (with a hit count), and scan failure — through the `ambrleaks`
logger. It follows the library convention of attaching a `NullHandler`, so the
logs are silent by default and never pollute the finding output; `-v` /
`--verbose` attaches a stderr handler at `INFO`, and an embedding process can
configure the `ambrleaks` logger to route the records anywhere. This keeps the
default run's user-facing contract unchanged: an exit status (`0` clean, `1`
findings remain, `2` a configuration, I/O, or decode error), one line per
finding on stdout (each tagged with its rule id), a finding-count summary and
any `ambrleaks: error:` message on stderr.

The tool deliberately stops there — no metrics backend, tracing, or alerting.
It is a synchronous, single-shot lint-style CLI (the class of `ruff`, `pylint`,
or `grep`) with no long-running process, network calls, or shared mutable state
to instrument; the boundary logs carry the bounded counts (findings, baseline
hits, failures) that a metrics layer would otherwise expose, and the invoking
shell or CI job captures the status and output. If `ambrleaks` ever grows a
long-running or service mode, revisit whether a metrics or tracing stack is
then warranted.

### Performance

The scan streams end to end and holds no whole-result collection in memory.
`discover` yields `.ambr` paths straight from the recursive walk (no sort, so
they arrive in filesystem order), and `_collect_findings` scans one file at a
time and applies the allowlist inline, so a file's findings surface before the
next file is read. Every mode consumes that stream incrementally:
`--write-baseline` (`write_baseline`) appends one JSON fingerprint entry per
finding as it arrives — building the array in a same-directory temporary file
that is atomically moved into place — and `--baseline` streams the findings
through `apply_baseline`, a generator that consumes one baselined occurrence
per matching fingerprint and yields the survivors immediately. Scanned and
suppressed counts are tallied incrementally for logging, never by materializing
or re-scanning. Baseline entries therefore follow discovery order rather than a
sorted order; occurrence semantics (a fingerprint recorded *n* times suppresses
the first *n* matches) are unchanged.

## The duplication command

`df12_python_lints/duplication/` implements `df12-duplication`. It is imported
by nothing else in the package, so the Pylint plugin and `ambrleaks` load none
of it.

| Module                        | Responsibility                                                                                                                                                                                    |
| ----------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `cli.py`                      | argparse surface and the explicit context construction                                                                                                                                            |
| `context.py`                  | `RunContext`: repository, binary override and timeout. A bare `NOSE_BIN` is looked up on `PATH`, else in the repository (the subprocess boundary and repository resolution live in `_runtime.py`) |
| `settings.py`                 | `[tool.nose]` validation                                                                                                                                                                          |
| `detector.py`                 | binary resolution, argument vector, containment arguments and report adaptation; writes nothing                                                                                                   |
| `schema.py`                   | the consumed report fields and findings                                                                                                                                                           |
| `policy.py`                   | the pure domain: allow keys (whose first path segment may not be a wildcard), whole-family matching, partition of findings                                                                        |
| `allowlist.py`                | reading `[[tool.duplication_gate.allow]]` and recording entries                                                                                                                                   |
| `release.py`, `releases.json` | digest table, URL trust and archive verification                                                                                                                                                  |
| `install.py`                  | explicit, digest-verified, binary-only provisioning: refuse an unapproved pin, reuse a binary that reports it, refuse a supplied one that does not, else download                                 |
| `commands.py`                 | `check`, `allow` and `install`, the exit statuses and the neutral native-configuration files                                                                                                      |

Shared primitives live beside the package root so the Skylos command can reuse
them: `_manifest.py` (the comment-preserving edit transaction and its single
lock protocol: an advisory `flock` on a stable `.<name>.df12.lock` sidecar of
the resolved manifest, held across read, validation, edit and atomic
replacement), `_atomic.py`, `_validate.py`, `_errors.py`, `_log.py` (structured
boundary logging, silent unless `--verbose`) and `_pathglob.py`. The design
decisions are recorded in [ADR 002](adrs/adr-0002-df12-duplication-command.md).

`_pathglob.py` supplies `PurePosixPath.full_match` on Python 3.12 by porting
CPython's `glob.translate` and `fnmatch` translation. On 3.13 and later it
delegates to the interpreter, so exception scope is the interpreter's own.
`tests/data/full_match_corpus.json` pins 3.14 answers for 4000 cases and a
Hypothesis differential test compares the port with the native method.
Regenerate the corpus with `tests/data/generate_full_match_corpus.py` on 3.13+.

The tests are layered: hermetic unit tests with a scripted subprocess boundary,
a handful of bounded tests against the real pinned binary (skipped unless
`NOSE_BIN` or `.tools/nose/nose` reports the pinned version; CI installs it with
`df12-duplication install`), and non-editable wheel installations for Python
3.12 and 3.14.

### Provenance

The implementation starts from the merged Episodic gate (`leynos/episodic` PR
276, merge commit `d9e5ac0d254f375e2986f52d91a3b88c117c833b`; ISC licence, same
copyright holder). It incorporates reviewed corrections from two unmerged
ports: Cuprum PR 510 (head `3b00cf719d64a1c11330d90755530739df86b347`:
empty-scan rejection through the detector's warning, repository-relative binary
resolution, and the unmatched-entry diagnostics) and Falcon Pachinko PR 225
(head `996b0f0d42c1f17493c9d39abcf2d5a69c074763`: explicit runtime contexts and
the checksummed official-release installer). Deliberately discarded: the
cyclopts front end and PEP 723 scripts, the `scripts` namespace imports, the
cargo-binstall provisioning, the donors' own file-walking source preflight
(`pathspec`), the per-file atomic-write module in favour of one shared helper,
and the duplication-specific lock.

## The Skylos command

`df12_python_lints/skylos/` implements `df12-skylos`. Skylos itself stays the
authority; the package validates, invokes and adapts.

| Module           | Responsibility                                                                                             |
| ---------------- | ---------------------------------------------------------------------------------------------------------- |
| `cli.py`         | argparse surface and the explicit context construction                                                     |
| `context.py`     | `SkylosContext`: repository, environment, probe, subprocess boundary                                       |
| `settings.py`    | the wrapper table `[tool.df12_skylos]` (roots and minimum interpreter)                                     |
| `config.py`      | fail-closed validation of the consumed `[tool.skylos]` schema; a whitelist name with no reason is an error |
| `backend.py`     | the pin, runtime verification, the scan argument vector and outcome mapping                                |
| `allow.py`       | documented-whitelist authoring through the shared manifest transaction                                     |
| `prune.py`       | which exempted names hide nothing, decided by comparing scans                                              |
| `report.py`      | parsing of the native JSON report into the names it lists                                                  |
| `trial.py`       | a scan of the tree under a temporary manifest                                                              |
| `removal.py`     | comment-preserving removal of exempted names from the manifest                                             |
| `scan_inputs.py` | the digest of everything the scan reads, and when there cannot be one                                      |
| `scan_files.py`  | the checkout's files as that digest takes them                                                             |
| `reuse.py`       | the store of clean verdicts                                                                                |
| `commands.py`    | `check`, `validate-config`, `allow` and `prune`, and the exit statuses                                     |

The design decisions are recorded in
[ADR 003](adrs/adr-0003-df12-skylos-command.md).

It reuses `_manifest.py` (the one lock protocol, shared with
`df12-duplication`), `_runtime.py` (the subprocess boundary and repository
resolution), `_validate.py` and `_errors.py`.

The scan runs `skylos.cli:main` in a child of `sys.executable`, because Skylos
has no `__main__`. The child therefore uses the same interpreter as the parent,
which is what the minimum-interpreter check verifies. The argument vector, in
the pinned release's order, is:

```text
--config-file <pyproject> <root>... --category dead_code --gate
--format concise --no-upload --no-provenance --no-grep-verify
```

That is the gate, and the default of `build_command`. With `report=True` the
gate flags are replaced by `--format json`, so the scan exits `0` with findings
and lists them on standard output.

`prune` compares such reports:

1. `prune.collect` lists the exempted names. A rule that selects only by
   decorator, base class or parent names nothing, and is reported as not judged.
2. `prune.find_stale` requires a clean scan first, removes every name to find
   the candidates, then restores any candidate that matches a finding and
   repeats until the scan is clean. It takes the scan as an argument and does
   no input or output itself.
3. `trial.scan_without` supplies that scan, under a temporary manifest outside
   the repository.
4. With `--write`, the removal runs inside the shared manifest transaction and
   is refused if the manifest is no longer the one that was judged.
   `removal.remove` then checks that the document really lost the names.

A failing gate, a changed manifest or a removal that did not take effect raises
`ToolConfigError`; a scan or report that cannot be trusted raises
`ToolExecutionError`. All of them exit `2` and leave the manifest as it was.

The child replaces `skylos.deadcode.liveness._read_public_docs` before it
starts Skylos. That function reads up to 2 MB of documentation from the whole
repository, in directory order, and Skylos then counts any public method it
names as used. There is no option to turn off that part alone. A native test
fails if a new Skylos release renames the function.

The child also replaces `ImplicitRefTracker.load_coverage` and `load_trace`, so
that `.coverage` and `.skylos_trace` are not counted as evidence of use
([ADR 004](adrs/adr-0004-documentation-is-not-evidence-of-use.md#amendments)).
`tests/test_skylos_evidence.py` runs the real Skylos and fails if either file
hides dead code again.

Native authoring is not reused: `skylos whitelist` edits with regular
expressions and takes no lock.

Skylos 4.33.2 facts the adapter depends on (re-verify when the pin changes):
the whitelist matches the simple name with `fnmatch`; a configuration without
`strict = true` exits `0` with findings; a configuration without
`[tool.skylos]` or an unreadable file exits `2`; source that cannot be parsed
exits `2` with `SKY-ANALYSIS-INCOMPLETE`; and a root with no Python files logs
`No Python files found in <root>` and exits `0`. Both the CLI `--exclude` and
the native `exclude` setting prune a named folder.

`check` reuses a clean verdict
([ADR 006](adrs/adr-0006-reuse-a-clean-skylos-verdict.md)).
`scan_inputs.digest` holds the list of what the scan reads. When the pin moves,
trace a scan again (`strace -f -e trace=%file,getdents64`) on a consumer and
read the release for new optional inputs before trusting the list. A new input
goes into the digest, or makes it raise `NotReusable`; `reuse.locate` turns
every exception into "scan as usual". `SkylosContext.git_runner` and
`SkylosContext.runtime` supply the file list and the interpreter facts of the
key, so that a test can substitute them.

The tests mirror the duplication layers: hermetic unit tests with a scripted
subprocess boundary and probe; bounded tests against the real pinned Skylos
(skipped unless the `skylos` extra is installed, which the CI matrix does),
including an offline run in an empty network namespace; and non-editable wheel
installations for Python 3.12 and 3.14, with and without the extra.

### Skylos provenance

The behaviour and tests come from the production dead-code invocation in the
Episodic Makefile and ADR-016, and from `syrupy-mdast` (`f9bd75b`) and `lading`
(`efbafb1`): the strict-gate, reason and typed entry-point contracts, and the
whitelist boundary tests (missing and whitespace-only values, shell-sensitive
arguments, non-mutation on invalid input). Deliberately discarded: the Makefile
shell transport and its quoting property suite, the literal recipe and variable
assertions, the generic Makeutil/PyYAML workflow helpers (including their
per-lookup Makefile reparse), per-consumer symbol inventories, and the
`.skylos-whitelist.lock` that did not coordinate with the duplication lock.

## Local workflow

The public entrypoint for formatting, linting, typechecking, tests, and
spelling is `make all`. Narrower Make targets may be invoked when investigating
a specific failure, and changes should be reconciled with the aggregate gate
before being considered complete.

`make lint` runs `make interrogate`, Ruff and Pylint. The `interrogate` target
requires 100% docstring coverage across `$(INTERROGATE_TARGETS)`, which is
`$(PYTHON_TARGETS)` and `scripts`. `scripts/uv_gate.py` is the vendored
shared-actions helper; it is not edited here, and it ships with complete
docstrings. The target prints every definition it scans and also fails on any
`MISSED` row, because interrogate rounds its percentage to one decimal and so
can pass a lone gap in a sufficiently large codebase. Interrogate 1.7.0 skips a
path whose first component below a target begins with `.tox`, `.venv`, `venv`,
`.git` or `.hg`; `tests/test_interrogate_gate.py` fails if a tracked Python
file sits at such a name, or in a directory of that name, directly under a
target, and asserts the rest of the wiring.

Run `make audit` as the dependency vulnerability gate. It runs `pip-audit` for
Python dependencies, and Rust-enabled projects also run `cargo audit` from the
`rust_extension` crate directory.

## Detector benchmarks

`benchmarks/dead_code` and `benchmarks/duplication` hold the labelled corpora,
oracle expectations, result normalizers and retained evidence behind the choice
of Skylos for `df12-skylos` and nose for `df12-duplication`. They are
development-only: the wheel ships `df12_python_lints` alone, and no consumer
repository keeps detector benchmarking code. Each directory's `README.md`
explains its corpus, the commands that produced the retained results, and why
the normalizers are specific to the released report schemas they cover.

The tests in `tests/test_dead_code_benchmark*.py` and
`tests/test_duplication_benchmark*.py` exercise the normalizers and scorers
against synthetic reports; they never run a detector. `pythonpath = ["."]` in
`pyproject.toml` lets them import the `benchmarks` package from the repository
root. The corpora hold intentional dead and duplicated code as ground truth, so
Pylint ignores `benchmarks/*/corpus` and each corpus module carries its own
file-level Ruff suppression. Do not edit a corpus file or relabel an
expectation to make a detector pass: the expectations pin source locations.

## Automation scripts

The [Scripting standards](scripting-standards.md) document provides guidance
for adding or updating helper scripts. New and updated scripts are expected to
use `Cyclopts` for command-line interfaces, `cuprum` for typed and
catalogue-bound external command execution, `pathlib` for filesystem paths, and
`cmd-mox` for tests that mock external executables.

Script changes should update the scripting guide when they introduce a new
convention, command catalogue, testing pattern, or operational expectation that
future contributors need to follow.

## GitHub Actions

The generated repository includes GitHub Actions workflows and local composite
actions under `.github/`.

- `.github/workflows/ci.yml` runs on pushes to `main` and on pull requests. It
  sets up Python 3.13, installs `uv`, validates the generated `Makefile` with
  `mbake`, runs `make build`, `make check-fmt`, `make lint` (the `interrogate`
  target over `$(INTERROGATE_TARGETS)` + Ruff + Pylint), `make typecheck`,
  `make spelling`, and `make audit` except for Dependabot pull requests via
  `if: github.actor != 'dependabot[bot]'`, then delegates coverage generation
  to the shared coverage action. When the Rust extension is enabled, it also
  sets up Rust, installs Rust lint and test tools, and passes
  `rust_extension/Cargo.toml` to coverage.
- Both coverage steps, in `ci.yml` and in `coverage-main.yml`, set
  `UV_PYTHON` to the version their job's `setup-python` step installs. The
  shared coverage action creates its venv with a bare `uv venv`, which would
  otherwise take whatever interpreter the latest uv discovers first, so pull
  requests and main could measure on different Pythons and the ratchet would
  compare unlike figures. `tests/test_coverage_interpreter.py` holds the two
  lanes to one pinned interpreter; it reads the workflows with PyYAML, which is
  a locked dev dependency for that reason.
- `.github/workflows/audit.yml` runs `make audit` against the default branch
  weekly as the compensating control for the Dependabot CI bypass.
- `.github/workflows/act-validation.yml` runs rendered workflow validation in a
  separate workflow. It installs `act`, checks Docker availability, and runs
  `make test WITH_ACT=1` outside the coverage path.
- `.github/workflows/release.yml` publishes wheels when a `v*.*.*` tag is
  pushed. It builds a pure Python wheel, creates a GitHub release with
  generated release notes, downloads wheel artefacts, and uploads them to the
  tag release.
- `.github/workflows/build-wheels.yml` is a reusable workflow for extension
  builds. It accepts a Python version and builds wheels across Linux, Windows,
  and macOS architectures via `.github/actions/build-wheels`.
- `.github/workflows/coverage-main.yml` is the one CodeScene publisher; see
  "CodeScene coverage publication" below.
- `.github/actions/build-wheels` wraps `cibuildwheel` with `uvx` and uploads
  architecture-specific wheel artefacts.
- `.github/actions/pure-python-wheel` builds a pure Python wheel with
  `uv build --wheel` and uploads the resulting artefact.
- `.github/dependabot.yml` enables dependency update pull requests for GitHub
  Actions and Python packages. Rust-enabled projects also receive Cargo updates.

The `CS_ACCESS_TOKEN` secret belongs in the `codescene` environment, whose
deployment policy admits `main` alone. Without it the publisher skips the
upload, writes a warning and still succeeds. If a repository- or
organization-level `CS_ACCESS_TOKEN` also exists, move it into the environment
and delete the broader copy: GitHub makes broader secrets available to
workflows outside the environment, and the publisher falls back to them when
the environment has none.

## Shared spelling configuration

Run `make spelling` to enforce en-GB-oxendict spelling. The gate regenerates
`typos.toml` on every run from the live shared dictionary in
`leynos/agent-helper-scripts` and the `typos.local.toml` overlay, so a word
added to the shared dictionary needs no change here. Because the dictionary is
live, `typos.toml` is never drift checked in continuous integration. Add only
narrow project-specific terms and exclusions to `typos.local.toml`; never edit
generated `typos.toml` by hand.

`TYPOS_CONFIG_BUILDER_VERSION` in the `Makefile` pins the
`typos-config-builder` release the gate runs (currently `v0.1.3`). Raise it
together with the regenerated `typos.toml`, never on its own. The builder
requires Python 3.14 or newer, so the target passes `--python 3.14` and `uv`
fetches that interpreter when the host lacks one; this is separate from the
Python 3.13 environment the CI job sets up for the repository's own tooling.

## Verification tiers

The test suite is layered, so each verification tier runs at the right cadence:

- **Example tests** (`make test`) run the pytest suites, including the
  Hypothesis property tests in `tests/test_properties.py`. The properties cover
  the checkers' decision kernels across whole input families — chain lengths,
  guard-run lengths, literal nesting, and generated pragma comments — and any
  shrunk counterexample should be promoted to a named regression test beside
  the checker's example suite.
- **Symbolic model checks** (`make crosshair`) run CrossHair over the
  pure selection kernels in `df12_python_lints/_chains.py`, which carry PEP 316
  contracts (`pre:`/`post:` docstring clauses). The `pre:` clauses deliberately
  bound the symbolic domain — short chains drawn from a two-symbol alphabet —
  so the search can *confirm* every `post:` clause over all paths rather than
  merely exhaust its budget. `tests/test_crosshair.py` requires those four
  confirmations (one in `repeated_subject`, three in `narrowing_prefix`) and
  treats a "Not confirmed" verdict as a failure; the bounds scope the proof
  only, while the Hypothesis tier covers the unbounded runtime domain. The gate
  is opt-in; run it on changes to the kernels rather than on every push.
- **End-to-end PyPy tests** (part of `make test`, `tests/test_e2e_pypy.py`)
  lint fixture modules with the pinned Pylint on managed PyPy and the plugin
  loaded, proving every checker fires — and stays silent on clean code — under
  the same PyPy-backed Pylint that the project's own lint gate uses.
  `PYLINT_PYTHON` and `PYLINT_VERSION` are read from the Makefile so the two
  cannot drift apart.

## Markdown formatting

Markdown follows the estate's `markdown-formatting-baseline` rule.

- `make fmt` rewrites Markdown with
  `mdtablefix --in-place --git --include-untracked --wrap --renumber --breaks
  --ellipsis --fences`,
  then runs `markdownlint-cli2 --fix "**/*.md"`.
- `make check-fmt` runs the same mdtablefix command with `--check` in place of
  `--in-place`, and fails when any file would change.
- `--git --include-untracked` selects the Markdown files Git tracks plus the
  untracked files Git does not ignore, so a new document is checked before it
  is staged.
- `.markdownlint-cli2.jsonc` carries the canonical markdownlint configuration.
  Keep its `config` entries and `ignores` globs; add repository-specific rules
  or globs beside them.
- CI installs mdtablefix 0.6.1 with the shared `install-mdtablefix` action
  before `make check-fmt`, and lints Markdown with
  `DavidAnson/markdownlint-cli2-action` over `**/*.md`.

Install mdtablefix 0.6.1 or later locally with
`cargo binstall --no-confirm mdtablefix@0.6.1`, or
`cargo install --locked mdtablefix@0.6.1`. Install markdownlint-cli2 with
`bun add --global markdownlint-cli2` or
`npm install --global markdownlint-cli2`.

## Running uv through the helper

Every `uv` call in the Makefile goes through `scripts/uv_gate.py`, a copy of
the helper in
[shared-actions](https://github.com/leynos/shared-actions/tree/main/uv_gate),
with one exception: the spelling baseline requires typos-config-builder at a
release tag to be called directly, so that call does not use the helper. It
cleans the environment, uses the global uv cache, runs offline first, and goes
online at most once, only when uv proves a cache entry, a managed Python or a
Git source is missing. The copy is vendored byte for byte and is never edited
in place: the concordat `uv-gate-baseline` rule audits its digest, so the
repository's file-length and scripting-stack conventions do not apply to it,
and Ruff excludes it. `make prepare` installs the locked environment, and every
gate that runs the project depends on it. A caller's `UV=/path/to/uv` is
honoured by putting that uv's directory on `PATH`, so the executable must be
named `uv`. A Git-sourced tool that is not cached yet needs uv 0.11.28 or
newer; with an older uv, running the tool once with `uvx` warms the cache.
`uv.lock` changes only through a manual `uv lock`; the gates never change it.

## CodeScene coverage publication

Main owns CodeScene (CV-005). Nothing a pull request can start talks to
CodeScene or holds its credential.

- **Pull requests** (`.github/workflows/ci.yml`) run the tests, then measure
  coverage and ratchet it with the shared `generate-coverage` action over
  `./df12_python_lints`. The report is not uploaded anywhere.
- **Main** (`.github/workflows/coverage-main.yml`) is the one publisher. It
  runs on each push to `main` and on manual dispatch (which must target `main`:
  the `codescene` environment, whose deployment policy admits `main` alone,
  refuses a dispatch from any other branch before the job runs). It generates
  the same coverage, writes the ratchet baseline that pull requests compare
  against, and uploads through the shared `upload-codescene-coverage` action.
  With no `CS_ACCESS_TOKEN` in the environment, the upload step is skipped and
  a separate step writes a warning, so the run still succeeds and the publisher
  works before a CodeScene project exists.
- **Known exception.** Merges made with `GITHUB_TOKEN`, such as Dependabot
  automerge, fire no push event, so they reach the publisher only through a
  later push or a manual dispatch. A manual dispatch uploads coverage but does
  not save the ratchet baseline, which the shared action writes only on a push
  to `main`; pull requests keep comparing against the older baseline until a
  later push advances it.

The `generate-coverage` selection in both workflows must match field for field
(`python-source`, format and interpreter), and `.github/cv005.toml` repeats the
`python-source`.

### The CV-005 contract check

`make test-workflow-contracts` runs the shared `cv005-contracts` checker
against this repository's workflows. `make all` includes it, and CI runs it.
The checker is fetched from the `leynos/shared-actions` commit named by
`CV005_CONTRACTS_REF` in the `Makefile`, so the first run needs network access.
Always pin a full 40-character commit: a fix to the contract arrives as a pin
bump, never as a local copy of the rules. The command exits 0 when every clause
holds, 1 with one `clause: message` line per violation, and 2 when the tree or
the configuration cannot be read.

## YAML lint

`make lint` runs `make yamllint` and `make actionlint` as prerequisites.
`make yamllint` runs `yamllint --strict` over every tracked `.yml` and `.yaml`
file, reading `.yamllint.yml`, which extends the estate base
`.yamllint-estate.yml` (a verbatim copy of the estate canon; do not edit it).
The base ignores Helm chart templates (`**/charts/**/templates/`), so a tracked
file there is passed to yamllint but not checked, and a local `ignore` in
`.yamllint.yml` replaces that entry rather than adding to it. Run it from the
repository root, because yamllint resolves `extends` against the current
directory. `make actionlint` checks the GitHub Actions workflows, accepting the
runner labels in `.github/actionlint.yaml`, and runs ShellCheck over their Bash
and `sh` `run:` scripts when it is on `PATH` (it skips PowerShell steps).

Install the tools locally at the versions CI uses:
`uv tool install yamllint==1.38.0`, and the `actionlint` 1.7.12 and
`shellcheck` 0.11.0 release binaries (a package manager's builds can differ and
change what the lint reports). CI installs the same pinned versions with the
`install-yaml-lint` action of `leynos/shared-actions` before it runs
`make lint`. The `YAMLLINT` and `ACTIONLINT` variables name the commands when
they are not on `PATH`.

## Mutation testing

`.github/workflows/mutation-testing.yml` runs mutmut daily over what changed,
and over everything when started by hand, through the shared `shared-actions`
workflow. It is informational: a surviving mutant points at a test gap and
blocks nothing.
