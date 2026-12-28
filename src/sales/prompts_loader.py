"""Cached YAML & Markdown prompt/catalog loader for the ISO Sales Multi-Agent domain."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
import unicodedata
from typing import Any

import yaml

from src.core.settings import PROJECT_ROOT
from src.sales.schemas import ScaleTier

SALES_KB_DIR: Path = PROJECT_ROOT / "configs" / "sales_kb"
SALES_PROMPTS_DIR: Path = PROJECT_ROOT / "configs" / "sales_prompts"


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text or "")


def _norm(text: str) -> str:
    return _nfc(text).lower().strip()


_AMBIGUOUS_SINGLE_SYLLABLES: frozenset[str] = frozenset({
    "chế biến",  # "chế biến gỗ" vs "chế biến thực phẩm"
})


def contains_keyword_bounded(text_norm: str, kw_norm: str) -> bool:
    """Unicode whole-word / phrase match preventing 'cá' in 'các', 'ai' in 'thương mại', 'it' in 'vietgap', 'trà' in 'kiểm tra'."""
    if not text_norm or not kw_norm:
        return False
    return bool(
        re.search(
            rf"(?<![0-9a-zA-ZÀ-ỹ]){re.escape(kw_norm)}(?![0-9a-zA-ZÀ-ỹ])",
            text_norm,
        )
    )


def _normalize_yaml_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return _nfc(obj)
    if isinstance(obj, list):
        return [_normalize_yaml_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {_normalize_yaml_obj(k): _normalize_yaml_obj(v) for k, v in obj.items()}
    return obj


@lru_cache(maxsize=16)
def load_sales_kb_yaml(filename: str, kb_dir_str: str = "") -> dict[str, Any]:
    """Load and NFC-normalize a YAML file from `configs/sales_kb/`."""
    base = Path(kb_dir_str) if kb_dir_str else SALES_KB_DIR
    path = base / filename
    if not path.is_file():
        return {}
    raw = _nfc(path.read_text(encoding="utf-8"))
    loaded = yaml.safe_load(raw) or {}
    return _normalize_yaml_obj(loaded) if isinstance(loaded, dict) else {}


@lru_cache(maxsize=32)
def load_sales_prompt(name: str, prompts_dir_str: str = "") -> str:
    """Load and NFC-normalize a prompt Markdown file from `configs/sales_prompts/`."""
    base = Path(prompts_dir_str) if prompts_dir_str else SALES_PROMPTS_DIR
    stem = name[:-3] if name.endswith(".md") else name
    path = base / f"{stem}.md"
    if not path.is_file():
        return ""
    return _nfc(path.read_text(encoding="utf-8"))


class SalesKnowledgeCatalog:
    """Reads, caches, and queries Sales YAML catalogs and Markdown prompts."""

    def __init__(
        self,
        knowledge_dir: Path | None = None,
        prompts_dir: Path | None = None,
    ) -> None:
        self.knowledge_dir = knowledge_dir or SALES_KB_DIR
        self.prompts_dir = prompts_dir or SALES_PROMPTS_DIR
        self.scales_data: dict[str, Any] = {}
        self.universal_data: dict[str, Any] = {}
        self.industry_data: dict[str, Any] = {}
        self.pricing_data: dict[str, Any] = {}
        self.prompts: dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        self.scales_data = self._load_yaml(self.knowledge_dir / "company_scales.yaml")
        self.universal_data = self._load_yaml(self.knowledge_dir / "universal_systems.yaml")
        self.industry_data = self._load_yaml(self.knowledge_dir / "industry_systems.yaml")
        self.pricing_data = self._load_yaml(self.knowledge_dir / "pricing_catalog.yaml")
        self.prompts = {}
        if self.prompts_dir.is_dir():
            for md_file in sorted(self.prompts_dir.glob("*.md")):
                self.prompts[md_file.stem] = _nfc(md_file.read_text(encoding="utf-8"))

    @staticmethod
    def _load_yaml(path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {}
        raw = _nfc(path.read_text(encoding="utf-8"))
        loaded = yaml.safe_load(raw) or {}
        return _normalize_yaml_obj(loaded) if isinstance(loaded, dict) else {}

    def get_prompt(self, name: str) -> str:
        stem = name[:-3] if name.endswith(".md") else name
        return self.prompts.get(stem, "")

    def get_all_scales(self) -> list[dict[str, Any]]:
        return list(self.scales_data.get("scales", []))

    def get_scale_spec(self, tier: ScaleTier | str) -> dict[str, Any]:
        code = tier.value if isinstance(tier, ScaleTier) else str(tier).strip().upper()
        for item in self.get_all_scales():
            if str(item.get("code") or "").upper() == code:
                return item
        scales = self.get_all_scales()
        return scales[0] if scales else {}

    def get_universal_standards(self) -> list[dict[str, Any]]:
        return list(self.universal_data.get("universal_standards", []))

    def get_industries(self) -> list[dict[str, Any]]:
        return list(self.industry_data.get("industries", []))

    def get_industry_by_id(self, industry_id: str) -> dict[str, Any] | None:
        for ind in self.get_industries():
            if ind.get("id") == industry_id:
                return ind
        return None

    def get_industry_by_group_key(self, group_key: str) -> dict[str, Any] | None:
        for ind in self.get_industries():
            if ind.get("group_key") == group_key:
                return ind
        return None

    def match_industries(self, business_scope: str, extra_text: str = "") -> list[dict[str, Any]]:
        """Match business scope/products against the 8 standardized Sales industry groups."""
        scope_norm = _norm(business_scope)
        extra_norm = _norm(extra_text)
        scored: list[tuple[int, dict[str, Any]]] = []
        for ind in self.get_industries():
            score = 0
            gkey = ind.get("group_key", "co_ban")
            for kw in ind.get("keywords", []):
                kw_norm = _norm(str(kw))
                if not kw_norm:
                    continue
                if kw_norm in _AMBIGUOUS_SINGLE_SYLLABLES and any(
                    non_food in scope_norm for non_food in ("chế biến gỗ", "chế biến khoáng sản", "chế biến cao su", "chế biến kim loại")
                ):
                    continue
                if contains_keyword_bounded(scope_norm, kw_norm):
                    base = 4 if " " in kw_norm else 2
                    score += base
                elif contains_keyword_bounded(extra_norm, kw_norm):
                    if kw_norm in {"it", "ai", "sản xuất", "thương mại", "dịch vụ", "chế biến"}:
                        continue
                    score += 2 if " " in kw_norm else 1
            if score > 0:
                specificity_bonus = 0 if gkey == "co_ban" else 1
                scored.append((score * 10 + specificity_bonus, ind))

        scored.sort(key=lambda x: x[0], reverse=True)
        if scored:
            return [ind for _, ind in scored]

        for ind in self.get_industries():
            if ind.get("group_key") == "co_ban":
                return [ind]
        return self.get_industries()[:1]

    def build_llm_knowledge_context(self) -> str:
        """Compile Sales KB into structured XML context for LLM agents."""
        scales_lines = []
        for sc in self.get_all_scales():
            scales_lines.append(
                f"- {sc.get('code')} ({sc.get('name')}): nhân sự {sc.get('employee_min')}–{sc.get('employee_max')}, "
                f"phòng ban: {sc.get('typical_departments_label')}. Gợi ý phương án: {sc.get('recommended_option')}. "
                f"Đặc điểm: {'; '.join(sc.get('org_characteristics', []))}"
            )

        univ_lines = []
        for st in self.get_universal_standards():
            univ_lines.append(
                f"- {st.get('code')} — {st.get('name')} (áp dụng quy mô: {', '.join(st.get('applicable_scales', []))}): "
                f"{st.get('summary', '')}"
            )

        ind_lines = []
        for ind in self.get_industries():
            stds = ", ".join(f"{s.get('code')} [{s.get('priority')}]" for s in ind.get("standards", []))
            testing_flag = (
                "BẮT BUỘC THỬ NGHIỆM SẢN PHẨM"
                if ind.get("requires_product_testing")
                else "Kiểm tra theo QCVN/chuyên ngành (nếu có)"
            )
            ind_lines.append(
                f"- [{ind.get('group_key', 'co_ban')} / {ind.get('id')}] {ind.get('name')} | {testing_flag} | Tiêu chuẩn đặc thù: {stds}"
            )

        return (
            "<knowledge_base>\n"
            "  <company_scales>\n"
            + "\n".join(scales_lines)
            + "\n  </company_scales>\n"
            "  <universal_management_systems>\n"
            + "\n".join(univ_lines)
            + "\n  </universal_management_systems>\n"
            "  <industry_specific_systems>\n"
            + "\n".join(ind_lines)
            + "\n  </industry_specific_systems>\n"
            "</knowledge_base>"
        )

    def summary(self) -> dict[str, Any]:
        return {
            "scales_count": len(self.get_all_scales()),
            "universal_standards_count": len(self.get_universal_standards()),
            "industries_count": len(self.get_industries()),
            "pricing_status": self.pricing_data.get("status", "UNKNOWN"),
            "uses_placeholder_pricing": bool(self.pricing_data.get("use_placeholder_numbers", False)),
            "loaded_prompts": sorted(self.prompts.keys()),
            "industries": [
                {
                    "id": ind.get("id", ""),
                    "group_key": ind.get("group_key", "co_ban"),
                    "name": ind.get("name", ""),
                    "requires_product_testing": bool(ind.get("requires_product_testing", False)),
                    "standards": [s.get("code", "") for s in ind.get("standards", [])],
                }
                for ind in self.get_industries()
            ],
            "universal_standards": [
                {"code": s.get("code", ""), "name": s.get("name", "")}
                for s in self.get_universal_standards()
            ],
        }


KnowledgeRepository = SalesKnowledgeCatalog


@lru_cache(maxsize=4)
def get_sales_knowledge_catalog(
    kb_dir_str: str = "",
    prompts_dir_str: str = "",
) -> SalesKnowledgeCatalog:
    kb_dir = Path(kb_dir_str) if kb_dir_str else SALES_KB_DIR
    prompts_dir = Path(prompts_dir_str) if prompts_dir_str else SALES_PROMPTS_DIR
    return SalesKnowledgeCatalog(knowledge_dir=kb_dir, prompts_dir=prompts_dir)


def clear_sales_catalog_cache() -> None:
    load_sales_kb_yaml.cache_clear()
    load_sales_prompt.cache_clear()
    get_sales_knowledge_catalog.cache_clear()
