CREATE TABLE IF NOT EXISTS users (
  id INT AUTO_INCREMENT PRIMARY KEY,
  username VARCHAR(80) NOT NULL UNIQUE,
  password_hash VARCHAR(255) NOT NULL,
  role VARCHAR(32) NOT NULL,
  department_id INT NULL,
  active BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS departments (
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(120) NOT NULL UNIQUE,
  code VARCHAR(20) NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS students (
  id INT AUTO_INCREMENT PRIMARY KEY,
  user_id INT NOT NULL UNIQUE,
  student_id VARCHAR(30) NOT NULL UNIQUE,
  department_id INT NOT NULL,
  level INT NOT NULL,
  academic_year VARCHAR(20) NOT NULL,
  semester_1_avg DECIMAL(5,2) NULL,
  semester_2_avg DECIMAL(5,2) NULL,
  attendance DECIMAL(5,2) NULL,
  previous_repeats INT NOT NULL DEFAULT 0,
  FOREIGN KEY (user_id) REFERENCES users(id),
  FOREIGN KEY (department_id) REFERENCES departments(id)
);

CREATE TABLE IF NOT EXISTS modules (
  id INT AUTO_INCREMENT PRIMARY KEY,
  code VARCHAR(30) NOT NULL,
  title VARCHAR(120) NOT NULL,
  credits INT NOT NULL,
  level INT NOT NULL,
  academic_year VARCHAR(20) NOT NULL,
  department_id INT NOT NULL,
  lecturer_id INT NULL,
  hod_id INT NULL,
  compulsory BOOLEAN NOT NULL DEFAULT TRUE,
  UNIQUE KEY uq_module_term (code, academic_year),
  CHECK (credits >= 0),
  FOREIGN KEY (department_id) REFERENCES departments(id),
  FOREIGN KEY (lecturer_id) REFERENCES users(id),
  FOREIGN KEY (hod_id) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS enrollments (
  id INT AUTO_INCREMENT PRIMARY KEY,
  student_id INT NOT NULL,
  module_id INT NOT NULL,
  enrolled_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_student_module (student_id, module_id),
  FOREIGN KEY (student_id) REFERENCES students(id),
  FOREIGN KEY (module_id) REFERENCES modules(id)
);

CREATE TABLE IF NOT EXISTS results (
  id INT AUTO_INCREMENT PRIMARY KEY,
  enrollment_id INT NOT NULL,
  cat DECIMAL(5,2) NULL,
  exam DECIMAL(5,2) NULL,
  attendance DECIMAL(5,2) NULL,
  final_score DECIMAL(5,2) NULL,
  status VARCHAR(30) NOT NULL DEFAULT 'DRAFT',
  submitted_by INT NULL,
  submitted_at TIMESTAMP NULL,
  verified_by INT NULL,
  forwarded_at TIMESTAMP NULL,
  hod_forwarded_at TIMESTAMP NULL,
  registrar_forwarded_at TIMESTAMP NULL,
  forwarded_by_role VARCHAR(20) NULL,
  returned_reason VARCHAR(500) NULL,
  returned_to VARCHAR(20) NULL,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  CHECK (cat IS NULL OR (cat >= 0 AND cat <= 40)),
  CHECK (exam IS NULL OR (exam >= 0 AND exam <= 60)),
  CHECK (attendance IS NULL OR (attendance >= 0 AND attendance <= 100)),
  CHECK (final_score IS NULL OR (final_score >= 0 AND final_score <= 100)),
  UNIQUE KEY uq_result_enrollment (enrollment_id),
  FOREIGN KEY (enrollment_id) REFERENCES enrollments(id),
  FOREIGN KEY (submitted_by) REFERENCES users(id),
  FOREIGN KEY (verified_by) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS mark_changes (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  enrollment_id INT NOT NULL,
  changed_by INT NOT NULL,
  old_cat DECIMAL(5,2) NULL,
  old_exam DECIMAL(5,2) NULL,
  old_attendance DECIMAL(5,2) NULL,
  old_attendance DECIMAL(5,2) NULL,
  old_final_score DECIMAL(5,2) NULL,
  old_status VARCHAR(20) NULL,
  new_cat DECIMAL(5,2) NULL,
  new_exam DECIMAL(5,2) NULL,
  new_attendance DECIMAL(5,2) NULL,
  new_attendance DECIMAL(5,2) NULL,
  new_final_score DECIMAL(5,2) NULL,
  new_status VARCHAR(20) NOT NULL,
  reason VARCHAR(500) NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (enrollment_id) REFERENCES enrollments(id),
  FOREIGN KEY (changed_by) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS predictions (
  id INT AUTO_INCREMENT PRIMARY KEY,
  student_id INT NOT NULL,
  model_version VARCHAR(100) NOT NULL,
  input_hash CHAR(64) NOT NULL,
  input_snapshot JSON NOT NULL,
  scores JSON NOT NULL,
  outcome VARCHAR(20) NOT NULL,
  -- status lifecycle: PENDING → CONFIRMED (Registrar) → PUBLISHED (Admin) or RETURNED/STALE
  status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
  run_by INT NOT NULL,
  run_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  confirmed_by INT NULL,
  confirmed_at TIMESTAMP NULL,
  reviewer_note VARCHAR(500) NULL,
  approved_by INT NULL,
  approved_at TIMESTAMP NULL,
  publication_status VARCHAR(20) NOT NULL DEFAULT 'NOT_PUBLISHED',
  justification VARCHAR(500) NULL,
  -- registrar_prediction_id: links this prediction to the Registrar's confirmed prediction
  registrar_prediction_id INT NULL,
  -- admin_prediction_id: Admin's own independent prediction run for comparison
  admin_prediction_id INT NULL,
  FOREIGN KEY (student_id) REFERENCES students(id),
  FOREIGN KEY (run_by) REFERENCES users(id),
  FOREIGN KEY (confirmed_by) REFERENCES users(id),
  FOREIGN KEY (approved_by) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS audit_logs (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  user_id INT NULL,
  action VARCHAR(100) NOT NULL,
  entity VARCHAR(100) NULL,
  entity_id INT NULL,
  detail JSON NULL,
  ip_address VARCHAR(45) NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (user_id) REFERENCES users(id)
);
