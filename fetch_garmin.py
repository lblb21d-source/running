import os
import json
from datetime import datetime, timedelta, timezone
import requests

BASE_URL = "https://personal.connectapi.garmin.com"
API_KEY = os.environ.get("GARMIN_API_KEY", "").strip()

if not API_KEY:
    raise RuntimeError("Missing GARMIN_API_KEY environment variable")


def get_access_token(api_key: str) -> str:
    url = f"{BASE_URL}/personalapitoken-service/personal-api/personal-api-key/token"
    resp = requests.post(url, headers={"Authorization": f"ApiKey {api_key}"}, timeout=20)
    resp.raise_for_status()
    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    token = data.get("access_token") or data.get("token") or resp.text.strip().strip('"')
    if not token:
        raise RuntimeError("Failed to parse access token from Garmin response")
    return token


def safe_get(path: str, headers: dict, params: dict = None):
    resp = requests.get(f"{BASE_URL}{path}", headers=headers, params=params, timeout=25)
    if resp.status_code != 200:
        print(f"Warning: {path} returned HTTP {resp.status_code}")
        return None
    return resp.json()


def main():
    token = get_access_token(API_KEY)
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    hkt = timezone(timedelta(hours=8))
    now = datetime.now(hkt)
    end_date = now.strftime("%Y-%m-%d")
    start_60d = (now - timedelta(days=60)).strftime("%Y-%m-%d")
    start_7d = (now - timedelta(days=7)).strftime("%Y-%m-%d")

    # 1. Fetch last 60 days of activities
    raw_activities = safe_get(
        "/activitylist-service/activities/search/activities",
        headers,
        params={"start": 0, "limit": 60, "startDate": start_60d, "endDate": end_date},
    ) or []

    activities = []
    for a in raw_activities:
        act_type = (a.get("activityType") or {}).get("typeKey", "running")
        dist_m = float(a.get("distance") or 0)
        dur_s = float(a.get("duration") or a.get("movingDuration") or 0)
        avg_hr = a.get("averageHR")
        max_hr = a.get("maxHR")
        start_local = a.get("startTimeLocal") or a.get("startTimeGMT") or ""
        date_str = start_local[:10] if len(start_local) >= 10 else end_date
        pace_sec = round(dur_s / (dist_m / 1000.0)) if dist_m > 0 else 0

        activities.append({
            "id": a.get("activityId"),
            "date": date_str,
            "startTimeLocal": start_local,
            "name": a.get("activityName") or "Garmin Activity",
            "activityName": a.get("activityName") or "Garmin Activity",
            "type": act_type,
            "distance_km": round(dist_m / 1000.0, 2),
            "distance": dist_m,
            "duration_sec": round(dur_s),
            "duration": dur_s,
            "avg_hr": avg_hr,
            "averageHR": avg_hr,
            "max_hr": max_hr,
            "maxHR": max_hr,
            "pace_sec_km": pace_sec,
            "cadence": a.get("averageRunningCadenceInStepsPerMinute"),
            "elevation_gain": a.get("elevationGain"),
            "calories": a.get("calories"),
        })

    # 2. Fetch last 7 days of health summaries (Resting HR, HRV, VO2 Max)
    daily_summaries = safe_get(
        "/usersummary-service/v2/dailysummaries",
        headers,
        params={"startDate": start_7d, "endDate": end_date},
    ) or []
    rhr = next((d.get("restingHeartRate") for d in reversed(daily_summaries) if d.get("restingHeartRate")), None)

    hrv_data = safe_get(f"/hrv-service/hrv/daily/{start_7d}/{end_date}", headers) or {}
    hrv_summaries = (
        hrv_data.get("hrvSummaries")
        if isinstance(hrv_data, dict)
        else (hrv_data if isinstance(hrv_data, list) else [])
    )
    latest_hrv = next((h for h in reversed(hrv_summaries) if h.get("lastNightAvg")), {})

    vo2_data = safe_get(f"/metrics-service/metrics/maxmet/daily/{start_7d}/{end_date}", headers) or []
    vo2_list = vo2_data if isinstance(vo2_data, list) else []
    latest_vo2 = next(
        (
            (v.get("generic") or {}).get("vo2MaxPreciseValue")
            or (v.get("generic") or {}).get("vo2MaxValue")
            for v in reversed(vo2_list)
            if isinstance(v, dict) and v.get("generic")
        ),
        None,
    )

    payload = {
        "synced_at": now.strftime("%Y-%m-%d %H:%M:%S HKT"),
        "health": {
            "resting_hr": rhr,
            "rhr": rhr,
            "hrv_last_night": latest_hrv.get("lastNightAvg"),
            "hrv": latest_hrv.get("lastNightAvg"),
            "hrv_status": latest_hrv.get("status"),
            "vo2_max": latest_vo2,
            "vo2max": latest_vo2,
        },
        "activities": activities,
    }

    os.makedirs("data", exist_ok=True)
    with open("data/garmin_data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"Synced {len(activities)} activities successfully.")


if __name__ == "__main__":
    main()
