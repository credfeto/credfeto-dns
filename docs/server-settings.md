# Technitium server settings

Each node's Technitium settings and apps come from git. `scripts/server-settings.conf` lists the settings, `scripts/server-settings` turns the conf into one `/api/settings/set` request, and `scripts/sync-zones --all` sends it on every `./update`. The apps are listed in `scripts/technitium-apps.json` and applied by `scripts/technitium-apps` in the same run (see [Apps](#apps)).

## Policy

Every setting that differs from Technitium's default is code: it is set through `scripts/server-settings.conf`, not by hand in the web UI. The same goes for apps: every installed app, its version and its config are in `scripts/technitium-apps.json`. A setting changed only in the UI is either overwritten on the next `./update` (if the conf lists it) or lost when a node is rebuilt (if it does not). The AI-facing version of this rule is in [ai/local/server-settings.instructions.md](../ai/local/server-settings.instructions.md).

## Authority model: overwrite-always

- Every setting in the conf is sent on every `sync-zones --all` run, so the conf wins over any change made in the UI.
- Settings the conf does not list are not sent, and Technitium leaves them unchanged.
- The request is sent as a form body, with the API token in the query string as for the other API calls.
- If the request fails, `sync-zones` prints a warning and carries on with the zone import; the settings stay as they were and the next run tries again.

## The docker-compose.yml variables are bootstrap only

Technitium reads the `DNS_SERVER_*` variables in `docker-compose.yml` only when its config files under `/data/technitium/config` do not exist yet. After the first start, changing one of them has no effect. `docker-compose.yml` therefore keeps only:

- what a new node needs before its first `./update`: the admin password, HTTPS on 53443, and a server domain. The compose file serves every node, so it sets the generic `dns-server`; the conf replaces it with `dns-NN.markridgwell.com` on the first `./update`;
- the recursion ACL, so a new node is never an open resolver, even briefly.

The conf sets recursion too, so the conf is still what keeps it right afterwards. The forwarder, blocking and log settings that used to be listed in the compose file were stale: the Cloudflare forwarder there had long been replaced by NextDNS on every node. They now live only in the conf.

## Conf format

- One `key=value` per line, split on the first `=` only, so a value may contain `=`.
- `key=` is a valid empty value.
- Blank lines and lines starting with `#` are ignored.
- A line with no `=`, or with nothing before it, is skipped with a warning.
- If a key appears twice, the later value wins.
- Values are URL-encoded when the request is built.
- `${NAME}` is filled from `scripts/.env`. `NODE_NAME` and `NODE_HOST` are the exceptions: they are the host's short name in upper case (`DNS-01`) and lower case (`dns-01`), and cannot be set in `.env`.
- A setting whose placeholder has no value is skipped with a warning rather than sent half-built.
- `forwarders` and `forwarderProtocol` are skipped together. Technitium resets the protocol to `Udp` when it is sent without the forwarder.

`scripts/.env` (untracked; see `scripts/.env.example`) holds the variables used by the conf:

| Variable | Used for |
| --- | --- |
| `NEXTDNS_PROFILE_ID` | The NextDNS profile in the forwarder URL. If it is missing, the forwarder is left unchanged. |

## Zone transfers and NOTIFY are never allowed

Zones are synced from git, so no node should serve or accept zone transfers or NOTIFY. `scripts/server-settings` always sends `zoneTransferAllowedNetworks` and `notifyAllowedNetworks` cleared (the value `false`, which clears a list), whatever the conf says. A conf entry for either is ignored with a warning.

## Blocked domains

`scripts/blocked-domains.conf` is the whole server-level Blocked zone (Blocked in the web UI; the block lists in `blockListUrls` are separate). `scripts/blocked-domains` makes each node's Blocked zone match it on every `sync-zones --all` run, right after the server settings:

- a name in the conf that the node lacks is added, in one `/api/blocked/import` call;
- a name on the node that the conf does not list is deleted with `/api/blocked/delete`, so a name added only in the UI is removed, and removing a name from the conf unblocks it on the next run;
- the node's list is read with `/api/blocked/export`; if that fails, nothing is changed. Any other failed call is a warning and the next run tries again. Technitium reports errors as HTTP 200 with `"status":"error"`, so every reply is checked for `"status":"ok"`;
- an unreadable conf changes nothing; a conf with no names empties the zone.

A blocked name covers itself and every name under it, for every client on every network, and is answered by the node itself. `blockingType=NxDomain` (pinned in the conf) makes the answer NXDOMAIN with the node's own SOA. The conf blocks the encrypted DNS canaries, so they are answered locally instead of by NextDNS (#135):

