# SPDX-License-Identifier: GPL-3.0-or-later
"""`backup --bot-records`: which bots' databases are taken without being declared, and what refuses.

Stdlib-only: `age` and `zstd` are replaced by a copy, so an archive here is a plain tar that can be
read back (the molecule scenario uses the real ones).
Run: python3 roles/config_agent_state/tests/test_bot_records.py
"""

# suite-requires-python: 3.12 -- agent_state.py refuses older interpreters (tarfile extraction filters)

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(
    os.environ.get("AGENT_STATE_SRC")  # mutation proofs point this at a deliberately broken copy
    or Path(__file__).resolve().parents[1] / "files" / "agent_state.py"
)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "files"))
spec = importlib.util.spec_from_file_location("agent_state", SRC)
S = importlib.util.module_from_spec(spec)
spec.loader.exec_module(S)


SECONDS = 3  # how long the two writers of TwoUsers run against each other


def database(path: Path, rows: int = 3) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(rows)])
        c.commit()


def copy_instead(cmd: list[str], **_kw) -> subprocess.CompletedProcess:
    """Stands in for `zstd -o OUT IN`, `age -o OUT IN` and their reverse."""
    shutil.copyfile(cmd[-1], cmd[cmd.index("-o") + 1])
    return subprocess.CompletedProcess(cmd, 0, "", "")


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.t = Path(t.name)
        self.root, self.share = self.t / "state", self.t / "share"
        self.records = self.t / "records"
        self.outside = self.t / "outside"
        for d in (self.root / "profiles", self.share, self.outside):
            d.mkdir(parents=True)
        self.records.mkdir(mode=0o755)
        database(self.root / "state.db")
        for name, value in (
            ("need", lambda binary: binary),
            ("run", copy_instead),
            ("RECORD_OWNER", os.getuid()),  # root on a host; whoever runs the suite here
        ):
            p = mock.patch.object(S, name, value)
            p.start()
            self.addCleanup(p.stop)

    def bot(self, name: str, state: str | None = "made", dbs=("state.db",)) -> Path:
        home = self.root / "profiles" / name
        home.mkdir()
        (home / "SOUL.md").write_text("persona\n")
        for db in dbs:
            database(home / db)
        if state:
            self.record(name, state)
        return home

    def record(self, name: str, state: str = "made") -> Path:
        f = self.records / name
        f.write_text(state + "\n")
        f.chmod(0o600)
        return f

    def main(self, *argv: str) -> tuple[int, str, dict]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = S.main(list(argv))
        return rc, err.getvalue(), json.loads(out.getvalue() or "{}")

    def backup(self, *extra: str, records: bool = True):
        argv = ["backup", "--root", str(self.root), "--target", str(self.share)]
        argv += ["--recipient", "age1x", "--sqlite", "state.db", *extra]
        return self.main(*argv, *(["--bot-records", str(self.records)] if records else []))

    def taken(self, *extra: str) -> dict:
        """The manifest of a backup that must succeed, checked against the archive's members."""
        rc, err, said = self.backup(*extra)
        self.assertEqual((rc, err), (0, ""))
        manifest = json.loads((self.share / (said["archive"] + ".manifest.json")).read_text())
        with tarfile.open(self.share / said["archive"]) as tf:
            files = sorted(m.name for m in tf.getmembers() if m.isfile())
        self.assertEqual(files, [f["path"] for f in manifest["files"]])
        return manifest

    def refused(self, *why: str, extra: tuple[str, ...] = (), records: bool = True) -> None:
        rc, err, _said = self.backup(*extra, records=records)
        self.assertEqual(rc, 2, err)
        for text in why:
            self.assertIn(text, err)
        self.assertEqual(list(self.share.iterdir()), [], "a refused backup left something")


