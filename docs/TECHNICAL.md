# Technical Guide: System Design

The design of the Real-Time Weather Analytics Platform: requirements, architecture, data model, processing, reliability, infrastructure and trade-offs. For a plain-language overview, see the [README](../README.md). For setup, operations, deployment and CI/CD, see the [Deployment and Operations Guide](DEPLOYMENT.md).

## 1. Problem and requirements

Two weather stations (Waverly and East Street) append one JSON line per reading to log files on a station server. The platform turns those files into a live dashboard of current conditions and historical trends.

**Functional requirements**
- Load the full history of both stations and then follow new readings continuously.
- Keep every raw line exactly as received.
- Produce one clean reading per station per minute, with bad readings labelled.
- Provide the latest conditions and day, week, month and year trends.
- Serve the data through an API and a browser dashboard.

**Non-functional requirements**
- **Restart-safe:** any service can stop and restart without losing or duplicating data.
- **Reprocessable:** cleaning rules can change and be re-run over the full history.
- **Fresh:** the newest reading on the dashboard is typically a few minutes old, and a stalled feed is detectable.
- **Small footprint:** the whole platform runs on one 2 GB AWS Lightsail instance.
- **Automated delivery:** every change reaches production through CI and a scripted deployment.

**Scale.** Two stations, polled every 2 minutes. As of December 2026 bronze holds about 1.6 million raw lines (780,409 for East Street and 847,232 for Waverly, figures taken from the server on 2026-12-04), and the full raw history needs about 4–5 GB of disk.

## 2. Architecture

```text
Station log files (Waverly, East Street)
          |
          v
   producer-v2  (polls every 2 min; backfill-v2 loads full history once)
          |
          v
        Kafka  (topic weather-raw-v2, one message per line)
          |
          v
   consumer-v2  -->  bronze.weather_raw      exact lines
                            |
                            v
                silver-v2  -->  silver.weather       one parsed reading per minute, flagged
                                    |
                                    v
                        gold-v2  -->  gold.*         latest + trend buckets
                                          |
                                          v
                                   api-v2 (FastAPI)
                                          |
                                          v
                                    Dash dashboard
                                          |
Internet --> Lightsail firewall --> Nginx :80/:443 --> Dash :8050
```

All four data layers live in one PostgreSQL container, `postgres-v2`.

| Component | Responsibility |
| --- | --- |
| `producer-v2` | Reads new lines from the station log files and publishes each one, unchanged, to Kafka. Stores how far it has read each file. |
| `backfill-v2` | Run by hand when rebuilding from scratch: publishes every station file from line 1. |
| Kafka | Buffers raw-line events and holds consumer-group offsets, so ingestion resumes after an interruption. |
| `consumer-v2` | Writes each line to `bronze.weather_raw` with idempotent inserts. |
| `silver-v2` | Parses new bronze lines into one reading per station and minute, with quality flags and a rejects table. |
| `gold-v2` | Rebuilds the latest-conditions and trend tables the API serves. |
| `postgres-v2` | Holds the `bronze`, `silver`, `gold` and `ops` schemas. |
| `api-v2` | FastAPI service: health, metrics, current-condition, historical-data and ingestion-status endpoints. |
| Dash / Gunicorn | Renders the dashboard from the API. |
| Nginx | Terminates HTTPS and routes the public hostname to the dashboard. |

Prometheus, Grafana, Kafka UI and their exporters are optional and can be started beside the core services (see the [Deployment and Operations Guide](DEPLOYMENT.md)).

## 3. Data model

The pipeline follows a medallion layout (bronze, silver, gold) implemented as four PostgreSQL schemas.

| Layer | Tables | What it holds |
| --- | --- | --- |
| Bronze | `bronze.weather_raw` | The exact station line (`raw_line`, or `raw_bytes` if it is not valid UTF-8) with its station, source file and line number. Unique per station, file and line. |
| Silver | `silver.weather`, `silver.weather_rejects` | One parsed reading per station and minute, with pressure also in hPa and a list of `quality_flags`. Unparseable lines go to the rejects table with a reason. |
| Gold | `gold.weather_latest`, `gold.weather_aggregates` | Latest conditions and the day, week, month and year trend buckets, in the shape the API serves. |
| Ops | `ops.source_checkpoint`, `ops.transform_state` | How far the producer has read each station's files, and how far silver has read bronze. |

Each layer reads only the layer below it. Silver and gold can be rebuilt from bronze at any time.

## 4. Processing flow

