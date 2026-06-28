import uuid
import sqlite3
from datetime import datetime, timezone

from dotenv import load_dotenv
from flask import Flask, request, jsonify, send_from_directory
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from signals import llm_signal, stylometric_signal, words
from scoring import compute_confidence, generate_label, attribution_from_confidence

load_dotenv()

app = Flask(__name__)

limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=[],
    storage_uri="memory://",
)

DB_PATH = "audit.db"


# ---------------------------------------------------------------------------
# JSON error handlers — Flask returns HTML by default; the React frontend
# needs JSON for every response including errors.
# ---------------------------------------------------------------------------

@app.errorhandler(400)
def bad_request(e):
    return jsonify({"error": str(e)}), 400

@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "not found"}), 404

@app.errorhandler(405)
def method_not_allowed(e):
    return jsonify({"error": "method not allowed"}), 405

@app.errorhandler(429)
def rate_limited(e):
    return jsonify({"error": "rate limit exceeded — try again later"}), 429

@app.errorhandler(500)
def server_error(e):
    return jsonify({"error": "internal server error", "detail": str(e)}), 500


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS submissions (
            content_id       TEXT PRIMARY KEY,
            creator_id       TEXT NOT NULL,
            timestamp        TEXT NOT NULL,
            text_snippet     TEXT,
            llm_score        REAL,
            stylo_score      REAL,
            confidence       REAL,
            attribution      TEXT,
            label_variant    TEXT,
            label_text       TEXT,
            status           TEXT DEFAULT 'classified',
            appeal_reasoning TEXT,
            appeal_timestamp TEXT,
            low_data_warning INTEGER DEFAULT 0
        )
    """)
    conn.commit()
    conn.close()


def db_insert(row: dict):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        INSERT INTO submissions
            (content_id, creator_id, timestamp, text_snippet,
             llm_score, stylo_score, confidence, attribution,
             label_variant, label_text, status, low_data_warning)
        VALUES
            (:content_id, :creator_id, :timestamp, :text_snippet,
             :llm_score, :stylo_score, :confidence, :attribution,
             :label_variant, :label_text, :status, :low_data_warning)
    """, row)
    conn.commit()
    conn.close()


def db_get(content_id: str):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.execute(
        "SELECT * FROM submissions WHERE content_id = ?", (content_id,)
    )
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def db_update_appeal(content_id: str, reasoning: str, ts: str):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        UPDATE submissions
        SET status = 'under_review',
            appeal_reasoning = ?,
            appeal_timestamp = ?
        WHERE content_id = ?
    """, (reasoning, ts, content_id))
    conn.commit()
    conn.close()


def db_all(limit: int = 100):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.execute(
        "SELECT * FROM submissions ORDER BY timestamp DESC LIMIT ?", (limit,)
    )
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/", methods=["GET"])
def index():
    return send_from_directory("templates", "index.html")


@app.route("/submit", methods=["POST"])
@limiter.limit("10 per minute;100 per day")
def submit():
    try:
        body = request.get_json(force=True, silent=True) or {}
        text = (body.get("text") or "").strip()
        creator_id = (body.get("creator_id") or "").strip()

        if not text:
            return jsonify({"error": "text field is required"}), 400
        if not creator_id:
            return jsonify({"error": "creator_id field is required"}), 400

        content_id = str(uuid.uuid4())
        ts = datetime.now(timezone.utc).isoformat()

        llm_result = llm_signal(text)
        llm_score = llm_result["score"]

        stylo_score = stylometric_signal(text)

        word_count = len(words(text))
        confidence, low_data = compute_confidence(llm_score, stylo_score, word_count)

        attribution = attribution_from_confidence(confidence)
        label_variant, label_text = generate_label(confidence)

        db_insert({
            "content_id": content_id,
            "creator_id": creator_id,
            "timestamp": ts,
            "text_snippet": text[:200],
            "llm_score": llm_score,
            "stylo_score": stylo_score,
            "confidence": confidence,
            "attribution": attribution,
            "label_variant": label_variant,
            "label_text": label_text,
            "status": "classified",
            "low_data_warning": int(low_data),
        })

        response = {
            "content_id": content_id,
            "creator_id": creator_id,
            "timestamp": ts,
            "attribution": attribution,
            "confidence": confidence,
            "signals": {
                "llm_score": llm_score,
                "llm_reasoning": llm_result["reasoning"],
                "stylo_score": stylo_score,
            },
            "label_variant": label_variant,
            "label": label_text,
            "status": "classified",
        }
        if low_data:
            response["low_data_warning"] = True

        return jsonify(response), 200

    except Exception as e:
        app.logger.exception("Error in /submit")
        return jsonify({"error": str(e)}), 500


@app.route("/appeal", methods=["POST"])
def appeal():
    try:
        body = request.get_json(force=True, silent=True) or {}
        content_id = (body.get("content_id") or "").strip()
        reasoning = (body.get("creator_reasoning") or "").strip()

        if not content_id:
            return jsonify({"error": "content_id is required"}), 400
        if not reasoning:
            return jsonify({"error": "creator_reasoning is required"}), 400

        row = db_get(content_id)
        if not row:
            return jsonify({"error": "content_id not found"}), 404

        if row["status"] == "under_review":
            return jsonify({"error": "appeal already submitted for this content_id"}), 409

        ts = datetime.now(timezone.utc).isoformat()
        db_update_appeal(content_id, reasoning, ts)

        return jsonify({
            "status": "appeal_received",
            "content_id": content_id,
            "appeal_timestamp": ts,
            "message": (
                "Your appeal has been received and the content has been marked as "
                "'under review'. A human reviewer will assess it shortly."
            ),
        }), 200

    except Exception as e:
        app.logger.exception("Error in /appeal")
        return jsonify({"error": str(e)}), 500


@app.route("/log", methods=["GET"])
def get_log():
    entries = db_all()
    return jsonify({"entries": entries, "count": len(entries)}), 200


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"}), 200


# ---------------------------------------------------------------------------

init_db()  # always run at startup, not just in __main__

if __name__ == "__main__":
    # use_reloader=False avoids the double-init on startup in debug mode
    app.run(debug=True, use_reloader=False, port=5000)
