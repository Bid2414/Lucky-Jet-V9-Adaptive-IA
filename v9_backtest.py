# -*- coding: utf-8 -*-
"""Strict, read-only chronological backtesting for linked Lucky Jet events."""
from __future__ import annotations
import math
import datetime


def _stamp(row, fallback=None):
    """Return a real event timestamp; never substitute list/insertion order."""
    raw = row.get("predicted_at") or row.get("pred_time") or row.get("prediction_datetime")
    if not raw:
        return None
    try:
        return datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _mode_key(value):
    raw = str(value or "").strip().lower()
    aliases = {
        "grosse": "grosse", "grosse cote": "grosse", "grosse_cote": "grosse",
        "2x-10x": "2x-10x", "2x10x": "2x-10x", "2x_10x": "2x-10x",
        "ultra": "ultra",
    }
    return aliases.get(raw, raw or "unknown")


def _valid_operational_window(prediction, outcome):
    """Require matching, explicit 60-second window metadata before scoring."""
    try:
        if (outcome.get("directional_learning_eligible") is False
                or prediction.get("window_metadata_status") != "valid"
                or outcome.get("window_metadata_status") != "valid"
                or prediction.get("window_duration_seconds") != 60
                or outcome.get("window_duration_seconds") != 60
                or prediction.get("window_scope") != "maximum_multiplier_observed_during_exact_window"
                or outcome.get("window_scope") != "maximum_multiplier_observed_during_exact_window"
                or outcome.get("max_multiplier_source") != "user_reported_window_maximum"):
            return False
        start = str(prediction.get("window_start_at") or "")
        end = str(prediction.get("window_end_at") or "")
        if not start or not end or start != str(outcome.get("window_start_at") or "") or end != str(outcome.get("window_end_at") or ""):
            return False
        start_dt = datetime.datetime.fromisoformat(start.replace("Z", "+00:00"))
        end_dt = datetime.datetime.fromisoformat(end.replace("Z", "+00:00"))
        return (end_dt - start_dt).total_seconds() == 60
    except Exception:
        return False


def _wilson(k, n, z=1.96):
    if not n:
        return None
    p = k / n
    d = 1 + z*z/n
    c = (p + z*z/(2*n))/d
    m = z*math.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return [round(max(0.0, c-m), 4), round(min(1.0, c+m), 4)]




def _probability_calibration(pairs, bin_count=10, minimum_for_reliable=100):
    """Reliability diagram statistics for archived out-of-sample probabilities.

    Each pair is (predicted probability of operational GAIN, observed binary GAIN).
    This function is descriptive only; it never fits or applies a calibrator.
    """
    clean = []
    for probability, outcome in pairs or []:
        try:
            probability, outcome = float(probability), float(outcome)
        except (TypeError, ValueError):
            continue
        if (math.isfinite(probability) and 0.0 <= probability <= 1.0
                and outcome in (0.0, 1.0)):
            clean.append((probability, int(outcome)))
    n = len(clean)
    if not n:
        return {"status": "unavailable_no_valid_pairs", "n": 0, "bins": []}

    bins = []
    weighted_error = 0.0
    max_error = 0.0
    for index in range(bin_count):
        low = index / bin_count
        high = (index + 1) / bin_count
        members = [(p, y) for p, y in clean
                   if low <= p < high or (index == bin_count - 1 and p == 1.0)]
        if not members:
            continue
        count = len(members)
        mean_predicted = sum(p for p, _ in members) / count
        observed_rate = sum(y for _, y in members) / count
        error = abs(mean_predicted - observed_rate)
        weighted_error += (count / n) * error
        max_error = max(max_error, error)
        bins.append({
            "range": [round(low, 2), round(high, 2)],
            "n": count,
            "mean_predicted_probability": round(mean_predicted, 4),
            "observed_gain_rate": round(observed_rate, 4),
            "absolute_calibration_error": round(error, 4),
            "observed_gain_wilson_95": _wilson(sum(y for _, y in members), count),
        })
    mean_prediction = sum(p for p, _ in clean) / n
    observed_prevalence = sum(y for _, y in clean) / n
    status = "reliable_sample_descriptive" if n >= minimum_for_reliable else "low_sample_descriptive"
    return {
        "status": status, "n": n, "bin_count_requested": bin_count,
        "populated_bins": len(bins),
        "mean_predicted_probability": round(mean_prediction, 4),
        "observed_gain_rate": round(observed_prevalence, 4),
        "calibration_bias_predicted_minus_observed": round(mean_prediction - observed_prevalence, 4),
        "expected_calibration_error": round(weighted_error, 4),
        "maximum_calibration_error": round(max_error, 4),
        "bins": bins,
        "interpretation": "Probabilité estimée de GAIN comparée au taux de GAIN observé; intervalles de Wilson indicatifs.",
        "calibrator_fitted": False,
    }

