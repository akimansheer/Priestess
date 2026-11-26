import sqlite3
from contextlib import closing, contextmanager
from collections.abc import Callable
from pathlib import Path

MIGRATIONS = (
    ("CREATE TABLE app_settings (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)",),
    (
        "CREATE TABLE users (id INTEGER PRIMARY KEY)",
        """CREATE TABLE devices (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            name TEXT NOT NULL,
            credential_digest TEXT NOT NULL UNIQUE,
            is_admin INTEGER NOT NULL DEFAULT 0,
            revoked_at INTEGER
        )""",
        "CREATE UNIQUE INDEX active_device_name ON devices(user_id, name) WHERE revoked_at IS NULL",
        """CREATE TABLE pairing_codes (
            digest TEXT PRIMARY KEY NOT NULL,
            user_id INTEGER NOT NULL REFERENCES users(id),
            expires_at INTEGER NOT NULL,
            used_at INTEGER
        )""",
    ),
    (
        """CREATE TABLE conversations (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL UNIQUE REFERENCES users(id)
        )""",
        """CREATE TABLE messages (
            id INTEGER PRIMARY KEY,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id),
            device_id INTEGER NOT NULL REFERENCES devices(id),
            sequence INTEGER NOT NULL,
            client_message_id TEXT NOT NULL,
            body TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at INTEGER NOT NULL DEFAULT (unixepoch()),
            UNIQUE (conversation_id, sequence),
            UNIQUE (conversation_id, client_message_id)
        )""",
        """CREATE TABLE jobs (
            id INTEGER PRIMARY KEY,
            message_id INTEGER NOT NULL UNIQUE REFERENCES messages(id),
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            lease_expires_at INTEGER
        )""",
        """CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            conversation_id INTEGER NOT NULL REFERENCES conversations(id),
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at INTEGER NOT NULL DEFAULT (unixepoch())
        )""",
        "CREATE INDEX events_by_user ON events(user_id, id)",
    ),
    (
        "ALTER TABLE messages ADD COLUMN role TEXT NOT NULL DEFAULT 'user'",
        "ALTER TABLE messages ADD COLUMN reply_to_message_id INTEGER REFERENCES messages(id)",
        """CREATE UNIQUE INDEX one_reply_per_message ON messages(reply_to_message_id)
           WHERE reply_to_message_id IS NOT NULL""",
        "CREATE INDEX jobs_by_status ON jobs(status, id)",
    ),
    (
        "ALTER TABLE devices ADD COLUMN avatar_visible INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE events ADD COLUMN target_device_id INTEGER REFERENCES devices(id)",
        "ALTER TABLE events ADD COLUMN expires_at INTEGER",
        """CREATE TABLE device_actions (
            id INTEGER PRIMARY KEY,
            device_id INTEGER NOT NULL REFERENCES devices(id),
            kind TEXT NOT NULL CHECK (kind IN ('show', 'hide')),
            expires_at INTEGER NOT NULL,
            executed_at INTEGER
        )""",
        "CREATE INDEX actions_by_device ON device_actions(device_id, id)",
    ),
    (
        "ALTER TABLE messages ADD COLUMN source TEXT NOT NULL DEFAULT 'web'",
        "ALTER TABLE messages ADD COLUMN external_message_id TEXT",
        "ALTER TABLE users ADD COLUMN timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai'",
        "ALTER TABLE pairing_codes ADD COLUMN kind TEXT NOT NULL DEFAULT 'device'",
        "ALTER TABLE pairing_codes ADD COLUMN scope TEXT",
    ),
    (
        """CREATE TABLE event_watermarks (
            user_id INTEGER PRIMARY KEY REFERENCES users(id),
            pruned_through INTEGER NOT NULL
        )""",
    ),
    (
        """CREATE TABLE channel_bindings (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            channel TEXT NOT NULL,
            bot_account_id TEXT NOT NULL,
            sender_ref TEXT NOT NULL,
            bound_at INTEGER NOT NULL DEFAULT (unixepoch()),
            revoked_at INTEGER
        )""",
        """CREATE UNIQUE INDEX active_channel_identity
            ON channel_bindings(channel, bot_account_id, sender_ref) WHERE revoked_at IS NULL""",
        """CREATE TABLE channel_events (
            id INTEGER PRIMARY KEY,
            binding_id INTEGER NOT NULL REFERENCES channel_bindings(id),
            channel TEXT NOT NULL,
            bot_account_id TEXT NOT NULL,
            sender_ref TEXT NOT NULL,
            conversation_ref TEXT NOT NULL,
            external_message_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            text TEXT,
            received_at INTEGER NOT NULL DEFAULT (unixepoch()),
            UNIQUE(channel, bot_account_id, external_message_id)
        )""",
        """CREATE TABLE deliveries (
            id INTEGER PRIMARY KEY,
            channel_event_id INTEGER NOT NULL UNIQUE REFERENCES channel_events(id),
            message_id INTEGER REFERENCES messages(id),
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            remote_receipt TEXT,
            created_at INTEGER NOT NULL DEFAULT (unixepoch())
        )""",
    ),
    (
        """CREATE TABLE messages_v9 (
            id INTEGER PRIMARY KEY,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id),
            device_id INTEGER REFERENCES devices(id),
            sequence INTEGER NOT NULL,
            client_message_id TEXT NOT NULL,
            body TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at INTEGER NOT NULL DEFAULT (unixepoch()),
            role TEXT NOT NULL DEFAULT 'user',
            reply_to_message_id INTEGER REFERENCES messages(id),
            source TEXT NOT NULL DEFAULT 'web',
            external_message_id TEXT,
            UNIQUE(conversation_id, sequence),
            UNIQUE(conversation_id, client_message_id)
        )""",
        """INSERT INTO messages_v9
           SELECT id, conversation_id, device_id, sequence, client_message_id, body, status,
                  created_at, role, reply_to_message_id, source, external_message_id FROM messages""",
        "DROP TABLE messages",
        "ALTER TABLE messages_v9 RENAME TO messages",
        """CREATE UNIQUE INDEX one_reply_per_message ON messages(reply_to_message_id)
           WHERE reply_to_message_id IS NOT NULL""",
        "ALTER TABLE channel_events ADD COLUMN message_id INTEGER REFERENCES messages(id)",
        """CREATE UNIQUE INDEX channel_event_message ON channel_events(message_id)
           WHERE message_id IS NOT NULL""",
        "ALTER TABLE deliveries ADD COLUMN next_attempt_at INTEGER NOT NULL DEFAULT 0",
        "CREATE INDEX delivery_queue ON deliveries(status, next_attempt_at, id)",
    ),
    (
        """CREATE TABLE memories (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            kind TEXT NOT NULL CHECK (kind IN ('nickname', 'distance', 'agreement', 'memory')),
            body TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('pending', 'active', 'superseded', 'deleted')),
            source_message_id INTEGER REFERENCES messages(id),
            captured INTEGER NOT NULL DEFAULT 0 CHECK (captured IN (0, 1)),
            replaces_id INTEGER UNIQUE REFERENCES memories(id),
            revision INTEGER NOT NULL DEFAULT 1,
            updated_at INTEGER NOT NULL DEFAULT (unixepoch())
        )""",
        """CREATE UNIQUE INDEX active_preference ON memories(user_id, kind)
           WHERE status = 'active' AND kind IN ('nickname', 'distance')""",
        "CREATE INDEX memory_lookup ON memories(user_id, status, kind, id)",
        "CREATE INDEX captured_memory_source ON memories(source_message_id) WHERE captured = 1",
    ),
    ("ALTER TABLE messages ADD COLUMN failure_code TEXT",),
    (
        "ALTER TABLE users ADD COLUMN memory_revision INTEGER NOT NULL DEFAULT 0",
        """CREATE INDEX withdrawn_memory_source ON memories(source_message_id)
           WHERE status IN ('superseded', 'deleted')""",
        """CREATE TABLE conversation_summaries (
            conversation_id INTEGER PRIMARY KEY REFERENCES conversations(id),
            cursor INTEGER NOT NULL,
            memory_revision INTEGER NOT NULL,
            excerpt TEXT NOT NULL
        )""",
        """CREATE TABLE summary_sources (
            conversation_id INTEGER NOT NULL REFERENCES conversation_summaries(conversation_id) ON DELETE CASCADE,
            message_id INTEGER NOT NULL REFERENCES messages(id),
            PRIMARY KEY (conversation_id, message_id)
        )""",
    ),
    (
        """CREATE TABLE role_state (
            user_id INTEGER PRIMARY KEY REFERENCES users(id),
            mood TEXT NOT NULL CHECK (mood IN ('calm', 'happy', 'quiet', 'tired')),
            rest_start INTEGER,
            rest_end INTEGER,
            revision INTEGER NOT NULL CHECK (revision > 0),
            CHECK ((rest_start IS NULL AND rest_end IS NULL) OR
                   (rest_start IS NOT NULL AND rest_end IS NOT NULL AND
                    rest_start BETWEEN 0 AND 1439 AND rest_end BETWEEN 0 AND 1439 AND rest_start <> rest_end))
        )""",
    ),
    (
        """CREATE TABLE background_jobs (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            local_date TEXT NOT NULL,
            start_at INTEGER NOT NULL,
            end_at INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','completed','failed')),
            attempt INTEGER NOT NULL DEFAULT 0,
            lease_until INTEGER,
            cursor INTEGER NOT NULL DEFAULT 0,
            draft TEXT NOT NULL DEFAULT '',
            UNIQUE(user_id, local_date)
        )""",
        """CREATE TABLE diary_entries (
            job_id INTEGER PRIMARY KEY REFERENCES background_jobs(id),
            body TEXT NOT NULL
        )""",
        """CREATE TABLE diary_sources (
            job_id INTEGER NOT NULL REFERENCES background_jobs(id),
            message_id INTEGER NOT NULL REFERENCES messages(id),
            PRIMARY KEY (job_id, message_id)
        )""",
        "CREATE INDEX diaries_by_source ON diary_sources(message_id, job_id)",
        """CREATE TABLE diary_growth (
            job_id INTEGER PRIMARY KEY REFERENCES background_jobs(id),
            body TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','persona','memory','rolled_back')),
            memory_id INTEGER REFERENCES memories(id)
        )""",
    ),
    (
        """CREATE TABLE proactive_settings (
            user_id INTEGER PRIMARY KEY REFERENCES users(id),
            enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
            quiet_start INTEGER,
            quiet_end INTEGER,
            daily_limit INTEGER NOT NULL CHECK (daily_limit BETWEEN 1 AND 12),
            cooldown_minutes INTEGER NOT NULL CHECK (cooldown_minutes BETWEEN 15 AND 1440),
            target_device_id INTEGER REFERENCES devices(id),
            revision INTEGER NOT NULL,
            CHECK (enabled=0 OR target_device_id IS NOT NULL),
            CHECK ((quiet_start IS NULL AND quiet_end IS NULL) OR
                   (quiet_start IS NOT NULL AND quiet_end IS NOT NULL AND
                    quiet_start BETWEEN 0 AND 1439 AND quiet_end BETWEEN 0 AND 1439 AND quiet_start<>quiet_end))
        )""",
        """CREATE TABLE proactive_notes (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            body TEXT NOT NULL,
            due_at INTEGER NOT NULL,
            resolved_at INTEGER
        )""",
        "CREATE INDEX proactive_notes_by_due ON proactive_notes(user_id, resolved_at, due_at, id)",
        """CREATE TABLE proactive_runs (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            slot INTEGER NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('running','silent','blocked','failed','published')),
            published_at INTEGER,
            UNIQUE(user_id, slot)
        )""",
        "CREATE INDEX proactive_published ON proactive_runs(user_id, published_at) WHERE status='published'",
    ),
    (
        "ALTER TABLE users ADD COLUMN growth_revision INTEGER NOT NULL DEFAULT 0",
        """CREATE TABLE growth_evidence (
            job_id INTEGER NOT NULL REFERENCES diary_growth(job_id) ON DELETE CASCADE,
            message_id INTEGER NOT NULL,
            start INTEGER NOT NULL CHECK(start >= 0),
            length INTEGER NOT NULL CHECK(length BETWEEN 1 AND 160),
            PRIMARY KEY(job_id, message_id, start, length),
            FOREIGN KEY(job_id, message_id) REFERENCES diary_sources(job_id, message_id) ON DELETE CASCADE
        )""",
        """CREATE TRIGGER growth_style_changed AFTER UPDATE OF status ON diary_growth
           WHEN OLD.status <> NEW.status AND (OLD.status='persona' OR NEW.status='persona')
           BEGIN UPDATE users SET growth_revision=growth_revision+1
           WHERE id=(SELECT user_id FROM background_jobs WHERE id=NEW.job_id); END""",
        """CREATE TRIGGER growth_style_removed AFTER DELETE ON diary_growth WHEN OLD.status='persona'
           BEGIN UPDATE users SET growth_revision=growth_revision+1
           WHERE id=(SELECT user_id FROM background_jobs WHERE id=OLD.job_id); END""",
    ),
    (
        """CREATE TABLE growth_versions (
            user_id INTEGER NOT NULL REFERENCES users(id),
            version INTEGER NOT NULL CHECK(version > 0),
            previous INTEGER CHECK(previous < version),
            job_id INTEGER UNIQUE REFERENCES background_jobs(id),
            generation INTEGER,
            body TEXT,
            status TEXT NOT NULL CHECK(status IN ('enabled','rolled_back','withdrawn')),
            date_ordered INTEGER NOT NULL DEFAULT 0 CHECK(date_ordered IN (0,1)),
            PRIMARY KEY(user_id, version),
            FOREIGN KEY(user_id, previous) REFERENCES growth_versions(user_id, version),
            CHECK ((status='withdrawn' AND job_id IS NULL AND generation IS NULL AND body IS NULL)
                OR (status<>'withdrawn' AND job_id IS NOT NULL AND generation IS NOT NULL AND body IS NOT NULL))
        )""",
        """CREATE TABLE growth_heads (
            user_id INTEGER PRIMARY KEY REFERENCES users(id),
            version INTEGER,
            FOREIGN KEY(user_id,version) REFERENCES growth_versions(user_id,version)
        )""",
        """WITH legacy AS (
               SELECT j.user_id, j.id, j.attempt, g.body,
                      row_number() OVER (PARTITION BY j.user_id ORDER BY j.local_date) AS seq
               FROM diary_growth g JOIN background_jobs j ON j.id=g.job_id WHERE g.status='persona'
           ) INSERT INTO growth_versions(user_id, version, previous, job_id, generation, body, status, date_ordered)
           SELECT user_id, seq, nullif(seq-1,0), id, attempt, body, 'enabled', 1 FROM legacy""",
        "INSERT INTO growth_heads SELECT user_id, max(version) FROM growth_versions GROUP BY user_id",
    ),
    (
        "ALTER TABLE role_state ADD COLUMN mood_until INTEGER",
        "UPDATE role_state SET mood_until=unixepoch()+7200 WHERE mood<>'calm'",
    ),
    (
        """CREATE TABLE voice_turns (
            id INTEGER PRIMARY KEY,
            device_id INTEGER NOT NULL REFERENCES devices(id),
            conversation_id INTEGER NOT NULL REFERENCES conversations(id),
            recording_id TEXT NOT NULL,
            audio_sha256 TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending','transcribing','processing_text','completed','failed')),
            transcript TEXT,
            message_id INTEGER UNIQUE REFERENCES messages(id),
            failure_code TEXT,
            transcription_ms REAL,
            created_at INTEGER NOT NULL DEFAULT (unixepoch()),
            updated_at INTEGER NOT NULL DEFAULT (unixepoch()),
            UNIQUE(device_id, recording_id)
        )""",
    ),
    (
        """CREATE TABLE synthesis_jobs (
            id INTEGER PRIMARY KEY,
            voice_turn_id INTEGER NOT NULL UNIQUE REFERENCES voice_turns(id),
            assistant_message_id INTEGER NOT NULL UNIQUE REFERENCES messages(id),
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','running','ready','failed')),
            attempts INTEGER NOT NULL DEFAULT 0,
            failure_code TEXT,
            audio_wav BLOB,
            synthesis_ms REAL,
            updated_at INTEGER NOT NULL DEFAULT (unixepoch()),
            CHECK ((status='ready') = (audio_wav IS NOT NULL)),
            CHECK ((status='failed') = (failure_code IS NOT NULL))
        )""",
        "CREATE INDEX synthesis_jobs_pending ON synthesis_jobs(id) WHERE status='pending'",
    ),
    (
        "ALTER TABLE synthesis_jobs ADD COLUMN expires_at INTEGER",
        "UPDATE synthesis_jobs SET expires_at=updated_at+3600 WHERE status='ready'",
        "CREATE INDEX synthesis_jobs_expiry ON synthesis_jobs(expires_at) WHERE status='ready'",
    ),
)


@contextmanager
def connect(database: Path, *, write: bool = False, on_commit: Callable[[], None] | None = None):
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn
    if on_commit is not None:
        on_commit()


def migrate(path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        # Table rebuilds retain references to the final table name and are checked before commit.
        connection.execute("PRAGMA foreign_keys = OFF")
        journal_mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if journal_mode.lower() != "wal":
            raise RuntimeError("Could not enable SQLite WAL")

        connection.execute("BEGIN IMMEDIATE")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError(f"Database schema {version} is newer than this application")

        for new_version, statements in enumerate(MIGRATIONS[version:], start=version + 1):
            for statement in statements:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {new_version}")
        if version < len(MIGRATIONS) and connection.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.IntegrityError("Migration would leave invalid foreign keys")
        return len(MIGRATIONS)
