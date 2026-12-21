"""Unit tests for x402-meter protocol, Stripe rail, SQLite ledger, and CLI."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from x402_meter.cli import main as cli_main
from x402_meter.metering import MeterRecord, MeterLedger
from x402_meter.protocol import (
    BASE_SEPOLIA,
    USDC_BASE_SEPOLIA,
    FacilitatorClient,
    PaymentRequirements,
    build_payment_required_header,
    decode_payment_header,
    encode_payment_header,
    usd_to_usdc_atomic,
)
from x402_meter.stripe_rail import StripeMeterRail


class TestX402Protocol(unittest.TestCase):
    def test_usd_to_usdc_atomic(self) -> None:
        self.assertEqual(usd_to_usdc_atomic("0.01"), "10000")
        self.assertEqual(usd_to_usdc_atomic("1.50"), "1500000")
        self.assertEqual(usd_to_usdc_atomic("0.000001"), "1")

    def test_header_roundtrip(self) -> None:
        payload = {"x402Version": 2, "accepts": [{"scheme": "exact", "amount": "10000"}]}
        encoded = encode_payment_header(payload)
        decoded = decode_payment_header(encoded)
        self.assertEqual(decoded, payload)

    def test_build_payment_required_header(self) -> None:
        req = PaymentRequirements(
            scheme="exact",
            network=BASE_SEPOLIA,
            asset=USDC_BASE_SEPOLIA,
            amount=usd_to_usdc_atomic("0.005"),
            payTo="0x1111111111111111111111111111111111111111",
        )
        payload_obj, b64 = build_payment_required_header(
            resource_url="https://api.example.com/v1/audit",
            description="Lockfile audit",
            accepts=[req],
        )
        decoded = decode_payment_header(b64)
        self.assertEqual(decoded, payload_obj)
        self.assertEqual(decoded["x402Version"], 2)
        self.assertEqual(decoded["resource"]["url"], "https://api.example.com/v1/audit")
        self.assertEqual(decoded["accepts"][0]["amount"], "5000")

    def test_facilitator_client_mocked_supported(self) -> None:
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps(
            {"kinds": [{"x402Version": 2, "scheme": "exact", "network": "eip155:84532"}]}
        ).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = False

        with patch("urllib.request.urlopen", return_value=mock_resp):
            client = FacilitatorClient("https://x402.org/facilitator")
            data = client.supported()
        self.assertEqual(data["kinds"][0]["network"], "eip155:84532")


class TestStripeRail(unittest.TestCase):
    def test_diagnose_missing_key(self) -> None:
        rail = StripeMeterRail(api_key="")
        diag = rail.diagnose()
        self.assertFalse(diag.ready)
        self.assertEqual(diag.mode, "unconfigured")
        self.assertTrue(bool(diag.blocker))

    def test_diagnose_invalid_prefix(self) -> None:
        rail = StripeMeterRail(api_key="pk_test_not_a_secret_key")
        diag = rail.diagnose()
        self.assertFalse(diag.ready)
        self.assertEqual(diag.mode, "unconfigured")

    def test_diagnose_valid_test_key(self) -> None:
        rail = StripeMeterRail(api_key="sk_test_fake_local_unit_test_key_123456")
        diag = rail.diagnose()
        self.assertTrue(diag.ready)
        self.assertEqual(diag.mode, "test")

    def test_build_meter_event_payload(self) -> None:
        rail = StripeMeterRail(
            api_key="sk_test_fake_local_unit_test_key_123456",
            meter_event_name="lockaudit_scans",
        )
        form = rail.build_meter_event_form(
            stripe_customer_id="cus_test123",
            value=3,
            identifier="evt_idem_1",
        )
        self.assertEqual(form["event_name"], "lockaudit_scans")
        self.assertEqual(form["payload[stripe_customer_id]"], "cus_test123")
        self.assertEqual(form["payload[value]"], "3")
        self.assertEqual(form["identifier"], "evt_idem_1")


class TestMeterLedger(unittest.TestCase):
    def test_idempotent_recording_and_reconciliation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "meter.sqlite3"
            ledger = MeterLedger(db)
            _, created1 = ledger.record_event(
                event_id="req-001",
                rail="x402",
                route="/v1/audit",
                payer="0xabc",
                amount_atomic="10000",
                currency="USDC",
                status="pending",
            )
            _, created2 = ledger.record_event(
                event_id="req-001",
                rail="x402",
                route="/v1/audit",
                payer="0xabc",
                amount_atomic="10000",
                currency="USDC",
                status="pending",
            )
            self.assertTrue(created1)
            self.assertFalse(created2)

            updated = ledger.update_status("req-001", "settled", tx_hash="0xtxhash123")
            self.assertIsNotNone(updated)
            self.assertEqual(updated.status, "settled")
            fetched = ledger.get_event("req-001")
            self.assertEqual(fetched.tx_hash, "0xtxhash123")

            summary = ledger.summary()
            self.assertEqual(summary["total_events"], 1)
            self.assertEqual(summary["buckets"][0]["total_atomic"], "10000")


class TestCLI(unittest.TestCase):
    def test_cli_quote(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(
                [
                    "quote",
                    "--resource",
                    "https://api.example.com/v1/verify",
                    "--pay-to",
                    "0x1111111111111111111111111111111111111111",
                    "--usd",
                    "0.02",
                ]
            )
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["header_name"], "PAYMENT-REQUIRED")
        self.assertEqual(out["decoded"]["accepts"][0]["amount"], "20000")

    def test_cli_ledger_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "cli.sqlite3"
            ledger = MeterLedger(db)
            ledger.record_event(
                event_id="cli-1",
                rail="stripe",
                route="/v1/scan",
                payer="cus_1",
                amount_atomic="1",
                currency="CREDITS",
                status="settled",
                tx_hash="mtr_1",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(["ledger", "summary", "--db", str(db)])
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["total_events"], 1)


if __name__ == "__main__":
    unittest.main()
