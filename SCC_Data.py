import psycopg2
import gspread
from google.oauth2.service_account import Credentials
from dotenv import load_dotenv
import os
import json
import math
from datetime import date, datetime
from decimal import Decimal

# ===== LOAD CONFIG =====
load_dotenv()

RS_HOST = os.getenv("RS_HOST")
RS_PORT = int(os.getenv("RS_PORT"))
RS_DBNAME = os.getenv("RS_DBNAME")
RS_USER = os.getenv("RS_USER")
RS_PASSWORD = os.getenv("RS_PASSWORD")
SHEET_ID = os.getenv("SHEET_ID")
TAB_NAME_A = os.getenv("TAB_NAME_A")  # SCC_RealTime_JOB
KEY_FILE = os.getenv("KEY_FILE")

# ===== SQL QUERY =====
QUERY = """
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
        entitytypeenum,
        updatedat,
        ROW_NUMBER() OVER (PARTITION BY name ORDER BY updatedat DESC) AS rn_name
    FROM stanza.inception_transaction_prod_sales_command_center_prod
    WHERE entitytypeenum = 'ACTIVE'
)
SELECT
    id AS "uuid",
    name AS "scc_name",
    scholardistributionpercentage AS "scholar%",
    professionaldistributionpercentage AS "wp%",
    hydradistributionpercentage AS "hydra%",
    coachingdistributionpercentage AS "coaching%",
    locationtype[0].label::text AS "location_type",
    location AS "location_name",
    bookingtype AS "booking_type",
    entitytypeenum AS "status"
FROM latest_scc
WHERE rn_name = 1;
"""

# ===== CONNECT TO REDSHIFT =====
conn = psycopg2.connect(
    host=RS_HOST,
    port=RS_PORT,
    dbname=RS_DBNAME,
    user=RS_USER,
    password=RS_PASSWORD
)
cursor = conn.cursor()
cursor.execute(QUERY)
rows = cursor.fetchall()
headers = [desc[0] for desc in cursor.description]

cursor.close()
conn.close()


def extract_label_list(value):
    """Extract label values from JSON/list structures."""
    if value is None:
        return []

    try:
        if isinstance(value, str):
            data = json.loads(value)
        else:
            data = value
    except (json.JSONDecodeError, TypeError):
        return []

    labels = []

    def collect(item):
        if isinstance(item, dict):
            label = item.get('label')
            if label is not None:
                labels.append(str(label))
        elif isinstance(item, str):
            labels.append(item)
        elif isinstance(item, list):
            for inner in item:
                collect(inner)

    collect(data)
    return labels


def extract_labels_from_json(value):
    return ', '.join(extract_label_list(value))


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


location_name_index = headers.index('location_name')
booking_type_index = headers.index('booking_type')
status_index = headers.index('status')

# ===== EXTRACT LABELS FROM JSON ARRAYS =====
processed_rows = []
for row in rows:
    row_list = list(row)
    status_value = row_list[status_index]
    row_list[location_name_index] = extract_labels_from_json(row_list[location_name_index])
    booking_labels = extract_label_list(row_list[booking_type_index])
    row_list[booking_type_index] = ', '.join(booking_labels)

    booking_labels_set = set(booking_labels)

    s21_value = '100%' if 'S21' in booking_labels_set else '-'
    scholar_value = row_list[headers.index('scholar%')] if 'Scholar' in booking_labels_set else '-'
    working_professional_value = row_list[headers.index('wp%')] if 'Working Professional' in booking_labels_set else '-'
    hydra_value = row_list[headers.index('hydra%')] if 'Hydra' in booking_labels_set else '-'
    coaching_value = row_list[headers.index('coaching%')] if 'Coaching' in booking_labels_set else '-'

    final_values = [
        s21_value,
        scholar_value,
        working_professional_value,
        hydra_value,
        coaching_value,
        status_value,
    ]

    # Remove 'status' from its original position so it lands in the last column
    base_values = [val for idx, val in enumerate(row_list) if idx != status_index]

    location_parts = [part.strip() for part in base_values[location_name_index].split(',') if part.strip()]
    if not location_parts:
        location_parts = ['']

    for location_value in location_parts:
        expanded_row = list(base_values)
        expanded_row[location_name_index] = location_value
        expanded_row.extend(final_values)
        processed_rows.append(tuple(serialize_value(v) for v in expanded_row))

rows = processed_rows
headers = [h for idx, h in enumerate(headers) if idx != status_index]
headers.extend(['S21', 'Scholar', 'Working Professional', 'Hydra', 'Coaching', 'status'])

# ===== CONNECT TO GOOGLE SHEET =====
scopes = ["https://www.googleapis.com/auth/spreadsheets",
          "https://www.googleapis.com/auth/drive"]
creds = Credentials.from_service_account_file(KEY_FILE, scopes=scopes)
client = gspread.authorize(creds)
sheet = client.open_by_key(SHEET_ID).worksheet(TAB_NAME_A)  # SCC_RealTime_JOB

# ===== WRITE TO SHEET =====
sheet.clear()
sheet.append_row(headers)
sheet.append_rows(rows)

header_count = len(headers)
row_count = len(rows)

print(
    f"Done! Data written to Google Sheet!\n"
    f"Headers Count: {header_count}\n"
    f"Rows Count: {row_count}"
)