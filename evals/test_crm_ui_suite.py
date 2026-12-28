"""Verification suite for Enterprise ISO CRM 360 UI Shell & Sub-Modules."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
import shutil
import subprocess

from fastapi.testclient import TestClient

import api.main as api_main

REPO_ROOT = Path(__file__).resolve().parents[1]
PUBLIC_DIR = REPO_ROOT / "public"

ALL_PUBLIC_JS_FILES: tuple[str, ...] = (
    "app.js",
    "live_topology.js",
    "sales_console.js",
    "chibi_cast.js",
    "enterprise_hub.js",
    "crm_accounts_workspace.js",
    "crm_capabilities_hub.js",
    "crm_pricing_studio.js",
)

NEW_CRM_JS_FILES: tuple[str, ...] = (
    "crm_accounts_workspace.js",
    "crm_capabilities_hub.js",
    "crm_pricing_studio.js",
)

REQUIRED_HTML_IDS: tuple[str, ...] = (
    "tabBtnCrm",
    "tab-crm",
    "crmSuiteRoot",
    "crmKpiStrip",
    "crmSubNav",
    "crmViewAccounts",
    "crmViewCapabilities",
    "crmViewPricing",
    "crmViewKnowledge",
    "crmGlobalSearchInput",
    "tabBtnChat",
    "tab-chat",
    "tabBtnBuilder",
    "tab-builder",
    "tabBtnKnowledge",
    "tab-knowledge",
    "tabBtnSkills",
    "tab-skills",
    "tabBtnSales",
    "tab-sales",
    "enterpriseHubRoot",
    "themeToggle",
    "vnClockBadge",
    "chibiOrbBtn",
)

REQUIRED_ASSET_REFS: tuple[str, ...] = (
    "Nunito",
    "crm_suite.css",
    "app.js",
    "chibi_cast.js",
    "enterprise_hub.js",
    "crm_accounts_workspace.js",
    "crm_capabilities_hub.js",
    "crm_pricing_studio.js",
)

STATIC_ASSET_EXPECTATIONS: tuple[tuple[str, str], ...] = (
    ("/", "text/html"),
    ("/static/crm_suite.css", "text/css"),
    ("/static/crm_accounts_workspace.js", "javascript"),
    ("/static/crm_capabilities_hub.js", "javascript"),
    ("/static/crm_pricing_studio.js", "javascript"),
    ("/static/enterprise_hub.js", "javascript"),
)

FORBIDDEN_JS_PATTERNS: tuple[tuple[str, str], ...] = (
    ("bare javascript: href", r"""href\s*=\s*["']\s*javascript:"""),
    ("eval() call", r"""\beval\s*\("""),
    ("new Function() call", r"""\bnew\s+Function\s*\("""),
    ("document.write() call", r"""\bdocument\.write\s*\("""),
)


def test_all_public_js_syntax_valid() -> None:
    """Validate JavaScript syntax with `node --check` across all 8 public/ JS files."""
    node_bin = shutil.which("node")
    assert node_bin, "Node.js binary (`node`) is required to run `node --check`."
    missing = [name for name in ALL_PUBLIC_JS_FILES if not (PUBLIC_DIR / name).is_file()]
    assert not missing, f"Missing public JS files: {missing}"

    failures: list[str] = []
    for name in ALL_PUBLIC_JS_FILES:
        proc = subprocess.run(
            [node_bin, "--check", str(PUBLIC_DIR / name)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            failures.append(f"{name}: {proc.stderr.strip() or proc.stdout.strip()}")
    assert not failures, "JS syntax check failed:\n" + "\n".join(failures)


def test_index_html_crm_shell_and_legacy_ids() -> None:
    """Verify CRM 360 shell IDs, 5 preserved legacy tabs, Nunito, Day/Night & Chibi hooks, zero duplicate IDs."""
    html = (PUBLIC_DIR / "index.html").read_text(encoding="utf-8")

    missing_ids = [el_id for el_id in REQUIRED_HTML_IDS if f'id="{el_id}"' not in html]
    assert not missing_ids, f"Missing required HTML IDs in public/index.html: {missing_ids}"

    missing_refs = [ref for ref in REQUIRED_ASSET_REFS if ref not in html]
    assert not missing_refs, f"Missing required asset/font references in public/index.html: {missing_refs}"

    all_ids = re.findall(r'\bid=["\']([^"\']+)["\']', html)
    duplicates = sorted(el_id for el_id, count in Counter(all_ids).items() if count > 1)
    assert not duplicates, f"Duplicate HTML IDs found in public/index.html: {duplicates}"


def test_fastapi_serves_crm_static_assets() -> None:
    """Verify FastAPI serves `/` and all CRM static CSS/JS assets with HTTP 200 & proper content-types."""
    with TestClient(api_main.app) as client:
        for route, expected_ct in STATIC_ASSET_EXPECTATIONS:
            resp = client.get(route)
            assert resp.status_code == 200, f"GET {route} returned HTTP {resp.status_code}"
            ct = resp.headers.get("content-type", "").lower()
            assert expected_ct in ct, f"GET {route} unexpected content-type: {ct!r}"


def test_crm_js_static_security_hygiene() -> None:
    """Scan new CRM JS modules for esc()/safeUrl() usage and absence of dangerous sinks."""
    missing = [name for name in NEW_CRM_JS_FILES if not (PUBLIC_DIR / name).is_file()]
    assert not missing, f"Missing CRM JS files: {missing}"

    for name in NEW_CRM_JS_FILES:
        src = (PUBLIC_DIR / name).read_text(encoding="utf-8")
        assert "esc(" in src or "escapeHtml(" in src, f"{name} must escape dynamic HTML via esc()/escapeHtml()"
        assert "safeUrl(" in src, f"{name} must validate external links via safeUrl()"
        for label, pattern in FORBIDDEN_JS_PATTERNS:
            assert re.search(pattern, src, re.IGNORECASE) is None, f"{name} contains forbidden {label}"


def test_pricing_studio_contract_endpoints_and_rbac() -> None:
    """Verify `crm_pricing_studio.js` registers 'pricing' view and covers 4-activity pricing + RBAC."""
    src = (PUBLIC_DIR / "crm_pricing_studio.js").read_text(encoding="utf-8")
    expected_markers = (
        'registerView("pricing"',
        "/api/v1/pricing/catalog",
        "/api/v1/pricing/calculate/testing",
        "/api/v1/pricing/calculate/certification",
        "/api/v1/pricing/calculate/training",
        "/api/v1/pricing/calculate/consulting",
        "/api/v1/pricing/compare",
        "/api/v1/pricing/export",
        "/api/v1/pricing/quotes",
        "crm-locked-card",
        "PENDING_DISCOUNT_APPROVAL",
        "VERIFIED_ACTIVE",
        "EXPIRING_SOON",
        "MISSING_OR_EXPIRED",
        "crm-compare-grid",
        "crm-compare-best",
        "crm-discount-lock-banner",
    )
    missing = [m for m in expected_markers if m not in src]
    assert not missing, f"crm_pricing_studio.js missing expected contract markers: {missing}"
