"""Tests for scripts/check-zone-sync."""

from contextlib import contextmanager
from io import StringIO
from ipaddress import ip_address
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from script_loader import load_script, load_zone_files
from zone_header import SOA

REVERSE_ZONE = "1.168.192.in-addr.arpa."
IPV6_REVERSE_ZONE = "1.0.0.0.5.d.1.6.0.1.0.8.2.0.a.2.ip6.arpa."


REVERSE_FILE = "1.168.192.in-addr.arpa"
IPV6_REVERSE_FILE = "1.0.0.0.5.d.1.6.0.1.0.8.2.0.a.2.ip6.arpa"


def zone(origin, records):
    """A zone file with an $ORIGIN line, the shared header and records."""
    return f"$ORIGIN {origin}.\n{SOA}\n{records}"


# Each case is a zone directory: zone file name (without .db) -> file text.
CASES = {
    "clean": {
        REVERSE_FILE: zone(
            REVERSE_FILE, "10 IN PTR host.lan.\n11 IN PTR other.lan.\n"
        ),
        "lan": zone(
            "lan",
            "host    IN A 192.168.1.10\n"
            "other   IN A 192.168.1.11\n"
            "public  IN A 8.8.8.8 ; not internal, so needs no PTR\n",
        ),
    },
    "ipv6": {
        IPV6_REVERSE_FILE: zone(
            IPV6_REVERSE_FILE,
            "0.1.0.0.0.0.0.0.0.0.0.0.0.0.0.0 IN PTR host.lan.\n"
            "; wrong nibble order: reads as ...::cba, so ::abc has no PTR"
            " and this one is an orphan\n"
            "a.b.c.0.0.0.0.0.0.0.0.0.0.0.0.0 IN PTR other.lan.\n",
        ),
        "lan": zone(
            "lan",
            "host    IN AAAA 2a02:8010:61d5:1::10\n"
            "other   IN AAAA 2a02:8010:61d5:1::abc\n"
            "public  IN AAAA 2001:db8::1 ; not internal, so needs no PTR\n",
        ),
    },
    "missing_ptr": {
        REVERSE_FILE: zone(REVERSE_FILE, "10 IN PTR host.lan.\n"),
        "lan": zone(
            "lan",
            "host    IN A 192.168.1.10\nother   IN A 192.168.1.11\n",
        ),
    },
    "missing_reverse_zone": {
        REVERSE_FILE: zone(REVERSE_FILE, "10 IN PTR host.lan.\n"),
        "lan": zone(
            "lan", "host    IN A 192.168.1.10\nnas     IN A 10.0.0.5\n"
        ),
    },
    "multiple_forward_names": {
        REVERSE_FILE: zone(REVERSE_FILE, "10 IN PTR service.example.com.\n"),
        "lan": zone(
            "lan",
            "host    IN A 192.168.1.10\nalias   IN A 192.168.1.10\n",
        ),
        "service.example.com": zone(
            "service.example.com", "@ IN A 192.168.1.10\n"
        ),
    },
    "orphan_ptr": {
        REVERSE_FILE: zone(
            REVERSE_FILE, "10 IN PTR host.lan.\n99 IN PTR ghost.lan.\n"
        ),
        "lan": zone("lan", "host    IN A 192.168.1.10\n"),
    },
    "relative_absolute": {
        # No $ORIGIN at the top: the origin comes from the file name.
        REVERSE_FILE: f"{SOA}\n"
        "1                           IN PTR lan.\n"
        "10                          IN PTR host.lan.\n"
        "11.1.168.192.in-addr.arpa.  IN PTR other.lan.\n"
        "12                          IN PTR OTHER.LAN.\n"
        "$ORIGIN lan.\n"
        "13.1.168.192.in-addr.arpa.  IN PTR deep.sub\n",
        "lan": "; no $ORIGIN: the origin comes from the file name\n"
        f"{SOA}\n"
        "@               IN A 192.168.1.1\n"
        "host            IN A 192.168.1.10\n"
        "other.lan.      300 IN A 192.168.1.11\n"
        "                IN 300 A 192.168.1.12"
        " ; owner carried over from the previous record\n"
        "$ORIGIN sub.lan.\n"
        "deep            IN A 192.168.1.13\n",
    },
    "wrong_target": {
        REVERSE_FILE: zone(
            REVERSE_FILE, "10 IN PTR other.lan.\n11 IN PTR other.lan.\n"
        ),
        "lan": zone(
            "lan",
            "host    IN A 192.168.1.10\nother   IN A 192.168.1.11\n",
        ),
    },
}


check_zone_sync = load_script("check-zone-sync")
zone_files = load_zone_files()


