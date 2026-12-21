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
