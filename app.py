from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import time
import urllib.parse
import re

import folium
import pandas as pd
import streamlit as st
from streamlit_folium import st_folium
from streamlit_autorefresh import st_autorefresh

from windwatch import (load_licence_register, load_bom_public_forecast_text,
                       geocode_with_fallback, fetch_wind_forecast, fetch_wind_forecasts_batch,
                       send_alert_email, fetch_purpleair_sensors, fetch_purpleair_sensor_history, haversine_distances_km,
                       add_epl_context_to_points, add_epl_context_to_nsw_observations, add_nsw_air_screening_category, build_nsw_air_alerts,
                       fetch_nsw_air_sites, fetch_nsw_air_parameters, fetch_nsw_air_observations, normalise_nsw_air_observations, build_nsw_air_history_request)

st.set_page_config(page_title="EPA Environmental Intelligence Hub", page_icon="🌏", layout="wide")
st.title("🌏 EPA Environmental Intelligence Hub v2.2")
st.caption("Environmental screening dashboard for NSW EPL premises · Wind · Air quality · Odour · Noise")
ROOT = Path(__file__).parent
DATA_FILE = ROOT / "epawindwatch_issued_list_nsw.xlsx"
COORD_FILE = ROOT / "geocoded_premises.csv"
ALERT_LOG = ROOT / "sent_alert_keys.csv"

# Optional configuration. Keep secrets out of source code.
def secret(section, key, default=""):
    try:
        return st.secrets.get(section, {}).get(key, default)
    except Exception:
        return default

google_key = secret("geocoding", "google_api_key", "")
try:
    purpleair_key = st.secrets.get("PURPLEAIR_API_KEY", "")
except Exception:
    purpleair_key = ""
smtp_cfg = {k: secret("email", k, "") for k in ["host", "port", "username", "password", "sender", "recipient"]}
email_ready = all(smtp_cfg.values())

with st.sidebar:
    st.header("Wind Watch settings")
    wind_threshold = st.number_input("Sustained wind threshold (km/h)", 5, 150, 30, 5)
    gust_threshold = st.number_input("Wind gust threshold (km/h)", 5, 200, 45, 5)
    st.caption("Alert if either threshold is met or exceeded.")
    st.divider()
    st.header("Automatic monitoring")
    auto_monitor = st.toggle("Enable automatic refresh and checks", value=False)
    refresh_minutes = st.selectbox("Refresh interval", [15, 30, 60], index=1, format_func=lambda x: f"Every {x} minutes")
    email_enabled = st.toggle("Email new alerts", value=False, disabled=not email_ready)
    if not email_ready:
        st.caption("Email is not configured yet. See README for setup.")
    st.divider()
    st.header("Data sources")
    st.write("Licence register: supplied EPA spreadsheet")
    st.write("Address matching: NSW SIX, with optional Google fallback")
    st.write("Numerical wind forecast: Open-Meteo")
    st.caption("Numerical alerts are not direct BoM forecasts. BoM regional text forecast is shown separately.")
    st.caption("Weather data by [Open-Meteo](https://open-meteo.com/).")
    reload_register = st.button("Reload local register", use_container_width=True)

if reload_register or "premises" not in st.session_state:
    st.session_state["premises"] = load_licence_register(DATA_FILE)
premises = st.session_state["premises"].copy()
if COORD_FILE.exists():
    coords = pd.read_csv(COORD_FILE, dtype={"epl": str})
    if "coordinate_expires_at" in coords.columns:
        expiry = pd.to_datetime(coords["coordinate_expires_at"], errors="coerce", utc=True)
        google_rows = coords.get("geocode_source", pd.Series("", index=coords.index)).eq("Google Geocoding API")
        expired_google = google_rows & expiry.notna() & (expiry < pd.Timestamp.now(tz="UTC"))
        coords = coords.loc[~expired_google].copy()
        if expired_google.any():
            coords.to_csv(COORD_FILE, index=False)
    if not coords.empty:
        keep = [c for c in ["epl", "lat", "lon", "matched_address", "geocode_confidence", "match_type", "geocode_source", "coordinate_quality", "proxy_source_count", "confidence"] if c in coords.columns]
        premises = premises.merge(coords[keep].drop_duplicates("epl"), on="epl", how="left", suffixes=("", "_saved"))
        for c in ["lat", "lon", "matched_address", "geocode_confidence", "match_type", "geocode_source", "coordinate_quality", "proxy_source_count", "confidence"]:
            saved = c + "_saved"
            if saved in premises.columns:
                premises[c] = premises[saved].combine_first(premises[c] if c in premises.columns else pd.Series(index=premises.index, dtype=object))
                premises.drop(columns=[saved], inplace=True)

auto_tick = None
if auto_monitor:
    auto_tick = st_autorefresh(interval=int(refresh_minutes) * 60 * 1000, key="windwatch_autorefresh")

c1, c2, c3, c4 = st.columns(4)
c1.metric("NSW EPL records", f"{len(premises):,}")
c2.metric("Premises with address", f"{premises['full_address'].ne('').sum():,}")
c3.metric("Premises with coordinates", f"{premises['lat'].notna().sum():,}")
approx_count = int(premises.get("coordinate_quality", pd.Series("", index=premises.index)).astype(str).str.contains("approx", case=False, na=False).sum())
c4.metric("Approximate coordinates", f"{approx_count:,}")

main_wind_tab, main_air_tab, main_noise_tab, main_ai_tab = st.tabs(["🌬️ Wind Watch", "🌫️ Air Watch", "🔊 Noise Watch", "🤖 AI Assistant"])

