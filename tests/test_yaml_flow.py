from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import yaml_flow


def git(repo_path: Path, *args: str) -> str:
    """Run one git command in one temporary repo."""
    result = subprocess.run(
        ("git", "-C", str(repo_path), *args),
        check=True,
        text=True,
        capture_output=True,
    )
    return result.stdout.strip()


def init_repo(repo_path: Path) -> None:
    """Create one git repo with a local test identity."""
    repo_path.mkdir(parents=True, exist_ok=True)
    git(repo_path, "init", "-b", "main")
    git(repo_path, "config", "user.name", "Test User")
    git(repo_path, "config", "user.email", "test@example.com")


def init_bare_remote(remote_path: Path) -> None:
    """Create one bare remote repo for branch and fetch tests."""
    subprocess.run(
        ("git", "init", "--bare", str(remote_path)),
        check=True,
        text=True,
        capture_output=True,
    )


def commit_all(repo_path: Path, message: str) -> None:
    """Stage and commit all current changes in one test repo."""
    git(repo_path, "add", ".")
    git(repo_path, "commit", "-m", message)


def write_public_yaml(repo_path: Path, configuration_text: str, automations_text: str) -> None:
    """Write the tracked public YAML files used by yaml_flow."""
    (repo_path / "configuration.yaml").write_text(configuration_text, encoding="utf-8")
    (repo_path / "automations.yaml").write_text(automations_text, encoding="utf-8")


def write_private_yaml(repo_path: Path, configuration_text: str, automations_text: str) -> None:
    """Write the real YAML files inside the private repo."""
    (repo_path / "configuration.yaml").write_text(configuration_text, encoding="utf-8")
    (repo_path / "automations.yaml").write_text(automations_text, encoding="utf-8")


def clone_private_remote(remote_path: Path, clone_path: Path) -> None:
    """Clone the private remote and configure the local identity."""
    subprocess.run(
        ("git", "clone", str(remote_path), str(clone_path)),
        check=True,
        text=True,
        capture_output=True,
    )
    git(clone_path, "config", "user.name", "Test User")
    git(clone_path, "config", "user.email", "test@example.com")


def seed_private_remote(
    remote_path: Path,
    seed_path: Path,
    *,
    configuration_text: str,
    automations_text: str,
) -> None:
    """Create the private remote main branch before cloning from it."""
    init_repo(seed_path)
    git(seed_path, "remote", "add", "origin", str(remote_path))
    write_private_yaml(seed_path, configuration_text, automations_text)
    commit_all(seed_path, "seed private main")
    git(seed_path, "push", "-u", "origin", "main")


def seed_public_repo_with_origin(
    public_repo: Path,
    public_remote: Path,
    *,
    configuration_text: str,
    automations_text: str,
) -> None:
    """Create a public repo with origin/main already pushed."""
    init_repo(public_repo)
    git(public_repo, "remote", "add", "origin", str(public_remote))
    write_public_yaml(public_repo, configuration_text, automations_text)
    commit_all(public_repo, "seed public main")
    git(public_repo, "push", "-u", "origin", "main")


def patch_repo_paths(
    monkeypatch: pytest.MonkeyPatch,
    *,
    public_repo: Path,
    private_repo: Path,
) -> None:
    """Point yaml_flow at temporary public and private repos."""
    monkeypatch.setattr(yaml_flow, "REPO_ROOT", public_repo)
    monkeypatch.setattr(yaml_flow, "PUBLIC_CONFIGURATION", public_repo / "configuration.yaml")
    monkeypatch.setattr(yaml_flow, "PUBLIC_AUTOMATIONS", public_repo / "automations.yaml")
    monkeypatch.setattr(yaml_flow, "DEFAULT_PRIVATE_REPO", private_repo)
    monkeypatch.delenv("HA_PRIVATE_YAML_REPO", raising=False)


