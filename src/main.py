"""
AI先知情报助手 - FastAPI 后端主服务
提供用户认证、审核、敏感词管理、资讯源配置、论文精析、文件下载等API
"""
import os
import json
import uuid
import logging
import shutil
import re
from io import BytesIO
from datetime import datetime
from contextlib import asynccontextmanager
from typing import Optional, List

from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Depends, Request, Response, BackgroundTasks
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from pypdf import PdfReader

import database
from scheduler import start_scheduler, stop_scheduler

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

DATA_DIR = os.getenv("DATA_DIR", "/data")
SENSITIVE_WORD_CATEGORIES = database.SENSITIVE_WORD_CATEGORIES


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


# ========== Pydantic 模型 ==========

class LoginRequest(BaseModel):
    username: str
    password: str


class RegisterRequest(BaseModel):
    username: str
    password: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class ReviewAction(BaseModel):
    action: str = Field(..., description="approve/reject")
    comment: str = ""


class SensitiveWordRequest(BaseModel):
    word: str
    category: str = "general"


class NewsSourceRequest(BaseModel):
    name: str
    url: str
    source_type: str = "rss"
    category: str = "general"


def _validate_sensitive_category(category: str) -> str:
    normalized = category.strip().lower()
    if normalized not in SENSITIVE_WORD_CATEGORIES:
        raise HTTPException(status_code=400, detail="无效的敏感词分类")
    return normalized


def _extract_pdf_text(content: bytes) -> str:
    """从上传字节中提取PDF正文，预检失败时禁止进入任务队列。"""
    try:
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted:
            raise ValueError("PDF已加密")
        return "\n".join(page.extract_text() or "" for page in reader.pages).strip()
    except Exception as error:
        raise HTTPException(status_code=400, detail=f"PDF内容无法解析：{error}") from error


class ContentTagRequest(BaseModel):
    name: str
    dimension: str
    keywords: List[str] = []


class NewsSourceOrderRequest(BaseModel):
    source_ids: List[int]


class CollectionScheduleRequest(BaseModel):
    enabled: bool = True
    mode: str = "interval"
    interval_minutes: int = 60
    time: str = "09:00"
    weekday: int = 0
    run_at: str = ""


class ReportScheduleRequest(BaseModel):
    enabled: bool = True
    mode: str = "weekdays"
    time: str = "09:00"
    weekday: int = 0
    run_at: str = ""


class UserRoleUpdate(BaseModel):
    user_id: int
    role: str


# ========== 认证依赖 ==========

def get_current_user(request: Request) -> dict:
    """从cookie获取当前登录用户"""
    token = request.cookies.get("session_token") or request.headers.get("Authorization", "").replace("Bearer ", "")
    user = database.validate_session(token)
    if not user:
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    return user


def require_role(*roles: str):
    """角色检查依赖"""
    def checker(user: dict = Depends(get_current_user)) -> dict:
        if user["role"] not in roles:
            raise HTTPException(status_code=403, detail="权限不足")
        return user
    return checker


# ========== Lifespan ==========

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 初始化数据库
    database.init_database()
    # 启动定时任务
    start_scheduler()
    logger.info("AI先知情报助手服务启动")
    yield
    stop_scheduler()
    logger.info("AI先知情报助手服务停止")


# JSON响应显式声明UTF-8：部分内嵌浏览器（如企微webview）对无charset的JSON会用错编码渲染中文
class UTF8JSONResponse(JSONResponse):
    media_type = "application/json; charset=utf-8"


app = FastAPI(title="AI先知情报助手", lifespan=lifespan,
              default_response_class=UTF8JSONResponse)

# 错误响应(HTTPException)不走默认响应类，需单独接管以带上charset
from starlette.exceptions import HTTPException as StarletteHTTPException


@app.exception_handler(StarletteHTTPException)
async def _http_exception_utf8(request: Request, exc: StarletteHTTPException):
    return UTF8JSONResponse({"detail": exc.detail}, status_code=exc.status_code,
                            headers=getattr(exc, "headers", None))

# 默认仅允许同源访问；确有跨域前端时，通过逗号分隔的 CORS_ORIGINS 显式放行。
_cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ========== 健康检查 ==========

@app.get("/api/health")
async def health_check():
    """检查应用、数据库和持久化目录；不依赖外部 LLM/资讯源。"""
    checks = {"database": False, "storage": False}
    details = {}
    try:
        checks["database"] = database.check_database_health()
    except Exception as exc:
        details["database"] = str(exc)[:200]
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        usage = shutil.disk_usage(DATA_DIR)
        checks["storage"] = os.access(DATA_DIR, os.W_OK) and usage.free >= 10 * 1024 * 1024
        details["storage_free_mb"] = round(usage.free / 1024 / 1024, 1)
    except Exception as exc:
        details["storage"] = str(exc)[:200]
    healthy = all(checks.values())
    payload = {
        "status": "ok" if healthy else "degraded",
        "time": datetime.now().isoformat(),
        "checks": checks,
        "details": details,
    }
    return UTF8JSONResponse(payload, status_code=200 if healthy else 503)


