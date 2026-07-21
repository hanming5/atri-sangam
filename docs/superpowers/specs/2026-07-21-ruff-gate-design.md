# Ruff lint gate — design

**Date:** 2026-07-21
**Status:** approved
**Closes (half of):** priority action 1 of `project-critique/atri-sangam-critique.md`
v2.1 — "Add a lint/type gate to CI". The mypy half is a separate cycle.

## Problem

Three consecutive reviews have raised the same finding: there is no lint or type
gate. `ci.yml` runs pytest only. The codebase has nearly tripled since it was
first noted, and it is now the oldest unaddressed item in the critique.

The sibling project this is measured against, `dronePrjs`, gates in CI: its job
is `quality-gate: lint + typecheck + test (coverage ≥ 80%)`, running `make all`,
which invokes `ruff check .` and `mypy`. (Verified — an earlier grep of its
workflows missed this because the workflow calls `make`, not the tools.)

## Scope

Ruff only. Ruff and mypy have very different fix profiles — ruff's issues are
nearly all mechanical, mypy's need judgement about what a type actually is —
and bundling them makes one unreviewable diff out of two clean ones. The mypy
cycle follows and is sized in *Measurements* below.

## Measurements, taken before designing

Run against the house config on 2026-07-21:

| Rule | Count | Where |
|---|---|---|
| `D102` undocumented public method | **32** | `storage/base.py` 10 · `storage/timescale.py` 9 · `runner/sources.py` 6 · collectors 7 |
| `E501` line too long | **14** | 9 in `src`, 5 in `tests` |
| `E402` module import not at top | **9** | all in `tests` |
| `F401` unused import | **5** | 2 in `src`, 3 in `tests` |
| | **60 total** | |

For the following cycle: `mypy --strict` reports **90 errors in 15 files**, with
**30 of 45 files already passing**. Eleven of those are `import-not-found` for
the optional extras (plotly, dash, psycopg, pyserial, gpiod), which is a config
override rather than a code fix.

## Design

### 1. Adopt the house config verbatim

Into `pyproject.toml`, matching `dronePrjs` so the portfolio has one standard
rather than two dialects:

```toml
[tool.ruff]
line-length = 100
target-version = "py310"

[tool.ruff.lint]
select = ["E", "F", "D101", "D102", "D103", "D104"]

[tool.ruff.lint.per-file-ignores]
"**/tests/**/*.py" = ["D101", "D102", "D103", "D104"]
"**/__init__.py" = ["D104"]
```

The test exemption is load-bearing, not cosmetic: without it the suite reports
**454** docstring errors, because a test's name is its documentation by pytest
convention. The `**/tests/**/*.py` glob was verified to match this repo's
top-level `tests/` layout.

### 2. Fix all 60

- `F401` (5) and any other auto-fixable: `ruff check --fix`.
- `E402` (9): move the imports to the top of their test modules. **These are
  self-inflicted** — they came from appending test classes with their imports
  mid-file during this session's TDD cycles. The gate's first catch is the
  author's own habit, which is worth stating rather than quietly fixing.
- `E501` (14): wrap.
- `D102` (32): write them.

### 3. On D102 specifically

The rule earns its keep on `storage/base.py`: that Protocol is the contract
every backend implements, and it documents none of its ten methods — four of
which were added recently without docs. Documenting an interface is exactly
what a docstring rule is for.

The honest cost is nine docstrings on `TimescaleStore` that largely restate the
protocol's, since `SqliteStore` already documents its own. That inconsistency is
itself worth removing. Per-file exemptions were considered and rejected: they
are how a lint config quietly rots, and the next backend added would not know it
was meant to be exempt. If those nine read as noise in review, the honest
response is dropping `D102` repo-wide, not carving out one file.

### 4. Wiring

`[project.optional-dependencies] dev` gains `ruff>=0.6`.

`.github/workflows/ci.yml` gains a `lint` job beside the existing `test` matrix
and `dashboard-extra`, running `ruff check .`. A separate job so a lint failure
reads distinctly from a test failure in the checks list.

## Verification

- `ruff check .` exits 0 across `src`, `tests` and everything else in the tree.
- The full suite still passes: 374 passed / 1 skipped under the plain
  interpreter, 388 passed with the `[dashboard]` extra available.
- `--fix` touches imports, so the suite is the guard against a mechanical fix
  changing behaviour.

## Out of scope

- `mypy --strict`. Next cycle, sized above.
- Coverage thresholds. `dronePrjs` gates at ≥80%; whether this repo should is a
  separate decision from whether it lints.
- A `Makefile`. `dronePrjs` drives its gate through one; this repo has no such
  convention and adding one is not required to run `ruff check .` in CI.
