"""Deterministic controller checks. All aws and terraform invocations are stubs."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

IMAGE = "arn:aws:lambda:eu-west-2:123456789012:microvm-image:northstar-microvm-lifecycle"
CONNECTOR = "arn:aws:lambda:eu-west-2:123456789012:network-connector:nc-test"
TOKEN = "reviewed-smoke"

STUB = r"""
import json, os, pathlib, sys
args = sys.argv[1:]
with open("calls.jsonl", "a") as f:
    print(json.dumps([pathlib.Path(sys.argv[0]).name, *args]), file=f)
if args[:2] == ["output", "-raw"]:
    print({"image_arn": os.environ["IMAGE"], "image_version": "1.0",
           "launch_connector_arn": os.environ["CONNECTOR"], "build_log_group": "/build",
           "launcher_role_arn": "arn:aws:iam::123456789012:role/lifecycle-launcher"}[args[2]])
elif args[:2] == ["output", "-json"]:
    print(os.environ["OUTPUTS"])
elif "get-caller-identity" in args:
    print(json.dumps({"Arn": os.getenv("CALLER", "arn:aws:sts::123456789012:assumed-role/lifecycle-launcher/test")}))
elif "list-microvms" in args:
    drained = pathlib.Path("lifecycle-evidence/manual-terminate-mvm-test").exists()
    print('{"items":[]}' if drained else os.getenv("INVENTORY", '{"items":[]}'))
elif "run-microvm" in args:
    assert os.environ["AWS_MAX_ATTEMPTS"] == "3"
    assert os.environ["AWS_RETRY_MODE"] == "standard"
    assert pathlib.Path("lifecycle-evidence/request.json").exists()
    if os.getenv("FAIL_LAUNCH"):
        sys.exit(1)
    print('{"microvmId":"mvm-test","state":"PENDING"}')
elif "get-microvm" in args:
    print(os.getenv("STATUS", '{"microvmId":"mvm-test","state":"RUNNING"}'))
elif "terminate-microvm" in args or pathlib.Path(sys.argv[0]).name == "sleep":
    pass
elif "filter-log-events" in args:
    print('{"events":[{"message":"smoke build"}]}')
elif args[0] == "plan":
    if "-destroy" in args:
        assert pathlib.Path("lifecycle-evidence/SHA256SUMS").exists()
    pathlib.Path(next(arg[5:] for arg in args if arg.startswith("-out="))).write_text("mock plan")
elif args[0] == "apply":
    assert pathlib.Path(args[1]).exists()
elif args == ["state", "list"]:
    pass
else:
    raise AssertionError(args)
