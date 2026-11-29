"""Tests for scripts/server-settings."""

import shutil
import tempfile
from io import StringIO
from pathlib import Path
from unittest import TestCase, main
from urllib.parse import parse_qsl

from script_loader import load_script

REPO_CONF = Path(__file__).resolve().parent.parent / "server-settings.conf"
ENFORCED = [
    ("zoneTransferAllowedNetworks", "false"),
    ("notifyAllowedNetworks", "false"),
]

server_settings = load_script("server-settings")


def parse(lines):
    """Parse conf lines, returning (settings, warnings text)."""
    err = StringIO()
    return server_settings.parse_conf(lines, err), err.getvalue()


def resolve(settings, variables):
    """Resolve settings, returning (settings, warnings text)."""
    err = StringIO()
    return server_settings.resolve(settings, variables, err), err.getvalue()


class ParseConfTests(TestCase):
    """Reading key=value lines from the conf."""

    def test_comments_and_blank_lines_are_skipped(self):
        """Comments, indented comments and blank lines yield nothing."""
        settings, warnings = parse(["# note", "", "   ", "  # indented"])
        self.assertEqual([], settings)
        self.assertEqual("", warnings)

    def test_split_on_first_equals_only(self):
        """A value may itself contain = characters."""
        settings, _ = parse(["url=https://x/?a=1&b=2"])
        self.assertEqual([("url", "https://x/?a=1&b=2")], settings)

    def test_empty_value_is_valid(self):
        """key= is kept as an empty value."""
        settings, warnings = parse(["dnsTlsCertificatePassword="])
        self.assertEqual([("dnsTlsCertificatePassword", "")], settings)
        self.assertEqual("", warnings)

    def test_whitespace_around_key_and_value_is_trimmed(self):
        """Surrounding whitespace is not part of the key or value."""
        settings, _ = parse(["  enableBlocking = true  "])
        self.assertEqual([("enableBlocking", "true")], settings)

    def test_line_without_equals_warns(self):
        """A line with no = is skipped with a warning naming the line."""
        settings, warnings = parse(["enableBlocking=true", "garbage"])
        self.assertEqual([("enableBlocking", "true")], settings)
        self.assertIn("line 2 is not key=value", warnings)

    def test_line_without_key_warns(self):
        """A line with an empty key is skipped with a warning."""
        settings, warnings = parse(["=true"])
        self.assertEqual([], settings)
        self.assertIn("line 1 is not key=value", warnings)

    def test_later_entry_replaces_earlier(self):
        """The last entry for a key wins, keeping its first position."""
        settings, _ = parse(["a=1", "b=2", "a=3"])
        self.assertEqual([("a", "3"), ("b", "2")], settings)


class ReadEnvTests(TestCase):
    """Reading scripts/.env values."""

    def test_values_comments_and_last_wins(self):
        """Comments and bad lines are ignored; the last entry wins."""
        lines = ["# c", "A=1", "noequals", " =x", "B = two ", "A=3"]
        self.assertEqual(
            {"A": "3", "B": "two"}, server_settings.read_env(lines)
        )


class NodeNameTests(TestCase):
    """Deriving the forwarder node suffix from the hostname."""

    def test_short_name_is_upper_cased(self):
        """dns-01 becomes DNS-01."""
        self.assertEqual("DNS-01", server_settings.node_name("dns-01"))

    def test_domain_is_dropped(self):
        """Only the short name is used."""
        self.assertEqual("DNS-02", server_settings.node_name("dns-02.lan"))

    def test_other_hostnames_have_no_node(self):
        """A hostname that is not dns-NN gives None."""
        for hostname in ("laptop", "dns-", "dns-01a", "mydns-01"):
            with self.subTest(hostname=hostname):
                self.assertIsNone(server_settings.node_name(hostname))


class NodeHostTests(TestCase):
    """Deriving the lower-case short host name from the hostname."""

    def test_short_name_is_lower_cased(self):
        """DNS-03.lan becomes dns-03."""
        self.assertEqual("dns-03", server_settings.node_host("DNS-03.lan"))

    def test_other_hostnames_have_no_host(self):
        """A hostname that is not dns-NN gives None."""
        self.assertIsNone(server_settings.node_host("laptop"))


