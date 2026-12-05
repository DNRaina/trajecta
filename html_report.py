"""Self-contained static HTML report and dashboard generators (zero external dependencies)."""
from __future__ import annotations

import html
import json
from typing import Any


def _fmt_num(val: float | None, suffix: str = "", digits: int = 3) -> str:
    if val is None:
        return "n/a"
    return f"{val:.{digits}f}{suffix}"


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "n/a"
    return f"{val * 100:.1f}%"


def render_run_report_html(report: dict[str, Any]) -> str:
    """Render a self-contained static HTML report with inline CSS/JS from a run report dict."""
    run = report["run"]
    summary = report["summary"]
    per_case = report.get("per_case", [])
    attempts = report.get("attempts", [])

    by_case: dict[str, list[dict[str, Any]]] = {}
    for att in attempts:
        by_case.setdefault(att["case_id"], []).append(att)

    git_info = run.get("git") or {}
    git_badge = "no git"
    if git_info.get("commit") or git_info.get("branch"):
        dirty_label = "dirty" if git_info.get("dirty") else "clean"
        git_badge = f"{git_info.get('branch') or '?'} @ {git_info.get('commit') or '?'} ({dirty_label})"

    pass_at = summary.get("pass_at_k") or {}
    pass_pow = summary.get("pass_pow_k") or {}
    dur = summary.get("duration_ms") or {}
    score_stats = summary.get("score") or {}
    flaky_count = len(summary.get("flaky_cases") or [])

    at_str = ", ".join(f"pass@{k}: {_fmt_pct(v)}" for k, v in pass_at.items()) or "n/a"
    pow_str = ", ".join(f"pass^{k}: {_fmt_pct(v)}" for k, v in pass_pow.items()) or "n/a"

    case_blocks: list[str] = []
    for case in per_case:
        cid = case["case_id"]
        group = sorted(by_case.get(cid, []), key=lambda a: a["repetition"])
        status_cls = "flaky" if case["flaky"] else ("fail" if case["passed"] < case["attempts"] else "pass")
        flaky_pill = '<span class="pill warn">FLAKY (40%-60%)</span>' if case["flaky"] else ""

        rep_cells: list[str] = []
        trace_items: list[str] = []
        for att in group:
            if att.get("error"):
                cell_cls = "err"
                cell_label = f"rep {att['repetition']}: ERROR ({att['error']})"
            elif att.get("passed") == 1:
                cell_cls = "ok"
                cell_label = f"rep {att['repetition']}: PASS"
            else:
                cell_cls = "bad"
                cell_label = f"rep {att['repetition']}: FAIL"
            rep_cells.append(f'<span class="rep-dot {cell_cls}" title="{html.escape(cell_label)}"></span>')

            stdin_txt = html.escape(att.get("stdin_json") or "(not recorded)")
            stdout_txt = html.escape(att.get("stdout_text") if att.get("stdout_text") is not None else (att.get("output_text") or ""))
            stderr_txt = html.escape(att.get("stderr_text") or "")
            err_txt = html.escape(att.get("error") or "")
            err_block = "\n".join(part for part in (stderr_txt, err_txt) if part)
            exit_code = att.get("exit_code")
            meta_txt = html.escape(att.get("response_metadata_json") or "{}")

            trace_items.append(
                f'<div class="trace-card">'
                f'<div class="trace-head"><strong>Rep {att["repetition"]}</strong> '
                f'<span class="pill {cell_cls}">{html.escape(cell_label)}</span> '
                f'<span>exit={html.escape(str(exit_code))}</span> '
                f'<span>{_fmt_num(att.get("duration_ms"), " ms", 1)}</span> '
                f'<span>score={_fmt_num(att.get("score"))}</span></div>'
                f'<div class="trace-grid">'
                f'<div><div class="lbl">stdin</div><pre>{stdin_txt}</pre></div>'
                f'<div><div class="lbl">stdout</div><pre>{stdout_txt}</pre></div>'
                f'<div><div class="lbl">stderr / error</div><pre>{err_block}</pre></div>'
                f'<div><div class="lbl">metadata</div><pre>{meta_txt}</pre></div>'
                f'</div></div>'
            )

        case_at = ", ".join(f"@{k}={_fmt_pct(v)}" for k, v in (case.get("pass_at_k") or {}).items())
        case_pow = ", ".join(f"^{k}={_fmt_pct(v)}" for k, v in (case.get("pass_pow_k") or {}).items())
        cdur = case.get("duration_ms") or {}
        case_blocks.append(
            f'<div class="case-row" data-status="{status_cls}">'
            f'<div class="case-summary">'
            f'<div class="case-title"><strong>{html.escape(cid)}</strong> {flaky_pill}</div>'
            f'<div class="case-metrics">'
            f'<span>Pass: {case["passed"]}/{case["attempts"]} ({_fmt_pct(case["pass_rate"])})</span>'
            f'<span>{html.escape(case_at)} | {html.escape(case_pow)}</span>'
            f'<span>p50: {_fmt_num(cdur.get("p50"), "ms", 1)} | p95: {_fmt_num(cdur.get("p95"), "ms", 1)}</span>'
            f'</div>'
            f'<div class="var-bar" aria-label="Multi-rep variance">{"".join(rep_cells)}</div>'
            f'</div>'
            f'<details><summary>Inspect traces ({len(group)} attempts)</summary>'
            f'<div class="trace-list">{"".join(trace_items)}</div></details>'
            f'</div>'
        )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Trajecta Report - {html.escape(str(run["run_id"]))}</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --muted:#94a3b8; --text:#f8fafc; --border:#334155; --ok:#22c55e; --bad:#ef4444; --warn:#f59e0b; }}
  body {{ font-family:system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--text); margin:0; padding:1.5rem 2rem; line-height:1.45; }}
  h1,h2 {{ margin:0 0 .5rem; }}
  .sub {{ color:var(--muted); font-size:.9rem; margin-bottom:1.25rem; display:flex; flex-wrap:wrap; gap:.75rem; }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:.75rem; margin-bottom:1.5rem; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:.85rem 1rem; }}
  .card .k {{ font-size:.75rem; color:var(--muted); text-transform:uppercase; letter-spacing:.04em; }}
  .card .v {{ font-size:1.35rem; font-weight:700; margin-top:.2rem; }}
  .card .s {{ font-size:.78rem; color:var(--muted); margin-top:.25rem; }}
  .filters {{ display:flex; gap:.5rem; margin-bottom:1rem; flex-wrap:wrap; }}
  .filters button {{ background:var(--card); color:var(--text); border:1px solid var(--border); border-radius:6px; padding:.4rem .75rem; cursor:pointer; }}
  .filters button.active {{ border-color:#38bdf8; color:#38bdf8; }}
  .case-row {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:.85rem 1rem; margin-bottom:.75rem; }}
  .case-summary {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:.75rem; }}
  .case-metrics {{ display:flex; flex-wrap:wrap; gap:1rem; font-size:.85rem; color:var(--muted); }}
  .var-bar {{ display:flex; gap:3px; align-items:center; }}
  .rep-dot {{ width:12px; height:18px; border-radius:3px; display:inline-block; }}
  .rep-dot.ok,.pill.ok {{ background:rgba(34,197,94,.22); border:1px solid var(--ok); color:#86efac; }}
  .rep-dot.bad,.pill.bad {{ background:rgba(239,68,68,.22); border:1px solid var(--bad); color:#fca5a5; }}
  .rep-dot.err,.pill.err {{ background:rgba(245,158,11,.22); border:1px solid var(--warn); color:#fcd34d; }}
  .pill {{ font-size:.72rem; padding:.1rem .45rem; border-radius:999px; font-weight:600; }}
  .pill.warn {{ background:rgba(245,158,11,.22); border:1px solid var(--warn); color:#fcd34d; }}
  details {{ margin-top:.65rem; }}
  summary {{ cursor:pointer; color:#38bdf8; font-size:.85rem; }}
  .trace-list {{ margin-top:.65rem; display:flex; flex-direction:column; gap:.5rem; }}
  .trace-card {{ background:#0b1220; border:1px solid var(--border); border-radius:6px; padding:.65rem; }}
  .trace-head {{ display:flex; flex-wrap:wrap; gap:.75rem; font-size:.82rem; margin-bottom:.5rem; align-items:center; }}
  .trace-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); gap:.5rem; }}
  .lbl {{ font-size:.7rem; color:var(--muted); text-transform:uppercase; margin-bottom:.2rem; }}
  pre {{ margin:0; background:#111827; border:1px solid #1f2937; border-radius:4px; padding:.45rem; font-size:.75rem; overflow:auto; max-height:180px; white-space:pre-wrap; word-break:break-word; }}
</style>
</head>
<body>
  <h1>Trajecta Run Report</h1>
  <div class="sub">
    <span><strong>Run:</strong> {html.escape(str(run["run_id"]))}</span>
    <span><strong>Suite:</strong> {html.escape(str(run["suite"]))}</span>
    <span><strong>Evaluator:</strong> {html.escape(str(run["evaluator"]))}</span>
    <span><strong>Status:</strong> {html.escape(str(run["status"]))}</span>
    <span><strong>Git:</strong> {html.escape(git_badge)}</span>
    <span><strong>Dataset:</strong> {html.escape(str(run["dataset_sha256"])[:12])}</span>
  </div>
  <div class="cards">
    <div class="card"><div class="k">Mean Score</div><div class="v">{_fmt_num(score_stats.get("mean"))}</div><div class="s">stddev {_fmt_num(score_stats.get("stddev"))}</div></div>
    <div class="card"><div class="k">Stability (pass@k)</div><div class="v">{_fmt_pct(pass_at.get("1"))}</div><div class="s">{html.escape(at_str)}</div></div>
    <div class="card"><div class="k">Reliability (pass^k)</div><div class="v">{_fmt_pct(pass_pow.get(str(run["repetitions"])) or pass_pow.get("1"))}</div><div class="s">{html.escape(pow_str)}</div></div>
    <div class="card"><div class="k">Latency (p50 / p95)</div><div class="v">{_fmt_num(dur.get("p50"), " ms", 1)}</div><div class="s">p95: {_fmt_num(dur.get("p95"), " ms", 1)}</div></div>
    <div class="card"><div class="k">Flaky / Failures</div><div class="v">{flaky_count} flaky</div><div class="s">{summary.get("adapter_failures", 0)} adapter failures</div></div>
  </div>
  <div class="filters">
    <button class="active" onclick="filterCases('all', this)">All ({len(per_case)})</button>
    <button onclick="filterCases('fail', this)">Has Failures</button>
    <button onclick="filterCases('flaky', this)">Flaky (40%-60%)</button>
    <button onclick="filterCases('pass', this)">100% Passed</button>
  </div>
  <div id="cases">{"".join(case_blocks)}</div>
<script>
function filterCases(mode, btn) {{
  document.querySelectorAll('.filters button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  document.querySelectorAll('.case-row').forEach(row => {{
    const st = row.dataset.status;
    row.style.display = (mode === 'all' || st === mode || (mode === 'fail' && st === 'flaky')) ? '' : 'none';
  }});
}}
</script>
</body>
</html>
"""


def render_dashboard_html(runs: list[dict[str, Any]]) -> str:
    """Render a self-contained HTML dashboard across runs."""
    rows: list[str] = []
    for r in runs:
        git_str = "-"
        if r.get("git_commit") or r.get("git_branch"):
            dirty = "*" if r.get("git_dirty") else ""
            git_str = f"{r.get('git_branch') or '?'}@{r.get('git_commit') or '?'}{dirty}"
        cols = [
            r["run_id"],
            r["suite"],
            r["evaluator"],
            r["status"],
            str(r["repetitions"]),
            git_str,
            r["started_at"],
            r["completed_at"] or "-",
            str(r["dataset_sha256"])[:12],
        ]
        rows.append("<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in cols) + "</tr>")

    return (
        "<!doctype html><meta charset=utf-8><title>Trajecta experiments</title>"
        "<style>body{font-family:system-ui;margin:2rem;background:#0f172a;color:#f8fafc}"
        "table{border-collapse:collapse;width:100%;background:#1e293b}"
        "td,th{border:1px solid #334155;padding:.55rem .75rem;text-align:left;font-size:.9rem}"
        "th{background:#0b1220;color:#94a3b8}</style>"
        "<h1>Trajecta experiment dashboard</h1>"
        "<table><thead><tr><th>Run</th><th>Suite</th><th>Evaluator</th><th>Status</th>"
        "<th>Reps</th><th>Git</th><th>Started</th><th>Completed</th><th>Dataset</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )
