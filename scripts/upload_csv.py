"""Send a CSV to the running API.  Usage: python scripts/upload_csv.py sample_data/sample_export.csv"""
import sys

import httpx

API = "http://127.0.0.1:8000"

if len(sys.argv) != 2:
    sys.exit("Usage: python scripts/upload_csv.py <file.csv>")

path = sys.argv[1]
with open(path, "rb") as f:
    r = httpx.post(f"{API}/batches", files={"file": (path.split("/")[-1], f, "text/csv")}, timeout=60)

print(r.status_code)
print(r.json())
