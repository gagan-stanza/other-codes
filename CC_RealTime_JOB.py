import json
import os
from datetime import date, datetime
from decimal import Decimal

import gspread
import psycopg2
from dotenv import load_dotenv
from google.oauth2.service_account import Credentials

load_dotenv()

RS_HOST = os.getenv("RS_HOST")
RS_PORT = int(os.getenv("RS_PORT", "5439"))
RS_DBNAME = os.getenv("RS_DBNAME")
RS_USER = os.getenv("RS_USER")
RS_PASSWORD = os.getenv("RS_PASSWORD")
SHEET_ID = os.getenv("SHEET_ID")
KEY_FILE = os.getenv("KEY_FILE")
OUTPUT_TAB = os.getenv("TAB_NAME_E") or "CC_RealTime_JOB"

QUERY = """
WITH ranked_rules AS (
    SELECT
        id,
        rulename,
        updatedat,
        COALESCE(JSON_SERIALIZE(whenoutputs), whenoutputs::text) AS whenoutputs_json,
        ROW_NUMBER() OVER (
            PARTITION BY id
            ORDER BY updatedat DESC NULLS LAST
        ) AS rn
    FROM bifrost.rule_expression
    WHERE ruleentitytype IS NOT NULL
      AND ruleentitytype."label"::text = 'Commercial Card Config'
      AND rulename IS NOT NULL
      AND TRIM(rulename) <> ''
      AND whenoutputs IS NOT NULL
)
SELECT id, rulename, updatedat, whenoutputs_json
FROM ranked_rules
WHERE rn = 1
ORDER BY updatedat DESC NULLS LAST;
"""


def parse_json_loose(raw):
    if raw is None:
        return None
    val = raw
    for _ in range(2):
        if isinstance(val, str):
            val = val.strip()
            if not val or val.lower() == "null":
                return None
            try:
                val = json.loads(val)
            except (json.JSONDecodeError, TypeError):
                return None
        else:
            break
    return val


def parse_positive_number(val):
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(str(val).strip())
        return num if num > 0 else None
    except (ValueError, TypeError):
        return None


def extract_labels(items):
    if not isinstance(items, list):
        return []
    labels = []
    for item in items:
        if isinstance(item, dict) and item.get("label"):
            labels.append(str(item["label"]).strip())
    return labels


def get_allowed_freq_splits(whenoutputs_raw):
    data = parse_json_loose(whenoutputs_raw)
    if not isinstance(data, list):
        return []

    matches = []
    for when_item in data:
        if not isinstance(when_item, dict):
            continue
        when_rule_name = when_item.get("whenRuleName") or ""
        outputs = when_item.get("output") or []
        if not isinstance(outputs, list):
            continue

        for out_item in outputs:
            if not isinstance(out_item, dict):
                continue
            entity_name = str(out_item.get("outputEntityName") or "").strip().lower()
            if entity_name != "allowed payment frequency":
                continue

            branches = out_item.get("values") or []
            if not isinstance(branches, list):
                continue

            for branch in branches:
                if not isinstance(branch, list):
                    continue

                freq_labels = []
                upfront_labels = []
                months_labels = []
                fee_values = []

                for field in branch:
                    if not isinstance(field, dict):
                        continue
                    left = str(field.get("left") or "").strip()
                    right = field.get("right") or []
                    without_right = field.get("withoutLabelValueRight") or []

                    if left == "allowedFrequency":
                        freq_labels = extract_labels(right)
                    elif left == "upfrontComponent":
                        upfront_labels = extract_labels(right)
                    elif left == "monthsUpfrontComponent":
                        months_labels = extract_labels(right)
                    elif left == "processingFee" and isinstance(without_right, list):
                        for entry in without_right:
                            if isinstance(entry, dict) and "processingFee" in entry:
                                parsed = parse_positive_number(entry["processingFee"])
                                if parsed is not None:
                                    fee_values.append(parsed)

                if fee_values:
                    matches.append({
                        "whenRuleName": when_rule_name,
                        "allowedFrequency": ", ".join(freq_labels),
                        "upfrontComponent": ", ".join(upfront_labels),
                        "monthsUpfrontComponent": ", ".join(months_labels),
                        "processingFees": ", ".join(str(v) for v in fee_values),
                    })

    return matches


def format_cell(value):
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


conn = psycopg2.connect(
    host=RS_HOST,
    port=RS_PORT,
    dbname=RS_DBNAME,
    user=RS_USER,
    password=RS_PASSWORD,
)
try:
    with conn.cursor() as cur:
        cur.execute(QUERY)
        rows = cur.fetchall()
finally:
    conn.close()

# Keep only one export row for each latest rule_id record.
seen_rule_ids = set()
export_rows = []

for rule_id, rulename, updatedat, whenoutputs_json in rows:
    clean_name = str(rulename).strip()
    rule_id_key = str(rule_id)
    if rule_id_key in seen_rule_ids:
        continue
    seen_rule_ids.add(rule_id_key)

    splits = get_allowed_freq_splits(whenoutputs_json)
    if splits:
        split = splits[0]
        export_rows.append([
            clean_name,
            format_cell(updatedat),
            rule_id_key,
            split["whenRuleName"],
            split["allowedFrequency"],
            split["upfrontComponent"],
            split["monthsUpfrontComponent"],
            split["processingFees"],
        ])

headers = [
    "rulename",
    "updated_at",
    "rule_id",
    "when_rule_name",
    "allowed_frequency",
    "upfront_component",
    "months_upfront_component",
    "processing_fee",
]

scopes = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]
creds = Credentials.from_service_account_file(KEY_FILE, scopes=scopes)
client = gspread.authorize(creds)
spreadsheet = client.open_by_key(SHEET_ID)

try:
    worksheet = spreadsheet.worksheet(OUTPUT_TAB)
except gspread.WorksheetNotFound:
    worksheet = spreadsheet.add_worksheet(title=OUTPUT_TAB, rows=100, cols=20)

worksheet.clear()
if export_rows:
    worksheet.update([headers] + export_rows)
else:
    worksheet.update([headers])

print(f"Exported {len(export_rows)} split rows to tab '{OUTPUT_TAB}'.")