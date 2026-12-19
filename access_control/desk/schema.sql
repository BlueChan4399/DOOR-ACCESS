CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS students (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    building TEXT NOT NULL,
    room TEXT NOT NULL,
    department TEXT NOT NULL,
    class_name TEXT NOT NULL DEFAULT '',
    card TEXT UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1))
);

CREATE TABLE IF NOT EXISTS accounts (
    username TEXT PRIMARY KEY COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('admin', 'manager', 'counselor')),
    scope TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    scope_buildings TEXT NOT NULL DEFAULT '[]',
    scope_departments TEXT NOT NULL DEFAULT '[]',
    scope_classes TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'board',
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1))
);

CREATE TABLE IF NOT EXISTS face_samples (
    id INTEGER PRIMARY KEY,
    student_id TEXT NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    vector BLOB NOT NULL CHECK(length(vector) = 512)
);
CREATE INDEX IF NOT EXISTS face_student ON face_samples(student_id);

CREATE TABLE IF NOT EXISTS sync_student_status (
    student_id TEXT PRIMARY KEY REFERENCES students(id) ON DELETE CASCADE,
    face_enrolled INTEGER NOT NULL CHECK(face_enrolled IN (0, 1)),
    rfid_bound INTEGER NOT NULL CHECK(rfid_bound IN (0, 1))
);

CREATE TABLE IF NOT EXISTS registrations (
    id INTEGER PRIMARY KEY,
    student_id TEXT NOT NULL REFERENCES students(id),
    night TEXT NOT NULL,
    note TEXT NOT NULL,
    method TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('auto', 'manual')),
    created_at REAL NOT NULL,
    UNIQUE(student_id, night)
);
CREATE INDEX IF NOT EXISTS registration_nights ON registrations(night);

CREATE TABLE IF NOT EXISTS cycles (
    id INTEGER PRIMARY KEY,
    opened_at REAL NOT NULL,
    finished_at REAL,
    end_source TEXT,
    command_id INTEGER REFERENCES commands(id)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    night TEXT NOT NULL,
    kind TEXT NOT NULL,
    student_id TEXT REFERENCES students(id),
    cycle_id INTEGER REFERENCES cycles(id),
    detail TEXT NOT NULL DEFAULT '',
    anomaly INTEGER NOT NULL DEFAULT 0 CHECK(anomaly IN (0, 1)),
    resolved_at REAL,
    resolution TEXT
);
CREATE INDEX IF NOT EXISTS event_nights ON events(night, id);
CREATE INDEX IF NOT EXISTS event_repeats ON events(student_id, kind, at);

CREATE TABLE IF NOT EXISTS commands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id TEXT NOT NULL REFERENCES students(id),
    auth_event_id INTEGER NOT NULL UNIQUE REFERENCES events(id),
    registration_id INTEGER REFERENCES registrations(id),
    method TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK(status IN ('queued','running','completed','covered','expired','rejected','fault','unknown')),
    detail TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    accepted_at REAL,
    cycle_id INTEGER REFERENCES cycles(id),
    confirmed_at REAL,
    finished_at REAL,
    permit_until REAL,
    passage_id INTEGER UNIQUE REFERENCES events(id)
);
CREATE INDEX IF NOT EXISTS command_status ON commands(status, id);
CREATE INDEX IF NOT EXISTS command_students ON commands(student_id, id);

CREATE TABLE IF NOT EXISTS notification_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    period TEXT NOT NULL,
    account TEXT NOT NULL,
    status TEXT NOT NULL,
    sent_at REAL NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    UNIQUE(kind, period, account)
);
