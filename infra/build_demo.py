"""Build the private EC2 demo template and upload bundle offline."""
import io
import json
from pathlib import Path
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "dist"

# Environment setting, partition key, sort key, optional owner index.
TABLES = {
    "Events": ("EVENTS", "event_id", None, ("OwnerEventsIndex", "owner_user_id", "ingested_at")),
    "Devices": ("DEVICE_STATE", "device_id", None, ("OwnerDevicesIndex", "owner_user_id", "device_id")),
    "Attempts": ("ATTEMPTS", "event_id", "attempt_id", None),
    "Reconciliations": ("RECONCILIATIONS", "reconciliation_id", None, None),
    "Audit": ("AUDIT", "audit_id", None, None),
    "Users": ("USERS", "email", None, None),
    "Notifications": ("NOTIFICATIONS", "notification_id", None, ("OwnerNotificationsIndex", "user_id", "created_at")),
}


def ref(name):
    return {"Ref": name}


def attr(name, key="Arn"):
    return {"Fn::GetAtt": [name, key]}


def resource(kind, **properties):
    return {"Type": "AWS::" + kind, "Properties": properties}


def allow(actions, resources):
    return {"Effect": "Allow", "Action": actions.split(), "Resource": resources}


def keys(partition, sort):
    return [{"AttributeName": name, "KeyType": kind}
            for name, kind in [(partition, "HASH"), (sort, "RANGE")] if name]


