"""One-shot, read-only-first local synchronization. No App or stored proofs."""
from __future__ import annotations

from pathlib import Path
from typing import Protocol

from yaml_sync_proof import ProofError, SyncPlan, SyncState, _feature_ref, plan_sync


class SyncTransport(Protocol):
    def read_state(self, feature_ref: str) -> SyncState: ...
    def compare_and_swap(self, expected_main: str, target: str) -> bool: ...


class LocalSyncFlow:
    """Verify live origin bindings, immutable objects and exact private update.

    Dry-run reads only. Apply repeats state just before the exact lease and
    verifies its outcome. No cross-repository atomicity is presumed.
    """

    def __init__(self, public_repo: Path, private_repo: Path, transport: SyncTransport):
        self.public_repo, self.private_repo, self.transport = public_repo, private_repo, transport

    def _state(self, ref: str) -> SyncState:
        try:
            state = self.transport.read_state(ref)
        except ProofError:
            raise
        except Exception:
            raise ProofError("Cannot verify origin state") from None
        if type(state) is not SyncState:
            raise ProofError("Invalid origin state")
        return state

    def sync(self, feature_ref: str, *, apply: bool = False) -> SyncPlan:
        feature_ref = _feature_ref(feature_ref)
        if type(apply) is not bool:
            raise ProofError("Explicit apply flag required")
        state = self._state(feature_ref)
        plan = plan_sync(self.public_repo, self.private_repo, state)
        if not apply or plan.already_synchronized:
            return plan
        # Exact intended refs and actual public main must still match before
        # attempting a write; the server-side private main lease is final guard.
        if self._state(feature_ref) != state:
            raise ProofError("Origin state changed; no private update attempted")
        try:
            outcome = self.transport.compare_and_swap(plan.expected_private_main, plan.target_private_commit)
        except Exception:
            raise ProofError("Private update outcome unknown; inspect origin before retrying") from None
        if outcome is False:
            raise ProofError("Private main changed; exact update rejected")
        if outcome is not True:
            raise ProofError("Private update outcome unknown; inspect origin before retrying")
        try:
            verified_state = self._state(feature_ref)
            if (verified_state.public_main != state.public_main or verified_state.public_head != state.public_head
                or verified_state.private_main != plan.target_private_commit
                or verified_state.private_head != state.private_head
                or verified_state.private_feature != state.private_feature):
                raise ProofError("Origin state changed after update")
            verified = plan_sync(self.public_repo, self.private_repo, verified_state)
            if not verified.already_synchronized:
                raise ProofError("Private result not verified")
            return verified
        except Exception:
            raise ProofError("Private update attempted but outcome unverified; reconcile before retrying") from None
