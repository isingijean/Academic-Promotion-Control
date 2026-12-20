import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from werkzeug.security import generate_password_hash

load_dotenv()
engine = create_engine(os.environ["DEPLOY_DB_URL"], pool_pre_ping=True)

password = os.getenv("DEMO_PASSWORD", "ChangeMe123!")

with engine.begin() as conn:
    conn.execute(text("INSERT IGNORE INTO departments (name,code) VALUES ('Computer Science','CS'),('Information Technology','IT')"))
    cs = conn.execute(text("SELECT id FROM departments WHERE code='CS'")).scalar_one()
    role_users = [
        ("admin_demo", "ADMIN", None),
        ("registrar_demo", "REGISTRAR", None),
        ("hod_demo", "HOD", cs),
        ("lecturer_demo", "LECTURER", cs),
        ("student_demo", "STUDENT", cs),
    ]
    ids = {}
    for username, role, department_id in role_users:
        conn.execute(text("""
            INSERT IGNORE INTO users (username,password_hash,role,department_id,active)
            VALUES (:u,:p,:r,:d,TRUE)
        """), {"u": username, "p": generate_password_hash(password), "r": role, "d": department_id})
        ids[role] = conn.execute(text("SELECT id FROM users WHERE username=:u"), {"u": username}).scalar_one()
    student_user = ids["STUDENT"]
    conn.execute(text("""
        INSERT IGNORE INTO students
          (user_id,student_id,department_id,level,academic_year,semester_1_avg,semester_2_avg,attendance,previous_repeats)
        VALUES (:uid,'26RP00001',:dept,2,'2025/2026',72,76,92,0)
    """), {"uid": student_user, "dept": cs})
    student_id = conn.execute(
        text("SELECT id FROM students WHERE student_id='26RP00001'")
    ).scalar_one()
    conn.execute(text("""
        UPDATE students
        SET user_id=:uid, department_id=:dept, level=2,
            academic_year='2025/2026', semester_1_avg=72,
            semester_2_avg=76, attendance=92, previous_repeats=0
        WHERE id=:student
    """), {"uid": student_user, "dept": cs, "student": student_id})
    conn.execute(text("""
        INSERT IGNORE INTO modules
          (code,title,credits,level,academic_year,department_id,lecturer_id,hod_id,compulsory)
        VALUES ('001','Introduction to Computing',120,2,'2025/2026',:dept,:lecturer,:hod,TRUE)
    """), {
        "dept": cs,
        "lecturer": ids["LECTURER"],
        "hod": ids["HOD"],
    })
    module_id = conn.execute(
        text("SELECT id FROM modules WHERE code='001' AND academic_year='2025/2026'")
    ).scalar_one()
    conn.execute(text("""
        UPDATE modules
        SET code='001', title='Introduction to Computing', credits=120,
            level=2, academic_year='2025/2026',
            department_id=:dept, lecturer_id=:lecturer, hod_id=:hod, compulsory=TRUE
        WHERE id=:module
    """), {
        "dept": cs,
        "lecturer": ids["LECTURER"],
        "hod": ids["HOD"],
        "module": module_id,
    })
    conn.execute(text("""
        INSERT IGNORE INTO enrollments (student_id,module_id)
        VALUES (:student,:module)
    """), {"student": student_id, "module": module_id})
print("Demo roles created. Change DEMO_PASSWORD before use.")
