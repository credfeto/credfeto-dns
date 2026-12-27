"""Tests for scripts/technitium-apps."""

import ipaddress
import json
import re
import shutil
import tempfile
from io import StringIO
from pathlib import Path
from unittest import TestCase, main
from urllib.parse import parse_qs, urlsplit

from fake_api import FakeReply
from script_loader import load_script

REPO_MANIFEST = Path(__file__).resolve().parent.parent / "technitium-apps.json"

apps = load_script("technitium-apps")


def app(name, version="1.0", config_text=None):
    """Return a manifest install entry."""
    entry = {"name": name, "version": version, "url": f"https://x/{name}"}
    if config_text is not None:
        entry["config_text"] = config_text
    return entry


class FakeApi:
    """Records calls and fails the ones named in fail."""

    def __init__(self, installed=None, fail=()):
        self.apps = installed or {}
        self.fail = set(fail)
        self.calls = []

    def installed(self):
        """Return the installed apps, or fail like a dead API."""
        if "apps/list" in self.fail:
            raise apps.ApiError("apps/list: refused")
        return self.apps

    def call(self, path, **params):
        """Record the call; raise ApiError if it is meant to fail."""
        self.calls.append((path, params))
        if path in self.fail:
            raise apps.ApiError(f"{path}: boom")
        return {}


class VersionKeyTests(TestCase):
    """Comparing dotted versions."""

    def test_trailing_zeros_are_equal(self):
        """6, 6.0 and 6.0.0 are the same version."""
        self.assertEqual(apps.version_key("6"), apps.version_key("6.0.0"))

    def test_numeric_order(self):
        """Parts compare as numbers, not text."""
        self.assertLess(apps.version_key("3.9"), apps.version_key("3.10"))
        self.assertLess(apps.version_key("3.1"), apps.version_key("3.1.1"))


class PlanTests(TestCase):
    """Choosing what to change on a node."""

    def test_missing_app_is_installed_and_configured(self):
        """An app not on the node is installed, then its config saved."""
        entry = app("DNS64", config_text="{}")
        actions = apps.plan({"install": [entry]}, {})
        self.assertEqual([("install", entry), ("configure", entry)], actions)

    def test_older_app_is_updated(self):
        """An older version is updated from the pinned URL."""
        entry = app("Auto PTR", "5.0")
        actions = apps.plan({"install": [entry]}, {"Auto PTR": "4.0"})
        self.assertEqual([("update", entry)], actions)

    def test_same_or_newer_app_is_left(self):
        """A matching or newer version, with no config, needs nothing."""
        entry = app("Auto PTR", "5.0")
        for version in ("5.0", "5", "5.1"):
            with self.subTest(version=version):
                self.assertEqual(
                    [],
                    apps.plan({"install": [entry]}, {"Auto PTR": version}),
                )

    def test_config_is_saved_every_run(self):
        """An installed app with a config file has it re-saved."""
        entry = app("Log Exporter", "3.1.1", "{}")
        actions = apps.plan({"install": [entry]}, {"Log Exporter": "3.1.1"})
        self.assertEqual([("configure", entry)], actions)

    def test_listed_app_is_uninstalled_only_if_present(self):
        """Removal is asked for only when the app is on the node."""
        manifest = {"uninstall": ["Query Logs (SQL Server)", "Gone"]}
        actions = apps.plan(manifest, {"Query Logs (SQL Server)": "3.2.1"})
        self.assertEqual([("uninstall", "Query Logs (SQL Server)")], actions)

    def test_unlisted_apps_are_reported(self):
        """An app in neither list is reported, in name order."""
        actions = apps.plan({}, {"Zeta": "1", "Alpha": "1"})
        self.assertEqual([("report", "Alpha"), ("report", "Zeta")], actions)

    def test_only_limits_to_one_app(self):
        """--only skips other apps, removals and reports."""
        wanted = app("Log Exporter", config_text="{}")
        manifest = {"install": [app("DNS64"), wanted], "uninstall": ["Old"]}
        actions = apps.plan(
            manifest,
            {"Log Exporter": "1.0", "Old": "1", "Odd": "1"},
            only="Log Exporter",
        )
        self.assertEqual([("configure", wanted)], actions)


