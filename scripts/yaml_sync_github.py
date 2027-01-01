"""Trusted Git-only origin adapter; no GitHub App, PATs or receipts.

Use the user's ordinary reviewed Git access via its credential helper or SSH
agent. This code never obtains, saves, exports, or prints a credential. Live
use requires explicitly reviewed clone paths and exact GitHub origin URLs,
with no concurrent same-user config changes. Private Actions may supply its own ephemeral same-repo GITHUB_TOKEN; no token
is obtained or persisted. Tests use synthetic local Git only.

Exact lease semantics: https://git-scm.com/docs/git-push
Origin URL and config semantics: https://git-scm.com/docs/git-remote
"""
from __future__ import annotations

import base64
import os
from pathlib import Path
import re
import stat
import subprocess
from typing import Mapping
from tempfile import TemporaryDirectory

from yaml_sync_proof import (
    ProofError, SyncState, _ancestor, _feature_ref, _private_path_scope, _sha,
    local_feature, snapshot_pair, _git, Promotion, SyncPlan, public_promotions,
    select_discovered_promotion, MAX_DISCOVERY_PROMOTIONS,
)

MAIN = "refs/heads/main"
_GIT = "/usr/bin/git"
_GITHUB = re.compile(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9][A-Za-z0-9_.-]{0,99})/([A-Za-z0-9][A-Za-z0-9_.-]{0,99})\.git")
# Values of credential configuration are not queried. Only names of settings
# that could alter URLs, transport, ref selection, or server commands.
_RISKY_CONFIG = r"^(url\.|http\.|remote\.origin\.|push\.|core\.sshcommand$|core\.gitproxy$|core\.worktree$|extensions\.)"
_SAFE_CONFIG = {"remote.origin.url", "remote.origin.fetch", "remote.origin.pushurl", "push.default"}


def github_identity(url: str) -> tuple[str, str]:
    if type(url) is not str:
        raise ProofError("Explicit canonical GitHub origin URL required")
    match = _GITHUB.fullmatch(url)
    if not match or any(".." in part or part.endswith(".") for part in match.groups()):
        raise ProofError("Explicit canonical GitHub origin URL required")
    return tuple(part.casefold() for part in match.groups())


def _exists(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _owner(path: Path, *, directory: bool) -> None:
    st = path.lstat()
    if (not (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode))
        or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o022):
        raise ProofError("Unsafe local Git repository metadata")


def _verify_layout(repo: Path, *, allow_inactive_worktree_config: bool = False) -> Path:
    try:
        if not isinstance(repo, Path) or not repo.is_absolute() or repo.resolve(strict=True) != repo:
            raise ProofError("Explicit canonical local repository path required")
        _owner(repo, directory=True)
        git_dir = repo / ".git" if _exists(repo / ".git") else repo
        _owner(git_dir, directory=True)
        _owner(git_dir / "config", directory=False)
        for name in ("commondir", "config.worktree", "shallow", "info/grafts", "objects/info/alternates", "objects/info/http-alternates"):
            if _exists(git_dir / name):
                if name == "config.worktree" and allow_inactive_worktree_config and git_dir != repo:
                    # Full actions/checkout leaves this inactive metadata after
                    # disabling sparse checkout and unsetting worktreeConfig.
                    # Do not read or delete it; verify() rejects every active
                    # extensions.* setting before any remote operation.
                    _owner(git_dir / name, directory=False)
                    continue
                raise ProofError("Use a complete reviewed Git clone, not a linked/shallow/alternate checkout")
        for name in ("objects", "info", "objects/info"):
            path = git_dir / name
            if _exists(path):
                _owner(path, directory=True)
        return git_dir
    except (OSError, RuntimeError):
        raise ProofError("Cannot verify local Git repository layout") from None


