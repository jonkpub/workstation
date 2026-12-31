import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ci_targets import ALL, LINUX, MAC, runners


class TargetSelection(unittest.TestCase):
    def test_pull_request(self):
        linux = "native/workspace-reveal.c"
        mac = "native/workspace-window.m"
        for files, result in [
                (["docs/dev-stack.md"], []), (["README.md", linux], [LINUX]),
                ([mac], [MAC]), ([mac, linux], ALL), (["core/service.blood"], ALL),
                (["native/workspace-appsearch.c"], ALL), (["new"], ALL),
                (["docs/README.md", "tests/window-test.zsh"], ALL), ([], ALL)]:
            with self.subTest(files=files):
                self.assertEqual(runners("pull_request", files), result)
                self.assertEqual(runners("push", files), ALL)
                self.assertEqual(runners("workflow_dispatch", files), ALL)