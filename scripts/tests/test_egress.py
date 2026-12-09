"""Tests for scripts/egress: the NextDNS sets follow Technitium (#93)."""

import ipaddress
import json
import shutil
import struct
import tempfile
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import patch

from script_loader import load_script

egress = load_script("egress")

NOW = 1_800_000_000
DAY = 86400
SYSTEM_V4 = "37.252.230.153"
LOCAL_V6 = "2a0d:5642:115:197:5054:ff:fef3:ccd4"
LOCAL_V4 = "45.11.104.1"


def reply(qid, addrs, rcode=0):
    """A DNS response: a CNAME, then an A or AAAA record per address."""
    question = egress.dns_query("dns.nextdns.io", 1, qid)[12:]
    cname = b"\xc0\x0c" + struct.pack("!HHIH", 5, 1, 60, 2) + b"\xc0\x0c"
    records = cname
    for addr in addrs:
        packed = ipaddress.ip_address(addr).packed
        rtype = 1 if len(packed) == 4 else 28
        records += b"\xc0\x0c" + struct.pack(
            "!HHIH", rtype, 1, 60, len(packed)
        )
        records += packed
    header = struct.pack(
        "!HHHHHH", qid, 0x8180 | rcode, 1, len(addrs) + 1, 0, 0
    )
    return header + question + records


def addresses(sets, slug):
    """Every network in a slug's v4 and v6 sets, as strings."""
    v4, v6 = sets[slug]
    return {str(n) for n in v4 + v6}


class ParseAnswersTest(TestCase):
    """The minimal DNS response parser."""

    def test_reads_a_and_aaaa_after_a_cname(self):
        """Both address types are read, the CNAME skipped."""
        msg = reply(7, [LOCAL_V4, LOCAL_V6])
        self.assertEqual(egress.parse_answers(msg, 7), [LOCAL_V4, LOCAL_V6])

    def test_ignores_another_querys_reply(self):
        """A reply with the wrong id gives nothing."""
        self.assertEqual(egress.parse_answers(reply(7, [LOCAL_V4]), 8), [])

    def test_ignores_an_error_reply(self):
        """A SERVFAIL gives nothing."""
        msg = reply(7, [LOCAL_V4], rcode=2)
        self.assertEqual(egress.parse_answers(msg, 7), [])


class GatherSetsTest(TestCase):
    """gather_sets with fake resolvers and a temporary state directory."""

    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state)
        self.cache = self.state / "egress-resolved.json"
        for name, value in (
            ("STATE_DIR", str(self.state)),
            ("CACHE_FILE", str(self.cache)),
            ("RANGES_DIR", str(self.state)),
        ):
            patcher = patch.object(egress, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.local = {}
        for name, fake in (
            ("resolve", lambda name: [SYSTEM_V4]),
            ("resolve_local", self.fake_local),
            ("log", lambda msg: None),
        ):
            patcher = patch.object(egress, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fake_local(self, name):
        """The local Technitium's answer, or no answer at all."""
        if name not in self.local:
            raise OSError("timed out")
        return self.local[name]

    def write_seen(self, slug, addr, last):
        """Pre-seed the cache with an address last seen at last."""
        entry = {"first": last, "last": last}
        self.cache.write_text(
            json.dumps({egress.SEEN_KEY: {slug: {addr: entry}}}),
            encoding="utf-8",
        )

    def test_local_only_address_lands_in_the_sets(self):
        """An address only Technitium returned is allowed, both families."""
        self.local["dns.nextdns.io"] = [LOCAL_V4, LOCAL_V6]
        sets = egress.gather_sets(NOW)
        self.assertIn(f"{LOCAL_V6}/128", {str(n) for n in sets["nextdns"][1]})
        self.assertIn(f"{LOCAL_V4}/32", {str(n) for n in sets["nextdns"][0]})
        self.assertIn(f"{SYSTEM_V4}/32", addresses(sets, "nextdns"))
        self.assertNotIn(f"{LOCAL_V6}/128", addresses(sets, "github"))

    def test_address_seen_3_days_ago_is_kept(self):
        """A steering flip away does not drop a recent address."""
        self.write_seen("nextdnssteer", LOCAL_V6, NOW - 3 * DAY)
        sets = egress.gather_sets(NOW)
        self.assertIn(f"{LOCAL_V6}/128", addresses(sets, "nextdnssteer"))
        saved = json.loads(self.cache.read_text(encoding="utf-8"))
        kept = saved[egress.SEEN_KEY]["nextdnssteer"][LOCAL_V6]
        self.assertEqual(kept["last"], NOW - 3 * DAY)

    def test_address_seen_8_days_ago_is_dropped(self):
        """An address not seen for over 7 days leaves the set."""
        self.write_seen("nextdnssteer", LOCAL_V6, NOW - 8 * DAY)
        sets = egress.gather_sets(NOW)
        self.assertNotIn(f"{LOCAL_V6}/128", addresses(sets, "nextdnssteer"))
        saved = json.loads(self.cache.read_text(encoding="utf-8"))
        self.assertNotIn(LOCAL_V6, saved[egress.SEEN_KEY]["nextdnssteer"])

    def test_seen_again_renews_last_seen(self):
        """A local answer renews an address's last-seen time."""
        self.write_seen("nextdns", LOCAL_V6, NOW - 6 * DAY)
        self.local["dns.nextdns.io"] = [LOCAL_V6]
        egress.gather_sets(NOW)
        saved = json.loads(self.cache.read_text(encoding="utf-8"))
        entry = saved[egress.SEEN_KEY]["nextdns"][LOCAL_V6]
        self.assertEqual(entry, {"first": NOW - 6 * DAY, "last": NOW})


if __name__ == "__main__":
    main()
