"""Regression check on the last retrieval evaluation (scripts/eval_retrieval.py).

Fails when a system drops below the thresholds in settings.yaml (evaluation.thresholds), or when the
reranker or the graph make results clearly worse. Skipped until an evaluation has been run.
"""
import json

import pytest

from open_intelligence import settings

CONFIG = settings.load_config()["evaluation"]
LATEST = settings.ROOT / CONFIG["results_dir"] / "retrieval_latest.json"

pytestmark = pytest.mark.skipif(not LATEST.exists(), reason="run scripts/eval_retrieval.py first")


@pytest.fixture(scope="module")
def summary():
    return json.loads(LATEST.read_text())["summary"]


@pytest.mark.parametrize("system,metric,minimum",
                         [(s, m, v) for s, ms in CONFIG["thresholds"].items() for m, v in ms.items()])
def test_threshold(summary, system, metric, minimum):
    if system not in summary:
        pytest.skip(f"{system} was not evaluated")
    assert summary[system][metric] >= minimum, f"{system} {metric}={summary[system][metric]} < {minimum}"


def test_reranker_does_not_hurt(summary):
    if not {"hybrid", "hybrid+rerank"} <= set(summary):
        pytest.skip("needs hybrid and hybrid+rerank")
    assert summary["hybrid+rerank"]["mrr"] >= summary["hybrid"]["mrr"] - 0.05


def test_graph_does_not_hurt(summary):
    if not {"vector+rerank", "hybrid+rerank"} <= set(summary):
        pytest.skip("needs vector+rerank and hybrid+rerank")
    assert summary["hybrid+rerank"]["recall@10"] >= summary["vector+rerank"]["recall@10"] - 0.05