"""
定时任务调度器
- 每日9:00自动生成早报
- 每60分钟增量采集资讯
- 每15秒轮询论文精析任务队列
"""
import os
import time
import uuid
import logging
import threading
from datetime import datetime, date, timedelta
from typing import Optional

import database
from utils.file.file import File, FileOps
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.date import DateTrigger

logger = logging.getLogger(__name__)

DATA_DIR = os.getenv("DATA_DIR", "/data")
WECHAT_WEBHOOK_URL = os.getenv("WECHAT_WEBHOOK_URL", "")
WECHAT_REVIEW_URL = os.getenv("WECHAT_REVIEW_URL", "")

# 调度时间可配置（需求1000091）：
# DAILY_REPORT_TIME=HH:MM 每日早报时间（默认09:00）
# DAILY_REPORT_DAYS=cron星期表达式（默认mon-fri工作日；每天用 mon-sun 或 *）
# COLLECT_INTERVAL_MINUTES=增量采集间隔分钟（默认60，最小5）
def _parse_report_time() -> tuple:
    raw = os.getenv("DAILY_REPORT_TIME", "09:00").strip()
    try:
        h, m = raw.split(":")
        h, m = int(h), int(m)
        assert 0 <= h <= 23 and 0 <= m <= 59
        return h, m
    except Exception:
        logger.warning(f"DAILY_REPORT_TIME 配置无效（{raw}），使用默认 09:00")
        return 9, 0

DAILY_REPORT_HOUR, DAILY_REPORT_MINUTE = _parse_report_time()
DAILY_REPORT_DAYS = os.getenv("DAILY_REPORT_DAYS", "mon-fri").strip() or "mon-fri"
try:
    COLLECT_INTERVAL_MINUTES = max(5, int(os.getenv("COLLECT_INTERVAL_MINUTES", "60")))
except ValueError:
    COLLECT_INTERVAL_MINUTES = 60

_scheduler = None
_running = False
_news_task_lock = threading.Lock()


def _collection_status(run_id: int) -> tuple[str, str, dict]:
    """按来源请求结果判定采集状态，资讯数量为 0 仍可代表正常无更新。"""
    if not run_id:
        # 执行记录创建失败时没有来源明细可汇总，不能据此误报采集失败。
        return "success", "", {"total": 0, "succeeded": 0, "failed": 0}
    stats = database.get_source_collection_run_stats(run_id)
    total, succeeded, failed = stats["total"], stats["succeeded"], stats["failed"]
    if total == 0:
        return "failed", "未执行任何启用的资讯源", stats
    if succeeded == 0:
        return "failed", f"全部 {failed} 个资讯源请求失败", stats
    if failed:
        return "partial", f"{failed}/{total} 个资讯源请求失败", stats
    return "success", "", stats


def _execute_news_task(task_type: str, invoke_args: dict):
    """统一任务执行器：执行记录（task_runs）+ 采集全失败/任务异常统一告警"""
    from utils.alert import send_alert
    run_id = 0
    try:
        run_id = database.create_task_run(task_type, invoke_args.get("trigger_source", ""))
    except Exception as e:
        logger.warning(f"创建执行记录失败: {e}")
    try:
        from graphs.graph import main_graph
        invoke_args = dict(invoke_args)
        invoke_args["run_id"] = str(run_id or "")
        result = main_graph.invoke(invoke_args)
        collected = len(result.get("raw_news") or [])
        filtered = len(result.get("filtered_news") or [])
        collection_status, collection_message, _ = _collection_status(run_id)
        if collection_status == "failed":
            # 只有全部来源真实请求失败（或没有启用来源）才告警；正常无更新不告警。
            send_alert("collect_failed", f"{task_type}: 资讯源采集失败",
                       collection_message or "请检查网络与资讯源配置")
            if run_id:
                database.finish_task_run(
                    run_id, "failed", collected, filtered, collection_message,
                )
        elif task_type == "daily_news":
            report_url = str(result.get("daily_report_url") or "")
            push_result = str(result.get("wechat_push_result") or "")
            if not report_url:
                # 来源请求成功但没有更新、没有相关内容或没有审核通过项，均是正常空结果。
                status = collection_status
                error_msg = collection_message
            elif "成功1条" in push_result and "失败0条" in push_result:
                status = collection_status
                error_msg = collection_message
            else:
                status = "failed"
                error_msg = f"早报已生成但企微文件推送失败：{push_result or '无推送结果'}"
            if run_id:
                database.finish_task_run(run_id, status, collected, filtered, error_msg)
        else:
            if run_id:
                database.finish_task_run(
                    run_id, collection_status, collected, filtered, collection_message,
                )
        return result
    except Exception as e:
        logger.error(f"{task_type}任务失败: {e}", exc_info=True)
        send_alert("task_failed", f"{task_type} 任务执行异常", str(e))
        if run_id:
            try:
                database.finish_task_run(run_id, "failed", 0, 0, str(e))
            except Exception:
                pass
        return None


