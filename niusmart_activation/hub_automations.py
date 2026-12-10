"""Install the default NiuSmart automations in the Home Assistant UI file."""

import json
import os
import stat
import tempfile
from pathlib import Path
from textwrap import indent

import yaml

from hub_homeassistant import core_api

TEMPLATE = Path(__file__).with_name("hub_automations.yaml")
COMMANDS_SOURCE = Path("/usr/local/share/niu_ha_commands")
COMMAND_FILES = ("niu_poll_command.py", "niu_schedule_agent.py")
DOMETIC_AUTOMATION_ID = "1790738523516"
YAML_SEQUENCE = "tag:yaml.org,2002:seq"


class AutomationConflictError(ValueError):
    """Multiple installed entries claim a bundled automation."""


def mapping(node):
    if isinstance(node, yaml.MappingNode):
        return {key.value: value for key, value in node.value if isinstance(key, yaml.ScalarNode)}
    return {}


def merge_automations(source, defaults):
    current = yaml.compose(source)
    if current is not None and (not isinstance(current, yaml.SequenceNode) or current.tag != YAML_SEQUENCE):
        raise ValueError("automations.yaml doit contenir une liste YAML")
    existing = [mapping(item) for item in current.value] if current is not None else []
    identities = [
        (getattr(item.get("id"), "value", None), getattr(item.get("alias"), "value", None))
        for item in existing
    ]
    missing = []
    claimed = set()
    for default in defaults:
        matches = [index for index, (identifier, alias) in enumerate(identities)
                   if identifier == default["id"] or alias == default["alias"]]
        if len(matches) > 1 or any(index in claimed for index in matches):
            raise AutomationConflictError(f"Conflit d’identifiant ou de nom pour {default['alias']}")
        if matches:
            claimed.update(matches)
        else:
            missing.append(default)

    legacy_defaults = {item["id"]: dict(item, initial_state=False) for item in defaults}
    replacements = set()
    for node, item in zip(current.value if current is not None else (), existing):
        identifier = item.get("id")
        state = item.get("initial_state")
        if not isinstance(identifier, yaml.ScalarNode) or not isinstance(state, yaml.ScalarNode):
            continue
        legacy = legacy_defaults.get(identifier.value)
        if legacy is None or state.value.lower() != "false":
            continue
        start, end = state.start_mark.index, state.end_mark.index
        if source[start:end].lower() != "false":
            continue
        try:
            unchanged = yaml.safe_load(yaml.serialize(node)) == legacy
        except yaml.YAMLError:
            continue
        if unchanged:
            replacements.add((start, end))

    # Keep the formatting and comments from the installed file.
    updated = source
    for start, end in sorted(replacements, reverse=True):
        updated = updated[:start] + "true" + updated[end:]
    if not missing:
        yaml.compose(updated)
        return updated, 0, len(replacements)

    newline = "\r\n" if "\r\n" in updated else "\n"
    if existing and current.flow_style:
        # Keep the existing entries and any flow comments, including a trailing comma.
        position = current.start_mark.index + 1
        items = ", ".join(json.dumps(item, ensure_ascii=False) for item in missing)
        updated = updated[:position] + items + ", " + updated[position:]
    else:
        if current is not None and current.flow_style:
            updated = updated[:current.start_mark.index] + updated[current.end_mark.index:]
        width = current.start_mark.column if existing else 0
        block = indent(yaml.safe_dump(missing, allow_unicode=True, sort_keys=False), " " * width)
        position = len(updated)
        for token in yaml.scan(updated):
            if isinstance(token, yaml.DocumentEndToken):
                position = token.start_mark.index
                break
        before, after = updated[:position], updated[position:]
        prefix = newline if before and not before.endswith("\n") else ""
        updated = before + prefix + block.replace("\n", newline) + after
    yaml.compose(updated)
    return updated, len(missing), len(replacements)


