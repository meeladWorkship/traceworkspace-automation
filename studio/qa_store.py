"""SQLite storage for deterministic campaigns. Transactions also record audit events."""
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager

MIGRATIONS = ("""
CREATE TABLE qa_documents (
    workspace TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
    version INTEGER NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(workspace, kind, name, version)
);
CREATE TABLE qa_jobs (
    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, actor TEXT NOT NULL,
    campaign TEXT NOT NULL, body TEXT NOT NULL, due REAL NOT NULL,
    status TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0, owner TEXT,
    lease REAL, cancelled INTEGER NOT NULL DEFAULT 0, result TEXT, created REAL NOT NULL
);
CREATE INDEX qa_due ON qa_jobs(status, due);
CREATE INDEX qa_history ON qa_jobs(workspace, created DESC);
CREATE TABLE qa_artifacts (
    job TEXT NOT NULL REFERENCES qa_jobs(id), name TEXT NOT NULL,
    media TEXT NOT NULL, data BLOB NOT NULL, PRIMARY KEY(job,name)
);
CREATE TABLE qa_audit (
    id INTEGER PRIMARY KEY, workspace TEXT NOT NULL, actor TEXT NOT NULL,
    timestamp REAL NOT NULL, target TEXT NOT NULL, action TEXT NOT NULL, context TEXT NOT NULL,
    outcome TEXT NOT NULL
);
CREATE TRIGGER qa_audit_immutable_update BEFORE UPDATE ON qa_audit
BEGIN SELECT RAISE(ABORT, 'Audit records are append-only'); END;
CREATE TRIGGER qa_audit_immutable_delete BEFORE DELETE ON qa_audit
BEGIN SELECT RAISE(ABORT, 'Audit records are append-only'); END;
""", """
CREATE TABLE qa_runs (
    job TEXT NOT NULL REFERENCES qa_jobs(id), attempt INTEGER NOT NULL,
    status TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(job,attempt)
);
CREATE TABLE qa_cursors (
    workspace TEXT NOT NULL, campaign TEXT NOT NULL, version INTEGER NOT NULL,
    due REAL NOT NULL, PRIMARY KEY(workspace,campaign)
);
CREATE TABLE qa_rate (host TEXT PRIMARY KEY, next REAL NOT NULL);
""", """
CREATE TABLE qa_workspaces (name TEXT PRIMARY KEY, created REAL NOT NULL);
CREATE TABLE qa_users (
    workspace TEXT NOT NULL REFERENCES qa_workspaces(name), actor TEXT NOT NULL,
    PRIMARY KEY(workspace, actor)
);
CREATE TABLE qa_proxy_usage (
    job TEXT NOT NULL, attempt INTEGER NOT NULL, region TEXT NOT NULL, country TEXT NOT NULL,
    bytes INTEGER, cost REAL, PRIMARY KEY(job, attempt),
    FOREIGN KEY(job, attempt) REFERENCES qa_runs(job, attempt)
);
CREATE TABLE qa_workers (id TEXT PRIMARY KEY, seen REAL NOT NULL);
""", """
CREATE INDEX qa_pending_workspace ON qa_jobs(workspace,campaign) WHERE status IN ('queued','running');
CREATE TRIGGER qa_audit_immutable_replace BEFORE INSERT ON qa_audit
WHEN EXISTS(SELECT 1 FROM qa_audit WHERE id=NEW.id)
BEGIN SELECT RAISE(ABORT, 'Audit records are append-only'); END;
CREATE TRIGGER qa_runs_immutable_update BEFORE UPDATE ON qa_runs
BEGIN SELECT RAISE(ABORT, 'Attempts are append-only'); END;
CREATE TRIGGER qa_runs_immutable_delete BEFORE DELETE ON qa_runs
BEGIN SELECT RAISE(ABORT, 'Attempts are append-only'); END;
CREATE TRIGGER qa_runs_immutable_replace BEFORE INSERT ON qa_runs
WHEN EXISTS(SELECT 1 FROM qa_runs WHERE job=NEW.job AND attempt=NEW.attempt)
BEGIN SELECT RAISE(ABORT, 'Attempts are append-only'); END;
UPDATE qa_documents AS domain
SET body=json_set(body,'$.approved_at',(
    SELECT entry.timestamp FROM qa_documents AS approved
    JOIN qa_audit AS entry ON entry.workspace=approved.workspace AND entry.target=approved.name
        AND entry.action='domains.save' AND json_extract(entry.context,'$.version')=approved.version
    WHERE approved.workspace=domain.workspace AND approved.kind='domains' AND approved.name=domain.name
        AND approved.version<=domain.version AND json_extract(approved.body,'$.active')=1
    ORDER BY approved.version DESC,entry.id DESC LIMIT 1
))
WHERE domain.kind='domains' AND json_type(domain.body,'$.approved_at') IS NULL;
""")


