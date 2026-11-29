"""A stand-in for curl that answers sync-zones' Technitium API calls.

test_sync_zones puts a curl wrapper that runs this file first on PATH.
The zones live in the JSON file named by FAKE_TECHNITIUM_STATE as
{zone: [[owner, type, data], ...]} with absolute, lower-case names, and
each call is appended to FAKE_TECHNITIUM_CALLS as one JSON line.

The zone import follows Technitium v15.6.2 (DnsServerCore, the source the
nodes run):

- AuthZoneManager.DeleteAllRecords: overwriteZone=true first deletes every
  record in the zone except the SOA and the DNSSEC records.
- AuthZoneManager.ImportRecords: each name and type in the file then
  replaces the node's records of that name and type; nothing else is
  deleted.
- AuthZone.TrySetRecords: a CNAME is refused when its name has other
  types, and any other type is refused when its name has a CNAME. The
  error comes back as HTTP 200 with "status":"error", and the records set
  before it stay set.

Zone names in FAKE_TECHNITIUM_FAIL_ZONES (space separated) fail to import
with a server error, as a node with a bad zone would.
"""

import json
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from script_loader import load_zone_files

parse_zone = load_zone_files().parse_zone

KEPT_BY_OVERWRITE_ZONE = frozenset(
    {"SOA", "DNSKEY", "RRSIG", "NSEC", "NSEC3", "NSEC3PARAM"}
)
CNAME_ERROR = (
    "Cannot add record: a CNAME record cannot exists with other record "
    "types for the same name."
)
# curl options that take a value, as sync-zones uses them.
VALUE_OPTIONS = frozenset(
    {"-X", "-F", "-m", "--data-urlencode", "--data-binary"}
)


def zone_key(name):
    """A zone name as the state file stores it."""
    return f"{name.rstrip('.')}.".lower()


def parse_args(args):
    """Split curl's arguments into the URL and (option, value) pairs."""
    url = None
    options = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in VALUE_OPTIONS:
            options.append((arg, args[index + 1]))
            index += 2
            continue
        if not arg.startswith("-"):
            url = arg
        index += 1
    return url, options


def ok(response=None):
    """A successful API response."""
    body = {"status": "ok"}
    if response is not None:
        body["response"] = response
    return body


def error(message):
    """A failed API response, which Technitium sends with HTTP 200."""
    return {"status": "error", "errorMessage": message}


def set_rrset(records, owner, rtype, datas):
    """Replace owner's rtype records, as AuthZone.TrySetRecords does.

    Returns the error message when Technitium would refuse the change.
    """
    types = {record[1] for record in records if record[0] == owner}
    if rtype == "CNAME" and types and "CNAME" not in types:
        return CNAME_ERROR
    if rtype not in ("CNAME", "NSEC", "RRSIG") and "CNAME" in types:
        return CNAME_ERROR
    records[:] = [
        record
        for record in records
        if (record[0], record[1]) != (owner, rtype)
    ]
    records.extend([owner, rtype, data] for data in datas)
    return None


def import_zone(zones, query, options):
    """Handle /api/zones/import."""
    name = zone_key(query["zone"][0])
    if name not in zones:
        return error(f"No such zone was found: {name.rstrip('.')}")
    failing = os.environ.get("FAKE_TECHNITIUM_FAIL_ZONES", "").split()
    if name.rstrip(".") in failing:
        return error("Injected failure")
    path = dict(options)["-F"].split("=@", 1)[1]
    parsed = parse_zone(name, Path(path).read_text(encoding="utf-8"))
    records = zones[name]
    if query.get("overwriteZone", ["false"])[0] == "true":
        records[:] = [r for r in records if r[1] in KEPT_BY_OVERWRITE_ZONE]
    rrsets = {}
    for record in parsed.records:
        rrsets.setdefault((record.owner, record.rtype), []).append(record.data)
    for (owner, rtype), datas in rrsets.items():
        message = set_rrset(records, owner, rtype, datas)
        if message:
            return error(message)
    return ok()


def create_zone(zones, query):
    """Handle /api/zones/create: a new zone gets an SOA and an NS."""
    name = zone_key(query["zone"][0])
    if name in zones:
        return error(f"Zone already exists: {name.rstrip('.')}")
    zones[name] = [[name, "SOA", "dns-server."], [name, "NS", "dns-server."]]
    return ok({"domain": name.rstrip(".")})


def answer(zones, path, query, options):
    """The response body for one API call."""
    if path == "/api/zones/create":
        return create_zone(zones, query)
    if path == "/api/zones/import":
        return import_zone(zones, query, options)
    if path == "/api/apps/list":
        return ok({"apps": [{"name": "Log Exporter"}]})
    if path.startswith("/api/"):
        return ok()
    return None


def main(args):
    """Answer one curl call; returns curl's exit code."""
    url, options = parse_args(args)
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    state = Path(os.environ["FAKE_TECHNITIUM_STATE"])
    zones = json.loads(state.read_text(encoding="utf-8"))
    with open(os.environ["FAKE_TECHNITIUM_CALLS"], "a", encoding="utf-8") as f:
        call = {"path": parts.path, "query": query, "options": options}
        f.write(json.dumps(call) + "\n")
    body = answer(zones, parts.path, query, options)
    state.write_text(json.dumps(zones), encoding="utf-8")
    if body is not None:
        sys.stdout.write(json.dumps(body, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