class WhichDatabases(Base):
    def test_every_database_of_a_recorded_bot_is_taken_whatever_it_is_called(self):
        dbs = ("state.db", "cron/deliveries.db", "a/b/c/new.sqlite3", "x.sqlite")
        self.bot("one", dbs=dbs)
        self.bot("two", state="creating")
        want = {"state.db", "profiles/two/state.db"} | {f"profiles/one/{d}" for d in dbs}
        manifest = self.taken()
        self.assertEqual(set(manifest["sqlite"]), want)
        self.assertEqual(manifest["sqlite"]["profiles/one/x.sqlite"]["tables"], {"t": 3})

    def test_rows_that_are_only_in_the_wal_are_taken_and_the_sidecars_are_not(self):
        home = self.bot("one", dbs=())
        live = sqlite3.connect(home / "state.db")
        self.addCleanup(live.close)
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("CREATE TABLE t (id INTEGER)")
        live.execute("INSERT INTO t VALUES (1)")
        live.commit()
        self.assertGreater((home / "state.db-wal").stat().st_size, 0)
        manifest = self.taken()
        self.assertEqual(manifest["sqlite"]["profiles/one/state.db"]["tables"], {"t": 1})
        self.assertFalse([f for f in manifest["files"] if f["path"].endswith(("-wal", "-shm"))])

    def test_a_bot_in_neither_list_refuses(self):
        self.bot("one")
        self.bot("stranger", state=None)
        self.refused("profiles/stranger/state.db", "not declared")

    def test_an_undeclared_database_outside_a_recorded_bot_refuses(self):
        self.bot("one")
        for rel in ("other.db", "profiles/other.db", "profiles/one-more/state.db"):
            with self.subTest(rel):
                database(self.root / rel)
                self.refused(rel, "not declared")
                (self.root / rel).unlink()

    def test_a_declared_bot_may_be_recorded_too(self):
        self.bot("one")
        manifest = self.taken("--sqlite", "profiles/one/state.db")
        self.assertEqual(set(manifest["sqlite"]), {"state.db", "profiles/one/state.db"})

    def test_the_excludes_still_apply(self):
        self.bot("one", dbs=("state.db", "caches/junk.db"))
        self.assertNotIn(
            "profiles/one/caches/junk.db", self.taken("--exclude", "caches/")["sqlite"]
        )

    def test_a_bot_that_an_exclude_would_leave_out_refuses(self):
        self.bot("logs")
        self.refused("profiles/logs", "--exclude", extra=("--exclude", "logs/"))

    def test_a_broken_database_of_a_recorded_bot_refuses(self):
        (self.bot("one") / "bad.db").write_text("not a database, " * 100)
        self.refused("profiles/one/bad.db")


class WhichRecords(Base):
    def test_no_records_directory_means_no_such_bots(self):
        self.records.rmdir()
        self.assertEqual(set(self.taken()["sqlite"]), {"state.db"})
        self.bot("one", state=None)
        self.share = self.t / "share2"
        self.share.mkdir()
        self.refused("profiles/one/state.db", "not declared")

    def test_an_empty_directory_and_no_option_mean_none_either(self):
        self.assertEqual(set(self.taken()["sqlite"]), {"state.db"})
        self.bot("one")
        self.share = self.t / "share2"
        self.share.mkdir()
        self.refused("profiles/one/state.db", "not declared", records=False)

    def test_a_directory_others_could_have_written_refuses(self):
        self.bot("one")
        for mode in (0o775, 0o757):
            with self.subTest(oct(mode)):
                self.records.chmod(mode)
                self.refused(str(self.records), "writable")
        self.records.chmod(0o755)
        self.taken()

    def test_a_linked_directory_refuses_even_when_its_target_is_missing(self):
        self.bot("one")
        real = self.records.rename(self.t / "real")
        for target in (real, self.t / "nowhere"):
            with self.subTest(target.name):
                self.records.symlink_to(target)
                self.refused(str(self.records))
                self.records.unlink()

    def test_another_owner_refuses(self):
        self.bot("one")
        with mock.patch.object(S, "RECORD_OWNER", os.getuid() + 1):
            self.refused(f"anchor '{self.records}' is owned by")
        # ... and so does a file, when the directory is right.
        real = S.confined_io.open_file

        def file_of_another(anchor, rel, *a, **kw):
            if "file_owners" in kw:
                self.assertEqual(kw["file_owners"], [os.getuid()])
                kw["file_owners"] = [os.getuid() + 1]
            return real(anchor, rel, *a, **kw)

        with mock.patch.object(S.confined_io, "open_file", file_of_another):
            self.refused(f"{self.records}/one", "owned by")

    def test_the_owner_asked_for_is_root(self):
        fresh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fresh)
        self.assertEqual(fresh.RECORD_OWNER, 0)

    def test_a_file_others_could_have_written_refuses(self):
        self.bot("one")
        for mode in (0o620, 0o602):
            with self.subTest(oct(mode)):
                (self.records / "one").chmod(mode)
                self.refused(f"{self.records}/one", "writable")

    def test_a_linked_file_or_no_file_at_all_refuses(self):
        self.bot("one")
        real = (self.records / "one").rename(self.t / "one")
        (self.records / "one").symlink_to(real)
        self.refused(f"{self.records}/one", "symlink")
        (self.records / "one").unlink()
        (self.records / "one").mkdir()
        self.refused(f"{self.records}/one", "not a regular file")

    def test_a_name_no_bot_can_have_refuses(self):
        self.bot("one")
        for name in ("Two", ".one.123", "-one", "a b", "x" * 65, "one\n"):
            with self.subTest(name):
                f = self.record(name)
                self.refused("not a bot's name")
                f.unlink()
        self.taken()

    def test_a_record_that_says_something_else_refuses(self):
        self.bot("one")
        for text in ("", "gone", "made creating"):
            with self.subTest(text):
                self.record("one", text)
                self.refused(f"{self.records}/one", "holds neither")


class WhereTheBotsAre(Base):
    def test_a_bots_directory_outside_the_root_refuses_before_there_is_any_record(self):
        for bad in ("/profiles", "../profiles", "a/../../b", "", "."):
            with self.subTest(bad):
                self.refused("must be relative", extra=("--bots-dir", bad))
        self.taken("--bots-dir", "profiles/")


class BotsThatComeAndGo(Base):
    def during(self, what) -> None:
        """Run `what` once, after the databases are taken and before the tree is walked."""
        real, done = os.walk, []

        def walk(top, *a, **kw):
            if Path(top) == self.root and not done:
                done.append(what())
            return real(top, *a, **kw)

        p = mock.patch.object(S.os, "walk", walk)
        p.start()
        self.addCleanup(p.stop)

    def after(self, what) -> None:
        """Run `what` once, after the walk (when the first taken database is archived)."""
        real, done = S.sha256_file, []

        def sha(path):
            if path.name == "state.db" and not done:
                done.append(what())
            return real(path)

        p = mock.patch.object(S, "sha256_file", sha)
        p.start()
        self.addCleanup(p.stop)

    def test_made_and_gone_refuses(self):
        self.record("one")
        self.refused("profiles/one is gone", f"{self.records}/one")

    def test_no_bots_directory_yet_goes_on_only_while_every_bot_is_creating(self):
        (self.root / "profiles").rmdir()
        self.record("one", "creating")
        self.assertEqual(set(self.taken()["sqlite"]), {"state.db"})
        self.share = self.t / "share2"
        self.share.mkdir()
        self.record("two", "made")
        self.refused("profiles is gone", str(self.records))

    def test_creating_and_not_there_yet_is_no_bot(self):
        self.record("one", "creating")
        self.assertEqual(set(self.taken()["sqlite"]), {"state.db"})

    def test_a_bot_that_appears_before_the_walk_refuses(self):
        self.record("one", "creating")
        self.during(lambda: self.bot("one", state=None))
        self.refused("profiles/one/state.db", "not declared")

    def test_a_bot_that_appears_after_the_walk_refuses(self):
        self.after(lambda: self.bot("one", state="creating"))
        self.refused("created, removed or replaced")

    def test_a_bot_that_goes_before_or_after_the_walk_refuses(self):
        for when in (self.during, self.after):
            with self.subTest(when.__name__):
                home = self.bot("one")
                when(lambda home=home: shutil.rmtree(home))
                self.refused("profiles/one is gone")

    def test_a_bot_removed_with_its_record_refuses(self):
        home = self.bot("one")
        self.after(lambda: (shutil.rmtree(home), (self.records / "one").unlink()))
        self.refused("created, removed or replaced")

    def test_a_bot_replaced_by_another_of_the_same_name_refuses(self):
        home = self.bot("one")
        self.after(lambda: (home.rename(self.t / "old"), self.bot("one")))
        self.refused("created, removed or replaced")

    def test_a_database_made_after_the_look_refuses(self):
        home = self.bot("one")
        self.during(lambda: database(home / "cron" / "deliveries.db"))
        self.refused("profiles/one/cron/deliveries.db", "not declared")

    def test_a_record_that_turns_from_creating_to_made_is_fine(self):
        self.bot("one", state="creating")
        self.after(lambda: self.record("one", "made"))
        self.assertIn("profiles/one/state.db", self.taken()["sqlite"])


