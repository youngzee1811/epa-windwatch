from pathlib import Path
import re
import json
import requests
import pandas as pd
import xml.etree.ElementTree as ET
import smtplib
import time
from email.message import EmailMessage
from datetime import datetime, timedelta, timezone

BOM_PUBLIC_FORECAST_XML_URL = "https://www.bom.gov.au/fwo/IDN11060.xml"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
HEADERS = {"User-Agent": "EPA-WindWatch-local-prototype/0.6"}
TIMEOUT = 30


def _first_nonblank(series):
    vals = series.dropna().astype(str).str.strip()
    vals = vals[vals.ne("") & vals.str.lower().ne("nan")]
    return vals.iloc[0] if len(vals) else ""


def _join_unique(series):
    vals = sorted({str(v).strip() for v in series.dropna() if str(v).strip() and str(v).lower() != "nan"})
    return "; ".join(vals)


def load_licence_register(path):
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Licence spreadsheet not found: {path}")
    raw = pd.read_excel(path, engine="openpyxl")
    prepared_cols = ["EPL", "Licence Holder", "Premise Name", "Premise Address", "Premises Suburb", "Premises Postcode", "Local Govt Area", "Activities", "Review Due Date", "Issued date"]
    if all(c in raw.columns for c in prepared_cols):
        grouped = raw.copy()
        epl_col, holder_col, name_col = "EPL", "Licence Holder", "Premise Name"
        address_col, suburb_col, postcode_col = "Premise Address", "Premises Suburb", "Premises Postcode"
        lga_col, activity_col = "Local Govt Area", "Activities"
        review_col, issued_col = "Review Due Date", "Issued date"
    else:
        required = ["EPL", "Licence Holder", "Premise Name", "Premise Address", "State Code", "Suburb.1", "Postcode.1", "Local Govt Area", "Fee based activity", "Review Due Date", "Issued date"]
        missing = [c for c in required if c not in raw.columns]
        if missing:
            raise ValueError(f"Spreadsheet is missing expected columns: {missing}")
        nsw = raw[raw["State Code"].astype(str).str.upper().str.strip().eq("NSW")].copy()
        grouped = nsw.groupby("EPL", dropna=False).agg({"Licence Holder": _first_nonblank, "Premise Name": _first_nonblank, "Premise Address": _first_nonblank, "Suburb.1": _first_nonblank, "Postcode.1": _first_nonblank, "Local Govt Area": _first_nonblank, "Fee based activity": _join_unique, "Review Due Date": "max", "Issued date": "min"}).reset_index()
        epl_col, holder_col, name_col = "EPL", "Licence Holder", "Premise Name"
        address_col, suburb_col, postcode_col = "Premise Address", "Suburb.1", "Postcode.1"
        lga_col, activity_col = "Local Govt Area", "Fee based activity"
        review_col, issued_col = "Review Due Date", "Issued date"

    out = pd.DataFrame({
        "epl": grouped[epl_col].astype(str), "licence_holder": grouped[holder_col],
        "premises_name": grouped[name_col], "street_address": grouped[address_col],
        "suburb": grouped[suburb_col], "postcode": grouped[postcode_col].astype(str).str.replace(r"\.0$", "", regex=True),
        "lga": grouped[lga_col], "activities": grouped[activity_col],
        "review_due_date": grouped[review_col], "issued_date": grouped[issued_col],
    })

    def build_full_address(row):
        street = str(row["street_address"]).strip() if pd.notna(row["street_address"]) else ""
        suburb = str(row["suburb"]).strip() if pd.notna(row["suburb"]) else ""
        postcode = str(row["postcode"]).strip() if pd.notna(row["postcode"]) else ""
        address = re.sub(r"\s+", " ", street).strip(" ,")
        if suburb and suburb.casefold() not in address.casefold():
            address = ", ".join(x for x in [address, suburb] if x)
        if postcode and postcode not in address:
            address = ", ".join(x for x in [address, postcode] if x)
        address = re.sub(r",?\s*NSW\b", "", address, flags=re.IGNORECASE).strip(" ,")
        return ", ".join(x for x in [address, "NSW", "Australia"] if x)

    out["full_address"] = out.apply(build_full_address, axis=1)
    out["source_status_note"] = "Present in supplied full list of licences issued; current status not independently verified"
    out["lat"] = pd.NA
    out["lon"] = pd.NA
    return out.sort_values("epl").reset_index(drop=True)


