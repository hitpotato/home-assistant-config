from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import check_yaml_parity


def write_yaml_pair(repo_path: Path, configuration_text: str, automations_text: str) -> None:
    """Write one configuration and automations pair into a repo root."""
    repo_path.mkdir(parents=True, exist_ok=True)
    (repo_path / "configuration.yaml").write_text(configuration_text, encoding="utf-8")
    (repo_path / "automations.yaml").write_text(automations_text, encoding="utf-8")


def test_canonicalize_yaml_pair_normalizes_random_mask_tokens() -> None:
    """Different random mask strings should compare equal after canonicalization."""
    public_pair = check_yaml_parity.canonicalize_yaml_pair(
        "device_id: masked_device_aaaaaaaaaaaaaaaa\n",
        "- switch: masked_entity_bbbbbbbbbbbbbbbb\n"
        "- action: notify.mobile_app_public_phone_cccccccccccccccc\n"
        "- switch: masked_entity_bbbbbbbbbbbbbbbb\n",
    )
    generated_pair = check_yaml_parity.canonicalize_yaml_pair(
        "device_id: masked_device_1111111111111111\n",
        "- switch: masked_entity_2222222222222222\n"
        "- action: notify.mobile_app_public_phone_3333333333333333\n"
        "- switch: masked_entity_2222222222222222\n",
    )

    assert public_pair == generated_pair


def test_check_yaml_parity_accepts_semantically_matching_public_yaml(tmp_path: Path) -> None:
    """Parity should pass even when the random public masks differ from this run."""
    public_repo = tmp_path / "public"
    private_repo = tmp_path / "private"

    write_yaml_pair(
        private_repo,
        "device_id: 1234567890abcdef\nnotify_target: notify.mobile_app_synthetic_fixture\n",
        "- entity_id: abcdef1234567890\n",
    )
    write_yaml_pair(
        public_repo,
        "device_id: masked_device_aaaaaaaaaaaaaaaa\n"
        "notify_target: notify.mobile_app_public_phone_bbbbbbbbbbbbbbbb\n",
        "- entity_id: masked_entity_cccccccccccccccc\n",
    )

    check_yaml_parity.check_yaml_parity(public_repo=public_repo, private_repo=private_repo)


def test_check_yaml_parity_fails_when_public_yaml_is_stale(tmp_path: Path) -> None:
    """Parity should fail with a helpful message when tracked YAML differs semantically."""
    public_repo = tmp_path / "public"
    private_repo = tmp_path / "private"

    write_yaml_pair(
        private_repo,
        "device_id: 1234567890abcdef\n",
        "- alias: bedroom\n",
    )
    write_yaml_pair(
        public_repo,
        "device_id: masked_device_aaaaaaaaaaaaaaaa\n",
        "- alias: kitchen\n",
    )

    with pytest.raises(SystemExit, match="Tracked public YAML is out of sync"):
        check_yaml_parity.check_yaml_parity(public_repo=public_repo, private_repo=private_repo)


@pytest.mark.parametrize("template", [
    'device_id: "{id}"', "entity_id: '{id}'", 'device_id:   {id}', 'device_id : {id}',
    '"entity_id": {id}', 'entity_id: [{id}, "{id}"]', 'device_id:\n  - {id}',
    '- device_id: {id}', 'device_id: {id}\n',
])
@pytest.mark.parametrize("opaque", ["0123456789abcdef", "ABCDEF0123456789", "12345678-abcd-4321-a987-abcdef012345"])
def test_sanitizer_masks_exact_nested_identifiers(template, opaque):
    from sanitize_yaml import sanitize_text, new_mapping
    original = template.format(id=opaque)
    result = sanitize_text(original, new_mapping())
    assert opaque not in result
    assert "masked_device_" in result or "masked_entity_" in result


def test_sanitizer_does_not_rewrite_unrelated_hex_key():
    from sanitize_yaml import sanitize_text, new_mapping
    original = "other_device_id: 0123456789abcdef\nentity_id: light.synthetic_fixture\n"
    assert sanitize_text(original, new_mapping()) == original


def test_sanitizer_does_not_partially_mask_sensitive_scalar():
    from sanitize_yaml import sanitize_text, new_mapping
    with pytest.raises(ValueError, match="sensitive"):
        sanitize_text("device_id: 0123456789abcdef_suffix\n", new_mapping())


