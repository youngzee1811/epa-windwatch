# EPA WindWatch v0.9

A Streamlit early-warning screening prototype for forecast windy conditions at NSW EPL premises.

## What's new in v0.9
- Batches up to 50 unique coordinate pairs into each Open-Meteo request (the API supports comma-separated multiple locations).
- Limits concurrent batch requests to four and retries transient failures up to three times after the initial request.
- Deduplicates exact coordinate pairs (rounded to five decimal places) so multiple EPL records at the same saved point share one forecast result.
- Retries transient/network failures up to three times after the initial request, with exponential backoff (1, 2, 4 seconds).
- Uses a 20-minute Streamlit cache for successful forecast responses to reduce repeat calls during reruns.
- Reports unique forecast locations separately from EPL premises.
- Explicitly labels failed locations as UNKNOWN/incomplete rather than treating them as no-alert locations.
- Preserves the 821-row coordinate file supplied for this update, including the existing geocoding metadata.
- Retains 30 km/h sustained wind and 45 km/h gust thresholds, 72-hour forecasts, suburb/LGA alert filters, 16-point compass directions, geocoding tools, and optional email configuration.

## Run locally on macOS
1. Install Python 3.11 or newer.
2. Unzip this folder.
3. In Terminal, `cd` into the unzipped `epawindwatch_v09` folder.
4. Create an environment: `python3 -m venv .venv`
5. Activate it: `source .venv/bin/activate`
6. Install packages: `pip install -r requirements.txt`
7. Start the app: `streamlit run app.py`

## Deploying for a colleague pilot
This project can be deployed on Streamlit Community Cloud by pushing the folder to a GitHub repository and creating an app at https://share.streamlit.io/ . Set the main file path to `app.py`.

**Important:** Do not publish this repository or the app publicly with EPA operational data unless your manager/agency IT/security team has approved the hosting arrangement. Streamlit Community Cloud apps may be publicly accessible depending on repository/app settings and are not an EPA-approved environment by default. For a first external demo, use synthetic/sample data or obtain approval for the real register and coordinates. A public link is not password protection.

If the app uses Google Geocoding or SMTP, configure secrets in Streamlit Cloud's app settings; never commit API keys or passwords to GitHub. The coordinate CSV is written locally by the app; ephemeral cloud storage may not reliably persist edits across redeployments/restarts. For a real multi-user deployment, move editable coordinate data and alert logs to an approved persistent database/storage service first.

## Data and interpretation notes
- The numerical forecast source is Open-Meteo, not direct BoM numerical forecast data.
- BoM regional text forecasts are a separate informational panel.
- Only premises with saved coordinates are checked; this build contains 821 coordinate records, not the full 2,575-row NSW register.
- Coordinates may represent an address point rather than the actual licence boundary or operational area and should be reviewed.
- Register entries are drawn from the supplied list of licences issued; current in-force status is not independently verified. No delicensed list is used.
- Alerts are forecast screening prompts only. They do not establish environmental harm or a licence breach.
- Automatic refresh/checks operate only while the app is running. Cloud sleep/restart behaviour and persistence must be considered before relying on it for continuous monitoring.


## v1.0 PurpleAir integration
- Adds an NSW-wide map of public outdoor PurpleAir sensors.
- Adds 5 km / 10 km nearby-sensor lookup for a selected geocoded EPL premises.
- Displays PM2.5, sensor ID, distance and last-reported time.
- Requests only outdoor sensors (`location_type=0`) updated within the last seven days.
- Caches sensor data for 10 minutes to reduce API usage.
- Reads `PURPLEAIR_API_KEY` from Streamlit Community Cloud Secrets. Never commit the key to GitHub.
- PurpleAir readings are indicative, supplementary observations; they do not identify pollution sources and are not regulatory reference measurements.
- NSW statewide map uses an approximate mainland NSW bounding box; sensor availability is not guaranteed to be exhaustive.

- PurpleAir API access uses prepaid points. The statewide request cost depends on the number of returned sensors and requested fields; check the PurpleAir Developer billing/pricing page before repeated use. The app caches responses for 10 minutes and only requests a small field set.
- The statewide view uses an approximate mainland NSW bounding box and is not a guarantee of every sensor across all NSW territories.


## v1.1 PurpleAir historical and particulate alerts
- Adds configurable live PM2.5 screening alerts for statewide sensors and sensors near a selected EPL.
- Adds historical PM2.5 review for 24, 48, 72 hours or 7 days, with selectable 10-minute, 30-minute, hourly, 6-hour or daily averaging.
- Historical review can be run statewide for selected sensors or around a selected EPL for nearby sensors.
- Limits each historical review action to 10 selected sensors to manage API points and response time. Historical results are cached for one hour; statewide live sensor results are cached for 10 minutes.
- Displays historical time series, threshold exceedance counts, tables and CSV downloads.
- The PM2.5 threshold is user-configurable and is an operational screening trigger only; it is not an EPA standard or health guideline.
- PM2.5 is not synonymous with dust. Readings may reflect smoke, combustion particles, secondary aerosol, dust or other sources. Do not attribute a reading to an EPL without further investigation and corroborating evidence.
- Live alerts refresh when the app is open and automatic refresh is enabled; Streamlit Community Cloud sleep/restart behaviour means this is not a guaranteed 24/7 monitoring service. No new PurpleAir email alert workflow is included in this release.
- Historical API requests are per sensor and may incur additional API points. Check the PurpleAir account's current points balance and API terms before broad or frequent use.