def load_bom_public_forecast_text():
    response = requests.get(BOM_PUBLIC_FORECAST_XML_URL, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    root = ET.fromstring(response.content)
    def lname(tag):
        return tag.rsplit("}", 1)[-1].lower()
    rows = []
    for area in root.iter():
        if lname(area.tag) != "area":
            continue
        attrs = {k.lower(): v for k, v in area.attrib.items()}
        area_name = attrs.get("description") or attrs.get("aac") or "NSW forecast area"
        aac = attrs.get("aac", "")
        for period in list(area):
            if lname(period.tag) != "forecast-period":
                continue
            pattrs = {k.lower(): v for k, v in period.attrib.items()}
            texts = []
            for node in period.iter():
                if lname(node.tag) == "text" and node.text and node.text.strip():
                    typ = next((v for k, v in node.attrib.items() if k.lower() == "type"), "forecast")
                    texts.append((typ, node.text.strip()))
            forecast = " ".join(dict.fromkeys(t for typ, t in texts if typ.lower() in ("forecast", "precis")))
            if not forecast:
                forecast = " ".join(dict.fromkeys(t for _, t in texts))
            if forecast:
                rows.append({"Forecast area": area_name, "AAC": aac, "Start": pattrs.get("start-time-local", pattrs.get("start-time-utc", "")), "End": pattrs.get("end-time-local", pattrs.get("end-time-utc", "")), "Forecast": forecast})
    if not rows:
        raise RuntimeError("BoM feed was retrieved but no forecast periods were parsed.")
    return pd.DataFrame(rows).drop_duplicates()


def _address_parts(street_address, suburb, postcode):
    """Parse common NSW register address formats into NSW Address Location fields."""
    source = street_address
    if source is None or pd.isna(source) or not str(source).strip():
        source = ""
    raw = re.sub(r"\s+", " ", str(source)).strip(" ,")
    raw = re.sub(r"\bNSW\b.*$", "", raw, flags=re.IGNORECASE).strip(" ,")
    raw = re.sub(r"\b\d{4}\b", "", raw).strip(" ,")
    # Keep the street component before any comma; locality is supplied separately.
    street = raw.split(",", 1)[0].strip()
    street = re.sub(r"^(OFF|OPPOSITE|NEAR|CNR|CORNER OF)\s+", "", street, flags=re.IGNORECASE)
    street = re.sub(r"\s+", " ", street).strip()
    house = ""
    m = re.match(r"^(\d+[A-Za-z]?(?:-\d+[A-Za-z]?)?)\s+(.+)$", street)
    if m:
        house, street = m.group(1), m.group(2)
    road_types = {
        "ROAD":"Road", "RD":"Road", "STREET":"Street", "ST":"Street", "AVENUE":"Avenue", "AVE":"Avenue",
        "DRIVE":"Drive", "DR":"Drive", "HIGHWAY":"Highway", "HWY":"Highway", "PARADE":"Parade", "PDE":"Parade",
        "BOULEVARD":"Boulevard", "BLVD":"Boulevard", "CRESCENT":"Crescent", "CRES":"Crescent", "CCT":"Circuit",
        "CIRCUIT":"Circuit", "COURT":"Court", "CT":"Court", "LANE":"Lane", "LN":"Lane", "PLACE":"Place",
        "PL":"Place", "TERRACE":"Terrace", "TCE":"Terrace", "WAY":"Way", "TRACK":"Track", "TRAIL":"Trail",
        "HIGHWAY":"Highway", "ESPLANADE":"Esplanade", "ESP":"Esplanade", "PARADE":"Parade"
    }
    words = street.split()
    road_type = ""
    if words and words[-1].upper().rstrip(".") in road_types:
        road_type = road_types[words[-1].upper().rstrip(".")]
        words = words[:-1]
    road_name = " ".join(words).strip()
    return house, road_name, road_type, re.sub(r"\s+", " ", str(suburb or "")).strip(" ,"), re.sub(r"\.0$", "", str(postcode or "")).strip()


def geocode_address(address, premises_name="", street_address="", suburb="", postcode=""):
    """Resolve an NSW address using the NSW Government Address Location Service."""
    url = "https://mapsq.six.nsw.gov.au/services/public/Address_Location"
    candidate_address = street_address
    if candidate_address is None or pd.isna(candidate_address) or not str(candidate_address).strip():
        candidate_address = address
    house, road, road_type, locality, postal = _address_parts(candidate_address, suburb, postcode)
    if not road:
        raise ValueError("The street/road name could not be identified from this address.")
    params = {"roadName": road, "projection": "EPSG:4326"}
    if house:
        params["houseNumber"] = house
    if road_type:
        params["roadType"] = road_type
    if locality:
        params["suburb"] = locality
    if postal:
        params["postCode"] = postal
    if not locality and not postal:
        raise ValueError("A suburb or postcode is required for the NSW address lookup.")
    response = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    result = payload.get("addressResult", {})
    addresses = result.get("addresses", []) or []
    if not addresses:
        raise ValueError(result.get("errMsg") or "No matching NSW address was returned.")
    # Prefer an exact house-number match and the requested locality/postcode.
    def rank(item):
        score = 0
        if house and str(item.get("houseNumberString", "")).casefold() == house.casefold(): score += 4
        if locality and str(item.get("suburbName", "")).casefold() == locality.casefold(): score += 2
        if postal and str(item.get("postCode", "")) == postal: score += 2
        if road.casefold() == str(item.get("roadName", "")).casefold(): score += 2
        return score
    match = sorted(addresses, key=rank, reverse=True)[0]
    point = match.get("addressPoint") or {}
    lat, lon = point.get("centreY"), point.get("centreX")
    if lat is None or lon is None:
        raise ValueError("The NSW service returned an address without coordinates.")
    exact_number = bool(house and str(match.get("houseNumberString", "")).casefold() == house.casefold())
    confidence = "High — street address match" if exact_number else "Medium — road/locality match; site entrance may differ"
    return {"lat": float(lat), "lon": float(lon), "matched_address": match.get("shortAddressString") or match.get("addressString", ""), "confidence": confidence, "match_type": match.get("addressType", ""), "search_method": "; ".join(result.get("searchMethod", {}).get("methodDescriptions", []))}



def geocode_with_fallback(address, premises_name="", street_address="", suburb="", postcode="", google_api_key=""):
    """Try NSW SIX Address Location first, then Google Geocoding if configured."""
    errors = []
    try:
        result = geocode_address(address, premises_name, street_address, suburb, postcode)
        result["geocode_source"] = "NSW SIX Address Location"
        return result
    except Exception as exc:
        errors.append(f"NSW SIX: {exc}")
    if google_api_key:
        query = ", ".join(x for x in [str(street_address or address or "").strip(), str(suburb or "").strip(), str(postcode or "").strip(), "NSW", "Australia"] if x and x.lower() != "nan")
        response = requests.get("https://maps.googleapis.com/maps/api/geocode/json", params={"address": query, "key": google_api_key, "region": "au"}, headers=HEADERS, timeout=TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        results = payload.get("results", [])
        if results and payload.get("status") == "OK":
            best = results[0]
            loc = best.get("geometry", {}).get("location", {})
            if "lat" in loc and "lng" in loc:
                expiry = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
                return {"lat": float(loc["lat"]), "lon": float(loc["lng"]), "matched_address": best.get("formatted_address", query), "confidence": "Google result — officer verification recommended", "match_type": ", ".join(best.get("types", [])), "search_method": "Google Geocoding API fallback", "geocode_source": "Google Geocoding API", "coordinate_expires_at": expiry}
        errors.append(f"Google Geocoding: {payload.get('status', 'no result')} — {payload.get('error_message', 'No matching address')}")
    raise ValueError("; ".join(errors) + (". Add a Google Geocoding API key in Streamlit secrets to enable Google fallback." if not google_api_key else ""))


def send_alert_email(alert_rows, smtp_config):
    """Send a compact alert email. Returns True on successful SMTP delivery."""
    required = ["host", "port", "username", "password", "sender", "recipient"]
    missing = [k for k in required if not smtp_config.get(k)]
    if missing:
        raise ValueError("Email settings missing: " + ", ".join(missing))
    msg = EmailMessage()
    msg["Subject"] = f"EPA WindWatch: {len(alert_rows)} new wind alert(s)"
    msg["From"] = smtp_config["sender"]
    msg["To"] = smtp_config["recipient"]
    cols = [c for c in ["EPL", "Premises", "Suburb", "Forecast time (Sydney)", "Wind speed (km/h)", "Wind gust (km/h)", "Wind direction (°)", "Alert triggered by"] if c in alert_rows.columns]
    msg.set_content("New forecast threshold exceedances were detected by EPA WindWatch.\n\n" + alert_rows[cols].to_string(index=False) + "\n\nThese are forecast screening alerts, not findings of environmental harm or licence non-compliance.")
    with smtplib.SMTP(smtp_config["host"], int(smtp_config["port"]), timeout=30) as server:
        server.starttls()
        server.login(smtp_config["username"], smtp_config["password"])
        server.send_message(msg)
    return True

def fetch_wind_forecast(latitude, longitude, wind_threshold, gust_threshold, retries=3):
    """Fetch 72-hour hourly wind forecasts with bounded retries and backoff."""
    params = {
        "latitude": float(latitude), "longitude": float(longitude),
        "hourly": "wind_speed_10m,wind_gusts_10m,wind_direction_10m",
        "forecast_hours": 72, "timezone": "Australia/Sydney", "wind_speed_unit": "kmh",
    }
    last_error = None
    for attempt in range(retries + 1):
        try:
            response = requests.get(OPEN_METEO_URL, params=params, headers=HEADERS, timeout=(10, 45))
            if response.status_code in (429, 500, 502, 503, 504):
                response.raise_for_status()
            response.raise_for_status()
            payload = response.json()
            hourly = payload.get("hourly", {})
            required = ["time", "wind_speed_10m", "wind_gusts_10m", "wind_direction_10m"]
            if any(k not in hourly for k in required):
                raise RuntimeError("Forecast response did not include all requested wind fields.")
            rows = []
            for i, stamp in enumerate(hourly["time"]):
                speed, gust = hourly["wind_speed_10m"][i], hourly["wind_gusts_10m"][i]
                direction = hourly["wind_direction_10m"][i]
                if speed is None or gust is None:
                    continue
                speed_hit, gust_hit = float(speed) >= float(wind_threshold), float(gust) >= float(gust_threshold)
                if speed_hit or gust_hit:
                    triggers = []
                    if speed_hit: triggers.append("Wind speed")
                    if gust_hit: triggers.append("Wind gust")
                    rows.append({"Forecast time (Sydney)": stamp, "Wind speed (km/h)": round(float(speed), 1),
                                 "Wind gust (km/h)": round(float(gust), 1), "Wind direction (°)": direction,
                                 "Alert triggered by": " + ".join(triggers)})
            return pd.DataFrame(rows), payload.get("timezone", "Australia/Sydney"), payload.get("latitude"), payload.get("longitude")
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            last_error = exc
            if attempt < retries:
                # 1, 2, then 4 seconds; no aggressive retry storm.
                time.sleep(2 ** attempt)
    raise RuntimeError(f"Open-Meteo request failed after {retries + 1} attempts: {last_error}")


def _alerts_from_hourly(payload, wind_threshold, gust_threshold):
    hourly = payload.get("hourly", {})
    required = ["time", "wind_speed_10m", "wind_gusts_10m", "wind_direction_10m"]
    if any(k not in hourly for k in required):
        raise RuntimeError("Forecast response did not include all requested wind fields.")
    rows = []
    for i, stamp in enumerate(hourly["time"]):
        speed, gust = hourly["wind_speed_10m"][i], hourly["wind_gusts_10m"][i]
        direction = hourly["wind_direction_10m"][i]
        if speed is None or gust is None:
            continue
        speed_hit = float(speed) >= float(wind_threshold)
        gust_hit = float(gust) >= float(gust_threshold)
        if speed_hit or gust_hit:
            triggers = []
            if speed_hit: triggers.append("Wind speed")
            if gust_hit: triggers.append("Wind gust")
            rows.append({"Forecast time (Sydney)": stamp, "Wind speed (km/h)": round(float(speed), 1),
                         "Wind gust (km/h)": round(float(gust), 1), "Wind direction (°)": direction,
                         "Alert triggered by": " + ".join(triggers)})
    return pd.DataFrame(rows)


def fetch_wind_forecasts_batch(locations, wind_threshold, gust_threshold, retries=3):
    """Fetch up to 50 distinct locations in one Open-Meteo call; return {coordinate: alerts_df}."""
    locations = [(float(lat), float(lon)) for lat, lon in locations]
    if not locations:
        return {}
    if len(locations) > 50:
        raise ValueError("A forecast batch may contain at most 50 locations.")
    params = {
        "latitude": ",".join(f"{lat:.5f}" for lat, _ in locations),
        "longitude": ",".join(f"{lon:.5f}" for _, lon in locations),
        "hourly": "wind_speed_10m,wind_gusts_10m,wind_direction_10m",
        "forecast_hours": 72, "timezone": "Australia/Sydney", "wind_speed_unit": "kmh",
    }
    last_error = None
    for attempt in range(retries + 1):
        try:
            response = requests.get(OPEN_METEO_URL, params=params, headers=HEADERS, timeout=(10, 60))
            response.raise_for_status()
            payload = response.json()
            payloads = payload if isinstance(payload, list) else [payload]
            if len(payloads) != len(locations):
                raise RuntimeError(f"Open-Meteo returned {len(payloads)} location result(s) for {len(locations)} requested locations.")
            output = {}
            for requested, item in zip(locations, payloads):
                # Keep the exact requested key; returned coordinates may be grid-snapped.
                output[requested] = _alerts_from_hourly(item, wind_threshold, gust_threshold)
            return output
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"Open-Meteo batch failed after {retries + 1} attempts: {last_error}")

PURPLEAIR_SENSORS_URL = "https://api.purpleair.com/v1/sensors"


def fetch_purpleair_sensors(api_key, max_age=604800, timeout=45):
    """Fetch public outdoor PurpleAir sensors across mainland NSW."""
    if not api_key or not str(api_key).strip():
        raise ValueError("PurpleAir API key is not configured in Streamlit Secrets.")
    fields = "sensor_index,name,latitude,longitude,pm2.5_atm,last_seen"
    params = {
        "fields": fields, "location_type": 0, "max_age": int(max_age),
        "nwlat": -28.0, "nwlng": 140.9, "selat": -37.7, "selng": 154.0,
    }
    headers = {"X-API-Key": str(api_key).strip(), **HEADERS}
    response = requests.get(PURPLEAIR_SENSORS_URL, params=params, headers=headers, timeout=(10, timeout))
    if response.status_code == 401:
        raise RuntimeError("PurpleAir rejected the API key (HTTP 401). Check that it is a READ key.")
    if response.status_code == 403:
        raise RuntimeError("PurpleAir denied this request (HTTP 403). Check key permissions and API points allowance.")
    if response.status_code == 429:
        raise RuntimeError("PurpleAir rate/points limit reached (HTTP 429). Try again later.")
    response.raise_for_status()
    payload = response.json()
    if payload.get("error"):
        raise RuntimeError(str(payload["error"]))
    returned_fields, data = payload.get("fields", []), payload.get("data", [])
    if not returned_fields:
        return pd.DataFrame(columns=["sensor_index", "name", "latitude", "longitude", "pm2.5_atm", "last_seen"])
    sensors = pd.DataFrame(data, columns=returned_fields)
    if not {"latitude", "longitude"}.issubset(sensors.columns):
        raise RuntimeError("PurpleAir response did not include sensor coordinates.")
    for col in ["latitude", "longitude", "pm2.5_atm", "last_seen", "sensor_index"]:
        if col in sensors.columns:
            sensors[col] = pd.to_numeric(sensors[col], errors="coerce")
    sensors = sensors.dropna(subset=["latitude", "longitude"]).copy()
    sensors = sensors[
        sensors["latitude"].between(-37.7, -28.0)
        & sensors["longitude"].between(140.9, 154.0)
    ].copy()
    if "name" not in sensors.columns:
        sensors["name"] = "PurpleAir sensor"
    sensors["name"] = sensors["name"].fillna("PurpleAir sensor").astype(str)
    return sensors.reset_index(drop=True)


def haversine_distances_km(latitude, longitude, sensor_lats, sensor_lons):
    """Vectorised great-circle distances from one coordinate to arrays of coordinates."""
    import numpy as np
    lat1, lon1 = np.radians(float(latitude)), np.radians(float(longitude))
    lat2 = np.radians(pd.to_numeric(sensor_lats, errors="coerce").to_numpy(dtype=float))
    lon2 = np.radians(pd.to_numeric(sensor_lons, errors="coerce").to_numpy(dtype=float))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    a = np.sin(dlat / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2) ** 2
    return 6371.0 * 2.0 * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))




