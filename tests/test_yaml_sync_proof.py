"""Local immutable YAML sync tests; exclusively synthetic Git object databases."""
from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from yaml_sync_proof import ProofError, SyncState, plan_sync, snapshot_pair, local_feature

FEATURE_REF = "refs/heads/feature/synthetic"
MAIN = "refs/heads/main"
PUBLIC_BASE = {"configuration.yaml": "device_id: masked_device_aaaaaaaaaaaaaaaa\n", "automations.yaml": "[]\n"}
PRIVATE_BASE = {"configuration.yaml": "device_id: 1234567890abcdef\n", "automations.yaml": "[]\n"}
PUBLIC_HEAD = {"configuration.yaml": "device_id: masked_device_bbbbbbbbbbbbbbbb\n", "automations.yaml": "- alias: synthetic\n"}
PRIVATE_HEAD = {"configuration.yaml": "device_id: 1234567890abcdef\n", "automations.yaml": "- alias: synthetic\n"}


def git(repo, *args, data=None):
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ALLOW_PROTOCOL": "",
        "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "Synthetic", "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Synthetic", "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "protocol.allow=never", *args],
        input=data, capture_output=True, env=env, check=True, timeout=10,
    ).stdout.decode("ascii").strip()


def commit(repo, files, parents=(), *, modes=None, label="synthetic"):
    def make_tree(entries, prefix=""):
        tree_entries, directories = [], {}
        for name, contents in sorted(entries.items()):
            if "/" in name:
                directory, rest = name.split("/", 1)
                directories.setdefault(directory, {})[rest] = contents
                continue
            if isinstance(contents, str):
                contents = contents.encode("utf-8")
            oid = git(repo, "hash-object", "-w", "--stdin", data=contents)
            mode = (modes or {}).get(prefix + name, "100644")
            tree_entries.append(f"{mode} blob {oid}\t{name}\n")
        for name, children in sorted(directories.items()):
            oid = make_tree(children, prefix + name + "/")
            tree_entries.append(f"040000 tree {oid}\t{name}\n")
        return git(repo, "mktree", data="".join(tree_entries).encode("ascii"))

    tree = make_tree(files)
    parent_args = [arg for parent in parents for arg in ("-p", parent)]
    return git(repo, "commit-tree", tree, *parent_args, "-m", label)


@pytest.fixture(scope="module")
def pair(tmp_path_factory):
    root = tmp_path_factory.mktemp("local-sync").resolve()
    public, private = root / "public.git", root / "private.git"
    for repo in (public, private):
        repo.mkdir()
        git(repo, "init", "--bare")
    pub_base = commit(public, PUBLIC_BASE, label="public base")
    pub_head = commit(public, PUBLIC_HEAD, (pub_base,), label="public head")
    pri_base = commit(private, PRIVATE_BASE, label="private base")
    pri_head = commit(private, PRIVATE_HEAD, (pri_base,), label="private head")
    merged = commit(public, PUBLIC_HEAD, (pub_base,pub_head), label="actual merge")
    state = SyncState(merged, pub_head, pri_base, pri_head, pri_head)
    return SimpleNamespace(public=public, private=private, pub_base=pub_base, pub_head=pub_head,
                           pri_base=pri_base, pri_head=pri_head, merged=merged, state=state)


def plan(pair, **change):
    return plan_sync(pair.public, pair.private, replace(pair.state, **change))


def test_exact_merge_and_private_ff(pair):
    result = plan(pair)
    assert result.public_merge == pair.merged
    assert result.expected_private_main == pair.pri_base and result.target_private_commit == pair.pri_head
    assert not result.already_synchronized


def test_squash_exact_full_tree_supported(pair):
    squash = commit(pair.public, PUBLIC_HEAD, (pair.pub_base,), label="squashed feature")
    assert plan(pair, public_main=squash).target_private_commit == pair.pri_head


def test_already_synchronized_current_parity(pair):
    result = plan(pair, private_main=pair.pri_head)
    assert result.already_synchronized and result.expected_private_main == pair.pri_head


@pytest.mark.parametrize("field,value", [("public_main","main"),("public_head","a"*40),
    ("private_main","b"*40),("private_head","c"*40),("private_feature","d"*40),
    ("public_main",True),("private_head",None)])
def test_unknown_or_malformed_revisions_fail(pair, field, value):
    with pytest.raises(ProofError):
        plan(pair, **{field:value})


