"""Validate the embedded std harness without compiling the library."""
import json
from pathlib import Path
import runpy
import unittest

harness = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/test-std-unit.py"))


class Inventory(unittest.TestCase):
    def test_complete_listing(self):
        cases = [(f"unit::case_{i}", "test" if i < 470 else "benchmark") for i in range(476)]
        listing = [f"{name}: {kind}" for name, kind in cases]
        parse = harness["inventory_of"]
        self.assertEqual(parse("\n".join([*reversed(listing), "", "470 tests, 6 benchmarks"])),
                         sorted(cases))
        for bad in (listing[:-1], [*listing, "extra: test"], [listing[1], *listing[1:]],
                    [*listing[:-1], "unit::case_475: test"]):
            with self.assertRaises(RuntimeError):
                parse("\n".join(bad))

    def test_offline_selection(self):
        offline = harness["offline_case"]
        for name in ("net::tcp::tests::debug", "net::udp::tests::bind_error",
                     "os::net::linux_ext::tests::quickack",
                     "net::socket_addr::tests::bind_udp_socket_bad",
                     "net::socket_addr::tests::to_socket_addr_str",
                     "net::socket_addr::tests::to_socket_addr_str_u16",
                     "sys::net::connection::socket::tests::no_lookup_host_duplicates",
                     "sys::io::kernel_copy::linux::tests::bench_file_to_socket_copy",
                     "sys::io::kernel_copy::linux::tests::bench_socket_pipe_socket_copy",
                     "os::unix::net::tests::basic", "os::unix::net::tests::test_abstract_stream_connect"):
            self.assertFalse(offline(name), name)
        for name in ("net::socket_addr::tests::to_socket_addr_string",
                     "sys::net::connection::socket::tests::max_send_len_within_platform_limit",
                     "sys::io::kernel_copy::linux::tests::bench_file_to_uds_copy",
                     "os::unix::net::tests::pair", "os::unix::net::tests::datagram_pair",
                     "os::unix::net::tests::test_send_vectored_fds_unix_stream"):
            self.assertTrue(offline(name), name)


class Outcomes(unittest.TestCase):
    selected = ["unit::a", "unit::b", "unit::c"]

    def parse(self, rows, **summary):
        events = [dict(type="suite", event="started", test_count=3)]
        for name, event in rows:
            events.extend([dict(type="test", event="started", name=name),
                           dict(type="test", event=event, name=name)])
        totals = dict(type="suite", event="ok", passed=2, ignored=1, failed=0, measured=0, filtered_out=0)
        events.append({**totals, **summary})
        # Child processes such as echo add lines in the real run.
        text = "\n\nchild output\n".join(map(json.dumps, events))
        return harness["outcomes_json"](text, self.selected)

    def test_complete(self):
        rows = [("unit::c", "ok"), ("unit::b", "ignored"), ("unit::a", "ok")]
        self.assertEqual(self.parse(rows), sorted(rows))

    def test_invalid(self):
        rows = [("unit::a", "ok"), ("unit::b", "ignored"), ("unit::c", "ok")]
        for bad in (rows[:-1], [*rows[:2], rows[0]], [*rows[:2], ("unit::extra", "ok")],
                    [*rows[:2], ("unit::c", "failed")]):
            with self.assertRaises(RuntimeError):
                self.parse(bad)
        for summary in (dict(event="failed"), dict(passed=1), dict(ignored=2), dict(failed=1)):
            with self.assertRaises(RuntimeError):
                self.parse(rows, **summary)
        with self.assertRaises(RuntimeError):
            harness["outcomes_json"]('{"type":"suite","event":"started","test_count":3}', self.selected)

    def test_only_one_summary(self):
        row = json.dumps(dict(type="test", event="ok", name="unit::a"))
        summary = json.dumps(dict(type="suite", event="ok", passed=1, failed=0, ignored=0))
        for text in (row, "\n".join([row, summary, summary])):
            with self.assertRaises(RuntimeError):
                harness["outcomes_json"](text, ["unit::a"])

    def test_failure_does_not_echo_child_output(self):
        event = dict(type="test", event="failed", name="unit::a", stdout="private child output")
        with self.assertRaises(RuntimeError) as caught:
            harness["outcomes_json"](json.dumps(event), ["unit::a"])
        self.assertNotIn(event["stdout"], str(caught.exception))
