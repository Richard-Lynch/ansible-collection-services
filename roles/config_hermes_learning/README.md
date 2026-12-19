# config_hermes_learning

A learning loop for a [Hermes](https://github.com/NousResearch/hermes-agent)
agent: a ledger of what the agent learned, a fixed probe set that says whether
it got better or only changed, a weekly memory consolidation that can never lose
more than a cap, a Slack reminder for anything waiting for approval, and the
pinned install of a catalog memory provider.

It is a `config_*` role: it configures one concern (learning) on a host that
runs Hermes in Docker; `service_hermes` deploys the agent. Every
installation-specific value (paths, the gateway, the model aliases, the probe
set) is an option the caller sets; nothing here names a host.

## How it reads the agent

Everything runs as **root on the host** from three systemd timers, but every
read of the agent's state is done by the **agent's own interpreter inside its
container**: each `files/inner_*.py` is piped to
`docker exec -i -u <agent uid> -w /opt/hermes hermes /opt/hermes/.venv/bin/python -`.
So the host never holds a credential: the API key, the gateway key and the Slack
token are read from the container's environment by name (`config.json` carries
env-var NAMES only), and anything staged is owned by the agent exactly as its
own writes are.

### What root writes, and where

Root's own state (the weekly ledger, probe history, ping de-duplication) lives
in `state_dir` (`/var/lib/hermes-learning`, 0700) and the metrics in the
textfile directory: both root-owned. The **mirror copies**
(`<state root>/learning/{ledger,probes,consolidation,auto_apply}/`) are the only writes
into the agent's tree, and that tree is writable by the agent, so a symlink it
plants there must never redirect a root write. So `agent_write` forks a child
that drops to the agent's uid/gid (`setgroups([])`, `setresgid`, `setresuid`)
before writing, and the write itself walks the path from an anchor fd with
`O_NOFOLLOW` at every component, requires each directory to be owned by the
writer, and renames a fresh `O_EXCL|O_NOFOLLOW` file over the name (a rename
replaces a link, it never writes through one); the walk, the rename and the uid
drop are `files/confined_io.py` (installed beside the script). The role creates
those directories as the agent's with `follow: false`, after a stat-and-assert
that none is a link or owned by anyone but root or the agent. Root reads nothing
from the agent's tree: every read is the inner scripts, as the agent.

| job           | timer     | what it does                                                                                                                                                                                                                                                                                                                                                   | writes                                                                                       |
| ------------- | --------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| `hourly`      | hourly    | pending approvals (`pending/{memory,skills}/*.json`) with ages; skill events from `skills/.curator_ledger.jsonl`; approved/rejected **inferred** for writes that vanished (Hermes keeps no record of which); the weak-model guard (assistant "I saved that" with no `memory`/`fact_store`/`skill_manage` call in the session); the **24 h Slack ping**; first, when enabled, the memory auto-apply (below) | `hermes_learning.prom`, root-only state (and `auto_apply.jsonl`), `learning/ledger/<week>.json` (counts and ids only), `learning/auto_apply/<ts>.json` |
| `probes`      | 03:30     | the fixed probe set through `/v1/runs` on `hermes_learning_probe_model`; judged on the host, so an expected answer never enters the container; a probe that passed last run and fails now is posted to Slack with what is pending                                                                                                                              | `hermes_probe.prom`, probe history, `learning/probes/latest.json`                            |
| `consolidate` | Sun 04:00 | one `hermes_learning_consolidate_model` request proposes a `MEMORY.md` rewrite in which every new entry cites the prior entries it carries; **refused when more than `hermes_learning_consolidate_max_loss` (25 %) of prior entries are uncited**; otherwise staged as ONE pending memory batch that `/memory approve <id>` replays through Hermes's own store, or (`hermes_learning_consolidate_mode: apply`) that batch applied at once through the same store | a pending record or the applied `MEMORY.md`, `learning/consolidation/<ts>.{json,proposed.md}` |