@pytest.mark.parametrize("kind", ["unmerged", "root", "wrong_second_parent", "later", "actual_mirror_difference", "squash_wrong_tree", "octopus"])
def test_public_actual_merge_binding(pair, kind):
    if kind == "unmerged":
        target = pair.pub_head
    elif kind == "root":
        target = pair.pub_base
    elif kind == "wrong_second_parent":
        other = commit(pair.public, PUBLIC_HEAD, (pair.pub_base,), label="other feature")
        target = commit(pair.public, PUBLIC_HEAD, (pair.pub_base,other), label="wrong feature merge")
    elif kind == "later":
        target = commit(pair.public, {**PUBLIC_HEAD,"README.md":"later"}, (pair.merged,), label="later public main")
    elif kind == "actual_mirror_difference":
        target = commit(pair.public, PUBLIC_BASE, (pair.pub_base,pair.pub_head), label="merge changed mirrors")
    elif kind == "squash_wrong_tree":
        target = commit(pair.public, {**PUBLIC_HEAD,"README.md":"different"}, (pair.pub_base,), label="wrong squash tree")
    else:
        other = commit(pair.public, PUBLIC_HEAD, (pair.pub_base,), label="other")
        target = commit(pair.public, PUBLIC_HEAD, (pair.pub_base,pair.pub_head,other), label="octopus")
    with pytest.raises(ProofError):
        plan(pair, public_main=target)


def test_public_base_must_be_ancestor_of_feature(pair):
    base = commit(pair.public, PUBLIC_BASE, (pair.pub_base,), label="advanced public base")
    target = commit(pair.public, PUBLIC_HEAD, (base,pair.pub_head), label="stale feature merge")
    with pytest.raises(ProofError, match="ancestry"):
        plan(pair, public_main=target)


def test_docs_only_without_private_feature_is_noop(pair):
    files = {**PUBLIC_BASE,"README.md":"docs"}
    head = commit(pair.public, files, (pair.pub_base,), label="docs only")
    merged = commit(pair.public, files, (pair.pub_base,head), label="docs merge")
    result = plan(pair, public_main=merged, public_head=head, private_head=None, private_feature=None)
    assert result.already_synchronized and result.target_private_commit == pair.pri_base


@pytest.mark.parametrize("private_local", [None, "local"])
def test_missing_private_feature_with_mirror_change_rejected(pair, private_local):
    with pytest.raises(ProofError,match="private feature is missing"):
        plan(pair, private_head=pair.pri_head if private_local else None, private_feature=None)


def test_docs_only_cannot_advance_private_raw_changes(pair):
    files = {**PUBLIC_BASE,"README.md":"docs"}
    head = commit(pair.public, files, (pair.pub_base,), label="docs only")
    merged = commit(pair.public, files, (pair.pub_base,head), label="docs merge")
    private = commit(pair.private, {**PRIVATE_BASE,"configuration.yaml":"device_id: fedcba0987654321\n"},
                     (pair.pri_base,), label="raw masked ID edit")
    with pytest.raises(ProofError,match="Unchanged public mirrors"):
        plan(pair, public_main=merged, public_head=head, private_head=private, private_feature=private)


def test_private_head_must_match_local_branch(pair):
    with pytest.raises(ProofError,match="Local and origin"):
        plan(pair, private_head=pair.pri_base)


def test_private_nonff_rejected(pair):
    other = commit(pair.private, PRIVATE_HEAD, label="unrelated")
    with pytest.raises(ProofError,match="ancestry"):
        plan(pair, private_head=other, private_feature=other)


@pytest.mark.parametrize("path",["README.md",".github/workflows/transient.yml","other.yaml"])
@pytest.mark.parametrize("revert",[False,True])
def test_private_scope_rejects_each_history_path_even_reverted(pair,path,revert):
    extra = commit(pair.private,{**PRIVATE_HEAD,path:"synthetic confidential"},(pair.pri_base,),label="unapproved file")
    target = commit(pair.private,PRIVATE_HEAD,(extra,),label="remove unapproved file") if revert else extra
    with pytest.raises(ProofError,match="Private changes outside mirrored YAML") as error:
        plan(pair,private_head=target,private_feature=target)
    assert path not in str(error.value) and "synthetic confidential" not in str(error.value)


def test_linear_private_multi_commit_allowed_and_bounded(pair, monkeypatch):
    import yaml_sync_proof
    middle = commit(pair.private,{**PRIVATE_BASE,"automations.yaml":"- alias: intermediate\n"},(pair.pri_base,),label="first")
    head = commit(pair.private,PRIVATE_HEAD,(middle,),label="second")
    assert plan(pair,private_head=head,private_feature=head).target_private_commit == head
    monkeypatch.setattr(yaml_sync_proof,"MAX_PRIVATE_COMMITS",1)
    with pytest.raises(ProofError,match="bounded linear"):
        plan(pair,private_head=head,private_feature=head)


