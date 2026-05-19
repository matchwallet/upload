"""
manage_data.py — Interactive CLI to view and edit admin number databases.
Run: python3 manage_data.py
Does NOT touch bot.py or any existing files.
"""

import os
import sqlite3
from datetime import datetime

# ── Config (must match bot.py) ─────────────────────────────
DATA_FOLDER = "admin_data"
ADMINS_DB   = "admins.db"
# ───────────────────────────────────────────────────────────


# ── DB helpers ─────────────────────────────────────────────

def get_db_path(user_id):
    return os.path.join(DATA_FOLDER, f"data_{user_id}.db")


def open_db(user_id):
    path = get_db_path(user_id)
    if not os.path.exists(path):
        return None, None
    conn = sqlite3.connect(path)
    cur  = conn.cursor()
    return conn, cur


def list_all_admins():
    """Return list of (user_id, added_at) from admins.db."""
    if not os.path.exists(ADMINS_DB):
        return []
    conn = sqlite3.connect(ADMINS_DB)
    cur  = conn.cursor()
    cur.execute("SELECT user_id, added_at FROM admins ORDER BY added_at ASC")
    rows = cur.fetchall()
    conn.close()
    return rows


def get_numbers(user_id):
    conn, cur = open_db(user_id)
    if not conn:
        return []
    cur.execute("SELECT number, added_at FROM numbers ORDER BY number ASC")
    rows = cur.fetchall()
    conn.close()
    return rows


