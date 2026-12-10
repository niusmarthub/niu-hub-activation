import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

from hub_bms import battery_readings
from hub_event_queue import EventQueue
import hub_modules
import hub_state_sync
from test_activation import CONFIG, HUB_ID, SITE, hub


class BatteryReadingTests(unittest.TestCase):
    def test_bms_sync_defaults_to_on_and_solar_overrides_manual_off(self):
        solar = {'site_config': {'has_solar_panels': 1}}
        self.assertTrue(hub.bms_sync_enabled(solar, {'bms_sync': False}))
        self.assertTrue(hub.bms_sync_enabled({}, {'bms_sync': True}))
        self.assertTrue(hub.bms_sync_enabled({}, {}))
        self.assertFalse(hub.bms_sync_enabled({'site_config': {'has_solar_panels': 0}}, {'bms_sync': False}))

    def test_cell_values_and_mode_remain_bound_to_each_battery(self):
        devices = ('a' * 32, 'b' * 32, 'c' * 32, 'd' * 32)
        rows = []
        for number, (device, current) in enumerate(zip(devices, ('-2.88', '3.1', '0.05', 'unavailable')), 1):
            suffix = '' if number == 1 else f'_{number}'
            for sensor, state in (('batterie', '53'), ('courant', current), ('delta_cell_voltage', '0.001')):
                rows.append({
                    'device_id': device, 'entity_id': f'sensor.dp04s007l4s100a_{sensor}{suffix}',
                    'state': state, 'cells': [3.274, 3.275, None, 3.273] if sensor == 'delta_cell_voltage' else None,
                })

        measurements = {entity: (value, label) for entity, value, label in battery_readings(rows)}
        for number, (device, mode) in enumerate(zip(devices, ('discharging', 'charging', 'standby', 'unavailable')), 1):
            prefix = f'sensor.niu_bms_{device}_'
            self.assertEqual(measurements[prefix + 'mode'][0], mode)
            self.assertEqual(measurements[prefix + 'cell_2'], ('3.275', f'Batterie BMS {number} · Cellule 2 (V)'))
            self.assertEqual(measurements[prefix + 'cell_3'][0], 'unavailable')

    def test_bms_uses_device_identity_for_default_and_renamed_entities(self):
        rows = []
        for slot, entity, charge in (
            (1, 'sensor.dp04s007l4s100a_battery_2', '85'),
            (2, 'sensor.rem_0022_baterie_02_battery', '86'),
            (3, 'sensor.dp04s007l4s100a_battery', '82'),
            (4, 'sensor.rem_0022_baterie_04_battery', '83'),
        ):
            rows.append(dict(device_id=str(slot) * 32, device_name=f'REM-0022-BATTERIE-{slot:02d}',
                             entity_id=entity, state=charge))
        rows.append(dict(rows[1], entity_id='sensor.rem_0022_baterie_02_delta_cell_voltage',
                         state='0.001', cells=[3.324, 3.325]))
        measurements = {entity: (value, label) for entity, value, label in battery_readings(rows)}
        for slot, charge in enumerate(('85.0', '86.0', '82.0', '83.0'), 1):
            self.assertEqual(measurements[f'sensor.niu_bms_{str(slot) * 32}_charge_pct'],
                             (charge, f'REM-0022-BATTERIE-{slot:02d} · Charge (%)'))
        self.assertEqual(measurements[f'sensor.niu_bms_{"2" * 32}_cell_2'][0], '3.325')


class BatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'events.sqlite3'
        self.queue = EventQueue(self.path)
        self.key = 'binary_sensor.n4dih32_di01'
        self.other = {**CONFIG, 'site_id': 37, 'device_code': 'REM-0037'}

    def append(self, index, config=CONFIG):
        return self.queue.append(config, self.key, 'n4dih32', ['on', 'off'][index % 2],
                                 1760000000 + index)

    def test_700_events_survive_restart_disconnect_and_partial_ack(self):
        expected = [self.append(i) for i in range(700)]
        self.append(0, self.other)
        queue = EventQueue(self.path)
        self.assertEqual(queue.status(CONFIG)['pending_events'], 700)
        self.assertEqual(queue.status(CONFIG)['oldest_event_at'], 1760000000)
        self.assertEqual(len(queue.pending(self.other)), 1)
        origin = CONFIG['api_base_url']
        reply = {'success': True, 'site_id': 2, 'device_code': 'REM-0021'}
        with patch('hub_event_queue.post_json', side_effect=urllib.error.URLError('offline')):
            with self.assertRaises(urllib.error.URLError):
                queue.flush_once(CONFIG, origin)
        with patch('hub_event_queue.post_json', return_value={**reply, 'accepted': expected[:499]}):
            with self.assertRaises(RuntimeError):
                queue.flush_once(CONFIG, origin)
        self.assertEqual(queue.status(CONFIG)['pending_events'], 700)
        for part in (expected[:500], expected[500:]):
            with patch('hub_event_queue.post_json', return_value={**reply, 'accepted': part}):
                self.assertEqual(queue.flush_once({**CONFIG, 'api_key': 'rotated'}, origin), len(part))
        self.assertIsNotNone(queue.status(CONFIG)['last_success'])
        self.assertEqual(queue.status(CONFIG)['pending_events'], 0)
        self.assertEqual(queue.status(self.other)['pending_events'], 1)

    def test_disk_pressure_does_not_remove_pending_and_reports_order(self):
        self.append(0)
        with patch('hub_event_queue.MIN_FREE_BYTES', 10**20):
            self.assertIsNone(self.append(1))
            status = self.queue.status(CONFIG)
            self.assertEqual((status['disk_status'], status['pending_events'], status['rejected_events']),
                             ('blocked', 1, 1))
        self.assertIsNotNone(self.append(1))
        seen = []

        def acknowledge(_base, _config, _endpoint, payload):
            seen.extend(row['active'] for row in payload['disk_transitions'])
            return {'success': True, 'site_id': 2, 'device_code': 'REM-0021',
                    'accepted': [row['id'] for row in payload['disk_transitions']]}

        with patch('hub_event_queue.post_json', side_effect=acknowledge):
            self.queue.report(CONFIG, CONFIG['api_base_url'], 'eco')
            self.queue.report(CONFIG, CONFIG['api_base_url'], 'normal')
        self.assertEqual(seen, [True, False])

    def test_bms_summary_can_publish_a_fresh_reading_with_an_unchanged_value(self):
        entity = 'sensor.niu_bms_' + 'a' * 32 + '_voltage'
        time_at = 1760000000
        self.assertIsNotNone(self.queue.append(CONFIG, entity, 'bms_ble', '13.24', time_at))
        self.assertIsNone(self.queue.append(CONFIG, entity, 'bms_ble', '13.24', time_at + 60))
        self.assertIsNotNone(self.queue.append(CONFIG, entity, 'bms_ble', '13.24', time_at + 300, refresh=True))
        self.assertEqual([event['event_at'] for event in self.queue.pending(CONFIG)], [time_at, time_at + 300])

    def test_mqtt_rename_is_sent_even_when_the_value_is_unchanged(self):
        entity = 'sensor.rem_0021_meter_energie_directe_totale'
        row = {'entity_id': entity, 'source': 'mqtt', 'state': '1.31',
               'updated': '2026-12-10T16:00:00Z', 'friendly_name': 'REM-0021-METER Énergie directe totale'}
        new_name = 'REM-0022-METER Énergie directe totale'
        event = {'event_type': 'state_changed', 'data': {'entity_id': entity, 'new_state': {
            'state': '1.31', 'last_updated': '2026-12-10T16:01:00Z',
            'attributes': {'friendly_name': new_name}}}}
        stream = io.BytesIO(b'data: ' + json.dumps(event).encode() + b'\n')
        with (patch.dict('os.environ', {'SUPERVISOR_TOKEN': 'test'}),
              patch.object(hub_state_sync, 'urlopen', return_value=stream),
              patch.object(hub_state_sync, 'read_inventory', return_value={entity: row})):
            with self.assertRaises(ConnectionError):
                hub_state_sync.sync_states(CONFIG, self.queue, lambda: True, Mock(is_set=lambda: False))
        self.assertEqual([(item['entity_id'], item['friendly_name']) for item in self.queue.pending(CONFIG)], [
            (entity, 'REM-0021-METER Énergie directe totale'), (entity, new_name)])

    def test_control_mode_is_scoped_to_hub(self):
        with patch.object(hub, 'ECO_CONTROL', (self.queue.identity(CONFIG), 'eco')):
            self.assertEqual(hub.requested_sync_mode(CONFIG), 'eco')
            self.assertEqual(hub.requested_sync_mode(self.other), 'normal')

    def test_activation_and_update_accept_site_other_than_pilot(self):
        with tempfile.TemporaryDirectory() as temp:
            shared = Path(temp) / 'homeassistant' / 'hub_config.json'
            with patch.object(hub, 'SHARED_FILE', shared):
                config = {**self.other, 'site_config': {**SITE, 'id': 37}}
                hub.save_active_config(config, activation=True)
                self.assertEqual(hub.load_active_config(), config)
                self.assertTrue(hub.validate_identity_for_sync(config))
                self.assertFalse(hub.validate_identity_for_sync({**config, 'site_id': 2}))
                self.assertEqual(hub.validate_backup(hub.make_backup(config))['hub_identifier'], HUB_ID)


