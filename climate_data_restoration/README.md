# Climate Data Restoration Framework (CDRF)

Research scaffold v0.1.0; no restoration model or production boundary-history admission is implemented here.

The framework is a standalone Python package for climate time-series recovery. WUFI integration is an optional adapter, not a core dependency.

## Development contract

- Preserve original observations and their quality flags; admit redundant measurements before model-based imputation.
- Explicitly distinguish direct measurement recovery, retrospective smoothing, causal filtering and genuine forecasting. Actual-date reanalysis is not necessarily information available at forecast issue time.
- Treat temperature, relative humidity and vapour pressure consistently; retain uncertainty and physical validity diagnostics.
- Register immutable holdouts, data provenance, comparison metrics and information sets before fitting. Check leakage using poisoned held-out values.
- Reproduce inherited reference results before changing numerical methods. Preserve failed cases and non-identifiability evidence.
- Keep private measurement data, project files and restricted code outside this public repository.

## Layout

- `src/cdrf/`: standalone package.
- `tests/`: synthetic tests only.
- `docs/DEVELOPMENT_SPEC.md`: prospective scientific and software contract.

Run the dependency-free import test from this directory with Python 3.11+:

```sh
python -m unittest discover -s tests -v
```

Dependency locks, portable uv setup, numerical replay and independent-campaign validation are later gates. This scaffold is not a qualified release.