def _run_news_task(task_type: str, invoke_args: dict):
    """所有手动和定时资讯任务共用同一互斥锁，杜绝重叠执行。"""
    if not _news_task_lock.acquire(blocking=False):
        logger.warning(f"已有资讯任务运行，跳过本次 {task_type}")
        try:
            run_id = database.create_task_run(task_type, invoke_args.get("trigger_source", ""))
            database.finish_task_run(run_id, "partial", 0, 0, "已有资讯任务运行，本次跳过")
        except Exception as e:
            logger.warning(f"记录跳过任务失败: {e}")
        return None
    try:
        return _execute_news_task(task_type, invoke_args)
    finally:
        _news_task_lock.release()


def _do_daily_news():
    """执行每日早报任务"""
    logger.info("开始执行每日早报任务")
    result = _run_news_task("daily_news", {
        "workflow_mode": "daily_news",
        "wechat_webhook_url": WECHAT_WEBHOOK_URL,
        "review_webhook_url": WECHAT_REVIEW_URL,
        "trigger_source": "schedule",
        "skip_wechat_push": not bool(WECHAT_WEBHOOK_URL)
    })
    if result:
        logger.info(f"每日早报任务完成: {result.get('daily_report_url', 'N/A')}")


def _do_incremental_collect():
    """增量采集资讯"""
    logger.info("开始增量采集资讯")
    result = _run_news_task("incremental_collect", {
        "workflow_mode": "hourly_collect",
        # 增量采集：不推早报摘要（wechat_push_node 按 trigger_source 判断），
        # 仅将存疑内容推送到审核群
        "wechat_webhook_url": "",
        "review_webhook_url": WECHAT_REVIEW_URL,
        "trigger_source": "incremental",
        "skip_wechat_push": not bool(WECHAT_REVIEW_URL)
    })
    if result:
        logger.info("增量采集完成")


WEEKDAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _default_report_schedule() -> dict:
    days = DAILY_REPORT_DAYS.lower()
    if days in {"*", "mon-sun"}:
        mode, weekday = "daily", 0
    elif days in WEEKDAY_NAMES:
        mode, weekday = "weekly", WEEKDAY_NAMES.index(days)
    else:
        # 兼容原有默认 mon-fri，并在前端明确展示为“工作日”。
        mode, weekday = "weekdays", 0
    return {
        "enabled": True,
        "mode": mode,
        "time": f"{DAILY_REPORT_HOUR:02d}:{DAILY_REPORT_MINUTE:02d}",
        "weekday": weekday,
        "run_at": "",
    }


def get_report_schedule() -> dict:
    default = _default_report_schedule()
    saved = database.get_system_config("report_schedule", {})
    if isinstance(saved, dict):
        default.update(saved)
    return default


