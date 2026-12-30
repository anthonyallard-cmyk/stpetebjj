"""Idempotent DB update script for Sean's Instructor & Coach title updates.

Updates:
- Coach Danny Watson (rank, subtitle/role, lineage, bio)
- Coach Brian Travis (name, rank, subtitle/role, bio)
- Coach Neldo "JR" Angeles (rank, subtitle/role, bio)
- Replaces "Professor" with "Coach" for Sean, Brian, Jerry, and Rodrigo across
  instructors & lineage_entries, while leaving Professor Eduardo de Lima unchanged.
"""

import re
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "stpetebjj.db"


def replace_academy_professor_with_coach(text: str) -> str:
    if not text:
        return text
    # Replace Professor -> Coach for academy instructors, preserving Professor Eduardo
    for target in (
        "Sean Lynch",
        "Brian Travis",
        "Prentice Gerald",
        "Jerry",
        "Rodrigo",
    ):
        text = re.sub(rf"\bProfessor(\s+{re.escape(target)})", r"Coach\1", text)
    return text


def run(db_path: Path = DB_PATH) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    # 1. Coach Danny Watson
    cur.execute(
        """
        UPDATE instructors
        SET name = ?, rank = ?, role = ?, lineage = ?, bio = ?
        WHERE slug = 'danny-watson'
        """,
        (
            "Coach Danny Watson",
            "BJJ Black Belt & Certified Strength Coach",
            "Gi & No-Gi Instructor • BJJ Black Belt • Certified Strength Coach",
            "Trained under Matt Serra and Coach Sean Lynch",
            "<p>Danny began training Brazilian Jiu-Jitsu in 2007 under UFC champion Matt Serra. After moving to Florida in 2016, he joined St. Pete BJJ. Danny enjoys both gi and no-gi training and brings additional expertise as a certified strength coach and holder of several state powerlifting records.</p>",
        ),
    )

    # 2. Coach Brian Travis
    cur.execute(
        """
        UPDATE instructors
        SET name = ?, rank = ?, role = ?, bio = ?
        WHERE slug = 'brian-travis'
        """,
        (
            "Coach Brian Travis",
            "2nd Degree BJJ Black Belt • 2x NCAA Wrestling Qualifier",
            "Gi & No-Gi Instructor • 2nd Degree BJJ Black Belt • 2x NCAA Wrestling Qualifier",
            "<p>Brian is a second-degree black belt under AJ Agazarm and has trained in jiu-jitsu since the age of seven. He wrestled through college, placing multiple times at the Florida state championships and twice qualifying for the NCAA Division III national championships. After college, he competed extensively in jiu-jitsu, including the major IBJJF championships. Today, Brian trains for fitness, personal development and the camaraderie of the academy.</p>",
        ),
    )

    # 3. Coach Neldo “JR” Angeles
    cur.execute(
        """
        UPDATE instructors
        SET name = ?, rank = ?, role = ?, bio = ?
        WHERE slug = 'neldo-jr-angeles'
        """,
        (
            'Coach Neldo "JR" Angeles',
            "3rd Degree Judo Black Belt • BJJ Black Belt",
            "Judo & Takedowns Instructor • 3rd Degree Judo Black Belt • BJJ Black Belt",
            "<p>JR leads our judo and takedowns program. He began training judo in 2005 and won the 2008 Novice National Judo Championship. He is a certified national-level judo coach and referee. JR began training Brazilian Jiu-Jitsu in 2017 and now holds black belts in both disciplines.</p>",
        ),
    )

    # 4. Sweep all instructors: Professor -> Coach for Sean, Brian, Jerry, Rodrigo (preserve Professor Eduardo)
    rows = cur.execute("SELECT id, slug, name, role, rank, lineage, bio FROM instructors").fetchall()
    for r in rows:
        new_name = replace_academy_professor_with_coach(r["name"] or "")
        new_role = replace_academy_professor_with_coach(r["role"] or "")
        new_rank = replace_academy_professor_with_coach(r["rank"] or "")
        new_lineage = replace_academy_professor_with_coach(r["lineage"] or "")
        new_bio = replace_academy_professor_with_coach(r["bio"] or "")
        cur.execute(
            """
            UPDATE instructors
            SET name = ?, role = ?, rank = ?, lineage = ?, bio = ?
            WHERE id = ?
            """,
            (new_name, new_role, new_rank, new_lineage, new_bio, r["id"]),
        )

    # 5. Sweep lineage_entries: Professor Sean -> Coach Sean (preserve Professor Eduardo)
    lrows = cur.execute("SELECT id, name, bio FROM lineage_entries").fetchall()
    for lr in lrows:
        new_name = replace_academy_professor_with_coach(lr["name"] or "")
        new_bio = replace_academy_professor_with_coach(lr["bio"] or "")
        cur.execute(
            "UPDATE lineage_entries SET name = ?, bio = ? WHERE id = ?",
            (new_name, new_bio, lr["id"]),
        )

    conn.commit()

    # Print verification summary
    print("=== UPDATED INSTRUCTORS ===")
    for r in cur.execute("SELECT slug, name, rank, role, lineage FROM instructors ORDER BY sort_order"):
        print(f"  {r['slug']}: {r['name']} | {r['rank']} | {r['role']}")
    print("=== UPDATED LINEAGE ===")
    for lr in cur.execute("SELECT id, name FROM lineage_entries ORDER BY sort_order, id"):
        print(f"  [{lr['id']}] {lr['name']}")
    conn.close()


if __name__ == "__main__":
    run()
