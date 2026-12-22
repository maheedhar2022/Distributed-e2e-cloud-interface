"""Offline checks for the deployment package. No cloud credentials required."""
import json
from pathlib import Path
import re
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from infra import build_demo


class DemoTests(unittest.TestCase):
    def setUp(self):
        self.stack = build_demo.template()
        self.resources = self.stack["Resources"]

    def test_references_and_access(self):
        known = set(self.resources) | set(self.stack["Parameters"]) | {"AWS::Region"}

        def visit(node):
            if isinstance(node, dict):
                if "Ref" in node:
                    self.assertIn(node["Ref"], known)
                if "Fn::GetAtt" in node:
                    self.assertIn(node["Fn::GetAtt"][0], self.resources)
                for item in node.values():
                    visit(item)
            elif isinstance(node, list):
                for item in node:
                    visit(item)
        visit(self.stack)
        ingress = self.resources["Access"]["Properties"]["SecurityGroupIngress"]
        self.assertEqual(ingress, [dict(IpProtocol="tcp", FromPort=22, ToPort=22,
                                        CidrIp={"Ref": "ClientIPv4"})])
        pattern = self.stack["Parameters"]["ClientIPv4"]["AllowedPattern"]
        self.assertIsNone(re.fullmatch(pattern, "0.0.0.0/0"))
        self.assertIsNone(re.fullmatch(pattern, "999.999.999.999/32"))
        self.assertTrue(re.fullmatch(pattern, "192.0.2.1/32"))
        self.assertEqual(
            self.resources["Server"]["Properties"]["MetadataOptions"],
            {"HttpTokens": "required"},
        )
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", json.dumps(self.stack))

    def test_database_and_environment(self):
        tables = [v for v in self.resources.values() if v["Type"] == "AWS::DynamoDB::Table"]
        self.assertEqual(len(tables), 7)
        env = json.dumps(self.resources["Server"]["Properties"]["UserData"])
        config = (build_demo.ROOT / "app/config.py").read_text(encoding="utf8")
        for key in re.findall(r'os.getenv\("((?:DDB_|SQS_|SNS_|S3_)[A-Z_]+)"', config):
            if key != "SNS_THROTTLE_SECONDS":
                self.assertIn(key + "=", env)
        for table in tables:
            self.assertEqual(table["DeletionPolicy"], "RetainExceptOnCreate")
            props = table["Properties"]
            attrs = [a["AttributeName"] for a in props["AttributeDefinitions"]]
            used = {k["AttributeName"] for index in [props] + props.get("GlobalSecondaryIndexes", [])
                    for k in index["KeySchema"]}
            self.assertCountEqual(attrs, used)

    def test_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            with patch.object(build_demo, "OUTPUT", dest):
                build_demo.build()
            self.assertEqual(json.loads((dest / "relaygrid.json").read_text()), self.stack)
            with tarfile.open(dest / "relaygrid.tar.gz") as archive:
                paths = set(archive.getnames())
                self.assertTrue({"run_worker.py", "run_api.py", "app/config.py", "templates/portal.html",
                                 "static/js/portal.js", "infra/install.sh"} <= paths)
                self.assertFalse(any(p.endswith((".env", ".db", ".pem", ".key")) for p in paths))
                self.assertNotIn(b"moto", archive.extractfile("requirements.txt").read())
                self.assertNotIn(b"\r", archive.extractfile("infra/install.sh").read())
                for path in paths:
                    if path.endswith(".py"):
                        compile(archive.extractfile(path).read(), path, "exec")
