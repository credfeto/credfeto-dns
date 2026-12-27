"""Tests for scripts/blocked-domains."""

import tempfile
from io import StringIO
from pathlib import Path
from unittest import TestCase, main
from urllib.parse import parse_qs, urlsplit

from fake_api import FakeReply, TextReply
from script_loader import load_script

REPO_CONF = Path(__file__).resolve().parent.parent / "blocked-domains.conf"
CANARIES = ["mask-h2.icloud.com", "mask.icloud.com", "use-application-dns.net"]

blocked = load_script("blocked-domains")


class FakeServer:
    """A Blocked zone behind the API, failing the paths named in fail.

    A failing path answers as Technitium does: a JSON error document.
    """

    def __init__(self, names=(), fail=()):
        self.names = set(names)
        self.fail = set(fail)
        self.calls = []

    def opener(self, address, data, timeout, context):
        """Answer one urlopen call."""
        del timeout, context
        path = urlsplit(address).path.removeprefix("/api/")
        params = parse_qs(data.decode("utf-8"))
        self.calls.append((path, params))
        if path in self.fail:
            return FakeReply({"status": "error", "errorMessage": "boom"})
        if path == "blocked/export":
            return TextReply("".join(f"{n}\r\n" for n in sorted(self.names)))
        if path == "blocked/import":
            self.names.update(params["blockedZones"][0].split(","))
        elif path == "blocked/delete":
            self.names.discard(params["domain"][0])
        return FakeReply({"status": "ok"})

    def changes(self):
        """The calls that change the zone, as (path, params)."""
        return [call for call in self.calls if call[0] != "blocked/export"]


def sync(wanted, server):
    """Run the sync against server; return (failures, stdout, stderr)."""
    out, err = StringIO(), StringIO()
    api = blocked.Api("https://h", "t", server.opener)
    failed = blocked.run(wanted, api, (out, err))
    return failed, out.getvalue(), err.getvalue()


class ParseConfTests(TestCase):
    """Reading names from the conf."""

    def parse(self, lines):
        """Parse conf lines, returning (names, warnings text)."""
        err = StringIO()
        return blocked.parse_conf(lines, err), err.getvalue()

    def test_comments_blank_lines_case_and_dots(self):
        """Comments go; names are lower-cased, deduplicated and sorted."""
        names, warnings = self.parse(
            ["# c", "", " B.Example. # why", "a.example", "b.example"]
        )
        self.assertEqual(["a.example", "b.example"], names)
        self.assertEqual("", warnings)

    def test_bad_name_is_skipped_with_a_warning(self):
        """A line that is not a domain name is not sent."""
        names, warnings = self.parse(["a b.example", "ok.example"])
        self.assertEqual(["ok.example"], names)
        self.assertIn("line 1 is not a domain name", warnings)

    def test_repository_conf_lists_the_canaries(self):
        """The repository conf blocks exactly the DoH canaries (#135)."""
        lines = REPO_CONF.read_text(encoding="utf-8").splitlines()
        self.assertEqual((CANARIES, ""), self.parse(lines))