1. **Ingest.** `producer-v2` polls the station files every `PRODUCER_POLL_SECONDS` (2 minutes). Each new line becomes one Kafka message: the line is the value, and the station, file and line number are headers.
2. **Bronze.** `consumer-v2` inserts each message into `bronze.weather_raw`. The Kafka offset is committed only after the PostgreSQL transaction commits.
3. **Silver.** Every 30 seconds (`SILVER_INTERVAL_SECONDS`), `silver-v2` takes new bronze rows since its checkpoint, in batches of 5,000 (`SILVER_BATCH_SIZE`), and writes the parsed readings and its new checkpoint in one transaction.
4. **Gold.** Every 180 seconds (`GOLD_INTERVAL_SECONDS`), `gold-v2` rebuilds the latest-conditions and trend tables from silver. A full refresh takes about 80 seconds on a 2 GB instance.
5. **Serve.** `api-v2` reads gold and ops; the dashboard calls the API and refreshes every 2 minutes.

Historical and live lines take the same path, so a backfill and live polling cannot diverge.

## 5. Reliability and failure handling

**Delivery guarantee.** At-least-once delivery with idempotent writes. Bronze is unique per station, file and line, so a replayed message changes nothing.

| Failure | What happens |
| --- | --- |
| Producer restarts | Resumes from `ops.source_checkpoint`; it does not re-read from the start. |
| Bronze consumer crashes mid-batch | The Kafka offset was not committed, so the message is redelivered; the idempotent insert ignores duplicates. |
| Silver crashes mid-batch | Rows and checkpoint are written in one transaction, so a batch is either fully applied or not at all. |
| Consumer loses its Kafka group | A watchdog restarts the consumer. |
| Feed stalls silently | `/health/data` returns 503 when the newest reading is stale, so an external uptime monitor can alert. |
| Line cannot be parsed | Written to `silver.weather_rejects` with the reason; nothing is dropped without a trace. |
| Silver or gold logic changes | Rebuild from bronze; no need to re-fetch from the stations. |
| Instance is lost | PostgreSQL and Kafka data sit on the instance's disk, so backups matter. Bronze can be rebuilt from the station files with `backfill-v2` while the stations still hold the history. |

`ops` progress is visible through `/ingestion-status`: `silver_pending_lines` is the number of bronze lines silver has not processed, and `0` means silver and gold are caught up.

## 6. Data quality

Cleaning rules are explicit and live in silver. Bad readings are kept and labelled rather than silently averaged in or skipped.

| Situation | Silver | Gold |
| --- | --- | --- |
| Calm wind (`dir_avg_deg = -1`) | Stored as empty, flagged `calm_no_direction` | Shown as N/A instead of `-1°` |
| Impossible value (for example negative light, or pressure far outside the range of real weather) | Kept, flagged `out_of_range:<column>` | Left out of averages and of the latest reading |
| Same station and minute received twice | The later line wins | — |
| Not JSON, no timestamp or no station | Written to `silver.weather_rejects` with the reason | — |

Real examples: an East Street pressure glitch in May 2025 and a Waverly light reading of −64,380 lux on 2026-06-15.

## 7. API and dashboard

`api-v2` serves the gold layer to the dashboard. It exposes health, metrics, current-condition, historical-data and ingestion-status endpoints, plus `/health/data` for freshness.

The Plotly Dash dashboard is a single-screen view per station (live temperature, a 24-hour curve and six cards for wind speed, wind direction, humidity, pressure, rainfall and light) with a trends pop-up (24-hour, 7-day, 30-day and 1-year windows, both stations side by side, chart or paged table, CSV download). The background sky and a sun or moon icon follow the newest readings and the time of day. The layout fits any window from iPad width up. It runs behind Gunicorn and Nginx and reads its data from `api-v2`.

## 8. Infrastructure and deployment topology