"""


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.script = self.root / "microvm.sh"
        shutil.copyfile(Path(__file__).resolve().parents[1] / "microvm.sh", self.script)
        shim = self.root / "shim"
        shim.mkdir()
        for command in ("aws", "terraform", "sleep"):
            executable = shim / command
            executable.write_text(f"#!{sys.executable}\n{STUB}")
            executable.chmod(0o700)
        self.env = {
            "PATH": f"{shim}:{os.environ['PATH']}",
            "IMAGE": IMAGE,
            "CONNECTOR": CONNECTOR,
            "NORTHSTAR_RUN_TOKEN": TOKEN,
            "NORTHSTAR_APPROVED_CONNECTOR_VERSION_ARN": CONNECTOR + ":1",
        }
        self.evidence = self.root / "lifecycle-evidence"
        self.env["OUTPUTS"] = json.dumps({key: {"value": value} for key, value in {
            "image_arn": IMAGE, "image_version": "1.0",
            "launch_connector_arn": CONNECTOR, "package_s3_version_id": "s3-test",
            "package_s3_checksum_sha256": "checksum-test", "package_s3_uri": "s3://packages/image.zip",
        }.items()})

    def approval(self, stage, artifact):
        path = self.root / f"{stage}-approval.json"
        sha = hashlib.sha256((self.evidence / artifact).read_bytes()).hexdigest()
        path.write_text(json.dumps({"stage": stage, "approvedBy": "test-reviewer", "sha256": sha}))
        return str(path)

    def prepare_launch(self):
        self.assertEqual(self.invoke("provision-plan", "approved.tfvars").returncode, 0)
        approval = self.approval("provision", "provision.tfplan")
        result = self.invoke("provision-apply", approval)
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.evidence / "trail-selectors.json").write_text(json.dumps({
            "TrailARN": "arn:aws:cloudtrail:eu-west-2:123456789012:trail/test",
            "AdvancedEventSelectors": [{"FieldSelectors": [
                {"Field": field, "Equals": values} for field, values in {
                    "eventCategory": ["Data"], "resources.type": ["AWS::Lambda::MicrovmImage"],
                    "resources.ARN": [IMAGE], "eventName": ["RunMicrovm", "TerminateMicrovm"],
                }.items()
            ]}],
        }))
        (self.evidence / "trail-status.json").write_text('{"IsLogging":true}')
        (self.evidence / "package-head.json").write_text(
            '{"VersionId":"s3-test","ChecksumSHA256":"checksum-test"}'
        )
        (self.evidence / "image-version.json").write_text(json.dumps({
            "imageArn": IMAGE, "imageVersion": "1.0", "state": "SUCCESSFUL", "status": "ACTIVE",
            "codeArtifact": {"uri": "s3://packages/image.zip"},
            "cpuConfigurations": [{"architecture": "ARM_64"}],
            "baseImageArn": "arn:aws:lambda:eu-west-2:aws:microvm-image:al2023-1",
            "baseImageVersion": "4",
        }))
        result = self.launch("launch-plan")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.launch_approval = self.approval("launch", "launch-review.json")

    def invoke(self, *args, **environment):
        return subprocess.run(
            ["bash", str(self.script), *args], env=self.env | environment,
            capture_output=True, text=True, timeout=10,
        )

    def launch(self, mode="run", **environment):
        args = (mode, IMAGE, "1.0", CONNECTOR + ":1")
        if mode == "run":
            args += (getattr(self, "launch_approval", str(self.root / "missing.json")),)
        return self.invoke(*args, **environment)

    def calls(self, operation):
        path = self.root / "calls.jsonl"
        return sum(operation in json.loads(line) for line in path.read_text().splitlines()) if path.exists() else 0

    def test_request_has_explicit_lifecycle_and_no_access(self):
        payload = json.loads(self.launch("render").stdout)
        self.assertEqual(payload["maximumDurationInSeconds"], 1800)
        self.assertEqual(payload["idlePolicy"], {
            "maxIdleDurationSeconds": 1800,
            "suspendedDurationSeconds": 0,
            "autoResumeEnabled": False,
        })
        self.assertNotIn("executionRoleArn", payload)
        self.assertEqual(payload["egressNetworkConnectors"], [CONNECTOR + ":1"])
        self.assertTrue(payload["ingressNetworkConnectors"][0].endswith(":NO_INGRESS"))
        self.assertEqual(self.calls("run-microvm"), 0)

    def test_lock_active_vm_and_wrong_connector_block_launch(self):
        self.prepare_launch()
        (self.evidence / "lock").mkdir()
        self.assertNotEqual(self.launch().returncode, 0)
        (self.evidence / "lock").rmdir()
        self.assertNotEqual(self.launch(INVENTORY='{"items":[{"state":"RUNNING"}]}').returncode, 0)
        self.assertNotEqual(self.invoke("run", IMAGE, "1.0", CONNECTOR + ":2", self.launch_approval).returncode, 0)
        self.assertNotEqual(self.launch(CALLER="arn:aws:iam::123456789012:user/admin").returncode, 0)
        self.assertEqual(self.calls("run-microvm"), 0)

    def test_ambiguous_launch_failure_cannot_start_a_second_launch(self):
        self.prepare_launch()
        self.assertNotEqual(self.launch(FAIL_LAUNCH="1").returncode, 0)
        self.assertEqual(json.loads((self.evidence / "request.json").read_text())["clientToken"], TOKEN)
        self.assertNotEqual(self.launch().returncode, 0)
        self.assertEqual(self.calls("run-microvm"), 1)

    def test_stage_prerequisites_and_approval_binding(self):
        self.assertNotEqual(self.launch("launch-plan").returncode, 0)
        self.assertEqual(self.invoke("provision-plan", "approved.tfvars").returncode, 0)
        approval = self.approval("provision", "provision.tfplan")
        (self.evidence / "provision.tfplan").write_text("changed plan")
        self.assertNotEqual(self.invoke("provision-apply", approval).returncode, 0)
        self.assertEqual(self.calls("apply"), 0)
        self.prepare_launch()
        (self.evidence / "trail-status.json").write_text('{"IsLogging":false}')
        self.assertNotEqual(self.launch().returncode, 0)
        (self.evidence / "trail-status.json").write_text('{"IsLogging":true}')
        (self.evidence / "package-head.json").write_text(
            '{"VersionId":"s3-other","ChecksumSHA256":"checksum-test"}'
        )
        self.assertNotEqual(self.launch().returncode, 0)
        self.assertEqual(self.calls("run-microvm"), 0)

    def test_destroy_plan_requires_matching_audit_evidence(self):
        self.prepare_launch()
        self.assertEqual(self.launch().returncode, 0)
        self.assertEqual(self.invoke("status").returncode, 0)
        self.assertNotEqual(self.invoke("destroy-plan", "approved.tfvars").returncode, 0)
        self.assertEqual(self.invoke("drain").returncode, 0)
        self.assertNotEqual(self.invoke("destroy-plan", "approved.tfvars").returncode, 0)
        event = {
            "eventSource": "lambda.amazonaws.com",
            "eventName": "RunMicrovm",
            "eventCategory": "Data",
            "userIdentity": {"arn": "arn:aws:sts::123456789012:assumed-role/lifecycle-launcher/test"},
            "awsRegion": "eu-west-2",
            "requestParameters": {"microvmImageArn": IMAGE},
            "responseElements": {"microvmId": "mvm-test", "microvmImageVersion": "1.0"},
        }
        cloudtrail = self.evidence / "cloudtrail.json"
        event["responseElements"]["microvmImageVersion"] = "2.0"
        cloudtrail.write_text(json.dumps({"Records": [event]}))
        self.assertNotEqual(self.invoke("destroy-plan", "approved.tfvars").returncode, 0)
        event["responseElements"]["microvmImageVersion"] = "1.0"
        cloudtrail.write_text(json.dumps({"Records": [event]}))
        self.assertNotEqual(self.invoke("destroy-plan", "approved.tfvars").returncode, 0)
        self.assertEqual(self.invoke("status", STATUS=json.dumps({
            "microvmId": "mvm-test", "state": "TERMINATED",
            "startedAt": "2026-12-04T20:00:00Z", "terminatedAt": "2026-12-04T20:30:00Z",
        })).returncode, 0)
        result = self.invoke("destroy-plan", "approved.tfvars")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("status.jsonl", (self.evidence / "SHA256SUMS").read_text())
        self.assertEqual(self.calls("-destroy"), 1)
        approval = self.approval("destroy", "destroy-review.json")
        self.assertNotEqual(self.invoke("destroy-apply", self.launch_approval).returncode, 0)
        self.assertEqual(self.invoke("destroy-apply", approval).returncode, 0)
        (self.evidence / "status.jsonl").write_text("tampered")
        self.assertNotEqual(self.invoke("destroy-apply", approval).returncode, 0)

    def test_manual_drain_requires_termination_event(self):
        self.prepare_launch()
        self.assertEqual(self.launch().returncode, 0)
        self.assertEqual(self.invoke(
            "drain", INVENTORY='{"items":[{"microvmId":"mvm-test","state":"RUNNING"}]}',
        ).returncode, 0)
        self.assertEqual(self.invoke("status", STATUS=json.dumps({
            "microvmId": "mvm-test", "state": "TERMINATED",
            "startedAt": 1000, "terminatedAt": 1200,
        })).returncode, 0)
        common = {"eventSource": "lambda.amazonaws.com", "eventCategory": "Data", "awsRegion": "eu-west-2"}
        launch_event = common | {
            "eventName": "RunMicrovm", "requestParameters": {"microvmImageArn": IMAGE},
            "responseElements": {"microvmId": "mvm-test", "microvmImageVersion": "1.0"},
            "userIdentity": {"arn": "arn:aws:sts::123456789012:assumed-role/lifecycle-launcher/test"},
        }
        export = self.evidence / "cloudtrail.json"
        export.write_text(json.dumps({"Records": [launch_event]}))
        self.assertNotEqual(self.invoke("destroy-plan", "approved.tfvars").returncode, 0)
        terminate = common | {
            "eventName": "TerminateMicrovm", "requestParameters": {"microvmIdentifier": "mvm-test"},
        }
        export.write_text(json.dumps({"Records": [launch_event, terminate]}))
        plan = self.invoke("destroy-plan", "approved.tfvars")
        self.assertEqual(plan.returncode, 0, plan.stderr)
        result = json.loads((self.evidence / "lifecycle-result.json").read_text())
        self.assertTrue(result["manualDrainRequested"])
        self.assertEqual(result["elapsedSeconds"], 200)


if __name__ == "__main__":
    unittest.main()
