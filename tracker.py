#!/usr/bin/env python3
"""Productivity tracker for Claude Code sessions.

Logs user prompts, assistant turns (tool calls + tokens), and user satisfaction
ratings to ~/.claude/productivity/events.jsonl. Prompts for a rating every
15 min via the Stop hook.
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path.home() / ".claude" / "productivity"
LOG = ROOT / "events.jsonl"
ROLE_STATE = ROOT / ".current_role"
RATING_INTERVAL_MIN = 15
ROLES = ["mma", "moveo", "embeddings", "mbriyo", "personal"]

ROLE_PATH_MAP = [
    ("/Documents/mma-global", "mma"),
    ("/Documents/moveo", "moveo"),
    ("/Documents/marketing-embeddings", "embeddings"),
    ("/Documents/mbriyo", "mbriyo"),
    ("/Documents/personal", "personal"),
    ("/Documents/vas collective", "personal"),
    ("/Documents/training", "personal"),
    ("/projects/mma-tracker", "mma"),
    ("/projects/v2-cfo", "personal"),
    ("/esper-cli", "personal"),
    ("/marvin-template", "personal"),
]


def detect_role_from_cwd(cwd):
    if not cwd:
        return None
    for prefix, role in ROLE_PATH_MAP:
        if prefix in cwd:
            return role
    return None


def current_role(cwd=None):
    if ROLE_STATE.exists():
        r = ROLE_STATE.read_text().strip()
        if r in ROLES:
            return r
    detected = detect_role_from_cwd(cwd or "")
    return detected or "personal"


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def parse_ts(s):
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    return datetime.fromisoformat(s)


def append(event):
    ROOT.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(json.dumps(event) + "\n")


def read_all():
    if not LOG.exists():
        return []
    out = []
    with LOG.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def last_rating_time(session_id=None):
    for e in reversed(read_all()):
        if e.get("type") != "rating":
            continue
        return parse_ts(e["timestamp"])
    return None


def parse_user_prompt_content(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", ""))
        return "".join(parts) if parts else None
    return None


def is_real_user_prompt(msg_content):
    if isinstance(msg_content, str):
        return True
    if isinstance(msg_content, list):
        for item in msg_content:
            if isinstance(item, dict) and item.get("type") == "tool_result":
                return False
        return any(isinstance(i, dict) and i.get("type") == "text" for i in msg_content)
    return False


def cmd_log_prompt():
    data = json.load(sys.stdin)
    prompt = data.get("prompt", "")
    session_id = data.get("session_id", "")
    cwd = data.get("cwd", "")
    append({
        "type": "prompt",
        "timestamp": now_iso(),
        "session_id": session_id,
        "role": current_role(cwd),
        "cwd": cwd,
        "chars": len(prompt),
        "words": len(prompt.split()),
    })


def cmd_log_stop():
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}
    session_id = data.get("session_id", "")
    transcript_path = data.get("transcript_path", "")
    stop_hook_active = data.get("stop_hook_active", False)

    cwd = data.get("cwd", "")
    last_assistant = _tail_last_assistant(transcript_path)
    if last_assistant:
        usage = last_assistant.get("message", {}).get("usage", {})
        content = last_assistant.get("message", {}).get("content", [])
        tool_calls = sum(1 for c in content if isinstance(c, dict) and c.get("type") == "tool_use")
        append({
            "type": "turn",
            "timestamp": now_iso(),
            "session_id": session_id,
            "role": current_role(cwd),
            "cwd": cwd,
            "tool_calls": tool_calls,
            "input_tokens": usage.get("input_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0),
            "cache_read_tokens": usage.get("cache_read_input_tokens", 0),
            "cache_creation_tokens": usage.get("cache_creation_input_tokens", 0),
        })

    if stop_hook_active:
        return

    last = last_rating_time()
    if last is None:
        session_start = _session_start_time(session_id)
        elapsed_min = (datetime.now(timezone.utc) - session_start).total_seconds() / 60 if session_start else 999
    else:
        elapsed_min = (datetime.now(timezone.utc) - last).total_seconds() / 60

    if elapsed_min >= RATING_INTERVAL_MIN:
        print(json.dumps({
            "decision": "block",
            "reason": (
                f"Productivity check-in: {int(elapsed_min)} min since last rating. "
                f"Ask the user for a 1-5 rating on collaboration quality in this window. "
                f"When they answer, call: python3 ~/.claude/productivity/tracker.py rate <N> [optional note]. "
                f"Then stop."
            )
        }))


def _tail_last_assistant(path):
    if not path or not os.path.exists(path):
        return None
    last = None
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if obj.get("type") == "assistant":
                    last = obj
    except OSError:
        return None
    return last


def _session_start_time(session_id):
    for e in read_all():
        if e.get("session_id") == session_id:
            return parse_ts(e["timestamp"])
    return None


def cmd_rate():
    if len(sys.argv) < 3:
        print("usage: tracker.py rate <1-5> [note...]", file=sys.stderr)
        sys.exit(2)
    try:
        score = int(sys.argv[2])
    except ValueError:
        print("rating must be integer 1-5", file=sys.stderr)
        sys.exit(2)
    if not 1 <= score <= 5:
        print("rating must be integer 1-5", file=sys.stderr)
        sys.exit(2)
    note = " ".join(sys.argv[3:]) if len(sys.argv) > 3 else ""
    append({
        "type": "rating",
        "timestamp": now_iso(),
        "session_id": os.environ.get("CLAUDE_SESSION_ID", ""),
        "role": current_role(os.getcwd()),
        "score": score,
        "note": note,
    })
    print(f"rated: {score}/5" + (f" — {note}" if note else ""))


def cmd_tag():
    if len(sys.argv) < 3:
        current = ROLE_STATE.read_text().strip() if ROLE_STATE.exists() else "(none — defaults to cwd detection)"
        print(f"current role: {current}")
        print(f"usage: tracker.py tag <{'|'.join(ROLES)}>")
        return
    role = sys.argv[2].lower()
    if role == "clear":
        if ROLE_STATE.exists():
            ROLE_STATE.unlink()
        print("cleared role tag; will auto-detect from cwd")
        return
    if role not in ROLES:
        print(f"invalid role. choose: {', '.join(ROLES)}", file=sys.stderr)
        sys.exit(2)
    ROLE_STATE.write_text(role)
    append({
        "type": "tag",
        "timestamp": now_iso(),
        "role": role,
    })
    print(f"tagged current work as: {role}")


def cmd_status():
    events = read_all()
    today = datetime.now(timezone.utc).date()
    today_events = [e for e in events if parse_ts(e["timestamp"]).date() == today]
    prompts = [e for e in today_events if e["type"] == "prompt"]
    turns = [e for e in today_events if e["type"] == "turn"]
    ratings = [e for e in today_events if e["type"] == "rating"]
    total_chars = sum(e["chars"] for e in prompts)
    total_tokens = sum(e.get("input_tokens", 0) + e.get("output_tokens", 0) for e in turns)
    total_tools = sum(e.get("tool_calls", 0) for e in turns)
    avg_rating = sum(e["score"] for e in ratings) / len(ratings) if ratings else None

    print(f"Today ({today}):")
    print(f"  Your messages:   {len(prompts)} ({total_chars:,} chars, avg {total_chars // max(1, len(prompts))} per msg)")
    print(f"  My turns:        {len(turns)} ({total_tools} tool calls)")
    print(f"  Tokens:          {total_tokens:,}")
    print(f"  Ratings:         {len(ratings)}" + (f" (avg {avg_rating:.1f}/5)" if avg_rating else ""))


def cmd_weekly():
    events = read_all()
    cutoff = datetime.now(timezone.utc) - timedelta(days=7)
    recent = [e for e in events if parse_ts(e["timestamp"]) >= cutoff]
    by_day = {}
    for e in recent:
        d = parse_ts(e["timestamp"]).date().isoformat()
        by_day.setdefault(d, {"prompts": 0, "chars": 0, "turns": 0, "tools": 0, "tokens": 0, "ratings": []})
        if e["type"] == "prompt":
            by_day[d]["prompts"] += 1
            by_day[d]["chars"] += e.get("chars", 0)
        elif e["type"] == "turn":
            by_day[d]["turns"] += 1
            by_day[d]["tools"] += e.get("tool_calls", 0)
            by_day[d]["tokens"] += e.get("input_tokens", 0) + e.get("output_tokens", 0)
        elif e["type"] == "rating":
            by_day[d]["ratings"].append(e["score"])

    print(f"{'Date':<12} {'Msgs':>5} {'Chars':>8} {'Turns':>6} {'Tools':>6} {'Tokens':>10} {'Rating':>7}")
    for d in sorted(by_day):
        v = by_day[d]
        avg_r = sum(v["ratings"]) / len(v["ratings"]) if v["ratings"] else None
        r_str = f"{avg_r:.1f}" if avg_r else "-"
        print(f"{d:<12} {v['prompts']:>5} {v['chars']:>8,} {v['turns']:>6} {v['tools']:>6} {v['tokens']:>10,} {r_str:>7}")


def cmd_backfill():
    """Parse historical session jsonl files into events.jsonl.

    If --reset is passed, drops all existing backfill events first so we can
    re-run with updated tagging logic without creating duplicates.
    """
    reset = "--reset" in sys.argv
    proj_dir = Path.home() / ".claude" / "projects" / "-Users-vasbakos"
    if not proj_dir.exists():
        print("no project dir", file=sys.stderr)
        return

    if reset and LOG.exists():
        kept = [e for e in read_all() if not e.get("backfill")]
        with LOG.open("w") as f:
            for e in kept:
                f.write(json.dumps(e) + "\n")
        print(f"reset: kept {len(kept)} live events, dropped backfilled ones")

    existing = read_all()
    seen_keys = {(e.get("timestamp"), e.get("session_id"), e.get("type")) for e in existing}
    added = 0
    for jsonl in sorted(proj_dir.glob("*.jsonl")):
        session_id = jsonl.stem
        try:
            with jsonl.open() as f:
                for line in f:
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    ts = obj.get("timestamp")
                    if not ts:
                        continue
                    cwd = obj.get("cwd", "")
                    role = detect_role_from_cwd(cwd) or "personal"
                    if obj.get("type") == "user":
                        msg = obj.get("message", {})
                        content = msg.get("content")
                        if not is_real_user_prompt(content):
                            continue
                        text = parse_user_prompt_content(content) or ""
                        key = (ts, session_id, "prompt")
                        if key in seen_keys:
                            continue
                        seen_keys.add(key)
                        append({
                            "type": "prompt",
                            "timestamp": ts,
                            "session_id": session_id,
                            "role": role,
                            "cwd": cwd,
                            "chars": len(text),
                            "words": len(text.split()),
                            "backfill": True,
                        })
                        added += 1
                    elif obj.get("type") == "assistant":
                        msg = obj.get("message", {})
                        usage = msg.get("usage", {})
                        content = msg.get("content", [])
                        tool_calls = sum(1 for c in content if isinstance(c, dict) and c.get("type") == "tool_use")
                        key = (ts, session_id, "turn")
                        if key in seen_keys:
                            continue
                        seen_keys.add(key)
                        append({
                            "type": "turn",
                            "timestamp": ts,
                            "session_id": session_id,
                            "role": role,
                            "cwd": cwd,
                            "tool_calls": tool_calls,
                            "input_tokens": usage.get("input_tokens", 0),
                            "output_tokens": usage.get("output_tokens", 0),
                            "cache_read_tokens": usage.get("cache_read_input_tokens", 0),
                            "cache_creation_tokens": usage.get("cache_creation_input_tokens", 0),
                            "backfill": True,
                        })
                        added += 1
        except OSError:
            continue
    print(f"backfilled {added} events from {proj_dir}")


def cmd_viz():
    events = read_all()
    flat = []
    for e in events:
        try:
            d = parse_ts(e["timestamp"]).date().isoformat()
        except (ValueError, KeyError):
            continue
        role = e.get("role") or "personal"
        flat.append({
            "date": d,
            "role": role,
            "type": e.get("type"),
            "chars": e.get("chars", 0),
            "tool_calls": e.get("tool_calls", 0),
            "tokens": e.get("input_tokens", 0) + e.get("output_tokens", 0),
            "score": e.get("score"),
        })

    html = _render_html(flat)
    out = ROOT / "dashboard.html"
    out.write_text(html)
    print(f"wrote {out}")


def _render_html(series):
    data_json = json.dumps(series)
    return f"""<!doctype html>
