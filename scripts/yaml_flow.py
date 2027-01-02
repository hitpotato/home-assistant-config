from __future__ import annotations

import argparse
import os
import re
import subprocess
from pathlib import Path

from sanitize_yaml import sanitize_yaml_pair


REPO_ROOT = Path(__file__).resolve().parents[1]
PUBLIC_CONFIGURATION = REPO_ROOT / "configuration.yaml"
PUBLIC_AUTOMATIONS = REPO_ROOT / "automations.yaml"
DEFAULT_PRIVATE_REPO = REPO_ROOT / ".local" / "real"
MAIN_BRANCH = "main"
PRIVATE_CONFIGURATION = "configuration.yaml"
PRIVATE_AUTOMATIONS = "automations.yaml"


def run_git(repo_path: Path, *args: str) -> str:
    """Run one git command and return stripped stdout."""
    result = subprocess.run(
        ("git", "-C", str(repo_path), *args),
        check=True,
        text=True,
        capture_output=True,
    )
    return result.stdout.strip()


def git_toplevel(repo_path: Path) -> Path:
    """Return the resolved working-tree root for one git repo path."""
    return Path(run_git(repo_path, "rev-parse", "--show-toplevel")).resolve()


def resolve_private_repo_path() -> Path:
    """Return the private repo path from env, or the sibling default."""
    override = os.environ.get("HA_PRIVATE_YAML_REPO")
    return Path(override).expanduser() if override else DEFAULT_PRIVATE_REPO


def current_branch(repo_path: Path, repo_label: str) -> str:
    """Return the current branch name for one repo."""
    branch = run_git(repo_path, "branch", "--show-current")
    if not branch:
        raise SystemExit(f"Could not determine the current {repo_label} branch.")
    return branch


def current_public_branch() -> str:
    """Return the current branch name in the public repo."""
    return current_branch(REPO_ROOT, "public")


def ensure_repo_exists(repo_path: Path) -> None:
    """Fail early if the target repo path is missing or not a separate git repo."""
    if not repo_path.exists():
        raise SystemExit(
            f"Private repo not found: {repo_path}\n"
            "Set HA_PRIVATE_YAML_REPO or clone the private repo into .local/real."
        )

    try:
        private_git_root = git_toplevel(repo_path)
    except subprocess.CalledProcessError as error:
        raise SystemExit(f"Path is not a git repo: {repo_path}") from error

    public_git_root = git_toplevel(REPO_ROOT)
    if private_git_root == public_git_root:
        raise SystemExit(
            f"Private repo path points at the public repo working tree: {repo_path}\n"
            "Make .local/real its own private git clone or set HA_PRIVATE_YAML_REPO to a separate private repo."
        )


def public_yaml_is_dirty() -> bool:
    """Return True if the tracked public YAML files have local changes."""
    status = run_git(
        REPO_ROOT,
        "status",
        "--short",
        "--",
        str(PUBLIC_CONFIGURATION),
        str(PUBLIC_AUTOMATIONS),
    )
    return bool(status)


def changed_public_yaml_paths() -> list[Path]:
    """Return the tracked public YAML files that currently differ from HEAD."""
    status = run_git(
        REPO_ROOT,
        "status",
        "--short",
        "--",
        str(PUBLIC_CONFIGURATION),
        str(PUBLIC_AUTOMATIONS),
    )
    changed_paths: list[Path] = []

    for line in status.splitlines():
        if not line:
            continue
        changed_paths.append(REPO_ROOT / line.split(maxsplit=1)[1])

    return changed_paths


def repo_is_dirty(repo_path: Path) -> bool:
    """Return True if one git repo has any local changes."""
    status = run_git(repo_path, "status", "--short")
    return bool(status)


def repo_has_tracked_changes(repo_path: Path) -> bool:
    """Return True if one git repo has staged or modified tracked files."""
    status = run_git(repo_path, "status", "--short", "--untracked-files=no")
    return bool(status)


