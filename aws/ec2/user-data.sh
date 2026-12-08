# Dashboard server startup script
`user-data.sh` (to be copied from the launch template inboxledger-web-template: EC2 → Launch templates → Actions → View details → Advanced details → User data).
It installs python3-boto3, writes /opt/inboxledger/app.py (dashboard on port 80 + /health that reads DynamoDB) and runs it as the systemd service `inboxledger`.
#!/bin/bash
dnf install -y python3-boto3 stress-ng
mkdir -p /opt/inboxledger
cat > /opt/inboxledger/app.py <<'EOF'
import boto3, html, socket
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer

table = boto3.resource("dynamodb", region_name="us-east-1").Table("inboxledger-purchases")
server_name = socket.gethostname()

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>InboxLedger</title>
<style>body{font-family:Arial,sans-serif;margin:40px;background:#f6f7f9;color:#222}
table{border-collapse:collapse;width:100%%;background:#fff}
th,td{border:1px solid #ddd;padding:8px;text-align:left}th{background:#232f3e;color:#fff}
.cards{display:flex;gap:16px;margin:20px 0}.card{background:#fff;padding:16px;border-radius:8px;min-width:160px}
.small{color:#777;font-size:13px}</style></head><body>
<h1>InboxLedger</h1><div class="small">Shared purchase tracker - served by %(host)s</div>
<div class="cards">%(cards)s</div>
<table><tr><th>Owner</th><th>Store</th><th>Item</th><th>Order</th><th>Amount</th><th>Return window</th></tr>%(rows)s</table>
</body></html>"""

class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, ctype="text/html"):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            try:
                table.load()
                self.reply(200, "OK", "text/plain")
            except Exception as e:
                self.reply(500, "DATABASE ERROR: %s" % e, "text/plain")
            return
        items = table.scan().get("Items", [])
        totals, rows = {}, ""
        for i in sorted(items, key=lambda x: (x["owner"], x["orderId"])):
            amount = i.get("amount", Decimal(0))
            totals[i["owner"]] = totals.get(i["owner"], Decimal(0)) + amount
            cells = [i["owner"], i.get("store", ""), i.get("item", ""), i["orderId"],
                     "$%.2f" % amount, "%s days" % i.get("returnWindowDays", 0)]
            rows += "<tr>" + "".join("<td>%s</td>" % html.escape(str(c)) for c in cells) + "</tr>"
        cards = "".join('<div class="card"><div class="small">%s</div><h2>$%.2f</h2></div>'
                        % (html.escape(k.title()), v) for k, v in sorted(totals.items()))
        cards += '<div class="card"><div class="small">Household</div><h2>$%.2f</h2></div>' % sum(totals.values(), Decimal(0))
        self.reply(200, PAGE % {"host": html.escape(server_name), "cards": cards, "rows": rows})

    def log_message(self, *args):
        pass

HTTPServer(("", 80), Handler).serve_forever()
EOF
cat > /etc/systemd/system/inboxledger.service <<'EOF'
[Unit]
Description=InboxLedger dashboard
After=network-online.target
[Service]
ExecStart=/usr/bin/python3 /opt/inboxledger/app.py
Restart=always
[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now inboxledger
