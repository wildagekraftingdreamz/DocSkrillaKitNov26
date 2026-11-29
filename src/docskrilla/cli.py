"""DocSkrillaKit command line interface."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from docskrilla import __version__
from docskrilla import diagnostics as diag
from docskrilla import manifest as mf
from docskrilla import platform_info as pi
from docskrilla import report as rp
from docskrilla import runner

STATUS_MARK = {diag.OK: "[ OK ]", diag.WARN: "[WARN]", diag.FAIL: "[FAIL]", diag.SKIP: "[SKIP]"}


def _manifest(args) -> mf.Manifest:
    return mf.load_manifest(getattr(args, "manifest", None))


def _work_dir() -> Path:
    path = mf.repo_root() / "work"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cmd_info(args) -> int:
    snap = pi.snapshot()
    manifest = _manifest(args)
    print(f"DocSkrillaKit {__version__}")
    print(f"  manifest   : {manifest.path} ({len(manifest.modules)} modules)")
    print(f"  toolkit    : {manifest.toolkit.get('name', '?')} {manifest.toolkit.get('release', '')}")
    print(f"  host       : {snap.hostname} ({snap.system} {snap.release}, {snap.machine})")
    print(f"  firmware   : {snap.firmware}")
    print(f"  elevated   : {'yes' if snap.elevated else 'no'}")
    print(f"  python     : {snap.python}")
    print(f"  cpu        : {snap.cpu_model} ({snap.cpu_logical} threads)")
    print(f"  memory     : {pi.human_bytes(snap.memory_total)}")
    print(f"  uptime     : {snap.uptime_seconds}s")
    print(f"  categories : {', '.join(manifest.categories_present())}")
    return 0


def cmd_modules(args) -> int:
    manifest = _manifest(args)
    modules = manifest.by_category(args.category, args.platform or pi.os_family())
    if not modules:
        print("No modules match those filters.")
        return 0
    current = None
    for module in modules:
        if module.category != current:
            current = module.category
            print(f"\n{mf.CATEGORIES[current]} ({current})")
        flags = f"{module.kind}/{module.risk}"
        print(f"  {module.id:<24} {module.name:<34} {flags:<14} {module.license}")
    print(f"\n{len(modules)} module(s).")
    return 0


def cmd_show(args) -> int:
    manifest = _manifest(args)
    module = manifest.get(args.id)
    if not module:
        print(f"error: no module '{args.id}'", file=sys.stderr)
        return 2
    print(f"{module.name}  ({module.id})")
    print(f"  category : {module.category}")
    print(f"  kind     : {module.kind}   risk: {module.risk}   license: {module.license}")
    print(f"  ships as : {module.distribution}")
    if module.download:
        print(f"  download : {module.download}")
    print(f"  version  : {module.version or 'n/a'}")
    print(f"  platforms: {', '.join(module.platforms)}")
    print(f"  url      : {module.url or 'n/a'}")
    print(f"  sha256   : {module.sha256 or 'unpinned'}")
    print(f"  params   : {', '.join(module.params) or 'none'}")
    print(f"  desc     : {module.description}")
    for platform_key, argv in module.run.items():
        print(f"  run[{platform_key}]: {' '.join(argv)}")
    state = runner.verify_payload(module)
    print(f"  payload  : {state['state']} - {state['detail']}")
    return 0


def cmd_diag(args) -> int:
    only = args.only.split(",") if args.only else None
    skip = args.skip.split(",") if args.skip else None
    results = diag.run_all(only=only, skip=skip)
    summary = diag.summarise(results)
    for result in results:
        print(f"{STATUS_MARK.get(result.status, '[????]')} {result.title:<24} {result.summary}")
    counts = summary["counts"]
    print(
        f"\n{summary['total']} checks: {counts.get(diag.OK, 0)} pass, {counts.get(diag.WARN, 0)} warn, "
        f"{counts.get(diag.FAIL, 0)} fail, {counts.get(diag.SKIP, 0)} skipped"
    )
    if not args.no_files:
        out_dir = Path(args.out) if args.out else _work_dir() / "reports"
        json_path, html_path = rp.write_report_bundle(results, out_dir)
        print(f"report: {json_path}")
        print(f"html  : {html_path}")
    if args.json_only:
        print(json.dumps(rp.build_report(results), indent=2))
    if args.fail_on_fail and summary["counts"].get(diag.FAIL):
        return 1
    return 0


def cmd_run(args) -> int:
    manifest = _manifest(args)
    module = manifest.get(args.id)
    if not module:
        print(f"error: no module '{args.id}'", file=sys.stderr)
        return 2
    params = {}
    for item in args.param or []:
        key, sep, value = item.partition("=")
        if not sep:
            print(f"error: --param expects key=value, got '{item}'", file=sys.stderr)
            return 2
        params[key] = value
    record = runner.run_module(
        module,
        params=params,
        execute=args.execute,
        allow_unverified=args.allow_unverified,
        timeout=args.timeout,
    )
    print(f"module  : {module.name} ({module.id})")
    print(f"command : {' '.join(record.argv) if record.argv else '(none)'}")
    print(f"result  : {'executed' if record.executed else 'dry-run'} exit={record.exit_code} "
          f"{record.duration_ms}ms")
    if record.note:
        print(f"note    : {record.note}")
    if record.log:
        print(f"log     : {record.log}")
    return 0 if record.exit_code in (0, None) else 1


def cmd_verify(args) -> int:
    manifest = _manifest(args)
    modules = manifest.modules
    if args.id:
        module = manifest.get(args.id)
        if not module:
            print(f"error: no module '{args.id}'", file=sys.stderr)
            return 2
        modules = [module]
    tally = {
        "ready": 0,
        "archived": 0,
        "incompatible": 0,
        "missing": 0,
        "unverified": 0,
        "mismatch": 0,
    }
    for module in modules:
        state = runner.verify_payload(module)
        tally[state["state"]] = tally.get(state["state"], 0) + 1
        if state["state"] != "ready" or args.verbose:
            print(f"{state['state']:<11} {module.id:<24} {state['detail']}")
    print("\n" + " | ".join(f"{key} {value}" for key, value in sorted(tally.items())))
    if tally["mismatch"]:
        print("error: checksum mismatches found - do not boot with these payloads", file=sys.stderr)
        return 1
    return 0


def cmd_report(args) -> int:
    reports = sorted((_work_dir() / "reports").glob("*.json"))
    if not reports:
        print("error: no diagnostic report yet - run 'docskrilla diag' first", file=sys.stderr)
        return 2
    source = Path(args.from_json) if args.from_json else reports[-1]
    data = json.loads(source.read_text(encoding="utf-8"))
    if args.html:
        target = Path(args.out) if args.out else source.with_suffix(".html")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rp.render_html(data), encoding="utf-8")
        print(f"html: {target}")
        return 0
    print(json.dumps(data.get("summary", {}), indent=2))
    return 0


def cmd_gui(args) -> int:
    from docskrilla import gui

    return gui.main(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="docskrilla",
        description="DocSkrillaKit - offline computer diagnostics and recovery toolkit.",
    )
    parser.add_argument("--version", action="version", version=f"DocSkrillaKit {__version__}")
    parser.add_argument("--manifest", help="path to an alternative tools.json")
    sub = parser.add_subparsers(dest="command", required=True)

    info = sub.add_parser("info", help="show toolkit and host information")
    info.set_defaults(func=cmd_info)

    modules = sub.add_parser("modules", help="list catalogued modules")
    modules.add_argument("--category", choices=sorted(mf.CATEGORIES))
    modules.add_argument("--platform", choices=sorted(mf.PLATFORMS))
    modules.set_defaults(func=cmd_modules)

    show = sub.add_parser("show", help="show one module in detail")
    show.add_argument("id")
    show.set_defaults(func=cmd_show)

    diag_p = sub.add_parser("diag", help="run built-in diagnostic checks")
    diag_p.add_argument("--only", help="comma separated check ids")
    diag_p.add_argument("--skip", help="comma separated check ids to skip")
    diag_p.add_argument("--out", help="report output directory")
    diag_p.add_argument("--no-files", action="store_true", help="print only, write nothing")
    diag_p.add_argument("--json-only", action="store_true", help="also print the JSON report")
    diag_p.add_argument("--fail-on-fail", action="store_true", help="exit 1 when a check fails")
    diag_p.set_defaults(func=cmd_diag)

    run_p = sub.add_parser("run", help="run a catalogued module (dry-run by default)")
    run_p.add_argument("id")
    run_p.add_argument("--param", action="append", metavar="KEY=VALUE")
    run_p.add_argument("--execute", action="store_true", help="actually start the tool")
    run_p.add_argument("--allow-unverified", action="store_true", help="run payloads without a pinned checksum")
    run_p.add_argument("--timeout", type=int, default=1800)
    run_p.set_defaults(func=cmd_run)

    verify_p = sub.add_parser("verify", help="verify module availability and checksums")
    verify_p.add_argument("id", nargs="?")
    verify_p.add_argument("--verbose", action="store_true")
    verify_p.set_defaults(func=cmd_verify)

    report_p = sub.add_parser("report", help="re-render a stored report")
    report_p.add_argument("--from-json", help="path to a report JSON")
    report_p.add_argument("--html", action="store_true", help="render HTML")
    report_p.add_argument("--out", help="output path for HTML")
    report_p.set_defaults(func=cmd_report)

    gui_p = sub.add_parser("gui", help="start the graphical launcher")
    gui_p.set_defaults(func=cmd_gui)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
