# Catalog read — product owner decision

Approved on 30 November 2026. There is no inventory service in this repository, and none is added here.

The MCP read tool uses the Supplier Directory, which is already implemented and approved. `query_inventory` calls the live suppliers API:

- `list` sends `GET /suppliers`, with optional `country` and `category`
- `get` sends `GET /suppliers/{supplier_id}`

The base URL is `INCIDENTS_API_BASE_URL`, the same company API. The staff bearer is `INCIDENTS_API_TOKEN`. Telemetry seed data is not a catalog and is not read.

A write is rejected before that scope check and before any HTTP call. The tool result is `INVENTORY_WRITE_FORBIDDEN` with `Inventory tool is read-only. Write operations are not permitted on this MCP server.` A missing handler is not the rejection.

This substitution is recorded for the pull request: the product owner approved the Supplier Directory as the catalog because an inventory service is not part of this repository.
