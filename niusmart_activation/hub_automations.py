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
YAML_SEQUENCE = "tag:yaml.org,2002:seq"


def mapping(node):
    if isinstance(node, yaml.MappingNode):
        return {key.value: value for key, value in node.value if isinstance(key, yaml.ScalarNode)}
    return {}


def merge_automations(source, defaults):
    current = yaml.compose(source)
    if current is not None and (not isinstance(current, yaml.SequenceNode) or current.tag != YAML_SEQUENCE):
        raise ValueError("automations.yaml doit contenir une liste YAML")
    existing = [mapping(item) for item in current.value] if current is not None else []
    ids = {item["id"].value for item in existing if isinstance(item.get("id"), yaml.ScalarNode)}
    aliases = {item["alias"].value for item in existing if isinstance(item.get("alias"), yaml.ScalarNode)}
    missing = [item for item in defaults if item["id"] not in ids and item["alias"] not in aliases]
    if not missing:
        return source, 0

    newline = "\r\n" if "\r\n" in source else "\n"
    if existing and current.flow_style:
        # Keep the existing entries and any flow comments, including a trailing comma.
        position = current.start_mark.index + 1
        items = ", ".join(json.dumps(item, ensure_ascii=False) for item in missing)
        updated = source[:position] + items + ", " + source[position:]
    else:
        if current is not None and current.flow_style:
            source = source[:current.start_mark.index] + source[current.end_mark.index:]
        width = current.start_mark.column if existing else 0
        block = indent(yaml.safe_dump(missing, allow_unicode=True, sort_keys=False), " " * width)
        position = len(source)
        for token in yaml.scan(source):
            if isinstance(token, yaml.DocumentEndToken):
                position = token.start_mark.index
                break
        before, after = source[:position], source[position:]
        prefix = newline if before and not before.endswith("\n") else ""
        updated = before + prefix + block.replace("\n", newline) + after
    yaml.compose(updated)
    return updated, len(missing)


def provision_automations(root, pending, write_pending):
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
    updated, count = merge_automations(source, defaults)
    if count:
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
    return f"{count} ajoutée(s)" if count else "déjà présentes"
