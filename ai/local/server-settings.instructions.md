# Technitium server settings

[Back to Local AI Memory Index](index.md)

## Every non-default setting is code

* Every Technitium server setting that differs from its default is set through `scripts/server-settings.conf`, which `scripts/sync-zones --all` applies on every `./update` (see [Server settings](../../docs/server-settings.md)).
* A conf entry wins over any change made in the web UI (overwrite-always), so change a setting by editing the conf, never only in the UI.
* The same rule covers apps: every installed app, its minimum version, download URL and config file is listed in `scripts/technitium-apps.json`, and an app that must not be installed is listed under `uninstall`. Change an app's config by editing its JSON file next to the manifest, never only in the UI.
* The server-level Blocked zone is `scripts/blocked-domains.conf`, applied by `scripts/blocked-domains`: a name on a node that the conf does not list is deleted, so block or unblock a name by editing the conf, never only in the UI.
* Query logs go only through the Log Exporter app to VictoriaLogs. Never add another query-log app.
* Settings the conf does not list are left as they are. The settings that stay UI-managed are listed in `docs/server-settings.md`; keep that list current.
* The `DNS_SERVER_*` variables in `docker-compose.yml` are first-run bootstrap only. Do not add new ones to change an existing server: they have no effect once the config files exist.
* Secrets and per-site identifiers (the API token, the NextDNS profile id) go in the untracked `scripts/.env` and are referenced from the conf as `${NAME}`, never written into a tracked file. `NODE_NAME` and `NODE_HOST` come from the host's name (`dns-01` becomes `DNS-01` and `dns-01`).
* `zoneTransferAllowedNetworks` and `notifyAllowedNetworks` must stay empty: zones sync from git, never by AXFR or NOTIFY. `scripts/server-settings` enforces this; do not list them in the conf or relax the enforcement.
* `forwarderProtocol` is only applied together with `forwarders` (Technitium falls back to `Udp` without it), so keep the two in the same group.
* Check a change with `./scripts/sync-zones --dry-run`, which prints the settings request with the token redacted and the app manifest, and calls nothing.
