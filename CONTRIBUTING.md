# Contributing

Thanks for helping make GPS outages boring.

## Ground rules

- **Spec first.** Behavior changes start with an update under
  `openspec/specs/` (or a new change proposal); acceptance tests mirror the
  spec scenarios.
- **Core stays stdlib-only.** New runtime dependencies belong in optional
  extras with lazy imports and actionable error messages.
- **No fabricated data.** Collectors raise typed exceptions on failure;
  never emit placeholder samples.
- **Deterministic tests.** Seed all randomness; inject sockets/clocks/stores;
  put static mock data in `tests/fixtures/`.
- **Numerical behavior is API.** Changing default thresholds or astronomy
  constants is a breaking change even if no signature changes.

## Workflow

```bash
pip install -e .[dev]
pytest
```

PRs need green CI and a spec reference in the description. New channels are
welcome — WWVB, sun sensors, and star trackers are on the roadmap.