def nearby_epl_context(latitude, longitude, premises, radius_km=10.0, max_list=5):
    """Return nearest EPL context using verified/address coordinates only.

    Approximate suburb proxies are deliberately excluded from regulatory context.
    """
    if pd.isna(latitude) or pd.isna(longitude) or premises is None or premises.empty:
        return {"Nearest EPL": "", "Nearest EPL distance (km)": pd.NA, "Nearby EPLs": ""}
    frame = premises.copy()
    frame["lat"] = pd.to_numeric(frame.get("lat"), errors="coerce")
    frame["lon"] = pd.to_numeric(frame.get("lon"), errors="coerce")
    if "coordinate_quality" in frame.columns:
        frame = frame[~frame["coordinate_quality"].astype(str).str.contains("approx", case=False, na=False)]
    elif "geocode_source" in frame.columns:
        frame = frame[~frame["geocode_source"].astype(str).str.contains("approximate suburb", case=False, na=False)]
    frame = frame.dropna(subset=["lat", "lon"])
    if frame.empty:
        return {"Nearest EPL": "", "Nearest EPL distance (km)": pd.NA, "Nearby EPLs": ""}
    distances = haversine_distances_km(float(latitude), float(longitude), frame["lat"], frame["lon"])
    frame = frame.assign(_distance=distances).sort_values("_distance")
    nearest = frame.iloc[0]
    within = frame[frame["_distance"] <= float(radius_km)].head(int(max_list))
    def label(row):
        return f"EPL {row.get('epl','')} – {row.get('premises_name','')} ({row['_distance']:.1f} km)"
    return {
        "Nearest EPL": label(nearest),
        "Nearest EPL distance (km)": round(float(nearest["_distance"]), 2),
        "Nearby EPLs": "; ".join(label(r) for _, r in within.iterrows())
    }


