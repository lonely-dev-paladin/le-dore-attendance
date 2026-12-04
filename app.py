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


def get_section(sid):
    try:
        uuid.UUID(str(sid))
    except ValueError:
        raise ApiError("Section not found.", 404)
    res = db.table("sections").select("*").eq("id", sid).execute()
    if not res.data:
        raise ApiError("Section not found.", 404)
    return res.data[0]


def current_sid():
    """Admin: the section chosen in the session. Public: ?section_id=."""
    sid = request.args.get("section_id") or (
        session.get("section_id") if session.get("admin") else None)
    if not sid:
        raise ApiError("Choose a section first.")
    return get_section(sid)["id"]


def page_section():
    sid = session.get("section_id")
    if not sid:
        return None
    try:
        return get_section(sid)
    except ApiError:
        session.pop("section_id", None)
        return None


def get_member(member_id, sid=None):
    """Every member action starts here: verify the person exists in Supabase."""
    try:
        uuid.UUID(str(member_id))
    except ValueError:
        raise ApiError("Member not found.", 404)
    res = db.table("members").select("*").eq("id", member_id).execute()
    if not res.data or (sid and res.data[0]["section_id"] != sid):
        raise ApiError("Member not found. They may have been removed.", 404)
    return res.data[0]


def get_settings(sid, d, create=True):
    res = (db.table("daily_settings").select("*")
           .eq("section_id", sid).eq("date", d).execute())
    if res.data:
        return res.data[0]
    if not create:
        return None
    return (db.table("daily_settings").insert({"section_id": sid, "date": d})
            .execute().data[0])


def parse_rule(body):
    try:
        reward, ded = int(body["reward_amount"]), int(body["deduction_amount"])
        cutoff = time.fromisoformat(body["cutoff_time"]).strftime("%H:%M")
    except (KeyError, TypeError, ValueError):
        raise ApiError("Check the reward, deduction, and cutoff time values.")
    if reward < 0 or ded < 0:
        raise ApiError("Amounts can't be negative.")
    return reward, ded, cutoff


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
            return redirect(url_for("admin_sections"))
        return render_template("login.html", error="Incorrect username or password."), 401
    return render_template("login.html", error=None)