def _environment(url: str, source: Mapping[str, str] | None, *, workflow: bool = False) -> dict[str, str]:
    # Keep ordinary Git auth via the user's home, config and SSH agent. Do NOT
    # copy token variables, Git config injection, tracing, proxy or unsafe TLS
    # settings. An explicit test environment may disable system config.
    if workflow:
        # Fresh hosted-runner Git environment. Public data fetch is anonymous;
        # the private-only header is added separately to each remote command.
        return {"PATH": "/usr/bin:/bin", "HOME": os.devnull, "XDG_CONFIG_HOME": os.devnull,
                "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0",
                "GIT_OPTIONAL_LOCKS": "0", "GIT_ALLOW_PROTOCOL": "https"}
    values = os.environ if source is None else source
    keep = {"HOME", "USER", "LOGNAME", "PATH", "SSH_AUTH_SOCK", "XDG_CONFIG_HOME", "TMPDIR"}
    env = {key: values[key] for key in keep if key in values}
    env.update({"LC_ALL": "C", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1",
                "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0",
                "GIT_ALLOW_PROTOCOL": "https" if url.startswith("https://") else "ssh"})
    if source is not None and source.get("GIT_CONFIG_NOSYSTEM") == "1":
        env["GIT_CONFIG_NOSYSTEM"] = "1"
    if not url.startswith("https://"):
        # Preserve the user's ordinary SSH agent/identity/known-hosts settings,
        # but never inherit an alternative host, proxy or non-verifying command.
        env["GIT_SSH_COMMAND"] = ("/usr/bin/ssh -o BatchMode=yes -o StrictHostKeyChecking=yes "
                                  "-o HostName=github.com -o ProxyCommand=none -o ProxyJump=none "
                                  "-o PermitLocalCommand=no")
    return env