@app.get("/api/config/public")
async def public_config():
    """前端可安全读取的公开功能开关。"""
    return {"allow_registration": _env_bool("ALLOW_REGISTRATION", True)}


# ========== 认证API ==========

@app.post("/api/auth/login")
async def api_login(request: LoginRequest, response: Response):
    user = database.authenticate_user(request.username.strip(), request.password)
    if not user:
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    token = database.create_session(user["id"])
    # SESSION_COOKIE_SECURE=1 时启用 Secure 属性（HTTPS 部署场景）
    response.set_cookie(
        key="session_token", value=token,
        max_age=7*24*3600, httponly=True, samesite="lax",
        secure=os.getenv("SESSION_COOKIE_SECURE", "") in ("1", "true", "yes"),
    )
    return {"success": True, "user": user}


@app.post("/api/auth/register")
async def api_register(request: RegisterRequest):
    if not _env_bool("ALLOW_REGISTRATION", True):
        raise HTTPException(status_code=403, detail="系统已关闭公开注册，请联系管理员")
    username = request.username.strip()
    if len(username) < 2:
        raise HTTPException(status_code=400, detail="用户名至少2个字符")
    if len(request.password) < 8:
        raise HTTPException(status_code=400, detail="密码至少8位")
    user = database.register_user(username, request.password, role="individual")
    if not user:
        raise HTTPException(status_code=409, detail="用户名已存在")
    return {"success": True, "user": {"id": user["id"], "username": user["username"], "role": user["role"]}}


@app.post("/api/auth/logout")
async def api_logout(response: Response, user: dict = Depends(get_current_user)):
    response.delete_cookie(key="session_token")
    return {"success": True}


@app.get("/api/auth/me")
async def api_me(user: dict = Depends(get_current_user)):
    return {"success": True, "user": user}


@app.post("/api/auth/change-password")
async def api_change_password(
    request: ChangePasswordRequest,
    response: Response,
    user: dict = Depends(get_current_user),
):
    if len(request.new_password) < 8:
        raise HTTPException(status_code=400, detail="新密码至少8位")
    if request.new_password == request.current_password:
        raise HTTPException(status_code=400, detail="新密码不能与当前密码相同")
    if not database.change_password(user["id"], request.current_password, request.new_password):
        raise HTTPException(status_code=400, detail="当前密码错误")
    response.delete_cookie(key="session_token")
    return {"success": True, "message": "密码已修改，请重新登录"}


# ========== 看板统计 ==========

@app.get("/api/dashboard/stats")
async def api_dashboard_stats(user: dict = Depends(require_role("admin", "super_admin"))):
    return database.get_dashboard_stats()


# ========== 手动触发（管理员） ==========

@app.post("/api/admin/trigger/daily-news")
async def api_trigger_daily_news(
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_role("admin", "super_admin")),
):
    """管理员手动触发一次早报推送（在后台异步执行，不阻塞请求）"""
    import scheduler as _scheduler

    def _run():
        try:
            _scheduler._do_daily_news()
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(f"手动触发早报失败: {e}", exc_info=True)

    background_tasks.add_task(_run)
    return {
        "success": True,
        "message": "早报任务已加入后台队列，完成后可在看板/历史早报查看。",
        "triggered_by": user["username"],
    }


@app.post("/api/admin/trigger/incremental-collect")
async def api_trigger_incremental_collect(
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_role("admin", "super_admin")),
):
    """管理员手动触发一次增量采集"""
    import scheduler as _scheduler

    def _run():
        try:
            _scheduler._do_incremental_collect()
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(f"手动触发增量采集失败: {e}", exc_info=True)

    background_tasks.add_task(_run)
    return {
        "success": True,
        "message": "增量采集已加入后台队列。",
        "triggered_by": user["username"],
    }


@app.get("/api/admin/task-runs")
async def api_task_runs(
    task_type: Optional[str] = None,
    status: Optional[str] = None,
    date: Optional[str] = None,
    limit: int = 50,
    user: dict = Depends(require_role("admin", "super_admin")),
):
    """全流程执行记录查询（需求1000089）：按类型/状态/日期过滤 + 当日成功率"""
    return {"success": True, **database.get_task_runs(task_type, status, date, min(limit, 200))}


# ========== 审核API ==========

