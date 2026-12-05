# WUFI material representation research checkpoint — 2026-12-03

Status: engineering diagnostics only. No change to production serializer, qualified evaluation lifecycle, material parameters or acceptance thresholds. No experimental datasets or native project archives distributed here.

## Controlled native witness

WUFI 6.5.2.2298, historical REF, one thread, same forcing, geometry, initial state and numerical settings; previously qualified M1 material fixture as reference. Only F1 Items in two repeated REF material occurrences changed. Exact-decimal subdivision preserves the piecewise-linear interpolant mathematically; native interpolation/solver behavior is separately tested. All five R2 cases returned native exit 0. Strict native table readback and output equivalence are distinct gates.

| Case | Points | Strict native readback | Max T C | Max RH pp | Max layer WC kg/m3 | Max total WC kg/m2 | RH threshold disagreements | Full equivalence |
|---|---:|---|---:|---:|---:|---:|---:|---|
| A12_TEXT | 12 | PASS | 0 | 0 | 0 | 0 | 0 | PASS, byte-identical ASC |
| A12_FLOAT17 | 12 | FAIL | .191286 | .799805 | .2625064 | .004758 | 40 | FAIL |
| B23_DECIMAL | 23 | PASS | .002324 | .083710 | .0139598 | .000281 | 3 | FAIL |
| B45_DECIMAL | 45 | PASS | .002320 | .083703 | .0139408 | .000274 | 3 | FAIL |
| B100_DECIMAL | 100 | PASS | .002320 | .083703 | .0140533 | .000273 | 3 | FAIL |

Existing per-channel maximum tolerances: .1 C, .5 pp, .2 kg/m3, .02 kg/m2; all per-channel MAE/RMSE tests also pass for the decimal subdivisions. Zero threshold disagreements required by this representation witness. All 3 disagreements for each decimal refinement at 90% RH; none at 95/99/100%. No relaxation. Original R1 float17 100-point witness remains quarantined. R2 A12_FLOAT17 reproduces its main transient discrepancies without enlarging the table. Native numeric normalization of .17g values can shift RH coordinates by ~1e-13 and moisture coordinates by ~1e-11 kg/m3; underlying adaptive-solver or parser mechanism not yet demonstrated.

## Prospective implementation
Preserve unchanged decimal tokens; deliberately quantize new coordinates and require exact native readback of intended values. Retain fail-closed archive/checksum and structural-edit scope checks. Qualify equivalent native tables across matched timesteps and replay normalized coordinate values; separately qualify F2/F3/F4 and conductivity scalar/F4/F6 coupling, nonlinear initial RH remapping, and isolated S1 projects. Production material inference held.

Offline M2 development: monotone hygroscopic PCHIP plus independent C1 capillary tail; adaptive piecewise-linear tables; union-of-breakpoints remap preserves composed transport functions under PL assumptions. Nonlinear initial-condition breakpoint mapping has an offline pass, not native admission. Python objective kernel and historical aggregate replay passed diagnostic tests; fresh independent Mathematica and final observation/weight contract pending. No new optimizer ranking admitted.

Related infrastructure PRs #50–53 remain unmerged at checkpoint. This documentation branch is independent of those changes. No claims of native interpolation equivalence, production readiness, or completion of remaining gates.
