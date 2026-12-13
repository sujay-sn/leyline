"""Offline structural checks for meta-n8n/ schema, workflow JSON, and Compose YAML."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from gplanner.ambr.client import _read_cached
from gplanner.meta.schema import (
    SCHEMA_VERSION,
    TEAM_KEY_RE,
    VALID_ROLES,
    VALID_SOURCE_KINDS,
    VALID_TALENT_SLOTS,
    VALID_TEAM_MODES,
    VALID_TIERS,
    VERSION_RE,
    parse_meta,
    validate_meta_semantics,
)

ROOT = Path(__file__).parent.parent
META_N8N = ROOT / "meta-n8n"
SCHEMA_PATH = META_N8N / "schema" / "meta.schema.json"
WORKFLOW_PATH = META_N8N / "workflows" / "weekly-meta.json"
OUTPUT_META_PATH = META_N8N / "output" / "meta.json"
AMBR_72F1_DIR = ROOT / ".cache" / "ambr" / "72f1"
COMPOSE_PATH = META_N8N / "docker-compose.yml"
VALID_FIXTURE = Path(__file__).parent / "fixtures" / "meta" / "meta_valid.json"


def _resolve_ref(root_schema: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        ref = schema["$ref"]
        assert isinstance(ref, str) and ref.startswith("#/$defs/"), f"Unexpected $ref: {ref}"
        key = ref.removeprefix("#/$defs/")
        schema = root_schema["$defs"][key]
    return schema


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return False


def _validate_against_schema(
    value: Any,
    schema: dict[str, Any],
    root_schema: dict[str, Any],
    path: str = "$",
) -> None:
    schema = _resolve_ref(root_schema, schema)

    if "allOf" in schema:
        for sub in schema["allOf"]:
            _validate_against_schema(value, sub, root_schema, path)
    if "anyOf" in schema:
        errors = 0
        for sub in schema["anyOf"]:
            try:
                _validate_against_schema(value, sub, root_schema, path)
            except AssertionError:
                errors += 1
        assert errors < len(schema["anyOf"]), f"{path}: did not match anyOf"
    if "oneOf" in schema:
        matches = 0
        for sub in schema["oneOf"]:
            try:
                _validate_against_schema(value, sub, root_schema, path)
                matches += 1
            except AssertionError:
                pass
        assert matches == 1, f"{path}: matched {matches} branches of oneOf"

    if "type" in schema:
        expected = schema["type"]
        types = [expected] if isinstance(expected, str) else expected
        assert any(_matches_type(value, t) for t in types), (
            f"{path}: expected type {types}, got {type(value).__name__}"
        )

    if "const" in schema:
        assert value == schema["const"] and type(value) is type(schema["const"]), (
            f"{path}: expected const {schema['const']!r}, got {value!r}"
        )

    if "enum" in schema:
        assert value in schema["enum"], f"{path}: {value!r} not in enum {schema['enum']!r}"

    if isinstance(value, str):
        if "minLength" in schema:
            assert len(value) >= schema["minLength"], f"{path}: string shorter than minLength"
        if "pattern" in schema:
            assert re.search(schema["pattern"], value) is not None, (
                f"{path}: {value!r} did not match pattern {schema['pattern']!r}"
            )

    if isinstance(value, int | float) and not isinstance(value, bool):
        if "minimum" in schema:
            assert value >= schema["minimum"], f"{path}: {value} < minimum {schema['minimum']}"
        if "maximum" in schema:
            assert value <= schema["maximum"], f"{path}: {value} > maximum {schema['maximum']}"

    if isinstance(value, list):
        if "minItems" in schema:
            assert len(value) >= schema["minItems"], f"{path}: fewer items than minItems"
        if "maxItems" in schema:
            assert len(value) <= schema["maxItems"], f"{path}: more items than maxItems"
        if "items" in schema:
            for idx, item in enumerate(value):
                _validate_against_schema(item, schema["items"], root_schema, f"{path}[{idx}]")

    if isinstance(value, dict):
        props = schema.get("properties", {})
        for req in schema.get("required", ()):
            assert req in value, f"{path}: missing required key {req!r}"
        if schema.get("additionalProperties") is False:
            unknown = set(value) - set(props)
            assert not unknown, f"{path}: unexpected additionalProperties {sorted(unknown)}"
        for key, item in value.items():
            if key in props:
                _validate_against_schema(item, props[key], root_schema, f"{path}.{key}")


def _collect_object_schemas(schema: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            out.append(schema)
        for v in schema.values():
            _collect_object_schemas(v, out)
    elif isinstance(schema, list):
        for item in schema:
            _collect_object_schemas(item, out)


def _find_schema_node(schema: Any, prop_name: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(schema, dict):
        props = schema.get("properties")
        if isinstance(props, dict) and prop_name in props and isinstance(props[prop_name], dict):
            found.append(props[prop_name])
        for v in schema.values():
            found.extend(_find_schema_node(v, prop_name))
    elif isinstance(schema, list):
        for item in schema:
            found.extend(_find_schema_node(item, prop_name))
    return found


def test_meta_json_schema_contract_and_fixture_crosscheck() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    fixture = json.loads(VALID_FIXTURE.read_text(encoding="utf-8"))

    assert "2020-12" in schema["$schema"]
    assert set(schema["required"]) >= {
        "schema_version",
        "version",
        "generated_at",
        "game_version",
        "sources",
        "characters",
        "teams",
    }

    object_schemas: list[dict[str, Any]] = []
    _collect_object_schemas(schema, object_schemas)
    assert object_schemas
    for obj in object_schemas:
        assert obj.get("additionalProperties") is False, (
            f"Object schema missing additionalProperties: false: {list(obj.get('properties', ()))}"
        )

    assert schema["properties"]["schema_version"].get("const") == SCHEMA_VERSION or (
        schema["properties"]["schema_version"].get("enum") == [SCHEMA_VERSION]
    )
    assert schema["properties"]["version"]["pattern"] == VERSION_RE.pattern

    def check_enum(prop: str, expected: tuple[str, ...]) -> None:
        nodes = [_resolve_ref(schema, n) for n in _find_schema_node(schema, prop)]
        assert nodes, f"Schema property {prop!r} not found"
        assert any(tuple(n.get("enum", ())) == expected for n in nodes), (
            f"{prop}: expected enum {expected!r} in {nodes!r}"
        )

    check_enum("tier", VALID_TIERS)
    check_enum("kind", VALID_SOURCE_KINDS)
    check_enum("mode", VALID_TEAM_MODES)
    role_nodes = [_resolve_ref(schema, n) for n in _find_schema_node(schema, "role")]
    assert len(role_nodes) >= 2
    assert all(tuple(n.get("enum", ())) == VALID_ROLES for n in role_nodes)

    tp_nodes = [_resolve_ref(schema, n) for n in _find_schema_node(schema, "talent_priority")]
    assert tp_nodes
    assert tuple(tp_nodes[0]["items"]["enum"]) == VALID_TALENT_SLOTS

    team_key_nodes = [_resolve_ref(schema, n) for n in _find_schema_node(schema, "key")]
    assert any(n.get("pattern") == TEAM_KEY_RE.pattern for n in team_key_nodes)

    slots_nodes = [_resolve_ref(schema, n) for n in _find_schema_node(schema, "slots")]
    assert slots_nodes
    assert slots_nodes[0]["minItems"] == 4 and slots_nodes[0]["maxItems"] == 4

    # Cross-check canonical fixture against both JSON Schema and Python parse_meta().
    _validate_against_schema(fixture, schema, schema)
    parsed = parse_meta(fixture)
    assert parsed.version == fixture["version"]


def test_weekly_workflow_structure_wiring_and_secret_hygiene() -> None:
    text = WORKFLOW_PATH.read_text(encoding="utf-8")
    workflow = json.loads(text)

    assert isinstance(workflow.get("name"), str) and workflow["name"].strip()
    assert workflow.get("active") is False
    assert workflow.get("settings", {}).get("executionOrder") == "v1"

    nodes = workflow.get("nodes")
    connections = workflow.get("connections")
    assert isinstance(nodes, list) and len(nodes) >= 8
    assert isinstance(connections, dict) and connections

    node_names: set[str] = set()
    node_ids: set[str] = set()
    node_types: set[str] = set()
    code_bodies: list[str] = []
    http_urls: list[str] = []

    for node in nodes:
        assert isinstance(node.get("id"), str) and node["id"].strip()
        assert isinstance(node.get("name"), str) and node["name"].strip()
        assert isinstance(node.get("type"), str) and node["type"].strip()
        assert isinstance(node.get("typeVersion"), int | float)
        assert isinstance(node.get("position"), list) and len(node["position"]) == 2
        assert node["id"] not in node_ids
        assert node["name"] not in node_names
        node_ids.add(node["id"])
        node_names.add(node["name"])
        node_types.add(node["type"])

        params = node.get("parameters", {})
        if isinstance(params, dict):
            js = params.get("jsCode")
            if isinstance(js, str):
                code_bodies.append(js)
            url = params.get("url")
            if isinstance(url, str):
                http_urls.append(url)

    assert "n8n-nodes-base.scheduleTrigger" in node_types
    assert "n8n-nodes-base.manualTrigger" in node_types
    assert "n8n-nodes-base.httpRequest" in node_types
    assert "n8n-nodes-base.merge" in node_types
    assert "n8n-nodes-base.code" in node_types
    assert "n8n-nodes-base.if" in node_types or "n8n-nodes-base.switch" in node_types

    all_code = "\n".join(code_bodies)
    # Prompt/validation code checks: fence stripping, schema_version 1, atomic write.
    assert "JSON.parse" in all_code
    assert "```" in all_code
    assert "schema_version" in all_code
    assert "renameSync" in all_code
    assert "mkdirSync" in all_code

    # Publish routing & env var references (no hardcoded secrets).
    for expected_var in (
        "META_PUBLISH_MODE",
        "META_OUTPUT_PATH",
        "META_R2_UPLOAD_URL",
        "META_R2_UPLOAD_TOKEN",
        "META_LLM_BASE_URL",
        "META_LLM_MODEL",
        "META_LLM_TEAMS_MODEL",
        "META_LLM_BUILDS_MODEL",
        "META_LLM_MAX_TOKENS",
        "META_CHAR_BATCH_SIZE",
        "META_LLM_API_KEY",
        "META_GAME8_TEAMS_SOURCE_URL",
        "META_PRYDWEN_CHARS_SOURCE_URL",
        "META_ASTRAVOY_TEAMS_SOURCE_URL",
        "META_ASTRAVOY_META_SOURCE_URL",
        "META_AZA_ABYSS_SOURCE_URL",
        "META_GAME8_TIER_SOURCE_URL",
        "META_GENSHINGG_BUILDS_SOURCE_URL",
        "META_AMBR_AVATAR_URL",
        "META_AMBR_WEAPON_URL",
        "META_AMBR_RELIQUARY_URL",
        "META_KQM_SOURCE_URL",
        "META_KQM_GUIDES",
        "META_KQM_GUIDE_CHARS",
    ):
        assert expected_var in text
    http_nodes = [n for n in nodes if n.get("type") == "n8n-nodes-base.httpRequest"]
    assert len(http_nodes) >= 17  # 11 web + 3 Ambr + 2 LLM + optional R2 PUT
    assert any("PUT" == node.get("parameters", {}).get("method") for node in nodes)
    assert not re.search(r"sk-[A-Za-z0-9]{16,}", text)
    assert not re.search(r"Bearer\s+[A-Za-z0-9._-]{16,}", text)

    # The app's tokens are read only by the upload and the two Game8 fetches. The fetches
    # send them only through the source relay, so with no relay set Game8 never sees them.
    readers: dict[str, list[str]] = {}
    for node in http_nodes:
        for header in node["parameters"].get("headerParameters", {}).get("parameters", []):
            if re.search(r"CF_ACCESS_CLIENT_(ID|SECRET)|META_R2_UPLOAD_TOKEN", header["value"]):
                readers.setdefault(node["name"], []).append(header["value"])
    assert set(readers) == {
        "Upload meta.json to R2",
        "Fetch Game8 Best Teams",
        "Fetch Game8 Tier List",
    }
    for name in ("Fetch Game8 Best Teams", "Fetch Game8 Tier List"):
        assert len(readers[name]) == 3
        assert all(v.startswith("={{ $json.sourceRelayUrl ? ") for v in readers[name]), name
    for token in ("CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET"):
        uses = re.findall(rf"\$env(?:\.|\[['\"]){token}", text)
        assert len(uses) == 3, f"{token} should only be read by the upload and the Game8 fetches"
    upload = next(n for n in nodes if n.get("name") == "Upload meta.json to R2")
    header_names = {h["name"] for h in upload["parameters"]["headerParameters"]["parameters"]}
    assert {"CF-Access-Client-Id", "CF-Access-Client-Secret"} <= header_names
    assert upload["parameters"]["options"]["redirect"] == {"redirect": {"followRedirects": False}}

    # Every connection target references a real node in the workflow.
    for source_name, outputs in connections.items():
        assert source_name in node_names
        main_branches = outputs.get("main", [])
        for branch in main_branches:
            for edge in branch:
                assert edge["node"] in node_names

    # KQM reads its index page first, picks the quick guides, then fetches each one.
    def targets(name: str) -> set[str]:
        return {e["node"] for b in connections.get(name, {}).get("main", []) for e in b}

    assert "Fetch KeqingMains Index" in targets("Config / Context")
    assert "Fetch KeqingMains Guides" not in targets("Config / Context")
    assert targets("Fetch KeqingMains Index") == {"Pick KeqingMains Quick Guides"}
    assert targets("Pick KeqingMains Quick Guides") == {"Fetch KeqingMains Guides"}
    assert targets("Fetch KeqingMains Guides") == {"Merge Guides A"}
    by_name = {n["name"]: n for n in nodes}
    assert by_name["Fetch KeqingMains Guides"]["parameters"]["url"] == "={{ $json.url }}"
    assert by_name["Fetch KeqingMains Index"]["parameters"]["url"] == "={{ $json.kqmUrl }}"


def test_game8_goes_through_the_source_relay_only_when_one_is_set(tmp_path: Path) -> None:
    """Game8 challenges Google Cloud, so the VM fetches it through the app; the PC fetches it."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node executable not available")

    workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    by_name = {n["name"]: n for n in workflow["nodes"]}
    cfg_js = by_name["Config / Context"]["parameters"]["jsCode"]
    runner_js = """
const fs = require('fs');
const data = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const cfgFn = new Function('$env', data.cfgJs);
const pick = (env) => {
  const c = cfgFn(env)[0].json;
  return {
    relay: c.sourceRelayUrl,
    teams: c.game8TeamsFetchUrl,
    tier: c.game8TierFetchUrl,
    teamsSource: c.game8TeamsUrl,
    tierSource: c.game8TierUrl,
  };
};
process.stdout.write(JSON.stringify({
  direct: pick({}),
  relay: pick({ META_SOURCE_RELAY_URL: ' https://app.example.com/api/sources/ ' }),
}));
"""
    runner_file = tmp_path / "relay_runner.js"
    data_file = tmp_path / "relay_data.json"
    runner_file.write_text(runner_js, encoding="utf-8")
    data_file.write_text(json.dumps({"cfgJs": cfg_js}), encoding="utf-8")
    proc = subprocess.run([node, str(runner_file), str(data_file)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    res = json.loads(proc.stdout)

    game8_teams = "https://game8.co/games/Genshin-Impact/archives/301819"
    game8_tier = "https://game8.co/games/Genshin-Impact/archives/297465"
    assert res["direct"] == {
        "relay": "",
        "teams": game8_teams,
        "tier": game8_tier,
        "teamsSource": game8_teams,
        "tierSource": game8_tier,
    }
    # Through the relay the fetch goes to the app, but meta.json still credits Game8.
    assert res["relay"] == {
        "relay": "https://app.example.com/api/sources",
        "teams": "https://app.example.com/api/sources/game8-teams",
        "tier": "https://app.example.com/api/sources/game8-tier",
        "teamsSource": game8_teams,
        "tierSource": game8_tier,
    }
    assert (
        by_name["Fetch Game8 Best Teams"]["parameters"]["url"] == "={{ $json.game8TeamsFetchUrl }}"
    )
    assert by_name["Fetch Game8 Tier List"]["parameters"]["url"] == "={{ $json.game8TierFetchUrl }}"
    for name in ("Fetch Game8 Best Teams", "Fetch Game8 Tier List"):
        redirect = by_name[name]["parameters"]["options"]["redirect"]["redirect"]
        assert redirect == {"followRedirects": "={{ !$json.sourceRelayUrl }}"}


def test_docker_compose_defines_postgres_and_n8n_services() -> None:
    compose = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
    services = compose["services"]
    assert "postgres" in services
    assert "n8n" in services

    pg = services["postgres"]
    assert pg["image"].startswith("postgres:16")
    assert "healthcheck" in pg
    assert any("pg_isready" in str(part) for part in pg["healthcheck"]["test"])
    assert pg.get("volumes")

    n8n = services["n8n"]
    assert "n8n" in n8n["image"]
    assert n8n["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert any(":5678" in str(p) for p in n8n["ports"])

    volumes = [str(v) for v in n8n["volumes"]]
    assert any("./output:/data/meta" in v for v in volumes)
    assert any("./workflows:/data/workflows" in v for v in volumes)
    assert any("./schema:/data/schema" in v for v in volumes)

    env = n8n["environment"]
    env_text = (
        "\n".join(f"{k}={v}" for k, v in env.items()) if isinstance(env, dict) else "\n".join(env)
    )
    for required_var in (
        "DB_TYPE",
        "N8N_BLOCK_ENV_ACCESS_IN_NODE",
        "N8N_SECURE_COOKIE",
        "META_OUTPUT_PATH",
        "META_PUBLISH_MODE",
        "META_R2_UPLOAD_URL",
        "META_R2_UPLOAD_TOKEN",
    ):
        assert required_var in env_text

    if isinstance(env, dict):
        assert str(env["N8N_BLOCK_ENV_ACCESS_IN_NODE"]).lower() == "false"
        assert str(env["DB_POSTGRESDB_SSL_REJECT_UNAUTHORIZED"]).endswith(":-true}")
    else:
        assert any(str(item).startswith("N8N_BLOCK_ENV_ACCESS_IN_NODE=false") for item in env)
        assert any(
            str(item).startswith("DB_POSTGRESDB_SSL_REJECT_UNAUTHORIZED=")
            and str(item).endswith(":-true}")
            for item in env
        )


@pytest.mark.skipif(
    not OUTPUT_META_PATH.is_file(),
    reason="Local gitignored meta-n8n/output/meta.json not present",
)
def test_checked_in_output_meta_json_passes_schema_and_ambr_semantics() -> None:
    assert OUTPUT_META_PATH.is_file()
    raw = json.loads(OUTPUT_META_PATH.read_text(encoding="utf-8"))
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    _validate_against_schema(raw, schema, schema)
    meta = parse_meta(raw)

    assert len(meta.characters) >= 30
    assert len(meta.teams) >= 15
    assert len({t.rank for t in meta.teams}) >= 10
    assert {t.mode for t in meta.teams} >= {"abyss", "stygian", "theater"}
    assert {c.tier for c in meta.characters} == set(VALID_TIERS)

    if AMBR_72F1_DIR.is_dir():
        ambr = _read_cached(AMBR_72F1_DIR)
        assert validate_meta_semantics(meta, ambr) == ()
    else:
        assert validate_meta_semantics(meta) == ()


def test_workflow_build_llm_prompt_js_extracts_next_data_and_fails_on_empty_sources(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node executable not available")

    workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    prompt_node = next(n for n in workflow["nodes"] if n["name"] == "Build Teams & Roster Prompt")
    prompt_js = prompt_node["parameters"]["jsCode"]

    next_data_payload = {
        "props": {
            "pageProps": {
                "tierList": [
                    {"name": "Mavuika", "tier": "S+", "role": "On-Field DPS", "notes": "Melt"},
                    {"name": "Skirk", "tier": "S+", "role": "On-Field DPS", "notes": "Freeze"},
                    {"name": "Escoffier", "tier": "S+", "role": "Sub-DPS", "notes": "Cryo shred"},
                ]
                * 3
            }
        }
    }
    html_next_data = (
        '<html><head><script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(next_data_payload)
        + "</script></head><body><main>Fallback text</main></body></html>"
    )
    long_records = ",".join(
        f'{{"className":"card-row p-4","team":"Flins Ineffa Columbina Sucrose #{i}","usage":39.4}}'
        for i in range(450)
    )
    flight_blob = (
        '1:I[12345,["/_next/static/chunks/abc.js"],"default"]\n'
        '2:["$Sreact.fragment"]\n'
        f"3:[{long_records},TAIL_MARKER_PRESERVED]"
    )
    html_flight = (
        "<html><body><script>self.__next_f.push([1,"
        + json.dumps(flight_blob)
        + "])</script></body></html>"
    )

    ambr_avatar_payload = json.dumps(
        {
            "response": 200,
            "data": {
                "items": {
                    "10000089": {
                        "id": 10000089,
                        "rank": 5,
                        "name": "Furina",
                        "weaponType": "WEAPON_SWORD_ONE_HAND",
                    },
                    "10000005-cryo": {
                        "id": "10000005-cryo",
                        "rank": 5,
                        "name": "Traveler",
                        "element": "Ice",
                        "weaponType": "WEAPON_SWORD_ONE_HAND",
                    },
                    "10000007-cryo": {
                        "id": "10000007-cryo",
                        "rank": 5,
                        "name": "Traveler",
                        "element": "Ice",
                        "weaponType": "WEAPON_SWORD_ONE_HAND",
                    },
                }
            },
        }
    )
    ambr_weapon_payload = json.dumps(
        {
            "response": 200,
            "data": {
                "items": {
                    "11509": {
                        "id": 11509,
                        "rank": 5,
                        "type": "WEAPON_SWORD_ONE_HAND",
                        "name": "Splendor of Tranquil Waters",
                    },
                    "14402": {
                        "id": 14402,
                        "rank": 4,
                        "type": "WEAPON_CATALYST",
                        "name": "The Widsith",
                    },
                }
            },
        }
    )
    ambr_reliquary_payload = json.dumps(
        {
            "response": 200,
            "data": {
                "items": {
                    "15040": {
                        "id": 15040,
                        "name": "Finale of the Deep Galleries",
                        "levelList": [4, 5],
                    }
                }
            },
        }
    )

    runner_js = """
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const fn = new Function('$input', '$', 'require', input.jsCode);
const cfg = {
  defaultVersion: '7.2-2026w50',
  gameVersion: '7.2',
  outputPath: '/data/meta/meta.json',
  publishMode: 'local',
  llmModel: 'gpt-4o-mini',
  llmTeamsModel: 'gemini-3.5-pro',
  llmBuildsModel: 'gemini-3.5-flash',
  llmMaxTokens: null,
  charBatchSize: 20,
  abyssUrl: 'https://www.prydwen.gg/genshin-impact/tier-list',
  theaterUrl: 'https://genshin.gg/teams/',
  kqmUrl: 'https://keqingmains.com/',
  helperUrl: 'https://genshin-builds.com/en/teams',
};
const fakeRequire = (mod) => {
  if (mod === 'fs') return { readFileSync: () => '{}' };
  throw new Error('Unexpected require: ' + mod);
};

const results = {};
for (const [caseName, nodes] of Object.entries(input.cases)) {
  const $input = { all: () => [{ json: { ok: true } }] };
  const $ = (name) => {
    if (name === 'Config / Context') return { first: () => ({ json: cfg }) };
    // A list stands for a node that output several items (one per KQM quick guide).
    if (Array.isArray(nodes[name])) return { all: () => nodes[name].map((json) => ({ json })) };
    if (nodes[name]) return { all: () => [{ json: nodes[name] }] };
    return { all: () => [{ json: { statusCode: 404, data: '' } }] };
  };
  try {
    const out = fn($input, $, fakeRequire);
    const body = out[0].json.llmRequestBody;
    results[caseName] = {
      ok: true,
      validSourceCount: out[0].json.validSourceCount,
      ambrAvatars: out[0].json.ambrAvatars,
      ambrWeaponsByType: out[0].json.ambrWeaponsByType,
      ambrArtifactSets: out[0].json.ambrArtifactSets,
      model: body.model,
      responseFormat: body.response_format,
      hasMaxTokens: Object.prototype.hasOwnProperty.call(body, 'max_tokens'),
      systemPrompt: body.messages[0].content,
      userPrompt: JSON.parse(body.messages[1].content),
    };
  } catch (err) {
    results[caseName] = { ok: false, error: String(err && err.message ? err.message : err) };
  }
}
process.stdout.write(JSON.stringify(results));
"""
    runner_file = tmp_path / "prompt_runner.js"
    data_file = tmp_path / "prompt_data.json"
    runner_file.write_text(runner_js, encoding="utf-8")
    data_file.write_text(
        json.dumps(
            {
                "jsCode": prompt_js,
                "cases": {
                    "structured": {
                        "Fetch Spiral Abyss Usage": {"statusCode": 200, "data": html_next_data},
                        "Fetch AstraVoy Team Rankings": {"statusCode": 200, "data": html_flight},
                        "Fetch KeqingMains Guides": {
                            "statusCode": 500,
                            "data": "Server Error" * 40,
                        },
                        "Fetch Helper Team Guides": {"statusCode": 200, "data": "short"},
                        "Fetch Ambr Avatars": {"statusCode": 200, "data": ambr_avatar_payload},
                        "Fetch Ambr Weapons": {"statusCode": 200, "data": ambr_weapon_payload},
                        "Fetch Ambr Reliquary": {
                            "statusCode": 200,
                            "data": ambr_reliquary_payload,
                        },
                    },
                    "all_failed": {
                        "Fetch Spiral Abyss Usage": {
                            "statusCode": 503,
                            "data": "Service Unavailable",
                        },
                        "Fetch Imaginarium Theater Usage": {"error": "ETIMEDOUT"},
                        "Fetch KeqingMains Guides": {"statusCode": 200, "data": "<html></html>"},
                        "Fetch Helper Team Guides": {"statusCode": 404, "data": ""},
                    },
                    "kqm_guides": {
                        "Pick KeqingMains Quick Guides": [
                            {
                                "slug": "arlecchino",
                                "url": "https://kqm.invalid/q/arlecchino-quickguide/",
                            },
                            {"slug": "skirk", "url": "https://kqm.invalid/q/skirk-quickguide/"},
                            {"slug": "nahida", "url": "https://kqm.invalid/q/nahida-quickguide/"},
                        ],
                        "Fetch KeqingMains Guides": [
                            {"statusCode": 200, "data": _kqm_guide_html("Arlecchino")},
                            {"statusCode": 404, "data": ""},
                            {"statusCode": 200, "data": _kqm_guide_html("Nahida")},
                        ],
                    },
                    "kqm_no_guides": {
                        "Fetch Spiral Abyss Usage": {"statusCode": 200, "data": html_next_data},
                        "Pick KeqingMains Quick Guides": [
                            {"slug": "", "url": "https://kqm.invalid/"}
                        ],
                        "Fetch KeqingMains Guides": [
                            {"statusCode": 200, "data": "<html>" + "Home page " * 80 + "</html>"}
                        ],
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    proc = subprocess.run([node, str(runner_file), str(data_file)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    results = json.loads(proc.stdout)

    ok_res = results["structured"]
    assert ok_res["ok"] is True
    assert ok_res["validSourceCount"] == 2
    assert ok_res["model"] == "gemini-3.5-pro"
    assert ok_res["responseFormat"]["type"] == "json_schema"
    assert ok_res["responseFormat"]["json_schema"]["strict"] is True
    assert ok_res["responseFormat"]["json_schema"]["name"] == "stage1_teams_and_roster"
    stage1_props = ok_res["responseFormat"]["json_schema"]["schema"]["properties"]
    assert "teams" in stage1_props and "roster" in stage1_props
    assert ok_res["hasMaxTokens"] is False
    assert "MINIFIED" in ok_res["systemPrompt"]
    # The prompt says what a required slot is and keeps limited-roster versions as teams.
    assert "a different carry is a different team" in ok_res["systemPrompt"]
    assert "every slot that lists substitutes is required=false" in ok_res["systemPrompt"]
    assert "limited-roster version of an archetype" in ok_res["systemPrompt"]
    assert "Finale of the Deep Galleries" in ok_res["systemPrompt"]
    assert "The Widsith" in ok_res["systemPrompt"]

    # Ambr dedup & canonical grounding checks
    avatar_names = [a["name"] for a in ok_res["ambrAvatars"]]
    assert avatar_names == ["Furina", "Traveler (Cryo)"]
    assert "Splendor of Tranquil Waters" in ok_res["ambrWeaponsByType"]["Sword"]
    assert "The Widsith" in ok_res["ambrWeaponsByType"]["Catalyst"]
    assert ok_res["ambrArtifactSets"] == ["Finale of the Deep Galleries"]

    guide_excerpts = {e["name"]: e for e in ok_res["userPrompt"]["build_guide_team_excerpts"]}
    usage_excerpts = {e["name"]: e for e in ok_res["userPrompt"]["endgame_usage_excerpts"]}
    assert "fetched_excerpts" not in ok_res["userPrompt"]
    assert list(ok_res["userPrompt"].keys()).index("build_guide_team_excerpts") < list(
        ok_res["userPrompt"].keys()
    ).index("endgame_usage_excerpts")
    assert "build_guide_team_excerpts" in ok_res["systemPrompt"]
    assert "endgame_usage_excerpts" in ok_res["systemPrompt"]
    assert "[NEXT_DATA]" in usage_excerpts["Prydwen Tier List"]["excerpt"]
    assert "Mavuika" in usage_excerpts["Prydwen Tier List"]["excerpt"]
    astravoy_excerpt = usage_excerpts["AstraVoy Team Rankings"]["excerpt"]
    assert "[NEXT_FLIGHT]" in astravoy_excerpt
    assert "TAIL_MARKER_PRESERVED" in astravoy_excerpt
    assert "card-row p-4" not in astravoy_excerpt
    assert "1:I[" not in astravoy_excerpt
    assert guide_excerpts["KeqingMains Quick Guides"]["error"] == "HTTP 500"
    assert "Excerpt too short" in guide_excerpts["GenshinBuilds Meta Teams"]["error"]
    assert "Genshin.gg Meta Teams" in guide_excerpts
    assert "Game8 Best Teams" in guide_excerpts
    assert "Game8 Tier List" in guide_excerpts
    assert "Genshin.gg Character Builds" in guide_excerpts
    assert "AstraVoy Endgame Meta" in usage_excerpts
    assert "AZA.GG Spiral Abyss" in usage_excerpts

    fail_res = results["all_failed"]
    assert fail_res["ok"] is False
    assert "All meta sources failed" in fail_res["error"]

    # KQM: each fetched quick guide contributes its team and build sections, trimmed, and a
    # guide that failed is named without sinking the others.
    kqm_res = results["kqm_guides"]
    assert kqm_res["ok"] is True
    kqm = {e["name"]: e for e in kqm_res["userPrompt"]["build_guide_team_excerpts"]}[
        "KeqingMains Quick Guides"
    ]
    assert kqm["error"] is None
    excerpt = kqm["excerpt"]
    assert "[Arlecchino Quick Guide] TEAMS:" in excerpt
    assert "[Nahida Quick Guide] TEAMS:" in excerpt
    # Archetype intros, example teams and limited-roster alternatives all make it in, even
    # though the last section is long: every kept section gets a share of the space.
    assert "Arlecchino Forward Melt intro" in excerpt
    assert "Arlecchino Forward Melt example team" in excerpt
    assert "Arlecchino limited roster alternative" in excerpt
    assert "BUILD:" in excerpt and "Arlecchino weapon pick" in excerpt
    assert "Arlecchino sands ATK%" in excerpt
    # The notation legend, teambuilding prose, teammate notes, other sets, the intro and the
    # credits are left out.
    for dropped in (
        "legend-marker",
        "teambuilding-marker",
        "teammates-marker",
        "other-sets-marker",
        "intro-marker",
        "credits-marker",
    ):
        assert dropped not in excerpt
    assert "[UNAVAILABLE] skirk: HTTP 404" in excerpt
    # Each guide is held to the 12000-character default, plus its label.
    for block in excerpt.split("\n\n"):
        assert len(block) <= 12000 + 64

    none_res = results["kqm_no_guides"]
    assert none_res["ok"] is True
    kqm_none = {e["name"]: e for e in none_res["userPrompt"]["build_guide_team_excerpts"]}[
        "KeqingMains Quick Guides"
    ]
    assert kqm_none["error"] == "No quick guides found on the index page"
    assert kqm_none["excerpt"] == ""


def _kqm_guide_html(name: str) -> str:
    """A cut-down KQM quick guide: intro, artifacts, weapons, teams and credits."""
    filler = " ".join(f"{name} team note {i}." for i in range(900))
    return (
        f"<html><body><h1>{name} Quick Guide</h1>"
        f"<p>intro-marker {name} overview</p>"
        f"<h2>Artifacts</h2><h3>Artifact Stats</h3><p>{name} sands ATK%</p>"
        "<h3>Other Sets</h3><p>other-sets-marker</p>"
        f"<h2>Weapons</h2><li>{name} weapon pick</li>"
        "<h1>Teams</h1><p>legend-marker N = Normal Attack</p>"
        "<h2>Teambuilding</h2><p>teambuilding-marker</p>"
        "<h2>Notable Teammates</h2><h4>Pyro</h4><p>teammates-marker</p>"
        f"<h2>Forward Melt</h2><p>{name} Forward Melt intro</p>"
        f"<h3>Example Teams</h3><p>{name} Forward Melt example team</p>"
        f"<h3>Limited Roster Alternatives</h3><p>{name} limited roster alternative</p>"
        f"<p>{filler}</p>"
        "<h2>Credits</h2><p>credits-marker</p></body></html>"
    )


def test_pick_kqm_quick_guides_from_the_index_page(tmp_path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node executable not available")

    workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    pick_js = next(n for n in workflow["nodes"] if n["name"] == "Pick KeqingMains Quick Guides")[
        "parameters"
    ]["jsCode"]
    index_html = (
        "<html><body>"
        '<a href="https://kqm.invalid/q/arlecchino-quickguide/">Arlecchino</a>'
        '<a href="/q/hu-tao-quickguide/">Hu Tao</a>'
        '<a href="https://kqm.invalid/q/arlecchino-quickguide/">again</a>'
        '<a href="https://kqm.invalid/q/bennett-quickguide/">Bennett</a>'
        '<a href="https://kqm.invalid/arlecchino/">full guide</a>'
        "</body></html>"
    )
    runner_js = """
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const fn = new Function('$input', '$', input.jsCode);
const results = {};
for (const [caseName, c] of Object.entries(input.cases)) {
  const $input = { all: () => [{ json: c.index }] };
  const $ = (name) => ({ first: () => ({ json: c.cfg }) });
  results[caseName] = fn($input, $).map((item) => item.json);
}
process.stdout.write(JSON.stringify(results));
"""
    cfg = {"kqmUrl": "https://kqm.invalid/", "kqmGuides": ["arlecchino", "hu-tao", "skirk"]}
    runner_file = tmp_path / "pick_runner.js"
    data_file = tmp_path / "pick_data.json"
    runner_file.write_text(runner_js, encoding="utf-8")
    data_file.write_text(
        json.dumps(
            {
                "jsCode": pick_js,
                "cases": {
                    "found": {"cfg": cfg, "index": {"statusCode": 200, "data": index_html}},
                    "index_failed": {"cfg": cfg, "index": {"statusCode": 503, "data": "down"}},
                },
            }
        ),
        encoding="utf-8",
    )
    proc = subprocess.run([node, str(runner_file), str(data_file)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    results = json.loads(proc.stdout)

    # Only wanted guides that the index links to, once each, in the configured order, with
    # relative links resolved. Guides the index doesn't list are reported.
    assert results["found"] == [
        {
            "url": "https://kqm.invalid/q/arlecchino-quickguide/",
            "slug": "arlecchino",
            "missing": ["skirk"],
        },
        {"url": "https://kqm.invalid/q/hu-tao-quickguide/", "slug": "hu-tao", "missing": []},
    ]
    # With nothing to fetch, one slug-less item goes on so the prompt step reports the failure.
    assert results["index_failed"] == [
        {"url": "https://kqm.invalid/", "slug": "", "missing": ["arlecchino", "hu-tao", "skirk"]}
    ]


def test_workflow_two_stage_batching_two_models_and_truncation_detection(tmp_path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node executable not available")

    workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    nodes = {
        n["name"]: n["parameters"]["jsCode"]
        for n in workflow["nodes"]
        if "jsCode" in n["parameters"]
    }

    base_fixture = json.loads(VALID_FIXTURE.read_text(encoding="utf-8"))
    # Keep a minimal self-contained 1-team + 4-character payload so Split produces 2 batches of 2.
    chars = base_fixture["characters"][:4]
    fixture = {
        **base_fixture,
        "characters": chars,
        "teams": [base_fixture["teams"][0]],
    }
    stage1_teams = fixture["teams"]
    stage1_roster = [{"name": ch["name"], "tier": ch["tier"], "role": ch["role"]} for ch in chars]
    ambr_avatars = [
        {
            "name": chars[0]["name"],
            "hoyo_id": chars[0]["hoyo_id"],
            "weapon_type": "Catalyst",
            "rarity": 5,
        },
        {
            "name": chars[1]["name"],
            "hoyo_id": chars[1]["hoyo_id"],
            "weapon_type": "Sword",
            "rarity": 5,
        },
        {
            "name": chars[2]["name"],
            "hoyo_id": chars[2]["hoyo_id"],
            "weapon_type": "Sword",
            "rarity": 4,
        },
        {
            "name": chars[3]["name"],
            "hoyo_id": chars[3]["hoyo_id"],
            "weapon_type": "Sword",
            "rarity": 4,
        },
    ]

    runner_js = """
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));

const cfgFn = new Function('$env', input.nodes['Config / Context']);
const splitFn = new Function('$input', '$', input.nodes['Split Character Batches']);
const assembleFn = new Function('$input', '$', input.nodes['Assemble Meta Payload']);
const validateFn = new Function('$input', '$env', '$', input.nodes['Validate & Normalize']);

const cfgDefault = cfgFn({ META_LLM_MODEL: 'base-model' })[0].json;
const cfgTwoModel = cfgFn({
  META_LLM_MODEL: 'base-model',
  META_LLM_TEAMS_MODEL: 'gemini-3.5-pro',
  META_LLM_BUILDS_MODEL: 'gemini-3.5-flash',
  META_LLM_MAX_TOKENS: '49152',
  META_CHAR_BATCH_SIZE: '2',
})[0].json;

const stage1Ctx = {
  sources: input.fixture.sources,
  fetchedAt: input.fixture.generated_at,
  ambrAvatars: input.ambrAvatars,
  ambrWeaponsByType: {
    Catalyst: ['A Thousand Floating Dreams', 'The Widsith'],
    Sword: ['Favonius Sword', 'Sacrificial Sword'],
    Bow: ['Favonius Warbow'],
  },
  ambrArtifactSets: ['Deepwood Memories', 'Noblesse Oblige'],
  buildExcerpts: [{ name: 'Prydwen Character Builds', kind: 'build_guide', excerpt: 'Guide text' }],
};

function runSplit(cfg, choice) {
  const $input = { first: () => ({ json: { choices: [choice] } }) };
  const $ = (name) => {
    if (name === 'Config / Context') return { first: () => ({ json: cfg }) };
    if (name === 'Build Teams & Roster Prompt') return { first: () => ({ json: stage1Ctx }) };
    throw new Error('Unexpected node: ' + name);
  };
  try {
    const items = splitFn($input, $);
    return {
      ok: true,
      count: items.length,
      models: items.map((it) => it.json.llmRequestBody.model),
      maxTokens: items.map((it) => it.json.llmRequestBody.max_tokens ?? null),
      batchChars: items.map((it) => it.json.batchChars.map((c) => c.name)),
      weaponTypesInPrompt: items.map((it) =>
        Object.keys(JSON.parse(it.json.llmRequestBody.messages[1].content).allowed_weapons_by_type)
      ),
      systemPrompt: items[0].json.llmRequestBody.messages[0].content,
      responseFormat: items[0].json.llmRequestBody.response_format,
      items,
    };
  } catch (err) {
    return { ok: false, error: String(err && err.message ? err.message : err) };
  }
}

const splitBatchCfg = { ...cfgTwoModel, charBatchSize: 2 };
const stage1Truncated = runSplit(splitBatchCfg, {
  finish_reason: 'MAX_TOKENS',
  message: { content: '{"teams":[{"key":"t1"' },
});

const splitOk = runSplit(splitBatchCfg, {
  finish_reason: 'stop',
  message: { content: JSON.stringify({ teams: input.stage1Teams, roster: input.stage1Roster }) },
});

function runAssemble(cfg, batchChoices, splitItems) {
  const $input = { all: () => batchChoices.map((c) => ({ json: { choices: [c] } })) };
  const $ = (name) => {
    if (name === 'Config / Context') return { first: () => ({ json: cfg }) };
    if (name === 'Build Teams & Roster Prompt') return { first: () => ({ json: stage1Ctx }) };
    if (name === 'Split Character Batches') return { all: () => splitItems };
    throw new Error('Unexpected node: ' + name);
  };
  try {
    const res = assembleFn($input, $);
    return { ok: true, payload: res[0].json };
  } catch (err) {
    return { ok: false, error: String(err && err.message ? err.message : err) };
  }
}

const batch0Chars = [{ ...input.chars[0], hoyo_id: null }, input.chars[1]];
const batch1Chars = [input.chars[2], input.chars[3]];

const stage2Truncated = runAssemble(
  cfgTwoModel,
  [
    { finish_reason: 'stop', message: { content: JSON.stringify({ characters: batch0Chars }) } },
    { finish_reason: 'length', message: { content: '{"characters":[{"name":"Yel' } },
  ],
  splitOk.items
);

const assembledOk = runAssemble(
  cfgTwoModel,
  [
    { finish_reason: 'stop', message: { content: JSON.stringify({ characters: batch0Chars }) } },
    {
      finish_reason: 'stop',
      message: { content: JSON.stringify({ characters: batch1Chars }) + '[instruction]' },
    },
  ],
  splitOk.items
);

const stage2BadJson = runAssemble(
  cfgTwoModel,
  [
    {
      finish_reason: 'stop',
      message: {
        content: '{"characters":[{"name":"Nahida" "tier":"S+"}]}',
      },
    },
    { finish_reason: 'stop', message: { content: JSON.stringify({ characters: batch1Chars }) } },
  ],
  splitOk.items
);

const validate$ = (name) => {
  if (name === 'Config / Context') return { first: () => ({ json: cfgTwoModel }) };
  if (name === 'Build Teams & Roster Prompt') return { first: () => ({ json: stage1Ctx }) };
  throw new Error('Unexpected node: ' + name);
};
const validated = validateFn(
  { first: () => ({ json: assembledOk.payload }) },
  { META_PUBLISH_MODE: 'local' },
  validate$
)[0].json;

let directTruncError = null;
try {
  validateFn(
    {
      first: () => ({
        json: {
          choices: [
            { finish_reason: 'length', message: { content: '{"schema_version":1' } },
          ],
        },
      }),
    },
    { META_PUBLISH_MODE: 'local' },
    validate$
  );
} catch (err) {
  directTruncError = String(err && err.message ? err.message : err);
}

let directBadJsonError = null;
try {
  validateFn(
    {
      first: () => ({
        json: {
          choices: [
            {
              finish_reason: 'stop',
              message: { content: '{"schema_version":1 "broken":true}' },
            },
          ],
        },
      }),
    },
    { META_PUBLISH_MODE: 'local' },
    validate$
  );
} catch (err) {
  directBadJsonError = String(err && err.message ? err.message : err);
}

process.stdout.write(JSON.stringify({
  cfgDefault: {
    teamsModel: cfgDefault.llmTeamsModel,
    buildsModel: cfgDefault.llmBuildsModel,
    maxTokens: cfgDefault.llmMaxTokens,
    batchSize: cfgDefault.charBatchSize,
  },
  cfgTwoModel: {
    teamsModel: cfgTwoModel.llmTeamsModel,
    buildsModel: cfgTwoModel.llmBuildsModel,
    maxTokens: cfgTwoModel.llmMaxTokens,
    batchSize: cfgTwoModel.charBatchSize,
  },
  stage1Truncated,
  splitSummary: {
    ok: splitOk.ok,
    count: splitOk.count,
    models: splitOk.models,
    maxTokens: splitOk.maxTokens,
    batchChars: splitOk.batchChars,
    weaponTypesInPrompt: splitOk.weaponTypesInPrompt,
    hasMinified: splitOk.systemPrompt.includes('MINIFIED'),
    responseFormat: splitOk.responseFormat,
  },
  stage2Truncated,
  stage2BadJson,
  assembledCharHoyoIds: assembledOk.payload.characters.map((c) => [c.name, c.hoyo_id]),
  validated: {
    chars: validated.meta.characters.length,
    teams: validated.meta.teams.length,
    isPretty: validated.metaJson.includes('\\n  '),
  },
  directTruncError,
  directBadJsonError,
}));
"""
    runner_file = tmp_path / "two_stage_runner.js"
    data_file = tmp_path / "two_stage_data.json"
    runner_file.write_text(runner_js, encoding="utf-8")
    data_file.write_text(
        json.dumps(
            {
                "nodes": nodes,
                "fixture": fixture,
                "stage1Teams": stage1_teams,
                "stage1Roster": stage1_roster,
                "chars": chars,
                "ambrAvatars": ambr_avatars,
            }
        ),
        encoding="utf-8",
    )

    proc = subprocess.run([node, str(runner_file), str(data_file)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    res = json.loads(proc.stdout)

    assert res["cfgDefault"] == {
        "teamsModel": "base-model",
        "buildsModel": "base-model",
        "maxTokens": None,
        "batchSize": 20,
    }
    assert res["cfgTwoModel"] == {
        "teamsModel": "gemini-3.5-pro",
        "buildsModel": "gemini-3.5-flash",
        "maxTokens": 49152,
        "batchSize": 5,  # clamped to minimum 5 by Config / Context
    }
    assert res["stage1Truncated"]["ok"] is False
    assert "truncated at max_tokens" in res["stage1Truncated"]["error"]

    stage2_rf = res["splitSummary"].pop("responseFormat")
    assert stage2_rf["type"] == "json_schema"
    assert stage2_rf["json_schema"]["strict"] is True
    assert stage2_rf["json_schema"]["name"] == "stage2_character_builds"
    char_props = stage2_rf["json_schema"]["schema"]["properties"]["characters"]["items"][
        "properties"
    ]
    assert char_props["key_constellations"]["items"] == {
        "type": "integer",
        "minimum": 1,
        "maximum": 6,
    }
    sp_props = char_props["stop_points"]["properties"]
    assert sp_props["target_level"] == {"type": "integer", "minimum": 1, "maximum": 90}
    assert sp_props["er_target"] == {"type": "number", "minimum": 100, "maximum": 400}
    for slot in ("normal", "skill", "burst"):
        assert sp_props["talent_targets"]["properties"][slot] == {
            "type": "integer",
            "minimum": 1,
            "maximum": 10,
        }

    assert res["splitSummary"] == {
        "ok": True,
        "count": 2,
        "models": ["gemini-3.5-flash", "gemini-3.5-flash"],
        "maxTokens": [49152, 49152],
        "batchChars": [[chars[0]["name"], chars[1]["name"]], [chars[2]["name"], chars[3]["name"]]],
        "weaponTypesInPrompt": [["Catalyst", "Sword"], ["Sword"]],
        "hasMinified": True,
    }

    assert res["stage2Truncated"]["ok"] is False
    assert "Stage 2 batch 2/2 truncated at max_tokens" in res["stage2Truncated"]["error"]

    assert res["stage2BadJson"]["ok"] is False
    assert "Stage 2 batch 1/2 invalid JSON" in res["stage2BadJson"]["error"]
    assert "near=" in res["stage2BadJson"]["error"]

    # Backfilled hoyo_id from Ambr when Stage 2 omitted it, and trailing [instruction] stripped
    assert res["assembledCharHoyoIds"] == [[ch["name"], ch["hoyo_id"]] for ch in chars]
    assert res["validated"] == {
        "chars": len(chars),
        "teams": len(stage1_teams),
        "isPretty": True,
    }
    assert res["directTruncError"] is not None
    assert "truncated at max_tokens" in res["directTruncError"]
    assert res["directBadJsonError"] is not None
    assert "Invalid LLM JSON" in res["directBadJsonError"]
    assert "near=" in res["directBadJsonError"]


def test_validate_and_normalize_ambr_canonicalization_and_weapon_guard(tmp_path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js not installed")

    workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    nodes = {n["name"]: n for n in workflow["nodes"]}
    fixture = json.loads(VALID_FIXTURE.read_text(encoding="utf-8"))

    def make_char(
        name: str,
        hoyo_id: int | None,
        weapons: list[dict[str, Any]],
        set_name: str = "Deepwood Memories",
    ) -> dict[str, Any]:
        c = json.loads(json.dumps(fixture["characters"][0]))
        c["name"] = name
        c["hoyo_id"] = hoyo_id
        c["recommended_sets"] = [{"pieces": [{"set_name": set_name, "count": 4}], "notes": ""}]
        c["ranked_weapons"] = weapons
        return c

    def _w(name: str, rarity: int, rank: int, ref: int | None = None) -> dict[str, Any]:
        return {"name": name, "rarity": rarity, "rank": rank, "refinement": ref, "notes": ""}

    def _slot(char: str, role: str, req: bool) -> dict[str, Any]:
        return {"character": char, "role": role, "required": req, "substitutes": []}

    payload = {
        "schema_version": 1,
        "version": "7.2-2026w50",
        "generated_at": "2026-12-08T00:00:00Z",
        "game_version": "7.2",
        "sources": fixture["sources"],
        "characters": [
            make_char(
                "Raiden Shogun",
                10000052,
                [
                    _w("Engulfing Lightning", 5, 1),
                    _w("The Catch", 4, 2, 5),
                    _w("The Stringless", 4, 3),
                ],
            ),
            make_char(
                "Chongyun",
                10000036,
                [
                    _w("Wolf's Gravestone", 5, 1),
                    _w("The Catch", 4, 2),
                    _w("Sacrificial Greatsword", 4, 3),
                ],
            ),
            make_char(
                "Ifa",
                10000113,
                [_w("Map Mare", 4, 1)],
                set_name="Disenchantment in Deep Shadows",
            ),
            make_char(
                "Alhaitham",
                10000078,
                [
                    _w("Light of Foliar Incision", 5, 1),
                    _w("Primordial Jade Winged-Spear", 5, 2),
                ],
            ),
        ],
        "teams": [
            {
                "key": "raiden-chongyun-ifa-alhaitham",
                "name": "Test Team",
                "archetype": "Quickbloom",
                "rank": 1,
                "usage_pct": 12.5,
                "mode": "abyss",
                "notes": "",
                "slots": [
                    _slot("Raiden Shogun", "On-Field DPS", True),
                    _slot("Chongyun", "Sub-DPS", False),
                    _slot("Ifa", "Support", False),
                    _slot("Alhaitham", "Sub-DPS", False),
                ],
            }
        ],
    }

    ambr_context = {
        "sources": fixture["sources"],
        "ambrAvatars": [
            {"name": "Raiden Shogun", "hoyo_id": 10000052, "weapon_type": "Polearm", "rarity": 5},
            {"name": "Chongyun", "hoyo_id": 10000036, "weapon_type": "Claymore", "rarity": 4},
            {"name": "Ifa", "hoyo_id": 10000113, "weapon_type": "Catalyst", "rarity": 4},
            {"name": "Alhaitham", "hoyo_id": 10000078, "weapon_type": "Sword", "rarity": 5},
        ],
        "ambrWeaponCatalog": [
            {"name": "Engulfing Lightning", "weapon_type": "Polearm", "rarity": 5},
            {"name": '"The Catch"', "weapon_type": "Polearm", "rarity": 4},
            {"name": "The Stringless", "weapon_type": "Bow", "rarity": 4},
            {"name": "Wolf's Gravestone", "weapon_type": "Claymore", "rarity": 5},
            {"name": "Sacrificial Greatsword", "weapon_type": "Claymore", "rarity": 4},
            {"name": "Mappa Mare", "weapon_type": "Catalyst", "rarity": 4},
            {"name": "Light of Foliar Incision", "weapon_type": "Sword", "rarity": 5},
            {"name": "Primordial Jade Winged-Spear", "weapon_type": "Polearm", "rarity": 5},
        ],
        "ambrArtifactSets": [
            "Deepwood Memories",
            "Disenchantment in Deep Shadow",
        ],
    }

    runner_js = """
const fs = require('fs');
const data = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const validateFn = new Function('$input', '$env', '$', data.validateJs);
const cfg = {
  defaultVersion: '7.2-2026w50',
  gameVersion: '7.2',
  outputPath: '/tmp/meta.json',
  publishMode: 'local',
};

const withAmbr$ = (name) => {
  if (name === 'Config / Context') return { first: () => ({ json: cfg }) };
  if (name === 'Build Teams & Roster Prompt') return { first: () => ({ json: data.ambrContext }) };
  throw new Error('Unexpected node: ' + name);
};
const ambrRes = validateFn(
  { first: () => ({ json: JSON.parse(JSON.stringify(data.payload)) }) },
  { META_PUBLISH_MODE: 'local' },
  withAmbr$
)[0].json.meta;

const legacy$ = (name) => {
  if (name === 'Config / Context') return { first: () => ({ json: cfg }) };
  if (name === 'Build LLM Prompt') {
    return { first: () => ({ json: { sources: data.payload.sources } }) };
  }
  throw new Error('Missing node: ' + name);
};
const legacyRes = validateFn(
  { first: () => ({ json: JSON.parse(JSON.stringify(data.payload)) }) },
  { META_PUBLISH_MODE: 'local' },
  legacy$
)[0].json.meta;

process.stdout.write(JSON.stringify({ ambrRes, legacyRes }));
"""
    runner_file = tmp_path / "ambr_guard_runner.js"
    data_file = tmp_path / "ambr_guard_data.json"
    runner_file.write_text(runner_js, encoding="utf-8")
    data_file.write_text(
        json.dumps(
            {
                "validateJs": nodes["Validate & Normalize"]["parameters"]["jsCode"],
                "payload": payload,
                "ambrContext": ambr_context,
            }
        ),
        encoding="utf-8",
    )

    proc = subprocess.run([node, str(runner_file), str(data_file)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    res = json.loads(proc.stdout)

    by_char = {c["name"]: c for c in res["ambrRes"]["characters"]}
    # Raiden (Polearm): 'The Catch' canonicalized to '"The Catch"', Bow 'The Stringless' dropped
    assert [(w["name"], w["rank"]) for w in by_char["Raiden Shogun"]["ranked_weapons"]] == [
        ("Engulfing Lightning", 1),
        ('"The Catch"', 2),
    ]
    # Chongyun (Claymore): Polearm 'The Catch' dropped, remaining re-ranked 1..2
    assert [(w["name"], w["rank"]) for w in by_char["Chongyun"]["ranked_weapons"]] == [
        ("Wolf's Gravestone", 1),
        ("Sacrificial Greatsword", 2),
    ]
    # Ifa (Catalyst): 'Map Mare' -> 'Mappa Mare', 'Disenchantment in Deep Shadows' -> singular
    assert [(w["name"], w["rank"]) for w in by_char["Ifa"]["ranked_weapons"]] == [
        ("Mappa Mare", 1),
    ]
    assert by_char["Ifa"]["recommended_sets"][0]["pieces"][0]["set_name"] == (
        "Disenchantment in Deep Shadow"
    )
    # Alhaitham (Sword): Polearm 'Primordial Jade Winged-Spear' dropped
    assert [(w["name"], w["rank"]) for w in by_char["Alhaitham"]["ranked_weapons"]] == [
        ("Light of Foliar Incision", 1),
    ]

    # Legacy Build LLM Prompt (no Ambr context) still passes unchanged
    legacy_by_char = {c["name"]: c for c in res["legacyRes"]["characters"]}
    assert len(legacy_by_char["Raiden Shogun"]["ranked_weapons"]) == 3
    assert legacy_by_char["Ifa"]["ranked_weapons"][0]["name"] == "Map Mare"


def test_validate_and_normalize_clamps_talent_targets_and_er_target(tmp_path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js not installed")

    workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    nodes = {n["name"]: n for n in workflow["nodes"]}
    fixture = json.loads(VALID_FIXTURE.read_text(encoding="utf-8"))

    norm_payload = json.loads(json.dumps(fixture))
    norm_payload["characters"][0]["stop_points"]["talent_targets"] = {
        "normal": 0,
        "skill": 9,
        "burst": 12,
    }
    norm_payload["characters"][0]["stop_points"]["er_target"] = 0

    bad_talent_high = json.loads(json.dumps(fixture))
    bad_talent_high["characters"][0]["stop_points"]["talent_targets"]["burst"] = 14

    bad_talent_neg = json.loads(json.dumps(fixture))
    bad_talent_neg["characters"][0]["stop_points"]["talent_targets"]["normal"] = -1

    bad_er_neg = json.loads(json.dumps(fixture))
    bad_er_neg["characters"][0]["stop_points"]["er_target"] = -5

    bad_er_high = json.loads(json.dumps(fixture))
    bad_er_high["characters"][0]["stop_points"]["er_target"] = 450

    runner_js = """
const fs = require('fs');
const data = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const validateFn = new Function('$input', '$env', '$', data.validateJs);
const cfg = {
  defaultVersion: '7.2-2026w50',
  gameVersion: '7.2',
  outputPath: '/tmp/meta.json',
  publishMode: 'local',
};
const $ = (name) => {
  if (name === 'Config / Context') return { first: () => ({ json: cfg }) };
  if (name === 'Build LLM Prompt') {
    return { first: () => ({ json: { sources: data.sources } }) };
  }
  throw new Error('Missing node: ' + name);
};
const out = {};
for (const [k, p] of Object.entries(data.cases)) {
  try {
    const res = validateFn({ first: () => ({ json: p }) }, { META_PUBLISH_MODE: 'local' }, $);
    out[k] = { ok: true, stopPoints: res[0].json.meta.characters[0].stop_points };
  } catch (err) {
    out[k] = { ok: false, error: String(err && err.message ? err.message : err) };
  }
}
process.stdout.write(JSON.stringify(out));
"""
    runner_file = tmp_path / "bounds_runner.js"
    data_file = tmp_path / "bounds_data.json"
    runner_file.write_text(runner_js, encoding="utf-8")
    data_file.write_text(
        json.dumps(
            {
                "validateJs": nodes["Validate & Normalize"]["parameters"]["jsCode"],
                "sources": fixture["sources"],
                "cases": {
                    "normalized": norm_payload,
                    "bad_talent_high": bad_talent_high,
                    "bad_talent_neg": bad_talent_neg,
                    "bad_er_neg": bad_er_neg,
                    "bad_er_high": bad_er_high,
                },
            }
        ),
        encoding="utf-8",
    )

    proc = subprocess.run([node, str(runner_file), str(data_file)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    res = json.loads(proc.stdout)

    assert res["normalized"]["ok"] is True
    assert res["normalized"]["stopPoints"]["talent_targets"] == {
        "normal": 1,
        "skill": 9,
        "burst": 10,
    }
    assert res["normalized"]["stopPoints"]["er_target"] == 100

    for bad_key in ("bad_talent_high", "bad_talent_neg"):
        assert res[bad_key]["ok"] is False
        assert "must be int 1..10" in res[bad_key]["error"]
    for bad_key in ("bad_er_neg", "bad_er_high"):
        assert res[bad_key]["ok"] is False
        assert "must be between 100 and 400" in res[bad_key]["error"]


def test_validate_and_normalize_derives_slot_required_from_substitutes(tmp_path: Path) -> None:
    """Regression: a run marked supports required while listing their substitutes, and gave
    every carry a stand-in, which pushed auto-pilot onto a different second team.

    The carry is always required with no substitutes; any other slot is required only when
    it lists none.
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js not installed")

    workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    nodes = {n["name"]: n for n in workflow["nodes"]}
    fixture = json.loads(VALID_FIXTURE.read_text(encoding="utf-8"))

    payload = json.loads(json.dumps(fixture))
    payload["teams"] = [payload["teams"][0]]
    slots = payload["teams"][0]["slots"]
    # As in the fixture: Nahida carries with a stand-in listed, Xingqiu and Kuki Shinobu are
    # required yet list substitutes. Furina is made optional with nothing to replace her.
    furina = next(s for s in slots if s["character"] == "Furina")
    furina.update(required=False, substitutes=[])

    runner_js = """
const fs = require('fs');
const data = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const validateFn = new Function('$input', '$env', '$', data.validateJs);
const cfg = {
  defaultVersion: '7.2-2026w50',
  gameVersion: '7.2',
  outputPath: '/tmp/meta.json',
  publishMode: 'local',
};
const $ = (name) => {
  if (name === 'Config / Context') return { first: () => ({ json: cfg }) };
  if (name === 'Build LLM Prompt') {
    return { first: () => ({ json: { sources: data.sources } }) };
  }
  throw new Error('Missing node: ' + name);
};
const warnings = [];
console.warn = (msg) => warnings.push(String(msg));
const env = { META_PUBLISH_MODE: 'local' };
const res = validateFn({ first: () => ({ json: data.payload }) }, env, $);
process.stdout.write(JSON.stringify({ slots: res[0].json.meta.teams[0].slots, warnings }));
"""
    runner_file = tmp_path / "slot_rule_runner.js"
    data_file = tmp_path / "slot_rule_data.json"
    runner_file.write_text(runner_js, encoding="utf-8")
    data_file.write_text(
        json.dumps(
            {
                "validateJs": nodes["Validate & Normalize"]["parameters"]["jsCode"],
                "sources": fixture["sources"],
                "payload": payload,
            }
        ),
        encoding="utf-8",
    )

    proc = subprocess.run([node, str(runner_file), str(data_file)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    res = json.loads(proc.stdout)

    got = {s["character"]: (s["required"], s["substitutes"]) for s in res["slots"]}
    assert got == {
        "Nahida": (True, []),
        "Xingqiu": (False, ["Yelan"]),
        "Furina": (True, []),
        "Kuki Shinobu": (False, ["Raiden Shogun"]),
    }
    assert any("corrected required/substitutes on 4 team slot(s)" in w for w in res["warnings"])


def test_stage2_set_name_enum_and_validate_drops_non_ambr_set_options(tmp_path: Path) -> None:
    """Regression: weapon names / non-Ambr sets in recommended_sets must not abort the run.

    A real run died on ``characters[104].recommended_sets[1]`` holding the polearm
    "Bloodsoaked Ruins". Stage 2 now constrains set_name to Ambr sets via enum, and
    Validate & Normalize drops bad options, failing only when none remain.
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js not installed")

    workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    codes = {
        n["name"]: n["parameters"]["jsCode"]
        for n in workflow["nodes"]
        if "jsCode" in n["parameters"]
    }
    fixture = json.loads(VALID_FIXTURE.read_text(encoding="utf-8"))

    def _w(name: str, rarity: int, rank: int) -> dict[str, Any]:
        return {"name": name, "rarity": rarity, "rank": rank, "refinement": None, "notes": ""}

    def _opt(*pieces: tuple[str, int]) -> dict[str, Any]:
        return {"pieces": [{"set_name": s, "count": c} for s, c in pieces], "notes": ""}

    def make_char(
        name: str, hoyo_id: int, weapons: list[dict[str, Any]], sets: list[dict[str, Any]]
    ) -> dict[str, Any]:
        c = json.loads(json.dumps(fixture["characters"][0]))
        c["name"] = name
        c["hoyo_id"] = hoyo_id
        c["ranked_weapons"] = weapons
        c["recommended_sets"] = sets
        return c

    def _slot(char: str, role: str, req: bool) -> dict[str, Any]:
        return {"character": char, "role": role, "required": req, "substitutes": []}

    characters = [
        # Bad option FIRST: the weapon-name option is dropped and the valid one becomes [0].
        make_char(
            "Xiangling",
            10000023,
            [_w("Bloodsoaked Ruins", 5, 1), _w("The Catch", 4, 2)],
            [_opt(("Bloodsoaked Ruins", 4)), _opt(("Deepwood Memories", 4))],
        ),
        # Bad half of a 2+2: the whole option goes, not just the piece.
        # "Staff of Homa" is only in the Ambr weapon catalog, so this also checks
        # that a weapon name is never fuzzy-matched onto a set.
        make_char(
            "Raiden Shogun",
            10000052,
            [_w("Engulfing Lightning", 5, 1)],
            [
                _opt(("Deepwood Memories", 4)),
                _opt(("Staff of Homa", 2), ("Deepwood Memories", 2)),
            ],
        ),
        # Hallucinated set dropped; fuzzy plural still canonicalized to the Ambr name.
        make_char(
            "Ifa",
            10000113,
            [_w("Mappa Mare", 4, 1)],
            [
                _opt(("Totally Made Up Set", 4)),
                _opt(("Disenchantment in Deep Shadows", 4)),
            ],
        ),
        make_char(
            "Chongyun",
            10000036,
            [_w("Wolf's Gravestone", 5, 1)],
            [_opt(("Deepwood Memories", 4))],
        ),
    ]
    payload = {
        "schema_version": 1,
        "version": "7.2-2026w50",
        "generated_at": "2026-12-08T00:00:00Z",
        "game_version": "7.2",
        "sources": fixture["sources"],
        "characters": characters,
        "teams": [
            {
                "key": "xiangling-raiden-ifa-chongyun",
                "name": "Test Team",
                "archetype": "Test",
                "rank": 1,
                "usage_pct": None,
                "mode": "abyss",
                "notes": "",
                "slots": [
                    _slot("Xiangling", "On-Field DPS", True),
                    _slot("Raiden Shogun", "Sub-DPS", False),
                    _slot("Ifa", "Support", False),
                    _slot("Chongyun", "Sub-DPS", False),
                ],
            }
        ],
    }
    ambr_sets = ["Deepwood Memories", "Disenchantment in Deep Shadow"]
    ambr_context = {
        "sources": fixture["sources"],
        "ambrAvatars": [
            {"name": "Xiangling", "hoyo_id": 10000023, "weapon_type": "Polearm", "rarity": 4},
            {"name": "Raiden Shogun", "hoyo_id": 10000052, "weapon_type": "Polearm", "rarity": 5},
            {"name": "Ifa", "hoyo_id": 10000113, "weapon_type": "Catalyst", "rarity": 4},
            {"name": "Chongyun", "hoyo_id": 10000036, "weapon_type": "Claymore", "rarity": 4},
        ],
        "ambrWeaponCatalog": [
            {"name": "Bloodsoaked Ruins", "weapon_type": "Polearm", "rarity": 5},
            {"name": "The Catch", "weapon_type": "Polearm", "rarity": 4},
            {"name": "Engulfing Lightning", "weapon_type": "Polearm", "rarity": 5},
            {"name": "Staff of Homa", "weapon_type": "Polearm", "rarity": 5},
            {"name": "Mappa Mare", "weapon_type": "Catalyst", "rarity": 4},
            {"name": "Wolf's Gravestone", "weapon_type": "Claymore", "rarity": 5},
        ],
        "ambrArtifactSets": ambr_sets,
    }

    # No valid option left: options are kept as-is, so the weapon-name guard still
    # fails the run (also for a weapon that is only in the Ambr catalog), while an
    # unknown non-weapon set passes through unchanged as before.
    all_bad = json.loads(json.dumps(payload))
    all_bad["characters"][3]["recommended_sets"] = [_opt(("Bloodsoaked Ruins", 4))]
    ambr_only_weapon = json.loads(json.dumps(payload))
    ambr_only_weapon["characters"][3]["recommended_sets"] = [_opt(("Staff of Homa", 4))]
    unknown_set = json.loads(json.dumps(payload))
    unknown_set["characters"][3]["recommended_sets"] = [_opt(("Brand New Set", 4))]

    # Stage 1 output fed to Split Character Batches.
    stage1_choice = {
        "finish_reason": "stop",
        "message": {
            "content": json.dumps(
                {
                    "teams": payload["teams"],
                    "roster": [
                        {"name": c["name"], "tier": c["tier"], "role": c["role"]}
                        for c in characters
                    ],
                }
            )
        },
    }

    runner_js = r"""
const fs = require('fs');
const data = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const logs = [];
console.warn = (...args) => logs.push(args.join(' '));

const cfgFn = new Function('$env', data.codes['Config / Context']);
const splitFn = new Function('$input', '$', data.codes['Split Character Batches']);
const validateFn = new Function('$input', '$env', '$', data.codes['Validate & Normalize']);
const cfg = { ...cfgFn({ META_LLM_MODEL: 'test-model' })[0].json, outputPath: '/tmp/meta.json' };
const clone = (x) => JSON.parse(JSON.stringify(x));

function findProp(schema, prop) {
  if (!schema || typeof schema !== 'object') return null;
  if (schema.properties && schema.properties[prop]) return schema.properties[prop];
  for (const v of Object.values(schema)) {
    const hit = findProp(v, prop);
    if (hit) return hit;
  }
  return null;
}

function splitSetNameSchema(artifactSets) {
  const ctx = {
    sources: data.ambrContext.sources,
    fetchedAt: '2026-12-08T00:00:00Z',
    ambrAvatars: data.ambrContext.ambrAvatars,
    ambrWeaponsByType: { Polearm: ['Bloodsoaked Ruins'] },
    ambrArtifactSets: artifactSets,
    buildExcerpts: [],
  };
  const $ = (name) => {
    if (name === 'Config / Context') return { first: () => ({ json: cfg }) };
    if (name === 'Build Teams & Roster Prompt') return { first: () => ({ json: ctx }) };
    throw new Error('Unexpected node: ' + name);
  };
  const items = splitFn({ first: () => ({ json: { choices: [data.stage1Choice] } }) }, $);
  return items.map((it) =>
    findProp(it.json.llmRequestBody.response_format.json_schema.schema, 'set_name')
  );
}

function runValidate(payload, withAmbr) {
  const $ = (name) => {
    if (name === 'Config / Context') return { first: () => ({ json: cfg }) };
    if (withAmbr && name === 'Build Teams & Roster Prompt') {
      return { first: () => ({ json: data.ambrContext }) };
    }
    if (!withAmbr && name === 'Build LLM Prompt') {
      return { first: () => ({ json: { sources: payload.sources } }) };
    }
    throw new Error('Missing node: ' + name);
  };
  try {
    const out = validateFn(
      { first: () => ({ json: clone(payload) }) },
      { META_PUBLISH_MODE: 'local' },
      $
    );
    return { ok: true, meta: out[0].json.meta };
  } catch (err) {
    return { ok: false, error: String(err && err.message ? err.message : err) };
  }
}

const result = {
  enumSchemas: splitSetNameSchema(data.ambrSets),
  plainSchemas: splitSetNameSchema([]),
  ambr: runValidate(data.payload, true),
  allBad: runValidate(data.allBad, true),
  ambrOnlyWeapon: runValidate(data.ambrOnlyWeapon, true),
  unknownSet: runValidate(data.unknownSet, true),
  legacy: runValidate(data.payload, false),
};
result.logs = logs;
process.stdout.write(JSON.stringify(result));
"""
    runner_file = tmp_path / "set_guard_runner.js"
    data_file = tmp_path / "set_guard_data.json"
    runner_file.write_text(runner_js, encoding="utf-8")
    data_file.write_text(
        json.dumps(
            {
                "codes": codes,
                "payload": payload,
                "allBad": all_bad,
                "ambrOnlyWeapon": ambr_only_weapon,
                "unknownSet": unknown_set,
                "ambrContext": ambr_context,
                "ambrSets": ambr_sets,
                "stage1Choice": stage1_choice,
            }
        ),
        encoding="utf-8",
    )
    proc = subprocess.run([node, str(runner_file), str(data_file)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    res = json.loads(proc.stdout)

    # Layer 1: Stage 2 schema pins set_name to the Ambr sets; plain string without Ambr.
    assert res["enumSchemas"], "Split Character Batches produced no batches"
    for schema in res["enumSchemas"]:
        assert schema == {"type": "string", "enum": ambr_sets}
    for schema in res["plainSchemas"]:
        assert schema == {"type": "string"}

    # Layer 2: bad options dropped, valid ones kept in order and canonicalized.
    assert res["ambr"]["ok"], res["ambr"].get("error")
    by_char = {c["name"]: c for c in res["ambr"]["meta"]["characters"]}

    def set_names(name: str) -> list[list[tuple[str, int]]]:
        return [
            [(p["set_name"], p["count"]) for p in opt["pieces"]]
            for opt in by_char[name]["recommended_sets"]
        ]

    assert set_names("Xiangling") == [[("Deepwood Memories", 4)]]
    assert set_names("Raiden Shogun") == [[("Deepwood Memories", 4)]]
    assert set_names("Ifa") == [[("Disenchantment in Deep Shadow", 4)]]
    assert set_names("Chongyun") == [[("Deepwood Memories", 4)]]
    # Weapons are untouched by the set guard.
    assert [w["name"] for w in by_char["Xiangling"]["ranked_weapons"]] == [
        "Bloodsoaked Ruins",
        "The Catch",
    ]

    # Every drop is logged with the character and the offending set names.
    dropped = [line for line in res["logs"] if "dropped recommended_sets" in line]
    assert any("Xiangling" in line and "Bloodsoaked Ruins" in line for line in dropped)
    assert any("Raiden Shogun" in line and "Staff of Homa" in line for line in dropped)
    assert any("Ifa" in line and "Totally Made Up Set" in line for line in dropped)
    assert not any("Chongyun" in line for line in dropped)

    # No valid option left -> options kept, and the weapon-name guard fails the run.
    assert not res["allBad"]["ok"]
    assert "cannot be used as an artifact set" in res["allBad"]["error"]
    assert "Bloodsoaked Ruins" in res["allBad"]["error"]
    assert not res["ambrOnlyWeapon"]["ok"]
    assert "cannot be used as an artifact set" in res["ambrOnlyWeapon"]["error"]
    assert "Staff of Homa" in res["ambrOnlyWeapon"]["error"]
    # An unknown non-weapon set with no valid alternative passes through unchanged.
    assert res["unknownSet"]["ok"], res["unknownSet"].get("error")
    unknown_chongyun = next(
        c for c in res["unknownSet"]["meta"]["characters"] if c["name"] == "Chongyun"
    )
    assert unknown_chongyun["recommended_sets"][0]["pieces"][0]["set_name"] == "Brand New Set"

    # Legacy mode (no Ambr context): the old weapon-name guard still fails hard.
    assert not res["legacy"]["ok"]
    assert "cannot be used as an artifact set" in res["legacy"]["error"]
    assert "Bloodsoaked Ruins" in res["legacy"]["error"]