def add_number(user_id, number):
    conn, cur = open_db(user_id)
    if not conn:
        return "no_db"
    cur.execute("SELECT 1 FROM numbers WHERE number = ?", (number,))
    if cur.fetchone():
        conn.close()
        return "duplicate"
    cur.execute(
        "INSERT INTO numbers (number, added_at) VALUES (?, ?)",
        (number, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    )
    conn.commit()
    conn.close()
    return "ok"


def delete_number(user_id, number):
    conn, cur = open_db(user_id)
    if not conn:
        return "no_db"
    cur.execute("DELETE FROM numbers WHERE number = ?", (number,))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return "ok" if deleted else "not_found"


def delete_all_numbers(user_id):
    conn, cur = open_db(user_id)
    if not conn:
        return 0
    cur.execute("SELECT COUNT(*) FROM numbers")
    count = cur.fetchone()[0]
    cur.execute("DELETE FROM numbers")
    conn.commit()
    conn.close()
    return count


def bulk_add(user_id, numbers: list):
    conn, cur = open_db(user_id)
    if not conn:
        return 0, 0
    added = 0
    skipped = 0
    for number in numbers:
        cur.execute("SELECT 1 FROM numbers WHERE number = ?", (number,))
        if cur.fetchone():
            skipped += 1
        else:
            cur.execute(
                "INSERT INTO numbers (number, added_at) VALUES (?, ?)",
                (number, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            )
            added += 1
    conn.commit()
    conn.close()
    return added, skipped


def bulk_delete(user_id, numbers: list):
    conn, cur = open_db(user_id)
    if not conn:
        return 0, 0
    deleted = 0
    not_found = 0
    for number in numbers:
        cur.execute("DELETE FROM numbers WHERE number = ?", (number,))
        if cur.rowcount > 0:
            deleted += 1
        else:
            not_found += 1
    conn.commit()
    conn.close()
    return deleted, not_found


# ── Display helpers ────────────────────────────────────────

def sep():
    print("─" * 50)


def show_admins():
    admins = list_all_admins()
    if not admins:
        print("  No admins found in admins.db")
        return []
    sep()
    print(f"  {'#':<4} {'User ID':<15} {'Added At':<22} {'Numbers'}")
    sep()
    for i, (uid, added_at) in enumerate(admins, 1):
        db_path = get_db_path(uid)
        count = 0
        if os.path.exists(db_path):
            conn = sqlite3.connect(db_path)
            cur  = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM numbers")
            count = cur.fetchone()[0]
            conn.close()
        print(f"  {i:<4} {uid:<15} {added_at:<22} {count}")
    sep()
    return admins


def show_numbers(user_id):
    rows = get_numbers(user_id)
    if not rows:
        print(f"  No numbers found for user {user_id}")
        return
    sep()
    print(f"  Numbers for user {user_id}  (total: {len(rows)})")
    sep()
    for i, (number, added_at) in enumerate(rows, 1):
        print(f"  {i:<5} {number}    (added: {added_at})")
    sep()


# ── Menus ──────────────────────────────────────────────────

def admin_menu(user_id):
    while True:
        print(f"\n  Admin: {user_id}")
        rows = get_numbers(user_id)
        print(f"  Total numbers: {len(rows)}")
        sep()
        print("  1. View all numbers")
        print("  2. Add a number")
        print("  3. Delete a number")
        print("  4. Bulk add (paste multiple numbers)")
        print("  5. Bulk delete (paste multiple numbers)")
        print("  6. Delete ALL numbers")
        print("  0. Back")
        sep()

        choice = input("  Choose: ").strip()

        if choice == "1":
            show_numbers(user_id)

        elif choice == "2":
            number = input("  Enter 4-digit number to add: ").strip()
            if not (number.isdigit() and len(number) == 4):
                print("  ❌ Invalid — must be exactly 4 digits.")
                continue
            result = add_number(user_id, number)
            if result == "ok":
                print(f"  ✅ Added: {number}")
            elif result == "duplicate":
                print(f"  ⚠️  Already exists: {number}")
            else:
                print(f"  ❌ DB not found for user {user_id}")

        elif choice == "3":
            number = input("  Enter 4-digit number to delete: ").strip()
            result = delete_number(user_id, number)
            if result == "ok":
                print(f"  ✅ Deleted: {number}")
            elif result == "not_found":
                print(f"  ⚠️  Not found: {number}")
            else:
                print(f"  ❌ DB not found for user {user_id}")

        elif choice == "4":
            print("  Paste numbers (one per line). Enter blank line when done:")
            lines = []
            while True:
                line = input().strip()
                if not line:
                    break
                lines.append(line)
            valid   = [n for n in lines if n.isdigit() and len(n) == 4]
            invalid = [n for n in lines if not (n.isdigit() and len(n) == 4)]
            if invalid:
                print(f"  ⚠️  Skipping {len(invalid)} invalid entries: {', '.join(invalid)}")
            if valid:
                added, skipped = bulk_add(user_id, valid)
                print(f"  ✅ Added: {added}  |  Duplicates skipped: {skipped}")
            else:
                print("  Nothing to add.")

        elif choice == "5":
            print("  Paste numbers to delete (one per line). Enter blank line when done:")
            lines = []
            while True:
                line = input().strip()
                if not line:
                    break
                lines.append(line)
            valid = [n for n in lines if n.strip()]
            if valid:
                deleted, not_found = bulk_delete(user_id, valid)
                print(f"  ✅ Deleted: {deleted}  |  Not found: {not_found}")
            else:
                print("  Nothing to delete.")

        elif choice == "6":
            confirm = input(f"  ⚠️  Delete ALL numbers for user {user_id}? Type YES to confirm: ").strip()
            if confirm == "YES":
                count = delete_all_numbers(user_id)
                print(f"  ✅ Deleted {count} numbers.")
            else:
                print("  Cancelled.")

        elif choice == "0":
            break

        else:
            print("  Invalid choice.")


def main_menu():
    print("\n" + "═" * 50)
    print("  Data Manager — Admin Number Databases")
    print("═" * 50)

    while True:
        admins = show_admins()
        if not admins:
            print("  No admins found. Exiting.")
            break

        print("\n  Enter admin number (1, 2, ...) to manage")
        print("  Or enter a User ID directly")
        print("  0 to exit")
        sep()

        choice = input("  Choose: ").strip()

        if choice == "0":
            print("  Bye.")
            break

        # Try as index first
        try:
            idx = int(choice)
            if 1 <= idx <= len(admins):
                user_id = admins[idx - 1][0]
                admin_menu(user_id)
                continue
        except ValueError:
            pass

        # Try as direct user ID
        try:
            user_id = int(choice)
            db_path = get_db_path(user_id)
            if not os.path.exists(db_path):
                print(f"  ❌ No database found for user {user_id}")
            else:
                admin_menu(user_id)
        except ValueError:
            print("  Invalid input.")


if __name__ == "__main__":
    if not os.path.isdir(DATA_FOLDER):
        print(f"[ERROR] Folder '{DATA_FOLDER}' not found.")
        print("  Run this script from the bots/ directory.")
    else:
        main_menu()
