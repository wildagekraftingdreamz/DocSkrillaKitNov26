"""Report generation: one JSON artefact plus a self-contained HTML view."""

from __future__ import annotations

import datetime as dt
import html
import json
from pathlib import Path

from docskrilla import __version__
from docskrilla import diagnostics as diag
from docskrilla import platform_info as pi

SCHEMA_VERSION = 1


def build_report(results: list[diag.CheckResult], snapshot: pi.HostSnapshot | None = None) -> dict:
    snapshot = snapshot or pi.snapshot()
    return {
        "schema": SCHEMA_VERSION,
        "toolkit": {"name": "DocSkrillaKit", "version": __version__},
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "host": snapshot.to_dict(),
        "summary": diag.summarise(results),
        "checks": [result.to_dict() for result in results],
    }


def write_json(report: dict, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return path


_STATUS_LABEL = {diag.OK: "PASS", diag.WARN: "WARN", diag.FAIL: "FAIL", diag.SKIP: "SKIP"}
_STATUS_COLOUR = {
    diag.OK: "#1f9d55",
    diag.WARN: "#c98a05",
    diag.FAIL: "#cc3b3b",
    diag.SKIP: "#6b7280",
}

_CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { margin: 0; padding: 32px; background: #0d1117; color: #e6edf3;
       font: 15px/1.5 "Segoe UI", system-ui, -apple-system, sans-serif; }
h1 { margin: 0 0 4px; font-size: 26px; letter-spacing: -0.02em; }
h2 { margin: 32px 0 12px; font-size: 16px; text-transform: uppercase;
     letter-spacing: 0.08em; color: #9aa7b4; font-weight: 600; }
.meta { color: #9aa7b4; font-size: 13px; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
         gap: 12px; margin-top: 20px; }
.card { background: #161b22; border: 1px solid #21262d; border-radius: 10px; padding: 14px 16px; }
.card .n { font-size: 24px; font-weight: 700; }
.card .l { font-size: 12px; text-transform: uppercase; letter-spacing: 0.08em; color: #9aa7b4; }
table { width: 100%; border-collapse: collapse; margin-top: 8px; }
th, td { text-align: left; padding: 10px 12px; border-bottom: 1px solid #21262d;
         vertical-align: top; font-size: 14px; }
th { color: #9aa7b4; font-size: 12px; text-transform: uppercase; letter-spacing: 0.06em; }
.chip { display: inline-block; min-width: 58px; text-align: center; padding: 2px 8px;
        border-radius: 999px; font-size: 11px; font-weight: 700; letter-spacing: 0.06em;
        color: #fff; }
details { margin-top: 6px; }
summary { cursor: pointer; color: #58a6ff; font-size: 12px; }
pre { margin: 6px 0 0; padding: 10px; background: #0b0f14; border-radius: 8px;
      font-size: 12px; overflow-x: auto; color: #c9d1d9; }
footer { margin-top: 40px; color: #6b7280; font-size: 12px; }
"""


def render_html(report: dict) -> str:
    host = report.get("host", {})
    summary = report.get("summary", {})
    counts = summary.get("counts", {})
    title = f"DocSkrillaKit diagnostic report - {host.get('hostname', 'unknown host')}"

    cards = "".join(
        f'<div class="card"><div class="n" style="color:{_STATUS_COLOUR[status]}">{counts.get(status, 0)}</div>'
        f'<div class="l">{_STATUS_LABEL[status]}</div></div>'
        for status in diag.STATUSES
    )

    rows = []
    for check in report.get("checks", []):
        status = check.get("status", diag.SKIP)
        details = check.get("details") or {}
        detail_html = ""
        if details:
            detail_html = (
                "<details><summary>details</summary><pre>"
                + html.escape(json.dumps(details, indent=2))
                + "</pre></details>"
            )
        rows.append(
            "<tr>"
            f'<td><span class="chip" style="background:{_STATUS_COLOUR.get(status, "#6b7280")}">'
            f"{_STATUS_LABEL.get(status, status.upper())}</span></td>"
            f"<td><strong>{html.escape(str(check.get('title', check.get('id', ''))))}</strong>"
            f"{detail_html}</td>"
            f"<td>{html.escape(str(check.get('summary', '')))}</td>"
            "</tr>"
        )

    volumes = host.get("volumes") or []
    vol_rows = "".join(
        f"<tr><td>{html.escape(str(v.get('path', '')))}</td>"
        f"<td>{pi.human_bytes(v.get('total'))}</td>"
        f"<td>{pi.human_bytes(v.get('free'))}</td></tr>"
        for v in volumes
    )

    mem_total = pi.human_bytes(host.get("memory_total"))
    uptime = host.get("uptime_seconds")
    uptime_text = f"{uptime / 86400:.1f} days" if isinstance(uptime, int) else "unknown"

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title><style>{_CSS}</style></head>
<body>
<h1>DocSkrillaKit diagnostic report</h1>
<div class="meta">{html.escape(str(host.get("hostname", "unknown")))} &middot;
{html.escape(str(host.get("system", "")))} {html.escape(str(host.get("release", "")))}
({html.escape(str(host.get("machine", "")))}) &middot; captured
{html.escape(str(report.get("generated_at", "")))} &middot;
toolkit v{html.escape(str(report.get("toolkit", {}).get("version", "")))}
</div>

<div class="cards">{cards}</div>

<h2>Hardware and platform</h2>
<table>
<tr><th>Property</th><th>Value</th></tr>
<tr><td>Processor</td><td>{html.escape(str(host.get("cpu_model", "unknown")))}</td></tr>
<tr><td>Threads / physical cores</td><td>{html.escape(str(host.get("cpu_logical", "")))} / {html.escape(str(host.get("cpu_physical") or "unknown"))}</td></tr>
<tr><td>Memory</td><td>{mem_total}</td></tr>
<tr><td>Firmware</td><td>{html.escape(str(host.get("firmware", "unknown")).upper())}</td></tr>
<tr><td>Uptime</td><td>{html.escape(uptime_text)}</td></tr>
<tr><td>Elevated</td><td>{"yes" if host.get("elevated") else "no"}</td></tr>
</table>

<h2>Volumes</h2>
<table><tr><th>Mount</th><th>Total</th><th>Free</th></tr>{vol_rows or "<tr><td colspan=3>none reported</td></tr>"}</table>

<h2>Checks</h2>
<table><tr><th>Status</th><th>Check</th><th>Result</th></tr>{"".join(rows)}</table>

<footer>Generated offline by DocSkrillaKit. No data left this machine.</footer>
</body></html>
"""


def write_report_bundle(
    results: list[diag.CheckResult],
    out_dir: Path | str,
    snapshot: pi.HostSnapshot | None = None,
    stem: str | None = None,
) -> tuple[Path, Path]:
    out = Path(out_dir)
    stem = stem or dt.datetime.now().strftime("diag-%Y%m%d-%H%M%S")
    report = build_report(results, snapshot)
    json_path = write_json(report, out / f"{stem}.json")
    html_path = out / f"{stem}.html"
    html_path.write_text(render_html(report), encoding="utf-8")
    return json_path, html_path