## v1.2 NSW odour and air-quality intelligence
- Adds an EPA hydrogen sulphide (H₂S) monitoring panel with links and in-app views of publicly available EPA investigation pages and their historical/current charts where published. Includes Forbes–Daroobalgie, Revesby/Condell Park, Sydney Olympic Park, Tumut–Bellettes Landfill and Minchinbury.
- H₂S source pages are linked/embedded, not automatically harvested into WindWatch numerical datasets. The EPA does not document a general public API for these investigation charts. Forbes is an active investigation with monitor charts published by the EPA; some other programs have ended and provide historical charts or data on request. Check the source page for latest status.
- Adds the NSW Air Quality Monitoring Network API: station metadata, parameter descriptions, latest available hourly observations, historical hourly queries by station/parameter/date range, and CSV export.
- NSW Air Quality API does not require a WindWatch API key. API observations are hourly; historical records are available through the documented observations endpoint.
- NSW network measures conventional air pollutants and meteorology, including PM2.5, PM10, NO₂, SO₂, O₃, CO and weather variables. It is not a general odour or H₂S monitoring network.
- H₂S is one odour-related gas and does not represent all odours. Neither H₂S detections nor general air-quality observations independently identify an emission source or establish a licence breach. Consider wind, monitor location, background conditions, complaints, field observations and other evidence.
- Data sources: NSW Air Quality API (Creative Commons Attribution; attribute NSW Government) and EPA investigation pages. Verify current source availability and agency approval before operational use.

## v1.3 navigation and NSW Air Quality website

The main WindWatch screen is organised into three top-level tabs:
- **Wind** — licence register, premises lookup/geocoding, BoM regional text forecast and wind screening/alerts.
- **PurpleAir** — statewide and EPL-nearby PM2.5 live and historical sensor views.
- **Odour & NSW Air Quality** — public EPA H2S investigation pages and NSW Air Quality Network observations/history.

The NSW Air Quality section now prominently links to the official public website at https://www.airquality.nsw.gov.au/, as well as the official data services and API guide. The API connection remains the data integration for machine-readable hourly and historical observations; the public website is the official place to view the live map, regional air-quality information and health advice.


## v1.5 NSW air quality presentation
- Replaces the three raw station/parameter/observation tables with a single filtered observations table.
- Parses nested Parameter JSON into readable pollutant names, units and averaging periods.
- Adds station names to each observation where station metadata is available.
- Presents observation period, reading, units and status; negative readings are flagged for screening exclusion.
- Keeps compact station and pollutant selectors for historical queries.


## v1.6 NSW Air Quality API resilience update

- Latest-observation requests now use a genuinely empty POST body, as described in the NSW API guide.
- Historical requests continue to send their JSON filters.
- Temporary HTTP 429/500/502/503/504 and network failures are retried up to three times.
- Persistent server-side HTTP 5xx errors are reported as likely NSW API availability issues.
- The app provides direct links to the official Air Quality NSW live website, Data Explorer and historical download facility when the observations API is unavailable.

A persistent HTTP 500 can only be resolved by the NSW API service owner; retries and request formatting cannot guarantee availability.


## v1.7 — Air-quality screening alerts and EPL proximity

### NSW Air Quality Network
- Displays an alert panel for observations categorised Poor, Very Poor or Extremely Poor by the NSW Air Quality Category (AQC).
- Uses the category supplied by the NSW API where present.
- If AQC is absent, applies the published NSW hourly / 24-hour PM2.5 and PM10 category bands as a screening fallback only.
- Adds station coordinates and nearby EPL context within a user-selected radius (5, 10, 25 or 50 km), where station coordinates are returned by the NSW site endpoint.
- Proximity is contextual only and does not attribute pollution to any EPL.

### PurpleAir
- Separates a configurable PM2.5 watch level (default 25 µg/m³) from a Poor-level screening trigger (default 50 µg/m³).
- Shows live Poor-level alerts for statewide sensors and sensors near a selected EPL.
- Lists nearby EPLs around each sensor within the selected proximity radius.
- Historical PM2.5 results flag both watch-level and Poor-level readings.
- PurpleAir is a low-cost sensor network; values are indicative and not equivalent to NSW reference monitoring or proof of source.

### EPL coordinates
- Coordinate register contains 821 existing address/site matches and 534 approximate locality proxies (1,355 EPLs total in the supplied workbook).
- Approximate proxies are generated only where an existing geocoded EPL is available in the same suburb and postcode, using the median of those coordinates.
- Approximate points are explicitly labelled low confidence and are shown orange on the EPL coverage map.
- Approximate points are excluded from wind screening by default. An officer can opt in for broad exploratory screening, with a warning.
- The bulk address-matching workflow now includes approximate points in its upgrade queue so NSW SIX / configured Google address matching can replace a proxy with a better address/road match.
- The remaining 1,220 EPLs do not have coordinates or a safe same-suburb/postcode proxy in this supplied dataset. They require address matching or manual verification.

### Wind data source note
- Numerical wind forecasts remain Open-Meteo. BoM regional text forecasts are displayed separately; they are not point-specific EPL forecasts.
