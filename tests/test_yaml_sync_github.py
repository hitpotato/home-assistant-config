"""Git-only transport tests with temporary bare remotes, no GitHub/network access."""
from pathlib import Path
import os
from shutil import copytree
import subprocess
from types import SimpleNamespace

import pytest

from test_yaml_sync_proof import FEATURE_REF, MAIN, PRIVATE_BASE, PRIVATE_HEAD, PUBLIC_BASE, PUBLIC_HEAD, commit, git
from yaml_sync_app import LocalSyncFlow
from yaml_sync_github import GitOrigin, GitSyncTransport, github_identity, _environment
from yaml_sync_proof import ProofError

PUBLIC_URL = "https://github.com/synthetic/public.git"
PRIVATE_URL = "git@github.com:synthetic/private.git"


class LocalRunner:
    """Translate only the approved test origin destination to a temp bare Git repo."""
    def __init__(self, remote):
        self.remote = remote
        self.calls = []
        self.before_push = None
        self.before_fetch = None
        self.push_outcome = None

    def __call__(self, argv, **kwargs):
        argv = tuple(argv)
        self.calls.append((argv,kwargs))
        if any(command in argv for command in ("ls-remote", "push", "fetch")):
            command = next(command for command in ("push", "ls-remote", "fetch") if command in argv)
            index = argv.index(command)
            destinations = [i for i in range(index+1,len(argv)) if argv[i] in ("origin", PUBLIC_URL, "https://github.com/synthetic/private.git")]
            assert len(destinations)==1
            destination=destinations[0]
            if command == "fetch" and self.before_fetch:
                self.before_fetch()
            if command == "push":
                if self.before_push:
                    self.before_push()
                if self.push_outcome is not None:
                    if isinstance(self.push_outcome,Exception):
                        raise self.push_outcome
                    return self.push_outcome
            env = {k:v for k,v in kwargs["env"].items() if not k.startswith("GIT_CONFIG_")}
            env.update(GIT_ALLOW_PROTOCOL="file",GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
            env.pop("GIT_SSH_COMMAND",None)
            argv = (*argv[:destination],str(self.remote),*argv[destination+1:])
            return subprocess.run(argv,**{**kwargs,"env":env})
        return subprocess.run(argv,**kwargs)

    @property
    def pushes(self):
        return [(args,kw) for args,kw in self.calls if "push" in args]


@pytest.fixture
def case(tmp_path):
    root=tmp_path.resolve()
    home=root/"home"; home.mkdir()
    env={"HOME":str(home),"PATH":"/usr/bin:/bin","GIT_CONFIG_NOSYSTEM":"1"}
    public,private=root/"public.git",root/"private.git"
    public_remote,private_remote=root/"public-remote.git",root/"private-remote.git"
    for local,remote,url in ((public,public_remote,PUBLIC_URL),(private,private_remote,PRIVATE_URL)):
        for repo in (local,remote):
            repo.mkdir();git(repo,"init","--bare")
        git(local,"config","remote.origin.url",url)
    pub_base=commit(public,PUBLIC_BASE,label="public base")
    pub_head=commit(public,PUBLIC_HEAD,(pub_base,),label="public feature")
    merged=commit(public,PUBLIC_HEAD,(pub_base,pub_head),label="public merged")
    pri_base=commit(private,PRIVATE_BASE,label="private base")
    pri_head=commit(private,PRIVATE_HEAD,(pri_base,),label="private feature")
    git(public,"update-ref",FEATURE_REF,pub_head)
    git(private,"update-ref",FEATURE_REF,pri_head)
    git(private,"update-ref","refs/heads/extra",pri_head)
    git(private,"update-ref","refs/tags/extra",pri_head)
    for source,target in ((public,public_remote),(private,private_remote)):
        copytree(source/"objects",target/"objects",dirs_exist_ok=True)
    git(public_remote,"update-ref",MAIN,merged)
    git(private_remote,"update-ref",MAIN,pri_base)
    git(private_remote,"update-ref",FEATURE_REF,pri_head)
    prun,irun=LocalRunner(public_remote),LocalRunner(private_remote)
    p=GitOrigin(public,PUBLIC_URL,private=False,runner=prun,environment=env)
    i=GitOrigin(private,PRIVATE_URL,private=True,runner=irun,environment=env)
    transport=GitSyncTransport(p,i)
    return SimpleNamespace(public=public,private=private,public_remote=public_remote,private_remote=private_remote,
                           prun=prun,irun=irun,p=p,i=i,transport=transport,flow=LocalSyncFlow(public,private,transport),
                           pri_base=pri_base,pri_head=pri_head,merged=merged,pub_head=pub_head,pub_base=pub_base,env=env)


def test_git_only_dry_run_then_exact_apply_and_idempotence(case):
    assert not case.flow.sync(FEATURE_REF).already_synchronized
    assert not case.irun.pushes and not case.prun.pushes
    assert git(case.private_remote,"rev-parse",MAIN)==case.pri_base
    assert case.flow.sync(FEATURE_REF,apply=True).already_synchronized
    assert git(case.private_remote,"rev-parse",MAIN)==case.pri_head
    assert git(case.private_remote,"for-each-ref","--format=%(refname)").splitlines()==[FEATURE_REF,MAIN]
    assert len(case.irun.pushes)==1 and not case.prun.pushes
    args,kwargs=case.irun.pushes[0]
    assert args[-7:]==("push","--porcelain","--no-follow-tags","--recurse-submodules=no",
                      "--force-with-lease="+MAIN+":"+case.pri_base,"origin",case.pri_head+":"+MAIN)
    assert "--no-verify" not in args
    assert case.flow.sync(FEATURE_REF,apply=True).already_synchronized
    assert len(case.irun.pushes)==1


def test_actual_local_bare_lease_rejects_stale_ref(case):
    # A race after precheck but before the actual synthetic local Git push.
    race=commit(case.private_remote,PRIVATE_BASE,(case.pri_base,),label="parallel synthetic change")
    case.irun.before_push=lambda:git(case.private_remote,"update-ref",MAIN,race,case.pri_base)
    with pytest.raises(ProofError,match="outcome unknown"):
        case.flow.sync(FEATURE_REF,apply=True)
    assert git(case.private_remote,"rev-parse",MAIN)==race and len(case.irun.pushes)==1


@pytest.mark.parametrize("key,value",[("url.https://bad.invalid/.insteadOf","https://github.com/"),
    ("remote.origin.mirror","true"),("remote.origin.push","refs/heads/*:refs/heads/*"),
    ("remote.origin.receivepack","synthetic"),("http.sslVerify","false"),("http.https://github.com/.extraHeader","synthetic"),
    ("core.sshCommand","synthetic"),("extensions.worktreeConfig","true")])
def test_unsafe_config_rejected_before_remote(case,key,value):
    git(case.private,"config",key,value)
    with pytest.raises(ProofError):
        case.i.refs(FEATURE_REF)
    assert not any("ls-remote" in args or "push" in args for args,_ in case.irun.calls)


@pytest.mark.parametrize("field",["remote.origin.url","remote.origin.pushurl"])
def test_wrong_origin_or_push_url_rejected(case,field):
    git(case.private,"config",field,"https://github.com/synthetic/wrong.git")
    with pytest.raises(ProofError,match="Origin fetch/push URL"):
        case.i.refs()
    assert not any("ls-remote" in args for args,_ in case.irun.calls)


@pytest.mark.parametrize("url",["http://github.com/synthetic/private.git","https://token@github.com/synthetic/private.git",
    "https://github.com.evil.invalid/a/b.git","git@evil.invalid:a/b.git","https://github.com/a/../b.git","https://github.com/a/b.git?x=y"])
def test_url_restrictions(url):
    with pytest.raises(ProofError):
        github_identity(url)


def test_same_identity_https_and_ssh_rejected(case):
    other=GitOrigin(case.private,"git@github.com:synthetic/public.git",private=True,environment=case.env)
    with pytest.raises(ProofError,match="Distinct"):
        GitSyncTransport(case.p,other)


def test_normal_auth_boundary_no_token_export(case):
    env=_environment(PRIVATE_URL,{**case.env,"SSH_AUTH_SOCK":"/synthetic/agent","GITHUB_TOKEN":"do-not-copy",
                                    "GIT_TRACE":"1","HTTPS_PROXY":"http://bad.invalid","GIT_SSH_COMMAND":"bad"})
    assert env["HOME"]==case.env["HOME"] and env["SSH_AUTH_SOCK"]=="/synthetic/agent"
    assert "do-not-copy" not in str(env) and "HTTPS_PROXY" not in env and "GIT_TRACE" not in env
    assert "StrictHostKeyChecking=yes" in env["GIT_SSH_COMMAND"] and "HostName=github.com" in env["GIT_SSH_COMMAND"]


def test_public_origin_cannot_write(case):
    with pytest.raises(ProofError,match="Only private"):
        case.p.compare_and_swap(case.pub_base,case.pub_head)
    assert not case.prun.pushes


@pytest.mark.parametrize("error",[RuntimeError("synthetic token"),subprocess.TimeoutExpired("synthetic",1),
                                  SimpleNamespace(returncode=1,stdout=b"synthetic private secret",stderr=b"")])
def test_ambiguous_write_never_retries_or_logs(case,error):
    case.irun.push_outcome=error
    with pytest.raises(ProofError,match="outcome unknown") as exc:
        case.flow.sync(FEATURE_REF,apply=True)
    assert "synthetic" not in str(exc.value) and len(case.irun.pushes)==1


def test_writer_boundary_rejects_reverted_nonmirror_history(case):
    intermediate=commit(case.private,{**PRIVATE_BASE,"transient.txt":"synthetic"},(case.pri_base,),label="extra")
    head=commit(case.private,PRIVATE_HEAD,(intermediate,),label="remove extra")
    with pytest.raises(ProofError,match="Private changes outside mirrored YAML"):
        case.i.compare_and_swap(case.pri_base,head)
    assert not case.irun.pushes


def test_private_branch_cannot_change_after_local_approval(case):
    extra=commit(case.private_remote,PRIVATE_HEAD,(case.pri_head,),label="changed remote feature")
    git(case.private_remote,"update-ref",FEATURE_REF,extra,case.pri_head)
    # Remote object not available locally, or mismatch; both must reject.
    with pytest.raises(ProofError):
        case.flow.sync(FEATURE_REF,apply=True)
    assert not case.irun.pushes


def test_public_workflow_is_honest_and_private_workflow_removed():
    root=Path(__file__).resolve().parents[1]
    text=(root/".github/workflows/yaml-parity.yml").read_text()
    assert "public-yaml-check:" in text and "Private parity is not checked by CI." in text
    assert "secrets." not in text and "pull_request_target" not in text and "create-github-app-token" not in text
    assert "persist-credentials: false" in text
    assert not (root/".github/workflows/private-sync-after-merge.yml").exists()


# Private Actions mode: ephemeral synthetic credential, local fake HTTPS destinations.
import base64
from yaml_sync_github import run_workflow_sync, PinnedWorkflowTransport

WORKFLOW_TOKEN = "synthetic_ephemeral_token"
# Synthetic stateless token shape only; deliberately not a valid JWT or credential.
STATELESS_WORKFLOW_TOKEN = "ghs_123456_" + "aB-_" * 12 + "." + "cD-_" * 80 + "." + "eF-_" * 48
assert len(STATELESS_WORKFLOW_TOKEN) > 512
ACTION_PRIVATE_URL = "https://github.com/synthetic/private.git"


def workflow_environment(case, *, apply=False):
    git(case.private,"config","remote.origin.url",ACTION_PRIVATE_URL)
    git(case.private,"update-ref","HEAD",case.pri_base)
    return {"GITHUB_ACTIONS":"true","GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_REF":MAIN,
            "GITHUB_SERVER_URL":"https://github.com","GITHUB_WORKSPACE":str(case.private),
            "GITHUB_REPOSITORY":"synthetic/private","GITHUB_SHA":case.pri_base,
            "HA_SYNC_PUBLIC_REPOSITORY":"synthetic/public","HA_SYNC_BRANCH":FEATURE_REF.removeprefix("refs/heads/"),
            "HA_SYNC_PUBLIC_HEAD":case.pub_head,"HA_SYNC_PUBLIC_MERGE":case.merged,
            "HA_SYNC_PRIVATE_HEAD":case.pri_head,"HA_SYNC_APPLY":"true" if apply else "false",
            "HA_SYNC_PRIVATE_TOKEN":WORKFLOW_TOKEN}


def workflow_runner(case):
    def run(argv, **kwargs):
        # Both destinations are synthetic; public object DB is a fresh temp path.
        runner = case.irun if argv[2] == str(case.private) else case.prun
        return runner(argv, **kwargs)
    return run


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("token", [WORKFLOW_TOKEN, STATELESS_WORKFLOW_TOKEN], ids=["legacy", "stateless"])
def test_private_workflow_end_to_end_with_anonymous_public_data(case, apply, token):
    env = workflow_environment(case, apply=apply)
    env["HA_SYNC_PRIVATE_TOKEN"] = token
    result = run_workflow_sync(environment=env, runner=workflow_runner(case))
    assert result.already_synchronized is apply
    assert git(case.private_remote,"rev-parse",MAIN) == (case.pri_head if apply else case.pri_base)
    assert len(case.irun.pushes) == int(apply) and not case.prun.pushes
    assert any("fetch" in args for args,_ in case.prun.calls)
    assert not any("checkout" in args for args,_ in case.prun.calls)
    encoded = base64.b64encode(("x-access-token:"+token).encode()).decode()
    for args, kwargs in case.prun.calls:
        assert token not in str(args) and token not in str(kwargs["env"]) and encoded not in str(kwargs["env"])
        assert "GIT_CONFIG_COUNT" not in kwargs["env"]
    for args,kwargs in case.irun.calls:
        assert token not in str(args) and encoded not in str(args) and token not in str(kwargs["env"])
        if any(cmd in args for cmd in ("ls-remote","fetch","push")):
            assert kwargs["env"]["GIT_CONFIG_KEY_0"] == f"http.{ACTION_PRIVATE_URL}.extraHeader"
            assert kwargs["env"]["GIT_CONFIG_VALUE_0"] == "Authorization: Basic "+encoded
        else:
            assert "GIT_CONFIG_COUNT" not in kwargs["env"] and encoded not in str(kwargs["env"])


@pytest.mark.parametrize("token", ["", "a"*7, "a"*4097, "syn thetic", "synthetic\n", "synthetic\t",
                                   "synthetic\x00", "synthetic:token", "synthetic\u00e9"],
                         ids=["empty", "short", "over-cap", "space", "newline", "tab", "control", "colon", "non-ascii"])
def test_workflow_rejects_invalid_token_without_remote_or_detail(case, token):
    env = workflow_environment(case)
    env["HA_SYNC_PRIVATE_TOKEN"] = token
    with pytest.raises(ProofError) as error:
        run_workflow_sync(environment=env, runner=workflow_runner(case))
    assert str(error.value) == "Invalid ephemeral private workflow authentication"
    assert not case.irun.calls and not case.prun.calls


@pytest.mark.parametrize("field,value",[("GITHUB_REF","refs/heads/feature/synthetic"),("GITHUB_EVENT_NAME","pull_request"),
    ("GITHUB_ACTIONS","false"),("GITHUB_SERVER_URL","https://evil.invalid"),("HA_SYNC_PUBLIC_REPOSITORY","synthetic/private"),
    ("HA_SYNC_BRANCH","feature/x;echo bad"),("HA_SYNC_PUBLIC_HEAD","--option"),("HA_SYNC_APPLY","yes"),
    ("HA_SYNC_PRIVATE_TOKEN","token with newline\n")])
def test_workflow_rejects_untrusted_context_or_inputs_without_remote(case,field,value):
    env=workflow_environment(case);env[field]=value
    with pytest.raises(ProofError):
        run_workflow_sync(environment=env,runner=workflow_runner(case))
    assert not case.irun.calls and not case.prun.calls


@pytest.mark.parametrize("field",["HA_SYNC_PUBLIC_MERGE","HA_SYNC_PRIVATE_HEAD"])
def test_workflow_rejects_stale_immutable_refs_before_apply(case,field):
    env=workflow_environment(case,apply=True);env[field]="a"*40
    with pytest.raises(ProofError,match="reviewed workflow inputs"):
        run_workflow_sync(environment=env,runner=workflow_runner(case))
    assert not case.irun.pushes and not any("fetch" in args for args,_ in case.prun.calls)


def test_workflow_rejects_stale_private_main_checkout(case):
    env=workflow_environment(case,apply=True)
    git(case.private_remote,"update-ref",MAIN,case.pri_head,case.pri_base)
    with pytest.raises(ProofError,match="changed after dispatch"):
        run_workflow_sync(environment=env,runner=workflow_runner(case))
    assert not case.irun.pushes


def test_private_workflow_token_not_accepted_for_public_or_local(case):
    with pytest.raises(ProofError):
        GitOrigin(case.public,PUBLIC_URL,private=False,workflow=True,workflow_token=WORKFLOW_TOKEN)
    with pytest.raises(ProofError):
        GitOrigin(case.private,ACTION_PRIVATE_URL,private=True,workflow_token=WORKFLOW_TOKEN)
    with pytest.raises(ProofError):
        GitOrigin(case.private,ACTION_PRIVATE_URL,private=True,workflow=True)


def test_workflow_fetches_exact_missing_private_object_only(case,tmp_path):
    repo=tmp_path.resolve()/"empty-temp.git";repo.mkdir();git(repo,"init","--bare")
    git(repo,"config","remote.origin.url",ACTION_PRIVATE_URL)
    origin=GitOrigin(repo,ACTION_PRIVATE_URL,private=True,workflow=True,workflow_token=WORKFLOW_TOKEN,runner=case.irun)
    origin.fetch_objects(case.pri_head)
    assert git(repo,"rev-parse","--verify",case.pri_head+"^{commit}")==case.pri_head
    assert git(repo,"for-each-ref","--format=%(refname)")==""
    calls=[args for args,_ in case.irun.calls if "fetch" in args]
    assert len(calls)==1 and calls[0][-1]==case.pri_head and "--no-write-fetch-head" in calls[0]



def checkout_with_inactive_worktree_config(case, tmp_path):
    # Reproduce pinned actions/checkout v4.2.2 on a normal full checkout.
    checkout = tmp_path.resolve() / "checkout"
    checkout.mkdir()
    git(checkout, "init")
    copytree(case.private_remote / "objects", checkout / ".git" / "objects", dirs_exist_ok=True)
    git(checkout, "checkout", "--detach", case.pri_base)
    git(checkout, "sparse-checkout", "disable")
    git(checkout, "config", "--local", "--unset-all", "extensions.worktreeConfig")
    case.private = checkout
    assert git(checkout, "rev-parse", "--is-shallow-repository") == "false"
    worktree_config = checkout / ".git" / "config.worktree"
    assert worktree_config.is_file()
    return worktree_config


@pytest.mark.parametrize("apply", [False, True])
def test_workflow_accepts_checkout_generated_inactive_worktree_config(case, tmp_path, apply):
    metadata = checkout_with_inactive_worktree_config(case, tmp_path)
    before = metadata.read_bytes()
    result = run_workflow_sync(environment=workflow_environment(case, apply=apply), runner=workflow_runner(case))
    assert result.already_synchronized is apply
    assert metadata.read_bytes() == before
    assert git(case.private_remote, "rev-parse", MAIN) == (case.pri_head if apply else case.pri_base)
    assert len(case.irun.pushes) == int(apply) and not case.prun.pushes


@pytest.mark.parametrize("extension", ["true", "false"])
def test_workflow_rejects_worktree_extension_even_if_false(case, tmp_path, extension):
    checkout_with_inactive_worktree_config(case, tmp_path)
    env = workflow_environment(case, apply=True)
    git(case.private, "config", "--local", "extensions.worktreeConfig", extension)
    with pytest.raises(ProofError):
        run_workflow_sync(environment=env, runner=workflow_runner(case))
    assert not any("ls-remote" in args or "fetch" in args or "push" in args for args,_ in case.irun.calls)
    assert not case.prun.calls


@pytest.mark.parametrize("kind", ["symlink", "directory", "group-writable", "world-writable"])
def test_workflow_rejects_unsafe_worktree_config_metadata(case, tmp_path, kind):
    metadata = checkout_with_inactive_worktree_config(case, tmp_path)
    if kind == "symlink":
        metadata.unlink(); target = tmp_path / "synthetic-metadata"; target.write_text(""); metadata.symlink_to(target)
    elif kind == "directory":
        metadata.unlink(); metadata.mkdir()
    else:
        metadata.chmod(0o664 if kind == "group-writable" else 0o666)
    with pytest.raises(ProofError, match="Unsafe local Git repository metadata"):
        run_workflow_sync(environment=workflow_environment(case, apply=True), runner=workflow_runner(case))
    assert not case.irun.calls and not case.prun.calls


@pytest.mark.parametrize("role", ["local-private", "workflow-public"])
def test_inactive_worktree_config_not_allowed_in_other_modes(case, tmp_path, role):
    checkout_with_inactive_worktree_config(case, tmp_path)
    origin = GitOrigin(case.private, ACTION_PRIVATE_URL, private=role == "local-private",
                       workflow=role == "workflow-public", runner=case.irun, environment=case.env)
    with pytest.raises(ProofError, match="Use a complete reviewed Git clone"):
        origin.verify()
    assert not case.irun.calls


@pytest.mark.parametrize("name", ["commondir", "shallow", "info/grafts", "objects/info/alternates", "objects/info/http-alternates"])
def test_workflow_still_rejects_all_other_forbidden_layout_metadata(case, tmp_path, name):
    metadata = checkout_with_inactive_worktree_config(case, tmp_path)
    env = workflow_environment(case, apply=True)
    (metadata.parent / name).touch()
    with pytest.raises(ProofError, match="Use a complete reviewed Git clone"):
        run_workflow_sync(environment=env, runner=workflow_runner(case))
    assert not case.irun.calls and not case.prun.calls


@pytest.mark.parametrize("conditional", [False, True])
def test_workflow_rejects_include_directives_before_effective_config_reads(case, tmp_path, conditional):
    metadata = checkout_with_inactive_worktree_config(case, tmp_path)
    env = workflow_environment(case, apply=True)
    sentinel = tmp_path / "synthetic-include"
    sentinel.write_text("[user]\n\tname = Synthetic\n")
    key = "includeif.gitdir:" + str(metadata.parent) + ".path" if conditional else "include.path"
    git(case.private, "config", "--local", key, str(sentinel))
    with pytest.raises(ProofError, match="Unexpected Git"):
        run_workflow_sync(environment=env, runner=workflow_runner(case))
    assert len(case.irun.calls) == 1 and not case.prun.calls
    args, _ = case.irun.calls[0]
    assert "--file" in args and str(metadata.parent / "config") in args
    assert "--no-includes" in args and "--name-only" in args


def test_workflow_inactive_worktree_config_requires_nonbare_checkout(case, tmp_path):
    checkout_with_inactive_worktree_config(case, tmp_path)
    env = workflow_environment(case, apply=True)
    git(case.private, "config", "--local", "core.bare", "true")
    with pytest.raises(ProofError, match="Use a complete reviewed Git clone"):
        run_workflow_sync(environment=env, runner=workflow_runner(case))
    assert not any("ls-remote" in args or "fetch" in args or "push" in args for args,_ in case.irun.calls)
    assert not case.prun.calls

def test_workflow_ordinary_credential_helper_not_executed(case):
    env=workflow_environment(case,apply=True)
    git(case.private,"config","credential.helper","synthetic")
    with pytest.raises(ProofError,match="Unexpected Git URL"):
        run_workflow_sync(environment=env,runner=workflow_runner(case))
    assert not any("ls-remote" in args or "push" in args for args,_ in case.irun.calls)


def test_workflow_checkout_https_without_dot_git_uses_pinned_header_destination(case):
    env=workflow_environment(case,apply=True)
    git(case.private,"config","remote.origin.url",ACTION_PRIVATE_URL.removesuffix(".git"))
    result=run_workflow_sync(environment=env,runner=workflow_runner(case))
    assert result.already_synchronized and len(case.irun.pushes)==1
    for args,kw in case.irun.calls:
        if any(cmd in args for cmd in ("ls-remote","fetch","push")):
            assert ACTION_PRIVATE_URL in args and "origin" not in args
            assert kw["env"]["GIT_CONFIG_KEY_0"]==f"http.{ACTION_PRIVATE_URL}.extraHeader"


@pytest.mark.parametrize("url", ["https://github.com/synthetic/wrong", "https://github.com/synthetic/private/",
                                  "https://token@github.com/synthetic/private"])
def test_workflow_checkout_other_url_variants_rejected(case,url):
    env=workflow_environment(case,apply=True)
    git(case.private,"config","remote.origin.url",url)
    with pytest.raises(ProofError,match="Origin fetch/push URL"):
        run_workflow_sync(environment=env,runner=workflow_runner(case))
    assert not any("ls-remote" in args or "push" in args for args,_ in case.irun.calls)


def test_workflow_dispatch_private_main_pinned_across_object_fetch(case):
    env=workflow_environment(case,apply=True)
    intermediate=commit(case.private_remote,PRIVATE_BASE,(case.pri_base,),label="same YAML but new main")
    target=commit(case.private_remote,PRIVATE_HEAD,(intermediate,),label="approved feature after intermediate")
    git(case.private_remote,"update-ref",FEATURE_REF,target,case.pri_head)
    env["HA_SYNC_PRIVATE_HEAD"]=target
    def race():
        case.prun.before_fetch=None
        git(case.private_remote,"update-ref",MAIN,intermediate,case.pri_base)
    case.prun.before_fetch=race
    with pytest.raises(ProofError,match="Private main changed after dispatch"):
        run_workflow_sync(environment=env,runner=workflow_runner(case))
    assert git(case.private_remote,"rev-parse",MAIN)==intermediate and not case.irun.pushes


from yaml_sync_github import run_discovered_workflow_sync


def discovery_environment(case, *, event="schedule", bound=True):
    env = workflow_environment(case, apply=True)
    for key in ("HA_SYNC_BRANCH","HA_SYNC_PUBLIC_HEAD","HA_SYNC_PUBLIC_MERGE","HA_SYNC_PRIVATE_HEAD","HA_SYNC_APPLY"):
        env.pop(key)
    env.update(GITHUB_EVENT_NAME=event, HA_SYNC_ANCHOR_PUBLIC_SHA=case.pub_base,
               HA_SYNC_ANCHOR_PRIVATE_SHA=case.pri_base, HA_SYNC_PRIVATE_TOKEN=STATELESS_WORKFLOW_TOKEN)
    if bound:
        git(case.private_remote, "update-ref", "refs/tags/ha-sync/"+case.pub_head,case.pri_head)
    return env


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_zero_input_discovery_exact_tag_not_mutable_branch_and_idempotent(case,event):
    env=discovery_environment(case,event=event)
    git(case.private_remote,"update-ref",FEATURE_REF,case.pri_base,case.pri_head)
    plan=run_discovered_workflow_sync(environment=env,runner=workflow_runner(case))
    assert plan.already_synchronized and git(case.private_remote,"rev-parse",MAIN)==case.pri_head
    assert len(case.irun.pushes)==1 and not case.prun.pushes
    assert all(FEATURE_REF not in args for args,_ in case.irun.calls)
    assert git(case.private_remote,"rev-parse","refs/tags/ha-sync/"+case.pub_head)==case.pri_head
    env["GITHUB_SHA"]=case.pri_head; git(case.private,"update-ref","HEAD",case.pri_head)
    assert run_discovered_workflow_sync(environment=env,runner=workflow_runner(case)).already_synchronized
    assert len(case.irun.pushes)==1
    encoded=base64.b64encode(("x-access-token:"+STATELESS_WORKFLOW_TOKEN).encode()).decode()
    assert all(encoded not in str(kwargs["env"]) and STATELESS_WORKFLOW_TOKEN not in str(args) for args,kwargs in case.prun.calls)
    assert all(encoded not in str(args) and STATELESS_WORKFLOW_TOKEN not in str(args) for args,_ in case.irun.calls)


def test_zero_input_discovery_allows_trailing_unchanged_public_main(case):
    docs=commit(case.public_remote,{**PUBLIC_HEAD,"README.md":"synthetic docs"},(case.merged,),label="docs squash")
    git(case.public_remote,"update-ref",MAIN,docs,case.merged)
    env=discovery_environment(case)
    plan=run_discovered_workflow_sync(environment=env,runner=workflow_runner(case))
    assert plan.public_merge==case.merged and plan.already_synchronized and len(case.irun.pushes)==1


def test_zero_input_discovery_code_only_never_writes(case):
    docs=commit(case.public_remote,{**PUBLIC_BASE,"README.md":"synthetic docs"},(case.pub_base,),label="docs squash")
    git(case.public_remote,"update-ref",MAIN,docs,case.merged)
    env=discovery_environment(case,bound=False)
    assert run_discovered_workflow_sync(environment=env,runner=workflow_runner(case)).already_synchronized
    assert not case.irun.pushes and not case.prun.pushes


@pytest.mark.parametrize("kind", ["missing","annotated","wrong_anchor","wrong_private_main","multiple","bad_event"])
def test_zero_input_discovery_invalid_binding_or_state_never_writes(case,kind):
    env=discovery_environment(case,bound=kind not in ("missing","annotated"))
    if kind=="annotated": git(case.private_remote,"tag","-a","ha-sync/"+case.pub_head,case.pri_head,"-m","synthetic annotated tag")
    elif kind=="wrong_anchor": env["HA_SYNC_ANCHOR_PUBLIC_SHA"]=case.pub_head
    elif kind=="wrong_private_main":
        other=commit(case.private_remote,PRIVATE_BASE,(case.pri_base,),label="admin change")
        git(case.private_remote,"update-ref",MAIN,other,case.pri_base)
    elif kind=="multiple":
        head=commit(case.public_remote,PUBLIC_BASE,(case.merged,),label="public revert head")
        merge=commit(case.public_remote,PUBLIC_BASE,(case.merged,head),label="second promotion")
        private=commit(case.private_remote,PRIVATE_BASE,(case.pri_head,),label="private revert")
        git(case.public_remote,"update-ref",MAIN,merge,case.merged)
        git(case.private_remote,"update-ref","refs/tags/ha-sync/"+head,private)
    elif kind=="bad_event": env["GITHUB_EVENT_NAME"]="pull_request"
    with pytest.raises(ProofError): run_discovered_workflow_sync(environment=env,runner=workflow_runner(case))
    assert not case.irun.pushes and not case.prun.pushes


@pytest.mark.parametrize("kind", ["tip","binding","private_main"])
def test_zero_input_discovery_rechecks_refs_before_apply(case,kind):
    env=discovery_environment(case)
    base_runner=workflow_runner(case)
    seen=0
    def run(argv,**kwargs):
        nonlocal seen
        if argv[2]==str(case.private) and "ls-remote" in argv and any("refs/tags/ha-sync/" in a for a in argv):
            seen+=1
            if seen==2:
                if kind=="tip":
                    tip=commit(case.public_remote,{**PUBLIC_HEAD,"README.md":"race"},(case.merged,),label="new public tip")
                    git(case.public_remote,"update-ref",MAIN,tip,case.merged)
                elif kind=="binding": git(case.private_remote,"update-ref","refs/tags/ha-sync/"+case.pub_head,case.pri_base,case.pri_head)
                else: git(case.private_remote,"update-ref",MAIN,case.pri_head,case.pri_base)
        return base_runner(argv,**kwargs)
    with pytest.raises(ProofError): run_discovered_workflow_sync(environment=env,runner=run)
    assert not case.irun.pushes and not case.prun.pushes


def test_zero_input_discovery_postwrite_binding_mutation_is_unknown(case):
    env=discovery_environment(case)
    def race(): git(case.private_remote,"update-ref","refs/tags/ha-sync/"+case.pub_head,case.pri_base,case.pri_head)
    case.irun.before_push=race
    with pytest.raises(ProofError,match="outcome unverified"):
        run_discovered_workflow_sync(environment=env,runner=workflow_runner(case))
    assert len(case.irun.pushes)==1
