-- U1 shared data constraints and runtime privileges.
-- The migration/seed owner is separate from the pre-provisioned
-- grade_management_u1_app role. The runtime adapter uses a trusted
-- search path resolving these tables in public.
BEGIN;
SET LOCAL search_path TO public;

CREATE TABLE account (
    account_id text COLLATE "C" PRIMARY KEY CHECK (account_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    login_name text COLLATE "C" NOT NULL UNIQUE CHECK (char_length(login_name) BETWEEN 1 AND 64),
    password_hash text NOT NULL CHECK (password_hash <> ''),
    role text COLLATE "C" NOT NULL CHECK (role IN ('STUDENT', 'PARENT', 'TEACHER', 'OPERATOR')),
    active boolean NOT NULL
);

CREATE TABLE student (
    student_id text COLLATE "C" PRIMARY KEY CHECK (student_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    display_name text NOT NULL CHECK (char_length(display_name) BETWEEN 1 AND 100),
    account_id text COLLATE "C" NOT NULL UNIQUE REFERENCES account (account_id) ON DELETE RESTRICT
);

CREATE TABLE guardianlink (
    parent_account_id text COLLATE "C" NOT NULL REFERENCES account (account_id) ON DELETE RESTRICT,
    student_id text COLLATE "C" NOT NULL REFERENCES student (student_id) ON DELETE RESTRICT,
    PRIMARY KEY (parent_account_id, student_id)
);

CREATE TABLE exam (
    exam_id text COLLATE "C" PRIMARY KEY CHECK (exam_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    exam_date date NOT NULL,
    label text NOT NULL CHECK (char_length(label) BETWEEN 1 AND 100)
);

CREATE TABLE grade (
    student_id text COLLATE "C" NOT NULL REFERENCES student (student_id) ON DELETE RESTRICT,
    exam_id text COLLATE "C" NOT NULL REFERENCES exam (exam_id) ON DELETE RESTRICT,
    subject text COLLATE "C" NOT NULL CHECK (subject IN ('数学', '英語')),
    score smallint NOT NULL CHECK (score BETWEEN 0 AND 100),
    PRIMARY KEY (student_id, exam_id, subject)
);

CREATE TABLE school (
    school_id text COLLATE "C" PRIMARY KEY CHECK (school_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    display_name text NOT NULL CHECK (char_length(display_name) BETWEEN 1 AND 100)
);

CREATE TABLE application (
    student_id text COLLATE "C" NOT NULL REFERENCES student (student_id) ON DELETE RESTRICT,
    school_id text COLLATE "C" NOT NULL REFERENCES school (school_id) ON DELETE RESTRICT,
    exam_year integer NOT NULL CHECK (exam_year BETWEEN 1900 AND 2100),
    result text COLLATE "C" NOT NULL CHECK (result IN ('PENDING', 'PASS', 'FAIL')),
    PRIMARY KEY (student_id, school_id, exam_year)
);

CREATE TABLE session (
    token_hash bytea PRIMARY KEY CHECK (octet_length(token_hash) = 32),
    account_id text COLLATE "C" NOT NULL REFERENCES account (account_id) ON DELETE RESTRICT,
    issued_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL CHECK (expires_at = issued_at + INTERVAL '8 hours'),
    revoked_at timestamptz CHECK (revoked_at >= issued_at)
);

CREATE TABLE loginthrottle (
    login_name text COLLATE "C" PRIMARY KEY CHECK (char_length(login_name) BETWEEN 1 AND 64),
    failure_count integer NOT NULL CHECK (failure_count BETWEEN 0 AND 5),
    blocked_until timestamptz,
    CHECK ((failure_count = 5) = (blocked_until IS NOT NULL))
);

REVOKE ALL PRIVILEGES ON TABLE
    account, student, guardianlink, exam, grade, school, application, session, loginthrottle
FROM PUBLIC, grade_management_u1_app;

GRANT USAGE ON SCHEMA public TO grade_management_u1_app;
GRANT SELECT ON TABLE account, student, grade, session, loginthrottle TO grade_management_u1_app;
GRANT SELECT (exam_id, exam_date) ON TABLE exam TO grade_management_u1_app;
GRANT INSERT (token_hash, account_id, issued_at, expires_at) ON TABLE session TO grade_management_u1_app;
GRANT UPDATE (revoked_at) ON TABLE session TO grade_management_u1_app;
GRANT INSERT (login_name, failure_count, blocked_until) ON TABLE loginthrottle TO grade_management_u1_app;
GRANT UPDATE (failure_count, blocked_until) ON TABLE loginthrottle TO grade_management_u1_app;

COMMIT;
