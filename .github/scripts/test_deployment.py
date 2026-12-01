"""Exercise artifact provenance and release-source consistency without GitHub writes."""

import contextlib
import copy
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import deployment


REPOSITORY = "example/project"
SHA = "0123456789abcdef0123456789abcdef01234567"
WORKFLOW = {"id": 10, "path": ".github/workflows/build.yml"}
RUN = {
    "id": 20,
    "workflow_id": 10,
    "repository": {"id": 30, "full_name": REPOSITORY},
    "head_repository": {"id": 30, "full_name": REPOSITORY},
    "event": "push",
    "head_branch": "main",
    "head_sha": SHA,
    "status": "completed",
    "conclusion": "success",
}
ARTIFACT = {
    "id": 40,
    "name": "windows-build",
    "expired": False,
    "workflow_run": {
        "id": 20,
        "repository_id": 30,
        "head_repository_id": 30,
        "head_sha": SHA,
    },
}


def api_for(run=None, artifacts=None, runs=None):
    run = copy.deepcopy(RUN if run is None else run)
    artifacts = copy.deepcopy([ARTIFACT] if artifacts is None else artifacts)
    api = Mock()
    api.get.side_effect = lambda path: WORKFLOW if path.endswith("build.yml") else run
    api.items.side_effect = lambda path, key, **query: iter(
        artifacts if key == "artifacts" else ([run] if runs is None else runs)
    )
    return api


