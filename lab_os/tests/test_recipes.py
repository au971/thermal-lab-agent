from automation.recipes import compile_recipe
from lab_sdk import validate_protocol


def test_every_shape_compiles_to_a_valid_protocol():
    cases = [
        ({"shape": "target", "params": {"target_c": 40, "max_power_w": 6}},
         "lab.controlled_heat"),
        ({"shape": "loop", "params": {
            "rounds": [{"cam": "cam2", "heat_sec": 1, "cool_sec": 1}],
            "hardware": "dc", "plan_id": "plan_1"}}, "lab.run_loop"),
        ({"shape": "timed", "params": {"heat_sec": 1, "cool_sec": 1, "cam_id": "cam2"}},
         "lab.run_loop"),
        ({"shape": "spec", "params": {
            "steps": [{"type": "wait", "until": {"max_sec": 1}}],
            "safety": {"max_power_w": 6}, "cam_id": "cam2", "plan_id": "plan_1"}},
         "lab.run_spec"),
        ({"shape": "steady", "params": {}}, "lab.run_steady_state"),
        ({"shape": "cool", "params": {"cam_id": "cam2", "below_c": 35}}, "lab.wait_until"),
    ]
    for recipe, marker in cases:
        source = compile_recipe(recipe)
        assert marker in source
        # Recipes record facts; the agent states the conclusion in chat.
        assert "lab.decide" not in source
        assert "lab.science(" in source
        assert validate_protocol(source) == [], source


def test_shapes_reject_missing_parameters():
    for recipe in (
        {"shape": "target", "params": {"target_c": 40}},
        {"shape": "loop", "params": {"rounds": []}},
        {"shape": "timed", "params": {"heat_sec": 0, "cool_sec": 0}},
        {"shape": "spec", "params": {"steps": []}},
        {"shape": "nope", "params": {}},
    ):
        try:
            compile_recipe(recipe)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {recipe}")
