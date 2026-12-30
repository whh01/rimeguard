"""Typed Rime guards must not extend to lookalike Lua tables and stale values."""

import pytest

from rimeguard.analysis.field_contracts import FieldContracts
from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources


def _program(body, prefix=""):
    code = f"""
        {prefix}
        local M = {{}}
        function M.init(env)
            local config = env.engine.schema.config
            local map = config:get_map("rules")
            if not map then return end
            local item = map:get("options")
            if not item then return end
            {body}
        end
        return M
    """
    return analyze_points_to(load_program_from_sources({"typed": code}))


_READ = "local list = item:get_list(); return list.size"
_CHECK = f'if item.type == "kList" then {_READ} end'


@pytest.mark.parametrize(
    "body",
    [
        _CHECK,
        f'if "kList" ~= item.type then return end {_READ}',
        f'local l = config:get_list("keys"); if not l then return end local item = l:get_at(0); if not item then return end {_CHECK}',
    ],
)
def test_known_config_item(body):
    pts = _program(body)
    assert len(FieldContracts(pts).safe_calls) == 1
    assert not analyze_nil(pts)
    assert analyze_nil(pts, branch_refinement=False)


@pytest.mark.parametrize(
    "body",
    [
        _READ,
        f'if item.type == "kScalar" then {_READ} end',
        f'if item.type ~= "kList" then {_READ} end',
        f'if item.type == "kList" then item = other; {_READ} end',
        f'if item.type == "kList" then mutate(item); {_READ} end',
        f'if item.type == "kList" or other then {_READ} end',
        f'local item = {{type="kList", get_list=function() return nil end}}; {_CHECK}',
        f'local item = unknown:get("field"); {_CHECK}',
        'if item.type == "kList" then local list = item:get_list("key"); return list.size end',
    ],
)
def test_unsupported_config_item(body):
    pts = _program(body)
    assert not FieldContracts(pts).safe_calls
    assert any(d.rule_id == "NIL_DEREF" for d in analyze_nil(pts))


@pytest.mark.parametrize("extra", ["", "read(custom)", "saved = read"])
def test_private_parameter_requires_all_incoming_values(extra):
    pts = _program(f"read(item); {extra}", f"local function read(item) {_CHECK} end")
    assert bool(FieldContracts(pts).safe_calls) == (not extra)


_BACK = "local seg = ctx.composition:back(); return seg.selected_index"


@pytest.mark.parametrize("extra", ["", "ctx:clear();", "ctx = another;"])
def test_context_menu_guard(extra):
    pts = _program(
        f"local ctx = env.engine.context; if ctx:has_menu() and flag and n > 0 then {extra} {_BACK} end"
    )
    assert len(FieldContracts(pts).menu_calls) == 1
    assert bool(analyze_nil(pts)) == bool(extra)


def test_lookalike_menu_is_not_a_context():
    pts = _program(f"local ctx = {{}}; if ctx:has_menu() then {_BACK} end")
    assert not FieldContracts(pts).menu_calls
    assert analyze_nil(pts)


def _counter(*, initial="env.n = 0", extra="", factory="return parts", update="env.n = env.n + 1"):
    source = f"""
        local M = {{}}
        local function build()
            local parts = {{}}
            {factory}
        end
        function M.init(env)
            {initial}
            env.parts = nil
        end
        function M.func(key, env)
            if env.n == 0 then env.parts = build() end
            {update}
            {extra}
            local snapshot = env.parts
            return #snapshot, snapshot[1]
        end
        function M.fini(env) env.parts = nil end
        return M
    """
    return analyze_points_to(load_program_from_sources({"counter": source}))


def test_first_event_initializes_snapshot_and_later_events_reuse_it():
    pts = _counter()
    assert FieldContracts(pts).safe_reads
    assert not analyze_nil(pts)


@pytest.mark.parametrize(
    "changes",
    [
        {"initial": "env.n = 1"},
        {"initial": "if flag then env.n = 0 end"},
        {"extra": "env.parts = nil"},
        {"extra": "local alias = env; alias.parts = nil"},
        {"extra": "env[key] = nil"},
        {"extra": "mutate(env)"},
        {"factory": "if flag then return nil end return parts"},
        {"factory": "parts = nil; return parts"},
    ],
)
def test_unproven_counter_invariant(changes):
    pts = _counter(**changes)
    assert not FieldContracts(pts).safe_reads
    assert analyze_nil(pts)


def _feature(*, guard="active and not disabled", mutation="", init="", helper="", gsub="gsub"):
    source = f"""
        local M = {{}}
        local function convert(env, text)
            return text:{gsub}("%d", function(d) return env.data[d] or d end)
        end
        function M.init(env)
            env.enabled = enabled()
            env.disabled = disabled()
            env.data = nil
            {init}
            if env.enabled and not env.disabled then env.data = {{}} end
        end
        function M.func(input, env)
            local active = env.enabled
            local disabled = env.disabled
            {mutation}
            {helper}
            if {guard} then return convert(env, input) end
        end
        function M.fini(env)
            env.data = nil
        end
        return M
    """
    return analyze_points_to(load_program_from_sources({"features": source}))


