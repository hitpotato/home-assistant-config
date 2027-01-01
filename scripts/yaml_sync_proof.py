"""Immutable local YAML sync planning, without service-side proofs or credentials.

The trusted caller supplies exact local objects and authenticated origin refs.
Only the two mirrored YAML files may change in newly reachable private history.
Actual public main's merged tree is verified before private main may advance.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from check_yaml_parity import parity_mismatches

MIRRORS = ("automations.yaml", "configuration.yaml")
MAX_YAML_BYTES = 2 * 1024 * 1024
SHA = re.compile(r"[0-9a-f]{40}")


class ProofError(ValueError):
    """A non-secret, fail-closed verification error."""


def _sha(value: str) -> str:
    if type(value) is not str or not SHA.fullmatch(value):
        raise ProofError("Invalid immutable revision")
    return value


def _feature_ref(value: str) -> str:
    """Require an explicit canonical feature ref, never a rev expression."""
    if type(value) is not str or len(value) > 255 or not value.startswith("refs/heads/"):
        raise ProofError("Invalid feature reference")
    suffix = value[len("refs/heads/"):]
    parts = suffix.split("/")
    if (suffix in {"main", "HEAD"} or ".." in suffix
        or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", part)
               or part.endswith((".lock", ".")) for part in parts)):
        raise ProofError("Invalid feature reference")
    return value


def _git(repo: Path, *args: str) -> bytes:
    """Read local Git objects only, with no inherited Git environment or network."""
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": os.devnull, "XDG_CONFIG_HOME": os.devnull,
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_TERMINAL_PROMPT": "0",
    }
    try:
        result = subprocess.run(
            ("/usr/bin/git", "-C", str(repo), "-c", "protocol.allow=never",
             "-c", "core.fsmonitor=false", *args),
            env=env, capture_output=True, check=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        raise ProofError("Unable to verify local Git objects") from None
    return result.stdout


def _oid_output(data: bytes) -> str:
    try:
        return _sha(data.decode("ascii").strip())
    except UnicodeError:
        raise ProofError("Invalid Git object identity") from None


def _canonical_git_dir(repo: Path) -> Path:
    raw = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    try:
        path = Path(os.fsdecode(raw.removesuffix(b"\n")))
        if not path.is_absolute():
            raise ProofError("Cannot bind local Git directory")
        return path.resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        raise ProofError("Cannot bind local Git directory") from None


def _separate(public_repo: Path, private_repo: Path) -> None:
    try:
        if public_repo.resolve(strict=True).samefile(private_repo.resolve(strict=True)):
            raise ProofError("Public and private repositories must be separate")
        public_dir = _canonical_git_dir(public_repo)
        private_dir = _canonical_git_dir(private_repo)
        if (public_dir.samefile(private_dir) or public_dir.is_relative_to(private_dir)
            or private_dir.is_relative_to(public_dir)):
            raise ProofError("Public and private Git directories must be separate")
    except (OSError, RuntimeError):
        raise ProofError("Cannot verify separate local Git directories") from None


@dataclass(frozen=True, slots=True)
class Snapshot:
    commit: str
    tree: str
    blobs: tuple[str, str]


def snapshot_pair(repo: Path, commit: str) -> Snapshot:
    """Get exact normal-file blobs from a pinned commit, never the working tree."""
    commit = _sha(commit)
    resolved = _oid_output(_git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}"))
    if resolved != commit:
        raise ProofError("Revision is not the exact commit")
    tree = _oid_output(_git(repo, "rev-parse", "--verify", f"{commit}^{{tree}}"))
    entries = _git(repo, "ls-tree", "-z", "--full-tree", commit, "--", *MIRRORS)
    found: dict[str, str] = {}
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        match = re.fullmatch(rb"100644 blob ([0-9a-f]{40})\t(automations\.yaml|configuration\.yaml)", entry)
        if not match:
            raise ProofError("Unexpected mirror file type or path")
        path = match.group(2).decode("ascii")
        if path in found:
            raise ProofError("Ambiguous mirror file")
        found[path] = match.group(1).decode("ascii")
    if set(found) != set(MIRRORS):
        raise ProofError("Required mirror file missing")
    return Snapshot(commit, tree, (found[MIRRORS[0]], found[MIRRORS[1]]))


def _read_blob(repo: Path, oid: str) -> str:
    oid = _sha(oid)
    if _git(repo, "cat-file", "-t", oid).strip() != b"blob":
        raise ProofError("Unexpected mirror object type")
    size_bytes = _git(repo, "cat-file", "-s", oid).strip()
    if not re.fullmatch(rb"[0-9]+", size_bytes):
        raise ProofError("Invalid mirror blob size")
    size = int(size_bytes)
    if size > MAX_YAML_BYTES:
        raise ProofError("Mirror blob exceeds size limit")
    data = _git(repo, "cat-file", "blob", oid)
    if len(data) != size:
        raise ProofError("Incomplete mirror blob")
    try:
        return data.decode("utf-8", errors="strict")
    except UnicodeError:
        raise ProofError("Invalid mirror file encoding") from None


def _parity(public_repo: Path, public: Snapshot, private_repo: Path, private: Snapshot) -> None:
    """Use the existing strict sanitizer/parity rules on isolated snapshot pairs."""
    try:
        with TemporaryDirectory(prefix="yaml-proof-") as root:
            public_pair = Path(root) / "public"
            private_pair = Path(root) / "private"
            public_pair.mkdir(mode=0o700)
            private_pair.mkdir(mode=0o700)
            for path, public_oid, private_oid in zip(MIRRORS, public.blobs, private.blobs, strict=True):
                (public_pair / path).write_text(_read_blob(public_repo, public_oid), encoding="utf-8")
                (private_pair / path).write_text(_read_blob(private_repo, private_oid), encoding="utf-8")
            mismatches = parity_mismatches(public_pair, private_pair)
    except (Exception, SystemExit):
        raise ProofError("Mirrored YAML could not be safely verified") from None
    if mismatches:
        raise ProofError("Mirrored YAML parity failed")


def _ancestor(repo: Path, base: str, head: str) -> None:
    # git exits nonzero for both non-ancestor and incomplete history.
    try:
        _git(repo, "merge-base", "--is-ancestor", _sha(base), _sha(head))
    except ProofError:
        raise ProofError("Required ancestry could not be verified") from None


MAX_PRIVATE_COMMITS = 256


def _private_path_scope(repo: Path, base: str, head: str) -> None:
    """Protect every newly reachable private commit, not only its net tree.

    A fast-forward imports the entire feature history. Adding then reverting
    an unrelated file would otherwise evade a base-to-head name-only diff.
    Support only a bounded, complete linear chain from head back to base;
    private merge/root/shallow/ambiguous histories require manual review.
    """
    base, head = _sha(base), _sha(head)
    if base == head:
        return
    raw = _git(repo, "rev-list", "--parents", "--max-count=" + str(MAX_PRIVATE_COMMITS + 1),
               base + ".." + head, "--")
    try:
        lines = raw.decode("ascii").splitlines()
        if not 0 < len(lines) <= MAX_PRIVATE_COMMITS:
            raise ProofError("Cannot verify bounded linear private history")
        chain: dict[str, str] = {}
        for line in lines:
            parts = line.split()
            if len(parts) != 2:
                raise ProofError("Cannot verify linear private history")
            commit, parent = map(_sha, parts)
            if commit == base or commit in chain:
                raise ProofError("Cannot verify linear private history")
            chain[commit] = parent
    except UnicodeError:
        raise ProofError("Cannot verify linear private history") from None
    allowed = {path.encode("ascii") for path in MIRRORS}
    cursor = head
    while cursor != base:
        if cursor not in chain:
            raise ProofError("Cannot verify complete linear private history")
        parent = chain.pop(cursor)
        paths = _git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                     "--ignore-submodules=none", "--no-relative", "--name-only", "-z",
                     parent, cursor, "--")
        if paths and not paths.endswith(b"\0"):
            raise ProofError("Cannot verify private change scope")
        changed = set(paths.split(b"\0")[:-1]) if paths else set()
        if changed - allowed:
            raise ProofError("Private changes outside mirrored YAML")
        cursor = parent
    if chain:
        raise ProofError("Cannot verify complete linear private history")



@dataclass(frozen=True, slots=True, repr=False)
class SyncState:
    public_main: str
    public_head: str
    private_main: str
    private_head: str | None
    private_feature: str | None


@dataclass(frozen=True, slots=True, repr=False)
class SyncPlan:
    public_merge: str
    expected_private_main: str
    target_private_commit: str
    already_synchronized: bool


def local_feature(repo: Path, ref: str, *, required: bool) -> str | None:
    ref = _feature_ref(ref)
    raw = _git(repo, "for-each-ref", "--format=%(objectname) %(refname)", ref)
    if not raw:
        if required:
            raise ProofError("Matching local feature branch is missing")
        return None
    try:
        sha, found = raw.decode("ascii").strip().split(" ")
        if found != ref:
            raise ProofError("Ambiguous local feature reference")
        return _sha(sha)
    except (UnicodeError, ValueError):
        raise ProofError("Invalid local feature reference") from None


def plan_sync(public_repo: Path, private_repo: Path, state: SyncState) -> SyncPlan:
    """Verify the actual merged public tree and intended private feature.

    A normal merge commit must name the exact local feature as second parent.
    A squash (or equivalent single-parent merge) is accepted only with the
    exact same complete tree as the local feature and an up-to-date base.
    Nonmatching, stale, direct/unmerged, or ambiguous histories fail closed.
    """
    if type(state) is not SyncState:
        raise ProofError("Invalid origin state")
    _separate(public_repo, private_repo)
    main = snapshot_pair(public_repo, _sha(state.public_main))
    public_head = snapshot_pair(public_repo, _sha(state.public_head))
    if main.commit == public_head.commit:
        raise ProofError("Public feature has not been verified as merged")
    try:
        lineage = _git(public_repo, "rev-list", "--parents", "-n", "1", main.commit, "--").decode("ascii").split()
    except UnicodeError:
        raise ProofError("Invalid public merge topology") from None
    if len(lineage) not in (2, 3) or lineage[0] != main.commit:
        raise ProofError("Unsupported public merge topology")
    public_base = snapshot_pair(public_repo, _sha(lineage[1]))
    _ancestor(public_repo, public_base.commit, public_head.commit)
    if len(lineage) == 3:
        if _sha(lineage[2]) != public_head.commit:
            raise ProofError("Public main is not the intended feature merge")
    elif main.tree != public_head.tree:
        raise ProofError("Public main is not the intended squash tree")
    if main.blobs != public_head.blobs:
        raise ProofError("Actual public merged mirrors differ from intended feature")

    private_main = snapshot_pair(private_repo, _sha(state.private_main))
    if state.private_feature is None:
        # The ordinary preparation step intentionally skips private branch push
        # for code-only public PRs. An absent branch never authorizes a write.
        if public_base.blobs != main.blobs or state.private_head not in (None, private_main.commit):
            raise ProofError("Matching private feature is missing; no update attempted")
        _parity(public_repo, main, private_repo, private_main)
        return SyncPlan(main.commit, private_main.commit, private_main.commit, True)
    target = snapshot_pair(private_repo, _sha(state.private_feature))
    if _sha(state.private_head) != target.commit:
        raise ProofError("Local and origin private feature do not match")
    if target.commit == private_main.commit:
        # Current parity, not a claim about how prior history was synchronized.
        _parity(public_repo, main, private_repo, private_main)
        return SyncPlan(main.commit, private_main.commit, target.commit, True)
    if public_base.blobs == main.blobs:
        raise ProofError("Unchanged public mirrors cannot authorize a private update")
    _ancestor(private_repo, private_main.commit, target.commit)
    _private_path_scope(private_repo, private_main.commit, target.commit)
    _parity(public_repo, public_base, private_repo, private_main)
    _parity(public_repo, main, private_repo, target)
    return SyncPlan(main.commit, private_main.commit, target.commit, False)


# Discovery is bounded from an owner-pinned, verified baseline. Reanchor
# explicitly after administrative private-main changes or long histories.
MAX_DISCOVERY_COMMITS = 256
MAX_DISCOVERY_PROMOTIONS = 32


@dataclass(frozen=True, slots=True, repr=False)
class Promotion:
    merge: str
    head: str


def public_promotions(repo: Path, anchor: str, tip: str) -> tuple[Promotion, ...]:
    """Return actual mirror-changing first-parent merges since the exact anchor."""
    anchor, tip = _sha(anchor), _sha(tip)
    try:
        chain = [_sha(row) for row in _git(repo, "rev-list", "--first-parent",
                 f"--max-count={MAX_DISCOVERY_COMMITS + 1}", tip, "--").decode("ascii").splitlines()]
    except UnicodeError:
        raise ProofError("Invalid discovery history") from None
    if not chain or chain[0] != tip or anchor not in chain:
        raise ProofError("Discovery anchor is not within bounded public first-parent history")
    parent = snapshot_pair(repo, anchor)
    promotions = []
    for revision in reversed(chain[:chain.index(anchor)]):
        current = snapshot_pair(repo, revision)
        try:
            lineage = _git(repo, "rev-list", "--parents", "-n", "1", revision, "--").decode("ascii").split()
        except UnicodeError:
            raise ProofError("Invalid discovery merge topology") from None
        if len(lineage) not in (2, 3) or lineage[:2] != [revision, parent.commit]:
            raise ProofError("Unsupported discovery merge topology")
        if current.blobs != parent.blobs:
            if len(lineage) != 3:
                raise ProofError("Mirror promotions require a two-parent public merge")
            head = snapshot_pair(repo, _sha(lineage[2]))
            _ancestor(repo, parent.commit, head.commit)
            if current.blobs != head.blobs or any(p.head == head.commit for p in promotions):
                raise ProofError("Actual public mirror promotion does not match exact feature")
            promotions.append(Promotion(current.commit, head.commit))
            if len(promotions) > MAX_DISCOVERY_PROMOTIONS:
                raise ProofError("Discovery promotion history exceeds limit; reanchor explicitly")
        parent = current
    return tuple(promotions)


def select_discovered_promotion(public_repo: Path, private_repo: Path, *, anchor_public: str,
                                anchor_private: str, public_tip: str, private_main: str,
                                promotions: tuple[Promotion, ...], bindings: dict[str, str]) -> Promotion | None:
    """Prove anchor and processed history; allow exactly one outstanding promotion."""
    _separate(public_repo, private_repo)
    anchor_public, anchor_private = _sha(anchor_public), _sha(anchor_private)
    public_tip, private_main = _sha(public_tip), _sha(private_main)
    if set(bindings) != {p.head for p in promotions} or len(bindings) != len(promotions):
        raise ProofError("Required private promotion binding is missing or ambiguous")
    targets = [_sha(bindings[p.head]) for p in promotions]
    if len(set([anchor_private, *targets])) != len(targets) + 1:
        raise ProofError("Ambiguous private promotion binding")
    if private_main == anchor_private:
        processed = 0
    elif private_main in targets:
        processed = targets.index(private_main) + 1
    else:
        raise ProofError("Private main does not match the verified anchor or promotion binding")
    if len(promotions) - processed > 1:
        raise ProofError("Multiple outstanding mirror promotions; reconcile explicitly")
    _parity(public_repo, snapshot_pair(public_repo, anchor_public),
            private_repo, snapshot_pair(private_repo, anchor_private))
    prior = anchor_private
    for promotion, target in zip(promotions[:processed], targets[:processed], strict=True):
        checked = plan_sync(public_repo, private_repo, SyncState(promotion.merge, promotion.head, prior, target, target))
        if checked.already_synchronized or checked.target_private_commit != target:
            raise ProofError("Processed promotion history is not an exact verified update")
        prior = target
    if prior != private_main:
        raise ProofError("Private main does not match the verified history")
    if processed == len(promotions):
        _parity(public_repo, snapshot_pair(public_repo, public_tip),
                private_repo, snapshot_pair(private_repo, private_main))
        return None
    return promotions[processed]


def verify_prepared_binding(public_repo: Path, private_repo: Path, *, public_base: str,
                            public_head: str, private_base: str, private_head: str) -> bool:
    """Verify exact clean owner-prepared heads before publishing a private binding."""
    _separate(public_repo, private_repo)
    a, b = snapshot_pair(public_repo, public_base), snapshot_pair(public_repo, public_head)
    c, d = snapshot_pair(private_repo, private_base), snapshot_pair(private_repo, private_head)
    _ancestor(public_repo, a.commit, b.commit)
    _ancestor(private_repo, c.commit, d.commit)
    _parity(public_repo, a, private_repo, c)
    _parity(public_repo, b, private_repo, d)
    if a.blobs == b.blobs:
        if c.commit != d.commit:
            raise ProofError("Unchanged public mirrors cannot authorize a private binding")
        return False
    if c.commit == d.commit:
        raise ProofError("Changed public mirrors require a private promotion")
    _private_path_scope(private_repo, c.commit, d.commit)
    return True
