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
- [Skylos gate migration guide](skylos-gate-migration.md) explains how to move
  a Skylos Makefile target and its copied contract suites onto the installed
  `df12-skylos` command, with a deletion checklist.
- [ADR 001](adrs/adr-0001-conservative-dataclass-layout-analysis.md) records the
  conservative, cached layout analysis and supported Pylint range for R9111.

## Proposals and delivery

- [Python 3.15 lints RFC](rfcs/0001-python-315-lints.md) proposes baseline-aware
  import, sentinel, schema, and optional representation policies, including
  upstream ownership and migration limits.
- [Delivery roadmap](roadmap.md) translates the proposed Python 3.15 policy
  into GIST phases, workstreams, and review-sized tasks with success criteria.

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
