# Publishing packages to PyPI

Symphony's GitHub Actions workflows publish four distributions: `symphony-core`, `symphony-harness`, `symphony-code`, and `core-server`. The workspace-only `symphony-browser` package is not included.

## One-time trusted-publisher setup

On PyPI, sign in and open **Account settings → Publishing**. Add a GitHub pending publisher for each package. The publisher configuration must match the workflow exactly:

| Field | Value |
| --- | --- |
| PyPI project name | `symphony-core`, `symphony-harness`, `symphony-code`, or `core-server` (one publisher per package) |
| Owner | `Sarthakischauhan` |
| Repository | `symphony` |
| Workflow name | `publish-core.yml` for `symphony-core`; `publish-harness.yml` for `symphony-harness`; `publish-code.yml` for `symphony-code`; `publish.yml` for `core-server` |
| Environment name | `pypi` |

A pending publisher does not reserve the project name. PyPI creates the project on its first successful matching upload. Check that the names are available before the first release. In GitHub repository settings, create the `pypi` environment and protect it with required reviewers, so any publish job waits for Sarthak's approval before it runs. Do not create or share an API token: the workflow uses OIDC Trusted Publishing.

## First release: 0.0.1

1. Confirm the three pending publishers use their respective workflow filenames from the table and the shared `pypi` environment. The workflow filename differs per package so each pending publisher has a distinct GitHub OIDC identity. Each workflow at `.github/workflows/publish-{core,harness,code}.yml` triggers only when a GitHub Release is **published**.
2. Merge the reviewed release-preparation changes to `main`. They set all three published package versions to `0.0.1` and keep the source-install instructions clear that PyPI availability begins only after a successful upload.
3. Confirm CI passes on `main`. CI builds the same distributions that the publish job will upload. You can also build locally from a clean checkout:

   ```sh
   uv sync --locked --all-packages --dev
   uv run ruff check .
   uv run pytest coding_agent/tests core_ai/tests core_harness/tests core_server/tests browser_agent/tests
   uv build --package symphony-core -o dist
   uv build --package symphony-harness -o dist
   uv build --package symphony-code -o dist  # needs Node.js and npm for the web frontend
   ```

4. Create a GitHub Release for the merged commit with tag `v0.0.1` and publish the release. Do not publish the release until CI has passed and the PyPI publishers and GitHub `pypi` environment are configured. Publishing the release triggers the upload; merely pushing the tag does not.
5. Monitor the `Upload Python Packages to PyPI` workflow in Actions. It builds all three distributions and uses the `pypi` GitHub environment and OIDC to publish them. `skip-existing: true` skips already-uploaded files; it cannot replace a published version, so use new versions for subsequent releases.
6. Verify all three `0.0.1` project pages on PyPI. Version 0.0.1 was published from tag `v0.0.1`; the installation guide may advertise only versions that are actually on PyPI.

## Subsequent releases

Bump package versions in `core_ai/pyproject.toml`, `core_harness/pyproject.toml`, and/or `coding_agent/pyproject.toml` as appropriate, keep dependency constraints consistent, update the changelog, pass CI, and publish a GitHub Release. PyPI versions are immutable.

Package versions advance independently. To publish core alone, use `symphony-core-v<core version>`; the core publisher accepts this tag and the code publisher skips it. Verify the core version on PyPI before publishing code that requires it. For a code release, use `v<symphony-code version>`; the code job verifies that version, and core and harness publish only if their versions also match the tag. The `symphony-code` wheel carries Symphony Web's built frontend: its build runs `npm ci` and `npm run build` in `coding_agent/web-ui`, so the code publisher, `publish.yml` and CI set up Node.js first. There is no separate web asset.

`core-server` releases on its own tag, `core-server-v<core-server version>`. The `publish` job in `publish.yml` publishes it only when the tag matches `core_server/pyproject.toml`, fails on a `core-server-v` tag that does not, and skips every other tag; the code publisher skips `core-server-v` tags. Its first release, 0.0.1, needs a `core-server` pending publisher with workflow `publish.yml` and environment `pypi`. Publish it, and confirm it on PyPI, before a `symphony-code` release depends on it: `symphony-code` requires `core-server>=0.0.1`. Never mark a `core-server-v*` GitHub release as **Latest** (untick "Set as the latest release"): `install.sh` installs the tag of `/releases/latest`, so a core-server release marked Latest breaks `install.sh` for everyone.

The package-specific publisher workflows are [`.github/workflows/publish-core.yml`](../../.github/workflows/publish-core.yml), [`.github/workflows/publish-harness.yml`](../../.github/workflows/publish-harness.yml), and [`.github/workflows/publish-code.yml`](../../.github/workflows/publish-code.yml). [`.github/workflows/publish.yml`](../../.github/workflows/publish.yml) builds all four release distributions for inspection without uploading them, and its `publish` job (environment `pypi`) publishes `core-server` only on a matching `core-server-v` tag. CI mirrors the package build commands. A prepared version number is not evidence that a distribution has been published.

}