def _model_outcome_label(row, model_name=None):
    """Return a label only when this model's positive-class semantics are explicit.

    New events carry per-model schemas. The row-level schema remains as a
    backward-compatible fallback for earlier test/registry records.
    """
    schemas = row.get("model_output_schemas") if isinstance(row.get("model_output_schemas"), dict) else {}
    schema_value = schemas.get(model_name) if model_name and model_name in schemas else row.get("model_output_schema")
    schema = str(schema_value or "unknown")
    if schema == "operational_gain_probability_v1":
        status = str(row.get("status") or "").lower().strip()
        return 1.0 if status == "gain" else 0.0 if status in {"perte", "loss"} else None
    if schema == "directional_ge_2x_probability_v1":
        try:
            return 1.0 if float(row.get("actual")) >= 2.0 else 0.0
        except (TypeError, ValueError):
            return None
    return None


def _walk_forward_model_validation(rows, minimum_samples=120, minimum_fold_samples=5):
    """Evaluate only models whose own output schema matches the observed label."""
    if len(rows) < max(minimum_samples, 30):
        return {"status": "insufficient_mode_samples", "n": len(rows),
                "minimum_samples": minimum_samples, "models": {}}

    names = sorted({
        name for row in rows
        for name, value in (row.get("model_outputs") or {}).items()
        if isinstance(name, str) and isinstance(value, (int, float))
        and math.isfinite(float(value)) and 0.0 <= float(value) <= 1.0
        and _model_outcome_label(row, name) is not None
    })
    if not names:
        return {"status": "unavailable_no_semantically_matched_model_labels", "n": len(rows),
                "minimum_samples": minimum_samples, "models": {}}

    n = len(rows)
    initial_train = max(20, int(n * 0.55))
    remaining = n - initial_train
    fold_size = remaining // 3
    if fold_size < minimum_fold_samples:
        return {"status": "insufficient_fold_size", "n": n,
                "minimum_fold_samples": minimum_fold_samples, "models": {}}
    folds = []
    for fold_index in range(3):
        train_end = initial_train + fold_index * fold_size
        val_end = n if fold_index == 2 else train_end + fold_size
        if val_end - train_end >= minimum_fold_samples:
            folds.append((train_end, val_end))
    if len(folds) != 3:
        return {"status": "insufficient_chronological_folds", "n": n,
                "minimum_samples": minimum_samples, "models": {}}

    def score_pairs(pairs):
        if not pairs:
            return None
        eps = 1e-7
        brier = sum((p-y)**2 for p, y in pairs) / len(pairs)
        logloss = -sum(y*math.log(max(p, eps)) + (1-y)*math.log(max(1-p, eps))
                       for p, y in pairs) / len(pairs)
        return {"n": len(pairs), "brier": brier, "logloss": logloss}

    report = {}
    for name in names:
        pooled_pairs, pooled_baseline_pairs, fold_reports = [], [], []
        for train_end, val_end in folds:
            train_labels = [_model_outcome_label(r, name) for r in rows[:train_end]
                            if _model_outcome_label(r, name) is not None]
            if not train_labels:
                continue
            baseline = sum(train_labels) / len(train_labels)
            model_pairs = []
            for row in rows[train_end:val_end]:
                value = (row.get("model_outputs") or {}).get(name)
                label = _model_outcome_label(row, name)
                if (label is not None and isinstance(value, (int, float))
                        and math.isfinite(float(value)) and 0.0 <= float(value) <= 1.0):
                    model_pairs.append((float(value), label))
            if len(model_pairs) < minimum_fold_samples:
                fold_reports.append({"n": len(model_pairs), "status": "insufficient_fold_samples"})
                continue
            baseline_pairs = [(baseline, y) for _, y in model_pairs]
            ms, bs = score_pairs(model_pairs), score_pairs(baseline_pairs)
            fold_reports.append({"n": ms["n"], "brier": round(ms["brier"], 6),
                "logloss": round(ms["logloss"], 6), "baseline_brier": round(bs["brier"], 6),
                "baseline_logloss": round(bs["logloss"], 6),
                "beats_baseline_brier": ms["brier"] < bs["brier"]})
            pooled_pairs.extend(model_pairs)
            pooled_baseline_pairs.extend(baseline_pairs)
        if len(fold_reports) != 3 or any(f.get("status") == "insufficient_fold_samples" for f in fold_reports):
            report[name] = {"status": "insufficient_fold_coverage", "folds": fold_reports,
                            "n": len(pooled_pairs)}
            continue
        ms, bs = score_pairs(pooled_pairs), score_pairs(pooled_baseline_pairs)
        calibration = _probability_calibration(pooled_pairs)
        wins = sum(bool(f["beats_baseline_brier"]) for f in fold_reports)
        worst_regression = max(f["brier"] - f["baseline_brier"] for f in fold_reports)
        enough_samples = len(pooled_pairs) >= minimum_samples
        passed = bool(enough_samples and ms["brier"] <= bs["brier"] - 0.002
                      and ms["logloss"] <= bs["logloss"] + 0.02
                      and wins >= 2 and worst_regression <= 0.03)
        report[name] = {"status": "strict_validation_passed" if passed else
            ("insufficient_model_samples" if not enough_samples else "strict_validation_failed"),
            "n": len(pooled_pairs), "brier": round(ms["brier"], 6),
            "logloss": round(ms["logloss"], 6), "baseline_brier": round(bs["brier"], 6),
            "baseline_logloss": round(bs["logloss"], 6), "fold_brier_wins": wins,
            "folds_required": 2, "worst_fold_brier_regression": round(worst_regression, 6),
            "fold_metrics": fold_reports, "probability_calibration": calibration,
            "activation_authorized": False}
    return {"status": "diagnostic_walk_forward_complete", "n": n,
            "folds": len(folds), "minimum_model_samples": minimum_samples,
            "models": report, "activation_authorized": False}


