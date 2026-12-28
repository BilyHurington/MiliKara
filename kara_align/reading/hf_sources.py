"""Hugging Face download source probing, fast concurrent selection, and error formatting."""

from __future__ import annotations

from contextlib import contextmanager
import errno
import os
import queue
import ssl
import sys
import threading
import time
from typing import Callable, Iterator
import urllib.error
from urllib.parse import urlsplit

import httpx

from ..interfaces import Cancelled

HF_OFFICIAL_ENDPOINT = "https://huggingface.co"
HF_MIRROR_ENDPOINT = "https://hf-mirror.com"

DOWNLOAD_SOURCE_MODES = ("auto", "hf-mirror", "huggingface", "custom")

SOURCE_LABELS: dict[str, str] = {
    "auto": "自动选择（并发测速）",
    "hf-mirror": "HF-Mirror 国内镜像",
    "huggingface": "Hugging Face 官方",
    "custom": "自定义镜像",
}

_NON_RETRYABLE_HF_CLASSES = frozenset({
    "RepositoryNotFoundError",
    "RevisionNotFoundError",
    "GatedRepoError",
    "EntryNotFoundError",
    "LocalEntryNotFoundError",
    "BadRequestError",
    "DisabledRepoError",
})
_NON_RETRYABLE_HTTP_STATUSES = frozenset({400, 401, 403, 404, 405, 410, 451})


def is_official_endpoint(endpoint: str) -> bool:
    """Return True only when ``endpoint`` points to official Hugging Face."""
    return (endpoint or "").strip().rstrip("/").lower() == HF_OFFICIAL_ENDPOINT


@contextmanager
def mirror_xet_disabled(disable: bool) -> Iterator[None]:
    """Disable Hugging Face Xet transfers while using a non-official mirror endpoint."""
    if not disable:
        yield
        return
    prev_env = os.environ.get("HF_HUB_DISABLE_XET")
    hf_consts = sys.modules.get("huggingface_hub.constants")
    has_const = hf_consts is not None and hasattr(hf_consts, "HF_HUB_DISABLE_XET")
    prev_const = getattr(hf_consts, "HF_HUB_DISABLE_XET", None) if has_const else None
    os.environ["HF_HUB_DISABLE_XET"] = "1"
    if has_const:
        setattr(hf_consts, "HF_HUB_DISABLE_XET", True)
    try:
        yield
    finally:
        if prev_env is None:
            os.environ.pop("HF_HUB_DISABLE_XET", None)
        else:
            os.environ["HF_HUB_DISABLE_XET"] = prev_env
        if has_const:
            setattr(hf_consts, "HF_HUB_DISABLE_XET", prev_const)


def validate_custom_endpoint(url: str) -> str:
    """Validate and normalize an optional custom Hugging Face mirror base URL."""
    s = (url or "").strip().rstrip("/")
    if not s:
        return ""
    if any(ch.isspace() for ch in s):
        raise ValueError("自定义镜像地址不能包含空白字符")
    parts = urlsplit(s)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("自定义镜像地址必须是 http:// 或 https:// 开头的有效网址")
    if parts.username or parts.password:
        raise ValueError("自定义镜像地址不能包含账号密码")
    if parts.query or parts.fragment:
        raise ValueError("自定义镜像地址不能包含查询参数或锚点")
    return s


def _exception_chain(exc: BaseException, limit: int = 8) -> list[BaseException]:
    chain: list[BaseException] = []
    cur: BaseException | None = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen and len(chain) < limit:
        seen.add(id(cur))
        chain.append(cur)
        cur = cur.__cause__ or cur.__context__
    return chain


def is_disk_full_error(exc: BaseException) -> bool:
    """Return True if ``exc`` or its cause chain indicates ENOSPC / disk full."""
    for err in _exception_chain(exc):
        if isinstance(err, OSError) and (
            getattr(err, "errno", None) == errno.ENOSPC
            or getattr(err, "winerror", None) in (112, 39)
        ):
            return True
    return False


