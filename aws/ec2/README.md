# Dashboard server startup script
`user-data.sh` (to be copied from the launch template inboxledger-web-template: EC2 → Launch templates → Actions → View details → Advanced details → User data).
It installs python3-boto3, writes /opt/inboxledger/app.py (dashboard on port 80 + /health that reads DynamoDB) and runs it as the systemd service `inboxledger`.
