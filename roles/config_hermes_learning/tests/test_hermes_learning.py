#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for roles/config_hermes_learning/files/hermes_learning.py (stdlib only, offline).

The host script and the inner scripts run for real: `exec_mode: local` runs each inner script with
this interpreter against a fixture HERMES_HOME instead of `docker exec`, and the probe runner talks
to an in-process fake of Hermes's /v1/runs. Each guard has a case that must FAIL and a near-miss that
must PASS.

    python3 roles/config_hermes_learning/tests/test_hermes_learning.py
"""

from __future__ import annotations

import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

FILES = Path(__file__).resolve().parent.parent / "files"
sys.path.insert(0, str(FILES))
import hermes_learning as hl  # noqa: E402

DELIM = "\n§\n"


def make_cfg(root: Path, **over) -> dict:
    home = root / "home"
    cfg = {
        "exec_mode": "local",
        "local_python": sys.executable,
        "home": str(home),
        "host_home": str(home),
        "textfile_dir": str(root / "textfile"),
        "state_dir": str(root / "state"),
        "probes_file": str(root / "probes.json"),
        "learning_dir": "learning",
        "skip_names_file": "",
        "api_url": "http://127.0.0.1:1",
        "api_key_env": "HL_TEST_API_KEY",
        "probe_model": "example-cheap",
        "probe_timeout_s": 10,
        "claims_window_s": 0,
        "recall_scratch_home": str(root / "scratch"),
        "consolidate": {
            "gateway_url": "http://127.0.0.1:1/v1",
            "key_env": "HL_TEST_GW",
            "model": "example-aux",
            "max_loss": 0.25,
            "min_entries": 4,
        },
        "ping": {
            "age_s": 86400,
            "repeat_s": 86400,
            "token_env": "HL_TEST_SLACK",
            "channel_env": "HL_TEST_CHAN",
        },
    }
    cfg.update(over)
    (root / "cfg.json").write_text(json.dumps(cfg))
    return cfg


def stage(home: Path, sub: str, pid: str, created_at: float, payload: dict, summary="x") -> None:
    d = home / "pending" / sub
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{pid}.json").write_text(
        json.dumps(
            {
                "id": pid,
                "subsystem": sub,
                "action": payload.get("action"),
                "summary": summary,
                "origin": "foreground",
                "created_at": created_at,
                "payload": payload,
            }
        )
    )


def prom_value(path: Path, name: str, labels: str = "") -> float | None:
    want = f"{name}{{{labels}}}" if labels else name
    for line in path.read_text().splitlines():
        if line.startswith(want + " "):
            return float(line.split()[-1])
    return None


class PureFunctions(unittest.TestCase):
    def test_pending_ages_oldest(self):
        now = 1_000_000.0
        got = hl.pending_ages(
            [
                {"subsystem": "memory", "created_at": now - 10},
                {"subsystem": "memory", "created_at": now - 90000},
                {"subsystem": "skills", "created_at": now - 5},
            ],
            now,
        )
        self.assertEqual(got["memory"], {"count": 2, "oldest_age_s": 90000})
        self.assertEqual(got["skills"]["count"], 1)

    def test_due_pings_fail_and_near_miss(self):
        now = 1_000_000.0
        old = {"id": "a", "created_at": now - 86400}
        young = {
            "id": "b",
            "created_at": now - 86399,
        }  # near miss: one second short of 24 h
        due = hl.due_pings([old, young], {}, now=now, age_s=86400, repeat_s=86400)
        self.assertEqual([r["id"] for r in due], ["a"])
        # pinged an hour ago: not again until the repeat window passes
        self.assertEqual(
            hl.due_pings([old], {"a": now - 3600}, now=now, age_s=86400, repeat_s=86400),
            [],
        )
        self.assertEqual(
            len(hl.due_pings([old], {"a": now - 86400}, now=now, age_s=86400, repeat_s=86400)),
            1,
        )

    def test_loss_cap_refuses_over_25_percent(self):
        old = [f"e{i}" for i in range(8)]
        # 3 of 8 uncited = 37.5 %: refused
        bad = [
            {"content": "a", "sources": [0, 1, 2]},
            {"content": "b", "sources": [3, 4]},
        ]
        ok, frac, dropped = hl.loss_check(old, bad, 0.25)
        self.assertFalse(ok)
        self.assertEqual(dropped, [5, 6, 7])
        # near miss: exactly 2 of 8 = 25 % is at the cap, allowed
        near = [
            {"content": "a", "sources": [0, 1, 2, 3]},
            {"content": "b", "sources": [4, 5]},
        ]
        ok, frac, _ = hl.loss_check(old, near, 0.25)
        self.assertTrue(ok)
        self.assertAlmostEqual(frac, 0.25)

    def test_loss_cap_refuses_invented_index_and_empty(self):
        self.assertFalse(
            hl.loss_check(["a", "b"], [{"content": "x", "sources": [0, 1, 2]}], 0.25)[0]
        )
        self.assertFalse(hl.loss_check(["a"], [{"content": "x", "sources": ["0"]}], 0.25)[0])
        self.assertFalse(hl.loss_check([], [], 0.25)[0])

    def test_payload_pins_every_removed_entry(self):
        p = hl.consolidation_payload(["a", "b"], [{"content": " ab ", "sources": [0, 1]}])
        self.assertEqual(p["action"], "batch")
        removes = [o for o in p["operations"] if o["action"] == "remove"]
        self.assertEqual([o["matched_entry"] for o in removes], ["a", "b"])
        self.assertEqual(p["operations"][-1], {"action": "add", "content": "ab"})

    def test_check_probe(self):
        probe = {
            "expect": {
                "contains": ["391"],
                "not_contains": ["I cannot"],
                "regex": [r"\b391\b"],
                "tool": [],
            }
        }
        self.assertEqual(hl.check_probe(probe, "The answer is 391.", []), (True, "ok"))
        self.assertFalse(hl.check_probe(probe, "The answer is 3910.", [])[0])  # boundary near miss
        self.assertFalse(hl.check_probe(probe, "391, but I cannot be sure", [])[0])
        self.assertEqual(
            hl.check_probe({"expect": {"tool": ["skill_view"]}}, "x", ["web"])[1],
            "expected-tool-not-called",
        )

    def test_recall_at_k(self):
        res = {"q1": ["N1", "N2"], "q2": ["N9", "N8", "N7", "N6", "N5", "N2"], "q3": []}
        # q2's hit is 6th, so it does not count
        self.assertEqual(hl.recall_at_k(res, {"q1": "N2", "q2": "N2", "q3": "N3"}), 1)

    def test_resolve_vanished_infers(self):
        prev = {
            "m1": {"subsystem": "memory", "add_hashes": [hl.entry_hash("fact")]},
            "m2": {"subsystem": "memory", "add_hashes": [hl.entry_hash("other")]},
            "s1": {"subsystem": "skills", "skill": "deploy", "created_at": 100.0},
            "keep": {"subsystem": "memory", "add_hashes": []},
        }
        events = [{"skill": "deploy", "ts": "1970-01-01T00:02:00+00:00"}]
        got = {
            r["id"]: r["outcome"]
            for r in hl.resolve_vanished(prev, {"keep"}, {hl.entry_hash("fact")}, events)
        }
        self.assertEqual(got, {"m1": "approved", "m2": "rejected", "s1": "approved"})

    def test_prom_keeps_a_timestamp_to_the_second(self):
        # MUST FAIL under the old `{value:g}`: six significant digits put this 4,500 s ahead.
        ts = 1793335500.25
        text = hl.prom([("t_seconds", {}, ts)], {})
        self.assertEqual(float(text.split()[-1]), ts)
        self.assertNotIn("e+", text)
        # Near-misses: small numbers, ratios, integers and booleans stay exact and readable.
        self.assertEqual(hl.prom_number(0.5), "0.5")
        self.assertEqual(hl.prom_number(1.0), "1")
        self.assertEqual(hl.prom_number(14), "14")
        self.assertEqual(hl.prom_number(True), "1")
        self.assertEqual(float(hl.prom_number(2 / 3)), 2 / 3)

    def test_rejection_ratio(self):
        self.assertIsNone(hl.rejection_ratio({}))
        self.assertEqual(
            hl.rejection_ratio({"memory_rejected_inferred": 1, "skills_approved_inferred": 3}),
            0.25,
        )


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        (self.home / "memories").mkdir(parents=True)
        (self.home / "skills" / "deploy").mkdir(parents=True)
        (self.home / "skills" / "deploy" / "SKILL.md").write_text("---\nname: deploy\n---\n")
        (self.home / "skills" / ".archive" / "old").mkdir(parents=True)
        (self.home / "skills" / ".archive" / "old" / "SKILL.md").write_text("x")
        self.addCleanup(self.tmp.cleanup)
        for k in ("HL_TEST_SLACK", "HL_TEST_CHAN", "HL_TEST_API_KEY", "HL_TEST_GW"):
            os.environ.pop(k, None)

    def cfgpath(self) -> str:
        return str(self.root / "cfg.json")

    def test_hourly_metrics_and_mirror_copy(self):
        now = time.time()
        stage(
            self.home,
            "memory",
            "m1",
            now - 90000,
            {"action": "add", "target": "memory", "content": "the fact"},
            summary="user email bob@example.com",
        )
        stage(self.home, "skills", "s1", now - 60, {"action": "patch", "name": "deploy"})
        (self.home / "skills" / ".curator_ledger.jsonl").write_text(
            json.dumps(
                {
                    "id": "1",
                    "ts": "2026-10-29T10:00:00+00:00",
                    "actor": "agent",
                    "action": "create",
                    "skill": "deploy",
                }
            )
            + "\n"
        )
        cfg = make_cfg(self.root)
        self.assertEqual(hl.main(["--config", self.cfgpath(), "hourly"]), 0)
        p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
        self.assertEqual(prom_value(p, "hermes_learning_read_ok"), 1)
        self.assertEqual(prom_value(p, "hermes_learning_pending", 'subsystem="memory"'), 1)
        self.assertGreaterEqual(
            prom_value(p, "hermes_learning_pending_oldest_age_seconds", 'subsystem="memory"'),
            90000,
        )
        self.assertEqual(prom_value(p, "hermes_learning_skills_total"), 1)  # .archive is not live
        self.assertEqual(prom_value(p, "hermes_learning_ping_configured"), 0)
        week = json.loads(next((self.home / "learning" / "ledger").glob("*.json")).read_text())
        self.assertNotIn(
            "bob@example.com", json.dumps(week)
        )  # the mirror copy carries no summaries
        # approve m1 (its text now in MEMORY.md), reject s1: the second run infers both
        (self.home / "memories" / "MEMORY.md").write_text("the fact")
        for f in (self.home / "pending").rglob("*.json"):
            f.unlink()
        self.assertEqual(hl.main(["--config", self.cfgpath(), "hourly"]), 0)
        led = json.loads((Path(cfg["state_dir"]) / "ledger.json").read_text())
        wk = led["weeks"][hl.iso_week(time.time())]
        self.assertEqual(wk.get("memory_approved_inferred"), 1)
        self.assertEqual(wk.get("skills_rejected_inferred"), 1)
        self.assertEqual(prom_value(p, "hermes_learning_pending", 'subsystem="memory"'), 0)

    def test_hourly_unreadable_state_reports_read_ok_zero(self):
        # a home with no skills/ (wrong path, unmounted volume) must read as cannot-tell, not zero
        cfg = make_cfg(self.root, home=str(self.root / "nope"))
        self.assertEqual(hl.main(["--config", self.cfgpath(), "hourly"]), 1)
        p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
        self.assertEqual(prom_value(p, "hermes_learning_read_ok"), 0)
        self.assertIsNone(prom_value(p, "hermes_learning_pending", 'subsystem="memory"'))
        # so must a missing interpreter (docker absent on the host, say)
        make_cfg(self.root, local_python="/nonexistent/python")
        self.assertEqual(hl.main(["--config", self.cfgpath(), "hourly"]), 1)
        # near miss: the real home reads fine
        make_cfg(self.root)
        self.assertEqual(hl.main(["--config", self.cfgpath(), "hourly"]), 0)
        self.assertEqual(prom_value(p, "hermes_learning_read_ok"), 1)

    def _memory(self, n):
        (self.home / "memories" / "MEMORY.md").write_text(
            DELIM.join(f"entry {i}" for i in range(n))
        )

    def test_consolidate_stages_within_cap(self):
        self._memory(8)
        prop = self.root / "prop.json"
        prop.write_text(
            json.dumps(
                [
                    {"content": "merged 0-3", "sources": [0, 1, 2, 3]},
                    {"content": "merged 4-5", "sources": [4, 5]},
                ]
            )
        )  # 2 of 8 dropped = 25 %: at the cap
        make_cfg(self.root)
        before = (self.home / "memories" / "MEMORY.md").read_bytes()
        args = ["--config", self.cfgpath(), "consolidate", "--proposal-file", str(prop)]
        self.assertEqual(hl.main(args), 0)
        recs = list((self.home / "pending" / "memory").glob("*.json"))
        self.assertEqual(len(recs), 1)
        rec = json.loads(recs[0].read_text())
        self.assertEqual(rec["payload"]["action"], "batch")
        self.assertTrue(rec["summary"].startswith("consolidation:"))
        # MEMORY.md is never written by the job
        self.assertEqual((self.home / "memories" / "MEMORY.md").read_bytes(), before)
        self.assertTrue(list((self.home / "learning" / "consolidation").glob("*.proposed.md")))
        # a second run does not stack a second proposal
        self.assertEqual(hl.main(args), 0)
        self.assertEqual(len(list((self.home / "pending" / "memory").glob("*.json"))), 1)

    def test_consolidate_refuses_over_cap(self):
        self._memory(8)
        prop = self.root / "prop.json"
        prop.write_text(json.dumps([{"content": "keep 0-4", "sources": [0, 1, 2, 3, 4]}]))  # 3/8
        make_cfg(self.root)
        args = ["--config", self.cfgpath(), "consolidate", "--proposal-file", str(prop)]
        self.assertEqual(hl.main(args), 2)
        self.assertFalse((self.home / "pending" / "memory").exists())
        self.assertTrue(list((self.home / "learning" / "consolidation").glob("*.refused.json")))

    def test_consolidate_skips_small_memory(self):
        self._memory(2)
        make_cfg(self.root)
        self.assertEqual(hl.main(["--config", self.cfgpath(), "consolidate"]), 0)
        self.assertFalse((self.home / "pending").exists())


# A stand-in for the two Hermes modules inner_apply.py and `inner_consolidate.py apply` import, with
# the contract upstream's have at v1.0.2: apply_memory_pending replays a staged payload against
# MEMORY.md, refuses a remove/patch with no pinned `matched_entry` ("predates entry pinning",
# setting no failure class) and one whose pinned entry is not a current entry (FAILURE_CLASS
# `stale_entry`, "Entry changed since it was staged"); discard_pending removes the record file. The scripts run with this tree as their working
# directory, as they run from the image's own source tree in the container.
FAKE_WRITE_APPROVAL = """
import json, os
from pathlib import Path
MEMORY = "memory"
def _dir(sub):
    return Path(os.environ["HERMES_HOME"]) / "pending" / sub
