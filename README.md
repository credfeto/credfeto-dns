# credfeto-dns

Technitium DNS Server running in Docker with host networking, managed block lists, and version-controlled zone files.

See `CHANGELOG.md` for release history and notable changes.

## Prerequisites

- Docker with Compose plugin
- `firewall-cmd` (firewalld) for the inbound rules
- `nft` (nftables) and `python3` for the egress table
- `systemd`
- Port 53 available on the host - disable the systemd-resolved stub listener if present:

  ```sh
  sudo systemctl disable --now systemd-resolved
  ```

## First-time setup

### 1. Configure the admin password

```sh
cp .env.example .env
# Edit .env and set a strong DNS_ADMIN_PASSWORD
```

Set `UPDATE_MINUTE` in `.env` to the minute past each hour at which this server
updates its container image; give each DNS server a different minute (see
[Scheduled updates](#scheduled-updates)).

### 2. Install the zone sync timer

```sh
cp scripts/.env.example scripts/.env
# Leave DNS_API_TOKEN blank for now - fill it in after step 4
./install
```

This installs a systemd timer that runs `scripts/sync-zones` every 15 minutes.

### 3. Start the server and apply firewall rules

```sh
./update
```

This creates `/data/technitium/config` and `/data/technitium/logs`, starts the container, ensures all firewall rules are in place, and installs `dns-update.timer`.

### 4. Generate an API token

Open the admin UI through its proxy route `https://dns-0N.markridgwell.com` (the host firewall lets only the two proxies reach port 53443; on the box itself `https://localhost:53443` also works), log in with the password from `.env`, then go to **Settings → API Keys** and create a token. Paste it into `scripts/.env`:

```sh
DNS_API_TOKEN=your-token-here
```

### 5. Import zones

Paste the API token into `scripts/.env`, then run `./update` again. At the end of `update`, `sync-zones --all` is called automatically and imports every `.db` file in `zones/` into Technitium.

The imported zones are persisted by Technitium in the same directory (as `.zone` files, which are `.gitignore`d).

---

## Day-to-day operations

### Updating

```sh
./update
```

Pulls the latest repo changes and the container image, recreates the container if its image or config changed, applies firewall rules, then imports all zones via `sync-zones --all`. `dns-update.timer` runs it hourly (see [Scheduled updates](#scheduled-updates)).

### Scheduled updates

`update` installs and enables `dns-update.timer`, which runs `update` as root through `dns-update.service` once an hour, at a fixed minute with no random delay. Nothing else updates the container image.

Each run:

1. Pulls the checkout (`git pull --ff-only`) and, when that brought new commits, re-runs the new `update` once.
2. Pulls the image (`docker compose pull`) and runs `docker compose up -d --remove-orphans`, which recreates the container only when its image or config changed, then removes dangling images (`docker image prune -f`). A run with nothing new recreates nothing.
3. When run by hand, or when the pull brought new commits, also applies the host config: certificate, egress table, inbound firewall rules, server settings, apps and every zone (`sync-zones --all`). A scheduled run with no new commits skips this, so it never reloads the firewall.
4. Exits non-zero on any failure, so a failed run shows in `systemctl --failed`.

A manual `update`, the timer and `sync-zones` all hold `/run/dns-update.lock`, so no two of them pull at once: a manual run while the timer's run is active stops with an error, a timer run waits up to 2 minutes for a manual run or a zone sync and is skipped if it is still held, and `sync-zones` skips its run while an update is active (the next run catches up). The `update` that `sync-zones` runs for host config changes runs under the lock `sync-zones` already holds. As root, `update` runs git as the checkout's owner.

| Variable        | Required | Default                               | Description                                                        |
|-----------------|----------|---------------------------------------|--------------------------------------------------------------------|
| `UPDATE_MINUTE` | No       | minute of `WATCHTOWER_SCHEDULE`, `12` | Minute past each hour (`0`-`59`) at which `dns-update.timer` runs. |

When `UPDATE_MINUTE` is unset, the minute comes from the minute field of an old `WATCHTOWER_SCHEDULE` still in `.env` (`0 17 * * * *` or `17 * * * *` gives minute `17`), so a server keeps its old Watchtower slot without an `.env` edit; with neither set, the timer runs at minute `12`, the old Watchtower default. Each of the six servers must have its own minute, so that no two restart Technitium together: two servers that both fall back to the default would update in the same minute. A schedule whose minute is not a single number (`*`, `*/5`, a list) stops `update` before it changes anything: set `UPDATE_MINUTE` instead. After changing `UPDATE_MINUTE`, run `./update` to apply it.

To update by hand and check the timer:

```sh
./update
systemctl list-timers dns-update.timer
journalctl -u dns-update.service --since -1d
```

### Zone changes

Edit zone files in `zones/`, commit, and push. The systemd timer will pick up the changes within 15 minutes and import the updated zones via the Technitium API. Each import makes the node's zone exactly the file: records not in the file are deleted (the SOA is kept). An import that fails is retried on every run until it works; the last commit whose zones all imported is recorded in `/var/lib/credfeto-adguard-home/zones-imported-head`, and a node without that record imports every zone once. Changes to `update` (firewall rules), `docker-compose.yml`, the egress table builder (`scripts/egress`), its units, `scripts/github-egress-ranges` or the server settings (`scripts/server-settings`, `scripts/server-settings.conf`) are applied the same way: `sync-zones` runs `./update` when the checkout is ahead of the commit `./update` last applied (recorded in `/var/lib/credfeto-adguard-home/applied-head`). To apply immediately:

```sh
./scripts/sync-zones
```

To import all zones regardless of git state (e.g. after a fresh deploy):

```sh
./scripts/sync-zones --all
```

### Restarting the container

```sh
docker compose restart dns-server
```

---

## Scripts

| Script | Purpose |
| --- | --- |
| `install` | Installs and enables the systemd timer for zone sync |
| `update` | Full update: pull repo and image, start container, apply firewall rules, install `dns-update.timer` |
| `scripts/sync-zones` | Skip the run while `update` holds `/run/dns-update.lock`, else pull latest (holding the lock); import zones changed since the last fully imported commit via API, each one replacing the node's zone exactly. Refreshes the egress table first. If the pulled commits change host config (`update`, `docker-compose.yml`, `scripts/egress`, its units, `scripts/github-egress-ranges`, `scripts/server-settings`, `scripts/server-settings.conf`, `scripts/technitium-apps` or its JSON files) that hasn't been applied yet, it runs `./update` instead. `--all` imports every zone and applies the server settings and apps. `--dry-run` prints the server settings request and the app manifest without calling the API. |
| `scripts/technitium-apps` | Installs, configures and removes the Technitium apps listed in `scripts/technitium-apps.json` (see [Apps](docs/server-settings.md#apps)). Called by `sync-zones --all`. |
| `scripts/server-settings` | Builds the `/api/settings/set` request from `scripts/server-settings.conf` (see [Server settings](docs/server-settings.md)). Called by `sync-zones --all`; `--dry-run` prints it with the token redacted. |
| `scripts/egress` | Builds and loads the egress nftables table `inet dns_egress` (installed as `/usr/local/bin/dns-egress`; run by `update`, `sync-zones` and `dns-egress-refresh.timer`). Loads only when the rendered table differs from the loaded one. |
| `scripts/update-github-egress-ranges` | Regenerates `scripts/github-egress-ranges` from <https://api.github.com/meta>. Run by the `Repo: Update GitHub egress ranges` workflow, not on a DNS node. |
| `reset` | Stop and remove containers, then run `update` |
| `scripts/replace-proxy-ip` | Replace a proxy address in every zone's A/AAAA records and bump each changed zone's serial. `--dry-run` lists the files without changing them. |
| `scripts/check-proxy-ips` | Fail if any zone carries some, but not all, of the proxy addresses. Run offline by `scripts/self-test`. |
| `scripts/check-zone-sync` | Fail if any internal A/AAAA record has no matching PTR, or any PTR target has no A/AAAA record for its address. Run by the `PR: Zone Sync Check` workflow. |
| `scripts/check-zone-names` | Fail if a zone holds a name that belongs in a sub-zone, or a parent-zone name for a sub-zone host that isn't a CNAME to it (see [Zone name rules](#zone-name-rules)). Run by the `PR: Zone Lint` workflow. |

## Files

| Path | Purpose |
| --- | --- |
| `.env` | Admin password (not committed) |
| `.env.example` | Template for `.env` |
| `scripts/.env` | API token for zone sync and the NextDNS profile id (not committed) |
| `scripts/.env.example` | Template for `scripts/.env` |
| `scripts/server-settings.conf` | Technitium server settings, applied on every `./update` (see [Server settings](docs/server-settings.md)) |
| `scripts/technitium-apps.json` | Technitium apps and their config files, applied on every `./update` (see [Apps](docs/server-settings.md#apps)) |
| `zones/` | Version-controlled zone files, mounted into the container |
| `docker-compose.yml` | Container definition; its `DNS_SERVER_*` variables apply on first run only |

## Data directories

| Host path | Container path | Contents |
| --- | --- | --- |
| `/data/technitium/config` | `/etc/dns` | Technitium configuration (persists across restarts) |
| `/data/technitium/logs` | `/var/log/technitium/dns` | DNS query logs |
| `./zones` | `/etc/dns/config/zones` | Zone files (version-controlled) |

## Zone file layout

Zones are maintained as BIND-format `.db` files in `zones/`. Technitium writes its internal `.zone` files alongside them (`.gitignore`d).

| File | Zone type | Purpose |
| --- | --- | --- |
| `lan.db` | Primary | `.lan` hostnames not yet in a VLAN zone (VLANs 29-39), plus CNAMEs to sub-zone hosts; the flat names of hosts moved into a VLAN zone are kept as deprecated CNAMEs |
| `dns.lan.db` | Primary | DNS server hostnames |
| `storage.lan.db` | Primary | Storage VLAN hosts (NASes) |
| `iot.lan.db` | Primary | IoT VLAN hosts (VLAN 5, 192.168.34.0/24) |
| `homeassistant.lan.db` | Primary | Home Assistant VLAN hosts (VLAN 35, 192.168.35.0/24): the gateway and Home Assistant |
| `mainwired.lan.db` | Primary | MainWired VLAN hosts (VLAN 28, 192.168.28.0/24); so far the gateway and DHCP servers |
| `servers.lan.db` | Primary | Servers VLAN hosts (VLAN 3, 192.168.150.0/24): the DHCP servers and other servers |
| `printers.lan.db` | Primary | Printers VLAN hosts (VLAN 4, 192.168.66.0/24) |
| `work.lan.db` | Primary | Work VLAN hosts (VLAN 9, 192.168.90.0/24); the apex also holds the work host's A record, because this zone shadows the old flat `work.lan` name |
| `mgmt.lan.db` | Primary | Management VLAN hosts (VLAN 12, 192.168.86.0/24): the Proxmox nodes |
| `databases.lan.db` | Primary | Databases VLAN hosts (VLAN 13, 192.168.130.0/24) |
| `dmz.lan.db` | Primary | DMZ VLAN hosts (VLAN 14, 192.168.140.0/24): the proxies |
| `mon.lan.db` | Primary | Monitoring VLAN hosts (VLAN 16, 192.168.160.0/24) |
| `dev.lan.db` | Primary | Development VLAN hosts (VLAN 18, 192.168.180.0/24) |
| `assist.lan.db` | Primary | Assistant VLAN hosts (VLAN 19, 192.168.190.0/24) |
| `dev.cache.lan.db` | Primary | Development cache VLAN hosts (VLAN 20, 192.168.200.0/24) |
| `linux.cache.lan.db` | Primary | Linux cache VLAN hosts (VLAN 21, 192.168.210.0/24) |
| `finance.lan.db` | Primary | Finance VLAN hosts (VLAN 23, 192.168.230.0/24) |
| `testing.lan.db` | Primary | Testing VLAN hosts (VLAN 24, 192.168.24.0/24) |
| `35.168.192.in-addr.arpa.db` | Primary | Reverse (PTR) for the Home Assistant VLAN 35, 192.168.35.0/24 |
| `29.168.192.in-addr.arpa.db` | Primary | Reverse (PTR) for the Keys VLAN 29, 192.168.29.0/24 |
| `31.168.192.in-addr.arpa.db` | Primary | Reverse (PTR) for the Media apps VLAN 31, 192.168.31.0/24 |
| `32.168.192.in-addr.arpa.db` | Primary | Reverse (PTR) for the Network config VLAN 32, 192.168.32.0/24 |
| `33.168.192.in-addr.arpa.db` | Primary | Reverse (PTR) for the Registry VLAN 33, 192.168.33.0/24 |
| `36.168.192.in-addr.arpa.db` | Primary | Reverse (PTR) for the Memory VLAN 36, 192.168.36.0/24 |
| `37.168.192.in-addr.arpa.db` | Primary | Reverse (PTR) for the Gickup VLAN 37, 192.168.37.0/24 |
| `38.168.192.in-addr.arpa.db` | Primary | Reverse (PTR) for the Dispatcher VLAN 38, 192.168.38.0/24 |
| `39.168.192.in-addr.arpa.db` | Primary | Reverse (PTR) for the Git Services VLAN 39, 192.168.39.0/24 |
| `5.3.0.0.5.d.1.6.0.1.0.8.2.0.a.2.ip6.arpa.db` | Primary | IPv6 reverse (PTR) for the Home Assistant VLAN 35, 2a02:8010:61d5:35::/64 |
| `internal.db` | Primary | **Must stay empty** (SOA and NS only). OPNsense's system domain: clients append `internal` as a search domain, so this sink zone makes every `*.internal` name an authoritative NXDOMAIN locally instead of leaking upstream. Open to every VLAN (not `*.lan`) |
| `proxy.markridgwell.com.db` | Primary | A/AAAA records → `192.168.140.250` (proxy-01) and `192.168.140.251` (proxy-02), plus `01.`/`02.` sub-records pinned to each individually |
| `network.lan.db` | Primary | Network device hostnames (firewall, switches, access points) |
| `orchestrator.lan.db` | Primary | Orchestrator hosts |
| `<service>.markridgwell.com.db` | Override | Per-service A/AAAA → both proxy addresses (round-robin) |
| `<resolver>.db` | Override | DoH resolver IP overrides (Cloudflare, Google, Quad9); REFUSED to the Media and IoT VLANs |

**Split-brain DNS:** Each `<service>.markridgwell.com` is its own override zone (not a full `markridgwell.com` zone), so Cloudflare remains authoritative for all other names under `markridgwell.com`.

**Adding a new internal service:**

```sh
# Point a new subdomain at the proxy:
cp zones/audiobookshelf.markridgwell.com.db zones/newservice.markridgwell.com.db
# Edit the $ORIGIN line, commit, push - timer will import within 15 min.
```

**Changing a proxy IP:** There is no CNAME chain; each `<service>.markridgwell.com.db` hardcodes both proxy addresses directly, as do `proxy.markridgwell.com.db` and `dmz.lan.db`. Use `scripts/replace-proxy-ip` to update them all at once:

```sh
# Preview which zone files would change:
./scripts/replace-proxy-ip --dry-run 192.168.140.250 192.168.140.252
# Replace the address in every A/AAAA record and bump each changed zone's serial by 1:
./scripts/replace-proxy-ip 192.168.140.250 192.168.140.252
# Confirm every zone still carries the complete proxy address set:
./scripts/check-proxy-ips 192.168.140.252 192.168.140.251 2a02:8010:61d5:140::250 2a02:8010:61d5:140::251
```

Both scripts accept `--zones DIR` to work on a directory other than `zones/`. `check-proxy-ips` with no address arguments checks the current default set (`192.168.140.250`, `192.168.140.251`, `2a02:8010:61d5:140::250` and `2a02:8010:61d5:140::251`), which `scripts/self-test` relies on, so update the defaults in the script when a proxy address changes.

`replace-proxy-ip` only changes A/AAAA records. The following still need updating by hand: the reverse PTR records in `140.168.192.in-addr.arpa.db` and `0.4.1.0.5.d.1.6.0.1.0.8.2.0.a.2.ip6.arpa.db` (bump their serials too), the egress allow-list in `scripts/egress`, and `docs/network/egress-whitelist.md`. Grep the repo for the old IP to find every occurrence rather than relying on this list staying exhaustive.

### Zone name rules

`scripts/check-zone-names` enforces these rules over every forward zone in `zones/`:

1. **One label per name.** An owner name is a single label below its zone. A dotted name such as `nas-01.storage` in `lan.db` belongs in its own zone file (`zones/storage.lan.db`, as `nas-01`), whether or not that file exists yet. Leading `_` labels (`_sip._tcp`, `_acme-challenge.www`) don't count. Reverse (`.arpa`) zones are exempt.
2. **Flat aliases are CNAMEs.** When a host has A/AAAA records in a sub-zone, a name for it in the parent zone must be exactly one CNAME to the full sub-zone name and nothing else. For `dns-06.dns.lan`, `lan.db` holds only `dns-06 IN CNAME dns-06.dns.lan.`. PTR records point at the sub-zone name.
3. **A CNAME name holds nothing else**, so each file imports into an emptied zone.
4. **Sink zones stay empty.** `internal.db` holds only its SOA and NS records. Any other record would answer for a name that must get NXDOMAIN.

Each error names the file, the line and the fix. Run it, with the other zone checks, before pushing a zone change:

```sh
python3 scripts/check-zone-names
python3 scripts/check-zone-sync
python3 -m unittest discover -s scripts/tests
```

The required `PR: Zone Lint` workflow runs these on every pull request, together with BIND's `named-checkzone` over every `zones/*.db` (zone name from the file name), which catches syntax, SOA/NS and CNAME-and-other-data errors.

## Security notes

- The container uses `network_mode: host` - it binds directly to the host's network stack. Firewall rules are the primary access control.
- DHCP ports 67/68 are explicitly rejected at the firewall even though Technitium's DHCP server is inactive by default.
- Outbound traffic is deny-by-default with an explicit allow-list (see [Egress firewall](#egress-firewall)).
- Recursion is limited to private ranges and the site's IPv6 prefix (`recursion=UseSpecifiedNetworkACL` in `scripts/server-settings.conf`, with the same ACL as a first-run default in `docker-compose.yml`), so this server is not an open resolver.
- Zone transfers and NOTIFY are never allowed: `scripts/server-settings` always sends both network lists cleared, because zones sync from git.
- The admin UI uses a self-signed certificate on port 53443. Accept the browser warning or add the cert to your trust store.
- Inbound, the admin UI (53443/tcp), DNS-over-HTTPS (443/tcp+udp) and DNS-over-TCP-PROXY (538/tcp) accept only the two proxies (`192.168.140.250`, `192.168.140.251`, `2a02:8010:61d5:140::250`, `2a02:8010:61d5:140::251`); `update` removes any wider rule for them. DNS (53) stays open to the private ranges, and the plain-HTTP console (5380) is closed to everyone.

## Egress firewall

The host's outbound traffic is filtered by one nftables table, `inet dns_egress`, which `scripts/egress` builds and loads. Technitium uses host networking, so its recursion, forwarding, blocklist downloads and log shipping all go through the table's `host_out` chain (the `output` hook), as do the Docker daemon's image pulls (through the proxies' registry mirror).

- **Allowed:** DNS (53/tcp+udp) to any destination, since recursive resolution reaches every authoritative server; HTTPS (443/tcp) to the proxies (`192.168.140.250`, `192.168.140.251`, `2a02:8010:61d5:140::250`, `2a02:8010:61d5:140::251`), NextDNS, download.technitium.com, GitHub Pages (Fastly), GitHub's published ranges and the resolved addresses of github.com, cdn-mirror.chaotic.cx, pkgstats.archlinux.de and openpgpkey.archlinux.org; NTP to `192.168.42.1`; VictoriaLogs (9428/tcp) and syslog (514/udp) on `192.168.160.134`; ICMPv6, IGMP and DHCPv6. `scripts/egress` holds the list, and `docs/network/egress-whitelist.md` the reasons.
- **Enforcement:** on by default: unmatched new connections are dropped. Set `DNS_EGRESS_ENFORCE=false` in `.env` for observation mode, where they are accepted. Any other value, or none, enforces. In both modes unmatched connections are logged with the kernel log prefix `dns-egress-unmatched:` (with a trailing space) (at most 30 a minute).
- **Refresh:** `dns-egress-refresh.service` runs `/usr/local/bin/dns-egress` at boot, before Docker starts, and `dns-egress-refresh.timer` runs it every 2 minutes; `sync-zones` runs it before each pull. Each run resolves the names (keeping the last good answer, in `/var/lib/credfeto-adguard-home/egress-resolved.json`, for a name that does not resolve; the NextDNS names are also asked of the local Technitium, and every address seen for them in the last 7 days is kept) and reads `/usr/local/share/credfeto-adguard-home/github-egress-ranges`. The table, sets included, is replaced in one `nft -f` transaction, only when it changed, and is checked with `nft -c` first, so a rejected ruleset leaves the loaded one in place. firewalld is never reloaded for egress.
- **Migration:** on a node that still has the firewalld `dns-egress` policy and `dns-egress-*` ipsets, `update` loads and verifies the table first, then deletes the policy and ipsets and activates that with a single `firewall-cmd --reload`.