class Links(Base):
    def setUp(self):
        super().setUp()
        database(self.outside / "state.db", rows=99)

    def test_a_linked_bot_or_bots_directory_refuses(self):
        home = self.bot("one")
        home.rename(self.t / "moved")
        home.symlink_to(self.t / "moved")
        self.refused("profiles/one", "not a real directory")
        (self.root / "profiles").rename(self.t / "bots")
        (self.root / "profiles").symlink_to(self.t / "bots")
        self.refused("profiles", "symlink")

    def test_a_linked_database_refuses(self):
        (self.bot("one") / "extra.db").symlink_to(self.outside / "state.db")
        self.refused("symlink", "profiles/one/extra.db")
        (self.root / "profiles/one/extra.db").unlink()
        (self.root / "profiles/one/dir.db").symlink_to(self.outside)
        self.refused("symlink", "profiles/one/dir.db")

    def test_a_linked_directory_is_not_followed_and_is_reported(self):
        (self.bot("one") / "cron").symlink_to(self.outside)
        rc, err, said = self.backup()
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(said["skipped_symlinks"], ["profiles/one/cron"])
        self.assertEqual(set(said["sqlite"]), {"state.db", "profiles/one/state.db"})

    def swapped_when_opened(self, what: str, replacement: Path, *, back: bool) -> None:
        """Every path check is over when SQLite opens the name: swap it exactly then. `back` puts
        the real one back at once, so a second look at the PATH would find nothing wrong."""
        real, victim = sqlite3.connect, self.root / what

        def connect(database, *a, **kw):
            if not str(database).startswith(f"file:{self.root}/profiles/one/"):
                return real(database, *a, **kw)
            aside = victim.with_name(victim.name + ".aside")
            victim.rename(aside)
            victim.symlink_to(replacement)
            try:
                return real(database, *a, **kw)
            finally:
                if back:
                    victim.unlink()
                    aside.rename(victim)

        with mock.patch.object(S.sqlite3, "connect", connect):
            # Not put back, a linked database is refused for what it is.
            why = "replaced while" if back or replacement.is_dir() else "not a regular file"
            self.refused("profiles/one/state.db", why)

    def test_a_database_swapped_for_a_link_as_it_is_opened_refuses(self):
        self.bot("one")
        for back in (True, False):
            with self.subTest(back=back):
                self.swapped_when_opened(
                    "profiles/one/state.db", self.outside / "state.db", back=back
                )

    def test_its_directory_swapped_for_a_link_as_it_is_opened_refuses(self):
        self.bot("one")
        for back in (True, False):
            with self.subTest(back=back):
                self.swapped_when_opened("profiles/one", self.outside, back=back)

    def test_a_wal_that_is_not_the_databases_own_refuses(self):
        # The database is right and is proven; its directory is swapped before the first read, so
        # the -wal SQLite opens then is another database's.
        home, real, looks = self.bot("one"), S.open_files, []

        def open_files():
            held = real()
            looks.append(1)
            if len(looks) == 5:  # 1, 2, 3: state.db; 4: before opening; 5: the first proof
                home.rename(home.with_name("aside"))
                home.symlink_to(self.outside)
            return held

        for path in (home / "state.db", self.outside / "state.db"):
            live = sqlite3.connect(path)
            self.addCleanup(live.close)
            live.execute("PRAGMA journal_mode=WAL")
            live.execute("INSERT INTO t VALUES (1000)")
            live.commit()
        with mock.patch.object(S, "open_files", open_files):
            self.refused("profiles/one/state.db", "replaced while")


