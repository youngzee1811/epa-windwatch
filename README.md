# EPA Environmental Intelligence Hub v0.9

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


## v1.8 NSW air-quality alert correction

- Preserves the NSW API `AirQualityCategory` and `DeterminingPollutant` fields separately.
- Air-quality alert rows are based only on the station AQC supplied by the NSW API; locally inferred pollutant categories are not promoted to station alerts.
- Displays the NSW determining pollutant and its matching observation value/units when returned.
- Matches PM2.5 and standard PM10 by station ID, date, hour and exact parameter code. The separate Dustwatch PM10d parameter is not substituted for standard PM10.
- De-duplicates repeated station/hour category records. If the API returns multiple values for an exact pollutant match, Environmental Intelligence Hub flags this instead of combining them.
- Retains 821 address/site coordinates and 534 approximate locality proxies (1,355 total).

The NSW API response has not been live-verified as part of this package build. The synthetic test confirms the parsing and matching behaviour for the documented API field structure.


## v2.0 — Noise Intelligence and product rename

The application is now named **EPA Environmental Intelligence Hub** to reflect its wider scope: licensing register context, wind screening, PurpleAir, NSW air quality, odour information and noise intelligence.

The Noise Intelligence tab provides public-source links, clear separation between modelled transport noise, traffic-volume context and measured logger data, and CSV import/review of project-specific logger results (LAeq, LA90, LA10 and LAmax where supplied). Optional mapping is available when uploaded CSVs contain latitude and longitude.

There is no freely accessible continuous statewide NSW environmental-noise API equivalent to the NSW Air Quality API. AURIN/Ambient transport-noise products are modelled exposure data (representative of 2018) and detailed access may be restricted. Transport for NSW traffic counts describe vehicle activity, not noise levels. Planning Portal logger reports are project-specific documents, not a unified live network. Uploaded noise CSVs are processed in the current session and are not persisted. The app does not validate calibration, weather exclusions, measurement protocols or compliance.


## v2.0 — Three monitoring areas and EPL noise lookup

The main navigation is organised into:
- **Wind Watch** — wind screening and BoM regional forecast information.
- **Air Watch** — PurpleAir community sensor information and official NSW Air Quality observations.
- **Noise Watch** — public noise-data sources, uploaded logger measurements and assessment guidance.

Noise Watch includes a searchable EPL selector. When an officer uploads a noise-monitoring CSV with an `EPL` or `EPL number` column, records are filtered to the selected EPL. If the uploaded file has no EPL identifier, the app does not infer a link from proximity or premise name; it explains that the records cannot be reliably linked. No matching uploaded records means no supplied evidence, not proof that a premises is quiet.

Noise data sources remain distinct: modelled transport-noise exposure and traffic counts are contextual information, not measured site noise. The app does not make compliance determinations or attribute noise to an EPL.


## v2.1 — Noise Watch now uses public monitoring data

Noise Watch has been redesigned around Airservices Australia's public aircraft-noise monitoring:
- Western Sydney Airport WebTrak and monthly monitoring reports.
- Sydney Airport WebTrak and monthly monitoring reports.
- Published Western Sydney monitor area list.
- EPL search with distance to four monitor points whose coordinates are explicitly published in the Western Sydney Airport aircraft-noise technical paper (Penrith, Twin Creeks, Blaxland and Linden).
- Optional import of actual industrial noise logger CSVs, filtered to the selected EPL where an EPL identifier is supplied.

Important limitations:
- Airservices monitors aircraft noise, not industrial noise from EPL premises.
- The monitor-distance calculation is limited to four monitor points with published coordinates in the cited technical paper; it is not the complete active network.
- A nearby monitor does not prove that an EPL caused a noise event.
- No live statewide industrial-noise feed is available through these public sources.


## v2.2 — Noise Watch data-first redesign

