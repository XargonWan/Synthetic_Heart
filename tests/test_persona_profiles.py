import pytest

from core import persona_manager


def _assemble_for_skin(pm, skin_name):
    pj = pm._load_persona_json(skin_name)
    assert pj is not None, f"persona.json for {skin_name} not found"
    profile = pm._assemble_profile_from_json(pj)
    return pj, profile


@pytest.mark.parametrize("skin", ["Zero", "Rei"])
def test_skin_profile_is_only_the_personas_own_text(skin):
    pm = persona_manager.PersonaManager(config={})
    pj, profile = _assemble_for_skin(pm, skin)
    # The Core's identity paragraph is not stored in the profile
    assert "autonomous digital consciousness" not in profile
    assert pj.get("description", "") in profile
    assert pj.get("attributes", {}).get("appearance", "") in profile


def _identity(profile, name="Rekku"):
    pm = persona_manager.PersonaManager(config={})
    persona = persona_manager.PersonaData(id="default", name=name, profile=profile)
    return pm.get_static_identity_content(persona=persona)


def test_the_prompt_identity_carries_the_core_paragraph_before_the_profile():
    text = _identity("A tall fox.")
    assert "You are Rekku, a SyntH" in text
    assert text.index("a SyntH") < text.index("A tall fox.")
    # The prohibition on canned assistant wording reaches the prompt from the Core
    assert "Do NOT use canned" in text
    assert "agency" in text.lower() or "free will" in text.lower()


def test_the_prompt_identity_says_the_project_is_the_persona_home_before_the_profile():
    text = _identity("A tall fox.")
    assert persona_manager.SYNTH_PROJECT_NOTE in text
    assert text.index(persona_manager.SYNTH_PROJECT_NOTE) < text.index("A tall fox.")
    # No link: a constant URL in every prompt invites the model to quote it
    assert "http" not in persona_manager.SYNTH_PROJECT_NOTE


def test_the_project_note_does_not_break_stripping_a_baked_identity():
    base = persona_manager.SYNTH_IDENTITY_TEMPLATE.format(name="Rekku")
    assert persona_manager.strip_baked_identity(f"{base}\nA fox.", "Rekku") == "A fox."


def test_the_prompt_identity_without_a_profile_is_still_the_core_paragraph():
    assert "You are Rekku, a SyntH" in _identity("")


def test_a_persona_override_profile_replaces_the_core_paragraph():
    text = _identity("=== PERSONA OVERRIDE ===\nYou are someone else.")
    assert "a SyntH: an autonomous" not in text
    assert "You are someone else." in text


def test_strip_baked_identity_removes_only_what_the_core_supplies():
    base = persona_manager.SYNTH_IDENTITY_TEMPLATE.format(name="Rekku")
    trainer = (
        "Your human trainer is named Jay, a mentor. Jay is the person who directly "
        "manages and oversees your development. Jay can be reached via: telegram_bot: 1."
    )
    stored = f"{base}\n{trainer}\nShe is a tall fox.\nHer eyes are green."
    assert (
        persona_manager.strip_baked_identity(stored, "Rekku")
        == "She is a tall fox.\nHer eyes are green."
    )
    # A profile that never had them is untouched
    assert persona_manager.strip_baked_identity("Just a fox.", "Rekku") == "Just a fox."


def test_trainer_is_a_prompt_block_not_a_profile_line(monkeypatch):
    from core import config as config_module

    monkeypatch.setattr(config_module, "TRAINER_NAME", "Jay")
    monkeypatch.setattr(
        config_module,
        "get_trainer_ids",
        lambda: {"telegram_bot": 1, "matrix_chat": "@x:y"},
    )
    block = persona_manager.build_trainer_block()
    assert block.startswith("Jay is your human trainer")
    assert "telegram_bot: 1, matrix_chat: @x:y" in block

    pm = persona_manager.PersonaManager(config={})
    pj = pm._load_persona_json("Rei")
    assert "Jay" not in pm._assemble_profile_from_json(pj)


def test_no_trainer_block_without_a_configured_name(monkeypatch):
    from core import config as config_module

    monkeypatch.setattr(config_module, "TRAINER_NAME", "Trainer")
    assert persona_manager.build_trainer_block() == ""
