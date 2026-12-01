# Deployment

The `Deployment` workflow publishes the Windows build, translated release notes,
and update metadata. It uses the `production` environment for the publishing job.

## Entry points

- After a successful main push or manually dispatched build, `build.yml` calls
  the reusable workflow. Publication requires a tag on the built commit.
- A standalone manual run of `Deployment` selects the latest successful main
  build. It can publish an untagged build to the update service; a GitHub Release
  is only published when the selected commit has a tag.

A manually dispatched build is distinct from a standalone manual deployment:
`from-build` identifies the former and keeps its tag requirement intact.

## Source and artifact verification

Before a selected revision executes with deployment secrets, the selection job
loads its tooling from trusted `main` and verifies the selected run's workflow,
repository, source repository, event and commit. Pull-request builds and commits
outside the current main history are rejected, including unmerged commits with
release-like tags.

The selection produces a commit SHA, run ID and immutable artifact ID. Both
pre-deploy and deployment check out that SHA, so the version, CHANGELOG and
packaging scripts belong to the build being published. Artifact download uses
the selected ID instead of performing a second latest-build lookup. Advancing
main or completing a newer build after selection does not change the publication.
Missing, expired, ambiguous or inconsistent artifacts fail the deployment rather
than falling back to a different build. Force-pushed history may require a new
main build before an older artifact can be published.

## Credentials and checks

The calling workflow explicitly passes `GEMINI_API_KEY`, `S3_ENDPOINT_URL`,
`S3_ACCESS_KEY`, `S3_SECRET_KEY` and `S3_BUCKET`. Production environment secrets
can override the corresponding repository values. The publishing job also uses
`GITHUB_TOKEN` with `contents: write` and `actions: read`.

Run the CI helper tests with:

```sh
python -B -m unittest discover -s .github/scripts -p 'test_*.py'
```

The deployment selector uses only the Python standard library. Its tests cover
source rejection, artifact identity and release consistency when main advances;
they do not upload artifacts, call translation services or publish releases.