def test_guarded_event_inherits_immutable_init_conditions():
    pts = _feature()
    assert FieldContracts(pts).safe_reads
    assert not analyze_nil(pts)
    assert analyze_nil(pts, branch_refinement=False)


@pytest.mark.parametrize(
    "changes",
    [
        {"guard": "active"},
        {"guard": "active or not disabled"},
        {"guard": "active and disabled"},
        {"mutation": "active = true"},
        {"mutation": "env.enabled = true"},
        {"mutation": "env.data = nil"},
        {"mutation": "local alias = env; alias.disabled = false"},
        {"mutation": "local alias = env; alias[name] = nil"},
        {"mutation": "mutate(env)"},
        {"helper": "convert(env, input)"},
        {"helper": "saved = convert"},
        {"init": "if flag then return end"},
        {"gsub": "save"},
    ],
)
def test_unproven_feature_initialization(changes):
    pts = _feature(**changes)
    assert not FieldContracts(pts).safe_reads
    assert any(d.rule_id == "NIL_DEREF" for d in analyze_nil(pts))


def _captures(*, extra="", middle="", reset="env.left = nil; env.right = nil", pattern="(.-)x(.-)"):
    program = load_program_from_sources(
        {
            "capture": f"""
        local M = {{}}
        function M.init(env)
            env.left, env.right = env.input:match("{pattern}")
            {extra}
        end
        function M.func(input, env)
            if env.left then
                {middle}
                return env.left .. env.right
            end
        end
        function M.fini(env) {reset} end
        return M
    """
        }
    )
    return analyze_points_to(program)


@pytest.mark.parametrize("reset", ["", "env.right = nil; env.left = nil"])
def test_capture_pair_can_be_cleared_together(reset):
    pts = _captures(reset=reset)
    assert not analyze_nil(pts)
    assert analyze_nil(pts, branch_refinement=False)


@pytest.mark.parametrize(
    "changes",
    [
        {"extra": "local other = env; other.right = nil"},
        {"extra": "env[key] = nil"},
        {"extra": "rawset(env, 'right', nil)"},
        {"extra": "setmetatable(env, custom)"},
        {"extra": "modify(env)"},
        {"middle": "env.right = nil"},
        {"middle": "modify()"},
        {"reset": "env.right = nil"},
        {"reset": "env.left = nil; notify(); env.right = nil"},
        {"extra": "string.match = custom"},
    ],
)
def test_capture_pair_is_not_a_permanent_field_contract(changes):
    assert any(d.rule_id == "NIL_OP" for d in analyze_nil(_captures(**changes)))


@pytest.mark.parametrize(
    "prefix",
    ["", "function Schema(id) end", "Schema = custom", "function Schema(id) return fake end"],
)
def test_schema_constructor_provenance(prefix):
    body = f"""
        local cfg = Schema("abc").config
        local rules = cfg:get_map("rules")
        local item = rules and rules:get("tags")
        if not item then return end
        {_CHECK}
    """
    pts = _program(body, prefix)
    assert bool(FieldContracts(pts).safe_calls) == ("custom" not in prefix and "fake" not in prefix)


def test_string_library_replacement_invalidates_callback_contract():
    pts = _feature(mutation="string.gsub = save")
    assert not FieldContracts(pts).safe_reads
    assert analyze_nil(pts)


@pytest.mark.parametrize(
    "change",
    [
        "local function replace() item = custom end; replace()",
        "item = custom",
        "local item = {}",
        "local item = get_item()",
        "local item = item or custom",
    ],
)
def test_type_tag_is_not_sufficient_after_a_rebinding(change):
    pts = _program(f"{change}; {_CHECK}")
    assert not FieldContracts(pts).safe_calls
    assert analyze_nil(pts)


@pytest.mark.parametrize(
    "change",
    [
        {"guard": "unknown"},
        {"guard": "active == true"},
        {"mutation": "local function change() active = true end; change()"},
        {"mutation": "_G.string = custom"},
        {"mutation": "local function replace() env = fake end; replace()"},
        {"mutation": "env.disabled = false"},
    ],
)
def test_flag_facts_do_not_survive_mutable_closures(change):
    pts = _feature(**change)
    assert not FieldContracts(pts).safe_reads
    assert analyze_nil(pts)


def test_replacing_context_properties_disables_menu_implication():
    pts = _program(
        f"local ctx = env.engine.context; ctx.has_menu = custom; if ctx:has_menu() then {_BACK} end"
    )
    assert not FieldContracts(pts).menu_calls
    assert analyze_nil(pts)


def test_recursive_argument_origins_do_not_prove_a_config_item():
    pts = _program(
        "read(item)", f"local function read(item) if retry then read(item) end {_CHECK} end"
    )
    assert not FieldContracts(pts).safe_calls
    assert analyze_nil(pts)