def test_resolve_private_repo_path_prefers_env_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The env override should win over the default sibling path."""
    private_repo = tmp_path / "custom-private"
    monkeypatch.setenv("HA_PRIVATE_YAML_REPO", str(private_repo))

    assert yaml_flow.resolve_private_repo_path() == private_repo


def test_refresh_rejects_private_repo_path_inside_public_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refresh should fail if the private path is still nested in the public repo."""
    public_repo = tmp_path / "public"
    nested_private_path = public_repo / ".local" / "real"

    init_repo(public_repo)
    write_public_yaml(public_repo, "config: public\n", "automation: public\n")
    commit_all(public_repo, "init public")
    nested_private_path.mkdir(parents=True, exist_ok=True)
    patch_repo_paths(monkeypatch, public_repo=public_repo, private_repo=nested_private_path)

    with pytest.raises(SystemExit, match="own private git clone"):
        yaml_flow.refresh()


def test_refresh_refuses_to_overwrite_dirty_public_yaml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refresh should stop instead of clobbering local tracked YAML edits."""
    public_repo = tmp_path / "public"
    private_remote = tmp_path / "private-remote.git"
    private_seed = tmp_path / "private-seed"
    private_repo = tmp_path / "private"

    init_repo(public_repo)
    write_public_yaml(public_repo, "config: public\n", "automation: public\n")
    commit_all(public_repo, "init public")

    init_bare_remote(private_remote)
    seed_private_remote(
        private_remote,
        private_seed,
        configuration_text="config: real\n",
        automations_text="automation: real\n",
    )
    clone_private_remote(private_remote, private_repo)

    write_public_yaml(public_repo, "config: changed locally\n", "automation: public\n")
    patch_repo_paths(monkeypatch, public_repo=public_repo, private_repo=private_repo)

    with pytest.raises(SystemExit, match="before running yaml_flow refresh"):
        yaml_flow.refresh()


def test_refresh_uses_private_working_tree_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Refresh should mirror uncommitted private edits, not only committed state."""
    public_repo = tmp_path / "public"
    private_remote = tmp_path / "private-remote.git"
    private_seed = tmp_path / "private-seed"
    private_repo = tmp_path / "private"

    init_repo(public_repo)
    write_public_yaml(public_repo, "mode: old\n", "alias: old\n")
    commit_all(public_repo, "init public")

    init_bare_remote(private_remote)
    seed_private_remote(
        private_remote,
        private_seed,
        configuration_text="mode: before\nnotify_target: notify.mobile_app_synthetic_fixture\n",
        automations_text="- alias: before\n",
    )
    clone_private_remote(private_remote, private_repo)

    write_private_yaml(
        private_repo,
        "mode: after\nnotify_target: notify.mobile_app_synthetic_fixture\n",
        "- alias: after\n",
    )
    patch_repo_paths(monkeypatch, public_repo=public_repo, private_repo=private_repo)

    yaml_flow.refresh()

    configuration_text = (public_repo / "configuration.yaml").read_text(encoding="utf-8")
    automations_text = (public_repo / "automations.yaml").read_text(encoding="utf-8")
    output = capsys.readouterr().out

    assert "mode: after" in configuration_text
    assert "- alias: after" in automations_text
    assert "notify.mobile_app_synthetic_fixture" not in configuration_text
    assert "Private repo state: dirty" in output
    assert "Changed public YAML:" in output
    assert "- configuration.yaml" in output
    assert "- automations.yaml" in output