class LoadManifestTests(TestCase):
    """Reading and checking the manifest."""

    def setUp(self):
        """Create a scratch directory for manifests."""
        self.root = Path(tempfile.mkdtemp(prefix="apps-"))
        self.addCleanup(shutil.rmtree, self.root, True)

    def write(self, name, text):
        """Write text to a scratch file; return its path."""
        target = self.root / name
        target.write_text(text, encoding="utf-8")
        return str(target)

    def manifest(self, document):
        """Write a manifest and return its path."""
        return self.write("apps.json", json.dumps(document))

    def test_config_text_is_read(self):
        """A config file next to the manifest is loaded as text."""
        self.write("a.json", '{"on": true}')
        path = self.manifest({"install": [dict(app("A"), config="a.json")]})
        loaded = apps.load_manifest(path)
        self.assertEqual('{"on": true}', loaded["install"][0]["config_text"])

    def test_missing_fields_are_an_error(self):
        """Every install entry needs a name, version and url."""
        path = self.manifest({"install": [{"name": "A"}]})
        with self.assertRaisesRegex(apps.ManifestError, "version, url"):
            apps.load_manifest(path)

    def test_bad_config_is_an_error(self):
        """A config file that is not JSON is refused."""
        self.write("a.json", "{not json")
        path = self.manifest({"install": [dict(app("A"), config="a.json")]})
        with self.assertRaisesRegex(apps.ManifestError, "bad app config"):
            apps.load_manifest(path)

    def test_missing_config_is_an_error(self):
        """A config file that does not exist is refused."""
        path = self.manifest({"install": [dict(app("A"), config="no.json")]})
        with self.assertRaisesRegex(apps.ManifestError, "bad app config"):
            apps.load_manifest(path)

    def test_app_in_both_lists_is_an_error(self):
        """An app cannot be both installed and uninstalled."""
        path = self.manifest({"install": [app("A")], "uninstall": ["A"]})
        with self.assertRaisesRegex(apps.ManifestError, "both installed"):
            apps.load_manifest(path)

    def test_unreadable_manifest_is_an_error(self):
        """A missing or malformed manifest is refused."""
        for path in (str(self.root / "none.json"), self.write("b", "[")):
            with self.subTest(path=path):
                with self.assertRaisesRegex(apps.ManifestError, "cannot"):
                    apps.load_manifest(path)

    def test_repository_manifest_is_valid(self):
        """The committed manifest and its config files all load."""
        loaded = apps.load_manifest(str(REPO_MANIFEST))
        names = [entry["name"] for entry in loaded["install"]]
        self.assertIn("Log Exporter", names)
        self.assertIn("DNS64", names)
        self.assertIn("Advanced Blocking", names)
        self.assertIn("Query Logs (SQL Server)", loaded["uninstall"])
        for entry in loaded["install"]:
            with self.subTest(app=entry["name"]):
                self.assertTrue(
                    entry["url"].startswith(
                        "https://download.technitium.com/dns/apps/"
                    )
                )