def add_epl_context_to_points(points, premises, radius_km=10.0, latitude_col="latitude", longitude_col="longitude"):
    """Add nearest and nearby verified EPLs to sensor/station point rows."""
    if points is None or points.empty:
        return points.copy() if isinstance(points, pd.DataFrame) else pd.DataFrame()
    out = points.copy()
    contexts = [
        nearby_epl_context(row.get(latitude_col), row.get(longitude_col), premises, radius_km)
        for _, row in out.iterrows()
    ]
    ctx = pd.DataFrame(contexts, index=out.index)
    for col in ctx.columns:
        out[col] = ctx[col]
    return out


def add_epl_context_to_nsw_observations(observations, sites, premises, radius_km=10.0):
    """Attach station coordinates and nearby EPLs to NSW air-quality observations."""
    if observations is None or observations.empty or sites is None or sites.empty:
        return observations.copy() if isinstance(observations, pd.DataFrame) else pd.DataFrame()
    def norm(value):
        return re.sub(r"[^a-z0-9]", "", str(value).lower())
    lookup = {norm(c): c for c in sites.columns}
    def col(candidates):
        for candidate in candidates:
            if norm(candidate) in lookup:
                return lookup[norm(candidate)]
        return None
    sid = col(["Site_Id", "SiteId", "Site ID", "SiteCode"])
    lat = col(["Latitude", "Lat", "Site_Latitude", "SiteLatitude", "Y"])
    lon = col(["Longitude", "Long", "Lon", "Site_Longitude", "SiteLongitude", "X"])
    if not (sid and lat and lon):
        out = observations.copy()
        out["Nearby EPLs"] = "Station coordinates not supplied by NSW API"
        out["Nearest EPL"] = ""
        out["Nearest EPL distance (km)"] = pd.NA
        return out
    site_points = sites[[sid, lat, lon]].copy()
    site_points[lat] = pd.to_numeric(site_points[lat], errors="coerce")
    site_points[lon] = pd.to_numeric(site_points[lon], errors="coerce")
    site_points = site_points.dropna(subset=[sid, lat, lon]).drop_duplicates(sid)
    site_points = add_epl_context_to_points(site_points, premises, radius_km, lat, lon)
    site_points[sid] = site_points[sid].astype(str)
    out = observations.copy()
    obs_id = next((c for c in ["Site ID", "Site_Id", "SiteId", "Site"] if c in out.columns), None)
    if obs_id is None:
        return out
    out[obs_id] = out[obs_id].astype(str)
    site_points = site_points.rename(columns={sid: obs_id, lat: "Station latitude", lon: "Station longitude"})
    return out.merge(site_points[[obs_id, "Station latitude", "Station longitude", "Nearest EPL", "Nearest EPL distance (km)", "Nearby EPLs"]], on=obs_id, how="left")

