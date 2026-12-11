import tempfile, json
from pathlib import Path
from v9_registry import EventRegistry

def test_append_round_prediction_outcome_model():
    with tempfile.TemporaryDirectory() as d:
        r=EventRegistry(d)
        batch=r.record_round_batch([1.2, 2.3, 11.0], "GameData365", "2X-10X", 3)
        assert batch["count"] == 3
        pred=r.record_prediction({"prediction_id":"p1", "mode":"2X-10X", "target":4.0})
        out=r.record_outcome({"prediction_id":"p1", "canonical_status":"gain"})
        mod=r.record_model_snapshot([{"name":"baseline", "activation":"active"}])
        assert pred["prediction_id"] == "p1"
        assert out["prediction_id"] == "p1"
        assert mod["models"][0]["name"] == "baseline"
        for name in ("round","prediction","outcome","model"):
            lines=(Path(d)/"registries"/(name+".jsonl")).read_text().splitlines()
            assert lines
            [json.loads(x) for x in lines]


def test_mode_delay_buckets_are_isolated():
    import ast
    main_path = Path(__file__).with_name("main.py")
    tree = ast.parse(main_path.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_mode_delay_bucket")
    isolated = ast.Module(body=[node], type_ignores=[])
    namespace = {"delay_by_mode": {}}
    exec(compile(isolated, str(main_path), "exec"), namespace)
    get_bucket = namespace["_mode_delay_bucket"]
    a = get_bucket("2X-10X", 1, create=True)
    a.update({"total": 7, "success": 5, "loss": 2, "recent_results": [1, 1, 0]})
    b = get_bucket("Grosse Cote", 1, create=True)
    b.update({"total": 2, "success": 1, "loss": 1, "recent_results": [1, 0]})
    assert get_bucket("2X-10X", 1)["total"] == 7
    assert get_bucket("Grosse Cote", 1)["total"] == 2
    assert get_bucket("Ultra", 1).get("total", 0) == 0
    assert get_bucket("2X-5X", 1) is a


def test_absolute_level_calibration_is_mode_scoped_and_gated():
    import ast, math
    main_path = Path(__file__).with_name("main.py")
    tree = ast.parse(main_path.read_text(encoding="utf-8"))
    wanted = {"_v9_absolute_empirical_level_calibration", "_v6_percentile",
              "_v9_feedback_window_is_valid", "_v9_unique_valid_feedback_rows"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    valid_window = {"window_start_at": "2026-01-01T12:00:00+00:00",
                    "window_end_at": "2026-01-01T12:01:00+00:00",
                    "window_duration_seconds": 60, "window_metadata_status": "valid",
                    "window_scope": "maximum_multiplier_observed_during_exact_window",
                    "max_multiplier_source": "user_reported_window_maximum",
                    "directional_learning_eligible": True}
    namespace = {
        "feedback_samples": ([{"mode": "2X-10X", "status": "gain" if i % 2 else "perte",
                               "max_cote_reached": 2.0 + i / 10, "prediction_id": f"reg-{i}",
                               "prediction_datetime": f"2026-01-01T12:{i%60:02d}:00+00:00", **valid_window} for i in range(60)]
                             + [{"mode": "Ultra", "status": "gain", "max_cote_reached": 50.0,
                                 "prediction_id": f"ultra-{i}", "prediction_datetime": "2026-01-02T12:00:00+00:00", **valid_window} for i in range(100)]),
        "_safe_float": lambda value, default=0.0: float(value) if value is not None else default,
        "clamp": lambda value, low, high: max(low, min(high, value)),
        "math": math,
        "datetime": __import__("datetime"),
    }
    namespace["feedback_samples"].append(dict(namespace["feedback_samples"][0]))
    isolated = ast.Module(body=nodes, type_ignores=[])
    exec(compile(isolated, str(main_path), "exec"), namespace)
    calibrate = namespace["_v9_absolute_empirical_level_calibration"]
    regular = calibrate("2X-10X")
    ultra = calibrate("Ultra")
    grosse = calibrate("Grosse Cote")
    assert regular["status"] == "calibrated" and regular["samples"] == 60
    assert ultra["status"] == "calibrated" and ultra["samples"] == 100
    assert grosse["status"] == "insufficient_data" and grosse["samples"] == 0
    assert regular["assurance_level"] < regular["reliability_level"]
    assert regular["weight"] > 0


def test_read_all_and_strict_chronological_backtest():
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from v9_backtest import chronological_registry_backtest
    predictions = []
    outcomes = []
    for i in range(20):
        pid = f"pred-{i}"
        predictions.append({"prediction_id": pid, "mode": "2X-10X",
                            "predicted_at": f"2026-01-{(i//10)+1:02d}T{i%10:02d}:00:00+00:00",
                            "target": 5.0, "assurance": 3.0, "fiabilite": 4.0,
                            "model_output_schema": "operational_gain_probability_v1",
                            "model_outputs": {"random_forest": 0.7 if i % 2 else 0.3,
                                              "direction_bayes": 0.65 if i % 2 else 0.35}})
        outcomes.append({"prediction_id": pid, "mode": "2X-10X",
                         "canonical_status": "gain" if i % 2 else "perte",
                         "max_cote": 4.0 if i % 2 else 2.0,
                         "verification_status": "user_feedback_recorded"})
    # The strict registry backtest accepts only the exact matching 60s window.
    import datetime
    for i, (prediction, outcome) in enumerate(zip(predictions, outcomes)):
        start_dt = datetime.datetime(2026, 1, 1, 12, 0, 0, tzinfo=datetime.timezone.utc) + datetime.timedelta(seconds=i * 120)
        end_dt = start_dt + datetime.timedelta(seconds=60)
        start, end = start_dt.isoformat(), end_dt.isoformat()
        prediction.update({"window_start_at": start, "window_end_at": end,
                           "window_duration_seconds": 60, "window_metadata_status": "valid",
                           "window_scope": "maximum_multiplier_observed_during_exact_window"})
        outcome.update({"window_start_at": start, "window_end_at": end,
                        "window_duration_seconds": 60, "window_metadata_status": "valid",
                        "window_scope": "maximum_multiplier_observed_during_exact_window",
                        "max_multiplier_source": "user_reported_window_maximum",
                        "max_multiplier_in_window": outcome["max_cote"], "operational_threshold": 3})
    # Invalid, unmatched and unverified records must never enter the score.
    outcomes += [
        {"prediction_id": "missing", "canonical_status": "gain", "max_cote": 99,
         "verification_status": "user_feedback_recorded"},
        {"prediction_id": "pred-0", "canonical_status": "gain", "max_cote": 99,
         "verification_status": "unverified"},
    ]
    report = chronological_registry_backtest(predictions, outcomes, minimum_holdout=3)
    mode = report["modes"]["2x-10x"]
    assert mode["n_linked"] == 20
    assert mode["chronological_train_n"] == 16
    assert mode["chronological_holdout_n"] == 4
    assert mode["chronological_holdout"]["assurance_operational_hit_rate"] == 0.5
    assert "random_forest" in mode["model_comparison"]
    assert mode["model_comparison"]["random_forest"]["n"] == 4
    assert mode["model_comparison"]["random_forest"]["coverage"] == 1.0
    holdout_calibration = mode["model_comparison"]["random_forest"]["probability_calibration"]
    assert holdout_calibration["n"] == 4
    assert holdout_calibration["status"] == "low_sample_descriptive"
    assert report["calibration_target"]["positive_class"] == "defined_by_model_output_schema"
    assert report["rejected_outcomes"]["unmatched_prediction"] == 1
    assert report["rejected_outcomes"]["unverified_or_invalid_outcome"] == 1
    assert report["safety"]["parameters_changed"] is False


def test_registry_read_all_deduplicates_local_and_database_identity():
    with tempfile.TemporaryDirectory() as d:
        r = EventRegistry(d)
        r.record_prediction({"prediction_id": "read-test"})
        rows = r.read_all("prediction")
        assert len(rows) == 1 and rows[0]["prediction_id"] == "read-test"


def test_prediction_registry_archives_real_model_probabilities_with_provenance():
    import ast
    main_path = Path(__file__).with_name("main.py")
    source = main_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    # Ensure the permanent prediction event carries the schema and only finite
    # [0,1] model probabilities; these are the values used by the backtest.
    assert '"model_output_schema": result.get("model_output_schema", "directional_probability_v1")' in source
    assert '"advanced_ml_validation_status": result.get("advanced_ml_validation_status", "unavailable")' in source
    assert '0.0 <= float(value) <= 1.0' in source
    assert 'V9_EVENT_REGISTRY.record_prediction({' in source
    assert 'V9_EVENT_REGISTRY.record_outcome({' in source
    # Outcome and prediction events must share the same pending prediction ID.
    assert '"prediction_id": prediction_id, "chat_id": str(chat_id)' in source
    assert '"prediction_id": prediction_id or None, "chat_id": str(chat_id)' in source


def test_walk_forward_model_validation_is_chronological_and_never_activates():
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from v9_backtest import chronological_registry_backtest
    predictions, outcomes = [], []
    for i in range(300):
        pid = f"wf-{i}"
        gain = (i % 2) == 1
        predictions.append({
            "prediction_id": pid, "mode": "2X-10X",
            "predicted_at": f"2026-02-{(i // 24) + 1:02d}T{(i % 24):02d}:00:00+00:00",
            "target": 5.0, "assurance": 3.0, "fiabilite": 4.0,
            "model_output_schema": "operational_gain_probability_v1",
            "model_outputs": {"random_forest": 0.9 if gain else 0.1},
        })
        outcomes.append({
            "prediction_id": pid, "mode": "2X-10X",
            "canonical_status": "gain" if gain else "perte",
            "max_cote": 4.0 if gain else 2.0,
            "verification_status": "user_feedback_recorded",
        })
    import datetime
    for i, (prediction, outcome) in enumerate(zip(predictions, outcomes)):
        start_dt = datetime.datetime(2026, 3, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(seconds=i * 120)
        end_dt = start_dt + datetime.timedelta(seconds=60)
        start, end = start_dt.isoformat(), end_dt.isoformat()
        prediction.update({"window_start_at": start, "window_end_at": end,
                           "window_duration_seconds": 60, "window_metadata_status": "valid",
                           "window_scope": "maximum_multiplier_observed_during_exact_window"})
        outcome.update({"window_start_at": start, "window_end_at": end,
                        "window_duration_seconds": 60, "window_metadata_status": "valid",
                        "window_scope": "maximum_multiplier_observed_during_exact_window",
                        "max_multiplier_source": "user_reported_window_maximum",
                        "max_multiplier_in_window": outcome["max_cote"], "operational_threshold": 3})
    report = chronological_registry_backtest(predictions, outcomes)
    validation = report["modes"]["2x-10x"]["walk_forward_model_validation"]
    model = validation["models"]["random_forest"]
    assert validation["folds"] == 3
    assert model["status"] == "strict_validation_passed"
    assert model["n"] >= 120
    assert model["fold_brier_wins"] == 3
    assert model["activation_authorized"] is False
    assert validation["activation_authorized"] is False
    calibration = model["probability_calibration"]
    assert calibration["n"] == model["n"]
    assert calibration["populated_bins"] >= 2
    assert calibration["calibrator_fitted"] is False


def test_probability_calibration_reliability_bins_are_correct():
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from v9_backtest import _probability_calibration

    calibrated_pairs = [(0.70, 1.0 if i < 70 else 0.0) for i in range(100)]
    calibrated = _probability_calibration(calibrated_pairs)
    assert calibrated["status"] == "reliable_sample_descriptive"
    assert calibrated["n"] == 100
    assert calibrated["populated_bins"] == 1
    assert calibrated["expected_calibration_error"] == 0.0
    assert calibrated["bins"][0]["mean_predicted_probability"] == 0.7
    assert calibrated["bins"][0]["observed_gain_rate"] == 0.7
    assert calibrated["calibrator_fitted"] is False

    miscalibrated_pairs = [(0.70, 1.0 if i < 50 else 0.0) for i in range(100)]
    miscalibrated = _probability_calibration(miscalibrated_pairs)
    assert miscalibrated["expected_calibration_error"] == 0.2
    assert miscalibrated["calibration_bias_predicted_minus_observed"] == 0.2



def test_directional_probabilities_are_not_miscalibrated_against_operational_gain():
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from v9_backtest import chronological_registry_backtest
    predictions, outcomes = [], []
    for i in range(150):
        pid = f"ambiguous-{i}"
        predictions.append({"prediction_id": pid, "mode": "Ultra",
                            "predicted_at": f"2026-03-{(i//24)+1:02d}T{i%24:02d}:00:00+00:00",
                            "target": 20.0, "assurance": 5.0, "fiabilite": 10.0,
                            "model_output_schema": "directional_probability_v1",
                            "model_outputs": {"random_forest": 0.9}})
        outcomes.append({"prediction_id": pid, "mode": "Ultra",
                         "canonical_status": "gain" if i % 2 else "perte",
                         "max_cote": 8.0 if i % 2 else 1.2,
                         "verification_status": "user_feedback_recorded"})
    import datetime
    for i, (prediction, outcome) in enumerate(zip(predictions, outcomes)):
        start_dt = datetime.datetime(2026, 4, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(seconds=i * 120)
        end_dt = start_dt + datetime.timedelta(seconds=60)
        start, end = start_dt.isoformat(), end_dt.isoformat()
        prediction.update({"window_start_at": start, "window_end_at": end,
                           "window_duration_seconds": 60, "window_metadata_status": "valid",
                           "window_scope": "maximum_multiplier_observed_during_exact_window"})
        outcome.update({"window_start_at": start, "window_end_at": end,
                        "window_duration_seconds": 60, "window_metadata_status": "valid",
                        "window_scope": "maximum_multiplier_observed_during_exact_window",
                        "max_multiplier_source": "user_reported_window_maximum",
                        "max_multiplier_in_window": outcome["max_cote"], "operational_threshold": 5})
    report = chronological_registry_backtest(predictions, outcomes, minimum_holdout=2)
    mode = report["modes"]["ultra"]
    assert mode["model_comparison"] == "unavailable_no_model_outputs_with_matching_declared_outcome_semantics"
    assert mode["walk_forward_model_validation"]["status"] == "unavailable_no_semantically_matched_model_labels"
    assert report["calibration_target"]["unsupported_current_schema"] == "directional_probability_v1"
    assert report["safety"]["parameters_changed"] is False


def run_all_tests():
    tests = [value for name, value in globals().items()
             if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print(f"{len(tests)} tests passed")




def test_legacy_directional_backtest_requires_explicit_operational_schema():
    source = (Path(__file__).parent / "main.py").read_text(encoding="utf-8")
    start = source.index("def v6_backtest_directional_feedback(")
    end = source.index("\ndef v6_backtest_prediction_levels(", start)
    function_source = source[start:end]
    assert 'probability_schema != "operational_gain_probability_v1"' in function_source
    assert '"direction_probability_schema": "directional_probability_v1"' in source


def test_prediction_window_metadata_is_exactly_60_seconds():
    import ast, datetime
    main_path = Path(__file__).with_name("main.py")
    tree = ast.parse(main_path.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                and n.name == "_v9_prediction_window_metadata")
    namespace = {"datetime": datetime}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(main_path), "exec"), namespace)
    helper = namespace["_v9_prediction_window_metadata"]
    pred = datetime.datetime.fromisoformat("2026-11-26T12:30:00+01:00")
    meta = helper(pred, ("12:34:12", "12:35:12"))
    start = datetime.datetime.fromisoformat(meta["window_start_at"])
    end = datetime.datetime.fromisoformat(meta["window_end_at"])
    assert meta["window_metadata_status"] == "valid"
    assert meta["window_duration_seconds"] == 60
    assert (end - start).total_seconds() == 60
    assert start.strftime("%H:%M:%S") == "12:34:12"
    assert end.strftime("%H:%M:%S") == "12:35:12"
    assert meta["window_scope"] == "maximum_multiplier_observed_during_exact_window"


def test_prediction_window_metadata_handles_midnight_rollover():
    import ast, datetime
    main_path = Path(__file__).with_name("main.py")
    tree = ast.parse(main_path.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                and n.name == "_v9_prediction_window_metadata")
    namespace = {"datetime": datetime}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(main_path), "exec"), namespace)
    meta = namespace["_v9_prediction_window_metadata"](
        datetime.datetime.fromisoformat("2026-11-26T23:58:00+01:00"),
        ("23:59:30", "00:00:30"),
    )
    start = datetime.datetime.fromisoformat(meta["window_start_at"])
    end = datetime.datetime.fromisoformat(meta["window_end_at"])
    assert meta["window_metadata_status"] == "valid"
    assert start.date().isoformat() == "2026-11-26"
    assert end.date().isoformat() == "2026-11-27"
    assert (end - start).total_seconds() == 60


def test_prediction_and_outcome_registries_keep_the_exact_window_scope():
    source = (Path(__file__).with_name("main.py")).read_text(encoding="utf-8")
    assert '"window_start_at": result.get("window_start_at")' in source
    assert '"window_end_at": result.get("window_end_at")' in source
    assert '"window_duration_seconds": result.get("window_duration_seconds", 60)' in source
    assert '"max_multiplier_in_window": max_cote' in source
    assert '"max_multiplier_source": "user_reported_window_maximum"' in source


def test_operational_gain_uses_window_maximum_and_floor_assurance():
    import ast, math
    main_path = Path(__file__).with_name("main.py")
    tree = ast.parse(main_path.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                and n.name == "_v9_operational_feedback_status")
    namespace = {"math": math}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(main_path), "exec"), namespace)
    classify = namespace["_v9_operational_feedback_status"]
    assert classify(4.56, 3.99)["status"] == "perte"
    assert classify(4.56, 4.00)["status"] == "gain"
    assert classify(4.56, 4.80)["status"] == "gain"
    assert classify(4.00, 3.99)["threshold"] == 4
    assert classify(4.00, 4.00)["status"] == "gain"



