# Student Promotion Decision-Support System

This project contains the LO2 training pipeline and a Flask/MySQL five-role operational system. The model is advisory; it never publishes an official academic decision by itself.

## 1. Database setup

1. Start MySQL 8+.
2. Import `student_promotion_LO2_mysql_localhost.sql` into the training database `student_promotion_lo2_lab`.
3. Create the deployment database:
   ```sql
   CREATE DATABASE student_promotion_deployment;
   ```
4. Copy `.env.example` to `.env` and replace placeholders. Never commit `.env`.
5. Run:
   ```powershell
   venv\Scripts\python.exe init_db.py
   venv\Scripts\python.exe seed_demo.py
   ```

The supplied training database and the deployment database are separate. The application uses `DEPLOY_DB_URL`; the notebook uses `DB_URL`.

## 2. VS Code and notebook

1. Open this folder in VS Code.
2. Select `venv\Scripts\python.exe` as the Jupyter kernel.
3. Execute `training.ipynb` top to bottom.
4. Run `clean_step1.py` after importing the supplied SQL to create clean/quarantine derived tables.

## 3. Run the web application

```powershell
venv\Scripts\python.exe app.py
```

Open `http://127.0.0.1:5000`. Demo credentials are names shown by `seed_demo.py` and the password in `DEMO_PASSWORD`.

The `/health` endpoint verifies database and model startup information.

The demo password is `ChangeMe123!` unless `DEMO_PASSWORD` was explicitly set before seeding.

## 4. End-to-end verification

1. HOD creates a module and assigns it to the lecturer.
2. Student logs in and registers for an eligible module.
3. Lecturer enters CAT and SA, saves a draft, then submits.
4. HOD forwards or returns the result.
5. Registrar or Administrator runs a single or batch prediction. Batch incomplete results are skipped with a reason.
6. Registrar confirms with verification evidence.
7. Administrator approves and publishes with a regulation justification.
8. Student signs in and sees only the published result.

Attempt another role’s route or one of the next unauthorized operations; RBAC rejects it with HTTP 403.

## 5. Security and governance

- Werkzeug password hashing
- Flask signed, HTTP-only, SameSite session cookies
- CSRF tokens on POST requests
- Server-side RBAC and ownership checks
- Parameterized SQL and deployment-database-only live operations
- Audit log records for login and major actions
- 30-minute session lifetime
- Live academic marks are never imputed
- Mark or registration changes mark previous predictions stale

## 6. Submission evidence

Run the automated role and workflow checks:

```powershell
venv\Scripts\python.exe -m pytest -q tests/test_features.py tests/test_login_dashboards.py tests/test_end_to_end_workflow.py
```

Capture screenshots of all five role dashboards, HOD and lecturer state transitions, prediction success/failure, authorization rejection, and audit entries. Keep evaluation output and plots visible in the executed notebook.
