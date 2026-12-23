import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infra import auto_deploy as deploy


class DeployTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.live = self.root / "old"
        self.live.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()
        self.mock("LIVE", self.live)
        self.mock("STATE", self.state)

    def mock(self, name, *args, **kwargs):
        item = patch.object(deploy, name, *args, **kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def test_upstream_only(self):
        get = self.mock("get", return_value=b'{"object":{"sha":"' + b'a' * 40 + b'"}}')
        self.assertEqual(deploy.tip(), "a" * 40)
        self.assertEqual(get.call_args.args[0],
                         "https://api.github.com/repos/maheedhar2022/Distributed-e2e-cloud-interface/git/ref/heads/main")

    def test_unrecognized_service_stops_setup(self):
        self.mock("system", return_value="")
        with self.assertRaises(SystemExit):
            deploy.install()
        self.assertEqual(list(self.state.iterdir()), [])

    def test_old_release_restored_if_unhealthy(self):
        switch = self.mock("switch")
        self.mock("healthy", return_value=False)
        with patch("time.sleep"), self.assertRaises(RuntimeError):
            deploy.activate(self.state, "sha")
        self.assertEqual([c.args[0] for c in switch.call_args_list], [self.state, self.live])

    def test_success_keeps_new_release(self):
        switch = self.mock("switch")
        self.mock("healthy", side_effect=[False, True, True])
        with patch("time.sleep"):
            deploy.activate(self.state, "sha")
        switch.assert_called_once_with(self.state)

    def test_already_live_or_failed_revision_does_not_restart(self):
        self.mock("inspect_host")
        self.mock("tip", return_value="sha")
        prepare = self.mock("prepare")
        for marker in [self.live / deploy.REV, self.state / "failed"]:
            marker.write_text("sha")
            deploy.deploy()
            marker.unlink()
        prepare.assert_not_called()

    def test_new_push_during_build_skips_stale_revision(self):
        self.mock("inspect_host")
        self.mock("tip", side_effect=["first", "second"])
        self.mock("healthy", return_value=True)
        self.mock("prepare")
        activate = self.mock("activate")
        deploy.deploy()
        activate.assert_not_called()
        self.assertFalse(list(self.state.iterdir()))

    def test_bad_archive_path_is_rejected(self):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as archive:
            archive.addfile(tarfile.TarInfo("prefix/app/../../escape"))
        with self.assertRaises(ValueError):
            deploy.unpack(data.getvalue(), self.state)
        self.assertFalse((self.root / "escape").exists())

    def test_unpack_keeps_server_config_out(self):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as archive:
            for name in ("app/__init__.py", "run_api.py", "run_worker.py", "templates/portal.html",
                         "static/js/portal.js", "requirements.txt", ".env", "infra/install.sh"):
                archive.addfile(tarfile.TarInfo("prefix/" + name))
        deploy.unpack(data.getvalue(), self.state)
        self.assertFalse((self.state / ".env").exists())
        self.assertFalse((self.state / "infra/install.sh").exists())
