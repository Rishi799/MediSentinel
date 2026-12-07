"""Train chronological, calibrated report and prescribing-context classifiers."""
from collections import Counter
from datetime import datetime
import argparse
import json
from math import isfinite
from pathlib import Path
import re
import sys

import joblib
import numpy as np
import sklearn
from pymongo import MongoClient
from sklearn.calibration import calibration_curve
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.feature_extraction import FeatureHasher
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (average_precision_score, brier_score_loss, confusion_matrix, f1_score,
                             precision_score, recall_score, roc_auc_score)
from sklearn.model_selection import ParameterGrid, RandomizedSearchCV, StratifiedKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from medisentinel import config
from ml.features import FEATURE_NAMES, ROOT, SEX_CODES, age_in_years

# Kept for callers that load the original six-feature artifact directly.
MODEL_PATH = ROOT / "model_risk_v1.joblib"

OUTCOME = re.compile(
    r"death|deceased|died|fatal|resuscitat|hospitali[sz]|prolonged hospitalization|inpatient|"
    r"life.threaten|disabilit|congenital anomal|birth defect|stillbirth|intensive care|cardiac arrest", re.I,
)
NUMERIC_NAMES = ("age", "sex", "weight_kg", "drug_entries", "suspect_drugs", "concomitant_drugs",
                 "age_missing", "weight_missing")
HASH_COUNT = 48
PROJECTION = {"receivedate": 1, "serious": 1, "patient.patientonsetage": 1,
              "patient.patientonsetageunit": 1, "patient.patientsex": 1, "patient.patientweight": 1,
              "patient.drug.drugcharacterization": 1, "patient.drug.openfda.pharm_class_epc": 1,
              "patient.reaction.reactionmeddrapt": 1, "primarysource.qualification": 1,
              "primarysource.reportercountry": 1, "occurcountry": 1}


def number(value, maximum):
    try:
        value = float(value)
    except (ValueError, TypeError):
        return None
    return value if isfinite(value) and 0 < value <= maximum else None


def extract(report):
    """Only prespecified fields enter features. The reporting date is used solely for splitting."""
    label = str(report.get("serious"))
    received = str(report.get("receivedate"))
    if label not in {"1", "2"} or not re.fullmatch(r"\d{8}", received):
        return None
    try:
        datetime.strptime(received, "%Y%m%d")
    except ValueError:
        return None
    patient = report.get("patient") or {}
    drugs = patient.get("drug") or []
    if not drugs:
        return None
    age = age_in_years(patient.get("patientonsetage"), patient.get("patientonsetageunit"))
    age = age if age is not None and age <= 120 else None
    sex = SEX_CODES.get(str(patient.get("patientsex")), 2)
    weight = number(patient.get("patientweight"), 700)
    suspect = sum(str(drug.get("drugcharacterization")) == "1" for drug in drugs)
    concomitant = sum(str(drug.get("drugcharacterization")) == "2" for drug in drugs)
    categories = {}
    reporter = report.get("primarysource") or {}
    for name, value in (("reporter", reporter.get("qualification")),
                        ("country", report.get("occurcountry") or reporter.get("reportercountry"))):
        if value:
            categories[f"{name}:{str(value).casefold()}"] = 1
    for drug in drugs:
        for entry in (drug.get("openfda") or {}).get("pharm_class_epc") or []:
            categories[f"class:{entry.casefold()}"] = 1
    for event in patient.get("reaction") or []:
        term = str(event.get("reactionmeddrapt") or "").strip().casefold()
        if term and not OUTCOME.search(term):
            categories[f"reaction:{term}"] = 1
    features = (age if age is not None else -1, sex, weight if weight is not None else -1,
                len(drugs), suspect, concomitant, age is None, weight is None)
    return int(received), int(label == "1"), features, categories, age is not None


def samples(collection, sample_size):
    total = collection.count_documents({})
    stride = min(1.0, sample_size / total) if sample_size and total else 1.0
    wanted = 0
    with collection.find({}, PROJECTION, batch_size=2000).sort([("receivedate", 1), ("_id", 1)]) as cursor:
        for index, row in enumerate(cursor):
            if index < int(wanted / stride):
                continue
            wanted += 1
            fields = extract(row)
            if fields:
                yield fields


