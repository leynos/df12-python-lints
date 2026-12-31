# Architectural decision record (ADR) 004: Documentation is not evidence of use

## Status

Accepted, 2026-12-24. The Skylos scan reads no documentation. Amends
[ADR 003](adr-0003-df12-skylos-command.md).

Amended on 2026-12-31: see [Amendments](#amendments).

## Date

2026-12-24.

## Context and problem statement

Native Skylos counts a public method as used when a document mentions it. It
reads documents from the whole checkout, tracked or not, until it has 2 MB. A
uv cache inside the repository therefore changed the verdict: it could supply a
mention, or crowd out the project's own documents. The same code passed on one
machine and failed on another.

## Options considered

- **Read only tracked documents.** The verdict would be repeatable, but a
  mention does not run the code, and a documentation change could turn the gate
  red.
- **Set `SKYLOS_DEAD_CODE_LIVENESS=0`.** This also turns off the checks that
  follow protocols, registries and attribute calls.
- **Replace the function that reads the documents.** This removes that one
  source of evidence and keeps the rest.

## Decision outcome

The scan's child process replaces `skylos.deadcode.liveness._read_public_docs`
with a function that returns nothing, before it starts Skylos.

This is a deliberate exception to the rule against monkey-patching. Skylos
4.33.2 has no option that turns off only this check. The override is confined
to the scan's own process, and Skylos is pinned to one release.

## Known risks and limitations

- A Skylos release that renames the function would silently read documentation
  again. A test that runs the real scanner fails if that happens.
- A method kept only for callers outside the scanned roots now needs a
  documented exception.
- Remove the override when Skylos gains a supported option.

## Amendments

### 2026-12-31: nor are coverage and trace files

The scan also reads neither `.coverage` nor `.skylos_trace`. The child process
replaces `ImplicitRefTracker.load_coverage` and `load_trace` with functions
that load nothing. Skylos counts a definition as used when either file records
its `def` line, which importing the module does, and it matches files by base
name and counts any covered line in the 50 after a function's `def`. Git
ignores both files and continuous integration has neither, so a local test run
could pass code that continuous integration reported
(<https://github.com/leynos/df12-python-lints/issues/119>). A test that runs
the real scanner fails if a release renames these methods.