| Name | Why |
| --- | --- |
| `use-application-dns.net` | Firefox turns automatic DNS-over-HTTPS off when it gets NXDOMAIN |
| `mask.icloud.com`, `mask-h2.icloud.com` | Apple devices turn iCloud Private Relay off on this network when they get NXDOMAIN |

`icloud.com` itself and its other names are not blocked. To check a node, `dig @127.0.0.1 use-application-dns.net A` must return NXDOMAIN with an authority SOA that is not `negative-caching.nextdns.io`; the same for the two Apple names. To roll back, remove the names from the conf and run `./scripts/sync-zones --all` (or wait for the sync timer).

## Checking a change

```sh
./scripts/sync-zones --dry-run
```

This prints the request `configure_server` would send (the URL with the token redacted, then one setting per line), then the names `configure_blocked_domains` blocks, then the apps `configure_apps` would install or remove. It calls nothing and does not touch the repository. `./scripts/server-settings --dry-run --hostname dns-01` does the same for another node's name.

## Settings audit

### Set by the conf

| Setting | Value | Why |
| --- | --- | --- |
| `dnsServerDomain` | `${NODE_HOST}.markridgwell.com` | Each node names itself `dns-NN.markridgwell.com` |
| `ipv6Mode` | `Preferred` | Prefer IPv6 when resolving, per the IPv6-everywhere policy. Sent as `ipv6Mode`, which replaced `preferIPv6=true` |
| `dnssecValidation` | `false` | The NextDNS upstream validates (default `true`) |
| `cacheMinimumRecordTtl` | `120` | No record is cached for less than 2 minutes (default `10`) |
| `enableInMemoryStats` | `true` | Dashboard statistics in memory only, not written to disk (default `false`) |
| `recursion`, `recursionNetworkACL` | `UseSpecifiedNetworkACL`; private ranges, ULA, link-local and `2a02:8010:61d5::/48` | Recursion for internal clients only, so the node is not an open resolver |
| `forwarders`, `forwarderProtocol` | `https://dns.nextdns.io/${NEXTDNS_PROFILE_ID}/${NODE_NAME}`, `Https` | NextDNS over DoH, one device path per node. This matches what every node already had, set by hand. |
| `enableBlocking`, `allowTxtBlockingReport` | `true`, `true` | Blocking on, with a TXT report for blocked names |
| `blockingType` | `NxDomain` | Blocked names get NXDOMAIN. Pinned (it is the default) so it can't be changed in the UI and survive |
| `blockListUrls` | The two `abp.markridgwell.com` lists | The only lists in use. The hagezi lists were deliberately turned off. |
| `loggingType` | `File` | Query logging writes through the main log, which drops everything when logging is off |
| `logQueries` | `true` | Every query is logged on every node. The Log Exporter app ships them to VictoriaLogs, the only query-log sink |
| `maxLogFileDays` | `7` | Local log files are only the Log Exporter feed; VictoriaLogs keeps 30 days. 365 days (~25 MB/day) would fill the root disk |
| `useLocalTime` | `true` | Log timestamps in local time, as the compose file set before |
| `webServiceEnableHttp3` | `true` | HTTP/3 for the admin console |
| `webServiceHttpToTlsRedirect` | `true` | Plain HTTP on 5380 redirects to HTTPS on 53443. Technitium cannot turn the HTTP listener off, so `./update` also removes any firewall rule that lets 5380 in |
| `enableDnsOverHttps`, `dnsOverHttpsPort`, `enableDnsOverHttp3` | `true`, `443`, `true` | DNS-over-HTTPS and HTTP/3 |
| `enableDnsOverHttp` | `false` | No plain-HTTP DoH on port 80; DoH reaches the nodes over HTTPS |
| `enableDnsOverQuic` | `false` | No DNS-over-QUIC. Pinned (it is the default) so it can't be turned on in the UI and survive |
| `dnsTlsCertificatePath`, `dnsTlsCertificatePassword` | `cert.pfx`, empty | The self-signed certificate the update script generates; it has no password |
| `enableDnsOverTcpProxy`, `dnsOverTcpProxyPort`, `dnsReverseProxyNetworkACL` | `true`, `538`, the two proxies | DNS-over-TLS is terminated by Traefik on the proxies and forwarded with PROXY protocol v2 |
| `enableDnsOverUdpProxy` | `false` | Nothing sends UDP PROXY, so only the TCP listener on 538 is on |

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
| Server-level Blocked zone | `scripts/blocked-domains.conf`, applied by `scripts/blocked-domains` (see [Blocked domains](#blocked-domains)) |
| Apps, their versions and configs | `scripts/technitium-apps.json`, applied by `scripts/technitium-apps` (see [Apps](#apps)) |
| Admin password, web service HTTPS and port, server domain | `docker-compose.yml` (first run only) |

### Left at Technitium's defaults

Everything else, including:

- cache sizes and serve-stale;
- QPM limits;
- EDNS client subnet;
- the UDP socket pool (its excluded ports default to the web service HTTPS port, 53443);
- the log folder (`/var/log/technitium/dns`, the default when the config folder is given, as the image does);
- log retention.

A setting that needs a non-default value goes in the conf, never only in the UI.

## Apps

`scripts/technitium-apps.json` lists the apps every node must have, the oldest version each may be, its download URL and its config file, plus the apps that must not be installed. `scripts/technitium-apps` runs on every `sync-zones --all`:

- a missing app is installed from its URL, and an older one is updated from it. A newer version is left alone, because Technitium updates its apps by itself;
- an app with a config file has that file saved as its config on every run, so a change made in the UI is put back;
- an app under `uninstall` is removed if it is found;
- any other installed app is reported as a warning and left installed;
- an app installed in this run whose config then fails to save is uninstalled again, with a warning, so its default config never stays live.

| App | Config | Why |
| --- | --- | --- |
| Log Exporter | `scripts/log-exporter.json` | Ships every query as syslog to VictoriaLogs on `monitoring.lan`. `sync-zones` re-saves its config when VictoriaLogs has seen nothing from the node for 15 minutes |
| DNS64 | `scripts/dns64.json` | Synthesises `64:ff9b::/96` AAAA records for IPv4-only names (not RFC 1918), which NAT64 through TAYGA on OPNsense needs |
| DNS Rebinding Protection | `scripts/dns-rebinding-protection.json` | On, with the app's default private networks and domains |
| Advanced Blocking | `scripts/advanced-blocking.json` | Media VLAN only: blocks live TV and Roku ads, keeps on-demand (see [Media VLAN blocking](#media-vlan-blocking)) |
| Auto PTR | uninstalled | Unused: no zone has an `APP` record, and every PTR is in the reverse zones in git |
| Filter AAAA | uninstalled | Unused: it was installed with filtering off |
| Query Logs (SQL Server) | uninstalled | Query logs go only through the Log Exporter to VictoriaLogs |

### Media VLAN blocking

The Advanced Blocking app lets the Media VLAN (VLAN 15: the TVs and Rokus) watch on-demand TV but not live TV. Live and on-demand use different hostnames for ITV, Channel 4 and Channel 5, but often the same CDN addresses, and all of it is HTTPS, so a DNS block is the only clean way to separate them. The rules were found on 2026-12-05 by testing each UK broadcaster app on a Roku while capturing its DNS lookups.

| Rule | Blocks | Leaves working |
| --- | --- | --- |
| `(^\|-)live-[^.]*\.([a-z0-9-]+\.)?content\.itv\.com$` | ITV live streams (`live-blue-irdeto-ms.netskrt.content.itv.com`, `dar-live-red-v2l-ms.fastly.content.itv.com`) | ITV on-demand (`vod-*.content.itv.com`, `magni.itv.com`) |
| `^nownext\.oasvc\.itv\.com$` | ITV "now/next" live guide (the app shows an error page) | The rest of the ITV app |
| `(^\|\.)live\.([a-z0-9-]+\.)*c4assets\.com$` | Channel 4 live (`olsp.live.dash.c4assets.com`) | C4 on-demand (`cf.jos.c4assets.com`, `ic.c4assets.com`) |
| `^[0-9a-f]{32}\.channel5\.com$` | Channel 5 live (`00f5f8579b5d647e0e619d3493705510.channel5.com`, the same name for every C5 channel) | C5 on-demand (`akadash0.akamaized.net`) and `cassie-auth.channel5.com` |
| `(^\|\.)ravm\.tv$` | Roku ads and sponsored tiles (`display.ravm.tv`) | The Roku home screen |

- Only the Media networks are in `networkGroupMap`. Every other network has no group, so it is unaffected. Add VLANs there, never `0.0.0.0/0`.
- `blockAsNxDomain` is true, so apps fail fast instead of hanging.
- A DNS block doesn't cut an open connection. A stream already playing carries on until the app is restarted, so test after an app restart.
- Roku's "Top picks for me" home row can't be removed by DNS: blocking `navigation.sr.roku.com`, `api2.sr.roku.com` and `images.sr.roku.com` changed nothing (it comes with `api.roku.com`), so don't add those.
- iPlayer needs nothing here: `bbc.co.uk` and `bbci.co.uk` already return NXDOMAIN house-wide from upstream.

### UI-managed

These are not server settings, or they hold secrets, and stay out of the conf:

- users, groups and permissions;
- API tokens (the token `sync-zones` uses is created in the UI and kept in `scripts/.env`);
- the admin password after first run;
- one-off cache flushes and other operational actions.