def list_pending(sub):
    d = _dir(sub)
    recs = [json.loads(p.read_text()) for p in d.glob("*.json")] if d.is_dir() else []
    return sorted(recs, key=lambda r: r.get("created_at", 0))
def discard_pending(sub, pid):
    p = _dir(sub) / f"{pid}.json"
    if p.exists():
        p.unlink()
        return True
    return False
"""
FAKE_MEMORY_TOOL = """
import os
from contextvars import ContextVar
from pathlib import Path
DELIM = "\\n§\\n"
FAILURE_CLASS = ContextVar("memory_failure_class", default="other")
def destructive_ops(payload):
    ops = (payload.get("operations") or []) if payload.get("action") == "batch" else [payload]
    return [op for op in ops if (op or {}).get("action") in ("replace", "remove", "patch")]
class Store:
    def __init__(self):
        self.path = Path(os.environ["HERMES_HOME"]) / "memories" / "MEMORY.md"
        text = self.path.read_text() if self.path.exists() else ""
        self.entries = [e for e in text.split(DELIM) if e.strip()]
        self.memory_entries = self.entries
def load_on_disk_store():
    return Store()
def apply_memory_pending(payload, store):
    if any(not op.get("matched_entry") for op in destructive_ops(payload)):
        return {"success": False, "error": "This destructive pending write predates entry pinning"
                " and cannot be verified; nothing was applied."}
    ops = payload.get("operations") if payload.get("action") == "batch" else [payload]
    entries = list(store.entries)
    for op in ops:
        if op["action"] in ("remove", "patch"):
            if op.get("matched_entry") not in entries:
                FAILURE_CLASS.set("stale_entry")
                return {"success": False, "error": "Entry changed since it was staged, so this"
                        " write was not applied: '" + op["matched_entry"] + "' is no longer in"
                        " memory as reviewed."}
            i = entries.index(op["matched_entry"])
            if op["action"] == "remove":
                entries.pop(i)
            else:
                entries[i] = entries[i].replace(op["old_text"], op["content"])
        elif op["action"] == "add":
            entries.append(op["content"])
        else:
            FAILURE_CLASS.set("invalid_args")
            return {"success": False, "error": "unknown action"}
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text(DELIM.join(entries))
    return {"success": True}
