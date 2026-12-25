-- Migration 001: 6-Table SQL Multi-CTE Legal Matrix (Ngành dọc x Ngành ngang)
-- ANSI SQL compatible with SQLite 3.35+ (WAL) and PostgreSQL (Supabase / Neon)
-- Executed safely via DualDatabaseAdapter (idempotent CREATE IF NOT EXISTS)

CREATE TABLE IF NOT EXISTS legal_documents (
    doc_code TEXT PRIMARY KEY,
    official_number TEXT NOT NULL,
    title TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    issuing_body TEXT NOT NULL DEFAULT '',
    issue_date TEXT NOT NULL DEFAULT '',
    effective_date TEXT NOT NULL DEFAULT '',
    expiry_date TEXT NOT NULL DEFAULT '',
    validity_status TEXT NOT NULL DEFAULT 'ACTIVE',
    parent_doc_code TEXT,
    rag_bucket TEXT NOT NULL DEFAULT 'kb_vietnam_laws',
    summary_vi TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS legal_document_relations (
    source_doc_code TEXT NOT NULL,
    target_doc_code TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    effective_date TEXT NOT NULL DEFAULT '',
    affected_clauses TEXT NOT NULL DEFAULT '',
    notes_vi TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (source_doc_code, target_doc_code, relation_type)
);

CREATE TABLE IF NOT EXISTS industry_sectors (
    sector_code TEXT PRIMARY KEY,
    sector_name_vi TEXT NOT NULL,
    parent_sector_code TEXT,
    level_depth INTEGER NOT NULL DEFAULT 1,
    vsic_prefix TEXT NOT NULL DEFAULT '',
    description_vi TEXT NOT NULL DEFAULT '',
    is_seeded INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS legal_obligations (
    obligation_code TEXT PRIMARY KEY,
    doc_code TEXT NOT NULL,
    clause_ref TEXT NOT NULL DEFAULT '',
    title_vi TEXT NOT NULL,
    requirement_summary_vi TEXT NOT NULL,
    frequency TEXT NOT NULL DEFAULT 'CONTINUOUS',
    mandatory_level TEXT NOT NULL DEFAULT 'MANDATORY',
    required_doc_prefix TEXT NOT NULL DEFAULT '',
    required_doc_keywords_json TEXT NOT NULL DEFAULT '[]',
    is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS sector_obligation_map (
    sector_code TEXT NOT NULL,
    obligation_code TEXT NOT NULL,
    applicability_scope TEXT NOT NULL DEFAULT 'ALL',
    condition_note_vi TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT 'HIGH',
    PRIMARY KEY (sector_code, obligation_code)
);

CREATE TABLE IF NOT EXISTS obligation_iso_clause_map (
    obligation_code TEXT NOT NULL,
    iso_standard TEXT NOT NULL,
    iso_clause TEXT NOT NULL,
    iso_clause_title_vi TEXT NOT NULL DEFAULT '',
    evidence_artifact_vi TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (obligation_code, iso_standard, iso_clause)
);

CREATE INDEX IF NOT EXISTS idx_legal_docs_status ON legal_documents(validity_status);
CREATE INDEX IF NOT EXISTS idx_legal_rel_target ON legal_document_relations(target_doc_code);
CREATE INDEX IF NOT EXISTS idx_sectors_parent ON industry_sectors(parent_sector_code);
CREATE INDEX IF NOT EXISTS idx_obligations_doc ON legal_obligations(doc_code);
CREATE INDEX IF NOT EXISTS idx_iso_map_std ON obligation_iso_clause_map(iso_standard);