def test_operational_gain_recalibration_uses_exact_60_second_window_and_stays_inactive():
    import sys, datetime
    sys.path.insert(0, str(Path(__file__).parent))
    from v9_backtest import operational_gain_probability_recalibration
    predictions, outcomes = [], []
    win_counts = [1, 1, 2, 3, 4]
    scores = [0.1, 0.3, 0.5, 0.7, 0.9]
    for block in range(10):
        for group, score in enumerate(scores):
            for repeat in range(5):
                i = block * 25 + group * 5 + repeat
                pid = f"cal-{i}"
                gain = repeat < win_counts[group]
                start_dt = datetime.datetime(2026, 11, 1, 12, i//60, i%60,
                                             tzinfo=datetime.timezone(datetime.timedelta(hours=1)))
                end_dt = start_dt + datetime.timedelta(seconds=60)
                start, end = start_dt.isoformat(), end_dt.isoformat()
                predictions.append({
                    "prediction_id": pid, "mode": "2X-10X",
                    "predicted_at": f"2026-11-01T11:{i//60:02d}:{i%60:02d}+01:00",
                    "assurance": 4.56, "target": 7.0, "fiabilite": 5.5,
                    "window_start_at": start, "window_end_at": end,
                    "window_duration_seconds": 60, "window_metadata_status": "valid",
                    "window_scope": "maximum_multiplier_observed_during_exact_window",
                    "model_output_schema": "directional_probability_v1",
                    "model_outputs": {"random_forest": score},
                })
                actual = 4.0 if gain else 2.5
                outcomes.append({
                    "prediction_id": pid, "mode": "2X-10X",
                    "canonical_status": "gain" if gain else "perte",
                    "max_cote": actual, "max_multiplier_in_window": actual,
                    "operational_threshold": 4,
                    "window_start_at": start, "window_end_at": end,
                    "window_duration_seconds": 60, "window_metadata_status": "valid",
                    "window_scope": "maximum_multiplier_observed_during_exact_window",
                    "max_multiplier_source": "user_reported_window_maximum",
                    "verification_status": "user_feedback_recorded",
                })
    report = operational_gain_probability_recalibration(predictions, outcomes)
    model = report["modes"]["2x-10x"]["models"]["random_forest"]
    assert report["target_event"] == "max_multiplier_in_exact_60_second_window >= floor(predicted_assurance)"
    assert model["n"] == 250
    assert model["train_n"] == 200 and model["holdout_n"] == 50
    assert model["calibrator_fitted"] is True
    assert model["calibrator_persisted"] is False
    assert model["live_probability_modified"] is False
    assert model["activation_authorized"] is False
    assert report["safety"]["model_weights_changed"] is False