def test_parity_rejects_same_unredacted_quoted_id(tmp_path):
    public = tmp_path / "public"
    private = tmp_path / "private"
    text = 'device_id: "0123456789abcdef"\n'
    write_yaml_pair(public, text, "[]\n")
    write_yaml_pair(private, text, "[]\n")
    with pytest.raises(SystemExit):
        check_yaml_parity.check_yaml_parity(public_repo=public, private_repo=private)


def test_parity_rejects_malformed_mask(tmp_path):
    public = tmp_path / "public"
    private = tmp_path / "private"
    write_yaml_pair(public, 'device_id: masked_device_a\n', '[]\n')
    write_yaml_pair(private, 'device_id: 0123456789abcdef\n', '[]\n')
    with pytest.raises(SystemExit):
        check_yaml_parity.check_yaml_parity(public_repo=public, private_repo=private)


def test_sanitizer_preserves_anchor_and_redacts_aliased_identifier():
    from sanitize_yaml import sanitize_text, new_mapping
    text = 'first: &shared "0123456789abcdef"\ndevice_id: *shared\n'
    result = sanitize_text(text, new_mapping())
    assert '0123456789abcdef' not in result
    assert '&shared "masked_device_' in result and 'device_id: *shared' in result


def test_pair_validation_preserves_targets_on_second_file_failure(tmp_path):
    from sanitize_yaml import sanitize_yaml_pair
    private, public = tmp_path / "private", tmp_path / "public"
    write_yaml_pair(private, 'device_id: "0123456789abcdef"\n', '[invalid YAML\n')
    write_yaml_pair(public, 'original: preserved\n', '[]\n')
    with pytest.raises(ValueError):
        sanitize_yaml_pair(configuration_source=private/"configuration.yaml", automations_source=private/"automations.yaml", configuration_target=public/"configuration.yaml", automations_target=public/"automations.yaml")
    assert (public/"configuration.yaml").read_text() == 'original: preserved\n'
    assert (public/"automations.yaml").read_text() == '[]\n'


def test_pair_rejects_sensitive_value_in_other_file_comment(tmp_path):
    from sanitize_yaml import sanitize_yaml_pair
    private, public = tmp_path / "private", tmp_path / "public"
    write_yaml_pair(private, '# synthetic 0123456789abcdef\nfoo: bar\n', 'device_id: "0123456789abcdef"\n')
    write_yaml_pair(public, 'original: preserved\n', '[]\n')
    with pytest.raises(ValueError, match="Known sensitive value"):
        sanitize_yaml_pair(configuration_source=private/"configuration.yaml", automations_source=private/"automations.yaml", configuration_target=public/"configuration.yaml", automations_target=public/"automations.yaml")
    assert (public/"configuration.yaml").read_text() == 'original: preserved\n'


@pytest.mark.parametrize("encoded", [
    r'action: "notify.\x6dobile_app_synthetic_fixture"',
    r'key: "notify.mobile\x5fapp_synthetic_fixture"',
    r'"notify.mobile_app_\x73ynthetic_fixture": value',
])
def test_public_and_private_sanitization_reject_decoded_notify_target(encoded):
    from sanitize_yaml import assert_public_safe, new_mapping, sanitize_text

    assert "notify.mobile_app_synthetic_fixture" not in encoded
    with pytest.raises(ValueError, match="notify target"):
        assert_public_safe(encoded)
    with pytest.raises(ValueError, match="notify target"):
        sanitize_text(encoded, new_mapping())


def test_pair_rejects_decoded_copy_of_sensitive_identifier(tmp_path):
    from sanitize_yaml import sanitize_yaml_pair

    private, public = tmp_path / "private", tmp_path / "public"
    write_yaml_pair(
        private,
        r'outside: "01234567\x389abcdef"' + "\n",
        'device_id: "0123456789abcdef"\n',
    )
    write_yaml_pair(public, "original: preserved\n", "[]\n")
    with pytest.raises(ValueError, match="Known sensitive value"):
        sanitize_yaml_pair(
            configuration_source=private / "configuration.yaml",
            automations_source=private / "automations.yaml",
            configuration_target=public / "configuration.yaml",
            automations_target=public / "automations.yaml",
        )
    assert (public / "configuration.yaml").read_text() == "original: preserved\n"
    assert (public / "automations.yaml").read_text() == "[]\n"
