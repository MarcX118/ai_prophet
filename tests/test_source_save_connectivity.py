import pytest

import main


def test_repeated_connectivity_failures_are_shown_once():
    detail = main._source_failure_detail([
        "https://example.com/feed: 连接超时",
        "https://example.com/feed: 连接超时",
    ])

    assert detail == "https://example.com/feed: 连接超时"


@pytest.mark.asyncio
async def test_add_source_rejects_failed_connectivity(monkeypatch):
    request = main.NewsSourceRequest(name="bad", url="https://bad.test/feed", source_type="rss")

    async def failed(_req):
        return {"success": False, "message": "连接超时"}

    monkeypatch.setattr(main, "_test_news_source_connectivity", failed)
    with pytest.raises(main.HTTPException, match="连通性测试未通过"):
        await main.api_add_news_source(request, {"role": "admin"})


@pytest.mark.asyncio
async def test_update_source_rejects_failed_connectivity(monkeypatch):
    request = main.NewsSourceRequest(name="bad", url="https://bad.test/feed", source_type="rss")

    async def failed(_req):
        return {"success": False, "message": "格式错误"}

    monkeypatch.setattr(main, "_test_news_source_connectivity", failed)
    with pytest.raises(main.HTTPException, match="连通性测试未通过"):
        await main.api_update_news_source(1, request, {"role": "admin"})
