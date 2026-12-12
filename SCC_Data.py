import json
import math
import os
import re
from datetime import date, datetime
from decimal import Decimal

import gspread
import psycopg2
from dotenv import load_dotenv
from google.oauth2.service_account import Credentials

# ===== LOAD CONFIG =====
load_dotenv()

RS_HOST = os.getenv("RS_HOST")
RS_PORT = int(os.getenv("RS_PORT", "5439"))
RS_DBNAME = os.getenv("RS_DBNAME")
RS_USER = os.getenv("RS_USER")
RS_PASSWORD = os.getenv("RS_PASSWORD")
SHEET_ID = os.getenv("SHEET_ID")
OUTPUT_TAB = os.getenv("TAB_NAME_A")  # SCC_RealTime_JOB
KEY_FILE = os.getenv("KEY_FILE")

# ===== SQL QUERIES =====
SCC_QUERY = """
WITH latest_scc AS (
    SELECT
        id,
        name,
        scholardistributionpercentage,
        professionaldistributionpercentage,
        hydradistributionpercentage,
        coachingdistributionpercentage,
        locationtype,
        location,
        bookingtype,
        bookingconfig,
        entitytypeenum,
        updatedat,
        ROW_NUMBER() OVER (PARTITION BY name ORDER BY updatedat DESC) AS rn_name
    FROM stanza.inception_transaction_prod_sales_command_center_prod
    WHERE entitytypeenum = 'ACTIVE'
)
SELECT
    id AS "UUID",
    name AS "SCC_Name",
    scholardistributionpercentage AS "Scholar%",
    professionaldistributionpercentage AS "WP%",
    hydradistributionpercentage AS "Hydra%",
    coachingdistributionpercentage AS "Coaching%",
    locationtype[0].label::text AS "Location_Type",
    location AS "Location_Name",
    bookingtype AS "Booking_Type",
    bookingconfig AS "booking_config",
    entitytypeenum AS "status",
    updatedat AS "updated_at"
FROM latest_scc
WHERE rn_name = 1;
"""

RULE_EXPRESSION_QUERY = """
WITH latest_rules AS (
    SELECT
        id,
        rulename,
        entityname,
        updatedat,
        ROW_NUMBER() OVER (PARTITION BY id ORDER BY updatedat DESC) AS rn_id
    FROM bifrost.rule_expression
)
SELECT
    id,
    rulename,
    entityname
FROM latest_rules
WHERE rn_id = 1;
"""

BOOKING_CONFIG_KEYS = [
    'BookingConfig_S21',
    'BookingConfig_Scholar',
    'BookingConfig_WP',
    'BookingConfig_Hydra',
    'BookingConfig_Coaching',
]

BASE_HEADER_MAP = {
    'uuid': 'UUID',
    'scc_name': 'SCC_Name',
    'scholar%': 'Scholar%',
    'wp%': 'WP%',
    'hydra%': 'Hydra%',
    'coaching%': 'Coaching%',
    'location_type': 'Location_Type',
    'location_name': 'Location_Name',
    'booking_type': 'Booking_Type',
}


def extract_label_list(value):
    """Extract label values from JSON/list structures."""
    if value is None:
        return []

    try:
        data = json.loads(value) if isinstance(value, str) else value
    except (json.JSONDecodeError, TypeError):
        return []

    labels = []

    def collect(item):
        if isinstance(item, dict):
            label = item.get('label')
            if label is not None:
                labels.append(str(label).strip())
        elif isinstance(item, str):
            if item.strip():
                labels.append(item.strip())
        elif isinstance(item, list):
            for inner in item:
                collect(inner)

    collect(data)
    return labels


def extract_labels_from_json(value):
    return ', '.join(extract_label_list(value))


def extract_id_list(value):
    """Extract bookingconfig IDs from a JSON array string or list."""
    if value is None:
        return []

    try:
        data = json.loads(value) if isinstance(value, str) else value
    except (json.JSONDecodeError, TypeError):
        return [part.strip() for part in str(value).split(',') if part.strip()]

    ids = []
    if isinstance(data, list):
        for item in data:
            if item is not None and str(item).strip():
                ids.append(str(item).strip())
    elif isinstance(data, str) and data.strip():
        ids.extend([part.strip() for part in data.split(',') if part.strip()])
    return ids


def classify_booking_config_column(entityname_val, rulename_val=""):
    """Map bifrost.rule_expression entityname/rulename to target BookingConfig_* column."""
    labels = {lbl.lower() for lbl in extract_label_list(entityname_val)}
    raw_lower = ("" if entityname_val is None else str(entityname_val)).lower()
    rule_lower = ("" if rulename_val is None else str(rulename_val)).lower()
    has_wp_token = bool(re.search(r'(?<![a-z0-9])wp(?![a-z0-9])', rule_lower))

    if 's21' in labels or 'managed_apartment' in raw_lower or 's21' in rule_lower:
        return 'BookingConfig_S21'
    if 'scholar' in labels or 'scholar' in raw_lower or 'scholar' in rule_lower:
        return 'BookingConfig_Scholar'
    if (
        'working professional' in labels
        or 'professional' in raw_lower
        or 'working professional' in rule_lower
        or has_wp_token
    ):
        return 'BookingConfig_WP'
    if 'hydra' in labels or 'hydra' in raw_lower or 'hydra' in rule_lower:
        return 'BookingConfig_Hydra'
    if 'coaching' in labels or 'coaching' in raw_lower or 'coaching' in rule_lower:
        return 'BookingConfig_Coaching'
    return None