def is_retryable_download_error(exc: BaseException) -> bool:
    """Return True only for transient network/timeout/5xx/429 errors where mirror fallback makes sense."""
    if isinstance(exc, (Cancelled, KeyboardInterrupt)) or is_disk_full_error(exc):
        return False
    chain = _exception_chain(exc)
    for err in chain:
        if isinstance(err, Cancelled) or type(err).__name__ in _NON_RETRYABLE_HF_CLASSES:
            return False
        status = getattr(getattr(err, "response", None), "status_code", None)
        if status is None:
            status = getattr(err, "status_code", None)
        if isinstance(status, int):
            if status in _NON_RETRYABLE_HTTP_STATUSES:
                return False
            if status in (408, 429) or status >= 500:
                return True

    req_mod = sys.modules.get("requests")
    req_exc = getattr(req_mod, "exceptions", None) if req_mod is not None else None
    urllib3_mod = sys.modules.get("urllib3")
    urllib3_exc = getattr(urllib3_mod, "exceptions", None) if urllib3_mod is not None else None

    for err in chain:
        if isinstance(
            err,
            (
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.ProxyError,
                httpx.RemoteProtocolError,
                httpx.PoolTimeout,
                TimeoutError,
                ConnectionError,
                ssl.SSLError,
                urllib.error.URLError,
            ),
        ):
            return True
        if req_exc is not None:
            retry_req = tuple(
                t for t in (
                    getattr(req_exc, "Timeout", None),
                    getattr(req_exc, "ConnectionError", None),
                    getattr(req_exc, "ProxyError", None),
                    getattr(req_exc, "SSLError", None),
                    getattr(req_exc, "ChunkedEncodingError", None),
                )
                if isinstance(t, type)
            )
            if retry_req and isinstance(err, retry_req):
                return True
        if urllib3_exc is not None:
            u3_http = getattr(urllib3_exc, "HTTPError", None)
            if isinstance(u3_http, type) and isinstance(err, u3_http):
                return True
    return False


def _friendly_request_error(exc: BaseException) -> str:
    try:
        if isinstance(exc, httpx.TimeoutException):
            return "连接超时"
        if isinstance(exc, httpx.ProxyError):
            return "代理服务器连接失败"
        if isinstance(exc, httpx.ConnectError):
            chain_text = " ".join(str(e).lower() for e in _exception_chain(exc))
            if any(isinstance(e, ssl.SSLError) for e in _exception_chain(exc)) or "ssl" in chain_text or "cert" in chain_text:
                return "SSL/TLS 证书握手失败"
            return "无法建立网络连接"
        if isinstance(exc, httpx.HTTPError):
            return f"请求失败（{type(exc).__name__}）"

        req_mod = sys.modules.get("requests")
        req_exc = getattr(req_mod, "exceptions", None) if req_mod is not None else None
        if req_exc is not None:
            if isinstance(getattr(req_exc, "Timeout", None), type) and isinstance(exc, req_exc.Timeout):
                return "连接超时"
            if isinstance(getattr(req_exc, "SSLError", None), type) and isinstance(exc, req_exc.SSLError):
                return "SSL/TLS 证书握手失败"
            if isinstance(getattr(req_exc, "ProxyError", None), type) and isinstance(exc, req_exc.ProxyError):
                return "代理服务器连接失败"
            if isinstance(getattr(req_exc, "ConnectionError", None), type) and isinstance(exc, req_exc.ConnectionError):
                return "无法建立网络连接"
            if isinstance(getattr(req_exc, "RequestException", None), type) and isinstance(exc, req_exc.RequestException):
                return f"请求失败（{type(exc).__name__}）"

        if isinstance(exc, TimeoutError):
            return "连接超时"
        if isinstance(exc, ssl.SSLError):
            return "SSL/TLS 证书握手失败"
        if isinstance(exc, ConnectionError):
            return "无法建立网络连接"
        return f"{type(exc).__name__}: {exc}"
    except Exception:
        return "网络连接失败"


def probe_endpoint(endpoint: str, model_id: str, *, timeout: float = 4.0) -> tuple[bool, float, str]:
    """Probe ``{endpoint}/api/models/{model_id}`` once with zero retries."""
    url = f"{endpoint.rstrip('/')}/api/models/{model_id}"
    t0 = time.monotonic()
    try:
        resp = httpx.get(
            url,
            timeout=httpx.Timeout(timeout, connect=timeout),
            follow_redirects=True,
            headers={"User-Agent": "MiliKara/asr-probe"},
        )
        elapsed = time.monotonic() - t0
        if resp.status_code == 200:
            try:
                data = resp.json()
            except ValueError:
                return False, elapsed, "镜像返回了异常内容（可能被网络拦截或劫持）"
            if not isinstance(data, dict) or str(data.get("id") or "").lower() != model_id.lower():
                return False, elapsed, "镜像返回了异常内容（可能被网络拦截或劫持）"
            return True, elapsed, "ok"
        if resp.status_code in (401, 403):
            return False, elapsed, f"无权访问（HTTP {resp.status_code}）"
        if resp.status_code == 404:
            return False, elapsed, "镜像中未找到该模型仓库（HTTP 404）"
        if resp.status_code >= 500:
            return False, elapsed, f"服务器错误（HTTP {resp.status_code}）"
        return False, elapsed, f"HTTP {resp.status_code}"
    except Exception as exc:
        return False, time.monotonic() - t0, _friendly_request_error(exc)


