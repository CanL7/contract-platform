"""批量抽取队列：持久化任务、有界并发、启动恢复。"""

from __future__ import annotations

import logging
import threading
from typing import Any

from . import store
from .config import CONFIG
from .pipeline import extract_document

logger = logging.getLogger(__name__)
_stop = threading.Event()
_threads: list[threading.Thread] = []


def concurrency() -> int:
    try:
        value = int(CONFIG.get("queueConcurrency", 2))
    except (TypeError, ValueError):
        return 2
    return max(1, min(value, 10))


def poll_interval() -> float:
    try:
        value = float(CONFIG.get("queuePollSeconds", 0.5))
    except (TypeError, ValueError):
        return 0.5
    return max(0.2, min(value, 5.0))


def _mark_failed(job_id: str, exc: BaseException) -> None:
    try:
        store.finish_job(job_id, "failed", error=f"{type(exc).__name__}: {exc}")
    except Exception:  # noqa: BLE001 - 连标记失败都失败时只能记日志
        logger.exception("标记任务失败时出错 job=%s", job_id)


def run_check_job(job: dict[str, Any]) -> dict[str, Any]:
    """核查清单任务执行钩子（PR-3 接入 app.checklist.run_check）。"""
    raise NotImplementedError("核查清单执行引擎尚未接入（由 PR-3 实现）")


def _process_one() -> bool:
    try:
        job = store.claim_job()
    except Exception:  # noqa: BLE001 - 领取失败时没有任务可标记
        logger.exception("领取队列任务失败")
        return False
    if not job:
        return False
    job_type = job.get("jobType") or "extract"
    if job_type == "check":
        try:
            check_run = run_check_job(job)
        except Exception as exc:  # noqa: BLE001
            logger.exception("核查任务失败 job=%s", job["id"])
            _mark_failed(job["id"], exc)
            return True
        try:
            store.finish_job(job["id"], "succeeded", check_run_id=check_run.get("id"))
        except Exception as exc:  # noqa: BLE001
            logger.exception("写入核查成功状态失败 job=%s", job["id"])
            _mark_failed(job["id"], RuntimeError(f"写入成功状态失败: {exc}"))
        return True
    try:
        extraction = extract_document(
            job["documentId"], job.get("model"), job.get("scope") or "general",
            job.get("templateId"),
        )
    except Exception as exc:  # noqa: BLE001 - 单任务失败要落库，不能打断队列
        logger.exception("抽取失败 job=%s", job["id"])
        _mark_failed(job["id"], exc)
        return True
    try:
        store.finish_job(job["id"], "succeeded", extraction_id=extraction.get("id"))
    except Exception as exc:  # noqa: BLE001 - 写库失败也要让任务可重试
        logger.exception("写入成功状态失败 job=%s", job["id"])
        _mark_failed(job["id"], RuntimeError(f"写入成功状态失败: {exc}"))
    return True


def _worker() -> None:
    while not _stop.is_set():
        try:
            worked = _process_one()
        except Exception:  # noqa: BLE001 - 工作线程不能因为意外异常退出
            logger.exception("队列工作线程异常")
            worked = False
        if not worked:
            _stop.wait(poll_interval())


def recover() -> int:
    """把上次服务关闭时遗留的 running 任务重新排队。"""
    return store.recover_jobs()


def start() -> None:
    if _threads:
        return
    _stop.clear()
    for index in range(concurrency()):
        thread = threading.Thread(target=_worker, name=f"extract-queue-{index}", daemon=True)
        thread.start()
        _threads.append(thread)


def stop() -> None:
    _stop.set()
    for thread in _threads:
        thread.join(timeout=2)
    _threads.clear()


def enqueue(document_ids: list[str], model: str | None,
            scope: str = "general", template_id: str | None = None,
            *, pack_id: str = "contract") -> list[dict[str, Any]]:
    return store.create_jobs(document_ids, model, scope, template_id,
                             pack_id=pack_id, job_type="extract")


def enqueue_check(document_ids: list[str], model: str | None,
                  pack_id: str = "contract",
                  payload: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    return store.create_jobs(document_ids, model, "general", None,
                             pack_id=pack_id, job_type="check", payload=payload)


def retry_job(job_id: str, model: str | None = None) -> dict[str, Any] | None:
    return store.retry_job(job_id, model)


def cancel_job(job_id: str) -> dict[str, Any] | None:
    return store.cancel_job(job_id)


def list_jobs() -> list[dict[str, Any]]:
    return store.list_jobs()


def active_job(document_id: str, job_type: str | None = "extract") -> dict[str, Any] | None:
    return store.active_job(document_id, job_type=job_type)


def clear_finished() -> int:
    return store.clear_finished_jobs()


def get_job(job_id: str) -> dict[str, Any] | None:
    return store.get_job(job_id)


def drain_once() -> int:
    """测试用：同步处理一个排队任务，返回是否处理了任务。"""
    return 1 if _process_one() else 0