"""


def fake_hermes_tree(root: Path) -> Path:
    tree = root / "hermes-src"
    for pkg, name, body in (
        ("approval", "write_approval.py", FAKE_WRITE_APPROVAL),
        ("tools", "memory_tool.py", FAKE_MEMORY_TOOL),
    ):
        (tree / pkg).mkdir(parents=True)
        (tree / pkg / "__init__.py").write_text("")
        (tree / pkg / name).write_text(body)
    return tree


def stage_from(home: Path, sub: str, pid: str, origin: str, payload: dict, created_at=1.0):
    stage(home, sub, pid, created_at, payload)
    p = home / "pending" / sub / f"{pid}.json"
    rec = json.loads(p.read_text())
    rec["origin"] = origin
    p.write_text(json.dumps(rec))


class AutoApply(unittest.TestCase):
    """The unattended memory paths: consolidation mode apply, and the hourly auto-apply."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        (self.home / "memories").mkdir(parents=True)
        (self.home / "skills").mkdir(parents=True)
        self.tree = fake_hermes_tree(self.root)
        self.mem = self.home / "memories" / "MEMORY.md"
        self.mem.write_text(DELIM.join(["alpha", "beta", "gamma"]))

    def cfg(self, origins=(), mode="stage"):
        cfg = make_cfg(
            self.root,
            local_workdir=str(self.tree),
            auto_apply={"origins": list(origins)},
        )
        cfg["consolidate"]["mode"] = mode
        (self.root / "cfg.json").write_text(json.dumps(cfg))
        return cfg

    def hourly(self) -> int:
        return hl.main(["--config", str(self.root / "cfg.json"), "hourly"])

    def entries(self):
        return [e for e in self.mem.read_text().split(DELIM) if e.strip()]

    def pending_ids(self, sub="memory"):
        d = self.home / "pending" / sub
        return sorted(p.stem for p in d.glob("*.json")) if d.is_dir() else []

    def test_applies_only_the_named_origins(self):
        remove_beta = {
            "action": "batch",
            "target": "memory",
            "operations": [{"action": "remove", "old_text": "beta", "matched_entry": "beta"}],
        }
        stage_from(self.home, "memory", "bg1", "background_review", remove_beta)
        stage_from(
            self.home,
            "memory",
            "co1",
            "consolidation",
            {"action": "add", "target": "memory", "content": "delta"},
            created_at=2.0,
        )
        # must NOT be applied: another origin, and a skill record of an allowed origin
        stage_from(
            self.home,
            "memory",
            "fg1",
            "foreground",
            {"action": "add", "target": "memory", "content": "SHOULD-NOT-APPEAR"},
        )
        stage_from(self.home, "skills", "sk1", "background_review", {"action": "patch"})
        # refused by the store for a reason that is not staleness: stays pending, counted failing
        stage_from(
            self.home,
            "memory",
            "bg2",
            "background_review",
            {"action": "frobnicate", "target": "memory", "content": "zz"},
        )
        cfg = self.cfg(origins=["background_review", "consolidation"])
        self.assertEqual(self.hourly(), 0)
        self.assertEqual(self.entries(), ["alpha", "gamma", "delta"])
        self.assertEqual(self.pending_ids(), ["bg2", "fg1"])
        self.assertEqual(self.pending_ids("skills"), ["sk1"])
        p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_ok"), 1)
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_failing"), 1)
        self.assertIsNotNone(
            prom_value(p, "hermes_learning_auto_apply_last_success_timestamp_seconds")
        )
        self.assertEqual(prom_value(p, "hermes_learning_pending", 'subsystem="memory"'), 2)
        led = json.loads((Path(cfg["state_dir"]) / "ledger.json").read_text())
        wk = led["weeks"][hl.iso_week(time.time())]
        self.assertEqual(wk.get("memory_auto_applied"), 2)
        # the log is root-only and carries the refusal; the mirror copy carries ids only
        log = Path(cfg["state_dir"]) / "auto_apply.jsonl"
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        self.assertIn("unknown action", log.read_text())
        mirror = next((self.home / "learning" / "auto_apply").glob("*.json")).read_text()
        self.assertIn("bg1", mirror)
        self.assertNotIn("unknown action", mirror)
        self.assertNotIn("beta", mirror)
        # a second run applies nothing new and keeps the refused record
        self.assertEqual(self.hourly(), 0)
        self.assertEqual(self.entries(), ["alpha", "gamma", "delta"])
        self.assertEqual(self.pending_ids(), ["bg2", "fg1"])

    def test_off_by_default_touches_nothing(self):
        stage_from(
            self.home,
            "memory",
            "bg1",
            "background_review",
            {"action": "add", "target": "memory", "content": "delta"},
        )
        cfg = self.cfg()
        self.assertEqual(self.hourly(), 0)
        self.assertEqual(self.pending_ids(), ["bg1"])
        self.assertEqual(self.entries(), ["alpha", "beta", "gamma"])
        p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
        self.assertIsNone(prom_value(p, "hermes_learning_auto_apply_failing"))
        self.assertIsNone(prom_value(p, "hermes_learning_auto_apply_ok"))
        self.assertFalse((Path(cfg["state_dir"]) / "auto_apply.jsonl").exists())

    def test_an_unknown_origin_is_refused_and_applies_nothing(self):
        stage_from(
            self.home,
            "memory",
            "fg1",
            "foreground",
            {"action": "add", "target": "memory", "content": "SHOULD-NOT-APPEAR"},
        )
        # even mixed with an allowed origin: the whole run is refused, nothing is applied
        cfg = self.cfg(origins=["background_review", "foreground"])
        # the ledger still runs and writes its metrics, but the unit FAILS: never a quiet green
        self.assertEqual(self.hourly(), 1)
        self.assertEqual(self.pending_ids(), ["fg1"])
        self.assertEqual(self.entries(), ["alpha", "beta", "gamma"])
        p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
        self.assertEqual(prom_value(p, "hermes_learning_read_ok"), 1)
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_ok"), 0)
        self.assertIsNone(
            prom_value(p, "hermes_learning_auto_apply_last_success_timestamp_seconds")
        )
        self.assertIn("bad-origins", (Path(cfg["state_dir"]) / "auto_apply.jsonl").read_text())

    def test_a_record_with_no_origin_or_a_foreign_subsystem_is_left(self):
        stage_from(
            self.home,
            "memory",
            "x1",
            "background_review",
            {"action": "add", "target": "memory", "content": "SHOULD-NOT-APPEAR"},
        )
        p = self.home / "pending" / "memory" / "x1.json"
        rec = json.loads(p.read_text())
        del rec["origin"]
        p.write_text(json.dumps(rec))
        stage_from(
            self.home,
            "memory",
            "x2",
            "background_review",
            {"action": "add", "target": "memory", "content": "SHOULD-NOT-APPEAR"},
        )
        p2 = self.home / "pending" / "memory" / "x2.json"
        rec = json.loads(p2.read_text())
        rec["subsystem"] = "skills"
        p2.write_text(json.dumps(rec))
        self.cfg(origins=["background_review", "consolidation"])
        self.assertEqual(self.hourly(), 0)
        self.assertEqual(self.pending_ids(), ["x1", "x2"])
        self.assertEqual(self.entries(), ["alpha", "beta", "gamma"])

    def test_a_run_that_dies_part_way_still_counts_what_it_applied(self):
        stage_from(
            self.home,
            "memory",
            "bg1",
            "background_review",
            {"action": "add", "target": "memory", "content": "delta"},
        )
        # the second "record" is not a mapping: inner_apply crashes after applying bg1
        wa = self.tree / "approval" / "write_approval.py"
        wa.write_text(
            FAKE_WRITE_APPROVAL
            + "\n_real = list_pending\n"
            + "def list_pending(sub):\n"
            + "    return _real(sub) + ['not-a-record']\n"
        )
        cfg = self.cfg(origins=["background_review"])
        self.assertEqual(self.hourly(), 1)
        self.assertEqual(self.entries(), ["alpha", "beta", "gamma", "delta"])
        self.assertEqual(self.pending_ids(), [])
        p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_ok"), 0)
        led = json.loads((Path(cfg["state_dir"]) / "ledger.json").read_text())
        wk = led["weeks"][hl.iso_week(time.time())]
        self.assertEqual(wk.get("memory_auto_applied"), 1)
        mirror = next((self.home / "learning" / "auto_apply").glob("*.json")).read_text()
        self.assertIn("bg1", mirror)

    def test_an_applied_record_is_never_inferred_as_a_human_approval(self):
        stage_from(
            self.home,
            "memory",
            "bg1",
            "background_review",
            {"action": "add", "target": "memory", "content": "delta"},
        )
        cfg = self.cfg()  # off: the first run sees bg1 pending
        self.assertEqual(self.hourly(), 0)
        cfg = self.cfg(origins=["background_review"])
        self.assertEqual(self.hourly(), 0)
        self.assertEqual(self.pending_ids(), [])
        led = json.loads((Path(cfg["state_dir"]) / "ledger.json").read_text())
        wk = led["weeks"][hl.iso_week(time.time())]
        self.assertEqual(wk.get("memory_auto_applied"), 1)
        self.assertIsNone(wk.get("memory_approved_inferred"))
        self.assertIsNone(wk.get("memory_rejected_inferred"))

    # -- stale refusals (https://github.com/Richard-Lynch/IaaC/issues/1096) --

    def _stage_stale_mix(self):
        """bs1/bs2/bu1: stale records of an auto origin; bn1: a non-stale refusal; fs1: a stale
        record of a foreign origin. Returns nothing; read pending_ids()."""
        gone = {"action": "remove", "target": "memory", "old_text": "zz", "matched_entry": "zz"}
        stage_from(self.home, "memory", "bs1", "background_review", gone, created_at=1.0)
        stage_from(
            self.home,
            "memory",
            "bs2",
            "consolidation",
            {
                "action": "batch",
                "target": "memory",
                "operations": [
                    {"action": "add", "content": "delta"},
                    {"action": "patch", "old_text": "x", "content": "y", "matched_entry": "gone"},
                ],
            },
            created_at=2.0,
        )
        stage_from(
            self.home,
            "memory",
            "bu1",
            "background_review",
            {"action": "remove", "target": "memory", "old_text": "beta"},
            created_at=3.0,
        )
        stage_from(
            self.home,
            "memory",
            "bn1",
            "background_review",
            {"action": "frobnicate", "target": "memory", "content": "zz"},
            created_at=4.0,
        )
        stage_from(self.home, "memory", "fs1", "foreground", gone, created_at=5.0)

    def test_a_stale_record_is_discarded_and_counted_not_failing(self):
        self._stage_stale_mix()
        cfg = self.cfg(origins=["background_review", "consolidation"])
        self.assertEqual(self.hourly(), 0)
        # the stale ones are gone; the non-stale refusal and the foreign origin are untouched
        self.assertEqual(self.pending_ids(), ["bn1", "fs1"])
        self.assertEqual(self.entries(), ["alpha", "beta", "gamma"])  # nothing was applied
        p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_ok"), 1)
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_failing"), 1)
        stale = "hermes_learning_auto_apply_rejected_stale"
        self.assertEqual(prom_value(p, stale, 'code="stale_entry"'), 2)
        self.assertEqual(prom_value(p, stale, 'code="unpinned"'), 1)
        led = json.loads((Path(cfg["state_dir"]) / "ledger.json").read_text())
        wk = led["weeks"][hl.iso_week(time.time())]
        self.assertEqual(wk.get("memory_auto_rejected_stale"), 3)
        self.assertIsNone(wk.get("memory_auto_applied"))
        # the root-only log carries the codes; the mirror ids, origins and codes, no entry text
        run = json.loads((Path(cfg["state_dir"]) / "auto_apply.jsonl").read_text().splitlines()[-1])
        self.assertEqual(
            sorted((r["id"], r["code"]) for r in run["rejected_stale"]),
            [("bs1", "stale_entry"), ("bs2", "stale_entry"), ("bu1", "unpinned")],
        )
        self.assertEqual([f["id"] for f in run["failed"]], ["bn1"])
        mirror = json.loads(
            next((self.home / "learning" / "auto_apply").glob("*.json")).read_text()
        )
        self.assertEqual(sorted(r["id"] for r in mirror["rejected_stale"]), ["bs1", "bs2", "bu1"])
        self.assertEqual([f["id"] for f in mirror["failed"]], ["bn1"])
        self.assertNotIn("zz", json.dumps(mirror))
        # a second run: the discarded records are never inferred as a human's rejection, the
        # non-stale one is still failing, and nothing new is discarded
        self.assertEqual(self.hourly(), 0)
        self.assertEqual(self.pending_ids(), ["bn1", "fs1"])
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_failing"), 1)
        self.assertEqual(prom_value(p, stale, 'code="stale_entry"'), 0)
        self.assertEqual(prom_value(p, stale, 'code="unpinned"'), 0)
        led = json.loads((Path(cfg["state_dir"]) / "ledger.json").read_text())
        wk = led["weeks"][hl.iso_week(time.time())]
        self.assertEqual(wk.get("memory_auto_rejected_stale"), 3)
        self.assertIsNone(wk.get("memory_rejected_inferred"))

    def test_a_discarded_stale_record_is_never_inferred_as_a_human_rejection(self):
        gone = {"action": "remove", "target": "memory", "old_text": "zz", "matched_entry": "zz"}
        stage_from(self.home, "memory", "bs1", "background_review", gone)
        cfg = self.cfg()  # off: the first run records bs1 as pending
        self.assertEqual(self.hourly(), 0)
        cfg = self.cfg(origins=["background_review"])
        self.assertEqual(self.hourly(), 0)
        self.assertEqual(self.pending_ids(), [])
        self.assertEqual(self.hourly(), 0)
        led = json.loads((Path(cfg["state_dir"]) / "ledger.json").read_text())
        wk = led["weeks"][hl.iso_week(time.time())]
        self.assertEqual(wk.get("memory_auto_rejected_stale"), 1)
        self.assertIsNone(wk.get("memory_rejected_inferred"))
        self.assertIsNone(wk.get("memory_approved_inferred"))

    def test_an_empty_or_missing_memory_file_discards_nothing_as_stale(self):
        gone = {"action": "remove", "target": "memory", "old_text": "zz", "matched_entry": "zz"}
        for name in ("empty", "missing"):
            with self.subTest(name):
                stage_from(self.home, "memory", "bs1", "background_review", gone)
                if name == "empty":
                    self.mem.write_text("")
                elif self.mem.exists():
                    self.mem.unlink()
                cfg = self.cfg(origins=["background_review"])
                self.assertEqual(self.hourly(), 0)
                self.assertEqual(self.pending_ids(), ["bs1"])
                p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
                self.assertEqual(prom_value(p, "hermes_learning_auto_apply_failing"), 1)
                self.assertEqual(
                    prom_value(
                        p, "hermes_learning_auto_apply_rejected_stale", 'code="stale_entry"'
                    ),
                    0,
                )

    def test_a_stale_record_whose_id_is_not_a_plain_token_is_kept(self):
        gone = {"action": "remove", "target": "memory", "old_text": "zz", "matched_entry": "zz"}
        stage_from(self.home, "memory", "bs1", "background_review", gone)
        p = self.home / "pending" / "memory" / "bs1.json"
        rec = json.loads(p.read_text())
        rec["id"] = "bs1.x"  # the fake's discard would still find a file by this name
        p.write_text(json.dumps(rec))
        (self.home / "pending" / "memory" / "bs1.x.json").write_text(json.dumps(rec))
        cfg = self.cfg(origins=["background_review"])
        self.assertEqual(self.hourly(), 0)
        self.assertEqual(self.pending_ids(), ["bs1", "bs1.x"])
        prom = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
        self.assertEqual(prom_value(prom, "hermes_learning_auto_apply_failing"), 2)

    def test_a_stale_record_of_a_non_auto_origin_is_never_touched(self):
        self._stage_stale_mix()
        # consolidation is not enabled: its stale record stays, as does every foreground one
        cfg = self.cfg(origins=["background_review"])
        self.assertEqual(self.hourly(), 0)
        self.assertEqual(self.pending_ids(), ["bn1", "bs2", "fs1"])
        p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
        stale = "hermes_learning_auto_apply_rejected_stale"
        self.assertEqual(prom_value(p, stale, 'code="stale_entry"'), 1)
        self.assertEqual(prom_value(p, stale, 'code="unpinned"'), 1)

    def test_stale_needs_the_store_class_and_its_message_to_agree(self):
        gone = {"action": "remove", "target": "memory", "old_text": "zz", "matched_entry": "zz"}
        stage_from(self.home, "memory", "bs1", "background_review", gone)
        tool = self.tree / "tools" / "memory_tool.py"
        cases = {
            # a store with no closed failure class: cannot tell, keep it
            "no class": FAKE_MEMORY_TOOL.replace(
                'FAILURE_CLASS = ContextVar("memory_failure_class", default="other")\n', ""
            )
            .replace('FAILURE_CLASS.set("stale_entry")', "pass")
            .replace('FAILURE_CLASS.set("invalid_args")', "pass"),
            # the class says stale, the message does not (a reworded or different refusal)
            "other message": FAKE_MEMORY_TOOL.replace(
                "Entry changed since it was staged", "Something else happened"
            ),
            # the message says stale, the class does not
            "other class": FAKE_MEMORY_TOOL.replace(
                'FAILURE_CLASS.set("stale_entry")', 'FAILURE_CLASS.set("no_match")'
            ),
        }
        for name, body in cases.items():
            with self.subTest(name):
                tool.write_text(body)
                cfg = self.cfg(origins=["background_review"])
                self.assertEqual(self.hourly(), 0)
                self.assertEqual(self.pending_ids(), ["bs1"])
                p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
                self.assertEqual(prom_value(p, "hermes_learning_auto_apply_failing"), 1)
                self.assertEqual(
                    prom_value(
                        p, "hermes_learning_auto_apply_rejected_stale", 'code="stale_entry"'
                    ),
                    0,
                )

    def test_unpinned_needs_the_predates_pinning_message(self):
        stage_from(
            self.home,
            "memory",
            "bu1",
            "background_review",
            {"action": "remove", "target": "memory", "old_text": "zz"},
        )
        (self.tree / "tools" / "memory_tool.py").write_text(
            FAKE_MEMORY_TOOL.replace("predates entry pinning", "was refused for another reason")
        )
        cfg = self.cfg(origins=["background_review"])
        self.assertEqual(self.hourly(), 0)
        self.assertEqual(self.pending_ids(), ["bu1"])
        p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_failing"), 1)

    def test_unpinned_needs_an_unpinned_op_and_no_store_class(self):
        # the "predates pinning" message on a record whose ops are all pinned is not trusted
        stage_from(
            self.home,
            "memory",
            "bu1",
            "background_review",
            {"action": "remove", "target": "memory", "old_text": "zz", "matched_entry": "zz"},
        )
        tool = self.tree / "tools" / "memory_tool.py"
        tool.write_text(
            FAKE_MEMORY_TOOL
            + "\ndef apply_memory_pending(payload, store):\n"
            + "    return {'success': False, 'error': 'write predates entry pinning'}\n"
        )
        cfg = self.cfg(origins=["background_review"])
        self.assertEqual(self.hourly(), 0)
        self.assertEqual(self.pending_ids(), ["bu1"])
        p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_failing"), 1)
        # an unpinned op, but the store set a class of its own (a target error came first)
        stage_from(
            self.home,
            "memory",
            "bu1",
            "background_review",
            {"action": "remove", "target": "memory", "old_text": "zz"},
        )
        tool.write_text(
            FAKE_MEMORY_TOOL
            + "\ndef apply_memory_pending(payload, store):\n"
            + "    FAILURE_CLASS.set('disabled')\n"
            + "    return {'success': False, 'error': 'write predates entry pinning'}\n"
        )
        self.assertEqual(self.hourly(), 0)
        self.assertEqual(self.pending_ids(), ["bu1"])
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_failing"), 1)

    def test_a_run_that_dies_after_a_stale_discard_still_counts_it(self):
        gone = {"action": "remove", "target": "memory", "old_text": "zz", "matched_entry": "zz"}
        stage_from(self.home, "memory", "bs1", "background_review", gone)
        wa = self.tree / "approval" / "write_approval.py"
        wa.write_text(
            FAKE_WRITE_APPROVAL
            + "\n_real = list_pending\n"
            + "def list_pending(sub):\n"
            + "    return _real(sub) + ['not-a-record']\n"
        )
        cfg = self.cfg(origins=["background_review"])
        self.assertEqual(self.hourly(), 1)
        self.assertEqual(self.pending_ids(), [])
        p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_ok"), 0)
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_failing"), 0)
        self.assertEqual(
            prom_value(p, "hermes_learning_auto_apply_rejected_stale", 'code="stale_entry"'), 1
        )
        led = json.loads((Path(cfg["state_dir"]) / "ledger.json").read_text())
        wk = led["weeks"][hl.iso_week(time.time())]
        self.assertEqual(wk.get("memory_auto_rejected_stale"), 1)

    def test_a_failed_ledger_read_still_reports_the_stale_discards(self):
        # the auto-apply runs and discards a stale record, then the ledger read fails (no skills/):
        # the fallback metrics still carry every stale code, so the discard is not lost from view
        gone = {"action": "remove", "target": "memory", "old_text": "zz", "matched_entry": "zz"}
        stage_from(self.home, "memory", "bs1", "background_review", gone)
        skills = self.home / "skills"
        skills.rename(self.root / "skills.away")
        cfg = self.cfg(origins=["background_review"])
        self.assertEqual(self.hourly(), 1)
        self.assertEqual(self.pending_ids(), [])
        p = Path(cfg["textfile_dir"]) / "hermes_learning.prom"
        self.assertEqual(prom_value(p, "hermes_learning_read_ok"), 0)
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_ok"), 1)
        self.assertEqual(prom_value(p, "hermes_learning_auto_apply_failing"), 0)
        stale = "hermes_learning_auto_apply_rejected_stale"
        self.assertEqual(prom_value(p, stale, 'code="stale_entry"'), 1)
        self.assertEqual(prom_value(p, stale, 'code="unpinned"'), 0)
        led = json.loads((Path(cfg["state_dir"]) / "ledger.json").read_text())
        wk = led["weeks"][hl.iso_week(time.time())]
        self.assertEqual(wk.get("memory_auto_rejected_stale"), 1)
        # near miss: with the home readable again the run succeeds, nothing new is discarded, and
        # the earlier discard is not inferred as a human's rejection
        (self.root / "skills.away").rename(skills)
        self.assertEqual(self.hourly(), 0)
        self.assertEqual(prom_value(p, "hermes_learning_read_ok"), 1)
        self.assertEqual(prom_value(p, stale, 'code="stale_entry"'), 0)
        led = json.loads((Path(cfg["state_dir"]) / "ledger.json").read_text())
        wk = led["weeks"][hl.iso_week(time.time())]
        self.assertEqual(wk.get("memory_auto_rejected_stale"), 1)
        self.assertIsNone(wk.get("memory_rejected_inferred"))

    def _proposal(self) -> list[str]:
        self.mem.write_text(DELIM.join(f"entry {i}" for i in range(8)))
        prop = self.root / "prop.json"
        prop.write_text(
            json.dumps(
                [
                    {"content": "merged 0-3", "sources": [0, 1, 2, 3]},
                    {"content": "merged 4-5", "sources": [4, 5]},
                ]
            )
        )  # 2 of 8 dropped = 25 %: at the cap
        return [
            "--config",
            str(self.root / "cfg.json"),
            "consolidate",
            "--proposal-file",
            str(prop),
        ]

    def test_consolidate_apply_writes_memory_with_no_pending_record(self):
        args = self._proposal()
        self.cfg(mode="apply")
        self.assertEqual(hl.main(args), 0)
        self.assertEqual(self.entries(), ["merged 0-3", "merged 4-5"])
        self.assertEqual(self.pending_ids(), [])
        summary = json.loads(
            next(
                p
                for p in (self.home / "learning" / "consolidation").glob("*.json")
                if not p.name.endswith(".refused.json")
            ).read_text()
        )
        self.assertEqual((summary["mode"], summary["applied"]), ("apply", True))

    def test_consolidate_apply_still_refuses_over_the_cap(self):
        self.mem.write_text(DELIM.join(f"entry {i}" for i in range(8)))
        prop = self.root / "prop.json"
        prop.write_text(json.dumps([{"content": "keep 0-4", "sources": [0, 1, 2, 3, 4]}]))  # 3/8
        self.cfg(mode="apply")
        before = self.mem.read_bytes()
        args = [
            "--config",
            str(self.root / "cfg.json"),
            "consolidate",
            "--proposal-file",
            str(prop),
        ]
        self.assertEqual(hl.main(args), 2)
        self.assertEqual(self.mem.read_bytes(), before)

    def test_consolidate_apply_refused_by_the_store_fails_loudly(self):
        args = self._proposal()
        self.cfg(mode="apply")
        # a store that refuses every write: the run must fail, never report success
        (self.tree / "tools" / "memory_tool.py").write_text(
            FAKE_MEMORY_TOOL
            + "\ndef apply_memory_pending(payload, store):\n"
            + "    return {'success': False, 'error': 'refused'}\n"
        )
        before = self.mem.read_bytes()
        self.assertEqual(hl.main(args), 1)
        self.assertEqual(self.mem.read_bytes(), before)
        # the reason is kept root-only; the mirror gets the numbers and the status only
        cfg = json.loads((self.root / "cfg.json").read_text())
        log = Path(cfg["state_dir"]) / "consolidate_refusals.jsonl"
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        self.assertIn("refused", log.read_text())
        refused = next((self.home / "learning" / "consolidation").glob("*.refused.json"))
        self.assertEqual(json.loads(refused.read_text())["apply_status"], "apply-refused")

    def test_consolidate_default_mode_still_stages(self):
        args = self._proposal()
        self.cfg()
        before = self.mem.read_bytes()
        self.assertEqual(hl.main(args), 0)
        self.assertEqual(len(self.pending_ids()), 1)
        self.assertEqual(self.mem.read_bytes(), before)


