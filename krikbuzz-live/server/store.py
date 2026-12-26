import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .ai import commentary_lines, innings_highlights
from .cricket import DEMO, bucket_for, choose_outcome, next_prediction, play_delivery, prediction_points, start_innings


class Problem(Exception):
    def __init__(self, status, message, headers=None):
        self.status = status
        self.message = message
        self.headers = headers


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def pack(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    id TEXT PRIMARY KEY,
    seq INTEGER NOT NULL,
    state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('fan', 'admin'))
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
CREATE TABLE IF NOT EXISTS balls (
    match_id TEXT NOT NULL REFERENCES matches(id),
    seq INTEGER NOT NULL,
    innings INTEGER NOT NULL,
    over_no INTEGER NOT NULL,
    over_runs INTEGER NOT NULL,
    over_ended INTEGER NOT NULL,
    payload TEXT NOT NULL,
    commentary TEXT NOT NULL,
    commentary_source TEXT NOT NULL,
    PRIMARY KEY (match_id, seq)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS balls_completed_overs
    ON balls(match_id, innings, seq DESC) WHERE over_ended = 1;
CREATE INDEX IF NOT EXISTS balls_pending_commentary
    ON balls(match_id, seq) WHERE commentary_source = 'pending';
CREATE TABLE IF NOT EXISTS scorecards (
    match_id TEXT NOT NULL REFERENCES matches(id),
    innings INTEGER NOT NULL,
    payload TEXT NOT NULL,
    highlights_pending INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (match_id, innings)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY,
    match_id TEXT NOT NULL REFERENCES matches(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    innings INTEGER NOT NULL,
    over_no INTEGER NOT NULL,
    bucket TEXT NOT NULL CHECK (bucket IN ('0-5', '6-10', '11+')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'scored', 'void')),
    points INTEGER,
    actual_bucket TEXT,
    actual_runs INTEGER,
    created_at TEXT NOT NULL,
    UNIQUE (match_id, user_id, innings, over_no)
);
CREATE INDEX IF NOT EXISTS predictions_over ON predictions(match_id, innings, over_no, status);
CREATE INDEX IF NOT EXISTS predictions_scored ON predictions(match_id, user_id) WHERE status = 'scored';
CREATE TABLE IF NOT EXISTS chat (
    id INTEGER PRIMARY KEY,
    match_id TEXT NOT NULL REFERENCES matches(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_recent ON chat(match_id, id DESC);
CREATE TABLE IF NOT EXISTS chat_attempts (
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_attempts_user ON chat_attempts(user_id, created_ms);
CREATE INDEX IF NOT EXISTS chat_attempts_age ON chat_attempts(created_ms);
"""


class Store:
    def __init__(self, path):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)
        self.db.execute(
            "INSERT OR IGNORE INTO matches VALUES (?, 0, ?)", (DEMO["id"], pack(start_innings())),
        )

    def close(self):
        self.db.close()

    @contextmanager
    def write(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def match(self, match_id):
        if match_id != DEMO["id"]:
            raise Problem(404, "Match not found.")
        return DEMO

    def user_by_email(self, email):
        return self.db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()

    def create_user(self, email, name, password_hash, role="fan"):
        try:
            return self.db.execute(
                "INSERT INTO users(email, name, password_hash, role) VALUES (?, ?, ?, ?) "
                "RETURNING id, email, name, role",
                (email, name, password_hash, role),
            ).fetchone()
        except sqlite3.IntegrityError as exc:
            raise Problem(409, "An account already uses this email.") from exc

    def create_session(self, user_id, token_hash, expires_at):
        self.db.execute("DELETE FROM sessions WHERE expires_at <= ?", (int(time.time()),))
        self.db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (token_hash, user_id, expires_at))

    def session_user(self, token_hash):
        return self.db.execute(
            "SELECT users.id, users.email, users.name, users.role FROM sessions "
            "JOIN users ON users.id = sessions.user_id WHERE sessions.token_hash = ? AND expires_at > ?",
            (token_hash, int(time.time())),
        ).fetchone()

    def revoke_session(self, token_hash):
        self.db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def match_row(self, match_id):
        self.match(match_id)
        return self.db.execute("SELECT seq, state FROM matches WHERE id = ?", (match_id,)).fetchone()

    @staticmethod
    def unpack_ball(row):
        ball = json.loads(row["payload"])
        ball["commentary"] = row["commentary"]
        ball["commentarySource"] = row["commentary_source"]
        return ball

    def balls_after(self, match_id, since, limit=-1):
        self.match(match_id)
        rows = self.db.execute(
            "SELECT payload, commentary, commentary_source FROM balls "
            "WHERE match_id = ? AND seq > ? ORDER BY seq LIMIT ?", (match_id, since, limit),
        )
        return [self.unpack_ball(row) for row in rows]

    def ball(self, match_id, seq):
        row = self.db.execute(
            "SELECT payload, commentary, commentary_source FROM balls WHERE match_id = ? AND seq = ?",
            (match_id, seq),
        ).fetchone()
        return self.unpack_ball(row) if row else None

    def scorecards(self, match_id, innings):
        first = innings - (innings - 1) % 2
        return [
            json.loads(row["payload"])
            for row in self.db.execute(
                "SELECT payload FROM scorecards WHERE match_id = ? AND innings BETWEEN ? AND ? ORDER BY innings",
                (match_id, first, first + 1),
            )
        ]

    def last_over(self, match_id, innings):
        row = self.db.execute(
            "SELECT payload FROM balls WHERE match_id = ? AND innings = ? AND over_ended = 1 "
            "ORDER BY seq DESC LIMIT 1", (match_id, innings),
        ).fetchone()
        return json.loads(row["payload"]) if row else None

    def best_over(self, match_id, innings):
        row = self.db.execute(
            "SELECT over_no, over_runs FROM balls WHERE match_id = ? AND innings = ? AND over_ended = 1 "
            "ORDER BY over_runs DESC, over_no LIMIT 1", (match_id, innings),
        ).fetchone()
        return {"over": row["over_no"], "overRuns": row["over_runs"]} if row else None

    def match_info(self, match_id):
        match = self.match(match_id)
        row = self.match_row(match_id)
        latest = self.ball(match_id, row["seq"])
        return {
            **match,
            "status": "live",
            "lastSeq": row["seq"],
            "innings": latest["innings"] if latest else 1,
            "score": latest["score"] if latest else None,
            "predictionTarget": next_prediction(json.loads(row["state"]), match["oversLimit"]),
        }

    def snapshot(self, match_id):
        info = self.match_info(match_id)
        rows = self.db.execute(
            "SELECT payload, commentary, commentary_source FROM balls WHERE match_id = ? AND seq <= ? "
            "ORDER BY seq DESC LIMIT 40", (match_id, info["lastSeq"]),
        )
        balls = [self.unpack_ball(row) for row in rows]
        return {**info, "latest": balls[0] if balls else None, "recentBalls": balls}

    def deliver(self, match_id, rng, model_enabled, forced_kind=None):
        match = self.match(match_id)
        with self.write():
            row = self.match_row(match_id)
            state = json.loads(row["state"])
            kind = forced_kind or choose_outcome(rng, state["freeHit"])
            seq = row["seq"] + 1
            ball, state, card = play_delivery(state, kind, seq, now_iso(), match)
            commentary = commentary_lines(ball)[seq % 3]
            source = "pending" if model_enabled else "rules"
            self.db.execute(
                "INSERT INTO balls VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (match_id, seq, ball["innings"], ball["over"], ball["overRuns"], ball["overEnded"],
                 pack(ball), commentary, source),
            )

            if ball["inningsEnded"]:
                card["highlights"] = innings_highlights(match, card, self.best_over(match_id, ball["innings"]))
            self.db.execute(
                "INSERT INTO scorecards VALUES (?, ?, ?, ?) ON CONFLICT(match_id, innings) DO UPDATE SET "
                "payload = excluded.payload, highlights_pending = excluded.highlights_pending",
                (match_id, ball["innings"], pack(card), bool(model_enabled and ball["inningsEnded"])),
            )
            scored = self.settle_over(ball) if ball["overEnded"] else False
            if ball["inningsEnded"]:
                self.db.execute(
                    "UPDATE predictions SET status = 'void', points = 0 WHERE "
                    "match_id = ? AND innings = ? AND over_no > ? AND status = 'pending'",
                    (match_id, ball["innings"], ball["over"]),
                )
            self.db.execute("UPDATE matches SET seq = ?, state = ? WHERE id = ?", (seq, pack(state), match_id))

        return {**ball, "commentary": commentary, "commentarySource": source}, scored, card.get("highlights")

    def pending_commentary(self, limit=4):
        return [
            self.unpack_ball(row)
            for row in self.db.execute(
                "SELECT payload, commentary, commentary_source FROM balls WHERE commentary_source = 'pending' "
                "ORDER BY seq DESC LIMIT ?", (limit,),
            )
        ]

    def save_commentary(self, ball, line, source):
        return bool(self.db.execute(
            "UPDATE balls SET commentary = ?, commentary_source = ? "
            "WHERE match_id = ? AND seq = ? AND commentary_source = 'pending'",
            (line, source, ball["matchId"], ball["seq"]),
        ).rowcount)

    def pending_highlights(self):
        row = self.db.execute(
            "SELECT match_id, payload FROM scorecards WHERE highlights_pending = 1 ORDER BY innings LIMIT 1",
        ).fetchone()
        return (row["match_id"], json.loads(row["payload"])) if row else None

    def save_highlights(self, match_id, card, highlights):
        card = {**card, "highlights": highlights}
        return bool(self.db.execute(
            "UPDATE scorecards SET payload = ?, highlights_pending = 0 "
            "WHERE match_id = ? AND innings = ? AND highlights_pending = 1",
            (pack(card), match_id, card["innings"]),
        ).rowcount)

    @staticmethod
    def unpack_prediction(row):
        return {
            "id": row["id"], "innings": row["innings"], "over": row["over_no"],
            "bucket": row["bucket"], "status": row["status"], "points": row["points"],
            "actualBucket": row["actual_bucket"], "actualRuns": row["actual_runs"], "createdAt": row["created_at"],
        }

    def predict(self, match_id, user_id, innings, over, bucket):
        match = self.match(match_id)
        with self.write():
            if self.db.execute(
                "SELECT 1 FROM predictions WHERE match_id = ? AND user_id = ? AND innings = ? AND over_no = ?",
                (match_id, user_id, innings, over),
            ).fetchone():
                raise Problem(409, "Your prediction for this over is already in.")
            state = json.loads(self.match_row(match_id)["state"])
            target = next_prediction(state, match["oversLimit"])
            if (innings, over) != (target["innings"], target["over"]):
                raise Problem(409, "This over is locked. Pick the next open over.")
            row = self.db.execute(
                "INSERT INTO predictions(match_id, user_id, innings, over_no, bucket, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?) RETURNING *",
                (match_id, user_id, innings, over, bucket, now_iso()),
            ).fetchone()
        return self.unpack_prediction(row)

    def predictions(self, match_id, user_id):
        self.match(match_id)
        return [
            self.unpack_prediction(row)
            for row in self.db.execute(
                "SELECT * FROM predictions WHERE match_id = ? AND user_id = ? ORDER BY id DESC LIMIT 15",
                (match_id, user_id),
            )
        ]

    def settle_over(self, ball):
        actual_runs = ball["overRuns"]
        actual_bucket = bucket_for(actual_runs)
        changed = 0
        for bucket in ("0-5", "6-10", "11+"):
            changed += self.db.execute(
                "UPDATE predictions SET status = 'scored', points = ?, actual_bucket = ?, actual_runs = ? "
                "WHERE match_id = ? AND innings = ? AND over_no = ? AND bucket = ? AND status = 'pending'",
                (prediction_points(bucket, actual_bucket), actual_bucket, actual_runs,
                 ball["matchId"], ball["innings"], ball["over"], bucket),
            ).rowcount
        return bool(changed)

    def leaderboard(self, match_id):
        self.match(match_id)
        rows = self.db.execute(
            "SELECT users.id AS userId, users.name, SUM(points) AS points, COUNT(*) AS predictions, "
            "SUM(points = 10) AS correct FROM predictions JOIN users ON predictions.user_id = users.id "
            "WHERE match_id = ? AND status = 'scored' GROUP BY users.id "
            "ORDER BY points DESC, correct DESC, users.id LIMIT 50", (match_id,),
        )
        return [{"rank": rank, **dict(row)} for rank, row in enumerate(rows, 1)]

    def reserve_chat(self, user_id):
        now = int(time.time() * 1000)
        with self.write():
            self.db.execute("DELETE FROM chat_attempts WHERE created_ms <= ?", (now - 10_000,))
            attempts = self.db.execute(
                "SELECT created_ms FROM chat_attempts WHERE user_id = ? ORDER BY created_ms", (user_id,),
            ).fetchall()
            if len(attempts) >= 5:
                retry = max(1, (attempts[0]["created_ms"] + 10_000 - now + 999) // 1000)
                raise Problem(429, "Chat is limited to 5 messages every 10 seconds.", {"Retry-After": str(retry)})
            self.db.execute("INSERT INTO chat_attempts VALUES (?, ?)", (user_id, now))

    def add_chat(self, match_id, user, message):
        created_at = now_iso()
        row = self.db.execute(
            "INSERT INTO chat(match_id, user_id, text, created_at) VALUES (?, ?, ?, ?) RETURNING id",
            (match_id, user["id"], message, created_at),
        ).fetchone()
        return {
            "id": row["id"], "matchId": match_id, "userId": user["id"], "name": user["name"],
            "role": user["role"], "text": message, "createdAt": created_at,
        }

    def chat(self, match_id):
        self.match(match_id)
        rows = self.db.execute(
            "SELECT chat.id, chat.match_id AS matchId, users.id AS userId, users.name, users.role, "
            "chat.text, chat.created_at AS createdAt FROM chat JOIN users ON users.id = chat.user_id "
            "WHERE chat.match_id = ? ORDER BY chat.id DESC LIMIT 50", (match_id,),
        ).fetchall()
        return [dict(row) for row in reversed(rows)]