@app.get("/api/reviews")
async def api_get_reviews(
    user: dict = Depends(require_role("reviewer", "admin", "super_admin"))
):
    return {"success": True, "items": database.get_pending_reviews(100)}


@app.get("/api/reviews/stats")
async def api_review_stats(user: dict = Depends(get_current_user)):
    return database.get_review_stats()


@app.post("/api/reviews/{review_id}/action")
async def api_review_action(
    review_id: int, action: ReviewAction,
    user: dict = Depends(require_role("reviewer", "admin", "super_admin"))
):
    if action.action not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="无效的操作类型")
    # 驳回必须填写不少于10个字的原因（需求1000102）
    if action.action == "reject" and len(action.comment.strip()) < 10:
        raise HTTPException(status_code=400, detail="驳回时必须填写原因（不少于10个字）")
    ok = database.review_action(review_id, action.action, action.comment, user["id"])
    if not ok:
        raise HTTPException(status_code=400, detail="审核失败（任务不存在或已处理）")
    return {"success": True}


@app.get("/api/reviews/history")
async def api_review_history(
    status: Optional[str] = None,
    date: Optional[str] = None,
    keyword: Optional[str] = None,
    limit: int = 100,
    user: dict = Depends(require_role("reviewer", "admin", "super_admin"))
):
    """审核历史查询：按状态(approved/rejected)、日期、关键词过滤"""
    return {"success": True, "items": database.get_review_history(status, date, keyword, min(limit, 500))}


# ========== 敏感词API ==========

@app.get("/api/sensitive-words")
async def api_get_sensitive_words(
    user: dict = Depends(require_role("admin", "super_admin"))
):
    return {"success": True, "items": database.get_sensitive_words()}


@app.post("/api/sensitive-words")
async def api_add_sensitive_word(
    req: SensitiveWordRequest,
    user: dict = Depends(require_role("admin", "super_admin"))
):
    ok = database.add_sensitive_word(
        req.word.strip(), _validate_sensitive_category(req.category))
    if not ok:
        raise HTTPException(status_code=409, detail="敏感词已存在")
    return {"success": True}


@app.delete("/api/sensitive-words/{word_id}")
async def api_delete_sensitive_word(
    word_id: int,
    user: dict = Depends(require_role("admin", "super_admin"))
):
    ok = database.delete_sensitive_word(word_id)
    if not ok:
        raise HTTPException(status_code=404, detail="敏感词不存在")
    return {"success": True}


@app.put("/api/sensitive-words/{word_id}")
async def api_update_sensitive_word(
    word_id: int, req: SensitiveWordRequest,
    user: dict = Depends(require_role("admin", "super_admin"))
):
    word = req.word.strip()
    if not word:
        raise HTTPException(status_code=400, detail="敏感词不能为空")
    ok = database.update_sensitive_word(
        word_id, word, _validate_sensitive_category(req.category))
    if not ok:
        raise HTTPException(status_code=404, detail="敏感词不存在")
    return {"success": True}


@app.get("/api/sensitive-words/template")
async def api_sensitive_words_template(
    user: dict = Depends(require_role("admin", "super_admin"))
):
    """下载批量导入模板（CSV：词条,分类）"""
    content = "# 敏感词导入模板：每行一个词条，格式：词条,分类（分类可省略，默认general）\n示例敏感词1,political\n示例敏感词2,violence\n示例敏感词3\n"
    return Response(
        content=content.encode("utf-8-sig"),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=sensitive_words_template.csv"},
    )


@app.post("/api/sensitive-words/import")
async def api_import_sensitive_words(
    file: UploadFile = File(...),
    user: dict = Depends(require_role("admin", "super_admin"))
):
    """批量导入敏感词（TXT每行一个 / CSV: 词条,分类）"""
    if not file.filename or not file.filename.lower().endswith((".txt", ".csv")):
        raise HTTPException(status_code=400, detail="仅支持 TXT / CSV 文件")
    raw = await file.read()
    if len(raw) > 1024 * 1024:
        raise HTTPException(status_code=400, detail="文件不能超过1MB")
    try:
        text_content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text_content = raw.decode("gbk")
        except UnicodeDecodeError:
            raise HTTPException(status_code=400, detail="文件编码无法识别（请用UTF-8或GBK）")
    result = database.import_sensitive_words(text_content.splitlines())
    return {"success": True, **result}


# ========== 资讯源API ==========

@app.get("/api/admin/report-schedule")
async def api_get_report_schedule(
    user: dict = Depends(require_role("admin", "super_admin")),
):
    import scheduler as _scheduler
    return {"success": True, "schedule": _scheduler.get_report_schedule_status()}


