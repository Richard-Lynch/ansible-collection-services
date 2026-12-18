# SPDX-License-Identifier: GPL-3.0-or-later
# Runs INSIDE the Hermes container as the agent's uid, from the image's own working directory, so
# it imports the agent's own code. Applies pending MEMORY writes of the named origins without a
# human, through exactly the calls a memory approval makes:
#
#   for each pending memory record whose `origin` is one of `origins`, oldest first:
#       result = tools.memory_tool.apply_memory_pending(record.payload, load_on_disk_store())
#       on success only: approval.write_approval.discard_pending("memory", record.id)
#
# A record the store refuses (a destructive op whose pinned entry no longer matches, or one staged
# before pinning) is LEFT pending and reported as failed, exactly as a refused approval leaves it.
# Records of any other origin, and every skill record, are never read past their origin field.
#
# Prints one JSON line per record as it completes ({"record": ...}), so a host that loses the run
# part-way (a crash, a timeout) still knows what was applied, then one summary object last.
# Ids and origins only, plus each failure's short reason.
# No entry text is printed by this script; the store's own error strings are truncated and the
# host keeps them in its root-only state, never in the mirror.
import json
import os
import sys

ALLOWED_ORIGINS = ("background_review", "consolidation")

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
    print(json.dumps({"status": "ok", "applied": [], "failed": [], "other": 0}))
    sys.exit(0)

sys.path.insert(0, os.getcwd())
try:  # as every Hermes entry point does; absent in a unit-test fixture tree
    import hermes_bootstrap  # noqa: E402,F401
except ModuleNotFoundError as exc:
    if exc.name != "hermes_bootstrap":
        raise
from approval import write_approval as wa  # noqa: E402
from tools.memory_tool import apply_memory_pending, load_on_disk_store  # noqa: E402

applied, failed, other = [], [], 0
for rec in wa.list_pending(wa.MEMORY):
    origin = rec.get("origin")
    pid = str(rec.get("id", ""))
    if origin not in origins or rec.get("subsystem", wa.MEMORY) != wa.MEMORY or not pid:
        other += 1
        continue
    try:
        result = apply_memory_pending(rec.get("payload") or {}, load_on_disk_store())
        ok, error = bool(result.get("success")), str(result.get("error") or "")
    except Exception as exc:  # one bad record must not stop the others; it stays pending
        ok, error = False, f"{type(exc).__name__}: {exc}"
    if ok and wa.discard_pending(wa.MEMORY, pid):
        applied.append({"id": pid, "origin": origin})
        print(json.dumps({"record": {"id": pid, "origin": origin, "applied": True}}), flush=True)
    else:
        entry = {
            "id": pid,
            "origin": origin,
            "error": (error or "applied but the pending record could not be removed")[:200],
        }
        failed.append(entry)
        print(json.dumps({"record": {**entry, "applied": False}}), flush=True)
print(json.dumps({"status": "ok", "applied": applied, "failed": failed, "other": other}))
