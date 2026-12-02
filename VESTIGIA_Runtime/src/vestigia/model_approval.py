from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .models import ProviderReply
from .endpoint_identity import endpoint_fingerprint

if TYPE_CHECKING:
    from .legible import LegibleLedger


class ModelApprovalRequired(PermissionError):
    def __init__(self, *, turn_id: str, receipt_id: str, earlier_tool_attempts: int,
                 pre_dispatch: bool = False, notice: str | None = None) -> None:
        self.receipt_id = receipt_id
        self.earlier_tool_attempts = earlier_tool_attempts
        message = (
            f"⚠️ Model approval required. The Runtime stopped before the provider request. Inspect turn {turn_id}."
            if pre_dispatch else
            "⚠️ Model approval required. The Runtime paused before acting on this reply. "
            f"Inspect turn {turn_id}."
        )
        if notice is not None:
            message = notice
        if earlier_tool_attempts:
            message += " Earlier approved rounds may already have acted."
        super().__init__(message)


class ModelApprovalGate:
    """Check observable response identity before handing output to effectful consumers."""

    def __init__(self, policy: object, ledger: LegibleLedger) -> None:
        if not isinstance(policy, dict) or set(policy) - {"enabled", "routes", "pre_dispatch", "endpoints"}:
            raise ValueError("model_approval must contain only enabled, pre_dispatch, routes and endpoints")
        enabled = policy.get("enabled", False)
        pre_dispatch = policy.get("pre_dispatch", False)
        routes = policy.get("routes", {})
        if not isinstance(enabled, bool) or not isinstance(pre_dispatch, bool) or not isinstance(routes, dict):
            raise ValueError("model_approval.enabled and pre_dispatch must be booleans and routes a mapping")
        if pre_dispatch and not enabled:
            raise ValueError("pre_dispatch requires model_approval.enabled")
        self.enabled = enabled
        self.pre_dispatch = pre_dispatch
        self.ledger = ledger
        self.routes: dict[str, dict[str, Any]] = {}
        self.endpoint_pins: dict[str, str] = {}
        for route, identity in routes.items():
            if not isinstance(route, str) or not route or route != route.strip().lower():
                raise ValueError("model_approval routes must be lowercase route names")
            if not isinstance(identity, dict) or set(identity) != {
                "provider", "model", "reported_model"
            }:
                raise ValueError("Each model approval requires provider, model, and reported_model")
            if any(not self._identifier(identity[field]) for field in ("provider", "model")):
                raise ValueError("Approved provider and model IDs must be nonempty strings")
            reported = identity["reported_model"]
            if reported is not None and not self._identifier(reported):
                raise ValueError("Approved reported_model must be a nonempty string or null")
            self.routes[route] = dict(identity)
        endpoints = policy.get("endpoints", {})
        if not isinstance(endpoints, dict):
            raise ValueError("model_approval.endpoints must be a mapping")
        if endpoints and not self.pre_dispatch:
            raise ValueError("model_approval.endpoints requires pre_dispatch admission")
        for route, endpoint in endpoints.items():
            if not isinstance(route, str) or not route or route != route.strip().lower():
                raise ValueError("Endpoint approval routes must be lowercase route names")
            self.endpoint_pins[route] = endpoint_fingerprint(endpoint)

    @staticmethod
    def _identifier(value: object) -> bool:
        return isinstance(value, str) and bool(value.strip()) and value == value.strip()

    def admit(self, provider: Any, *, route: str, turn_id: str, phase: str,
              earlier_tool_attempts: int = 0) -> None:
        """Check requested identity before private context or provider dispatch.

        This is an adapter's declared request identity, not a provider attestation.
        An adapter without the contract is denied when the boundary is enabled.
        """
        if not self.pre_dispatch:
            return
        normalized = route.strip().lower() or "default"
        approved = self.routes.get(normalized)
        try:
            identity_fn = getattr(provider, "admission_identity", None)
            observed = identity_fn(normalized) if callable(identity_fn) else None
        except Exception:
            observed = None
        valid = isinstance(observed, dict) and set(observed) == {"provider", "model"} and all(
            self._identifier(observed[field]) for field in ("provider", "model")
        )
        allowed = bool(valid and approved is not None and all(
            observed[field] == approved[field] for field in ("provider", "model")
        ))
        reason = "approved_request" if allowed else (
            "route_not_approved" if approved is None else
            "request_identity_unknown" if not valid else "request_identity_mismatch"
        )
        endpoint_evidence = None
        if allowed and self.endpoint_pins:
            expected = self.endpoint_pins.get(normalized)
            try:
                endpoint_fn = getattr(provider, "admission_endpoint", None)
                actual = endpoint_fingerprint(endpoint_fn(normalized)) if callable(endpoint_fn) else None
            except Exception:
                actual = None
            endpoint_reason = (
                "endpoint_not_approved" if expected is None else
                "endpoint_identity_unknown" if actual is None else
                "endpoint_mismatch" if expected != actual else "approved_endpoint"
            )
            endpoint_evidence = {"approved_sha256": expected, "observed_sha256": actual,
                                 "reason": endpoint_reason, "scope": "adapter_declared_base_url"}
            allowed = endpoint_reason == "approved_endpoint"
            if not allowed:
                reason = endpoint_reason
        result = {"route": normalized, "phase": phase, "reason": reason,
                  "approved": approved, "requested": observed if valid else None,
                  "reported_model": None, "earlier_tool_attempts": earlier_tool_attempts}
        if endpoint_evidence is not None:
            result["endpoint"] = endpoint_evidence
        receipt_id = self.ledger.record_receipt(
            action="model.admission", status="succeeded" if allowed else "refused",
            turn_id=turn_id, source_envelope="RUNTIME_MODEL_ADMISSION",
            result=result,
        )
        if not allowed:
            raise ModelApprovalRequired(turn_id=turn_id, receipt_id=receipt_id,
                                        earlier_tool_attempts=earlier_tool_attempts, pre_dispatch=True)

    def check(
        self,
        reply: ProviderReply,
        *,
        route: str,
        turn_id: str,
        invocation: str,
        call_index: int,
        earlier_tool_attempts: int = 0,
    ) -> None:
        if not self.enabled:
            return
        route = route.strip().lower() or "default"
        observed = {
            "provider": reply.provider,
            "model": reply.model,
            "reported_model": reply.reported_model,
        }
        approved = self.routes.get(route)
        allowed = approved == observed
        reason = "approved_identity" if allowed else (
            "route_not_approved" if approved is None else "identity_mismatch"
        )
        receipt_id = self.ledger.record_receipt(
            action="model.approval_gate",
            status="succeeded" if allowed else "refused",
            turn_id=turn_id,
            source_envelope="RUNTIME_MODEL_APPROVAL",
            result={
                "route": route,
                "invocation": invocation,
                "call_index": call_index,
                "reason": reason,
                "approved": approved,
                "observed": observed,
                "response_id": reply.response_id,
                "earlier_tool_attempts": earlier_tool_attempts,
            },
        )
        if not allowed:
            raise ModelApprovalRequired(
                turn_id=turn_id,
                receipt_id=receipt_id,
                earlier_tool_attempts=earlier_tool_attempts,
            )