@app.get("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("index"))


@app.get("/admin/sections")
@admin_required
def admin_sections():
    session.pop("section_id", None)
    secs = db.table("sections").select("*").order("name").execute().data
    counts = {}
    for m in db.table("members").select("section_id").execute().data:
        counts[m["section_id"]] = counts.get(m["section_id"], 0) + 1
    for s in secs:
        s["members"] = counts.get(s["id"], 0)
    return render_template("sections.html", sections=secs, today=today())


@app.get("/admin/section/<sid>")
@admin_required
def enter_section(sid):
    try:
        session["section_id"] = get_section(sid)["id"]
    except ApiError:
        return redirect(url_for("admin_sections"))
    return redirect(url_for("admin_dashboard"))


@app.get("/admin/dashboard")
@admin_required
def admin_dashboard():
    sec = page_section()
    if not sec:
        return redirect(url_for("admin_sections"))
    return render_template("dashboard.html", today=today(), section=sec)


@app.get("/admin/summary")
@admin_required
def admin_summary():
    sec = page_section()
    if not sec:
        return redirect(url_for("admin_sections"))
    d = parse_date(request.args.get("date", today()))
    s = get_settings(sec["id"], d, create=False)
    logs = (db.table("attendance_logs").select("*, members!inner(name, section_id)")
            .eq("date", d).eq("members.section_id", sec["id"]).execute().data)
    present = sorted([l for l in logs if l["status"] == "present"],
                     key=lambda l: l["members"]["name"].lower())
    absent = sorted([l for l in logs if l["status"] == "absent"],
                    key=lambda l: l["members"]["name"].lower())
    return render_template("summary.html", d=d, s=s, present=present, absent=absent, section=sec)

@app.get("/admin/help")
@admin_required
def admin_help():
    return render_template("help.html", section=page_section())


@app.get("/attendance")
@app.get("/attendance/<sid>")
def attendance_page(sid=None):
    section = None
    if sid:
        try:
            section = get_section(sid)
        except ApiError:
            return redirect(url_for("attendance_page"))
    sections = [] if section else db.table("sections").select("id,name").order("name").execute().data
    return render_template("attendance.html", today=today(), section=section, sections=sections)


# ---------- sections API (admin) ----------
@app.post("/api/sections")
@admin_required
def api_add_section():
    name = ((request.json or {}).get("name") or "").strip()
    if not name or len(name) > 60:
        raise ApiError("Enter a section name (up to 60 characters).")
    if db.table("sections").select("id").ilike("name", name).execute().data:
        raise ApiError(f"A section named {name} already exists.", 409)
    return jsonify(db.table("sections").insert({"name": name}).execute().data[0]), 201

@app.delete("/api/sections/<sid>")
@admin_required
def api_delete_section(sid):
    sec = get_section(sid)  # 404 if it doesn't exist
    db.table("sections").delete().eq("id", sec["id"]).execute()
    if session.get("section_id") == sec["id"]:
        session.pop("section_id", None)
    return jsonify(ok=True, name=sec["name"])


@app.post("/api/global-rule")
@admin_required
def api_global_rule():
    body = request.json or {}
    d = parse_date(body.get("date"))
    reward, ded, cutoff = parse_rule(body)
    secs = db.table("sections").select("id").execute().data
    if not secs:
        raise ApiError("Create a section first.")
    settled = {r["section_id"] for r in db.table("daily_settings").select("section_id")
               .eq("date", d).eq("is_settled", True).execute().data}
    rows = [{"section_id": s["id"], "date": d, "reward_amount": reward,
             "deduction_amount": ded, "cutoff_time": cutoff}
            for s in secs if s["id"] not in settled]
    if rows:
        db.table("daily_settings").upsert(rows, on_conflict="section_id,date").execute()
    return jsonify(applied=len(rows), skipped=len(secs) - len(rows))


# ---------- member API (admin) ----------
@app.get("/api/members")
def api_members():
    # Public read: the attendance sheet needs names; balances are only shown on admin UI.
    res = (db.table("members").select("*").eq("section_id", current_sid())
           .order("name").execute())
    if not session.get("admin"):
        return jsonify([{"id": m["id"], "name": m["name"]} for m in res.data])
    return jsonify(res.data)


@app.post("/api/members")
@admin_required
def api_add_member():
    name = ((request.json or {}).get("name") or "").strip()
    if not name or len(name) > 60:
        raise ApiError("Enter a name (up to 60 characters).")
    sid = current_sid()
    dup = (db.table("members").select("id").eq("section_id", sid)
           .ilike("name", name).execute())
    if dup.data:
        raise ApiError(f"{name} is already registered in this section.", 409)
    m = db.table("members").insert({"name": name, "section_id": sid}).execute().data[0]
    return jsonify(m), 201


@app.delete("/api/members/<member_id>")
@admin_required
def api_delete_member(member_id):
    m = get_member(member_id, current_sid())
    db.table("members").delete().eq("id", m["id"]).execute()
    return jsonify(ok=True, name=m["name"])


@app.post("/api/members/<member_id>/currency")
@admin_required
def api_add_currency(member_id):
    m = get_member(member_id, current_sid())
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
    d, sid = parse_date(d), current_sid()
    s = get_settings(sid, d, create=False)
    if s:
        return jsonify({**s, "saved": True})
    return jsonify({"date": d, "reward_amount": 10, "deduction_amount": 5,
                    "cutoff_time": "23:59:00", "is_settled": False, "saved": False})


@app.post("/api/settings/<d>")
@admin_required
def api_save_settings(d):
    d, sid = parse_date(d), current_sid()
    reward, ded, cutoff = parse_rule(request.json or {})
    s = get_settings(sid, d, create=False)
    if s and s["is_settled"]:
        raise ApiError("This date is already settled and can't be changed.", 409)
    row = db.table("daily_settings").upsert(
        {"section_id": sid, "date": d, "reward_amount": reward,
         "deduction_amount": ded, "cutoff_time": cutoff},
        on_conflict="section_id,date").execute().data[0]
    return jsonify(row)


@app.delete("/api/settings/<d>")
@admin_required
def api_delete_settings(d):
    d, sid = parse_date(d), current_sid()
    s = get_settings(sid, d, create=False)
    if not s:
        raise ApiError("No saved attendance for this date.", 404)
    if s["is_settled"]:
        raise ApiError("This date is already settled and can't be deleted.", 409)
    db.table("daily_settings").delete().eq("section_id", sid).eq("date", d).execute()
    return jsonify(ok=True)


# ---------- attendance (public) ----------
@app.get("/api/attendance")
def api_attendance():
    d = parse_date(request.args.get("date", today()))
    sid = current_sid()
    logs = (db.table("attendance_logs").select("checked_in_at, members!inner(name, section_id)")
            .eq("date", d).eq("members.section_id", sid)
            .order("checked_in_at").execute().data)
    s = get_settings(sid, d, create=(d == today()))
    return jsonify(logs=logs, settings=s and {"cutoff_time": s["cutoff_time"],
                   "is_settled": s["is_settled"]})


@app.post("/api/attendance")
def api_check_in():
    m = get_member((request.json or {}).get("member_id"))
    d = today()
    s = get_settings(m["section_id"], d)
    if s["is_settled"] or now() >= cutoff_dt(s):
        raise ApiError("Check-in for today is closed.", 403)
    if (db.table("attendance_logs").select("id").eq("member_id", m["id"])
            .eq("date", d).execute().data):
        raise ApiError(f"{m['name']} is already checked in today.", 409)
    db.table("attendance_logs").insert(
        {"member_id": m["id"], "date": d, "status": "present"}).execute()
    return jsonify(ok=True, name=m["name"]), 201


# ---------- end-of-day settlement ----------
def settle_day(sid, d):
    # Atomic claim: only one run can flip is_settled False -> True for a section+date.
    claim = (db.table("daily_settings").update({"is_settled": True})
             .eq("section_id", sid).eq("date", d).eq("is_settled", False).execute())
    if not claim.data:
        return False
    s = claim.data[0]
    members = db.table("members").select("*").eq("section_id", sid).execute().data
    logged = {}
    if members:
        logged = {l["member_id"]: l for l in db.table("attendance_logs").select("*")
                  .eq("date", d).in_("member_id", [m["id"] for m in members]).execute().data}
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
    app.logger.info("Settled %s / %s", sid, d)
    return True


def settle_due_days():
    try:
        rows = (db.table("daily_settings").select("*").eq("is_settled", False)
                .lte("date", today()).execute().data)
        for s in rows:
            if now() >= cutoff_dt(s):
                settle_day(s["section_id"], s["date"])
    except Exception:
        app.logger.exception("Settlement job failed")


scheduler = BackgroundScheduler(timezone=TZ)
scheduler.add_job(settle_due_days, "interval", minutes=1, max_instances=1,
                  id="settle", coalesce=True)
scheduler.start()

if __name__ == "__main__":
    app.run(debug=True, use_reloader=False)  # reloader would start the scheduler twice