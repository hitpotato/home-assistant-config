from __future__ import annotations

from itertools import chain
from pathlib import Path
import re
import secrets

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode
from yaml.tokens import ScalarToken


REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_DIR = REPO_ROOT / ".local" / "real"

ROOT_CONFIGURATION = REPO_ROOT / "configuration.yaml"
ROOT_AUTOMATIONS = REPO_ROOT / "automations.yaml"


SENSITIVE_KEYS = {"device_id": "masked_device_", "entity_id": "masked_entity_"}
OPAQUE_RE = re.compile(r"(?:[0-9a-f]{16,}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", re.I)
NOTIFY_RE = re.compile(r"(?<![A-Za-z0-9_])notify\.mobile_app_[A-Za-z0-9_]+(?![A-Za-z0-9_])")
MASK_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])(?:masked_device_|masked_entity_|notify\.mobile_app_public_phone_)[A-Za-z0-9_-]*")
VALID_MASK_RE = re.compile(r"(?:masked_device_|masked_entity_|notify\.mobile_app_public_phone_)[0-9a-f]{16}")


def _scalar_tokens(source_text: str):
    return [
        token for token in yaml.scan(source_text, Loader=yaml.SafeLoader)
        if isinstance(token, ScalarToken)
    ]


def _literal_and_decoded_text(source_text: str, tokens):
    # Raw text includes comments. Scalar tokens also include decoded keys and values.
    return chain((source_text,), (token.value for token in tokens))


def _parsed_sensitive_scalars(source_text: str):
    """Inspect YAML syntax without evaluating tags or constructing objects."""
    try:
        nodes = list(yaml.compose_all(source_text, Loader=yaml.SafeLoader))
        tokens = _scalar_tokens(source_text)
    except yaml.YAMLError:
        raise ValueError("Invalid YAML; refuse sensitive identifier processing") from None
    results = []
    visited = set()

    def visit(node, group=None):
        if node is None or (id(node), group) in visited:
            return
        visited.add((id(node), group))
        if isinstance(node, MappingNode):
            if group:
                raise ValueError("Unsupported sensitive mapping representation")
            for key, value in node.value:
                key_name = key.value if isinstance(key, ScalarNode) else None
                visit(value, key_name if key_name in SENSITIVE_KEYS else None)
        elif isinstance(node, SequenceNode):
            for value in node.value:
                visit(value, group)
        elif group and isinstance(node, ScalarNode):
            results.append((group, node))

    for node in nodes:
        visit(node)
    return results, tokens


def _validate_mask_tokens(source_text: str) -> None:
    for match in MASK_TOKEN_RE.finditer(source_text):
        if not VALID_MASK_RE.fullmatch(match.group()):
            raise ValueError("Malformed public mask token")


def _validate_public(source_text: str):
    nodes, tokens = _parsed_sensitive_scalars(source_text)
    for text in _literal_and_decoded_text(source_text, tokens):
        _validate_mask_tokens(text)
        for match in NOTIFY_RE.finditer(text):
            if not VALID_MASK_RE.fullmatch(match.group()):
                raise ValueError("Unredacted sensitive notify target")
    for group, node in nodes:
        value = node.value
        if VALID_MASK_RE.fullmatch(value) and value.startswith(SENSITIVE_KEYS[group]):
            continue
        if OPAQUE_RE.search(value) or value.startswith(("masked_device_", "masked_entity_")):
            raise ValueError("Unredacted or malformed sensitive identifier")
    return tokens


def assert_public_safe(source_text: str) -> None:
    """Independently fail closed for known classes, without logging private values."""
    _validate_public(source_text)


def next_mask(prefix: str, existing_values: set[str]) -> str:
    """Generate a unique random-looking fake value for one run."""
    while True:
        candidate = f"{prefix}{secrets.token_hex(8)}"
        if candidate not in existing_values:
            return candidate


def mapped_value(
    mapping: dict[str, dict[str, str]],
    group: str,
    real_value: str,
    prefix: str,
) -> str:
    """Return the fake value for one real input during this run."""
    table = mapping[group]

    if real_value not in table:
        table[real_value] = next_mask(prefix, set(table.values()))

    return table[real_value]


def sanitize_text(source_text: str, mapping: dict[str, dict[str, str]]) -> str:
    """Replace exact sensitive scalar values while preserving YAML layout and tags."""
    nodes, tokens = _parsed_sensitive_scalars(source_text)
    replacements = {}
    for group, node in nodes:
        value = node.value
        if VALID_MASK_RE.fullmatch(value) and value.startswith(SENSITIVE_KEYS[group]):
            continue
        if not OPAQUE_RE.fullmatch(value):
            if OPAQUE_RE.search(value) or value.startswith(("masked_device_", "masked_entity_")):
                raise ValueError("Unsupported sensitive scalar; refuse partial masking")
            continue
        matching = [token for token in tokens if token.value == value and
                    node.start_mark.index <= token.start_mark.index and token.end_mark.index <= node.end_mark.index]
        if len(matching) != 1 or matching[0].style not in (None, "'", '"'):
            raise ValueError("Unsupported sensitive scalar syntax")
        token = matching[0]
        key = (token.start_mark.index, token.end_mark.index)
        mask = mapped_value(mapping, group, value, SENSITIVE_KEYS[group])
        replacement = f"{token.style}{mask}{token.style}" if token.style else mask
        if key in replacements and replacements[key] != replacement:
            raise ValueError("Conflicting sensitive alias usage")
        replacements[key] = replacement
    for (start, end), replacement in sorted(replacements.items(), reverse=True):
        source_text = source_text[:start] + replacement + source_text[end:]

    def replace_notify(match):
        value = match.group()
        if VALID_MASK_RE.fullmatch(value):
            return value
        return mapped_value(mapping, "notify_target", value, "notify.mobile_app_public_phone_")

    source_text = NOTIFY_RE.sub(replace_notify, source_text)
    public_tokens = _validate_public(source_text)
    # A known raw identifier copied into a comment/template/another key is not safe.
    _assert_no_known_residual(source_text, mapping, public_tokens)
    return source_text


def _assert_no_known_residual(
    text: str,
    mapping: dict[str, dict[str, str]],
    tokens=None,
) -> None:
    known = {raw.casefold() for values in mapping.values() for raw in values}
    if not known:
        return
    if tokens is None:
        tokens = _scalar_tokens(text)
    for value in _literal_and_decoded_text(text, tokens):
        folded = value.casefold()
        if any(raw in folded for raw in known):
            raise ValueError("Known sensitive value remains outside recognized fields")


def sanitize_file(
    source_path: Path,
    target_path: Path,
    mapping: dict[str, dict[str, str]],
) -> None:
    """Read one real YAML file and write one sanitized repo copy."""
    source_text = source_path.read_text(encoding="utf-8")
    sanitized_text = sanitize_text(source_text, mapping)
    target_path.write_text(sanitized_text, encoding="utf-8")


def ensure_files_exist(paths: tuple[Path, ...], *, hint: str) -> None:
    """Fail early if required YAML files are missing."""
    missing_files = []

    for path in paths:
        if not path.exists():
            missing_files.append(path)

    if missing_files:
        missing_list = "\n".join(f"- {path}" for path in missing_files)
        raise SystemExit(
            f"Missing YAML file(s):\n{missing_list}\n\n{hint}"
        )


def new_mapping() -> dict[str, dict[str, str]]:
    """Create one fresh per-run mask table shared across both YAML files."""
    return {
        "device_id": {},
        "entity_id": {},
        "notify_target": {},
    }


def sanitize_yaml_pair(
    *,
    configuration_source: Path,
    automations_source: Path,
    configuration_target: Path,
    automations_target: Path,
) -> None:
    """Sanitize one configuration/automations pair into the public-safe targets."""
    ensure_files_exist(
        (configuration_source, automations_source),
        hint="Create the source YAML files first before running the sanitizer.",
    )

    mapping = new_mapping()

    # Parse, transform and independently validate both files before either output write.
    configuration = sanitize_text(configuration_source.read_text(encoding="utf-8"), mapping)
    automations = sanitize_text(automations_source.read_text(encoding="utf-8"), mapping)
    _assert_no_known_residual(configuration, mapping)
    _assert_no_known_residual(automations, mapping)
    configuration_target.write_text(configuration, encoding="utf-8")
    automations_target.write_text(automations, encoding="utf-8")


def main() -> None:
    """Refresh the tracked public-safe YAML files from .local/real/."""
    sanitize_yaml_pair(
        configuration_source=REAL_DIR / "configuration.yaml",
        automations_source=REAL_DIR / "automations.yaml",
        configuration_target=ROOT_CONFIGURATION,
        automations_target=ROOT_AUTOMATIONS,
    )

    print("Sanitized configuration.yaml and automations.yaml from .local/real/")


if __name__ == "__main__":
    main()