def windows(days, y):
    unique, indexes = np.unique(days, return_inverse=True)
    by_day = np.zeros((len(unique), 2), dtype=int)
    np.add.at(by_day, (indexes, y), 1)
    prior = np.vstack((np.zeros(2, dtype=int), by_day.cumsum(axis=0)))
    totals = prior.sum(axis=1)
    possible = np.argsort(abs(totals - len(days)*.85), kind="stable")
    for stop in possible:
        if (prior[-1] - prior[stop]).min() < 5:
            continue
        starts = np.flatnonzero((prior[:stop].min(axis=1) >= 5)
                               & ((prior[stop] - prior[:stop]).min(axis=1) >= 5))
        if len(starts):
            start = starts[np.argmin(abs(totals[starts] - len(days)*.70))]
            first, second = unique[start], unique[stop]
            return days < first, (days >= first) & (days < second), days >= second
    raise ValueError("Each chronological split needs five reports of each class and distinct date boundaries.")


def logits(probabilities):
    p = np.clip(probabilities, 1e-6, 1-1e-6)
    return np.log(p/(1-p)).reshape(-1, 1)


def measure(y, probabilities, threshold):
    pred = probabilities >= threshold
    return dict(roc_auc=float(roc_auc_score(y, probabilities)),
                pr_auc=float(average_precision_score(y, probabilities)),
                brier=float(brier_score_loss(y, probabilities)),
                precision=float(precision_score(y, pred, zero_division=0)),
                recall=float(recall_score(y, pred, zero_division=0)),
                f1=float(f1_score(y, pred, zero_division=0)))


def tune(x, y, dates, trials, seed):
    train, validation, test = windows(dates, y)
    fold = StratifiedKFold(5, shuffle=True, random_state=seed)
    models = {
        "Logistic regression": (
            make_pipeline(StandardScaler(), LogisticRegression(max_iter=500, class_weight="balanced")),
            {"logisticregression__C": [.03,.3,1,3]},
        ),
        "Random forest": (
            RandomForestClassifier(n_estimators=70, class_weight="balanced_subsample", n_jobs=1, random_state=seed),
            {"max_depth": [6,10,14], "min_samples_leaf": [8,25,60]},
        ),
        "Histogram gradient boosting": (
            HistGradientBoostingClassifier(max_iter=90, class_weight="balanced", random_state=seed),
            {"max_leaf_nodes": [15,31], "learning_rate": [.05,.12], "l2_regularization": [.25,2.]},
        ),
    }
    records, estimators = {}, {}
    for name, (estimator, grid) in models.items():
        search = RandomizedSearchCV(estimator, grid, n_iter=min(trials, len(ParameterGrid(grid))),
            cv=fold, scoring={"roc_auc": "roc_auc", "pr_auc": "average_precision", "precision": "precision",
                              "recall": "recall", "f1": "f1"}, refit="roc_auc", random_state=seed, n_jobs=1,
            error_score="raise").fit(x[train], y[train])
        metrics = ("roc_auc", "pr_auc", "precision", "recall", "f1")
        i = search.best_index_
        records[name] = {key: float(search.cv_results_[f"mean_test_{key}"][i]) for key in metrics}
        records[name]["folds"] = [{key: float(search.cv_results_[f"split{j}_test_{key}"][i]) for key in metrics}
                                  for j in range(5)]
        records[name]["parameters"] = search.best_params_
        estimators[name] = search.best_estimator_
        print(f"{name}: training CV ROC-AUC {records[name]['roc_auc']:.3f}", flush=True)

    winner = max(records, key=lambda name: records[name]["roc_auc"])
    model = estimators[winner]
    calibration_probs = model.predict_proba(x[validation])[:,1]
    calibrator = LogisticRegression().fit(logits(calibration_probs), y[validation])
    validation_probs = calibrator.predict_proba(logits(calibration_probs))[:,1]
    threshold = max(np.linspace(.05,.95,91),
                    key=lambda value: f1_score(y[validation], validation_probs >= value, zero_division=0))
    test_probs = calibrator.predict_proba(logits(model.predict_proba(x[test])[:,1]))[:,1]
    result = measure(y[test], test_probs, threshold)
    observed, predicted = calibration_curve(y[test], test_probs, n_bins=10, strategy="quantile")
    result["calibration_curve"] = [{"mean_prediction": float(p), "observed_fraction": float(o)}
                                   for p, o in zip(predicted, observed)]
    result["confusion_matrix"] = confusion_matrix(y[test], test_probs >= threshold, labels=[0,1]).tolist()
    test_subset = np.flatnonzero(test)[:1800]
    importance = permutation_importance(model, x[test_subset], y[test_subset], scoring="roc_auc",
                                        n_repeats=2, random_state=seed) if len(set(y[test_subset])) == 2 else None
    result["permutation_importance"] = importance.importances_mean.tolist() if importance else []
    date_ranges = {key: {"rows": int(mask.sum()), "start": int(dates[mask].min()), "end": int(dates[mask].max())}
                   for key, mask in zip(("train","validation","test"), (train,validation,test))}
    return {"selected_model": winner, "threshold": float(threshold), "models": records, "test": result,
            "windows": date_ranges}, {"model": model, "calibrator": calibrator}


