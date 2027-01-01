"""One-shot local sync orchestration with synthetic refs, no network."""
from dataclasses import replace
import pytest
from test_yaml_sync_proof import pair, FEATURE_REF
from yaml_sync_app import LocalSyncFlow
from yaml_sync_proof import ProofError


class Transport:
    def __init__(self, state):
        self.state, self.reads, self.writes = state, 0, []
        self.on_read = None
        self.outcome = True

    def read_state(self, ref):
        assert ref == FEATURE_REF
        self.reads += 1
        if self.on_read:
            self.on_read(self)
        return self.state

    def compare_and_swap(self, old, target):
        self.writes.append((old,target))
        if self.outcome is True and self.state.private_main == old:
            self.state = replace(self.state, private_main=target)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@pytest.fixture
def case(pair):
    transport = Transport(pair.state)
    return transport, LocalSyncFlow(pair.public,pair.private,transport)


def test_default_dry_run_does_not_write(pair,case):
    transport,flow=case
    assert not flow.sync(FEATURE_REF).already_synchronized
    assert transport.writes == [] and transport.state == pair.state


def test_apply_exact_once_and_idempotent(pair,case):
    transport,flow=case
    assert flow.sync(FEATURE_REF,apply=True).already_synchronized
    assert transport.writes == [(pair.pri_base,pair.pri_head)]
    assert flow.sync(FEATURE_REF,apply=True).already_synchronized
    assert len(transport.writes)==1


@pytest.mark.parametrize("field",["public_main","public_head","private_main","private_head","private_feature"])
def test_ref_change_before_write_fails_closed(case,field):
    transport,flow=case
    def mutate(t):
        if t.reads==2:
            t.state=replace(t.state,**{field:"e"*40})
    transport.on_read=mutate
    with pytest.raises(ProofError,match="Origin state changed"):
        flow.sync(FEATURE_REF,apply=True)
    assert not transport.writes


@pytest.mark.parametrize("outcome",[False,None,"unknown",RuntimeError("synthetic secret")])
def test_rejected_unknown_outcomes_no_retry(case,outcome):
    transport,flow=case
    transport.outcome=outcome
    with pytest.raises(ProofError) as error:
        flow.sync(FEATURE_REF,apply=True)
    assert len(transport.writes)==1 and "synthetic secret" not in str(error.value)


def test_apply_readback_public_change_requires_reconcile(case):
    transport,flow=case
    def mutate(t):
        if t.reads==3:
            t.state=replace(t.state,public_main="d"*40)
    transport.on_read=mutate
    with pytest.raises(ProofError,match="outcome unverified"):
        flow.sync(FEATURE_REF,apply=True)
    assert len(transport.writes)==1


def test_no_apply_if_parity_invalid(case):
    transport,flow=case
    transport.state=replace(transport.state,private_feature=None)
    with pytest.raises(ProofError):
        flow.sync(FEATURE_REF,apply=True)
    assert not transport.writes


def test_explicit_apply_boolean(case):
    transport,flow=case
    with pytest.raises(ProofError):
        flow.sync(FEATURE_REF,apply="yes")
    assert not transport.writes