- **One instance.** A single AWS Lightsail Ubuntu instance (2 GB for the core platform) runs everything with Docker Compose. One shared Python image builds the producer, consumer, silver, gold, API and dashboard containers; PostgreSQL and Kafka use their official images.
- **Persistence.** PostgreSQL and Kafka data are bind-mounted from `local-data/` on the host, so removing or recreating a container does not remove data. This is storage, not a backup.
- **Network.** Only ports 80 and 443 (and SSH) are public. Nginx terminates HTTPS (Let's Encrypt) and routes to the dashboard. PostgreSQL, Kafka and every direct container port stay private.
- **Delivery.** Every change goes through a pull request. GitHub Actions CI runs a syntax check, the unit tests, Compose validation and an image build. When CI passes on `main`, a second workflow deploys over SSH with a fast-forward-only pull and `./start`, which rebuilds the image and starts or updates the services while keeping the server-managed `.env` and `local-data/`. Details are in the [Deployment and Operations Guide](DEPLOYMENT.md).
- **Security.** Secrets stay out of Git (a server-managed `.env` and GitHub Secrets). The server uses a read-only deploy key and a pinned SSH host key.

## 9. Testing

229 unit tests run in CI, covering the producer, bronze consumer, silver, gold, schema, data-health checks, API tables, the dashboard and the sky and weather-scene logic. A fake API (`tests/fake_api.py`) serves 24 hours of made-up readings in 13 scenes (dawn, day, dusk, overcast, rain, snow, fog, night and more), so every dashboard state can be checked locally before release. The migration to this pipeline was validated against the previous one bucket by bucket (see [Migration history](#12-migration-history)).

## 10. Design decisions and trade-offs

| Decision | Why | Cost or limit |
| --- | --- | --- |
| Keep every raw line in bronze | Any cleaning rule can be re-run over the full history | Extra storage (about 4–5 GB) |
| One PostgreSQL container with four schemas | Fits a 2 GB instance and keeps the stack small | Single point of failure; no read replicas |
| Idempotent writes plus at-least-once delivery | Simple, and safe to restart anywhere | Needs unique keys and careful offset ordering |
| Gold is rebuilt, not patched | Simple and always consistent with silver | A full refresh takes about 80 seconds, so gold runs every 3 minutes |
| Polling the station files | The stations only write log files | Data is typically a few minutes old |
| Timestamps are local time without a time zone | Matches the station files | The daylight-saving hour each November is counted twice |
| Single instance, deployed from source | Low cost and easy to reason about | No high availability; backups must be taken off the instance |

## 11. Known limitations and future work

- Refresh gold incrementally instead of rebuilding a full year each time.
- Store timestamps in UTC so the daylight-saving hour is not counted twice.
- Export bronze nightly to S3 so the raw history survives the loss of the instance.
- Cache `/latest` and `/health/data` in the dashboard server so API load does not grow with the number of open browser tabs.
- Move the helpers the medallion code still imports from the original `producer.py` and `consumer.py`, then delete the original pipeline's code.
- Show "Calm" instead of N/A when the wind is calm.
- Add automated PostgreSQL backups with an off-instance restore test, and the CI/CD hardening items listed in the [Deployment and Operations Guide](DEPLOYMENT.md).

## Repository structure

```text
.
├── compose.yaml
├── Dockerfile
├── requirements.txt
├── .env.example
├── start / stop / status
├── .github/workflows/        ci.yml, deploy.yml
├── src/weather_platform/
│   ├── api.py
│   ├── config.py
│   ├── medallion/            schema, raw_producer, bronze_consumer, silver, gold, compare_api
│   └── dashboard/
├── tests/
├── monitoring/               optional Prometheus and Grafana configuration
└── local-data/               created at runtime, excluded from Git
```

## 12. Migration history

Until December 2026 the platform ran an earlier design: a producer and backfill published parsed observations to Kafka, a consumer wrote them to a single `weather` table, and an aggregator built the trend tables. It kept no copy of the raw lines, so a new cleaning rule could not be applied to history; lines that failed to parse were dropped without a trace; and every deploy re-ran a reconciliation backfill.

The medallion pipeline was built beside it, filled from the same station files, and compared bucket by bucket through both APIs (`weather_platform.medallion.compare_api`) before the dashboard was switched to it and the original services were removed. It has been the only pipeline since December 2026.

The comparison found three kinds of difference, all expected:

- **Flagged readings,** such as the −64,380 lux glitch, which gold leaves out. The original pipeline averaged these into its charts.
- **A gap in the original database** from 2026-08-14 07:00 to 2026-08-15 22:40, which the medallion pipeline filled from the station files.
- **The daylight-saving hour on 2026-11-01,** when 1–2 AM happened twice. Timestamps are local time without a time zone, so that bucket mixes two hours of readings in both designs.

A final `pg_dump` of the original database was kept off the instance.

The original code is still in the repository and is no longer run: `backfill.py`, `aggregation.py` and `ingestion_state.py`. `producer.py` and `consumer.py` remain only because the medallion code imports a shared file-listing helper and the watchdog and parsing helpers from them.