class ExpandTests(TestCase):
    """Filling ${NAME} placeholders."""

    def test_placeholders_are_filled(self):
        """Every placeholder is replaced by its value."""
        expanded, missing = server_settings.expand(
            "https://h/${A}/${B}", {"A": "x", "B": "y"}
        )
        self.assertEqual("https://h/x/y", expanded)
        self.assertEqual([], missing)

    def test_missing_and_empty_are_reported(self):
        """Unset or empty names are reported, sorted, with no value."""
        expanded, missing = server_settings.expand(
            "${B}${A}${C}", {"A": "", "C": "z"}
        )
        self.assertIsNone(expanded)
        self.assertEqual(["A", "B"], missing)

    def test_text_without_placeholders_is_unchanged(self):
        """A plain value is returned as is."""
        self.assertEqual(
            ("true", []), server_settings.expand("true", {})
        )


class ResolveTests(TestCase):
    """Choosing the settings to send."""

    def test_enforced_settings_are_appended(self):
        """Zone transfer and NOTIFY lists are always sent cleared."""
        settings, warnings = resolve([("enableBlocking", "true")], {})
        self.assertEqual([("enableBlocking", "true")] + ENFORCED, settings)
        self.assertEqual("", warnings)

    def test_conf_entry_for_enforced_setting_is_ignored(self):
        """A conf value cannot open zone transfers."""
        settings, warnings = resolve(
            [("zoneTransferAllowedNetworks", "10.0.0.0/8")], {}
        )
        self.assertEqual(ENFORCED, settings)
        self.assertIn("zoneTransferAllowedNetworks is enforced", warnings)

    def test_unfilled_forwarder_drops_its_protocol(self):
        """No half-built forwarder URL, and no protocol without it."""
        conf = [
            ("forwarders", "https://dns.nextdns.io/${P}/${NODE_NAME}"),
            ("forwarderProtocol", "Https"),
            ("enableBlocking", "true"),
        ]
        settings, warnings = resolve(conf, {"NODE_NAME": "DNS-01"})
        self.assertEqual([("enableBlocking", "true")] + ENFORCED, settings)
        self.assertIn("forwarders skipped: P not set", warnings)
        self.assertIn("forwarderProtocol skipped", warnings)

    def test_protocol_listed_first_is_still_dropped(self):
        """Group dropping does not depend on the order in the conf."""
        conf = [("forwarderProtocol", "Https"), ("forwarders", "${P}")]
        settings, _ = resolve(conf, {})
        self.assertEqual(ENFORCED, settings)

    def test_filled_forwarder_is_kept(self):
        """With every placeholder filled, the forwarder is sent."""
        conf = [
            ("forwarders", "https://dns.nextdns.io/${P}/${NODE_NAME}"),
            ("forwarderProtocol", "Https"),
        ]
        settings, warnings = resolve(conf, {"P": "abc", "NODE_NAME": "DNS-01"})
        self.assertEqual(
            [
                ("forwarders", "https://dns.nextdns.io/abc/DNS-01"),
                ("forwarderProtocol", "Https"),
            ]
            + ENFORCED,
            settings,
        )
        self.assertEqual("", warnings)


class FormBodyTests(TestCase):
    """Encoding the request body."""

    def test_values_are_url_encoded(self):
        """Reserved characters in keys and values are percent-encoded."""
        body = server_settings.form_body(
            [("acl", "10.0.0.0/8,fc00::/7"), ("pw", ""), ("u", "a&b=c d")]
        )
        self.assertEqual(
            "acl=10.0.0.0%2F8%2Cfc00%3A%3A%2F7&pw=&u=a%26b%3Dc%20d", body
        )

    def test_body_round_trips(self):
        """Decoding the body gives the settings back."""
        settings = [("forwarders", "https://dns.nextdns.io/abc/DNS-01")]
        body = server_settings.form_body(settings)
        self.assertEqual(settings, parse_qsl(body, keep_blank_values=True))


