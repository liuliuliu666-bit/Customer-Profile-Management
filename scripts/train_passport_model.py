"""在授权本机数据上训练护照二分类模型并导出 ONNX。

脚本只读取 SQLite 中已缓存的 OCR 行与当前类型标签，不输出个人值、不访问网络。
训练结果写到 --output 指定目录的 passport_classifier.onnx 和 passport_classifier.json；
模型文件由部署脚本复制到 /srv/models，原始数据和特征不进入 Git。
"""
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import argparse
import json
from pathlib import Path
import sqlite3
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.services import document_type_model as feature_model  # noqa: E402

NEGATIVE_KINDS = {
    "articles", "application_notice", "ein_notice", "ssn_record", "credit_report",
    "person_photo", "license", "license_back", "registration", "statement",
}


def load_samples(data_root):
    db_path = Path(data_root) / "cases.sqlite3"
    groups = {}
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        rows = db.execute("""
            SELECT d.id, d.digest, d.filename, d.cached, c.deleted_at, c.result
            FROM documents d JOIN cases c ON c.case_no=d.case_no
            WHERE d.cached IS NOT NULL
        """).fetchall()
    for doc_id, digest, filename, cached_json, deleted_at, result_json in rows:
        if not digest:
            continue
        try:
            result = json.loads(result_json or "{}")
            meta = result.get("documents", {}).get(str(doc_id), {})
            kind = meta.get("doc_type")
            if kind not in NEGATIVE_KINDS and kind != "passport":
                continue
            raw = json.loads(cached_json or "{}").get("rows") or []
            if not raw:
                continue
            label = 1 if kind == "passport" else 0
        except (TypeError, ValueError):
            continue
        score = sum(len(str(item[0])) for item in raw if item)
        entry = groups.setdefault(digest, {
            "active": Counter(), "all": Counter(), "best_score": -1, "rows": None, "filename": "",
        })
        entry["all"][label] += 1
        if deleted_at is None:
            entry["active"][label] += 1
        if score > entry["best_score"]:
            entry.update(best_score=score, rows=raw, filename=filename or "")

    features, labels, digests = [], [], []
    conflicts = 0
    for digest, entry in groups.items():
        counts = entry["active"] if entry["active"] else entry["all"]
        if len(counts) != 1:
            conflicts += 1
            continue
        label = next(iter(counts))
        features.append(feature_model.feature_vector(entry["rows"]))
        labels.append(label)
        digests.append(digest)
    return np.stack(features).astype(np.float32), np.asarray(labels, dtype=np.float32), conflicts


def split_indices(labels, seed):
    rng = np.random.default_rng(seed)
    train, validation, holdout = [], [], []
    for label in (0, 1):
        indices = np.where(labels == label)[0]
        rng.shuffle(indices)
        count = len(indices)
        if count < 3:
            raise ValueError(f"not enough samples for label {label}: {count}")
        n_validation = max(1, round(count * .15))
        n_holdout = max(1, round(count * .15))
        n_train = count - n_validation - n_holdout
        train.extend(indices[:n_train].tolist())
        validation.extend(indices[n_train:n_train + n_validation].tolist())
        holdout.extend(indices[n_train + n_validation:].tolist())
    return np.asarray(train), np.asarray(validation), np.asarray(holdout)


def sigmoid(values):
    return 1.0 / (1.0 + np.exp(-np.clip(values, -30.0, 30.0)))


def train_logistic(features, labels, *, seed, epochs, learning_rate, l2):
    rng = np.random.default_rng(seed)
    dimension = features.shape[1]
    weights = np.zeros(dimension, dtype=np.float32)
    bias = np.float32(0.0)
    negatives = max(1, int((labels == 0).sum()))
    positives = max(1, int((labels == 1).sum()))
    positive_weight = float(min(12.0, negatives / positives))
    sample_weights = np.where(labels == 1, positive_weight, 1.0).astype(np.float32)

    first_moment = np.zeros_like(weights)
    second_moment = np.zeros_like(weights)
    bias_moment = 0.0
    bias_second = 0.0
    beta1, beta2, epsilon = .9, .999, 1e-8
    total = max(1, len(labels))
    for step in range(1, epochs + 1):
        logits = features @ weights + bias
        probabilities = sigmoid(logits)
        errors = (probabilities - labels) * sample_weights
        gradient_weights = (features.T @ errors) / total + l2 * weights
        gradient_bias = float(errors.mean())
        first_moment = beta1 * first_moment + (1 - beta1) * gradient_weights
        second_moment = beta2 * second_moment + (1 - beta2) * np.square(gradient_weights)
        bias_moment = beta1 * bias_moment + (1 - beta1) * gradient_bias
        bias_second = beta2 * bias_second + (1 - beta2) * gradient_bias * gradient_bias
        corrected_weights = first_moment / (1 - beta1 ** step)
        corrected_second = second_moment / (1 - beta2 ** step)
        weights -= learning_rate * corrected_weights / (np.sqrt(corrected_second) + epsilon)
        bias = np.float32(bias - learning_rate * (bias_moment / (1 - beta1 ** step)) /
                          (np.sqrt(bias_second / (1 - beta2 ** step)) + epsilon))
        if step % 100 == 0:
            loss = float(np.mean(sample_weights * (
                np.maximum(logits, 0) - logits * labels + np.log1p(np.exp(-np.abs(logits)))
            )) + .5 * l2 * float(np.dot(weights, weights)))
            print(f"EPOCH {step} LOSS {loss:.6f}", flush=True)
    return weights, float(bias), positive_weight


