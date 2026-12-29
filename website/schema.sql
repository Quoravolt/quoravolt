CREATE TABLE IF NOT EXISTS waitlist (
  email          TEXT PRIMARY KEY,
  token          TEXT NOT NULL UNIQUE,  -- Lets the same visitor add the optional answers once.
  tools          TEXT,
  fear           TEXT,
  policy_version TEXT NOT NULL,         -- Which privacy policy they were shown.
  joined_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
