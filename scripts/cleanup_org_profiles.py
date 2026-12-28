"""Idempotent live DB cleanup & normalization for Multi-Org Service Profiles.

Usage:
    uv run python scripts/cleanup_org_profiles.py --dry-run
    uv run python scripts/cleanup_org_profiles.py --apply

On `--apply`, always creates an online SQLite backup (`data/iso_agent.db.bak_pre_org_profiles_<ts>`)
before purging stale disabled-activity rows (e.g., 48 CERTIFICATION rows erroneously cloned into
SITAS) and normalizing `enabled_activities`, `packages`, `branding` across all active orgs.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.crm.org_pricing_catalog_service import (  # noqa: E402
    _mirror_metadata_to_provider_org,
    _purge_disabled_activity_rows,
    _safe_json_obj,
    default_activities_for_org_type,
    default_package_naming_for_activities,
    default_packages_for_activities,
    ensure_org_pricing_profiles_table,
    normalize_branding,
    normalize_enabled_activities,
)
from src.knowledge.db_adapter import DualDatabaseAdapter  # noqa: E402


def _online_backup(db_path: Path) -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak_path = db_path.with_name(f"{db_path.name}.bak_pre_org_profiles_{ts}")
    src = sqlite3.connect(str(db_path))
    dst = sqlite3.connect(str(bak_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return bak_path


def _summarize_catalog(db: DualDatabaseAdapter) -> list[tuple[str, str, int]]:
    rows = db.fetchall(
        """
        SELECT org_id, activity_group, COUNT(*)
        FROM service_pricing_catalog
        GROUP BY org_id, activity_group
        ORDER BY org_id, activity_group
        """
    )
    return [(str(r[0]), str(r[1]), int(r[2] or 0)) for r in rows]


def _inspect_and_plan(db: DualDatabaseAdapter) -> list[dict]:
    orgs = db.fetchall(
        """
        SELECT org_id, org_code, org_name, org_type, COALESCE(metadata_json, '{}')
        FROM provider_organizations
        ORDER BY priority_rank ASC, org_code ASC
        """
    )
    plans: list[dict] = []
    for org_id, org_code, org_name, org_type, meta_raw in orgs:
        oid, code, name, otype = str(org_id), str(org_code).upper(), str(org_name), str(org_type or "CERT_BODY")
        acts = default_activities_for_org_type(otype) if code == "SITAS" else normalize_enabled_activities(
            _safe_json_obj(meta_raw).get("enabled_activities"), otype
        )
        placeholders = ",".join("?" for _ in acts)
        stale_row = db.fetchone(
            f"SELECT COUNT(*) FROM service_pricing_catalog WHERE org_id = ? AND activity_group NOT IN ({placeholders})",
            (oid, *acts),
        )
        stale_cnt = int(stale_row[0] or 0) if stale_row else 0
        plans.append({
            "org_id": oid,
            "org_code": code,
            "org_name": name,
            "org_type": otype,
            "enabled_activities": acts,
            "stale_rows_to_delete": stale_cnt,
        })
    return plans


def _apply_plan(db: DualDatabaseAdapter, plans: list[dict]) -> int:
    total_deleted = 0
    for item in plans:
        oid, code, name, otype = item["org_id"], item["org_code"], item["org_name"], item["org_type"]
        acts = item["enabled_activities"]
        naming = default_package_naming_for_activities(acts, org_name=name, org_code=code)
        pkgs = default_packages_for_activities(acts, org_name=name, package_naming=naming)
        branding = normalize_branding({}, code, name)
        _mirror_metadata_to_provider_org(db, org_id=oid, enabled_activities=acts, packages=pkgs, branding=branding)

        prof = db.fetchone(
            "SELECT catalog_json FROM org_pricing_catalog_profiles WHERE UPPER(org_code) = ? LIMIT 1",
            (code,),
        )
        if prof is not None:
            cat = _safe_json_obj(prof[0])
            if "CERTIFICATION" not in acts:
                cat["iso_pricing_matrix"] = []
            cat["enabled_activities"] = acts
            cat["packages"] = pkgs
            cat["package_naming"] = naming
            cat["branding"] = branding
            db.execute(
                """
                UPDATE org_pricing_catalog_profiles
                SET package_naming_json = ?, catalog_json = ?,
                    enabled_activities_json = ?, packages_json = ?, branding_json = ?
                WHERE UPPER(org_code) = ?
                """,
                (
                    json.dumps(naming, ensure_ascii=False),
                    json.dumps(cat, ensure_ascii=False),
                    json.dumps(acts, ensure_ascii=False),
                    json.dumps(pkgs, ensure_ascii=False),
                    json.dumps(branding, ensure_ascii=False),
                    code,
                ),
            )
        total_deleted += _purge_disabled_activity_rows(db, oid, acts)
    return total_deleted


def main() -> int:
    parser = argparse.ArgumentParser(description="Clean & normalize multi-org service profiles in SQLite.")
    parser.add_argument("--db", default=str(PROJECT_ROOT / "data" / "iso_agent.db"), help="Path to SQLite DB")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Inspect only (default)")
    mode.add_argument("--apply", action="store_true", help="Backup DB and apply cleanup")
    args = parser.parse_args()

    db_path = Path(args.db).resolve()
    if not db_path.is_file():
        print(f"DB not found: {db_path}")
        return 1

    if not args.apply:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            cur = con.cursor()
            print("BEFORE service_pricing_catalog:")
            for r in cur.execute("SELECT org_id, activity_group, COUNT(*) FROM service_pricing_catalog GROUP BY org_id, activity_group ORDER BY org_id, activity_group"):
                print(" ", r)
            print("\nPLANNED ORG PROFILES (DRY-RUN):")
            org_rows = cur.execute(
                "SELECT org_id, org_code, org_name, org_type, COALESCE(metadata_json, '{}') "
                "FROM provider_organizations ORDER BY priority_rank, org_code"
            ).fetchall()
            for oid, code, name, otype, meta_raw in org_rows:
                acts = default_activities_for_org_type(otype) if str(code).upper() == "SITAS" else normalize_enabled_activities(_safe_json_obj(meta_raw).get("enabled_activities"), str(otype))
                ph = ",".join("?" for _ in acts)
                stale = cur.execute(f"SELECT COUNT(*) FROM service_pricing_catalog WHERE org_id = ? AND activity_group NOT IN ({ph})", (oid, *acts)).fetchone()[0]
                print(f"  {code:10s} type={otype:20s} acts={acts} stale_to_delete={stale}")
        finally:
            con.close()
        return 0

    bak = _online_backup(db_path)
    print(f"Backup created: {bak}")
    db = DualDatabaseAdapter(database_url="", sqlite_path=db_path)
    ensure_org_pricing_profiles_table(db)
    print("BEFORE:", _summarize_catalog(db))
    plans = _inspect_and_plan(db)
    deleted = _apply_plan(db, plans)
    print(f"Deleted stale rows: {deleted}")
    print("AFTER:", _summarize_catalog(db))
    qc = db.fetchone("PRAGMA quick_check")
    print("PRAGMA quick_check:", qc[0] if qc else "unknown")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
