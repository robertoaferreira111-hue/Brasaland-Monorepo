# Incident lifecycle — product owner decision

Approved on 30 November 2026. The incidents API may add `POST /api/incidents` and `PATCH /api/incidents/{incident_id}/status`. The OpenAPI test may list those methods.

## Create

`POST /api/incidents` accepts `date`, `location_id`, `category`, `description`, `reporter_id`, and optional `customer_id`.

The server assigns `incident_id` as `BRS-` plus six digits, the next number after the highest stored id. The initial status is `OPEN`. `satisfaction_score` stays null.

`incident_id`, `status`, and `satisfaction_score` are rejected with 422. The create model uses `extra = "forbid"`.

## Status change

`PATCH /api/incidents/{incident_id}/status` accepts only `status`. It is not a generic patch of the incident.

Legal transitions are `OPEN` to `CLOSED` and `OPEN` to `DISCARDED`. `CLOSED` and `DISCARDED` are terminal.

A missing id is 404. A status outside `OPEN`, `CLOSED`, and `DISCARDED` is 422. The same status, or any other transition, is 409. The 409 detail names the attempted transition: `Illegal transition from {current} to {requested}.`

## Authentication and MCP

Both writes require the same staff bearer as the reads.

In MCP, `list` and `get_status` require `MCP_AUTH_INCIDENTS_SCOPE` (`incidents.read`). `create` and `update` require `MCP_AUTH_INCIDENTS_WRITE_SCOPE` (`incidents.write`). A read token that calls create or update receives `INSUFFICIENT_SCOPE` and no HTTP write is sent.
