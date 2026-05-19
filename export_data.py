"""
export_data.py — Standalone export script
Reads all admin_data/*.db files and exports numbers to txt files.
Run: python3 export_data.py
Does NOT touch bot.py or any existing files.
"""

import os
import sqlite3
from datetime import datetime

# ── Config (must match bot.py) ─────────────────────────────
DATA_FOLDER   = "admin_data"
EXPORT_FOLDER = "exports"
ADMINS_DB     = "admins.db"
# ───────────────────────────────────────────────────────────


def get_admin_name(user_id: int) -> str:
    """Try to get a friendly label for the admin from admins.db."""
    try:
        conn = sqlite3.connect(ADMINS_DB)
        cur  = conn.cursor()
        cur.execute("SELECT added_at FROM admins WHERE user_id = ?", (user_id,))
        row = cur.fetchone()
        conn.close()
        if row:
            return f"admin_{user_id} (since {row[0]})"
    except Exception:
        pass
    return f"admin_{user_id}"


def export_mode(db_path: str, user_id: int, mode: str) -> dict:
    """Export numbers from one admin's mode-specific DB to a txt file."""
    if not os.path.exists(db_path):
        return {"user_id": user_id, "mode": mode, "status": "missing", "count": 0}

    try:
        conn = sqlite3.connect(db_path)
        cur  = conn.cursor()
        cur.execute("SELECT number, added_at FROM numbers ORDER BY number ASC")
        rows = cur.fetchall()
        conn.close()
    except Exception as e:
        return {"user_id": user_id, "mode": mode, "status": "error", "error": str(e), "count": 0}

    if not rows:
        return {"user_id": user_id, "mode": mode, "status": "empty", "count": 0}

    os.makedirs(EXPORT_FOLDER, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_file  = os.path.join(EXPORT_FOLDER, f"export_{user_id}_{mode}_{timestamp}.txt")

    with open(out_file, "w") as f:
        f.write(f"# Export for user {user_id} — Mode: {mode.upper()}\n")
        f.write(f"# Date: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"# Total: {len(rows)}\n")
        f.write("#" + "─" * 30 + "\n")
        for number, added_at in rows:
            f.write(f"{number}\n")

    return {"user_id": user_id, "mode": mode, "status": "ok", "count": len(rows), "file": out_file}


def export_admin(user_id: int) -> int:
    """Export both SBI and UGB data for one admin. Returns total numbers exported."""
    # SBI → data_{user_id}.db
    sbi_path = os.path.join(DATA_FOLDER, f"data_{user_id}.db")
    # UGB → {user_id}_ugb.db
    ugb_path = os.path.join(DATA_FOLDER, f"{user_id}_ugb.db")

    label = get_admin_name(user_id)
    print(f"  👤 {label}")

    total = 0

    for mode, db_path in [("sbi", sbi_path), ("ugb", ugb_path)]:
        result = export_mode(db_path, user_id, mode)

        if result["status"] == "ok":
            print(f"     ✅ {mode.upper()} : {result['count']} numbers  →  {result['file']}")
            total += result["count"]
        elif result["status"] == "empty":
            print(f"     ⚠️  {mode.upper()} : no numbers saved, skipped")
        elif result["status"] == "missing":
            print(f"     —  {mode.upper()} : no database file found, skipped")
        else:
            print(f"     ❌ {mode.upper()} : error — {result.get('error', 'unknown')}")

    return total


def export_all():
    """Export all admins found in admin_data/ folder."""
    if not os.path.isdir(DATA_FOLDER):
        print(f"[ERROR] Folder '{DATA_FOLDER}' not found. Run this script from the bots/ directory.")
        return

    # Collect unique user IDs from all DB files in admin_data/
    user_ids = set()
    for f in os.listdir(DATA_FOLDER):
        if not f.endswith(".db"):
            continue
        # data_{user_id}.db  or  {user_id}_ugb.db  or  {user_id}_sbi.db
        name = f.replace(".db", "")
        if name.startswith("data_"):
            try:
                user_ids.add(int(name.replace("data_", "")))
            except ValueError:
                pass
        elif name.endswith("_ugb"):
            try:
                user_ids.add(int(name.replace("_ugb", "")))
            except ValueError:
                pass
        elif name.endswith("_sbi"):
            try:
                user_ids.add(int(name.replace("_sbi", "")))
            except ValueError:
                pass

    if not user_ids:
        print("[INFO] No admin database files found in admin_data/")
        return

    print(f"\n{'─' * 50}")
    print(f"  Export started — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  Found {len(user_ids)} admin(s)")
    print(f"{'─' * 50}\n")

    total_numbers = 0

    for user_id in sorted(user_ids):
        total_numbers += export_admin(user_id)
        print()

    print(f"{'─' * 50}")
    print(f"  Done. Total numbers exported: {total_numbers}")
    print(f"  Output folder: {os.path.abspath(EXPORT_FOLDER)}")
    print(f"{'─' * 50}\n")


def export_single(user_id: int):
    """Export a single admin by user ID (both SBI and UGB)."""
    print(f"\n{'─' * 50}")
    print(f"  Exporting user {user_id}...")
    print(f"{'─' * 50}\n")

    total = export_admin(user_id)

    print(f"\n  Total numbers exported: {total}")
    print()


# ── Entry point ────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    if len(sys.argv) == 2:
        # python3 export_data.py <user_id>  → export single admin
        try:
            uid = int(sys.argv[1])
            export_single(uid)
        except ValueError:
            print(f"[ERROR] Invalid user ID: {sys.argv[1]}")
    else:
        # python3 export_data.py  → export all admins
        export_all()
