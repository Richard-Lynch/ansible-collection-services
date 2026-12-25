# SPDX-License-Identifier: GPL-3.0-or-later
"""Two writers of managed/config.yaml, one at a time: the role's gates, its write, and its handover.

Each case runs the role's own task files in a real ansible-playbook on a scratch directory. The case
that matters most is a run that passed its gates and then paused while the other writer's file was
put in place: a callback plugin changes the file at the moment a named task starts, so the role
needs no test hook. Needs ansible-core, this collection and its dependencies; no docker daemon.
Run: roles/service_hermes/tests/boot/run.sh
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROLE = Path(__file__).resolve().parents[2]
COLLECTION = ROLE.parents[1]
sys.path.insert(0, str(ROLE / "scripts"))
import policy_preflight  # noqa: E402

# Written out, not taken from the role: it is another tool's format.
MARK = "# locked layer; do not edit; sha256 of everything below this line: "
RENDER = "Render the managed config.yaml (root-owned on the guest, 0644)"

PLUGIN = """
import os, shutil
from ansible.plugins.callback import CallbackBase

class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "meanwhile"

    def v2_playbook_on_task_start(self, task, is_conditional):
        if task.name == os.environ["MEANWHILE_TASK"]:
            new, target = os.environ["MEANWHILE_FILE"], os.environ["MEANWHILE_TARGET"]
            if new:
                shutil.copy(new, target)
                os.chmod(target, int(os.environ["MEANWHILE_MODE"], 8))
            else:
                os.remove(target)
            print("MEANWHILE: done")
"""

PLAY = """
- hosts: localhost
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: service_hermes
        tasks_from: "{{ item }}"
        public: true
      loop: "{{ entrypoints }}"
