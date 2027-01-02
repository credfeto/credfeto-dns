"""Tests for scripts/sync-zones' zone import, against a fake Technitium.

Each test builds a repository with the scripts and zone files, clones it
as a node's checkout and runs the checkout's sync-zones with a fake curl
(fake_technitium.py) first on PATH, so no real API is called.
"""

import fcntl
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from unittest import TestCase, main

import fake_technitium
from script_loader import load_zone_files

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent
REPO_ZONES = SCRIPTS_DIR.parent / "zones"
# What sync-zones needs beside it in scripts/.
SCRIPT_FILES = (
    "sync-zones",
    "server-settings",
    "server-settings.conf",
    "log-exporter.json",
    "zone_files.py",
)
HEADER = (
    "$ORIGIN {name}.\n"
    "$TTL 3600\n"
    "@ IN SOA dns-server. admin. ( 1 900 300 604800 300 )\n"
    "@ IN NS dns-server.\n"
)
# Git with no user or system config, so no hooks or signing apply to the
# throwaway repositories.
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}
APEX = {("SOA", "lan."), ("NS", "lan.")}


def temporary_directory(test):
    """A directory that is deleted when the test finishes."""
    directory = mkdtemp()
    test.addCleanup(shutil.rmtree, directory)
    return directory


def zone_text(name, body):
    """A zone file: the standard SOA and NS header, then body."""
    return HEADER.format(name=name) + body


def owner_types(records):
    """The (type, owner) pairs in a list of fake records."""
    return {(rtype, owner) for owner, rtype, _ in records}