class RunTests(TestCase):
    """Applying a plan through the API."""

    def run_apps(self, manifest, api, only=None):
        """Run against api, returning (stdout, stderr)."""
        out, err = StringIO(), StringIO()
        apps.run(manifest, api, only, (out, err))
        return out.getvalue(), err.getvalue()

    def test_each_action_calls_its_endpoint(self):
        """Install, update, configure and uninstall map to the API."""
        new, old = app("New", config_text="{}"), app("Old", "2.0")
        api = FakeApi({"Old": "1.0", "Bad": "1.0", "Extra": "1.0"})
        manifest = {"install": [new, old], "uninstall": ["Bad"]}
        out, err = self.run_apps(manifest, api)
        self.assertEqual(
            [
                (
                    "apps/downloadAndInstall",
                    {"name": "New", "url": new["url"]},
                ),
                ("apps/config/set", {"name": "New", "config": "{}"}),
                ("apps/downloadAndUpdate", {"name": "Old", "url": old["url"]}),
                ("apps/uninstall", {"name": "Bad"}),
            ],
            api.calls,
        )
        self.assertIn("installing New", out)
        self.assertIn("uninstalling Bad", out)
        self.assertIn("Extra is installed but not in the manifest", err)

    def test_failed_install_skips_its_config(self):
        """A failed install warns and does not try to configure."""
        entry = app("New", config_text="{}")
        api = FakeApi(fail=["apps/downloadAndInstall"])
        _, err = self.run_apps({"install": [entry, app("Next")]}, api)
        self.assertEqual(
            ["apps/downloadAndInstall", "apps/downloadAndInstall"],
            [path for path, _ in api.calls],
        )
        self.assertIn("install New failed", err)

    def test_fresh_install_with_failed_config_is_undone(self):
        """A just-installed app whose config fails is uninstalled again."""
        api = FakeApi(fail=["apps/config/set"])
        entry = app("New", config_text="{}")
        _, err = self.run_apps({"install": [entry, app("Next")]}, api)
        self.assertEqual(
            [
                "apps/downloadAndInstall",
                "apps/config/set",
                "apps/uninstall",
                "apps/downloadAndInstall",
            ],
            [path for path, _ in api.calls],
        )
        self.assertEqual({"name": "New"}, api.calls[2][1])
        self.assertIn("configure New failed", err)
        self.assertIn(
            "New was installed but its config could not be saved", err
        )

    def test_failed_undo_warns_that_defaults_are_live(self):
        """If the undo fails too, the warning says the defaults are live."""
        api = FakeApi(fail=["apps/config/set", "apps/uninstall"])
        _, err = self.run_apps(
            {"install": [app("New", config_text="{}")]}, api
        )
        self.assertIn("could not be uninstalled again", err)
        self.assertIn("default config", err)

    def test_existing_app_with_failed_config_is_kept(self):
        """An app that was already installed is never removed."""
        api = FakeApi({"Old": "1.0"}, fail=["apps/config/set"])
        _, err = self.run_apps(
            {"install": [app("Old", config_text="{}")]}, api
        )
        self.assertEqual(["apps/config/set"], [path for path, _ in api.calls])
        self.assertIn("configure Old failed", err)

    def test_repository_advanced_blocking_config(self):
        """Every network is grouped; the media regexes compile."""
        config = repository_advanced_blocking_config()
        self.assertEqual(
            {
                "192.168.15.0/24": "media",
                "2a02:8010:61d5:15::/64": "media",
                "192.168.34.0/24": "iot",
                "2a02:8010:61d5:34::/64": "iot",
                "0.0.0.0/0": "default",
                "::/0": "default",
                "192.168.42.0/24": "dns-servers",
                "2a02:8010:61d5:42::/64": "dns-servers",
                "127.0.0.0/8": "dns-servers",
                "::1/128": "dns-servers",
                "172.16.0.0/12": "dns-servers",
            },
            config["networkGroupMap"],
        )
        self.assertEqual({}, config["localEndPointGroupMap"])
        group = blocking_groups(config)["media"]
        self.assertTrue(group["blockAsNxDomain"])
        patterns = [re.compile(p) for p in group["blockedRegex"]]
        blocked = [
            "live-blue-irdeto-ms.netskrt.content.itv.com",
            "dar-live-red-v2l-ms.fastly.content.itv.com",
            "nownext.oasvc.itv.com",
            "olsp.live.dash.c4assets.com",
            "00f5f8579b5d647e0e619d3493705510.channel5.com",
            "display.ravm.tv",
        ]
        allowed = [
            "vod-blue-irdeto-cw.netskrt.content.itv.com",
            "magni.itv.com",
            "cf.jos.c4assets.com",
            "ic.c4assets.com",
            "akadash0.akamaized.net",
            "cassie-auth.channel5.com",
            "api.roku.com",
        ]
        for name in blocked:
            with self.subTest(blocked=name):
                self.assertTrue(any(p.search(name) for p in patterns))
        for name in allowed:
            with self.subTest(allowed=name):
                self.assertFalse(any(p.search(name) for p in patterns))

    def test_repository_iot_group_blocks_only_doh(self):
        """The IoT group has the media shape, the DoH list and no regex."""
        groups = blocking_groups(repository_advanced_blocking_config())
        self.assertEqual(
            ["media", "iot", "default", "dns-servers"], list(groups)
        )
        iot = groups["iot"]
        self.assertEqual(list(groups["media"]), list(iot))
        for key in ("enableBlocking", "blockAsNxDomain"):
            self.assertIs(True, iot[key], key)
        self.assertIs(True, iot["allowTxtBlockingReport"])
        self.assertEqual(
            groups["media"]["blockListUrls"], iot["blockListUrls"]
        )
        self.assertTrue(
            iot["blockListUrls"][0].endswith("doh-onlydomains.txt")
        )
        lists = [k for k, v in iot.items() if isinstance(v, list)]
        for key in lists:
            if key != "blockListUrls":
                self.assertEqual([], iot[key], key)

    def test_repository_default_group_blocks_only_doh(self):
        """The default group blocks DoH but keeps the NextDNS admin."""
        groups = blocking_groups(repository_advanced_blocking_config())
        default = groups["default"]
        self.assertEqual(list(groups["media"]), list(default))
        for key in ("enableBlocking", "blockAsNxDomain"):
            self.assertIs(True, default[key], key)
        self.assertIs(True, default["allowTxtBlockingReport"])
        self.assertEqual(
            groups["media"]["blockListUrls"], default["blockListUrls"]
        )
        self.assertEqual(
            ["my.nextdns.io", "api.nextdns.io"], default["allowed"]
        )
        lists = [k for k, v in default.items() if isinstance(v, list)]
        for key in lists:
            if key not in ("blockListUrls", "allowed"):
                self.assertEqual([], default[key], key)

    def test_repository_dns_servers_group_blocks_nothing(self):
        """The DNS servers' own group is off and has no lists."""
        groups = blocking_groups(repository_advanced_blocking_config())
        servers = groups["dns-servers"]
        self.assertEqual(list(groups["media"]), list(servers))
        self.assertIs(False, servers["enableBlocking"])
        for key, value in servers.items():
            if isinstance(value, list):
                self.assertEqual([], value, key)

    def test_repository_network_map_most_specific_wins(self):
        """Each client resolves to the group of its longest prefix."""
        config = repository_advanced_blocking_config()
        self.assertLessEqual(
            set(config["networkGroupMap"].values()),
            set(blocking_groups(config)),
        )
        expected = {
            "192.168.80.20": "default",
            "192.168.90.20": "default",
            "192.168.10.20": "default",
            "2a02:8010:61d5:80::20": "default",
            "192.168.15.20": "media",
            "2a02:8010:61d5:15::20": "media",
            "192.168.34.20": "iot",
            "2a02:8010:61d5:34::20": "iot",
            "192.168.42.11": "dns-servers",
            "2a02:8010:61d5:42::11": "dns-servers",
            "127.0.0.1": "dns-servers",
            "::1": "dns-servers",
            "172.17.0.2": "dns-servers",
        }
        for address, group in expected.items():
            with self.subTest(address=address):
                self.assertEqual(
                    group, network_group(config["networkGroupMap"], address)
                )

    def test_list_failure_changes_nothing(self):
        """If the apps cannot be listed, nothing else is called."""
        api = FakeApi(fail=["apps/list"])
        _, err = self.run_apps({"install": [app("A")]}, api)
        self.assertEqual([], api.calls)
        self.assertIn("could not list apps", err)