@contextmanager
def case_directory(case):
    """Write one case's zone files to a temporary directory."""
    with TemporaryDirectory() as directory:
        for name, text in CASES[case].items():
            Path(directory, f"{name}.db").write_text(text, "utf-8")
        yield directory


def check(case):
    """Run the check over one case's zone files."""
    with case_directory(case) as directory:
        zones = zone_files.load_zones(directory)
    return check_zone_sync.check_zones(zones)


class CheckZonesTests(TestCase):
    """Forward and reverse zone comparison over the test zones."""

    def test_clean_zones_have_no_errors(self):
        """Matching forward/reverse records and a public address pass."""
        self.assertEqual([], check("clean"))

    def test_missing_ptr_is_reported(self):
        """An internal address in a reverse zone with no PTR is an error."""
        ptr = f"11.{REVERSE_ZONE}"
        expected = f"no PTR for 192.168.1.11 (other.lan.): expected {ptr}"
        self.assertEqual([expected], check("missing_ptr"))

    def test_missing_reverse_zone_is_reported(self):
        """An internal address with no reverse zone covering it is an error."""
        expected = "no reverse zone for 10.0.0.5 (nas.lan.)"
        self.assertEqual([expected], check("missing_reverse_zone"))

    def test_orphan_ptr_is_reported(self):
        """A PTR whose address has no A/AAAA record is an error."""
        expected = (
            f"orphan PTR 99.{REVERSE_ZONE} -> ghost.lan. "
            f"in {REVERSE_ZONE}: no A/AAAA record has this address"
        )
        self.assertEqual([expected], check("orphan_ptr"))

    def test_ptr_target_for_a_different_address_is_reported(self):
        """A PTR naming a host that does not own that address is an error."""
        expected = (
            f"PTR 10.{REVERSE_ZONE} -> other.lan. in {REVERSE_ZONE}: "
            "target has no A/AAAA record for 192.168.1.10 "
            "(expected one of host.lan.)"
        )
        self.assertEqual([expected], check("wrong_target"))

    def test_ipv6_uses_reversed_nibbles(self):
        """IPv6 PTR owners match only when the nibbles are fully reversed."""
        missing_ptr = (
            "no PTR for 2a02:8010:61d5:1::abc (other.lan.): expected "
            f"c.b.a.0.0.0.0.0.0.0.0.0.0.0.0.0.{IPV6_REVERSE_ZONE}"
        )
        orphan_ptr = (
            "orphan PTR "
            f"a.b.c.0.0.0.0.0.0.0.0.0.0.0.0.0.{IPV6_REVERSE_ZONE} "
            f"-> other.lan. in {IPV6_REVERSE_ZONE}: "
            "no A/AAAA record has this address"
        )
        self.assertEqual([missing_ptr, orphan_ptr], check("ipv6"))

    def test_relative_and_absolute_names_resolve(self):
        """Relative, absolute, @, inherited and $ORIGIN names all match."""
        self.assertEqual([], check("relative_absolute"))

    def test_one_ptr_covers_multiple_forward_names(self):
        """Any of several forward names for an address is a valid target."""
        self.assertEqual([], check("multiple_forward_names"))

    def test_ipv6_reverse_name(self):
        """IPv6 addresses reverse to 32 nibbles under ip6.arpa."""
        address = ip_address("2a02:8010:61d5:1::10")
        self.assertEqual(
            f"0.1.0.0.0.0.0.0.0.0.0.0.0.0.0.0.{IPV6_REVERSE_ZONE}",
            check_zone_sync.reverse_name(address),
        )


class MainTests(TestCase):
    """Command line behaviour."""

    def run_main(self, *argv):
        """Run main and capture its exit code and output streams."""
        stdout = StringIO()
        stderr = StringIO()
        code = check_zone_sync.main(list(argv), (stdout, stderr))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_in_sync_exits_zero(self):
        """A clean zone directory exits 0 and reports success."""
        with case_directory("clean") as zones:
            code, stdout, stderr = self.run_main("--zones", zones)
        self.assertEqual(0, code)
        self.assertIn("in sync", stdout)
        self.assertEqual("", stderr)

    def test_mismatch_exits_non_zero_and_lists_each_error(self):
        """Each mismatch is printed on its own line and the exit code is 1."""
        with case_directory("ipv6") as zones:
            code, stdout, stderr = self.run_main("--zones", zones)
        self.assertEqual(1, code)
        self.assertEqual("", stdout)
        self.assertEqual(2, len(stderr.splitlines()))

    def test_missing_directory_exits_non_zero(self):
        """A zones path that is not a directory is an error."""
        with TemporaryDirectory() as directory:
            zones = str(Path(directory, "does-not-exist"))
            code, _, stderr = self.run_main("--zones", zones)
        self.assertEqual(1, code)
        self.assertIn("no such directory", stderr)


if __name__ == "__main__":
    main()