def test_operational_gain_recalibration_rejects_invalid_or_mismatched_window_records():
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from v9_backtest import operational_gain_probability_recalibration
    prediction = {
        "prediction_id": "bad-window", "mode": "Ultra", "predicted_at": "2026-11-01T12:00:00+01:00",
        "assurance": 5.8, "window_start_at": "2026-11-01T12:01:00+01:00",
        "window_end_at": "2026-11-01T12:02:00+01:00", "window_duration_seconds": 60,
        "window_metadata_status": "invalid", "window_scope": "maximum_multiplier_observed_during_exact_window",
        "model_outputs": {"mlp": 0.7},
    }
    outcome = {
        "prediction_id": "bad-window", "mode": "Ultra", "canonical_status": "gain",
        "max_cote": 6.0, "max_multiplier_in_window": 6.0, "operational_threshold": 5,
        "window_start_at": prediction["window_start_at"], "window_end_at": prediction["window_end_at"],
        "window_duration_seconds": 60, "window_metadata_status": "invalid",
        "max_multiplier_source": "user_reported_window_maximum",
        "verification_status": "user_feedback_recorded",
    }
    report = operational_gain_probability_recalibration([prediction], [outcome])
    assert report["modes"] == {}
    assert report["rejected"]["invalid_window_or_threshold"] == 1
    assert report["safety"]["live_probability_modified"] is False