@app.put("/api/admin/report-schedule")
async def api_update_report_schedule(
    req: ReportScheduleRequest,
    user: dict = Depends(require_role("admin", "super_admin")),
):
    import scheduler as _scheduler
    try:
        payload = req.model_dump() if hasattr(req, "model_dump") else req.dict()
        _scheduler.configure_report_schedule(payload, persist=True)
        return {"success": True, "schedule": _scheduler.get_report_schedule_status()}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/news-sources")
async def api_get_news_sources(
    user: dict = Depends(require_role("admin", "super_admin"))
):
    return {"success": True, "items": database.get_news_sources()}


@app.get("/api/dashboard/source-collections")
async def api_source_collection_summary(
    limit: int = 100,
    user: dict = Depends(require_role("admin", "super_admin")),
):
    return {"success": True, "items": database.get_source_collection_summary(min(max(limit, 1), 1000))}


@app.get("/api/admin/collection-schedule")
async def api_get_collection_schedule(
    user: dict = Depends(require_role("admin", "super_admin")),
):
    import scheduler as _scheduler
    return {"success": True, "schedule": _scheduler.get_collection_schedule_status()}


@app.put("/api/admin/collection-schedule")
async def api_update_collection_schedule(
    req: CollectionScheduleRequest,
    user: dict = Depends(require_role("admin", "super_admin")),
):
    import scheduler as _scheduler
    try:
        payload = req.model_dump() if hasattr(req, "model_dump") else req.dict()
        schedule = _scheduler.configure_collection_schedule(payload, persist=True)
        return {"success": True, "schedule": _scheduler.get_collection_schedule_status()}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/content-tags")
async def api_get_content_tags(user: dict = Depends(require_role("admin", "super_admin"))):
    return {"success": True, "items": database.get_content_tags()}


@app.post("/api/content-tags")
async def api_add_content_tag(req: ContentTagRequest,
                              user: dict = Depends(require_role("admin", "super_admin"))):
    if not req.name.strip() or not req.dimension.strip():
        raise HTTPException(status_code=400, detail="标签名称和维度不能为空")
    if not database.add_content_tag(req.name.strip(), req.dimension.strip(), req.keywords):
        raise HTTPException(status_code=400, detail="添加失败，标签名称可能已存在")
    return {"success": True}


@app.put("/api/content-tags/{tag_id}")
async def api_update_content_tag(tag_id: int, req: ContentTagRequest,
                                 user: dict = Depends(require_role("admin", "super_admin"))):
    if not database.update_content_tag(tag_id, req.name.strip(), req.dimension.strip(), req.keywords):
        raise HTTPException(status_code=404, detail="标签不存在")
    return {"success": True}


@app.post("/api/content-tags/{tag_id}/toggle")
async def api_toggle_content_tag(tag_id: int,
                                 user: dict = Depends(require_role("admin", "super_admin"))):
    if not database.toggle_content_tag(tag_id):
        raise HTTPException(status_code=404, detail="标签不存在")
    return {"success": True}


@app.delete("/api/content-tags/{tag_id}")
async def api_delete_content_tag(tag_id: int,
                                 user: dict = Depends(require_role("admin", "super_admin"))):
    if not database.delete_content_tag(tag_id):
        raise HTTPException(status_code=404, detail="标签不存在")
    return {"success": True}


@app.post("/api/news-sources")
async def api_add_news_source(
    req: NewsSourceRequest,
    user: dict = Depends(require_role("admin", "super_admin"))
):
    if not req.name.strip() or not req.url.strip():
        raise HTTPException(status_code=400, detail="名称和URL不能为空")
    test_result = await _test_news_source_connectivity(req)
    if not test_result.get("success"):
        raise HTTPException(status_code=400, detail=f"连通性测试未通过：{test_result.get('message', '未知错误')}")
    ok = database.add_news_source(req.name.strip(), req.url.strip(), req.source_type, req.category)
    if not ok:
        raise HTTPException(status_code=400, detail="添加失败")
    return {"success": True}


@app.post("/api/news-sources/reorder")
async def api_reorder_news_sources(
    req: NewsSourceOrderRequest,
    user: dict = Depends(require_role("admin", "super_admin")),
):
    if not database.reorder_news_sources(req.source_ids):
        raise HTTPException(status_code=400, detail="排序列表必须包含全部资讯源且不能重复")
    return {"success": True, "items": database.get_news_sources()}


@app.post("/api/news-sources/{source_id}/toggle")
async def api_toggle_news_source(
    source_id: int,
    user: dict = Depends(require_role("admin", "super_admin"))
):
    ok = database.toggle_news_source(source_id)
    if not ok:
        raise HTTPException(status_code=404, detail="资讯源不存在")
    return {"success": True}


