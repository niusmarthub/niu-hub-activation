import asyncio
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call, patch

import hub_bootstrap as bootstrap
import activation_server as activation


class HubBootstrapTest(unittest.TestCase):
    def test_bluetooth_status_only_enables_a_single_off_adapter_when_requested(self):
        from dbus_fast import MessageFlag, MessageType, Variant

        for powered, needed, multiple, should_enable in (
            (False, True, False, True), (True, True, False, False),
            (False, False, False, False), (False, True, True, False),
        ):
            with self.subTest(powered=powered, needed=needed, multiple=multiple):
                paths = ["/org/bluez/hci0", "/org/bluez/hci1"] if multiple else ["/org/bluez/hci0"]
                adapters = {path: {"org.bluez.Adapter1": {"Powered": Variant("b", powered)}} for path in paths}
                read = Mock(message_type=MessageType.METHOD_RETURN, body=[adapters])
                bus = Mock(connect=AsyncMock(), call=AsyncMock(side_effect=[read, read]))
                with patch("dbus_fast.aio.MessageBus", return_value=bus):
                    status = asyncio.run(bootstrap.bluetooth_adapter_status(needed))
                self.assertEqual(status["adapters"][0], {"name": "hci0", "powered": powered})
                self.assertEqual(status["recovery"], "requested" if should_enable else None)
                self.assertEqual(bus.call.await_count, 1 + should_enable)
                query = bus.call.await_args_list[0].args[0]
                self.assertEqual(query.flags, MessageFlag.NONE if needed else MessageFlag.NO_AUTOSTART)
                if should_enable:
                    request = bus.call.await_args.args[0]
                    self.assertEqual((request.path, request.member), (paths[0], "Set"))
                    self.assertIs(request.body[2].value, True)
                bus.disconnect.assert_called_once()

    def test_bluetooth_reenables_a_disabled_home_assistant_integration(self):
        with (patch.object(bootstrap, "config_entries", return_value=[
            {"domain": "bluetooth", "entry_id": "bluetooth-entry", "disabled_by": "user"}]),
              patch.object(bootstrap, "core_dashboard_session") as session):
            command = session.return_value.__enter__.return_value
            command.return_value = {"require_restart": False}
            self.assertTrue(bootstrap.connect_bluetooth_integration(Path("/unused")))
        command.assert_called_once_with("config_entries/disable", entry_id="bluetooth-entry", disabled_by=None)

    def test_private_profile_is_bound_to_the_activated_hub(self):
        config = {"site_id": 3, "device_code": "REM-0022", "hub_identifier": "niu-test",
                  "api_base_url": "https://niusmart.com"}
        reply = {**config, "success": True, "settings": {
            "router_mqtt_password": "secret-test",
            "bms_devices": {"aa:bb:cc:dd:ee:ff": "Batterie B1"},
        }}
        with (tempfile.TemporaryDirectory() as directory,
              patch.multiple(activation, DATA_DIR=Path(directory), PENDING_FILE=Path(directory) / "pending",
                             RESET_FILE=Path(directory) / "reset"),
              patch.object(activation, "load_active_config", return_value=config),
              patch("hub_event_queue.post_json", return_value=reply)):
            activation.refresh_provisioning(config)
            self.assertEqual(activation.load_provisioning(config)["router_mqtt_password"], "secret-test")
            self.assertEqual(activation.load_provisioning(config)["bms_devices"],
                             {"AA:BB:CC:DD:EE:FF": "Batterie B1"})
            self.assertEqual(activation.load_provisioning({**config, "hub_identifier": "niu-other"}), {})
            self.assertEqual((Path(directory) / "hub_provisioning.json").stat().st_mode & 0o777, 0o600)
            with patch("hub_event_queue.post_json", return_value={**reply, "hub_identifier": "niu-other"}):
                with self.assertRaises(RuntimeError):
                    activation.refresh_provisioning(config)

    def test_existing_solar_hub_provisions_mqtt_and_bms_without_reinstalling_dashboard(self):
        config = {"hub_identifier": "niu-test", "site_id": 22, "device_code": "REM-0022",
                  "site_config": {"has_solar_panels": 1}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            options = root / "options.json"
            options.write_text('{"local_tablet": true}')
            for status in ("ready", "existing_configuration"):
                with (self.subTest(status=status),
                      patch.multiple(activation, DATA_DIR=root, PENDING_FILE=root / "pending.json",
                                     SHARED_FILE=root / "niusmart" / "hub_config.json", ADDON_OPTIONS=options,
                                     MQTT_BROKER_STATUS=status),
                      patch.object(activation, "STOP") as stop,
                      patch.object(activation, "load_active_config", return_value=config),
                      patch.object(activation, "validate_identity_for_sync", return_value=True),
                      patch.object(bootstrap, "connect_bluetooth_integration", return_value=True) as bluetooth,
                      patch.object(bootstrap, "connect_mqtt_integration", return_value=True) as connect,
                      patch.object(bootstrap, "install_inputs") as inputs,
                      patch.object(bootstrap, "install_dashboards") as dashboard,
                      patch.object(bootstrap, "install_bms") as bms):
                    stop.is_set.side_effect = [False, True]
                    activation.homeassistant_bootstrap_loop()
                    if status == "ready":
                        connect.assert_called_once_with(root)
                        inputs.assert_called_once_with(root, config["device_code"])
                    else:
                        connect.assert_not_called()
                        inputs.assert_not_called()
                    dashboard.assert_not_called()
                    bms.assert_called_once_with(root)
                    bluetooth.assert_called_once_with(root)

    def test_mqtt_flow_uses_local_supervisor_addon(self):
        with (tempfile.TemporaryDirectory() as directory, patch.object(bootstrap, "mqtt_service"),
              patch.object(bootstrap, "discovered_config_flow", return_value=None), patch.object(
            bootstrap, "core_api", side_effect=[
                {"type": "menu", "flow_id": "abc", "menu_options": ["addon", "broker"]},
                {"type": "create_entry"},
            ],
        ) as core_api):
            self.assertTrue(bootstrap.connect_mqtt_integration(Path(directory)))
            self.assertEqual(core_api.call_args_list, [
                call("config/config_entries/flow", b'{"handler":"mqtt"}'),
                call("config/config_entries/flow/abc", b'{"next_step_id":"addon"}'),
            ])

    def test_confirms_the_discovery_cards_without_starting_duplicate_flows(self):
        for domain, source, step, connect_integration in (
            ("bluetooth", "integration_discovery", "single_adapter", bootstrap.connect_bluetooth_integration),
            ("mqtt", "hassio", "hassio_confirm", bootstrap.connect_mqtt_integration),
        ):
            with (self.subTest(domain=domain), tempfile.TemporaryDirectory() as directory,
                  patch.object(bootstrap, "mqtt_service"),
                  patch.object(bootstrap, "core_dashboard_session") as session,
                  patch.object(bootstrap, "core_api") as api):
                discovery = session.return_value.__enter__.return_value
                discovery.return_value = [
                    {"handler": domain, "context": {"source": "other"}, "flow_id": "ignore"},
                    {"handler": domain, "context": {"source": source}, "flow_id": "known"},
                ]
                api.side_effect = [
                    {"type": "form", "step_id": step, "flow_id": "known"},
                    {"type": "create_entry"},
                ]
                root = Path(directory)
                self.assertTrue(connect_integration(root))
                discovery.assert_called_once_with("config_entries/flow/progress")
                self.assertEqual(api.call_args_list, [
                    call("config/config_entries/flow/known"),
                    call("config/config_entries/flow/known", b"{}"),
                ])
                registry = root / ".storage/core.config_entries"
                registry.parent.mkdir()
                registry.write_text(json.dumps({"data": {"entries": [{"domain": domain}]}}))
                self.assertTrue(connect_integration(root))
                self.assertEqual(api.call_count, 2)

    def test_bluetooth_waits_when_home_assistant_requires_adapter_selection(self):
        with (tempfile.TemporaryDirectory() as directory,
              patch.object(bootstrap, "discovered_config_flow", return_value=None),
              patch.object(bootstrap, "core_api", return_value={
                  "type": "form", "step_id": "multiple_adapters", "flow_id": "choose",
              }) as api):
            self.assertFalse(bootstrap.connect_bluetooth_integration(Path(directory)))
            api.assert_called_once_with("config/config_entries/flow", b'{"handler":"bluetooth"}')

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