def test_private_merge_history_rejected(pair):
    other = commit(pair.private, PRIVATE_BASE, (pair.pri_base,), label="side")
    target = commit(pair.private,PRIVATE_HEAD,(pair.pri_head,other),label="private merge")
    with pytest.raises(ProofError,match="linear private history"):
        plan(pair,private_head=target,private_feature=target)


@pytest.mark.parametrize("mode",["100755","120000"])
def test_nonregular_mirror_rejected(pair,mode):
    target = commit(pair.private,PRIVATE_HEAD,(pair.pri_base,),modes={"configuration.yaml":mode},label="invalid mode")
    with pytest.raises(ProofError,match="mirror file type"):
        plan(pair,private_head=target,private_feature=target)


def test_missing_mirror_rejected(pair):
    target = commit(pair.private,{"automations.yaml":"[]\n"},(pair.pri_base,),label="deleted mirror")
    with pytest.raises(ProofError,match="Required mirror"):
        plan(pair,private_head=target,private_feature=target)


@pytest.mark.parametrize("kind",["base","head","already"])
def test_private_parity_mismatch(pair,kind):
    wrong = commit(pair.private,{**PRIVATE_BASE,"automations.yaml":"- alias: wrong\n"},(pair.pri_base,),label="wrong")
    if kind == "base":
        target = commit(pair.private,PRIVATE_HEAD,(wrong,),label="target")
        kwargs = {"private_main":wrong,"private_head":target,"private_feature":target}
    elif kind == "already":
        kwargs = {"private_main":wrong,"private_head":wrong,"private_feature":wrong}
    else:
        kwargs = {"private_head":wrong,"private_feature":wrong}
    with pytest.raises(ProofError,match="parity"):
        plan(pair,**kwargs)


def test_parity_exception_redacted(pair,monkeypatch):
    import yaml_sync_proof
    def failed(*args):
        raise RuntimeError("synthetic private ID and path")
    monkeypatch.setattr(yaml_sync_proof,"parity_mismatches",failed)
    with pytest.raises(ProofError) as error:
        plan(pair)
    assert "synthetic private" not in str(error.value)


def test_local_ref_exact_not_worktree(pair):
    git(pair.public,"update-ref",FEATURE_REF,pair.pub_head)
    try:
        assert local_feature(pair.public,FEATURE_REF,required=True)==pair.pub_head
        assert local_feature(pair.public,"refs/heads/not-present",required=False) is None
        with pytest.raises(ProofError):
            local_feature(pair.public,"refs/heads/not-present",required=True)
    finally:
        git(pair.public,"update-ref","-d",FEATURE_REF)


@pytest.mark.parametrize("ref",["main","refs/heads/main","refs/heads/../x","refs/heads/foo.lock","refs/heads/a//b","refs/heads/-bad"])
def test_invalid_branch_ref(pair,ref):
    with pytest.raises(ProofError):
        local_feature(pair.public,ref,required=False)


def test_same_repository_rejected(pair):
    with pytest.raises(ProofError,match="separate"):
        plan_sync(pair.public,pair.public,pair.state)


from yaml_sync_proof import Promotion, public_promotions, select_discovered_promotion, verify_prepared_binding


def select(pair, *, tip=None, private_main=None, bindings=None, anchor_public=None, anchor_private=None):
    tip = pair.merged if tip is None else tip
    anchor_public = pair.pub_base if anchor_public is None else anchor_public
    promotions = public_promotions(pair.public, anchor_public, tip)
    return select_discovered_promotion(pair.public, pair.private, anchor_public=anchor_public,
        anchor_private=pair.pri_base if anchor_private is None else anchor_private,
        public_tip=tip, private_main=pair.pri_base if private_main is None else private_main,
        promotions=promotions, bindings={pair.pub_head:pair.pri_head} if bindings is None else bindings)


def test_discovery_anchor_noop_and_single_promotion(pair):
    assert select(pair, tip=pair.pub_base, bindings={}) is None
    assert select(pair) == Promotion(pair.merged, pair.pub_head)
    assert select(pair, private_main=pair.pri_head) is None


def test_discovery_trailing_code_only_merge_and_squash(pair):
    docs = {**PUBLIC_HEAD, "README.md": "synthetic"}
    head = commit(pair.public, docs, (pair.merged,), label="docs head")
    merge = commit(pair.public, docs, (pair.merged, head), label="docs merge")
    final = commit(pair.public, {**docs, "other.md": "code-only squash"}, (merge,), label="code only squash")
    assert public_promotions(pair.public, pair.pub_base, final) == (Promotion(pair.merged, pair.pub_head),)
    assert select(pair, tip=final) == Promotion(pair.merged, pair.pub_head)
    assert select(pair, tip=final, private_main=pair.pri_head) is None


