import random
import time
from datetime import timedelta

from sqlalchemy import func, insert, select

from app.core import engine, utcnow
from app.models import Customer, CustomerConsent, CustomerTag

FIRST_NAMES = ["Aarav", "Diya", "Rohan", "Priya", "Kabir", "Meera"]
LAST_NAMES = ["Sharma", "Patel", "Nair", "Reddy", "Das", "Mehta"]
COUNTRIES = ["IN", "US", "UK", "DE", "SG"]
STATUSES = ["active", "active", "active", "inactive", "bounced"]
TAGS = ["vip", "newsletter", "churn_risk", "enterprise"]


def seed(total: int = 100_000, batch_size: int = 5_000) -> None:
    rng = random.Random(42)
    base_time = utcnow() - timedelta(days=365)
    start_time = time.perf_counter()

    with engine.begin() as conn:
        existing = conn.scalar(select(func.count(Customer.id))) or 0
        if existing >= total:
            print(f"Already seeded ({existing:,} customers).")
            return

        conn.exec_driver_sql("PRAGMA synchronous=OFF;")

        # Insert customers in batches of 5,000
        for offset in range(existing, total, batch_size):
            rows = []
            for i in range(offset, min(offset + batch_size, total)):
                ts = base_time + timedelta(seconds=i * 300)
                rows.append(
                    {
                        "email": f"customer{i:06d}@example.com",
                        "first_name": rng.choice(FIRST_NAMES),
                        "last_name": rng.choice(LAST_NAMES),
                        "phone": f"+9198{i:08d}",
                        "status": rng.choice(STATUSES),
                        "country": rng.choice(COUNTRIES),
                        "custom_attributes": {"plan": rng.choice(["free", "pro"])},
                        "created_at": ts,
                        "updated_at": ts,
                        "deleted_at": None,
                    }
                )
            conn.execute(insert(Customer), rows)

        # Insert consents and sample tags
        all_ids = [row[0] for row in conn.execute(select(Customer.id).order_by(Customer.id))]
        for offset in range(existing, len(all_ids), batch_size):
            chunk = all_ids[offset : offset + batch_size]
            consent_rows = [
                {
                    "customer_id": cid,
                    "channel": "email",
                    "status": "opted_in" if cid % 5 != 0 else "opted_out",
                    "source": "seed",
                    "updated_at": base_time,
                }
                for cid in chunk
            ]
            tag_rows = [
                {"customer_id": cid, "tag": TAGS[cid % len(TAGS)]}
                for cid in chunk
                if cid % 2 == 0
            ]
            conn.execute(insert(CustomerConsent), consent_rows)
            if tag_rows:
                conn.execute(insert(CustomerTag), tag_rows)

        conn.exec_driver_sql("ANALYZE;")

    print(f"Seeded {total:,} customers in {time.perf_counter() - start_time:.2f}s")


if __name__ == "__main__":
    seed()