def repository_advanced_blocking_config():
    """The Advanced Blocking config the repository's manifest installs."""
    loaded = apps.load_manifest(str(REPO_MANIFEST))
    entry = next(
        e for e in loaded["install"] if e["name"] == "Advanced Blocking"
    )
    return json.loads(entry["config_text"])


def network_group(network_group_map, address):
    """The group Advanced Blocking picks: the longest matching prefix.

    Mirrors GetGroupName in the app's App.cs, where a network of the
    other address family never matches.
    """
    client = ipaddress.ip_address(address)
    best = None
    for text, group in network_group_map.items():
        network = ipaddress.ip_network(text)
        if network.version != client.version or client not in network:
            continue
        if best is None or network.prefixlen > best[0].prefixlen:
            best = (network, group)
    return None if best is None else best[1]


def blocking_groups(config):
    """An Advanced Blocking config's groups by name, in order."""
    return {group["name"]: group for group in config["groups"]}


class ApiTests(TestCase):
    """The HTTP client."""

    def test_call_posts_form_with_token(self):
        """The token goes in the query string and params in the body."""
        seen = {}

        def opener(address, data, timeout, context):
            seen.update(address=address, data=data, timeout=timeout)
            self.assertFalse(context.check_hostname)
            return FakeReply({"status": "ok", "response": {"x": 1}})

        api = apps.Api("https://h:1/", "t&k", opener)
        self.assertEqual({"x": 1}, api.call("apps/config/set", name="A B"))
        parts = urlsplit(seen["address"])
        self.assertEqual("/api/apps/config/set", parts.path)
        self.assertEqual({"token": ["t&k"]}, parse_qs(parts.query))
        self.assertEqual(b"name=A+B", seen["data"])

    def test_error_status_raises(self):
        """An error document is an ApiError with its message."""
        api = apps.Api(
            "https://h",
            "t",
            lambda *a, **k: FakeReply(
                {"status": "error", "errorMessage": "nope"}
            ),
        )
        with self.assertRaisesRegex(apps.ApiError, "nope"):
            api.call("apps/uninstall", name="A")

    def test_network_failure_raises(self):
        """A connection error is an ApiError."""

        def opener(*_args, **_kwargs):
            raise OSError("refused")

        with self.assertRaisesRegex(apps.ApiError, "refused"):
            apps.Api("https://h", "t", opener).call("apps/list")

    def test_installed_maps_names_to_versions(self):
        """apps/list becomes {name: version}."""
        reply = {
            "status": "ok",
            "response": {"apps": [{"name": "DNS64", "version": "6.0"}]},
        }
        api = apps.Api("https://h", "t", lambda *a, **k: FakeReply(reply))
        self.assertEqual({"DNS64": "6.0"}, api.installed())