def test_discovery_multiple_pending_even_when_public_reverts(pair):
    head = commit(pair.public, PUBLIC_BASE, (pair.merged,), label="revert public mirrors")
    tip = commit(pair.public, PUBLIC_BASE, (pair.merged, head), label="merge revert")
    private = commit(pair.private, PRIVATE_BASE, (pair.pri_head,), label="revert private mirrors")
    bindings = {pair.pub_head:pair.pri_head, head:private}
    with pytest.raises(ProofError, match="Multiple outstanding"):
        select(pair, tip=tip, bindings=bindings)
    assert select(pair, tip=tip, private_main=pair.pri_head, bindings=bindings) == Promotion(tip, head)
    assert select(pair, tip=tip, private_main=private, bindings=bindings) is None


@pytest.mark.parametrize("kind", ["side_anchor", "squash_yaml", "octopus", "wrong_head_tree", "missing", "symlink", "bounded"])
def test_discovery_rejects_unverified_first_parent_history(pair, monkeypatch, kind):
    anchor, tip = pair.pub_base, pair.merged
    if kind == "side_anchor": anchor = pair.pub_head
    elif kind == "squash_yaml": tip = commit(pair.public, PUBLIC_HEAD, (pair.pub_base,), label="yaml squash")
    elif kind == "octopus": tip = commit(pair.public, PUBLIC_HEAD, (pair.pub_base,pair.pub_head,pair.merged), label="octopus")
    elif kind == "wrong_head_tree":
        head = commit(pair.public, PUBLIC_BASE, (pair.pub_base,), label="wrong head")
        tip = commit(pair.public, PUBLIC_HEAD, (pair.pub_base,head), label="wrong actual merge")
    elif kind == "missing": tip = commit(pair.public, {"automations.yaml":"[]\n"}, (pair.merged,), label="missing")
    elif kind == "symlink": tip = commit(pair.public, PUBLIC_HEAD, (pair.merged,), modes={"configuration.yaml":"120000"}, label="symlink")
    else: monkeypatch.setattr("yaml_sync_proof.MAX_DISCOVERY_COMMITS", 0)
    with pytest.raises(ProofError):
        public_promotions(pair.public, anchor, tip)


@pytest.mark.parametrize("kind", ["missing", "duplicate_anchor", "wrong_private_main", "wrong_anchor", "unapproved_history"])
def test_discovery_rejects_invalid_bindings_or_private_baseline(pair, kind):
    bindings = {pair.pub_head:pair.pri_head}
    private_main, anchor_private = pair.pri_base, pair.pri_base
    if kind == "missing": bindings = {}
    elif kind == "duplicate_anchor": bindings = {pair.pub_head:pair.pri_base}
    elif kind == "wrong_private_main": private_main = commit(pair.private, PRIVATE_BASE, (pair.pri_base,), label="unanchored admin change")
    elif kind == "wrong_anchor": anchor_private = pair.pri_head; private_main = pair.pri_head; bindings = {pair.pub_head:pair.pri_base}
    else:
        private_main = commit(pair.private, {**PRIVATE_HEAD, "other.txt":"synthetic"}, (pair.pri_base,), label="unapproved")
        bindings = {pair.pub_head:private_main}
    with pytest.raises(ProofError):
        select(pair, private_main=private_main, bindings=bindings, anchor_private=anchor_private)


def test_owner_prepared_binding_verifies_mirror_and_scope(pair):
    args = dict(public_base=pair.pub_base,public_head=pair.pub_head,private_base=pair.pri_base,private_head=pair.pri_head)
    assert verify_prepared_binding(pair.public,pair.private,**args)
    assert not verify_prepared_binding(pair.public,pair.private,**{**args,"public_head":pair.pub_base,"private_head":pair.pri_base})
    with pytest.raises(ProofError): verify_prepared_binding(pair.public,pair.private,**{**args,"public_head":pair.pub_base})
    with pytest.raises(ProofError): verify_prepared_binding(pair.public,pair.private,**{**args,"private_head":pair.pri_base})
    extra = commit(pair.private, {**PRIVATE_HEAD,"extra.txt":"synthetic"}, (pair.pri_base,), label="extra")
    with pytest.raises(ProofError,match="Private changes outside"):
        verify_prepared_binding(pair.public,pair.private,**{**args,"private_head":extra})
