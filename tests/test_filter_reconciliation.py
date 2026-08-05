import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from graphs.nodes.news_filter_node import (
    _build_filter_failure_exclusions,
    _extract_llm_groups,
    _reconcile_filter_results,
    _validate_and_finalize_filter_results,
)


def main():
    inputs = [
        {"title": "A", "url": "https://example.com/a", "authors": "Alice"},
        {"title": "B", "url": "https://example.com/b"},
        {"title": "C", "url": "https://example.com/c"},
    ]
    selected, excluded = _reconcile_filter_results(
        inputs,
        [
            {"url": "https://example.com/a", "relevance_score": 0.9},
            {"url": "https://unknown.example/x", "relevance_score": 1.0},
            {"url": "https://example.com/a", "relevance_score": 0.8},
        ],
        [{"url": "https://example.com/b", "reason": "相关度低"}],
    )

    assert [item["url"] for item in selected] == ["https://example.com/a"]
    assert selected[0]["authors"] == "Alice"
    assert {item["url"] for item in excluded} == {
        "https://example.com/b", "https://example.com/c"
    }
    missing = next(item for item in excluded if item["url"].endswith("/c"))
    assert missing["relevance_score"] == 0.0
    assert missing["reason"] == "模型未返回判定"
    assert len(selected) + len(excluded) == len(inputs)

    degraded = _build_filter_failure_exclusions(inputs, 0.6)
    assert len(degraded) == len(inputs)
    assert all(item["relevance_score"] < 0.6 for item in degraded)
    assert all("未取得可信评分" in item["reason"] for item in degraded)

    # 严格结构校验：旧式数组返回不再被接受。
    try:
        _extract_llm_groups([])
        raise AssertionError("列表结构应被拒绝")
    except ValueError:
        pass
    groups = _extract_llm_groups({"selected": [], "excluded": []})
    assert groups == ([], [])

    many_inputs = [
        {"title": f"N{i}", "url": f"https://example.com/n{i}"}
        for i in range(13)
    ]
    model_selected = [
        {"url": item["url"], "relevance_score": 0.7 + i * 0.01, "reason": ""}
        for i, item in enumerate(many_inputs[:11])
    ]
    # 非数值评分必须逐条筛除；模型漏掉的最后一条也必须进入筛除集合。
    model_selected.append({"url": many_inputs[11]["url"], "relevance_score": "0.95"})
    final_selected, final_excluded = _validate_and_finalize_filter_results(
        many_inputs, model_selected, [], min_score=0.6, max_selected=10)
    assert len(final_selected) == 10
    assert [item["relevance_score"] for item in final_selected] == sorted(
        [item["relevance_score"] for item in final_selected], reverse=True)
    assert all(item["relevance_score"] >= 0.6 for item in final_selected)
    assert len(final_selected) + len(final_excluded) == len(many_inputs)
    assert any(item["reason"] == "超出本期名额" for item in final_excluded)
    assert any(item["reason"] == "评分无效" for item in final_excluded)
    assert all(str(item["reason"]).strip() for item in final_selected + final_excluded)
    print("filter reconciliation tests passed")


if __name__ == "__main__":
    main()
