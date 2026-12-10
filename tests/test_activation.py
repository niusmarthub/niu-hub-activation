"""Tests sans reseau ni modification Home Assistant, bibliotheque standard."""
import asyncio
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

SCRIPT = Path(__file__).resolve().parents[1] / 'niusmart_activation' / 'activation_server.py'
spec = importlib.util.spec_from_file_location('niu_activation_test', SCRIPT)
hub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hub)

HUB_ID = 'niu-' + 'a' * 32
OLD_KEY = 'TEST_OLD_' + 'x' * 40
NEW_KEY = 'TEST_NEW_' + 'y' * 40
SITE = {
    'id': 2, 'name': 'REM-0021', 'nickname': None, 'client_id': 5,
    'address': None, 'city': None, 'province': None, 'postal_code': None,
    'timezone': 'America/Toronto', 'toilet_count': 2, 'door_count': 1,
    'has_fresh_water': 0, 'has_waste_water': 1, 'has_water_control': 0,
    'has_exterior_lighting': 0, 'has_power_monitoring': 1,
    'has_solar_panels': 1, 'active': 1, 'climate_count': 1,
}
CONFIG = {
    'site_id': 2, 'device_code': 'REM-0021', 'api_key': OLD_KEY,
    'api_base_url': 'https://niusmart.com',
    'hub_identifier': HUB_ID, 'site_config': SITE,
}


class ActivationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.orig = {}
        for name in ('DATA_DIR', 'CONFIG_FILE', 'BACKUP_FILE', 'PENDING_FILE', 'ROTATION_FILE', 'IDENTIFIER_FILE', 'SHARED_FILE', 'SHARED_ARCHIVE', 'api'):
            self.orig[name] = getattr(hub, name)
        self.addCleanup(self.restore)
        self.report_hub_inventory = hub.report_hub_inventory
        self.inventory_report = self.enterContext(patch.object(hub, 'report_hub_inventory'))
        path = Path(self.tmp.name)
        hub.DATA_DIR = path
        hub.CONFIG_FILE = path / 'hub_config.json'
        hub.BACKUP_FILE = path / 'api_key_backup.json'
        hub.PENDING_FILE = path / 'activation_pending.json'
        hub.ROTATION_FILE = path / 'key_rotation_pending.json'
        hub.IDENTIFIER_FILE = path / 'hub_identifier'
        hub.SHARED_FILE = path / 'homeassistant' / 'niusmart' / 'hub_config.json'
        hub.SHARED_ARCHIVE = hub.SHARED_FILE.parent / 'archive' / 'hub_hub_config.json'
        hub.SHARED_FILE.parent.mkdir(parents=True)
        hub.IDENTIFIER_FILE.write_text(HUB_ID + '\n')

    def restore(self):
        for name, value in self.orig.items():
            setattr(hub, name, value)

    def put_config(self, obj=CONFIG):
        hub.SHARED_FILE.write_text(json.dumps({
            'hub': {key: obj[key] for key in ('site_id', 'device_code', 'hub_identifier')},
            'niusmart': {'api_key': obj['api_key'], 'server_url': obj['api_base_url']},
            **({'site_config': obj['site_config']} if 'site_config' in obj else {}),
        }))

    def get_config(self):
        return hub.load_active_config()

    def test_inventory_uses_its_own_endpoint_on_default_server(self):
        serial = 'NIUHUBABCDEFGH'
        with patch.object(hub, 'api') as api:
            self.report_hub_inventory(CONFIG, serial)
        api.assert_called_once_with({
            'site_id': CONFIG['site_id'],
            'hub_identifier': HUB_ID,
            'api_key': OLD_KEY,
            'hub_serial': serial,
            'addon_version': hub.ADDON_VERSION,
        }, 'https://niusmart.com/hub_inventory_api.php', timeout=5)

    def test_activation_requires_every_site_field(self):
        conf = dict(CONFIG)
        conf['site_config'] = dict(SITE)
        del conf['site_config']['climate_count']
        with self.assertRaises(ValueError):
            hub.validate_config(conf)
        with self.assertRaises(ValueError):
            hub.validate_config(dict(CONFIG, site_config=None))

    def test_dashboard_keeps_latest_successful_niusmart_sync(self):
        with patch.object(hub, "load_active_config", return_value=CONFIG), \
                patch.object(hub, "ensure_backup_after_authenticated_update"):
            self.assertIsNone(hub.dashboard_status()["last_niusmart_sync"])
            hub.api = lambda *_: {"success": True, "status": "ok", "changes": {}}
            hub.synchronize()
            saved = hub.dashboard_status()
            self.assertTrue(saved["last_niusmart_sync"].endswith("+00:00"))
            self.assertEqual(saved["site_timezone"], "America/Toronto")
            with patch.object(hub, "api", side_effect=OSError("offline")):
                with self.assertRaises(OSError):
                    hub.synchronize()
            self.assertEqual(hub.dashboard_status()["last_niusmart_sync"], saved["last_niusmart_sync"])

    def test_first_confirmed_activation_assigns_a_serial_that_outlives_activation(self):
        self.put_config()
        hub.write_json_atomic(hub.PENDING_FILE, {"activation_id": 3})
        with patch.object(hub, "request_discovery"):
            hub.api = lambda *_: {"status": "pending", "site_id": 2}
            with self.assertRaises(RuntimeError):
                hub.confirm_pending()
            self.assertIsNone(hub.dashboard_status()["hub_serial"])
            hub.api = lambda *_: {"status": "redeemed", "site_id": 2}
            self.assertTrue(hub.confirm_pending())

        serial = hub.dashboard_status()["hub_serial"]
        self.assertRegex(serial, r"^NIUHUB[A-Z]{8}$")
        with patch.object(hub, "api", return_value={"status": "ok", "changes": {}}) as update:
            hub.synchronize()
            self.assertNotIn("hub_serial", update.call_args.args[0])
        self.inventory_report.assert_called_once_with(CONFIG, serial)

        for path in (hub.SHARED_FILE, hub.BACKUP_FILE, hub.IDENTIFIER_FILE):
            path.unlink()
        status = hub.dashboard_status()
        self.assertFalse(status["activated"])
        self.assertEqual(status["hub_serial"], serial)

    def test_web_solar_posts_only_snapshot_using_hub_key(self):
        sample = {"sampled_at": 1760000000, "readings": {"pv_voltage": 26.3}}
        with patch.object(hub.urllib.request, "urlopen") as request:
            request.return_value.__enter__.return_value = io.StringIO('{"success":true,"site_id":2}')
            hub.send_solar_web_sample(CONFIG, sample)
            for reply in ('{"success":true}', '{"success":true,"site_id":1}', '{"success":true,"site_id":2.0}'):
                request.return_value.__enter__.return_value = io.StringIO(reply)
                with self.assertRaises(RuntimeError):
                    hub.send_solar_web_sample(CONFIG, sample)
        posted = request.call_args.args[0]
        self.assertEqual(posted.full_url, "https://niusmart.com/solar_data_api.php")
        self.assertEqual(posted.get_method(), "POST")
        self.assertEqual(posted.get_header("X-api-key"), OLD_KEY)
        self.assertNotIn("X-api-key", posted.headers)
        self.assertEqual(json.loads(posted.data), {**sample, 'site_id': 2})

    def test_confirmed_hub_reset_resumes_after_a_lost_server_response(self):
        self.put_config()
        hub.write_json_atomic(hub.BACKUP_FILE, hub.make_backup(CONFIG))
        hub.write_json_atomic(hub.DATA_DIR / 'hardware_serial.json', {'serial': 'NIUHUBABCDEFGH'})
        hub.write_json_atomic(hub.DATA_DIR / 'options.json', {'local_tablet': True})
        alias = 'hub-123456abcdef'
        receipt = 'b' * 64
        with (patch.multiple(hub, RESET_FILE=hub.DATA_DIR / 'hub_reset_pending.json',
                             RESET_COMPLETE_FILE=hub.DATA_DIR / 'hub_reset_complete.json',
                             NETBIRD_PENDING_FILE=hub.DATA_DIR / 'netbird_pending.json',
                             **{name: hub.DATA_DIR / name for name in (
                                 'TUYA_INVENTORY_FILE', 'TUYA_MANUAL_IP_FILE', 'TUYA_SWITCHES_FILE',
                                 'TUYA_MODULE_ORDER_FILE', 'TUYA_ACTIVE_ATTEMPT_FILE')}),
              patch.object(hub, 'RESET_RESTART') as restart,
              patch.object(hub, 'reset_api', side_effect=[
                  RuntimeError('Invalid code'),
                  {'status': 'authorized', 'request_id': 42, 'receipt': receipt, 'temporary_name': alias},
                  TimeoutError(),
                  {'status': 'completed'},
              ]) as api):
            with self.assertRaises(RuntimeError):
                hub.authorize_local_reset('AAAA-BBBB-CCCC-DDDD', '100.64.2.3')
            self.assertTrue(hub.SHARED_FILE.exists())
            self.assertFalse(hub.RESET_FILE.exists())
            hub.authorize_local_reset('AAAA-BBBB-CCCC-DDDD', '100.64.2.3')
            restart.set.assert_called_once()
            self.assertTrue(hub.SHARED_FILE.exists())
            self.assertNotIn('api_key', hub.load_json(hub.RESET_FILE))
            with self.assertRaises(TimeoutError):
                hub.complete_local_reset()
            self.assertFalse(hub.SHARED_FILE.exists())
            self.assertFalse(hub.BACKUP_FILE.exists())
            self.assertTrue(hub.RESET_FILE.exists())
            hub.complete_local_reset()
            self.assertFalse(hub.RESET_FILE.exists())
            self.assertEqual(api.call_args.kwargs, {'request_id': 42, 'receipt': receipt})
            self.assertEqual(hub.dashboard_status()['temporary_name'], alias)
            self.assertEqual(hub.hub_serial(), 'NIUHUBABCDEFGH')
            self.assertTrue((hub.DATA_DIR / 'options.json').is_file())

    def test_web_solar_sends_fresh_samples_at_eco_interval(self):
        self.put_config()
        identity = (CONFIG["site_id"], HUB_ID)
        start = 1760000000
        elapsed = [0, 30, hub.ECO_BATCH_INTERVAL]
        samples = [{"sampled_at": start + seconds, "readings": {"pv_voltage": 26 + index}}
                   for index, seconds in enumerate(elapsed)]

        def next_iteration():
            sample = next(iterations, None)
            hub.SOLAR_WEB_SAMPLE = (identity, sample) if sample is not None else None
            return sample is None

        iterations = iter(samples)
        with (patch.object(hub, "SOLAR_WEB_SAMPLE", None),
              patch.object(hub, "STOP") as stop,
              patch.object(hub.time, "time", side_effect=[start + seconds for seconds in elapsed]),
              patch.object(hub.time, "monotonic", side_effect=elapsed),
              patch.object(hub, "requested_sync_mode", return_value="eco"),
              patch.object(hub, "send_solar_web_sample") as send):
            stop.is_set.side_effect = next_iteration
            hub.solar_web_sync_loop()
        self.assertEqual([item.args[1] for item in send.call_args_list], [samples[0], samples[2]])

    def test_direct_solar_reads_every_minute_and_keeps_the_last_sample_timestamp(self):
        import hub_homeassistant
        import hub_solar

        self.put_config(dict(CONFIG, site_config=dict(CONFIG["site_config"], climate_count=0)))
        start = 1760000000
        measurements = [0] * 15
        load = [0] * 15
        wall_time = iter([start, start + 60, start + 180])
        monotonic_time = iter([0, 5, 59, 60, 65, 179, 180])
        bluetooth_loop = asyncio.new_event_loop()
        worker = threading.Thread(target=bluetooth_loop.run_forever, daemon=True)
        worker.start()
        self.addCleanup(bluetooth_loop.close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(bluetooth_loop.call_soon_threadsafe, bluetooth_loop.stop)
        read_loops = []

        async def read_pack(_address):
            read_loops.append(asyncio.get_running_loop())
            if len(read_loops) > 1:
                raise hub_solar.SolarBluetoothError("direct_not_found")
            return measurements, load

        with (patch.object(hub, "SOLAR_WEB_SAMPLE", None),
              patch.object(hub, "SOLAR_DIAGNOSTICS", {}),
              patch.object(hub, "SOLAR_STATUS", {}),
              patch.object(hub, "BLUETOOTH_STATUS", {"state": "detected"}),
              patch.object(hub, "STOP") as stop,
              patch.object(hub, "time") as clock,
              patch.object(hub_solar, "read_solar", side_effect=read_pack),
              patch.object(hub_homeassistant, "configure_inputs") as configure_inputs,
              patch.object(hub_homeassistant, "publish_solar") as publish):
            clock.time.side_effect = wall_time
            clock.monotonic.side_effect = monotonic_time
            stop.is_set.side_effect = [False] * 7 + [True]
            hub.homeassistant_features_loop(bluetooth_loop)
            self.assertEqual(configure_inputs.call_count, 7)
            self.assertEqual(read_loops, [bluetooth_loop] * 3)
            self.assertEqual(publish.call_count, 3)
            self.assertEqual(hub.SOLAR_WEB_SAMPLE[1]["sampled_at"], start)
            self.assertEqual(hub.SOLAR_DIAGNOSTICS["installation"], "direct_not_found")

    def test_update_cannot_change_key_or_server(self):
        self.put_config()
        for changes in ({'api_key': NEW_KEY}, {'api_base_url': 'https://other.example'}, {'secret': 's'}):
            with self.assertRaises(ValueError):
                hub.apply_site_changes(self.get_config(), changes)
            self.assertEqual(self.get_config()['api_key'], OLD_KEY)
            self.assertEqual(self.get_config()['api_base_url'], 'https://niusmart.com')

    def test_update_changes_only_site_options(self):
        self.put_config()
        config, changed = hub.apply_site_changes(self.get_config(), {'climate_count': 2, 'has_solar_panels': 0})
        self.assertTrue(changed)
        self.assertEqual(config['site_config']['climate_count'], 2)
        self.assertEqual(config['api_key'], OLD_KEY)
        self.assertEqual(config['hub_identifier'], HUB_ID)

    def test_legacy_site_config_missing_is_refilled_and_key_preserved(self):
        conf = dict(CONFIG)
        del conf['site_config']
        self.put_config(conf)
        self.assertTrue(hub.validate_identity_for_sync(conf))
        def fake_api(payload, url=None):
            self.assertEqual(payload['action'], 'update')
            self.assertEqual(payload['site_config'], {})
            return {'success': True, 'status': 'update', 'changes': dict(SITE), 'key_update_pending': False}
        hub.api = fake_api
        hub.synchronize()
        self.assertEqual(self.get_config()['site_config'], SITE)
        self.assertEqual(self.get_config()['api_key'], OLD_KEY)
        self.assertEqual(hub.load_json(hub.BACKUP_FILE)['api_key'], OLD_KEY)

    def test_backup_only_after_authenticated_update(self):
        self.put_config()
        self.assertFalse(hub.BACKUP_FILE.exists())
        hub.api = lambda payload, url=None: {'success': True, 'status': 'ok', 'changes': {}, 'key_update_pending': False}
        hub.synchronize()
        self.assertEqual(hub.load_json(hub.BACKUP_FILE)['api_key'], OLD_KEY)
        self.assertEqual(os.stat(hub.BACKUP_FILE).st_mode & 0o777, 0o600)

    def test_rotation_backup_waits_for_ack_and_recovers(self):
        self.put_config()
        hub.write_json_atomic(hub.BACKUP_FILE, hub.make_backup(CONFIG))
        stage = {'ack': False}
        def fake_api(payload, url=None):
            action = payload['action']
            if action == 'update':
                return {'success':True, 'status':'ok', 'changes':{}, 'key_update_pending':not stage['ack']}
            if action == 'check':
                return {'success':True, 'status':'pending', 'new_api_key':NEW_KEY}
            if action == 'commit':
                return {'success':True, 'status':'done'}
            if action == 'ack':
                if not stage['ack']:
                    raise RuntimeError('Coupure simulee avant ACK')
                return {'success':True, 'status':'done'}
            self.fail('Action inattendue: ' + action)
        hub.api = fake_api
        with self.assertRaises(RuntimeError):
            hub.synchronize()
        self.assertEqual(self.get_config()['api_key'], NEW_KEY)
        self.assertEqual(hub.load_json(hub.BACKUP_FILE)['api_key'], OLD_KEY)
        self.assertTrue(hub.ROTATION_FILE.exists())
        stage['ack'] = True
        hub.synchronize()
        self.assertEqual(hub.load_json(hub.BACKUP_FILE)['api_key'], NEW_KEY)
        self.assertFalse(hub.ROTATION_FILE.exists())

    def test_rotation_refuses_incomplete_site(self):
        conf = dict(CONFIG, site_config={'id': 2})
        self.put_config(conf)
        hub.write_json_atomic(hub.ROTATION_FILE, {
            'site_id':2,'hub_identifier':HUB_ID,'old_api_key':OLD_KEY,'new_api_key':NEW_KEY,
        })
        with self.assertRaises(ValueError):
            hub.resume_rotation(conf)
        self.assertEqual(self.get_config()['api_key'], OLD_KEY)

    def test_recovery_requires_full_matching_config(self):
        hub.write_json_atomic(hub.BACKUP_FILE, hub.make_backup(CONFIG))
        def fake_api(payload, url=None):
            self.assertEqual(payload['action'], 'recover')
            return {'success':True,'config':dict(CONFIG)}
        hub.api = fake_api
        self.assertTrue(hub.recover_if_needed())
        self.assertEqual(self.get_config(), CONFIG)

    def test_recovery_rejects_changed_key(self):
        hub.write_json_atomic(hub.BACKUP_FILE, hub.make_backup(CONFIG))
        hub.api = lambda payload, url=None: {'success':True,'config':dict(CONFIG, api_key=NEW_KEY)}
        with self.assertRaises(RuntimeError):
            hub.recover_if_needed()
        self.assertFalse(hub.SHARED_FILE.exists())

    def test_web_page_logo_and_activation_missing_fields(self):
        hub.IDENTIFIER_FILE.unlink()
        server = ThreadingHTTPServer(('127.0.0.1', 0), hub.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        root = 'http://127.0.0.1:' + str(server.server_port)
        with urllib.request.urlopen(root + '/') as response:
            page = response.read().decode('utf-8')
            self.assertIn('src="/logo.png"', page)
        with urllib.request.urlopen(root + '/logo.png') as response:
            self.assertEqual(response.headers.get_content_type(), 'image/png')
            self.assertTrue(response.read().startswith(b'\x89PNG'))
        with urllib.request.urlopen(root + '/icon.png') as response:
            self.assertEqual(response.headers.get_content_type(), 'image/png')
            self.assertTrue(response.read().startswith(b'\x89PNG'))
        hub.api = lambda payload, url=None: {
            'success':True,'activation_id':41,'site_id':2,
            'device_code':'REM-0021','api_key':OLD_KEY,
            # site_config absent -> refus AVANT ecriture
        }
        payload = json.dumps({'code':'ABCD-1234-ABCD-1234'}).encode('utf-8')
        req = urllib.request.Request(root + '/activate', data=payload,
            headers={'Content-Type':'application/json'}, method='POST')
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 500)
        self.assertFalse(hub.SHARED_FILE.exists())
        self.assertFalse(hub.BACKUP_FILE.exists())


if __name__ == '__main__':
    unittest.main()