def fetch_purpleair_sensor_history(api_key, sensor_index, start_timestamp, end_timestamp, average=60, timeout=45):
    """Fetch one public PurpleAir sensor's historical PM2.5 observations.

    PurpleAir history is requested per sensor. `average` is in minutes (10, 30,
    60, 360 or 1440). The API response is returned as a tidy DataFrame.
    """
    if not api_key or not str(api_key).strip():
        raise ValueError("PurpleAir API key is not configured in Streamlit Secrets.")
    sensor_id = int(float(sensor_index))
    url = f"{PURPLEAIR_SENSORS_URL}/{sensor_id}/history"
    params = {
        "fields": "pm2.5_atm",
        "start_timestamp": int(start_timestamp),
        "end_timestamp": int(end_timestamp),
        "average": int(average),
    }
    headers = {"X-API-Key": str(api_key).strip(), **HEADERS}
    response = requests.get(url, params=params, headers=headers, timeout=(10, timeout))
    if response.status_code == 401:
        raise RuntimeError("PurpleAir rejected the API key (HTTP 401). Check that it is a READ key.")
    if response.status_code == 403:
        raise RuntimeError("PurpleAir denied historical access (HTTP 403). Check key permissions and API points allowance.")
    if response.status_code == 429:
        raise RuntimeError("PurpleAir rate/points limit reached (HTTP 429). Try again later.")
    response.raise_for_status()
    payload = response.json()
    if payload.get("error"):
        raise RuntimeError(str(payload["error"]))
    fields, data = payload.get("fields", []), payload.get("data", [])
    if not fields or not data:
        return pd.DataFrame(columns=["time_stamp", "pm2.5_atm"])
    history = pd.DataFrame(data, columns=fields)
    if "time_stamp" not in history.columns:
        # Some API responses may label the time field differently.
        time_col = next((c for c in history.columns if "time" in str(c).lower()), None)
        if time_col and time_col != "time_stamp":
            history.rename(columns={time_col: "time_stamp"}, inplace=True)
    if "time_stamp" not in history.columns or "pm2.5_atm" not in history.columns:
        raise RuntimeError(f"Unexpected PurpleAir history response fields: {fields}")
    history["time_stamp"] = pd.to_numeric(history["time_stamp"], errors="coerce")
    history["pm2.5_atm"] = pd.to_numeric(history["pm2.5_atm"], errors="coerce")
    history = history.dropna(subset=["time_stamp"]).copy()
    history["datetime_utc"] = pd.to_datetime(history["time_stamp"], unit="s", utc=True, errors="coerce")
    return history.dropna(subset=["datetime_utc"]).sort_values("datetime_utc").reset_index(drop=True)