<html lang=\"en\">
<head>
<meta charset=\"utf-8\">
<title>Collaboration Productivity</title>
<style>
  :root {{
    --ink: #1a1a2e;
    --muted: #6b7280;
    --bg: #fafaf9;
    --card: #ffffff;
    --accent-1: #a78bfa;
    --accent-2: #60a5fa;
    --accent-3: #34d399;
    --accent-4: #fbbf24;
    --accent-5: #f87171;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 48px 32px;
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", sans-serif;
    font-size: 18px;
    line-height: 1.5;
    color: var(--ink);
    background: var(--bg);
  }}
  h1 {{ font-size: 32px; font-weight: 600; margin: 0 0 8px; letter-spacing: -0.02em; }}
  .sub {{ color: var(--muted); margin-bottom: 24px; }}
  .filters {{ max-width: 1400px; margin: 0 auto 24px; display: flex; gap: 8px; flex-wrap: wrap; }}
  .chip {{
    padding: 8px 16px;
    border-radius: 999px;
    background: var(--card);
    border: 1px solid #e5e7eb;
    font-size: 14px;
    font-weight: 500;
    cursor: pointer;
    transition: all 0.15s;
  }}
  .chip:hover {{ border-color: var(--accent-2); }}
  .chip.active {{
    background: linear-gradient(90deg, var(--accent-1), var(--accent-2));
    color: white;
    border-color: transparent;
  }}
  .grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(400px, 1fr));
    gap: 20px;
    max-width: 1400px;
    margin: 0 auto;
  }}
  .card {{
    background: var(--card);
    border-radius: 20px;
    padding: 28px;
    box-shadow: 0 1px 3px rgba(0,0,0,0.04), 0 10px 40px rgba(0,0,0,0.03);
    position: relative;
    overflow: hidden;
  }}
  .card::before {{
    content: "";
    position: absolute;
    top: 0; left: 0; right: 0; height: 4px;
    background: linear-gradient(90deg, var(--c1), var(--c2));
  }}
  .c1::before {{ --c1: var(--accent-1); --c2: var(--accent-2); }}
  .c2::before {{ --c1: var(--accent-2); --c2: var(--accent-3); }}
  .c3::before {{ --c1: var(--accent-3); --c2: var(--accent-4); }}
  .c4::before {{ --c1: var(--accent-4); --c2: var(--accent-5); }}
  .c5::before {{ --c1: var(--accent-5); --c2: var(--accent-1); }}
  .metric {{ font-size: 13px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.08em; margin-bottom: 6px; }}
  .value {{ font-size: 36px; font-weight: 600; letter-spacing: -0.02em; }}
  .value small {{ font-size: 16px; color: var(--muted); font-weight: 400; margin-left: 6px; }}
  svg {{ width: 100%; height: 140px; margin-top: 16px; display: block; }}
  .axis {{ stroke: #e5e7eb; stroke-width: 1; }}
  .note {{ color: var(--muted); font-size: 14px; margin-top: 12px; }}
  .footer {{ text-align: center; color: var(--muted); font-size: 14px; margin-top: 48px; }}
</style>
</head>
<body>
  <h1>Collaboration Productivity</h1>
  <div class=\"sub\">Tracking our work together over time. Regenerate: <code>python3 ~/.claude/productivity/tracker.py viz</code></div>
  <div class=\"filters\" id=\"filters\"></div>
  <div class=\"grid\" id=\"grid\"></div>
  <div class=\"footer\">Data: ~/.claude/productivity/events.jsonl</div>
<script>
const rawEvents = {data_json};
const ROLES = ['all', 'mma', 'moveo', 'embeddings', 'mbriyo', 'personal'];
let currentRole = 'all';

function aggregate(role) {{
  const filtered = role === 'all' ? rawEvents : rawEvents.filter(e => e.role === role);
  const byDay = {{}};
  for (const e of filtered) {{
    if (!byDay[e.date]) byDay[e.date] = {{ prompts: 0, chars: 0, turns: 0, tools: 0, tokens: 0, ratings: [] }};
    const v = byDay[e.date];
    if (e.type === 'prompt') {{ v.prompts += 1; v.chars += e.chars || 0; }}
    else if (e.type === 'turn') {{ v.turns += 1; v.tools += e.tool_calls || 0; v.tokens += e.tokens || 0; }}
    else if (e.type === 'rating' && e.score !== null) {{ v.ratings.push(e.score); }}
  }}
  return Object.keys(byDay).sort().map(d => ({{
    date: d,
    prompts: byDay[d].prompts,
    avg_chars: byDay[d].prompts ? Math.floor(byDay[d].chars / byDay[d].prompts) : 0,
    turns: byDay[d].turns,
    tools: byDay[d].tools,
    tokens: byDay[d].tokens,
    rating: byDay[d].ratings.length ? byDay[d].ratings.reduce((a, b) => a + b, 0) / byDay[d].ratings.length : null,
  }}));
}}

function chart(selector, data, field, color) {{
  const el = document.querySelector(selector);
  if (!data.length) {{ el.innerHTML = '<div style=\"color:#9ca3af;font-size:14px;padding:20px 0;\">no data</div>'; return; }}
  const vals = data.map(d => (d[field] === null ? 0 : d[field]));
  const maxV = Math.max(1, ...vals);
  const W = 400, H = 140, pad = 24;
  const xStep = (W - pad * 2) / Math.max(1, data.length - 1);
  const y = v => H - pad - (v / maxV) * (H - pad * 2);
  const points = data.map((d, i) => [pad + i * xStep, y(d[field] ?? 0)]);
  const path = points.map(([x, yv], i) => (i === 0 ? 'M' : 'L') + x.toFixed(1) + ',' + yv.toFixed(1)).join(' ');
  const area = path + ' L' + points[points.length - 1][0].toFixed(1) + ',' + (H - pad) + ' L' + points[0][0].toFixed(1) + ',' + (H - pad) + ' Z';
  let refs = '';
  const gridLines = 3;
  for (let i = 1; i <= gridLines; i++) {{
    const gy = pad + (i / (gridLines + 1)) * (H - pad * 2);
    refs += `<line class=\"axis\" x1=\"${{pad}}\" y1=\"${{gy}}\" x2=\"${{W - pad}}\" y2=\"${{gy}}\"/>`;
  }}
  el.innerHTML = `
    <svg viewBox=\"0 0 ${{W}} ${{H}}\" preserveAspectRatio=\"none\">
      <defs>
        <linearGradient id=\"grad-${{field}}\" x1=\"0\" y1=\"0\" x2=\"0\" y2=\"1\">
          <stop offset=\"0%\" stop-color=\"${{color}}\" stop-opacity=\"0.35\"/>
          <stop offset=\"100%\" stop-color=\"${{color}}\" stop-opacity=\"0\"/>
        </linearGradient>
      </defs>
      ${{refs}}
      <path d=\"${{area}}\" fill=\"url(#grad-${{field}})\"/>
      <path d=\"${{path}}\" fill=\"none\" stroke=\"${{color}}\" stroke-width=\"2.5\" stroke-linejoin=\"round\" stroke-linecap=\"round\"/>
      ${{points.map(([x, yv]) => `<circle cx=\"${{x}}\" cy=\"${{yv}}\" r=\"3\" fill=\"${{color}}\"/>`).join('')}}
    </svg>
  `;
}}

const fmtK = n => n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e3 ? (n / 1e3).toFixed(1) + 'k' : String(n);
const capitalize = s => s.charAt(0).toUpperCase() + s.slice(1);

function countEventsByRole(role) {{
  return role === 'all' ? rawEvents.length : rawEvents.filter(e => e.role === role).length;
}}

function renderFilters() {{
  const filters = document.getElementById('filters');
  filters.innerHTML = ROLES.map(r => {{
    const count = countEventsByRole(r);
    const label = r === 'all' ? 'All' : capitalize(r);
    return `<button class=\"chip ${{r === currentRole ? 'active' : ''}}\" data-role=\"${{r}}\">${{label}} <span style=\"opacity:0.6;margin-left:4px;\">${{fmtK(count)}}</span></button>`;
  }}).join('');
  filters.querySelectorAll('.chip').forEach(btn => {{
    btn.addEventListener('click', () => {{
      currentRole = btn.dataset.role;
      render();
    }});
  }});
}}

