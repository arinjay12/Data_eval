"""
Run every adapter, validate what it returns, and print a coverage report.

This answers, per data category: can we actually get it from a free source, and
is what we get good enough for bias-free research?

Run:  python run_checks.py            # all adapters
      python run_checks.py --list     # just show what's wired up
"""
from __future__ import annotations

import sys
import traceback

import adapters as A
import validators as V

LINE = "=" * 72


def run_adapter(ad: A.Adapter) -> tuple[str, list[V.CheckResult] | None, str]:
    """Return (status, results, note). status in {ok, unavailable, error}."""
    try:
        df = ad.fetch()
    except A.AdapterUnavailable as e:
        return "unavailable", None, str(e)
    except Exception as e:  # noqa: BLE001 - report any adapter bug, don't crash the run
        return "error", None, f"{type(e).__name__}: {e}"

    validator = V.VALIDATORS.get(ad.category)
    if validator is None:
        return "error", None, f"no validator for category {ad.category!r}"
    try:
        return "ok", validator(df), f"{len(df)} rows"
    except Exception as e:  # noqa: BLE001
        return "error", None, f"validator crashed: {type(e).__name__}: {e}\n{traceback.format_exc()}"


def main() -> int:
    if "--list" in sys.argv:
        for ad in A.ADAPTERS:
            print(f"{ad.category:18} {ad.name:32} {ad.source_note}")
        return 0

    print(LINE)
    print("DATA SOURCE CHECK -- free sources vs our 8 requirements")
    print(LINE)

    summary: list[tuple[str, str, str]] = []

    for ad in A.ADAPTERS:
        print(f"\n{'-' * 72}\n{ad.category.upper()}  <-  {ad.name}\n{ad.source_note}\n{'-' * 72}")
        status, results, note = run_adapter(ad)

        if status != "ok":
            print(f"  [{status.upper()}] {note}")
            summary.append((ad.category, ad.name, status.upper()))
            continue

        print(f"  fetched: {note}")
        for r in results or []:
            print("   ", r)
        passed, failed, warned = V.summarise(results or [])
        verdict = "USABLE" if failed == 0 else "NOT USABLE"
        print(f"  -> {passed} passed / {failed} failed / {warned} warnings  ==> {verdict}")
        summary.append((ad.category, ad.name, f"{verdict} ({failed} fail, {warned} warn)"))

    print("\n" + LINE)
    print("SUMMARY")
    print(LINE)
    print(f"{'CATEGORY':18} {'SOURCE':32} RESULT")
    for cat, name, res in summary:
        print(f"{cat:18} {name:32} {res}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
