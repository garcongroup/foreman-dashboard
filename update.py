#!/usr/bin/env python3
"""Rebuild data.json for the foreman dashboard from Connecteam clock-ins.

Runs every evening on GitHub Actions. Needs the CONNECTEAM_API_KEY secret.
Hours only: nothing here reads or writes dollar figures.
"""
import datetime as dt
import json
import os
import sys
import urllib.request
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
TZ = ZoneInfo("Australia/Sydney")
API = "https://api.connecteam.com"


def get(path, key):
    req = urllib.request.Request(API + path, headers={"X-API-KEY": key, "Accept": "application/json", "User-Agent": "garcon-foreman-dashboard/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def level_for(title, cfg):
    t = (title or "").upper()
    for lv in cfg["levels"]:
        if any(m.upper() in t for m in lv["match"]):
            return lv["level"]
    return None


def main():
    key = os.environ.get("CONNECTEAM_API_KEY", "").strip()
    if not key:
        sys.exit("CONNECTEAM_API_KEY is not set")
    cfg = json.loads((ROOT / "config.json").read_text())

    # Level sub-jobs (deleted ones too, so old clock-ins still land in the right level).
    jobs = get("/jobs/v1/jobs?limit=200", key)["data"]["jobs"]
    sub_title = {}
    for j in jobs:
        if j["jobId"] == cfg["connecteam_job_id"]:
            for s in j.get("subJobs", []):
                sub_title[s["jobId"]] = s["title"]

    today = dt.datetime.now(TZ).date()
    start = dt.date.fromisoformat(cfg["job_start_date"])
    hours = defaultdict(float)          # level -> hours
    weekly = defaultdict(float)         # (level, monday) -> hours
    open_shifts = 0

    # Ask in 28-day windows so long jobs don't hit the API's range limit.
    a = start
    while a <= today:
        b = min(a + dt.timedelta(days=27), today)
        data = get(f"/time-clock/v1/time-clocks/{cfg['time_clock_id']}/time-activities"
                   f"?startDate={a}&endDate={b}", key)["data"]["timeActivitiesByUsers"]
        for u in data:
            for s in u.get("shifts", []):
                if s.get("jobId") != cfg["connecteam_job_id"]:
                    continue
                if not s.get("end"):
                    open_shifts += 1          # still clocked in: counts once they clock out
                    continue
                t0, t1 = s["start"]["timestamp"], s["end"]["timestamp"]
                day = dt.datetime.fromtimestamp(t0, TZ).date()
                if not (a <= day <= b):
                    continue                  # shifts can show in two windows; count once
                h = max(0.0, (t1 - t0) / 3600)
                lvl = level_for(sub_title.get(s.get("subJobId")), cfg) or cfg["unassigned_level"]
                hours[lvl] += h
                weekly[(lvl, day - dt.timedelta(days=day.weekday()))] += h
        a = b + dt.timedelta(days=1)

    this_monday = today - dt.timedelta(days=today.weekday())
    last_monday = this_monday - dt.timedelta(days=7)
    warn = cfg["warning_point"]

    def status(used, budget):
        if used <= 0:
            return "Not started"
        if used > budget:
            return "Over hours"
        if used / budget >= warn:
            return "Getting close"
        return "On track"

    rows = []
    for i, lv in enumerate(cfg["levels"], 1):
        crew = hours.get(lv["level"], 0.0)
        extra = float(lv.get("extra_hours") or 0)
        used = crew + extra
        budget = float(lv["budget_hours"])
        rows.append({
            "level": lv["level"], "order": i,
            "budget_hours": round(budget, 1), "hours_used": round(used, 1),
            "crew_hours": round(crew, 1), "other_hours": round(extra, 1),
            "hours_left": round(budget - used, 1),
            "pct_used": round(used / budget, 4) if budget else None,
            "hours_this_week": round(weekly.get((lv["level"], this_monday), 0.0), 1),
            "hours_last_week": round(weekly.get((lv["level"], last_monday), 0.0), 1),
            "status": status(used, budget),
        })
    tb = sum(r["budget_hours"] for r in rows)
    tu = sum(r["hours_used"] for r in rows)
    rows.append({
        "level": "TOTAL", "order": len(rows) + 1,
        "budget_hours": round(tb, 1), "hours_used": round(tu, 1),
        "crew_hours": round(sum(r["crew_hours"] for r in rows), 1),
        "other_hours": round(sum(r["other_hours"] for r in rows), 1),
        "hours_left": round(tb - tu, 1), "pct_used": round(tu / tb, 4) if tb else None,
        "hours_this_week": round(sum(r["hours_this_week"] for r in rows), 1),
        "hours_last_week": round(sum(r["hours_last_week"] for r in rows), 1),
        "status": status(tu, tb),
    })

    weeks = [this_monday - dt.timedelta(days=7 * k) for k in range(7, -1, -1)]
    week_rows = [{"week": str(w), "hours": round(sum(v for (l, m), v in weekly.items() if m == w), 1)} for w in weeks]

    out = {
        "job": cfg["job_name"],
        "updated_at": dt.datetime.now(TZ).isoformat(timespec="minutes"),
        "still_clocked_in": open_shifts,
        "levels": rows,
        "weeks": week_rows,
    }
    (ROOT / "data.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(f"Updated: {tu:.1f} of {tb:.1f} hours used")


if __name__ == "__main__":
    main()
