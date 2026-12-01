"""NetBird status tests without Supervisor or network access."""
import io
import json
import unittest
from urllib.error import HTTPError
from unittest.mock import Mock, call, patch
import activation_server
import hub_netbird


class NetbirdStatusTest(unittest.TestCase):
    def test_supervisor_http_errors_report_phase_without_response_body(self):
        for endpoint, phase in (("options", "configure"), ("start", "start")):
            with self.subTest(endpoint=endpoint):
                path = f"/addons/test_netbird/{endpoint}"
                body = io.BytesIO(b"private supervisor details")
                rejected = HTTPError("http://supervisor" + path, 400, "Bad Request", {}, body)
                with patch.dict(hub_netbird.os.environ, {"SUPERVISOR_TOKEN": "test-token"}), patch.object(
                    hub_netbird.urllib.request, "urlopen", side_effect=rejected
                ), self.assertRaises(hub_netbird.NetBirdSupervisorHTTPError) as error:
                    hub_netbird.netbird_supervisor(path, {})
                self.assertEqual((error.exception.phase, error.exception.status), (phase, 400))
                self.assertNotIn("private supervisor details", str(error.exception))
                self.assertTrue(body.closed)

    def test_tunnel_ip_detected(self):
        payload = json.dumps([{"flags": ["UP"], "addr_info": [{"family": "inet", "scope": "global", "local": "100.64.1.2"}]}])
        with patch.object(hub_netbird.subprocess, "check_output", return_value=payload):
            self.assertEqual(hub_netbird.tunnel_ipv4(), "100.64.1.2")

    def test_no_tunnel_is_not_reported_active(self):
        with patch.object(hub_netbird.subprocess, "check_output", side_effect=OSError):
            self.assertIsNone(hub_netbird.tunnel_ipv4())

    def test_running_addon_reports_active_tunnel(self):
        def supervisor(path, *args, **kwargs):
            return {"addons": [{"slug": "abc_netbird"}]} if path == "/addons" else {"state": "started"}
        with patch.object(hub_netbird, "supervisor", side_effect=supervisor), patch.object(hub_netbird, "tunnel_ipv4", return_value="100.64.1.2"):
            self.assertEqual(hub_netbird.provision_netbird({}, "REM-0021", None, lambda _: None), "Tunnel actif · 100.64.1.2")


    def test_new_install_fetches_enrollment_and_uses_mirror(self):
        repository = "https://depot.niusmart.com/cgi-bin/git.cgi/netbird-public.git"
        fetch = Mock(return_value={"setup_key": "test-enrollment", "repository": repository})
        save_pending = Mock()
        empty_store = {"repositories": [], "addons": []}
        mirror_store = {"repositories": [{"slug": "abc", "source": repository}],
                        "addons": [{"slug": "abc_netbird"}]}
        results = [{"addons": []}, empty_store, {}, mirror_store, {}, {"options": {}}, {}, {}]
        with patch.object(hub_netbird, "supervisor", side_effect=results) as supervisor:
            hub_netbird.provision_netbird({}, "REM-0022", None, save_pending, fetch_settings=fetch)
        fetch.assert_called_once_with()
        supervisor.assert_has_calls([
            call("/store/repositories", {"repository": repository}, timeout=45),
            call("/store"),
            call("/store/addons/abc_netbird/install", {}, timeout=120),
            call("/addons/abc_netbird/info"),
            call("/addons/abc_netbird/options", {
                "options": {"setup_key": "test-enrollment", "hostname": "rem-0022"}, "boot": "auto",
            }),
            call("/addons/abc_netbird/start", {}, timeout=45),
        ])
        self.assertEqual(save_pending.call_args_list, [call("abc_netbird"), call(None)])

    def test_pending_install_can_fetch_key_again(self):
        fetch = Mock(return_value={"setup_key": "test-enrollment"})
        with patch.object(hub_netbird, "supervisor", side_effect=[
            {"addons": [{"slug": "abc_netbird"}]}, {"state": "stopped"}, {}, {},
        ]) as supervisor:
            hub_netbird.provision_netbird({}, "REM-0022", "abc_netbird", Mock(), fetch_settings=fetch)
        fetch.assert_called_once_with()
        supervisor.assert_any_call("/addons/abc_netbird/start", {}, timeout=45)

    def test_stopped_unconfigured_addon_enrolls_and_preserves_options(self):
        fetch = Mock(return_value={
            "setup_key": "test-enrollment", "admin_url": "https://dashboard.example",
            "management_url": "https://manager.example",
        })
        existing = {"setup_key": "", "hostname": "", "management_url": "",
                    "rosenpass": False, "env_vars": []}
        with patch.object(hub_netbird, "supervisor", side_effect=[
            {"addons": [{"slug": "abc_netbird"}]}, {"state": "stopped", "options": existing}, {}, {},
        ]) as supervisor:
            hub_netbird.provision_netbird({}, "REM-0022", None, Mock(), fetch_settings=fetch)
        fetch.assert_called_once_with()
        supervisor.assert_has_calls([
            call("/addons/abc_netbird/options", {"boot": "auto", "options": {
                **existing, "setup_key": "test-enrollment", "hostname": "rem-0022",
                "management_url": "https://manager.example",
            }}),
            call("/addons/abc_netbird/start", {}, timeout=45),
        ])

    def test_stopped_configured_addon_starts_with_existing_identity(self):
        fetch = Mock()
        with patch.object(hub_netbird, "supervisor", side_effect=[
            {"addons": [{"slug": "abc_netbird"}]},
            {"state": "stopped", "options": {"setup_key": "", "hostname": "custom-host"}}, {},
        ]) as supervisor:
            hub_netbird.provision_netbird({}, "REM-0022", None, Mock(), fetch_settings=fetch)
        fetch.assert_not_called()
        self.assertEqual(supervisor.call_args_list[-1], call("/addons/abc_netbird/start", {}, timeout=45))

    def test_existing_running_device_is_not_reenrolled(self):
        fetch = Mock()
        with patch.object(hub_netbird, "supervisor", side_effect=[
            {"addons": [{"slug": "abc_netbird"}]}, {"state": "started"},
        ]), patch.object(hub_netbird, "tunnel_ipv4", return_value="100.64.1.2"):
            hub_netbird.provision_netbird({}, "REM-0022", None, Mock(), fetch_settings=fetch)
        fetch.assert_not_called()

    def test_enrollment_request_uses_hub_identity_and_accepts_older_server(self):
        cfg = {"site_id": 3, "hub_identifier": "niu-" + "a" * 32,
               "api_key": "test-api-key", "api_base_url": "https://niusmart.com"}
        err = HTTPError("https://example.test", 400, "Unknown action", None, None)
        with patch.object(activation_server, "api", side_effect=[
            {"success": True, "netbird": {"setup_key": " test-enrollment ", "unknown": "ignored"}}, err,
        ]) as api:
            self.assertEqual(activation_server.fetch_netbird_enrollment(cfg), {"setup_key": "test-enrollment"})
            self.assertEqual(activation_server.fetch_netbird_enrollment(cfg), {})
        api.assert_called_with({
            "action": "netbird", "site_id": 3, "hub_identifier": cfg["hub_identifier"], "api_key": cfg["api_key"],
        }, activation_server.ACTIVATION_URL)


if __name__ == "__main__":
    unittest.main()
