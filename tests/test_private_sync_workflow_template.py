"""Private workflow template guards and anonymous verifier extraction, offline only."""
from pathlib import Path
import os
import shlex
import subprocess

import pytest
import yaml

from test_yaml_sync_proof import git, commit, MAIN

ROOT=Path(__file__).resolve().parents[1]
TEMPLATE=ROOT/"scripts/private_sync_workflow_template.yml"
VERIFIER_FILES=("yaml_flow.py","yaml_sync_proof.py","yaml_sync_app.py","yaml_sync_github.py","check_yaml_parity.py","sanitize_yaml.py")


def doc():
    return yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))


def step(name):
    return next(s for s in doc()["jobs"]["sync"]["steps"] if s.get("id")==name)


def test_private_template_schedule_and_dispatch_without_inputs():
    workflow=doc()
    events=workflow.get("on",workflow.get(True))
    assert events=={"workflow_dispatch":None,"schedule":[{"cron":"17 * * * *"}]}
    assert workflow["concurrency"]["cancel-in-progress"] is False
    assert workflow["permissions"]=={} and workflow["jobs"]["sync"]["permissions"]=={"contents":"write"}
    assert workflow["jobs"]["guard"]["permissions"]=={} and workflow["jobs"]["sync"]["needs"]=="guard"
    assert workflow["jobs"]["guard"]["if"] == "${{ github.event_name == 'workflow_dispatch' || (github.event_name == 'schedule' && vars.HA_SYNC_SCHEDULE_ENABLED == 'true') }}"
    condition=workflow["jobs"]["sync"]["if"]
    assert "github.ref == 'refs/heads/main'" in condition and "github.event.repository.private == true" in condition
    assert "github.event.repository.default_branch == 'main'" in condition
    assert "needs.guard.result == 'success'" in condition and "always()" not in condition
    assert not (ROOT/".github/workflows/private_sync_workflow_template.yml").exists()


def test_private_template_trusted_pin_and_only_private_token_step():
    steps=doc()["jobs"]["sync"]["steps"]
    checkout=steps[0]
    assert len(checkout["uses"].split("@")[1])==40 and checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]=={"ref":"${{ github.sha }}","fetch-depth":0,"persist-credentials":False,"submodules":False}
    verifier=step("trusted-verifier")
    assert verifier["env"]=={"PUBLIC_REPO":"${{ vars.HA_PUBLIC_REPOSITORY }}","VERIFIER_SHA":"${{ vars.HA_SYNC_VERIFIER_SHA }}"}
    assert "env -i" in verifier["run"] and "GIT_CONFIG_GLOBAL=/dev/null" in verifier["run"]
    assert "refs/heads/main:refs/heads/reviewed-main" in verifier["run"] and "merge-base --is-ancestor" in verifier["run"]
    final=step("verified-sync")
    assert final["env"]["HA_SYNC_PRIVATE_TOKEN"]=="${{ github.token }}"
    assert final["env"]=={"HA_SYNC_PRIVATE_TOKEN":"${{ github.token }}","HA_SYNC_PUBLIC_REPOSITORY":"${{ vars.HA_PUBLIC_REPOSITORY }}",
                          "HA_SYNC_ANCHOR_PUBLIC_SHA":"${{ vars.HA_SYNC_ANCHOR_PUBLIC_SHA }}","HA_SYNC_ANCHOR_PRIVATE_SHA":"${{ vars.HA_SYNC_ANCHOR_PRIVATE_SHA }}"}
    assert "ha-yaml-verifier/scripts/yaml_flow.py" in final["run"] and "discover-private-action" in final["run"]
    for s in steps:
        if s is not final and s.get("id")!="verified-sync":
            assert "github.token" not in str(s.get("env",{})) and "HA_SYNC_PRIVATE_TOKEN" not in str(s.get("env",{}))
        assert "${{" not in s.get("run","")  # inputs only in env, never shell interpolation.
    raw=TEMPLATE.read_text()
    assert "secrets." not in raw and "upload-artifact" not in raw and "pull_request_target" not in raw


@pytest.fixture
def verifier_repo(tmp_path):
    root=tmp_path.resolve();repo=root/"synthetic-public.git";repo.mkdir();git(repo,"init","--bare")
    files={"scripts/"+name:"reviewed synthetic "+name+"\n" for name in VERIFIER_FILES}
    pin=commit(repo,files,label="reviewed verifier")
    newer=commit(repo,{**files,"scripts/yaml_flow.py":"unreviewed candidate code\n"},(pin,),label="later public main")
    side=commit(repo,files,label="unmerged side branch")
    git(repo,"update-ref",MAIN,newer)
    return repo,pin,side,files


