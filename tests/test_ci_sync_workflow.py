"""Public-only CI checks: ordinary file integrity and F13 known-pattern safety."""
import os
from pathlib import Path
import re
from shutil import copyfile
import shlex
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/yaml-parity.yml"
MIRRORS = {"automations.yaml": "[]\n", "configuration.yaml": "device_id: masked_device_aaaaaaaaaaaaaaaa\n"}
GIT_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}


def job():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["public-yaml-check"]


def step(name):
    return next(s for s in job()["steps"] if s.get("id") == name)


def test_public_ci_is_honest_read_only_and_no_private_workflow():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert not re.search(r"\$\{\{\s*secrets\b", source)
    assert "create-github-app-token" not in source and "pull_request_target" not in source
    assert "private parity" in source.lower() and "public-yaml-check:" in source
    assert job()["permissions"] == {"contents":"read"}
    checkout = job()["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["persist-credentials"] is False and "repository" not in checkout["with"]
    assert checkout["with"]["ref"] == step("mirror-shape")["env"]["MERGE_SHA"]
    assert not (ROOT / ".github/workflows/private-sync-after-merge.yml").exists()
    assert "assert_public_safe" in step("public-safety")["run"]


def git(repo, *args, input=None):
    return subprocess.run(["/usr/bin/git", "-C", str(repo), *args], input=input, env=GIT_ENV,
                          text=True, capture_output=True, check=True).stdout.strip()


def commit_tree(repo, files, parents=(), mode_overrides=None, *, label):
    modes = mode_overrides or {}
    rows = []
    for name, body in sorted(files.items()):
        blob = git(repo,"hash-object","-w","--stdin",input=body)
        rows.append(f"{modes.get(name,'100644')} blob {blob}\t{name}\n")
    tree = git(repo,"mktree",input="".join(rows))
    parent_args=[part for parent in parents for part in ("-p",parent)]
    return git(repo,"commit-tree",tree,*parent_args,"-m",label)


@pytest.fixture
def scope_repository(tmp_path):
    repo=tmp_path/"synthetic.git";repo.mkdir();git(repo,"init","--bare")
    git(repo,"config","user.name","Synthetic Test");git(repo,"config","user.email","synthetic@example.com")
    return repo


@pytest.mark.parametrize("scenario,success", [("unchanged",True),("ordinary_yaml_change",True),("docs",True),
    ("missing",False),("renamed",False),("symlink",False),("executable",False),
    ("invalid_sha",False),("different_checkout",False),("missing_commit",False)])
def test_public_shape_checks_actual_commit_not_private_parity(scope_repository,scenario,success):
    repo=scope_repository
    root=commit_tree(repo,MIRRORS,label="root")
    files=dict(MIRRORS);modes={}
    if scenario=="ordinary_yaml_change": files["automations.yaml"]="- alias: synthetic\n"
    elif scenario=="docs":files["README.md"]="public docs"
    elif scenario in {"missing","renamed"}:
        value=files.pop("configuration.yaml")
        if scenario=="renamed":files["other.yaml"]=value
    elif scenario=="symlink":modes["configuration.yaml"]="120000"
    elif scenario=="executable":modes["configuration.yaml"]="100755"
    commit=commit_tree(repo,files,(root,),modes,label="candidate")
    git(repo,"update-ref","HEAD",root if scenario=="different_checkout" else commit)
    sha={"invalid_sha":"bad","missing_commit":"f"*40}.get(scenario,commit)
    result=subprocess.run(["/bin/bash","-euo","pipefail","-c",step("mirror-shape")["run"]],
                          cwd=repo,env={**GIT_ENV,"MERGE_SHA":sha},capture_output=True,text=True)
    assert (result.returncode==0) is success
    assert ("Private parity is not checked by CI." in result.stdout) is success


@pytest.mark.parametrize("configuration,success", [
    ("device_id: masked_device_aaaaaaaaaaaaaaaa\n",True),
    ("device_id: '1234567890abcdef'\n",False),
    ('entity_id: "\\x61bcdef1234567890"\n',False),
    ("service: notify.mobile_app_synthetic_phone\n",False),
    ("device_id: masked_device_invalid\n",False),
    ("device_id: [invalid\n",False),
])
def test_public_f13_scanner_fails_known_sensitive_patterns_without_raw_output(tmp_path,configuration,success):
    root=tmp_path.resolve();(root/"scripts").mkdir()
    copyfile(ROOT/"scripts/sanitize_yaml.py",root/"scripts/sanitize_yaml.py")
    (root/"configuration.yaml").write_text(configuration)
    (root/"automations.yaml").write_text("[]\n")
    run=step("public-safety")["run"].replace('"$RUNNER_TEMP/public-yaml-venv/bin/python"',shlex.quote(sys.executable))
    result=subprocess.run(["/bin/bash","-euo","pipefail","-c",run],cwd=root,
                          env={**GIT_ENV,"PYTHONDONTWRITEBYTECODE":"1"},capture_output=True,text=True)
    assert (result.returncode==0) is success
    assert configuration.strip() not in result.stdout+result.stderr


# Release migration bridge: retain the old required check name without any
# private credential or parity claim, and block every public YAML change.
def bridge_job():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["yaml-parity"]


def bridge_step():
    return next(s for s in bridge_job()["steps"] if s.get("id") == "migration-bridge")


def test_migration_bridge_retains_required_context_without_private_access():
    bridge=bridge_job()
    assert bridge["permissions"]=={"contents":"read"}
    checkout=bridge["steps"][0]
    assert checkout["with"]["persist-credentials"] is False and checkout["with"]["fetch-depth"]==0
    assert "repository" not in checkout["with"]
    assert set(bridge_step()["env"])=={"BASE_SHA","HEAD_SHA","MERGE_SHA"}
    text=WORKFLOW.read_text()
    assert "secrets." not in text and "create-github-app-token" not in text
    assert "private parity not checked" in bridge_step()["run"].lower()


@pytest.mark.parametrize("scenario,success",[("code_only",True),("base_only",True),("head_yaml",False),
    ("merge_only",False),("head_reverted_in_merge",False),("delete",False),("rename",False),
    ("symlink",False),("executable",False),("wrong_parent_order",False),("single_parent",False),
    ("invalid_head",False),("missing_head",False),("wrong_checkout",False)])
def test_migration_bridge_blocks_yaml_changes_and_unverifiable_history(scope_repository,scenario,success):
    repo=scope_repository
    root=commit_tree(repo,MIRRORS,label="common ancestor")
    base_files={**MIRRORS,"base.txt":"base only"}
    if scenario=="base_only":base_files["configuration.yaml"]="device_id: masked_device_bbbbbbbbbbbbbbbb\n"
    base=commit_tree(repo,base_files,(root,),label="base")
    head_files={**MIRRORS,"head.txt":"unrelated feature"};modes={}
    if scenario in ("head_yaml","head_reverted_in_merge"):head_files["automations.yaml"]="- alias: synthetic\n"
    elif scenario in ("delete","rename"):
        data=head_files.pop("configuration.yaml")
        if scenario=="rename":head_files["other.yaml"]=data
    elif scenario=="symlink":modes["configuration.yaml"]="120000"
    elif scenario=="executable":modes["configuration.yaml"]="100755"
    head=commit_tree(repo,head_files,(root,),modes,label="head")
    merge_files={**base_files,**head_files}
    if scenario=="base_only":merge_files["configuration.yaml"]=base_files["configuration.yaml"]
    elif scenario=="merge_only":merge_files["automations.yaml"]="- alias: synthetic\n"
    elif scenario=="head_reverted_in_merge":merge_files["automations.yaml"]=MIRRORS["automations.yaml"]
    elif scenario in ("delete","rename"):merge_files.pop("configuration.yaml")
    parents=(base,head)
    if scenario=="wrong_parent_order":parents=(head,base)
    elif scenario=="single_parent":parents=(base,)
    merge=commit_tree(repo,merge_files,parents,modes,label="public test merge")
    git(repo,"update-ref","HEAD",base if scenario=="wrong_checkout" else merge)
    env={**GIT_ENV,"BASE_SHA":base,"HEAD_SHA":{"invalid_head":"invalid","missing_head":"f"*40}.get(scenario,head),"MERGE_SHA":merge}
    result=subprocess.run(["/bin/bash","-euo","pipefail","-c",bridge_step()["run"]],cwd=repo,env=env,capture_output=True,text=True)
    assert (result.returncode==0) is success
    assert ("Code-only migration gate passed" in result.stdout) is success