class RunTests(TestCase):
    """Making the node's Blocked zone match the conf."""

    def test_missing_names_are_imported_in_one_call(self):
        """Names the node lacks are added with one blocked/import."""
        server = FakeServer(["mask.icloud.com"])
        failed, out, _ = sync(CANARIES, server)
        self.assertEqual(0, failed)
        self.assertEqual(
            [
                (
                    "blocked/import",
                    {
                        "blockedZones": [
                            "mask-h2.icloud.com,use-application-dns.net"
                        ]
                    },
                )
            ],
            server.changes(),
        )
        self.assertEqual(set(CANARIES), server.names)
        self.assertIn("blocking mask-h2.icloud.com", out)

    def test_names_not_in_the_conf_are_deleted(self):
        """A name only on the node is deleted, so git is the source."""
        server = FakeServer([*CANARIES, "Old.Example"])
        failed, out, _ = sync(CANARIES, server)
        self.assertEqual(0, failed)
        self.assertEqual(
            [("blocked/delete", {"domain": ["old.example"]})],
            server.changes(),
        )
        self.assertIn("unblocking old.example (not in conf)", out)

    def test_empty_conf_unblocks_everything(self):
        """Rollback: with no names in the conf the zone is emptied."""
        server = FakeServer(CANARIES)
        self.assertEqual(0, sync([], server)[0])
        self.assertEqual(set(), server.names)

    def test_matching_zone_changes_nothing(self):
        """A node that already matches gets no changing call."""
        server = FakeServer(CANARIES)
        failed, out, _ = sync(CANARIES, server)
        self.assertEqual(0, failed)
        self.assertEqual([], server.changes())
        self.assertIn("already matches", out)

    def test_export_error_changes_nothing(self):
        """An error from blocked/export leaves the zone alone."""
        server = FakeServer(["old.example"], fail=["blocked/export"])
        failed, _, err = sync(CANARIES, server)
        self.assertEqual(1, failed)
        self.assertEqual([], server.changes())
        self.assertIn("could not list blocked names, left unchanged", err)
        self.assertIn("boom", err)

    def test_failed_import_warns_and_still_deletes(self):
        """A status error from blocked/import is a warning only."""
        server = FakeServer(["old.example"], fail=["blocked/import"])
        failed, _, err = sync(CANARIES, server)
        self.assertEqual(1, failed)
        self.assertIn("failed: blocked/import: boom", err)
        self.assertEqual(set(), server.names)

    def test_failed_delete_warns_and_carries_on(self):
        """Each failed blocked/delete is counted and warned about."""
        server = FakeServer(
            ["a.example", "b.example"], fail=["blocked/delete"]
        )
        failed, _, err = sync([], server)
        self.assertEqual(2, failed)
        self.assertIn("unblocking a.example failed", err)
        self.assertIn("unblocking b.example failed", err)


class ApiTextTests(TestCase):
    """Reading a plain-text download through the shared client."""

    def test_plain_text_is_returned(self):
        """A text reply comes back as it is."""
        api = blocked.Api("https://h", "t", lambda *a, **k: TextReply("x\n"))
        self.assertEqual("x\n", api.text("blocked/export"))

    def test_error_document_raises(self):
        """A JSON error in place of the text is an ApiError."""
        reply = {"status": "invalid-token", "errorMessage": "expired"}
        api = blocked.Api("https://h", "t", lambda *a, **k: FakeReply(reply))
        with self.assertRaisesRegex(blocked.ApiError, "expired"):
            api.text("blocked/export")


class MainTests(TestCase):
    """The command line entry point."""

    def run_main(self, args, environ, opener=None):
        """Run main, returning (exit code, stdout, stderr)."""
        out, err = StringIO(), StringIO()
        code = blocked.main(args, (out, err), environ, opener)
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_lists_the_names_and_calls_nothing(self):
        """--dry-run needs no token and calls nothing."""
        code, out, _ = self.run_main(["--dry-run"], {})
        self.assertEqual(0, code)
        expected = [f"block {name}" for name in CANARIES]
        expected.append("unblock every other name in the Blocked zone")
        self.assertEqual(expected, out.splitlines())

    def test_missing_token_fails(self):
        """Without a token nothing is called."""
        code, _, err = self.run_main([], {})
        self.assertEqual(1, code)
        self.assertIn("DNS_API_TOKEN not set", err)

    def test_unreadable_conf_fails_without_calling(self):
        """A missing conf is an error, never an empty zone."""
        server = FakeServer(CANARIES)
        code, _, err = self.run_main(
            ["--conf", "/nonexistent"], {"DNS_API_TOKEN": "t"}, server.opener
        )
        self.assertEqual(1, code)
        self.assertIn("cannot read", err)
        self.assertEqual([], server.calls)

    def test_run_uses_environment_and_conf(self):
        """The URL and token come from the environment."""
        addresses = []
        server = FakeServer()

        def opener(address, **kwargs):
            addresses.append(address)
            return server.opener(address, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            conf = Path(directory, "blocked.conf")
            conf.write_text("x.example\n", encoding="utf-8")
            code, _, _ = self.run_main(
                ["--conf", str(conf)],
                {"DNS_API_TOKEN": "t", "DNS_API_URL": "https://n:2"},
                opener,
            )
        self.assertEqual(0, code)
        self.assertEqual(
            "https://n:2/api/blocked/export?token=t", addresses[0]
        )
        self.assertEqual({"x.example"}, server.names)


if __name__ == "__main__":
    main()
