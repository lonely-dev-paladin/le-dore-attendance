import os, hmac, uuid
from datetime import datetime, date, time
from functools import wraps
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
from flask import (Flask, jsonify, redirect, render_template, request,
                   session, url_for)
from supabase import create_client
from werkzeug.exceptions import HTTPException

load_dotenv()
TZ = ZoneInfo(os.getenv("APP_TIMEZONE", "Asia/Manila"))
app = Flask(__name__)
app.secret_key = os.environ["FLASK_SECRET_KEY"]
db = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])


# ---------- helpers ----------
class ApiError(Exception):
    def __init__(self, msg, code=400):
        self.msg, self.code = msg, code


@app.errorhandler(ApiError)
def handle_api_error(e):
    return jsonify(error=e.msg), e.code


@app.errorhandler(Exception)
def handle_any(e):
    if isinstance(e, HTTPException):
        if request.path.startswith("/api/"):
            return jsonify(error=e.description), e.code
        return e
    app.logger.exception(e)
    if request.path.startswith("/api/"):
        return jsonify(error="Unexpected server error. Please try again."), 500
    return "Server error", 500


def now():
    return datetime.now(TZ)


def today():
    return now().date().isoformat()


def parse_date(s):
    try:
        return date.fromisoformat(s).isoformat()
    except (TypeError, ValueError):
        raise ApiError("Invalid date. Use YYYY-MM-DD.")


def get_member(member_id):
    """Every member action starts here: verify the person exists in Supabase."""
    try:
        uuid.UUID(str(member_id))
    except ValueError:
        raise ApiError("Member not found.", 404)
    res = db.table("members").select("*").eq("id", member_id).execute()
    if not res.data:
        raise ApiError("Member not found. They may have been removed.", 404)
    return res.data[0]


def get_settings(d, create=True):
    res = db.table("daily_settings").select("*").eq("date", d).execute()
    if res.data:
        return res.data[0]
    if not create:
        return None
    return db.table("daily_settings").insert({"date": d}).execute().data[0]


def cutoff_dt(s):
    t = time.fromisoformat(s["cutoff_time"])
    return datetime.combine(date.fromisoformat(s["date"]), t, tzinfo=TZ)


def admin_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if not session.get("admin"):
            if request.path.startswith("/api/"):
                return jsonify(error="Admin login required."), 401
            return redirect(url_for("admin_login"))
        return f(*a, **kw)
    return wrapper


# ---------- pages ----------
@app.get("/")
def index():
    return render_template("index.html")


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        u, p = request.form.get("username", ""), request.form.get("password", "")
        ok_u = hmac.compare_digest(u, os.environ["ADMIN_USERNAME"])
        ok_p = hmac.compare_digest(p, os.environ["ADMIN_PASSWORD"])
        if ok_u and ok_p:
            session["admin"] = True
            return redirect(url_for("admin_dashboard"))
        return render_template("login.html", error="Incorrect username or password."), 401
    return render_template("login.html", error=None)


