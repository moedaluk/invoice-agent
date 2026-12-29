"""All business rules in one place, so a finance person can read and change them."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DB_PATH = ROOT / "runs.db"

# PO amounts are PRE-TAX. Invoices are compared on subtotal (before GST).
AUTO_APPROVE_TOLERANCE = 0.02    # up to 2% over remaining PO balance -> approve with note
HOLD_TOLERANCE = 0.10            # 2%..10% over -> hold for human review; >10% -> reject
MIN_FIELD_CONFIDENCE = 0.80      # below this, a key field is "not trusted" -> hold
DUPLICATE_WINDOW_DAYS = 30       # same vendor + same total within N days -> suspected duplicate
MATH_TOLERANCE = 1.0             # rupees allowed for rounding when checking sums
REQUIRED_FIELDS = ["vendor_name", "invoice_number", "invoice_date", "total"]
