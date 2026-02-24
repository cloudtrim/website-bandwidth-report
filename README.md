# Website Bandwidth Report Automation

This project automatically monitors website bandwidth usage using:

- AWS Lambda
- AWS SSM
- AWS SES
- EC2
- Python
- Bash

## Features

- Calculates bandwidth per domain
- Last 24 hours usage
- Monthly usage
- Sends automated email reports

## Architecture

EC2 → SSM → Lambda → SES → Email Report
