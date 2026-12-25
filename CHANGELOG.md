<!--
Copyright: (c) 2026, Richard Lynch
SPDX-License-Identifier: GPL-3.0-or-later
-->

# Changelog

All notable changes to this collection are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the collection
uses [Semantic Versioning](https://semver.org/).

## [2.15.0] — 2026-12-25

### Added

- `service_hermes`: `hermes_managed_published_elsewhere` (default `false`: the rendered files are the same bytes as before). Turned on, another tool publishes `managed/config.yaml` whole, with a checksum of the rest as its first line. The role then neither builds nor writes that file, deletes `policy/managed.sha256`, and lists the managed leaves in `owned-keys.json` by name and tier, without a value.
- `service_hermes`: the policy preflight accepts a managed file with such a first line when the rest matches it, and then does not read `managed.sha256`. A line that does not match is refused even beside a right `managed.sha256`. A leaf listed without a value must be present in the file.
- `hermes_owned_keys_document`: `managed_values` (default `true`). False leaves the value out of every managed-layer tier-C leaf.

### Changed

- `service_hermes`: the role refuses to converge when the installed managed file does not belong to the side the option names, or, with the option on, when a managed name it would list is not in that file. No file at all is allowed. This applies with the option off too: a file published elsewhere is never overwritten. The write checks again right before the rename, so a converge that paused after its gates refuses as well.
- `service_hermes`: the gates on the owned leaves run with the role's other gates, before it writes or stops anything. They ran after the compose files were written.

## [2.14.0] — 2026-12-25

### Added

- `config_agent_state`: `agent_state_bot_records_dir` (default empty: no change) and `agent_state_bots_dir` (default `profiles`). The backup reads, on every run, the records another tool keeps of the bots it made (one root-owned file per bot, holding `creating` or `made`), finds each recorded bot's databases (names ending in `.db`, `.sqlite` or `.sqlite3`) and takes them like `agent_state_sqlite_files`. A bot in neither list still refuses the backup. So do records that anyone but root could have written, a bot that is `made` and gone, and a bot that appears, goes or is replaced during the run.

### Fixed

- `config_agent_state`: SQLite opens by name and follows links, so a link swapped in after the path check could have put another database's content in the archive. The backup now compares the files SQLite opened (the database, its `-wal` and `-shm`) with those in the walked directory and refuses if they differ. This detects a swap and keeps its content out of the archive; it does not stop SQLite from opening the other files first.
- `config_agent_state`: a root backup opens a database as the database's owner, where that user can reach it and use any sidecar already there. As root, it created a missing `-wal` or `-shm` and only then gave it away, and an agent opening the database in between failed with `attempt to write a readonly database`.
- `config_agent_state`: file names are quoted in every SQLite URI, so a `?`, `%` or `#` in one no longer names another file.
- `config_agent_state`: a directory the backup cannot read now refuses it. It was left out silently. A FIFO in place of a database's `-wal`, `-shm` or `-journal` refuses too.
- `config_agent_state`: the nightly backup unit has a one-hour start timeout and its own staging directory (`/var/cache/agent-state-backup`, emptied after every run), so a run that hangs is killed, shows as failed and leaves no plaintext copy behind.

## [2.13.0] — 2026-12-19

### Changed

- `config_hermes_learning`: the hourly memory auto-apply now discards a pending record of an auto-apply origin that the store refuses as stale, through the call `/memory reject <id>` makes (`approval.write_approval.discard_pending`), instead of leaving it pending and failing on every run. Stale is `stale_entry` (the store's closed failure class `FAILURE_CLASS` is `stale_entry` and its message says the pinned entry changed) or `unpinned` (a destructive op with no `matched_entry`, no failure class set, and the "predates entry pinning" message); both signals must agree, a `stale_entry` refusal is trusted only when the target file, read again, holds entries (a missing or empty file would make every pin look stale), and any other refusal still stays pending. A stale batch is discarded whole, its `add` ops with it, as `/memory reject` drops it. `hermes_learning_auto_apply_failing` now counts only refusals that are not stale.

### Added

- `config_hermes_learning`: metric `hermes_learning_auto_apply_rejected_stale{code="stale_entry"|"unpinned"}` (records discarded as stale this run), a `rejected_stale` list (ids, origins, codes) in `auto_apply.jsonl` and the mirror copy `learning/auto_apply/<ts>.json`, and the ledger count `memory_auto_rejected_stale`. A discarded record is never inferred as a human's rejection.

## [2.12.1] — 2026-12-18

### Fixed

- `service_coding_worker`: the live tmux test classes in `test_worker_sessiond.py` no longer reach the tmux server of whoever runs the suite. They set `TMUX_TMPDIR` but left `$TMUX` set, and tmux prefers `$TMUX`, so their `tmux kill-server` teardowns killed the caller's own server when the suite ran inside tmux. Each class now removes `TMUX` and `TMUX_PANE` for its duration and restores them, every kill goes through a helper that refuses to run unless that isolation holds, and a regression test runs the live classes against a surrounding throwaway server and fails if its sentinel session dies.

## [2.12.0] — 2026-12-18

### Added

- `config_hermes_learning`: `hermes_learning_consolidate_mode` (`stage`, the default, or `apply`). In `apply` the weekly consolidation, once inside the loss cap, is applied at once through Hermes's own memory store (`apply_memory_pending` on a fresh `load_on_disk_store()`, the calls a memory approval makes) instead of staged for approval. Every removal stays pinned to its entry; a `MEMORY.md` that changed since the proposal, or a batch the store refuses, fails the run and applies nothing.
- `config_hermes_learning`: `hermes_learning_auto_apply_origins` (default `[]`; allowed `background_review`, `consolidation`). The hourly job first replays each pending MEMORY record of those origins through the same store call and removes the record only when it applied. Other origins and every skill record are never touched; a refused record stays pending. New metrics `hermes_learning_auto_apply_ok` (a failed run also fails the `hourly` unit), `hermes_learning_auto_apply_failing` and `hermes_learning_auto_apply_last_success_timestamp_seconds`, a root-only log `auto_apply.jsonl`, the mirror copy `learning/auto_apply/<ts>.json` (ids and origins only) and the ledger count `memory_auto_applied`.

## [2.11.0] — 2026-12-18

### Changed

- `config_hermes_learning`: each probe runs in a session the runner creates and marks hidden first (`POST /api/sessions`, then `PATCH /api/sessions/<id> {"hidden": true}`), so the nightly probe set no longer adds sessions to the profile's session list; transcripts stay readable by id. After each run the flag is set again and read back. A probe whose session cannot be created or hidden still runs and is judged.

### Added

- `config_hermes_learning`: `hermes_probe_sessions{state}` counts the last run's probe sessions as `hidden`, `visible` or `unknown` (could not be read back); the probe history and the run's JSON answer carry the same counts.

## [2.10.0] — 2026-12-15

### Added

- `mcp_catalogue_document` (and so `config_mcp_servers`): an entry may carry an optional `elicitation` mapping, copied as-is into that server's rendered `config.elicitation` (how the client answers the server's elicitation requests). Its keys must be `enabled` (a bool), `timeout` (a number above 0) and `rules` (a list of mappings); anything else is refused. Elicitation rules must not contain secrets: a `${...}` reference anywhere in the block (it is not env-expanded), a credential-shaped key at any depth (compared on its letters and digits only: apikey, token, password, passwd, passphrase, secret, bearer, credential, authorization, privatekey, accesskey) and a credential-shaped string key or value (`Bearer <token>`, `Basic <credentials>`, `gh[pousr]_`, `github_pat_`, `sk-`, `AKIA`, `xox?-`, a JWT, a PEM private key) are refused; a refusal names the position only, never the refused key or value. What a rule says is otherwise left to the client to validate. An entry without the key renders exactly as before.
- `service_hermes`: `hermes_source_overlays` (default `[]`) carries an upstream fix as a replacement source file until it is released. Each `{path, src}` is copied root-owned 0644 to `<hermes_config_dir>/overlays/<path>` and mounted read-only at `/opt/hermes/<path>` in the gateway container only; a changed overlay restarts the stack. `hermes_source_overlays_base_digest` names the image digest the overlays were made against, and the role refuses to run while it differs from `hermes_image_digest`, so a pin bump stops until the carry is rebased or dropped. It also refuses an absolute path, a `..`, `.` or empty segment, a path not ending in `.py` or listed twice, and a `src` missing on the controller. An empty list mounts nothing and removes the role's overlays directory.

## [2.9.0] — 2026-12-12

### Added

- `service_hermes`: the policy hook denies `hermes cloud transfer` and `hermes cloud undo` for every profile. Both upload the agent's whole profile, credentials included, to a third-party hosted service. The subcommand is found after any options (`hermes cloud --new x transfer`), and `hermes cloud list` stays allowed.

### Changed

- `service_hermes`: the policy hook judges a `hermes` call inside an inline script (`sh -c`, `bash -lc`, any `-c` argument), a subshell or a command substitution the same way as a direct one, so wrapping a denied command in a shell no longer hides it.
- `service_hermes`: the policy hook compares the `hermes` name and its subcommand after shell unquoting (`her\mes`, `"cloud"`, bash's `$'...'`), joins backslash-continued lines, skips the value of each Hermes option that takes one (`-m`, `--provider`, ...), and also tries the word after any other option as the subcommand (an optional value such as `--continue SESSION`, an abbreviated option), so none of these spellings hides a denied subcommand.

## [2.8.0] — 2026-12-09

### Added

- `stack_arr_service`: optional per-service `arr_service.init` (bool). When true the compose file sets `init: true`, so an image that ships no init process (it never reaps zombie children) runs under one. Omitted or false renders no `init:` key, so existing services are unchanged.

## [2.7.0] — 2026-12-05

### Added

- `service_litellm`: an alias in `litellm_model_aliases` may carry the metadata keys `used_by` (a list of strings), `rationale` and `upgrade_policy` (non-empty strings). The role checks their types and leaves them out of `config.yaml`, whose `model_list` entries LiteLLM validates strictly.
- `service_litellm`: `litellm_use_x_forwarded_for` (default `false`) renders `general_settings.use_x_forwarded_for`, so address-based checks see the client behind a reverse proxy.

### Changed

- `service_litellm`: an alias key that is neither rendered (`name`, `model`, `fallback`, `model_info`, `extra_headers`) nor metadata now fails the run. It was silently ignored, so a misspelt option looked applied.
- `service_litellm`: `config.yaml` always carries `general_settings.use_x_forwarded_for` (`false` unless set), so the file changes on the first converge with this version and the stack restarts once.

### Deprecated

- `service_litellm`: `litellm_mcp_context7_enabled` and `litellm_mcp_context7_url`. MCP servers belong in the gateway's database (admin API or the `BerriAI/litellm` OpenTofu provider), where a credential can be write-only and a server can be granted through an access group. The flag still renders the Context7 server for this release and prints a deprecation notice on every run that sets it; both options are removed in 3.0.0.

## [2.6.0] — 2026-12-05

### Added

- `service_hermes`: `hermes_dashboard_trusted_proxies` (list, default `[]`) renders `dashboard.trusted_proxies`, the reverse proxies whose `X-Forwarded-Proto`/`-For` the dashboard trusts. The role refuses a wildcard, a `/0` or an entry that is not an IP address or network, because upstream drops each with only a log warning.
- `service_hermes`: `hermes_dashboard_public_url` (default `''`) renders `dashboard.public_url`, the outside address the dashboard's cookies and sign-in are built for.
- `service_hermes`: `hermes_dashboard_session_token` (`no_log`, default `''`) renders `HERMES_DASHBOARD_SESSION_TOKEN` into the `0600` `app.env` when set. Upstream's session-token provider accepts it as a bearer on the dashboard and the Webapp listener. The role refuses a value shorter than 32 characters, and leaves `dashboard.session_token_auth` at upstream's default.
- `service_hermes`: `hermes_start_timeout` (seconds, default `600`): how long the dashboard, Webapp, API server and webhook read-backs wait for their listener. A first boot of a newer image runs a dependency refresh and a default-plugins check (`--timeout 300`) before any service starts, which outlasted the previous fixed waits of 60 to 90 seconds.

### Changed

- `service_hermes`: `config.yaml` now always carries `dashboard.trusted_proxies` and `dashboard.public_url` as owned leaves, at upstream's defaults when unset, so a first converge with this version writes them once. Both keys are read by earlier images too, at the same defaults.
- `service_hermes`: the dashboard option gates live in `_dashboard_gates.yml`, and the molecule scenario runs each refusal and a near-miss.

## [2.5.1] — 2026-12-05

### Fixed

- `service_hermes`: a `--check` run failed a HARD GATE on a host that matched its declared state. The read-only reads the gates assert on were skipped under `--check`: the settings service's `/healthz`, the dashboard and Webapp listeners, the API server's `/v1/models`, the webhook listener's `/health` and the kanban notifier's `systemctl show`. They now carry `check_mode: false`. Four other gates now behave as follows:
  - The registered-hooks gate takes its count from the gauge file the health timer writes. The probe run that the gate reads on a real run writes that same file, so it is skipped under `--check`.
  - The `/v1/models` gate defers a `drift` verdict when the run would change the stack's config. `cannot-tell` still fails.
  - The cron seed gate defers a seed that `--check` would create or edit, and reports that seed as `changed`. `docker_container_exec` has no check mode, so nothing else reported the change.
- `service_litellm`: the Open WebUI connection and task-model reads are GET calls through the admin API client, and now run under `--check`.

### Changed

- `service_hermes`: the `/v1/models`, registered-hooks and cron seed gates moved to internal tasks files (`_models_gate.yml`, `_hooks_gate.yml`, `_cron_gate.yml`). The molecule scenario runs each one in a nested `ansible-playbook --check`, with cases that must fail and near-misses that must pass.

## [2.5.0] — 2026-12-03

### Added

- `service_quickr`: TestFlight feedback ingest. Five new options, all-or-nothing like APNs: `quickr_asc_key_id`, `quickr_asc_issuer_id`, `quickr_asc_private_key` (the App Store Connect API `.p8`, written to `secrets/asc.p8` `0440` and group-owned by `quickr_app_gid`, in the existing read-only secrets mount), `quickr_asc_app_id` and `quickr_asc_webhook_secret`. When all are set they render as `QUICKR_ASC_KEY_ID`, `QUICKR_ASC_ISSUER_ID`, `QUICKR_ASC_KEY_P8_FILE`, `QUICKR_ASC_APP_ID` and `QUICKR_ASC_WEBHOOK_SECRET` into a new `0600` env file, `backend.env`, that only the backend loads (the db container shares `settings`, and must not see the webhook secret). The role refuses a partial set (naming what is missing), a key without a PEM header and a webhook secret shorter than 32 characters. A changed key restarts the backend.
- `service_quickr`: a metrics directory for the backend, `<quickr_config_dir>/metrics` (`0755`, owned by the new `quickr_app_uid`, default `10001`), mounted read-write at `/run/quickr-metrics` and named by `QUICKR_FEEDBACK_METRICS_DIR`, which `backend.env` always carries. `<quickr_backup_metrics_dir>/quickr_feedback.prom` is a symlink to the file the backend writes there, made only when that directory exists.

### Changed

- `service_quickr`: the secrets directory exists while APNs or feedback is on, and each key file is removed when its own feature is off; the directory is removed when both are. Previously turning APNs off removed the whole directory.
- `service_quickr`: the backend always has a `volumes:` entry (the metrics directory) and a second `env_file` (`backend.env`), so its compose service changes on the first converge with this version and compose recreates it.

## [2.4.3] — 2026-12-03

### Fixed

- `service_litellm`, `service_quickr`, `config_mcp_servers`: a `--check` run failed a HARD GATE on a host that matched the declared state, so a dry run could not say whether the host had drifted. The read-only reads the gates assert on (`uri` GETs, `systemctl show`) were skipped under `--check`; they now carry `check_mode: false`. A gate that compares the running state with a change `--check` did not apply (`config_mcp_servers`' catalogue read-back, `service_quickr`'s dump-timer state, `service_litellm`'s alias, search-tool and MCP-server gates) cannot pass by construction under `--check`, so when the task making that change reports `changed` under `--check`, the gate passes with a note that its comparison is deferred to a real run, and the change task's `changed` reports the drift. A real run, and a `--check` run that would change nothing, compare as before.

### Changed

- `service_litellm`: the read-backs moved to an internal tasks file (`tasks/_readbacks.yml`), `service_quickr`'s timer gate to `tasks/_timer_gate.yml` and `config_mcp_servers`' read-back to `tasks/_readback_gate.yml`, so each molecule scenario runs those exact gates in a nested `ansible-playbook --check`, with a case that must fail and a near-miss that must pass for each.

## [2.4.2] — 2026-12-01

### Fixed

- Packaging: 2.4.1's `build_ignore` entry `roles/*/tests` left every role's `tests/` directory out of the collection artifact, so the test suites other roles ship there (and callers run from the installed collection) were missing. Only the gateway role's boot test (`roles/service_litellm/tests/boot`) is now excluded; every other role's tests ship as in 2.3.0.

## [2.4.1] — 2026-12-01

### Fixed

- `service_litellm`: the gateway crash-looped at start on 2.4.0's default image (`ghcr.io/berriai/litellm:v1.111.1`) with `PermissionError: [Errno 13] Permission denied: '/app/config/config.yaml'`. That image runs as `65532:65532` (earlier ones ran as root), and the role wrote the read-only-mounted config root-owned `0640`. The config directory is now `root:<litellm_runtime_gid> 0750` and `config.yaml` `root:<litellm_runtime_gid> 0640`, rendered by their own tasks rather than deployment_config's sweep, and never world-readable. A change to `config.yaml` restarts the stack, as a change to an env file does.
- `service_litellm`: the Postgres data directory is written `0700`, the mode the postgres image's entrypoint sets on every start; the role's `0750` was rewritten by each start, so every converge reported `changed`.

### Added

- `service_litellm`: `litellm_runtime_gid` (default `65532`), the gid the gateway process runs as in its image; the config directory and `config.yaml` are group-owned by it. Set it to the image's gid when using another image.
- `service_litellm`: an internal `config` tasks file (`tasks/config.yml`, imported by `main`; it has no argument spec and skips `main`'s preflight gates, so callers use `main`) that renders the stack's files without deploying, and a boot test (`roles/service_litellm/tests/boot/run.sh`, run in CI with every role's boot test by `.github/workflows/role-boot.yml`) that renders through it, starts the gateway and its Postgres from the rendered compose file, and requires `/health/liveliness` to answer 200, the gateway to run as a non-root user in `litellm_runtime_gid`, and a second converge to change nothing.

## [2.4.0] — 2026-11-30

### Added

- `service_litellm`: a non-empty `litellm_typesafe_api_key` renders a `typesafe/*` deployment (`api_key: os.environ/TYPESAFE_API_KEY`) and adds `typesafe` to the providers an alias may name, so TypeSafe (Jev) decision models are served natively at `POST /v1/systemone` (System One format) and `POST /v1/decisions` (OpenAI Decisions format) with `model: <alias>` and a virtual key. Requires LiteLLM 1.106.0 or later (1.107.0 for a per-deployment `supports_box_questions`), per LiteLLM's decisions documentation. A TypeSafe key alone does not satisfy the at-least-one-provider gate.
- `service_litellm`: an alias in `litellm_model_aliases` may carry an optional `model_info` dict (rendered as the deployment's `model_info`) and an optional `extra_headers` dict (rendered as `litellm_params.extra_headers`), each only when present. The role refuses a `model_info.supports_box_questions` that is not a boolean, since LiteLLM ignores the string `"true"`, and an `extra_headers` value that is not a string.

### Changed

- `service_litellm`: the default `litellm_image` is `ghcr.io/berriai/litellm:v1.111.1` (was v1.104.2).

### Deprecated

- `service_litellm`: the `/typesafe/*` pass-through that `TYPESAFE_API_KEY` still drives is removed upstream in LiteLLM v1.113.0. Move callers from `/typesafe/v1/systemone` with the master key to `/v1/systemone` with `model: <alias>` and a virtual key.

## [2.3.0] — 2026-11-30

### Added

- `service_hosting`: an egress grant may list several destinations, `destinations: [{cidr, ports, proto}]`, as an alternative to the top-level `cidr`/`ports`/`proto`, which keeps producing exactly the rules it did. A grant uses exactly one of the two forms; both, neither, or an empty `destinations` is refused. Each destination and port becomes one firewall rule from the same bridge and pinned address, and there is still one grant per app and tier.
- `service_hosting`: an app whose name is too long for `hst-a-<app>` (over 9 characters, since an interface name holds 15) can now hold an egress grant. Its bridge is `hst-h-` plus the first 9 hex digits of the sha256 of the name. A name that fits keeps `hst-a-<app>` unchanged, a hashed bridge can never equal a literal one, and two names whose hashes collide are refused.

- `hosting_egress_cidr` filter: a grant destination in the form `iptables -S` prints it (prefix form, host bits cleared).

### Changed

- `service_hosting`: a grant whose `cidr` is not an IPv4 network or is `0.0.0.0/0`, whose port is neither 1-65535 nor a range `N:M`, whose `proto` is not `tcp`/`udp` in any case, or which lists the same destination twice is refused instead of rendered. A grant for one app on a second tier is refused: the bridge is named after the app alone, so the two tiers' networks could not both have it. Every grant that renders keeps its `cidr`, port and `proto` exactly as written.
- `service_hosting`: the main entrypoint's egress HARD GATE matches each expected rule's destination (as iptables prints it) and protocol as well as its bridge, source and port, so with several destinations on one port a rule for one cannot stand in for another's, and a port range is read as an egress rule.

## [2.2.1] — 2026-11-09

### Added

- `service_coding_worker`: `worker_codex_trust_card_worktree` (default off) makes the session daemon mark each card's clone as a trusted Codex project in that card's `config.toml`. Codex matches trust on the exact path, and runs an untrusted project read-only whatever the approval and sandbox options say, so without it an unattended Codex card in protocol mode cannot write its clone.

## [2.2.0] — 2026-11-09

### Added

- `service_coding_worker`: `worker_codex_approval_policy` and `worker_codex_sandbox_mode` set Codex's approval policy and sandbox in the base `config.toml` (defaults unchanged: `on-request`, `workspace-write`), so an unattended card can run with `never` instead of stopping on a prompt nobody answers.
- `service_coding_worker`: `worker_codex_reasoning_effort` (empty leaves the model's default) and the gateway provider's `stream_idle_timeout_ms`, `stream_max_retries` and `request_max_retries`, so a long agent turn behind a proxy is not cut off early.

## [2.1.3] — 2026-11-08

### Fixed

- `service_coding_worker`'s live protocol-mode suite builds the session daemon's configuration for the owner-namespace repository model and seeds a local repository cache, so it runs instead of being refused when the pinned acpx is installed.

## [2.1.2] — 2026-11-08

### Added

- Card tokens can opt in to actions read via coder_token_broker_actions_read.

### Security

- The session daemon no longer runs git against a card's clone after the card starts. It reads the branch head as plain data, so repository configuration written inside a card cannot execute on the host.
- In container mode nothing the session daemon runs after a card starts uses a card-controlled directory (the clone, the card home or its data) as a working directory or repository: the tmux client starts in a supervisor-owned directory and every command for the card runs inside its container; a fallback directory removal runs in a throwaway container.

## [2.1.1] — 2026-11-08

### Fixed

- `service_coding_worker`'s session-daemon suite passes when run from the installed collection: the check that the molecule scenario declares the exclude list skips when `molecule/` is not present (the built collection does not ship it), instead of failing with a missing file.

## [2.1.0] — 2026-11-08

### Added

- `service_coding_worker` entry point `token_broker`: a small HTTP service, run on a host other than the worker, that holds a GitHub App private key and mints a one-hour installation token scoped to ONE repository (`contents: write`, `pull_requests: write`) for each card. It refuses repositories outside the configured owner or on the exclude list, refuses a token GitHub returns with broader permissions or repositories than asked for, and logs every mint with its card and repository (never the token).
- `worker_token_broker_url` / `worker_token_broker_bearer`: with a broker configured, sessiond mints a token per card for that card's repository, writes it to the card container's gh configuration (0600), refreshes it before it expires, and uses the same per-repository tokens for its own GitHub calls. No `GH_TOKEN` is written to the agent environment or forwarded into a container.

### Changed

- Repositories are an owner namespace (`worker_repo_owner`) with a required explicit exclude list (`worker_repos_exclude`) and per-repository base branch overrides (`worker_repo_base_branches`); sessiond clones a repository on demand the first time a card names it and fetches it on every later card, so each card branches from the current remote base. Names outside the owner (including near-miss owners), path-like names and excluded names are refused.
- `worker_github_token` is optional: it is the legacy credential, used only when no broker is configured.

### Removed

- **Breaking:** `worker_repos` and the converge-time clone of each listed repository. Set `worker_repo_owner` and `worker_repos_exclude` (and, where needed, `worker_repo_base_branches`) instead.

### Security

- Every agent start installs the managed Claude policy; containers refuse to start when it is missing. Card branches must stay in their own namespace and cannot be base branches. The broker validates repository identities independently and verifies upstream identity.
- With a broker, a card can push only to its own repository, for at most an hour, and the App private key is never on the worker host. The worker's broker bearer can still request a token for any repository in the namespace, so it is the worker's credential: keep it 0600 and watch the broker's mint log. Shared caches now live under work_root/repos; old caches are no longer used. Tokens include checks and statuses read, and refresh independently of PR polling. PR feedback is limited to the card branch commit in the same repository.

## [2.0.1] — 2026-11-05

### Fixed

- `service_model_explorer` deploys the image it is given. In 2.0.0 the compose project's source directory was passed to `richard_lynch.common.deployment_config` as a role_path expression, which Ansible evaluates inside the included role, so it named that role's directory: nothing was rendered, compose saw no change, and the previous container kept running. The path is now resolved in the role's own context (`tasks/_compose.yml`), and molecule runs that entrypoint for real and requires the rendered compose file to carry the caller's digest.
- `service_model_explorer` removes the files that versions before 2.0.0 installed, and only after every read-back has passed, so a failed converge never strips a container that is still serving from them. A host converged with 2.0.0 is repaired by running 2.0.1; no manual cleanup is needed.

## [2.0.0] — 2026-11-05

### Added

- `service_quickr`: deploys the quickR habit tracker (backend, web origin, Postgres) with Docker Compose from its public images on ghcr.io, pinned by tag AND digest (`name:<tag>@sha256:<digest>`, both images from the same build), with optional APNs push and a nightly pg_dump timer whose result is exported as textfile metrics.

### Changed

- BREAKING: `service_model_explorer` deploys the model-explorer container image (`ghcr.io/richard-lynch/model-explorer`, source at Richard-Lynch/model-explorer) by DIGEST: `model_explorer_image` is now required, must be `name@sha256:<64 hex>`, and has no default. The role no longer ships the app's source or copies a built bundle, so nothing is built and no node toolchain is needed. The catalogue snapshot is mounted as a read-only directory at `/srv/catalogue`, the container runs with a read-only root filesystem, and the read-back requires the image's own healthcheck to report healthy on the pinned digest. `model_explorer_dist_dir` is removed. On upgrade the role removes the `site/` and `nginx.conf` that earlier versions installed.
- Migrating from 1.x: set `model_explorer_image` in inventory to a released image DIGEST (`ghcr.io/richard-lynch/model-explorer@sha256:...`, from the model-explorer release's notes or its `image-digest.txt`), and delete `model_explorer_dist_dir` (and any bundle build step) from the caller. Nothing else changes for a caller; the role removes the files earlier versions installed on the host.
- The CI, release and disclose callers use ansible-devkit `v0.4.1`.

### Fixed

- `service_hosting` and `jellyfin_transcode_reaper` run to the end under `--check` on a correct host. Their read-backs (resolver nameservers, entrypoint probes, socket-proxy and cross-tier refusals, firewall rules, registry manifests, the reaper's state, the transcode timer and its log) were skipped in check mode, so the gates after them read nothing and failed. They now run under `--check` as well. The hosting reaper's metrics-freshness check is skipped under `--check`, because the run that refreshes the metrics is a write.
- The model explorer's healthcheck probes `127.0.0.1`, not `localhost`, so it cannot fail against a working server when `localhost` resolves to IPv6 first.

## [1.1.1] — 2026-11-04

### Added

- CI: the agent-tree check covers the AI-stack roles (tree roots declared)

## [1.1.0] — 2026-11-04

### Added

- Role `service_hermes`: Nous Research's Hermes Agent (gateway and dashboard in one supervised container) as a Docker Compose stack, routed through an OpenAI-compatible gateway: an owned-leaf merge of the agent's config.yaml (the caller owns named keys, the agent keeps the rest), a managed-policy scope with a pre-tool-call policy hook, an audit hook and a send gate, pinned images, seeded cron jobs and webhook routes, a dashboard theme, a health textfile exporter, Kanban notifications, and an optional settings-service sidecar that runs the caller's own settings application.
- Roles `config_hermes_profile` (one named agent profile: config leaves, environment and a SOUL, with read-backs), `config_hermes_learning` (a ledger, a nightly probe set and a weekly memory consolidation proposal as systemd timers, and an optional pinned memory provider), `config_agent_state` (age-encrypted backups with a retention ring, a masked git mirror a secret scan can block, a restore with read-backs and a restore drill) and `config_mcp_servers` (a reviewed MCP catalogue and per-client enablement rendered as one document).
- Role `service_litellm`: a LiteLLM gateway with PostgreSQL, optional Redis and an Open WebUI front end as one Compose stack; provider keys rendered no_log at 0600; Open WebUI connections and task model reconciled through its API.
- Role `service_coding_worker`: a coding-agent worker on a VM: one git worktree and one sysbox dev container per task card, Claude Code or Codex inside it routed through a LiteLLM gateway, supervised by a session daemon, with a ttyd view and an outbound firewall for the cards.
- Roles `service_code_reader` (hands one-time verification codes from a dedicated mailbox to a browser filler exactly once, so the model never sees them) and `service_model_explorer` (a static, read-only model-catalogue explorer behind a pinned nginx; the caller supplies the catalogue snapshot).
- Filters `hermes_*` and `mcp_catalogue_document` for the roles above, each with ansible-doc documentation and unit tests.
- Every installation-specific value is an option the caller sets: docker networks, gateway provider names, model aliases, theme and skills paths, image names, address pools, the settings application's source and the model catalogue snapshot.

## [1.0.0] — 2026-11-03

### Added

- Role `service_postgres`: PostgreSQL with a Prometheus postgres_exporter (published on loopback by default) and optional pgAdmin as a Compose project; credential env files rendered no_log at 0600; per-service databases and owner roles created idempotently; a verify entrypoint that installs the client library and queries the server.
- Role `service_hosting` with filters `hosting_*` and lookup `hosting_definition`: a two-tier (DEV/PROD) Docker Compose hosting platform behind Traefik and a Docker socket proxy. App definitions are read as inert data and judged by an allowlist gate before anything is written; PROD deploys only a definition merged on a named git ref; per-app egress exceptions are pinned to one container's address; expired DEV apps are reaped on a timer.
- Roles `stack_arr_service` and `stack_arr_jellystat`: one Compose file per arr-style media service (optional exportarr sidecar, published on loopback by default) and for Jellystat with its own database; compose layer only, never the services' own config volumes, never a restart.
- Roles `jellyfin_transcode_config` (hardware-transcode settings in encoding.xml, diff first, backed-up write) and `jellyfin_transcode_reaper` (a systemd timer that removes orphaned transcode segments).
- Roles `slack_channels` (module `slack_channels`: reconcile declared public channels, guides, bookmarks and membership, with a read-back) and `slack_message` (a bot message or file to a DM or channel, with a read-back).
- Every installation-specific value is an option the caller sets: hostnames, paths of reviewed definitions, credentials, networks and bind addresses.
