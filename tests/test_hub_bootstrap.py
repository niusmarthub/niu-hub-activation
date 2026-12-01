import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, call, patch

import hub_bootstrap as bootstrap


class HubBootstrapTest(unittest.TestCase):
    def test_mqtt_flow_uses_local_supervisor_addon(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(bootstrap, "mqtt_service"), patch.object(
            bootstrap, "core_api", side_effect=[
                {"type": "menu", "flow_id": "abc", "menu_options": ["addon", "broker"]},
                {"type": "create_entry"},
            ],
        ) as core_api:
            self.assertTrue(bootstrap.connect_mqtt_integration(Path(directory)))
            self.assertEqual(core_api.call_args_list, [
                call("config/config_entries/flow", b'{"handler":"mqtt"}'),
                call("config/config_entries/flow/abc", b'{"next_step_id":"addon"}'),
            ])

    def test_existing_mqtt_entry_is_not_changed(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(bootstrap, "core_api") as api:
            registry = Path(directory) / ".storage" / "core.config_entries"
            registry.parent.mkdir()
            registry.write_text('{"data":{"entries":[{"domain":"mqtt"}]}}')
            self.assertTrue(bootstrap.connect_mqtt_integration(Path(directory)))
            api.assert_not_called()

    def test_inputs_keep_the_expected_mqtt_contract(self):
        payloads = bootstrap.n4dih32_discovery("REM-0022", {"02"})
        self.assertEqual(len(payloads), 31)
        first_topic, first, retained = payloads[0]
        self.assertEqual(first_topic, "homeassistant/binary_sensor/rem-0022_n4dih32_di01/config")
        self.assertTrue(retained)
        first = json.loads(first)
        last = json.loads(payloads[-1][1])
        self.assertEqual(first["default_entity_id"], "binary_sensor.n4dih32_di01")
        self.assertEqual(first["state_topic"], "niusmart/data")
        self.assertIn("values[0]", first["value_template"])
        self.assertIn("values[31]", last["value_template"])

    def test_fresh_dashboards_are_created_and_existing_configuration_is_preserved(self):
        responses = {
            "lovelace/resources/list": [{"url": "/local/niusmart/tablet/niu-hub-card.js?v=326"}],
            "lovelace/dashboards/list": [{"url_path": "niusmart-local", "mode": "storage"}],
            "lovelace/config": {"views": [{"title": "Configuration locale"}]},
        }
        send = Mock(side_effect=lambda command, **fields: responses.get(command))

        @contextmanager
        def session():
            yield send

        with patch.object(bootstrap, "core_dashboard_session", session), patch.object(bootstrap, "install_cards"), patch.object(
            bootstrap, "core_api", return_value={"version": "2026.11.3"}
        ):
            bootstrap.install_dashboards(Path("/unused"))
        operations = send.call_args_list
        self.assertEqual(sum(item.args[0] == "lovelace/resources/create" for item in operations), 5)
        send.assert_any_call("lovelace/resources/create",
                             url="/local/niusmart/tablet/kiosk-mode.js?v=16.0.0", res_type="module")
        writes = [item for item in operations if item.args[0] == "lovelace/config/save"]
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0].kwargs["url_path"], "niusmart-local-en")
        cards = writes[0].kwargs["config"]["views"][0]["cards"][0]["cards"]
        self.assertTrue(all(card["lang"] == "en" for card in cards))

    def test_bms_install_keeps_an_existing_integration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "manifest.json").write_text('{"version":"2.20.0"}')
            self.assertTrue(bootstrap.install_bms(root, source))
            target = root / "custom_components/bms_ble/manifest.json"
            self.assertEqual(target.read_text(), '{"version":"2.20.0"}')
            target.write_text('{"version":"local"}')
            self.assertFalse(bootstrap.install_bms(root, source))
            self.assertEqual(target.read_text(), '{"version":"local"}')

    def test_bms_enrolls_only_the_assigned_battery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = "02:00:00:00:00:01"
            other = "02:00:00:00:00:02"
            form = {"type": "form", "step_id": "user", "flow_id": "abc", "data_schema": [
                {"name": "address", "selector": {"select": {"options": [
                    {"value": target, "label": "Assigned"}, {"value": other, "label": "Nearby"},
                ]}}},
            ]}
            with patch.object(bootstrap, "core_api", side_effect=[form, {"type": "create_entry"}]) as api:
                self.assertEqual(bootstrap.configure_bms(root, [target]), "prêt")
                self.assertEqual(api.call_args_list[-1],
                                 call("config/config_entries/flow/abc", json.dumps({"address": target}).encode()))
            with patch.object(bootstrap, "core_api", side_effect=[form, None]) as api:
                self.assertEqual(bootstrap.configure_bms(root, ["02:00:00:00:00:03"]), "batteries en attente")
                self.assertEqual(api.call_args_list[-1], call("config/config_entries/flow/abc", method="DELETE"))
