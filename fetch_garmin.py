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
        print(f"Warning: {path} returned HTTP {resp.status_code}: {resp.text[:200]}")
        return None
    return resp.json()


def unwrap_records(payload, preferred_keys=None):
    """Safely extract a list of dict records from Garmin API list or wrapped dict responses."""
    if not payload:
        return []
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in (preferred_keys or []):
            val = payload.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
        for val in payload.values():
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
        return [payload]
    return []


def activity_unique_key(act: dict) -> str:
    if act.get("id"):
        return f"id_{act['id']}"
    d = act.get("date", "")
    dist = round(float(act.get("distance_km") or 0) * 100)
    dur = round(float(act.get("duration_sec") or 0))
    return f"sig_{d}_{dist}_{dur}"


def load_existing_activities(filepath: str) -> list:
    if not os.path.exists(filepath):
        return []
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            old = json.load(f)
        if isinstance(old, dict) and isinstance(old.get("activities"), list):
            return old["activities"]
    except Exception as e:
        print(f"Warning: could not read existing {filepath}: {e}")
    return []


def main():
    token = get_access_token(API_KEY)
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    hkt = timezone(timedelta(hours=8))
    now = datetime.now(hkt)
    end_date = now.strftime("%Y-%m-%d")
    start_7d = (now - timedelta(days=7)).strftime("%Y-%m-%d")

    # 1. Fetch last 180 days of activities in two 90-day chunks to avoid API range limits
    raw_activities = []
    windows = [
        ((now - timedelta(days=90)).strftime("%Y-%m-%d"), end_date),
        ((now - timedelta(days=180)).strftime("%Y-%m-%d"), (now - timedelta(days=91)).strftime("%Y-%m-%d")),
    ]
    for w_start, w_end in windows:
        resp_chunk = safe_get(
            "/activitylist-service/activities/search/activities",
            headers,
            params={"start": 0, "limit": 100, "startDate": w_start, "endDate": w_end},
        )
        raw_activities.extend(unwrap_records(resp_chunk, ["activities", "activityList", "items"]))

    fetched_map = {}
    for a in raw_activities:
        act_type_obj = a.get("activityType")
        act_type = act_type_obj.get("typeKey", "running") if isinstance(act_type_obj, dict) else str(act_type_obj or "running")
        dist_m = float(a.get("distance") or 0)
        dur_s = float(a.get("duration") or a.get("movingDuration") or 0)
        avg_hr = a.get("averageHR")
        max_hr = a.get("maxHR")
        start_local = a.get("startTimeLocal") or a.get("startTimeGMT") or ""
        date_str = start_local[:10] if len(start_local) >= 10 else end_date
        pace_sec = round(dur_s / (dist_m / 1000.0)) if dist_m > 0 else 0

        item = {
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
        }
        fetched_map[activity_unique_key(item)] = item

    # 2. Merge with existing archived records in data/garmin_data.json so historical data is never lost
    out_path = "data/garmin_data.json"
    existing_list = load_existing_activities(out_path)
    merged_map = {}
    for old_item in existing_list:
        if isinstance(old_item, dict):
            merged_map[activity_unique_key(old_item)] = old_item
    merged_map.update(fetched_map)

    activities = sorted(merged_map.values(), key=lambda x: x.get("startTimeLocal") or x.get("date") or "", reverse=True)

    # 3. Fetch last 7 days of daily summaries (Resting HR)
    daily_resp = safe_get(
        "/usersummary-service/v2/dailysummaries",
        headers,
        params={"startDate": start_7d, "endDate": end_date},
    )
    daily_summaries = unwrap_records(daily_resp, ["dailySummaries", "userDailySummaries", "items"])
    rhr = next(
        (
            d.get("restingHeartRate") or d.get("averageRestingHeartRate")
            for d in reversed(daily_summaries)
            if d.get("restingHeartRate") or d.get("averageRestingHeartRate")
        ),
        None,
    )

    if rhr is None:
        for offset in range(3):
            day_str = (now - timedelta(days=offset)).strftime("%Y-%m-%d")
            hr_resp = safe_get("/wellness-service/wellness/dailyHeartRate", headers, params={"date": day_str})
            if isinstance(hr_resp, dict) and hr_resp.get("restingHeartRate"):
                rhr = hr_resp.get("restingHeartRate")
                break

    # 4. Fetch last 7 days of HRV
    hrv_resp = safe_get(f"/hrv-service/hrv/daily/{start_7d}/{end_date}", headers)
    hrv_summaries = unwrap_records(hrv_resp, ["hrvSummaries", "items"])
    latest_hrv = next((h for h in reversed(hrv_summaries) if h.get("lastNightAvg")), {})

    # 5. Fetch last 7 days of VO2 Max
    vo2_resp = safe_get(f"/metrics-service/metrics/maxmet/daily/{start_7d}/{end_date}", headers)
    vo2_list = unwrap_records(vo2_resp, ["maxMetDaily", "items"])
    latest_vo2 = next(
        (
            (v.get("generic") or {}).get("vo2MaxPreciseValue")
            or (v.get("generic") or {}).get("vo2MaxValue")
            for v in reversed(vo2_list)
            if isinstance(v.get("generic"), dict)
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
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"Synced {len(activities)} total archived activities | RHR={rhr} | HRV={latest_hrv.get('lastNightAvg')} | VO2Max={latest_vo2}")


if __name__ == "__main__":
    main()