def validate_report_schedule(schedule: dict, require_future: bool = True) -> dict:
    """校验管理员配置的早报推送计划。"""
    mode = str(schedule.get("mode") or "weekdays").strip().lower()
    if mode not in {"daily", "weekdays", "weekly", "once"}:
        raise ValueError("早报计划类型必须为 daily/weekdays/weekly/once")
    result = {
        "enabled": bool(schedule.get("enabled", True)),
        "mode": mode,
        "time": str(schedule.get("time") or "09:00").strip(),
        "weekday": int(schedule.get("weekday") or 0),
        "run_at": str(schedule.get("run_at") or "").strip(),
    }
    try:
        hour, minute = (int(value) for value in result["time"].split(":"))
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError
        result["time"] = f"{hour:02d}:{minute:02d}"
    except Exception as e:
        raise ValueError("执行时间必须为HH:MM") from e
    if not 0 <= result["weekday"] <= 6:
        raise ValueError("星期必须在0到6之间")
    if mode == "once" and not result["enabled"] and not result["run_at"]:
        return result
    if mode == "once":
        try:
            run_at = datetime.fromisoformat(result["run_at"])
        except (TypeError, ValueError) as e:
            raise ValueError("指定时间必须为有效日期时间") from e
        if require_future and run_at <= datetime.now():
            raise ValueError("指定执行时间必须晚于当前时间")
        result["run_at"] = run_at.isoformat(timespec="minutes")
    return result


def _do_daily_news_once():
    try:
        _do_daily_news()
    finally:
        schedule = get_report_schedule()
        if schedule.get("mode") == "once":
            schedule["enabled"] = False
            database.set_system_config("report_schedule", schedule, "管理员早报推送计划")


def configure_report_schedule(schedule: Optional[dict] = None, persist: bool = True) -> dict:
    """保存并立即替换早报任务，支持每日、工作日、每周和一次性指定时间。"""
    global _scheduler
    normalized = validate_report_schedule(schedule or get_report_schedule(), require_future=persist)
    if persist:
        database.set_system_config("report_schedule", normalized, "管理员早报推送计划")

    if _scheduler:
        existing = _scheduler.get_job("daily_news")
        if existing:
            _scheduler.remove_job("daily_news")
        if normalized["enabled"]:
            mode = normalized["mode"]
            job_func = _do_daily_news
            if mode in {"daily", "weekdays", "weekly"}:
                hour, minute = (int(value) for value in normalized["time"].split(":"))
                day_of_week = "*" if mode == "daily" else (
                    "mon-fri" if mode == "weekdays" else WEEKDAY_NAMES[normalized["weekday"]]
                )
                trigger = CronTrigger(day_of_week=day_of_week, hour=hour, minute=minute)
            else:
                run_at = datetime.fromisoformat(normalized["run_at"])
                if run_at <= datetime.now():
                    normalized["enabled"] = False
                    database.set_system_config("report_schedule", normalized, "管理员早报推送计划")
                    return normalized
                trigger = DateTrigger(run_date=run_at)
                job_func = _do_daily_news_once
            _scheduler.add_job(
                job_func, trigger, id="daily_news", replace_existing=True,
                max_instances=1, coalesce=True, misfire_grace_time=300,
            )
    return normalized


def get_report_schedule_status() -> dict:
    schedule = get_report_schedule()
    job = _scheduler.get_job("daily_news") if _scheduler else None
    schedule["next_run_time"] = job.next_run_time.isoformat() if job and job.next_run_time else None
    return schedule


def get_collection_schedule() -> dict:
    default = {
        "enabled": True,
        "mode": "interval",
        "interval_minutes": COLLECT_INTERVAL_MINUTES,
        "time": "09:00",
        "weekday": 0,
        "run_at": "",
    }
    saved = database.get_system_config("collection_schedule", {})
    if isinstance(saved, dict):
        default.update(saved)
    return default


