"""Bounded Codex proposal adapter. No strategy code is accepted."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from jsonschema import validate

MODEL = "gpt-6.1-sol"
BASE = {"template": "momentum", "days": 20, "bps": 0}
FIELDS = {
    "template": {"enum": ["momentum", "reversion"], "type": "string"},
    "days": {"type": "integer", "minimum": 2, "maximum": 60},
    "bps": {"type": "integer", "minimum": 0, "maximum": 500},
    **{k: {"type": "string", "minLength": 1, "maxLength": 360}
       for k in ("hypothesis", "regime", "invalidation", "reason")},
}
SCHEMA = {"type": "object", "properties": FIELDS, "required": list(FIELDS),
          "additionalProperties": False}


def key(strategy):
    return tuple(strategy[k] for k in BASE)


def check(proposal, others):
    validate(proposal, SCHEMA)
    # JSON Schema accepts integral floats. Canonicalize only after validation.
    proposal = dict(proposal, days=int(proposal["days"]), bps=int(proposal["bps"]))
    if key(proposal) in {key(other) for other in [BASE, *others]}:
        raise ValueError("duplicate strategy")
    return proposal


def propose(feedback):
    # Native executable avoids a command shell on Windows.
    cli = shutil.which("codex.exe" if os.name == "nt" else "codex")
    if not cli:
        raise RuntimeError("install Codex CLI first")
    prompt = (
        "Propose one BTC/JPY daily spot research rule. Do not call tools. Only input: "
        "closed daily closes. At next open hold BTC if trailing days return in bps "
        "is strictly above bps (momentum) or strictly below minus bps (reversion); "
        "otherwise hold cash. Avoid fixed benchmark momentum/20/0. "
        "Two-sided trading friction per side is 22bps incl fee. Use short English. "
        "State rationale, regime and falsifier. If given results, cite a number and "
        "change the rule based on it. Do not use remembered market history. "
        + json.dumps(feedback, ensure_ascii=True)
    )
    env = {k: v for k, v in os.environ.items() if k.upper() not in
           {"OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"}}
    with tempfile.TemporaryDirectory() as temp:
        schema = Path(temp, "schema.json")
        schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
        args = [cli, "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
                "--skip-git-repo-check", "--sandbox", "read-only", "--json",
                "--output-schema", str(schema), "-m", MODEL]
        for feature in ("shell_tool", "unified_exec", "multi_agent", "apps", "plugins",
                        "hooks", "computer_use", "browser_use", "in_app_browser",
                        "view_image", "image_generation"):
            args.extend(["--disable", feature])
        for setting in ('approval_policy="never"', 'web_search="disabled"',
                        'forced_login_method="chatgpt"', 'model_reasoning_effort="low"',
                        "suppress_unstable_features_warning=true", "project_doc_max_bytes=0", "features.skip_host_skill_discovery=true"):
            args.extend(["-c", setting])
        p = subprocess.run([*args, "-"], input=prompt, cwd=temp, env=env, timeout=150,
                           capture_output=True, text=True, encoding="utf-8")
        events = [json.loads(line) for line in p.stdout.splitlines() if line.strip()]
        if p.returncode or any(e["type"] in ("error", "turn.failed") for e in events):
            raise RuntimeError("Codex failed; stop without retry: " +
                               str([e.get("message", e.get("error")) for e in events
                                    if e["type"] in ("error", "turn.failed")])[:500])
        items = [e["item"] for e in events if e["type"] == "item.completed"]
        if any(i["type"] not in ("reasoning", "agent_message") for i in items):
            raise ValueError("unexpected tool activity")
        usage, = [e["usage"] for e in events if e["type"] == "turn.completed"]
        message, = [i["text"] for i in items if i["type"] == "agent_message"]
        return json.loads(message), {"model": MODEL, "usage": usage}