def test_per_model_probability_schema_compares_only_semantically_valid_models():
    import sys, datetime
    sys.path.insert(0, str(Path(__file__).parent))
    from v9_backtest import chronological_registry_backtest
    predictions, outcomes = [], []
    for i in range(60):
        pid = f"schema-{i}"
        gain = bool(i % 2)
        start_dt = datetime.datetime(2026, 5, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(seconds=i * 120)
        end_dt = start_dt + datetime.timedelta(seconds=60)
        start, end = start_dt.isoformat(), end_dt.isoformat()
        predictions.append({"prediction_id": pid, "mode": "2X-10X",
            "predicted_at": (start_dt - datetime.timedelta(seconds=60)).isoformat(),
            "target": 5.0, "assurance": 3.0, "fiabilite": 4.0,
            "model_outputs": {"random_forest": 0.9 if gain else 0.1, "direction_bayes": 0.99},
            "model_output_schema": "directional_probability_v1",
            "model_output_schemas": {"random_forest": "operational_gain_probability_v1",
                                     "direction_bayes": "directional_probability_v1"},
            "window_start_at": start, "window_end_at": end,
            "window_duration_seconds": 60, "window_metadata_status": "valid",
            "window_scope": "maximum_multiplier_observed_during_exact_window"})
        actual = 4.0 if gain else 2.0
        outcomes.append({"prediction_id": pid, "mode": "2X-10X",
            "canonical_status": "gain" if gain else "perte", "max_cote": actual,
            "max_multiplier_in_window": actual, "operational_threshold": 3,
            "verification_status": "user_feedback_recorded",
            "max_multiplier_source": "user_reported_window_maximum",
            "window_start_at": start, "window_end_at": end,
            "window_duration_seconds": 60, "window_metadata_status": "valid",
            "window_scope": "maximum_multiplier_observed_during_exact_window"})
    report = chronological_registry_backtest(predictions, outcomes, minimum_holdout=5)
    comparison = report["modes"]["2x-10x"]["model_comparison"]
    assert "random_forest" in comparison
    assert "direction_bayes" not in comparison
    assert comparison["random_forest"]["n"] == 12
    assert comparison["random_forest"]["beats_baseline_brier"] is True


def test_training_dataset_requires_explicit_operational_label_provenance():
    source = (Path(__file__).parent / "main.py").read_text(encoding="utf-8")
    assert 'else "operational_gain_floor_assurance_v1"' in source
    assert 'item.get("label_schema") != "operational_gain_floor_assurance_v1"' in source
    assert 'item.get("label_schema")' in source
    assert 'result.get("window_metadata_status") == "valid"' in source
    assert 'result.get("window_duration_seconds") == 60' in source


def test_linked_backtest_rejects_missing_or_invalid_exact_window():
    import sys, datetime
    sys.path.insert(0, str(Path(__file__).parent))
    from v9_backtest import chronological_registry_backtest
    start = "2026-06-01T12:00:00+00:00"
    end = "2026-06-01T12:01:00+00:00"
    prediction = {"prediction_id": "window-invalid", "mode": "Ultra",
        "predicted_at": "2026-06-01T11:59:00+00:00", "target": 20.0,
        "assurance": 5.5, "fiabilite": 10.0, "window_start_at": start,
        "window_end_at": end, "window_duration_seconds": 60,
        "window_metadata_status": "invalid",
        "window_scope": "maximum_multiplier_observed_during_exact_window"}
    outcome = {"prediction_id": "window-invalid", "mode": "Ultra",
        "canonical_status": "gain", "max_cote": 6.0, "max_multiplier_in_window": 6.0,
        "operational_threshold": 5, "verification_status": "user_feedback_recorded",
        "max_multiplier_source": "user_reported_window_maximum",
        "window_start_at": start, "window_end_at": end,
        "window_duration_seconds": 60, "window_metadata_status": "invalid",
        "window_scope": "maximum_multiplier_observed_during_exact_window"}
    report = chronological_registry_backtest([prediction], [outcome], minimum_holdout=1)
    assert report["modes"] == {}
    assert report["rejected_outcomes"]["invalid_or_mismatched_60s_window"] == 1

    from v9_backtest import _valid_operational_window
    prediction["window_metadata_status"] = "valid"
    outcome["window_metadata_status"] = "valid"
    outcome["directional_learning_eligible"] = False
    assert not _valid_operational_window(prediction, outcome)


def test_backtest_requires_real_timestamp_and_normalizes_mode_aliases():
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from v9_backtest import chronological_registry_backtest
    start = "2026-07-01T12:00:00+01:00"
    end = "2026-07-01T12:01:00+01:00"
    base_prediction = {"prediction_id": "no-time", "mode": "Grosse Cote",
        "target": 10.0, "assurance": 2.5, "fiabilite": 3.0,
        "window_start_at": start, "window_end_at": end,
        "window_duration_seconds": 60, "window_metadata_status": "valid",
        "window_scope": "maximum_multiplier_observed_during_exact_window"}
    base_outcome = {"prediction_id": "no-time", "mode": "grosse",
        "canonical_status": "gain", "max_cote": 2.5, "max_multiplier_in_window": 2.5,
        "operational_threshold": 2, "verification_status": "user_feedback_recorded",
        "max_multiplier_source": "user_reported_window_maximum",
        "window_start_at": start, "window_end_at": end,
        "window_duration_seconds": 60, "window_metadata_status": "valid",
        "window_scope": "maximum_multiplier_observed_during_exact_window"}
    report = chronological_registry_backtest([base_prediction], [base_outcome], minimum_holdout=1)
    assert report["modes"] == {}
    assert report["rejected_outcomes"]["invalid_or_missing_prediction_timestamp"] == 1

    base_prediction["predicted_at"] = "2026-07-01T11:59:00+01:00"
    report = chronological_registry_backtest([base_prediction], [base_outcome], minimum_holdout=1)
    assert "grosse" in report["modes"]
    assert report["modes"]["grosse"]["n_linked"] == 1



def test_training_rows_are_sorted_by_real_feedback_timestamp_not_pickle_order():
    import ast, datetime, math
    source_path = Path(__file__).with_name("main.py")
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                and n.name == "_v9_chronological_training_rows")
    namespace = {"datetime": datetime, "math": math, "training_dataset": []}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source_path), "exec"), namespace)
    rows = [
        {"sample_id": "later", "prediction_id": "p-later", "created_at": "2026-08-01T12:02:00+00:00",
         "label_schema": "operational_gain_floor_assurance_v1"},
        {"sample_id": "earlier", "prediction_id": "p-earlier", "created_at": "2026-08-01T12:01:00+00:00",
         "label_schema": "operational_gain_floor_assurance_v1"},
        {"sample_id": "bad-time", "prediction_id": "p-bad", "created_at": "not-a-date",
         "label_schema": "operational_gain_floor_assurance_v1"},
        {"sample_id": "legacy", "prediction_id": "p-legacy", "created_at": "2026-08-01T12:00:00+00:00",
         "label_schema": "legacy_unknown"},
    ]
    ordered = namespace["_v9_chronological_training_rows"](rows)
    assert [row["sample_id"] for row in ordered] == ["earlier", "later"]


