#!/usr/bin/env python3
"""自动合并 i短剧 公开订阅清单。

只依赖 Python 标准库，可在 GitHub Actions / 本地直接运行。

流程：
  1. 读取 sources.json 中的公开订阅地址，并发抓取（支持相对 manifest 解析）
  2. 单源失败时回退到 cache/ 中最近一次成功的快照；失败过多则中止，不覆盖输出
  3. 按 id 去重：版本高者优先，版本相同按 source priority 高者优先
  4. 应用 overrides.json 覆盖层（自托管 extra-index、fixed/、自建插件），始终优先
  5. 校验并写出 subscription.json（仅在内容变化时写入，便于 git diff 判断）
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any

USER_AGENT = "iduanju-auto-merge/1.0 (+https://github.com/legend0xzx/iduanju-subscription)"
CANONICAL_KEYS = ("id", "name", "manifest", "type", "adult", "version", "description")
EXTRA_KEYS = ("author", "category", "update", "minAppVersion", "capabilities")


def log(msg: str) -> None:
    print(msg, flush=True)


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def version_key(version: Any) -> tuple[int, ...]:
    """把 '1.2.10' 这类版本串转成可比较的整数元组，无法解析时退回 (0,)。"""
    text = str(version or "").strip()
    nums = re.findall(r"\d+", text)
    return tuple(int(n) for n in nums[:6]) if nums else (0,)


def cdn_fallback(url: str) -> str | None:
    """raw.githubusercontent.com 失败时尝试 jsDelivr 镜像（可能略滞后）。"""
    parsed = urllib.parse.urlparse(url)
    if parsed.netloc != "raw.githubusercontent.com":
        return None
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 4:
        return None
    owner, repo, branch = parts[0], parts[1], parts[2]
    path = "/".join(parts[3:])
    return f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{branch}/{path}"


def fetch_bytes(url: str, timeout: int, retries: int, prefer_cdn: bool = False) -> tuple[bytes, str]:
    """抓取 URL，返回 (内容, 实际使用的 URL)。raw 失败时自动尝试 CDN。"""
    mirror = cdn_fallback(url)
    candidates = [mirror, url] if (prefer_cdn and mirror) else [url] + ([mirror] if mirror else [])
    last_error: Exception | None = None
    for candidate in candidates:
        for attempt in range(retries + 1):
            try:
                req = urllib.request.Request(candidate, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return resp.read(), candidate
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt < retries:
                    time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"抓取失败 {url}: {last_error}")


def normalize_entry(raw: Any, source_url: str) -> dict[str, Any] | None:
    """规范化单条插件条目；相对 manifest 按订阅文件所在目录解析。"""
    if not isinstance(raw, dict):
        return None
    pid = str(raw.get("id") or "").strip()
    manifest = str(raw.get("manifest") or "").strip()
    if not pid or not manifest:
        return None
    if not manifest.startswith(("http://", "https://")):
        manifest = urllib.parse.urljoin(source_url, manifest)
    entry: dict[str, Any] = {
        "id": pid,
        "name": str(raw.get("name") or pid).strip(),
        "manifest": manifest,
        "type": str(raw.get("type") or "video").strip(),
        "adult": bool(raw.get("adult", False)),
        "version": str(raw.get("version") or "0.0.0").strip(),
        "description": str(raw.get("description") or "").strip(),
    }
    for key in EXTRA_KEYS:
        if key in raw and raw[key] not in (None, ""):
            entry[key] = raw[key]
    return entry


def parse_subscription(data: Any, source_url: str) -> list[dict[str, Any]]:
    """兼容顶层数组、{plugins:[...]}、{subscriptions:[...]} 三种订阅格式。"""
    if isinstance(data, dict):
        items = data.get("plugins")
        if items is None:
            items = data.get("subscriptions")
        if items is None:
            items = [data]
    elif isinstance(data, list):
        items = data
    else:
        return []
    if not isinstance(items, list):
        return []
    out = []
    for item in items:
        normalized = normalize_entry(item, source_url)
        if normalized:
            out.append(normalized)
    return out


def cache_path(cache_dir: Path, url: str) -> Path:
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
    return cache_dir / f"{digest}.json"


def fetch_source(
    source: dict[str, Any],
    cache_dir: Path,
    timeout: int,
    retries: int,
    prefer_cdn: bool,
    use_cache: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    url = source["url"]
    info = {"name": source.get("name", url), "url": url, "status": "ok", "count": 0, "used_url": url}
    try:
        body, used_url = fetch_bytes(url, timeout, retries, prefer_cdn)
        data = json.loads(body.decode("utf-8-sig"))
        entries = parse_subscription(data, used_url)
        info["used_url"] = used_url
        info["count"] = len(entries)
        if use_cache:
            cpath = cache_path(cache_dir, url)
            cpath.parent.mkdir(parents=True, exist_ok=True)
            cpath.write_text(
                json.dumps({"fetched_at": time.time(), "url": url, "entries": entries}, ensure_ascii=False),
                encoding="utf-8",
            )
        return entries, info
    except Exception as exc:  # noqa: BLE001 - 单源失败不能中断整次合并
        info["status"] = "failed"
        info["error"] = str(exc)
        if use_cache:
            cpath = cache_path(cache_dir, url)
            if cpath.exists():
                try:
                    cached = load_json(cpath)
                    entries = parse_subscription(cached.get("entries", []), url)
                    info["status"] = "cache"
                    info["count"] = len(entries)
                    info["cache_age_hours"] = round((time.time() - cached.get("fetched_at", 0)) / 3600, 1)
                    return entries, info
                except Exception as cache_exc:  # noqa: BLE001
                    info["error"] += f"; 缓存不可用: {cache_exc}"
        return [], info


def has_token(url: str, patterns: list[str]) -> bool:
    lowered = url.lower()
    return any(p.lower() in lowered for p in patterns)


def maybe_strip_query(entry: dict[str, Any], strip: bool) -> dict[str, Any]:
    """可选：去掉 manifest 上 ?v= 这类钉版本参数，让 App 总能拿到原作者最新文件。"""
    if not strip:
        return entry
    parsed = urllib.parse.urlparse(entry["manifest"])
    if not parsed.query:
        return entry
    cleaned = urllib.parse.urlunparse(parsed._replace(query=""))
    return {**entry, "manifest": cleaned}


def better_candidate(existing: dict[str, Any], candidate: dict[str, Any]) -> bool:
    a, b = version_key(existing.get("version")), version_key(candidate.get("version"))
    if a != b:
        return b > a
    return candidate.get("_priority", 0) > existing.get("_priority", 0)


def merge_all(
    sources_cfg: dict[str, Any],
    overrides_cfg: dict[str, Any],
    cache_dir: Path,
    timeout: int,
    retries: int,
    prefer_cdn: bool,
    use_cache: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    settings = sources_cfg.get("settings", {})
    sources = [s for s in sources_cfg.get("sources", []) if s.get("enabled", True)]
    exclude_patterns = list(overrides_cfg.get("exclude_url_patterns", []))
    if settings.get("exclude_token_urls", True):
        exclude_patterns.extend(["token=", "access_token=", "api_key=", "secret="])
    strip_query = bool(settings.get("strip_version_query", False))

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=8)
    futures = {
        pool.submit(fetch_source, s, cache_dir, timeout, retries, prefer_cdn, use_cache): s
        for s in sources
    }
    fetched: list[tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]] = []
    for future in concurrent.futures.as_completed(futures):
        source = futures[future]
        try:
            entries, info = future.result()
        except Exception as exc:  # noqa: BLE001
            info = {"name": source.get("name", ""), "url": source["url"], "status": "failed", "error": str(exc), "count": 0}
            entries = []
        fetched.append((source, entries, info))
    pool.shutdown()

    merged: dict[str, dict[str, Any]] = {}
    stats = {"sources_total": len(sources), "sources_ok": 0, "sources_cache": 0, "sources_failed": 0, "details": []}

    # 1) 公开订阅：按版本 + 源优先级仲裁
    for source, entries, info in sorted(fetched, key=lambda x: -x[0].get("priority", 0)):
        stats["details"].append(info)
        if info["status"] == "ok":
            stats["sources_ok"] += 1
        elif info["status"] == "cache":
            stats["sources_cache"] += 1
        else:
            stats["sources_failed"] += 1
            log(f"  [warn] 源失败: {info['name']} -> {info.get('error', '')}")
        priority = int(source.get("priority", 0))
        for entry in entries:
            entry = maybe_strip_query(entry, strip_query)
            if has_token(entry["manifest"], exclude_patterns):
                continue
            key = entry["id"].lower()
            candidate = dict(entry, _priority=priority)
            existing = merged.get(key)
            if existing is None or better_candidate(existing, candidate):
                merged[key] = candidate

    # 2) 覆盖层来源（如自托管 extra-index.json）：无条件覆盖同 id 条目
    for ov in overrides_cfg.get("override_sources", []):
        url = ov["url"]
        try:
            body, used_url = fetch_bytes(url, timeout, retries, prefer_cdn)
            entries = parse_subscription(json.loads(body.decode("utf-8-sig")), used_url)
            log(f"  [override] {ov.get('name', url)}: {len(entries)} 条")
            for entry in entries:
                entry = maybe_strip_query(entry, strip_query)
                if has_token(entry["manifest"], exclude_patterns):
                    continue
                merged[entry["id"].lower()] = dict(entry, _priority=10000)
        except Exception as exc:  # noqa: BLE001
            log(f"  [warn] 覆盖源抓取失败 {url}: {exc}")
            stats["override_failed"] = stats.get("override_failed", 0) + 1

    # 3) 静态覆盖条目（fixed/、4 个自建插件、独立源）
    for entry in overrides_cfg.get("static_entries", []):
        normalized = normalize_entry(entry, "")
        if normalized and not has_token(normalized["manifest"], exclude_patterns):
            merged[normalized["id"].lower()] = dict(normalized, _priority=20000)

    threshold = int(settings.get("failure_threshold", 6))
    if stats["sources_failed"] > threshold:
        raise RuntimeError(
            f"失败源 {stats['sources_failed']} 条超过阈值 {threshold}，为避免清空清单已中止写入"
        )

    result = []
    for key in sorted(merged):
        item = {k: v for k, v in merged[key].items() if not k.startswith("_")}
        result.append(item)
    return result, stats


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="合并 i短剧 公开订阅清单")
    parser.add_argument("--sources", type=Path, default=root / "sources.json")
    parser.add_argument("--overrides", type=Path, default=root / "overrides.json")
    parser.add_argument("--output", type=Path, default=root / "subscription.json")
    parser.add_argument("--cache-dir", type=Path, default=None)
    parser.add_argument("--timeout", type=int, default=None)
    parser.add_argument("--retries", type=int, default=None)
    parser.add_argument("--prefer-cdn", action="store_true", help="优先使用 jsDelivr 镜像")
    parser.add_argument("--no-cache", action="store_true", help="失败时不使用缓存回退")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写输出文件")
    parser.add_argument("--report", type=Path, default=None, help="把统计报告写成 JSON")
    args = parser.parse_args()

    sources_cfg = load_json(args.sources)
    overrides_cfg = load_json(args.overrides)
    settings = sources_cfg.get("settings", {})
    cache_dir = args.cache_dir or (root / settings.get("cache_dir", "cache"))
    timeout = args.timeout or int(settings.get("timeout", 25))
    retries = args.retries if args.retries is not None else int(settings.get("retries", 2))
    use_cache = not args.no_cache

    log(f"开始合并：{len(sources_cfg['sources'])} 条公开订阅 + {len(overrides_cfg.get('override_sources', []))} 条覆盖源 + {len(overrides_cfg.get('static_entries', []))} 条静态覆盖")
    plugins, stats = merge_all(sources_cfg, overrides_cfg, cache_dir, timeout, retries, args.prefer_cdn, use_cache)

    type_dist = dict(Counter(p.get("type") for p in plugins))
    adult_dist = dict(Counter(bool(p.get("adult")) for p in plugins))
    stats.update({"plugins_total": len(plugins), "type_distribution": type_dist, "adult_distribution": adult_dist})
    log(
        f"合并完成：{len(plugins)} 个插件 | 源状态 ok={stats['sources_ok']} "
        f"cache={stats['sources_cache']} failed={stats['sources_failed']}"
    )
    log(f"类型分布：{type_dist}")

    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")

    if not args.dry_run:
        output = {
            "name": sources_cfg.get("name", "i短剧插件合集"),
            "plugins": plugins,
            "cms": [],
        }
        text = json.dumps(output, ensure_ascii=False, indent=1)
        if args.output.exists() and args.output.read_text(encoding="utf-8") == text:
            log("输出无变化，跳过写入")
        else:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text, encoding="utf-8")
            log(f"已写入 {args.output}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        log(f"[ERROR] {exc}")
        sys.exit(1)
