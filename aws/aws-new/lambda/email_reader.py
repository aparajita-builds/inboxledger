import boto3, json, re, email, os, hashlib
from email import policy
from email.utils import parsedate_to_datetime
from decimal import Decimal
from datetime import datetime, timedelta, timezone

s3 = boto3.client("s3")
secrets = boto3.client("secretsmanager")
sns = boto3.client("sns")
scheduler = boto3.client("scheduler")
textract = boto3.client("textract")
table = boto3.resource("dynamodb").Table(os.environ.get("TABLE_NAME", "inboxledger-purchases"))
TOPIC_ARN = os.environ.get("TOPIC_ARN", "")
SCHEDULER_ROLE_ARN = os.environ.get("SCHEDULER_ROLE_ARN", "")
EASTERN = timezone(timedelta(hours=-5))
DATE = r"([A-Z][a-z]{2,8}\.? \d{1,2},? \d{4})"
MONEY = r"\$\s?([0-9][0-9,]*(?:\.[0-9]{2})?)"


def get_config():
    value = secrets.get_secret_value(SecretId="inboxledger/app-config")["SecretString"]
    return json.loads(value)


def now_local():
    return datetime.now(EASTERN).replace(tzinfo=None)


def parse_date(text):
    text = text.replace(".", "").replace(",", "")
    for fmt in ("%B %d %Y", "%b %d %Y"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    return None


def money(value):
    return Decimal(value.replace(",", ""))


def find_service(text, words):
    m = re.search(r"((?:[A-Z][\w+&']*\s){1,3})(?:" + words + ")", text)
    if not m:
        return "Subscription"
    name = re.sub(r"^(Your|The|Our)\s+", "", m.group(1).strip())
    return name or "Subscription"


def read_receipt(msg):
    """If the email has a receipt image or PDF attached, let Amazon Textract read it."""
    for p in msg.iter_attachments():
        ctype = p.get_content_type()
        if ctype in ("image/jpeg", "image/png", "application/pdf"):
            data = p.get_content()
            if not isinstance(data, bytes) or len(data) > 10_000_000:
                continue
            result = textract.analyze_expense(Document={"Bytes": data})
            fields = {}
            for doc in result.get("ExpenseDocuments", []):
                for f in doc.get("SummaryFields", []):
                    kind = f.get("Type", {}).get("Text")
                    value = f.get("ValueDetection", {}).get("Text", "")
                    if kind and value and kind not in fields:
                        fields[kind] = value.strip()
            total_txt = fields.get("TOTAL") or fields.get("AMOUNT_PAID") or ""
            total = re.search(r"([0-9][0-9,]*\.[0-9]{2})", total_txt)
            return {"file": p.get_filename() or "receipt",
                    "vendor": fields.get("VENDOR_NAME", ""),
                    "total": money(total.group(1)) if total else None,
                    "receiptId": fields.get("INVOICE_RECEIPT_ID", "")}
    return None


def send_alert(subject, message):
    """Instant email through SNS as soon as a money leak is found."""
    if not TOPIC_ARN:
        return "skipped (no TOPIC_ARN)"
    try:
        sns.publish(TopicArn=TOPIC_ARN, Subject=subject[:100], Message=message)
        return "sent"
    except Exception as err:
        return "error: " + str(err)[:200]


def schedule_reminder(name, deadline, days_before, message):
    """One-time EventBridge Scheduler reminder before the money is lost."""
    if not (TOPIC_ARN and SCHEDULER_ROLE_ARN):
        return "skipped (no role or topic)"
    if deadline < now_local():
        return "skipped (deadline already passed)"
    when = (deadline - timedelta(days=days_before)).replace(hour=9, minute=0, second=0)
    soonest = now_local() + timedelta(minutes=5)
    if when < soonest:
        when = soonest.replace(second=0, microsecond=0)
    name = re.sub(r"[^0-9A-Za-z_.-]", "-", name)[:64]
    try:
        scheduler.create_schedule(
            Name=name,
            ScheduleExpression="at(" + when.strftime("%Y-%m-%dT%H:%M:%S") + ")",
            ScheduleExpressionTimezone="America/New_York",
            FlexibleTimeWindow={"Mode": "OFF"},
            ActionAfterCompletion="DELETE",
            Target={"Arn": TOPIC_ARN, "RoleArn": SCHEDULER_ROLE_ARN, "Input": message},
        )
        return "scheduled for " + when.strftime("%b %d, %Y %I:%M %p")
    except scheduler.exceptions.ConflictException:
        return "already scheduled"
    except Exception as err:
        return "error: " + str(err)[:200]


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
    attachments = [p.get_filename() for p in msg.iter_attachments()]
    try:
        sent = parsedate_to_datetime(msg.get("Date")).astimezone(EASTERN).replace(tzinfo=None)
    except Exception:
        sent = now_local()

    base = {"owner": owner, "emailDate": msg.get("Date", ""), "subject": subject,
            "s3Key": key, "hasAttachment": bool(attachments)}

    # 1) Free trial that is about to turn paid
    trial_end = re.search(r"(?:ends|end|expires|renews|converts)[^.\n]*?\bon\s+" + DATE, text, re.I)
    if re.search(r"free trial|trial (?:ends|period|expires)", text, re.I) and trial_end:
        service = find_service(text, "free trial|trial|subscription|membership|plan")
        end = parse_date(trial_end.group(1))
        charge = re.search(MONEY, text)
        charge_txt = ("$" + charge.group(1)) if charge else "a charge"
        if end:
            row = dict(base, orderId="TRIAL-" + re.sub(r"\W", "", service) + "-" + end.strftime("%Y%m%d"),
                       kind="trial", store=service, amount=Decimal("0"),
                       item="Free trial ends " + end.strftime("%b %d, %Y") + ", then " + charge_txt,
                       trialEnds=end.strftime("%Y-%m-%d"),
                       upcomingCharge=money(charge.group(1)) if charge else Decimal("0"))
            note = (f"InboxLedger: {owner}'s {service} free trial ends on {end:%b %d, %Y}. "
                    f"After that it costs {charge_txt}. Cancel before then if you don't want it.")
            row["alert"] = send_alert(f"Free trial ending: {service}", note)
            row["reminder"] = schedule_reminder(f"inboxledger-{row['orderId']}-{owner}", end, 2,
                                                "Reminder - " + note)
            table.put_item(Item=row)
            return {"status": "saved", "kind": "trial", "owner": owner, "orderId": row["orderId"],
                    "amount": "0", "alert": row["alert"], "reminder": row["reminder"], "key": key}

    # 2) Subscription price increase
    change = re.search(r"from\s+" + MONEY + r"\s+to\s+" + MONEY, text, re.I)
    if change and re.search(r"price|rate|increas|going up", text, re.I):
        service = find_service(text, "subscription|membership|plan|price|free trial")
        old, new = money(change.group(1)), money(change.group(2))
        when_m = re.search(r"(?:starting|effective|beginning|from|on)\s+" + DATE, text, re.I)
        when = parse_date(when_m.group(1)) if when_m else None
        when_txt = when.strftime("%b %d, %Y") if when else "soon"
        row = dict(base, orderId="PRICE-" + re.sub(r"\W", "", service) + "-" + (when.strftime("%Y%m%d") if when else hashlib.md5(key.encode()).hexdigest()[:6]),
                   kind="price_increase", store=service, amount=Decimal("0"),
                   item=f"Price going up from ${old} to ${new} on {when_txt}",
                   oldPrice=old, newPrice=new, priceChangeDate=when.strftime("%Y-%m-%d") if when else "")
        note = (f"InboxLedger: {owner}'s {service} price is going up from ${old} to ${new} "
                f"(+${new - old}) on {when_txt}. Decide if it is still worth keeping.")
        row["alert"] = send_alert(f"Price increase: {service}", note)
        row["reminder"] = (schedule_reminder(f"inboxledger-{row['orderId']}-{owner}", when, 3, "Reminder - " + note)
                           if when else "skipped (no date found)")
        table.put_item(Item=row)
        return {"status": "saved", "kind": "price_increase", "owner": owner, "orderId": row["orderId"],
                "amount": "0", "alert": row["alert"], "reminder": row["reminder"], "key": key}

    # 3) Normal order / receipt (same as before) + automatic return-deadline reminder
    amount = re.search(MONEY, text)
    receipt = read_receipt(msg) if attachments else None
    from_text = bool(amount and re.search(r"order|receipt|purchase", text, re.I))
    from_receipt = bool(receipt and receipt["total"])
    if not (from_text or from_receipt):
        return {"status": "ignored", "kind": "none", "reason": "not an order email", "key": key}

    store = re.search(r"from ([A-Z][\w&' ]+?)[!.,]", text)
    order = re.search(r"Order\s*#\s*([\w-]+)", text, re.I)
    item = re.search(r"Item:\s*([^,$\n]+)", text, re.I)
    ret = re.search(r"return[^.]*?within (\d+) days", text, re.I)

    row = dict(base,
               orderId=order.group(1) if order else ((receipt or {}).get("receiptId") or hashlib.md5(key.encode()).hexdigest()[:10]),
               kind="order",
               store=store.group(1).strip() if store else ((receipt or {}).get("vendor") or "Unknown"),
               item=item.group(1).strip() if item else subject,
               amount=money(amount.group(1)) if from_text else receipt["total"],
               returnWindowDays=int(ret.group(1)) if ret else 0,
               readBy="email text" if from_text else "Textract")
    if receipt:
        row["receiptFile"] = receipt["file"]
        row["textractVendor"] = receipt["vendor"] or "not found"
        row["textractTotal"] = receipt["total"] if receipt["total"] is not None else Decimal("0")
    if ret:
        deadline = (sent + timedelta(days=int(ret.group(1)))).replace(hour=23, minute=59)
        row["returnBy"] = deadline.strftime("%Y-%m-%d")
        row["reminder"] = schedule_reminder(
            f"inboxledger-return-{owner}-{row['orderId']}", deadline, 3,
            f"Reminder - InboxLedger: the return window for {owner}'s {row['store']} order "
            f"#{row['orderId']} ({row['item']}, ${row['amount']}) closes on {deadline:%b %d, %Y}.")
    table.put_item(Item=row)
    budget = get_config().get("monthly_budget")
    return {"status": "saved", "kind": "order", "owner": owner, "orderId": row["orderId"],
            "amount": str(row["amount"]), "monthlyBudget": budget, "hasAttachment": row["hasAttachment"],
            "readBy": row["readBy"], "textractTotal": str(row.get("textractTotal", "none")),
            "reminder": row.get("reminder", "none"), "key": key}
