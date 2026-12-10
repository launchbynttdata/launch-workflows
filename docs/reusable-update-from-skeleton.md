# Update Repository from Skeleton

Keeps a repository in sync with its upstream [Copier](https://copier.readthedocs.io/) skeleton template. When triggered, the workflow runs `copier update` (or `copier recopy`) against the repository, detects changes, validates them with pre-commit, and opens a pull request with the result.

```mermaid
flowchart TD
  A[Workflow Triggered] --> P{pr-review-policy?}
  P -- Read fails, missing or invalid --> PF[Fail without a PR]
  P -- codeowner-review-automerge --> PS[Skip: the central job updates it]
  P -- Any other value --> B[Install asdf tools]
  B --> S{Reviewed release selected?}
  S -- No --> X[Fail without a PR]
  S -- Yes --> C[Run copier update/recopy]
  C --> D{Changes detected?}
  D -- No --> E[Done]
  D -- Yes --> F{Merge conflicts?}
  F -- Yes --> G[Create PR requiring manual review]
  F -- No --> H[Run all pre-commit checks]
  H --> I[Create PR with auto-merge]
```

## Behavior

0. **Enrolment check** — A first job reads the repository's custom properties with the workflow's own token. If `pr-review-policy` is `codeowner-review-automerge`, the repository gets skeleton updates from a central job instead, so the workflow stops there and says so in the run summary; it doesn't mint the app token or run anything from the repository, and that includes a requested recopy. If the properties can't be read, or `pr-review-policy` is missing or not a single text value, the run fails, so an API outage shows up as a failed run rather than quietly stopping updates. The properties read here are also what the later steps use for `prerelease`.
1. **Tool installation** — Installs tools defined in the repository's `.tool-versions` file via asdf (with caching), then installs Copier and pre-commit via uv.
2. **Release selection** — Before copier runs, `.github/scripts/select-skeleton-ref.py` reads `.copier-answers.yml` with a YAML parser, as copier does, and checks that `_src_path` names the official skeleton and that the recorded `_commit` is a version tag on the skeleton's `main` branch. It then picks the newest version tag on `main` (including prereleases when the repository's `prerelease` custom property is `true`) and never moves to an older version than the one recorded. The answers file must give every key only once, with top-level keys in printable ASCII, and the same `_src_path` and `_commit` when read line by line, so what a person reads in it is what copier uses. A recopy doesn't render the recorded version, so it doesn't check `_commit`; that's how a repository whose recorded version fails the check is repaired. It still won't move to an older release than a recorded version that is a version tag on `main`. If any check fails, the workflow fails without opening a pull request.
3. **Copier update** — Runs `copier update --defaults --trust --vcs-ref <selected tag>` to apply that release. If the repository's `prerelease` custom property is `true`, the `--prereleases` flag is added as well.
4. **Recopy mode** — When `recopy` is set to `true`, the release is selected the same way, then `copier recopy --defaults --trust --vcs-ref <selected tag> --overwrite` runs instead and overwrites all templated files. Recopy PRs always require manual review.
5. **Pre-commit validation** — If a `.pre-commit-config.yaml` exists, validation runs in two phases:
   - First, `check-merge-conflict` runs against all files. If merge conflict markers are found, the PR is flagged for manual review.
   - If no conflicts are found, all pre-commit hooks run against all files. Any automatic fixes (formatting, trailing whitespace, etc.) are included in the resulting commit.
6. **Pull request creation**:
   - If pre-commit passes and recopy is not enabled, a PR titled `chore: update from skeleton` is created with auto-merge enabled.
   - If pre-commit fails (merge conflicts) or recopy is enabled, a PR titled `fix: update from skeleton` is created and flagged for manual review. Any files with merge conflict markers are listed in the PR body.

## Usage

Add the following workflow to your repository (suggested name: `.github/workflows/update-from-skeleton.yml`):

```yaml
name: Update from Skeleton

on:
  schedule:
    - cron: "0 6 * * 1" # Weekly on Monday at 6:00 UTC
  workflow_dispatch:
    inputs:
      recopy:
        description: "Perform a full recopy instead of an incremental update"
        type: boolean
        default: false

permissions:
  contents: write
  pull-requests: write

jobs:
  update-from-skeleton:
    name: Update from Skeleton
    permissions:
      contents: write
      pull-requests: write
    uses: launchbynttdata/launch-workflows/.github/workflows/reusable-update-from-skeleton.yml@ref
    with:
      recopy: ${{ github.event.inputs.recopy == 'true' }}
    secrets: inherit
```

Be sure you replace `ref` with an appropriate ref to this repository.

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `recopy` | Perform a full recopy instead of an incremental update. Overwrites all templated files and re-runs tasks defined in `copier.yml`. The resulting PR will require manual review. | No | `false` |
| `skeleton_update_app_id` | The GitHub App ID of the app used for authentication when pushing updates. | No | `${{ vars.LAUNCH_SKELETON_UPDATE_APP_ID }}` |

## Required Secrets and Variables

| Name | Type | Description |
|------|------|-------------|
| `LAUNCH_SKELETON_UPDATE_APP_ID` | Variable | The GitHub App ID for the skeleton update app. |
| `LAUNCH_SKELETON_UPDATE_KEY` | Secret | The private key for the skeleton update app. |

The GitHub App must be installed on the repository with permissions to read and write code and create pull requests.