def test_all_ml_training_paths_use_provenance_and_chronological_rows():
    source = (Path(__file__).parent / "main.py").read_text(encoding="utf-8")
    assert "_v9_chronological_training_rows(samples, limit=5000)" in source
    assert "chronological_rows = _v9_chronological_training_rows(dataset, limit=500)" in source
    assert "for item in _v9_chronological_training_rows(training_dataset, limit=5000)" in source
    assert "_v9_chronological_training_rows(training_dataset, limit=500)" in source


def test_legacy_feedback_without_exact_window_is_excluded_from_level_calibration():
    import ast, datetime, math
    main_path = Path(__file__).with_name("main.py")
    tree = ast.parse(main_path.read_text(encoding="utf-8"))
    wanted = {"_v9_absolute_empirical_level_calibration", "_v6_percentile",
              "_v9_feedback_window_is_valid", "_v9_unique_valid_feedback_rows"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    samples = [{"mode": "2X-10X", "status": "gain", "max_cote_reached": 8.0} for _ in range(100)]
    namespace = {"feedback_samples": samples, "_safe_float": lambda v, d=0.0: float(v) if v is not None else d,
                 "clamp": lambda v, lo, hi: max(lo, min(hi, v)), "math": math, "datetime": datetime}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(main_path), "exec"), namespace)
    report = namespace["_v9_absolute_empirical_level_calibration"]("2X-10X")
    assert report["status"] == "insufficient_data"
    assert report["samples"] == 0


