"""x402 v2 HTTP-402 payment protocol primitives and live facilitator client.

Implements CAIP-2 network identifiers, USDC atomic unit conversion,
PAYMENT-REQUIRED / PAYMENT-SIGNATURE / PAYMENT-RESPONSE header codecs,
and HTTP client calls to an x402 facilitator (/supported, /verify, /settle).
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

BASE_MAINNET = "eip155:8453"
BASE_SEPOLIA = "eip155:84532"

USDC_BASE_MAINNET = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
USDC_BASE_SEPOLIA = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"

DEFAULT_FACILITATOR_URL = "https://x402.org/facilitator"

HEADER_PAYMENT_REQUIRED = "PAYMENT-REQUIRED"
HEADER_PAYMENT_SIGNATURE = "PAYMENT-SIGNATURE"
HEADER_PAYMENT_RESPONSE = "PAYMENT-RESPONSE"


def usd_to_usdc_atomic(usd_amount: str | float | Decimal) -> str:
    """Convert a USD amount (e.g. '0.005') to 6-decimal USDC atomic units."""
    dec = Decimal(str(usd_amount))
    if dec < 0:
        raise ValueError("usd_amount must be non-negative")
    atomic = (dec * Decimal("1000000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return str(int(atomic))


def encode_payment_header(obj: Dict[str, Any]) -> str:
    """Encode a JSON-serializable dict into base64url/standard base64 header value."""
    raw = json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def decode_payment_header(header_value: str) -> Dict[str, Any]:
    """Decode a base64-encoded x402 header into a Python dict."""
    if not header_value or not isinstance(header_value, str):
        raise ValueError("Empty or invalid x402 header")
    try:
        raw = base64.b64decode(header_value.strip(), validate=True)
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"Malformed x402 base64-JSON header: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("Decoded x402 header must be a JSON object")
    return parsed


@dataclass(frozen=True)
class PaymentRequirements:
    """Single x402 v2 payment option offered in a 402 Payment Required response."""

    scheme: str
    network: str
    asset: str
    amount: str
    payTo: str
    maxTimeoutSeconds: int = 60
    extra: Dict[str, Any] = field(default_factory=lambda: {"name": "USDC", "version": "2"})

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PaymentPayload:
    """Decoded client PAYMENT-SIGNATURE payload for x402 v2."""

    x402Version: int
    accepted: Dict[str, Any]
    payload: Dict[str, Any]
    resource: Optional[Dict[str, Any]] = None

    @classmethod
    def from_header(cls, header_value: str) -> "PaymentPayload":
        data = decode_payment_header(header_value)
        version = data.get("x402Version")
        if version != 2:
            raise ValueError(f"Unsupported x402Version: {version!r} (expected 2)")
        accepted = data.get("accepted")
        payload = data.get("payload")
        if not isinstance(accepted, dict) or not isinstance(payload, dict):
            raise ValueError("x402 payload missing 'accepted' or 'payload' objects")
        return cls(
            x402Version=2,
            accepted=accepted,
            payload=payload,
            resource=data.get("resource"),
        )

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "x402Version": self.x402Version,
            "accepted": self.accepted,
            "payload": self.payload,
        }
        if self.resource is not None:
            out["resource"] = self.resource
        return out


def build_payment_required_header(
    resource_url: str,
    description: str,
    accepts: List[PaymentRequirements],
    mime_type: str = "application/json",
) -> tuple[Dict[str, Any], str]:
    """Build the x402 v2 PaymentRequired envelope and its base64 header string."""
    envelope = {
        "x402Version": 2,
        "resource": {
            "url": resource_url,
            "description": description,
            "mimeType": mime_type,
        },
        "accepts": [req.to_dict() for req in accepts],
    }
    return envelope, encode_payment_header(envelope)


class FacilitatorClient:
    """HTTP client for an x402 v2 facilitator (/supported, /verify, /settle)."""

    def __init__(
        self,
        base_url: str = DEFAULT_FACILITATOR_URL,
        timeout_s: float = 10.0,
        user_agent: str = "x402-meter/0.1",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.user_agent = user_agent

    def _request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        headers = {"Accept": "application/json", "User-Agent": self.user_agent}
        data: Optional[bytes] = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Facilitator {method} {path} failed ({exc.code}): {err_body}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Facilitator network error on {url}: {exc.reason}") from exc

    def supported(self) -> Dict[str, Any]:
        """Fetch supported schemes, networks, and signers from the facilitator."""
        return self._request("GET", "/supported")

    def verify(
        self,
        payment_payload: PaymentPayload,
        payment_requirements: PaymentRequirements,
    ) -> Dict[str, Any]:
        """Verify a client's signed payment payload without settling on-chain."""
        return self._request(
            "POST",
            "/verify",
            {
                "x402Version": 2,
                "paymentPayload": payment_payload.to_dict(),
                "paymentRequirements": payment_requirements.to_dict(),
            },
        )

    def settle(
        self,
        payment_payload: PaymentPayload,
        payment_requirements: PaymentRequirements,
    ) -> Dict[str, Any]:
        """Settle a verified payment payload on-chain via the facilitator."""
        return self._request(
            "POST",
            "/settle",
            {
                "x402Version": 2,
                "paymentPayload": payment_payload.to_dict(),
                "paymentRequirements": payment_requirements.to_dict(),
            },
        )
