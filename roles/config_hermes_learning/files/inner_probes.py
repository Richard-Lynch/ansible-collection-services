# SPDX-License-Identifier: GPL-3.0-or-later
# Runs INSIDE the Hermes container (see hermes_learning.py). Sends each probe through the agent's own
# /v1/runs API on its loopback, waits for a terminal status, and answers the raw output, the tools
# the run called and its token usage. It JUDGES NOTHING: pass/fail is decided on the host against
# the probe set, so a probe's expected answer never enters the container.
#
# API facts: POST /v1/runs {input, model, session_id?} -> 202 {run_id, status}; GET
# /v1/runs/<id> -> {status, output, error, usage, session_id}; terminal statuses completed, failed,
# cancelled, interrupted; GET /v1/runs/<id>/events carries tool.started events with a `tool` field.
#
# PROBE SESSIONS ARE HIDDEN. A probe measures the profile the owner talks to, so it runs there, and
# every run is a session in that profile's list. Each probe therefore runs in a session this script
# creates first (POST /api/sessions {id, title}) and marks hidden (PATCH /api/sessions/<id>
# {"hidden": true}); the session listings leave hidden rows out by default, so a probe never
# appears in the owner's session list, while its transcript stays readable by id. After the run
# the hidden flag is set again and read back (GET /api/sessions/<id>), and each result says
# whether its session ended hidden: `hidden` true, false, or null when it could not be read.
# A probe whose session could not be created or hidden still runs: the measurement comes first,
# and the host reports how many probe sessions were left visible.
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request

args = json.loads(sys.argv[1])
base = args["api_url"].rstrip("/")
key = os.environ.get(args.get("key_env") or "API_SERVER_KEY", "")
TERMINAL = {"completed", "failed", "cancelled", "interrupted"}
RUN_TAG = time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + "-" + secrets.token_hex(3)


def call(method, path, body=None, timeout=30):
    req = urllib.request.Request(
        base + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
    )
    req.add_header("Authorization", f"Bearer {key}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def session_id_for(probe_id):
    """A session id unique to this run and probe, safe as a file name."""
    return "probe-" + RUN_TAG + "-" + re.sub(r"[^A-Za-z0-9_-]", "_", str(probe_id))[:64]


def create_hidden_session(probe_id):
    """Create the probe's session and hide it: (session_id, error). The id is kept once the
    create succeeded, even when the hide failed, so the run still lands in it and the read-back
    after the run retries the hide and reports the result."""
    sid = session_id_for(probe_id)
    try:
        call("POST", "/api/sessions", {"id": sid, "title": f"probe {probe_id} {RUN_TAG}"})
    except urllib.error.HTTPError as exc:
        return None, f"session-create-{exc.code}"
    except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
        return None, f"session-create-{type(exc).__name__}"
    try:
        call("PATCH", f"/api/sessions/{sid}", {"hidden": True})
    except urllib.error.HTTPError as exc:
        return sid, f"session-hide-{exc.code}"
    except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
        return sid, f"session-hide-{type(exc).__name__}"
    return sid, None


def ensure_hidden(sid):
    """Set hidden on the run's session and read it back: True, False, or None (cannot tell)."""
    if not sid:
        return None
    try:
        call("PATCH", f"/api/sessions/{sid}", {"hidden": True})
        row = json.loads(call("GET", f"/api/sessions/{sid}")).get("session") or {}
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return None
    return bool(row.get("hidden")) if "hidden" in row else None


def tools_of(run_id):
    names = []
    try:
        raw = call("GET", f"/v1/runs/{run_id}/events", timeout=10)
    except (urllib.error.URLError, OSError, TimeoutError):
        return names
    for line in raw.splitlines():
        line = line[5:].strip() if line.startswith("data:") else line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("event") == "tool.started" and ev.get("tool"):
            names.append(ev["tool"])
    return names


results = []
if not key:
    print(json.dumps({"results": [], "error": "no-api-key-in-container-env"}))
    sys.exit(0)
for probe in args["probes"]:
    started = time.time()
    rec = {"id": probe["id"]}
    sid, session_error = create_hidden_session(probe["id"])
    if session_error:
        rec["session_error"] = session_error
    run_session = sid
    try:
        body = {"input": probe["prompt"], "model": probe.get("model") or args["model"]}
        if sid:
            body["session_id"] = sid
        run = json.loads(call("POST", "/v1/runs", body))
        run_id = run.get("run_id")
        if not run_id:
            raise ValueError("no run_id")
        deadline = started + float(probe.get("timeout_s") or args.get("timeout_s") or 180)
        status = {}
        while time.time() < deadline:
            status = json.loads(call("GET", f"/v1/runs/{run_id}"))
            if status.get("status") in TERMINAL:
                break
            time.sleep(2)
        # The run names the session it wrote to; without a pre-created one that is the only id.
        run_session = status.get("session_id") or run.get("session_id") or sid or run_id
        if status.get("status") != "completed":
            rec["error"] = str(status.get("status") or "timeout")
        out = status.get("output")
        if isinstance(out, list):  # Responses-style content parts
            out = " ".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in out)
        rec["output"] = str(out or "")
        usage = status.get("usage") or {}
        rec["tokens"] = int(
            usage.get("total_tokens")
            or (usage.get("input_tokens", 0) + usage.get("output_tokens", 0))
            or 0
        )
        rec["tools"] = tools_of(run_id)
    except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
        rec["error"] = type(exc).__name__
    rec["session_id"] = run_session
    rec["hidden"] = ensure_hidden(run_session)
    rec["seconds"] = round(time.time() - started, 1)
    results.append(rec)
print(json.dumps({"results": results, "run_tag": RUN_TAG}))
