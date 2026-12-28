"""Prints the last scan for a quality check before it goes on the dashboard."""
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
DASH = Path(__file__).resolve().parent / "report" / "dashboard"
rows = json.loads((DASH / "monster-prices.json").read_text(encoding="utf-8"))
used = [r for r in rows if r["used"]]


def show(r):
    print(f"  {r['per_can']} per can | {r['store']} | {r['product']} | {r['flavor']} | price {r['price']}"
          f" | usual {r['usual_price']} | {r['valid'] or r['updated']} | {r['details']}")


print("SCAN", json.loads((DASH / "monster-scan.json").read_text(encoding="utf-8"))[0])
print(f"{len(rows)} prices, {len(used)} used")
print("\nDEALS")
for r in sorted((r for r in used if r["deal"]), key=lambda r: r["per_can"] or 9999):
    show(r)
priced = sorted((r for r in used if r["per_can"]), key=lambda r: r["per_can"])
print("\nCHEAPEST, ANY FLAVOR")
for r in priced[:10]:
    show(r)
for flavor in ("Ultra White", "Ultra Ruby Red"):
    print(f"\nCHEAPEST {flavor.upper()}")
    for r in [r for r in priced if r["flavor"] == flavor][:5]:
        show(r)