# NSW Air Quality API helpers -------------------------------------------------
NSW_AIR_API_BASE = "https://data.airquality.nsw.gov.au/api/Data"


def _api_json(url, method="GET", payload=None, timeout=45, retries=3):
    """Call NSW Air Quality API with retry handling.

    The NSW API guide specifies an empty request body for latest observations.
    Historical queries still require a JSON body containing filters.
    """
    import time

    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    last_error = None

    for attempt in range(retries):
        try:
            if method.upper() == "POST":
                # Important: latest observations use a genuinely empty body.
                # Do not serialise {} as the API's current-data request.
                if payload is None or payload == {}:
                    response = requests.post(url, data="", headers=headers, timeout=timeout)
                else:
                    response = requests.post(url, json=payload, headers=headers, timeout=timeout)
            else:
                response = requests.get(url, headers={"Accept": "application/json"}, timeout=timeout)

            if response.status_code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
                continue

            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict) and data.get("error"):
                raise RuntimeError(str(data["error"]))
            return data

        except requests.RequestException as exc:
            last_error = exc
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if attempt < retries - 1 and (status is None or status in (429, 500, 502, 503, 504)):
                time.sleep(1.5 * (attempt + 1))
                continue
            break

    if last_error is not None:
        status = getattr(getattr(last_error, "response", None), "status_code", None)
        if status and status >= 500:
            raise RuntimeError(
                f"NSW Air Quality service returned HTTP {status} after {retries} attempts. "
                "This may be a problem at the NSW API service, rather than WindWatch. "
                "Try again later or use the official NSW Air Quality website."
            ) from last_error
        raise RuntimeError(f"Could not connect to NSW Air Quality API: {last_error}") from last_error
    raise RuntimeError("NSW Air Quality API request failed without returning a response.")


def fetch_nsw_air_sites(timeout=45):
    """Return NSW Air Quality Network station metadata."""
    data = _api_json(f"{NSW_AIR_API_BASE}/get_SiteDetails", timeout=timeout)
    return pd.DataFrame(data if isinstance(data, list) else data.get("Sites", data.get("data", [])))


def fetch_nsw_air_parameters(timeout=45):
    """Return pollutant and meteorological parameter metadata."""
    data = _api_json(f"{NSW_AIR_API_BASE}/get_ParameterDetails", timeout=timeout)
    return pd.DataFrame(data if isinstance(data, list) else data.get("Parameters", data.get("data", [])))


def fetch_nsw_air_observations(payload=None, timeout=60):
    """Fetch latest hourly observations (empty payload) or a filtered history query."""
    data = _api_json(f"{NSW_AIR_API_BASE}/get_Observations", method="POST", payload=payload or {}, timeout=timeout)
    if isinstance(data, list):
        return pd.DataFrame(data)
    if isinstance(data, dict):
        rows = data.get("Values", data.get("Observations", data.get("Data", data.get("data", []))))
        if isinstance(rows, list):
            return pd.DataFrame(rows)
    return pd.DataFrame()