class OddEntries(Base):
    def test_odd_names_are_archived_and_restored_with_their_own_contents(self):
        # Each would name ANOTHER file, or open it read-write, if put in a URI unquoted.
        names = ("x?mode=rwc&y=.db", "a%2fb.db", "c#d.db", "e%00.db")
        home = self.bot("one", dbs=())
        for rows, name in enumerate(names, 1):
            database(home / "plain.db", rows=rows)
            (home / "plain.db").rename(home / name)
        want = {f"profiles/one/{n}": {"t": rows} for rows, n in enumerate(names, 1)}
        rc, err, said = self.backup()
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual({k: v for k, v in said["sqlite"].items() if k != "state.db"}, want)
        back = self.t / "restored"
        argv = ["--archive", str(self.share / said["archive"]), "--identity", "x"]
        rc, err, _said = self.main("restore", *argv, "--root", str(back))
        self.assertEqual((rc, err), (0, ""))
        for tree in (home, back / "profiles/one"):
            self.assertEqual(sorted(p.name for p in tree.iterdir()), sorted([*names, "SOUL.md"]))
        for rows, name in enumerate(names, 1):
            shutil.copyfile(back / "profiles/one" / name, self.t / "plain.db")
            with contextlib.closing(sqlite3.connect(self.t / "plain.db")) as c:
                self.assertEqual(c.execute("SELECT count(*) FROM t").fetchone(), (rows,))

    def unlistable(self, where: Path, error: OSError):
        """`where` cannot be listed (a mock, because root can read any directory)."""
        real = os.scandir

        def scandir(path="."):
            if not isinstance(path, int) and Path(path) == where:
                error.filename = str(path)
                raise error
            return real(path)

        return mock.patch.object(os, "scandir", scandir)

    def test_a_directory_that_cannot_be_read_refuses(self):
        cron = self.bot("one", dbs=("state.db", "cron/deliveries.db")) / "cron"
        with self.unlistable(cron, PermissionError(13, "Permission denied")):
            with self.assertRaisesRegex(S.Refused, "cannot read .*/cron"):
                S.bot_databases(self.root, "profiles/one", [])
            # The archive walk too, where discovery has nothing to say.
            with mock.patch.object(S, "bot_databases", lambda *a: ["profiles/one/state.db"]):
                self.refused("cannot read", str(cron))
        (self.root / "skills").mkdir()
        with self.unlistable(self.root / "skills", OSError(5, "Input/output error")):
            self.refused("cannot read", "skills")

    def test_an_excluded_directory_need_not_be_readable_and_a_deleted_one_is_no_error(self):
        home = self.bot("one")
        (home / "caches").mkdir()
        with self.unlistable(home / "caches", PermissionError(13, "Permission denied")):
            self.taken("--exclude", "caches/")
        self.share = self.t / "share2"
        self.share.mkdir()
        with self.unlistable(home / "caches", FileNotFoundError(2, "No such file or directory")):
            self.taken()

    @contextlib.contextmanager
    def not_for_ever(self):
        """A blocked open ends the run here instead of hanging it."""
        import faulthandler

        faulthandler.dump_traceback_later(20, exit=True)
        try:
            yield
        finally:
            faulthandler.cancel_dump_traceback_later()

    def test_a_fifo_named_like_a_database_or_its_sidecar_refuses_and_does_not_block(self):
        home = self.bot("one")
        for name in ("extra.db", "state.db-journal", "state.db-wal"):
            with self.subTest(name), self.not_for_ever():
                os.mkfifo(home / name)
                self.refused(f"profiles/one/{name}", "not a regular file")
                (home / name).unlink()
        self.taken()

    def test_an_excluded_database_of_a_recorded_bot_is_left_out(self):
        self.bot("one", dbs=("state.db", "scratch.db"))
        self.assertNotIn("profiles/one/scratch.db", self.taken("--exclude", "scratch.db")["sqlite"])

    def test_a_directory_named_like_a_database_is_only_a_directory(self):
        (self.bot("one") / "notes.db").mkdir()
        database(self.root / "profiles/one/notes.db/in.db")
        self.assertIn("profiles/one/notes.db/in.db", self.taken()["sqlite"])