@app.delete("/api/news-sources/{source_id}")
async def api_delete_news_source(
    source_id: int,
    user: dict = Depends(require_role("admin", "super_admin"))
):
    ok = database.delete_news_source(source_id)
    if not ok:
        raise HTTPException(status_code=404, detail="资讯源不存在")
    return {"success": True}


@app.put("/api/news-sources/{source_id}")
async def api_update_news_source(
    source_id: int, req: NewsSourceRequest,
    user: dict = Depends(require_role("admin", "super_admin"))
):
    if not req.name.strip() or not req.url.strip():
        raise HTTPException(status_code=400, detail="名称和URL不能为空")
    test_result = await _test_news_source_connectivity(req)
    if not test_result.get("success"):
        raise HTTPException(status_code=400, detail=f"连通性测试未通过：{test_result.get('message', '未知错误')}")
    ok = database.update_news_source(source_id, req.name.strip(), req.url.strip(), req.source_type, req.category)
    if not ok:
        raise HTTPException(status_code=404, detail="资讯源不存在")
    return {"success": True}


@app.post("/api/news-sources/test")
async def api_test_news_source(
    req: NewsSourceRequest,
    user: dict = Depends(require_role("admin", "super_admin"))
):
    """保存前连通性测试：支持重定向、短暂失败重试和 arXiv 备用域名。"""
    return await _test_news_source_connectivity(req)


def _source_failure_detail(failures: List[str]) -> str:
    """合并连通性重试错误，相同 URL 和原因只向用户展示一次。"""
    return "；".join(list(dict.fromkeys(failures))[-4:]) or "未知网络错误"


async def _test_news_source_connectivity(req: NewsSourceRequest) -> dict:
    """执行真实连通性和响应格式校验；新增、编辑和手动测试共用。"""
    import asyncio
    import httpx
    import json as _json
    from urllib.parse import urlparse
    from xml.etree import ElementTree as _ET

    url = req.url.strip()
    if not url.startswith(("http://", "https://")):
        return {"success": False, "result": "invalid_url", "message": "地址无效：必须以 http(s):// 开头"}

    candidates = [url]
    parsed = urlparse(url)
    if parsed.hostname in ("export.arxiv.org", "rss.arxiv.org") and parsed.path.startswith("/rss/"):
        candidates = [
            f"https://rss.arxiv.org{parsed.path}",
            f"https://export.arxiv.org{parsed.path}",
        ]
    elif url.startswith("http://"):
        candidates.append("https://" + url[len("http://"):])
    candidates = list(dict.fromkeys(candidates))

    body = ""
    final_url = ""
    failures = []
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; AI-Prophet/1.0; +news-source-check)",
        "Accept": "application/rss+xml, application/atom+xml, application/json, text/xml;q=0.9, */*;q=0.5",
    }
    timeout = httpx.Timeout(15.0, connect=8.0)
    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout, headers=headers) as client:
        for candidate in candidates:
            for attempt in range(2):
                try:
                    response = await client.get(candidate)
                    if response.status_code in (401, 403):
                        failures.append(f"{candidate}: HTTP {response.status_code}")
                        break
                    if response.status_code >= 400:
                        failures.append(f"{candidate}: HTTP {response.status_code}")
                    else:
                        body = response.content[:2 * 1024 * 1024].decode(
                            response.encoding or "utf-8", errors="ignore"
                        )
                        final_url = str(response.url)
                        break
                except httpx.TimeoutException:
                    failures.append(f"{candidate}: 连接超时")
                except httpx.HTTPError as exc:
                    failures.append(f"{candidate}: {str(exc)[:80]}")
                if attempt == 0:
                    await asyncio.sleep(0.4)
            if body:
                break

    if not body:
        # 同一候选地址会重试，面向用户只展示一次相同错误。
        detail = _source_failure_detail(failures)
        logger.warning(f"资讯源测试失败: url={url}, detail={detail}")
        return {
            "success": False,
            "result": "upstream_error",
            "message": f"资讯源暂时不可用：{detail}",
            "attempted_urls": candidates,
        }

    if req.source_type == "rss":
        try:
            root = _ET.fromstring(body.strip())
            tag = root.tag.lower()
            if "rss" in tag or "feed" in tag:
                switched = urlparse(url).hostname != urlparse(final_url).hostname
                message = "连通正常，RSS/Atom 格式有效"
                if switched:
                    message += "（已自动切换到可用的 HTTPS 地址）"
                return {"success": True, "result": "ok", "message": message, "final_url": final_url}
            return {"success": False, "result": "format_error", "message": f"可访问但不是RSS/Atom格式（根节点: {root.tag}）"}
        except _ET.ParseError:
            return {"success": False, "result": "format_error", "message": "可访问但内容不是有效的XML/RSS"}
    if req.source_type == "api":
        try:
            _json.loads(body)
            return {"success": True, "result": "ok", "message": "连通正常，JSON 格式有效", "final_url": final_url}
        except _json.JSONDecodeError:
            return {"success": False, "result": "format_error", "message": "可访问但返回内容不是有效JSON"}
    return {"success": True, "result": "ok", "message": "地址可访问", "final_url": final_url}


