"""scripts/trigger_test.py must change FAIL_RATE without wiping FAILURE_MODE."""

import io
import json
import os
import sys
import zipfile

import boto3
from moto import mock_aws

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import trigger_test


def victim_env():
    return boto3.client("lambda", region_name="us-east-1") \
        .get_function_configuration(FunctionName="victim-app-prod")["Environment"]["Variables"]


@mock_aws
def test_set_fail_rate_keeps_or_sets_failure_mode():
    role = boto3.client("iam").create_role(
        RoleName="victim-role",
        AssumeRolePolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": []}),
    )["Role"]["Arn"]
    code = io.BytesIO()
    zipfile.ZipFile(code, "w").writestr("handler.py", "def handler(event, context): pass")
    boto3.client("lambda", region_name="us-east-1").create_function(
        FunctionName="victim-app-prod", Runtime="python3.12", Role=role, Handler="handler.handler",
        Code={"ZipFile": code.getvalue()},
        Environment={"Variables": {"FAIL_RATE": "0.0", "FAILURE_MODE": "memory_leak"}},
    )

    trigger_test.set_fail_rate(0.9)
    assert victim_env() == {"FAIL_RATE": "0.9", "FAILURE_MODE": "memory_leak"}

    trigger_test.set_fail_rate(0.0, "sql_error")
    assert victim_env() == {"FAIL_RATE": "0.0", "FAILURE_MODE": "sql_error"}
