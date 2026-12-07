# MediSentinel report seriousness model

Version faers-calibrated-20261204-095737 uses 10,806 openFDA report records. Class 1 is the submitted serious flag. Receipt dates are used only for chronological splitting. Five stratified folds and randomized search are confined to the training window. Validation supplies the sigmoid calibration and threshold. The chronological test window is held out until evaluation.

Direct outcomes, seriousness components, report IDs and receipt dates are excluded from features. Outcome-like reaction terms are filtered. Reaction terms, country and reporter type are after-event context with residual reporting bias. The research model is used on reports only. The portable model uses age, recorded sex and drug-entry count, and excludes the other research fields and adverse-signal and rule-derived features. The portable model has no prospective clinical calibration.

| Model scope | Test ROC-AUC | Test PR-AUC | Test Brier |
|---|---:|---:|---:|
| Research | 0.888 | 0.954 | 0.124 |
| Portable | 0.613 | 0.826 | 0.182 |

A probability is an estimate for the seriousness label in the reporting sample. An estimate does not measure individual clinical risk or establish causality. See metrics.json for windows, confusion matrices, calibration curves and permutation importance.