# ========== 用户管理API（超管） ==========

@app.get("/api/users")
async def api_get_users(
    user: dict = Depends(require_role("super_admin"))
):
    return {"success": True, "items": database.get_all_users()}


@app.post("/api/users/role")
async def api_update_user_role(
    req: UserRoleUpdate,
    user: dict = Depends(require_role("super_admin"))
):
    if req.role not in ("individual", "reviewer", "admin", "super_admin"):
        raise HTTPException(status_code=400, detail="无效的角色")
    target = next((item for item in database.get_all_users() if item["id"] == req.user_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="用户不存在")
    if target["role"] == "super_admin":
        raise HTTPException(status_code=400, detail="超级管理员角色不可修改")
    if req.role == "super_admin":
        raise HTTPException(status_code=400, detail="系统仅允许一个超级管理员")
    ok = database.update_user_role(req.user_id, req.role)
    if not ok:
        raise HTTPException(status_code=404, detail="用户不存在")
    return {"success": True}


# ========== 早报/资讯查询 ==========

@app.get("/api/reports")
async def api_get_reports(
    date: Optional[str] = None,
    user: dict = Depends(get_current_user),
):
    """查询已成功推送到企业微信的 PDF 早报副本。"""
    items = database.get_daily_reports(date)
    return {"success": True, "items": items}


@app.get("/api/reports/dates")
async def api_get_report_dates(user: dict = Depends(get_current_user)):
    return {"success": True, "dates": database.get_daily_report_dates()}

@app.get("/api/news")
async def api_get_news(
    date: Optional[str] = None,
    user: dict = Depends(get_current_user)
):
    items = database.get_news_pool(100, date)
    return {"success": True, "items": items}


@app.get("/api/news/dates")
async def api_get_news_dates(user: dict = Depends(get_current_user)):
    return {"success": True, "dates": database.get_available_dates()}


# ========== 论文精析API ==========

PAPER_TASK_STATUSES = {
    "pending_review", "pending", "parsing", "analyzing", "generating", "completed", "failed"
}


def _validate_iso_date(value: str, field_name: str) -> str:
    if not value:
        return ""
    try:
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
    except ValueError as error:
        raise HTTPException(status_code=400, detail=f"{field_name}必须为 YYYY-MM-DD") from error


def _can_access_paper_task(user: dict, task: dict) -> bool:
    return int(task.get("user_id") or 0) == int(user["id"]) or user["role"] in ("admin", "super_admin")


def _paper_task_file_path(raw_path: str, category: str) -> Optional[str]:
    """解析任务文件路径，并确保目标严格位于指定数据目录中。"""
    if not raw_path or raw_path.startswith(("http://", "https://")):
        return None
    base_dir = os.path.realpath(os.path.join(DATA_DIR, category))
    if raw_path.startswith(("/files/", "files/")):
        candidate = os.path.join(base_dir, os.path.basename(raw_path))
    elif os.path.isabs(raw_path):
        candidate = raw_path
    else:
        candidate = os.path.join(base_dir, os.path.basename(raw_path))
    candidate = os.path.realpath(candidate)
    try:
        if os.path.commonpath([base_dir, candidate]) != base_dir:
            return None
    except ValueError:
        return None
    return candidate

@app.post("/api/papers/upload")
async def api_upload_paper(
    file: UploadFile = File(...),
    title: str = Form(""),
    user: dict = Depends(get_current_user)
):
    """上传论文PDF并创建分析任务"""
    if not file.filename or not file.filename.lower().endswith('.pdf'):
        raise HTTPException(status_code=400, detail="请上传PDF文件")
    
    content = await file.read()
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="文件不能超过50MB")

    paper_id = uuid.uuid4().hex[:16]
    paper_title = title.strip() or os.path.splitext(file.filename)[0]
    paper_text = _extract_pdf_text(content)
    from graphs.nodes.sensitive_check_node import _check_sensitive, _load_active_words
    try:
        sensitive_result = _check_sensitive(
            f"{paper_title} {file.filename} {paper_text}", _load_active_words())
        word_load_failed = False
    except Exception:
        sensitive_result = _check_sensitive("", [])
        word_load_failed = True

    audit_level = sensitive_result["level"]
    audit_reason = ""
    if sensitive_result["matches"]:
        positions = "、".join(
            f'{match["word"]}[{match["start"]}:{match["end"]}]'
            for match in sensitive_result["matches"]
        )
        audit_reason = f"命中敏感词及位置：{positions}"
    if word_load_failed:
        audit_level = "存疑"
        audit_reason = "敏感词库读取失败，已按安全策略转人工审核"
    elif not paper_text:
        audit_level = "存疑"
        audit_reason = "PDF未提取到可检测文本，已转人工审核"

    audit_item = {
        "title": paper_title,
        "url": f"upload://paper/{paper_id}",
        "source": file.filename,
        "audit_level": audit_level,
        "audit_reason": audit_reason,
        "matched_words": sensitive_result["matched_words"],
        "matches": sensitive_result["matches"],
    }
    try:
        database.record_content_audits([audit_item])
    except Exception as error:
        logger.warning(f"论文上传预检审计记录失败: {error}")

    if audit_level == "有害":
        words = "、".join(sensitive_result["matched_words"])
        detail = "上传内容被判定为有害，已阻止上传"
        if words:
            detail += f"（命中：{words}）"
        raise HTTPException(status_code=400, detail=detail)

    # 通过或存疑内容才允许落盘；存疑任务不会进入自动分析队列。
    filename = f"{paper_id}.pdf"
    paper_dir = os.path.join(DATA_DIR, "papers")
    os.makedirs(paper_dir, exist_ok=True)
    paper_path = os.path.join(paper_dir, filename)
    
    with open(paper_path, "wb") as f:
        f.write(content)
    
    task_id = database.create_paper_task(
        user_id=user["id"],
        username=user["username"],
        title=paper_title,
        filename=file.filename,
        paper_path=paper_path,
        status="pending_review" if audit_level == "存疑" else "pending",
    )

    if audit_level == "存疑":
        review_snapshot = {
            **audit_item,
            "url": f"paper://task/{task_id}",
            "news_url": f"paper://task/{task_id}",
            "item_type": "paper",
            "paper_task_id": task_id,
            "filename": file.filename,
            "review_status": "pending",
        }
        review_id = database.insert_review_queue(
            news_id=task_id,
            item_type="paper",
            content_snapshot=review_snapshot,
            trigger_reason=audit_reason,
        )
        return JSONResponse(
            status_code=202,
            content={
                "success": True,
                "task_id": task_id,
                "title": paper_title,
                "review_required": True,
                "review_id": review_id,
                "message": "内容存在存疑项，已转人工复核",
            },
        )

    return {"success": True, "task_id": task_id, "title": paper_title}