def normalise_nsw_air_observations(observations, sites=None):
    """Normalise NSW Air Quality API rows while preserving AQC provenance fields."""
    if observations is None or observations.empty:
        return pd.DataFrame()
    df = observations.copy()

    def key(value):
        return re.sub(r"[^a-z0-9]", "", str(value).lower())

    def find_column(frame, candidates):
        lookup = {key(c): c for c in frame.columns}
        for candidate in candidates:
            if key(candidate) in lookup:
                return lookup[key(candidate)]
        return None

    # The NSW API nests parameter metadata in a JSON object.
    parameter_col = find_column(df, ["Parameter", "ParameterDetails", "ParameterDescription"])
    if parameter_col:
        def parse_parameter(value):
            if isinstance(value, dict):
                return value
            if isinstance(value, str):
                try:
                    parsed = json.loads(value)
                    return parsed if isinstance(parsed, dict) else {}
                except Exception:
                    return {}
            return {}
        meta = df[parameter_col].apply(parse_parameter)
        metadata_fields = {
            "Parameter": ["ParameterDescription", "ParameterCode"],
            "Parameter code": ["ParameterCode"],
            "Units": ["UnitsDescription", "Units"],
            "Averaging period": ["Frequency"],
            "Parameter category": ["Category"],
            "Parameter subcategory": ["SubCategory"],
        }
        for field, candidates in metadata_fields.items():
            parsed_values = meta.apply(lambda obj: next((obj.get(c) for c in candidates if obj.get(c) not in (None, "")), None))
            if field == "Parameter":
                df[field] = parsed_values.where(parsed_values.notna(), df[field] if field in df.columns else None)
            elif field not in df.columns:
                df[field] = parsed_values
        if parameter_col != "Parameter":
            df = df.drop(columns=[parameter_col], errors="ignore")

    aliases = {
        "Site ID": ["Site_Id", "SiteId", "Site ID", "Site"],
        "Date": ["Date", "ObservationDate"],
        "Hour": ["Hour", "HourOfDay"],
        "Time period": ["HourDescription", "Hour_Description", "Period", "TimePeriod"],
        "Reading": ["Value", "ObservationValue", "Result"],
        "Air quality category": ["AirQualityCategory", "Air Quality Category"],
        "Determining pollutant": ["DeterminingPollutant", "Determining Pollutant"],
        "Status": ["AQC", "AirQualityCategory", "CategoryDescription"],
        "Parameter": ["ParameterDescription", "ParameterCode"],
        "Units": ["Units", "UnitsDescription"],
    }
    for target, candidates in aliases.items():
        if target not in df.columns:
            source = find_column(df, candidates)
            if source:
                df[target] = df[source]

    # Preserve the actual station AQC separately from any locally derived
    # pollutant screening category added later by add_nsw_air_screening_category.
    aqc_source = find_column(df, ["AirQualityCategory", "Air quality category", "AQC"])
    if aqc_source:
        df["API station AQC"] = df[aqc_source].fillna("").astype(str).str.strip()
    elif "Status" in df.columns:
        df["API station AQC"] = df["Status"].fillna("").astype(str).str.strip()
    else:
        df["API station AQC"] = ""
    if "Air quality category" not in df.columns:
        df["Air quality category"] = df.get("Status", "")
    if "Status" not in df.columns:
        df["Status"] = df["Air quality category"]

    if sites is not None and not sites.empty and "Site ID" in df.columns:
        site_id_col = find_column(sites, ["Site_Id", "SiteId", "Site ID", "SiteCode"])
        site_name_col = find_column(sites, ["Site_Name", "SiteName", "Name"])
        if site_id_col and site_name_col:
            lookup = sites[[site_id_col, site_name_col]].dropna().drop_duplicates()
            lookup[site_id_col] = lookup[site_id_col].astype(str)
            df["Site ID"] = df["Site ID"].astype(str)
            df = df.merge(lookup, how="left", left_on="Site ID", right_on=site_id_col)
            df["Monitoring station"] = df[site_name_col]
            df = df.drop(columns=[site_id_col, site_name_col], errors="ignore")

    if "Date" in df.columns:
        if "Time period" in df.columns:
            df["Observation period"] = df["Date"].astype(str) + " · " + df["Time period"].fillna("").astype(str)
        elif "Hour" in df.columns:
            df["Observation period"] = df["Date"].astype(str) + " · hour " + df["Hour"].astype(str)

    if "Reading" in df.columns:
        df["Reading"] = pd.to_numeric(df["Reading"], errors="coerce")
        df.loc[df["Reading"] < 0, "Data note"] = "Negative instrument value — exclude from screening"
    for col in ["Status", "Air quality category", "Determining pollutant"]:
        if col in df.columns:
            df[col] = df[col].fillna("").astype(str).str.strip()

    preferred = [
        "Monitoring station", "Site ID", "Date", "Hour", "Time period", "Observation period",
        "Parameter", "Parameter code", "Parameter category", "Parameter subcategory",
        "Reading", "Units", "Averaging period", "Air quality category", "API station AQC",
        "Determining pollutant", "Status", "Data note"
    ]
    keep = [c for c in preferred if c in df.columns]
    return df[keep].copy() if keep else df