def _logit_probability(value, eps=1e-6):
    value = min(1.0-eps, max(eps, float(value)))
    return math.log(value / (1.0-value))

def _sigmoid(value):
    value = max(-35.0, min(35.0, float(value)))
    return 1.0 / (1.0 + math.exp(-value))

def _fit_platt_scaler(scores, labels, iterations=100):
    """Fit a small Platt map on a chronological training prefix only."""
    if len(scores) != len(labels) or len(scores) < 20 or len(set(labels)) < 2:
        return None
    xs = [_logit_probability(x) for x in scores]
    a, b = 1.0, 0.0
    ridge = 1e-4
    for _ in range(iterations):
        g_a = ridge * a
        g_b = ridge * b
        h_aa = ridge
        h_ab = 0.0
        h_bb = ridge
        for x, y in zip(xs, labels):
            q = _sigmoid(a*x+b)
            error = q-y
            weight = max(q*(1.0-q), 1e-8)
            g_a += error*x
            g_b += error
            h_aa += weight*x*x
            h_ab += weight*x
            h_bb += weight
        determinant = h_aa*h_bb-h_ab*h_ab
        if abs(determinant) < 1e-12:
            break
        step_a = (h_bb*g_a-h_ab*g_b)/determinant
        step_b = (h_aa*g_b-h_ab*g_a)/determinant
        a -= max(-1.0, min(1.0, step_a))
        b -= max(-1.0, min(1.0, step_b))
        if abs(step_a)+abs(step_b) < 1e-7:
            break
    if not (math.isfinite(a) and math.isfinite(b)):
        return None
    return {"a": a, "b": b, "method": "platt_logit_newton_v1"}

def _apply_platt_scaler(score, scaler):
    return _sigmoid(scaler["a"]*_logit_probability(score)+scaler["b"])