@app.get("/api/papers/tasks")
async def api_get_paper_tasks(
    username: str = "",
    title: str = "",
    date_from: str = "",
    date_to: str = "",
    status: str = "",
    page: int = 1,
    page_size: int = 20,
    user: dict = Depends(get_current_user),
):
    """分页查询论文任务；管理员可看全部，其他角色只能看本人。"""
    if page < 1 or page_size < 1 or page_size > 100:
        raise HTTPException(status_code=400, detail="分页参数无效")
    if status and status not in PAPER_TASK_STATUSES:
        raise HTTPException(status_code=400, detail="无效的任务状态")
    date_from = _validate_iso_date(date_from, "开始日期")
    date_to = _validate_iso_date(date_to, "结束日期")
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="开始日期不能晚于结束日期")

    can_view_all = user["role"] in ("admin", "super_admin")
    result = database.query_paper_tasks(
        user_id=None if can_view_all else user["id"],
        username=username if can_view_all else "",
        title=title,
        date_from=date_from,
        date_to=date_to,
        status=status,
        page=page,
        page_size=page_size,
    )
    return {"success": True, "can_view_all": can_view_all, **result}


@app.get("/api/papers/tasks/{task_id}")
async def api_get_paper_task(
    task_id: int, user: dict = Depends(get_current_user)
):
    """获取单个任务详情（含进度）"""
    task = database.get_paper_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task["user_id"] != user["id"] and user["role"] not in ("admin", "super_admin"):
        raise HTTPException(status_code=403, detail="无权查看此任务")
    return {"success": True, "task": task}


@app.get("/api/papers/tasks/{task_id}/report")
async def api_get_paper_report(
    task_id: int,
    disposition: str = "inline",
    user: dict = Depends(get_current_user),
):
    """按任务权限在线预览或下载论文精析 PDF。"""
    if disposition not in ("inline", "attachment"):
        raise HTTPException(status_code=400, detail="disposition必须为inline或attachment")
    task = database.get_paper_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if not _can_access_paper_task(user, task):
        raise HTTPException(status_code=403, detail="无权访问此报告")
    report_path = _paper_task_file_path(str(task.get("report_path") or ""), "reports")
    if not report_path or not os.path.isfile(report_path):
        raise HTTPException(status_code=404, detail="报告文件不存在")
    safe_title = re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(task.get("title") or "论文精析报告")).strip()
    download_name = f"{(safe_title or '论文精析报告')[:120]}.pdf"
    return FileResponse(
        report_path,
        filename=download_name,
        media_type="application/pdf",
        content_disposition_type=disposition,
    )