class MainTests(TestCase):
    """The command line entry point."""

    def setUp(self):
        """Create a scratch directory for conf and .env files."""
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)

    def write(self, name, text):
        """Write a scratch file and return its path as a string."""
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def run_main(self, *args):
        """Run main, returning (exit code, stdout, stderr)."""
        out, err = StringIO(), StringIO()
        code = server_settings.main(list(args), (out, err))
        return code, out.getvalue(), err.getvalue()

    def test_body_is_printed(self):
        """The default output is the URL-encoded form body."""
        conf = self.write(
            "s.conf", "enableBlocking=true\nforwarders=x/${P}/${NODE_NAME}\n"
        )
        env = self.write(".env", "P=abc\n")
        code, out, err = self.run_main(
            "--conf", conf, "--env", env, "--hostname", "dns-01"
        )
        self.assertEqual(0, code)
        self.assertEqual(
            [
                ("enableBlocking", "true"),
                ("forwarders", "x/abc/DNS-01"),
            ]
            + ENFORCED,
            parse_qsl(out, keep_blank_values=True),
        )
        self.assertEqual("", err)

    def test_dry_run_prints_request_with_token_redacted(self):
        """--dry-run prints the URL from .env and one setting per line."""
        conf = self.write("s.conf", "enableBlocking=true\n")
        env = self.write(
            ".env", "DNS_API_TOKEN=secret\nDNS_API_URL=https://h:1\n"
        )
        code, out, _ = self.run_main(
            "--conf", conf, "--env", env, "--hostname", "dns-01", "--dry-run"
        )
        self.assertEqual(0, code)
        self.assertEqual(
            "POST https://h:1/api/settings/set?token=<redacted>\n"
            "  enableBlocking=true\n"
            "  zoneTransferAllowedNetworks=false\n"
            "  notifyAllowedNetworks=false\n",
            out,
        )
        self.assertNotIn("secret", out)

    def test_dry_run_defaults_api_url(self):
        """With no .env the default API URL is shown."""
        conf = self.write("s.conf", "")
        code, out, _ = self.run_main(
            "--conf", conf, "--env", str(self.root / "missing"),
            "--hostname", "dns-01", "--dry-run",
        )
        self.assertEqual(0, code)
        self.assertTrue(
            out.startswith("POST https://localhost:53443/api/settings/set")
        )

    def test_unknown_hostname_warns_and_ignores_env_node_name(self):
        """NODE_NAME and NODE_HOST come only from the hostname."""
        conf = self.write(
            "s.conf", "forwarders=x/${NODE_NAME}\nd=${NODE_HOST}.x\n"
        )
        env = self.write(".env", "NODE_NAME=DNS-99\nNODE_HOST=dns-99\n")
        code, out, err = self.run_main(
            "--conf", conf, "--env", env, "--hostname", "laptop"
        )
        self.assertEqual(0, code)
        self.assertEqual(ENFORCED, parse_qsl(out, keep_blank_values=True))
        self.assertIn("hostname laptop is not dns-NN", err)
        self.assertIn("forwarders skipped: NODE_NAME not set", err)
        self.assertIn("d skipped: NODE_HOST not set", err)

    def test_missing_conf_fails(self):
        """An unreadable conf is an error, so nothing is sent."""
        code, out, err = self.run_main(
            "--conf", str(self.root / "missing.conf"), "--hostname", "dns-01"
        )
        self.assertEqual(1, code)
        self.assertEqual("", out)
        self.assertIn("cannot read", err)

    def test_repository_conf_is_clean(self):
        """The committed conf parses with no warnings once filled in."""
        env = self.write(".env", "NEXTDNS_PROFILE_ID=abc\n")
        code, out, err = self.run_main(
            "--conf", str(REPO_CONF), "--env", env, "--hostname", "dns-01"
        )
        self.assertEqual(0, code)
        self.assertEqual("", err)
        sent = dict(parse_qsl(out, keep_blank_values=True))
        self.assertEqual(
            "https://dns.nextdns.io/abc/DNS-01", sent["forwarders"]
        )
        self.assertEqual("Https", sent["forwarderProtocol"])
        self.assertEqual("true", sent["logQueries"])
        self.assertEqual("dns-01.markridgwell.com", sent["dnsServerDomain"])
        self.assertEqual("Preferred", sent["ipv6Mode"])
        for key in (
            "enableDnsOverHttp",
            "enableDnsOverUdpProxy",
            "enableDnsOverQuic",
        ):
            with self.subTest(key=key):
                self.assertEqual("false", sent[key])
        self.assertEqual("false", sent["zoneTransferAllowedNetworks"])
        self.assertEqual("false", sent["notifyAllowedNetworks"])


if __name__ == "__main__":
    main()