def test_feedback_sample_schema_persists_exact_window_provenance():
    source = (Path(__file__).parent / "main.py").read_text(encoding="utf-8")
    for field in ("window_start_at", "window_end_at", "window_duration_seconds",
                  "window_metadata_status", "window_scope", "max_multiplier_source"):
        assert field in source
    assert "def _v9_unique_valid_feedback_rows(source)" in source
    assert 'prediction.get("pred_time")' in source
    assert 'record.get("prediction_id") or prediction.get("prediction_id")' in source
    assert 'record.get("directional_learning_eligible") is False' in source
    assert 'sample.directional_learning_eligible = directional_feedback_eligible' in source
    assert "for sample in _v9_unique_valid_feedback_rows(feedback_samples)" in source
    assert "definitive_result = directional_feedback_eligible" in source
    assert '"directional_learning_eligible": directional_feedback_eligible' in source



def test_ensemble_weights_use_only_explicitly_eligible_current_feedback_schema():
    import ast, math, time, datetime
    main_path = Path(__file__).with_name("main.py")
    tree = ast.parse(main_path.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                and n.name == "_v6_feedback_engine_weights")
    eligible = {
        "directional_learning_eligible": True,
        "window_metadata_status": "valid",
        "window_duration_seconds": 60,
        "window_scope": "maximum_multiplier_observed_during_exact_window",
        "max_multiplier_source": "user_reported_window_maximum",
        "prediction_id": "p",
        "pred_time": "2026-01-01T12:00:00+00:00",
        "window_start_at": "2026-01-01T12:00:00+00:00",
        "window_end_at": "2026-01-01T12:01:00+00:00",
    }
    rows = []
    for i in range(12):
        rows.append({**eligible, "mode": "2X-10X", "prediction_id": f"p{i}",
                     "learning_status": "gain" if i % 2 else "perte",
                     "ensemble_signals": {"markov": 1.0 if i % 2 else 0.0}})
    # These records must not affect the sample count: one is not eligible,
    # the other has no explicit eligibility flag (legacy ambiguity).
    rows.append({**eligible, "mode": "2X-10X", "prediction_id": "bad1",
                 "directional_learning_eligible": False, "status": "gain",
                 "ensemble_signals": {"markov": 1.0}})
    legacy = dict(eligible)
    legacy.pop("directional_learning_eligible")
    rows.append({**legacy, "mode": "2X-10X", "prediction_id": "bad2",
                 "status": "gain", "ensemble_signals": {"markov": 1.0}})
    namespace = {
        "feedback_history": rows,
        "V6_ENSEMBLE_MIN_SAMPLES": 12,
        "V6_ENSEMBLE_MAX_HISTORY": 5000,
        "V6_ENSEMBLE_RECENCY_HALF_LIFE": 30.0,
        "_v9_feedback_window_is_valid": lambda r: (
            r.get("window_metadata_status") == "valid"
            and r.get("window_duration_seconds") == 60
            and r.get("window_scope") == "maximum_multiplier_observed_during_exact_window"
            and r.get("max_multiplier_source") == "user_reported_window_maximum"
            and bool(r.get("prediction_id"))
            and bool(r.get("window_start_at")) and bool(r.get("window_end_at"))
        ),
        "_v6_norm_signal": lambda x, default=.5: max(0., min(1., float(x))) if x is not None else default,
        "clamp": lambda x, lo, hi: max(lo, min(hi, x)),
        "time": time, "math": math, "datetime": datetime,
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(main_path), "exec"), namespace)
    weights, count = namespace["_v6_feedback_engine_weights"]("2X-10X")
    assert count == 12
    assert abs(sum(weights.values()) - 1.0) < 1e-9