@app.delete("/api/papers/tasks/{task_id}")
async def api_delete_paper_task(
    task_id: int,
    user: dict = Depends(get_current_user),
):
    """删除有权限访问的终态论文任务，并清理原始论文和报告文件。"""
    task = database.get_paper_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if not _can_access_paper_task(user, task):
        raise HTTPException(status_code=403, detail="无权删除此任务")
    if task.get("status") not in ("completed", "failed"):
        raise HTTPException(status_code=409, detail="任务仍在处理或审核中，暂不能删除")
    if not database.delete_terminal_paper_task(task_id):
        raise HTTPException(status_code=409, detail="任务状态已变化，请刷新后重试")

    removed: List[str] = []
    cleanup_warnings: List[str] = []
    for raw_path, category, label in (
        (str(task.get("paper_path") or ""), "papers", "原始论文"),
        (str(task.get("report_path") or ""), "reports", "精析报告"),
    ):
        path = _paper_task_file_path(raw_path, category)
        if not path:
            if raw_path:
                cleanup_warnings.append(f"{label}路径无效，未清理")
            continue
        try:
            if os.path.isfile(path):
                os.remove(path)
                removed.append(label)
            elif raw_path:
                cleanup_warnings.append(f"{label}文件不存在")
        except OSError as error:
            logger.warning("删除论文任务文件失败 task=%s path=%s: %s", task_id, path, error)
            cleanup_warnings.append(f"{label}清理失败")
    return {
        "success": True,
        "message": "论文任务已删除",
        "removed_files": removed,
        "cleanup_warnings": cleanup_warnings,
    }


# ========== 文件下载 ==========

@app.get("/files/{file_type}/{filename}")
async def api_download_file(file_type: str, filename: str, request: Request):
    """下载生成的报告文件（需登录，安全基线需求1000085）。
    浏览器未登录时跳转登录页（登录后自动继续下载），避免手机端直接看到JSON报错"""
    token = request.cookies.get("session_token") or request.headers.get("Authorization", "").replace("Bearer ", "")
    user = database.validate_session(token)
    if not user:
        # 浏览器请求 → 跳登录页并携带回跳地址；API调用 → 保持401
        accept = request.headers.get("accept", "")
        if "text/html" in accept:
            from urllib.parse import quote
            return RedirectResponse(url=f"/login?next={quote(request.url.path)}", status_code=302)
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    if file_type == "reports":
        base_dir = os.path.join(DATA_DIR, "reports")
    elif file_type == "papers":
        base_dir = os.path.join(DATA_DIR, "papers")
    else:
        raise HTTPException(status_code=404, detail="无效的文件类型")
    
    # 安全检查：防止路径遍历
    safe_name = os.path.basename(filename)
    file_path = os.path.join(base_dir, safe_name)
    
    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="文件不存在")
    
    media_type = "application/pdf" if safe_name.lower().endswith(".pdf") else "application/octet-stream"
    return FileResponse(file_path, filename=safe_name, media_type=media_type)


# ========== 前端静态文件挂载 ==========

# 静态文件查找路径（按优先级）
_STATIC_CANDIDATES = [
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "static"),  # src/../static
    os.path.join(os.getcwd(), "static"),  # 当前工作目录/static
    "/app/static",  # Docker容器内
]
STATIC_DIR = None
for _d in _STATIC_CANDIDATES:
    if os.path.isdir(_d):
        STATIC_DIR = os.path.abspath(_d)
        break

if STATIC_DIR:
    logger.info(f"挂载静态文件目录: {STATIC_DIR}")

    # 显式登录页和控制台页面路由
    # HTML入口页禁止缓存：否则更新版本后浏览器可能继续用旧页面/旧JS引用
    _NO_CACHE = {"Cache-Control": "no-cache, must-revalidate"}

    @app.get("/", include_in_schema=False)
    @app.get("/login", include_in_schema=False)
    async def _login_page():
        return FileResponse(os.path.join(STATIC_DIR, "login.html"), headers=_NO_CACHE)

    @app.get("/index.html", include_in_schema=False)
    async def _index_page():
        return FileResponse(os.path.join(STATIC_DIR, "index.html"), headers=_NO_CACHE)

    # 挂载其余静态资源（/app.js 等），html=False 避免把根路径吞掉
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=False), name="static")
else:
    logger.warning("未找到static目录，静态文件服务未启用")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
