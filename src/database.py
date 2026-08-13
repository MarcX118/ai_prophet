"""
数据库连接与操作模块
使用 SQLite 单文件数据库，适配 FastAPI 单容器部署。
"""
import os
import json
import logging
import hashlib
import secrets
from datetime import datetime, timedelta, date
from typing import Optional, Dict, List, Any, Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, text, inspect, bindparam
from sqlalchemy.orm import sessionmaker, Session

logger = logging.getLogger(__name__)

# 数据库配置 - 默认SQLite单文件
DATA_DIR = os.getenv("DATA_DIR", "/data")
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DATA_DIR}/aiprophet.db")

# 密码盐值
PASSWORD_SALT = "ai_prophet_salt_2024"
SESSION_EXPIRE_DAYS = 7

# 确保数据目录存在
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(os.path.join(DATA_DIR, "papers"), exist_ok=True)
os.makedirs(os.path.join(DATA_DIR, "reports"), exist_ok=True)


def get_database_url() -> str:
    """获取数据库连接URL"""
    return DATABASE_URL


def check_database_health() -> bool:
    """执行 SQLite 完整性快检，供健康检查确认数据库连接正常。"""
    with engine.connect() as conn:
        return conn.execute(text("PRAGMA quick_check")).scalar() == "ok"


# 创建引擎（SQLite需要check_same_thread=False以支持多线程）
_db_url = get_database_url()
_connect_args: Dict[str, Any] = {}
if _db_url.startswith("sqlite"):
    _connect_args["check_same_thread"] = False

