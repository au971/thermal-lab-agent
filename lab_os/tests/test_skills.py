import pytest

from automation import skills


@pytest.fixture(autouse=True)
def temp_skill_root(tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "ROOT", tmp_path / "skills")


def test_save_list_get_version_and_delete():
    first = skills.save_skill(
        "Plate Hold", "repeatable hold protocol",
        'lab.record("target", 40)\n', tags=["thermal"], variables={"target_c": 40},
    )
    assert first["slug"] == "plate-hold"
    assert first["version"] == 1
    assert [row["slug"] for row in skills.list_skills("thermal")] == ["plate-hold"]
    assert skills.list_skills("missing") == []

    second = skills.save_skill("Plate Hold", "v2", 'lab.record("target", 41)\n')
    assert second["version"] == 2
    assert skills.get_skill("plate-hold")["source"].endswith("41)\n")

    skills.record_skill_run("plate-hold", "protocol_20261208_120000_123")
    assert skills.get_skill("plate-hold")["last_runs"] == ["protocol_20261208_120000_123"]

    assert skills.delete_skill("plate-hold")["status"] == "deleted"
    with pytest.raises(KeyError):
        skills.get_skill("plate-hold")


def test_skill_source_uses_the_protocol_validator():
    with pytest.raises(ValueError, match="rejected"):
        skills.save_skill("Bad", "import", "import os\n")