class GitOrigin:
    """Exact reviewed origin identity with ordinary local Git authentication."""

    def __init__(self, repo: Path, url: str, *, private: bool, runner=None, environment=None,
                 workflow: bool = False, workflow_token: str | None = None):
        self.identity = github_identity(url)
        if type(private) is not bool or not isinstance(repo, Path) or not repo.is_absolute():
            raise ProofError("Explicit repository path and role required")
        # GitHub installation tokens are opaque: legacy and stateless formats
        # use this ASCII alphabet; the generous cap only bounds header size.
        if (type(workflow) is not bool or (not workflow and workflow_token is not None)
            or (workflow and not url.startswith("https://"))
            or (workflow and private and (type(workflow_token) is not str or not re.fullmatch(r"[A-Za-z0-9_.-]{8,4096}", workflow_token)))
            or (not private and workflow_token is not None)):
            raise ProofError("Invalid ephemeral private workflow authentication")
        self.repo, self.url, self.private = repo, url, private
        self._workflow, self._workflow_token = workflow, workflow_token
        self._run = subprocess.run if runner is None else runner
        self._environment = environment

    def _call(self, *args: str, remote: bool = False, timeout: int = 20):
        options = ("-c", "core.fsmonitor=false")
        if remote:
            options += ("-c", "http.sslVerify=true", "-c", "http.followRedirects=false", "-c", "http.proxy=")
        env = _environment(self.url, self._environment, workflow=self._workflow)
        if remote and self._workflow_token is not None:
            # Scoped HTTPS header only in the private child process; never in
            # command, config files, logs or the anonymous public origin env.
            encoded = base64.b64encode(("x-access-token:" + self._workflow_token).encode("ascii")).decode("ascii")
            env.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"http.{self.url}.extraHeader",
                        "GIT_CONFIG_VALUE_0": "Authorization: Basic " + encoded})
        try:
            return self._run((_GIT, "-C", str(self.repo), *options, *args),
                             env=env, stdin=subprocess.DEVNULL,
                             capture_output=True, check=False, timeout=timeout)
        except Exception:
            raise ProofError("Git operation could not be verified") from None

    @staticmethod
    def _stdout(result, allowed: tuple[int, ...] = (0,)) -> bytes:
        if type(result.returncode) is not int or result.returncode not in allowed or type(result.stdout) is not bytes:
            raise ProofError("Git operation could not be verified")
        return result.stdout

    def verify(self) -> None:
        git_dir = _verify_layout(self.repo, allow_inactive_worktree_config=self._workflow and self.private)
        if self._workflow:
            # Inspect only this reviewed clone config, without expanding include
            # directives or reading their targets. No values are returned.
            result = self._call("config", "--file", str(git_dir / "config"), "--no-includes",
                                "--name-only", "--get-regexp", r"^(include\.|includeif\.|extensions\.)")
            names = self._stdout(result, (0, 1))
            if result.returncode != 1 or names:
                raise ProofError("Unexpected Git include or repository extension configuration")
            if _exists(git_dir / "config.worktree"):
                if self._stdout(self._call("rev-parse", "--is-bare-repository")) != b"false\n":
                    raise ProofError("Use a complete reviewed Git clone, not a linked/shallow/alternate checkout")
        risky = _RISKY_CONFIG[:-1] + r"|credential\.)" if self._workflow else _RISKY_CONFIG
        result = self._call("config", "--name-only", "--get-regexp", risky)
        names = self._stdout(result, (0, 1))
        if result.returncode == 1 and names:
            raise ProofError("Cannot verify Git configuration")
        try:
            if set(names.decode("utf-8").splitlines()) - _SAFE_CONFIG:
                raise ProofError("Unexpected Git URL, transport, or push configuration")
        except UnicodeError:
            raise ProofError("Cannot verify Git configuration") from None
        expected = {self.url.encode("ascii")}
        # actions/checkout uses the canonical same-repo HTTPS spelling without
        # .git on some versions. Accept only that exact variant, then use the
        # explicitly pinned .git URL for every workflow network operation.
        if self._workflow and self.private:
            expected.add(self.url.removesuffix(".git").encode("ascii"))
        for options in (("--all",), ("--push", "--all")):
            urls = self._stdout(self._call("remote", "get-url", *options, "origin")).splitlines()
            if len(urls) != 1 or urls[0] not in expected:
                raise ProofError("Origin fetch/push URL does not match reviewed repository")

    def _destination(self) -> str:
        return self.url if self._workflow else "origin"

    def refs(self, feature: str | None = None) -> dict[str, str]:
        return self._read_refs([MAIN] + ([_feature_ref(feature)] if feature is not None else []))

    def binding_refs(self, heads: tuple[str, ...]) -> tuple[str, dict[str, str]]:
        if not self.private or not self._workflow or len(heads) > MAX_DISCOVERY_PROMOTIONS:
            raise ProofError("Explicit bounded private workflow binding lookup required")
        names = {_sha(head): "refs/tags/ha-sync/" + _sha(head) for head in heads}
        if len(names) != len(heads):
            raise ProofError("Ambiguous private promotion binding lookup")
        found = self._read_refs([MAIN, *names.values()])
        return found[MAIN], {head: found[ref] for head, ref in names.items() if ref in found}

    def _read_refs(self, wanted: list[str]) -> dict[str, str]:
        self.verify()
        raw = self._stdout(self._call("ls-remote", "--refs", self._destination(), *wanted, remote=True))
        result = {}
        try:
            for row in raw.decode("ascii").splitlines():
                sha, ref = row.split("\t")
                if ref not in wanted or ref in result:
                    raise ProofError("Ambiguous origin reference")
                result[ref] = _sha(sha)
        except (UnicodeError, ValueError):
            raise ProofError("Invalid origin reference metadata") from None
        if MAIN not in result:
            raise ProofError("Origin main reference is missing")
        self.verify()
        return result

    def fetch_objects(self, *revisions: str) -> None:
        """Fetch only exact immutable objects into an ephemeral workflow clone.

        No checkout, tag, submodule, tracking or remote ref mutation. Local
        fallback deliberately continues using the owner's already fetched data.
        """
        if not self._workflow:
            raise ProofError("Explicit workflow object fetch required")
        for revision in dict.fromkeys(_sha(sha) for sha in revisions):
            self.verify()
            try:
                if _git(self.repo, "rev-parse", "--verify", revision + "^{commit}").strip() == revision.encode("ascii"):
                    continue
            except ProofError:
                pass
            self._stdout(self._call("fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                                    "--refmap=", self._destination(), revision, remote=True, timeout=90))
            if _git(self.repo, "rev-parse", "--verify", revision + "^{commit}").strip() != revision.encode("ascii"):
                raise ProofError("Required immutable Git object is unavailable")

    def compare_and_swap(self, expected_main: str, target: str) -> bool:
        if not self.private:
            raise ProofError("Only private origin main may be synchronized")
        expected_main, target = _sha(expected_main), _sha(target)
        self.verify()
        snapshot_pair(self.repo, expected_main)
        snapshot_pair(self.repo, target)
        _ancestor(self.repo, expected_main, target)
        _private_path_scope(self.repo, expected_main, target)
        if self.refs()[MAIN] != expected_main:
            return False
        if expected_main == target:
            return True
        self.verify()
        # One refspec and one exact old object lease. Keep normal Git hooks and
        # existing auth. The preceding immutable ancestry check rules out an
        # intentional non-fast-forward; no blind retries or raw error output.
        try:
            result = self._call("push", "--porcelain", "--no-follow-tags", "--recurse-submodules=no",
                                "--force-with-lease=" + MAIN + ":" + expected_main,
                                self._destination(), target + ":" + MAIN, remote=True, timeout=90)
            self._stdout(result)
            if self.refs()[MAIN] != target:
                raise ProofError("Origin main did not verify")
            return True
        except Exception:
            raise ProofError("Private update outcome unknown; check origin before retrying") from None


class GitSyncTransport:
    """Two exact origin identities and local mirror feature branches."""
    def __init__(self, public: GitOrigin, private: GitOrigin):
        if (type(public) is not GitOrigin or type(private) is not GitOrigin
            or public.private or not private.private or public.identity == private.identity):
            raise ProofError("Distinct public and private origin identities required")
        self.public, self.private = public, private

    def read_state(self, feature_ref: str) -> SyncState:
        feature_ref = _feature_ref(feature_ref)
        public_refs = self.public.refs()
        private_refs = self.private.refs(feature_ref)
        return SyncState(public_refs[MAIN], local_feature(self.public.repo, feature_ref, required=True),
                         private_refs[MAIN], local_feature(self.private.repo, feature_ref, required=False),
                         private_refs.get(feature_ref))

    def compare_and_swap(self, expected_main: str, target: str) -> bool:
        return self.private.compare_and_swap(expected_main, target)


class PinnedWorkflowTransport(GitSyncTransport):
    """Manual workflow inputs identify the reviewed immutable feature data."""
    def __init__(self, public: GitOrigin, private: GitOrigin, *, branch: str,
                 public_main: str, public_head: str, private_base: str, private_head: str | None):
        super().__init__(public, private)
        self.branch = _feature_ref(branch)
        self.public_main, self.public_head = _sha(public_main), _sha(public_head)
        self.private_base = _sha(private_base)
        self.private_head = None if private_head is None else _sha(private_head)
        self._applied = False

    def read_state(self, feature_ref: str) -> SyncState:
        if feature_ref != self.branch:
            raise ProofError("Unexpected workflow feature reference")
        public = self.public.refs()
        private = self.private.refs(feature_ref)
        if public[MAIN] != self.public_main or private.get(feature_ref) != self.private_head:
            raise ProofError("Origin refs no longer match reviewed workflow inputs")
        required_main = self.private_head if self._applied else self.private_base
        if private[MAIN] != required_main:
            raise ProofError("Private main changed after dispatch; start a fresh dry-run")
        return SyncState(public[MAIN], self.public_head, private[MAIN], self.private_head, private.get(feature_ref))

    def compare_and_swap(self, expected_main: str, target: str) -> bool:
        if self._applied or expected_main != self.private_base or target != self.private_head:
            raise ProofError("Unexpected workflow compare-and-swap revision")
        result = super().compare_and_swap(expected_main, target)
        if result is True:
            # Only the exact target may be observed in the successful postwrite
            # readback. Unknown outcomes are not retried or relaxed.
            self._applied = True
        return result


def _init_public_data(path: Path, url: str, runner) -> None:
    """Create an empty temporary public object database, never check out code."""
    try:
        path.mkdir(mode=0o700)
        env = _environment(url, None, workflow=True)
        for arguments in (("init", "--bare"), ("remote", "add", "origin", url)):
            result = runner((_GIT, "-C", str(path), *arguments), env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, check=False, timeout=20)
            if result.returncode != 0:
                raise ProofError("Cannot prepare anonymous public data storage")
    except Exception:
        raise ProofError("Cannot prepare anonymous public data storage") from None


def run_workflow_sync(*, environment=None, runner=None):
    """Entrypoint used only by the reviewed private default-branch template.

    Workflow guards check repository privacy and default branch; the verifier
    is extracted from the owner-pinned public revision before the token step.
    The actual public candidate is fetched independently as immutable data.
    """
    from yaml_sync_app import LocalSyncFlow
    env = os.environ if environment is None else environment
    run = subprocess.run if runner is None else runner
    try:
        if (env.get("GITHUB_ACTIONS") != "true" or env.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or env.get("GITHUB_REF") != MAIN or env.get("GITHUB_SERVER_URL") != "https://github.com"):
            raise ProofError("Private default-branch manual workflow required")
        private_repo = Path(env["GITHUB_WORKSPACE"])
        public_url = "https://github.com/" + env["HA_SYNC_PUBLIC_REPOSITORY"] + ".git"
        private_url = "https://github.com/" + env["GITHUB_REPOSITORY"] + ".git"
        if github_identity(public_url) == github_identity(private_url):
            raise ProofError("Distinct workflow repository identities required")
        checkout = _sha(env["GITHUB_SHA"])
        branch = _feature_ref("refs/heads/" + env["HA_SYNC_BRANCH"])
        public_main = _sha(env["HA_SYNC_PUBLIC_MERGE"])
        public_head = _sha(env["HA_SYNC_PUBLIC_HEAD"])
        private_head = env.get("HA_SYNC_PRIVATE_HEAD", "")
        private_head = _sha(private_head) if private_head else None
        apply = env["HA_SYNC_APPLY"]
        if apply not in ("true", "false"):
            raise ProofError("Explicit workflow apply boolean required")
        private = GitOrigin(private_repo, private_url, private=True, runner=run, workflow=True,
                            workflow_token=env["HA_SYNC_PRIVATE_TOKEN"])
        private.verify()
        if _git(private_repo, "rev-parse", "--verify", "HEAD").strip() != checkout.encode("ascii"):
            raise ProofError("Private checkout is not the approved workflow revision")
        with TemporaryDirectory(prefix="public-yaml-data-") as root:
            public_repo = Path(root).resolve() / "origin.git"
            _init_public_data(public_repo, public_url, run)
            public = GitOrigin(public_repo, public_url, private=False, runner=run, workflow=True)
            transport = PinnedWorkflowTransport(public, private, branch=branch, public_main=public_main,
                                                public_head=public_head, private_base=checkout, private_head=private_head)
            state = transport.read_state(branch)
            public.fetch_objects(public_main, public_head)
            private.fetch_objects(*((state.private_main, private_head) if private_head else (state.private_main,)))
            return LocalSyncFlow(public_repo, private_repo, transport).sync(branch, apply=apply == "true")
    except ProofError:
        raise
    except Exception:
        raise ProofError("Cannot verify explicit private workflow inputs") from None


class DiscoveredWorkflowTransport(GitSyncTransport):
    """Pin actual tip and every exact private binding through the existing CAS."""
    def __init__(self, public: GitOrigin, private: GitOrigin, *, tip: str, promotion: Promotion,
                 private_base: str, bindings: dict[str, str]):
        super().__init__(public, private)
        self.tip, self.private_base = _sha(tip), _sha(private_base)
        self.promotion = promotion
        self.bindings = dict(bindings)
        self.target = _sha(self.bindings[promotion.head])
        self.feature_ref = _feature_ref("refs/heads/ha-sync/" + _sha(promotion.head))
        self._applied = False

    def read_state(self, feature_ref: str) -> SyncState:
        if feature_ref != self.feature_ref:
            raise ProofError("Unexpected discovered promotion reference")
        if self.public.refs()[MAIN] != self.tip:
            raise ProofError("Public main changed after discovery; start a fresh run")
        main, bindings = self.private.binding_refs(tuple(self.bindings))
        if bindings != self.bindings:
            raise ProofError("Private promotion bindings changed after discovery")
        if main != (self.target if self._applied else self.private_base):
            raise ProofError("Private main changed after discovery; start a fresh run")
        # The immutable first-parent scan already established that the actual
        # tip has unchanged mirrors after this exact reviewed promotion merge.
        return SyncState(self.promotion.merge, self.promotion.head, main, self.target, self.target)

    def compare_and_swap(self, expected_main: str, target: str) -> bool:
        if self._applied or expected_main != self.private_base or target != self.target:
            raise ProofError("Unexpected discovered promotion update")
        self.read_state(self.feature_ref)
        result = super().compare_and_swap(expected_main, target)
        if result is True:
            self._applied = True
        return result


def run_discovered_workflow_sync(*, environment=None, runner=None) -> SyncPlan:
    """Zero-input trusted private workflow. No implicit branch or token trust."""
    from yaml_sync_app import LocalSyncFlow
    env = os.environ if environment is None else environment
    run = subprocess.run if runner is None else runner
    try:
        if (env.get("GITHUB_ACTIONS") != "true" or env.get("GITHUB_EVENT_NAME") not in ("workflow_dispatch", "schedule")
            or env.get("GITHUB_REF") != MAIN or env.get("GITHUB_SERVER_URL") != "https://github.com"):
            raise ProofError("Private default-branch discovery workflow required")
        anchor_public = _sha(env["HA_SYNC_ANCHOR_PUBLIC_SHA"])
        anchor_private = _sha(env["HA_SYNC_ANCHOR_PRIVATE_SHA"])
        checkout = _sha(env["GITHUB_SHA"])
        private_repo = Path(env["GITHUB_WORKSPACE"])
        public_url = "https://github.com/" + env["HA_SYNC_PUBLIC_REPOSITORY"] + ".git"
        private_url = "https://github.com/" + env["GITHUB_REPOSITORY"] + ".git"
        if github_identity(public_url) == github_identity(private_url):
            raise ProofError("Distinct workflow repository identities required")
        private = GitOrigin(private_repo, private_url, private=True, runner=run, workflow=True,
                            workflow_token=env["HA_SYNC_PRIVATE_TOKEN"])
        private.verify()
        if _git(private_repo, "rev-parse", "--verify", "HEAD").strip() != checkout.encode("ascii"):
            raise ProofError("Private checkout is not the approved workflow revision")
        with TemporaryDirectory(prefix="public-yaml-discovery-") as root:
            public_repo = Path(root).resolve() / "origin.git"
            _init_public_data(public_repo, public_url, run)
            public = GitOrigin(public_repo, public_url, private=False, runner=run, workflow=True)
            tip = public.refs()[MAIN]
            public.fetch_objects(tip)
            promotions = public_promotions(public_repo, anchor_public, tip)
            heads = tuple(p.head for p in promotions)
            private_main, bindings = private.binding_refs(heads)
            if private_main != checkout:
                raise ProofError("Private main changed after dispatch; start a fresh run")
            private.fetch_objects(anchor_private, private_main, *bindings.values())
            promotion = select_discovered_promotion(public_repo, private_repo, anchor_public=anchor_public,
                anchor_private=anchor_private, public_tip=tip, private_main=private_main, promotions=promotions, bindings=bindings)
            if public.refs()[MAIN] != tip or private.binding_refs(heads) != (private_main, bindings):
                raise ProofError("Origin references changed during discovery; start a fresh run")
            if promotion is None:
                return SyncPlan(tip, private_main, private_main, True)
            transport = DiscoveredWorkflowTransport(public, private, tip=tip, promotion=promotion,
                                                    private_base=private_main, bindings=bindings)
            return LocalSyncFlow(public_repo, private_repo, transport).sync(transport.feature_ref, apply=True)
    except ProofError:
        raise
    except Exception:
        raise ProofError("Cannot verify private workflow discovery") from None