Noise Watch now displays actual published NSW port-noise monitoring evidence rather than focusing on aircraft noise:
- Hutchison Ports / SICTL Port Botany January 2026 assessment with transcribed attended 15-minute LAeq, LA90 and LA1 measurements at three receiver locations.
- NSW Ports Port Botany permanent monitoring programme and investigation report links.
- NSW EPA Port Botany investigation findings.
- Port Authority of NSW Bays Port FY2024–25 summary: four permanent monitoring devices and 127 vessels monitored, 125 compliant (98%).
- Port of Newcastle Mayfield annual site-wide noise verification reports through 2025 and Stolthaven monitoring reports.
- EPL lookup maps register suburb/address to a known port precinct only for report discovery; it does not attribute a noise result to the EPL.

Source data are report-based, not a unified live statewide noise feed. Raw metrics and conclusions must be interpreted with each report's own context and cannot be compared without checking metric, averaging period, receiver, weather exclusions and applicable licence criteria.


## v2.3 — Environmental Monitoring AI Assistant

Adds a fourth tab that uses the OpenAI Responses API to answer questions about the dashboard's Wind Watch, Air Watch and Noise Watch information. It passes the current session's available wind alerts, PurpleAir sensor rows, NSW Air Quality observations, noise report measurements and a small EPL register sample to the model. The assistant is instructed to identify missing/stale data, distinguish forecasts from observations, distinguish station-level air-quality categories from pollutant concentrations, and avoid source attribution or compliance determinations.

### Setup
Add these secrets in Streamlit Community Cloud (Settings → Secrets):
```toml
OPENAI_API_KEY = "your_openai_api_key"
OPENAI_MODEL = "gpt-6.3-astra"
```
The OpenAI Python SDK is added to requirements.txt. API use is billed separately from ChatGPT subscriptions. Keep the API key in Streamlit Secrets only; never commit it to GitHub.

The AI only analyses data already loaded in the current Streamlit session. Refresh the relevant dashboard sections first. It does not automatically fetch missing live feeds or search the web. This is a demonstration implementation and requires testing against live app data and organisational security approval before operational use.


## v2.3.1 — AI Assistant interaction fix

Replaces the chat-input control with an explicit question field and Send question button because the original tab-embedded chat input did not reliably submit in the deployed layout. The complete context-build and API request now run inside the error handler, and the UI displays the exception type/message for diagnosis. The assistant prompt now handles after-hours/this-week questions conservatively: it summarises only the forecast and monitoring horizon actually available and does not invent incidents, warnings or rosters.


## v2.3.2 — AI Assistant no-response fix

Replaces the chat_input widget with a form and explicit Send question button, wraps context preparation and API invocation in error handling, adds a 60-second timeout and response-text fallback extraction, and displays a visible message if the API returns no readable text. This is intended to address cases where a submitted question disappears without a visible answer.


## v2.3.3 — verified AI submission fix

The previous v2.3.2 ZIP was found to still contain the original `st.chat_input` implementation, despite the earlier fix note. This release replaces that block with a Streamlit form and explicit Send question button. It persists the question, builds the monitoring context inside error handling, calls the Responses API, extracts returned output text, displays the answer, and surfaces exceptions visibly. The archive was checked to confirm the old chat_input block is absent and the new form block is present.

The default model remains `gpt-6.3-astra`; it can be overridden with `OPENAI_MODEL` in Streamlit Secrets. Official OpenAI API documentation currently lists this model for the Responses API.


## Version 2.3.4 — AI connection diagnostic

This package uses the uploaded `app.py` as its source and adds a **Check AI connection** diagnostic in the AI Assistant tab. Use this first if a question disappears or no answer appears. It tests the configured OpenAI API key and model separately from dashboard context. The diagnostic reports the API error returned by OpenAI when the request fails.

The configured model remains `gpt-6.3-astra`. OpenAI's current API quickstart documents this model with the Responses API. API access, billing, and project permissions still need to be enabled for the key's project.
