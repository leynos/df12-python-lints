# Documentation contents

[Documentation contents](contents.md) is the index for df12-python-lints's
documentation set.

## Project guides

- [User guide](users-guide.md) explains how to use the generated project and
  its public build and test commands.
- [Developer guide](developers-guide.md) explains the plugin architecture and
  contributor workflow, and points maintainers to script automation standards.
- [Documentation style guide](documentation-style-guide.md) defines the
  spelling, structure, Markdown, Architecture Decision Record (ADR), Request
  for Comments (RFC), and roadmap conventions used by this documentation set.
- [Version 0.2.0 migration guide](migration-0.2.0.md) explains the new
  dataclass-slots rule, the reassigned message identifiers, and the required
  pylint configuration changes.
- [Version 0.5.0 migration guide](migration-0.5.0.md) lists the settings that
  are now refused, why `df12-skylos check` can report new findings, the changes
  to installing nose, and the new `prune` command.
- [Version 0.4.0 migration guide](migration-0.4.0.md) lists the two new console
  commands, the optional extras and the behaviour to know about.
- [Version 0.3.0 migration guide](migration-0.3.0.md) explains the expanded
  Ruff suppression grammar, explanation requirements, and neutral range
  terminators.
- [Duplication gate migration guide](duplication-gate-migration.md) explains
  how to move a vendored nose gate onto the installed `df12-duplication`
  command, with the command mapping and a deletion checklist.
- [ADR 002](adrs/adr-0002-df12-duplication-command.md) records the boundaries,
  shared primitives, locking, installer verification and Python 3.12 decisions
  of the `df12-duplication` command.
- [ADR 003](adrs/adr-0003-df12-skylos-command.md) records the adapter,
  isolation, configuration split, pin and authoring decisions of the
  `df12-skylos` command.
- [ADR 004](adrs/adr-0004-documentation-is-not-evidence-of-use.md) records why
  the Skylos scan reads no documentation.
- [ADR 005](adrs/adr-0005-gates-refuse-unsafe-configuration.md) records which
  exceptions both gates refuse, and which nose binaries `install` may replace.
- [ADR 006](adrs/adr-0006-reuse-a-clean-skylos-verdict.md) records when
  `df12-skylos check` reuses a clean result, and what the scan reads.
- [Skylos gate migration guide](skylos-gate-migration.md) explains how to move
  a Skylos Makefile target and its copied contract suites onto the installed
  `df12-skylos` command, with a deletion checklist.
- [ADR 001](adrs/adr-0001-conservative-dataclass-layout-analysis.md) records the
  conservative, cached layout analysis and supported Pylint range for R9111.

## Engineering practice

- [Complexity antipatterns and refactoring strategies](complexity-antipatterns-and-refactoring-strategies.md)
  explains cognitive complexity, the bumpy-road antipattern, and refactoring
  approaches for maintainable code.
- [Local validation of GitHub Actions with act and pytest](local-validation-of-github-actions-with-act-and-pytest.md)
  explains how to validate workflow behaviour locally before relying on remote
  Continuous Integration (CI) runs.
- [Detector benchmarks](developers-guide.md#detector-benchmarks) describes the
  development-only corpora and retained evidence behind the Skylos and nose
  choices, moved here from the Episodic repository.
- [Scripting standards](scripting-standards.md) explains the preferred Python
  scripting stack, command execution patterns, and test expectations for helper
  scripts.