def build_nsw_air_alerts(observations):
    """Build one station/hour AQC alert with only exact pollutant-code matches.

    The API's AirQualityCategory is the station category; DeterminingPollutant
    identifies the pollutant responsible. PM10d/dustwatch is deliberately not
    treated as the standard PM10 concentration.
    """
    columns = ["Monitoring station", "Observation period", "Air quality category",
               "Determining pollutant", "Determining pollutant reading", "Determining pollutant units",
               "PM2.5 (µg/m³)", "PM10 (µg/m³)", "Nearest EPL distance (km)", "Nearby EPLs"]
    if observations is None or observations.empty:
        return pd.DataFrame(columns=columns)
    df = observations.copy()
    for col in ["Site ID", "Date", "Hour", "Parameter", "Parameter code", "Air quality category", "Determining pollutant"]:
        if col not in df.columns:
            df[col] = ""
    if "Reading" not in df.columns:
        df["Reading"] = pd.NA
    df["Reading"] = pd.to_numeric(df["Reading"], errors="coerce")
    df["_site"] = df["Site ID"].astype(str)
    df["_date"] = df["Date"].astype(str)
    df["_hour"] = df["Hour"].astype(str)
    df["_code"] = df["Parameter code"].fillna("").astype(str).str.upper().str.replace(r"[^A-Z0-9.]", "", regex=True)
    if df["_code"].eq("").all():
        df["_code"] = df["Parameter"].fillna("").astype(str).str.upper().str.replace(r"[^A-Z0-9.]", "", regex=True)

    # Alert only on the category supplied by NSW for the station, never a
    # locally inferred pollutant category.
    category = df["API station AQC"].fillna("").astype(str).str.strip()
    bad = df[category.str.casefold().isin(["poor", "very poor", "extremely poor"])].copy()
    if bad.empty:
        return pd.DataFrame(columns=columns)

    # One alert per site/hour/category/determining pollutant, avoiding repeated
    # copies of the station AQC carried on multiple pollutant observation rows.
    bad["Air quality category"] = bad["API station AQC"].astype(str).str.strip()
    key_cols = ["_site", "_date", "_hour", "Air quality category", "Determining pollutant"]
    alerts = bad.drop_duplicates(subset=key_cols, keep="first").copy()

    def exact_value(site, date, hour, codes):
        matched = df[(df["_site"] == site) & (df["_date"] == date) & (df["_hour"] == hour)
                     & df["_code"].isin(codes) & df["Reading"].notna() & (df["Reading"] >= 0)]
        if matched.empty:
            return "Not reported"
        # The current feed is hourly. Do not concatenate several unlike rows.
        vals = matched["Reading"].drop_duplicates().tolist()
        if len(vals) > 1:
            return "Multiple API records"
        return f"{float(vals[0]):g}"

    def determining_match(row):
        pollutant = str(row.get("Determining pollutant", "")).strip()
        if not pollutant:
            return "Not supplied", ""
        code = re.sub(r"[^A-Z0-9.]", "", pollutant.upper())
        aliases = {
            "PM2.5": {"PM2.5", "PM25"}, "PM25": {"PM2.5", "PM25"},
            "PM10": {"PM10"}, "OZONE": {"OZONE", "O3"}, "O3": {"OZONE", "O3"},
            "NO2": {"NO2"}, "NITROGENDIOXIDE": {"NO2"},
            "SO2": {"SO2"}, "SULPHURDIOXIDE": {"SO2"}, "SULFURDIOXIDE": {"SO2"},
            "CO": {"CO"}, "CARBONMONOXIDE": {"CO"},
        }
        candidates = aliases.get(code, {code})
        matched = df[(df["_site"] == row["_site"]) & (df["_date"] == row["_date"])
                     & (df["_hour"] == row["_hour"]) & df["_code"].isin(candidates)
                     & df["Reading"].notna() & (df["Reading"] >= 0)]
        if matched.empty:
            return "Not reported", ""
        values = matched["Reading"].drop_duplicates().tolist()
        if len(values) != 1:
            return "Multiple API records", ""
        units = str(matched.iloc[0].get("Units", ""))
        return f"{float(values[0]):g}", units

    determining_pairs = alerts.apply(determining_match, axis=1)
    alerts["Determining pollutant reading"] = determining_pairs.map(lambda pair: pair[0])
    alerts["Determining pollutant units"] = determining_pairs.map(lambda pair: pair[1])
    alerts["PM2.5 (µg/m³)"] = alerts.apply(lambda r: exact_value(r["_site"], r["_date"], r["_hour"], {"PM2.5", "PM25"}), axis=1)
    alerts["PM10 (µg/m³)"] = alerts.apply(lambda r: exact_value(r["_site"], r["_date"], r["_hour"], {"PM10"}), axis=1)
    if "Observation period" not in alerts.columns:
        alerts["Observation period"] = alerts["_date"] + " · hour " + alerts["_hour"]
    for col in ["Monitoring station", "Nearest EPL distance (km)", "Nearby EPLs"]:
        if col not in alerts.columns:
            alerts[col] = ""
    return alerts.reindex(columns=columns).reset_index(drop=True)

def build_nsw_air_history_request(site_ids, parameters, start_date, end_date):
    """Build the documented hourly-average history request for NSW Air Quality API."""
    return {
        "Parameters": list(parameters),
        "Sites": [int(x) for x in site_ids],
        "StartDate": str(start_date),
        "EndDate": str(end_date),
        "Categories": ["Averages"],
        "SubCategories": ["Hourly"],
        "Frequency": ["Hourly average"],
    }


def add_nsw_air_screening_category(observations):
    """Use NSW AQC where supplied; fallback only for PM2.5/PM10 when AQC is absent."""
    if observations is None or observations.empty:
        return observations.copy() if isinstance(observations, pd.DataFrame) else pd.DataFrame()
    out = observations.copy()
    status_col = "Status" if "Status" in out.columns else None
    if status_col:
        out["Air quality category"] = out[status_col].fillna("").astype(str).str.strip()
    else:
        out["Air quality category"] = ""
    def category_from_value(value, pollutant, averaging):
        try:
            v = float(value)
        except (TypeError, ValueError):
            return ""
        if v < 0:
            return "Invalid/negative reading"
        p = str(pollutant).strip().upper().replace(" ", "")
        avg = str(averaging).lower()
        is_24h = "24h" in avg or "24-hour" in avg or "24 hour" in avg
        if p in {"PM2.5", "PM25"}:
            bounds = (16.75, 25.0, 37.5, 50.1) if is_24h else (25.0, 50.0, 100.0, 300.0)
        elif p == "PM10":
            bounds = (33.5, 50.0, 75.0, 100.1) if is_24h else (50.0, 100.0, 200.0, 600.0)
        else:
            return ""
        fair, poor, very_poor, extreme = bounds
        if v < fair: return "Good"
        if v < poor: return "Fair"
        if v < very_poor: return "Poor"
        if v < extreme: return "Very Poor"
        return "Extremely Poor"
    for idx, row in out.iterrows():
        existing = str(row.get("Air quality category", "")).strip()
        if existing and existing.lower() not in {"nan", "none"}:
            continue
        fallback = category_from_value(row.get("Reading"), row.get("Parameter"), row.get("Averaging period"))
        if fallback:
            out.at[idx, "Air quality category"] = fallback
    out["Air quality category"] = out["Air quality category"].replace({"": "Not categorised"})
    return out
