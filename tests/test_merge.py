#!/usr/bin/env python3
"""合并逻辑单元测试：python -m unittest discover -s tests -v"""

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("merge_subscriptions", ROOT / "scripts" / "merge_subscriptions.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class TestPureFunctions(unittest.TestCase):
    def test_version_key_ordering(self):
        self.assertGreater(mod.version_key("1.2.10"), mod.version_key("1.2.9"))
        self.assertGreater(mod.version_key("1.0.206"), mod.version_key("1.0.99"))
        self.assertEqual(mod.version_key("v1.0.0"), (1, 0, 0))
        self.assertEqual(mod.version_key(""), (0,))

    def test_relative_manifest_resolved(self):
        entry = mod.normalize_entry(
            {"id": "a.b", "name": "测试", "manifest": "hope/a.idjplugin", "type": "video", "version": "1.0.0"},
            "https://example.com/repo/main/sub.json",
        )
        self.assertEqual(entry["manifest"], "https://example.com/repo/main/hope/a.idjplugin")
        self.assertFalse(entry["adult"])

    def test_absolute_manifest_kept(self):
        url = "https://raw.githubusercontent.com/u/r/main/x.idjplugin?v=1"
        entry = mod.normalize_entry({"id": "x", "manifest": url}, "https://example.com/sub.json")
        self.assertEqual(entry["manifest"], url)

    def test_invalid_entries_dropped(self):
        self.assertIsNone(mod.normalize_entry({"name": "no id"}, "https://e.com/s.json"))
        self.assertIsNone(mod.normalize_entry({"id": "no-manifest"}, "https://e.com/s.json"))
        self.assertIsNone(mod.normalize_entry("not-a-dict", "https://e.com/s.json"))

    def test_parse_subscription_formats(self):
        arr = [{"id": "a", "manifest": "https://e.com/a.idjplugin"}]
        self.assertEqual(len(mod.parse_subscription(arr, "https://e.com/s.json")), 1)
        self.assertEqual(len(mod.parse_subscription({"plugins": arr}, "https://e.com/s.json")), 1)
        self.assertEqual(len(mod.parse_subscription({"subscriptions": arr}, "https://e.com/s.json")), 1)
        self.assertEqual(mod.parse_subscription({"plugins": "bad"}, "https://e.com/s.json"), [])

    def test_cdn_fallback(self):
        self.assertEqual(
            mod.cdn_fallback("https://raw.githubusercontent.com/o/r/main/p/a.json"),
            "https://cdn.jsdelivr.net/gh/o/r@main/p/a.json",
        )
        self.assertIsNone(mod.cdn_fallback("https://example.com/a.json"))

    def test_token_filter(self):
        self.assertTrue(mod.has_token("https://x.com/sub?token=abc", ["token="]))
        self.assertFalse(mod.has_token("https://x.com/sub.json", ["token="]))

    def test_strip_version_query(self):
        entry = {"manifest": "https://e.com/a.idjplugin?v=1.0.2"}
        self.assertEqual(mod.maybe_strip_query(entry, True)["manifest"], "https://e.com/a.idjplugin")
        self.assertEqual(mod.maybe_strip_query(entry, False)["manifest"], "https://e.com/a.idjplugin?v=1.0.2")


class TestMerge(unittest.TestCase):
    def _patch_fetch(self, mapping):
        original = mod.fetch_bytes

        def fake_fetch(url, timeout, retries, prefer_cdn=False):
            if url in mapping:
                val = mapping[url]
                if isinstance(val, Exception):
                    raise val
                return json.dumps(val).encode("utf-8"), url
            raise RuntimeError(f"unexpected url {url}")

        mod.fetch_bytes = fake_fetch
        self.addCleanup(setattr, mod, "fetch_bytes", original)

    def test_dedupe_by_version_then_priority(self):
        cfg = {
            "name": "T",
            "settings": {"failure_threshold": 5},
            "sources": [
                {"name": "low", "url": "https://e.com/low.json", "priority": 1},
                {"name": "high", "url": "https://e.com/high.json", "priority": 9},
            ],
        }
        self._patch_fetch(
            {
                "https://e.com/low.json": {
                    "plugins": [
                        {"id": "p1", "name": "旧", "manifest": "https://e.com/p1-old.idjplugin", "version": "1.0.0"},
                        {"id": "p2", "name": "同版本低优先", "manifest": "https://e.com/p2-low.idjplugin", "version": "1.0.0"},
                    ]
                },
                "https://e.com/high.json": {
                    "plugins": [
                        {"id": "P1", "name": "新", "manifest": "https://e.com/p1-new.idjplugin", "version": "1.2.0"},
                        {"id": "p2", "name": "同版本高优先", "manifest": "https://e.com/p2-high.idjplugin", "version": "1.0.0"},
                    ]
                },
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            plugins, stats = mod.merge_all(cfg, {"static_entries": []}, Path(tmp), 5, 0, False, False)
        self.assertEqual(len(plugins), 2)
        by_id = {p["id"]: p for p in plugins}
        self.assertEqual(by_id["P1"]["name"], "新")
        self.assertEqual(by_id["p2"]["name"], "同版本高优先")
        self.assertEqual(stats["sources_ok"], 2)

    def test_override_and_static_always_win(self):
        cfg = {
            "name": "T",
            "settings": {"failure_threshold": 5},
            "sources": [{"name": "s", "url": "https://e.com/s.json", "priority": 1}],
        }
        overrides = {
            "override_sources": [{"name": "ov", "url": "https://e.com/ov.json"}],
            "static_entries": [
                {"id": "p1", "name": "静态", "manifest": "https://e.com/p1-static.idjplugin", "version": "0.9.0", "type": "video", "adult": False}
            ],
            "exclude_url_patterns": ["token="],
        }
        self._patch_fetch(
            {
                "https://e.com/s.json": {"plugins": [{"id": "p1", "name": "公开", "manifest": "https://e.com/p1.idjplugin", "version": "9.9.9"}]},
                "https://e.com/ov.json": [{"id": "p2", "name": "覆盖", "manifest": "https://e.com/p2.idjplugin", "version": "1.0.0"}],
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            plugins, _ = mod.merge_all(cfg, overrides, Path(tmp), 5, 0, False, False)
        by_id = {p["id"]: p for p in plugins}
        self.assertEqual(by_id["p1"]["name"], "静态")
        self.assertEqual(by_id["p2"]["name"], "覆盖")

    def test_failure_uses_cache(self):
        cfg = {
            "name": "T",
            "settings": {"failure_threshold": 5},
            "sources": [{"name": "a", "url": "https://e.com/a.json", "priority": 1}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            self._patch_fetch(
                {"https://e.com/a.json": {"plugins": [{"id": "a", "manifest": "https://e.com/a.idjplugin", "version": "1.0.0"}]}}
            )
            first, _ = mod.merge_all(cfg, {"static_entries": []}, cache, 5, 0, False, True)
            self.assertEqual(len(first), 1)
            self._patch_fetch({"https://e.com/a.json": RuntimeError("boom")})
            second, stats = mod.merge_all(cfg, {"static_entries": []}, cache, 5, 0, False, True)
            self.assertEqual(stats["sources_cache"], 1)
            self.assertEqual(stats["sources_failed"], 0)
            self.assertEqual(second[0]["id"], "a")
            # 不用缓存时则计为失败
            _, stats_no_cache = mod.merge_all(cfg, {"static_entries": []}, cache, 5, 0, False, False)
            self.assertEqual(stats_no_cache["sources_failed"], 1)

    def test_failure_threshold_aborts(self):
        cfg = {
            "name": "T",
            "settings": {"failure_threshold": 1},
            "sources": [
                {"name": "a", "url": "https://e.com/a.json", "priority": 1},
                {"name": "b", "url": "https://e.com/b.json", "priority": 1},
            ],
        }
        self._patch_fetch({"https://e.com/a.json": RuntimeError("x"), "https://e.com/b.json": RuntimeError("x")})
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                mod.merge_all(cfg, {"static_entries": []}, Path(tmp), 5, 0, False, False)


if __name__ == "__main__":
    unittest.main()
