# -*- coding: utf-8 -*-
"""Offline unit tests for Polar licensing. Run: python -m unittest discover -s tests"""
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pro_license as pl

ORG = "11111111-1111-4111-8111-111111111111"
BENEFIT = "22222222-2222-4222-8222-222222222222"
OTHER = "33333333-3333-4333-8333-333333333333"
ACT = "44444444-4444-4444-8444-444444444444"
KEY = "VISION-TEST-0000-0000-000000000001"


class Response:
    def __init__(self, code, data):
        self.status = code
        self.body = b"" if data is None else json.dumps(data).encode()

    def read(self, n=-1):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def license_data(**changes):
    data = {
        "id": "55555555-5555-4555-8555-555555555555",
        "organization_id": ORG,
        "benefit_id": BENEFIT,
        "key": KEY,
        "status": "granted",
        "limit_activations": 3,
        "expires_at": None,
    }
    data.update(changes)
    return data


def activation(**changes):
    return {"id": ACT, "label": "VISION AIgent @ test", "license_key": license_data(**changes)}


def error(detail, kind="ResourceNotFound"):
    return {"error": kind, "detail": detail}


class PolarLicenseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        paths = {
            "HERE": root,
            "LICENSE_PATH": root / "pro-license.json",
            "CONFIG_PATH": root / "pro-config.json",
            "CONFIG_EXAMPLE": root / "pro-config.example.json",
            "PRO_DIR": root / "pro",
            "PRO_BUNDLE": root / "pro" / "vision-pro.js",
            "PRO_META": root / "pro" / "pro-version.json",
            "PRO_BACKUP": root / "backups" / "pro",
        }
        for name, value in paths.items():
            self.patch(pl, name, value)
        self.trials = [root / "trial1", root / "trial2"]
        self.patch(pl, "_trial_paths", lambda: self.trials)
        self.updates = mock.Mock()
        self.patch(pl, "_start_pro_update_async", self.updates)
        self.now = 2_000_000_000.0
        self.patch(pl, "_now", lambda: self.now)
        self.config = {
            "polar_organization_id": ORG,
            "polar_benefit_id": BENEFIT,
            "polar_checkout_url": "https://buy.polar.sh/test-checkout",
            "polar_api_base": pl.POLAR_BASE,
            "update_url": "https://updates.example.com",
            "grace_days": 14,
        }
        self.save_config()
        self.queue = []
        self.requests = []
        opener = mock.Mock()
        opener.open.side_effect = self.open
        p = mock.patch.object(pl.urllib.request, "build_opener", return_value=opener)
        p.start()
        self.addCleanup(p.stop)

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def save_config(self):
        pl.CONFIG_PATH.write_text(json.dumps(self.config), encoding="utf-8")

    def open(self, req, timeout=None):
        self.requests.append({
            "url": req.full_url,
            "method": req.get_method(),
            "headers": {k.lower(): v for k, v in req.header_items()},
            "body": json.loads(req.data.decode()),
        })
        if not self.queue:
            raise AssertionError("unexpected network request")
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        code, data = item
        if code >= 400:
            raise urllib.error.HTTPError(req.full_url, code, "error", {}, io.BytesIO(json.dumps(data).encode()))
        return Response(code, data)

    def activate(self):
        self.queue.append((200, activation()))
        result = pl.activate(KEY)
        self.assertTrue(result["ok"], result)
        return result

    def test_activate_success(self):
        r = self.activate()
        self.assertTrue(r["pro_active"])
        req = self.requests[0]
        self.assertEqual(req["url"], "https://api.polar.sh/v1/customer-portal/license-keys/activate")
        self.assertEqual(req["method"], "POST")
        self.assertEqual(req["headers"]["content-type"], "application/json")
        self.assertNotIn("authorization", req["headers"])
        self.assertEqual(set(req["body"]), {"key", "organization_id", "label"})
        self.assertEqual(req["body"]["key"], KEY)
        self.assertEqual(req["body"]["organization_id"], ORG)
        self.assertTrue(req["body"]["label"].startswith("VISION AIgent @ "))
        self.assertEqual(pl._load_license()["activation_id"], ACT)
        self.updates.assert_called_once_with(force=True)

    def test_same_key_is_validated_without_using_another_activation(self):
        self.activate()
        self.queue.append((200, license_data(activation={"id": ACT})))
        self.assertTrue(pl.activate(KEY)["ok"])
        self.assertTrue(self.requests[-1]["url"].endswith("/validate"))

    def test_activation_limit(self):
        self.queue.append((403, error("License key activation limit already reached", "NotPermitted")))
        r = pl.activate(KEY)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "limit")
        self.assertFalse(pl.pro_active()[0])

    def test_invalid_key(self):
        self.queue.append((404, error("Not found")))
        r = pl.activate(KEY)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "invalid")
        self.assertEqual(pl.activate("bad")["error_code"], "format")
        self.assertFalse(pl.LICENSE_PATH.exists())

    def test_activation_network_error(self):
        self.queue.append(urllib.error.URLError("offline"))
        r = pl.activate(KEY)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "network")

    def test_activation_revoked_and_expired(self):
        for detail, expected in [
            ("License key is no longer active. This license key can not be activated.", "revoked"),
            ("License key has expired.", "expired"),
        ]:
            self.queue.append((403, error(detail, "NotPermitted")))
            self.assertEqual(pl.activate(KEY)["error_code"], expected)

    def test_other_benefit_is_rejected_and_activation_released(self):
        self.queue.extend([(200, activation(benefit_id=OTHER)), (204, None)])
        r = pl.activate(KEY)
        self.assertEqual(r["error_code"], "wrong_product")
        self.assertTrue(self.requests[-1]["url"].endswith("/deactivate"))
        self.assertFalse(pl.LICENSE_PATH.exists())

    def test_other_organization_is_rejected(self):
        self.queue.extend([(200, activation(organization_id=OTHER)), (204, None)])
        self.assertEqual(pl.activate(KEY)["error_code"], "wrong_product")

    def test_validate_success(self):
        self.activate()
        self.now += 3600
        self.assertTrue(pl.validate()["ok"])
        self.assertEqual(len(self.requests), 1)  # daily check
        self.now += 24 * 3600
        self.queue.append((200, license_data(activation={"id": ACT})))
        r = pl.validate()
        self.assertTrue(r["pro_active"])
        self.assertEqual(self.requests[-1]["body"], {
            "key": KEY, "organization_id": ORG, "benefit_id": BENEFIT, "activation_id": ACT,
        })
        self.assertEqual(pl._load_license()["last_validated"], self.now)

    def test_validate_revoked(self):
        self.activate()
        self.queue.append((404, error("License key is no longer active.")))
        r = pl.validate(force=True)
        self.assertFalse(r["pro_active"])
        self.assertEqual(r["error_code"], "revoked")

    def test_validate_non_granted_status(self):
        self.activate()
        self.queue.append((200, license_data(status="revoked")))
        r = pl.validate(force=True)
        self.assertFalse(r["pro_active"])
        self.assertEqual(r["error_code"], "revoked")

    def test_offline_grace_14_days(self):
        self.activate()
        start = self.now
        self.assertEqual(pl.GRACE_DAYS, 14)
        self.now = start + 13 * 86400
        self.queue.append(urllib.error.URLError("offline"))
        r = pl.validate()
        self.assertTrue(r["pro_active"])
        self.assertTrue(r["offline"])
        self.assertEqual(r["grace_days_left"], 1)
        self.now = start + 14 * 86400
        self.assertTrue(pl.pro_active()[0])
        self.now += 1
        self.assertFalse(pl.pro_active()[0])
        self.assertEqual(pl._load_license()["last_validated"], start)
        self.queue.append((200, license_data(activation={"id": ACT})))
        self.assertTrue(pl.validate(force=True)["pro_active"])

    def test_server_errors_preserve_grace(self):
        self.activate()
        for code in (429, 500, 503):
            self.queue.append((code, {}))
            self.assertTrue(pl.validate(force=True)["pro_active"])

    def test_deactivate(self):
        self.activate()
        self.queue.append((204, None))
        r = pl.deactivate()
        self.assertTrue(r["ok"])
        self.assertFalse(r["pro_active"])
        self.assertNotIn("warning", r)
        self.assertTrue(self.requests[-1]["url"].endswith("/deactivate"))
        self.assertEqual(self.requests[-1]["body"], {"key": KEY, "organization_id": ORG, "activation_id": ACT})
        self.assertTrue(list(pl.PRO_BACKUP.glob("pro-license-deactivated-*.json")))

    def test_deactivate_offline_warns(self):
        self.activate()
        self.queue.append(TimeoutError("timeout"))
        r = pl.deactivate()
        self.assertTrue(r["warning"])
        self.assertEqual(r["error_code"], "deactivate_offline")

    def test_sandbox_and_environment_isolation(self):
        self.config["polar_api_base"] = pl.POLAR_SANDBOX_BASE
        self.save_config()
        self.activate()
        self.assertTrue(self.requests[0]["url"].startswith("https://sandbox-api.polar.sh/"))
        self.config["polar_api_base"] = pl.POLAR_BASE
        self.save_config()
        self.assertFalse(pl.pro_active()[0])

    def test_placeholders_disable_activation_and_checkout(self):
        pl.CONFIG_PATH.write_text(json.dumps({
            "polar_organization_id": "",
            "polar_benefit_id": "",
            "polar_checkout_url": "",
        }), encoding="utf-8")
        self.assertEqual(pl.activate(KEY)["error_code"], "config")
        self.assertEqual(pl.status()["buy_url"], "")
        self.assertEqual(self.requests, [])

    def test_shipped_defaults_work_without_local_config(self):
        pl.CONFIG_PATH.unlink()
        shipped = json.loads((Path(__file__).resolve().parents[1] / "pro-config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(pl._uuid(pl.DEFAULT_PRO_CONFIG["polar_organization_id"]), pl.DEFAULT_PRO_CONFIG["polar_organization_id"])
        self.assertTrue(pl._configured(pl.load_config()))
        for k, v in pl.DEFAULT_PRO_CONFIG.items():
            self.assertEqual(shipped[k], v)
        self.assertEqual(pl.status()["buy_url"], pl.DEFAULT_PRO_CONFIG["polar_checkout_url"])
        pl.CONFIG_PATH.write_text(json.dumps({
            "polar_organization_id": "PASTE_POLAR_ORGANIZATION_ID_HERE",
            "polar_benefit_id": "PASTE_POLAR_BENEFIT_ID_HERE",
            "polar_checkout_url": "https://buy.polar.sh/PASTE_POLAR_CHECKOUT_LINK_HERE",
        }), encoding="utf-8")
        self.assertEqual(pl.load_config()["polar_organization_id"], pl.DEFAULT_PRO_CONFIG["polar_organization_id"])
        self.assertEqual(pl.status()["buy_url"], pl.DEFAULT_PRO_CONFIG["polar_checkout_url"])

    def test_legacy_config_is_ignored(self):
        legacy = {
            "store_id": 1, "product_id": 2, "variant_id": 3,
            "buy_url": "https://example.lemonsqueezy.com/buy",
            "lemon_squeezy": {"store": 1},
            "update_url": "https://updates.example.com", "grace_days": 14,
        }
        pl.CONFIG_EXAMPLE.write_text(json.dumps(self.config), encoding="utf-8")
        pl.CONFIG_PATH.write_text(json.dumps(legacy), encoding="utf-8")
        before = pl.CONFIG_PATH.read_bytes()
        cfg = pl.load_config()
        for k in ("store_id", "product_id", "variant_id", "buy_url", "lemon_squeezy"):
            self.assertNotIn(k, cfg)
        self.assertEqual(cfg["update_url"], legacy["update_url"])
        self.assertEqual(pl.status()["buy_url"], self.config["polar_checkout_url"])
        self.activate()
        self.assertEqual(pl.CONFIG_PATH.read_bytes(), before)

    def test_legacy_license_is_not_sent_to_polar(self):
        pl.LICENSE_PATH.write_text(json.dumps({
            "license_key": KEY, "instance_id": "old-instance",
            "activated": True, "last_validated": self.now,
        }), encoding="utf-8")
        r = pl.validate(force=True)
        self.assertFalse(r["pro_active"])
        self.assertEqual(r["error_code"], "legacy")
        self.assertFalse(pl.check_pro_update(force=True)["ok"])
        self.assertEqual(self.requests, [])
        self.activate()
        self.assertTrue(list(pl.PRO_BACKUP.glob("pro-license-deactivated-*.json")))

    def test_legacy_license_deactivation_is_local(self):
        pl.LICENSE_PATH.write_text(json.dumps({
            "license_key": KEY, "instance_id": "old-instance", "activated": True,
        }), encoding="utf-8")
        self.assertTrue(pl.deactivate()["ok"])
        self.assertEqual(self.requests, [])

    def test_trial_unchanged(self):
        self.assertEqual(pl.TRIAL_SECONDS, 72 * 3600)
        self.assertTrue(pl.trial_state()["trial_active"])
        self.assertTrue(all(p.exists() for p in self.trials))
        self.now += 72 * 3600
        self.assertTrue(pl.trial_state()["trial_expired"])

    def test_trial_active_at_71_hours_refused_at_73_hours(self):
        start = self.now
        self.assertTrue(pl.trial_state()["trial_active"])
        self.now = start + 71 * 3600
        st = pl.trial_state()
        self.assertTrue(st["trial_active"])
        self.assertEqual(st["trial_hours_left"], 1.0)
        self.assertTrue(pl.features_allowed())
        self.now = start + 73 * 3600
        self.assertTrue(pl.trial_state()["trial_expired"])
        self.assertFalse(pl.features_allowed())

    def test_previous_24_hour_trials_extend_from_original_start(self):
        start = self.now
        for p in self.trials:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"t": start, "v": 1}), encoding="utf-8")
        for hours, active in ((10, True), (25, True), (71, True), (73, False)):
            self.now = start + hours * 3600
            st = pl.trial_state()
            self.assertEqual(st["trial_active"], active)
            self.assertEqual(pl.features_allowed(), active)
            for p in self.trials:
                self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["t"], start)

    def test_retired_api_version_retries_current(self):
        self.queue.extend([(404, {"detail": "Not Found"}), (200, activation())])
        self.assertTrue(pl.activate(KEY)["ok"])
        self.assertIn("polar-version", self.requests[0]["headers"])
        self.assertNotIn("polar-version", self.requests[1]["headers"])

    def test_update_request_contains_activation(self):
        self.activate()
        with mock.patch.object(pl, "_http_json", return_value={"ok": True, "version": "1.3.0"}) as call:
            self.assertTrue(pl.check_pro_update(force=True)["ok"])
        payload = call.call_args[0][1]
        self.assertEqual(payload["activation_id"], ACT)
        self.assertEqual(payload["instance_id"], ACT)


if __name__ == "__main__":
    unittest.main()