def bootstrap(verifier_repo,tmp_path,*,pin=None,slug="synthetic/public"):
    repo,reviewed,_,_=verifier_repo
    runner=tmp_path.resolve()/"runner";runner.mkdir()
    # The template itself uses fixed HTTPS only. Replace that one destination
    # and protocol in a test copy with a private synthetic local bare repo.
    script=step("trusted-verifier")["run"].replace('"https://github.com/${PUBLIC_REPO}.git"',shlex.quote(str(repo)))
    script=script.replace("GIT_ALLOW_PROTOCOL=https","GIT_ALLOW_PROTOCOL=file")
    env={"PATH":"/usr/bin:/bin","LC_ALL":"C","PUBLIC_REPO":slug,"GITHUB_REPOSITORY":"synthetic/private",
         "VERIFIER_SHA":reviewed if pin is None else pin,"RUNNER_TEMP":str(runner)}
    result=subprocess.run(["/bin/bash","-euo","pipefail","-c",script],env=env,capture_output=True,text=True)
    return result,runner


def test_bootstrap_extracts_only_exact_reviewed_scripts_not_newer_public_code(verifier_repo,tmp_path):
    result,runner=bootstrap(verifier_repo,tmp_path)
    assert result.returncode==0,result.stdout+result.stderr
    _,_,_,files=verifier_repo
    trusted=runner/"ha-yaml-verifier"
    assert sorted(p.name for p in (trusted/"scripts").iterdir())==sorted(VERIFIER_FILES)
    for relative,content in files.items():
        assert (trusted/relative).read_text()==content
    assert "unreviewed candidate code" not in (trusted/"scripts/yaml_flow.py").read_text()


@pytest.mark.parametrize("mode",["unmerged_pin","malformed_sha","malformed_slug","same_repo"])
def test_bootstrap_refuses_invalid_pin_or_repo(verifier_repo,tmp_path,mode):
    _,_,side,_=verifier_repo
    opts={"unmerged_pin":{"pin":side},"malformed_sha":{"pin":"main"},
          "malformed_slug":{"slug":"synthetic/public;echo bad"},"same_repo":{"slug":"SYNTHETIC/PRIVATE"}}[mode]
    result,_=bootstrap(verifier_repo,tmp_path,**opts)
    assert result.returncode!=0 and "Cannot verify the owner-pinned" in result.stdout


@pytest.mark.parametrize("ref,private,default,event,success", [(MAIN,"true","main","workflow_dispatch",True),
    (MAIN,"true","main","schedule",True),(MAIN,"true","main","pull_request",False),
    ("refs/heads/feature/synthetic","true","main","workflow_dispatch",False),(MAIN,"false","main","schedule",False),
    (MAIN,"true","other","workflow_dispatch",False)])
def test_guard_returns_explicit_failure_not_skipped_success(ref,private,default,event,success):
    run=doc()["jobs"]["guard"]["steps"][0]["run"]
    env={"PATH":"/usr/bin:/bin","GITHUB_REF":ref,"GITHUB_EVENT_NAME":event,"REPOSITORY_PRIVATE":private,"DEFAULT_BRANCH":default}
    result=subprocess.run(["/bin/bash","-euo","pipefail","-c",run],env=env,capture_output=True,text=True)
    assert (result.returncode==0) is success


@pytest.mark.parametrize("event,enabled,expected",[("schedule","",False),("schedule","false",False),
    ("schedule","TRUE",True),("schedule","true",True),("workflow_dispatch","",True),
    ("workflow_dispatch","false",True),("pull_request","true",False)])
def test_schedule_opt_in_gate_contract(event,enabled,expected):
    # Verify the literal Actions expression and its independent event/flag
    # truth table without creating or running any real scheduled job.
    condition=doc()["jobs"]["guard"]["if"]
    assert condition=="${{ github.event_name == 'workflow_dispatch' || (github.event_name == 'schedule' && vars.HA_SYNC_SCHEDULE_ENABLED == 'true') }}"
    assert (event=="workflow_dispatch" or (event=="schedule" and enabled.casefold()=="true")) is expected
