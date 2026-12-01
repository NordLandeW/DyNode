"""Check exact version selection and fail-closed behavior without network access."""

import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import runtime


NOTES = """
<h1>2026.1.1 - Current Version: IDE 34/GMS2 Runtime 30</h1>
<h2>2026.1.1 Update Release (IDE 34 / GMS2 RT 30)
<a href="/changes">Changes</a> (25/11/2026)</h2>
<h2>2026.1.0 Original Release (IDE 27 / GMS2 RT 28)
<a href="/older">Changes</a> (17/11/2026)</h2>
"""


class RuntimeSelectionTests(unittest.TestCase):
    def test_reads_yyp_with_trailing_commas(self):
        project = '{"MetaData":{"IDEVersion":"2026.1.1.34",},}'
        self.assertEqual(runtime.read_ide_version(project), "2026.1.1.34")

    def test_rejects_missing_invalid_or_duplicate_ide_versions(self):
        for project in (
            "{}",
            '{"IDEVersion":"latest"}',
            '{"IDEVersion":"2026.1.1"}',
            '{"IDEVersion":"2026.1.1.34","IDEVersion":"2026.1.0.27"}',
        ):
            with self.subTest(project=project), self.assertRaises(ValueError):
                runtime.read_ide_version(project)

    def test_selects_exact_patch_instead_of_current_release(self):
        self.assertEqual(runtime.runtime_from_notes("2026.1.0.27", NOTES), "2026.1.0.28")
        self.assertEqual(runtime.runtime_from_notes("2026.1.1.34", NOTES), "2026.1.1.30")

    def test_unknown_build_does_not_fall_back_to_same_patch(self):
        with self.assertRaises(ValueError):
            runtime.runtime_from_notes("2026.1.1.35", NOTES)

    def test_conflicting_pairs_fail(self):
        notes = NOTES + "<h2>2026.1.1 Update Release (IDE 34 / GMS2 RT 31)</h2>"
        with self.assertRaises(ValueError):
            runtime.runtime_from_notes("2026.1.1.34", notes)

    def test_body_text_and_unrecognized_format_cannot_supply_a_pair(self):
        for notes in (
            "<p>2026.1.1 Update Release (IDE 34 / GMS2 RT 30)</p>",
            "<h2>2026.1.1: IDE build 34 and runtime build 30</h2>",
            "<h2>2026.1.1 Update Release (IDE 34 / GMS2 RT 2026.1.1.30)</h2>",
        ):
            with self.subTest(notes=notes), self.assertRaises(ValueError):
                runtime.runtime_from_notes("2026.1.1.34", notes)

    def test_cli_fetches_project_series_and_appends_action_output(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "Test Project.yyp"
            project.write_text('{"MetaData":{"IDEVersion":"2026.1.1.34",},}')
            output = Path(directory) / "github-output.txt"
            output.write_text("existing=value\n", encoding="utf-8")
            with (
                patch("sys.argv", ["runtime.py", str(project)]),
                patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}),
                patch("runtime.urlopen", return_value=io.BytesIO(NOTES.encode())) as fetch,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                runtime.main()
            self.assertEqual(
                fetch.call_args.args[0].full_url,
                "https://releases.gamemaker.io/release-notes/2026/1",
            )
            self.assertEqual(
                output.read_text(encoding="utf-8"),
                "existing=value\nruntime-version=2026.1.1.30\n",
            )


if __name__ == "__main__":
    unittest.main()
