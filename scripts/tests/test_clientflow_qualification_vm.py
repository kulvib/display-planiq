"""Contract tests for the engineering-only VM preflight (no physical VM)."""
import argparse
from contextlib import ExitStack
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch, call

spec = importlib.util.spec_from_file_location(
    "qualification_vm", Path(__file__).resolve().parents[1] / "clientflow_qualification_vm.py")
vm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vm)

ARGS = argparse.Namespace(release="clientflow-1.4.20-seq-1270", runtime_commit="a"*40,
                          guest_source="/opt/planiq-qualification-i501-source",
                          source_digest="b"*64, recover_pinned_source=False)
RUNNING = {"LoadState": "loaded", "ActiveState": "active", "SubState": "running",
           "User": vm.QUSER, "MainPID": "1200", "Result": "success"}
MISSING = {"LoadState": "not-found", "ActiveState": "inactive", "SubState": "dead",
           "User": "", "MainPID": "0", "Result": "success"}


class VMPreflight(unittest.TestCase):
    def prepare_fixture(self, fields):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(vm.os, "geteuid", return_value=0))
        stack.enter_context(patch.object(vm.os, "open", return_value=9))
        stack.enter_context(patch.object(vm.os, "fstat", return_value=types.SimpleNamespace(
            st_uid=0, st_nlink=1, st_mode=stat.S_IFREG | 0o600)))
        stack.enter_context(patch.object(vm.os, "close"))
        stack.enter_context(patch.object(vm.fcntl, "flock"))
        stack.enter_context(patch.object(vm.pwd, "getpwnam", return_value=types.SimpleNamespace(pw_uid=999)))
        mocks = {}
        for name in ("active_release", "inventory", "start_missing_vm", "wait_ssh", "guest_preflight"):
            mocks[name] = stack.enter_context(patch.object(vm, name))
        mocks["guest_preflight"].return_value = False
        mocks["state"] = stack.enter_context(patch.object(vm, "state", side_effect=[fields, RUNNING]))
        return mocks

    def test_existing_vm_reused_without_restart(self):
        m = self.prepare_fixture(RUNNING)
        report = vm.prepare(ARGS)
        self.assertTrue(report["vm_reused"])
        self.assertTrue(report["ordinary_login_required"])
        self.assertFalse(report["source_recovered"])
        self.assertGreaterEqual(report["preflight_total_ms"], report["ssh_ready_ms"])
        self.assertFalse(report["browser_started"])
        self.assertFalse(report["qualification_pass_claimed"])
        self.assertFalse(report["promotion_authorized"])
        self.assertFalse(report["deployment_authorized"])
        m["start_missing_vm"].assert_not_called()
        m["guest_preflight"].assert_called_once_with(ARGS)
        self.assertEqual(m["active_release"].call_args_list, [call(ARGS.release), call(ARGS.release)])

    def test_missing_vm_recovers_once(self):
        m = self.prepare_fixture(MISSING)
        self.assertFalse(vm.prepare(ARGS)["vm_reused"])
        m["start_missing_vm"].assert_called_once_with(999)
        m["wait_ssh"].assert_called_once()
        m["guest_preflight"].assert_called_once()

    def test_failed_or_wrong_owner_unit_is_not_restarted(self):
        for fields in (dict(RUNNING, ActiveState="failed"), dict(RUNNING, User="root")):
            with self.subTest(fields=fields):
                m = self.prepare_fixture(fields)
                with self.assertRaisesRegex(vm.PreflightError, "unexpected_existing_vm_unit"):
                    vm.prepare(ARGS)
                m["start_missing_vm"].assert_not_called()
                m["wait_ssh"].assert_not_called()

    def test_release_mismatch_stops_before_start(self):
        m = self.prepare_fixture(MISSING)
        m["active_release"].side_effect = vm.PreflightError("active_release_mismatch")
        with self.assertRaisesRegex(vm.PreflightError, "active_release_mismatch"):
            vm.prepare(ARGS)
        m["start_missing_vm"].assert_not_called()

    def test_guest_preflight_failure_not_ready(self):
        m = self.prepare_fixture(MISSING)
        m["guest_preflight"].side_effect = vm.PreflightError("guest_preflight_unavailable")
        with self.assertRaisesRegex(vm.PreflightError, "guest_preflight_unavailable"):
            vm.prepare(ARGS)

    def test_release_rechecked_after_guest(self):
        m = self.prepare_fixture(RUNNING)
        m["active_release"].side_effect = [None, vm.PreflightError("active_release_mismatch")]
        with self.assertRaisesRegex(vm.PreflightError, "active_release_mismatch"):
            vm.prepare(ARGS)

    def test_invalid_cli_rejects_shell_metacharacters(self):
        with patch.object(vm.os, "geteuid", return_value=0), patch.object(vm.os, "open") as op:
            for field, invalid in (("runtime_commit", "main"), ("guest_source", "/opt/x;id"),
                                   ("source_digest", "b"*63), ("release", "../../etc")):
                args = argparse.Namespace(**vars(ARGS))
                setattr(args, field, invalid)
                with self.assertRaisesRegex(vm.PreflightError, "invalid_reviewed_identity"):
                    vm.prepare(args)
            op.assert_not_called()

    def test_lock_contention_fails_before_vm_inventory(self):
        m = self.prepare_fixture(MISSING)
        vm.fcntl.flock.side_effect = BlockingIOError
        with self.assertRaisesRegex(vm.PreflightError, "preparation_already_running"):
            vm.prepare(ARGS)
        m["inventory"].assert_not_called()

    def test_ssh_is_pinned_loopback_and_no_forwarding(self):
        args = vm.ssh_args()
        for option in ("StrictHostKeyChecking=yes", "BatchMode=yes", "IdentitiesOnly=yes",
                       "ForwardAgent=no", "ClearAllForwardings=yes", "ForwardX11=no"):
            self.assertIn(option, args)
        self.assertIn("UserKnownHostsFile=" + str(vm.ADMIN / "known_hosts"), args)
        self.assertEqual(args[-1], "vmadmin@127.0.0.1")

    def test_guest_preflight_sends_only_pinned_source_and_public_identity(self):
        with patch.object(vm, "command", return_value=types.SimpleNamespace(stdout="GUEST_VERIFIED\n", returncode=0)) as run:
            vm.guest_preflight(ARGS)
        remote = run.call_args.args[-1]
        self.assertTrue(remote.startswith("sudo -n /usr/bin/timeout -k 5s 150s /usr/bin/python3 -I -B - "))
        self.assertIn(ARGS.source_digest, remote)
        self.assertIn(ARGS.runtime_commit, remote)
        self.assertIn(" " + ARGS.runtime_commit + " 0 ", remote)
        self.assertEqual(run.call_args.kwargs["input_data"], vm.GUEST)
        compile(vm.GUEST, "guest-preflight", "exec")
        self.assertNotIn("systemd-run", vm.GUEST)

    def test_unexpected_guest_output_is_not_success(self):
        with patch.object(vm, "command", return_value=types.SimpleNamespace(stdout="GUEST_PREFLIGHT_PENDING\n", returncode=1)):
            with self.assertRaisesRegex(vm.PreflightError, "guest_preflight_unavailable"):
                vm.guest_preflight(ARGS)

    def test_existing_listener_prevents_start_and_socket_deletion(self):
        with patch.object(vm, "command", side_effect=[
            types.SimpleNamespace(returncode=1), types.SimpleNamespace(stdout="LISTEN\n")
        ]) as run, patch.object(vm.os.path, "lexists") as exists:
            with self.assertRaisesRegex(vm.PreflightError, "existing_ssh_listener"):
                vm.start_missing_vm(os.getuid())
            self.assertEqual(run.call_count, 2)
            exists.assert_not_called()

    def test_only_owned_stale_socket_is_removed(self):
        # Mock only the kernel socket metadata; this test works in CI
        # sandboxes which prohibit creating AF_UNIX sockets.
        path = unittest.mock.MagicMock(spec=Path)
        path.__str__.return_value = "/fixture/console.sock"
        path.lstat.return_value = types.SimpleNamespace(
            st_mode=stat.S_IFSOCK | 0o700, st_uid=os.getuid())
        with patch.object(vm, "SOCK", path), patch.object(vm.os.path, "lexists", return_value=True), \
                patch.object(vm, "command", side_effect=[
                    types.SimpleNamespace(returncode=1),
                    types.SimpleNamespace(stdout=""), types.SimpleNamespace(stdout=""),
                    types.SimpleNamespace(returncode=0)
                ]) as run:
            vm.start_missing_vm(os.getuid())
        path.unlink.assert_called_once_with()
        command = run.call_args.args
        self.assertIn("--property=NoNewPrivileges=yes", command)
        self.assertIn("user,id=n0,hostfwd=tcp:127.0.0.1:46221-:22", command)
        self.assertIn("unix:" + str(path), command)
        self.assertIn("--property=User=" + vm.QUSER, command)

    def test_guest_failure_stage_is_bounded(self):
        for output, reason in (
            ("GUEST_PREFLIGHT_PENDING:source_identity", "guest_preflight_pending:source_identity"),
            ("GUEST_PREFLIGHT_PENDING:untrusted data", "guest_preflight_unavailable"),
        ):
            with patch.object(vm, "command", return_value=types.SimpleNamespace(stdout=output, returncode=1)):
                with self.assertRaisesRegex(vm.PreflightError, reason):
                    vm.guest_preflight(ARGS)

    def test_stale_symlink_is_never_removed(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "socket"
            target = Path(work) / "unrelated"
            target.write_text("unchanged")
            path.symlink_to(target)
            with patch.object(vm, "SOCK", path), patch.object(vm, "command", side_effect=[
                types.SimpleNamespace(returncode=1),
                types.SimpleNamespace(stdout=""), types.SimpleNamespace(stdout="")
            ]):
                with self.assertRaisesRegex(vm.PreflightError, "unsafe_stale_console_socket"):
                    vm.start_missing_vm(os.getuid())
            self.assertTrue(path.is_symlink())
            self.assertEqual(target.read_text(), "unchanged")

    def test_private_file_rejects_symlink_and_writable_file(self):
        with tempfile.TemporaryDirectory() as work:
            p = Path(work) / "key"
            p.write_text("fixture")
            p.chmod(0o600)
            vm.regular(p, os.getuid(), private=True)
            p.chmod(0o644)
            with self.assertRaises(vm.PreflightError):
                vm.regular(p, os.getuid(), private=True)
            p.chmod(0o600)
            link = p.with_name("link")
            link.symlink_to(p)
            with self.assertRaises(vm.PreflightError):
                vm.regular(link, os.getuid(), private=True)

    def test_wait_ssh_checks_active_state_and_uses_verified_ssh(self):
        with patch.object(vm, "state", return_value=RUNNING), patch.object(vm, "command",
            return_value=types.SimpleNamespace(returncode=0)) as run:
            vm.wait_ssh()
        self.assertEqual(list(run.call_args.args), vm.ssh_args() + ["true"])

    def test_ssh_wait_does_not_accept_failed_unit(self):
        with patch.object(vm, "state", return_value=dict(RUNNING, ActiveState="failed")), \
                patch.object(vm, "command") as run:
            with self.assertRaisesRegex(vm.PreflightError, "vm_not_running"):
                vm.wait_ssh()
            run.assert_not_called()


class GuestSourceIdentity(unittest.TestCase):
    def setUp(self):
        scope = {}
        exec(vm.GUEST_HELPERS, scope)
        self.verify = scope["verify_source"]
        self.ensure = scope["ensure_source"]
        self.publish = scope["publish_no_replace"]
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for name in vm.FILES:
            p = self.root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(name + "\n")
            p.chmod(0o644)
        records = "".join(hashlib.sha256((self.root / name).read_bytes()).hexdigest()
                          + " " + name + "\n" for name in sorted(vm.FILES))
        self.digest = hashlib.sha256(records.encode()).hexdigest()

    def check(self):
        self.verify(self.root, self.digest, vm.FILES, owner=os.getuid())

    def test_exact_inventory_and_digest(self):
        self.check()

    def test_tampered_content_rejected(self):
        (self.root / vm.FILES[0]).write_text("changed")
        with self.assertRaises(RuntimeError):
            self.check()

    def test_unexpected_file_rejected(self):
        (self.root / "extra.mjs").write_text("unexpected")
        with self.assertRaises(RuntimeError):
            self.check()

    def test_group_writable_source_rejected(self):
        (self.root / vm.FILES[0]).chmod(0o664)
        with self.assertRaises(RuntimeError):
            self.check()

    def test_symlink_and_hardlink_rejected(self):
        p = self.root / vm.FILES[0]
        target = self.root / vm.FILES[1]
        p.unlink()
        p.symlink_to(target)
        with self.assertRaises(RuntimeError):
            self.check()
        p.unlink()
        os.link(target, p)
        with self.assertRaises(RuntimeError):
            self.check()


    def recovery_fixture(self):
        dest = self.root / "recovered"
        def fetch(commit, name):
            self.assertEqual(commit, ARGS.runtime_commit)
            return (self.root / name).read_bytes()
        return dest, fetch

    def test_pinned_missing_source_is_recovered_atomically(self):
        dest, fetch = self.recovery_fixture()
        self.assertTrue(self.ensure(dest, self.digest, ARGS.runtime_commit,
                                    vm.FILES, True, os.getuid(), fetch))
        self.verify(dest, self.digest, vm.FILES, os.getuid())
        self.assertFalse(self.ensure(dest, self.digest, ARGS.runtime_commit,
                                     vm.FILES, True, os.getuid(),
                                     lambda *_: self.fail("unexpected network")))
        self.assertFalse(list(self.root.glob(".qualification-source-*")))

    def test_missing_source_without_opt_in_does_not_fetch(self):
        dest, _ = self.recovery_fixture()
        with self.assertRaises(RuntimeError):
            self.ensure(dest, self.digest, ARGS.runtime_commit, vm.FILES, False,
                        os.getuid(), lambda *_: self.fail("unexpected network"))
        self.assertFalse(dest.exists())

    def test_download_tamper_and_partial_fail_leave_no_destination(self):
        for fetch in (lambda *_: b"bad", lambda *_: b"x" * 131073,
                      lambda *_: (_ for _ in ()).throw(OSError("fixture failure"))):
            dest, _ = self.recovery_fixture()
            with self.assertRaises((RuntimeError, OSError)):
                self.ensure(dest, self.digest, ARGS.runtime_commit, vm.FILES,
                            True, os.getuid(), fetch)
            self.assertFalse(dest.exists())
            self.assertFalse(list(self.root.glob(".qualification-source-*")))

    def test_existing_tampered_source_is_not_replaced(self):
        dest, fetch = self.recovery_fixture()
        self.assertTrue(self.ensure(dest, self.digest, ARGS.runtime_commit,
                                    vm.FILES, True, os.getuid(), fetch))
        (dest / vm.FILES[0]).write_text("changed")
        with self.assertRaises(RuntimeError):
            self.ensure(dest, self.digest, ARGS.runtime_commit, vm.FILES,
                        True, os.getuid(), lambda *_: self.fail("unexpected network"))
        self.assertEqual((dest / vm.FILES[0]).read_text(), "changed")

    def test_no_replace_even_if_competing_destination_is_empty(self):
        dest = self.root / "existing"
        stage = self.root / "stage"
        dest.mkdir()
        stage.mkdir()
        with self.assertRaises(OSError):
            self.publish(stage, dest)
        self.assertTrue(dest.is_dir())
        self.assertTrue(stage.is_dir())

    def test_malicious_source_name_never_downloaded(self):
        dest, _ = self.recovery_fixture()
        names = ("frontend/scripts/../../outside.mjs", *vm.FILES[1:])
        with self.assertRaises(RuntimeError):
            self.ensure(dest, self.digest, ARGS.runtime_commit, names,
                        True, os.getuid(), lambda *_: self.fail("unexpected network"))
        self.assertFalse(dest.exists())


class BootConfig(unittest.TestCase):
    def setUp(self):
        self.machine_id = "1" * 32
        self.data = {"schema_version": 1, "client_id": 3, "machine_id": self.machine_id,
                     "release_id": ARGS.release, "runtime_commit": ARGS.runtime_commit,
                     "source_digest": ARGS.source_digest, "guest_source": ARGS.guest_source,
                     "recover_pinned_source": True}

    def test_exact_host_bound_config(self):
        args = vm.boot_config_values(self.data, self.machine_id)
        self.assertEqual(args.release, ARGS.release)
        self.assertTrue(args.recover_pinned_source)
        self.assertFalse(hasattr(args, "machine_id"))

    def test_other_host_refused(self):
        with self.assertRaisesRegex(vm.PreflightError, "qualification_host_mismatch"):
            vm.boot_config_values(self.data, "2" * 32)

    def test_wrong_schema_client_or_extra_key_refused(self):
        for value in (dict(self.data, client_id=True), dict(self.data, client_id=4),
                      dict(self.data, schema_version=True), dict(self.data, arbitrary="command")):
            with self.assertRaisesRegex(vm.PreflightError, "invalid_boot_config_schema"):
                vm.boot_config_values(value, self.machine_id)

    def test_invalid_identity_pin_and_boolean_type_refused(self):
        for value in (dict(self.data, recover_pinned_source="true"),
                      dict(self.data, runtime_commit="main"),
                      dict(self.data, guest_source="/opt/source;id"),
                      dict(self.data, release_id=42)):
            with self.assertRaisesRegex(vm.PreflightError, "invalid_reviewed_identity"):
                vm.boot_config_values(value, self.machine_id)

    def test_duplicate_keys_refused(self):
        with self.assertRaisesRegex(vm.PreflightError, "duplicate_boot_config_key"):
            json.loads('{"client_id":3,"client_id":4}', object_pairs_hook=vm.distinct_json)

    def test_boot_arguments_cannot_override_config(self):
        with patch.object(vm, "load_boot_config") as load, patch("sys.stderr"):
            with self.assertRaises(SystemExit) as exc:
                vm.main(["--boot-config", "--release", ARGS.release])
            self.assertEqual(exc.exception.code, 2)
            load.assert_not_called()

    def test_boot_run_uses_only_validated_job(self):
        args = vm.boot_config_values(self.data, self.machine_id)
        with patch.object(vm, "load_boot_config", return_value=args), \
                patch.object(vm, "prepare", return_value={"vm_preflight": "ready"}) as prepare, \
                patch("builtins.print"):
            self.assertEqual(vm.main(["--boot-config"]), 0)
        prepare.assert_called_once_with(args)

    def test_config_metadata_rejected_before_read(self):
        for mode, uid, links, size in ((0o644, 0, 1, 100), (0o600, 5, 1, 100),
                                       (0o600, 0, 2, 100), (0o600, 0, 1, 5000)):
            with patch.object(vm.os, "geteuid", return_value=0), patch.object(vm, "directory"), \
                    patch.object(vm.os, "open", return_value=9), patch.object(vm.os, "close"), \
                    patch.object(vm.os, "fstat", return_value=types.SimpleNamespace(
                        st_uid=uid, st_nlink=links, st_mode=stat.S_IFREG | mode, st_size=size)), \
                    patch.object(vm.os, "fdopen") as read:
                with self.assertRaisesRegex(vm.PreflightError, "unsafe_boot_config"):
                    vm.load_boot_config()
                read.assert_not_called()

    def test_valid_config_reads_fixed_file_without_exposing_host_id(self):
        with tempfile.TemporaryDirectory() as work:
            config = Path(work) / "config.json"
            machine = Path(work) / "machine-id"
            config.write_text(json.dumps(self.data))
            config.chmod(0o600)
            machine.write_text(self.machine_id + "\n")
            info = config.stat()
            with patch.object(vm, "BOOT_CONFIG", config), patch.object(vm, "MACHINE_ID", machine), \
                    patch.object(vm.os, "geteuid", return_value=0), patch.object(vm, "directory"), \
                    patch.object(vm.os, "fstat", return_value=types.SimpleNamespace(
                        st_uid=0, st_nlink=info.st_nlink, st_mode=info.st_mode, st_size=info.st_size)):
                args = vm.load_boot_config()
            self.assertEqual(args.runtime_commit, ARGS.runtime_commit)
            self.assertNotIn(self.machine_id, repr(args))

    def test_config_symlink_is_never_followed(self):
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "config.json"
            target.write_text(json.dumps(self.data))
            link = Path(work) / "link"
            link.symlink_to(target)
            with patch.object(vm, "BOOT_CONFIG", link), patch.object(vm.os, "geteuid", return_value=0), \
                    patch.object(vm, "directory"):
                with self.assertRaises(OSError):
                    vm.load_boot_config()

    def test_guest_deadline_failure_is_explicit(self):
        for rc in (124, 137):
            with patch.object(vm, "command", return_value=types.SimpleNamespace(stdout="", returncode=rc)):
                with self.assertRaisesRegex(vm.PreflightError, "guest_preflight_timeout"):
                    vm.guest_preflight(ARGS)

    def test_guest_recovery_must_be_explicit_and_receipt_bounded(self):
        with patch.object(vm, "command", return_value=types.SimpleNamespace(
                stdout="GUEST_VERIFIED:RECOVERED\n", returncode=0)) as run:
            with self.assertRaisesRegex(vm.PreflightError, "unexpected_source_recovery"):
                vm.guest_preflight(ARGS)
            args = argparse.Namespace(**dict(vars(ARGS), recover_pinned_source=True))
            self.assertTrue(vm.guest_preflight(args))
            self.assertIn(" " + ARGS.runtime_commit + " 1 ", run.call_args.args[-1])

    def test_boot_units_are_opt_in_bounded_and_do_not_launch_browser(self):
        units = Path(__file__).resolve().parents[1] / "qualification-vm-systemd"
        service = (units / "clientflow-qualification-vm-preflight.service").read_text()
        timer = (units / "clientflow-qualification-vm-preflight.timer").read_text()
        self.assertIn("ConditionPathExists=" + str(vm.BOOT_CONFIG), service)
        self.assertIn("--boot-config", service)
        self.assertIn("TimeoutStartSec=330", service)
        self.assertIn("NoNewPrivileges=yes", service)
        self.assertNotIn("[Install]", service)
        self.assertNotIn("Restart=", service)
        self.assertIn("OnBootSec=45s", timer)
        self.assertIn("WantedBy=timers.target", timer)
        self.assertNotIn("OnUnitActiveSec", timer)
        self.assertNotIn("OnCalendar", timer)
        self.assertNotIn("chromium", service)


class PinDerivation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git("init", "--quiet")
        self.git("config", "user.name", "pin fixture")
        self.git("config", "user.email", "pin@example.invalid")
        for name in vm.FILES:
            p = self.root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(name + "\n")
        self.manifest = "".join(hashlib.sha256((self.root / name).read_bytes()).hexdigest()
                                + "  " + name + "\n" for name in sorted(vm.FILES))
        (self.root / "SHA256SUMS.txt").write_text(self.manifest)
        self.commit = self.new_commit()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args],
                                       stderr=subprocess.DEVNULL, text=True).strip()

    def new_commit(self):
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "fixture")
        return self.git("rev-parse", "HEAD")

    def test_exact_git_object_digest_not_worktree(self):
        # The local worktree is deliberately changed after the reviewed commit.
        (self.root / vm.FILES[0]).write_text("uncommitted")
        result = vm.derive_pins(self.root, self.commit)
        self.assertEqual(result["source_digest"], hashlib.sha256(
            self.manifest.replace("  ", " ").encode()).hexdigest())
        self.assertEqual(result["runtime_commit"], self.commit)
        self.assertFalse(result["qualification_pass_claimed"])
        self.assertFalse(result["promotion_authorized"])
        self.assertFalse(result["deployment_authorized"])

    def test_wrong_blob_digest_refused(self):
        (self.root / vm.FILES[0]).write_text("committed tamper")
        with self.assertRaisesRegex(vm.PreflightError, "git_pin_checksum_mismatch"):
            vm.derive_pins(self.root, self.new_commit())

    def test_symlink_refused(self):
        p = self.root / vm.FILES[0]
        p.unlink()
        p.symlink_to(self.root / vm.FILES[1])
        with self.assertRaisesRegex(vm.PreflightError, "git_pin_unavailable"):
            vm.derive_pins(self.root, self.new_commit())

    def test_duplicate_manifest_pin_refused(self):
        (self.root / "SHA256SUMS.txt").write_text(self.manifest + self.manifest.splitlines()[0] + "\n")
        with self.assertRaisesRegex(vm.PreflightError, "git_pin_unavailable"):
            vm.derive_pins(self.root, self.new_commit())

    def test_non_commit_refused(self):
        with self.assertRaisesRegex(vm.PreflightError, "invalid_reviewed_identity"):
            vm.derive_pins(self.root, "HEAD")
        with self.assertRaisesRegex(vm.PreflightError, "git_pin_unavailable"):
            vm.derive_pins(self.root, "0"*40)

    def test_pin_cli_does_not_prepare_vm(self):
        with patch.object(vm, "prepare") as prepare, patch("builtins.print"):
            self.assertEqual(vm.main(["--pin-from-git", str(self.root), "--runtime-commit", self.commit]), 0)
        prepare.assert_not_called()


if __name__ == "__main__":
    unittest.main()
