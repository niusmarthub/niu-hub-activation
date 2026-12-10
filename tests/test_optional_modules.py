import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "niusmart_activation"
sys.path.insert(0, str(SRC))
import hub_eco_diagnostic as eco
import hub_can_watchdog
import hub_homeassistant as ha
import hub_mqtt
from hub_solar import SolarBluetoothError, read_solar


class OptionalModuleTests(unittest.TestCase):
    def test_solar_scan_reports_distinct_discovery_failures(self):
        from bleak.exc import BleakError

        adapter = SimpleNamespace(name="MPPT-BT02", address="00:11:22:33:44:55")
        advert = SimpleNamespace(local_name="MPPT-BT02")
        with patch("bleak.BleakScanner.discover") as scan:
            scan.return_value = {}
            with self.assertRaisesRegex(SolarBluetoothError, "direct_not_found"):
                asyncio.run(read_solar(""))
            scan.return_value = {"first": (adapter, advert), "second": (adapter, advert)}
            with self.assertRaisesRegex(SolarBluetoothError, "direct_multiple"):
                asyncio.run(read_solar(""))
            scan.side_effect = BleakError("Bluetooth unavailable")
            with self.assertRaisesRegex(SolarBluetoothError, "direct_scan_failed"):
                asyncio.run(read_solar(""))
            scan.side_effect = FileNotFoundError("D-Bus socket")
            with self.assertRaisesRegex(SolarBluetoothError, "direct_dbus_missing"):
                asyncio.run(read_solar(""))

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ledger = {}

    def load(self, key):
        return self.ledger.get(key)

    def save(self, key, value):
        self.ledger[key] = value

    def test_can_diagnostics_reports_the_measured_bitrate_and_missing_port(self):
        with patch.object(hub_can_watchdog.subprocess, "run") as ip:
            ip.return_value.stdout = json.dumps([{
                "ifname": "can1", "flags": ["UP"], "linkinfo": {"info_data": {
                    "state": "ERROR-ACTIVE", "bittiming": {"bitrate": 250000},
                }},
            }])
            self.assertEqual(hub_can_watchdog.can_diagnostics(), {
                "can0": {"status": "missing"},
                "can1": {"status": "up", "bitrate": 250000, "bus_state": "ERROR-ACTIVE"},
            })
            self.assertEqual(ip.call_args.args[0], ["ip", "-j", "-d", "link", "show", "type", "can"])

    def test_existing_matching_sensor_has_automatic_backup(self):
        config = self.root / "custom_components" / "eco_worthy"
        config.mkdir(parents=True)
        sensor = config / "sensor.py"
        sensor.write_bytes(b"original\r\n")
        base = self.root / "approved.sha256"
        base.write_text(eco.hashlib.sha256(b"original\n").hexdigest())
        payload = SRC / "eco_worthy_sensor.py"
        self.assertEqual(eco.install_eco_diagnostics(self.root, payload=payload, base_hash=base), "installed")
        self.assertEqual((config / "sensor.py.niu-before-registers").read_bytes(), b"original\r\n")
        self.assertEqual(eco.install_eco_diagnostics(self.root, payload=payload, base_hash=base), "installed")
        sensor.write_text("modification locale")
        self.assertEqual(eco.install_eco_diagnostics(self.root, payload=payload, base_hash=base), "different_version")
        self.assertEqual(sensor.read_text(), "modification locale")

    def test_direct_bluetooth_reader_exposes_two_blocks_with_stable_numbers(self):
        from hub_solar import direct_diagnostic_rows

        rows = direct_diagnostic_rows(list(range(15)), list(range(15, 30)))
        self.assertEqual(len(rows), 30)
        self.assertEqual(rows[0]["decimale"], 0)
        self.assertEqual(rows[15]["adresse"], "0x0401")
        self.assertEqual(rows[29]["numero"], 30)

    def test_diagnostics_require_complete_blocks_and_keep_zeros(self):
        rows = [{"numero": i + 1, "adresse": f"0x{i if i < 15 else 0x0401 + i - 15:04X}",
                 "decimale": 0} for i in range(30)]
        state = {"entity_id": "sensor.eco_worthy_registres_modbus", "state": "30",
                 "attributes": {"registres": rows}}
        result = eco.diagnostic_rows([state])
        self.assertEqual(len(result), 30)
        self.assertEqual(result[15]["adresse"], "0x0401")
        self.assertEqual(result[3]["decimale"], 0)
        rows[6] = None
        self.assertEqual(eco.diagnostic_rows([state]), [])

    def test_solar_disable_retracts_owned_retained_config_and_can_reenable(self):
        measures = [0] * 15
        measures[1] = 267
        with patch.object(ha, "mqtt_service"), patch.object(ha, "publish_samples") as broker:
            run = lambda enabled: ha.publish_solar(self.root, "REM-0021", enabled, "solar",
                                                   self.load, self.save, measures=measures)
            prefix = "homeassistant/sensor/niusmart_rem-0021_eco_worthy_sensor_eco_worthy_"
            retired = prefix + "pv_energy_total_raw/config"
            battery = prefix + "battery_voltage/config"
            self.ledger["solar"] = {"hub_id": "REM-0021", "topics": [retired, battery],
                                    "legacy_cleared": True}
            run(True)
            topics = self.ledger["solar"]["topics"]
            self.assertEqual(len(topics), 8)
            self.assertIn(battery, topics)
            self.assertNotIn(retired, topics)
            self.assertIn((retired, "", True), broker.call_args.args[1])
            run(False)
            self.assertEqual(broker.call_args.args[1], [(topic, "", True) for topic in topics])
            self.assertEqual(self.ledger["solar"]["topics"], [])
            run(True)
            self.assertEqual(self.ledger["solar"]["topics"], topics)

    def test_climate_removes_one_zone_and_all_when_disabled(self):
        storage = self.root / ".storage"
        storage.mkdir()
        entity_ids = [f"sensor.niu_dometic_r{zone}_temperature" for zone in (1, 2)]
        (storage / "core.entity_registry").write_text(json.dumps({"data": {"entities": [
            {"entity_id": entity_id, "platform": "niu_can", "unique_id": entity_id.split(".")[1]}
            for entity_id in entity_ids
        ]}}))
        states = [{"entity_id": entity_id, "state": "21", "attributes": {"unit_of_measurement": "°C"}}
                  for entity_id in entity_ids]
        with patch.object(ha, "mqtt_service"), patch.object(ha, "publish_samples") as broker:
            run = lambda count, source=states: ha.publish_climate(
                self.root, "REM-0021", count, "climate", self.load, self.save, states=source)
            self.assertEqual(run(2), 2)
            first, second = self.ledger["climate"]["topics"]
            self.assertEqual(run(1, None), 1)
            self.assertEqual(broker.call_args.args[1], [(second, "", True)])
            broker.side_effect = RuntimeError("broker offline")
            with self.assertRaises(RuntimeError):
                run(0, None)
            self.assertEqual(self.ledger["climate"]["topics"], [first])
            broker.side_effect = None
            self.assertEqual(run(0, None), 0)
            self.assertEqual(broker.call_args.args[1], [(first, "", True)])
            self.assertEqual(run(2), 2)

    def test_broker_provisioning_uses_existing_service_first(self):
        with patch.object(hub_mqtt, "mqtt_service", return_value={"host": "broker"}), \
                patch("hub_netbird.supervisor") as supervisor:
            self.assertEqual(hub_mqtt.provision_mqtt(self.root), "ready")
            supervisor.assert_not_called()
        with patch.object(hub_mqtt, "mqtt_service", side_effect=RuntimeError), \
                patch("hub_netbird.supervisor", side_effect=[{"addons": []}, {}, {"state": "stopped"}, {}]) as supervisor:
            self.assertEqual(hub_mqtt.provision_mqtt(self.root), "starting")
            self.assertEqual([call.args[0] for call in supervisor.call_args_list], [
                "/addons", "/store/addons/core_mosquitto/install",
                "/addons/core_mosquitto/info", "/addons/core_mosquitto/start",
            ])

    def test_router_login_provisioning_updates_only_router_account_and_retries_restart(self):
        pending = self.root / "mqtt_restart_pending"
        other = {"username": "other", "password": "other-test"}
        router = {"username": "niusmart_mqtt", "password": "new-test"}
        path = "/addons/core_mosquitto"
        old_router = {**router, "password": "old-hashed-test", "password_pre_hashed": True}
        options = {"logins": [other, old_router], "require_certificate": False}
        saved = {"logins": [other, router], "require_certificate": False}
        with (patch.object(hub_mqtt, "mqtt_service", return_value={"host": "core-mosquitto"}),
              patch("hub_netbird.supervisor", side_effect=[
                  {"options": options}, {}, OSError("temporary restart failure"),
                  {"options": saved}, {}, {"options": saved},
              ]) as supervisor):
            with self.assertRaises(OSError):
                hub_mqtt.provision_mqtt(self.root, "new-test", pending)
            self.assertTrue(pending.is_file())
            self.assertEqual(hub_mqtt.provision_mqtt(self.root, "new-test", pending), "starting")
            self.assertFalse(pending.exists())
            self.assertEqual(hub_mqtt.provision_mqtt(self.root, "new-test", pending), "ready")
            updates = [entry for entry in supervisor.call_args_list if entry.args[0].endswith("/options")]
            self.assertEqual(len(updates), 1)
            self.assertEqual(updates[0].args, (path + "/options", {"options": {
                **options, "logins": [other, router],
            }}))

    def test_router_login_provisioning_creates_missing_account(self):
        pending = self.root / "mqtt_restart_pending"
        with patch("hub_netbird.supervisor", side_effect=[{"options": {"logins": []}}, {}, {}]) as supervisor:
            self.assertEqual(hub_mqtt.configure_router_login("new-test", pending), "starting")
            self.assertEqual(supervisor.call_args_list[1].args, ("/addons/core_mosquitto/options", {
                "options": {"logins": [{"username": "niusmart_mqtt", "password": "new-test"}]},
            }))