MAX_PENDING = 100


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS qa_migrations(version INTEGER PRIMARY KEY)")
        for version, script in enumerate(MIGRATIONS, 1):
            with self.transaction():
                if not self.db.execute("SELECT 1 FROM qa_migrations WHERE version=?", (version,)).fetchone():
                    statement = ""
                    for line in script.splitlines():
                        statement += line + "\n"
                        if sqlite3.complete_statement(statement):
                            self.db.execute(statement)
                            statement = ""
                    self.db.execute("INSERT INTO qa_migrations VALUES(?)", (version,))

    @contextmanager
    def transaction(self, *, immediate=True):
        self.db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def provision(self, identities):
        with self.transaction():
            for identity in identities:
                workspace, actor = identity.split("/", 1)
                self.db.execute("INSERT OR IGNORE INTO qa_workspaces VALUES(?,?)", (workspace, time.time()))
                self.db.execute("INSERT OR IGNORE INTO qa_users VALUES(?,?)", (workspace, actor))

    def audit(self, workspace, actor, target, action, context, outcome):
        self.db.execute(
            "INSERT INTO qa_audit(workspace,actor,timestamp,target,action,context,outcome) VALUES(?,?,?,?,?,?,?)",
            (workspace, actor, time.time(), target, action, json.dumps(context), outcome),
        )

    def document(self, workspace, kind, name, version=None):
        row = self.db.execute(
            """SELECT version,body FROM qa_documents WHERE workspace=? AND kind=? AND name=?
               AND (? IS NULL OR version=?) ORDER BY version DESC LIMIT 1""",
            (workspace, kind, name, version, version),
        ).fetchone()
        return dict(version=row["version"], **json.loads(row["body"])) if row else None

    def documents(self, workspace, kind):
        return [
            dict(name=row["name"], version=row["version"], **json.loads(row["body"]))
            for row in self.db.execute(
                """SELECT d.name,d.version,d.body FROM qa_documents d WHERE workspace=? AND kind=?
                   AND version=(SELECT MAX(version) FROM qa_documents WHERE workspace=d.workspace
                   AND kind=d.kind AND name=d.name) ORDER BY d.name""", (workspace, kind)
            )
        ]

    def save(self, workspace, actor, kind, name, body):
        with self.transaction():
            previous = self.document(workspace, kind, name)
            version = previous["version"] + 1 if previous else 1
            self.db.execute("INSERT INTO qa_documents VALUES(?,?,?,?,?)",
                            (workspace, kind, name, version, json.dumps(body)))
            self.audit(workspace, actor, name, kind + ".save", {"version": version}, "saved")
        return version

    def queue_full(self, workspace):
        pending = self.db.execute(
            "SELECT COUNT(*) FROM qa_jobs WHERE workspace=? AND status IN ('queued','running')",
            (workspace,),
        ).fetchone()[0]
        return pending >= MAX_PENDING

    def enqueue(self, workspace, actor, name, body, due):
        key = uuid.uuid4().hex
        self.db.execute(
            """INSERT INTO qa_jobs(id,workspace,actor,campaign,body,due,status,created)
               VALUES(?,?,?,?,?,?,'queued',?)""",
            (key, workspace, actor, name, json.dumps(body), due, time.time()),
        )
        self.audit(workspace, actor, key, "job.enqueue", {"campaign": name, "due": due}, "queued")
        return key

    def job(self, workspace, key):
        row = self.db.execute("SELECT * FROM qa_jobs WHERE workspace=? AND id=?", (workspace, key)).fetchone()
        return self.public_job(row) if row else None

    @staticmethod
    def public_job(row):
        return dict(**{key: row[key] for key in ("id", "campaign", "due", "created", "status", "attempt")},
                    result=json.loads(row["result"]) if row["result"] else None)

    def cancel(self, workspace, actor, key):
        with self.transaction():
            changed = self.db.execute(
                """UPDATE qa_jobs SET cancelled=1,status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END
                   WHERE workspace=? AND id=? AND status IN ('queued','running') AND cancelled=0""",
                (workspace, key),
            ).rowcount
            if changed:
                self.audit(workspace, actor, key, "job.cancel", {}, "requested")
            return changed

    def claim(self, owner, limit):
        now = time.time()
        with self.transaction():
            for row in self.db.execute("SELECT * FROM qa_jobs WHERE status='running' AND lease<?", (now,)).fetchall():
                self.finish(row, "cancelled" if row["cancelled"] else "interrupted",
                            {"error": "Worker lease expired"}, [])
            if self.db.execute("SELECT COUNT(*) FROM qa_jobs WHERE status='running'").fetchone()[0] >= limit:
                return None
            gap = max(0, float(os.getenv("STUDIO_QA_JOB_GAP", "10")))
            rows = self.db.execute(
                "SELECT * FROM qa_jobs WHERE status='queued' AND due<=? ORDER BY due,created", (now,)
            )
            for row in rows:
                campaign = json.loads(row["body"])["campaign"]
                keys = [json.dumps(["campaign", row["workspace"], row["campaign"]])]
                if region := campaign.get("proxy_region"):
                    keys.append(json.dumps(["proxy", region]))
                if all(not (edge := self.db.execute("SELECT next FROM qa_rate WHERE host=?", (key,)).fetchone())
                       or edge[0] <= now for key in keys):
                    break
            else:
                return None
            self.db.executemany("INSERT OR REPLACE INTO qa_rate VALUES(?,?)",
                                [(key, now + gap) for key in keys])
            self.db.execute(
                "UPDATE qa_jobs SET status='running',owner=?,lease=?,attempt=attempt+1,result=NULL WHERE id=?",
                (owner, now + 30, row["id"]),
            )
            self.audit(row["workspace"], row["actor"], row["id"], "job.start",
                       {"attempt": row["attempt"] + 1, "url": campaign["url"],
                        "proxy_region": campaign.get("proxy_region"), "consent": campaign["consent"],
                        "recipe": campaign["recipe"]}, "running")
            return self.db.execute("SELECT * FROM qa_jobs WHERE id=?", (row["id"],)).fetchone()

    def finish(self, row, outcome, result, artifacts):
        current = self.db.execute("SELECT owner,status,cancelled,attempt FROM qa_jobs WHERE id=?",
                                  (row["id"],)).fetchone()
        if (current["status"] != "running" or current["owner"] != row["owner"]
                or current["attempt"] != row["attempt"]):
            return
        if current["cancelled"]:
            outcome = "cancelled"
        retries = json.loads(row["body"])["campaign"]["retries"]
        status = ("queued" if outcome in {"failed", "timed_out", "interrupted"}
                  and row["attempt"] <= retries else outcome)
        due = time.time() + 2 ** row["attempt"] if status == "queued" else row["due"]
        self.db.execute("UPDATE qa_jobs SET status=?,due=?,result=?,owner=NULL,lease=NULL WHERE id=?",
                        (status, due, json.dumps(result), row["id"]))
        self.db.execute("INSERT INTO qa_runs VALUES(?,?,?,?)",
                        (row["id"], row["attempt"], outcome, json.dumps(result)))
        if proxy := result.get("proxy"):
            self.db.execute("INSERT INTO qa_proxy_usage VALUES(?,?,?,?,?,?)",
                            (row["id"], row["attempt"], proxy["region"], proxy["country"],
                             proxy["usage_bytes"], proxy["cost"]))
        self.db.executemany("INSERT INTO qa_artifacts VALUES(?,?,?,?)",
                            [(row["id"], f'{row["attempt"]}-{name}', media, data)
                             for name, media, data in artifacts])
        self.audit(row["workspace"], row["actor"], row["id"], "job.finish",
                   {"attempt": row["attempt"], "next_status": status}, outcome)
