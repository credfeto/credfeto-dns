# Technitium server settings

Each node's Technitium settings come from git. `scripts/server-settings.conf` lists them, `scripts/server-settings` turns the conf into one `/api/settings/set` request, and `scripts/sync-zones --all` sends it on every `./update`.

## Policy

Every setting that differs from Technitium's default is code: it is set through `scripts/server-settings.conf`, not by hand in the web UI. A setting changed only in the UI is either overwritten on the next `./update` (if the conf lists it) or lost when a node is rebuilt (if it does not). The AI-facing version of this rule is in [ai/local/server-settings.instructions.md](../ai/local/server-settings.instructions.md).

## Authority model: overwrite-always

- Every setting in the conf is sent on every `sync-zones --all` run, so the conf wins over any change made in the UI.
- Settings the conf does not list are not sent, and Technitium leaves them unchanged.
- The request is sent as a form body, with the API token in the query string as for the other API calls.
- If the request fails, `sync-zones` prints a warning and carries on with the zone import; the settings stay as they were and the next run tries again.

## The docker-compose.yml variables are bootstrap only

Technitium reads the `DNS_SERVER_*` variables in `docker-compose.yml` only when its config files under `/data/technitium/config` do not exist yet. After the first start, changing one of them has no effect. `docker-compose.yml` therefore keeps only:

- what a new node needs before its first `./update`: the admin password, HTTPS on 53443, and the server domain;
- the recursion ACL, so a new node is never an open resolver, even briefly.

The conf sets recursion too, so the conf is still what keeps it right afterwards. The forwarder, blocking and log settings that used to be listed in the compose file were stale: the Cloudflare forwarder there had long been replaced by NextDNS on every node. They now live only in the conf.

## Conf format

- One `key=value` per line, split on the first `=` only, so a value may contain `=`.
- `key=` is a valid empty value.
- Blank lines and lines starting with `#` are ignored.
- A line with no `=`, or with nothing before it, is skipped with a warning.
- If a key appears twice, the later value wins.
- Values are URL-encoded when the request is built.
- `${NAME}` is filled from `scripts/.env`. `NODE_NAME` is the exception: it is the host's short name in upper case (`dns-01` becomes `DNS-01`) and cannot be set in `.env`.
- A setting whose placeholder has no value is skipped with a warning rather than sent half-built.
- `forwarders` and `forwarderProtocol` are skipped together. Technitium resets the protocol to `Udp` when it is sent without the forwarder.

`scripts/.env` (untracked; see `scripts/.env.example`) holds the variables used by the conf:

| Variable | Used for |
| --- | --- |
| `NEXTDNS_PROFILE_ID` | The NextDNS profile in the forwarder URL. If it is missing, the forwarder is left unchanged. |

## Zone transfers and NOTIFY are never allowed

Zones are synced from git, so no node should serve or accept zone transfers or NOTIFY. `scripts/server-settings` always sends `zoneTransferAllowedNetworks` and `notifyAllowedNetworks` cleared (the value `false`, which clears a list), whatever the conf says. A conf entry for either is ignored with a warning.

## Checking a change

```sh
./scripts/sync-zones --dry-run
```

This prints the request `configure_server` would send: the URL with the token redacted, then one setting per line. It calls nothing and does not touch the repository. `./scripts/server-settings --dry-run --hostname dns-01` does the same for another node's name.

## Settings audit

### Set by the conf

| Setting | Value | Why |
| --- | --- | --- |
| `recursion`, `recursionNetworkACL` | `UseSpecifiedNetworkACL`; private ranges, ULA, link-local and `2a02:8010:61d5::/48` | Recursion for internal clients only, so the node is not an open resolver |
| `forwarders`, `forwarderProtocol` | `https://dns.nextdns.io/${NEXTDNS_PROFILE_ID}/${NODE_NAME}`, `Https` | NextDNS over DoH, one device path per node. This matches what every node already had, set by hand. |
| `enableBlocking`, `allowTxtBlockingReport` | `true`, `true` | Blocking on, with a TXT report for blocked names |
| `blockListUrls` | The two `abp.markridgwell.com` lists | The only lists in use. The hagezi lists were deliberately turned off. |
| `loggingType` | `File` | Query logging writes through the main log, which drops everything when logging is off |
| `logQueries` | `true` | Every query is logged on every node (the Log Exporter app ships them to VictoriaLogs) |
| `useLocalTime` | `true` | Log timestamps in local time, as the compose file set before |
| `webServiceEnableHttp3` | `true` | HTTP/3 for the admin console |
| `enableDnsOverHttps`, `dnsOverHttpsPort`, `enableDnsOverHttp3` | `true`, `443`, `true` | DNS-over-HTTPS and HTTP/3 |
| `dnsTlsCertificatePath`, `dnsTlsCertificatePassword` | `cert.pfx`, empty | The self-signed certificate the update script generates; it has no password |
| `enableDnsOverTcpProxy`, `dnsOverTcpProxyPort`, `dnsReverseProxyNetworkACL` | `true`, `538`, the two proxies | DNS-over-TLS is terminated by Traefik on the proxies and forwarded with PROXY protocol v2 |

### Enforced by scripts/server-settings

| Setting | Value | Why |
| --- | --- | --- |
| `zoneTransferAllowedNetworks` | cleared | Zones sync from git |
| `notifyAllowedNetworks` | cleared | Zones sync from git |

### Set elsewhere in code

| What | Where |
| --- | --- |
| Zones and their records | `zones/*.db`, imported by `sync-zones` |
| Per-zone query access | `set_query_access` in `scripts/sync-zones` |
| The Log Exporter app and its config | `configure_log_exporter` in `scripts/sync-zones`, from `scripts/log-exporter.json` |
| Admin password, web service HTTPS and port, server domain | `docker-compose.yml` (first run only) |

### Left at Technitium's defaults

Everything else, including:

- cache sizes and serve-stale;
- QPM limits;
- EDNS client subnet;
- DNSSEC validation;
- the protocol and IPv6 options;
- statistics;
- log retention.

None of them is known to have been changed on any node. If one ever needs a non-default value, add it to the conf, and do not change it in the UI.

### UI-managed

These are not server settings, or they hold secrets, and stay out of the conf:

- users, groups and permissions;
- API tokens (the token `sync-zones` uses is created in the UI and kept in `scripts/.env`);
- the admin password after first run;
- one-off cache flushes and other operational actions.