def template():
    resources = {}
    env = {"AWS_REGION": ref("AWS::Region"), "S3_BUCKET_NAME": ref("Archive"),
           "SNS_TOPIC_NAME": attr("Alerts", "TopicName"), "SNS_TOPIC_ARN": ref("Alerts")}
    tables = []
    for logical, (setting, partition, sort, index) in TABLES.items():
        fields = keys(partition, sort)
        props = dict(BillingMode="PAY_PER_REQUEST", KeySchema=fields)
        if index:
            name, owner, order = index
            secondary = keys(owner, order)
            props["GlobalSecondaryIndexes"] = [dict(IndexName=name, KeySchema=secondary,
                                                     Projection={"ProjectionType": "ALL"})]
            fields = fields + secondary
            tables.append({"Fn::Join": ["", [attr(logical), "/index/" + name]]})
        props["AttributeDefinitions"] = [
            dict(AttributeName=field, AttributeType="S")
            for field in sorted({key["AttributeName"] for key in fields})]
        resources[logical] = resource("DynamoDB::Table", **props)
        resources[logical]["DeletionPolicy"] = "RetainExceptOnCreate"
        resources[logical]["UpdateReplacePolicy"] = "Retain"
        env["DDB_" + setting + "_TABLE"] = ref(logical)
        tables.append(attr(logical))

    resources["Archive"] = resource("S3::Bucket", PublicAccessBlockConfiguration=dict(
        BlockPublicAcls=True, BlockPublicPolicy=True, IgnorePublicAcls=True, RestrictPublicBuckets=True))
    resources["Archive"].update(DeletionPolicy="RetainExceptOnCreate", UpdateReplacePolicy="Retain")
    resources["DeadLetters"] = resource("SQS::Queue", MessageRetentionPeriod=1209600)
    resources["Incoming"] = resource("SQS::Queue", VisibilityTimeout=30, ReceiveMessageWaitTimeSeconds=5,
                                     RedrivePolicy=dict(deadLetterTargetArn=attr("DeadLetters"), maxReceiveCount=3))
    resources["Inbox"] = resource("SQS::Queue")
    for logical, key in [("Incoming", "SQS_QUEUE_NAME"), ("DeadLetters", "SQS_DLQ_NAME"),
                         ("Inbox", "SNS_ALERT_QUEUE_NAME")]:
        env[key] = attr(logical, "QueueName")
    resources["Alerts"] = resource("SNS::Topic")
    policy = allow("sqs:SendMessage", attr("Inbox"))
    policy.update(Principal={"Service": "sns.amazonaws.com"},
                  Condition={"ArnEquals": {"aws:SourceArn": ref("Alerts")}})
    resources["Delivery"] = resource("SQS::QueuePolicy", Queues=[ref("Inbox")],
                                     PolicyDocument=dict(Version="2012-10-17", Statement=[policy]))
    resources["Subscription"] = resource("SNS::Subscription", Protocol="sqs", Endpoint=attr("Inbox"),
                                         TopicArn=ref("Alerts"))

    permissions = [
        allow("dynamodb:DescribeTable dynamodb:GetItem dynamodb:PutItem dynamodb:UpdateItem "
              "dynamodb:Query dynamodb:Scan", tables),
        allow("sqs:GetQueueUrl sqs:GetQueueAttributes sqs:ReceiveMessage sqs:DeleteMessage "
              "sqs:ChangeMessageVisibility", [attr(q) for q in ("Incoming", "DeadLetters", "Inbox")]),
        allow("sqs:SendMessage", attr("Incoming")),
        allow("sns:Publish sns:Subscribe sns:ListSubscriptionsByTopic", ref("Alerts")),
        allow("s3:ListBucket", attr("Archive")),
        allow("s3:GetObject s3:PutObject", {"Fn::Join": ["", [attr("Archive"), "/*"]]}),
    ]
    resources["Runtime"] = resource("IAM::Role", AssumeRolePolicyDocument={
        "Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole",
                                               "Principal": {"Service": "ec2.amazonaws.com"}}]},
        Policies=[dict(PolicyName="RelayGrid", PolicyDocument=dict(Version="2012-10-17", Statement=permissions))])
    resources["Profile"] = resource("IAM::InstanceProfile", Roles=[ref("Runtime")])
    resources["Access"] = resource("EC2::SecurityGroup", GroupDescription="Private RelayGrid SSH tunnel",
        VpcId=ref("Vpc"), SecurityGroupIngress=[dict(IpProtocol="tcp", FromPort=22, ToPort=22,
                                                    CidrIp=ref("ClientIPv4"))])

    # Resolve generated names on the instance. Keep credentials out of the template.
    script = ["#!/bin/bash\nset -eu\numask 077\ncat > /etc/relaygrid.env <<'EOF'\n",
              "APP_ENV=cloud\nAPI_HOST=127.0.0.1\nAPI_PORT=8000\nSESSION_COOKIE_SECURE=false\n"]
    for key, value in env.items():
        script.extend([key + "=", value, "\n"])
    script.append("EOF\nfor k in SECRET_KEY ADMIN_API_KEY EDGE_API_KEYS; do\n"
                  "  echo \"$k=$(openssl rand -hex 32)\" >> /etc/relaygrid.env\ndone\n")
    resources["Server"] = resource("EC2::Instance", ImageId=ref("Image"), InstanceType="t3.micro",
        IamInstanceProfile=ref("Profile"), KeyName=ref("KeyPair"),
        MetadataOptions={"HttpTokens": "required"},
        NetworkInterfaces=[dict(DeviceIndex="0", AssociatePublicIpAddress=True,
                                GroupSet=[ref("Access")], SubnetId=ref("Subnet"))],
        UserData={"Fn::Base64": {"Fn::Join": ["", script]}},
        Tags=[dict(Key="Name", Value="RelayGrid-demo")])
    octet = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
    return {"AWSTemplateFormatVersion": "2010-09-09", "Parameters": {
        "Vpc": {"Type": "AWS::EC2::VPC::Id"},
        "Subnet": {"Type": "AWS::EC2::Subnet::Id", "Description": "Public subnet in the selected VPC"},
        "KeyPair": {"Type": "AWS::EC2::KeyPair::KeyName"},
        "ClientIPv4": {"Type": "String", "Description": "Your public IPv4 followed by /32",
                       "AllowedPattern": rf"(?:{octet}\.){{3}}{octet}/32"},
        "Image": {"Type": "AWS::SSM::Parameter::Value<AWS::EC2::Image::Id>",
                  "Default": "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"}},
        "Resources": resources, "Outputs": {"ServerIP": {"Value": attr("Server", "PublicIp")},
                                            "Instance": {"Value": ref("Server")}}}


def build():
    out = OUTPUT
    out.mkdir(exist_ok=True)
    (out / "relaygrid.json").write_text(json.dumps(template(), indent=2), encoding="utf8")
    files = subprocess.check_output(["git", "ls-files", "app", "static", "templates"], cwd=ROOT)
    paths = [p for p in files.decode().splitlines() if p.endswith((".py", ".html", ".js", ".css", ".svg"))]
    paths.extend(["run_api.py", "run_worker.py", "infra/install.sh"])
    with tarfile.open(out / "relaygrid.tar.gz", "w:gz") as bundle:
        for path in paths:
            source = ROOT / path
            if source.is_symlink():
                raise ValueError(path)
            data = source.read_bytes().replace(b"\r\n", b"\n")
            info = tarfile.TarInfo(path)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
        deps = (ROOT / "requirements.txt").read_text().splitlines()
        data = "".join(d + "\n" for d in deps if not d.startswith(("moto", "pytest", "locust", "gunicorn"))).encode()
        info = tarfile.TarInfo("requirements.txt")
        info.size = len(data)
        bundle.addfile(info, io.BytesIO(data))
    print(out)


if __name__ == "__main__":
    build()
