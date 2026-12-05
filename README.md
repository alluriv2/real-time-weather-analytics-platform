# Real-Time Weather Analytics Platform

[![CI](https://github.com/alluriv2/real-time-weather-analytics-platform/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/alluriv2/real-time-weather-analytics-platform/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.12-blue)
![Apache Kafka](https://img.shields.io/badge/Apache_Kafka-event_streaming-orange)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-storage-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-REST-009688)
![Plotly Dash](https://img.shields.io/badge/Plotly-Dash-purple)
![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED)
![AWS Lightsail](https://img.shields.io/badge/AWS-Lightsail-FF9900)
![GitHub Actions](https://img.shields.io/badge/CI%2FCD-GitHub_Actions-2088FF)

> Live weather from two weather stations, streamed through Kafka, cleaned and stored in PostgreSQL, and shown on a real-time dashboard.

**Live dashboard:** [weather.alluriv.dev](https://weather.alluriv.dev)

![Dashboard for the East Street station at night: current temperature with a moon icon, a 24-hour temperature curve, and cards for wind speed, wind direction, humidity, pressure, rainfall and light](images/current_conditions.png)

## Overview

Two weather stations (Waverly and East Street) write their readings to log files. This platform reads those files continuously, keeps every raw line exactly as received, cleans the data into one reading per minute, and shows current conditions and historical trends on a live dashboard.

The platform is built end to end and runs on a single AWS Lightsail server. It was built with Claude Code as a coding assistant: I set the design, reviewed and approved every change, and ran every release.

## How data flows through the platform

```text
Station log files → Kafka → Bronze → Silver → Gold → API → Dashboard
```

1. **Read.** A producer checks the stations' log files every two minutes and sends each new line to Kafka.
2. **Keep.** A consumer saves every line exactly as it arrived (the bronze layer), so nothing is lost and any cleaning rule can be re-run over the full history.
3. **Clean.** The silver layer turns lines into one reading per station per minute. Impossible values, such as a light reading of −64,380 lux, are kept but flagged, and lines that cannot be parsed go to a rejects table with the reason.
4. **Summarise.** The gold layer builds the latest conditions and the day, week, month and year trends, leaving flagged readings out.
5. **Show.** A FastAPI service serves the gold tables to the Plotly Dash dashboard, which sits behind Nginx at weather.alluriv.dev.

The newest reading on the dashboard is typically a few minutes old.

## Live dashboard

- **One screen per station:** the live temperature, a 24-hour curve, and six cards for wind speed, wind direction, humidity, pressure, rainfall and light.
- **A sky that follows the weather:** the background and a sun or moon icon (shown in its real phase) follow the newest readings and the time of day.
- **Trends pop-up:** 24-hour, 7-day, 30-day and 1-year windows, both stations side by side, a chart or a paged table, and a CSV download.
- **Fits the window:** the layout fits any window from iPad width up and stacks on phones.

| Trends pop-up | Kafka UI |
|---|---|
| ![Wind speed trends for both stations over the last 24 hours, with high and low values, station and time-window selectors, and chart and table views](images/trends.png) | ![Kafka UI listing weather observation events keyed by station and timestamp](images/kafka_ui.png) |

## Engineering decisions

- **Raw data is kept.** Because bronze stores every line unchanged, silver and gold can be rebuilt from it at any time.
- **Safe to restart.** Writes are idempotent and each step stores a checkpoint, so a restart resumes where it stopped and a replayed message changes nothing.
- **Bad data is labelled, not hidden.** Calm wind, impossible values and unparseable lines each have an explicit rule.
- **Checked before release.** 229 unit tests run in CI, and a fake API serves 24 hours of made-up readings in 13 scenes (dawn, day, dusk, overcast, rain, snow, fog, night) so every dashboard state can be checked locally.
- **Automated delivery.** Every change goes through a pull request. When CI passes on `main`, a second workflow deploys to the Lightsail server over SSH.

## Tech stack

Python 3.12 · Apache Kafka · PostgreSQL · FastAPI · Plotly Dash · Gunicorn · Nginx · Docker Compose · AWS Lightsail · GitHub Actions

## Technical documentation

The [Technical Guide](docs/TECHNICAL.md) is a system-design description: requirements, architecture, data model, reliability and trade-offs. The [Deployment and Operations Guide](docs/DEPLOYMENT.md) covers configuration, running it locally, deployment to AWS Lightsail, operations and CI/CD.

## License

Released under the [MIT License](LICENSE).
