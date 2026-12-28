-- Migration 002: Sales Domain Tables (sales_*) + Granular RBAC columns
-- ANSI SQL compatible with SQLite 3.35+ (WAL) and PostgreSQL (Supabase / Neon)
-- Does NOT alter rag_chunks, rag_chunks_fts, generated_documents, or Legal CTE tables.

CREATE TABLE IF NOT EXISTS sales_companies (
    company_key TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    company_name TEXT NOT NULL,
    tax_code TEXT NOT NULL DEFAULT '',
    primary_group_key TEXT NOT NULL DEFAULT '',
    scale_tier TEXT NOT NULL DEFAULT '',
    site_count INTEGER NOT NULL DEFAULT 1,
    profile_json TEXT NOT NULL DEFAULT '{}',
    latest_session_id TEXT NOT NULL DEFAULT '',
    latest_stage TEXT NOT NULL DEFAULT 'DRAFT_DEMO',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sales_sessions (
    session_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    company_key TEXT NOT NULL,
    company_name TEXT NOT NULL DEFAULT '',
    lifecycle_status TEXT NOT NULL DEFAULT 'DRAFT_DEMO',
    discount_pct REAL NOT NULL DEFAULT 0.0,
    total_vnd REAL NOT NULL DEFAULT 0.0,
    linked_delivery_task_id TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    milestones_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sales_discount_approvals (
    approval_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    requested_discount_pct REAL NOT NULL,
    allowed_limit_pct REAL NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    requested_by TEXT NOT NULL,
    reviewed_by TEXT NOT NULL DEFAULT '',
    review_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    reviewed_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sales_pricing_audit_log (
    audit_id TEXT PRIMARY KEY,
    updated_by TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    snapshot_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sales_workflow_checkpoints (
    session_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    checkpoint_id TEXT NOT NULL,
    workflow_name TEXT NOT NULL,
    current_node TEXT NOT NULL,
    completed_nodes_json TEXT NOT NULL DEFAULT '[]',
    hitl_status TEXT NOT NULL DEFAULT '',
    critic_attempts INTEGER NOT NULL DEFAULT 0,
    critic_passed INTEGER NOT NULL DEFAULT 0,
    state_summary_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sales_agent_traces (
    trace_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    owner_id TEXT NOT NULL DEFAULT '',
    workflow_name TEXT NOT NULL,
    node_name TEXT NOT NULL,
    status TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    latency_ms REAL NOT NULL DEFAULT 0.0,
    est_input_tokens INTEGER NOT NULL DEFAULT 0,
    est_output_tokens INTEGER NOT NULL DEFAULT 0,
    input_summary TEXT NOT NULL DEFAULT '',
    output_summary TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sales_hs_catalog (
    chunk_id TEXT PRIMARY KEY,
    hs_code TEXT NOT NULL DEFAULT '',
    chapter TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    content_ascii TEXT NOT NULL,
    source_file TEXT NOT NULL DEFAULT 'danh_muc_ma_hs_code.md',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sales_rag_file_manifest (
    filename TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    doc_id TEXT NOT NULL DEFAULT '',
    chunks_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sales_companies_owner ON sales_companies(owner_id);
CREATE INDEX IF NOT EXISTS idx_sales_sessions_owner ON sales_sessions(owner_id);
CREATE INDEX IF NOT EXISTS idx_sales_sessions_company ON sales_sessions(company_key);
CREATE INDEX IF NOT EXISTS idx_sales_discount_status ON sales_discount_approvals(status);
CREATE INDEX IF NOT EXISTS idx_sales_traces_session ON sales_agent_traces(session_id);
CREATE INDEX IF NOT EXISTS idx_sales_hs_code ON sales_hs_catalog(hs_code);
