"""QX210 traffic collector regression tests (offline, no router required)."""
import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch
from urllib.parse import parse_qs

import hub_router_traffic as traffic


class RouterTrafficTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patcher = patch.object(traffic, "STATE_PATH", Path(self.tmp.name) / "usage.json")
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        for name, filename in (("OPTIONS_PATH", "options.json"), ("CONFIG_PATH", "router_config.json")):
            config_patch = patch.object(traffic, name, Path(self.tmp.name) / filename)
            config_patch.start()
            self.addCleanup(config_patch.stop)

    def test_addon_options_configure_counters_and_dhcp_without_a_local_config_file(self):
        traffic.OPTIONS_PATH.write_text(json.dumps({
            "router_username": "routeur", "router_password": "pass +& ",
        }))
        with patch.object(traffic, "_request", side_effect=[
            b"", b"[[0,120,0,240]]",
            b"", b'{"leases":[{"ipaddr":"192.168.1.19"}]}',
        ]) as request:
            self.assertEqual(traffic.read_counters(traffic.CELLULAR_INTERFACE), (120, 240))
            self.assertEqual(traffic.read_dhcp_leases(), ["192.168.1.19"])
        for index in (0, 2):
            _, url, payload = request.call_args_list[index].args
            self.assertEqual(url, "http://192.168.1.1/cgi-bin/luci/")
            self.assertEqual(parse_qs(payload.decode()), {
                "luci_username": ["routeur"], "luci_password": ["pass +& "],
            })
        self.assertFalse(traffic.CONFIG_PATH.exists())

    def test_legacy_file_is_used_when_router_options_are_unset(self):
        traffic.OPTIONS_PATH.write_text('{"bms_sync": false}')
        traffic.CONFIG_PATH.write_text('{"host":"192.168.1.8","username":"legacy","password":"example"}')
        self.assertEqual(traffic._router_config(), ("192.168.1.8", "legacy", "example"))

    def test_partial_options_do_not_use_credentials_from_another_router(self):
        traffic.OPTIONS_PATH.write_text('{"router_host":"192.168.1.2","router_username":"nouveau"}')
        traffic.CONFIG_PATH.write_text('{"host":"192.168.1.1","username":"ancien","password":"example"}')
        with self.assertRaisesRegex(traffic.RouterConfigurationError, "^incomplete_configuration$"):
            traffic._router_config()

    def test_unconfigured_router_status_is_actionable(self):
        stop = Event()
        with (
            patch.object(traffic, "_status", {"status": "waiting"}),
            patch.object(stop, "wait", side_effect=lambda _seconds: stop.set()),
        ):
            traffic.polling_loop(stop)
            self.assertEqual(traffic.current_status()["error"], "not_configured")

    def test_router_status_does_not_expose_the_sim_identifier(self):
        for modem, expected in (({"iccid": "12345678901234567890"}, "present"),
                                ({"iccid": ""}, "not_detected"), ({}, "unknown")):
            with self.subTest(expected=expected), patch.object(traffic, "_router_session", return_value=(
                None, "http://192.168.1.1/cgi-bin/luci/",
            )), patch.object(traffic, "_request", return_value=json.dumps({
                "product": "QX210", "wan34g_stat": [modem],
            }).encode()):
                self.assertEqual(traffic.router_status(), {"status": "ok", "sim": expected})

    def test_polling_without_a_sim_keeps_the_traffic_state(self):
        stop = Event()
        with (
            patch.object(traffic, "_status", {"status": "waiting"}),
            patch.object(traffic, "router_status", return_value={"status": "ok", "sim": "not_detected"}),
            patch.object(traffic, "sample") as sample,
            patch.object(stop, "wait", side_effect=lambda _seconds: stop.set()),
        ):
            traffic.polling_loop(stop)
            self.assertEqual(traffic.current_status()["status"], "no_sim")
        sample.assert_not_called()

    def test_first_sample_is_baseline(self):
        with patch.object(traffic, "read_counters", return_value=(1000, 2000)):
            result = traffic.sample()
        self.assertEqual((result["tracked_rx_bytes"], result["tracked_tx_bytes"]), (0, 0))

    def test_deltas_survive_restart(self):
        with patch.object(traffic, "read_counters", side_effect=[(1000, 2000), (1300, 2500)]):
            traffic.sample()
            result = traffic.sample()
        self.assertEqual((result["tracked_rx_bytes"], result["tracked_tx_bytes"]), (300, 500))
        self.assertEqual(json.loads(traffic.STATE_PATH.read_text())["totals"], {"rx": 300, "tx": 500})

    def test_cellular_starts_its_own_baseline_without_erasing_ethernet(self):
        with patch.object(traffic, "read_counters", side_effect=[
            (1000, 2000), (1300, 2500), (10000, 20000), (10350, 20750)
        ]) as read_counters:
            traffic.sample()
            traffic.sample()
            baseline = traffic.sample(traffic.CELLULAR_INTERFACE)
            cellular = traffic.sample(traffic.CELLULAR_INTERFACE)

        self.assertEqual(baseline["interface"], "wwan0")
        self.assertEqual((baseline["tracked_rx_bytes"], baseline["tracked_tx_bytes"]), (0, 0))
        self.assertEqual((cellular["tracked_rx_bytes"], cellular["tracked_tx_bytes"]), (350, 750))
        self.assertEqual(json.loads(traffic.STATE_PATH.read_text())["totals"], {"rx": 300, "tx": 500})
        read_counters.assert_called_with("wwan0")

    def test_polling_selects_cellular_for_every_qx210(self):
        stop = Event()
        with (
            patch.object(traffic, "_status", {"status": "waiting"}),
            patch.object(traffic, "sample", return_value={"interface": "wwan0"}) as sample,
            patch.object(stop, "wait", side_effect=lambda _seconds: stop.set()),
        ):
            traffic.polling_loop(stop)

        sample.assert_called_once_with("wwan0")

    def test_reset_does_not_count_fake_traffic(self):
        with patch.object(traffic, "read_counters", side_effect=[(1000, 2000), (1300, 2500), (10, 20), (40, 50)]):
            traffic.sample()
            traffic.sample()
            reset = traffic.sample()
            result = traffic.sample()
        self.assertTrue(reset["counter_reset"])
        self.assertEqual((result["tracked_rx_bytes"], result["tracked_tx_bytes"]), (330, 530))


if __name__ == "__main__":
    unittest.main()