@app.get("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("index"))


@app.get("/admin/dashboard")
@admin_required
def admin_dashboard():
    return render_template("dashboard.html", today=today())


@app.get("/admin/summary")
@admin_required
def admin_summary():
    d = parse_date(request.args.get("date", today()))
    s = get_settings(d, create=False)
    logs = (db.table("attendance_logs").select("*, members(name)")
            .eq("date", d).execute().data)
    present = sorted([l for l in logs if l["status"] == "present"],
                     key=lambda l: l["members"]["name"].lower())
    absent = sorted([l for l in logs if l["status"] == "absent"],
                    key=lambda l: l["members"]["name"].lower())
    return render_template("summary.html", d=d, s=s, present=present, absent=absent)


@app.get("/attendance")
def attendance_page():
    return render_template("attendance.html", today=today())


# ---------- member API (admin) ----------
@app.get("/api/members")
def api_members():
    # Public read: the attendance sheet needs names; balances are only shown on admin UI.
    res = db.table("members").select("*").order("name").execute()
    if not session.get("admin"):
        return jsonify([{"id": m["id"], "name": m["name"]} for m in res.data])
    return jsonify(res.data)


@app.post("/api/members")
@admin_required
def api_add_member():
    name = ((request.json or {}).get("name") or "").strip()
    if not name or len(name) > 60:
        raise ApiError("Enter a name (up to 60 characters).")
    dup = db.table("members").select("id").ilike("name", name).execute()
    if dup.data:
        raise ApiError(f"{name} is already registered.", 409)
    m = db.table("members").insert({"name": name}).execute().data[0]
    return jsonify(m), 201


@app.delete("/api/members/<member_id>")
@admin_required
def api_delete_member(member_id):
    m = get_member(member_id)
    db.table("members").delete().eq("id", m["id"]).execute()
    return jsonify(ok=True, name=m["name"])


@app.post("/api/members/<member_id>/currency")
@admin_required
def api_add_currency(member_id):
    m = get_member(member_id)
    try:
        amount = int((request.json or {}).get("amount"))
    except (TypeError, ValueError):
        raise ApiError("Amount must be a whole number.")
    if amount <= 0:
        raise ApiError("Amount must be greater than 0.")
    new = m["diamonds"] + amount
    db.table("members").update({"diamonds": new}).eq("id", m["id"]).execute()
    return jsonify(ok=True, name=m["name"], diamonds=new)


# ---------- daily settings (admin) ----------
@app.get("/api/settings/<d>")
@admin_required
def api_get_settings(d):
    d = parse_date(d)
    s = get_settings(d, create=False)
    if s:
        return jsonify({**s, "saved": True})
    return jsonify({"date": d, "reward_amount": 10, "deduction_amount": 5,
                    "cutoff_time": "23:59:00", "is_settled": False, "saved": False})


@app.post("/api/settings/<d>")
@admin_required
def api_save_settings(d):
    d, body = parse_date(d), request.json or {}
    s = get_settings(d)  # creates the row if missing, then we overwrite it below
    if s["is_settled"]:
        raise ApiError("This date is already settled and can't be changed.", 409)
    try:
        reward, ded = int(body["reward_amount"]), int(body["deduction_amount"])
        cutoff = time.fromisoformat(body["cutoff_time"]).strftime("%H:%M")
    except (KeyError, TypeError, ValueError):
        raise ApiError("Check the reward, deduction, and cutoff time values.")
    if reward < 0 or ded < 0:
        raise ApiError("Amounts can't be negative.")
    res = db.table("daily_settings").update(
        {"reward_amount": reward, "deduction_amount": ded, "cutoff_time": cutoff}
    ).eq("date", d).execute()
    return jsonify(res.data[0])


@app.delete("/api/settings/<d>")
@admin_required
def api_delete_settings(d):
    d = parse_date(d)
    s = get_settings(d, create=False)
    if not s:
        raise ApiError("No saved rule for this date.", 404)
    if s["is_settled"]:
        raise ApiError("This date is already settled and can't be deleted.", 409)
    db.table("daily_settings").delete().eq("date", d).execute()
    return jsonify(ok=True)


# ---------- attendance (public) ----------
@app.get("/api/attendance")
def api_attendance():
    d = parse_date(request.args.get("date", today()))
    logs = (db.table("attendance_logs").select("checked_in_at, members(name)")
            .eq("date", d).order("checked_in_at").execute().data)
    s = get_settings(d, create=(d == today()))
    return jsonify(logs=logs, settings=s and {"cutoff_time": s["cutoff_time"],
                   "is_settled": s["is_settled"]})


@app.post("/api/attendance")
def api_check_in():
    m = get_member((request.json or {}).get("member_id"))
    d = today()
    s = get_settings(d)
    if s["is_settled"] or now() >= cutoff_dt(s):
        raise ApiError("Check-in for today is closed.", 403)
    if (db.table("attendance_logs").select("id").eq("member_id", m["id"])
            .eq("date", d).execute().data):
        raise ApiError(f"{m['name']} is already checked in today.", 409)
    db.table("attendance_logs").insert(
        {"member_id": m["id"], "date": d, "status": "present"}).execute()
    return jsonify(ok=True, name=m["name"]), 201


# ---------- ping (public) ----------
@app.get("/health")
def health():
    return "ok", 200


# ---------- end-of-day settlement ----------
def settle_day(d):
    # Atomic claim: only one run can flip is_settled False -> True for a date.
    claim = (db.table("daily_settings").update({"is_settled": True})
             .eq("date", d).eq("is_settled", False).execute())
    if not claim.data:
        return False
    s = claim.data[0]
    members = db.table("members").select("*").execute().data
    logged = {l["member_id"]: l for l in
              db.table("attendance_logs").select("*").eq("date", d).execute().data}
    for m in members:
        log = logged.get(m["id"])
        if log:
            bal = m["diamonds"] + s["reward_amount"]
            db.table("members").update(
                {"diamonds": bal, "day_streak": m["day_streak"] + 1}
            ).eq("id", m["id"]).execute()
            db.table("attendance_logs").update(
                {"diamonds_delta": s["reward_amount"], "balance_after": bal}
            ).eq("id", log["id"]).execute()
        else:
            delta = -min(s["deduction_amount"], m["diamonds"])  # balance never < 0
            bal = m["diamonds"] + delta
            db.table("members").update(
                {"diamonds": bal, "day_streak": 0,
                 "total_absents": m["total_absents"] + 1}
            ).eq("id", m["id"]).execute()
            db.table("attendance_logs").insert(
                {"member_id": m["id"], "date": d, "status": "absent",
                 "diamonds_delta": delta, "balance_after": bal}).execute()
    app.logger.info("Settled %s", d)
    return True


def settle_due_days():
    try:
        rows = (db.table("daily_settings").select("*").eq("is_settled", False)
                .lte("date", today()).execute().data)
        for s in rows:
            if now() >= cutoff_dt(s):
                settle_day(s["date"])
    except Exception:
        app.logger.exception("Settlement job failed")


scheduler = BackgroundScheduler(timezone=TZ)
scheduler.add_job(settle_due_days, "interval", minutes=1, max_instances=1,
                  id="settle", coalesce=True)
scheduler.start()

if __name__ == "__main__":
    app.run(debug=True, use_reloader=False)  # reloader would start the scheduler twice