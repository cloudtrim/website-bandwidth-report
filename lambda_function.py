import json
import logging
import os
import time
import boto3
from botocore.exceptions import ClientError

LOG = logging.getLogger()
LOG.setLevel(logging.INFO)

# -------- SSM SCRIPT (NOW OUTPUT IN GB) --------
SSM_SCRIPT = """#!/bin/bash
set -euo pipefail
shopt -s nullglob
export TZ=UTC

declare -A last24_bytes mtd_bytes
now=$(date -u +%s)

for f in /var/log/virtualmin/*_access_log*; do
  [ -e "$f" ] || continue
  base=$(basename "$f")
  domain="${base%%_access_log*}"

  if [[ "$f" == *.gz ]]; then
    reader="zcat -f"
  else
    reader="cat"
  fi

  read l24 mtd < <($reader -- "$f" | awk -v now="$now" '
    BEGIN {
      split(strftime("%Y %m", now), t, " ");
      year=t[1]; mon=t[2];
      month_start = mktime(year " " mon " 1 0 0 0");
      last24_start = now - 86400;
      l24=0; mtd=0;
    }
    {
      match($0, /\\[[^]]+\\]/);
      if (!RSTART) next;
      ts = substr($0, RSTART+1, RLENGTH-2);
      sub(/ [+-][0-9]{4}$/, "", ts);

      split(ts, a, /[\\/:]/);
      day=a[1]; monname=a[2]; year=a[3]; hour=a[4]; min=a[5]; sec=a[6];
      monnum = monthnum(monname);
      if (monnum==0) next;
      epoch = mktime(year " " monnum " " day " " hour " " min " " sec);

      if (match($0, /" [0-9]{3} [0-9-]+ /)) {
        token = substr($0, RSTART, RLENGTH);
        split(token, b, " ");
        bytes = b[3];
      } else next;

      if (bytes == "-") next;
      bytes = bytes + 0;

      if (epoch >= last24_start && epoch <= now) l24 += bytes;
      if (epoch >= month_start && epoch <= now) mtd += bytes;
    }

    function monthnum(m) {
      if (m=="Jan") return 1;
      if (m=="Feb") return 2;
      if (m=="Mar") return 3;
      if (m=="Apr") return 4;
      if (m=="May") return 5;
      if (m=="Jun") return 6;
      if (m=="Jul") return 7;
      if (m=="Aug") return 8;
      if (m=="Sep") return 9;
      if (m=="Oct") return 10;
      if (m=="Nov") return 11;
      if (m=="Dec") return 12;
      return 0;
    }

    END { printf("%d %d\\n", l24, mtd); }
  ')

  last24_bytes["$domain"]=$(( ${last24_bytes["$domain"]:-0} + l24 ))
  mtd_bytes["$domain"]=$(( ${mtd_bytes["$domain"]:-0} + mtd ))
done

for domain in "${!last24_bytes[@]}"; do
  l24=${last24_bytes[$domain]:-0}
  mtd=${mtd_bytes[$domain]:-0}

  # Convert BYTES to GB
  l24_gb=$(awk -v b="$l24" 'BEGIN { printf("%.2f", b/1073741824) }')
  mtd_gb=$(awk -v b="$mtd" 'BEGIN { printf("%.2f", b/1073741824) }')

  printf "%s|%s|%s\\n" "$domain" "$l24_gb" "$mtd_gb"
done | sort
"""


# -------- HTML GENERATOR --------
def build_html_table(report):

    rows = ""

    for domain in sorted(report.keys()):

        rows += f"""
        <tr>
            <td>{domain}</td>
            <td style="text-align:right;">{report[domain]['last24_gb']} GB</td>
            <td style="text-align:right;">{report[domain]['mtd_gb']} GB</td>
        </tr>
        """

    return f"""
    <html>
    <body style="font-family: Arial;">
        <h2>Website Bandwidth Report (GB)</h2>

        <table border="1" cellpadding="8" cellspacing="0">

            <tr>
                <th>Domain</th>
                <th>Last 24 Hours</th>
                <th>Month To Date</th>
            </tr>

            {rows}

        </table>

        <br>

        <p>Generated automatically by AWS Lambda + SSM</p>

    </body>
    </html>
    """


# -------- MAIN LAMBDA --------
def lambda_handler(event, context):

    region = os.environ["REGION"].strip()
    instance_id = os.environ["INSTANCE_ID"].strip()
    from_email = os.environ["SES_FROM_EMAIL"].strip()
    raw_to_email = os.environ["SES_TO_EMAIL"].strip()

    to_email_list = [email.strip() for email in raw_to_email.split(",") if email.strip()]

    if not to_email_list:
        raise Exception("No valid recipient emails found")

    ssm = boto3.client("ssm", region_name=region)
    ses = boto3.client("ses", region_name=region)

    # Run SSM command
    resp = ssm.send_command(
        InstanceIds=[instance_id],
        DocumentName="AWS-RunShellScript",
        TimeoutSeconds=300,
        Parameters={"commands": [SSM_SCRIPT]},
    )

    command_id = resp["Command"]["CommandId"]

    inv = None

    for _ in range(60):

        time.sleep(5)

        result = ssm.list_command_invocations(
            CommandId=command_id,
            Details=True
        )

        if result["CommandInvocations"]:

            inv = result["CommandInvocations"][0]

            if inv["Status"] in ["Success", "Failed"]:
                break

    if not inv:
        raise Exception("SSM command result not found")

    if inv["Status"] != "Success":
        raise Exception(f"SSM failed: {inv['Status']}")

    output = inv["CommandPlugins"][0]["Output"]

    report = {}

    for line in output.splitlines():

        if "|" not in line:
            continue

        domain, l24, mtd = line.split("|")

        report[domain] = {
            "last24_gb": float(l24),
            "mtd_gb": float(mtd)
        }

    text_body = json.dumps(report, indent=2)
    html_body = build_html_table(report)

    try:

        ses.send_email(
            Source=from_email,
            Destination={"ToAddresses": to_email_list},
            Message={
                "Subject": {"Data": "Website Bandwidth Report (GB)"},
                "Body": {
                    "Text": {"Data": text_body},
                    "Html": {"Data": html_body}
                }
            }
        )

    except ClientError as e:

        print("SES ERROR:", e.response["Error"]["Message"])

        raise

    return {
        "status": "success",
        "domains": len(report)
    }
