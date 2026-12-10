import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

import hub_automations as automations

COMMAND_ASSETS = automations.TEMPLATE.parent / "ha_commands"


def save_pending(path, data):
    path.touch()


class HubAutomationsTest(unittest.TestCase):
    def test_missing_shell_actions_are_installed_with_their_scripts(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(automations, "core_api") as api:
            root = Path(directory)
            configuration = root / "configuration.yaml"
            starting = "# Configuration locale\nautomation: !include automations.yaml\n"
            configuration.write_text(starting)
            api.return_value = []
            result = automations.provision_shell_commands(root, COMMAND_ASSETS)
            self.assertEqual(result, "redémarrage de Home Assistant requis")
            installed = configuration.read_text()
            self.assertTrue(installed.startswith(starting))
            commands = automations.mapping(yaml.compose(installed))["shell_command"]
            names = set(automations.mapping(commands))
            self.assertEqual(names, {"niusmart_poll_command", "niusmart_schedule_pull",
                                     "niusmart_schedule_due", "niusmart_schedule_ack"})
            for name in automations.COMMAND_FILES:
                self.assertEqual((root / "niusmart" / name).read_bytes(), (COMMAND_ASSETS / name).read_bytes())
            api.return_value = [{"domain": "shell_command", "services": dict.fromkeys(names, {})}]
            self.assertEqual(automations.provision_shell_commands(root, COMMAND_ASSETS), "prêt")
            self.assertEqual(configuration.read_text(), installed)

    def test_reload_additions_to_existing_shell_command_include(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(automations, "core_api") as api:
            root = Path(directory)
            configuration = root / "configuration.yaml"
            configuration.write_text("shell_command: !include shell.yaml\n")
            target = root / "shell.yaml"
            target.write_text("local: echo hi\nniusmart_poll_command: python3 /config/custom_poll.py\n")
            names = yaml.safe_load((COMMAND_ASSETS / "shell_commands.yaml").read_text())
            api.side_effect = [
                [{"domain": "shell_command", "services": {"local": {}, "reload": {}}}],
                None,
                [{"domain": "shell_command", "services": dict.fromkeys(names, {})}],
            ]
            self.assertEqual(automations.provision_shell_commands(root, COMMAND_ASSETS), "prêt")
            api.assert_any_call("services/shell_command/reload", b"{}")
            commands = yaml.safe_load(target.read_text())
            self.assertEqual(commands["local"], "echo hi")
            self.assertEqual(commands["niusmart_poll_command"], "python3 /config/custom_poll.py")
            self.assertTrue(names.keys() <= commands.keys())

    def test_merge_preserves_existing_automation_and_is_idempotent(self):
        defaults = yaml.safe_load(automations.TEMPLATE.read_text())
        custom = {"id": defaults[0]["id"], "alias": "Version locale", "initial_state": True}
        for existing in (yaml.safe_dump([custom]) + "...\n", yaml.safe_dump([custom], default_flow_style=True)):
            with self.subTest(existing=existing):
                provided, added, migrated = automations.merge_automations(existing, defaults)
                self.assertEqual((added, migrated), (4, 0))
                result = yaml.safe_load(provided)
                self.assertEqual(len(result), 5)
                self.assertIn(custom, result)
                self.assertTrue(all(item["initial_state"] is True for item in result))
                self.assertEqual(automations.merge_automations(provided, defaults), (provided, 0, 0))

    def test_migrates_unchanged_049_automations_without_enabling_custom_ones(self):
        defaults = yaml.safe_load(automations.TEMPLATE.read_text())
        previous = [dict(item, initial_state=False) for item in defaults]
        previous[-1]["description"] = "Adaptée sur le site"
        for flow_style in (False, True):
            with self.subTest(flow_style=flow_style):
                source = yaml.safe_dump(previous, default_flow_style=flow_style)
                result, added, migrated = automations.merge_automations(source, defaults)
                self.assertEqual((added, migrated), (0, 4))
                self.assertEqual(result, source.replace("initial_state: false", "initial_state: true", 4))
                self.assertEqual(yaml.safe_load(result)[-1], previous[-1])
                self.assertEqual(automations.merge_automations(result, defaults), (result, 0, 0))

    def test_provision_reloads_after_migrating_without_new_automations(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(automations, "core_api") as reload:
            root = Path(directory)
            (root / "configuration.yaml").write_text("automation: !include automations.yaml\n")
            target = root / "automations.yaml"
            defaults = yaml.safe_load(automations.TEMPLATE.read_text())
            target.write_text(yaml.safe_dump([dict(item, initial_state=False) for item in defaults]))
            pending = root / "reload.json"
            self.assertEqual(automations.provision_automations(root, pending, save_pending, legacy_dometic=True),
                             "0 ajoutée(s), 5 corrigée(s)")
            self.assertTrue(all(item["initial_state"] for item in yaml.safe_load(target.read_text())))
            self.assertFalse(pending.exists())
            reload.assert_called_once_with("services/automation/reload", b"{}")

    def test_provision_rejects_a_split_niusmart_id_and_alias(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(automations, "core_api") as reload:
            root = Path(directory)
            (root / "configuration.yaml").write_text("automation: !include automations.yaml\n")
            target = root / "automations.yaml"
            default = yaml.safe_load(automations.TEMPLATE.read_text())[0]
            source = yaml.safe_dump([dict(default, alias="Version locale"), dict(default, id="copie")])
            target.write_text(source)
            pending = root / "reload.json"
            with self.assertRaisesRegex(ValueError, "Conflit d’identifiant ou de nom"):
                automations.provision_automations(root, pending, save_pending, legacy_dometic=True)
            self.assertEqual(target.read_text(), source)
            self.assertFalse(pending.exists())
            reload.assert_not_called()

    def test_missing_dometic_action_retires_only_the_bundled_publisher(self):
        defaults = yaml.safe_load(automations.TEMPLATE.read_text())
        legacy = next(item.copy() for item in defaults if item["id"] == automations.DOMETIC_AUTOMATION_ID)
        legacy.pop("initial_state")
        customized = dict(legacy, description="Adaptée sur le site")
        for flow_style in (False, True):
            for installed, expected in (([], []), ([legacy], []), ([customized], [customized])):
                with (self.subTest(flow_style=flow_style, installed=bool(installed), preserved=bool(expected)),
                      tempfile.TemporaryDirectory() as directory, patch.object(automations, "core_api") as reload):
                    root = Path(directory)
                    (root / "configuration.yaml").write_text("automation: !include automations.yaml\n")
                    target = root / "automations.yaml"
                    local = {"id": "site-only", "alias": "Locale"}
                    target.write_text("# Réglages locaux\n" + yaml.safe_dump(
                        [local, *installed], default_flow_style=flow_style))
                    pending = root / "reload.json"
                    automations.provision_automations(root, pending, save_pending, legacy_dometic=False)
                    result = target.read_text()
                    self.assertTrue(result.startswith("# Réglages locaux\n"))
                    entries = yaml.safe_load(result)
                    self.assertEqual(len(entries), 5 + len(expected))
                    self.assertIn(local, entries)
                    self.assertEqual([item for item in entries if item["id"] == legacy["id"]], expected)
                    self.assertEqual(automations.provision_automations(
                        root, pending, save_pending, legacy_dometic=False), "déjà présentes")
                    reload.assert_called_once_with("services/automation/reload", b"{}")

    def test_provision_retries_reload_without_rewriting_automations(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(automations, "core_api") as reload:
            root = Path(directory)
            (root / "configuration.yaml").write_text("automation: !include automations.yaml\n")
            target = root / "automations.yaml"
            target.write_text("[]\n")
            pending = root / "reload.json"
            reload.side_effect = [TimeoutError, []]
            with self.assertRaises(TimeoutError):
                automations.provision_automations(root, pending, save_pending, legacy_dometic=True)
            installed = target.read_text()
            self.assertEqual(len(yaml.safe_load(installed)), 5)
            self.assertTrue(pending.exists())
            self.assertEqual(automations.provision_automations(root, pending, save_pending, legacy_dometic=True), "déjà présentes")
            self.assertEqual(target.read_text(), installed)
            self.assertFalse(pending.exists())
            self.assertEqual(reload.call_count, 2)

    def test_custom_layout_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(automations, "core_api") as reload:
            root = Path(directory)
            (root / "configuration.yaml").write_text("automation: !include_dir_merge_list my_automations\n")
            self.assertEqual(automations.provision_automations(root, root / "reload.json", save_pending, legacy_dometic=True),
                             "configuration personnalisée")
            self.assertFalse((root / "automations.yaml").exists())
            reload.assert_not_called()