class ModuleFallbackTests(unittest.TestCase):
    def test_local_then_cloud_then_last_value(self):
        feed = {'modules': [{'tuya_device_id': 'sensor', 'datapoints': []}]}
        endpoints = {'sensor': {'discovered': True, 'ip': '192.0.2.1', 'version': '3.3'}}
        cache = {}
        cloud_calls = []

        def cloud():
            cloud_calls.append(True)
            return {'sensor': {'1': 22}}, {}

        def snapshot(fallback=None):
            return hub_modules.snapshot_modules(feed, endpoints, self.fail, cloud_reader=fallback,
                                                last_values=cache)[0]

        with patch.object(hub_modules, 'read_datapoints', return_value={'1': 21}):
            self.assertEqual(snapshot(cloud)['source'], 'local')
            self.assertEqual(cloud_calls, [])
        with patch.object(hub_modules, 'read_datapoints', return_value=None):
            self.assertEqual(snapshot(cloud)['source'], 'tuya_cloud')
            cached = snapshot()
            self.assertEqual(cached['source'], 'cache')
            self.assertFalse(cached['read'])


class CloudSondeTests(unittest.TestCase):
    def test_existing_portal_session_supplies_matching_read_only_values(self):
        from hub_tuya_cloud import read_cloud_sources

        feed = {'modules': [{'tuya_device_id': 'sonde-1', 'datapoints': [
            {'dp_id': 1, 'status_code': 'va_temperature'}, {'dp_id': 2, 'status_code': 'switch_1'},
        ]}]}
        reply = {'success': True, 'site_id': CONFIG['site_id'], 'device_code': CONFIG['device_code'],
                 'states': {'sonde-1': {'va_temperature': 192, 'switch_1': True},
                            'other-site': {'va_temperature': 999}}}
        with (patch('hub_tuya_cloud.post_json', return_value=reply) as request,
              patch('hub_tuya_cloud.read_cloud_states') as homeassistant):
            report = Mock()
            self.assertEqual(read_cloud_sources(CONFIG, feed, self.fail, on_portal_result=report),
                             ({'sonde-1': {'1': 192}}, {}))
            report.assert_called_once_with(1)
            request.assert_called_once_with(CONFIG['api_base_url'], CONFIG, 'hub_tuya_cloud_api.php', {}, timeout=22)
            homeassistant.assert_not_called()

    def test_cloud_fallback_uses_the_supervisor_websocket_proxy(self):
        from hub_tuya_cloud import _ws_request

        with (patch.dict('os.environ', {'SUPERVISOR_TOKEN': 'test-token'}),
              patch('hub_tuya_cloud.websocket.create_connection') as connect):
            socket = connect.return_value
            socket.recv.side_effect = [
                '{"type":"auth_required"}',
                '{"type":"auth_ok"}',
                '{"id":1,"success":true,"result":[]}',
            ]
            self.assertEqual(_ws_request(['get_states']), [[]])
            connect.assert_called_once_with('ws://supervisor/core/websocket', timeout=10, http_proxy_host=None)
            socket.close.assert_called_once_with()

    def test_reports_unchanged_temperature_and_keeps_old_data_as_cache_after_restart(self):
        from datetime import datetime, timedelta, timezone
        from hub_tuya_cloud import read_cloud_states

        now = datetime.now(timezone.utc)
        entity_id = 'sensor.rem_0021_tank_temp_temperature'
        device_id = 'tuya-th06'
        module = {'tuya_device_id': device_id, 'datapoints': [
            {'dp_id': 1, 'status_code': 'va_temperature', 'scale': 1},
        ]}
        feed = {'modules': [module]}
        endpoints = {device_id: {'discovered': False, 'ip': None, 'version': None}}
        devices = [{'id': 'ha-device', 'identifiers': [['tuya', device_id]]}]
        entities = [{'entity_id': entity_id, 'platform': 'tuya', 'device_id': 'ha-device',
                     'unique_id': 'tuya-th06-temperature'}]
        hour = (now - timedelta(hours=6)).isoformat()
        state = {'entity_id': entity_id, 'state': '19.2', 'last_updated': hour}
        with patch('hub_tuya_cloud._ws_request', return_value=(devices, entities, [state])):
            snapshots = hub_modules.snapshot_modules(
                feed, endpoints, self.fail, cloud_reader=lambda: read_cloud_states(feed),
            )
            self.assertEqual(snapshots[0]['source'], 'cache')
            self.assertFalse(snapshots[0]['read'])
            self.assertEqual(snapshots[0]['datapoints'][0]['raw'], 192)
            state['last_reported'] = now.isoformat()
            self.assertEqual(read_cloud_states(feed), ({device_id: {'1': 192}}, {}))
            state['last_reported'] = (now - timedelta(days=2)).isoformat()
            self.assertEqual(read_cloud_states(feed), ({}, {}))