def test_historical_assurance_reliability_calibration_requires_60_and_caps_blend_at_30pct():
    import ast, math, datetime
    main_path = Path(__file__).with_name("main.py")
    tree = ast.parse(main_path.read_text(encoding="utf-8"))
    wanted = {"_v6_historical_level_ratios", "_v6_percentile",
              "_v9_feedback_window_is_valid", "_v9_unique_valid_feedback_rows"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    valid = {
        "directional_learning_eligible": True,
        "window_metadata_status": "valid", "window_duration_seconds": 60,
        "window_scope": "maximum_multiplier_observed_during_exact_window",
        "max_multiplier_source": "user_reported_window_maximum",
        "window_start_at": "2026-01-01T12:00:00+00:00",
        "window_end_at": "2026-01-01T12:01:00+00:00",
        "prediction_datetime": "2026-01-01T12:00:00+00:00",
    }
    samples = [{**valid, "prediction_id": f"p{i}", "mode": "2X-10X",
                "status": "gain" if i % 2 else "perte", "predicted_target": 5.0,
                "max_cote_reached": 2.0 + (i % 20) / 10.0}
               for i in range(60)]
    namespace = {
        "feedback_samples": samples,
        "_safe_float": lambda value, default=0.0: float(value) if value is not None else default,
        "clamp": lambda value, low, high: max(low, min(high, value)),
        "math": math, "datetime": datetime,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(main_path), "exec"), namespace)
    calibrate = namespace["_v6_historical_level_ratios"]
    assert calibrate("2X-10X", minimum_samples=60)["status"] == "calibrated"
    assert calibrate("Grosse Cote", minimum_samples=60)["status"] == "insufficient_data"
    source = main_path.read_text(encoding="utf-8")
    assert 'historical_weight = min(.30, .10 + max(0, historical["n"] - 60) / 250.0)' in source



