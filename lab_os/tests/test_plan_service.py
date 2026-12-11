from models import PlanDB
from services.plan_service import find_best_matching_plan, normalize_string, parse_clock_sec, get_plan_by_id

def _add_plan(db, plan_id, name):
    db.add(PlanDB(plan_id=plan_id, name=name))
    db.commit()

def test_exact_name_match(db_session):
    _add_plan(db_session, "plan_1", "test")
    plan = find_best_matching_plan(db_session, "test")
    assert plan is not None and plan.name == "test"

def test_exact_id_match(db_session):
    _add_plan(db_session, "plan_abc", "Some Name")
    plan = find_best_matching_plan(db_session, "plan_abc")
    assert plan is not None and plan.plan_id == "plan_abc"

def test_normalized_match_ignores_case_spaces_underscores(db_session):
    _add_plan(db_session, "plan_1", "New Plan_1")
    plan = find_best_matching_plan(db_session, "newplan1")
    assert plan is not None and plan.name == "New Plan_1"

def test_normalized_match_prefers_exact_plan_over_similar(db_session):
    _add_plan(db_session, "plan_1", "Experiment")
    _add_plan(db_session, "plan_2", "Experiment 2")
    plan = find_best_matching_plan(db_session, "experiment 2")
    assert plan is not None and plan.name == "Experiment 2"

def test_fuzzy_match_on_typo(db_session):
    _add_plan(db_session, "plan_1", "Experiment")
    plan = find_best_matching_plan(db_session, "Experimnet")
    assert plan is not None and plan.name == "Experiment"

def test_no_match_returns_none(db_session):
    plan = find_best_matching_plan(db_session, "zzz_does_not_exist")
    assert plan is None

def test_empty_input_returns_none(db_session):
    _add_plan(db_session, "plan_1", "test")
    assert find_best_matching_plan(db_session, "") is None
    assert find_best_matching_plan(db_session, None) is None

def test_get_plan_by_id_exact_only(db_session):
    _add_plan(db_session, "plan_1", "Experiment")
    _add_plan(db_session, "plan_2", "Experiment 2")

    assert get_plan_by_id(db_session, "plan_2").name == "Experiment 2"

    assert get_plan_by_id(db_session, "experiment 2") is None
    assert get_plan_by_id(db_session, "Experiment") is None

def test_normalize_string():
    assert normalize_string("New Plan_1") == "newplan1"
    assert normalize_string("  Test  Plan ") == "testplan"
    assert normalize_string("") == ""

def test_parse_clock_sec():
    assert parse_clock_sec("00:59:05") == 59 * 60 + 5
    assert parse_clock_sec("2026-08-09 00:59:05") == 59 * 60 + 5
    assert parse_clock_sec("") == 0.0

    assert parse_clock_sec("13:03") == 13 * 3600 + 3 * 60
