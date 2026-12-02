-- Run in Supabase: SQL Editor
create extension if not exists "pgcrypto";

create table members (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  diamonds integer not null default 0 check (diamonds >= 0),
  day_streak integer not null default 0,
  total_absents integer not null default 0,
  created_at timestamptz default now()
);
create unique index members_name_ci on members (lower(name));

create table daily_settings (
  date date primary key,
  reward_amount integer not null default 10 check (reward_amount >= 0),
  deduction_amount integer not null default 5 check (deduction_amount >= 0),
  cutoff_time time not null default '23:59',
  is_settled boolean not null default false
);

create table attendance_logs (
  id uuid primary key default gen_random_uuid(),
  member_id uuid not null references members(id) on delete cascade,
  date date not null,
  status text not null default 'present' check (status in ('present','absent')),
  diamonds_delta integer,          -- filled in at settlement
  balance_after integer,           -- filled in at settlement
  checked_in_at timestamptz default now(),
  unique (member_id, date)
);
create index on attendance_logs (date);
