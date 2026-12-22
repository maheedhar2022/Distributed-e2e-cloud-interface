"""Provision an administrator from a controlled local command-line session."""
import getpass
import logging

from botocore.exceptions import ClientError

from app.auth.accounts import new_user
from app.config import get_settings
from app.services.aws_clients import AWSClientBundle
from app.services.ddb_service import DynamoDBRepository


def main() -> None:
    settings = get_settings()
    email = (settings.admin_email or input("Administrator email: ")).strip().lower()
    name = input("Administrator name: ").strip()
    password = getpass.getpass("Administrator password: ")
    confirm = getpass.getpass("Confirm password: ")
    if password != confirm:
        raise SystemExit("Passwords did not match.")
    user = new_user(name, email, password, role="admin")
    repo = DynamoDBRepository(AWSClientBundle(settings), settings)
    try:
        repo.create_user(user)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise SystemExit("An account with that email already exists; no changes were made.")
        raise
    repo.record_audit_log("ADMIN", "ADMIN_PROVISIONED", "Administrator provisioned through controlled CLI process", details={"user_id": user["user_id"]})
    print(f"Administrator account created for {email}.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    main()