def failure_details(error: subprocess.CalledProcessError) -> str:
    """Return the most useful stderr/stdout text from one failed subprocess call."""
    stderr = error.stderr.strip()
    if stderr:
        return stderr

    stdout = error.stdout.strip()
    if stdout:
        return stdout

    return str(error)


def ensure_clean_public_yaml(command_name: str) -> None:
    """Refuse to overwrite dirty tracked public YAML."""
    if public_yaml_is_dirty():
        raise SystemExit(
            "Tracked public YAML has local changes.\n"
            f"Commit, stash, or discard them before running yaml_flow {command_name}."
        )


def print_public_yaml_result() -> None:
    """Print which tracked YAML files changed after one sync operation."""
    changed_paths = changed_public_yaml_paths()

    if not changed_paths:
        print("Public YAML unchanged.")
        return

    print("Changed public YAML:")
    for path in changed_paths:
        print(f"- {path.relative_to(REPO_ROOT)}")


def branch_exists(repo_path: Path, branch_name: str, *, remote: bool = False) -> bool:
    """Return True if one local or remote-tracking branch exists."""
    ref = f"refs/remotes/origin/{branch_name}" if remote else f"refs/heads/{branch_name}"
    result = subprocess.run(
        ("git", "-C", str(repo_path), "show-ref", "--verify", "--quiet", ref),
        check=False,
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


def switch_or_create_private_branch(private_repo: Path, branch_name: str) -> None:
    """Switch to the matching private branch, or create it from private main."""
    run_git(private_repo, "fetch", "origin")

    if branch_exists(private_repo, branch_name):
        run_git(private_repo, "switch", branch_name)
        return

    if branch_exists(private_repo, branch_name, remote=True):
        run_git(private_repo, "switch", "--track", "-c", branch_name, f"origin/{branch_name}")
        return

    run_git(private_repo, "switch", "-c", branch_name, f"origin/{MAIN_BRANCH}")


def private_yaml_paths(private_repo: Path) -> tuple[Path, Path]:
    """Return the real YAML source files in the private repo."""
    return private_repo / PRIVATE_CONFIGURATION, private_repo / PRIVATE_AUTOMATIONS


def sanitize_from_private_repo(private_repo: Path) -> None:
    """Refresh the public mirror from the current private working tree."""
    configuration_source, automations_source = private_yaml_paths(private_repo)
    sanitize_yaml_pair(
        configuration_source=configuration_source,
        automations_source=automations_source,
        configuration_target=PUBLIC_CONFIGURATION,
        automations_target=PUBLIC_AUTOMATIONS,
    )


def push_branch(repo_path: Path, repo_label: str, branch_name: str) -> None:
    """Push one branch to origin and set upstream."""
    try:
        run_git(repo_path, "push", "-u", "origin", branch_name)
    except subprocess.CalledProcessError as error:
        raise SystemExit(
            f"Could not push the {repo_label} branch {branch_name}.\n"
            f"{failure_details(error)}"
        ) from error


def branch_has_commits_over_main(repo_path: Path, branch_name: str) -> bool:
    """Return True when one branch is ahead of origin/main."""
    ahead_count = run_git(
        repo_path,
        "rev-list",
        "--count",
        f"origin/{MAIN_BRANCH}..{branch_name}",
    )
    return ahead_count != "0"


def refresh_origin_main(repo_path: Path, repo_label: str) -> None:
    """Fetch the latest origin/main before making PR decisions."""
    try:
        run_git(repo_path, "fetch", "origin", MAIN_BRANCH)
    except subprocess.CalledProcessError as error:
        raise SystemExit(
            f"Could not refresh {repo_label} origin/{MAIN_BRANCH}.\n"
            f"{failure_details(error)}"
        ) from error


def start() -> None:
    """Create or switch the matching private branch."""
    private_repo = resolve_private_repo_path()
    ensure_repo_exists(private_repo)
    branch_name = current_public_branch()

    switch_or_create_private_branch(private_repo, branch_name)

    print(f"Ready on branch {branch_name}.")
    print(f"Private repo: {private_repo}")
    print(f"Private repo state: {'dirty' if repo_is_dirty(private_repo) else 'clean'}")
    print("Private branch is ready.")
    print("Run `uv run python scripts/yaml_flow.py refresh` when you want to rewrite public YAML.")


def unchanged_bound_pair(private_repo: Path) -> bool:
    """Skip random remasking only for an exact, locally proven synced pair.

    Cached origin/main refs and the owner binding are an optimization, not
    remote authorization. If unavailable, stale or ambiguous, sanitize as
    before; remote publication still requires the existing full proof.
    """
    from yaml_sync_proof import (
        MIRRORS, MAX_DISCOVERY_COMMITS, ProofError, _git, _oid_output,
        _parity, _separate, public_promotions, snapshot_pair,
    )

    try:
        _separate(REPO_ROOT, private_repo)
        for repo in (REPO_ROOT, private_repo):
            if Path(os.fsdecode(_git(repo, "rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve() != repo.resolve():
                return False

        public_main = _oid_output(_git(REPO_ROOT, "rev-parse", "--verify", "refs/remotes/origin/main"))
        private_main = _oid_output(_git(private_repo, "rev-parse", "--verify", "refs/remotes/origin/main"))
        public = snapshot_pair(REPO_ROOT, public_main)
        private = snapshot_pair(private_repo, private_main)

        # Git's status and canonical redaction are not raw-byte proofs.
        # Hash both regular working-tree files without Git's content filters.
        def working_pair_matches(repo: Path, blobs: tuple[str, str]) -> bool:
            for name, oid in zip(MIRRORS, blobs, strict=True):
                path = repo / name
                if path.is_symlink() or not path.is_file():
                    return False
                if _oid_output(_git(repo, "hash-object", "--no-filters", "--", name)) != oid:
                    return False
            return True

        if not working_pair_matches(REPO_ROOT, public.blobs) or not working_pair_matches(private_repo, private.blobs):
            return False

        # Identify the last actual mirror-changing merge, allowing code-only
        # public commits afterward. The existing discovery proof checks exact
        # merged feature blobs and ancestry, rejecting unbound direct edits.
        chain = _git(REPO_ROOT, "rev-list", "--first-parent",
                     f"--max-count={MAX_DISCOVERY_COMMITS + 1}", public_main, "--").decode("ascii").splitlines()
        if not chain or chain[0] != public_main:
            return False
        for parent in chain[1:]:
            baseline = snapshot_pair(REPO_ROOT, parent)
            if baseline.blobs == public.blobs:
                continue
            promotions = public_promotions(REPO_ROOT, baseline.commit, public_main)
            if len(promotions) != 1:
                return False
            tag = "refs/tags/ha-sync/" + promotions[0].head
            bound = _oid_output(_git(private_repo, "rev-parse", "--verify", tag))
            if bound != private.commit:
                return False
            _parity(REPO_ROOT, public, private_repo, private)
            # Verify again after the slower parity operation. No claim is
            # made about concurrent editor writes after this local check.
            return (
                _oid_output(_git(REPO_ROOT, "rev-parse", "--verify", "refs/remotes/origin/main")) == public_main
                and _oid_output(_git(private_repo, "rev-parse", "--verify", "refs/remotes/origin/main")) == private_main
                and _oid_output(_git(private_repo, "rev-parse", "--verify", tag)) == bound
                and working_pair_matches(REPO_ROOT, public.blobs)
                and working_pair_matches(private_repo, private.blobs)
            )
    except (ProofError, OSError, UnicodeError, ValueError, RuntimeError):
        pass
    return False


def refresh() -> None:
    """Refresh the public mirror from the current private working tree."""
    private_repo = resolve_private_repo_path()
    ensure_repo_exists(private_repo)
    ensure_clean_public_yaml("refresh")
    # The ordinary sanitizer reads and writes the selected YAML paths. Never
    # follow a YAML symlink even if the exact-baseline proof is unavailable.
    paths = (*private_yaml_paths(private_repo), PUBLIC_CONFIGURATION, PUBLIC_AUTOMATIONS)
    if any(path.is_symlink() or not path.is_file() for path in paths):
        raise SystemExit("Refresh requires both source and target YAML pairs to be regular non-symlink files.")

    if unchanged_bound_pair(private_repo):
        print("Public YAML unchanged (exact private source and bound public baseline verified locally).")
        return

    sanitize_from_private_repo(private_repo)

    print(f"Private repo: {private_repo}")
    print(f"Private repo state: {'dirty' if repo_is_dirty(private_repo) else 'clean'}")
    print("Sanitized current private working tree into the public repo.")
    print_public_yaml_result()



_OWNER_TRANSPORT = ("-c", "http.sslVerify=true", "-c", "http.followRedirects=false", "-c", "http.proxy=")


def reviewed_owner_origin(canonical: str, exact_origin: str | None = None) -> str:
    """Use an explicit canonical identity and optional owner-reviewed SSH alias."""
    from yaml_sync_github import github_identity
    from yaml_sync_proof import ProofError
    identity = github_identity(canonical)
    if exact_origin is None:
        return canonical
    try:
        actual = github_identity(exact_origin)
    except ProofError:
        # Alias is explicitly supplied by the owner, never inferred or read
        # from SSH configuration. Only its exact same-repo slug is accepted.
        match = re.fullmatch(r"(?:git@)?[A-Za-z0-9][A-Za-z0-9_-]{0,99}:([A-Za-z0-9][A-Za-z0-9_.-]{0,99})/([A-Za-z0-9][A-Za-z0-9_.-]{0,99})\.git", exact_origin)
        if not match:
            raise ProofError("Explicit reviewed owner origin does not match canonical repository") from None
        actual = tuple(part.casefold() for part in match.groups())
    if actual != identity:
        raise ProofError("Explicit reviewed owner origin does not match canonical repository")
    return exact_origin


def owner_git(repo: Path, url: str, *args: str, allowed: tuple[int, ...] = (0,)) -> str:
    """Fixed Git executable and approved ordinary auth; no ambient Git injection."""
    from yaml_sync_github import _environment
    from yaml_sync_proof import ProofError
    env = _environment(url, os.environ)
    env["PATH"] = "/usr/bin:/bin"
    try:
        result = subprocess.run(("/usr/bin/git", "-C", str(repo), "-c", "core.fsmonitor=false", *args),
                                env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, timeout=90)
        if result.returncode not in allowed:
            raise ProofError("Owner Git operation could not be verified; reconcile before retrying")
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        raise ProofError("Owner Git operation could not be verified; reconcile before retrying") from None


def verify_owner_origin(repo: Path, expected: str) -> None:
    from yaml_sync_proof import ProofError
    from yaml_sync_github import _RISKY_CONFIG, _SAFE_CONFIG
    # Name-only, no includes: do not traverse external config targets. Reject
    # transport rewrites/headers/proxies/commands while keeping ordinary auth.
    risky = _RISKY_CONFIG[:-1] + r"|include\.|includeif\.|core\.hookspath$)"
    names = owner_git(repo, expected, "config", "--no-includes", "--name-only", "--get-regexp", risky, allowed=(0, 1))
    if set(names.splitlines()) - _SAFE_CONFIG:
        raise ProofError("Unexpected owner Git transport or include configuration")
    raw = owner_git(repo, expected, "config", "--local", "--no-includes", "--get-all", "remote.origin.url").splitlines()
    fetch = owner_git(repo, expected, "remote", "get-url", "--all", "origin").splitlines()
    push = owner_git(repo, expected, "remote", "get-url", "--push", "--all", "origin").splitlines()
    if any(values != [expected] for values in (raw, fetch, push)):
        raise ProofError("Configured owner origin differs from exact reviewed fetch/push destination")


def owner_remote_ref(repo: Path, url: str, ref: str) -> str | None:
    from yaml_sync_proof import ProofError, _sha
    try:
        rows = owner_git(repo, url, *_OWNER_TRANSPORT, "ls-remote", "--refs", url, ref).splitlines()
        if not rows:
            return None
        if len(rows) != 1:
            raise ProofError("Ambiguous reviewed owner reference")
        sha, found = rows[0].split("\t")
        if found != ref:
            raise ProofError("Unexpected reviewed owner reference")
        return _sha(sha)
    except (ValueError, subprocess.CalledProcessError):
        raise ProofError("Cannot verify reviewed owner reference") from None


def publish_owner_binding(private_repo: Path, public_url: str, private_url: str) -> bool:
    """Owner-only explicit prepare: verify both heads, then create one private binding."""
    from yaml_sync_proof import ProofError, _sha, _feature_ref, verify_prepared_binding
    main = "refs/heads/main"
    try:
        repos = ((REPO_ROOT, public_url), (private_repo, private_url))
        for repo, url in repos:
            verify_owner_origin(repo, url)
            if Path(owner_git(repo,url,"rev-parse","--show-toplevel")).resolve() != repo.resolve():
                raise ProofError("Explicit reviewed owner clone path required")
        public_branch = owner_git(REPO_ROOT,public_url,"branch","--show-current")
        feature = _feature_ref("refs/heads/" + public_branch)
        for repo, url in repos:
            if (owner_git(repo,url,"branch","--show-current") != public_branch
                or owner_git(repo,url,"status","--short","--untracked-files=no")):
                raise ProofError("Owner preparation requires matching clean feature branches")
        for repo, url in repos:
            owner_git(repo, url, *_OWNER_TRANSPORT, "fetch", "--no-tags", "--no-recurse-submodules", url,
                      main + ":refs/remotes/origin/main")
        public_base = _sha(owner_git(REPO_ROOT, public_url, "rev-parse", "refs/remotes/origin/main"))
        private_base = _sha(owner_git(private_repo, private_url, "rev-parse", "refs/remotes/origin/main"))
        public_head = _sha(owner_git(REPO_ROOT, public_url, "rev-parse", "HEAD"))
        private_head = _sha(owner_git(private_repo, private_url, "rev-parse", "HEAD"))
        if public_base == public_head:
            raise ProofError("Public branch has no reviewed commits ahead of origin main")
        if not verify_prepared_binding(REPO_ROOT, private_repo, public_base=public_base, public_head=public_head,
                                       private_base=private_base, private_head=private_head):
            return False
        binding = "refs/tags/ha-sync/" + public_head
        def revalidate():
            for repo, url, base, head in ((REPO_ROOT,public_url,public_base,public_head),
                                         (private_repo,private_url,private_base,private_head)):
                verify_owner_origin(repo,url)
                if (owner_remote_ref(repo,url,main) != base or owner_git(repo,url,"rev-parse","HEAD") != head
                    or owner_git(repo,url,"branch","--show-current") != public_branch
                    or owner_git(repo,url,"status","--short","--untracked-files=no")):
                    raise ProofError("Reviewed owner preparation changed; verify again")
        revalidate()
        found = owner_remote_ref(private_repo,private_url,binding)
        if found is not None and found != private_head:
            raise ProofError("Existing private promotion binding differs; never overwrite it")
        if found is None:
            # Preserve the owner private feature branch for manual fallback.
            # Publish exact commit refspecs, no force or automatic tag following.
            owner_git(private_repo,private_url,*_OWNER_TRANSPORT,"push","--no-follow-tags","--recurse-submodules=no",private_url,private_head+":"+feature)
            revalidate()
            found = owner_remote_ref(private_repo,private_url,binding)
            if found is not None and found != private_head:
                raise ProofError("Existing private promotion binding differs; never overwrite it")
            if found is None:
                owner_git(private_repo,private_url,*_OWNER_TRANSPORT,"push","--no-follow-tags","--recurse-submodules=no",private_url,private_head+":"+binding)
        revalidate()
        if owner_remote_ref(private_repo,private_url,binding) != private_head:
            raise ProofError("Private binding publication could not be verified; reconcile before retrying")
        return True
    except subprocess.CalledProcessError:
        raise ProofError("Owner preparation or private binding outcome could not be verified; reconcile before retrying") from None


def push_private_branch(*, bind_for_auto_sync: bool = False, public_url: str | None = None,
                        private_url: str | None = None, public_origin: str | None = None,
                        private_origin: str | None = None) -> None:
    """Push the matching private branch when a YAML PR needs parity."""
    private_repo = resolve_private_repo_path()
    if bind_for_auto_sync:
        from yaml_sync_github import github_identity
        from yaml_sync_proof import ProofError
        try:
            if not public_url or not private_url or github_identity(public_url) == github_identity(private_url):
                raise ProofError("Explicit distinct reviewed public/private canonical origins required")
            public_destination = reviewed_owner_origin(public_url, public_origin)
            private_destination = reviewed_owner_origin(private_url, private_origin)
            prepared = publish_owner_binding(private_repo.resolve(), public_destination, private_destination)
            print("Verified private promotion binding is ready for automatic sync." if prepared else "No private promotion is needed for this code-only branch.")
            print("Push the exact public branch and create the public pull request manually. Use a merge commit for YAML changes.")
            return
        except ProofError as error:
            raise SystemExit(str(error)) from None
    if any(value is not None for value in (public_url,private_url,public_origin,private_origin)):
        raise SystemExit("Explicit origin options require --bind-for-auto-sync.")
    ensure_repo_exists(private_repo)
    public_branch = current_public_branch()

    if public_branch == MAIN_BRANCH:
        raise SystemExit("yaml_flow push-private-branch only works from a feature branch, not main.")

    private_branch = current_branch(private_repo, "private")
    if private_branch != public_branch:
        raise SystemExit(
            "Public and private current branches do not match.\n"
            "Run `uv run python scripts/yaml_flow.py start` first."
        )

    if repo_has_tracked_changes(REPO_ROOT):
        raise SystemExit(
            "Public repo has tracked changes.\n"
            "Commit or stash them before running yaml_flow push-private-branch."
        )

    if repo_has_tracked_changes(private_repo):
        raise SystemExit(
            "Private repo has tracked changes.\n"
            "Commit or stash them before running yaml_flow push-private-branch."
        )

    refresh_origin_main(REPO_ROOT, "public repo")
    refresh_origin_main(private_repo, "private repo")

    if not branch_has_commits_over_main(REPO_ROOT, public_branch):
        raise SystemExit(
            f"Public branch {public_branch} has no commits ahead of origin/{MAIN_BRANCH}.\n"
            "There is nothing to prepare for a public pull request."
        )

    private_has_diff = branch_has_commits_over_main(private_repo, private_branch)

    print(f"Private repo: {private_repo}")
    print(f"Branch: {public_branch}")

    if private_has_diff:
        print("Pushing private branch...")
        push_branch(private_repo, "private", private_branch)
        print("Private branch pushed.")
        print("The matching private branch is ready for YAML parity.")
        print("Legacy branch only: no automatic binding created. For automatic sync use --bind-for-auto-sync with reviewed origins.")
    else:
        print(f"Private branch {private_branch} has no commits ahead of origin/{MAIN_BRANCH}.")
        print("No private sync is needed for this branch.")
    print("Push the public branch and create the public pull request manually.")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the yaml_flow command line."""
    parser = argparse.ArgumentParser(description="Manage private/public YAML sync.")
    subcommands = parser.add_subparsers(dest="command", required=True)

    subcommands.add_parser("start", help="Create or switch the matching private branch.")
    subcommands.add_parser("refresh", help="Refresh tracked public YAML from private real YAML.")
    prepare = subcommands.add_parser("push-private-branch", help="Prepare matching private YAML for a public PR.")
    prepare.add_argument("--bind-for-auto-sync", action="store_true", help="Verify and publish an exact private promotion binding.")
    prepare.add_argument("--public-url", help="Reviewed canonical public GitHub repository URL.")
    prepare.add_argument("--private-url", help="Reviewed canonical private GitHub repository URL.")
    prepare.add_argument("--public-origin", help="Optional exact owner-reviewed public SSH alias origin.")
    prepare.add_argument("--private-origin", help="Optional exact owner-reviewed private SSH alias origin.")

    sync = subcommands.add_parser("sync-private", help="Verify the actual public merge and synchronize private main (dry-run by default).")
    sync.add_argument("--branch", required=True, help="Matching local public/private feature branch, without refs/heads/.")
    sync.add_argument("--public-url", required=True, help="Exact reviewed public GitHub origin URL.")
    sync.add_argument("--private-url", required=True, help="Exact reviewed private GitHub origin URL.")
    sync.add_argument("--private-path", type=Path, required=True, help="Explicit local private clone path.")
    sync.add_argument("--apply", action="store_true", help="Apply only the verified exact private main fast-forward.")
    subcommands.add_parser("sync-private-action", help="Run only from the reviewed private manual workflow.")
    subcommands.add_parser("discover-private-action", help="Run zero-input reviewed private discovery workflow.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, *, sync_flow=None) -> None:
    args = parse_args(argv)
    if args.command == "start":
        start()
    elif args.command == "refresh":
        refresh()
    elif args.command == "push-private-branch":
        push_private_branch(bind_for_auto_sync=args.bind_for_auto_sync, public_url=args.public_url,
                            private_url=args.private_url, public_origin=args.public_origin, private_origin=args.private_origin)
    elif args.command == "discover-private-action":
        from yaml_sync_github import run_discovered_workflow_sync
        from yaml_sync_proof import ProofError
        try:
            if not run_discovered_workflow_sync().already_synchronized:
                raise ProofError("Private discovery result not verified")
            print("Verified public mirrors match private main; no outstanding private update.")
        except ProofError as error:
            raise SystemExit(str(error)) from None
    elif args.command == "sync-private-action":
        from yaml_sync_github import run_workflow_sync
        from yaml_sync_proof import ProofError
        try:
            plan = run_workflow_sync()
            if plan.already_synchronized:
                print("Verified actual public merge matches private main. No further private update required.")
            else:
                print("Dry-run: actual public merge and intended private update verified. No private ref changed.")
        except ProofError as error:
            raise SystemExit(str(error)) from None
    elif args.command == "sync-private":
        from yaml_sync_app import LocalSyncFlow
        from yaml_sync_github import GitOrigin, GitSyncTransport
        from yaml_sync_proof import ProofError, _feature_ref

        try:
            ref = _feature_ref("refs/heads/" + args.branch)
            if sync_flow is None:
                public = GitOrigin(REPO_ROOT, args.public_url, private=False)
                private = GitOrigin(args.private_path, args.private_url, private=True)
                sync_flow = LocalSyncFlow(public.repo, private.repo, GitSyncTransport(public, private))
            plan = sync_flow.sync(ref, apply=args.apply)
            if plan.already_synchronized:
                print("Verified actual public merge matches private main. No further private update required.")
            elif args.apply:
                raise ProofError("Private update outcome not verified")
            else:
                print("Dry-run: actual public merge and intended private update verified. No private ref changed.")
                print("Run the same command with --apply after reviewing the intended matching feature branch.")
        except ProofError as error:
            raise SystemExit(str(error)) from None
    else:
        raise SystemExit(f"Unknown command: {args.command}")


if __name__ == "__main__":
    main()