`hermes_learning.py recall <phase>` (a cold recall test against a scratch store)
and `init-store` are driven by the caller's plays, not timers.

### Memory writes the agent applies itself

Two options let a caller take the human out of the agent's own memory upkeep;
both are off by default, and neither touches skills.

- `hermes_learning_consolidate_mode: apply`: the weekly proposal, once inside
  the loss cap, is applied at once instead of staged. The batch is the same one
  stage writes (every removal pinned to its entry by `matched_entry`), replayed
  by `tools.memory_tool.apply_memory_pending` on a fresh `load_on_disk_store()`,
  the calls a `/memory approve` makes. A `MEMORY.md` that changed since the
  proposal, or a batch the store refuses, fails the run (exit 1) and writes
  `learning/consolidation/<ts>.refused.json`; nothing is applied.
- `hermes_learning_auto_apply_origins`: at the start of each `hourly` run,
  `inner_apply.py` replays every pending MEMORY record whose `origin` is in the
  list, oldest first, through the same call, and removes the record only when
  the store applied it. Only `background_review` (the agent's own review fork:
  Hermes stages its unattended removals and replacements whatever its
  `memory.write_approval` says) and `consolidation` (this role's job) are
  accepted; an unknown origin refuses the whole run, so a typo applies nothing.
  A record the store refuses as stale can never apply, so it is discarded through
  the call `/memory reject <id>` makes (`approval.write_approval.discard_pending`)
  and counted in `hermes_learning_auto_apply_rejected_stale{code=...}`, not as
  failing. Stale is one of two codes, and both of the store's signals must agree:
  `stale_entry` (its closed failure class `tools.memory_tool.FAILURE_CLASS` is
  `stale_entry` and its message says the entry changed since it was staged) or
  `unpinned` (a destructive op with no `matched_entry`, no failure class set, and
  the "predates entry pinning" message). Any other refusal (no match, ambiguous,
  over budget, a target error, an exception, a store without `FAILURE_CLASS`)
  stays pending and is counted in `hermes_learning_auto_apply_failing`, and so
  does a `stale_entry` refusal when the target file is missing or empty (a wrong
  home would otherwise make every pin look stale). A stale batch is discarded
  whole, its `add` ops with it, exactly as `/memory reject` drops it. A run that cannot complete
  (an unknown origin, a crash, a timeout) writes `hermes_learning_auto_apply_ok 0`
  and fails the `hourly` unit after the ledger has run; the records it applied
  before stopping are still counted, because the inner script reports each one
  as it completes. Each run is appended to the
  root-only `state_dir/auto_apply.jsonl` (ids, origins and the store's refusal
  reasons) and, when anything was applied or refused, to
  `learning/auto_apply/<ts>.json` (ids, origins and stale codes only), and the
  week's ledger counts `memory_auto_applied` and `memory_auto_rejected_stale`
  (never as an inferred human approval or rejection).

Trust: a record's `origin` is written by the agent, in a directory the agent can
write, so the origin filter separates Hermes's own flows, not the agent from
itself. That grants nothing new: the agent can already write `MEMORY.md`
through its memory tool, and every replay still goes through the store's own
checks. In apply mode the consolidation still writes the proposed `MEMORY.md`
to `learning/consolidation/<ts>.proposed.md` in the mirror, as stage mode does;
the store's refusal reasons go only to the root-only `state_dir`
(`auto_apply.jsonl`, `consolidate_refusals.jsonl`).

A run that cannot read the agent (container down, wrong home, docker missing)
writes `hermes_learning_read_ok 0` / `hermes_probe_read_ok 0` and exits
non-zero. It never writes zeros that read as "nothing pending".

### Probe sessions are hidden

The probes measure the profile the owner talks to, so they run there, and every
run is a session in that profile. Each probe runs in a session the runner
creates first (`POST /api/sessions`, id `probe-<run tag>-<probe id>`) and marks
hidden (`PATCH /api/sessions/<id> {"hidden": true}`). The agent's session
listings leave hidden sessions out by default, so a night of probes adds nothing
to the owner's session list, while each transcript stays readable by its id.
After the run the flag is set again and read back, and
`hermes_probe_sessions{state="hidden|visible|unknown"}` counts the result. A
probe whose session could not be created or hidden still runs and is judged:
the measurement comes first, and `visible` or `unknown` above 0 says the list
was not kept clean. The probes still write to the profile's memory the way any
API conversation does; the agent's `/v1/runs` API has no option to run a turn
without its memory provider.

## The memory provider

With `hermes_learning_memory_plugin` set, `_memory_provider.yml` installs that
catalog plugin at an exact commit (`--ref`), writes its `plugins.<section>.*`
settings with the agent's own `hermes config set` (only when the read-back
differs), restarts the stack through compose once when either changed, requires
`hermes memory status` to name it, and opens the live store once so its database
exists before `config_agent_state` is told to back it up. Activation itself
(`memory.provider`) is a `hermes_config_owned` leaf, owned by `service_hermes`.

