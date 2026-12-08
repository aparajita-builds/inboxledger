import boto3, json, re, email, os, hashlib
from email import policy
from decimal import Decimal

s3 = boto3.client("s3")
secrets = boto3.client("secretsmanager")
table = boto3.resource("dynamodb").Table(os.environ.get("TABLE_NAME", "inboxledger-purchases"))


def get_config():
    value = secrets.get_secret_value(SecretId="inboxledger/app-config")["SecretString"]
    return json.loads(value)


def lambda_handler(event, context):
    bucket = event.get("bucket") or event.get("detail", {}).get("bucket", {}).get("name")
    key = event.get("key") or event.get("detail", {}).get("object", {}).get("key")
    raw = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    msg = email.message_from_bytes(raw, policy=policy.default)

    to = (msg.get("To") or "").lower()
    owner = "husband" if "husband@" in to else "wife" if "wife@" in to else "unknown"
    subject = msg.get("Subject", "")
    part = msg.get_body(preferencelist=("plain", "html"))
    body = part.get_content() if part else ""
    text = subject + "\n" + body

    amount = re.search(r"\$\s?([0-9]+(?:\.[0-9]{2})?)", text)
    if not amount or not re.search(r"order|receipt|purchase", text, re.I):
        return {"status": "ignored", "reason": "not an order email", "key": key}

    store = re.search(r"from ([A-Z][\w&' ]+?)[!.,]", text)
    order = re.search(r"Order\s*#\s*([\w-]+)", text, re.I)
    item = re.search(r"Item:\s*([^,$\n]+)", text, re.I)
    ret = re.search(r"return[^.]*?within (\d+) days", text, re.I)
    attachments = [p.get_filename() for p in msg.iter_attachments()]

    row = {
        "owner": owner,
        "orderId": order.group(1) if order else hashlib.md5(key.encode()).hexdigest()[:10],
        "store": store.group(1).strip() if store else "Unknown",
        "item": item.group(1).strip() if item else subject,
        "amount": Decimal(amount.group(1)),
        "returnWindowDays": int(ret.group(1)) if ret else 0,
        "emailDate": msg.get("Date", ""),
        "subject": subject,
        "s3Key": key,
        "hasAttachment": bool(attachments),
    }
    table.put_item(Item=row)
    budget = get_config().get("monthly_budget")
    return {"status": "saved", "owner": owner, "orderId": row["orderId"], "amount": str(row["amount"]),
            "monthlyBudget": budget, "hasAttachment": row["hasAttachment"], "key": key}
