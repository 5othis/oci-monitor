import os
import unittest
import base64
from types import SimpleNamespace
from unittest.mock import Mock, patch

import monitor


class MonitorTests(unittest.TestCase):
    def make_sdk(self):
        factory = lambda **kwargs: SimpleNamespace(**kwargs)
        return SimpleNamespace(core=SimpleNamespace(models=SimpleNamespace(
            CapacityReportInstanceShapeConfig=factory,
            CreateCapacityReportShapeAvailabilityDetails=factory,
            CreateComputeCapacityReportDetails=factory,
        )))

    def test_batch_and_availability(self):
        client = Mock()
        sdk = self.make_sdk()
        rows = [SimpleNamespace(instance_shape=shape,
                instance_shape_config=SimpleNamespace(ocpus=cpu, memory_in_gbs=ram)
                if cpu else None, availability_status="AVAILABLE" if ram == 6 else "OUT_OF_HOST_CAPACITY",
                available_count=1 if ram == 6 else None)
                for shape, cpu, ram in monitor.SHAPES]
        client.create_compute_capacity_report.return_value = SimpleNamespace(
            data=SimpleNamespace(shape_availabilities=rows))
        results, errors = monitor.inspect_capacity(sdk, client, "test-tenancy", ["AD-1", "AD-2", "AD-3"])
        self.assertEqual(len(results), 18)
        self.assertEqual(len([r for r in results if r.status == "AVAILABLE"]), 3)
        self.assertEqual(errors, [])
        self.assertEqual(client.create_compute_capacity_report.call_count, 3)
        self.assertEqual(len(client.create_compute_capacity_report.call_args.args[0].shape_availabilities), 6)

    def test_failed_api_is_not_no_capacity(self):
        client = Mock()
        client.create_compute_capacity_report.side_effect = RuntimeError("secret not logged")
        results, errors = monitor.inspect_capacity(self.make_sdk(), client, "test", ["AD-1"])
        self.assertEqual(results, [])
        self.assertEqual(errors, ["AD-1"])

    def test_missing_secret(self):
        with patch.dict(os.environ, {"OCI_REGION": "eu-frankfurt-1"}, clear=True):
            with self.assertRaisesRegex(ValueError, "OCI_PRIVATE_KEY_B64"):
                monitor.config_for(Mock())

    def test_base64_private_key_accepts_whitespace(self):
        pem = "-----BEGIN PRIVATE KEY-----\nkey-material\n-----END PRIVATE KEY-----\n"
        encoded = base64.b64encode(pem.encode("ascii")).decode("ascii")
        env = {
            "OCI_REGION": "eu-frankfurt-1",
            "OCI_TENANCY_OCID": "test-tenancy",
            "OCI_USER_OCID": "test-user",
            "OCI_FINGERPRINT": "test-fingerprint",
            "OCI_PRIVATE_KEY_B64": "\n".join(encoded[i:i + 20] for i in range(0, len(encoded), 20)),
        }
        sdk = Mock()
        with patch.dict(os.environ, env, clear=True):
            config = monitor.config_for(sdk)
        self.assertEqual(config["key_content"], pem)
        sdk.config.validate_config.assert_called_once_with(config)

    def test_invalid_private_key_base64(self):
        with patch.dict(os.environ, {
            "OCI_REGION": "eu-frankfurt-1",
            "OCI_TENANCY_OCID": "test-tenancy",
            "OCI_USER_OCID": "test-user",
            "OCI_FINGERPRINT": "test-fingerprint",
            "OCI_PRIVATE_KEY_B64": "not valid base64",
        }, clear=True):
            with self.assertRaisesRegex(ValueError, "OCI_PRIVATE_KEY_B64"):
                monitor.config_for(Mock())

    def test_notifications_disabled(self):
        with patch.dict(os.environ, {}, clear=True), patch("urllib.request.urlopen") as post:
            monitor.notify("test")
            post.assert_not_called()

    def test_slack_notification(self):
        with patch.dict(os.environ, {"SLACK_WEBHOOK_URL": "https://example.invalid/webhook"}, clear=True), patch("urllib.request.urlopen") as post:
            response = post.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b"ok"
            monitor.notify("test")
            request = post.call_args.args[0]
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.data, b'{"text": "test"}')

    def test_slack_failure_does_not_log_url(self):
        with patch.dict(os.environ, {"SLACK_WEBHOOK_URL": "https://example.invalid/secret"}, clear=True), patch("urllib.request.urlopen") as post:
            post.side_effect = RuntimeError("https://example.invalid/secret")
            with self.assertLogs("oci-capacity", level="ERROR") as captured:
                with self.assertRaisesRegex(RuntimeError, "Slack notification delivery failed"):
                    monitor.notify("test")
            self.assertNotIn("secret", " ".join(captured.output))


if __name__ == "__main__":
    unittest.main()
