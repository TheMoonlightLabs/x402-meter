"""CLI for x402-meter: inspect rails, quote x402 v2 headers, diagnose Stripe walls, and query the local ledger."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .metering import MeterLedger
from .protocol import (
    BASE_SEPOLIA,
    USDC_BASE_SEPOLIA,
    DEFAULT_FACILITATOR_URL,
    FacilitatorClient,
    PaymentRequirements,
    build_payment_required_header,
    usd_to_usdc_atomic,
)
from .stripe_rail import StripeMeterRail


def _cmd_facilitator(args: argparse.Namespace) -> int:
    client = FacilitatorClient(base_url=args.url, timeout_s=args.timeout)
    data = client.supported()
    print(json.dumps(data, indent=2))
    return 0


def _cmd_quote(args: argparse.Namespace) -> int:
    atomic = usd_to_usdc_atomic(args.usd)
    req = PaymentRequirements(
        scheme="exact",
        network=args.network,
        asset=args.asset,
        amount=atomic,
        payTo=args.pay_to,
        maxTimeoutSeconds=args.timeout_s,
    )
    payload_obj, header_b64 = build_payment_required_header(
        resource_url=args.resource,
        description=args.description,
        accepts=[req],
    )
    out = {
        "header_name": "PAYMENT-REQUIRED",
        "header_value": header_b64,
        "decoded": payload_obj,
    }
    print(json.dumps(out, indent=2))
    return 0


def _cmd_stripe_diagnose(args: argparse.Namespace) -> int:
    rail = StripeMeterRail(api_key=args.api_key, meter_event_name=args.event_name)
    diag = rail.diagnose()
    print(json.dumps(diag.to_dict(), indent=2))
    return 0 if diag.ready else 2


def _cmd_ledger(args: argparse.Namespace) -> int:
    ledger = MeterLedger(Path(args.db))
    if args.action == "summary":
        print(json.dumps(ledger.summary(), indent=2))
    elif args.action == "recent":
        print(json.dumps(ledger.list_recent(limit=args.limit), indent=2))
    elif args.action == "reconcile":
        print(json.dumps(ledger.reconcile(), indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="x402-meter",
        description="Dual-rail x402 v2 + owner-ready Stripe metered billing CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_fac = sub.add_parser("facilitator", help="Query live x402 facilitator /supported capabilities")
    p_fac.add_argument("--url", default=DEFAULT_FACILITATOR_URL)
    p_fac.add_argument("--timeout", type=float, default=10.0)
    p_fac.set_defaults(func=_cmd_facilitator)

    p_quote = sub.add_parser("quote", help="Generate a base64 x402 v2 PAYMENT-REQUIRED header")
    p_quote.add_argument("--resource", required=True, help="Protected resource URL")
    p_quote.add_argument("--pay-to", required=True, help="Recipient EVM address (0x...)")
    p_quote.add_argument("--usd", required=True, help="Price in USD (e.g. 0.01)")
    p_quote.add_argument("--description", default="Metered API request")
    p_quote.add_argument("--network", default=BASE_SEPOLIA)
    p_quote.add_argument("--asset", default=USDC_BASE_SEPOLIA)
    p_quote.add_argument("--timeout-s", type=int, default=60)
    p_quote.set_defaults(func=_cmd_quote)

    p_stripe = sub.add_parser("stripe-diagnose", help="Diagnose owner-ready Stripe key/KYC wall")
    p_stripe.add_argument("--api-key", default=None, help="Override STRIPE_API_KEY")
    p_stripe.add_argument("--event-name", default="agent_api_requests")
    p_stripe.set_defaults(func=_cmd_stripe_diagnose)

    p_ledger = sub.add_parser("ledger", help="Inspect or reconcile local SQLite metering ledger")
    p_ledger.add_argument("action", choices=["summary", "recent", "reconcile"])
    p_ledger.add_argument("--db", default="x402_meter.sqlite3")
    p_ledger.add_argument("--limit", type=int, default=20)
    p_ledger.set_defaults(func=_cmd_ledger)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
