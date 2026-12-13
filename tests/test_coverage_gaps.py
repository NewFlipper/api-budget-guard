import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from api_budget_guard import Usage, read_usage
from api_budget_guard.__main__ import main


class DemoWithoutSnapshotTests(unittest.TestCase):
    def test_demo_without_html_only_prints_status(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.sqlite3"
            output = io.StringIO()
            with redirect_stdout(output), redirect_stderr(io.StringIO()):
                main(["--db", str(db), "demo"])
            text = output.getvalue()
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertIn("Blocked before dispatch", text)
        self.assertNotIn("Saved", text)
        self.assertIn("$1.45 available [ALERT]", text)
        periods = [line.split()[0] for line in text.splitlines()[1:]]
        self.assertEqual(periods, ["daily", "weekly", "monthly"])


class XaiWithoutTotalTests(unittest.TestCase):
    def test_xai_without_total_or_reasoning_keeps_output(self):
        data = {"prompt_tokens": 100, "completion_tokens": 40}
        self.assertEqual(read_usage("xai", data), Usage(100, 40))
        explicit_zero = dict(data, completion_tokens_details={"reasoning_tokens": 0})
        self.assertEqual(read_usage("xai", explicit_zero), Usage(100, 40))

    def test_xai_without_total_still_splits_cache(self):
        data = {"input_tokens": 100, "output_tokens": 40,
                "input_tokens_details": {"cached_tokens": 25}}
        self.assertEqual(read_usage("xai", data), Usage(75, 40, 25))


if __name__ == "__main__":
    unittest.main()
