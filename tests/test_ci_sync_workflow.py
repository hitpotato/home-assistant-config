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
    workflow = yaml.safe_load(source)
    assert workflow.get("on", workflow.get(True)) == {"pull_request": None}
    assert set(workflow["jobs"]) == {"public-yaml-check"}
    assert "migration-bridge" not in source and "Require unchanged public mirror blobs" not in source
    assert "if" not in job() and "continue-on-error" not in job()
    assert all("if" not in item and "continue-on-error" not in item for item in job()["steps"])
    assert not re.search(r"\$\{\{\s*secrets\b", source)
    assert "create-github-app-token" not in source and "pull_request_target" not in source
    assert "private parity" in source.lower() and "public-yaml-check:" in source
    assert job()["permissions"] == {"contents":"read"}
    checkout = job()["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["persist-credentials"] is False and "repository" not in checkout["with"]
    assert "token" not in checkout["with"] and "github.token" not in source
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