def test_local_registry_backfill_to_postgres_is_idempotent_and_non_overwriting():
    with tempfile.TemporaryDirectory() as d:
        r = EventRegistry(d)
        r.record_prediction({"prediction_id": "recovery-test"})
        r.database_url = "postgresql://test"
        executed = []

        class FakeCursor:
            def __init__(self, inserted):
                self.inserted = inserted
            def fetchone(self):
                return ("event",) if self.inserted else None

        class FakeConnection:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def execute(self, sql, params=None):
                executed.append((sql, params))
                # Simulate the unique constraint: first insert succeeds,
                # second is ignored by ON CONFLICT DO NOTHING.
                is_insert = "INSERT INTO public.lj_event_registry" in sql
                return FakeCursor(is_insert and sum(
                    1 for query, _ in executed if "INSERT INTO public.lj_event_registry" in query
                ) == 1)

        r._ensure_schema = lambda: None
        r._connect = lambda: FakeConnection()
        first = r.sync_local_to_postgres()
        second = r.sync_local_to_postgres()
        assert first == {"status": "ok", "scanned": 1, "inserted": 1}
        assert second == {"status": "ok", "scanned": 1, "inserted": 0}
        inserts = [sql for sql, _ in executed if "INSERT INTO public.lj_event_registry" in sql]
        assert len(inserts) == 2
        assert all("ON CONFLICT (registry_type,event_id) DO NOTHING" in sql for sql in inserts)


if __name__ == "__main__":
    run_all_tests()