@pytest.mark.parametrize("case", [
    "unchanged", "trailing_code", "private_identity_edit", "private_identity_commit",
    "missing_binding", "stale_binding", "public_mirror_edit", "private_symlink", "public_symlink",
])
def test_refresh_preserves_masks_only_with_exact_bound_baseline(
    case, tmp_path, monkeypatch, capsys
):
    from check_yaml_parity import parity_mismatches

    public = tmp_path / "public"
    private = tmp_path / "private"
    init_repo(public)
    init_repo(private)
    config = "notify_target: notify.mobile_app_synthetic_original\n"
    old_auto = "- alias: old\n"
    new_auto = "- alias: new\n"
    write_private_yaml(private, config, old_auto)
    commit_all(private, "private base")
    original = git(private, "rev-parse", "HEAD")
    patch_repo_paths(monkeypatch, public_repo=public, private_repo=private)
    yaml_flow.sanitize_from_private_repo(private)
    commit_all(public, "public base")

    git(public, "switch", "-c", "feature")
    git(private, "switch", "-c", "feature")
    write_private_yaml(private, config, new_auto)
    commit_all(private, "private feature")
    target = git(private, "rev-parse", "HEAD")
    yaml_flow.sanitize_from_private_repo(private)
    commit_all(public, "public feature")
    feature = git(public, "rev-parse", "HEAD")
    git(public, "switch", "main")
    git(public, "merge", "--no-ff", "feature", "-m", "reviewed mirror promotion")
    git(private, "switch", "main")
    git(private, "merge", "--ff-only", "feature")

    if case != "missing_binding":
        git(private, "tag", "ha-sync/" + feature, original if case == "stale_binding" else target)
    if case == "trailing_code":
        (public / "code.txt").write_text("code-only change")
        commit_all(public, "trailing code")
    git(public, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(private, "update-ref", "refs/remotes/origin/main", "HEAD")

    if case.startswith("private_identity"):
        # Same canonical redaction and behavior, but a different real device
        # must still produce an actual mirror edit and require a new binding.
        write_private_yaml(private, config.replace("original", "replacement"), new_auto)
        assert parity_mismatches(public, private) == []
        if case.endswith("commit"):
            commit_all(private, "replace identity")
    if case == "public_mirror_edit":
        write_public_yaml(public, "mode: unrelated\n", new_auto)
        commit_all(public, "local public change")
    if case in ("private_symlink", "public_symlink"):
        repo = private if case == "private_symlink" else public
        original_text = (repo / "configuration.yaml").read_text()
        (repo / "configuration.yaml").unlink()
        target_file = tmp_path / "synthetic_config"
        target_file.write_text(original_text)
        (repo / "configuration.yaml").symlink_to(target_file)
        if case == "public_symlink":
            commit_all(public, "committed public symlink")

    before = tuple((public / f).read_bytes() for f in ("configuration.yaml", "automations.yaml"))
    # Use a spy rather than relying on random new masks to differ.
    called = []
    real_sanitize = yaml_flow.sanitize_from_private_repo
    def sanitize(repo):
        called.append(repo)
        real_sanitize(repo)
    monkeypatch.setattr(yaml_flow, "sanitize_from_private_repo", sanitize)
    if case in ("private_symlink", "public_symlink"):
        with pytest.raises(SystemExit, match="regular non-symlink files"):
            yaml_flow.refresh()
        assert called == []
        assert target_file.read_text() == original_text
        assert tuple((public / f).read_bytes() for f in ("configuration.yaml", "automations.yaml")) == before
        return

    yaml_flow.refresh()
    after = tuple((public / f).read_bytes() for f in ("configuration.yaml", "automations.yaml"))

    if case in ("unchanged", "trailing_code"):
        assert called == []
        assert before == after
        assert "exact private source and bound public baseline verified locally" in capsys.readouterr().out
    else:
        assert called == [private]
        assert parity_mismatches(public, private) == []
        assert b"synthetic_replacement" not in after[0]
        assert after != before

def test_start_creates_private_branch_from_origin_main_without_rewriting_public_yaml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Start should create the matching private branch from private origin/main."""
    public_repo = tmp_path / "public"
    private_remote = tmp_path / "private-remote.git"
    private_seed = tmp_path / "private-seed"
    private_repo = tmp_path / "private"
    branch_name = "feature/private-yaml-workflow"

    init_repo(public_repo)
    write_public_yaml(public_repo, "mode: public\n", "- alias: public\n")
    commit_all(public_repo, "init public")
    git(public_repo, "switch", "-c", branch_name)

    init_bare_remote(private_remote)
    seed_private_remote(
        private_remote,
        private_seed,
        configuration_text="mode: start\nnotify_target: notify.mobile_app_synthetic_fixture\n",
        automations_text="- alias: start\n",
    )
    clone_private_remote(private_remote, private_repo)
    patch_repo_paths(monkeypatch, public_repo=public_repo, private_repo=private_repo)

    yaml_flow.start()

    configuration_text = (public_repo / "configuration.yaml").read_text(encoding="utf-8")
    automations_text = (public_repo / "automations.yaml").read_text(encoding="utf-8")
    output = capsys.readouterr().out

    assert git(private_repo, "branch", "--show-current") == branch_name
    assert git(private_repo, "rev-parse", branch_name) == git(private_repo, "rev-parse", "origin/main")
    assert configuration_text == "mode: public\n"
    assert automations_text == "- alias: public\n"
    assert f"Ready on branch {branch_name}." in output
    assert "Private repo state: clean" in output
    assert "Private branch is ready." in output


def test_start_tracks_existing_remote_branch_when_local_branch_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Start should track a matching remote branch instead of forking a new one."""
    public_repo = tmp_path / "public"
    private_remote = tmp_path / "private-remote.git"
    private_seed = tmp_path / "private-seed"
    private_repo = tmp_path / "private"
    branch_name = "feature/existing-remote"

    init_repo(public_repo)
    write_public_yaml(public_repo, "mode: public\n", "- alias: public\n")
    commit_all(public_repo, "init public")
    git(public_repo, "switch", "-c", branch_name)

    init_bare_remote(private_remote)
    seed_private_remote(
        private_remote,
        private_seed,
        configuration_text="mode: main\n",
        automations_text="- alias: main\n",
    )
    git(private_seed, "switch", "-c", branch_name)
    write_private_yaml(
        private_seed,
        "mode: remote-branch\n",
        "- alias: remote-branch\n",
    )
    commit_all(private_seed, "add remote branch content")
    git(private_seed, "push", "-u", "origin", branch_name)

    clone_private_remote(private_remote, private_repo)
    patch_repo_paths(monkeypatch, public_repo=public_repo, private_repo=private_repo)

    yaml_flow.start()

    assert git(private_repo, "branch", "--show-current") == branch_name
    assert git(private_repo, "rev-parse", branch_name) == git(private_repo, "rev-parse", f"origin/{branch_name}")


def remote_branch_exists(remote_path: Path, branch_name: str) -> bool:
    """Return True if a bare remote currently has one branch head."""
    result = subprocess.run(
        ("git", "ls-remote", "--heads", str(remote_path), branch_name),
        check=True,
        text=True,
        capture_output=True,
    )
    return bool(result.stdout.strip())


def test_push_private_branch_pushes_matching_private_branch_for_yaml_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Push-private-branch should publish the matching private branch when it has real work."""
    public_repo = tmp_path / "public"
    public_remote = tmp_path / "public-remote.git"
    private_remote = tmp_path / "private-remote.git"
    private_seed = tmp_path / "private-seed"
    private_repo = tmp_path / "private"
    branch_name = "feature/paired-yaml-change"

    init_bare_remote(public_remote)
    seed_public_repo_with_origin(
        public_repo,
        public_remote,
        configuration_text="mode: public-main\n",
        automations_text="- alias: public-main\n",
    )
    git(public_repo, "switch", "-c", branch_name)
    write_public_yaml(public_repo, "mode: sanitized-branch\n", "- alias: sanitized-branch\n")
    commit_all(public_repo, "public yaml branch change")

    init_bare_remote(private_remote)
    seed_private_remote(
        private_remote,
        private_seed,
        configuration_text="mode: real-main\nnotify_target: notify.mobile_app_synthetic_fixture\n",
        automations_text="- alias: real-main\n",
    )
    clone_private_remote(private_remote, private_repo)
    patch_repo_paths(monkeypatch, public_repo=public_repo, private_repo=private_repo)

    yaml_flow.start()
    capsys.readouterr()

    write_private_yaml(
        private_repo,
        "mode: real-branch\nnotify_target: notify.mobile_app_synthetic_fixture\n",
        "- alias: real-branch\n",
    )
    commit_all(private_repo, "private yaml branch change")

    yaml_flow.push_private_branch()

    git(private_repo, "fetch", "origin")
    output = capsys.readouterr().out

    assert remote_branch_exists(private_remote, branch_name)
    assert git(private_repo, "rev-parse", branch_name) == git(private_repo, "rev-parse", f"origin/{branch_name}")
    assert "Pushing private branch..." in output
    assert "Private branch pushed." in output
    assert "The matching private branch is ready for YAML parity." in output
    assert "Push the public branch and create the public pull request manually." in output


def test_push_private_branch_noops_for_public_only_branch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Push-private-branch should succeed without pushing when there is no private diff."""
    public_repo = tmp_path / "public"
    public_remote = tmp_path / "public-remote.git"
    private_remote = tmp_path / "private-remote.git"
    private_seed = tmp_path / "private-seed"
    private_repo = tmp_path / "private"
    branch_name = "feature/public-only-docs"

    init_bare_remote(public_remote)
    seed_public_repo_with_origin(
        public_repo,
        public_remote,
        configuration_text="mode: public-main\n",
        automations_text="- alias: public-main\n",
    )
    git(public_repo, "switch", "-c", branch_name)
    (public_repo / "README.md").write_text("docs change\n", encoding="utf-8")
    commit_all(public_repo, "public-only change")

    init_bare_remote(private_remote)
    seed_private_remote(
        private_remote,
        private_seed,
        configuration_text="mode: real-main\n",
        automations_text="- alias: real-main\n",
    )
    clone_private_remote(private_remote, private_repo)
    patch_repo_paths(monkeypatch, public_repo=public_repo, private_repo=private_repo)

    yaml_flow.start()
    capsys.readouterr()

    yaml_flow.push_private_branch()

    output = capsys.readouterr().out

    assert not remote_branch_exists(private_remote, branch_name)
    assert f"Private branch {branch_name} has no commits ahead of origin/main." in output
    assert "No private sync is needed for this branch." in output
    assert "Push the public branch and create the public pull request manually." in output


def test_push_private_branch_refreshes_public_origin_main_before_branch_decision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Push-private-branch should refresh public origin/main before it decides a PR is needed."""
    public_repo = tmp_path / "public"
    public_remote = tmp_path / "public-remote.git"
    private_remote = tmp_path / "private-remote.git"
    private_seed = tmp_path / "private-seed"
    private_repo = tmp_path / "private"
    branch_name = "feature/already-merged"

    init_bare_remote(public_remote)
    seed_public_repo_with_origin(
        public_repo,
        public_remote,
        configuration_text="mode: public-main\n",
        automations_text="- alias: public-main\n",
    )
    git(public_repo, "switch", "-c", branch_name)
    (public_repo / "README.md").write_text("feature branch change\n", encoding="utf-8")
    commit_all(public_repo, "feature change")
    git(public_repo, "push", "origin", f"{branch_name}:main")

    init_bare_remote(private_remote)
    seed_private_remote(
        private_remote,
        private_seed,
        configuration_text="mode: real-main\n",
        automations_text="- alias: real-main\n",
    )
    clone_private_remote(private_remote, private_repo)
    patch_repo_paths(monkeypatch, public_repo=public_repo, private_repo=private_repo)

    yaml_flow.start()

    with pytest.raises(SystemExit, match="There is nothing to prepare for a public pull request."):
        yaml_flow.push_private_branch()


@pytest.mark.parametrize("apply", [False, True])
def test_sync_private_cli_default_read_only_and_explicit_apply(monkeypatch,capsys,apply):
    from types import SimpleNamespace
    calls=[]
    class FakeFlow:
        def sync(self,ref,*,apply):
            calls.append((ref,apply))
            return SimpleNamespace(already_synchronized=apply)
    argv=["sync-private","--branch","feature/test","--public-url","https://github.com/synthetic/public.git",
          "--private-url","git@github.com:synthetic/private.git","--private-path","/synthetic/private"]
    yaml_flow.main(argv+(["--apply"] if apply else []),sync_flow=FakeFlow())
    assert calls==[("refs/heads/feature/test",apply)]
    assert ("Dry-run" in capsys.readouterr().out) is not apply


def test_sync_private_requires_explicit_binding():
    with pytest.raises(SystemExit):
        yaml_flow.parse_args(["sync-private","--branch","feature/test"])


def test_sync_private_rejects_invalid_branch_before_flow():
    class FakeFlow:
        def sync(self,*args,**kwargs):
            raise AssertionError("Invalid branch cannot reach sync")
    with pytest.raises(SystemExit,match="feature reference"):
        yaml_flow.main(["sync-private","--branch","main","--public-url","https://github.com/synthetic/public.git",
                        "--private-url","git@github.com:synthetic/private.git","--private-path","/synthetic/private"],sync_flow=FakeFlow())


# Owner binding tests use local synthetic remotes; only exact reviewed alias
# strings are translated in the fake runner, never any actual GitHub request.
OWNER_PUBLIC = "https://github.com/synthetic/public.git"
OWNER_PRIVATE = "https://github.com/synthetic/private.git"
OWNER_PUBLIC_ALIAS = "git@synthetic-alias:synthetic/public.git"
OWNER_PRIVATE_ALIAS = "git@synthetic-alias:synthetic/private.git"


@pytest.fixture
def owner_pair(tmp_path,monkeypatch):
    from types import SimpleNamespace
    public=tmp_path.resolve()/"public"; private=tmp_path.resolve()/"private"
    public_remote=tmp_path.resolve()/"public.git"; private_remote=tmp_path.resolve()/"private.git"
    init_bare_remote(public_remote); init_bare_remote(private_remote)
    seed_public_repo_with_origin(public,public_remote,configuration_text="mode: before\n",automations_text="- alias: before\n")
    seed_private_remote(private_remote,tmp_path/"seed",configuration_text="mode: before\n",automations_text="- alias: before\n")
    clone_private_remote(private_remote,private)
    branch="feature/owner-binding"
    git(public,"switch","-c",branch)
    git(private,"switch","-c",branch,"origin/main")
    for repo in (public,private):
        write_public_yaml(repo,"mode: after\n","- alias: after\n"); commit_all(repo,"synthetic mirror change")
    patch_repo_paths(monkeypatch,public_repo=public,private_repo=private)
    real=yaml_flow.run_git
    case=SimpleNamespace(public=public,private=private,public_remote=public_remote,private_remote=private_remote,
        branch=branch,public_head=git(public,"rev-parse","HEAD"),private_head=git(private,"rev-parse","HEAD"),calls=[],wrong_origin=None,risky_names="",after_branch=None)
    def run(repo,url,*args,allowed=(0,)):
        case.calls.append((repo,args))
        alias,remote=(OWNER_PUBLIC_ALIAS,public_remote) if repo==public else (OWNER_PRIVATE_ALIAS,private_remote)
        assert url==alias
        if "--name-only" in args: return case.risky_names if repo==private else ""
        if args[:2]==("config","--local") and args[-1]=="remote.origin.url": return alias
        if args[:2]==("remote","get-url"):
            return case.wrong_origin if repo==private and case.wrong_origin is not None else alias
        if alias in args:
            result=real(repo,*(str(remote) if arg==alias else arg for arg in args))
            if "push" in args and repo==private and args[-1].endswith(":refs/heads/"+branch) and case.after_branch:
                case.after_branch()
            return result
        return real(repo,*args)
    monkeypatch.setattr(yaml_flow,"owner_git",run)
    return case


def bound_prepare():
    return yaml_flow.push_private_branch(bind_for_auto_sync=True,public_url=OWNER_PUBLIC,private_url=OWNER_PRIVATE,
                                         public_origin=OWNER_PUBLIC_ALIAS,private_origin=OWNER_PRIVATE_ALIAS)


def test_explicit_owner_binding_exact_private_only_and_idempotent(owner_pair,capsys):
    case=owner_pair
    bound_prepare()
    tag="refs/tags/ha-sync/"+case.public_head
    assert git(case.private_remote,"rev-parse",tag)==case.private_head
    assert git(case.private_remote,"rev-parse","refs/heads/"+case.branch)==case.private_head
    assert git(case.public_remote,"for-each-ref","--format=%(refname)","refs/tags")==""
    pushes=[(repo,args) for repo,args in case.calls if "push" in args]
    assert len(pushes)==2 and all(repo==case.private and OWNER_PRIVATE_ALIAS in args for repo,args in pushes)
    assert pushes[-1][1][-1]==case.private_head+":"+tag
    assert all(not any(a.startswith("--force") for a in args) for _,args in pushes)
    assert case.private_head not in capsys.readouterr().out
    bound_prepare()
    assert len([(repo,args) for repo,args in case.calls if "push" in args])==2


def test_owner_binding_conflict_never_overwrites(owner_pair):
    case=owner_pair; tag="refs/tags/ha-sync/"+case.public_head
    old=git(case.private_remote,"rev-parse","refs/heads/main")
    git(case.private_remote,"update-ref",tag,old)
    with pytest.raises(SystemExit,match="never overwrite"): bound_prepare()
    assert git(case.private_remote,"rev-parse",tag)==old
    assert not any("push" in args for _,args in case.calls)


def test_owner_binding_refuses_effective_origin_mismatch_before_network(owner_pair):
    case=owner_pair; case.wrong_origin=OWNER_PUBLIC_ALIAS
    with pytest.raises(SystemExit,match="origin differs"): bound_prepare()
    assert not any("fetch" in args or "ls-remote" in args or "push" in args for _,args in case.calls)


@pytest.mark.parametrize("name",["core.sshcommand","url.https://evil.invalid/.insteadof","http.extraheader","include.path","includeif.gitdir:synthetic.path"])
def test_owner_binding_rejects_risky_config_before_network(owner_pair,name):
    owner_pair.risky_names=name
    with pytest.raises(SystemExit,match="Unexpected owner Git"): bound_prepare()
    assert not any(any(op in args for op in ("fetch","ls-remote","push")) for _,args in owner_pair.calls)


def test_owner_git_strips_hostile_ambient_environment_without_running_git(monkeypatch,tmp_path):
    from types import SimpleNamespace
    for key in ("GIT_CONFIG_COUNT","GIT_CONFIG_KEY_0","GIT_CONFIG_VALUE_0","GIT_TRACE","GIT_DIR","GIT_WORK_TREE","GIT_SSH_COMMAND","GIT_ASKPASS","HTTP_PROXY","GITHUB_TOKEN","OPENAI_API_KEY"):
        monkeypatch.setenv(key,"synthetic hostile")
    monkeypatch.setenv("SSH_AUTH_SOCK","/synthetic/agent")
    monkeypatch.setenv("PATH","/synthetic/hostile-path")
    seen=[]
    def fake(argv,**kwargs):
        seen.append((argv,kwargs)); return SimpleNamespace(returncode=0,stdout="ok\n")
    monkeypatch.setattr(yaml_flow.subprocess,"run",fake)
    for command in ("fetch","push"):
        assert yaml_flow.owner_git(tmp_path,OWNER_PRIVATE_ALIAS,command)=="ok"
    for argv,kw in seen:
        assert argv[0]=="/usr/bin/git" and kw["env"]["PATH"]=="/usr/bin:/bin"
        env=kw["env"]
        assert "HostName=github.com" in env["GIT_SSH_COMMAND"] and "StrictHostKeyChecking=yes" in env["GIT_SSH_COMMAND"]
        assert env["SSH_AUTH_SOCK"]=="/synthetic/agent" and env["GIT_ALLOW_PROTOCOL"]=="ssh"
        assert "synthetic hostile" not in env.values()
        assert all(k not in env for k in ("GIT_CONFIG_COUNT","GIT_CONFIG_KEY_0","GIT_CONFIG_VALUE_0","GIT_TRACE","GIT_DIR","GIT_WORK_TREE","GIT_ASKPASS","HTTP_PROXY","GITHUB_TOKEN","OPENAI_API_KEY"))


@pytest.mark.parametrize("actual",["git@synthetic-alias:synthetic/public.git","https://evil.invalid/synthetic/private.git","https://token@github.com/synthetic/private.git","unknown/path.git"])
def test_owner_binding_refuses_invalid_explicit_alias(actual):
    from yaml_sync_proof import ProofError
    with pytest.raises(ProofError): yaml_flow.reviewed_owner_origin(OWNER_PRIVATE,actual)


def test_owner_binding_head_changes_before_tag_never_publishes(owner_pair):
    case=owner_pair
    def race():
        (case.public/"README.md").write_text("new synthetic commit"); commit_all(case.public,"new public head")
    case.after_branch=race
    with pytest.raises(SystemExit,match="preparation changed"): bound_prepare()
    assert git(case.private_remote,"for-each-ref","--format=%(refname)","refs/tags")==""
    assert len([(repo,args) for repo,args in case.calls if "push" in args])==1


def test_owner_binding_requires_distinct_explicit_identities(owner_pair):
    with pytest.raises(SystemExit,match="distinct reviewed"):
        yaml_flow.push_private_branch(bind_for_auto_sync=True,public_url=OWNER_PRIVATE,private_url=OWNER_PRIVATE)
    assert not any("fetch" in args or "push" in args for _,args in owner_pair.calls)


def test_owner_no_input_action_cli(monkeypatch,capsys):
    from types import SimpleNamespace
    monkeypatch.setattr("yaml_sync_github.run_discovered_workflow_sync",lambda:SimpleNamespace(already_synchronized=True))
    yaml_flow.main(["discover-private-action"])
    assert "no outstanding private update" in capsys.readouterr().out
    with pytest.raises(SystemExit): yaml_flow.parse_args(["discover-private-action","--apply"])