"""

APPROVALS = {"key": "approvals.mode", "value": "smart", "tier": "C"}
HOOKS = {"key": "hooks_auto_accept", "value": True, "tier": "C"}
PRUNE = {"key": "sessions.auto_prune", "value": True, "tier": "B"}
SKILLS = {"key": "skills.dirs", "value": ["/x"], "tier": "C", "layer": "user"}
PLUGINS = {"key": "plugins.check_hours", "value": 24, "tier": "C"}
OWNED = [APPROVALS, HOOKS, PRUNE, SKILLS]


def published(doc: dict) -> str:
    body = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    return MARK + hashlib.sha256(body.encode()).hexdigest() + "\n" + body


OURS = "approvals: {mode: manual}\nhooks_auto_accept: true\n"  # as an earlier converge left it
THEIRS = published({"approvals": {"mode": "smart"}, "hooks_auto_accept": True})


class Handover(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.dir = self.tmp / "hermes"
        for name in ("managed", "policy", "data"):
            (self.dir / name).mkdir(parents=True)
        self.file = self.dir / "managed/config.yaml"
        self.hash = self.dir / "policy/managed.sha256"
        # The collection under its own name, wherever this checkout is.
        namespace = self.tmp / "ac/ansible_collections/richard_lynch"
        namespace.mkdir(parents=True)
        (namespace / "services").symlink_to(COLLECTION)
        (self.tmp / "callbacks").mkdir()
        (self.tmp / "callbacks/meanwhile.py").write_text(PLUGIN)
        (self.tmp / "play.yml").write_text(PLAY)

    def install(self, text: str) -> None:
        self.file.write_text(text)
        self.file.chmod(0o644)
        self.hash.write_text(hashlib.sha256(text.encode()).hexdigest() + "  managed/config.yaml\n")

    def tree(self) -> dict:
        return {str(p): p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}

    def run_role(
        self, elsewhere: bool, owned=None, meanwhile: str | None = None, mode=0o644, whole=False
    ):
        """(return code, output). `meanwhile` replaces the managed file right before the task that
        writes it, after every gate; an empty string removes it. `whole` runs the role's main."""
        extra = {
            "entrypoints": (
                ["main"] if whole else ["_resolve_defaults", "_config_merge", "_managed_scope"]
            ),
            "hermes_network": "example",
            "hermes_image_tag": "v1",
            "hermes_image_digest": "sha256:" + "0" * 64,
            "hermes_uid": os.getuid(),
            "hermes_dashboard_enabled": False,
            "hermes_config_dir": str(self.dir),
            "hermes_state_uid": os.getuid(),
            "hermes_state_gid": os.getgid(),
            "hermes_gateway_url": "http://gateway.example.com/v1",
            "hermes_gateway_api_key": "sk-placeholder",
            "hermes_default_model": "example/model",
            "hermes_managed_enforce": True,
            "hermes_managed_published_elsewhere": elsewhere,
            "hermes_config_owned": OWNED if owned is None else owned,
            "hermes__merge_quiesce": False,
            "ansible_python_interpreter": sys.executable,
        }
        env = {
            **os.environ,
            "ANSIBLE_ROLES_PATH": str(ROLE.parent),
            "ANSIBLE_COLLECTIONS_PATH": f"{self.tmp / 'ac'}:{os.environ['ANSIBLE_COLLECTIONS_PATH']}",
            "ANSIBLE_LOCAL_TEMP": str(self.tmp / "local"),
            "ANSIBLE_REMOTE_TEMP": str(self.tmp / "remote"),
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_FORCE_COLOR": "0",
        }
        if meanwhile is not None:
            (self.tmp / "new").write_text(meanwhile)
            env.update(
                ANSIBLE_CALLBACK_PLUGINS=str(self.tmp / "callbacks"),
                ANSIBLE_CALLBACKS_ENABLED="meanwhile",
                MEANWHILE_TASK=RENDER,
                MEANWHILE_FILE=str(self.tmp / "new") if meanwhile else "",
                MEANWHILE_MODE=oct(mode),
                MEANWHILE_TARGET=str(self.file),
            )
        r = subprocess.run(
            [sys.executable, "-m", "ansible.cli.playbook", "-i", "localhost,", "-c", "local",
             "-e", json.dumps(extra), str(self.tmp / "play.yml")],
            env=env, cwd=self.tmp, capture_output=True, text=True, check=False,
        )  # fmt: skip
        out = r.stdout + r.stderr
        if meanwhile is not None:
            self.assertIn("MEANWHILE: done", out)
        return r.returncode, out

    def accepted(self, *args, **kwargs) -> str:
        rc, out = self.run_role(*args, **kwargs)
        self.assertEqual(rc, 0, out[-3000:])
        return out

    def refused(self, why: str, *args, **kwargs) -> None:
        """The run fails for that reason, and no file is new, gone or different."""
        before = self.tree()
        rc, out = self.run_role(*args, **kwargs)
        self.assertNotEqual(rc, 0, out[-3000:])
        self.assertIn(why, " ".join(out.split()))
        self.assertEqual(self.tree(), before)

    def listed(self) -> dict:
        rows = json.loads((self.dir / "policy/owned-keys.json").read_text())["owned"]
        return {r["key"]: r.get("value", "NO VALUE") for r in rows}

    def start_refusals(self) -> list[str]:
        """The names of the start-up checks that would refuse what is installed now."""
        args = ["--managed-dir", str(self.dir / "managed"), "--sha-file", str(self.hash)]
        args += ["--owned", str(self.dir / "policy/owned-keys.json")]
        script = str(ROLE / "scripts/policy_preflight.py")
        env = {k: v for k, v in os.environ.items() if k not in policy_preflight._KEYS}
        r = subprocess.run(
            [sys.executable, script, *args, "--expect-uid", str(os.getuid())],
            env=env, capture_output=True, text=True, check=False,
        )  # fmt: skip
        self.assertIn("preflight: ", r.stdout, r.stderr)
        return [line for line in r.stdout.splitlines() if line.startswith("FAIL")]

    # ---- the role writes the file (the default) ---------------------------------------------

    def test_off_writes_the_file_its_hash_and_the_listed_values(self):
        self.install(OURS)
        self.accepted(False)
        self.assertIn("mode: smart", self.file.read_text())
        self.assertEqual(
            self.hash.read_text().split()[0], hashlib.sha256(self.file.read_bytes()).hexdigest()
        )
        self.assertEqual(self.listed()["approvals.mode"], "smart")
        self.assertEqual(self.start_refusals(), [])

    def test_off_refuses_a_file_published_elsewhere(self):
        self.install(THEIRS)
        self.refused("was published elsewhere", False)

    def test_the_whole_role_refuses_either_mismatch_before_its_first_write(self):
        self.install(THEIRS)
        self.refused("was published elsewhere", False, whole=True)
        self.install(OURS)
        self.refused("was not published elsewhere", True, whole=True)

    def test_off_and_no_file_yet(self):
        self.accepted(False)
        self.assertEqual(self.start_refusals(), [])

    def test_off_still_refuses_a_managed_leaf_that_is_read_raw(self):
        self.install(OURS)
        self.refused("is read RAW", False, [*OWNED, PLUGINS])

    # ---- a run that paused after its gates ----------------------------------------------------

    def test_paused_while_the_other_file_is_put_in_place(self):
        self.install(OURS)
        rc, out = self.run_role(False, meanwhile=THEIRS)
        self.assertNotEqual(rc, 0, out[-3000:])
        self.assertIn("managed/config.yaml was published elsewhere", out)
        self.assertEqual(self.file.read_text(), THEIRS)
        self.assertEqual(self.start_refusals(), [])

    def test_paused_while_an_unreadable_file_is_put_in_place(self):
        if os.getuid() == 0:
            self.skipTest("CANNOT TELL: root reads every file")
        self.install(OURS)
        rc, out = self.run_role(False, meanwhile=OURS, mode=0o200)
        self.assertNotEqual(rc, 0, out[-3000:])
        self.assertIn("failed to validate", out)
        self.file.chmod(0o600)
        self.assertEqual(self.file.read_text(), OURS)

    def test_near_miss_paused_while_the_file_changes_but_stays_the_roles(self):
        for meanwhile in ("approvals: {mode: off}\n# locked layer; not a checksum line\n", ""):
            self.install(OURS)
            self.accepted(False, meanwhile=meanwhile)
            self.assertIn("mode: smart", self.file.read_text())

    def test_the_role_gates_before_it_writes_or_stops_anything(self):
        gates = {"_resolve_defaults", "_argspec_guards", "_pin_gate", "_dashboard_gates"}
        for task in yaml.safe_load((ROLE / "tasks/main.yml").read_text()):
            included = task.get("ansible.builtin.include_tasks", "").removesuffix(".yml")
            if included == "_owned_leaves":
                return
            pure = {"ansible.builtin.assert", "ansible.builtin.set_fact"} & set(task)
            self.assertTrue(pure or included in gates, task["name"])
        self.fail("main.yml does not include _owned_leaves.yml")

    # ---- the file is published elsewhere --------------------------------------------------------

    def test_on_leaves_the_file_lets_go_of_the_hash_and_lists_names(self):
        self.install(THEIRS)
        self.accepted(True)
        self.assertEqual(self.file.read_text(), THEIRS)
        self.assertFalse(self.hash.exists())
        want = {"approvals.mode": "NO VALUE", "hooks_auto_accept": "NO VALUE"}
        want.update({"sessions.auto_prune": True, "skills.dirs": ["/x"]})
        got = self.listed()
        self.assertEqual({k: got[k] for k in want}, want)
        self.assertEqual(self.start_refusals(), [])
        self.assertRegex(self.accepted(True), r"changed=0 ")

    def test_on_refuses_a_file_the_role_wrote(self):
        self.install(OURS)
        self.refused("was not published elsewhere", True)

    def test_on_refuses_a_name_the_file_does_not_have(self):
        self.install(THEIRS)
        cron = {"key": "approvals.cron_mode", "value": "deny", "tier": "C"}
        self.refused("Not in the file: ['approvals.cron_mode']", True, [*OWNED, cron])

    def test_on_refuses_an_empty_list_and_a_secret(self):
        self.install(THEIRS)
        self.refused("must be at least one", True, [PRUNE, SKILLS])
        self.refused("none may be a secret", True, [APPROVALS, {**HOOKS, "secret": True}])

    def test_on_lists_a_managed_leaf_the_role_itself_would_not_pin(self):
        self.install(published({"approvals": {"mode": "smart"}, "plugins": {"check_hours": 24}}))
        self.accepted(True, [APPROVALS, PLUGINS])
        self.assertEqual(self.listed()["plugins.check_hours"], "NO VALUE")
        self.assertEqual(self.start_refusals(), [])

    def test_on_and_no_file_yet_leaves_a_start_that_is_refused(self):
        self.accepted(True)
        self.assertFalse(self.file.exists())
        self.assertIn("FAIL exists", " ".join(self.start_refusals()))


if __name__ == "__main__":
    unittest.main()