def _binary_probability_metrics(pairs):
    if not pairs:
        return {"n": 0, "brier": None, "logloss": None}
    eps = 1e-7
    n = len(pairs)
    return {
        "n": n,
        "brier": round(sum((p-y)**2 for p,y in pairs)/n, 6),
        "logloss": round(-sum(y*math.log(max(p,eps))+(1-y)*math.log(max(1-p,eps)) for p,y in pairs)/n, 6),
        "probability_calibration": _probability_calibration(pairs),
    }

def operational_gain_probability_recalibration(
    predictions, outcomes, minimum_total=200, minimum_train=150, minimum_holdout=40,
    minimum_per_class=10,
):
    """Fit report-only per-mode/per-model Platt candidates for 60s operational GAIN.

    The label is derived from max_multiplier_in_window >= floor(predicted assurance),
    and is accepted only when the stored canonical status agrees. Model outputs are
    treated as raw scores, not as already-calibrated operational probabilities.
    Fitting uses only the chronological training prefix; the tail is untouched.
    No fitted parameters are persisted or applied to live predictions.
    """
    pred_by_id = {}
    duplicate_ids = set()
    for row in predictions or []:
        if not isinstance(row, dict):
            continue
        pid = str(row.get("prediction_id") or "").strip()
        if not pid:
            continue
        if pid in pred_by_id:
            duplicate_ids.add(pid)
        else:
            pred_by_id[pid] = row

    joined = {}
    rejected = {"missing_or_duplicate_prediction": 0, "unmatched": 0,
                "unverified": 0, "invalid_window_or_threshold": 0,
                "status_mismatch": 0, "missing_model_scores": 0}
    seen = set()
    for index, out in enumerate(outcomes or []):
        if not isinstance(out, dict):
            continue
        pid = str(out.get("prediction_id") or "").strip()
        if not pid or pid in duplicate_ids:
            rejected["missing_or_duplicate_prediction"] += 1
            continue
        pred = pred_by_id.get(pid)
        if pred is None:
            rejected["unmatched"] += 1
            continue
        if pid in seen:
            rejected["unverified"] += 1
            continue
        seen.add(pid)
        if (str(out.get("verification_status") or "").lower() != "user_feedback_recorded"
                or str(out.get("max_multiplier_source") or "") != "user_reported_window_maximum"):
            rejected["unverified"] += 1
            continue
        try:
            assurance = float(pred.get("assurance"))
            actual = float(out.get("max_multiplier_in_window", out.get("max_cote")))
            threshold = int(math.floor(assurance))
            stored_threshold = float(out.get("operational_threshold"))
        except (TypeError, ValueError, OverflowError):
            rejected["invalid_window_or_threshold"] += 1
            continue
        if (not math.isfinite(assurance) or not math.isfinite(actual) or assurance <= 0
                or actual < 1 or stored_threshold != threshold
                or not _valid_operational_window(pred, out)):
            rejected["invalid_window_or_threshold"] += 1
            continue
        label = 1 if actual >= threshold else 0
        canonical = str(out.get("canonical_status") or "").lower().strip()
        if canonical != ("gain" if label else "perte"):
            rejected["status_mismatch"] += 1
            continue
        outputs = pred.get("model_outputs") if isinstance(pred.get("model_outputs"), dict) else {}
        valid_outputs = {str(name): float(value) for name, value in outputs.items()
                         if isinstance(name, str) and isinstance(value, (int,float))
                         and math.isfinite(float(value)) and 0.0 <= float(value) <= 1.0}
        if not valid_outputs:
            rejected["missing_model_scores"] += 1
            continue
        stamp = _stamp(pred)
        if stamp is None:
            rejected["invalid_window_or_threshold"] += 1
            continue
        row = {"stamp": stamp, "prediction_id": pid, "label": label,
               "scores": valid_outputs}
        joined.setdefault(_mode_key(pred.get("mode") or out.get("mode")), []).append(row)

    reports = {}
    for mode, rows in joined.items():
        rows.sort(key=lambda row: (row["stamp"], row["prediction_id"]))
        names = sorted({name for row in rows for name in row["scores"]})
        model_reports = {}
        for name in names:
            model_rows = [(row["stamp"], row["prediction_id"], row["scores"].get(name), row["label"])
                          for row in rows if name in row["scores"]]
            n = len(model_rows)
            cut = int(n*0.80)
            train, holdout = model_rows[:cut], model_rows[cut:]
            labels_train = [item[3] for item in train]
            labels_holdout = [item[3] for item in holdout]
            if (n < minimum_total or len(train) < minimum_train or len(holdout) < minimum_holdout
                    or len(set(labels_train)) < 2
                    or min(labels_train.count(0), labels_train.count(1)) < minimum_per_class
                    or len(set(labels_holdout)) < 2):
                model_reports[name] = {"status": "insufficient_data", "n": n,
                    "train_n": len(train), "holdout_n": len(holdout),
                    "minimum_total": minimum_total, "minimum_train": minimum_train,
                    "minimum_holdout": minimum_holdout, "calibrator_fitted": False,
                    "activation_authorized": False}
                continue
            scaler = _fit_platt_scaler([item[2] for item in train], labels_train)
            if scaler is None:
                model_reports[name] = {"status": "fit_failed", "n": n,
                    "calibrator_fitted": False, "activation_authorized": False}
                continue
            raw_pairs = [(item[2], item[3]) for item in holdout]
            calibrated_pairs = [(_apply_platt_scaler(item[2], scaler), item[3]) for item in holdout]
            raw_metrics = _binary_probability_metrics(raw_pairs)
            calibrated_metrics = _binary_probability_metrics(calibrated_pairs)
            improvement = raw_metrics["brier"]-calibrated_metrics["brier"]
            passed = bool(improvement >= 0.002 and
                          calibrated_metrics["logloss"] <= raw_metrics["logloss"]+0.02)
            model_reports[name] = {
                "status": "candidate_recalibration_passed" if passed else "candidate_recalibration_not_improved",
                "n": n, "train_n": len(train), "holdout_n": len(holdout),
                "fit_method": scaler["method"],
                "raw_holdout": raw_metrics, "calibrated_holdout": calibrated_metrics,
                "brier_improvement": round(improvement, 6),
                "candidate_parameters": {"a": round(scaler["a"], 8), "b": round(scaler["b"], 8)},
                "calibrator_fitted": True, "calibrator_persisted": False,
                "live_probability_modified": False, "activation_authorized": False,
            }
        reports[mode] = {"n_linked_valid_60s_outcomes": len(rows), "models": model_reports}
    return {
        "status": "report_only_operational_gain_recalibration",
        "target_event": "max_multiplier_in_exact_60_second_window >= floor(predicted_assurance)",
        "outcome_source": "user_reported_window_maximum",
        "minimum_total": minimum_total, "minimum_train": minimum_train,
        "minimum_holdout": minimum_holdout, "modes": reports, "rejected": rejected,
        "safety": {"training_performed": "candidate_fit_on_chronological_prefix_only",
                   "calibrator_persisted": False, "live_probability_modified": False,
                   "model_weights_changed": False, "activation_authorized": False},
    }