engine = create_engine(
    _db_url,
    connect_args=_connect_args,
    pool_pre_ping=not _db_url.startswith("sqlite"),
    echo=False
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@contextmanager
def get_db() -> Generator[Session, None, None]:
    """获取数据库会话的上下文管理器"""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _legacy_hash(password: str) -> str:
    """旧版哈希（SHA256 + 固定盐），仅用于兼容存量账号"""
    return hashlib.sha256((password + PASSWORD_SALT).encode()).hexdigest()


def hash_password(password: str) -> str:
    """密码哈希：bcrypt（自带随机盐）。安全基线需求1000085"""
    try:
        import bcrypt
        return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    except ImportError:
        return _legacy_hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """验证密码：bcrypt哈希（$2开头）用bcrypt校验，否则回退旧版SHA256"""
    if password_hash.startswith("$2"):
        try:
            import bcrypt
            return bcrypt.checkpw(password.encode(), password_hash.encode())
        except ImportError:
            return False
    return _legacy_hash(password) == password_hash


def create_session_token() -> str:
    """生成会话token"""
    return secrets.token_urlsafe(32)


# ========== 初始化数据库 ==========

def init_db():
    """初始化数据库（别名，供外部调用）"""
    init_database()

def init_database():
    """初始化数据库表结构"""
    db_path = get_database_url()
    if not db_path.startswith("sqlite"):
        raise RuntimeError(
            "当前版本仅支持 SQLite，请将 DATABASE_URL 配置为 sqlite:///..."
        )
    _init_sqlite()
    
    # 确保有默认admin账号
    _ensure_default_admin()
    # 确保有默认敏感词库（仅首次创建时 seed）
    _ensure_default_sensitive_words()
    # 确保有默认资讯源（仅首次创建时 seed）
    _ensure_default_news_sources()
    _migrate_builtin_news_source_urls()
    _ensure_required_news_sources()
    _normalize_news_source_order()
    _repair_source_success_cursors()
    _ensure_default_content_tags()
    logger.info("数据库初始化完成")


def _init_sqlite():
    """初始化SQLite数据库"""
    with engine.connect() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'individual',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                last_login TEXT
            )
        """))
        
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_token TEXT NOT NULL UNIQUE,
                user_id INTEGER NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        """))
        
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS review_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                translated_title TEXT,
                content TEXT,
                summary TEXT,
                url TEXT NOT NULL,
                source TEXT,
                relevance_score REAL DEFAULT 0.5,
                fact_check_result TEXT DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'pending',
                reviewer_id INTEGER,
                review_comment TEXT,
                reviewed_at TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """))
        
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS news_pool (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                translated_title TEXT,
                content TEXT,
                summary TEXT,
                url TEXT NOT NULL UNIQUE,
                source TEXT,
                authors TEXT DEFAULT '',
                tags TEXT NOT NULL DEFAULT '[]',
                relevance_score REAL DEFAULT 0.5,
                news_date TEXT NOT NULL DEFAULT (date('now')),
                published_at TEXT DEFAULT (datetime('now')),
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                is_pushed INTEGER NOT NULL DEFAULT 0,
                review_approved INTEGER NOT NULL DEFAULT 0
            )
        """))
        
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS sensitive_words (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                word TEXT NOT NULL UNIQUE,
                category TEXT DEFAULT 'general',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                created_by INTEGER
            )
        """))
        
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS news_sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                source_type TEXT NOT NULL DEFAULT 'rss',
                category TEXT DEFAULT 'general',
                weight REAL DEFAULT 1.0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1,
                last_fetched TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """))
        
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS paper_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                original_filename TEXT,
                paper_path TEXT NOT NULL,
                paper_url TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                progress INTEGER NOT NULL DEFAULT 0,
                progress_msg TEXT DEFAULT '等待处理',
                analysis_result TEXT,
                report_path TEXT,
                error_msg TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                completed_at TEXT
            )
        """))

        # 内容安全审计日志：保存每条资讯的规则判级和命中证据，供三级统计与追溯。
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS content_audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL,
                source TEXT DEFAULT '',
                audit_level TEXT NOT NULL,
                audit_reason TEXT DEFAULT '',
                matched_words TEXT NOT NULL DEFAULT '[]',
                matches TEXT NOT NULL DEFAULT '[]',
                fact_check TEXT DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """))

        # 已成功推送到企业微信的每日早报。历史早报只读取该表，
        # 不再把 news_pool 中的采集资讯误当作早报记录。
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS daily_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_date TEXT NOT NULL,
                title TEXT NOT NULL,
                filename TEXT NOT NULL UNIQUE,
                report_path TEXT NOT NULL,
                file_size INTEGER NOT NULL DEFAULT 0,
                news_count INTEGER NOT NULL DEFAULT 0,
                pushed_at TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """))
        
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS system_config (
                key TEXT PRIMARY KEY,
                value TEXT,
                description TEXT,
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """))

        # 全流程执行日志（需求1000089简版）
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS task_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_type TEXT NOT NULL,
                trigger_source TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'running',
                started_at TEXT NOT NULL,
                finished_at TEXT,
                items_collected INTEGER DEFAULT 0,
                items_filtered INTEGER DEFAULT 0,
                error_msg TEXT DEFAULT ''
            )
        """))

        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS content_tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                dimension TEXT NOT NULL,
                keywords TEXT NOT NULL DEFAULT '[]',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """))

        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS source_collection_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_run_id INTEGER,
                source_id INTEGER,
                source_name TEXT NOT NULL,
                source_url TEXT DEFAULT '',
                status TEXT NOT NULL,
                item_count INTEGER NOT NULL DEFAULT 0,
                failure_reason TEXT DEFAULT '',
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL
            )
        """))

        # 创建索引
        for idx_sql in [
            "CREATE INDEX IF NOT EXISTS idx_review_queue_status ON review_queue(status)",
            "CREATE INDEX IF NOT EXISTS idx_review_queue_created ON review_queue(created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_content_audit_level ON content_audit_logs(audit_level, created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_news_pool_date ON news_pool(news_date DESC)",
            "CREATE INDEX IF NOT EXISTS idx_paper_tasks_user ON paper_tasks(user_id)",
            "CREATE INDEX IF NOT EXISTS idx_paper_tasks_status ON paper_tasks(status)",
            "CREATE INDEX IF NOT EXISTS idx_paper_tasks_created ON paper_tasks(created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_daily_reports_date ON daily_reports(report_date DESC, pushed_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_sessions_token ON sessions(session_token)",
            "CREATE INDEX IF NOT EXISTS idx_source_collection_time ON source_collection_runs(started_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_source_collection_task ON source_collection_runs(task_run_id)",
        ]:
            conn.execute(text(idx_sql))

        # 兼容已有库：补齐新加的列（SQLite 不支持 IF NOT EXISTS for ADD COLUMN）
        try:
            cols = {row[1] for row in conn.execute(text("PRAGMA table_info(news_pool)")).fetchall()}
            if "is_pushed" not in cols:
                conn.execute(text("ALTER TABLE news_pool ADD COLUMN is_pushed INTEGER NOT NULL DEFAULT 0"))
                logger.info("为 news_pool 表补充 is_pushed 列")
            if "authors" not in cols:
                conn.execute(text("ALTER TABLE news_pool ADD COLUMN authors TEXT DEFAULT ''"))
            if "tags" not in cols:
                conn.execute(text("ALTER TABLE news_pool ADD COLUMN tags TEXT NOT NULL DEFAULT '[]'"))
            if "review_approved" not in cols:
                conn.execute(text(
                    "ALTER TABLE news_pool ADD COLUMN review_approved INTEGER NOT NULL DEFAULT 0"
                ))
            # 兼容升级前已经人工通过并写入 news_pool 的记录。
            conn.execute(text("""
                UPDATE news_pool SET review_approved = 1
                WHERE EXISTS (
                    SELECT 1 FROM review_queue rq
                    WHERE rq.url = news_pool.url AND rq.status = 'approved'
                )
            """))
        except Exception as e:
            logger.warning(f"检查/补充 news_pool 列失败（可忽略）: {e}")

        try:
            source_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(news_sources)")).fetchall()}
            if "sort_order" not in source_cols:
                conn.execute(text("ALTER TABLE news_sources ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0"))
        except Exception as e:
            logger.warning(f"检查/补充 news_sources 列失败: {e}")

        conn.commit()


def _ensure_default_admin():
    """确保默认管理员账号存在"""
    admin_username = os.getenv("DEFAULT_ADMIN_USERNAME", "admin").strip() or "admin"
    admin_password = os.getenv("DEFAULT_ADMIN_PASSWORD", "admin123")
    with get_db() as db:
        result = db.execute(
            text("SELECT id FROM users WHERE username = :username"),
            {"username": admin_username},
        ).fetchone()
        if not result:
            db.execute(text(
                "INSERT INTO users (username, password_hash, role, created_at, updated_at) VALUES (:username, :password_hash, :role, :now, :now)"
            ), {"username": admin_username, "password_hash": hash_password(admin_password), "role": "super_admin", "now": datetime.now()})
            if admin_password == "admin123":
                logger.warning("正在使用默认管理员密码 admin123，请登录后立即修改")


# 默认敏感词库（首次启动时 seed 一次；之后用户在前端增删的不受影响）
SENSITIVE_WORD_CATEGORIES = {
    "general", "political", "politics", "porn", "pornographic",
    "violence", "vice", "fraud", "illegal", "ip", "ad", "other",
}

DEFAULT_SENSITIVE_WORDS: List[tuple] = [
    ("违禁", "politics"),
    ("非法", "politics"),
    ("赌博", "vice"),
    ("色情", "vice"),
    ("暴力恐怖", "violence"),
    ("颠覆国家", "politics"),
    ("分裂国家", "politics"),
    ("邪教", "politics"),
    ("毒品", "vice"),
    ("枪支", "violence"),
    ("诈骗", "vice"),
    ("传销", "vice"),
    ("洗钱", "vice"),
    ("盗版", "ip"),
    ("侵权", "ip"),
]


def _ensure_default_sensitive_words():
    """首次启动时 seed 默认敏感词库（用户后续可自行增删）"""
    with get_db() as db:
        count = db.execute(text("SELECT COUNT(*) FROM sensitive_words")).fetchone()[0]
        if count == 0:
            for word, category in DEFAULT_SENSITIVE_WORDS:
                try:
                    db.execute(text(
                        "INSERT INTO sensitive_words (word, category, is_active) VALUES (:w, :c, 1)"
                    ), {"w": word, "c": category})
                except Exception as e:
                    logger.warning(f"seed 敏感词 '{word}' 失败: {e}")
            logger.info(f"已 seed {len(DEFAULT_SENSITIVE_WORDS)} 个默认敏感词")


# 默认资讯源（首次启动 seed；用户后续可自行增删/启停）。
# 内置源同时覆盖论文、官方动态、开发者社区与中文媒体。
DEFAULT_NEWS_SOURCES: List[tuple] = [
    # 学术
    ("arXiv CS.AI", "https://rss.arxiv.org/rss/cs.AI", "rss", "research"),
    ("arXiv CS.CL", "https://rss.arxiv.org/rss/cs.CL", "rss", "research"),
    ("ACL Anthology Papers", "https://aclanthology.org/papers/index.xml", "rss", "conference"),
    ("ICML Official Blog", "https://blog.icml.cc/feed/", "rss", "conference"),
    ("NeurIPS Official Blog", "https://blog.neurips.cc/feed/", "rss", "conference"),
    # 海外社区
    ("Hacker News", "https://hacker-news.firebaseio.com/v0/topstories.json", "api", "tech"),
    ("Reddit r/MachineLearning", "https://www.reddit.com/r/MachineLearning/top.rss?t=day", "rss", "community"),
    ("Reddit r/LocalLLaMA", "https://www.reddit.com/r/LocalLLaMA/top.rss?t=day", "rss", "community"),
    # 官方 AI/技术资讯
    ("OpenAI News", "https://openai.com/news/rss.xml", "rss", "official-ai"),
    ("36氪", "https://36kr.com/feed", "rss", "media-cn"),
    ("InfoQ中文", "https://www.infoq.cn/feed.xml", "rss", "media-cn"),
    ("Google DeepMind", "https://deepmind.google/blog/rss.xml", "rss", "official-ai"),
    ("GitHub AI & ML", "https://github.blog/ai-and-ml/feed/", "rss", "developer"),
]


def _ensure_default_news_sources():
    """首次启动时 seed 默认资讯源（用户后续可自行增删/启停）"""
    with get_db() as db:
        count = db.execute(text("SELECT COUNT(*) FROM news_sources")).fetchone()[0]
        if count == 0:
            for name, url, source_type, category in DEFAULT_NEWS_SOURCES:
                try:
                    db.execute(text(
                        "INSERT INTO news_sources (name, url, source_type, category, is_active) "
                        "VALUES (:n, :u, :st, :c, 1)"
                    ), {"n": name, "u": url, "st": source_type, "c": category})
                except Exception as e:
                    logger.warning(f"seed 资讯源 '{name}' 失败: {e}")
            logger.info(f"已 seed {len(DEFAULT_NEWS_SOURCES)} 个默认资讯源")


def _migrate_builtin_news_source_urls():
    """迁移内置旧地址，并替换已确认长期不可用的默认来源。"""
    migrations = {
        "http://export.arxiv.org/rss/cs.AI": "https://rss.arxiv.org/rss/cs.AI",
        "http://export.arxiv.org/rss/cs.CL": "https://rss.arxiv.org/rss/cs.CL",
        "http://export.arxiv.org/rss/cs.LG": "https://rss.arxiv.org/rss/cs.LG",
        "https://export.arxiv.org/rss/cs.AI": "https://rss.arxiv.org/rss/cs.AI",
        "https://export.arxiv.org/rss/cs.CL": "https://rss.arxiv.org/rss/cs.CL",
        "https://export.arxiv.org/rss/cs.LG": "https://rss.arxiv.org/rss/cs.LG",
    }
    with get_db() as db:
        for old_url, new_url in migrations.items():
            existing = db.execute(
                text("SELECT id FROM news_sources WHERE url = :new_url LIMIT 1"),
                {"new_url": new_url},
            ).fetchone()
            if existing:
                db.execute(text("DELETE FROM news_sources WHERE url = :old_url"), {"old_url": old_url})
            else:
                db.execute(
                    text("UPDATE news_sources SET url = :new_url, updated_at = :now WHERE url = :old_url"),
                    {"new_url": new_url, "old_url": old_url, "now": datetime.now()},
                )

        replacements = [
            (
                "https://www.qbitai.com/feed",
                "OpenAI News",
                "https://openai.com/news/rss.xml",
                "official-ai",
            ),
        ]
        for old_url, name, new_url, category in replacements:
            existing = db.execute(
                text("SELECT id FROM news_sources WHERE url = :new_url LIMIT 1"),
                {"new_url": new_url},
            ).fetchone()
            if existing:
                db.execute(text("DELETE FROM news_sources WHERE url = :old_url"), {"old_url": old_url})
            else:
                db.execute(text("""
                    UPDATE news_sources
                    SET name = :name, url = :new_url, category = :category,
                        source_type = 'rss', is_active = 1, updated_at = :now
                    WHERE url = :old_url
                """), {
                    "name": name, "new_url": new_url, "category": category,
                    "old_url": old_url, "now": datetime.now(),
                })


REQUIRED_NEWS_SOURCES = [
    ("ACL Anthology Papers", "https://aclanthology.org/papers/index.xml", "rss", "conference"),
    ("ICML Official Blog", "https://blog.icml.cc/feed/", "rss", "conference"),
    ("NeurIPS Official Blog", "https://blog.neurips.cc/feed/", "rss", "conference"),
    ("Reddit r/MachineLearning", "https://www.reddit.com/r/MachineLearning/top.rss?t=day", "rss", "community"),
    ("Reddit r/LocalLLaMA", "https://www.reddit.com/r/LocalLLaMA/top.rss?t=day", "rss", "community"),
]


def _ensure_required_news_sources():
    """给存量数据库补充本次新增的内置源，不覆盖用户已有配置。"""
    with get_db() as db:
        for name, url, source_type, category in REQUIRED_NEWS_SOURCES:
            exists = db.execute(text("SELECT id FROM news_sources WHERE url = :url"), {"url": url}).fetchone()
            if not exists:
                db.execute(text("""
                    INSERT INTO news_sources (name, url, source_type, category, is_active)
                    VALUES (:name, :url, :source_type, :category, 1)
                """), {"name": name, "url": url, "source_type": source_type, "category": category})


def _normalize_news_source_order():
    """首次迁移或出现重复顺序时按现有ID生成稳定优先级。"""
    with get_db() as db:
        rows = db.execute(text("SELECT id, sort_order FROM news_sources ORDER BY sort_order, id")).fetchall()
        orders = [int(row[1] or 0) for row in rows]
        if rows and (any(order <= 0 for order in orders) or len(set(orders)) != len(orders)):
            for index, row in enumerate(sorted(rows, key=lambda value: int(value[0])), start=1):
                db.execute(text("UPDATE news_sources SET sort_order=:order WHERE id=:id"),
                           {"order": index * 10, "id": row[0]})


def _repair_source_success_cursors():
    """把旧版本可能由失败任务推进的游标修正为最近一次成功采集时间。"""
    with get_db() as db:
        source_ids = db.execute(text(
            "SELECT DISTINCT source_id FROM source_collection_runs WHERE source_id IS NOT NULL"
        )).fetchall()
        for row in source_ids:
            last_success = db.execute(text("""
                SELECT MAX(finished_at) FROM source_collection_runs
                WHERE source_id=:source_id AND status='success'
            """), {"source_id": row[0]}).scalar()
            db.execute(text("UPDATE news_sources SET last_fetched=:cursor WHERE id=:source_id"),
                       {"cursor": last_success, "source_id": row[0]})


DEFAULT_CONTENT_TAGS: List[tuple] = [
    ("内容类型", "学术论文", ["paper", "arxiv", "anthology", "论文", "proceedings"]),
    ("内容类型", "行业动态", ["industry", "company", "市场", "融资", "合作", "行业"]),
    ("内容类型", "开源项目", ["github", "open source", "开源", "repository"]),
    ("内容类型", "产品发布", ["launch", "release", "announcing", "发布", "上线"]),
    ("内容类型", "社区讨论", ["reddit", "hacker news", "discussion", "社区"]),
    ("内容类型", "政策治理", ["policy", "regulation", "governance", "政策", "监管"]),
    ("内容类型", "技术教程", ["tutorial", "guide", "how to", "教程", "指南"]),
    ("技术领域", "人工智能", ["artificial intelligence", " ai ", "人工智能"]),
    ("技术领域", "大语言模型", ["llm", "large language model", "大语言模型", "gpt", "claude", "gemini"]),
    ("技术领域", "自然语言处理", ["nlp", "natural language", "语言模型", "自然语言"]),
    ("技术领域", "计算机视觉", ["computer vision", "vision model", "图像", "视频", "计算机视觉"]),
    ("技术领域", "多模态", ["multimodal", "vision-language", "多模态"]),
    ("技术领域", "智能体", ["agentic", "ai agent", "agents", "智能体"]),
    ("技术领域", "神经网络", ["neural network", "deep learning", "神经网络", "深度学习"]),
    ("技术领域", "强化学习", ["reinforcement learning", "rlhf", "强化学习"]),
    ("技术领域", "生成式AI", ["generative ai", "生成式", "text-to-image", "text-to-video"]),
    ("技术领域", "语音技术", ["speech", "audio model", "语音", "音频"]),
    ("技术领域", "推荐系统", ["recommendation", "recommender", "推荐系统"]),
    ("技术领域", "机器人", ["robot", "robotics", "机器人"]),
    ("技术领域", "AI安全", ["ai safety", "alignment", "red team", "安全", "对齐"]),
    ("技术领域", "机器学习系统", ["mlsys", "machine learning system", "训练系统", "推理系统"]),
    ("方法技术", "Transformer", ["transformer", "attention mechanism", "注意力机制"]),
    ("方法技术", "RAG", ["rag", "retrieval augmented", "检索增强"]),
    ("方法技术", "模型微调", ["fine-tuning", "finetuning", "lora", "微调"]),
    ("方法技术", "提示工程", ["prompt engineering", "prompting", "提示工程"]),
    ("方法技术", "知识图谱", ["knowledge graph", "知识图谱"]),
    ("方法技术", "扩散模型", ["diffusion model", "扩散模型"]),
    ("方法技术", "自监督学习", ["self-supervised", "自监督"]),
    ("方法技术", "联邦学习", ["federated learning", "联邦学习"]),
    ("方法技术", "模型压缩", ["quantization", "distillation", "pruning", "量化", "蒸馏", "剪枝"]),
    ("方法技术", "推理优化", ["inference optimization", "serving", "推理优化", "推理加速"]),
    ("应用方向", "医疗AI", ["medical", "healthcare", "clinical", "医疗", "临床"]),
    ("应用方向", "科学智能", ["ai for science", "scientific discovery", "科学智能", "蛋白质"]),
    ("应用方向", "自动驾驶", ["autonomous driving", "self-driving", "自动驾驶"]),
    ("应用方向", "金融科技", ["finance", "fintech", "金融"]),
    ("应用方向", "教育科技", ["education", "learning platform", "教育"]),
    ("应用方向", "企业应用", ["enterprise", "workflow", "企业应用", "办公"]),
    ("应用方向", "内容创作", ["content creation", "creative", "内容创作", "创意"]),
]


def _ensure_default_content_tags():
    """补齐受控标签库。用户修改关键词和启停状态后不会被覆盖。"""
    with get_db() as db:
        for dimension, name, keywords in DEFAULT_CONTENT_TAGS:
            exists = db.execute(text("SELECT id FROM content_tags WHERE name = :name"), {"name": name}).fetchone()
            if not exists:
                db.execute(text("""
                    INSERT INTO content_tags (name, dimension, keywords) VALUES (:name, :dimension, :keywords)
                """), {"name": name, "dimension": dimension,
                         "keywords": json.dumps(keywords, ensure_ascii=False)})


# ========== 用户相关操作 ==========

def register_user(username: str, password: str, role: str = "individual") -> Optional[Dict[str, Any]]:
    """注册用户"""
    with get_db() as db:
        existing = db.execute(text("SELECT id FROM users WHERE username = :u"), {"u": username}).fetchone()
        if existing:
            return None
        db.execute(text(
            "INSERT INTO users (username, password_hash, role, created_at, updated_at) VALUES (:u, :p, :r, :now, :now)"
        ), {"u": username, "p": hash_password(password), "r": role, "now": datetime.now()})
        db.commit()
        user = db.execute(text("SELECT id, username, role, created_at FROM users WHERE username = :u"), {"u": username}).fetchone()
        return dict(user._mapping) if user else None


def authenticate_user(username: str, password: str) -> Optional[Dict[str, Any]]:
    """验证用户登录"""
    with get_db() as db:
        user = db.execute(text(
            "SELECT id, username, password_hash, role, is_active FROM users WHERE username = :u"
        ), {"u": username}).fetchone()
        if not user:
            return None
        user_dict = dict(user._mapping)
        if not user_dict.get("is_active"):
            return None
        if not verify_password(password, user_dict["password_hash"]):
            return None
        # 存量SHA256账号登录成功后自动升级为bcrypt哈希
        if not user_dict["password_hash"].startswith("$2"):
            try:
                db.execute(text("UPDATE users SET password_hash = :ph WHERE id = :id"),
                           {"ph": hash_password(password), "id": user_dict["id"]})
            except Exception:
                pass
        # 更新最后登录时间
        db.execute(text("UPDATE users SET last_login = :now WHERE id = :id"), {
            "now": datetime.now(), "id": user_dict["id"]
        })
        return {
            "id": user_dict["id"],
            "username": user_dict["username"],
            "role": user_dict["role"]
        }


def create_session(user_id: int) -> str:
    """创建会话"""
    token = create_session_token()
    expires = datetime.now() + timedelta(days=SESSION_EXPIRE_DAYS)
    with get_db() as db:
        db.execute(text(
            "INSERT INTO sessions (session_token, user_id, expires_at) VALUES (:t, :uid, :exp)"
        ), {"t": token, "uid": user_id, "exp": expires})
    return token


def validate_session(token: str) -> Optional[Dict[str, Any]]:
    """验证会话token"""
    if not token:
        return None
    with get_db() as db:
        row = db.execute(text("""
            SELECT u.id, u.username, u.role, s.expires_at 
            FROM sessions s JOIN users u ON s.user_id = u.id
            WHERE s.session_token = :t AND s.expires_at > :now AND u.is_active = 1
        """), {"t": token, "now": datetime.now()}).fetchone()
        return dict(row._mapping) if row else None


def get_all_users() -> List[Dict[str, Any]]:
    """获取所有用户"""
    with get_db() as db:
        rows = db.execute(text("""
            SELECT id, username, role, is_active, created_at, last_login 
            FROM users ORDER BY created_at DESC
        """)).fetchall()
        return [dict(r._mapping) for r in rows]


def update_user_role(user_id: int, role: str) -> bool:
    """更新用户角色"""
    with get_db() as db:
        result = db.execute(text("UPDATE users SET role = :r, updated_at = :now WHERE id = :id"), {
            "r": role, "now": datetime.now(), "id": user_id
        })
        return result.rowcount > 0


def change_password(user_id: int, current_password: str, new_password: str) -> bool:
    """校验当前密码后更新密码，并注销该用户的全部既有会话。"""
    with get_db() as db:
        row = db.execute(
            text("SELECT password_hash FROM users WHERE id = :id AND is_active = 1"),
            {"id": user_id},
        ).fetchone()
        if not row or not verify_password(current_password, row[0]):
            return False
        db.execute(text(
            "UPDATE users SET password_hash = :password_hash, updated_at = :now WHERE id = :id"
        ), {"password_hash": hash_password(new_password), "now": datetime.now(), "id": user_id})
        db.execute(text("DELETE FROM sessions WHERE user_id = :id"), {"id": user_id})
        return True


# ========== 审核队列操作 ==========

def get_pending_reviews(limit: int = 50) -> List[Dict[str, Any]]:
    """获取待审核列表"""
    with get_db() as db:
        rows = db.execute(text("""
            SELECT id, title, translated_title, summary, url, source, relevance_score,
                   fact_check_result, created_at, status
            FROM review_queue WHERE status = 'pending' ORDER BY created_at DESC LIMIT :lim
        """), {"lim": limit}).fetchall()
        return [_with_audit_evidence(dict(r._mapping)) for r in rows]


def _with_audit_evidence(item: Dict[str, Any]) -> Dict[str, Any]:
    """从审核快照中展开安全判级信息，兼容已有审核记录。"""
    try:
        snapshot = json.loads(item.get("fact_check_result") or "{}")
    except (TypeError, json.JSONDecodeError):
        snapshot = {}
    item["audit_level"] = str(snapshot.get("audit_level") or "存疑")
    audit_reason = str(snapshot.get("audit_reason") or item.get("summary") or "")
    fact_reason = str(snapshot.get("fact_reason") or "")
    item["audit_reason"] = audit_reason
    item["audit_summary"] = str(snapshot.get("audit_summary") or audit_reason or fact_reason or "内容需要人工核实")
    item["audit_analysis"] = str(snapshot.get("audit_analysis") or fact_reason or audit_reason)
    item["fact_reason"] = fact_reason
    item["matched_words"] = list(snapshot.get("matched_words") or [])
    item["matches"] = list(snapshot.get("matches") or [])
    item.pop("fact_check_result", None)
    return item


def get_review_stats() -> Dict[str, Any]:
    """获取审核统计"""
    with get_db() as db:
        pending = db.execute(text("SELECT COUNT(*) as cnt FROM review_queue WHERE status='pending'")).fetchone()[0]
        approved = db.execute(text("SELECT COUNT(*) as cnt FROM review_queue WHERE status='approved'")).fetchone()[0]
        rejected = db.execute(text("SELECT COUNT(*) as cnt FROM review_queue WHERE status='rejected'")).fetchone()[0]
        today = date.today()
        today_total = db.execute(text("SELECT COUNT(*) as cnt FROM review_queue WHERE DATE(created_at) = :d"), {"d": today}).fetchone()[0]
        levels = {
            str(row[0]): int(row[1])
            for row in db.execute(text("""
                SELECT audit_level, COUNT(*) FROM content_audit_logs GROUP BY audit_level
            """)).fetchall()
        }
        return {
            "pending": pending, "approved": approved, "rejected": rejected,
            "total": pending + approved + rejected, "today_total": today_total,
            "content_classification": {
                "passed": levels.get("通过", 0),
                "suspicious": levels.get("存疑", 0),
                "harmful": levels.get("有害", 0),
            },
        }


def record_content_audits(items: List[Dict[str, Any]],
                          news_index: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
    """持久化逐条内容安全结果，包括命中词与字符位置。"""
    news_index = news_index or {}
    with get_db() as db:
        for item in items:
            url = str(item.get("url") or "")
            news = news_index.get(url, {})
            db.execute(text("""
                INSERT INTO content_audit_logs
                    (title, url, source, audit_level, audit_reason,
                     matched_words, matches, fact_check, created_at)
                VALUES
                    (:title, :url, :source, :level, :reason,
                     :words, :matches, :fact_check, :created_at)
            """), {
                "title": str(news.get("title_cn") or news.get("title") or item.get("title") or ""),
                "url": url,
                "source": str(news.get("site_name") or item.get("site_name") or ""),
                "level": str(item.get("audit_level") or "通过"),
                "reason": str(item.get("audit_reason") or item.get("fact_reason") or ""),
                "words": json.dumps(item.get("matched_words") or [], ensure_ascii=False),
                "matches": json.dumps(item.get("matches") or [], ensure_ascii=False),
                "fact_check": str(item.get("fact_check") or ""),
                "created_at": datetime.now(),
            })


def review_action(review_id: int, action: str, comment: str, reviewer_id: int) -> bool:
    """审核操作"""
    status = "approved" if action == "approve" else "rejected"
    with get_db() as db:
        row = db.execute(text("""
            SELECT title, url, source, summary, fact_check_result, status
            FROM review_queue WHERE id = :id
        """), {"id": review_id}).fetchone()
        if not row or row[5] != "pending":
            return False
        updated = db.execute(text("""
            UPDATE review_queue SET status = :s, review_comment = :c, reviewer_id = :rid, reviewed_at = :now
            WHERE id = :id AND status = 'pending'
        """), {"s": status, "c": comment, "rid": reviewer_id, "now": datetime.now(), "id": review_id})
        if updated.rowcount != 1:
            return False

        try:
            snapshot = json.loads(row[4] or "{}")
        except (TypeError, json.JSONDecodeError):
            snapshot = {}

        if snapshot.get("item_type") == "paper":
            task_id = int(snapshot.get("paper_task_id") or 0)
            if not task_id:
                return False
            if status == "approved":
                db.execute(text("""
                    UPDATE paper_tasks
                    SET status='pending', progress=0, progress_msg='审核通过，等待处理',
                        error_msg='', updated_at=:now
                    WHERE id=:id AND status='pending_review'
                """), {"id": task_id, "now": datetime.now()})
            else:
                db.execute(text("""
                    UPDATE paper_tasks
                    SET status='failed', progress=0, progress_msg='人工审核未通过',
                        error_msg=:reason, completed_at=:now, updated_at=:now
                    WHERE id=:id AND status='pending_review'
                """), {"id": task_id, "reason": comment, "now": datetime.now()})
            return True

        # 审核通过 → 使用完整内容快照写入待发池，供下一期早报优先消费。
        if status == "approved":
            if row and row[1]:
                title = str(snapshot.get("title_cn") or snapshot.get("title") or row[0] or "")
                summary = str(snapshot.get("snippet_cn") or snapshot.get("snippet") or row[3] or "")
                source = str(snapshot.get("site_name") or snapshot.get("source") or row[2] or "")
                authors = str(snapshot.get("authors") or "")
                tags = json.dumps(snapshot.get("tags") or [], ensure_ascii=False)
                published_at = snapshot.get("published_at") or datetime.now()
                try:
                    original_date = datetime.fromisoformat(
                        str(published_at).replace("Z", "+00:00")
                    ).date().isoformat()
                except (ValueError, TypeError):
                    original_date = date.today().isoformat()
                try:
                    relevance_score = float(snapshot.get("relevance_score") or 0.5)
                except (TypeError, ValueError):
                    relevance_score = 0.5
                existing_news = db.execute(
                    text("SELECT id FROM news_pool WHERE url = :u"), {"u": row[1]}
                ).fetchone()
                values = {
                    "title": title, "summary": summary, "url": row[1], "source": source,
                    "authors": authors, "tags": tags, "news_date": original_date,
                    "published_at": published_at, "score": relevance_score, "now": datetime.now(),
                }
                if existing_news:
                    values["news_id"] = int(existing_news[0])
                    db.execute(text("""
                        UPDATE news_pool SET title=:title, summary=:summary, source=:source,
                            authors=:authors, tags=:tags, news_date=:news_date,
                            published_at=:published_at, relevance_score=:score,
                            review_approved=1, is_pushed=0
                        WHERE id=:news_id
                    """), values)
                else:
                    db.execute(text("""
                        INSERT INTO news_pool
                          (title, summary, url, source, authors, tags, news_date,
                           published_at, relevance_score, created_at, review_approved)
                        VALUES (:title, :summary, :url, :source, :authors, :tags,
                                :news_date, :published_at, :score, :now, 1)
                    """), values)
        return True


# ========== 执行日志（task_runs） ==========

def create_task_run(task_type: str, trigger_source: str = "") -> int:
    """创建一条任务执行记录，返回run_id"""
    with get_db() as db:
        r = db.execute(text("""
            INSERT INTO task_runs (task_type, trigger_source, status, started_at)
            VALUES (:t, :src, 'running', :now) RETURNING id
        """), {"t": task_type, "src": trigger_source, "now": datetime.now()})
        return int(r.fetchone()[0])


def finish_task_run(run_id: int, status: str, items_collected: int = 0,
                    items_filtered: int = 0, error_msg: str = "") -> None:
    """结束一条任务执行记录"""
    with get_db() as db:
        db.execute(text("""
            UPDATE task_runs SET status = :s, finished_at = :now,
                   items_collected = :c, items_filtered = :f, error_msg = :e
            WHERE id = :id
        """), {"s": status, "now": datetime.now(), "c": items_collected,
               "f": items_filtered, "e": error_msg[:1000], "id": run_id})


def get_source_collection_run_stats(task_run_id: int) -> Dict[str, int]:
    """汇总一轮采集的来源请求结果；0 条资讯不等同于请求失败。"""
    with get_db() as db:
        row = db.execute(text("""
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS succeeded,
                   SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed
            FROM source_collection_runs
            WHERE task_run_id = :task_run_id
        """), {"task_run_id": task_run_id}).fetchone()
        return {
            "total": int(row[0] or 0),
            "succeeded": int(row[1] or 0),
            "failed": int(row[2] or 0),
        }


def get_task_runs(task_type: Optional[str] = None, status: Optional[str] = None,
                  date_str: Optional[str] = None, limit: int = 100) -> Dict[str, Any]:
    """查询执行记录 + 当日成功率统计"""
    with get_db() as db:
        sql = "SELECT * FROM task_runs WHERE 1=1"
        params: Dict[str, Any] = {"limit": limit}
        if task_type:
            sql += " AND task_type = :t"
            params["t"] = task_type
        if status:
            sql += " AND status = :s"
            params["s"] = status
        if date_str:
            sql += " AND date(started_at) = :d"
            params["d"] = date_str
        sql += " ORDER BY id DESC LIMIT :limit"
        rows = [dict(r._mapping) for r in db.execute(text(sql), params).fetchall()]
        stat = db.execute(text("""
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) AS success
            FROM task_runs WHERE date(started_at) = date('now', 'localtime')
        """)).fetchone()
        total, success = int(stat[0] or 0), int(stat[1] or 0)
        return {"items": rows, "today_total": total, "today_success": success,
                "today_success_rate": round(success / total, 3) if total else None}


def get_review_history(status: Optional[str] = None, date_str: Optional[str] = None,
                       keyword: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
    """审核历史查询：已处理（approved/rejected）的审核记录，支持状态/日期/关键词过滤"""
    with get_db() as db:
        sql = """SELECT rq.id, rq.title, rq.url, rq.source, rq.summary, rq.status,
                        rq.fact_check_result, rq.review_comment, rq.reviewed_at,
                        rq.created_at, u.username AS reviewer
                 FROM review_queue rq LEFT JOIN users u ON u.id = rq.reviewer_id
                 WHERE rq.status != 'pending'"""
        params: Dict[str, Any] = {"limit": limit}
        if status in ("approved", "rejected"):
            sql += " AND rq.status = :status"
            params["status"] = status
        if date_str:
            sql += " AND (date(rq.reviewed_at) = :d OR date(rq.created_at) = :d)"
            params["d"] = date_str
        if keyword:
            sql += " AND (rq.title LIKE :kw OR rq.summary LIKE :kw)"
            params["kw"] = f"%{keyword}%"
        sql += " ORDER BY rq.reviewed_at DESC LIMIT :limit"
        rows = db.execute(text(sql), params).fetchall()
        return [_with_audit_evidence(dict(r._mapping)) for r in rows]


# ========== 敏感词操作 ==========

def get_sensitive_words() -> List[Dict[str, Any]]:
    """获取敏感词列表"""
    with get_db() as db:
        rows = db.execute(text("SELECT id, word, category, is_active, created_at FROM sensitive_words ORDER BY created_at DESC")).fetchall()
        return [dict(r._mapping) for r in rows]


def add_sensitive_word(word: str, category: str = "general") -> bool:
    """添加敏感词"""
    try:
        with get_db() as db:
            db.execute(text("INSERT INTO sensitive_words (word, category) VALUES (:w, :c)"), {"w": word, "c": category})
        return True
    except Exception:
        return False


def update_sensitive_word(word_id: int, word: str, category: str) -> bool:
    """编辑敏感词"""
    with get_db() as db:
        r = db.execute(text(
            "UPDATE sensitive_words SET word = :w, category = :c WHERE id = :id"
        ), {"w": word, "c": category, "id": word_id})
        return r.rowcount > 0


def import_sensitive_words(lines: List[str]) -> Dict[str, Any]:
    """批量导入敏感词（TXT每行一个 / CSV: 词,分类）。返回新增/跳过/错误统计"""
    added, skipped, errors = 0, 0, []
    with get_db() as db:
        existing = {r[0] for r in db.execute(text("SELECT word FROM sensitive_words")).fetchall()}
        for i, raw in enumerate(lines, 1):
            line = raw.strip().lstrip("﻿")
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split(",")]
            word = parts[0]
            category = (parts[1] if len(parts) > 1 and parts[1] else "general").lower()
            if not word:
                continue
            if len(word) > 50:
                errors.append(f"第{i}行: 词条过长（>50字符）")
                continue
            if category not in SENSITIVE_WORD_CATEGORIES:
                errors.append(f"第{i}行: 无效分类 {category}")
                continue
            if word in existing:
                skipped += 1
                continue
            db.execute(text("INSERT INTO sensitive_words (word, category) VALUES (:w, :c)"),
                       {"w": word, "c": category})
            existing.add(word)
            added += 1
    return {"added": added, "skipped_duplicates": skipped, "errors": errors}


def delete_sensitive_word(word_id: int) -> bool:
    """删除敏感词"""
    with get_db() as db:
        result = db.execute(text("DELETE FROM sensitive_words WHERE id = :id"), {"id": word_id})
        return result.rowcount > 0


# ========== 资讯源操作 ==========

def get_news_sources() -> List[Dict[str, Any]]:
    """获取资讯源列表"""
    with get_db() as db:
        rows = db.execute(text("""
            SELECT id, name, url, source_type, category, weight, sort_order,
                   is_active, last_fetched
            FROM news_sources ORDER BY sort_order ASC, id ASC
        """)).fetchall()
        return [dict(r._mapping) for r in rows]


def add_news_source(name: str, url: str, source_type: str = "rss", category: str = "general") -> bool:
    """添加资讯源"""
    try:
        with get_db() as db:
            next_order = int(db.execute(text(
                "SELECT COALESCE(MAX(sort_order), 0) + 10 FROM news_sources"
            )).scalar() or 10)
            db.execute(text("""
                INSERT INTO news_sources (name, url, source_type, category, sort_order)
                VALUES (:n, :u, :t, :c, :sort_order)
            """), {"n": name, "u": url, "t": source_type, "c": category,
                     "sort_order": next_order})
        return True
    except Exception:
        return False


def update_news_source(source_id: int, name: str, url: str, source_type: str, category: str) -> bool:
    """编辑资讯源"""
    with get_db() as db:
        r = db.execute(text("""
            UPDATE news_sources SET name = :n, url = :u, source_type = :t, category = :c,
                   updated_at = :now WHERE id = :id
        """), {"n": name, "u": url, "t": source_type, "c": category,
               "now": datetime.now(), "id": source_id})
        return r.rowcount > 0


def toggle_news_source(source_id: int) -> bool:
    """切换资讯源启用状态"""
    with get_db() as db:
        row = db.execute(text("SELECT is_active FROM news_sources WHERE id = :id"), {"id": source_id}).fetchone()
        if not row:
            return False
        new_state = 0 if row[0] else 1
        db.execute(text("UPDATE news_sources SET is_active = :s, updated_at = :now WHERE id = :id"), {
            "s": new_state, "now": datetime.now(), "id": source_id
        })
        return True


def delete_news_source(source_id: int) -> bool:
    """删除资讯源"""
    with get_db() as db:
        result = db.execute(text("DELETE FROM news_sources WHERE id = :id"), {"id": source_id})
        return result.rowcount > 0


def reorder_news_sources(source_ids: List[int]) -> bool:
    """按前端给出的完整ID顺序原子更新采集优先级。"""
    normalized_ids = [int(value) for value in source_ids]
    if len(normalized_ids) != len(set(normalized_ids)):
        return False
    with get_db() as db:
        existing = {int(row[0]) for row in db.execute(text("SELECT id FROM news_sources")).fetchall()}
        if set(normalized_ids) != existing:
            return False
        for index, source_id in enumerate(normalized_ids, start=1):
            db.execute(text("""
                UPDATE news_sources SET sort_order=:sort_order, updated_at=:now WHERE id=:id
            """), {"sort_order": index * 10, "now": datetime.now(), "id": source_id})
        return True


# ========== 标签库与来源采集明细 ==========

def get_content_tags(active_only: bool = False) -> List[Dict[str, Any]]:
    with get_db() as db:
        where = "WHERE is_active = 1" if active_only else ""
        rows = db.execute(text(f"""
            SELECT id, name, dimension, keywords, is_active, created_at, updated_at
            FROM content_tags {where} ORDER BY dimension, id
        """)).fetchall()
        result = []
        for row in rows:
            item = dict(row._mapping)
            try:
                item["keywords"] = json.loads(item.get("keywords") or "[]")
            except (TypeError, json.JSONDecodeError):
                item["keywords"] = []
            result.append(item)
        return result


def add_content_tag(name: str, dimension: str, keywords: List[str]) -> bool:
    try:
        with get_db() as db:
            db.execute(text("""
                INSERT INTO content_tags (name, dimension, keywords) VALUES (:name, :dimension, :keywords)
            """), {"name": name, "dimension": dimension,
                     "keywords": json.dumps(keywords, ensure_ascii=False)})
        return True
    except Exception:
        return False


def update_content_tag(tag_id: int, name: str, dimension: str, keywords: List[str]) -> bool:
    with get_db() as db:
        result = db.execute(text("""
            UPDATE content_tags SET name=:name, dimension=:dimension, keywords=:keywords,
                updated_at=:now WHERE id=:id
        """), {"id": tag_id, "name": name, "dimension": dimension,
                 "keywords": json.dumps(keywords, ensure_ascii=False), "now": datetime.now()})
        return result.rowcount > 0


def toggle_content_tag(tag_id: int) -> bool:
    with get_db() as db:
        result = db.execute(text("""
            UPDATE content_tags SET is_active = CASE is_active WHEN 1 THEN 0 ELSE 1 END,
                updated_at=:now WHERE id=:id
        """), {"id": tag_id, "now": datetime.now()})
        return result.rowcount > 0


def delete_content_tag(tag_id: int) -> bool:
    with get_db() as db:
        result = db.execute(text("DELETE FROM content_tags WHERE id=:id"), {"id": tag_id})
        return result.rowcount > 0


def record_source_collection(task_run_id: int, source: Dict[str, Any], status: str,
                             item_count: int, failure_reason: str, started_at: datetime) -> None:
    """保存每个来源本轮的采集数量及真实失败原因。"""
    finished_at = datetime.now()
    with get_db() as db:
        db.execute(text("""
            INSERT INTO source_collection_runs
              (task_run_id, source_id, source_name, source_url, status, item_count,
               failure_reason, started_at, finished_at)
            VALUES (:task_run_id, :source_id, :source_name, :source_url, :status,
                    :item_count, :failure_reason, :started_at, :finished_at)
        """), {
            "task_run_id": task_run_id or None, "source_id": source.get("id"),
            "source_name": source.get("name", "未知来源"), "source_url": source.get("url", ""),
            "status": status, "item_count": item_count, "failure_reason": failure_reason[:1000],
            "started_at": started_at, "finished_at": finished_at,
        })
        if source.get("id") and status == "success":
            db.execute(text("UPDATE news_sources SET last_fetched=:now WHERE id=:id"),
                       {"now": finished_at, "id": source["id"]})


def get_system_config(key: str, default: Any = None) -> Any:
    with get_db() as db:
        row = db.execute(text("SELECT value FROM system_config WHERE key=:key"), {"key": key}).fetchone()
        if not row:
            return default
        try:
            return json.loads(row[0])
        except (TypeError, json.JSONDecodeError):
            return row[0]


def set_system_config(key: str, value: Any, description: str = "") -> None:
    encoded = json.dumps(value, ensure_ascii=False)
    with get_db() as db:
        db.execute(text("""
            INSERT INTO system_config (key, value, description, updated_at)
            VALUES (:key, :value, :description, :now)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                description=excluded.description, updated_at=excluded.updated_at
        """), {"key": key, "value": encoded, "description": description, "now": datetime.now()})


def get_source_collection_summary(limit: int = 100) -> List[Dict[str, Any]]:
    """返回各来源最近一次状态，以及所选窗口内累计采集数量。"""
    with get_db() as db:
        rows = db.execute(text("""
            WITH recent AS (
              SELECT scr.*, ROW_NUMBER() OVER (
                PARTITION BY scr.source_id ORDER BY scr.started_at DESC, scr.id DESC
              ) rn
              FROM source_collection_runs scr
              INNER JOIN news_sources ns ON ns.id = scr.source_id
            ), totals AS (
              SELECT source_id, SUM(item_count) total_count, COUNT(*) run_count
              FROM (
                SELECT scr.* FROM source_collection_runs scr
                INNER JOIN news_sources ns ON ns.id = scr.source_id
                ORDER BY scr.started_at DESC LIMIT :limit
              )
              GROUP BY source_id
            )
            SELECT r.source_name, r.source_url, r.status, r.item_count, r.failure_reason,
                   r.started_at, r.finished_at, COALESCE(t.total_count, 0) total_count,
                   COALESCE(t.run_count, 0) run_count
            FROM recent r LEFT JOIN totals t ON t.source_id=r.source_id
            WHERE r.rn=1 ORDER BY r.source_name
        """), {"limit": limit}).fetchall()
        return [dict(row._mapping) for row in rows]


# ========== 早报/资讯操作 ==========

def get_review_approved_pending(limit: int = 100) -> List[Dict[str, Any]]:
    """获取尚未进入早报的人工审核通过资讯。"""
    with get_db() as db:
        rows = db.execute(text("""
            SELECT id, title, translated_title, summary, url, source, authors, tags,
                   relevance_score, news_date, published_at, created_at
            FROM news_pool
            WHERE review_approved = 1 AND is_pushed = 0
            ORDER BY created_at ASC, id ASC
            LIMIT :limit
        """), {"limit": limit}).fetchall()
        result: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row._mapping)
            try:
                item["tags"] = json.loads(item.get("tags") or "[]")
            except (TypeError, json.JSONDecodeError):
                item["tags"] = []
            item["review_approved"] = True
            item["importance"] = "high"
            result.append(item)
        return result


def get_news_pool(limit: int = 100, news_date: Optional[str] = None) -> List[Dict[str, Any]]:
    """获取资讯池"""
    with get_db() as db:
        if news_date:
            rows = db.execute(text("""
                SELECT id, title, translated_title, summary, url, source, authors, tags,
                       relevance_score, news_date, published_at, created_at
                FROM news_pool np
                WHERE news_date = :d AND EXISTS (
                    SELECT 1 FROM news_sources ns WHERE ns.name = np.source
                )
                ORDER BY relevance_score DESC, np.created_at DESC LIMIT :lim
            """), {"d": news_date, "lim": limit}).fetchall()
        else:
            rows = db.execute(text("""
                SELECT id, title, translated_title, summary, url, source, authors, tags,
                       relevance_score, news_date, published_at, created_at
                FROM news_pool np
                WHERE EXISTS (SELECT 1 FROM news_sources ns WHERE ns.name = np.source)
                ORDER BY news_date DESC, relevance_score DESC LIMIT :lim
            """), {"lim": limit}).fetchall()
        result = []
        for row in rows:
            item = dict(row._mapping)
            try:
                item["tags"] = json.loads(item.get("tags") or "[]")
            except (TypeError, json.JSONDecodeError):
                item["tags"] = []
            result.append(item)
        return result


def insert_news_pool(item: Dict[str, Any]) -> int:
    """插入一条新闻到新闻池，若URL已存在则跳过。返回新记录ID或已存在的ID"""
    with get_db() as db:
        url = item.get("url", "").strip()
        if url:
            existing = db.execute(text("SELECT id FROM news_pool WHERE url = :u"), {"u": url}).fetchone()
            if existing:
                return int(existing[0])
        title = item.get("title", "")
        source = item.get("source", "")
        summary = item.get("summary", "")
        news_date = item.get("news_date") or date.today().isoformat()
        published_at = item.get("published_at") or datetime.now()
        result = db.execute(text("""
            INSERT INTO news_pool (title, summary, url, source, authors, tags, news_date,
                                   published_at, relevance_score, created_at)
            VALUES (:title, :summary, :url, :source, :authors, :tags, :news_date,
                    :published_at, :score, :now)
        """), {
            "title": title, "summary": summary, "url": url, "source": source,
            "authors": str(item.get("authors") or ""),
            "tags": json.dumps(item.get("tags") or [], ensure_ascii=False),
            "news_date": news_date, "score": float(item.get("relevance_score") or 0.5),
            "published_at": published_at, "now": datetime.now()
        })
        return int(result.lastrowid or 0)


def insert_review_queue(news_id: int, item_type: str, content_snapshot: Dict[str, Any],
                        trigger_reason: str = "") -> int:
    """插入审核队列（使用现有 SQLite schema 列）"""
    with get_db() as db:
        url: str = str(content_snapshot.get("news_url", "") or content_snapshot.get("url", ""))
        if url:
            existing = db.execute(text(
                "SELECT id FROM review_queue WHERE url = :u AND status = 'pending' LIMIT 1"
            ), {"u": url}).fetchone()
            if existing:
                return int(existing[0])
        result = db.execute(text("""
            INSERT INTO review_queue (title, url, source, summary, status, fact_check_result, created_at)
            VALUES (:title, :url, :source, :summary, 'pending', :snapshot, :now)
        """), {
            "title": str(content_snapshot.get("title", ""))[:500] or "(无标题)",
            "url": url,
            "source": str(content_snapshot.get("site_name", "") or content_snapshot.get("source", ""))[:200],
            "summary": str(
                content_snapshot.get("snippet_cn")
                or content_snapshot.get("snippet")
                or ""
            )[:2000],
            "snapshot": json.dumps(content_snapshot, ensure_ascii=False),
            "now": datetime.now(),
        })
        return int(result.lastrowid or 0)


def get_review_queue_by_url(url: str) -> Optional[Dict[str, Any]]:
    """根据URL查询任意状态的审核记录，避免已处理资讯被重复送审。"""
    if not url:
        return None
    with get_db() as db:
        row = db.execute(text(
            "SELECT * FROM review_queue WHERE url = :u ORDER BY id DESC LIMIT 1"
        ), {"u": url}).fetchone()
        return dict(row._mapping) if row else None


def news_pool_mark_pushed(news_ids) -> None:
    """标记新闻已推送到早报（接受单个 int 或 int 列表）"""
    if isinstance(news_ids, (int, str)):
        news_ids = [news_ids]
    if not news_ids:
        return
    with get_db() as db:
        db.execute(
            text("UPDATE news_pool SET is_pushed = 1 WHERE id IN :ids").bindparams(
                bindparam("ids", expanding=True)
            ),
            {"ids": list(news_ids)},
        )


def get_available_dates() -> List[str]:
    """获取资讯池中可查询的日期（保留给资讯查询接口）。"""
    with get_db() as db:
        rows = db.execute(text("""
            SELECT DISTINCT np.news_date FROM news_pool np
            WHERE EXISTS (SELECT 1 FROM news_sources ns WHERE ns.name = np.source)
            ORDER BY np.news_date DESC LIMIT 30
        """)).fetchall()
        return [str(r[0]) for r in rows]


def record_daily_report_pushed(report_url: str, news_count: int = 0) -> Optional[Dict[str, Any]]:
    """记录一份已成功推送到企业微信的 PDF 早报。"""
    filename = os.path.basename(report_url.split("?", 1)[0])
    if not filename or not filename.lower().endswith(".pdf"):
        logger.warning("忽略无效的早报地址: %s", report_url)
        return None

    report_path = f"/files/reports/{filename}"
    local_path = os.path.join(DATA_DIR, "reports", filename)
    if not os.path.isfile(local_path):
        logger.error("已推送早报的本地副本不存在，不写入历史记录: %s", local_path)
        return None
    file_size = os.path.getsize(local_path)
    now = datetime.now()
    report_date = now.date().isoformat()
    title = f"AI先知每日技术早报 {now.strftime('%Y-%m-%d %H:%M')}"

    with get_db() as db:
        db.execute(text("""
            INSERT INTO daily_reports
                (report_date, title, filename, report_path, file_size, news_count, pushed_at, created_at)
            VALUES
                (:report_date, :title, :filename, :report_path, :file_size, :news_count, :pushed_at, :created_at)
            ON CONFLICT(filename) DO UPDATE SET
                report_date = excluded.report_date,
                title = excluded.title,
                report_path = excluded.report_path,
                file_size = excluded.file_size,
                news_count = excluded.news_count,
                pushed_at = excluded.pushed_at
        """), {
            "report_date": report_date,
            "title": title,
            "filename": filename,
            "report_path": report_path,
            "file_size": file_size,
            "news_count": max(0, int(news_count or 0)),
            "pushed_at": now,
            "created_at": now,
        })
        row = db.execute(
            text("SELECT * FROM daily_reports WHERE filename = :filename"),
            {"filename": filename},
        ).fetchone()
        return dict(row._mapping) if row else None


def get_daily_reports(report_date: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
    """查询已推送早报副本，最新推送的排在最前。"""
    with get_db() as db:
        if report_date:
            rows = db.execute(text("""
                SELECT id, report_date, title, filename, report_path,
                       file_size, news_count, pushed_at
                FROM daily_reports
                WHERE report_date = :report_date
                ORDER BY pushed_at DESC, id DESC
                LIMIT :limit
            """), {"report_date": report_date, "limit": limit}).fetchall()
        else:
            rows = db.execute(text("""
                SELECT id, report_date, title, filename, report_path,
                       file_size, news_count, pushed_at
                FROM daily_reports
                ORDER BY pushed_at DESC, id DESC
                LIMIT :limit
            """), {"limit": limit}).fetchall()
        return [dict(row._mapping) for row in rows]


def get_daily_report_dates(limit: int = 30) -> List[str]:
    """获取存在已推送早报副本的日期。"""
    with get_db() as db:
        rows = db.execute(text("""
            SELECT DISTINCT report_date
            FROM daily_reports
            ORDER BY report_date DESC
            LIMIT :limit
        """), {"limit": limit}).fetchall()
        return [str(row[0]) for row in rows]


def get_daily_report_by_filename(filename: str) -> Optional[Dict[str, Any]]:
    """校验文件是否属于一份已成功推送的早报。"""
    safe_name = os.path.basename(filename)
    with get_db() as db:
        row = db.execute(text(
            "SELECT * FROM daily_reports WHERE filename = :filename LIMIT 1"
        ), {"filename": safe_name}).fetchone()
        return dict(row._mapping) if row else None


def get_dashboard_stats() -> Dict[str, Any]:
    """获取看板统计"""
    with get_db() as db:
        visible_filter = "EXISTS (SELECT 1 FROM news_sources ns WHERE ns.name = news_pool.source)"
        total_news = db.execute(text(
            f"SELECT COUNT(*) FROM news_pool WHERE {visible_filter}"
        )).fetchone()[0]
        total_reviews = db.execute(text("SELECT COUNT(*) FROM review_queue")).fetchone()[0]
        total_users = db.execute(text("SELECT COUNT(*) FROM users WHERE is_active = 1")).fetchone()[0]
        total_sources = db.execute(text("SELECT COUNT(*) FROM news_sources WHERE is_active = 1")).fetchone()[0]
        today = date.today()
        today_news = db.execute(text(
            f"SELECT COUNT(*) FROM news_pool WHERE news_date = :d AND {visible_filter}"
        ), {"d": today}).fetchone()[0]
        return {
            "total_news": total_news,
            "total_reviews": total_reviews,
            "total_users": total_users,
            "total_sources": total_sources,
            "today_news": today_news
        }


# ========== 论文任务操作 ==========

def create_paper_task(user_id: int, username: str, title: str, filename: str,
                      paper_path: str, status: str = "pending") -> int:
    """创建论文分析任务"""
    with get_db() as db:
        result = db.execute(text("""
            INSERT INTO paper_tasks (user_id, username, title, original_filename, paper_path, status, progress, progress_msg, created_at, updated_at)
            VALUES (:uid, :un, :t, :fn, :pp, :status, 0, :progress_msg, :now, :now)
            RETURNING id
        """), {"uid": user_id, "un": username, "t": title, "fn": filename, "pp": paper_path,
               "status": status,
               "progress_msg": "等待人工审核" if status == "pending_review" else "等待处理",
               "now": datetime.now()})
        task_id = result.fetchone()[0]
        db.commit()
        return task_id


def query_paper_tasks(
    user_id: Optional[int] = None,
    username: str = "",
    title: str = "",
    date_from: str = "",
    date_to: str = "",
    status: str = "",
    page: int = 1,
    page_size: int = 20,
) -> Dict[str, Any]:
    """按权限范围和筛选条件分页查询论文任务。"""
    conditions: List[str] = []
    params: Dict[str, Any] = {
        "limit": max(1, min(int(page_size), 100)),
        "offset": (max(1, int(page)) - 1) * max(1, min(int(page_size), 100)),
    }
    if user_id is not None:
        conditions.append("user_id = :user_id")
        params["user_id"] = int(user_id)
    if username.strip():
        conditions.append("username LIKE :username")
        params["username"] = f"%{username.strip()}%"
    if title.strip():
        conditions.append("title LIKE :title")
        params["title"] = f"%{title.strip()}%"
    if date_from:
        conditions.append("date(created_at) >= :date_from")
        params["date_from"] = date_from
    if date_to:
        conditions.append("date(created_at) <= :date_to")
        params["date_to"] = date_to
    if status:
        conditions.append("status = :status")
        params["status"] = status

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    with get_db() as db:
        total = int(db.execute(
            text(f"SELECT COUNT(*) FROM paper_tasks {where_clause}"), params,
        ).scalar() or 0)
        rows = db.execute(text(f"""
            SELECT id, user_id, username, title, original_filename, status, progress,
                   progress_msg, analysis_result, report_path, error_msg, created_at, completed_at
            FROM paper_tasks {where_clause}
            ORDER BY created_at DESC, id DESC LIMIT :limit OFFSET :offset
        """), params).fetchall()
        tasks = []
        for r in rows:
            t = dict(r._mapping)
            # 将 report_path 转为下载 URL（与 main.py @app.get("/files/{file_type}/{filename}") 一致）
            if t.get("report_path"):
                fname = os.path.basename(t["report_path"])
                t["report_url"] = f"/files/reports/{fname}"
            tasks.append(t)
        return {
            "items": tasks,
            "total": total,
            "page": max(1, int(page)),
            "page_size": params["limit"],
            "pages": max(1, (total + params["limit"] - 1) // params["limit"]),
        }


def get_paper_tasks(user_id: Optional[int] = None, limit: int = 20) -> List[Dict[str, Any]]:
    """兼容旧调用：获取最新论文任务列表。"""
    return query_paper_tasks(user_id=user_id, page_size=limit)["items"]


def get_paper_task(task_id: int) -> Optional[Dict[str, Any]]:
    """获取单个论文任务"""
    with get_db() as db:
        row = db.execute(text("SELECT * FROM paper_tasks WHERE id = :id"), {"id": task_id}).fetchone()
        return dict(row._mapping) if row else None


def update_paper_task(task_id: int, **kwargs) -> bool:
    """更新论文任务"""
    if not kwargs:
        return False
    allowed_fields = {"status", "progress", "progress_msg", "analysis_result", "report_path", "error_msg", "completed_at"}
    updates = {k: v for k, v in kwargs.items() if k in allowed_fields}
    if not updates:
        return False
    updates["updated_at"] = datetime.now()
    
    set_clause = ", ".join([f"{k} = :{k}" for k in updates])
    updates["id"] = task_id
    
    with get_db() as db:
        db.execute(text(f"UPDATE paper_tasks SET {set_clause} WHERE id = :id"), updates)
        return True


def delete_terminal_paper_task(task_id: int) -> bool:
    """仅删除已完成或失败的论文任务，避免与后台处理竞争。"""
    with get_db() as db:
        result = db.execute(text("""
            DELETE FROM paper_tasks
            WHERE id = :id AND status IN ('completed', 'failed')
        """), {"id": task_id})
        return bool(result.rowcount)


def get_pending_paper_task() -> Optional[Dict[str, Any]]:
    """获取一个待处理的论文任务（scheduler轮询用）"""
    with get_db() as db:
        row = db.execute(text("""
            SELECT * FROM paper_tasks WHERE status = 'pending' ORDER BY created_at ASC LIMIT 1
        """)).fetchone()
        return dict(row._mapping) if row else None