def metrics(labels, probabilities, threshold):
    predicted = probabilities >= threshold
    actual = labels >= .5
    tp = int(np.sum(predicted & actual))
    fp = int(np.sum(predicted & ~actual))
    fn = int(np.sum(~predicted & actual))
    tn = int(np.sum(~predicted & ~actual))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "precision": round(precision, 4),
            "recall": round(recall, 4), "f1": round(f1, 4), "threshold": round(float(threshold), 4)}


def choose_threshold(labels, probabilities):
    positives = probabilities[labels >= .5]
    negatives = probabilities[labels < .5]
    if len(positives) and len(negatives) and float(positives.min()) > float(negatives.max()):
        return float(np.clip((float(positives.min()) + float(negatives.max())) / 2, .55, .95))
    candidates = []
    negatives_count = max(1, len(negatives))
    for threshold in np.arange(.05, .96, .01):
        item = metrics(labels, probabilities, float(threshold))
        precision_ok = item["precision"] >= .98 and item["fp"] <= max(1, int(negatives_count * .01))
        rank = (int(precision_ok), item["f1"], item["recall"], item["precision"], -abs(float(threshold) - .8))
        candidates.append((rank, float(threshold)))
    return max(candidates)[1]


def export_onnx(weights, bias, output_path):
    import onnx
    from onnx import TensorProto, helper

    weight_tensor = np.asarray(weights, dtype=np.float32).reshape(-1, 1)
    bias_tensor = np.asarray([bias], dtype=np.float32)
    graph = helper.make_graph(
        [
            helper.make_node("MatMul", ["features", "weight"], ["logit"]),
            helper.make_node("Add", ["logit", "bias"], ["score"]),
            helper.make_node("Sigmoid", ["score"], ["probability"]),
        ],
        "passport_binary_logistic",
        [helper.make_tensor_value_info("features", TensorProto.FLOAT, [1, feature_model.FEATURE_DIM])],
        [helper.make_tensor_value_info("probability", TensorProto.FLOAT, [1, 1])],
        [
            helper.make_tensor("weight", TensorProto.FLOAT, list(weight_tensor.shape), weight_tensor.ravel().tolist()),
            helper.make_tensor("bias", TensorProto.FLOAT, [1], bias_tensor.tolist()),
        ],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
    model.ir_version = 7
    onnx.checker.check_model(model)
    onnx.save(model, output_path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", default="/srv/bond-profile-data")
    parser.add_argument("--output", required=True)
    parser.add_argument("--seed", type=int, default=20261218)
    parser.add_argument("--epochs", type=int, default=600)
    parser.add_argument("--learning-rate", type=float, default=.025)
    parser.add_argument("--l2", type=float, default=1e-4)
    args = parser.parse_args()

    features, labels, conflicts = load_samples(args.data_root)
    print("SAMPLES", {"total": len(labels), "passport": int(labels.sum()),
                      "non_passport": int((labels == 0).sum()), "conflicts_removed": conflicts}, flush=True)
    train_index, validation_index, holdout_index = split_indices(labels, args.seed)
    print("SPLIT", {"train": len(train_index), "validation": len(validation_index),
                    "holdout": len(holdout_index)}, flush=True)
    weights, bias, positive_weight = train_logistic(
        features[train_index], labels[train_index], seed=args.seed,
        epochs=args.epochs, learning_rate=args.learning_rate, l2=args.l2,
    )
    validation_probability = sigmoid(features[validation_index] @ weights + bias)
    holdout_probability = sigmoid(features[holdout_index] @ weights + bias)
    threshold = choose_threshold(labels[validation_index], validation_probability)
    validation_metrics = metrics(labels[validation_index], validation_probability, threshold)
    holdout_metrics = metrics(labels[holdout_index], holdout_probability, threshold)
    print("VALIDATION", json.dumps(validation_metrics), flush=True)
    print("HOLDOUT", json.dumps(holdout_metrics), flush=True)

    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    model_path = output / feature_model.MODEL_NAME
    temp_path = output / (feature_model.MODEL_NAME + ".tmp")
    export_onnx(weights, bias, temp_path)
    temp_path.replace(model_path)
    digest = sha256(model_path.read_bytes()).hexdigest()
    metadata = {
        "model": "passport_binary",
        "version": feature_model.MODEL_VERSION,
        "model_file": feature_model.MODEL_NAME,
        "model_sha256": digest,
        "feature_dim": feature_model.FEATURE_DIM,
        "hash_dim": feature_model.HASH_DIM,
        "layout_feature_count": feature_model.LAYOUT_FEATURES,
        "layout_weight": feature_model.LAYOUT_WEIGHT,
        "threshold": round(float(threshold), 4),
        "training": {
            "total": len(labels), "passport": int(labels.sum()),
            "non_passport": int((labels == 0).sum()), "conflicts_removed": conflicts,
            "train": len(train_index), "validation": len(validation_index), "holdout": len(holdout_index),
            "positive_weight": round(positive_weight, 4), "seed": args.seed,
            "epochs": args.epochs, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        },
        "validation": validation_metrics,
        "holdout": holdout_metrics,
    }
    metadata_path = output / "passport_classifier.json"
    temp_metadata = output / "passport_classifier.json.tmp"
    temp_metadata.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp_metadata.replace(metadata_path)
    print("MODEL_WRITTEN", model_path, "SHA256", digest, flush=True)


if __name__ == "__main__":
    main()
