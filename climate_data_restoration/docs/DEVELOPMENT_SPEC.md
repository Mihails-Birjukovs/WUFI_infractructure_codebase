# CDRF development specification — v0.1.0

## Data contract
Represent a monotone UTC time axis with explicit sample/interval semantics, units, observed values, missingness and quality flags. Preserve raw timestamps and provenance; do not silently infer timezones or fill non-admitted measurements. Model outputs remain separate from observations. Store method identity, information set, training windows, validity status and uncertainty alongside reconstructed values.

## Physical contract
Use SI internally: temperature K, pressure Pa, RH fraction, vapour density kg/m3, mixing ratio kg/kg dry air. Specify saturation-pressure convention, water/ice phase, pressure source and numerical tolerances. Preserve measured supersaturation/invalid flags rather than silently clipping observations. Compare T/logit-RH, T/vapour pressure and T/mixing-ratio representations with their assumptions explicit.

## Model hierarchy
Start with persistence, linear and PCHIP interpolation, harmonic and AR residual baselines, actual-date reanalysis and bounded state-space correction. Extend to effective indoor RC models, causal Kalman filtering and retrospective RTS smoothing, SARIMAX, controlled delay/regularized dynamical models and explicit latent heat/moisture hypotheses. Parameter identifiability and stability are distinct from low prediction error. More complex methods must outperform relevant simple comparators under identical information constraints.

## Evaluation
Register chronological and artificial contiguous holdouts; separate fit, tuning, calibration and evaluation partitions. Distinguish retrospective right-boundary use, causal access and genuinely prospective forcing. Never treat previously examined real gaps as fresh blind tests. Report gap-duration and regime-stratified paired MAE/RMSE/bias, vapour pressure, event duration and timing, temporal/spectral structure, interval coverage and sharpness, failure fraction, run time and memory. Retain every fold and exclude only under documented rules. Overlapping windows are not independent replicates.

## Staged implementation
1. Data contracts and synthetic psychrometric checks.
2. Numerical replay of exterior and indoor reference baselines without simultaneous model changes.
3. Unified validation and calibrated uncertainty; causal and retrospective arms.
4. Adaptive selection and advanced multiscale/dynamical methods.
5. Independent unseen campaigns, reproducible environment, portable distribution and release review.

Private reference data and historical source hashes are managed outside GitHub. All numerical tolerances and dependencies must be preregistered before replay; this specification does not claim that any numerical gate has passed.