@unittest.skipUnless(sys.platform == "linux" and os.getuid() == 0, "needs root on Linux")
class TwoUsers(Base):
    AGENT = 10000

    def test_a_root_backup_does_not_break_the_agents_writer(self):
        self.t.chmod(0o711)
        home = self.bot("one")
        for p in (self.root, *self.root.rglob("*")):
            os.chown(p, self.AGENT, self.AGENT)
        db, log = home / "state.db", home / "writer.txt"
        pid = os.fork()
        if pid == 0:  # the agent: never returns
            failed: list[str] = []
            wrote = 0
            try:
                os.setgroups([])
                os.setgid(self.AGENT)
                os.setuid(self.AGENT)
                end = time.monotonic() + SECONDS
                while time.monotonic() < end:
                    try:  # the last to close removes -wal and -shm, so each round makes them anew
                        with contextlib.closing(sqlite3.connect(db, timeout=30)) as c:
                            c.execute("PRAGMA journal_mode=WAL")
                            c.execute("INSERT INTO t VALUES (NULL)")
                            c.commit()
                        wrote += 1
                    except sqlite3.Error as e:
                        failed.append(str(e))
                log.write_text(json.dumps([wrote, len(failed), sorted(set(failed))]))
            finally:
                os._exit(0)
        taken, refused, strange = 0, [], set()
        while os.waitpid(pid, os.WNOHANG) == (0, 0):
            try:
                S.sqlite_snapshot(self.root, "profiles/one/state.db", self.t / "copy.db")
                taken += 1
            except (S.Refused, sqlite3.Error) as e:
                refused.append(str(e))
            (self.t / "copy.db").unlink(missing_ok=True)
        # What a backup of a closed database leaves behind must be the agent's.
        S.sqlite_snapshot(self.root, "profiles/one/state.db", self.t / "copy.db")
        for suffix in ("-wal", "-shm"):
            with contextlib.suppress(FileNotFoundError):
                st = os.stat(f"{db}{suffix}")
                if st.st_uid != self.AGENT or not st.st_mode & stat.S_IWUSR:
                    strange.add((suffix, st.st_uid, oct(st.st_mode)))
        self.assertEqual(refused, [])
        self.assertGreater(taken, 0)
        self.assertEqual(json.loads(log.read_text())[1:], [0, []])
        self.assertEqual(strange, set())

    def test_a_database_its_owner_cannot_reach_here_is_opened_by_root(self):
        home = self.bot("one")
        for p in (self.root, *self.root.rglob("*")):
            os.chown(p, self.AGENT, self.AGENT)
        self.t.chmod(0o700)  # as where only a container's mount leads the agent to its files
        self.assertEqual(self.taken()["sqlite"]["profiles/one/state.db"]["tables"], {"t": 3})
        self.assertEqual((os.geteuid(), os.getegid()), (0, os.getgid()))
        self.assertEqual((home / "state.db").stat().st_uid, self.AGENT)

    def test_a_sidecar_the_owner_cannot_use_leaves_the_opening_to_root(self):
        self.t.chmod(0o711)
        home = self.bot("one")
        write = (
            "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]);"
            "c.execute('PRAGMA journal_mode=WAL'); c.execute('INSERT INTO t VALUES (NULL)');"
            "c.commit(); print('written', flush=True); sys.stdin.read()"
        )
        argv = [sys.executable, "-c", write, str(home / "state.db")]
        with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as writer:
            self.assertEqual(writer.stdout.readline(), b"written\n")
            for p in (self.root, *self.root.rglob("*")):
                os.chown(p, self.AGENT, self.AGENT)
            for suffix in ("-wal", "-shm"):
                with self.subTest(suffix):
                    other = home / f"state.db{suffix}"
                    os.chown(other, self.AGENT + 1, self.AGENT + 1)
                    other.chmod(0o600)
                    S.sqlite_snapshot(self.root, "profiles/one/state.db", self.t / "copy.db")
                    self.assertEqual(S.sqlite_facts(self.t / "copy.db")["tables"], {"t": 4})
                    (self.t / "copy.db").unlink()
                    os.chown(other, self.AGENT, self.AGENT)


