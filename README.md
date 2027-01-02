# Home Assistant Config

This repo contains a public-safe Home Assistant configuration focused on bedroom occupancy and lighting automations, plus a pytest-based scenario test harness.

## Main Files

- `configuration.yaml`
  - root Home Assistant config for this repo
  - defines `Bedroom Activity`
  - defines `Bedroom Occupancy`
  - defines the occupancy hold timer

- `automations.yaml`
  - bedroom lighting automations
  - occupancy hold timer automation
  - air-quality alert automations

- `tests/`
  - pytest-based Home Assistant scenario tests
  - reads the tracked public-safe repo YAML instead of duplicating config in Python

- `pyproject.toml`
  - Python test project config

- `.python-version`
  - pins the repo to Python 3.14 for the local `uv` workflow

- `uv.lock`
  - lockfile for reproducible Python test dependencies

- `scripts/sanitize_yaml.py`
  - refreshes the tracked public-safe YAML from the ignored local real YAML

## Bedroom Architecture

The bedroom logic uses a two-layer occupancy model:

1. `Bedroom Activity`
   - immediate activity signal
   - currently driven by the raw motion sensor

2. `Bedroom Occupancy`
   - retained room-level occupancy state
   - becomes `on` when there is fresh activity, the TV power entity is on, `grillplats_plug` is on, or the occupancy hold timer is active, regardless of door state
   - the 90-minute hold timer restores its remaining time after Home Assistant restarts; it does not start a new 90-minute countdown
   - if the timer expired while Home Assistant was offline, do not assume a new vacancy event: the safe auto-off rule still requires a witnessed occupancy transition and one uninterrupted minute of known inactivity

This split helps avoid false light-off behavior while still allowing fast light-on behavior.

## Public And Local Config Workflow

- The repo root `configuration.yaml` and `automations.yaml` are the tracked public-safe copies.
- The real local Home Assistant files live under `.local/real/`.
- The public repo ignores `.local/`, and `.local/real/` should be its own private Git clone.
- Before editing `.local/real/configuration.yaml` or `.local/real/automations.yaml`,
  run `uv run python scripts/backup_real_yaml.py` to snapshot them into
  `.local/backups/<timestamp>/`.
- Run `uv run python scripts/sanitize_yaml.py` to refresh the tracked public-safe root files from the ignored local real files.
- After sanitizing, review the tracked changes with `git diff -- configuration.yaml automations.yaml`
  and then run `uv run pytest`.
- The same real ID is mapped to the same fake ID across both YAML files within one sanitize run.

## Private Repo YAML Workflow

The private repo (by default `.local/real/`, or the separate Git clone selected by `HA_PRIVATE_YAML_REPO`) is the source of truth for the real YAML. The public repo contains the sanitized mirror used for review and tests.

For a YAML change:

1. Create a public feature branch and run `uv run python scripts/yaml_flow.py start` to select the matching private feature branch.
2. Back up the private real YAML, edit it, and commit the private changes.
3. Run `uv run python scripts/yaml_flow.py refresh` to regenerate the public mirror. Review the public diff and run local parity and the full pytest suite:

   ```bash
   uv run python scripts/check_yaml_parity.py --public-repo . --private-repo "${HA_PRIVATE_YAML_REPO:-.local/real}"
   uv run pytest
   ```

4. Commit the public changes. With both matching feature branches clean and the repository origins reviewed, prepare the exact private promotion binding:

   ```bash
   uv run python scripts/yaml_flow.py push-private-branch --bind-for-auto-sync \
     --public-url "$HA_PUBLIC_REPO_URL" --private-url "$HA_PRIVATE_REPO_URL"
   ```

   Set these shell variables to the canonical GitHub repository URLs that you have reviewed. An existing owner-reviewed SSH alias requires the corresponding explicit `--public-origin` or `--private-origin` argument. The command verifies exact base/head commits and YAML parity and publishes the private feature branch and exact owner-created binding tag. Running `push-private-branch` without `--bind-for-auto-sync` is the legacy branch-only path and does **not** prepare automatic sync.

5. Push the exact reviewed public branch, open its PR, and merge YAML changes using a merge commit (not squash or rebase). Code-only changes need no private YAML promotion.
6. The private repository's **Verify and Sync Private YAML** action discovers and verifies the bound public merge before fast-forwarding private `main`. With scheduling enabled, it checks hourly at minute `:17`; to sync sooner, manually select **Run workflow** in the private repo on `main`, with no inputs. GitHub may delay scheduled runs. Review any failed run instead of assuming the private repo was updated.

`start` switches or creates the matching private branch without editing the public YAML. `refresh` regenerates the public YAML from the current private working tree and refuses to overwrite tracked local public YAML edits or follow YAML symlinks. It preserves existing masks without rewriting only when the exact working-tree bytes of both pairs match their locally cached origin/main snapshots, and the latest public mirror-changing merge has an exact owner binding to that private main with verified parity. An absent or stale local binding uses the usual sanitizer path. Normal publication still verifies the actual remote refs and exact binding. The owner binding flow requires both matching feature branches to be clean and refuses to overwrite a different existing promotion binding.

The trusted private workflow uses the owner-pinned public verifier revision, an exact verified starting pair and the private repo's scoped GitHub token. It is installed separately in the private repo from `scripts/private_sync_workflow_template.yml`. The template documents the required owner-reviewed **private** repository variables, including `HA_SYNC_SCHEDULE_ENABLED`. Do not configure a GitHub App, PAT, or private access secrets in the public repo for this flow.

Synchronization updates the Git repository only; it does not deploy or reload the live Home Assistant VM. Verify and activate production changes separately.

## Public CI And YAML Parity

`.github/workflows/yaml-parity.yml` is named **Public YAML Checks**. It checks the public mirror file integrity and known sensitive-identifier patterns on PRs using read-only public repository access. It neither accesses the private repository nor proves YAML parity or runtime behavior. A green public check alone does not confirm private sync or a safe Home Assistant deployment.

Use the local parity command above before merging YAML changes; it sanitizes the private pair and canonicalizes randomized mask values before comparison. If the mirror is stale, regenerate it with `yaml_flow.py refresh`, review, retest and commit the public pair. Prepare a new exact binding for the final reviewed commit before merging. The separate trusted private action verifies the exact bound merge and pair before synchronization.

## Test Setup

The repo uses:

- `uv` for Python/runtime and environment management
- Python 3.14
- `pytest`
- `pytest-homeassistant-custom-component`

The tests are closer to mocked integration tests than tiny unit tests:
- they boot the relevant Home Assistant components
- load tracked public-safe config from the repo YAML
- fake entity states and service calls
- assert behavior

## Running Tests

```bash
uv sync --group dev
uv run pytest
```