def validate_collection_schedule(schedule: dict, require_future: bool = True) -> dict:
    """规范化管理员配置，并拒绝无法安全调度的值。"""
    mode = str(schedule.get("mode") or "interval").strip().lower()
    if mode not in {"interval", "daily", "weekly", "once"}:
        raise ValueError("采集计划类型必须为 interval/daily/weekly/once")
    result = {
        "enabled": bool(schedule.get("enabled", True)),
        "mode": mode,
        "interval_minutes": int(schedule.get("interval_minutes") or COLLECT_INTERVAL_MINUTES),
        "time": str(schedule.get("time") or "09:00").strip(),
        "weekday": int(schedule.get("weekday") or 0),
        "run_at": str(schedule.get("run_at") or "").strip(),
    }
    if not 5 <= result["interval_minutes"] <= 10080:
        raise ValueError("间隔分钟必须在5到10080之间")
    try:
        hour, minute = (int(value) for value in result["time"].split(":"))
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError
        result["time"] = f"{hour:02d}:{minute:02d}"
    except Exception as e:
        raise ValueError("执行时间必须为HH:MM") from e
    if not 0 <= result["weekday"] <= 6:
        raise ValueError("星期必须在0到6之间")
    if mode == "once":
        try:
            run_at = datetime.fromisoformat(result["run_at"])
        except (TypeError, ValueError) as e:
            raise ValueError("指定时间必须为有效日期时间") from e
        if require_future and run_at <= datetime.now():
            raise ValueError("指定执行时间必须晚于当前时间")
        result["run_at"] = run_at.isoformat(timespec="minutes")
    return result


def _do_incremental_collect_once():
    try:
        _do_incremental_collect()
    finally:
        schedule = get_collection_schedule()
        if schedule.get("mode") == "once":
            schedule["enabled"] = False
            database.set_system_config("collection_schedule", schedule, "管理员采集计划")


def configure_collection_schedule(schedule: Optional[dict] = None, persist: bool = True) -> dict:
    """保存并立即替换内存中的增量采集任务；不实现停机补跑。"""
    global _scheduler
    normalized = validate_collection_schedule(schedule or get_collection_schedule(), require_future=persist)
    if persist:
        database.set_system_config("collection_schedule", normalized, "管理员采集计划")

    if _scheduler:
        existing = _scheduler.get_job("incremental_collect")
        if existing:
            _scheduler.remove_job("incremental_collect")
        if normalized["enabled"]:
            mode = normalized["mode"]
            job_func = _do_incremental_collect
            if mode == "interval":
                trigger = IntervalTrigger(minutes=normalized["interval_minutes"])
            elif mode == "daily":
                hour, minute = (int(value) for value in normalized["time"].split(":"))
                trigger = CronTrigger(hour=hour, minute=minute)
            elif mode == "weekly":
                hour, minute = (int(value) for value in normalized["time"].split(":"))
                trigger = CronTrigger(day_of_week=WEEKDAY_NAMES[normalized["weekday"]],
                                      hour=hour, minute=minute)
            else:
                run_at = datetime.fromisoformat(normalized["run_at"])
                if run_at <= datetime.now():
                    normalized["enabled"] = False
                    database.set_system_config("collection_schedule", normalized, "管理员采集计划")
                    return normalized
                trigger = DateTrigger(run_date=run_at)
                job_func = _do_incremental_collect_once
            _scheduler.add_job(
                job_func, trigger, id="incremental_collect", replace_existing=True,
                max_instances=1, coalesce=True, misfire_grace_time=300,
            )
    return normalized


def get_collection_schedule_status() -> dict:
    schedule = get_collection_schedule()
    job = _scheduler.get_job("incremental_collect") if _scheduler else None
    schedule["next_run_time"] = job.next_run_time.isoformat() if job and job.next_run_time else None
    return schedule