def atomic_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=int, default=20_000, help="Maximum systematic sample. Use 0 for the full collection.")
    parser.add_argument("--trials", type=int, default=2)
    parser.add_argument("--output", type=Path, default=ROOT)
    args = parser.parse_args()
    if args.sample < 0 or args.trials < 1:
        parser.error("Sample and trial counts are invalid.")
    args.output.mkdir(parents=True, exist_ok=True)
    with MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000) as client:
        rows = list(samples(client[config.MONGO_DB].adverse_reports, args.sample))
    if len(rows) < 100:
        raise SystemExit("Insufficient dated, labeled FDA reports for training.")
    dates, labels, numbers, categories, eligible = map(np.asarray, zip(*rows))
    dates, labels, numbers = dates.astype(int), labels.astype(int), numbers.astype(np.float32)
    print(f"Reports used: {len(rows):,}; portable features available for {eligible.sum():,}", flush=True)
    hasher = FeatureHasher(n_features=HASH_COUNT, input_type="dict", alternate_sign=False, dtype=np.float32)
    extended = np.hstack((numbers, hasher.transform(categories).toarray()))
    rich_metrics, rich = tune(extended, labels, dates, args.trials, 42)
    portable_metrics, portable = tune(numbers[eligible][:, [0,1,3]], labels[eligible], dates[eligible], args.trials, 42)
    version = datetime.now().strftime("faers-calibrated-%Y%m%d-%H%M%S")
    rich_names = (*NUMERIC_NAMES, *(f"category_hash_{key:02d}" for key in range(HASH_COUNT)))
    for name, artifact in (("model_report_research.joblib", {**rich, "feature_names": rich_names}),
                           ("model_risk_calibrated.joblib", {
                               **portable, "feature_names": FEATURE_NAMES, "input_indices": (0,1,2),
                           })):
        file = args.output / name
        temporary = file.with_suffix(".tmp")
        joblib.dump({**artifact, "model_version": version, "sklearn_version": sklearn.__version__},
                    temporary, compress=3)
        temporary.replace(file)
    atomic_json(args.output / "metrics.json", {
        **rich_metrics, "features": rich_names, "rows": len(rows), "cv_folds": 5, "model_version": version,
        "class_counts": {str(key): value for key, value in Counter(map(int, labels)).items()},
        "sklearn_version": sklearn.__version__, "portable": portable_metrics,
    })
    card = (
        "# MediSentinel report seriousness model\n\n"
        f"Version {version} uses {len(rows):,} openFDA report records. Class 1 is the submitted serious flag. "
        "Receipt dates are used only for chronological splitting. Five stratified folds and randomized "
        "search are confined to the training window. Validation supplies the sigmoid calibration and threshold. "
        "The chronological test window is held out until evaluation.\n\n"
        "Direct outcomes, seriousness components, report IDs and receipt dates are excluded from features. "
        "Outcome-like reaction terms are filtered. Reaction terms, country and reporter type are after-event "
        "context with residual reporting bias. The research model is used on reports only. The portable model "
        "uses age, recorded sex and drug-entry count, and excludes the other research fields and adverse-signal "
        "and rule-derived features. The portable model has no prospective clinical calibration.\n\n"
        f"| Model scope | Test ROC-AUC | Test PR-AUC | Test Brier |\n|---|---:|---:|---:|\n"
        f"| Research | {rich_metrics['test']['roc_auc']:.3f} | {rich_metrics['test']['pr_auc']:.3f} | "
        f"{rich_metrics['test']['brier']:.3f} |\n"
        f"| Portable | {portable_metrics['test']['roc_auc']:.3f} | {portable_metrics['test']['pr_auc']:.3f} | "
        f"{portable_metrics['test']['brier']:.3f} |\n\n"
        "A probability is an estimate for the seriousness label in the reporting sample. An estimate does "
        "not measure individual clinical risk or establish causality. See metrics.json for windows, "
        "confusion matrices, calibration curves and permutation importance.\n"
    )
    (args.output / "model_card.md").write_text(card, encoding="utf-8")
    print(card, flush=True)


if __name__ == "__main__":
    main()
