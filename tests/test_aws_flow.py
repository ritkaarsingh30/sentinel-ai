"""The full AWS path, end to end, against moto's in-memory fake AWS:

  alarm event in SQS -> lambda_handler -> agents pause at approval (state saved to DynamoDB)
  -> the approval API (a separate graph, like the second Lambda) resumes it -> report in S3.

Table schemas match scripts/deploy.py.
"""

import importlib
import json
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

import config

REGION = "us-east-1"
VICTIM = "victim-app-prod"
BUCKET = "sentinel-test-reports"


def create_table(ddb, name, pk, sk=None):
    keys = [{"AttributeName": pk, "KeyType": "HASH"}]
    attrs = [{"AttributeName": pk, "AttributeType": "S"}]
    if sk:
        keys.append({"AttributeName": sk, "KeyType": "RANGE"})
        attrs.append({"AttributeName": sk, "AttributeType": "S"})
    ddb.create_table(TableName=name, KeySchema=keys, AttributeDefinitions=attrs,
                     BillingMode="PAY_PER_REQUEST")


@pytest.fixture
def fake_aws(monkeypatch):
    """Fake AWS with the victim app's error logs and Errors metric already in place."""
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name=REGION)
        create_table(ddb, config.DYNAMODB_CHECKPOINT_TABLE, "thread_id", "checkpoint_id")
        create_table(ddb, config.DYNAMODB_CHECKPOINT_WRITES_TABLE,
                     "thread_id_checkpoint_id_checkpoint_ns", "task_id_idx")
        create_table(ddb, config.DYNAMODB_INCIDENTS_TABLE, "incident_id")
        boto3.client("s3", region_name=REGION).create_bucket(Bucket=BUCKET)
        topic_arn = boto3.client("sns", region_name=REGION).create_topic(Name="alerts")["TopicArn"]

        alarm_time = datetime.now(timezone.utc).replace(microsecond=0)
        logs = boto3.client("logs", region_name=REGION)
        logs.create_log_group(logGroupName=f"/aws/lambda/{VICTIM}")
        logs.create_log_stream(logGroupName=f"/aws/lambda/{VICTIM}", logStreamName="s1")
        five_min_ago_ms = int((alarm_time - timedelta(minutes=5)).timestamp() * 1000)
        logs.put_log_events(logGroupName=f"/aws/lambda/{VICTIM}", logStreamName="s1", logEvents=[
            {"timestamp": five_min_ago_ms + i, "message": f"[ERROR] RuntimeError: pool exhausted #{i}"}
            for i in range(10)
        ])
        cw = boto3.client("cloudwatch", region_name=REGION)
        for minute in range(5):
            cw.put_metric_data(Namespace="AWS/Lambda", MetricData=[{
                "MetricName": "Errors",
                "Dimensions": [{"Name": "FunctionName", "Value": VICTIM}],
                "Timestamp": alarm_time - timedelta(minutes=minute),
                "Value": 9.0,
            }])

        # Switch the app to "real AWS" mode for this test only
        monkeypatch.setattr(config, "USE_MOCK_DATA", False)
        monkeypatch.setattr(config, "S3_REPORTS_BUCKET", BUCKET)
        monkeypatch.setattr(config, "SNS_ALERT_TOPIC_ARN", topic_arn)
        yield alarm_time


def alarm_sqs_event(alarm_time):
    """What SQS hands the Lambda when EventBridge forwards a CloudWatch alarm."""
    body = {
        "source": "aws.cloudwatch",
        "region": REGION,
        "detail-type": "CloudWatch Alarm State Change",
        "detail": {
            "alarmName": "HighErrorRate-victim-app-prod",
            "state": {"value": "ALARM", "timestamp": alarm_time.isoformat()},
            "configuration": {"description": "errors", "metrics": [{"metricStat": {"metric": {
                "namespace": "AWS/Lambda", "name": "Errors",
                "dimensions": {"FunctionName": VICTIM}}}}]},
        },
    }
    return {"Records": [{"messageId": "m1", "body": json.dumps(body)}]}


def run_investigation(alarm_time):
    import lambda_handler
    out = lambda_handler.handler(alarm_sqs_event(alarm_time), None)
    return json.loads(out["body"])["incident_id"]


def approval_api():
    import api.main
    importlib.reload(api.main)  # rebuild its graph so it uses the fake-AWS DynamoDB checkpointer
    return TestClient(api.main.app)


def test_agents_read_real_logs_and_metrics(fake_aws, fake_llm):
    run_investigation(fake_aws)

    [log_prompt] = fake_llm.prompts_for("log analysis")
    assert log_prompt.count("pool exhausted") == 10

    [metrics_prompt] = fake_llm.prompts_for("metrics analysis")
    datapoints = metrics_prompt.split("--- METRIC DATAPOINTS ---")[1].strip()
    assert datapoints, "metrics agent got no CloudWatch datapoints"


def test_approve_resumes_from_dynamodb_and_saves_report(fake_aws, fake_llm):
    incident_id = run_investigation(fake_aws)
    client = approval_api()

    assert client.get(f"/incidents/{incident_id}").json()["status"] == "awaiting_approval"
    assert client.post(f"/incidents/{incident_id}/approve").status_code == 200
    assert client.get(f"/incidents/{incident_id}").json()["status"] == "resolved"

    s3_keys = [o["Key"] for o in boto3.client("s3", region_name=REGION)
               .list_objects_v2(Bucket=BUCKET).get("Contents", [])]
    assert s3_keys == [f"{incident_id}.json"]
    row = boto3.resource("dynamodb", region_name=REGION).Table(config.DYNAMODB_INCIDENTS_TABLE) \
        .get_item(Key={"incident_id": incident_id})["Item"]
    assert row["status"] == "resolved"


def test_decline_records_incident_without_report(fake_aws, fake_llm):
    incident_id = run_investigation(fake_aws)
    client = approval_api()

    assert client.post(f"/incidents/{incident_id}/decline").status_code == 200
    assert client.get(f"/incidents/{incident_id}").json()["status"] == "declined"
    assert "Contents" not in boto3.client("s3", region_name=REGION).list_objects_v2(Bucket=BUCKET)


def test_unknown_incident_is_404(fake_aws):
    assert approval_api().get("/incidents/INC-NOPE").status_code == 404