def chronological_registry_backtest(predictions, outcomes, holdout_fraction=0.20, minimum_holdout=10):
    """Join only exact prediction IDs and explicit user-recorded outcomes.

    No outcome is inferred from a prediction, multiplier sequence, or mode-level aggregate.
    No parameters are trained or changed. Each mode is evaluated independently.
    """
    try:
        fraction = min(0.4, max(0.1, float(holdout_fraction)))
    except Exception:
        fraction = 0.2
    pred_by_id = {}
    duplicate_prediction_ids = set()
    for row in predictions or []:
        if not isinstance(row, dict):
            continue
        pid = str(row.get("prediction_id") or "").strip()
        if not pid:
            continue
        if pid in pred_by_id:
            duplicate_prediction_ids.add(pid)
        else:
            pred_by_id[pid] = row
    joined, rejected = {}, {"missing_prediction_id": 0, "unmatched_prediction": 0,
                            "duplicate_prediction_id": 0, "unverified_or_invalid_outcome": 0,
                            "invalid_or_mismatched_60s_window": 0,
                            "invalid_or_missing_prediction_timestamp": 0}
    seen_outcomes = set()
    for index, out in enumerate(outcomes or []):
        if not isinstance(out, dict):
            continue
        pid = str(out.get("prediction_id") or "").strip()
        if not pid:
            rejected["missing_prediction_id"] += 1
            continue
        if pid not in pred_by_id:
            rejected["unmatched_prediction"] += 1
            continue
        if pid in duplicate_prediction_ids:
            rejected["duplicate_prediction_id"] += 1
            continue
        if pid in seen_outcomes:
            rejected["unverified_or_invalid_outcome"] += 1
            continue
        status = str(out.get("canonical_status") or "").lower().strip()
        verification = str(out.get("verification_status") or "").lower().strip()
        if status not in {"gain", "perte", "loss"} or verification != "user_feedback_recorded":
            rejected["unverified_or_invalid_outcome"] += 1
            continue
        pred = pred_by_id[pid]
        stamp = _stamp(pred)
        if stamp is None:
            rejected["invalid_or_missing_prediction_timestamp"] += 1
            continue
        if not _valid_operational_window(pred, out):
            rejected["invalid_or_mismatched_60s_window"] += 1
            continue
        mode = _mode_key(pred.get("mode") or out.get("mode"))
        if _mode_key(out.get("mode") or mode) != mode:
            rejected["unverified_or_invalid_outcome"] += 1
            continue
        try:
            actual = float(out.get("max_multiplier_in_window", out.get("max_cote")))
            target = float(pred.get("target"))
            assurance = float(pred.get("assurance"))
            reliability = float(pred.get("fiabilite", pred.get("reliability")))
            stored_threshold = float(out.get("operational_threshold"))
        except (TypeError, ValueError):
            rejected["unverified_or_invalid_outcome"] += 1
            continue
        if not all(math.isfinite(x) and x > 0 for x in (actual, target, assurance, reliability)):
            rejected["unverified_or_invalid_outcome"] += 1
            continue
        expected_status = "gain" if actual >= math.floor(assurance) else "perte"
        if stored_threshold != math.floor(assurance) or status not in ({"gain"} if expected_status == "gain" else {"perte", "loss"}):
            rejected["unverified_or_invalid_outcome"] += 1
            continue
        if not (assurance <= reliability <= target):
            rejected["unverified_or_invalid_outcome"] += 1
            continue
        seen_outcomes.add(pid)
        joined.setdefault(mode, []).append({
            "stamp": stamp, "actual": actual, "target": target,
            "assurance": assurance, "reliability": reliability,
            "status": status, "prediction_id": pid,
            "model_outputs": pred.get("model_outputs") if isinstance(pred.get("model_outputs"), dict) else {},
            "model_output_schema": str(pred.get("model_output_schema") or "unknown"),
            "model_output_schemas": dict(pred.get("model_output_schemas") or {}),
        })

    reports = {}
    for mode, rows in joined.items():
        rows.sort(key=lambda x: (x["stamp"], x["prediction_id"]))
        n = len(rows)
        cut = min(n-1, max(1, int(n*(1.0-fraction)))) if n > 1 else n
        holdout = rows[cut:] if cut < n else []
        def metrics(part):
            count = len(part)
            if not count:
                return {"n": 0}
            result = {"n": count}
            checks = {
                "target_hit": [r["actual"] >= r["target"] for r in part],
                "assurance_exact_hit": [r["actual"] >= r["assurance"] for r in part],
                "assurance_operational_hit": [r["actual"] >= math.floor(r["assurance"]) for r in part],
                "reliability_hit": [r["actual"] >= r["reliability"] for r in part],
            }
            for key, flags in checks.items():
                k = sum(flags)
                result[key + "_rate"] = round(k/count, 4)
                result[key + "_wilson_95"] = _wilson(k, count)
            result["target_mae_x"] = round(sum(abs(r["actual"]-r["target"]) for r in part)/count, 4)
            result["assurance_mae_x"] = round(sum(abs(r["actual"]-r["assurance"]) for r in part)/count, 4)
            return result
        # Evaluate only outputs actually archived with each prediction. The
        # binary label is the recorded canonical operational outcome; no
        # missing model output is imputed and no model is refitted here.
        model_names = sorted({name for row in holdout for name, value in row.get("model_outputs", {}).items()
                              if isinstance(name, str) and isinstance(value, (int, float))
                              and math.isfinite(float(value)) and 0.0 <= float(value) <= 1.0
                              and _model_outcome_label(row, name) is not None})
        model_comparison = {}
        # Baseline is calculated only from training labels with the same
        # declared positive-class semantics as the archived model probabilities.
        for name in model_names:
            pairs = []
            train_labels = [_model_outcome_label(r, name) for r in rows[:cut]
                            if _model_outcome_label(r, name) is not None]
            for row in holdout:
                value = row.get("model_outputs", {}).get(name)
                label = _model_outcome_label(row, name)
                if (label is not None and isinstance(value, (int, float))
                        and math.isfinite(float(value)) and 0.0 <= float(value) <= 1.0):
                    pairs.append((float(value), label))
            if not pairs:
                continue
            eps = 1e-7
            brier = sum((p-y) ** 2 for p, y in pairs) / len(pairs)
            logloss = -sum(y*math.log(max(p,eps)) + (1-y)*math.log(max(1-p,eps)) for p,y in pairs) / len(pairs)
            baseline_probability = (sum(train_labels) / len(train_labels)) if train_labels else None
            baseline_brier = (sum((baseline_probability-y)**2 for _,y in pairs)/len(pairs)) if baseline_probability is not None else None
            baseline_logloss = (-sum(y*math.log(max(baseline_probability,eps)) + (1-y)*math.log(max(1-baseline_probability,eps)) for _,y in pairs)/len(pairs)) if baseline_probability is not None else None
            model_comparison[name] = {
                "n": len(pairs), "coverage": round(len(pairs)/len(holdout), 4) if holdout else 0.0,
                "brier": round(brier, 6), "logloss": round(logloss, 6),
                "probability_calibration": _probability_calibration(pairs),
                "accuracy_at_0_5": round(sum((p >= 0.5) == bool(y) for p,y in pairs)/len(pairs), 6),
                "train_prevalence_baseline_brier": round(baseline_brier, 6) if baseline_brier is not None else None,
                "train_prevalence_baseline_logloss": round(baseline_logloss, 6) if baseline_logloss is not None else None,
                "beats_baseline_brier": bool(baseline_brier is not None and brier < baseline_brier),
            }
        reports[mode] = {
            "status": "descriptive_only" if len(holdout) < minimum_holdout else "holdout_available",
            "n_linked": n, "chronological_train_n": cut,
            "chronological_holdout_n": len(holdout),
            "overall": metrics(rows), "chronological_holdout": metrics(holdout),
            "model_comparison": model_comparison if model_comparison else "unavailable_no_model_outputs_with_matching_declared_outcome_semantics",
            "walk_forward_model_validation": _walk_forward_model_validation(rows),
        }
    return {
        "status": "read_only_linked_event_backtest",
        "method": "exact_prediction_id_join_then_per_mode_chronological_holdout",
        "holdout_fraction": fraction, "minimum_holdout_for_comparison": minimum_holdout,
        "modes": reports, "rejected_outcomes": rejected,
        "calibration_target": {
            "positive_class": "defined_by_model_output_schema",
            "interpretation": "Aucune calibration n'est calculée si la classe positive de la probabilité n'est pas explicitement reliée à un résultat observé.",
            "unsupported_current_schema": "directional_probability_v1",
            "probability_bins": 10, "calibrator_fitted": False,
        },
        "operational_gain_probability_recalibration": operational_gain_probability_recalibration(
            predictions, outcomes
        ),
        "safety": {"training_performed": "report_only_candidate_fit", "parameters_changed": False,
                   "source_events_modified": False,
                   "live_probabilities_modified": False,
                   "operational_assurance_rule": "floor(assurance)"},
        "limitations": "La recalibration candidate convertit les scores directionnels archivés en estimations de GAIN opérationnel uniquement à partir de retours utilisateur liés exactement à une fenêtre valide de 60 secondes. Elle reste inactive tant qu'une validation suffisante n'est pas démontrée et approuvée.",
    }