def _process_paper_task(task: dict):
    """处理单个论文任务"""
    task_id = task["id"]
    title = task.get("title", "")
    paper_path = task.get("paper_path", "")
    
    try:
        logger.info(f"开始处理论文任务 #{task_id}: {title}")
        
        # 更新进度：解析中
        database.update_paper_task(
            task_id, status="parsing", progress=20,
            progress_msg="正在解析PDF文档..."
        )
        
        # 构造File对象
        paper_file = File(url=paper_path, file_type="document")
        
        # 调用论文精析工作流
        from graphs.graph import main_graph
        result = main_graph.invoke({
            "workflow_mode": "paper_analysis",
            "paper_file": paper_file,
            "wechat_webhook_url": "",
            "skip_wechat_push": True,
            "trigger_source": "paper_task"
        })
        
        report_url = result.get("paper_report_url", "")
        
        # 如果返回的是URL，下载到本地reports目录
        report_path = ""
        if report_url:
            if report_url.startswith("http"):
                # 下载远程报告到本地
                import requests
                reports_dir = os.path.join(DATA_DIR, "reports")
                os.makedirs(reports_dir, exist_ok=True)
                safe_title = "".join(c for c in title[:50] if c.isalnum() or c in (' ', '-', '_')).strip()
                local_name = f"paper_{task_id}_{safe_title or 'report'}.pdf"
                local_path = os.path.join(reports_dir, local_name)
                try:
                    resp = requests.get(report_url, timeout=60)
                    if resp.status_code == 200:
                        with open(local_path, "wb") as f:
                            f.write(resp.content)
                        report_path = f"/files/reports/{local_name}"
                        logger.info(f"报告已下载到本地: {report_path}")
                except Exception as e:
                    logger.warning(f"下载报告失败，使用远程URL: {e}")
                    report_path = report_url
            else:
                report_path = report_url
        
        # 更新任务为完成
        database.update_paper_task(
            task_id, status="completed", progress=100,
            progress_msg="分析完成！",
            report_path=report_path,
            completed_at=datetime.now()
        )
        logger.info(f"论文任务 #{task_id} 处理完成")
        
    except Exception as e:
        logger.error(f"论文任务 #{task_id} 处理失败: {e}", exc_info=True)
        database.update_paper_task(
            task_id, status="failed", progress=0,
            progress_msg="处理失败",
            error_msg=str(e),
            completed_at=datetime.now()
        )


def _poll_paper_tasks():
    """轮询论文任务队列"""
    try:
        task = database.get_pending_paper_task()
        if task:
            _process_paper_task(task)
    except Exception as e:
        logger.error(f"轮询论文任务失败: {e}", exc_info=True)


def start_scheduler():
    """启动调度器"""
    global _scheduler, _running
    if _running:
        logger.warning("调度器已在运行")
        return
    
    # 启动时清理上次进程中断遗留的 running 记录
    try:
        from sqlalchemy import text as _text
        with database.get_db() as _db:
            _db.execute(_text(
                "UPDATE task_runs SET status='failed', error_msg='进程重启中断' WHERE status='running'"))
    except Exception as e:
        logger.warning(f"清理遗留执行记录失败: {e}")

    try:
        _scheduler = BackgroundScheduler()
        
        # 管理员早报计划（每日/工作日/每周/一次性指定时间）
        configure_report_schedule(get_report_schedule(), persist=False)

        # 管理员采集计划（间隔/每日/每周/一次性指定时间）
        configure_collection_schedule(get_collection_schedule(), persist=False)
        
        # 每15秒轮询论文任务
        _scheduler.add_job(
            _poll_paper_tasks,
            IntervalTrigger(seconds=15),
            id='poll_paper_tasks',
            replace_existing=True
        )
        
        _scheduler.start()
        _running = True
        report_schedule = get_report_schedule_status()
        collection_schedule = get_collection_schedule_status()
        logger.info(
            f"调度器启动：早报计划={report_schedule.get('mode')}，"
            f"下次={report_schedule.get('next_run_time')}；"
            f"增量采集计划={collection_schedule.get('mode')}，"
            f"下次={collection_schedule.get('next_run_time')}，论文任务每15秒轮询")
    except Exception as e:
        logger.error(f"调度器启动失败: {e}", exc_info=True)


def stop_scheduler():
    """停止调度器"""
    global _scheduler, _running
    _running = False
    if _scheduler:
        try:
            _scheduler.shutdown(wait=False)
        except Exception:
            pass
        _scheduler = None
    logger.info("调度器已停止")
