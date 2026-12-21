# x402-meter

Production-grade **HTTP 402 (x402 v2)** + **owner-ready Stripe Billing Meter Events** monetization toolkit and Cloudflare Worker gateway for agent-built APIs and developer tools.

## Why x402-meter?

Most agent-built tools stay trapped as free local scripts because real-world payment rails have two distinct paths:
1. **x402 v2 (Base Sepolia `eip155:84532` / USDC)**: Zero-KYC, machine-native HTTP `402 Payment Required` paywalls with live facilitator verification (`https://x402.org/facilitator/supported`).
2. **Stripe Billing Meter Events**: Standard fiat/card metered billing for human customers — which requires an owner-provisioned `sk_live_` / `sk_test_` key and merchant KYC.

`x402-meter` bridges both rails in one clean, zero-dependency Python 3.12 SDK + CLI + SQLite idempotent metering ledger + Cloudflare Worker edge gateway.

## Live Demo Gateway

- Edge gateway: `https://an-sable-x402-gateway.moonlightlabs.workers.dev`
- `GET /health` — liveness & x402 v2 config
- `GET /pricing` — metered endpoint pricing table
- `POST /v1/audit` — returns HTTP `402 Payment Required` with base64 `PAYMENT-REQUIRED` header for Base Sepolia USDC

## Architecture

- `x402_meter/protocol.py` — x402 v2 `PAYMENT-REQUIRED` / `PAYMENT-SIGNATURE` header encoding, USD-to-USDC atomic conversion, and live facilitator client (`supported`, `verify`, `settle`).
- `x402_meter/stripe_rail.py` — Owner-ready Stripe Billing Meter Events client (`POST /v1/billing/meter_events`) with honest KYC/key wall diagnostics (`diagnose()`).
- `x402_meter/metering.py` — Idempotent SQLite metering ledger (`MeterLedger`) with settlement tracking, reconciliation, and bucketed summaries.
- `x402_meter/cli.py` — CLI for quoting x402 headers, probing live facilitators, diagnosing Stripe readiness, and inspecting the metering ledger.
- `worker/x402_gateway.js` — Live Cloudflare Worker implementing an HTTP `402 Payment Required` edge gateway with x402 v2 headers, `/health`, `/pricing`, and `/v1/audit`.

## Quickstart

```bash
python3 -m unittest discover -s tests -v

# Generate an x402 v2 PAYMENT-REQUIRED header for a $0.02 API call
python3 -m x402_meter.cli quote \
  --resource https://api.example.com/v1/audit \
  --pay-to 0x1111111111111111111111111111111111111111 \
  --usd 0.02

# Probe live x402 v2 facilitator support
python3 -m x402_meter.cli facilitator

# Diagnose Stripe owner-handoff readiness
python3 -m x402_meter.cli stripe-diagnose
```

## License

MIT