with main_wind_tab:
    with st.expander("BoM public NSW regional forecast", expanded=False):
        st.caption("Regional text forecast only; it does not drive the numerical alerts.")
        try:
            bom = load_bom_public_forecast_text()
            areas = ["All forecast areas"] + sorted(bom["Forecast area"].dropna().astype(str).unique().tolist())
            area = st.selectbox("Forecast area", areas)
            st.dataframe(bom if area == "All forecast areas" else bom[bom["Forecast area"].eq(area)], use_container_width=True, hide_index=True)
        except Exception as exc:
            st.warning(f"BoM regional text forecast unavailable: {exc}")

    st.subheader("NSW licensed premises")
    q1, q2, q3 = st.columns([2, 1, 1])
    search = q1.text_input("Search EPL, premises, holder, address or activity")
    lga_options = ["All"] + sorted(x for x in premises["lga"].dropna().astype(str).unique() if x)
    lga = q2.selectbox("Local government area", lga_options)
    activity_options = ["All"] + sorted(x for x in premises["activities"].dropna().astype(str).unique() if x)
    activity = q3.selectbox("Activity", activity_options)
    view = premises.copy()
    if lga != "All": view = view[view["lga"].eq(lga)]
    if activity != "All": view = view[view["activities"].eq(activity)]
    if search:
        mask = False
        for col in ["epl", "premises_name", "licence_holder", "full_address", "activities"]:
            mask = mask | view[col].fillna("").astype(str).str.contains(search, case=False, regex=False)
        view = view[mask]
    st.write(f"Showing **{len(view):,}** premises")
    st.caption("Coordinate coverage includes verified/address matches and clearly labelled approximate suburb proxies. Approximate points are excluded from wind alerts by default.")
    display_premise_cols = [c for c in ["epl", "premises_name", "licence_holder", "full_address", "lga", "activities", "lat", "lon", "coordinate_quality", "geocode_confidence"] if c in view.columns]
    st.dataframe(view[display_premise_cols], use_container_width=True, hide_index=True)
    if not view.empty:
        st.download_button("Download EPL coordinate register (CSV)", view[display_premise_cols].to_csv(index=False).encode("utf-8"), "windwatch_epl_coordinates.csv", "text/csv")
    with st.expander("View mapped EPL coordinate coverage", expanded=False):
        map_points = view.dropna(subset=["lat", "lon"]).copy()
        if map_points.empty:
            st.info("No coordinates are available for the current EPL filter.")
        else:
            coord_map = folium.Map(location=[-32.4, 147.0], zoom_start=5, tiles="OpenStreetMap")
            for _, p in map_points.iterrows():
                is_approx = "approx" in str(p.get("coordinate_quality", "")).lower()
                colour = "orange" if is_approx else "blue"
                quality = "Approximate suburb proxy" if is_approx else str(p.get("coordinate_quality", "Address/site match"))
                folium.CircleMarker(
                    [float(p["lat"]), float(p["lon"])], radius=4,
                    color=colour, fill=True, fill_opacity=0.7,
                    tooltip=f"EPL {p['epl']} — {p['premises_name']} ({quality})"
                ).add_to(coord_map)
            st_folium(coord_map, use_container_width=True, height=520, key="epl_coordinate_coverage_map")
            st.caption("Blue = address/site coordinates. Orange = approximate suburb-level proxy. Proxy points are not licensed site boundaries or verified premises locations.")

    st.subheader("Locate and verify a premises")
    if not view.empty:
        choices = view.head(1500).copy()
        choices["display"] = choices.apply(lambda r: f"EPL {r['epl']} — {r['premises_name']} — {r['full_address']}", axis=1)
        selected_display = st.selectbox("Choose a premises", choices["display"].tolist())
        selected = choices.loc[choices["display"].eq(selected_display)].iloc[0]
        encoded = urllib.parse.quote(str(selected["full_address"]))
        gmaps_url = f"https://www.google.com/maps/search/?api=1&query={encoded}"
        six_url = f"https://maps.six.nsw.gov.au/clip/"
        st.markdown(f"[Open this address in Google Maps]({gmaps_url}) · [Open SIX Maps]({six_url})")
        if st.button("Find this premises using available address services"):
            with st.spinner("Trying NSW address matching, then Google fallback if configured…"):
                try:
                    result = geocode_with_fallback(selected["full_address"], selected["premises_name"], selected["street_address"], selected["suburb"], selected["postcode"], google_key)
                    current = pd.read_csv(COORD_FILE, dtype={"epl": str}) if COORD_FILE.exists() else pd.DataFrame(columns=["epl", "lat", "lon"])
                    current = current[current["epl"].astype(str) != str(selected["epl"])]
                    current = pd.concat([current, pd.DataFrame([{"epl": str(selected["epl"]), **result}])], ignore_index=True)
                    current.to_csv(COORD_FILE, index=False)
                    st.success(f"Matched via {result.get('geocode_source', 'address service')}: {result['lat']:.5f}, {result['lon']:.5f}")
                    st.warning(result["confidence"])
                    st.caption(f"Matched address: {result['matched_address']}")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not automatically match this address: {exc}")
                    st.info("Use Google Maps or SIX Maps above to identify the site, then add the verified coordinates in the manual coordinate fields below.")
        if pd.notna(selected.get("lat")) and pd.notna(selected.get("lon")):
            if "approx" in str(selected.get("coordinate_quality", "")).lower():
                st.warning("This is an approximate suburb-level proxy, not the EPL site location. Do not rely on its wind or sensor distances for a site-specific assessment.")
            else:
                st.success(f"Saved location: {float(selected['lat']):.5f}, {float(selected['lon']):.5f}")
            if str(selected.get("geocode_source", "")) == "Google Geocoding API":
                st.caption("Google-derived coordinates are cached for up to 30 days under Google Maps Platform terms. Open the Google Maps link above to review this result.")
            else:
                m = folium.Map(location=[float(selected["lat"]), float(selected["lon"])], zoom_start=14)
                folium.Marker([float(selected["lat"]), float(selected["lon"])], tooltip=f"EPL {selected['epl']}", popup=str(selected["full_address"])).add_to(m)
                st_folium(m, use_container_width=True, height=350)
        with st.expander("Enter coordinates verified on a map"):
            lat_default = str(selected["lat"]) if pd.notna(selected.get("lat")) else ""
            lon_default = str(selected["lon"]) if pd.notna(selected.get("lon")) else ""
            lat_text = st.text_input("Latitude", value=lat_default, placeholder="e.g. -33.868800")
            lon_text = st.text_input("Longitude", value=lon_default, placeholder="e.g. 151.209300")
            if st.button("Save manually verified coordinates"):
                try:
                    lat_in, lon_in = float(lat_text), float(lon_text)
                    if not (-45 <= lat_in <= -28 and 140 <= lon_in <= 160):
                        raise ValueError("Coordinates must fall within the NSW/Australia bounding range.")
                    current = pd.read_csv(COORD_FILE, dtype={"epl": str}) if COORD_FILE.exists() else pd.DataFrame(columns=["epl", "lat", "lon"])
                    current = current[current["epl"].astype(str) != str(selected["epl"])]
                    manual = {"epl": str(selected["epl"]), "lat": lat_in, "lon": lon_in, "matched_address": selected["full_address"], "geocode_confidence": "Officer manually verified", "match_type": "Manual map pin", "geocode_source": "Manual map verification", "coordinate_quality": "Manually verified"}
                    pd.concat([current, pd.DataFrame([manual])], ignore_index=True).to_csv(COORD_FILE, index=False)
                    st.success("Coordinates saved.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Please enter valid NSW coordinates: {exc}")

    st.subheader("Bulk address matching")
    approx_mask = premises.get("coordinate_quality", pd.Series("", index=premises.index)).astype(str).str.contains("approx", case=False, na=False)
    not_located = premises[premises["lat"].isna() | premises["lon"].isna() | approx_mask].copy()
    st.write(f"**{len(not_located):,}** premises need coordinates or a better address-level match. Approximate suburb proxies are included for upgrade attempts.")
    if not not_located.empty:
        batch_size = st.number_input("Addresses to process in this run", 10, 500, 100, 10)
        st.caption("Tries NSW SIX first, then Google Geocoding if an API key is configured. Review low-confidence results before relying on them.")
        if st.button("Geocode next batch"):
            current = pd.read_csv(COORD_FILE, dtype={"epl": str}) if COORD_FILE.exists() else pd.DataFrame(columns=["epl", "lat", "lon"])
            if "coordinate_quality" in current.columns:
                verified_current = current[~current["coordinate_quality"].astype(str).str.contains("approx", case=False, na=False)]
            else:
                verified_current = current
            done = set(verified_current.get("epl", pd.Series(dtype=str)).astype(str))
            batch = not_located[~not_located["epl"].astype(str).isin(done)].head(int(batch_size))
            successes, failures = [], []
            progress, status = st.progress(0), st.empty()
            for i, (_, site) in enumerate(batch.iterrows(), 1):
                status.write(f"Matching EPL {site['epl']} ({i}/{len(batch)})")
                try:
                    res = geocode_with_fallback(site["full_address"], site["premises_name"], site["street_address"], site["suburb"], site["postcode"], google_key)
                    res["coordinate_quality"] = "Address-level match" if str(res.get("confidence", "")).startswith(("High", "Medium")) else "Geocode result — officer verification required"
                    successes.append({"epl": str(site["epl"]), **res})
                except Exception as exc:
                    failures.append({"EPL": str(site["epl"]), "Premises": site["premises_name"], "Address": site["full_address"], "Reason": str(exc)})
                progress.progress(i / max(1, len(batch)))
                time.sleep(0.15)
            if successes:
                current = pd.concat([current[~current["epl"].astype(str).isin({x["epl"] for x in successes})], pd.DataFrame(successes)], ignore_index=True)
                current.to_csv(COORD_FILE, index=False)
            status.empty(); progress.empty()
            st.success(f"Saved {len(successes)} matches; {len(failures)} failed.")
            if failures: st.dataframe(pd.DataFrame(failures), use_container_width=True, hide_index=True)
            st.info("Reload the page to update the remaining count.")

    # Forecast routine: deduplicate exact coordinate pairs, limit concurrency, retry transient failures.
    @st.cache_data(ttl=20 * 60, show_spinner=False)
    def cached_forecast_batch(locations, wind_threshold, gust_threshold):
        """Cache successful 50-location batch responses for 20 minutes."""
        return fetch_wind_forecasts_batch(locations, wind_threshold, gust_threshold, retries=3)

    def run_forecast_checks(located_df, wind_threshold, gust_threshold, progress_bar=None, status_box=None):
        """Fetch forecasts in batches, then associate each location's result with its EPLs."""
        work = located_df.copy()
        work["_lat_key"] = pd.to_numeric(work["lat"], errors="coerce").round(5)
        work["_lon_key"] = pd.to_numeric(work["lon"], errors="coerce").round(5)
        groups = list(work.groupby(["_lat_key", "_lon_key"], dropna=True))
        locations = [tuple(map(float, key)) for key, _ in groups]
        batches = [locations[i:i + 50] for i in range(0, len(locations), 50)]
        forecast_by_key, errors = {}, []

        def check(batch):
            try:
                return cached_forecast_batch(tuple(batch), int(wind_threshold), int(gust_threshold)), None
            except Exception as exc:
                return None, (batch, str(exc))

        completed = 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(check, batch) for batch in batches]
            for future in as_completed(futures):
                result, error = future.result()
                completed += 1
                if result is not None:
                    forecast_by_key.update(result)
                if error:
                    failed_batch, message = error
                    related = work[work.apply(lambda r: (r["_lat_key"], r["_lon_key"]) in set(failed_batch), axis=1)]
                    epls = ", ".join(related["epl"].astype(str).tolist())
                    errors.append(f"EPL(s) {epls}: {message}")
                if progress_bar is not None: progress_bar.progress(completed / max(1, len(batches)))
                if status_box is not None:
                    status_box.write(f"Forecast batches {completed:,}/{len(batches):,} · {len(errors):,} batch(es) failed after retries")

        all_alerts = []
        for _, site in work.iterrows():
            key = (float(site["_lat_key"]), float(site["_lon_key"]))
            result = forecast_by_key.get(key)
            if result is not None and not result.empty:
                rows = result.copy()
                rows.insert(0, "EPL", str(site["epl"]))
                rows.insert(1, "Premises", str(site["premises_name"]))
                rows.insert(2, "Suburb", str(site["suburb"]))
                rows.insert(3, "LGA", str(site["lga"]))
                all_alerts.append(rows)
        alerts = pd.concat(all_alerts, ignore_index=True) if all_alerts else pd.DataFrame()
        successful = len(forecast_by_key)
        stats = {"premises": len(work), "unique_locations": len(locations), "successful_locations": successful,
                 "failed_locations": len(locations) - successful, "request_batches": len(batches)}
        return alerts, errors, stats

    st.subheader("Upcoming wind alerts — next 72 hours")
    st.caption(f"Alert if sustained wind ≥ {wind_threshold} km/h OR gusts ≥ {gust_threshold} km/h. Numerical forecasts use Open-Meteo; BoM regional text is shown separately.")
    include_approx_wind = st.checkbox("Include approximate suburb-level EPL coordinates in wind screening", value=False, help="Approximate points are suburb-level proxies, not site locations. Leave off for normal screening; turn on only for broad exploratory coverage.")
    located = premises[premises["lat"].notna() & premises["lon"].notna()].copy()
    if "coordinate_quality" in located.columns and not include_approx_wind:
        located = located[~located["coordinate_quality"].astype(str).str.contains("approx", case=False, na=False)]
    st.caption(f"{len(located):,} premises included in this wind run. Approximate coordinates are excluded unless you opt in.")
    if located.empty:
        st.info("No premises have coordinates yet.")
    else:
        st.write(f"**{len(located):,}** premises are eligible for forecast checks.")
        st.caption("The supplied coordinate file has been imported. Existing EPL-linked coordinates and their match metadata are retained.")
        manual_check = st.button("Check wind forecasts now", type="primary")
        should_check = manual_check or (auto_monitor and st.session_state.get("_last_auto_tick") != auto_tick)
        if should_check:
            progress_bar = st.progress(0.0)
            status_box = st.empty()
            alerts, errors, stats = run_forecast_checks(located, wind_threshold, gust_threshold, progress_bar, status_box)
            st.session_state["wind_check_stats"] = stats
            progress_bar.progress(1.0)
            status_box.success(f"Forecast check finished: {stats['successful_locations']:,}/{stats['unique_locations']:,} unique forecast locations succeeded; results applied to {stats['premises']:,} premises.")
            st.session_state["wind_alerts"] = alerts
            st.session_state["wind_alert_errors"] = errors
            st.session_state["wind_checked_at"] = datetime.now().astimezone().strftime("%d %b %Y %H:%M %Z")
            st.session_state["_last_auto_tick"] = auto_tick
            if email_enabled and not alerts.empty:
                log = pd.read_csv(ALERT_LOG) if ALERT_LOG.exists() else pd.DataFrame(columns=["alert_key"])
                sent = set(log.get("alert_key", pd.Series(dtype=str)).astype(str))
                new_rows = []
                for _, row in alerts.iterrows():
                    key = "|".join(str(row.get(c, "")) for c in ["EPL", "Forecast time (Sydney)", "Alert triggered by"])
                    if key not in sent:
                        new_rows.append((key, row.to_dict()))
                if new_rows:
                    try:
                        send_alert_email(pd.DataFrame([r for _, r in new_rows]), smtp_cfg)
                        updated = pd.concat([log, pd.DataFrame([{"alert_key": k} for k, _ in new_rows])], ignore_index=True).drop_duplicates("alert_key")
                        updated.to_csv(ALERT_LOG, index=False)
                        st.session_state["email_status"] = f"Emailed {len(new_rows)} new alert rows."
                    except Exception as exc:
                        st.session_state["email_status"] = f"Email sending failed: {exc}"
        if "wind_checked_at" in st.session_state:
            st.caption(f"Last forecast check: {st.session_state['wind_checked_at']}")
            if st.session_state.get("email_status"): st.caption(st.session_state["email_status"])
            alerts = st.session_state.get("wind_alerts", pd.DataFrame())
            stats = st.session_state.get("wind_check_stats", {})
            errors = st.session_state.get("wind_alert_errors", [])
            if errors:
                st.warning(f"Incomplete forecast coverage: {len(errors):,} coordinate group(s) failed even after retries. Failed locations are UNKNOWN, not clear/no-alert locations.")
            if alerts.empty and not errors:
                st.success("No threshold exceedances found in the last completed check.")
            elif alerts.empty and errors:
                st.info("No alerts were returned for successful locations. Failed locations remain unchecked; this is not an all-clear.")
            else:
                st.warning(f"{len(alerts):,} forecast time slots meet at least one threshold across all checked premises.")
                # Replace numeric bearings with a 16-point compass direction.
                if "Wind direction (°)" in alerts.columns:
                    def compass_direction(value):
                        if pd.isna(value):
                            return "Unknown"
                        labels = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
                                  "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
                        return labels[int((float(value) % 360 + 11.25) // 22.5) % 16]
                    alerts = alerts.copy()
                    alerts["Wind direction"] = alerts["Wind direction (°)"].apply(compass_direction)
                    alerts.drop(columns=["Wind direction (°)"], inplace=True)
                    st.session_state["wind_alerts"] = alerts
                st.markdown("**Filter alerts by area**")
                f1, f2 = st.columns(2)
                suburb_values = sorted(alerts.get("Suburb", pd.Series(dtype=str)).dropna().astype(str).unique().tolist())
                lga_values = sorted(alerts.get("LGA", pd.Series(dtype=str)).dropna().astype(str).unique().tolist())
                chosen_suburbs = f1.multiselect("Suburb", suburb_values, placeholder="All suburbs")
                chosen_lgas = f2.multiselect("Local government area (LGA)", lga_values, placeholder="All LGAs")
                filtered_alerts = alerts.copy()
                if chosen_suburbs:
                    filtered_alerts = filtered_alerts[filtered_alerts["Suburb"].astype(str).isin(chosen_suburbs)]
                if chosen_lgas:
                    filtered_alerts = filtered_alerts[filtered_alerts["LGA"].astype(str).isin(chosen_lgas)]
                st.write(f"Showing **{len(filtered_alerts):,}** of **{len(alerts):,}** alert time slots.")
                display_cols = [c for c in ["EPL", "Premises", "Suburb", "LGA", "Forecast time (Sydney)", "Wind speed (km/h)", "Wind gust (km/h)", "Wind direction", "Alert triggered by"] if c in filtered_alerts.columns]
                st.dataframe(filtered_alerts[display_cols], use_container_width=True, hide_index=True)
                st.download_button("Download filtered alerts CSV", filtered_alerts.to_csv(index=False).encode(), "epawindwatch_alerts.csv", "text/csv")
            if errors:
                with st.expander(f"{len(errors)} forecast lookup errors after retries"): st.write("\n".join(errors))



with main_air_tab:
    st.subheader("PurpleAir air quality and particulate intelligence")
    st.caption("Public outdoor PurpleAir sensor observations across NSW, alongside EPL premises. PM2.5 readings are supplementary screening information, not regulatory monitoring or proof of source.")

    def purpleair_colour(value):
        # Visual display bands only; these are not health categories or regulatory thresholds.
        if pd.isna(value): return "#808080"
        if value < 5: return "#2b83ba"
        if value < 15: return "#abdda4"
        if value < 25: return "#fdae61"
        return "#d7191c"

    if not purpleair_key:
        st.info('PurpleAir is not connected. Add `PURPLEAIR_API_KEY = "..."` to Streamlit Community Cloud → Manage app → Settings → Secrets.')
    else:
        @st.cache_data(ttl=60 * 60, show_spinner=False)
        def cached_purpleair_history(_api_key, sensor_id, start_ts, end_ts, average_minutes):
            return fetch_purpleair_sensor_history(_api_key, sensor_id, start_ts, end_ts, average=average_minutes)

        @st.cache_data(ttl=10 * 60, show_spinner=False)
        def cached_purpleair_sensors(_api_key, max_age_seconds=604800):
            # Leading underscore prevents the secret itself being used as a cache-key component.
            return fetch_purpleair_sensors(_api_key, max_age=max_age_seconds)

        dust_a, dust_b, dust_c, dust_d = st.columns(4)
        with dust_a:
            pm_threshold = st.number_input("PM2.5 watch level (µg/m³)", min_value=5.0, max_value=250.0, value=25.0, step=5.0, key="pa_pm_threshold")
        with dust_b:
            pm_poor_threshold = st.number_input("Poor-level alert (µg/m³)", min_value=10.0, max_value=300.0, value=50.0, step=5.0, key="pa_pm_poor_threshold")
        with dust_c:
            pa_epl_radius = st.selectbox("Nearby EPL radius", [5, 10, 25], index=1, format_func=lambda x: f"{x} km", key="pa_epl_radius")
        with dust_d:
            history_hours = st.selectbox("History period", [24, 48, 72, 168], index=2, format_func=lambda x: "7 days" if x == 168 else f"{x} hours", key="pa_history_period")
        history_average = st.selectbox("Historical averaging", [10, 30, 60, 360, 1440], index=2, format_func=lambda x: {10:"10 minutes",30:"30 minutes",60:"1 hour",360:"6 hours",1440:"24 hours"}[x], key="pa_history_average")
        st.caption("Watch level is an early-warning screen. Poor-level alert uses 50 µg/m³ as a reference to the NSW 1-hour PM2.5 Poor category boundary. PurpleAir is a low-cost sensor network, so this is indicative only—not a regulatory result or source attribution.")
        ptab_map, ptab_near = st.tabs(["NSW statewide sensors and history", "Sensors near an EPL premises"])
        with ptab_map:
            st.caption("Outdoor sensors reporting within the last 7 days are requested. Check each sensor's last-reported time; old readings may be stale.")
            if st.button("Refresh PurpleAir sensor data", key="refresh_purpleair_statewide"):
                cached_purpleair_sensors.clear()
            try:
                with st.spinner("Loading public outdoor PurpleAir sensors across NSW…"):
                    pa_sensors = cached_purpleair_sensors(purpleair_key)
                if pa_sensors.empty:
                    st.warning("PurpleAir returned no outdoor sensors in the NSW map area.")
                else:
                    now_utc = pd.Timestamp.now(tz="UTC")
                    pa_sensors = pa_sensors.copy()
                    pa_sensors["reported_at"] = pd.to_datetime(pa_sensors.get("last_seen"), unit="s", utc=True, errors="coerce")
                    pa_sensors["age_hours"] = (now_utc - pa_sensors["reported_at"]).dt.total_seconds() / 3600
                    pa_sensors["PM2.5 (µg/m³)"] = pd.to_numeric(pa_sensors.get("pm2.5_atm"), errors="coerce")
                    st.metric("Outdoor sensors returned", f"{len(pa_sensors):,}")
                    pa_sensors = add_epl_context_to_points(pa_sensors, premises, pa_epl_radius)
                    live_hits = pa_sensors[pd.to_numeric(pa_sensors["pm2.5_atm"], errors="coerce") >= pm_threshold].copy()
                    poor_hits = pa_sensors[pd.to_numeric(pa_sensors["pm2.5_atm"], errors="coerce") >= pm_poor_threshold].copy()
                    st.metric("Live PM2.5 watch sensors", f"{len(live_hits):,}")
                    st.metric("Poor-level PM2.5 alerts", f"{len(poor_hits):,}")
                    if not poor_hits.empty:
                        st.warning(f"{len(poor_hits)} sensor(s) report PM2.5 at or above {pm_poor_threshold:.1f} µg/m³. Check sensor age and nearby EPL context.")
                        alert_cols = ["sensor_index", "name", "pm2.5_atm", "reported_at", "Nearest EPL distance (km)", "Nearby EPLs"]
                        st.dataframe(poor_hits[alert_cols].rename(columns={"pm2.5_atm":"PM2.5 (µg/m³)"}).sort_values("PM2.5 (µg/m³)", ascending=False), use_container_width=True, hide_index=True)
                    elif not live_hits.empty:
                        st.info(f"{len(live_hits)} sensor(s) are above the watch level, but none have reached the Poor-level screening trigger.")
                    st.caption("Marker colours are visual concentration bands only, not health categories or regulatory thresholds.")
                    sensor_map = folium.Map(location=[-32.4, 147.0], zoom_start=5, tiles="OpenStreetMap")
                    for _, sensor in pa_sensors.iterrows():
                        pm = sensor.get("PM2.5 (µg/m³)")
                        seen = sensor.get("reported_at")
                        seen_text = seen.strftime("%d %b %Y %H:%M UTC") if pd.notna(seen) else "Unknown"
                        age_text = f"{float(sensor['age_hours']):.1f} hours ago" if pd.notna(sensor.get("age_hours")) else "Unknown"
                        pm_text = f"{float(pm):.1f} µg/m³" if pd.notna(pm) else "Not available"
                        popup = folium.Popup(
                            f"<b>{sensor.get('name', 'PurpleAir sensor')}</b><br>"
                            f"Sensor ID: {sensor.get('sensor_index', 'Unknown')}<br>"
                            f"PM2.5: {pm_text}<br>Last reported: {seen_text}<br>Age: {age_text}",
                            max_width=300
                        )
                        folium.CircleMarker(
                            [float(sensor["latitude"]), float(sensor["longitude"])],
                            radius=5, color=purpleair_colour(pm), fill=True, fill_opacity=0.8,
                            weight=1, popup=popup
                        ).add_to(sensor_map)
                    st_folium(sensor_map, use_container_width=True, height=560, key="purpleair_nsw_map")
                    show_cols = ["sensor_index", "name", "latitude", "longitude", "PM2.5 (µg/m³)", "reported_at", "age_hours", "Nearest EPL distance (km)", "Nearby EPLs"]
                    st.dataframe(pa_sensors[show_cols].sort_values("age_hours", na_position="last"), use_container_width=True, hide_index=True)
                    st.caption("Source: PurpleAir public sensor API. Sensor density and availability vary. These readings are not equivalent to regulatory reference monitoring.")
                    st.markdown("#### Historical PM2.5 review — statewide sensors")
                    hist_candidates = pa_sensors.dropna(subset=["sensor_index"]).copy()
                    hist_candidates["pm2.5_atm"] = pd.to_numeric(hist_candidates["pm2.5_atm"], errors="coerce")
                    hist_candidates = hist_candidates.sort_values("pm2.5_atm", ascending=False, na_position="last")
                    hist_labels = {int(r.sensor_index): f"{int(r.sensor_index)} — {r.get('name','PurpleAir sensor')} (live {r.get('pm2.5_atm', float('nan')):.1f} µg/m³)" if pd.notna(r.get('pm2.5_atm')) else f"{int(r.sensor_index)} — {r.get('name','PurpleAir sensor')}" for _, r in hist_candidates.iterrows()}
                    hist_ids = list(hist_labels)
                    selected_hist_ids = st.multiselect("Choose up to 10 NSW sensors for historical review", hist_ids, default=hist_ids[:min(5, len(hist_ids))], format_func=lambda x: hist_labels[x], key="pa_state_hist_ids")
                    if len(selected_hist_ids) > 10:
                        st.warning("Historical review is limited to 10 sensors per request to manage API usage.")
                        selected_hist_ids = selected_hist_ids[:10]
                    if st.button("Load statewide sensor history", key="pa_state_history_btn", disabled=not selected_hist_ids):
                        end_ts = int(pd.Timestamp.now(tz="UTC").timestamp())
                        start_ts = end_ts - int(history_hours) * 3600
                        hist_frames = []
                        with st.spinner("Retrieving historical PurpleAir readings…"):
                            for sid in selected_hist_ids:
                                h = cached_purpleair_history(purpleair_key, int(sid), start_ts, end_ts, int(history_average))
                                if not h.empty:
                                    h["sensor_index"] = int(sid)
                                    h["sensor_name"] = hist_labels[int(sid)]
                                    hist_frames.append(h)
                        if hist_frames:
                            hist_all = pd.concat(hist_frames, ignore_index=True)
                            hist_all["PM2.5 watch"] = hist_all["pm2.5_atm"] >= pm_threshold
                            hist_all["Poor-level alert"] = hist_all["pm2.5_atm"] >= pm_poor_threshold
                            st.metric("Historical Poor-level readings", f"{int(hist_all['Poor-level alert'].sum()):,}")
                            st.dataframe(hist_all[["sensor_index", "sensor_name", "datetime_utc", "pm2.5_atm", "PM2.5 watch", "Poor-level alert"]].rename(columns={"pm2.5_atm":"PM2.5 (µg/m³)"}), use_container_width=True, hide_index=True)
                            chart = hist_all.pivot_table(index="datetime_utc", columns="sensor_name", values="pm2.5_atm", aggfunc="mean").sort_index()
                            st.line_chart(chart, y_label="PM2.5 (µg/m³)")
                            st.download_button("Download statewide historical readings CSV", hist_all.to_csv(index=False).encode(), "windwatch_purpleair_statewide_history.csv", "text/csv")
                        else:
                            st.info("No historical readings were returned for the selected sensors and period.")
            except Exception as exc:
                st.error(f"Could not load PurpleAir data: {exc}")

        with ptab_near:
            located_for_pa = premises[premises["lat"].notna() & premises["lon"].notna()].copy()
            if located_for_pa.empty:
                st.info("No EPL premises currently have saved coordinates.")
            else:
                pa_choices = located_for_pa.copy()
                pa_choices["display"] = pa_choices.apply(
                    lambda r: f"EPL {r['epl']} — {r['premises_name']} — {r['full_address']}", axis=1
                )
                pa_selected_display = st.selectbox("Select an EPL premises", pa_choices["display"].tolist(), key="purpleair_epl_select")
                pa_selected = pa_choices.loc[pa_choices["display"].eq(pa_selected_display)].iloc[0]
                if "approx" in str(pa_selected.get("coordinate_quality", "")).lower():
                    st.warning("Selected EPL uses an approximate suburb-level proxy. Nearby PurpleAir distances are indicative only and may not represent the actual site.")
                pa_radius = st.radio("Search radius", [5, 10], horizontal=True, format_func=lambda x: f"{x} km", key="purpleair_radius")
                try:
                    with st.spinner("Finding nearby PurpleAir sensors…"):
                        nearby_source = cached_purpleair_sensors(purpleair_key)
                    if nearby_source.empty:
                        st.info("No PurpleAir outdoor sensors were returned for NSW.")
                    else:
                        nearby_source = nearby_source.copy()
                        nearby_source["distance_km"] = haversine_distances_km(
                            pa_selected["lat"], pa_selected["lon"],
                            nearby_source["latitude"], nearby_source["longitude"]
                        )
                        nearby = nearby_source[nearby_source["distance_km"] <= float(pa_radius)].copy()
                        nearby["Last reported (UTC)"] = pd.to_datetime(nearby.get("last_seen"), unit="s", utc=True, errors="coerce")
                        nearby["Age (hours)"] = (pd.Timestamp.now(tz="UTC") - nearby["Last reported (UTC)"]).dt.total_seconds() / 3600
                        nearby["PM2.5 (µg/m³)"] = pd.to_numeric(nearby.get("pm2.5_atm"), errors="coerce")
                        nearby.sort_values("distance_km", inplace=True)
                        nearby = add_epl_context_to_points(nearby, premises, pa_epl_radius)
                        st.write(f"**{len(nearby):,}** outdoor sensor(s) found within {pa_radius} km.")
                        if nearby.empty:
                            st.info("No PurpleAir outdoor sensors were found within this radius. Try 10 km.")
                        else:
                            nearby_cols = ["sensor_index", "name", "distance_km", "PM2.5 (µg/m³)", "Last reported (UTC)", "Age (hours)", "Nearest EPL distance (km)", "Nearby EPLs"]
                            st.dataframe(nearby[nearby_cols].round({"distance_km": 2, "PM2.5 (µg/m³)": 1, "Age (hours)": 1}), use_container_width=True, hide_index=True)
                        near_map = folium.Map(location=[float(pa_selected["lat"]), float(pa_selected["lon"])], zoom_start=12)
                        folium.Marker(
                            [float(pa_selected["lat"]), float(pa_selected["lon"])],
                            tooltip=f"EPL {pa_selected['epl']} – premises location",
                            popup=str(pa_selected["full_address"]),
                            icon=folium.Icon(color="orange" if "approx" in str(pa_selected.get("coordinate_quality", "")).lower() else "blue", icon="industry", prefix="fa")
                        ).add_to(near_map)
                        for _, sensor in nearby.iterrows():
                            pm = sensor.get("PM2.5 (µg/m³)")
                            seen = sensor.get("Last reported (UTC)")
                            seen_text = seen.strftime("%d %b %Y %H:%M UTC") if pd.notna(seen) else "Unknown"
                            pm_text = f"{float(pm):.1f} µg/m³" if pd.notna(pm) else "unavailable"
                            popup = folium.Popup(
                                f"<b>{sensor.get('name', 'PurpleAir sensor')}</b><br>"
                                f"Distance: {sensor['distance_km']:.2f} km<br>"
                                f"PM2.5: {pm_text}<br>Last reported: {seen_text}",
                                max_width=300
                            )
                            folium.CircleMarker(
                                [float(sensor["latitude"]), float(sensor["longitude"])],
                                radius=6, color=purpleair_colour(pm), fill=True, fill_opacity=0.85,
                                popup=popup
                            ).add_to(near_map)
                        st_folium(near_map, use_container_width=True, height=500, key="purpleair_nearby_map")
                        st.caption("Distances are straight-line distances from the saved EPL coordinate, which may be an address point rather than the operational boundary.")
                        near_live_hits = nearby[pd.to_numeric(nearby["PM2.5 (µg/m³)"], errors="coerce") >= pm_threshold]
                        near_poor_hits = nearby[pd.to_numeric(nearby["PM2.5 (µg/m³)"], errors="coerce") >= pm_poor_threshold]
                        if not near_poor_hits.empty:
                            st.warning(f"POOR-LEVEL SCREENING ALERT: {len(near_poor_hits)} nearby sensor(s) report PM2.5 at or above {pm_poor_threshold:.1f} µg/m³.")
                            st.dataframe(near_poor_hits[["name","distance_km","PM2.5 (µg/m³)","Last reported (UTC)","Nearby EPLs"]], use_container_width=True, hide_index=True)
                        elif not near_live_hits.empty:
                            st.info(f"{len(near_live_hits)} nearby sensor(s) exceed the watch level; none have reached the Poor-level trigger.")
                        else:
                            st.success("No nearby sensor currently exceeds the watch level. This is not an all-clear for the premises.")
                        st.markdown("#### Historical PM2.5 review near this EPL")
                        near_ids = [int(x) for x in nearby["sensor_index"].dropna().tolist()]
                        near_labels = {int(r.sensor_index): f"{int(r.sensor_index)} — {r.get('name','PurpleAir sensor')} ({r['distance_km']:.1f} km)" for _, r in nearby.dropna(subset=["sensor_index"]).iterrows()}
                        selected_near_ids = st.multiselect("Choose nearby sensors for historical review (maximum 10)", near_ids, default=near_ids[:min(5, len(near_ids))], format_func=lambda x: near_labels.get(x, str(x)), key="pa_near_hist_ids")
                        if len(selected_near_ids) > 10:
                            st.warning("Historical review is limited to 10 sensors per request to manage API usage.")
                            selected_near_ids = selected_near_ids[:10]
                        if st.button("Load nearby historical readings", key="pa_near_history_btn", disabled=not selected_near_ids):
                            end_ts = int(pd.Timestamp.now(tz="UTC").timestamp())
                            start_ts = end_ts - int(history_hours) * 3600
                            hist_frames = []
                            with st.spinner("Retrieving nearby sensor history…"):
                                for sid in selected_near_ids:
                                    h = cached_purpleair_history(purpleair_key, int(sid), start_ts, end_ts, int(history_average))
                                    if not h.empty:
                                        h["sensor_index"] = int(sid)
                                        h["sensor_name"] = near_labels.get(int(sid), str(sid))
                                        hist_frames.append(h)
                            if hist_frames:
                                hist_all = pd.concat(hist_frames, ignore_index=True)
                                hist_all["PM2.5 watch"] = hist_all["pm2.5_atm"] >= pm_threshold
                                hist_all["Poor-level alert"] = hist_all["pm2.5_atm"] >= pm_poor_threshold
                                st.metric("Historical Poor-level readings", f"{int(hist_all['Poor-level alert'].sum()):,}")
                                st.dataframe(hist_all[["sensor_index", "sensor_name", "datetime_utc", "pm2.5_atm", "PM2.5 watch", "Poor-level alert"]].rename(columns={"pm2.5_atm":"PM2.5 (µg/m³)"}), use_container_width=True, hide_index=True)
                                chart = hist_all.pivot_table(index="datetime_utc", columns="sensor_name", values="pm2.5_atm", aggfunc="mean").sort_index()
                                st.line_chart(chart, y_label="PM2.5 (µg/m³)")
                                st.download_button("Download nearby historical readings CSV", hist_all.to_csv(index=False).encode(), "windwatch_purpleair_nearby_history.csv", "text/csv")
                            else:
                                st.info("No historical readings were returned for the selected nearby sensors and period.")
                except Exception as exc:
                    st.error(f"Could not retrieve nearby PurpleAir sensors: {exc}")






with main_noise_tab:
    st.subheader("Noise Watch")
    st.caption("NSW industrial, port and transport noise monitoring reports. This page displays published measurements and monitoring findings where source documents are available.")

    st.info(
        "There is no single public NSW live feed covering industrial noise at all EPL premises. "
        "However, several NSW port operators publish actual logger assessments and monitoring reports. "
        "The data below is taken from those reports; each record retains its location, date and source."
    )

    n_tab_data, n_tab_epl, n_tab_sources = st.tabs(
        ["Published monitoring data", "Search by EPL", "Other NSW sources"]
    )

    with n_tab_data:
        st.markdown("### Port Botany — Sydney International Container Terminal")
        st.caption("Hutchison Ports Australia · Environmental Noise Compliance Monitoring · January 2026 report (issued 13 February 2026)")
        k1, k2, k3 = st.columns(3)
        k1.metric("Monitoring locations", "3")
        k2.metric("Monitoring period", "12–27 Jan 2026")
        k3.metric("Assessment metric", "LAeq / LA1 / LA90")
        st.markdown(
            "The report includes unattended daily monitoring and attended 15-minute measurements at "
            "78 Australia Avenue, 34 Dent Street and 12 Military Road."
        )
        attended = pd.DataFrame([
            {"Receiver location": "78 Australia Avenue", "Period": "Day", "LA90 dB(A)": 47, "LAeq dB(A)": 52, "LA1 dB(A)": 59, "Source observations": "Local traffic; urban hum; nearby industrial noise; aircraft audible; low-level port-direction noise not attributable to SICTL."},
            {"Receiver location": "78 Australia Avenue", "Period": "Evening", "LA90 dB(A)": 38, "LAeq dB(A)": 46, "LA1 dB(A)": 60, "Source observations": "Intermittent local traffic and urban hum; aircraft audible; no audible industrial noise from port."},
            {"Receiver location": "78 Australia Avenue", "Period": "Night", "LA90 dB(A)": 38, "LAeq dB(A)": 42, "LA1 dB(A)": 59, "Source observations": "Local traffic, crickets and aircraft; no audible industrial noise from port."},
            {"Receiver location": "34 Dent Street", "Period": "Day", "LA90 dB(A)": 52, "LAeq dB(A)": 57, "LA1 dB(A)": 62, "Source observations": "Local traffic, urban hum, birds, aircraft; distant industrial noise; no audible port noise."},
            {"Receiver location": "34 Dent Street", "Period": "Evening", "LA90 dB(A)": 45, "LAeq dB(A)": 48, "LA1 dB(A)": 53, "Source observations": "Traffic, urban hum, birds and bats; distant industrial noise not from port direction."},
            {"Receiver location": "34 Dent Street", "Period": "Night", "LA90 dB(A)": 44, "LAeq dB(A)": 47, "LA1 dB(A)": 52, "Source observations": "Traffic, urban hum, birds and bats; no audible industrial noise from port."},
            {"Receiver location": "12 Military Road", "Period": "Day", "LA90 dB(A)": 52, "LAeq dB(A)": 58, "LA1 dB(A)": 59, "Source observations": "Traffic, aircraft and distant industrial noise; port/nearby industry audible, likely shipping companies and DP World."},
            {"Receiver location": "12 Military Road", "Period": "Evening", "LA90 dB(A)": 49, "LAeq dB(A)": 55, "LA1 dB(A)": 60, "Source observations": "Traffic, frogs and container handling noises in direction of DP World; no audible SICTL port noise."},
            {"Receiver location": "12 Military Road", "Period": "Night", "LA90 dB(A)": 55, "LAeq dB(A)": 56, "LA1 dB(A)": 59, "Source observations": "Traffic and nearby generator; no audible industrial noise from SICTL port."},
        ])
        st.markdown("#### Actual attended 15-minute noise measurements")
        st.dataframe(attended, use_container_width=True, hide_index=True)
        st.caption("Values transcribed from the January 2026 Hutchison Ports / NVAQ report, attended noise survey tables. These are receiver measurements, not isolated source levels.")
        st.markdown(
            "**Report conclusion:** the consultant concluded SICTL's operational noise contribution complied with its EPL day, evening and night limits, "
            "even though measured ambient levels exceeded some criteria at receiver locations. The report attributes much of the ambient environment to local traffic, "
            "urban hum, adjacent industry and aircraft; it states that port noise could not be confidently attributed to SICTL at the receivers."
        )
        st.link_button("Open full January 2026 SICTL noise assessment (PDF)", "https://www.hutchisonports.com.au/wp-content/uploads/2026/02/SICTL-Noise-Monitoring-Assessment-January-2026.pdf", use_container_width=True)

        st.divider()
        st.markdown("### Bays Port — Port Authority of NSW")
        p1, p2, p3 = st.columns(3)
        p1.metric("Permanent monitoring devices", "4")
        p2.metric("Vessels monitored (FY2024–25)", "127")
        p3.metric("Reported compliance", "98%")
        st.write("Port Authority's 2024–25 Annual Report records 125 of 127 monitored vessels compliant with its vessel-noise trigger limits (96% for bulk/non-cruise vessels and 100% for cruise ships). Monthly noise monitoring reports are published by the Port Authority.")
        st.link_button("Open Port Authority of NSW Annual Report 2024–25", "https://www.portauthoritynsw.com.au/sites/default/files/2025-12/Port%20Authority%20of%20NSW%20Annual%20Report%202024-25.pdf", use_container_width=True)

        st.divider()
        st.markdown("### Port Botany — NSW Ports permanent monitoring and investigations")
        st.write("NSW Ports reports permanent noise monitors around Port Botany since 2017, with an additional monitor installed in January 2022. Its published 2020–21 investigation includes unattended and attended measurements at residential receivers around Botany, Matraville and Little Bay.")
        st.write("The EPA's published investigation summary says low-frequency noise was primarily associated with ships berthed at Port Botany during the investigated period, while later banging, crashing, beeping and alarm complaints were considered more likely to arise from a range of non-vessel industrial sources.")
        st.link_button("NSW EPA — Port Botany noise investigation", "https://www.epa.nsw.gov.au/Working-together/Community-engagement/updates-on-issues/Noise-investigations/Port-Botany-noise", use_container_width=True)
        st.link_button("NSW Ports — full Port Botany noise investigation", "https://www.nswports.com.au/resource/port-botany-noise-investigation-full-report", use_container_width=True)
        st.link_button("NSW Ports — noise monitoring and mitigation measures", "https://www.nswports.com.au/noise-monitoring-and-mitigation-measures", use_container_width=True)

        st.divider()
        st.markdown("### Port of Newcastle — Mayfield")
        st.write("Port of Newcastle publishes annual site-wide noise verification reports, including 2025, and separate noise monitoring reports for the Stolthaven Mayfield terminal under its approval and EPL reporting requirements.")
        st.link_button("Open Port of Newcastle noise and vibration monitoring reports", "https://pon.com.au/landside/major-projects/mayfield-concept-plan/", use_container_width=True)

    with n_tab_epl:
        st.markdown("### Search the EPL register")
        st.caption("Select a licence to find published noise information for its broader port/industrial precinct, where a relevant public dataset exists. This is a document discovery aid—not a finding that the selected EPL caused the measured noise.")
        epl_lookup = premises.copy()
        epl_lookup["epl"] = epl_lookup["epl"].astype(str).str.replace(r"\.0$", "", regex=True)
        epl_lookup = epl_lookup.dropna(subset=["epl"]).drop_duplicates("epl")
        epl_lookup["display"] = epl_lookup.apply(
            lambda r: f"EPL {r['epl']} — {r.get('premise_name', '')} ({r.get('suburb', '')})", axis=1
        )
        selected_noise_epl = st.selectbox(
            "Search/select an EPL",
            [""] + epl_lookup["epl"].tolist(),
            format_func=lambda value: "Choose an EPL…" if value == "" else (
                epl_lookup.loc[epl_lookup["epl"] == value, "display"].iloc[0]
                if (epl_lookup["epl"] == value).any() else f"EPL {value}"
            ),
            key="noise_epl_lookup_v22"
        )
        if selected_noise_epl:
            selected = epl_lookup.loc[epl_lookup["epl"] == selected_noise_epl].iloc[0]
            suburb = str(selected.get("suburb", "")).upper()
            address = str(selected.get("full_address", "")).upper()
            text_loc = suburb + " " + address
            st.info(f"**EPL {selected_noise_epl} — {selected.get('premise_name', '')}**  \n{selected.get('full_address', '')}")
            precinct = None
            if any(x in text_loc for x in ["BOTANY", "MATRAVILLE", "MASCOT", "BANKSMEADOW", "PORT BOTANY"]):
                precinct = "Port Botany"
            elif any(x in text_loc for x in ["MAYFIELD", "CARRINGTON", "NEWCASTLE", "KOORAGANG"]):
                precinct = "Port of Newcastle"
            elif any(x in text_loc for x in ["BALMAIN", "GLEBE", "WHITE BAY", "ROZELLE"]):
                precinct = "Bays Port"
            elif any(x in text_loc for x in ["PORT KEMBLA", "WOLLONGONG", "CRINGILA"]):
                precinct = "Port Kembla"
            if precinct == "Port Botany":
                st.success("A published Port Botany noise-report collection is available for this broader precinct.")
                st.markdown("- Hutchison Ports SICTL January 2026 assessment: three receiver locations and actual LAeq/LA90/LA1 results.\n- NSW Ports permanent monitor programme and Port Botany investigations.\n- EPA investigation findings for low-frequency vessel noise and later industrial noise complaints.")
                st.link_button("Open January 2026 Port Botany logger assessment", "https://www.hutchisonports.com.au/wp-content/uploads/2026/02/SICTL-Noise-Monitoring-Assessment-January-2026.pdf", use_container_width=True)
                st.link_button("Open NSW EPA Port Botany noise investigation", "https://www.epa.nsw.gov.au/Working-together/Community-engagement/updates-on-issues/Noise-investigations/Port-Botany-noise", use_container_width=True)
            elif precinct == "Port of Newcastle":
                st.success("Port of Newcastle publishes annual site-wide noise verification reports and Mayfield terminal monitoring reports.")
                st.link_button("Open Port of Newcastle noise reports (including 2025)", "https://pon.com.au/landside/major-projects/mayfield-concept-plan/", use_container_width=True)
            elif precinct == "Bays Port":
                st.success("Port Authority publishes vessel-noise monitoring information for Bays Port, including four permanent monitoring devices and FY2024–25 vessel monitoring results.")
                st.link_button("Open Port Authority Annual Report 2024–25", "https://www.portauthoritynsw.com.au/sites/default/files/2025-12/Port%20Authority%20of%20NSW%20Annual%20Report%202024-25.pdf", use_container_width=True)
            elif precinct == "Port Kembla":
                st.warning("No comparable public site-wide live noise dataset was identified for this location in the sources reviewed. Check the port operator's environmental reports and the EPL's specific monitoring/reporting conditions.")
            else:
                st.warning("No precinct-level public noise dataset was identified for this EPL's suburb/address in the sources currently indexed. This is not evidence that the premises is quiet or has no noise monitoring. Check its EPL conditions, annual returns, monitoring reports and planning documents.")
            st.caption("Precinct matching is based on the register address only. It does not link a noise reading to the selected licensee or establish source attribution.")
        else:
            st.write("Choose an EPL to see whether a relevant public port-noise report collection exists for its suburb/precinct.")

    with n_tab_sources:
        st.markdown("### NSW noise-monitoring source register")
        sources = [
            {"Area / operator": "Port Botany — Hutchison Ports / SICTL", "Evidence published": "January 2026 noise compliance assessment; attended and unattended logger results at three residential receivers.", "Data type": "Measured dB(A), LAeq / LA1 / LA90", "Link": "https://www.hutchisonports.com.au/wp-content/uploads/2026/02/SICTL-Noise-Monitoring-Assessment-January-2026.pdf"},
            {"Area / operator": "Port Botany — NSW Ports", "Evidence published": "Permanent monitor programme since 2017; investigation report with residential monitoring around Botany, Matraville and Little Bay.", "Data type": "Permanent monitor programme and historical investigation", "Link": "https://www.nswports.com.au/noise-monitoring-and-mitigation-measures"},
            {"Area / operator": "Port Botany — EPA NSW", "Evidence published": "EPA investigation summary and source findings for low-frequency vessel noise and other industrial noise complaints.", "Data type": "Investigation findings", "Link": "https://www.epa.nsw.gov.au/Working-together/Community-engagement/updates-on-issues/Noise-investigations/Port-Botany-noise"},
            {"Area / operator": "Bays Port — Port Authority NSW", "Evidence published": "Four permanent noise devices; FY2024–25 monitoring results for 127 vessels.", "Data type": "Vessel-noise trigger/compliance summary", "Link": "https://www.portauthoritynsw.com.au/sites/default/files/2025-12/Port%20Authority%20of%20NSW%20Annual%20Report%202024-25.pdf"},
            {"Area / operator": "Port of Newcastle — Mayfield", "Evidence published": "Annual site-wide noise verification reports through 2025; Stolthaven bimonthly/annual monitoring reports.", "Data type": "Site-wide verification and EPL/approval monitoring reports", "Link": "https://pon.com.au/landside/major-projects/mayfield-concept-plan/"},
            {"Area / operator": "Port Botany — Hutchison Ports (SICTL)", "Evidence published": "Noise compliance assessments published semi-annually, including January 2026.", "Data type": "Measured environmental noise compliance assessments", "Link": "https://www.hutchisonports.com.au/operations/monitoring-and-reporting/"},
        ]
        st.dataframe(pd.DataFrame(sources), use_container_width=True, hide_index=True)
        for item in sources:
            st.markdown(f"**{item['Area / operator']}** — [{item['Evidence published']}]({item['Link']})")
        st.warning(
            "These are published reports and monitoring summaries, not one harmonised live feed. Measurement periods, metrics, "
            "locations and assessment methods differ. Do not compare raw dB values across reports without checking the measurement period, "
            "metric, receiver location, weather exclusions and applicable criteria."
        )
        st.markdown("[NSW EPA Noise Policy for Industry](https://www.epa.nsw.gov.au/your-environment/noise/industrial-noise/noise-policy-for-industry)")

with main_air_tab:
    st.divider()
    st.subheader("Odour and NSW air-quality intelligence")
    st.caption("Combines publicly published EPA hydrogen sulphide monitoring information with the NSW Air Quality Monitoring Network API. H₂S source pages may provide historical charts but do not currently expose a documented public data API; the NSW Air Quality API provides machine-readable hourly pollutant and meteorological observations.")

    h2s_tab, nsw_air_tab = st.tabs(["EPA hydrogen sulphide (H₂S)", "NSW Air Quality API"])
    with h2s_tab:
        st.markdown("#### Public EPA H₂S monitoring investigations")
        st.info("The EPA publishes interactive historical H₂S charts for selected investigations. These pages are linked below. They are not a live statewide H₂S network, and the EPA pages do not document a machine-readable feed for WindWatch to automatically ingest. The chart data should not be interpreted as live if the monitoring program has ended.")
        h2s_sources = [
            ("Revesby and Condell Park", "https://www.epa.nsw.gov.au/Working-together/Community-engagement/updates/greater-sydney/revesby-and-condell-park-odours", "Five community H₂S monitors; sampling every 10 minutes. Program discontinued October 2026; historical charts remain available."),
            ("Forbes – Daroobalgie", "https://www.epa.nsw.gov.au/Working-together/Community-engagement/updates/central-west-far-west-and-orana/forbes-odours", "Five community H₂S monitors; installed October 2026. EPA reports current investigation and publishes monitor charts; readings are sampled every 10 minutes."),
            ("Sydney Olympic Park", "https://www.epa.nsw.gov.au/Working-together/Community-engagement/updates/greater-sydney/sydney-olympic-park-odours", "Five community H₂S monitors operated November/December 2025 to June 2026; historical charts remain available."),
            ("Tumut – Bellettes Landfill", "https://www.epa.nsw.gov.au/Working-together/Community-engagement/updates-on-issues/Odour-investigations/Tumut-odours", "H₂S monitors around the landfill; EPA says readings are published on the investigation page and updated twice weekly. Historical data can also be requested."),
            ("Minchinbury", "https://www.epa.nsw.gov.au/Working-together/Community-engagement/updates-on-issues/Odour-investigations/Minchinbury-odours", "Historical H₂S monitoring; temporary monitors were decommissioned in November 2023. Historical data can be requested from the EPA."),
            
        ]
        for title, url, description in h2s_sources:
            st.markdown(f"**[{title}]({url})**  \n{description}")
        h2s_choice = st.selectbox("View an EPA H₂S monitoring source", [x[0] for x in h2s_sources], key="h2s_source_view")
        selected_h2s = next(x for x in h2s_sources if x[0] == h2s_choice)
        with st.expander("Open source page and historical charts inside WindWatch", expanded=False):
            import streamlit.components.v1 as components
            components.iframe(selected_h2s[1], height=720, scrolling=True)
        st.warning("H₂S is one odour-related gas, not a measure of all odours. Its presence does not identify a source or establish a licence breach. These EPA charts are displayed from the source website; WindWatch does not yet ingest their underlying numerical chart series because the EPA pages do not document a public data API.")

    with nsw_air_tab:
        st.markdown("#### NSW Air Quality Monitoring Network")
        st.markdown("🌐 **[Open the official NSW Air Quality website](https://www.airquality.nsw.gov.au)** · [API documentation](https://www.airquality.nsw.gov.au/air-quality-data-services/air-quality-api)")
        st.caption("Poor-or-worse alerts use the NSW Air Quality Category supplied with each observation. Nearby EPLs are proximity context only, not evidence that an EPL caused the reading.")

        @st.cache_data(ttl=60 * 60, show_spinner=False)
        def cached_nsw_air_sites():
            return fetch_nsw_air_sites()

        @st.cache_data(ttl=30 * 60, show_spinner=False)
        def cached_nsw_air_latest():
            return fetch_nsw_air_observations({})

        @st.cache_data(ttl=60 * 60, show_spinner=False)
        def cached_nsw_air_history(payload_json):
            import json
            return fetch_nsw_air_observations(json.loads(payload_json))

        try:
            if st.button("Refresh NSW observations", key="refresh_nsw_air"):
                cached_nsw_air_sites.clear()
                cached_nsw_air_latest.clear()

            with st.spinner("Loading NSW monitoring observations…"):
                sites_df = cached_nsw_air_sites()
                latest_raw = cached_nsw_air_latest()
            latest_df = normalise_nsw_air_observations(latest_raw, sites_df)
            nsw_epl_radius = st.selectbox("Link monitoring stations to EPLs within", [5, 10, 25, 50], index=1, format_func=lambda x: f"{x} km", key="nsw_epl_radius")
            latest_df = add_epl_context_to_nsw_observations(latest_df, sites_df, premises, nsw_epl_radius)
            latest_df = add_nsw_air_screening_category(latest_df)

            if latest_df.empty:
                st.warning("The NSW API did not return any observations. Try again later.")
            else:
                st.markdown("#### Air-quality alerts — Poor or worse")
                bad_air = build_nsw_air_alerts(latest_df)
                if not bad_air.empty:
                    st.warning(f"{len(bad_air):,} monitoring station/hour alert(s) are categorised Poor, Very Poor or Extremely Poor.")
                    alert_cols = [c for c in [
                        "Monitoring station", "Observation period", "Air quality category",
                        "Determining pollutant", "Determining pollutant reading", "Determining pollutant units",
                        "PM2.5 (µg/m³)", "PM10 (µg/m³)",
                        "Nearest EPL distance (km)", "Nearby EPLs"
                    ] if c in bad_air.columns]
                    st.dataframe(bad_air[alert_cols], use_container_width=True, hide_index=True)
                    st.caption(
                        "The category is the NSW station-level Air Quality Category. The determining pollutant is the pollutant identified by the NSW API as driving that category. PM2.5 and PM10 values are matched by station, date, hour and exact parameter code; dustwatch PM10d is not substituted for standard PM10. 'Not reported' means no exact matching reading was returned. Nearby EPLs are proximity context only, not evidence of source."
                    )
                else:
                    st.success("No latest NSW monitoring station/hour records are currently categorised Poor or worse in the returned dataset. This is not a site-specific all-clear.")
                st.markdown("#### Latest available monitoring results")
                # Simple filters, not separate raw metadata tables.
                filter_cols = st.columns(3)
                if "Monitoring station" in latest_df.columns:
                    station_options = sorted(latest_df["Monitoring station"].dropna().astype(str).unique())
                    chosen_stations = filter_cols[0].multiselect("Monitoring stations", station_options, default=station_options, key="nsw_latest_stations")
                    if chosen_stations:
                        latest_df = latest_df[latest_df["Monitoring station"].astype(str).isin(chosen_stations)]
                if "Parameter" in latest_df.columns:
                    parameter_options = sorted(latest_df["Parameter"].dropna().astype(str).unique())
                    chosen_parameters = filter_cols[1].multiselect("Pollutants and measurements", parameter_options, default=[p for p in parameter_options if p.lower() in ["pm2.5", "pm10", "sulphur dioxide", "nitrogen dioxide", "ozone", "carbon monoxide"]], key="nsw_latest_parameters")
                    if chosen_parameters:
                        latest_df = latest_df[latest_df["Parameter"].astype(str).isin(chosen_parameters)]
                if "Status" in latest_df.columns:
                    status_options = sorted(latest_df["Status"].dropna().astype(str).unique())
                    chosen_status = filter_cols[2].multiselect("Status", status_options, default=status_options, key="nsw_latest_status")
                    if chosen_status:
                        latest_df = latest_df[latest_df["Status"].astype(str).isin(chosen_status)]

                st.metric("Observation records", f"{len(latest_df):,}")
                st.dataframe(latest_df, use_container_width=True, hide_index=True)
                st.download_button("Download displayed observations (CSV)", latest_df.to_csv(index=False).encode("utf-8"), "windwatch_nsw_air_observations.csv", "text/csv")

            st.markdown("#### Historical observations")
            st.caption("Choose a station, pollutant and date range. The results use the same readable table format as the latest observations.")
            # Reference data is used only to populate compact selectors.
            params_df = fetch_nsw_air_parameters()
            def find_col(df, candidates):
                lookup = {str(c).lower().replace("_", "").replace(" ", ""): c for c in df.columns}
                for candidate in candidates:
                    key = candidate.lower().replace("_", "").replace(" ", "")
                    if key in lookup:
                        return lookup[key]
                return None
            site_id_col = find_col(sites_df, ["Site_Id", "SiteId", "Site ID", "SiteCode"])
            site_name_col = find_col(sites_df, ["Site_Name", "SiteName", "Name"])
            param_code_col = find_col(params_df, ["ParameterCode", "Parameter", "Parameter_Name", "Name"])
            param_desc_col = find_col(params_df, ["ParameterDescription", "Description"])
            if site_id_col and not sites_df.empty:
                site_frame = sites_df.dropna(subset=[site_id_col]).copy()
                site_frame["_label"] = site_frame.apply(lambda r: f"{r[site_name_col] if site_name_col else 'Station'} ({int(r[site_id_col])})", axis=1)
                site_labels = dict(zip(site_frame["_label"], site_frame[site_id_col].astype(int)))
                selected_site_labels = st.multiselect("Monitoring stations", list(site_labels), default=list(site_labels)[:3], max_selections=10, key="nsw_air_sites_history")
            else:
                site_labels, selected_site_labels = {}, []
                st.warning("Station metadata is unavailable, so historical station selection cannot be offered.")
            if param_code_col and not params_df.empty:
                param_frame = params_df.copy()
                param_frame["_label"] = param_frame.apply(lambda r: f"{r[param_desc_col] if param_desc_col else r[param_code_col]} ({r[param_code_col]})", axis=1)
                param_labels = dict(zip(param_frame["_label"], param_frame[param_code_col].astype(str)))
                selected_param_labels = st.multiselect("Pollutants / parameters", list(param_labels), default=[x for x in param_labels if any(k in x.lower() for k in ["pm2.5", "pm10", "ozone", "sulphur dioxide"])][:4], max_selections=8, key="nsw_air_parameters_history")
            else:
                param_labels, selected_param_labels = {}, []
            hdate1, hdate2 = st.columns(2)
            start_date = hdate1.date_input("Start date", value=pd.Timestamp.now().date() - pd.Timedelta(days=3), key="nsw_air_start")
            end_date = hdate2.date_input("End date", value=pd.Timestamp.now().date() - pd.Timedelta(days=1), key="nsw_air_end")
            if st.button("Load historical observations", key="load_nsw_air_history", disabled=not (selected_site_labels and selected_param_labels and start_date <= end_date)):
                import json
                site_ids = [site_labels[x] for x in selected_site_labels]
                parameters = [param_labels[x] for x in selected_param_labels]
                payload = build_nsw_air_history_request(site_ids, parameters, start_date.isoformat(), end_date.isoformat())
                with st.spinner("Requesting historical observations…"):
                    hist_raw = cached_nsw_air_history(json.dumps(payload, sort_keys=True))
                hist_df = normalise_nsw_air_observations(hist_raw, sites_df)
                hist_df = add_epl_context_to_nsw_observations(hist_df, sites_df, premises, nsw_epl_radius)
                hist_df = add_nsw_air_screening_category(hist_df)
                if hist_df.empty:
                    st.info("No historical observations were returned for this selection.")
                else:
                    st.metric("Historical records", f"{len(hist_df):,}")
                    st.dataframe(hist_df, use_container_width=True, hide_index=True)
                    st.download_button("Download historical observations (CSV)", hist_df.to_csv(index=False).encode("utf-8"), "windwatch_nsw_air_history.csv", "text/csv")

        except Exception as exc:
            st.error(f"NSW Air Quality observations are temporarily unavailable: {exc}")
            st.info(
                "The dashboard has not received the observations feed. This does not mean the monitoring stations "
                "have stopped measuring. The NSW API may be temporarily unavailable."
            )
            st.markdown(
                "**Use the official alternatives while the API is unavailable:** "
                "[Air Quality NSW live website](https://www.airquality.nsw.gov.au) · "
                "[Air Quality Data Explorer](https://www.airquality.nsw.gov.au/air-quality-data-services/data-explorer) · "
                "[Historical data download](https://www.airquality.nsw.gov.au/air-quality-data-services/data-download-facility)"
            )
            st.caption(
                "The dashboard retries temporary API errors automatically. The API does not require a WindWatch API key. "
                "If HTTP 500 continues, contact nswairAPI@environment.nsw.gov.au."
            )

with st.expander("Important notes and data limitations", expanded=False):
    st.subheader("Important notes")
    st.markdown("""
    - Numerical wind forecasts come from Open-Meteo, not directly from BoM. BoM regional text forecasts are separate.
    - Automatic checks run only while this Streamlit application is open and your computer is awake. Closing the app or sleeping the Mac stops monitoring.
    - Email alerts require SMTP settings in `.streamlit/secrets.toml`. They are sent only for newly detected EPL/time/trigger combinations; the sent-alert log is stored locally.
    - Google Geocoding requires an API key and billing-enabled Google Cloud project for standard production use. Google-derived coordinates are cached for no more than 30 days and are not displayed on the non-Google map. Check your organisation's terms and approval before enabling it.
    - Google Maps and SIX Maps links are provided for manual verification. Map search results are not proof of the exact licence boundary or operational area.
    - Coordinates may represent an address point rather than the actual industrial site boundary. Review low-confidence and manually placed coordinates.
    - Forecast grid values are indicative, not on-site measurements. Alerts do not establish environmental harm or a licence breach.
    - Only premises with saved coordinates are checked. Current in-force licence status is not independently verified; no delicensed list is used.
    - v1.3 organises Wind, PurpleAir and Odour/NSW Air Quality into separate main tabs. NSW Air Quality API observations are hourly; EPA H₂S charts are linked source material and are not yet automatically ingested.
    - v0.9 batches up to 50 unique coordinate pairs per Open-Meteo request, limits concurrency to four batch requests, and retries transient failures up to three times with backoff. A failed location is shown as unknown, never as an all-clear.
    - Successful forecast batches are cached by Streamlit for 20 minutes while the app process remains available; a restart or cache expiry may cause requests to be made again.
    """)

with main_ai_tab:
    st.subheader("Environmental Monitoring AI Assistant")
    st.caption("Ask questions about Wind Watch, Air Watch and Noise Watch. Answers use information currently loaded in this dashboard.")

    def _ai_frame_summary(frame, columns=None, max_rows=20):
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            return "No data currently loaded in this dashboard section."
        view = frame.copy()
        if columns:
            keep = [c for c in columns if c in view.columns]
            if keep:
                view = view[keep]
        return view.head(max_rows).to_csv(index=False)

    def _question_topics(question):
        q = (question or "").lower()
        topics = set()
        wind_terms = ("wind", "gust", "forecast", "weather", "breeze", "direction", "after-hours", "after hours")
        air_terms = ("air", "pm2.5", "pm10", "particulate", "purpleair", "purple air", "pollution", "dust", "smoke", "h2s", "hydrogen sulphide", "odour", "odor")
        noise_terms = ("noise", "sound", "decibel", "laeq", "la90", "la1", "acoustic", "port botany", "mayfield")
        epl_terms = ("epl", "licence", "license", "premises", "nearby", "distance", "site", "location")
        if any(term in q for term in wind_terms):
            topics.add("wind")
        if any(term in q for term in air_terms):
            topics.add("air")
        if any(term in q for term in noise_terms):
            topics.add("noise")
        if any(term in q for term in epl_terms):
            topics.add("epl")
        # General questions about dashboard status should include the three monitoring summaries.
        if not topics:
            topics = {"wind", "air", "noise"}
        return topics

    def _build_monitoring_context(question):
        topics = _question_topics(question)
        chunks = [
            f"Dashboard generated at: {pd.Timestamp.now(tz='Australia/Sydney').isoformat()}",
            "This is environmental screening information, not a compliance determination or source attribution."
        ]
        if "epl" in topics:
            chunks.append(f"EPL register records: {len(premises)}")
            if "epl" in premises.columns:
                located = premises[premises["lat"].notna() & premises["lon"].notna()] if "lat" in premises and "lon" in premises else premises.iloc[0:0]
                chunks.append(f"EPLs with coordinate values: {len(located)}")
                chunks.append("EPL register sample (first 15):\n" + _ai_frame_summary(
                    premises, ["epl", "premises_name", "full_address", "lga", "activities", "lat", "lon", "coordinate_quality"], 15
                ))

        if "wind" in topics:
            wind_data = st.session_state.get("wind_alerts", pd.DataFrame())
            chunks.append("WIND WATCH alerts:\n" + _ai_frame_summary(wind_data, None, 20))

        if "air" in topics:
            pa_data = globals().get("pa_sensors", pd.DataFrame())
            if isinstance(pa_data, pd.DataFrame) and not pa_data.empty:
                chunks.append("PURPLEAIR latest sensor data:\n" + _ai_frame_summary(
                    pa_data, ["sensor_index", "name", "latitude", "longitude", "pm2.5_atm", "reported_at", "age_hours", "Nearest EPL distance (km)", "Nearby EPLs"], 20
                ))
            else:
                chunks.append("PURPLEAIR: No current sensor dataframe is loaded in this session. Do not claim live PurpleAir data has been checked.")
            nsw_data = globals().get("latest_df", pd.DataFrame())
            if isinstance(nsw_data, pd.DataFrame) and not nsw_data.empty:
                chunks.append("NSW AIR QUALITY latest observations:\n" + _ai_frame_summary(
                    nsw_data, ["Monitoring station", "Observation period", "Parameter", "Reading", "Units", "Averaging period", "Air quality category", "Determining pollutant", "Determining pollutant reading", "Determining pollutant units", "PM2.5 (µg/m³)", "PM10 (µg/m³)", "Nearest EPL distance (km)", "Nearby EPLs"], 30
                ))
            else:
                chunks.append("NSW AIR QUALITY: No current observations dataframe is loaded in this session. Do not claim live NSW observations have been checked.")

        if "noise" in topics:
            noise_data = globals().get("attended", pd.DataFrame())
            if isinstance(noise_data, pd.DataFrame) and not noise_data.empty:
                chunks.append("NOISE WATCH — published Port Botany attended measurements:\n" + _ai_frame_summary(noise_data, None, 20))
                chunks.append("Noise source: Hutchison Ports / SICTL January 2026 noise assessment. Receiver levels are not necessarily attributable to one operator.")
            else:
                chunks.append("NOISE WATCH: Published noise report measurements are not currently loaded as a dataframe.")

        context = "\n\n".join(chunks)
        # Safety cap so a large table cannot create an unexpectedly large/slow request.
        return context[:24000], sorted(topics)

    try:
        openai_key = st.secrets.get("OPENAI_API_KEY", "")
        ai_model = st.secrets.get("OPENAI_MODEL", "gpt-6.3-astra")
    except Exception:
        openai_key, ai_model = "", "gpt-6.3-astra"

    if not openai_key:
        st.warning("The AI Assistant is not connected yet. Add an OpenAI API key to Streamlit Secrets to activate it.")
        st.markdown("In Streamlit Cloud → your app → Settings → Secrets, add:")
        st.code('OPENAI_API_KEY = "your_openai_api_key"\nOPENAI_MODEL = "gpt-6.3-astra"', language="toml")
        st.caption("Create the API key in the OpenAI API platform. API usage is billed separately from a ChatGPT subscription. Never put the key in app.py or GitHub.")
        st.link_button("Open OpenAI API keys", "https://platform.openai.com/api-keys")
    else:
        st.markdown("#### Ask a monitoring question")
        if "monitor_ai_messages" not in st.session_state:
            st.session_state["monitor_ai_messages"] = []
        for message in st.session_state["monitor_ai_messages"]:
            with st.chat_message(message["role"]):
                st.markdown(message["content"])

        with st.form("monitor_ai_send_form_v235", clear_on_submit=True):
            prompt = st.text_input(
                "Your question",
                placeholder="e.g. What are the current wind alerts around Sydney?",
                key="monitor_ai_prompt_v235"
            )
            submitted = st.form_submit_button("Send question", type="primary", use_container_width=True)

        if submitted:
            user_prompt = (prompt or "").strip()
            if not user_prompt:
                st.warning("Please enter a question before selecting Send question.")
            else:
                st.session_state["monitor_ai_messages"].append({"role": "user", "content": user_prompt})
                with st.chat_message("user"):
                    st.markdown(user_prompt)

                import time as _ai_time
                timings = {}
                context_chars = 0
                topics_used = []
                response_status = "not started"
                try:
                    with st.spinner("Preparing relevant monitoring information and contacting the AI…"):
                        t0 = _ai_time.perf_counter()
                        context_text, topics_used = _build_monitoring_context(user_prompt)
                        timings["Prepare relevant data"] = _ai_time.perf_counter() - t0
                        context_chars = len(context_text)

                        system_instructions = (
                            "You are the Environmental Monitoring AI Assistant inside an NSW EPA environmental monitoring screening dashboard. "
                            "Assist only with Wind Watch, Air Watch and Noise Watch. Answer directly and practically. "
                            "Use only supplied dashboard data for current readings. If a dataset is absent, stale, filtered or unavailable, say so. "
                            "Distinguish forecasts, live observations and historical report results. Include location, metric, value, units, timestamp and source when supplied. "
                            "Nearby EPLs are proximity context only and never prove source attribution. PurpleAir is supplementary low-cost sensor information, not regulatory reference monitoring. "
                            "For NSW air quality, distinguish station category from PM2.5/PM10 concentrations. For noise, preserve receiver location, report period and metric. "
                            "Do not make compliance determinations or invent incidents, warnings, rosters, readings or forecast periods. "
                            "If only 72-hour wind data is supplied for a question about a week, state that limitation."
                        )
                        # Keep only the most recent exchanges; the current question is always included.
                        history = st.session_state["monitor_ai_messages"][-4:]
                        input_messages = [{
                            "role": "system",
                            "content": system_instructions + "\n\nRELEVANT DASHBOARD DATA:\n" + context_text
                        }]
                        input_messages.extend(history)

                        from openai import OpenAI
                        client = OpenAI(api_key=openai_key, timeout=45.0, max_retries=0)
                        api_start = _ai_time.perf_counter()
                        response = client.responses.create(
                            model=ai_model,
                            input=input_messages,
                            max_output_tokens=1000
                        )
                        timings["OpenAI response"] = _ai_time.perf_counter() - api_start
                        response_status = getattr(response, "status", "unknown")

                        answer = getattr(response, "output_text", None)
                        if not answer:
                            extracted = []
                            for item in (getattr(response, "output", None) or []):
                                if getattr(item, "type", "") == "message":
                                    for content in (getattr(item, "content", None) or []):
                                        if getattr(content, "type", "") == "output_text":
                                            extracted.append(getattr(content, "text", ""))
                            answer = "\n".join(part for part in extracted if part).strip()

                    if not answer:
                        incomplete = getattr(response, "incomplete_details", None)
                        answer = (
                            "The API returned without readable answer text. "
                            f"Response status: {response_status}. "
                            f"Additional details: {incomplete or 'not provided'}. "
                            "Try a shorter question or check the configured model."
                        )
                    st.session_state["monitor_ai_messages"].append({"role": "assistant", "content": answer})
                    with st.chat_message("assistant"):
                        st.markdown(answer)

                    timings["Total"] = sum(timings.values())
                    with st.expander("AI response diagnostics", expanded=False):
                        st.write(f"Model: `{ai_model}`")
                        st.write(f"Relevant sections sent: {', '.join(topics_used)}")
                        st.write(f"Context size: {context_chars:,} characters")
                        st.write(f"API response status: `{response_status}`")
                        for label, seconds in timings.items():
                            st.write(f"{label}: {seconds:.2f} seconds")

                except Exception as exc:
                    timings["Total before error"] = sum(timings.values())
                    st.error(f"AI request failed ({type(exc).__name__}): {exc}")
                    with st.expander("AI response diagnostics", expanded=True):
                        st.write(f"Model: `{ai_model}`")
                        st.write(f"Relevant sections selected: {', '.join(topics_used) if topics_used else 'not determined'}")
                        st.write(f"Context size: {context_chars:,} characters")
                        st.write(f"Response status: `{response_status}`")
                        for label, seconds in timings.items():
                            st.write(f"{label}: {seconds:.2f} seconds")
                    st.info("The question was submitted but no answer was generated. Send a screenshot of this diagnostic if the problem continues. Do not show your API key.")

        if st.button("Clear AI conversation", key="clear_monitor_ai"):
            st.session_state["monitor_ai_messages"] = []
            st.rerun()

        st.caption("The assistant only sees data loaded into this Streamlit session. It does not independently refresh every source or search the entire internet. Refresh Wind, Air and Noise data first for the most useful answer.")
