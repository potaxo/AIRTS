# Working on AIRTS

Start substantial work with [design](docs/design.md), the relevant owner and `git status`.
Follow the user's scope. Resolve routine design choices yourself. Ask only for missing authority
or a consequential decision the contracts leave open. If blocked, name the actual constraint.

## Environment

Use native Windows, PowerShell and repository Python 3.13 in `.venv`.
[Setup](README.md#requirements-and-setup) authorizes `py -3.13` for environment creation
and required [declared dependencies](pyproject.toml). Explain additions first. Use pygame-ce
alone. Other global Python/pip or Conda needs explicit approval. CI uses its runner's Python.
After native changes rebuild the extension before testing and verify the loaded binary.

## Changes

- Preserve [game invariants](docs/design.md#invariants) and [ownership](docs/architecture/engineering.md#ownership).
  Replace algorithms, data layouts, languages and scheduling as needed. Remove obsolete paths.
  Keep diagnostics. Surface failures instead of silently switching implementations.
- Keep [current saves](docs/milestones/persistence.md#supported-formats) playable. Document changes
  to durable state or replay behavior. Exact replay across implementations is diagnostic.
- Preserve others' edits and untracked files. No destructive Git operations. Create or switch
  branches/worktrees, commit, push or open a PR only on request. Keep generated files out of
  Git and validation evidence under ignored `outputs/`.

## Before finishing

For every change, compare the final implementation and its callers with the
[owning documents](docs/design.md#document-owners) and relevant test assertions.

- For new or changed behavior, update the affected contract and verify coverage in the same
  change. Reuse valid tests, revise stale expectations and add missing cases.
- When removing behavior, clean up obsolete callers, documentation and tests together.
  Retain checks for behavior that still applies.
- For internal refactors, leave accurate docs alone. Run affected tests and replace assertions
  tied to retired implementation details with checks of the guarantees they protected.
- Check the final diff for inconsistencies, including after test-only or documentation edits.
  Report relevant updates, decisions, checks, failures and gaps in the user's language.
  Never claim an unrun check passed.

## Validation

Choose by risk. Use the smallest selection covering the change and callers. Batch related changes
and reuse applicable evidence. See [test ownership](docs/architecture/engineering.md#test-ownership).

| Level | When | Evidence |
| --- | --- | --- |
| Quick | Iterating | Rebuild changed native code and run focused checks |
| Behavior | Delivering executable changes | Static checks, affected unit and integration cases, relevant workload behavior |
| Performance | Hot paths, timing changes or performance claims | Behavior plus affected timing cases and representative measurements |
| Acceptance | Requested full run, release, or risk focused tests cannot bound | Explain scope, run full functional tests and applicable hardware gates |

From the repository root use `.\.venv\Scripts\python -m` before each command below.

- Static checks are `ruff check .`, `ruff format --check .` and `mypy src`. Tests-only edits
  need Ruff and affected cases. Check changed tooling directly and run `pip check` after installs.
- For documentation edits, verify claims against code and tests. Run
  `pytest -n 0 tests/architecture/test_documentation_structure.py` for the index and links.
- Use `pytest -n 4 --dist worksteal <paths>` for functional cases on this host. Omit paths for
  full functional runs. Use fewer workers on smaller hosts and `-n 0` for small unit runs or GUI.
- Default pytest excludes timing. Run `pytest -n 0 -m performance <paths>` separately.
  Omit paths for broad impact or full performance acceptance. Any selection including timing
  runs serially, including `-m "performance or not performance"`. Keep worker flags explicit.
- Follow [measurement policy](docs/milestones/performance.md). Keep complete runs including failures.
  For JUnit properties create the parent and add `-o junit_family=xunit1 --junitxml=outputs/<unique>.xml`.
  Diagnose against a comparable baseline. Repeat failures only after a change or new hypothesis.
  Fix regressions you introduced. Report unrelated failures without changing gates to pass.
