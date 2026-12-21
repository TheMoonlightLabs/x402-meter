"""Owner-ready Stripe Metered Billing rail with clean KYC/key wall diagnostics.

Never embeds secrets. Reads STRIPE_API_KEY from the runtime environment so a
human owner with an activated Stripe account can drop in a live or restricted
key (`rk_live_...` / `sk_test_...`) and immediately bill API usage via Stripe
Billing Meter Events (POST /v1/billing/meter_events).
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, Optional


STRIPE_API_BASE = "https://api.stripe.com/v1"


@dataclass(frozen=True)
class StripeWallDiagnostic:
    """Explicit diagnosis when Stripe cannot execute live due to owner/KYC walls."""

    ready: bool
    mode: str  # "live" | "test" | "unconfigured"
    blocker: Optional[str]
    owner_action_required: Optional[str]


class StripeMeterRail:
    """Client for Stripe Billing Meter Events with safe dry-run & wall diagnostics."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        meter_event_name: str = "agent_api_requests",
        timeout_s: float = 10.0,
    ) -> None:
        self.api_key = (api_key if api_key is not None else os.environ.get("STRIPE_API_KEY", "")).strip()
        self.meter_event_name = meter_event_name
        self.timeout_s = timeout_s

    def diagnose(self) -> StripeWallDiagnostic:
        """Report whether Stripe is ready or blocked on owner KYC/API key provisioning."""
        if not self.api_key:
            return StripeWallDiagnostic(
                ready=False,
                mode="unconfigured",
                blocker="Missing STRIPE_API_KEY (Stripe requires human merchant KYC + bank payout setup).",
                owner_action_required=(
                    "Set STRIPE_API_KEY (sk_test_... or rk_live_... with rak_meter_event_write) "
                    "in deployment secrets, or fall back to permissionless x402 USDC rail."
                ),
            )
        if self.api_key.startswith(("sk_test_", "rk_test_")):
            return StripeWallDiagnostic(ready=True, mode="test", blocker=None, owner_action_required=None)
        if self.api_key.startswith(("sk_live_", "rk_live_")):
            return StripeWallDiagnostic(ready=True, mode="live", blocker=None, owner_action_required=None)
        return StripeWallDiagnostic(
            ready=False,
            mode="unconfigured",
            blocker="Unrecognized STRIPE_API_KEY prefix (expected sk_test_/rk_test_/sk_live_/rk_live_).",
            owner_action_required="Provide a valid Stripe secret or restricted API key.",
        )

    def build_meter_event_form(
        self,
        stripe_customer_id: str,
        value: int = 1,
        identifier: Optional[str] = None,
        timestamp: Optional[int] = None,
    ) -> Dict[str, str]:
        """Build form-encoded payload for POST /v1/billing/meter_events."""
        if not stripe_customer_id:
            raise ValueError("stripe_customer_id is required")
        if value <= 0:
            raise ValueError("value must be a positive integer")
        form: Dict[str, str] = {
            "event_name": self.meter_event_name,
            "payload[stripe_customer_id]": stripe_customer_id,
            "payload[value]": str(int(value)),
            "timestamp": str(int(timestamp if timestamp is not None else time.time())),
        }
        if identifier:
            form["identifier"] = identifier
        return form

    def record_usage(
        self,
        stripe_customer_id: str,
        value: int = 1,
        identifier: Optional[str] = None,
        timestamp: Optional[int] = None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Record a metered usage event to Stripe, or return a dry-run preview."""
        form = self.build_meter_event_form(
            stripe_customer_id=stripe_customer_id,
            value=value,
            identifier=identifier,
            timestamp=timestamp,
        )
        diag = self.diagnose()
        if dry_run or not diag.ready:
            return {
                "recorded": False,
                "dry_run": True,
                "mode": diag.mode,
                "blocker": diag.blocker,
                "owner_action_required": diag.owner_action_required,
                "request_preview": {
                    "method": "POST",
                    "url": f"{STRIPE_API_BASE}/billing/meter_events",
                    "form": form,
                },
            }

        encoded = urllib.parse.urlencode(form).encode("utf-8")
        req = urllib.request.Request(
            f"{STRIPE_API_BASE}/billing/meter_events",
            data=encoded,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": "x402-meter/0.1",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return {"recorded": True, "dry_run": False, "mode": diag.mode, "event": data}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Stripe meter_events failed ({exc.code}): {err_body}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Stripe network error: {exc.reason}") from exc