function render() {{
  renderFilters();
  const data = aggregate(currentRole);
  const totalPrompts = data.reduce((s, d) => s + d.prompts, 0);
  const totalTools = data.reduce((s, d) => s + d.tools, 0);
  const totalTokens = data.reduce((s, d) => s + d.tokens, 0);
  const avgChars = data.length ? Math.round(data.reduce((s, d) => s + d.avg_chars, 0) / data.length) : 0;
  const ratings = data.map(d => d.rating).filter(r => r !== null);
  const avgRating = ratings.length ? (ratings.reduce((s, r) => s + r, 0) / ratings.length).toFixed(2) : '—';

  const grid = document.getElementById('grid');
  grid.innerHTML = `
    <div class=\"card c1\">
      <div class=\"metric\">My input — messages per day</div>
      <div class=\"value\">${{totalPrompts}}<small>total, ${{data.length}} days</small></div>
      <div id=\"chart-prompts\"></div>
    </div>
    <div class=\"card c2\">
      <div class=\"metric\">How much input I'm giving — chars per message</div>
      <div class=\"value\">${{avgChars}}<small>avg chars</small></div>
      <div id=\"chart-chars\"></div>
      <div class=\"note\">Rising = I'm having to spell things out more.</div>
    </div>
    <div class=\"card c3\">
      <div class=\"metric\">Your calculations — tool calls per day</div>
      <div class=\"value\">${{totalTools}}<small>total tool calls</small></div>
      <div id=\"chart-tools\"></div>
    </div>
    <div class=\"card c4\">
      <div class=\"metric\">Tokens per day</div>
      <div class=\"value\">${{fmtK(totalTokens)}}<small>total tokens</small></div>
      <div id=\"chart-tokens\"></div>
    </div>
    <div class=\"card c5\">
      <div class=\"metric\">My satisfaction — 15-min rolling rating</div>
      <div class=\"value\">${{avgRating}}<small>/5 avg</small></div>
      <div id=\"chart-rating\"></div>
      <div class=\"note\">${{ratings.length}} rating${{ratings.length === 1 ? '' : 's'}} recorded.</div>
    </div>
  `;

  chart('#chart-prompts', data, 'prompts', '#a78bfa');
  chart('#chart-chars', data, 'avg_chars', '#60a5fa');
  chart('#chart-tools', data, 'tools', '#34d399');
  chart('#chart-tokens', data, 'tokens', '#fbbf24');
  chart('#chart-rating', data, 'rating', '#f87171');
}}

render();
</script>
</body>
</html>
"""


def main():
    if len(sys.argv) < 2:
        print("usage: tracker.py {log-prompt|log-stop|rate|status|weekly|backfill|viz}", file=sys.stderr)
        sys.exit(2)
    cmd = sys.argv[1]
    dispatch = {
        "log-prompt": cmd_log_prompt,
        "log-stop": cmd_log_stop,
        "rate": cmd_rate,
        "tag": cmd_tag,
        "status": cmd_status,
        "weekly": cmd_weekly,
        "backfill": cmd_backfill,
        "viz": cmd_viz,
    }
    fn = dispatch.get(cmd)
    if not fn:
        print(f"unknown command: {cmd}", file=sys.stderr)
        sys.exit(2)
    fn()


if __name__ == "__main__":
    main()