class Node:
    """An origin repository, a node's checkout of it and a fake server."""

    def __init__(self, root):
        root = Path(root)
        self.origin = root / "origin"
        self.checkout = root / "checkout"
        self.state_dir = root / "state"
        self.server = root / "server.json"
        self.calls = root / "calls.jsonl"
        self.committed = False
        self.env = {**os.environ, **GIT_ENV}
        self.env.update(
            {
                "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}",
                "SYNC_ZONES_STATE_DIR": str(self.state_dir),
                "SYNC_ZONES_LOCK_FILE": str(self.lock_file),
                "FAKE_TECHNITIUM_STATE": str(self.server),
                "FAKE_TECHNITIUM_CALLS": str(self.calls),
            }
        )
        (root / "bin").mkdir()
        curl = root / "bin" / "curl"
        fake = TESTS_DIR / "fake_technitium.py"
        curl.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n')
        curl.chmod(0o755)
        self.server.write_text("{}", encoding="utf-8")
        self.calls.write_text("", encoding="utf-8")

    @property
    def lock_file(self):
        """The stand-in for ./update's /run/dns-update.lock."""
        return self.state_dir.parent / "dns-update.lock"

    def git(self, cwd, *args):
        """Run git in cwd and return its output."""
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self, zones):
        """Write zones ({name: body}) into the origin and commit them.

        The commit is made with plumbing (write-tree, commit-tree), which
        runs no hooks.
        """
        (self.origin / "zones").mkdir(parents=True, exist_ok=True)
        for name, body in zones.items():
            path = self.origin / "zones" / f"{name}.db"
            path.write_text(zone_text(name, body), encoding="utf-8")
        self.git(self.origin, "add", "-A")
        tree = self.git(self.origin, "write-tree")
        parents = ["-p", "HEAD"] if self.committed else []
        commit = self.git(
            self.origin, "commit-tree", tree, *parents, "-m", "zones"
        )
        self.git(self.origin, "update-ref", "HEAD", commit)
        self.committed = True
        return commit

    def create(self, zones):
        """Make the origin with the scripts and zones, and clone it.

        ./update's applied-head is set to the clone's commit, so a run
        does not try to apply host config.
        """
        self.origin.mkdir()
        subprocess.run(
            ["git", "init", "-q", "-b", "main", str(self.origin)],
            env=self.env,
            check=True,
        )
        (self.origin / "scripts").mkdir()
        for name in SCRIPT_FILES:
            shutil.copy2(SCRIPTS_DIR / name, self.origin / "scripts" / name)
        self.commit(zones)
        self.git(self.origin.parent, "clone", "-q", "origin", "checkout")
        env_file = self.checkout / "scripts" / ".env"
        env_file.write_text(
            "DNS_API_TOKEN=test-token\nDNS_API_URL=https://fake:53443\n",
            encoding="utf-8",
        )
        self.state_dir.mkdir()
        (self.state_dir / "applied-head").write_text(self.head() + "\n")

    def head(self):
        """The checkout's HEAD commit."""
        return self.git(self.checkout, "rev-parse", "HEAD")

    def seed(self, zone, records):
        """Put records ([owner, type, data]) in a zone on the server."""
        server = json.loads(self.server.read_text(encoding="utf-8"))
        server[zone] = [list(record) for record in records]
        self.server.write_text(json.dumps(server), encoding="utf-8")

    def records(self, zone):
        """The server's records for a zone."""
        return json.loads(self.server.read_text(encoding="utf-8"))[zone]

    def imports(self):
        """The query of each zones/import call so far, in order."""
        calls = self.calls.read_text(encoding="utf-8").splitlines()
        return [
            call["query"]
            for call in map(json.loads, calls)
            if call["path"] == "/api/zones/import"
        ]

    def imported_zones(self):
        """The zone named in each zones/import call so far."""
        return [query["zone"][0] for query in self.imports()]

    def query_access(self):
        """{zone: its zones/options/set data} for the calls so far."""
        access = {}
        for line in self.calls.read_text(encoding="utf-8").splitlines():
            call = json.loads(line)
            if call["path"] != "/api/zones/options/set":
                continue
            fields = dict(
                value.split("=", 1)
                for option, value in call["options"]
                if option == "--data-urlencode"
            )
            access[fields.pop("zone")] = fields
        return access

    def imported_head(self):
        """The commit sync-zones recorded as imported, if any."""
        path = self.state_dir / "zones-imported-head"
        return path.read_text().strip() if path.exists() else None

    def sync(self, *args, fail=""):
        """Run the checkout's sync-zones; returns the completed process."""
        env = {**self.env, "FAKE_TECHNITIUM_FAIL_ZONES": fail}
        self.calls.write_text("", encoding="utf-8")
        return subprocess.run(
            [str(self.checkout / "scripts" / "sync-zones"), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )


OLD_LAN = [
    ["lan.", "SOA", "dns-server."],
    ["lan.", "NS", "dns-server."],
    ["office.lan.", "A", "192.168.10.4"],
    ["office.lan.", "AAAA", "2a02:8010:61d5:10::4"],
    ["retired.lan.", "A", "192.168.10.99"],
]
NEW_LAN = "office IN CNAME office.network.lan.\nfirewall IN A 192.168.10.1\n"
NETWORK_LAN = "office IN A 192.168.10.4\n"


class FakeServerTests(TestCase):
    """The fake refuses what Technitium refuses."""

    def test_plain_overwrite_import_refuses_the_cname(self):
        """Without overwriteZone the old A records block the CNAME (#64)."""
        with TemporaryDirectory() as directory:
            path = Path(directory, "lan.db")
            path.write_text(zone_text("lan", NEW_LAN), encoding="utf-8")
            zones = {"lan.": [list(record) for record in OLD_LAN]}
            response = fake_technitium.import_zone(
                zones,
                {"zone": ["lan"], "overwrite": ["true"]},
                [("-F", f"zoneFile=@{path}")],
            )
        self.assertEqual("error", response["status"])
        self.assertIn("a CNAME record cannot exists", response["errorMessage"])


class ImportAllTests(TestCase):
    """sync-zones --all."""

    def setUp(self):
        self.node = Node(temporary_directory(self))
        self.node.create({"lan": NEW_LAN, "network.lan": NETWORK_LAN})

    def test_cname_replaces_old_address_records(self):
        """foo A on the node and foo CNAME in the file imports cleanly."""
        self.node.seed("lan.", OLD_LAN)
        result = self.node.sync("--all")
        self.assertEqual(0, result.returncode, result.stderr)
        expected = APEX | {("CNAME", "office.lan."), ("A", "firewall.lan.")}
        self.assertEqual(expected, owner_types(self.node.records("lan.")))
        self.assertIn(
            ["office.lan.", "CNAME", "office.network.lan."],
            self.node.records("lan."),
        )

    def test_import_is_exact_and_keeps_the_soa(self):
        """A record not in the file goes; the node's SOA record stays."""
        soa = ["lan.", "SOA", "node-soa."]
        self.node.seed("lan.", [soa, ["old.lan.", "TXT", "x"]])
        result = self.node.sync("--all")
        self.assertEqual(0, result.returncode, result.stderr)
        records = self.node.records("lan.")
        self.assertNotIn(["old.lan.", "TXT", "x"], records)
        self.assertEqual(1, sum(r[1] == "SOA" for r in records))

    def test_every_import_overwrites_the_zone(self):
        """Every zones/import call asks for overwriteZone=true."""
        result = self.node.sync("--all")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(["lan", "network.lan"], self.node.imported_zones())
        for query in self.node.imports():
            self.assertEqual(["true"], query["overwriteZone"])

    def test_success_records_the_imported_commit(self):
        """A clean run records HEAD as the last imported commit."""
        result = self.node.sync("--all")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("all zones imported", result.stdout)
        self.assertEqual(self.node.head(), self.node.imported_head())

    def test_error_response_fails_the_run(self):
        """An HTTP 200 "status":"error" import is a failure."""
        result = self.node.sync("--all", fail="lan")
        self.assertEqual(1, result.returncode)
        self.assertIn("import failed for lan: {", result.stderr)
        self.assertIn("Injected failure", result.stderr)
        self.assertIn("1 zone(s) failed to import", result.stdout)
        self.assertIsNone(self.node.imported_head())


class RepositoryZoneTests(TestCase):
    """The repository's own lan zones, as #62 left the nodes."""

    def test_lan_zones_import_over_the_old_address_records(self):
        """Every flat CNAME in lan.db replaces its old A record."""
        files = sorted(REPO_ZONES.glob("*lan.db"))
        lan_text = (REPO_ZONES / "lan.db").read_text(encoding="utf-8")
        lan = load_zone_files().parse_zone("lan", lan_text)
        cnames = [r.owner for r in lan.records if r.rtype == "CNAME"]
        self.assertTrue(cnames)
        with TemporaryDirectory() as directory:
            node = Node(directory)
            node.create({})
            (node.checkout / "zones").mkdir()
            for path in files:
                shutil.copy2(path, node.checkout / "zones" / path.name)
            old = [[owner, "A", "192.0.2.1"] for owner in cnames]
            node.seed("lan.", OLD_LAN[:2] + old)
            result = node.sync("--all")
            self.assertEqual(0, result.returncode, result.stderr)
            expected = {(r.rtype, r.owner) for r in lan.records}
            self.assertEqual(expected, owner_types(node.records("lan.")))
            self.assertEqual(len(files), len(node.imported_zones()))


class TimerRunTests(TestCase):
    """sync-zones with no arguments, as the timer runs it."""

    def setUp(self):
        self.node = Node(temporary_directory(self))
        self.node.create({"lan": "firewall IN A 192.168.10.1\n"})

    def test_no_record_imports_every_zone_once(self):
        """The first run on a node imports every zone, then none."""
        result = self.node.sync()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("no record of the last imported commit", result.stderr)
        self.assertEqual(["lan"], self.node.imported_zones())
        self.assertEqual(self.node.head(), self.node.imported_head())
        result = self.node.sync()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("no changes pulled, nothing to do", result.stdout)
        self.assertEqual([], self.node.imported_zones())

    def test_failed_import_is_retried_until_it_works(self):
        """A zone that failed to import is imported again on later runs."""
        self.assertEqual(0, self.node.sync().returncode)
        first = self.node.head()
        self.node.seed("lan.", OLD_LAN)
        second = self.node.commit({"lan": NEW_LAN, "network.lan": ""})

        result = self.node.sync(fail="lan")
        self.assertEqual(1, result.returncode)
        self.assertEqual(second, self.node.head())
        self.assertEqual(first, self.node.imported_head())

        result = self.node.sync()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(["lan", "network.lan"], self.node.imported_zones())
        self.assertEqual(second, self.node.imported_head())
        self.assertIn(
            ["office.lan.", "CNAME", "office.network.lan."],
            self.node.records("lan."),
        )

    def test_unchanged_zones_are_not_imported(self):
        """Only zones changed since the recorded commit are imported."""
        self.assertEqual(0, self.node.sync().returncode)
        self.node.commit({"network.lan": NETWORK_LAN})
        result = self.node.sync()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(["network.lan"], self.node.imported_zones())


# Stands in for ./update: records whether it ran with DNS_UPDATE_LOCKED
# set and whether the update lock was held (by sync-zones) while it ran.
FAKE_UPDATE = """#!/bin/sh
if flock -n "${SYNC_ZONES_LOCK_FILE}" true; then held=no; else held=yes; fi
echo "locked=${DNS_UPDATE_LOCKED:-} held=${held}" > "${FAKE_UPDATE_LOG}"
"""


class UpdateLockTests(TestCase):
    """sync-zones shares ./update's lock around its pull (#147)."""

    def setUp(self):
        self.node = Node(temporary_directory(self))
        self.node.create({"lan": "firewall IN A 192.168.10.1\n"})
        self.assertEqual(0, self.node.sync().returncode)

    def test_run_is_skipped_while_update_holds_the_lock(self):
        """A held lock skips the run: exit 0, no pull and no import."""
        before = self.node.head()
        self.node.commit({"lan": NEW_LAN})
        self.node.lock_file.touch()
        with open(self.node.lock_file, encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = self.node.sync()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("./update is running; skipping", result.stdout)
        self.assertEqual(before, self.node.head())
        self.assertEqual([], self.node.imported_zones())

    def test_missing_lock_file_is_created(self):
        """With no lock file yet, the run creates it and carries on."""
        self.node.lock_file.unlink(missing_ok=True)
        result = self.node.sync()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(self.node.lock_file.exists())

    def test_update_runs_under_the_held_lock(self):
        """A host config change runs ./update under sync-zones' lock."""
        log = Path(self.node.env["SYNC_ZONES_STATE_DIR"]).parent / "update.log"
        update = self.node.origin / "update"
        update.write_text(FAKE_UPDATE, encoding="utf-8")
        update.chmod(0o755)
        self.node.commit({})
        self.node.env["FAKE_UPDATE_LOG"] = str(log)
        result = self.node.sync()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("running ./update to apply host config", result.stdout)
        self.assertEqual("locked=1 held=yes", log.read_text().strip())


RESOLVER_ZONES = (
    "dns.google",
    "dns.quad9.net",
    "dns.adguard-dns.com",
    "dns.opendns.com",
    "1dot1dot1dot1.cloudflare-dns.com",
    "family.cloudflare-dns.com",
    "security.cloudflare-dns.com",
    "mozilla.cloudflare-dns.com",
)
MEDIA_AND_IOT = (
    "!192.168.15.0/24",
    "!2a02:8010:61d5:15::/64",
    "!192.168.34.0/24",
    "!2a02:8010:61d5:34::/64",
)
ALLOWED = {"queryAccess": "Allow"}


def network_acl(acl):
    """A zone's options/set data for a specified network ACL."""
    return {
        "queryAccess": "UseSpecifiedNetworkACL",
        "queryAccessNetworkACL": acl,
    }


class QueryAccessTests(TestCase):
    """The query access sync-zones sets on each zone (#137)."""

    def setUp(self):
        self.node = Node(temporary_directory(self))
        zones = {name: "" for name in RESOLVER_ZONES}
        for name in (
            "lan",
            "dns.lan",
            "dns.markridgwell.com",
            "trmnl.markridgwell.com",
            "be6f94.dns.nextdns.io",
            "fcf757.dns.nextdns.io",
            "cloudflare-dns.com",
        ):
            zones[name] = ""
        self.node.create(zones)

    def test_resolver_zones_are_refused_to_media_and_iot(self):
        """Media and IoT are denied the pinned resolvers; others allowed."""
        result = self.node.sync("--all")
        self.assertEqual(0, result.returncode, result.stderr)
        access = self.node.query_access()
        expected = network_acl(",".join(MEDIA_AND_IOT + ("0.0.0.0/0", "::/0")))
        for name in RESOLVER_ZONES:
            self.assertEqual(expected, access[name], name)

    def test_other_zones_keep_their_access(self):
        """Internal zones stay restricted; NextDNS and the rest stay open."""
        result = self.node.sync("--all")
        self.assertEqual(0, result.returncode, result.stderr)
        access = self.node.query_access()
        for name in ("lan", "dns.lan", "dns.markridgwell.com"):
            acl = access[name]["queryAccessNetworkACL"].split(",")
            self.assertEqual(
                "UseSpecifiedNetworkACL", access[name]["queryAccess"]
            )
            self.assertIn("!192.168.34.0/24", acl)
            self.assertNotIn("!192.168.15.0/24", acl)
        for name in (
            "trmnl.markridgwell.com",
            "be6f94.dns.nextdns.io",
            "fcf757.dns.nextdns.io",
            "cloudflare-dns.com",
        ):
            self.assertEqual(ALLOWED, access[name], name)

    def test_access_is_set_on_a_run_with_no_zone_changes(self):
        """A timer run that imports nothing still sets every zone's access."""
        self.assertEqual(0, self.node.sync().returncode)
        result = self.node.sync()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("no changes pulled, nothing to do", result.stdout)
        self.assertEqual([], self.node.imported_zones())
        access = self.node.query_access()
        self.assertEqual(len(RESOLVER_ZONES) + 7, len(access))
        self.assertEqual(
            "UseSpecifiedNetworkACL", access["dns.google"]["queryAccess"]
        )


class DryRunTests(TestCase):
    """sync-zones --dry-run, run from the repository's own scripts."""

    def test_dry_run_lists_the_blocked_domains(self):
        """The Blocked zone names are printed and nothing is called."""
        result = subprocess.run(
            [str(SCRIPTS_DIR / "sync-zones"), "--dry-run"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        for name in ("use-application-dns.net", "mask.icloud.com"):
            self.assertIn(f"block {name}\n", result.stdout)
        self.assertIn("unblock every other name", result.stdout)
        self.assertIn("/api/settings/set?token=<redacted>", result.stdout)


if __name__ == "__main__":
    main()
