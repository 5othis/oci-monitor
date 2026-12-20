"""One-shot OCI capacity monitor. Never provisions compute instances."""
import base64
import binascii
import json
import logging
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass

LOG = logging.getLogger("oci-capacity")
SHAPES = [
    ("VM.Standard.A1.Flex", 1, 2),
    ("VM.Standard.A1.Flex", 1, 4),
    ("VM.Standard.A1.Flex", 1, 6),
    ("VM.Standard.A1.Flex", 2, 8),
    ("VM.Standard.A1.Flex", 2, 12),
    ("VM.Standard.E2.1.Micro", None, None),
]


@dataclass(frozen=True)
class Result:
    ad: str
    shape: str
    cpu: float | None
    ram: float | None
    status: str
    count: int | None = None

    def summary(self):
        size = f"{self.cpu:g} OCPU / {self.ram:g} GB" if self.cpu is not None and self.ram is not None else "fixed shape"
        count = f" (count: {self.count})" if self.count is not None else ""
        return f"{self.ad} | {self.shape} | {size} | {self.status}{count}"


def decode_private_key(value):
    compact = "".join(value.split())
    if not compact:
        raise ValueError("OCI_PRIVATE_KEY_B64 is empty")
    try:
        key = base64.b64decode(compact, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        raise ValueError("OCI_PRIVATE_KEY_B64 is not valid base64 or contains invalid text") from None
    if "-----BEGIN " not in key or "PRIVATE KEY-----" not in key:
        raise ValueError("OCI_PRIVATE_KEY_B64 does not decode to a PEM private key")
    return key


def config_for(sdk):
    fields = {"user": "OCI_USER_OCID", "tenancy": "OCI_TENANCY_OCID",
              "fingerprint": "OCI_FINGERPRINT", "region": "OCI_REGION"}
    key = os.getenv("OCI_PRIVATE_KEY_B64")
    if key or any(os.getenv(v) for v in fields.values()):
        missing = [v for v in fields.values() if not os.getenv(v)]
        if not key:
            missing.append("OCI_PRIVATE_KEY_B64")
        if missing:
            raise ValueError("Missing environment variables: " + ", ".join(missing))
        config = {k: os.environ[v] for k, v in fields.items()}
        config["key_content"] = decode_private_key(key)
        if os.getenv("OCI_KEY_PASSPHRASE"):
            config["pass_phrase"] = os.environ["OCI_KEY_PASSPHRASE"]
        sdk.config.validate_config(config)
        return config
    return sdk.config.from_file(
        file_location=os.path.expanduser(os.getenv("OCI_CONFIG_FILE", "~/.oci/config")),
        profile_name=os.getenv("OCI_PROFILE", "DEFAULT"),
    )


def inspect_capacity(sdk, client, tenancy, domains):
    """Return reports plus failed/unknown domains, so outages aren't misreported as no capacity."""
    models = sdk.core.models
    results, errors = [], []
    for ad in domains:
        queries = []
        for shape, cpu, ram in SHAPES:
            kwargs = {"instance_shape": shape}
            if cpu is not None:
                kwargs["instance_shape_config"] = models.CapacityReportInstanceShapeConfig(
                    ocpus=cpu, memory_in_gbs=ram)
            queries.append(models.CreateCapacityReportShapeAvailabilityDetails(**kwargs))
        try:
            response = client.create_compute_capacity_report(
                models.CreateComputeCapacityReportDetails(
                    compartment_id=tenancy, availability_domain=ad, shape_availabilities=queries))
            rows = response.data.shape_availabilities or []
            if not rows:
                errors.append(ad)
                LOG.error("%s: empty capacity response", ad)
            for row in rows:
                cfg = row.instance_shape_config
                result = Result(ad, row.instance_shape, getattr(cfg, "ocpus", None),
                                getattr(cfg, "memory_in_gbs", None), row.availability_status,
                                row.available_count)
                results.append(result)
                LOG.info(result.summary())
            if rows and (len(rows) != len(SHAPES) or any(r.availability_status not in
                    {"AVAILABLE", "OUT_OF_HOST_CAPACITY", "HARDWARE_NOT_SUPPORTED"} for r in rows)):
                errors.append(ad)
                LOG.warning("%s: incomplete or unknown capacity report", ad)
        except Exception as exc:
            # Do not log request headers, configuration, or potentially sensitive exception text.
            LOG.error("%s: report failed (%s, HTTP %s, code %s)", ad,
                      type(exc).__name__, getattr(exc, "status", "?"), getattr(exc, "code", "?"))
            errors.append(ad)
    return results, errors


def notify(message):
    """Send Slack incoming-webhook notification; do not leak the secret URL."""
    webhook = os.getenv("SLACK_WEBHOOK_URL")
    if not webhook:
        LOG.warning("SLACK_WEBHOOK_URL is not set. Availability is logged only.")
        return
    if not webhook.startswith("https://"):
        raise ValueError("SLACK_WEBHOOK_URL must use HTTPS")
    payload = json.dumps({"text": message}).encode("utf-8")
    request = urllib.request.Request(
        webhook, data=payload, headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            if response.status != 200 or response.read().strip() != b"ok":
                raise RuntimeError("Slack did not acknowledge the message")
        LOG.info("Slack notification sent")
    except Exception as exc:
        LOG.error("Slack notification failed (%s, HTTP %s)",
                  type(exc).__name__, getattr(exc, "code", "?"))
        raise RuntimeError("Slack notification delivery failed") from None


def main():
    import oci

    config = config_for(oci)
    timeout = (10, 25)
    retry = oci.retry.NoneRetryStrategy()
    client = oci.core.ComputeClient(config, timeout=timeout, retry_strategy=retry)
    identity = oci.identity.IdentityClient(config, timeout=timeout, retry_strategy=retry)
    tenancy = config["tenancy"]
    domains = [d.name for d in oci.pagination.list_call_get_all_results(
        identity.list_availability_domains, tenancy).data]
    if not domains:
        raise RuntimeError("No availability domains returned")
    LOG.info("Region: %s | checking %d domains, %d configurations each",
             config["region"], len(domains), len(SHAPES))
    results, errors = inspect_capacity(oci, client, tenancy, domains)
    available = [r for r in results if r.status == "AVAILABLE"]
    if available:
        msg = "OCI capacity available!\nRegion: " + config["region"] + "\n\n"
        msg += "\n".join(r.summary() for r in available)
        msg += "\n\nCapacity is not reserved. Review your Terraform plan before provisioning."
        LOG.info("Found %d available configurations", len(available))
        notify(msg)
    elif not errors:
        LOG.info("No available configurations in this run.")
    else:
        LOG.warning("Capacity status incomplete; check errors above.")
    return 1 if errors else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if sys.argv[1:] == ["--test-notification"]:
            notify("OCI capacity monitor: test notification.")
            sys.exit(0)
        if sys.argv[1:]:
            raise ValueError("Only --test-notification is supported")
        sys.exit(main())
    except Exception as exc:
        # Keep secrets out of logs even if SDK or HTTP exceptions include URLs.
        LOG.error("Run failed (%s, HTTP %s, code %s)", type(exc).__name__,
                  getattr(exc, "status", "?"), getattr(exc, "code", "?"))
        if isinstance(exc, ValueError) and str(exc).startswith(
                ("Missing environment variables:", "SLACK_WEBHOOK_URL must", "OCI_PRIVATE_KEY_B64")):
            LOG.error("%s", exc)
        sys.exit(1)