class MainTests(TestCase):
    """The command line entry point."""

    def run_main(self, args, environ, opener=None):
        """Run main, returning (exit code, stdout, stderr)."""
        out, err = StringIO(), StringIO()
        code = apps.main(args, (out, err), environ, opener)
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_lists_the_manifest(self):
        """--dry-run needs no token and calls nothing."""
        code, out, _ = self.run_main(["--dry-run"], {})
        self.assertEqual(0, code)
        self.assertIn("install DNS64 >= 6.0 (dns64.json)", out)
        self.assertIn("uninstall Auto PTR", out)
        self.assertIn("uninstall Filter AAAA", out)
        self.assertIn("uninstall Query Logs (SQL Server)", out)

    def test_dry_run_only(self):
        """--dry-run --only shows just that app."""
        code, out, _ = self.run_main(
            ["--dry-run", "--only", "Log Exporter"], {}
        )
        self.assertEqual(0, code)
        self.assertEqual(
            "install Log Exporter >= 3.1.1 (log-exporter.json)\n", out
        )

    def test_missing_token_fails(self):
        """Without a token nothing is called."""
        code, _, err = self.run_main([], {})
        self.assertEqual(1, code)
        self.assertIn("DNS_API_TOKEN not set", err)

    def test_bad_manifest_fails(self):
        """An unreadable manifest is an error."""
        code, _, err = self.run_main(["--manifest", "/nonexistent"], {})
        self.assertEqual(1, code)
        self.assertIn("cannot read", err)

    def test_run_uses_environment(self):
        """The URL and token come from the environment."""
        addresses = []

        def opener(address, **_kwargs):
            addresses.append(address)
            return FakeReply({"status": "error", "errorMessage": "denied"})

        code, _, err = self.run_main(
            [], {"DNS_API_TOKEN": "t", "DNS_API_URL": "https://n:2"}, opener
        )
        self.assertEqual(0, code)
        self.assertEqual(["https://n:2/api/apps/list?token=t"], addresses)
        self.assertIn("could not list apps", err)


if __name__ == "__main__":
    main()