def remove_bundled_dometic(source, default):
    """Remove only the unmodified legacy publisher when its REST action is absent."""
    sequence = yaml.compose(source)
    if not isinstance(sequence, yaml.SequenceNode) or sequence.tag != YAML_SEQUENCE:
        return source, False
    matches = [item for item in sequence.value
               if getattr(mapping(item).get("id"), "value", None) == default["id"]]
    if len(matches) != 1:
        return source, False
    node = matches[0]
    try:
        installed = yaml.safe_load(yaml.serialize(node))
    except yaml.YAMLError:
        return source, False
    if not isinstance(installed, dict):
        return source, False
    installed.setdefault("initial_state", default["initial_state"])
    if installed not in (default, dict(default, initial_state=False)):
        return source, False

    start = node.start_mark.index
    end = node.end_mark.index
    if sequence.flow_style:
        commas = [token.start_mark.index for token in yaml.scan(source)
                  if isinstance(token, yaml.FlowEntryToken)]
        index = sequence.value.index(node)
        right = (sequence.value[index + 1].start_mark.index
                 if index + 1 < len(sequence.value) else sequence.end_mark.index)
        separator = next((position for position in commas if end <= position < right), None)
        if separator is None and index:
            left = sequence.value[index - 1].end_mark.index
            separator = next(position for position in commas if left <= position < start)
        if separator is not None:
            if separator < start:
                return source[:separator] + source[separator + 1:start] + source[end:], True
            return source[:start] + source[end:separator] + source[separator + 1:], True
    else:
        entries = [token.start_mark.index for token in yaml.scan(source)
                   if isinstance(token, yaml.BlockEntryToken)]
        start = max(position for position in entries if position < start)
        end = node.value[-1][1].end_mark.index
    return source[:start] + source[end:], True


def append_yaml(source, block):
    position = len(source)
    for token in yaml.scan(source):
        if isinstance(token, yaml.DocumentEndToken):
            position = token.start_mark.index
            break
    prefix = "\n" if position and not source[:position].endswith("\n") else ""
    newline = "\r\n" if "\r\n" in source else "\n"
    return source[:position] + (prefix + block).replace("\n", newline) + source[position:]


def add_shell_commands(source, node, commands):
    missing = {name: command for name, command in commands.items() if name not in mapping(node)}
    if not missing:
        return source
    if not isinstance(node, yaml.MappingNode):
        raise ValueError("Configuration shell_command personnalisée")
    if node.flow_style:
        position = node.start_mark.index + 1
        additions = ", ".join(f"{key}: {json.dumps(value)}" for key, value in missing.items())
        return source[:position] + additions + (", " if node.value else "") + source[position:]
    key = node.value[0][0]
    position = source.rfind("\n", 0, key.start_mark.index) + 1
    newline = "\r\n" if "\r\n" in source else "\n"
    block = indent(yaml.safe_dump(missing), " " * key.start_mark.column).replace("\n", newline)
    return source[:position] + block + source[position:]


def write_yaml_update(path, original, updated):
    details = path.stat()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        candidate = Path(temporary.name)
        try:
            os.fchown(temporary.fileno(), details.st_uid, details.st_gid)
            os.fchmod(temporary.fileno(), stat.S_IMODE(details.st_mode))
            temporary.write(updated.encode("utf-8"))
            temporary.flush()
            os.fsync(temporary.fileno())
            if path.is_symlink() or path.read_bytes() != original:
                raise RuntimeError("La configuration Home Assistant a changé durant l’installation")
            candidate.replace(path)
        finally:
            candidate.unlink(missing_ok=True)


