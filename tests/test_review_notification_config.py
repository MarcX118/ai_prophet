from pathlib import Path

from graphs.nodes.wechat_push_node import _build_review_alert_card


ROOT = Path(__file__).resolve().parents[1]


def test_review_notification_uses_only_canonical_environment_variable():
    source_files = [
        ROOT / "src" / "scheduler.py",
        ROOT / "src" / "graphs" / "nodes" / "wechat_push_node.py",
        ROOT / "src" / "utils" / "alert.py",
        ROOT / "docker-entrypoint.sh",
        ROOT / ".env.example",
    ]
    source = "\n".join(path.read_text(encoding="utf-8") for path in source_files)

    assert "WECHAT_REVIEW_URL" in source
    assert "REVIEW_WEBHOOK_URL" not in source


def test_review_card_links_to_login_then_review_page(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://prophet.example.com")

    card = _build_review_alert_card({
        "id": 42,
        "title_cn": "待审核内容",
        "audit_level": "存疑",
        "audit_reason": "需要人工确认",
    })

    assert "立即登录并处理审核" in card
    assert (
        "https://prophet.example.com/login.html"
        "?next=%2Findex.html%3Fpage%3Dreview"
    ) in card