def probe_endpoint_bounded(
    endpoint: str,
    model_id: str,
    *,
    timeout: float = 4.0,
    probe_fn: Callable[..., tuple[bool, float, str]] | None = None,
) -> tuple[bool, float, str]:
    """Run ``probe_endpoint`` inside a daemon thread so a hung DNS lookup cannot block past deadline."""
    probe = probe_fn or probe_endpoint
    q: queue.Queue[tuple[bool, float, str]] = queue.Queue(maxsize=1)

    def _worker() -> None:
        t0 = time.monotonic()
        try:
            res = probe(endpoint, model_id, timeout=timeout)
        except Exception as exc:
            res = (False, time.monotonic() - t0, _friendly_request_error(exc))
        q.put(res)

    threading.Thread(target=_worker, daemon=True).start()
    try:
        return q.get(timeout=max(0.2, float(timeout) + 0.5))
    except queue.Empty:
        return False, float(timeout), "连接超时"


def resolve_endpoints(
    source: str,
    model_id: str,
    *,
    custom_endpoint: str = "",
    timeout: float = 4.5,
    probe_fn: Callable[..., tuple[bool, float, str]] | None = None,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Resolve ordered candidate ``(source_key, endpoint_url)`` list and any probe failures.

    In ``auto`` mode, concurrently probes official Hugging Face and HF-Mirror using
    daemon threads and returns immediately once the fastest healthy source responds.
    """
    mode = (source or "auto").strip()
    if mode not in DOWNLOAD_SOURCE_MODES:
        raise ValueError(f"未知的下载源 {source!r}（可选：{', '.join(DOWNLOAD_SOURCE_MODES)}）")
    probe = probe_fn or probe_endpoint

    if mode == "hf-mirror":
        ok, _dt, reason = probe_endpoint_bounded(HF_MIRROR_ENDPOINT, model_id, timeout=timeout, probe_fn=probe)
        if ok:
            return [("hf-mirror", HF_MIRROR_ENDPOINT)], []
        return [], [(SOURCE_LABELS["hf-mirror"], reason)]

    if mode == "huggingface":
        ok, _dt, reason = probe_endpoint_bounded(HF_OFFICIAL_ENDPOINT, model_id, timeout=timeout, probe_fn=probe)
        if ok:
            return [("huggingface", HF_OFFICIAL_ENDPOINT)], []
        return [], [(SOURCE_LABELS["huggingface"], reason)]

    if mode == "custom":
        ep = validate_custom_endpoint(custom_endpoint)
        if not ep:
            raise ValueError("选择自定义镜像时请填写镜像地址")
        ok, _dt, reason = probe_endpoint_bounded(ep, model_id, timeout=timeout, probe_fn=probe)
        if ok:
            return [("custom", ep)], []
        return [], [(f"自定义镜像（{ep}）", reason)]

    # mode == "auto": concurrent race using daemon threads so a hung endpoint never blocks us
    targets = [
        ("huggingface", HF_OFFICIAL_ENDPOINT),
        ("hf-mirror", HF_MIRROR_ENDPOINT),
    ]
    q: queue.Queue[tuple[str, str, bool, float, str]] = queue.Queue()

    def _worker(src_key: str, ep: str) -> None:
        try:
            ok, dt, reason = probe(ep, model_id, timeout=timeout)
        except Exception as exc:
            ok, dt, reason = False, timeout, _friendly_request_error(exc)
        q.put((src_key, ep, ok, dt, reason))

    for src_key, ep in targets:
        threading.Thread(target=_worker, args=(src_key, ep), daemon=True).start()

    failures: list[tuple[str, str]] = []
    deadline = time.monotonic() + max(0.2, float(timeout) + 0.5)
    remaining = len(targets)
    while remaining > 0:
        wait = deadline - time.monotonic()
        if wait <= 0:
            break
        try:
            src_key, ep, ok, _dt, reason = q.get(timeout=wait)
        except queue.Empty:
            break
        remaining -= 1
        if ok:
            others = [(k, u) for k, u in targets if k != src_key and SOURCE_LABELS[k] not in {lbl for lbl, _ in failures}]
            return [(src_key, ep), *others], failures
        failures.append((SOURCE_LABELS.get(src_key, src_key), reason))

    failed_labels = {lbl for lbl, _ in failures}
    for src_key, _ep in targets:
        lbl = SOURCE_LABELS.get(src_key, src_key)
        if lbl not in failed_labels:
            failures.append((lbl, "连接超时"))
    return [], failures


def format_download_error(model_id: str, failures: list[tuple[str, str]]) -> str:
    """Format a clear Chinese error summary with fallback hints."""
    if failures:
        parts = [f"{lbl}：{reason}" for lbl, reason in failures]
        detail = "；".join(parts)
    else:
        detail = "未能连接到任何下载源"
    return (
        f"下载模型 {model_id} 失败（{detail}）。"
        "请尝试切换下载源、检查网络或代理设置，或点击“选择本地模型文件夹”导入离线模型。"
    )