## Entrypoints and options

One entrypoint, `main`. Options are in `meta/argument_specs.yml`. Required: the
host path of the agent's state directory, the textfile directory, the probe set,
the gateway URL and key env-var name for consolidation, and the two model names.

```yaml
- name: Install the learning loop
  hosts: agent_hosts
  become: true
  tasks:
    - ansible.builtin.include_role:
        name: richard_lynch.services.config_hermes_learning
      vars:
        hermes_learning_host_home: /srv/hermes/data
        hermes_learning_textfile_dir: /var/lib/node_exporter/textfile_collector
        hermes_learning_consolidate_gateway_url: http://gateway.example.com:4000/v1
        hermes_learning_consolidate_key_env: GATEWAY_API_KEY
        hermes_learning_probe_model: example-cheap
        hermes_learning_consolidate_model: example-aux
        hermes_learning_probes:
          - id: p-arith
            prompt: "What is 17 multiplied by 23? Reply with the number only."
            expect: { regex: ['\b391\b'] }
```

## What it does not do

- It never writes a skill, and it writes `MEMORY.md` only through Hermes's own
  memory store and only when the caller opts in (see "Memory writes the agent
  applies itself"); by default consolidation only stages a pending batch.
- It does not deploy or configure the agent itself (`service_hermes` does), and
  it does not back up the agent's state (`config_agent_state` does; add
  `learning/` to its mirror paths to have the ledger and probe summaries
  committed).
- It does not alert: it writes metrics for the caller's alert rules.

## Tests

- `tests/test_hermes_learning.py` (stdlib): the loss cap at and over 25 %, the
  24 h ping and its repeat window, probe judging, recall@5, approval inference,
  the cannot-tell paths, and the inner scripts run for real against a fixture
  home and a fake `/v1/runs` (a broken skill lowers the pass rate). The
  unattended paths run against a stand-in for Hermes's `approval` and
  `tools.memory_tool` modules: only the named origins are applied, a foreign
  origin and a skill record are left, a stale record (`stale_entry`, `unpinned`)
  is discarded and counted only when the store's class and message agree, any
  other refused record stays pending, an unknown
  origin applies nothing, and consolidation in apply mode still refuses over the
  cap and fails when the store refuses.
- `tests/test_confinement.py` (stdlib): a symlinked `learning/`,
  `learning/ledger`, `probes` or `consolidation` directory, or a symlinked file
  name, must change nothing outside the tree (hourly and consolidate end to end
  too); `..`/absolute paths and a foreign-owned directory are refused; the
  privilege drop happens before the write and a failed drop writes nothing. Each
  beside a near miss of ordinary files that must still be written.
- `molecule/default`: installs in `exec_mode: local` against a fixture home; the
  read-back must report the staged write as pending and over 24 h old; second
  converge `changed=0`; a converge over a planted `learning/ledger` link must
  stop at the HARD GATE with the outside directory unchanged.
