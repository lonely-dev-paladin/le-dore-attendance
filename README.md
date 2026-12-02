# Le Dore Attendance
1. Create a Supabase project and run `schema.sql` in the SQL Editor.
2. `cp .env.example .env` and fill it in (use the **service role** key; it stays server-side).
3. `pip install -r requirements.txt && python app.py` → http://127.0.0.1:5000
Production: `gunicorn -w 1 app:app` (one worker keeps one scheduler; settlement is also guarded by an atomic `is_settled` claim).
