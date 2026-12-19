# SPDX-License-Identifier: GPL-3.0-or-later
# Runs INSIDE the Hermes container as the agent's uid, from the image's own working directory, so
# it imports the agent's own code. Applies pending MEMORY writes of the named origins without a
# human, through exactly the calls a memory approval (or rejection) makes:
#
#   for each pending memory record whose `origin` is one of `origins`, oldest first:
#       result = tools.memory_tool.apply_memory_pending(record.payload, load_on_disk_store())
#       on success, or a STALE refusal: approval.write_approval.discard_pending("memory", record.id)
#
# A record the store refuses as STALE is discarded through the same call `/memory reject <id>` makes
# (approval.write_approval.discard_pending) and reported as `rejected_stale`, never as failed: it
# can never apply, so leaving it would count it failing forever. Stale means one of two codes:
#
#   stale_entry  the store's own closed failure class (tools.memory_tool.FAILURE_CLASS) is
#                `stale_entry` (a pinned entry is no longer in MEMORY.md) AND its message says so
#                AND the target's file, read again, holds entries (a missing or empty file, e.g.
#                a wrong home or an unmounted memories/, would make every pin look stale);
#   unpinned     the payload carries a destructive op with no `matched_entry`, the store set no
#                failure class of its own (that check sets none upstream) AND its message is the
#                "predates entry pinning" refusal.
#
# Both signals must agree; a store without FAILURE_CLASS, a reworded message, any other refusal
# (no_match, ambiguous, over_budget, a target error, ...), an exception, or an id that is not a
# plain token is LEFT pending and reported as failed, exactly as a refused approval leaves it.
# Records of any other origin, and every skill record, are never read past their origin field.
#
# Prints one JSON line per record as it completes ({"record": ...}), so a host that loses the run
# part-way (a crash, a timeout) still knows what was applied or discarded, then one summary object
# last. Ids, origins and codes only, plus each failure's short reason.
# No entry text is printed by this script; the store's own error strings are truncated and the
# host keeps them in its root-only state, never in the mirror.
import json
import os
import re
import sys

ALLOWED_ORIGINS = ("background_review", "consolidation")
# code -> a phrase of the store's own refusal message for it (tools/memory_tool_store.py
# _stale_entry_message and tools/memory_tool.py apply_memory_pending, at the pinned image)
STALE_MESSAGES = {
    "stale_entry": "Entry changed since it was staged",
    "unpinned": "predates entry pinning",
}
# discard_pending builds pending/memory/<id>.json from the id, so only a plain token is discarded
PLAIN_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

args = json.loads(sys.argv[1])
home = args.get("home") or os.environ.get("HERMES_HOME", "/opt/data")
os.environ["HERMES_HOME"] = home
origins = [o for o in (args.get("origins") or []) if o in ALLOWED_ORIGINS]
refused = sorted(set(args.get("origins") or []) - set(ALLOWED_ORIGINS))
if refused:
    # exit 0 so the host reads the refusal (it treats any status but "ok" as a failed run)
    print(json.dumps({"status": "bad-origins", "detail": refused}))
    sys.exit(0)
if not origins:
    print(
        json.dumps({"status": "ok", "applied": [], "rejected_stale": [], "failed": [], "other": 0})
    )
    sys.exit(0)

sys.path.insert(0, os.getcwd())
try:  # as every Hermes entry point does; absent in a unit-test fixture tree
    import hermes_bootstrap  # noqa: E402,F401
except ModuleNotFoundError as exc:
    if exc.name != "hermes_bootstrap":
        raise
import tools.memory_tool as mt  # noqa: E402
from approval import write_approval as wa  # noqa: E402

FAILURE_CLASS = getattr(mt, "FAILURE_CLASS", None)


def target_has_entries(payload):
    """True only when a fresh read of the payload's target file holds at least one entry."""
    attr = "user_entries" if payload.get("target") == "user" else "memory_entries"
    try:
        return bool(getattr(mt.load_on_disk_store(), attr, None))
    except Exception:  # cannot read it: not provably stale
        return False


def stale_code(payload, error, failure_class):
    """`stale_entry` / `unpinned` when every signal agrees the store refused this record as stale,
    else None (the record then stays pending). Never raises."""
    if FAILURE_CLASS is None:  # defence in depth: with no class, neither branch below can match
        return None
    if failure_class == "stale_entry" and STALE_MESSAGES["stale_entry"] in error:
        return "stale_entry" if target_has_entries(payload) else None
    try:
        unpinned = any(not (op or {}).get("matched_entry") for op in mt.destructive_ops(payload))
    except Exception:  # an unreadable payload is not provably stale
        return None
    if unpinned and failure_class == "other" and STALE_MESSAGES["unpinned"] in error:
        return "unpinned"
    return None


applied, rejected, failed, other = [], [], [], 0
for rec in wa.list_pending(wa.MEMORY):
    origin = rec.get("origin")
    pid = str(rec.get("id", ""))
    if origin not in origins or rec.get("subsystem", wa.MEMORY) != wa.MEMORY or not pid:
        other += 1
        continue
    payload = rec.get("payload") or {}
    code = None
    try:
        # reset per record: the class read below must be THIS call's refusal, not a previous one's
        if FAILURE_CLASS is not None:
            FAILURE_CLASS.set("other")
        # a fresh store per record: one instance counts consecutive failures and answers
        # `retry_cap` past its per-turn budget, which is not the reason
        result = mt.apply_memory_pending(payload, mt.load_on_disk_store())
        ok, error = bool(result.get("success")), str(result.get("error") or "")
        if not ok:
            fc = FAILURE_CLASS.get() if FAILURE_CLASS is not None else None
            code = stale_code(payload, error, fc)
    except Exception as exc:  # one bad record must not stop the others; it stays pending
        ok, error = False, f"{type(exc).__name__}: {exc}"
    if ok and wa.discard_pending(wa.MEMORY, pid):
        applied.append({"id": pid, "origin": origin})
        print(json.dumps({"record": {"id": pid, "origin": origin, "applied": True}}), flush=True)
    elif code is not None and PLAIN_ID.fullmatch(pid) and wa.discard_pending(wa.MEMORY, pid):
        entry = {"id": pid, "origin": origin, "code": code}
        rejected.append(entry)
        print(
            json.dumps({"record": {**entry, "applied": False, "rejected_stale": True}}), flush=True
        )
    else:
        entry = {
            "id": pid,
            "origin": origin,
            "error": (error or "applied but the pending record could not be removed")[:200],
        }
        failed.append(entry)
        print(json.dumps({"record": {**entry, "applied": False}}), flush=True)
print(
    json.dumps(
        {
            "status": "ok",
            "applied": applied,
            "rejected_stale": rejected,
            "failed": failed,
            "other": other,
        }
    )
)
