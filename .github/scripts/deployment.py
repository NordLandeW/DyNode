"""Select an immutable build artifact and verify its source before deployment."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class GitHub:
    def __init__(self, repository, token):
        self.url = f"https://api.github.com/repos/{repository}"
        self.token = token

    def get(self, path, **query):
        url = self.url + path
        if query:
            url += "?" + urlencode(query)
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "DyNode-CI",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        with urlopen(Request(url, headers=headers), timeout=30) as response:
            return json.load(response)

    def items(self, path, key, **query):
        page = 1
        while True:
            items = self.get(path, per_page=100, page=page, **query)[key]
            yield from items
            if len(items) < 100:
                return
            page += 1


def is_trusted_run(run, repository, workflow_id):
    return (
        type(run.get("id")) is int
        and run["id"] > 0
        and run.get("workflow_id") == workflow_id
        and run.get("repository", {}).get("full_name") == repository
        and (run.get("head_repository") or {}).get("full_name") == repository
        and run.get("event") in ("push", "workflow_dispatch")
        and (run["event"] != "push" or run.get("head_branch") == "main")
    )


def select_run(api, repository, run_id=None, expected_sha=None):
    workflow = api.get("/actions/workflows/build.yml")
    if workflow["path"] != ".github/workflows/build.yml":
        raise ValueError("Unexpected build workflow path.")
    if run_id is not None:
        run = api.get(f"/actions/runs/{run_id}")
        if not is_trusted_run(run, repository, workflow["id"]):
            raise ValueError("The calling build has an untrusted source.")
        if run["id"] != run_id or run["head_sha"] != expected_sha:
            raise ValueError("The calling build does not match its run ID and commit.")
        # The caller's successful build job is the dependency; the containing
        # run cannot finish while this reusable deployment is still executing.
        return run
    runs = api.items(
        f"/actions/workflows/{workflow['id']}/runs", "workflow_runs",
        branch="main", status="success",
    )
    for run in runs:
        if (
            is_trusted_run(run, repository, workflow["id"])
            and run.get("head_branch") == "main"
            and run.get("status") == "completed"
            and run.get("conclusion") == "success"
        ):
            return run
    raise ValueError("No successful trusted main build is available.")


def select_artifact(api, run):
    artifacts = [
        artifact
        for artifact in api.items(f"/actions/runs/{run['id']}/artifacts", "artifacts")
        if artifact["name"] == "windows-build" and artifact["expired"] is False
    ]
    if len(artifacts) != 1:
        raise ValueError("Expected one unexpired windows-build artifact for the selected run.")
    artifact = artifacts[0]
    source = artifact.get("workflow_run") or {}
    expected = {
        "id": run["id"],
        "repository_id": run["repository"]["id"],
        "head_repository_id": run["head_repository"]["id"],
        "head_sha": run["head_sha"],
    }
    if any(source.get(key) != value for key, value in expected.items()):
        raise ValueError("Artifact provenance does not match the selected build.")
    if type(artifact["id"]) is not int or artifact["id"] <= 0:
        raise ValueError("Invalid artifact ID.")
    return artifact


def verify_commit(sha, repository_dir):
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Invalid build commit SHA.")
    subprocess.run(
        ["git", "merge-base", "--is-ancestor", sha, "refs/remotes/origin/main"],
        cwd=repository_dir, check=True,
    )
    result = subprocess.run(
        ["git", "tag", "--points-at", sha], cwd=repository_dir,
        capture_output=True, text=True, check=True,
    )
    return bool(result.stdout.strip())


def resolve(api, repository, repository_dir, run_id=None, expected_sha=None):
    run = select_run(api, repository, run_id, expected_sha)
    has_tag = verify_commit(run["head_sha"], repository_dir)
    artifact = select_artifact(api, run)
    return {
        "head-sha": run["head_sha"],
        "run-id": str(run["id"]),
        "artifact-id": str(artifact["id"]),
        "has-tag": str(has_tag).lower(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", type=int, help="Calling build run; omitted selects latest successful main build")
    parser.add_argument("--sha", help="Expected commit of the calling build")
    args = parser.parse_args()
    if (args.run_id is None) != (args.sha is None):
        parser.error("--run-id and --sha must be supplied together")
    repository = os.environ["GITHUB_REPOSITORY"]
    api = GitHub(repository, os.environ.get("GH_TOKEN", ""))
    result = resolve(api, repository, Path.cwd(), args.run_id, args.sha)
    print(json.dumps(result))
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as stream:
            for key, value in result.items():
                stream.write(f"{key}={value}\n")


if __name__ == "__main__":
    main()