class Killed(Base):
    def test_a_killed_run_is_no_success_and_leaves_no_archive_that_counts(self):
        """As the unit's timeout kills it: SIGTERM to every process, here while age is writing."""
        tools, metrics = self.t / "tools", self.t / "backup.prom"
        tools.mkdir()
        metrics.write_text("the last success\n")
        (tools / "zstd").write_text('#!/bin/sh\ncp "$5" "$4"\n')
        (tools / "age").write_text('#!/bin/sh\necho half > "$4"\nexec sleep 60\n')
        for f in tools.iterdir():
            f.chmod(0o755)
        argv = [sys.executable, str(SRC), "backup", "--root", str(self.root)]
        argv += ["--target", str(self.share), "--recipient", "age1x", "--sqlite", "state.db"]
        argv += ["--metrics-file", str(metrics)]
        env = {
            **os.environ,
            "PATH": f"{tools}:{os.environ['PATH']}",
            "TMPDIR": str(self.t),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "files"),
        }
        job = subprocess.Popen(argv, env=env, start_new_session=True)
        try:
            end = time.monotonic() + 30
            while not any(p.stat().st_size for p in self.share.iterdir()):
                self.assertTrue(job.poll() is None and time.monotonic() < end, "age never ran")
                time.sleep(0.05)
        finally:
            os.killpg(job.pid, signal.SIGTERM)
        self.assertEqual(job.wait(30), -signal.SIGTERM)
        self.assertEqual(metrics.read_text(), "the last success\n")
        self.assertEqual([p.suffix for p in self.share.iterdir()], [".partial"])
        rc, err, _said = self.main("latest", "--target", str(self.share))
        self.assertEqual(rc, 2, err)
        # The staged copy is still there: only the unit removes it, so no other user may read it
        # until then.
        (left,) = self.t.glob("agent-state-*")
        self.assertEqual(stat.S_IMODE(left.stat().st_mode), 0o700)


class Restore(Base):
    def test_a_restore_checks_them_like_the_declared_ones(self):
        self.bot("one")
        rc, _err, said = self.backup()
        self.assertEqual(rc, 0)
        archive = self.share / said["archive"]
        argv = ["restore", "--archive", str(archive), "--identity", "x", "--root"]
        rc, err, _said = self.main(*argv, str(self.t / "restored"))
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(
            S.sqlite_facts(self.t / "restored/profiles/one/state.db")["tables"], {"t": 3}
        )
        m = Path(str(archive) + ".manifest.json")
        facts = json.loads(m.read_text())
        facts["sqlite"]["profiles/one/state.db"]["tables"]["t"] = 4
        m.write_text(json.dumps(facts))
        rc, err, _said = self.main(*argv, str(self.t / "again"))
        self.assertEqual(rc, 2)
        self.assertIn("row counts differ from manifest: profiles/one/state.db", err)
        self.assertFalse((self.t / "again").exists())


if __name__ == "__main__":
    unittest.main()