def provision_shell_commands(root, assets=COMMANDS_SOURCE):
    configuration = root / "configuration.yaml"
    original = configuration.read_bytes()
    source = original.decode("utf-8")
    node = mapping(yaml.compose(source)).get("shell_command")
    defaults = yaml.safe_load((assets / "shell_commands.yaml").read_text(encoding="utf-8"))
    services = {entry["domain"]: entry["services"] for entry in core_api("services")}
    available = services.get("shell_command", {})
    if defaults.keys() <= available.keys():
        return "prêt"

    commands = {name: value for name, value in defaults.items() if name not in available}
    target = configuration
    if isinstance(node, yaml.ScalarNode) and node.tag == "!include":
        target = root / node.value
        if target.is_symlink() or not target.resolve().is_relative_to(root.resolve()):
            return "configuration personnalisée"
        original = target.read_bytes()
        source = original.decode("utf-8")
        node = yaml.compose(source)
        updated = add_shell_commands(source, node, commands) if node else append_yaml(source, yaml.safe_dump(commands))
    elif node is None:
        updated = append_yaml(source, yaml.safe_dump({"shell_command": commands}))
    elif isinstance(node, yaml.MappingNode):
        updated = add_shell_commands(source, node, commands)
    else:
        return "configuration personnalisée"

    directory = root / "niusmart"
    if target.is_symlink() or directory.is_symlink():
        return "configuration personnalisée"
    directory.mkdir(exist_ok=True)
    for name in COMMAND_FILES:
        path = directory / name
        if not path.exists():
            # These names are owned by Niu Hub Activation; existing files are preserved.
            with tempfile.NamedTemporaryFile(dir=directory) as candidate:
                candidate.write((assets / name).read_bytes())
                candidate.flush()
                os.fchmod(candidate.fileno(), 0o644)
                try:
                    os.link(candidate.name, path)
                except FileExistsError:
                    pass

    if updated != source:
        yaml.compose(updated)
        write_yaml_update(target, original, updated)
    if "reload" not in available:
        return "redémarrage de Home Assistant requis"
    core_api("services/shell_command/reload", b"{}")
    available = next((entry["services"] for entry in core_api("services")
                      if entry["domain"] == "shell_command"), {})
    return "prêt" if defaults.keys() <= available.keys() else "services en attente"


def provision_automations(root, pending, write_pending, *, legacy_dometic):
    configuration = root / "configuration.yaml"
    if not configuration.is_file():
        raise FileNotFoundError("configuration.yaml")
    config = mapping(yaml.compose(configuration.read_text(encoding="utf-8")))
    include = config.get("automation")
    if not isinstance(include, yaml.ScalarNode) or include.tag != "!include" or include.value != "automations.yaml":
        return "configuration personnalisée"

    path = root / include.value
    if path.is_symlink():
        return "fichier d’automatisations lié"

    original = path.read_bytes() if path.exists() else None
    source = original.decode("utf-8") if original is not None else ""
    defaults = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    candidate_source = source
    removed = False
    if not legacy_dometic:
        dometic = next(item for item in defaults if item["id"] == DOMETIC_AUTOMATION_ID)
        candidate_source, removed = remove_bundled_dometic(source, dometic)
        defaults.remove(dometic)
    updated, added, migrated = merge_automations(candidate_source, defaults)
    if updated != source:
        permissions = path.stat() if original is not None else configuration.stat()
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as temporary:
            candidate = Path(temporary.name)
            try:
                os.fchown(temporary.fileno(), permissions.st_uid, permissions.st_gid)
                os.fchmod(temporary.fileno(), stat.S_IMODE(permissions.st_mode))
                temporary.write(updated.encode("utf-8"))
                temporary.flush()
                os.fsync(temporary.fileno())
                if path.is_symlink() or (path.read_bytes() if path.exists() else None) != original:
                    raise RuntimeError("automations.yaml a changé durant l’installation")
                write_pending(pending, {"pending": True})
                candidate.replace(path)
            finally:
                candidate.unlink(missing_ok=True)
    if pending.is_file():
        core_api("services/automation/reload", b"{}")
        pending.unlink(missing_ok=True)
    if removed:
        return f"{added} ajoutée(s), {migrated} corrigée(s), ancienne synchronisation Dometic retirée"
    if added or migrated:
        return f"{added} ajoutée(s), {migrated} corrigée(s)"
    return "déjà présentes"