def serialize_value(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        val = float(value)
        return "" if (math.isnan(val) or math.isinf(val)) else val
    if isinstance(value, float):
        return "" if (math.isnan(val) or math.isinf(val)) else value
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return value


def find_header_index(header_list, target_name):
    target_lower = target_name.lower()
    for idx, col_name in enumerate(header_list):
        if col_name.lower() == target_lower:
            return idx
    raise ValueError(f"'{target_name}' is not in {header_list}")


# ===== CONNECT TO REDSHIFT =====
conn = psycopg2.connect(
    host=RS_HOST,
    port=RS_PORT,
    dbname=RS_DBNAME,
    user=RS_USER,
    password=RS_PASSWORD,
)
try:
    with conn.cursor() as cursor:
        cursor.execute(RULE_EXPRESSION_QUERY)
        rule_rows = cursor.fetchall()

        cursor.execute(SCC_QUERY)
        rows = cursor.fetchall()
        headers = [desc[0] for desc in cursor.description]
finally:
    conn.close()

rule_lookup = {}
for rule_id, rulename, entityname in rule_rows:
    if rule_id is None:
        continue
    rule_str = "" if rulename is None else str(rulename)
    target_col = classify_booking_config_column(entityname, rule_str)
    rule_lookup[str(rule_id)] = {
        "rulename": rule_str,
        "column": target_col,
    }

location_name_index = find_header_index(headers, 'location_name')
booking_type_index = find_header_index(headers, 'booking_type')
booking_config_index = find_header_index(headers, 'booking_config')
status_index = find_header_index(headers, 'status')
updated_at_index = find_header_index(headers, 'updated_at')
scholar_pct_index = find_header_index(headers, 'scholar%')
wp_pct_index = find_header_index(headers, 'wp%')
hydra_pct_index = find_header_index(headers, 'hydra%')
coaching_pct_index = find_header_index(headers, 'coaching%')
excluded_indices = {booking_config_index, status_index, updated_at_index}

base_headers = [
    BASE_HEADER_MAP.get(h.lower(), h)
    for idx, h in enumerate(headers)
    if idx not in excluded_indices
]
base_location_index = find_header_index(base_headers, 'location_name')

# ===== PROCESS & EXPAND ROWS =====
processed_rows = []
for row in rows:
    row_list = list(row)
    updated_at_value = serialize_value(row_list[updated_at_index])
    row_list[location_name_index] = extract_labels_from_json(row_list[location_name_index])
    booking_labels = extract_label_list(row_list[booking_type_index])
    row_list[booking_type_index] = ', '.join(booking_labels)

    booking_config_ids = extract_id_list(row_list[booking_config_index])
    bucket_map = {col: [] for col in BOOKING_CONFIG_KEYS}
    for cfg_id in booking_config_ids:
        rule_info = rule_lookup.get(cfg_id)
        if rule_info and rule_info["column"] in bucket_map and rule_info["rulename"]:
            bucket_map[rule_info["column"]].append(rule_info["rulename"])

    booking_config_cols = [
        ', '.join(bucket_map[col]) for col in BOOKING_CONFIG_KEYS
    ]

    booking_labels_set = set(booking_labels)

    s21_value = '100' if 'S21' in booking_labels_set else '-'
    scholar_value = row_list[scholar_pct_index] if 'Scholar' in booking_labels_set else '-'
    working_professional_value = row_list[wp_pct_index] if 'Working Professional' in booking_labels_set else '-'
    hydra_value = row_list[hydra_pct_index] if 'Hydra' in booking_labels_set else '-'
    coaching_value = row_list[coaching_pct_index] if 'Coaching' in booking_labels_set else '-'

    base_values = [val for idx, val in enumerate(row_list) if idx not in excluded_indices]

    location_parts = [
        part.strip()
        for part in str(base_values[base_location_index]).split(',')
        if part.strip()
    ]
    if not location_parts:
        location_parts = ['']

    for location_value in location_parts:
        expanded_row = list(base_values)
        expanded_row[base_location_index] = location_value
        expanded_row.extend([
            s21_value,
            scholar_value,
            working_professional_value,
            hydra_value,
            coaching_value,
            updated_at_value,
            *booking_config_cols,
        ])
        serialized_row = [serialize_value(v) for v in expanded_row]
        processed_rows.append((updated_at_value, serialized_row))

# Sort descending by Updated_AT (newest first; empty timestamps at bottom)
non_empty_rows = [
    r for ts, r in sorted(processed_rows, key=lambda item: item[0], reverse=True)
    if ts != ""
]
empty_rows = [r for ts, r in processed_rows if ts == ""]
final_rows = non_empty_rows + empty_rows

final_headers = [
    *base_headers,
    'S21',
    'Scholar',
    'WP',
    'Hydra',
    'Coaching',
    'Updated_AT',
    *BOOKING_CONFIG_KEYS,
]

# ===== CONNECT TO GOOGLE SHEET =====
scopes = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]
creds = Credentials.from_service_account_file(KEY_FILE, scopes=scopes)
client = gspread.authorize(creds)
sheet = client.open_by_key(SHEET_ID).worksheet(OUTPUT_TAB)

# ===== WRITE TO SHEET =====
sheet.clear()
if final_rows:
    sheet.update([final_headers] + final_rows)
else:
    sheet.update([final_headers])

print(
    f"Done! Data written to Google Sheet!\n"
    f"Headers Count: {len(final_headers)}\n"
    f"Rows Count: {len(final_rows)}"
)