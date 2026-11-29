#!/usr/bin/env python3
"""Assert pytest-cov JSON metrics meet the project floor.

Checks statement, branch, function, and combined coverage each >= threshold.
Designed to run after ``pytest --cov-report=json:coverage.json``.

Usage:
  py -3 scripts/check_coverage_metrics.py
  py -3 scripts/check_coverage_metrics.py --threshold 95 --json coverage.json
"""

from __future__ import annotations

import argparse
import ast
import json
import logging
import sys
from pathlib import Path
from typing import Any

LOG = logging.getLogger("check_coverage_metrics")

DEFAULT_THRESHOLD = 95.0
DEFAULT_JSON = "coverage.json"
DEFAULT_SOURCE = Path("src/cursor_goal")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json",
        type=Path,
        default=Path(DEFAULT_JSON),
        help="Path to coverage.py JSON report (default: coverage.json)",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=DEFAULT_THRESHOLD,
        help=f"Minimum percent for each metric (default: {DEFAULT_THRESHOLD})",
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=DEFAULT_SOURCE,
        help="Package source tree for function-coverage analysis",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser.parse_args(argv)


def _is_type_checking(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return False


def _is_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for deco in node.decorator_list:
        name = deco.id if isinstance(deco, ast.Name) else None
        if isinstance(deco, ast.Attribute):
            name = deco.attr
        if name in {"overload", "abstractmethod"}:
            return True
    return False


def _docstring_lines(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[int]:
    if not node.body:
        return set()
    first = node.body[0]
    if not isinstance(first, ast.Expr) or not isinstance(first.value, ast.Constant):
        return set()
    if not isinstance(first.value.value, str):
        return set()
    end = first.end_lineno or first.lineno
    return set(range(first.lineno, end + 1))


def _nested_spans(node: ast.AST) -> set[int]:
    spans: set[int] = set()
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            end = child.end_lineno or child.lineno
            spans.update(range(child.lineno, end + 1))
            continue
        spans.update(_nested_spans(child))
    return spans


def _executable_body_lines(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[int]:
    """Lines that must run for the function to count as covered."""
    if not node.body:
        return set()
    end = node.end_lineno or node.lineno
    lines = set(range(node.body[0].lineno, end + 1))
    lines -= _docstring_lines(node)
    lines -= _nested_spans(node)
    lines.discard(node.lineno)
    return lines


def _collect_functions(
    tree: ast.AST,
) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    found: list[ast.FunctionDef | ast.AsyncFunctionDef] = []

    class _Visitor(ast.NodeVisitor):  # pylint: disable=invalid-name
        """visit_* names are the ast.NodeVisitor contract."""

        def visit_If(self, node: ast.If) -> None:  # pylint: disable=invalid-name
            if _is_type_checking(node.test):
                return
            self.generic_visit(node)

        def visit_FunctionDef(  # pylint: disable=invalid-name
            self, node: ast.FunctionDef
        ) -> None:
            if not _is_overload(node):
                found.append(node)
            self.generic_visit(node)

        def visit_AsyncFunctionDef(  # pylint: disable=invalid-name
            self, node: ast.AsyncFunctionDef
        ) -> None:
            if not _is_overload(node):
                found.append(node)
            self.generic_visit(node)

    _Visitor().visit(tree)
    return found


def _measured_lines(report: dict[str, Any]) -> dict[Path, set[int]]:
    measured: dict[Path, set[int]] = {}
    for file_path, info in report.get("files", {}).items():
        raw = Path(file_path)
        resolved = raw.resolve() if raw.is_absolute() else (Path.cwd() / raw).resolve()
        executed = set(info.get("executed_lines", []))
        excluded = set(info.get("excluded_lines", []))
        measured[resolved] = executed - excluded
    return measured


def _function_coverage(report: dict[str, Any], source: Path) -> tuple[float, int, int]:
    """Return (percent, covered, total) from executable body lines only.

    ``def`` headers, docstrings, nested defs, ``TYPE_CHECKING`` blocks, and
    ``@overload`` stubs do not count. A function is covered only when one of
    its own body lines was executed.
    """
    measured = _measured_lines(report)
    total = 0
    covered = 0
    missing: list[str] = []
    if not source.is_dir():
        raise FileNotFoundError(f"Source tree not found: {source}")

    for path in sorted(source.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        executed = measured.get(path.resolve(), set())
        for node in _collect_functions(tree):
            lines = _executable_body_lines(node)
            if not lines:
                continue
            total += 1
            if lines & executed:
                covered += 1
            else:
                missing.append(f"{path.name}:{node.name}:{node.lineno}")

    percent = 100.0 if total == 0 else (100.0 * covered / total)
    if missing:
        LOG.debug("Uncovered functions: %s", ", ".join(missing))
    return percent, covered, total


def evaluate(report: dict[str, Any], *, source: Path, threshold: float) -> int:
    totals = report["totals"]
    statement = float(totals["percent_statements_covered"])
    branch = float(totals["percent_branches_covered"])
    combined = float(totals["percent_covered"])
    function_pct, fn_covered, fn_total = _function_coverage(report, source)

    metrics = {
        "statement": statement,
        "branch": branch,
        "function": function_pct,
        "combined": combined,
    }
    LOG.info(
        "Coverage metrics: statement=%.2f%% branch=%.2f%% function=%.2f%% "
        "(%s/%s) combined=%.2f%% (threshold=%.2f%%)",
        statement,
        branch,
        function_pct,
        fn_covered,
        fn_total,
        combined,
        threshold,
    )

    failed = [name for name, value in metrics.items() if value < threshold]
    if failed:
        LOG.error(
            "Coverage below %.2f%% for: %s",
            threshold,
            ", ".join(f"{name}={metrics[name]:.2f}%" for name in failed),
        )
        return 1
    LOG.info("All coverage metrics meet threshold")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="[coverage-metrics] %(levelname)s: %(message)s",
        stream=sys.stderr,
    )
    if not args.json.is_file():
        LOG.error(
            "Coverage JSON not found: %s (run pytest with --cov-report=json)",
            args.json,
        )
        return 2
    report = json.loads(args.json.read_text(encoding="utf-8"))
    try:
        return evaluate(report, source=args.source, threshold=args.threshold)
    except FileNotFoundError as exc:
        LOG.error("%s", exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
