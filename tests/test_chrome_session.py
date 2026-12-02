import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from minsp_export.browser import AuthRequired
from minsp_export.chrome_session import ChromeSessionReads
from minsp_export.portal_reads import BASE, LAB_DETAILS, PortalReadError
from minsp_export.storage import StateStore


class ChromeSessionTests(unittest.TestCase):
    def test_local_relay_transfer_is_private_and_cleaned(self):
        with tempfile.TemporaryDirectory(prefix="opencode-browser-files-") as directory:
            root = Path(directory)
            calls = []
            reply = "ok"

            def browse(*args):
                calls.append(args[:2])
                if args[0] == "tabs":
                    if args[1] == "--json":
                        request = json.loads(args[2])
                        self.assertEqual(request["allowedOrigins"], ["https://minsundhedsplatform.dk"])
                    return ""
                script = args[-1]
                if script == "return files.dir;":
                    return f"tab: 11\n\n{root}"
                options = json.loads(script.splitlines()[0].removeprefix("const io = ").removesuffix(";"))
                request = json.loads((root / options["request"]).read_text())
                self.assertEqual(request, {"path": LAB_DETAILS, "data": {"csn": "example"}})
                self.assertEqual(options["base"], BASE)
                self.assertNotIn("example", script)
                self.assertEqual((root / options["request"]).parent.stat().st_mode & 0o777, 0o700)
                (root / options["result"]).write_text(reply)
                if reply == "ok":
                    (root / options["body"]).write_bytes(b'{"synthetic":true}')
                return "tab: 11\n\ntrue"

            with patch.object(ChromeSessionReads, "_browse", side_effect=browse):
                with ChromeSessionReads(None) as bridge:
                    with self.assertRaises(PortalReadError):
                        bridge._fetch("/unknown", data={})
                    self.assertEqual(bridge._fetch(LAB_DETAILS, data={"csn": "example"}), b'{"synthetic":true}')
                    reply = "auth"
                    with self.assertRaises(AuthRequired):
                        bridge._fetch(LAB_DETAILS, data={"csn": "example"})
                    self.assertEqual(list(Path(bridge._scratch.name).iterdir()), [])
                self.assertEqual(list(root.iterdir()), [])
                self.assertEqual(calls[-1], ("tabs", "close"))

    def test_targeted_capture_does_not_change_the_page_crawl_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            with closing(StateStore(Path(directory))) as store:
                page_run, _ = store.begin_run()
                store.enqueue(BASE + "/Home", 0, page_run)
                target_run, resumed = store.begin_run(targeted_only=True)
                self.assertFalse(resumed)
                self.assertNotEqual(target_run, page_run)
                store.finish_run(target_run)
                self.assertEqual(store.get_meta("active_run_id"), page_run)
                self.assertEqual(store.pending_count(page_run, 1), 1)