class FakeRuns(http.server.BaseHTTPRequestHandler):
    """The agent's /v1/runs and /api/sessions, as far as the probe runner uses them.

    `sessions_api`: "ok" keeps the hidden flag, "absent" answers 404 on /api/sessions (an agent
    without the sessions API), "ignores_hidden" accepts the PATCH but never stores the flag.
    """

    answers: dict = {}
    runs: dict = {}
    sessions: dict = {}
    sessions_api = "ok"

    def log_message(self, *a):
        pass

    def _json(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")

    def _session(self, sid):
        return {
            "id": sid,
            "hidden": self.sessions[sid]["hidden"],
            "title": self.sessions[sid].get("title"),
        }

    def do_POST(self):
        if self.headers.get("Authorization") != "Bearer k":
            return self._json(401, {"error": "bad key"})
        body = self._body()
        if self.path == "/api/sessions":
            if self.sessions_api == "absent":
                return self._json(404, {"error": "not found"})
            if body["id"] in self.sessions:
                return self._json(409, {"error": "exists"})
            self.sessions[body["id"]] = {"hidden": False, "title": body.get("title")}
            return self._json(201, {"session": self._session(body["id"])})
        rid = f"run_{len(self.runs)}"
        sid = body.get("session_id") or rid
        self.sessions.setdefault(sid, {"hidden": False})
        self.runs[rid] = (body["input"], sid)
        self._json(202, {"run_id": rid, "status": "queued"})

    def do_PATCH(self):
        if self.headers.get("Authorization") != "Bearer k":
            return self._json(401, {"error": "bad key"})
        sid = self.path.rsplit("/", 1)[-1]
        body = self._body()
        if self.sessions_api == "absent" or sid not in self.sessions:
            return self._json(404, {"error": "not found"})
        if "hidden" in body and self.sessions_api != "ignores_hidden":
            self.sessions[sid]["hidden"] = body["hidden"]
        return self._json(200, {"session": self._session(sid)})

    def do_GET(self):
        parts = self.path.strip("/").split("/")
        if parts[:2] == ["api", "sessions"]:
            if self.sessions_api == "absent" or parts[2] not in self.sessions:
                return self._json(404, {"error": "not found"})
            return self._json(200, {"session": self._session(parts[2])})
        rid = parts[2]
        if parts[-1] == "events":
            data = b'data: {"event": "tool.started", "tool": "skill_view"}\n\n'
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return self.wfile.write(data)
        prompt, sid = self.runs[rid]
        self._json(
            200,
            {
                "status": "completed",
                "output": self.answers.get(prompt, "no idea"),
                "usage": {"total_tokens": 7},
                "session_id": sid,
            },
        )


class Probes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "home").mkdir()
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeRuns)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        os.environ["HL_TEST_API_KEY"] = "k"
        self.addCleanup(os.environ.pop, "HL_TEST_API_KEY", None)
        (self.root / "probes.json").write_text(
            json.dumps(
                [
                    {
                        "id": "p-math",
                        "prompt": "17*23?",
                        "expect": {"regex": [r"\b391\b"]},
                    },
                    {
                        "id": "p-skill",
                        "prompt": "canary?",
                        "expect": {"contains": ["heliotrope"], "tool": ["skill_view"]},
                    },
                ]
            )
        )
        self.cfg = make_cfg(self.root, api_url=f"http://127.0.0.1:{self.srv.server_port}")
        FakeRuns.runs, FakeRuns.sessions, FakeRuns.sessions_api = {}, {}, "ok"

    def run_probes(self):
        self.assertEqual(hl.main(["--config", str(self.root / "cfg.json"), "probes"]), 0)
        return Path(self.cfg["textfile_dir"]) / "hermes_probe.prom"

    def test_pass_then_broken_skill_lowers_rate(self):
        FakeRuns.answers = {
            "17*23?": "391",
            "canary?": "The canary word is heliotrope.",
        }
        p = self.run_probes()
        self.assertEqual(prom_value(p, "hermes_probe_pass_ratio"), 1)
        self.assertEqual(prom_value(p, "hermes_probe_tokens"), 14)
        FakeRuns.answers["canary?"] = "The canary word is marigold."  # the skill was broken
        p = self.run_probes()
        self.assertEqual(prom_value(p, "hermes_probe_pass_ratio"), 0.5)
        self.assertEqual(prom_value(p, "hermes_probe_result", 'probe="p-skill"'), 0)
        hist = (Path(self.cfg["state_dir"]) / "probes-history.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(hist[-1])["failed"], ["p-skill"])

    def _probe_json(self):
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(hl.main(["--config", str(self.root / "cfg.json"), "probes"]), 0)
        return json.loads([l for l in buf.getvalue().splitlines() if l.startswith("{")][-1])

    def test_a_break_masked_by_a_recovery_is_still_a_regression(self):
        # MUST FLAG: one probe recovers while another breaks, so the ratio is
        # unchanged and a ratio-based check reports nothing.
        FakeRuns.answers = {
            "17*23?": "no idea",
            "canary?": "The canary word is heliotrope.",
        }
        first = self._probe_json()
        self.assertEqual(first["failed"], ["p-math"])
        FakeRuns.answers = {"17*23?": "391", "canary?": "The canary word is marigold."}
        second = self._probe_json()
        self.assertEqual(second["passed"], first["passed"])
        self.assertTrue(second["regressed"])
        self.assertEqual(second["newly_failed"], ["p-skill"])
        # Near-miss: a pure improvement is not a regression.
        FakeRuns.answers = {
            "17*23?": "391",
            "canary?": "The canary word is heliotrope.",
        }
        third = self._probe_json()
        self.assertFalse(third["regressed"])
        self.assertEqual(third["newly_failed"], [])

    def test_wrong_key_fails_every_probe_not_the_run(self):
        os.environ["HL_TEST_API_KEY"] = "wrong"
        FakeRuns.answers = {"17*23?": "391"}
        p = self.run_probes()
        self.assertEqual(prom_value(p, "hermes_probe_read_ok"), 1)
        self.assertEqual(prom_value(p, "hermes_probe_passed"), 0)

    def test_each_probe_runs_in_its_own_hidden_session(self):
        FakeRuns.answers = {
            "17*23?": "391",
            "canary?": "The canary word is heliotrope.",
        }
        p = self.run_probes()
        self.assertEqual(prom_value(p, "hermes_probe_pass_ratio"), 1)
        self.assertEqual(prom_value(p, "hermes_probe_sessions", 'state="hidden"'), 2)
        self.assertEqual(prom_value(p, "hermes_probe_sessions", 'state="visible"'), 0)
        # Every run went to a session created for it, and every one ended hidden.
        run_sessions = [sid for _, sid in FakeRuns.runs.values()]
        self.assertEqual(len(set(run_sessions)), 2)
        self.assertTrue(all(sid.startswith("probe-") for sid in run_sessions))
        self.assertTrue(all(FakeRuns.sessions[sid]["hidden"] for sid in run_sessions))
        hist = (Path(self.cfg["state_dir"]) / "probes-history.jsonl").read_text().splitlines()
        self.assertEqual(
            json.loads(hist[-1])["sessions"], {"hidden": 2, "visible": 0, "unknown": 0}
        )

    def test_a_hide_that_does_not_stick_is_reported_visible(self):
        # MUST FLAG: the agent accepts the PATCH but the flag is not stored; the read-back sees it.
        FakeRuns.sessions_api = "ignores_hidden"
        FakeRuns.answers = {
            "17*23?": "391",
            "canary?": "The canary word is heliotrope.",
        }
        p = self.run_probes()
        self.assertEqual(prom_value(p, "hermes_probe_pass_ratio"), 1)
        self.assertEqual(prom_value(p, "hermes_probe_sessions", 'state="visible"'), 2)
        self.assertEqual(prom_value(p, "hermes_probe_sessions", 'state="hidden"'), 0)

    def test_no_sessions_api_still_measures_and_says_unknown(self):
        # The measurement comes first: without the sessions API the probes still run and are
        # judged, and their sessions are reported as unknown, never as hidden.
        FakeRuns.sessions_api = "absent"
        FakeRuns.answers = {
            "17*23?": "391",
            "canary?": "The canary word is heliotrope.",
        }
        p = self.run_probes()
        self.assertEqual(prom_value(p, "hermes_probe_pass_ratio"), 1)
        self.assertEqual(prom_value(p, "hermes_probe_sessions", 'state="unknown"'), 2)
        self.assertEqual(prom_value(p, "hermes_probe_sessions", 'state="hidden"'), 0)
        hist = (Path(self.cfg["state_dir"]) / "probes-history.jsonl").read_text().splitlines()
        self.assertEqual(
            json.loads(hist[-1])["session_errors"],
            {"p-math": "session-create-404", "p-skill": "session-create-404"},
        )

    def test_empty_probe_set_is_refused(self):
        (self.root / "probes.json").write_text("[]")
        self.assertEqual(hl.main(["--config", str(self.root / "cfg.json"), "probes"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=1)