class DeploymentSelectionTests(unittest.TestCase):
    @patch("deployment.verify_commit", return_value=True)
    def test_calling_build_can_still_be_in_progress(self, verify):
        run = dict(RUN, status="in_progress", conclusion=None)
        result = deployment.resolve(api_for(run), REPOSITORY, Path("."), 20, SHA)
        self.assertEqual(result, {
            "head-sha": SHA, "run-id": "20", "artifact-id": "40", "has-tag": "true",
        })
        verify.assert_called_once_with(SHA, Path("."))

    def test_rejects_untrusted_callers_and_changed_identity(self):
        changes = [
            {"workflow_id": 11},
            {"repository": {"id": 31, "full_name": "other/repo"}},
            {"head_repository": {"id": 31, "full_name": "fork/project"}},
            {"head_repository": None},
            {"event": "pull_request"},
            {"event": "pull_request_target"},
            {"head_branch": "feature"},
            {"id": 21},
            {"id": "20\nhas-tag=true"},
            {"head_sha": "f" * 40},
        ]
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                deployment.select_run(api_for(dict(RUN, **change)), REPOSITORY, 20, SHA)

    def test_rejects_unexpected_workflow_path(self):
        api = api_for()
        api.get.return_value = {"id": 10, "path": ".github/workflows/other.yml"}
        api.get.side_effect = None
        with self.assertRaises(ValueError):
            deployment.select_run(api, REPOSITORY)

    def test_manual_selection_skips_pr_fork_failed_and_non_main_runs(self):
        runs = [
            dict(RUN, event="pull_request"),
            dict(RUN, head_repository={"id": 31, "full_name": "fork/project"}),
            dict(RUN, conclusion="failure"),
            dict(RUN, status="in_progress"),
            dict(RUN, event="workflow_dispatch", head_branch="feature"),
            dict(RUN, event="workflow_dispatch"),
        ]
        result = deployment.select_run(api_for(runs=runs), REPOSITORY)
        self.assertEqual(result, runs[-1])

    def test_manual_selection_requires_a_successful_eligible_run(self):
        with self.assertRaises(ValueError):
            deployment.select_run(api_for(runs=[]), REPOSITORY)

    def test_rejects_missing_expired_and_ambiguous_artifacts(self):
        for artifacts in ([], [dict(ARTIFACT, expired=True)], [ARTIFACT, ARTIFACT]):
            with self.subTest(artifacts=artifacts), self.assertRaises(ValueError):
                deployment.select_artifact(api_for(artifacts=artifacts), RUN)

    def test_rejects_inconsistent_artifact_provenance(self):
        for key in ARTIFACT["workflow_run"]:
            artifact = copy.deepcopy(ARTIFACT)
            artifact["workflow_run"][key] = "mismatched"
            with self.subTest(key=key), self.assertRaises(ValueError):
                deployment.select_artifact(api_for(artifacts=[artifact]), RUN)
        for source in (None, {}):
            with self.subTest(source=source), self.assertRaises(ValueError):
                deployment.select_artifact(api_for(artifacts=[dict(ARTIFACT, workflow_run=source)]), RUN)

    def test_artifact_id_is_validated_and_other_names_are_ignored(self):
        for artifact_id in (0, -1, True, "40\nrun-id=99"):
            with self.subTest(artifact_id=artifact_id), self.assertRaises(ValueError):
                deployment.select_artifact(api_for(artifacts=[dict(ARTIFACT, id=artifact_id)]), RUN)
        artifacts = [dict(ARTIFACT, name="other"), ARTIFACT]
        self.assertEqual(deployment.select_artifact(api_for(artifacts=artifacts), RUN)["id"], 40)

    @patch("deployment.verify_commit", return_value=False)
    def test_missing_latest_artifact_does_not_fall_back_to_another_run(self, verify):
        api = api_for(artifacts=[], runs=[RUN, dict(RUN, id=19)])
        with self.assertRaises(ValueError):
            deployment.resolve(api, REPOSITORY, Path("."))
        artifact_calls = [call for call in api.items.call_args_list if call.args[1] == "artifacts"]
        self.assertEqual([call.args[0] for call in artifact_calls], ["/actions/runs/20/artifacts"])

    def test_api_request_encodes_query_and_uses_bounded_timeout(self):
        api = deployment.GitHub(REPOSITORY, "test-token")
        with patch("deployment.urlopen", return_value=io.BytesIO(b'{"ok":true}')) as fetch:
            self.assertEqual(api.get("/actions/runs", branch="main", status="success"), {"ok": True})
        request = fetch.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/example/project/actions/runs?branch=main&status=success")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
        self.assertEqual(fetch.call_args.kwargs["timeout"], 30)

    def test_api_pagination_reads_beyond_first_page(self):
        api = deployment.GitHub(REPOSITORY, "")
        pages = [{"artifacts": list(range(100))}, {"artifacts": [100]}]
        with patch.object(api, "get", side_effect=pages) as fetch:
            self.assertEqual(list(api.items("/artifacts", "artifacts")), list(range(101)))
        self.assertEqual([call.kwargs["page"] for call in fetch.call_args_list], [1, 2])

    def test_cli_appends_selected_identity_without_overwriting_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "outputs.txt"
            output.write_text("existing=value\n", encoding="utf-8")
            with (
                patch.dict(os.environ, {"GITHUB_REPOSITORY": REPOSITORY, "GITHUB_OUTPUT": str(output)}),
                patch("sys.argv", ["deployment.py", "--run-id", "20", "--sha", SHA]),
                patch("deployment.GitHub", return_value=api_for()),
                patch("deployment.verify_commit", return_value=True),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                deployment.main()
            self.assertEqual(output.read_text(encoding="utf-8"),
                             f"existing=value\nhead-sha={SHA}\nrun-id=20\nartifact-id=40\nhas-tag=true\n")


class DeploymentGitTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Path(self.directory.name)
        self.git("init", "-q", "--initial-branch=main")
        (self.repo / "CHANGELOG").write_text("Built release notes\n", encoding="utf-8")
        self.git("add", "CHANGELOG")
        self.git("commit", "-qm", "Release")
        self.sha = self.git("rev-parse", "HEAD")
        self.git("tag", "v1.0")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=self.repo, capture_output=True, text=True, check=True,
        ).stdout.strip()

    def test_main_advancing_does_not_change_selected_release_contents(self):
        (self.repo / "CHANGELOG").write_text("Newer unreleased notes\n", encoding="utf-8")
        self.git("commit", "-qam", "Advance main")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        run = dict(RUN, head_sha=self.sha)
        artifact = copy.deepcopy(ARTIFACT)
        artifact["workflow_run"]["head_sha"] = self.sha
        selection = deployment.resolve(api_for(run, [artifact]), REPOSITORY, self.repo)
        self.git("checkout", "--detach", selection["head-sha"])
        spec = importlib.util.spec_from_file_location(
            "release_pre_deploy", Path(__file__).resolve().parents[2] / "deploy" / "pre_deploy.py",
        )
        pre_deploy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pre_deploy)
        with patch.object(pre_deploy, "REPO_ROOT", self.repo), patch.object(pre_deploy, "CHANGELOG_PATH", self.repo / "CHANGELOG"):
            self.assertEqual(pre_deploy.compute_version(), ("v1.0", True))
            self.assertEqual(pre_deploy.read_changelog_text(), "Built release notes\n")
        self.assertEqual(selection["artifact-id"], "40")

    def test_commit_outside_main_history_is_rejected_even_if_tagged(self):
        self.git("checkout", "-qb", "feature")
        (self.repo / "CHANGELOG").write_text("Unmerged notes\n", encoding="utf-8")
        self.git("commit", "-qam", "Unmerged")
        self.git("tag", "v-unmerged")
        with self.assertRaises(subprocess.CalledProcessError):
            deployment.verify_commit(self.git("rev-parse", "HEAD"), self.repo)

    def test_lightweight_annotated_and_absent_tags(self):
        self.assertTrue(deployment.verify_commit(self.sha, self.repo))
        self.git("tag", "-d", "v1.0")
        self.assertFalse(deployment.verify_commit(self.sha, self.repo))
        self.git("tag", "-a", "v1.1", "-m", "Release")
        self.assertTrue(deployment.verify_commit(self.sha, self.repo))

    def test_non_sha_values_are_rejected_before_git(self):
        for value in ("main", "--help", "a" * 39, "a" * 40 + "\nhas-tag=true"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                deployment.verify_commit(value, self.repo)


if __name__ == "__main__":
    unittest.main()
